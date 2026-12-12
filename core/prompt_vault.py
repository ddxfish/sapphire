# core/prompt_vault.py — encrypted prompt overlay (the vault).
"""Prompt vault: scrypt + AES-256-GCM encrypted prompt store that merges into
the prompt system only while unlocked (tmp/prompt-vault-plan.md, build item 1).

Mirror-registry pattern like core/prompt_packs.py: decrypted content lives in
memory only, merged at READ time via the overlay_* accessors. Locked = every
accessor returns {} — vault names exist nowhere. Unlocked is app-wide, but
READING is per lane: see "the reader rule" below.

Crypto is bytes-level on purpose — backup_crypto's file→file API would stage
plaintext on disk. Distinct magic so the vault is never misidentified as a
backup by is_encrypted_backup / the decrypt tool.

FILE FORMAT (single frame; vault JSON is small):
  MAGIC (12) | header_len (4 BE) | header_json | nonce (12) | ciphertext(+tag)
  header_json = {"v":1,"kdf":"scrypt","n":N,"r":R,"p":P,"salt":hex}
  AAD = MAGIC + header_json (binds params/salt to the ciphertext)

Lock discipline: NEVER call into the prompt system while holding _lock —
prompt_manager's properties will call overlay_* under prompt_manager._lock
once the merge lands, so vault-lock → prompt-system is an AB-BA deadlock.
lock() snapshots under _lock, then does handoff + events outside it.

References index (`vault_refs.json`, plaintext sidecar): ONLY vault names
actually referenced by main-app entities — never the full inventory (Krem's
ruling C amendment 2026-08-09). Stamping requires the vault unlocked (a
locked name isn't in any dropdown, so references can't be created sealed);
dropping works any time — the index can only shrink while locked.
"""
import copy
import hashlib
import json
import logging
import os
import struct
import threading
import time

from starlette.requests import Request
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from core.fs_utils import replace_with_retry
from core import paths
from core import acting

logger = logging.getLogger(__name__)

MAGIC = b"SAPPHIREVLT\x01"      # 12 bytes — NOT the backup magic
_N, _R, _P = 2 ** 14, 8, 1      # scrypt params (same work factor as backups)

_PROMPTS_DIR = paths.user("prompts")
VAULT_PATH = _PROMPTS_DIR / "prompt_vault.enc"
REFS_PATH = _PROMPTS_DIR / "vault_refs.json"

_RESERVED_NAMES = ('default', 'assembled')



class Vault:
    """One vault file, as this process holds it: its key and contents while it
    is open, its idle clock, its refs index, the private turns in flight.

    All of this was the module's until v3 rung 3, which was the same thing
    while there was one vault. Each person gets their own: with the state in
    the module, unlocking one opened "the vault" for both, and the second file
    was read with the first one's key (tests/test_vault_two_vaults.py)."""

    def __init__(self, path, refs_path):
        self.path = Path(path)
        self.refs_path = Path(refs_path)
        self.lock = threading.RLock()
        self.key = None             # derived AES key while unlocked, else None
        self.salt = None            # header salt cached so saves reuse the derived key
        self.data = None            # decrypted {"monoliths", "components", "scenario_presets"}
        self.timer = None           # idle-lock threading.Timer
        self.defer_timer = None     # the waiting idle seal's limit (cancelled on unlock/stop)
        self.last_activity = 0.0    # time.monotonic() of last vault activity
        self.refs = {}              # {name: "monolith"|"preset"} — referenced names only
        self.refs_loaded = False
        self.piece_salt = None      # random hex salt for the piece-refs hashes (sidecar)
        self.piece_hashes = set()   # salted sha256 of plaintext piece keys vault presets use
        self.own_hashes = None      # salted sha256 of the vault's OWN piece keys; None = sidecar predates it
        self.epoch = 0              # bumped at every lock and unlock: what a per-seal cache is keyed on
        self.sealed_rows_probe = None   # the chat store's "is any chat row sealed": the key mint guard asks it
        self.leases = {}            # token → cancel fn of a private turn in flight
        self.no_leases = threading.Event()
        self.no_leases.set()
        self.sealing = False        # a seal is between its decision and the key drop
        self.pending = False        # the idle seal is waiting for the turns in flight
        self.seal_mutex = threading.Lock()   # one seal at a time
        self.survivors = 0          # private turns that outlived the last seal's stop (destroy asks)

    def tending(self, fn):
        """`fn`, to be run later on a thread of its own (the idle clock), acting
        on THIS vault whatever vault that thread would find by itself."""
        def run(*args, **kwargs):
            token = _bound.set(self)
            try:
                # The idle clock is a house thread: nobody acts on it. What it
                # does is done for the person whose vault this is: the flush,
                # the eviction of their open private chat, the outfit handed
                # back, and every event of it (which went out unowned, and
                # the outfit went onto whoever a fallback picked).
                with acting.unless_someone(acting.store_owner(self), 'vault'):
                    return fn(*args, **kwargs)
            finally:
                _bound.reset(token)
        return run


_vaults = {}                # (vault file, refs file) -> Vault; lives as long as the process
_vaults_lock = threading.Lock()
_bound: ContextVar = ContextVar('vault_bound', default=None)


def _v() -> Vault:
    """The vault this call works on: the one a thread was started for, else
    the one whose file VAULT_PATH names now (a test points that at its own)."""
    v = _bound.get()
    if v is not None:
        return v
    key = (str(VAULT_PATH), str(REFS_PATH))
    v = _vaults.get(key)
    if v is None:
        with _vaults_lock:
            v = _vaults.get(key)
            if v is None:
                v = _vaults[key] = Vault(VAULT_PATH, REFS_PATH)
    return v


# ── the reader rule ──
# Vault content exists only for a private turn and for the person at the
# editor (isolation hunt 2026-11-23, Krem's ruling A). Unlocked is NOT enough:
# before this rule the vault was open for every consumer at once, so her read
# tools handed vault text to a cloud turn in a public chat, and a plain preset
# wearing a vault piece rendered it into a heartbeat.
# CLOSED unless a lane opens it — a lane that forgets shows too little, never
# too much. The merged prompt views (prompt_manager) ask reader_ok(); the
# overlay_* accessors below stay the FULL view for writers, movers and
# collision checks, which must never depend on who is reading.
# A render is opened for the chat it is FOR (that chat's private flag), never
# for whoever happens to call it.
_reader: ContextVar = ContextVar('vault_reader', default=False)


@contextmanager
def reading(allowed=True):
    """Open (or close) the vault's read side for the code inside."""
    token = _reader.set(bool(allowed))
    try:
        yield
    finally:
        _reader.reset(token)


def reader_ok() -> bool:
    return bool(_reader.get())


def person_reads(request=None) -> bool:
    """May this web request read the vault as the person at their own screen?
    A logged-in browser, yes. An API token is an integration and gets the
    locked-vault view even while the vault is open (Krem 2026-11-26).
    Cannot tell = no."""
    if request is None:
        return False
    try:
        from core.auth import token_caller
        return not token_caller(request)
    except Exception:
        return False


async def editor_reader(request: Request):
    """Route dependency for the person at the editor: their request reads the
    vault. async on purpose - a sync dependency runs in a worker thread and
    its set would never reach the route. Not reset: a request is its own task."""
    _reader.set(person_reads(request))


class VaultCorrupt(ValueError):
    """Structural damage: bad magic, unreadable header, truncation."""


class VaultWrongKey(ValueError):
    """GCM tag mismatch: wrong passphrase (or tampered ciphertext)."""


class VaultNewer(Exception):
    """A vault whose header says a newer form than this version writes
    ("v" above VAULT_FORM). NOT damage: the file is left exactly where it
    is. It used to read as corrupt, and unlock renamed it aside. (Not a
    ValueError on purpose: decrypt_bytes turns those into VaultCorrupt.)"""


# The header's "v". FROZEN for every reader from 2.18 on: a later Sapphire
# that changes what is inside a vault file keeps the magic bytes and the
# header's shape, and raises this number (a JSON integer, always: "2" or 2.0
# would be read by this version as its own form).
VAULT_FORM = 1


# ── crypto (bytes-level) ──

def _derive(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    return Scrypt(salt=salt, length=32, n=_N, r=_R, p=_P).derive(
        passphrase.encode("utf-8"))


def encrypt_bytes(plaintext: bytes, key: bytes, salt: bytes) -> bytes:
    """One-frame AES-256-GCM with the vault framing. Caller supplies the
    derived key + the salt it was derived from (salt travels in the header
    so decrypt can re-derive)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    header = json.dumps({"v": 1, "kdf": "scrypt", "n": _N, "r": _R, "p": _P,
                         "salt": salt.hex()}).encode("utf-8")
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext, MAGIC + header)
    return MAGIC + struct.pack(">I", len(header)) + header + nonce + ct


def decrypt_bytes(blob: bytes, passphrase: str):
    """Decrypt a vault blob. Returns (plaintext, key, salt) so the caller can
    cache the derived key for saves. Raises VaultCorrupt on structural damage,
    VaultWrongKey on tag mismatch."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if blob[:len(MAGIC)] != MAGIC:
        raise VaultCorrupt("not a Sapphire vault (bad magic)")
    try:
        hlen = struct.unpack(">I", blob[12:16])[0]
        header = blob[16:16 + hlen]
        hdr = json.loads(header.decode("utf-8"))
        form = hdr.get("v") if isinstance(hdr, dict) else None
        if isinstance(form, int) and not isinstance(form, bool) and form > VAULT_FORM:
            raise VaultNewer(f"vault form {form}; this version reads {VAULT_FORM}")
        salt = bytes.fromhex(hdr["salt"])
        nonce = blob[16 + hlen:28 + hlen]
        ct = blob[28 + hlen:]
        if len(header) < hlen or len(nonce) < 12 or not ct:
            raise ValueError("truncated")
        key = _derive_with_params(passphrase, salt, hdr)
    except (struct.error, ValueError, KeyError, TypeError,
            UnicodeDecodeError) as e:
        raise VaultCorrupt(f"corrupt or unsupported vault header: {e}")
    try:
        return AESGCM(key).decrypt(nonce, ct, MAGIC + header), key, salt
    except InvalidTag:
        raise VaultWrongKey("wrong passphrase (or tampered vault)")


def _derive_with_params(passphrase: str, salt: bytes, hdr: dict) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    return Scrypt(salt=salt, length=32, n=hdr["n"], r=hdr["r"],
                  p=hdr["p"]).derive(passphrase.encode("utf-8"))


# ── normalization (same discipline as _load_pieces / register_pack) ──

def _normalize(raw):
    """Shape-check decrypted JSON; drop+warn junk. privacy_required is forced
    True on every monolith/preset — vault prompts are private by construction."""
    if not isinstance(raw, dict):
        logger.warning("[VAULT] decrypted payload not a dict — starting empty")
        raw = {}
    monoliths = {}
    for k, v in (raw.get('monoliths') or {}).items():
        if not isinstance(k, str) or k.startswith('_'):
            continue
        if isinstance(v, str):
            monoliths[k] = {'content': v, 'privacy_required': True}
        elif isinstance(v, dict) and isinstance(v.get('content'), str):
            monoliths[k] = {**v, 'privacy_required': True}
        else:
            logger.warning(f"[VAULT] skipping monolith '{k}' (bad shape)")
    components = {}
    for ctype, entries in (raw.get('components') or {}).items():
        if not isinstance(entries, dict):
            logger.warning(f"[VAULT] skipping component type '{ctype}' (bad shape)")
            continue
        clean = {k: v for k, v in entries.items()
                 if isinstance(k, str) and not k.startswith('_')
                 and isinstance(v, str)}
        if len(clean) != len(entries):
            logger.warning(f"[VAULT] dropped non-string pieces in '{ctype}'")
        if clean:
            components[ctype] = clean
    presets = {}
    for k, v in (raw.get('scenario_presets') or {}).items():
        if isinstance(k, str) and not k.startswith('_') and isinstance(v, dict) \
                and all(isinstance(x, (str, list, bool)) for x in v.values()):
            presets[k] = {**v, '_privacy_required': True}
        else:
            logger.warning(f"[VAULT] skipping preset '{k}' (bad shape)")
    # Vault-side piece trash (soft delete): rides the encrypted frame so
    # trashed private content never touches plaintext disk. Old vaults
    # simply lack the key — everything defaults it via .get/setdefault.
    trash = []
    for it in (raw.get('trash') or []):
        if isinstance(it, dict) and isinstance(it.get('type'), str) \
                and isinstance(it.get('key'), str) \
                and isinstance(it.get('text'), str):
            trash.append({'type': it['type'], 'key': it['key'],
                          'text': it['text'],
                          'deleted_at': it.get('deleted_at', 0)})
    out = {'monoliths': monoliths, 'components': components,
           'scenario_presets': presets, 'trash': trash}
    # Vaulted chats Phase 2: the chat DATA key rides inside the vault frame
    # (wrapped by the passphrase key — rekey re-wraps it for free, chat rows
    # never re-encrypt). Normalization must carry it or unlock drops it and
    # every encrypted chat becomes unreadable.
    ck = raw.get('chat_key')
    if ck is not None:
        ok_shape = isinstance(ck, str) and len(ck) == 64
        if ok_shape:
            try:
                bytes.fromhex(ck)
            except ValueError:
                ok_shape = False
        if not ok_shape:
            # Vault hunt G3b (2026-08-15): proceeding would let the next save
            # persist the vault WITHOUT the (possibly hand-recoverable) key
            # material — making every sealed chat permanently unreadable.
            # Refuse the unlock instead; the file stays on disk untouched.
            raise VaultCorrupt("malformed chat_key in vault payload")
        out['chat_key'] = ck
    return out


# ── status ──

def vault_exists() -> bool:
    return _v().path.exists()


def vault_unlocked() -> bool:
    with _v().lock:
        return _v().key is not None


def epoch() -> int:
    """Changes whenever the vault locks or unlocks. Anything computed for one
    sealed (or open) stretch is stale once this moves."""
    return _v().epoch


def vault_status() -> dict:
    return {"exists": vault_exists(), "unlocked": vault_unlocked()}


_CHAT_ENC_PREFIX = "@enc1:"

# Vault hunt G3: history registers a callable returning True when any
# vaulted=1 chat exists — ground truth for the mint guard below. Unregistered
# (standalone vault tests, pre-boot) means no chat store is in play, so no
# sealed rows can exist and minting is safe.
def set_sealed_rows_probe(fn):
    _v().sealed_rows_probe = fn


def chat_data_key():
    """Vaulted chats Phase 2: the 32-byte chat DATA key. Random, generated
    once, stored INSIDE the vault frame — so it's wrapped by the passphrase-
    derived key, rekey re-wraps it with the frame (chat rows never
    re-encrypt), and lock drops it from memory with everything else.
    None while locked/absent. Lazily created and persisted on first use;
    an unpersistable key is never handed out (rows encrypted under a key
    that isn't saved would be lost at lock)."""
    with _v().lock:
        if _v().key is None or _v().data is None:
            return None
        ck = _v().data.get('chat_key')
        if not ck:
            # Vault hunt G3: NEVER mint over existing sealed rows. If this
            # vault file is an older restore (predating the first vaulted
            # chat) beside a current history DB, a fresh key would overwrite
            # the file and permanently orphan every '@enc1:' row — the old
            # key in the replaced file was the last recovery path. A probe
            # failure also refuses (can't verify → don't mint).
            probe = _v().sealed_rows_probe
            if probe is not None:
                try:
                    sealed_exist = bool(probe())
                except Exception as e:
                    logger.error(f"[VAULT] sealed-rows probe failed — "
                                 f"refusing chat-key mint (fail closed): {e}")
                    return None
                if sealed_exist:
                    logger.error(
                        "[VAULT] REFUSING to mint a chat data key: sealed "
                        "chat rows exist but this vault has no chat_key — "
                        "this looks like an older prompt_vault.enc beside a "
                        "newer chat DB. Restore the matching vault backup.")
                    return None
            ck = os.urandom(32).hex()
            _v().data['chat_key'] = ck
            if not _save_locked():
                _v().data.pop('chat_key', None)
                logger.error("[VAULT] chat data key could not be persisted")
                return None
            logger.info("[VAULT] chat data key created")
        return bytes.fromhex(ck)


def encrypt_chat_blob(data: bytes):
    """AES-256-GCM under the chat data key → '@enc1:' + base64(nonce|ct+tag)
    as str. None while locked (caller must treat as 'cannot encrypt' and
    REFUSE the write — never fall back to plaintext)."""
    key = chat_data_key()
    if key is None:
        return None
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, data, None)
    return _CHAT_ENC_PREFIX + base64.b64encode(nonce + ct).decode('ascii')


def is_chat_encrypted(value) -> bool:
    if isinstance(value, bytes):
        return value.startswith(_CHAT_ENC_PREFIX.encode('ascii'))
    return isinstance(value, str) and value.startswith(_CHAT_ENC_PREFIX)


def decrypt_chat_blob(value):
    """Inverse of encrypt_chat_blob (str or bytes in) → plaintext bytes, or
    None while locked / on tamper (callers: locked = expected, tamper on an
    unlocked read = corrupt, be loud)."""
    key = chat_data_key()
    if key is None:
        return None
    try:
        import base64
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        s = value.decode('ascii') if isinstance(value, bytes) else value
        raw = base64.b64decode(s[len(_CHAT_ENC_PREFIX):])
        return AESGCM(key).decrypt(raw[:12], raw[12:], None)
    except Exception as e:
        logger.error(f"[VAULT] chat blob decrypt failed: {e}")
        return None


def vault_has_prompt(name) -> bool:
    """Is this name a vault monolith/preset right now (i.e. unlocked and
    present)? Cheap membership check — no copies. Turn-time touch wiring
    keys on this; locked always answers False."""
    if not isinstance(name, str) or not name:
        return False
    with _v().lock:
        return bool(_v().data) and (name in _v().data['monoliths']
                                or name in _v().data['scenario_presets'])


def vault_has_piece(ctype, key) -> bool:
    """Is this piece a vault entry right now (unlocked and present)?"""
    with _v().lock:
        return bool(_v().data) and key in _v().data['components'].get(ctype, {})


# ── lifecycle ──

def setup(passphrase) -> tuple:
    """Create an empty vault and unlock it. (ok, code) — code '' | 'exists'
    | 'bad_passphrase' | 'write_failed'."""
    if not isinstance(passphrase, str) or not passphrase:
        return False, 'bad_passphrase'
    if vault_exists():
        return False, 'exists'
    salt = os.urandom(16)
    key = _derive(passphrase, salt)   # slow (scrypt) — outside the lock
    with _v().lock:
        if vault_exists():
            return False, 'exists'
        _v().key, _v().salt = key, salt
        _v().data = _normalize({})
        if not _save_locked():
            _v().key = _v().salt = _v().data = None
            return False, 'write_failed'
        _touch_locked()
        _arm_timer_locked()
    logger.info("[VAULT] created and unlocked")
    _migrate_unvaulted_private_chats()   # pre-vault v1 private chats, if any
    _publish("vault_changed")
    return True, ''


def unlock(passphrase) -> tuple:
    """(ok, code) — code '' | 'no_vault' | 'wrong_key' | 'corrupt' | 'newer' | 'sealing'.
    Corrupt files are quarantined (renamed .bad-<stamp>), never swallowed."""
    if _v().sealing:
        # A lock is under way: it tells the private turns to stop and waits up to STOP_WAIT_S for
        # them, with the key still there. "Already unlocked" was the answer in that window: a yes
        # that the lock then undid a few seconds later.
        return False, 'sealing'
    if vault_unlocked():
        touch()
        return True, ''
    if not isinstance(passphrase, str) or not passphrase:
        return False, 'wrong_key'
    try:
        blob = _v().path.read_bytes()
    except OSError:
        return False, 'no_vault'
    try:
        plaintext, key, salt = decrypt_bytes(blob, passphrase)  # slow — outside lock
        raw = json.loads(plaintext.decode("utf-8"))
    except VaultWrongKey:
        logger.warning("[VAULT] unlock refused — wrong passphrase")
        return False, 'wrong_key'
    except VaultNewer as e:
        logger.error(f"[VAULT] unlock refused: the vault was written by a newer Sapphire ({e}). Left as it is.")
        return False, 'newer'
    except (VaultCorrupt, json.JSONDecodeError, UnicodeDecodeError) as e:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        quarantine = _v().path.with_name(_v().path.name + f".bad-{stamp}")
        try:
            replace_with_retry(_v().path, quarantine)
            logger.error(f"[VAULT] corrupt vault quarantined to {quarantine.name}: {e}")
        except OSError as qe:
            logger.error(f"[VAULT] corrupt vault, quarantine also failed: {e} / {qe}")
        return False, 'corrupt'
    with _v().lock:
        _v().key, _v().salt = key, salt
        _v().epoch += 1
        # A waiting idle seal's limit must die here — firing after a
        # successful unlock would re-seal a vault the user just opened.
        if _v().defer_timer is not None:
            _v().defer_timer.cancel()
            _v().defer_timer = None
        try:
            _v().data = _normalize(raw)
        except VaultCorrupt as e:
            # G3b: malformed chat_key — refuse WITHOUT quarantining (the
            # rest of the vault is intact; renaming it would take the
            # prompts hostage too). Manual recovery stays possible.
            _v().key = _v().salt = None
            _v().data = None
            logger.error(f"[VAULT] unlock refused — {e}; vault file left "
                         "in place for manual recovery")
            return False, 'corrupt'
        _touch_locked()
        _arm_timer_locked()
        counts = {'monoliths': len(_v().data['monoliths']),
                  'components': sum(len(v) for v in _v().data['components'].values()),
                  'scenario_presets': len(_v().data['scenario_presets'])}
    logger.info(f"[VAULT] unlocked: {counts}")
    _warn_user_shadows()   # outside _lock — reads prompt_manager dicts
    _migrate_unvaulted_private_chats()   # Phase 2: encrypt stragglers
    _reeval_degraded_chats()   # F2 latch: decrypt-cause may have just healed
    refs_reconcile()   # regen piece-refs hashes — migrates pre-index vaults
    try:
        # Restore trashed pieces a vault prompt still references (a locked-
        # vault cleanup may have swept them on stale/absent piece-refs data).
        from core import prompt_crud
        restored = prompt_crud.reconcile_trash_with_vault()
        if restored:
            logger.info(f"[VAULT] unlock reconcile: restored {restored} "
                        f"trashed piece(s) still referenced by vault prompts")
    except Exception as e:
        logger.warning(f"[VAULT] trash reconcile failed: {e}")
    _fire_plugin_hook("vault_unlocked")
    _publish("vault_changed")
    return True, ''


def _fire_plugin_hook(name):
    """Plugin hook (core/hooks): 'the vault's visibility just changed —
    re-derive anything you cached from it' (hunt 2026-08-17: a sealed
    chat's story costume stayed registered in the process-global prompt
    pack until the next story action). Double-guarded — a plugin fault
    must never fail a lock/unlock."""
    try:
        from core.hooks import hook_runner, HookEvent
        if hook_runner.has_handlers(name):
            hook_runner.fire(name, HookEvent(metadata={}))
    except Exception as e:
        logger.warning(f"[VAULT] {name} hook dispatch failed: {e}")


# ── leases: private turns in flight ──
#
# A private chat's turn writes rows that need the key, so a seal that lands
# under it loses them. Every such turn holds a LEASE from the moment it is
# accepted (LLMChat.begin_stream, the one door every lane passes: typed, wake
# word, satellite, phone, room seat, task) until its rows are written. The
# seal used to know only the open chat's typed turn; a turn running by name
# was sealed mid-reply (isolation hunt D1, 2026-11-23).
#
# Two kinds of seal (Krem's ruling, 2026-11-26):
#   a decision (the Lock button, delete vault): the vault does not stay open.
#     Nothing private starts, the turns in flight are stopped like the Stop
#     button stops them (rows so far are written), then the key drops.
#   the idle timer: waits for the turns in flight, then seals. One more idle
#     period is the limit; after it the idle seal stops them too.

STOP_WAIT_S = 15.0      # how long a seal waits for the turns it stopped



class Sealing(Exception):
    """A seal is under way: nothing private starts now."""


def lease(cancel=None):
    """A private chat's turn is starting. Returns the token to hand back to
    release() when its rows are written, or None when the vault is locked
    (there is nothing to hold open; the turn meets the sealed chat on its
    own). Raises Sealing between a seal's decision and its key drop: a turn
    let in there would have been sealed under (hunt D4). `cancel`: what stops
    this turn, called by a seal that will not wait."""
    with _v().lock:
        if _v().key is None:
            return None
        if _v().sealing:
            raise Sealing()
        token = object()
        _v().leases[token] = cancel
        _v().no_leases.clear()
        return token


def release(token):
    """The turn's rows are written (or it never ran). Idempotent."""
    if token is None:
        return
    with _v().lock:
        if token not in _v().leases:
            return
        del _v().leases[token]
        if _v().leases:
            return
        _v().no_leases.set()
        waiting = _v().pending
    if waiting:
        # the idle seal was waiting on this turn: it looks again now, on its
        # own thread (this one is a turn's finally)
        t = acting.house(target=_v().tending(_on_idle), name="vault-idle-seal", daemon=True)
        t.start()


def leases_held() -> int:
    with _v().lock:
        return len(_v().leases)


def _stop_turns(cancels):
    """A seal that will not wait: stop the private turns in flight and see
    them gone. Chat names are never logged here (they are the secret)."""
    for cancel in cancels:
        try:
            if cancel is not None:
                cancel()
        except Exception as e:
            logger.warning(f"[VAULT] a private turn could not be told to stop: {e}")
    if _v().no_leases.wait(STOP_WAIT_S):
        _v().survivors = 0
        logger.info(f"[VAULT] stopped {len(cancels)} private turn(s) before the seal")
    else:
        _v().survivors = leases_held()
        logger.warning(f"[VAULT] {_v().survivors} private turn(s) still running "
                       f"{STOP_WAIT_S:.0f}s after being stopped — sealing anyway; "
                       f"whatever they write now is refused")




def lock(reason="", wait=False) -> bool:
    """Seal the vault: drop key + plaintext, cancel the idle timer, hand off
    the active preset if it was a vault name. Idempotent.

    A private turn in flight is STOPPED first (see the leases above), and the
    key drops once it is gone or STOP_WAIT_S has passed. wait=True is the
    idle timer's: it returns False with the vault still open and seals when
    the last turn ends."""
    with _v().seal_mutex:
        with _v().lock:
            if _v().key is None:
                return False
            if wait and _v().leases:
                if not _v().pending:
                    _v().pending = True
                    if _v().defer_timer is not None:
                        _v().defer_timer.cancel()
                    t = acting.house_timer(_idle_seconds(), _v().tending(_on_idle), kwargs={'stop': True})
                    t.daemon = True
                    _v().defer_timer = t
                    t.start()
                    logger.info(f"[VAULT] idle lock waiting — {len(_v().leases)} private "
                                f"turn(s) in flight; sealing when they end")
                return False
            # From here to the key drop nothing private starts (lease() raises).
            # Decision and flag are one critical section with lease(), so a
            # turn is either counted above or refused: never in between.
            _v().sealing = True
            held = list(_v().leases.values())
        try:
            if held:
                _stop_turns(held)
            _keep_queued_lines()   # key still present: a line that waited is written, encrypted, or not at all
            _flush_active_chat()   # key still present: the private chat saves encrypted
        finally:
            with _v().lock:
                gone = set((_v().data or {}).get('monoliths', {})) | \
                    set((_v().data or {}).get('scenario_presets', {}))
                # Best-effort key destruction: drop every reference (Python
                # can't zero immutable bytes in place).
                _v().key = _v().salt = _v().data = None
                _v().epoch += 1
                # a turn that did not stop holds nothing now: the key it
                # was holding open is gone
                _v().leases.clear()
                _v().no_leases.set()
                _v().sealing = _v().pending = False
                if _v().timer is not None:
                    _v().timer.cancel()
                    _v().timer = None
                if _v().defer_timer is not None:
                    _v().defer_timer.cancel()
                    _v().defer_timer = None
    logger.info(f"[VAULT] locked{f' ({reason})' if reason else ''}")
    _handoff_active(gone)      # outside _lock — calls into the prompt system
    _handoff_active_chat()     # vaulted chats: evict a private active chat
    _silence_private_speech()  # what a private chat is still SAYING stops too
    # Transient TTL prompt pieces are process-GLOBAL and survive the seal —
    # a mood set during a private session would ride the eviction landing
    # chat's prompt until its TTL expired. Sealing drops them.
    try:
        from core import prompts as _prompts
        _prompts.clear_transients()
    except Exception:
        pass
    # ALWAYS re-render the live prompt, last, after everything above changed
    # what it is made of. It used to be re-rendered only when the active NAME
    # was a vault name, so a plain preset wearing a vault piece (or a timed
    # mood) kept the vault text in the live cache after the seal, and the
    # docs' own advice ("lock the vault to talk in an ordinary chat") sent it
    # to a cloud model (isolation hunt A4, 2026-11-23).
    try:
        from core.prompt_crud import revalidate_active
        revalidate_active(reason="vault locked")
    except Exception as e:
        logger.warning(f"[VAULT] live prompt re-render after lock failed: {e}")
    # ...and the vault's piece KEYS leave the outfit, last: the re-render above
    # puts a worn preset on again with every key it lists, and with an ordinary
    # chat open nothing else drops them (the eviction only runs for a private
    # one). Asked of the sealed sidecar, the key being gone (holds_piece).
    try:
        from core import prompt_state
        prompt_state.drop_vault_pieces()
    except Exception as e:
        logger.warning(f"[VAULT] vault pieces not taken out of the worn outfit after lock: {e}")
    try:
        from core import ghost_messages
        ghost_messages.forget_all()       # the sidebar's "last ghost" memory, every chat
    except Exception:
        pass
    _forget_private_memory()
    _fire_plugin_hook("vault_locked")
    _publish("vault_changed")
    return True


def destroy() -> tuple:
    """Delete the vault for good (Settings › Privacy, behind two confirms) —
    the way out of a forgotten passphrase. Its key is the ONLY key to every
    vaulted chat, so those go first: chats, then the file. A failed chat
    purge keeps the vault (ciphertext rows with no key are garbage forever;
    a key with no rows is harmless). No passphrase asked — the person who
    needs this is the one who lost it. (ok, code) — '' | 'no_vault' |
    'busy' | 'purge_failed' | 'delete_failed'."""
    if not vault_exists():
        return False, 'no_vault'
    _v().survivors = 0
    lock(reason="deleting")       # stop private turns, flush, evict, hand off — the normal seal
    if vault_unlocked():
        return False, 'busy'      # unlocked again under us: keep it
    if _v().survivors:
        # A private turn did not stop. The vault is LOCKED now, and the delete
        # waits: purging under a turn that is still running let its next tool
        # image or tool result be saved in plaintext under the purged name
        # (bug hunt 2026-11-26). The person tries again when it has ended.
        logger.warning("[VAULT] delete refused: a private turn is still running (the vault is locked)")
        return False, 'busy'
    try:
        from core.api_fastapi import get_system
        n = get_system().llm_chat.session_manager.purge_vaulted_chats()
    except Exception as e:
        logger.error(f"[VAULT] delete: chat purge failed: {e}")
        n = None
    if n is None:
        return False, 'purge_failed'
    with _v().lock:
        if _v().key is not None:      # unlocked again mid-delete: keep it
            return False, 'busy'
        try:
            # the frame, its .tmp and any quarantined .bad-* copies; the refs
            # sidecar and its .tmp
            for p in [*_v().path.parent.glob(_v().path.name + '*'),
                      *_v().refs_path.parent.glob(_v().refs_path.name + '*')]:
                p.unlink(missing_ok=True)
        except Exception as e:
            logger.error(f"[VAULT] delete: file removal failed: {e}")
            return False, 'delete_failed'
        _v().refs, _v().refs_loaded = {}, True
        _v().piece_salt, _v().piece_hashes, _v().own_hashes = None, set(), None
    logger.warning(f"[VAULT] deleted by the user ({n} private chat(s) removed)")
    _audit_row({'item': 'vault', 'action': 'deleted'})
    _publish("vault_changed")
    return True, ''


def rekey(current, new) -> tuple:
    """Change the vault passphrase. (ok, code) — code '' | 'bad_passphrase'
    | 'no_vault' | 'wrong_key' | 'corrupt' | 'save_failed'.

    Requires the CURRENT passphrase even while unlocked — an unlocked session
    is not proof of key knowledge (a walk-up at an open screen must not be
    able to rotate the owner out). Verification is against the on-disk blob,
    so it also proves the file itself. Works in either lock state and
    PRESERVES it: unlocked → re-encrypt the in-memory data (authoritative —
    may be ahead of a failed save) and stay unlocked; locked → re-frame the
    decrypted bytes untouched and stay locked. Fresh salt either way."""
    if not isinstance(new, str) or not new:
        return False, 'bad_passphrase'
    if not isinstance(current, str) or not current:
        return False, 'wrong_key'
    try:
        blob = _v().path.read_bytes()
    except OSError:
        return False, 'no_vault'
    try:
        plaintext, _okey, _osalt = decrypt_bytes(blob, current)  # slow — outside lock
    except VaultWrongKey:
        logger.warning("[VAULT] rekey refused — wrong current passphrase")
        return False, 'wrong_key'
    except VaultNewer:
        return False, 'newer'
    except VaultCorrupt:
        return False, 'corrupt'
    new_salt = os.urandom(16)
    new_key = _derive(new, new_salt)   # slow — outside lock
    with _v().lock:
        if _v().key is not None:
            old = (_v().key, _v().salt)
            _v().key, _v().salt = new_key, new_salt
            if not _save_locked():
                _v().key, _v().salt = old   # disk still holds the old-key blob
                return False, 'save_failed'
            _touch_locked()
        else:
            # Locked: preserve the ciphertext's content byte-for-byte; the
            # decrypted plaintext never touches the prompt system or _data.
            try:
                out = encrypt_bytes(plaintext, new_key, new_salt)
                tmp = _v().path.with_suffix('.enc.tmp')
                with open(tmp, 'wb') as f:
                    f.write(out)
                    f.flush()
                    os.fsync(f.fileno())
                replace_with_retry(tmp, _v().path)
            except Exception as e:
                logger.error(f"[VAULT] rekey write failed: {e}")
                return False, 'save_failed'
    logger.info("[VAULT] passphrase changed (lock state preserved)")
    _audit_row({'item': 'vault', 'action': 'rekey'})
    return True, ''


def _handoff_active(gone_names):
    """The outfit the person wears came from a vault preset → it goes back to
    the factory one, loudly. Runtime-only: stored chat settings untouched,
    self-heals on next unlock (opening the chat puts the preset on again)."""
    if not gone_names:
        return
    try:
        from core import prompt_state
        from core.prompt_manager import prompt_manager
        active = prompt_state.get_active_preset_name()
        if active in gone_names and active not in prompt_manager._monoliths \
                and active not in prompt_manager._scenario_presets:
            # The piece state goes with the name: left behind, the sealed
            # preset's keys showed in her "active:" line on any later turn and
            # her next piece change forked them into a plaintext preset (A7).
            prompt_state.reset_to_defaults()            # pieces, name and privacy: the factory outfit
            logger.warning("[VAULT] the outfit worn came from a preset now sealed in the "
                           "locked vault — reset to the default outfit.")
    except Exception as e:
        logger.warning(f"[VAULT] active-preset handoff failed: {e}")


def _migrate_unvaulted_private_chats():
    """Phase 2 transition: chats marked private BEFORE encryption shipped
    (or whose encrypt pass failed) sit at vaulted=0 — hidden by Phase 1's
    gates but plaintext on disk. Every unlock sweeps them into the vault
    while the key is present. Self-healing: a failed vault_chat leaves the
    flag alone and the next unlock retries."""
    try:
        from core.api_fastapi import get_system
        get_system().llm_chat.session_manager.vault_pending_private()
    except Exception as e:
        logger.warning(f"[VAULT] private-chat encrypt sweep skipped: {e}")


def _reeval_degraded_chats():
    """F2 read-only-degraded latch: an unlock may make decrypt-cause latches
    obsolete (the unreadable rows belonged to the vault that just opened).
    The store drops those latches and reloads the active chat if it was one.
    Parse-cause latches survive — a key heals nothing about corrupt JSON."""
    try:
        from core.api_fastapi import get_system
        get_system().llm_chat.session_manager.reeval_degraded_chats()
    except Exception as e:
        logger.warning(f"[VAULT] degraded-chat re-eval skipped: {e}")


def _forget_private_memory():
    """After the seal: the plain copies of a private chat's words this
    process still holds outside the chat store. The token counter's cache is
    keyed by the TEXT it counted (every message and prompt, 8192 of them); a
    finished turn's ticket keeps its replay ring for three minutes; a frame
    shown to her waits ten. None is served to anyone while sealed (their
    routes ask first), but "locked" should mean the words are not lying
    about. Each in its own try: a lock never fails on a cache."""
    try:
        from core.chat import history
        history._count_tokens_cached.cache_clear()
    except Exception as e:
        logger.debug(f"[VAULT] token cache not cleared at lock: {type(e).__name__}")
    try:
        from core.api_fastapi import get_system
        sm = get_system().llm_chat.session_manager

        def private(chat):
            # after the seal a private chat IS a hidden one. Asked that alone: a
            # settings read that hiccups must not take an ordinary chat's live
            # ticket (its Stop, its reattach) with it.
            try:
                return sm.is_chat_hidden(chat) is True
            except Exception:
                return True
    except Exception as e:
        logger.debug(f"[VAULT] private memory not looked at after lock: {type(e).__name__}")
        return
    for what, forget in (('tickets', 'core.routes.chat:forget_private_tickets'),
                         ('perception', 'core.perception:forget_private')):
        try:
            import importlib
            mod, fn = forget.split(':')
            getattr(importlib.import_module(mod), fn)(private)
        except Exception as e:
            logger.debug(f"[VAULT] {what} not cleared at lock: {type(e).__name__}")


def _keep_queued_lines():
    """Lock step, BEFORE the key drops: a line the person sent into a private
    chat that is still waiting behind her reply is written into that chat as
    their row (core/chat/inbox.keep_private_lines has the rule). A chat still
    streaming after its stop is not waited for: the line is then dropped at
    the seal, as it always was. Never raises."""
    try:
        from core.api_fastapi import get_system
        from core.chat import inbox
        sm = get_system().llm_chat.session_manager

        def write(chat, text):
            return sm.append_messages_to_chat(chat, [{'role': 'user', 'content': text}], max_wait_if_streaming=2.0)
        kept = inbox.keep_private_lines(write)
        if kept:
            logger.info(f"[VAULT] {kept} line(s) waiting in a private chat were kept in it, unanswered")
    except Exception as e:
        logger.warning(f"[VAULT] lines waiting at the lock were not looked at: {type(e).__name__}")


def _flush_active_chat():
    """Lock step 1, BEFORE the key drops (outside _lock — the save calls
    back into chat_data_key): a private active chat saves encrypted now, so
    the eviction switch after the drop has nothing to flush. A failure here
    is a real save failure and the store's own toast says so."""
    try:
        from core.api_fastapi import get_system
        if not get_system().llm_chat.session_manager.flush_for_seal():
            logger.warning("[VAULT] pre-lock flush of the private chat failed")
    except Exception as e:
        logger.warning(f"[VAULT] pre-lock flush skipped: {e}")


def _silence_private_speech():
    """A lock stops the private turns in flight; what a private chat is still
    SAYING went on: a reply spoken after its turn ended holds no lease (the
    wake word's answer plays as one piece), and it played out on the house
    speakers with the vault locked, the faces mouthing it (Blue hunt,
    2026-12-08). The local player is stopped when what it plays is a private
    chat's, every live pump of private words is muted, and the `tts_stop`
    hook names those replies so a face drops them. An ordinary chat's speech
    is left alone. Never raises: a lock must not fail on a speaker."""
    try:
        from core.api_fastapi import get_system
        system = get_system()
    except Exception:
        return
    try:
        tts = getattr(system, 'tts', None)
        stopped = bool(tts is not None and tts.stop_if_private() is True)
        from core.tts import stream_pump
        ids = stream_pump.stop_private()
        if stopped or ids:
            logger.info(f"[VAULT] a private chat's speech was stopped at the lock ({len(ids)} stream(s))")
        # ...and the pages: a reply made whole is already in a tab's queue when
        # its pump is long gone, and nothing told the tab to drop it (the P4
        # re-check). Stream ids only; a tab drops what it holds of them.
        try:
            from core import acting
            from core.event_bus import publish, Events
            publish(Events.TTS_STOPPED, {"surface": "private", "streams": ids},
                    owner=acting.person() or acting.EVERYONE)
        except Exception as e:
            logger.debug(f"[VAULT] the pages were not told to drop private speech: {e}")
        if ids:
            import config
            from core.hooks import hook_runner, HookEvent
            if hook_runner.has_handlers("tts_stop"):
                hook_runner.fire("tts_stop", HookEvent(config=config, chat_private=True, metadata={
                    "stream_id": None, "chat_wide": False, "chat": None, "system": system, "streams": ids}))
    except Exception as e:
        logger.warning(f"[VAULT] a private chat's speech could not be stopped at the lock: {e}")


def _handoff_active_chat():
    """Vaulted chats Phase 1: a private ACTIVE chat must not survive a lock —
    its settings ride /api/status and /api/history serves its content. Evict
    to a safe landing BEFORE vault_changed publishes, keeping the lock
    route's synchronous contract (when lock() returns, the world IS locked).
    The landing logic lives in the store (evict_private_active) because BOOT
    needs the identical pass — a restart comes up sealed without lock() ever
    running. Runtime switch only — the private chat's stored settings are
    untouched, exactly like the prompt handoff above."""
    try:
        from core.api_fastapi import get_system
        get_system().llm_chat.session_manager.evict_private_active()
    except Exception as e:
        logger.warning(f"[VAULT] active-chat handoff failed: {e}")


def _warn_user_shadows():
    """User entries shadow same-named vault entries (packs < vault < user).
    Logged ONCE at unlock, never per property read — the merge itself stays
    silent. Names go to the local log only (never the event bus)."""
    try:
        from core.prompt_manager import prompt_manager
        with _v().lock:
            if not _v().data:
                return
            names = {**{n: 'monolith' for n in _v().data['monoliths']},
                     **{n: 'preset' for n in _v().data['scenario_presets']}}
            pieces = [(t, k) for t, e in _v().data['components'].items() for k in e]
        for n, kind in names.items():
            if n in prompt_manager._monoliths or n in prompt_manager._scenario_presets:
                logger.warning(f"[VAULT] {kind} '{n}' is shadowed by a "
                               f"same-named user entry — user wins")
        for t, k in pieces:
            if k in prompt_manager._components.get(t, {}):
                logger.warning(f"[VAULT] piece '{t}/{k}' is shadowed by a "
                               f"same-named user piece — user wins")
    except Exception:
        pass  # advisory only — never let a warning block an unlock


def stop():
    """Teardown (sapphire.py stop list): cancel the timers. No events."""
    with _v().lock:
        if _v().timer is not None:
            _v().timer.cancel()
            _v().timer = None
        if _v().defer_timer is not None:
            _v().defer_timer.cancel()
            _v().defer_timer = None


# ── idle auto-lock ──

def _idle_seconds() -> float:
    try:
        import config
        minutes = float(getattr(config, 'VAULT_IDLE_MINUTES', 30) or 30)
    except Exception:
        minutes = 30.0
    return max(60.0, minutes * 60.0)


def touch():
    """Vault activity: content reads at assembly time, CRUD, unlock. Listing
    names does NOT count (call sites enforce that). Timestamp-only — the
    armed timer re-checks activity when it fires, so no cancel/create churn
    on the hot path."""
    _v().last_activity = time.monotonic()


def rearm() -> bool:
    """Re-arm the idle timer with the CURRENT timeout setting. Hot-apply for
    VAULT_IDLE_MINUTES changes: a GROWN timeout self-corrects at the next
    fire anyway, but a SHRUNK one would apply up to one old-timeout late
    without this. No-op while locked."""
    with _v().lock:
        if _v().key is None:
            return False
        _arm_timer_locked()
    return True


def _touch_locked():
    _v().last_activity = time.monotonic()


def _arm_timer_locked(delay=None):
    """Caller holds _lock. daemon=True: a live 30-minute timer must never
    hold process exit hostage."""
    if _v().timer is not None:
        _v().timer.cancel()
    t = acting.house_timer(delay if delay is not None else _idle_seconds(), _v().tending(_on_idle))
    t.daemon = True
    t.start()
    _v().timer = t


def _on_idle(stop=False):
    """Timer callback. Re-checks activity under the lock — cancel() can't stop
    an already-running callback, and activity may have landed since arming.
    Also what a waiting idle seal runs when the last private turn ends, and
    (stop=True) when its limit is up: the person came back meanwhile → the
    wait is over and the clock runs again; else seal."""
    with _v().lock:
        if _v().key is None:
            return
        idle = time.monotonic() - _v().last_activity
        timeout = _idle_seconds()
        if idle < timeout - 0.05:
            _v().pending = False
            if _v().defer_timer is not None:
                _v().defer_timer.cancel()
                _v().defer_timer = None
            _arm_timer_locked(timeout - idle)
            return
    lock(reason="idle timeout", wait=not stop)


# ── overlays (the read surface step 2 merges) ──

def overlay_monoliths() -> dict:
    with _v().lock:
        return dict(_v().data['monoliths']) if _v().data else {}


def overlay_components() -> dict:
    with _v().lock:
        return {t: dict(e) for t, e in _v().data['components'].items()} if _v().data else {}


def overlay_presets() -> dict:
    with _v().lock:
        return dict(_v().data['scenario_presets']) if _v().data else {}


# ── persistence ──

def _save_locked() -> bool:
    """Caller holds _lock and the vault is unlocked. Atomic tmp + replace.
    Returns False on failure (memory then runs ahead of disk until the next
    successful save — callers surface that)."""
    try:
        plaintext = json.dumps(_v().data, ensure_ascii=False).encode("utf-8")
        blob = encrypt_bytes(plaintext, _v().key, _v().salt)
        _v().path.parent.mkdir(parents=True, exist_ok=True)
        tmp = _v().path.with_suffix('.enc.tmp')
        with open(tmp, 'wb') as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        replace_with_retry(tmp, _v().path)
        return True
    except Exception as e:
        logger.error(f"[VAULT] save failed: {e}")
        return False


def save() -> bool:
    """Persist the unlocked vault + reconcile the refs index."""
    with _v().lock:
        if _v().key is None:
            return False
        ok = _save_locked()
        if ok:
            _touch_locked()
            _reconcile_refs_locked()
    return ok


# ── item mutators (step-3 write routing lands on these) ──

def _audit_row(event):
    """Names-only ledger row for a vault mutation (recon finding 9). The
    audit diff machinery deliberately can't see the vault — it snapshots
    the plaintext dicts — so these rows are the vault's ONLY ledger trace.
    Names/keys only, NEVER content: mind.db is plaintext."""
    try:
        from core.audit import emit, actor
        emit({'kind': 'vault', 'actor': actor(), **event})
    except Exception:
        pass


def _mutate(fn, audit_event=None) -> tuple:
    """Run fn on a COPY of _data under the lock while unlocked, save, then
    swap the copy in. fn returns an error code ('' = proceed). audit_event:
    names-only row emitted on success (outside the lock).

    Copy-then-swap (pre-push hunt 2026-09-08, E3#2): mutating _data in
    place before the save meant a refused save (disk full, replace failure)
    left the edit LIVE in memory — served as saved by every read until the
    idle lock dropped it, or persisted by the next successful save."""
    with _v().lock:
        if _v().key is None:
            return False, 'locked'
        work = copy.deepcopy(_v().data)
        code = fn(work)
        if code:
            return False, code
        prev, _v().data = _v().data, work
        if not _save_locked():
            _v().data = prev
            return False, 'save_failed'
        _touch_locked()
        _reconcile_refs_locked()
    if audit_event:
        _audit_row(audit_event)
    return True, ''


def set_monolith(name, content) -> tuple:
    if not isinstance(name, str) or not name or name.startswith('_') \
            or name in _RESERVED_NAMES:
        return False, 'bad_name'
    if not isinstance(content, str):
        return False, 'bad_value'

    def fn(d):
        if name in d['scenario_presets']:
            return 'cross_type'   # same-store ambiguity — mirror the user-store rule
        d['monoliths'][name] = {'content': content, 'privacy_required': True}
        return ''
    return _mutate(fn, {'item': 'monolith', 'name': name, 'action': 'saved'})


def delete_monolith(name) -> tuple:
    def fn(d):
        if name not in d['monoliths']:
            return 'not_found'
        del d['monoliths'][name]
        return ''
    return _mutate(fn, {'item': 'monolith', 'name': name, 'action': 'deleted'})


def set_piece(ctype, key, value) -> tuple:
    if not all(isinstance(x, str) and x for x in (ctype, key)) or key.startswith('_'):
        return False, 'bad_name'
    if not isinstance(value, str):
        return False, 'bad_value'
    return _mutate(lambda d: d['components'].setdefault(ctype, {}).__setitem__(key, value) or '',
                   {'item': 'piece', 'comp_type': ctype, 'key': key, 'action': 'saved'})


def delete_piece(ctype, key) -> tuple:
    def fn(d):
        if key not in d['components'].get(ctype, {}):
            return 'not_found'
        del d['components'][ctype][key]
        if not d['components'][ctype]:
            del d['components'][ctype]
        return ''
    return _mutate(fn, {'item': 'piece', 'comp_type': ctype, 'key': key, 'action': 'deleted'})


def trash_piece(ctype, key) -> tuple:
    """Vault-side soft delete: move a vault piece into the vault's OWN trash
    (encrypted with everything else — content never lands on plaintext disk).
    Visible/restorable only while unlocked, by construction."""
    def fn(d):
        if key not in d['components'].get(ctype, {}):
            return 'not_found'
        d.setdefault('trash', []).append({
            'type': ctype, 'key': key,
            'text': d['components'][ctype].pop(key),
            'deleted_at': time.time()})
        if not d['components'][ctype]:
            del d['components'][ctype]
        return ''
    return _mutate(fn, {'item': 'piece', 'comp_type': ctype, 'key': key,
                        'action': 'trashed'})


def trash_list() -> list:
    """Vault trash entries — [] while locked (sealed content stays sealed)."""
    with _v().lock:
        if _v().key is None:
            return []
        return [dict(it) for it in _v().data.get('trash', [])]


def trash_restore(ctype, key) -> tuple:
    """Restore the newest vault-trash entry for type/key; all entries for the
    key drop. Never overwrites a live vault piece ('exists')."""
    def fn(d):
        entries = [it for it in d.get('trash', [])
                   if it['type'] == ctype and it['key'] == key]
        if not entries:
            return 'not_found'
        if key in d['components'].get(ctype, {}):
            return 'exists'
        latest = max(entries, key=lambda it: it.get('deleted_at', 0))
        d['components'].setdefault(ctype, {})[key] = latest.get('text', '')
        d['trash'] = [it for it in d.get('trash', [])
                      if not (it['type'] == ctype and it['key'] == key)]
        return ''
    return _mutate(fn, {'item': 'piece', 'comp_type': ctype, 'key': key,
                        'action': 'restored'})


def trash_purge() -> tuple:
    """Empty the vault trash. (ok, count) on success, (False, code) else."""
    with _v().lock:
        if _v().key is None:
            return False, 'locked'
        n = len(_v().data.get('trash', []))
        if not n:
            return True, 0
        work = copy.deepcopy(_v().data)
        work['trash'] = []
        prev, _v().data = _v().data, work
        if not _save_locked():
            _v().data = prev
            return False, 'save_failed'
        _touch_locked()
    logger.info(f"[VAULT] purged {n} trashed piece(s)")
    return True, n


def rewrite_piece_refs(ctype, old_key, new_key=None):
    """Repoint (new_key) or strip (None) every vault-preset reference to
    ctype/old_key. UNLOCKED only. Repointing onto a key the list already
    holds just drops the old one (no duplicates). Returns (changed_names,
    code) — code '' | 'locked' | 'save_failed'; no-op saves nothing."""
    with _v().lock:
        if _v().key is None:
            return [], 'locked'
        changed = []
        work = copy.deepcopy(_v().data)
        for name, comps in work['scenario_presets'].items():
            if not isinstance(comps, dict):
                continue
            val = comps.get(ctype)
            if isinstance(val, list):
                if old_key in val:
                    if new_key and new_key not in val:
                        comps[ctype] = [new_key if k == old_key else k for k in val]
                    else:
                        comps[ctype] = [k for k in val if k != old_key]
                    changed.append(name)
            elif val == old_key:
                comps[ctype] = new_key or ''
                changed.append(name)
        if not changed:
            return [], ''
        prev, _v().data = _v().data, work
        if not _save_locked():
            _v().data = prev
            return [], 'save_failed'
        _touch_locked()
        _reconcile_refs_locked()
    _publish("refs_rewritten")
    return changed, ''


def set_preset(name, preset) -> tuple:
    if not isinstance(name, str) or not name or name.startswith('_') \
            or name in _RESERVED_NAMES:
        return False, 'bad_name'
    if not isinstance(preset, dict) or not all(
            isinstance(v, (str, list, bool)) for v in preset.values()):
        return False, 'bad_value'

    def fn(d):
        if name in d['monoliths']:
            return 'cross_type'
        d['scenario_presets'][name] = {**preset, '_privacy_required': True}
        return ''
    return _mutate(fn, {'item': 'preset', 'name': name, 'action': 'saved'})


def delete_preset(name) -> tuple:
    def fn(d):
        if name not in d['scenario_presets']:
            return 'not_found'
        del d['scenario_presets'][name]
        return ''
    return _mutate(fn, {'item': 'preset', 'name': name, 'action': 'deleted'})


# ── references index (in-use names ONLY — ruling C amendment) ──

def _load_refs_locked():
    if _v().refs_loaded:
        return
    _v().refs_loaded = True
    _v().refs = {}
    _v().piece_salt, _v().piece_hashes, _v().own_hashes = None, set(), None
    if not _v().refs_path.exists():
        return
    try:
        data = json.loads(_v().refs_path.read_text(encoding='utf-8-sig'))
        names = data.get('names', {}) if isinstance(data, dict) else {}
        if isinstance(names, dict):
            _v().refs = {k: v for k, v in names.items()
                     if isinstance(k, str) and isinstance(v, str)}
        salt = data.get('piece_salt') if isinstance(data, dict) else None
        if isinstance(salt, str) and salt:
            _v().piece_salt = salt
            hashes = data.get('piece_refs', [])
            if isinstance(hashes, list):
                _v().piece_hashes = {h for h in hashes if isinstance(h, str)}
            own = data.get('piece_keys')
            if isinstance(own, list):
                _v().own_hashes = {h for h in own if isinstance(h, str)}
    except Exception as e:
        logger.error(f"[VAULT] refs index unreadable — starting empty: {e}")


def _save_refs_locked() -> bool:
    try:
        _v().refs_path.parent.mkdir(parents=True, exist_ok=True)
        out = {"version": 2, "names": _v().refs}
        if _v().piece_salt is not None:
            out["piece_salt"] = _v().piece_salt
            out["piece_refs"] = sorted(_v().piece_hashes)
            if _v().own_hashes is not None:
                out["piece_keys"] = sorted(_v().own_hashes)
        tmp = _v().refs_path.with_suffix('.json.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(out, f, indent=2, ensure_ascii=False)
        replace_with_retry(tmp, _v().refs_path)
        return True
    except Exception as e:
        logger.error(f"[VAULT] refs index save failed: {e}")
        return False


def refs_names() -> dict:
    """{name: kind} of vault names referenced by main-app entities. This is
    the ONLY vault-name surface that exists while locked."""
    with _v().lock:
        _load_refs_locked()
        return dict(_v().refs)


def refs_stamp(name) -> tuple:
    """Record that a main-app entity now references a vault name. Requires
    the vault UNLOCKED (locked names aren't offered anywhere, so a stamp
    while sealed is a bug, not a feature — the index never grows sealed)."""
    with _v().lock:
        if _v().key is None:
            return False, 'locked'
        if name in _v().data['monoliths']:
            kind = 'monolith'
        elif name in _v().data['scenario_presets']:
            kind = 'preset'
        else:
            return False, 'not_in_vault'
        _load_refs_locked()
        if _v().refs.get(name) == kind:
            return True, ''
        _v().refs[name] = kind
        return (True, '') if _save_refs_locked() else (False, 'save_failed')


def refs_drop(name) -> bool:
    """Remove a name from the index (last referrer gone). Works in ANY lock
    state — removal is the one sealed-state mutation allowed. Idempotent."""
    with _v().lock:
        _load_refs_locked()
        if name not in _v().refs:
            return True
        del _v().refs[name]
        return _save_refs_locked()


def refs_reconcile(referenced=None) -> bool:
    """While unlocked: prune index entries no longer in the vault; if the
    caller supplies the current externally-referenced name set, also prune
    names nothing references anymore. Runs on every vault save."""
    with _v().lock:
        if _v().key is None:
            return False
        return _reconcile_refs_locked(referenced)


def _reconcile_refs_locked(referenced=None) -> bool:
    _load_refs_locked()
    valid = set(_v().data['monoliths']) | set(_v().data['scenario_presets'])
    keep = {k: v for k, v in _v().refs.items()
            if k in valid and (referenced is None or k in referenced)}
    # Piece-refs snapshot: salted hashes of the PLAINTEXT piece keys vault
    # presets reference. Regenerated on every save while unlocked, so it is
    # exact-by-construction while locked (a sealed vault can't gain refs).
    # This is the only surface that lets a locked-vault cleanup skip pieces
    # a hidden prompt still needs — nothing readable leaks, only hashes.
    if _v().piece_salt is None:
        _v().piece_salt = os.urandom(16).hex()
    new_hashes = {_hash_piece(_v().piece_salt, t, k) for t, k in _piece_pairs_locked()}
    # The vault's OWN piece keys, hashed the same way: the sealed-key check
    # (sealed_piece). Prompts had one through the names above; pieces had
    # none, so seven writers could plant a plaintext piece under a sealed
    # vault key, and after unlock the plaintext copy won the merge with no
    # vault badge (isolation hunt C2, 2026-11-23).
    new_own = {_hash_piece(_v().piece_salt, t, k)
               for t, entries in _v().data.get('components', {}).items() for k in entries}
    # ...and its prompt names, under the type '_PROMPT' (no piece type): the
    # names index above lists only names something references, so an
    # unreferenced vault prompt had no sealed check at all, and its old ledger
    # rows could not be told apart while locked (isolation hunt F5).
    new_own |= {_hash_piece(_v().piece_salt, _PROMPT, n) for n in valid}
    if keep == _v().refs and new_hashes == _v().piece_hashes and new_own == _v().own_hashes:
        return True
    _v().refs.clear()
    _v().refs.update(keep)
    _v().piece_hashes = new_hashes
    _v().own_hashes = new_own
    return _save_refs_locked()


_PROMPT = 'prompt'      # the type a vault prompt's NAME is hashed under (never a piece type)


def _hash_piece(salt, ctype, key) -> str:
    return hashlib.sha256(f"{salt}:{ctype}/{key}".encode("utf-8")).hexdigest()


def _piece_pairs_locked():
    """(ctype, key) refs from vault presets to pieces OUTSIDE the vault's own
    store. Caller holds _lock, vault unlocked. A key present in both stores
    counts as outside: deleting the plaintext shadow reveals the vault copy,
    but the plaintext copy is what currently resolves."""
    pairs = set()
    vault_pieces = _v().data.get('components', {})
    for comps in _v().data.get('scenario_presets', {}).values():
        if not isinstance(comps, dict):
            continue
        for ctype, val in comps.items():
            if ctype.startswith('_'):
                continue
            keys = val if isinstance(val, list) else ([val] if val else [])
            for k in keys:
                if isinstance(k, str) and k and k not in vault_pieces.get(ctype, {}):
                    pairs.add((ctype, k))
    return pairs


def sealed_piece(ctype, key):
    """Does the LOCKED vault hold a piece under this key? True/False from the
    sidecar's salted hashes (nothing readable is stored: only someone who
    already has the key can ask about it). None = no answer here: the vault
    is unlocked (ask vault_has_piece), or its sidecar predates this index and
    one unlock writes it."""
    with _v().lock:
        if _v().key is not None:
            return None
        _load_refs_locked()
        if _v().piece_salt is None or _v().own_hashes is None:
            return None
        return _hash_piece(_v().piece_salt, ctype, key) in _v().own_hashes


def holds_piece(ctype, key) -> bool:
    """The vault holds a piece under this key, in either lock state. What a
    plaintext writer asks before it takes a key that is not in its own store:
    a plaintext copy under a vault key shadows the vault's piece."""
    return vault_has_piece(ctype, key) or sealed_piece(ctype, key) is True


def sealed_prompt(name):
    """Does the LOCKED vault hold a prompt (monolith or preset) of this name,
    referenced or not? Same answers as sealed_piece."""
    return sealed_piece(_PROMPT, name) if isinstance(name, str) and name else False


def holds_prompt(name) -> bool:
    """The vault holds a prompt of this name, in either lock state."""
    return vault_has_prompt(name) or sealed_prompt(name) is True


def piece_ref_pairs():
    """Actual (ctype, key) plaintext-piece refs from vault presets — UNLOCKED
    only (returns None while locked). Trash reconcile uses this on unlock."""
    with _v().lock:
        if _v().key is None:
            return None
        return sorted(_piece_pairs_locked())


def piece_refs_available() -> bool:
    """Sidecar carries piece-refs data. False = vault predates the index and
    hasn't been unlocked since — locked cleanups must fall back to warning."""
    with _v().lock:
        _load_refs_locked()
        return _v().piece_salt is not None


def piece_vault_referenced(ctype, key):
    """Tri-state, works while LOCKED (consults only salted hashes):
    True/False = sidecar answer; None = no data yet (needs one unlock)."""
    with _v().lock:
        _load_refs_locked()
        if _v().piece_salt is None:
            return None
        return _hash_piece(_v().piece_salt, ctype, key) in _v().piece_hashes


# ── events ──

def _publish(action):
    """Name-free payload on purpose: every open tab receives it, and vault
    names must never ride the bus."""
    try:
        from core.event_bus import publish, Events
        publish(Events.PROMPT_CHANGED, {"name": "", "action": action})
    except Exception:
        pass  # Event bus may not be up during early boot / tests


# ── The old module names ──
# `_key`, `_data`, `_refs_loaded` and the rest were module globals. The vault's
# tests set and read them from outside (about 160 places). They still can: on
# this module each one is now the CURRENT vault's field (the vault whose file
# VAULT_PATH names), so a test that clears `_key` clears that vault's key and
# nothing it sets is quietly ignored. Inside this file nothing uses them.

_OLD_NAMES = {'_lock': 'lock', '_key': 'key', '_salt': 'salt', '_data': 'data', '_timer': 'timer',
              '_defer_timer': 'defer_timer', '_last_activity': 'last_activity', '_refs': 'refs',
              '_refs_loaded': 'refs_loaded', '_piece_salt': 'piece_salt', '_piece_hashes': 'piece_hashes',
              '_own_hashes': 'own_hashes', '_epoch': 'epoch', '_leases': 'leases', '_no_leases': 'no_leases',
              '_sealing': 'sealing', '_pending': 'pending', '_seal_mutex': 'seal_mutex', '_survivors': 'survivors',
              '_sealed_rows_probe': 'sealed_rows_probe'}


def _old_name(field):
    return property(lambda self: getattr(_v(), field), lambda self, value: setattr(_v(), field, value))


class _VaultModule(type(threading)):
    pass


for _name, _field in _OLD_NAMES.items():
    setattr(_VaultModule, _name, _old_name(_field))
del _name, _field


def _install_old_names():
    import sys
    me = sys.modules.get(__name__)
    if me is not None and me.__dict__ is globals():
        me.__class__ = _VaultModule


_install_old_names()
