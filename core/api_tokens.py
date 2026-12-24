"""API tokens for external integrations.

A separate auth surface from the user's password (bcrypt hash in
secret_key) — admins generate named bearer tokens that external apps
(Valheim mod, scripts, integrations) use to call Sapphire's /api/* surface.

Tokens:
- Named (so admins know which integration each one belongs to)
- Stored plain (local-first app; user owns the disk; same posture as credentials.json)
- Shown ONCE at creation time. The frontend reveals it once; after that only
  the name + last4 are visible. Lost token = revoke + recreate.
- Independent of the user's password — surviving a password change is a feature.
- Revocable per-token without touching anything else.

Storage: ~/.config/sapphire/api_tokens.json (alongside credentials.json + secret_key).
"""
import json
import time
import logging
import os
import secrets
import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from core.setup import CONFIG_DIR
from core.settings_manager import _fsync_file, _fsync_dir
from core.fs_utils import replace_with_retry, file_sig, FreshLock, private_temp, sweep_temps

logger = logging.getLogger(__name__)

API_TOKENS_FILE = CONFIG_DIR / 'api_tokens.json'

# Prefix for visual identification in logs / config files. "sk" = "secret key",
# matching the convention many SaaS APIs use (Stripe, OpenAI, etc.).
_TOKEN_PREFIX = "sk_"
_TOKEN_RANDOM_BYTES = 32  # → ~43 url-safe chars after b64encode


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _generate_token() -> str:
    """sk_<43 url-safe random chars>. ~256 bits of entropy."""
    return _TOKEN_PREFIX + secrets.token_urlsafe(_TOKEN_RANDOM_BYTES)


def _last4(token: str) -> str:
    return token[-4:] if len(token) >= 4 else token


def secret_of(record) -> str:
    """A record's secret. A token made since the permissions page (v3 rung 4T)
    keeps it under `key`, an earlier one under `token`. The new name is on
    purpose: an OLDER Sapphire sharing this config folder matches `token` only,
    so it refuses such a key (401) where it would otherwise treat a key the
    person limited as one with no limits. A record never holds an empty or
    null `token` for the same reason (an older reader compares against it)."""
    if not isinstance(record, dict):
        return ''
    value = record.get('key') or record.get('token') or ''
    return value if isinstance(value, str) else ''


class ApiTokensManager:
    """Singleton; matches the shape of credentials_manager."""

    _seen = None          # the file as this manager last read or wrote it (core.fs_utils.file_sig)

    def __init__(self):
        self._tokens: List[dict] = []
        self._unread = ''           # why the file could not be read and nothing is saved over it ('' = it was read)
        self._retry_at = 0.0
        self._load()
        sweep_temps(API_TOKENS_FILE)
        # Taking the lock re-reads the file when another Sapphire under this
        # OS user changed it (core.fs_utils.FreshLock): a token made or
        # revoked over there is known here at the next use, and a save here
        # never writes an old copy over theirs.
        self._lock = FreshLock(self._refresh, lambda: API_TOKENS_FILE.with_suffix('.lock'))

    # ─── Persistence ────────────────────────────────────────────────────────

    def _refresh(self):
        """With the lock just taken: follow the file if it changed on disk.
        One that cannot be read changes nothing here."""
        sig = file_sig(API_TOKENS_FILE)
        if sig is None or (sig == self._seen and not self._unread):
            return                  # a missing file changes nothing here: the next save writes what is loaded
        if sig == self._seen:       # not read yet (a lock, a mount that was away): asked again, not on every use
            if time.monotonic() < self._retry_at:
                return
            self._retry_at = time.monotonic() + 5
        try:
            with open(API_TOKENS_FILE, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
            tokens = (data.get('tokens') or []) if isinstance(data, dict) else data
            if not isinstance(tokens, list):
                raise ValueError("unexpected shape")
        except OSError as e:
            # Could not be READ (held open for a moment by another program, a
            # mount that is away): the file is whole, and it CHANGED. Nothing
            # is saved over it, as at a boot (_load): this went through the
            # damaged-file arm below, and the next token made or revoked here
            # wrote the old table over what the other Sapphire had just done
            # (its new key gone, or its revoke undone). Asked again in 5 s.
            if not self._unread:
                logger.error(f"api_tokens.json changed on disk and cannot be read right now ({e}); keeping the tokens "
                             f"already loaded, and nothing is saved over it until it reads")
            self._unread = f"{type(e).__name__}: {e}"
            self._seen, self._retry_at = sig, time.monotonic() + 5
            return
        except Exception as e:
            # Said once per broken file, and copied aside as a boot does: the
            # next use of a token saves what is loaded over it.
            logger.error(f"api_tokens.json changed on disk and cannot be read ({e}); keeping the tokens already loaded")
            if not self._copy_aside():
                self._unread = f"damaged, and no copy of it could be kept ({e})"
            self._seen = sig
            return
        was, self._unread = self._unread, ''
        self._tokens, self._seen = tokens, sig
        logger.info(f"api_tokens.json {'can be read again' if was else 'was changed by another process'}: "
                    f"{len(tokens)} token(s) re-read")

    def _load(self):
        self._seen = file_sig(API_TOKENS_FILE)      # before the read: a write in between is re-read later
        if not API_TOKENS_FILE.exists():
            self._tokens = []
            return

        try:
            with open(API_TOKENS_FILE, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._tokens = data.get('tokens', []) or []
            elif isinstance(data, list):
                # Earlier shape (if any) was a bare list. Tolerate.
                self._tokens = data
            else:
                logger.error(f"api_tokens.json has unexpected shape; ignoring")
                self._tokens = []
            logger.info(f"Loaded {len(self._tokens)} API token(s) from {API_TOKENS_FILE}")
        except OSError as e:
            # Could not be READ (a scanner's lock, a mount that is away): the file may be whole. Nothing
            # is saved over it: the next token made used to be written as the ONLY token in the file.
            logger.critical(f"api_tokens.json cannot be read ({e}): no API key works until it can, and nothing is saved over it")
            self._unread = f"{type(e).__name__}: {e}"
            self._tokens = []
        except Exception as e:
            logger.critical(f"api_tokens.json corrupted: {e}")
            if not self._copy_aside():
                self._unread = f"damaged, and no copy of it could be kept ({e})"
            self._tokens = []

    def _copy_aside(self):
        """Keep the unreadable file beside the real one (same pattern
        credentials_manager uses)."""
        try:
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            backup = API_TOKENS_FILE.with_suffix(f'.json.corrupt.{ts}')
            shutil.copy2(API_TOKENS_FILE, backup)
            logger.critical(f"Corrupt api_tokens backed up to {backup}")
            return True
        except Exception as backup_err:
            logger.error(f"Could not back up corrupt api_tokens: {backup_err}")
            return False

    def _save(self) -> bool:
        """Atomic write. Same pattern as credentials_manager._save()."""
        with self._lock:
            if self._unread:
                logger.error(f"api_tokens.json could not be read ({self._unread}), so nothing is saved over it. "
                             f"It is looked at again every few seconds, by itself.")
                return False
            try:
                # The file's OWN parent, not the import-time CONFIG_DIR: a
                # test that patches API_TOKENS_FILE alone must not mkdir
                # the real config dir (order-dependent PermissionError).
                API_TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
                # this process's own temp name, and the mark of what THIS save
                # wrote: both as in credentials_manager._save()
                payload = {"version": 1, "tokens": self._tokens}
                tmp_path, f = private_temp(API_TOKENS_FILE)
                with f:
                    json.dump(payload, f, indent=2)
                    _fsync_file(f)
                if sys.platform != 'win32':
                    os.chmod(tmp_path, 0o600)
                wrote = file_sig(tmp_path)
                replace_with_retry(tmp_path, API_TOKENS_FILE)
                self._seen = wrote
                _fsync_dir(API_TOKENS_FILE.parent)
                return True
            except Exception as e:
                logger.error(f"Failed to save api_tokens.json: {e}")
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
                return False

    # ─── Public API ─────────────────────────────────────────────────────────

    def create(self, name: str, persona: str = None, permissions=None) -> dict:
        """Create a new token. Returns the full record INCLUDING the plaintext
        secret (read it with secret_of) — this is the ONLY moment it is exposed
        by the manager. Subsequent reads use list_safe() which masks it.

        permissions: the ticks it carries (core/token_perms.py). None or empty
        = it reads, and nothing more.

        persona: the persona this token speaks as at the MCP door (its voice,
        its memory scope — core/mcp_persona.py). None for a plain token. The
        caller checks the persona exists; it is fixed for the token's life."""
        name = (name or "").strip()
        if not name:
            raise ValueError("Token name required")
        if len(name) > 64:
            raise ValueError("Token name too long (max 64 chars)")
        persona = (persona or "").strip() or None

        with self._lock:
            if any(t.get('name') == name for t in self._tokens):
                raise ValueError(f"Token name '{name}' already in use")

            from core import token_perms
            from core import acting
            if persona and permissions is None:
                permissions = token_perms.PERSONA_FIRST     # what a persona key is for; the person ticks more
            # Whose token it is: whoever mints it (the route is browser-only).
            # Nothing is written for the one person (acting.stamp).
            entry = acting.stamped({
                "id": str(uuid.uuid4()),
                "name": name,
                "key": _generate_token(),               # not `token`: see secret_of
                "persona": persona,
                "permissions": token_perms.clean(permissions),
                "created_at": _now_iso(),
                "last_used_at": None,
            })
            if persona:
                entry[token_perms.DOOR_TICKS] = True        # its ticks are exactly what is written (token_perms.held)
            self._tokens.append(entry)
            if not self._save():
                # Roll back in-memory state to keep parity with disk
                self._tokens.remove(entry)
                raise RuntimeError("Failed to persist new API token")
            logger.info(f"API token '{name}' created (id={entry['id'][:8]})")
            return entry

    @staticmethod
    def _theirs(t) -> bool:
        """Is this key the acting person's? A key has had an owner since rung
        4-8 and the page never asked: everyone saw everyone's keys and could
        revoke or re-tick them (hunt, v3 rung 4). The house (nobody acting)
        sees every key: the checks at the door, the notices at boot."""
        from core import acting
        me = acting.person()
        return me is None or acting.token_owner(t) == me

    def revoke(self, token_id: str) -> bool:
        """Revoke by ID. Returns True if found and removed. Another person's
        key is not found."""
        with self._lock:
            for i, t in enumerate(self._tokens):
                if t.get('id') == token_id and self._theirs(t):
                    name = t.get('name', '?')
                    del self._tokens[i]
                    if not self._save():
                        # Re-insert on save failure so disk and memory match
                        self._tokens.insert(i, t)
                        raise RuntimeError("Failed to persist revocation")
                    logger.info(f"API token '{name}' revoked (id={token_id[:8]})")
                    return True
        return False

    def set_permissions(self, token_id: str, permissions) -> Optional[dict]:
        """Set the ticks a token carries. Returns its masked row, or None when
        there is no such token. A token from before the page keeps its secret
        under `token`; the first time its permissions are SET it moves under
        `key`, so an older Sapphire sharing this folder stops honouring a key
        the person has just limited."""
        from core import token_perms
        with self._lock:
            for t in self._tokens:
                if t.get('id') == token_id and self._theirs(t):
                    before = dict(t)
                    t['permissions'] = token_perms.clean(permissions)
                    if t.get('persona'):
                        t[token_perms.DOOR_TICKS] = True    # set by the person: from now on exactly these
                    if t.get('token') and not t.get('key'):
                        t['key'] = t.pop('token')
                    if not self._save():
                        t.clear()
                        t.update(before)
                        raise RuntimeError("Failed to persist the token's permissions")
                    logger.info(f"API token '{t.get('name', '?')}' permissions set: {t['permissions'] or 'read only'}")
                    return self._row(t)
        return None

    def get(self, token_id: str) -> Optional[dict]:
        """The live record with this id, or None (revoked)."""
        with self._lock:
            return next((t for t in self._tokens if t.get('id') == token_id), None)

    def repoint_persona(self, old: str, new: Optional[str]) -> List[str]:
        """Persona rename (new) or delete (None) upkeep — the persona is
        "fixed for the token's life" by NAME, so a rename silently stripped
        the key's voice and memory tools, and a delete left the name for the
        next persona to take over, memory scope and all (hunt 2026-11-08).
        Returns the touched token names."""
        with self._lock:
            # the acting person's keys: a persona is a name in ONE person's layer,
            # and another person's keys point at THEIR persona of that name
            hit = [t for t in self._tokens if t.get('persona') == old and self._theirs(t)]
            if not hit:
                return []
            before = [dict(t) for t in hit]
            for t in hit:
                t['persona'] = new or None
                if not new:
                    # The persona is gone and the key is a plain one now, good
                    # on every route. What it was ticked for was ticked for a
                    # key walled to the MCP door: it keeps none of it.
                    t['permissions'] = []
                    if t.get('token') and not t.get('key'):
                        t['key'] = t.pop('token')           # as set_permissions does: see secret_of
            if not self._save():
                for t, was in zip(hit, before):
                    t.clear()
                    t.update(was)
                raise RuntimeError("Failed to persist token persona change")
        return [t.get('name', '?') for t in hit]

    def verify(self, candidate_token: str) -> Optional[dict]:
        """Constant-time check across all tokens. Returns the record (with the
        plaintext token field included — caller must not log it) or None.

        Side effect: on a successful verify, updates last_used_at and persists.
        Atomic write, ~few ms — fine for typical auth rate. If you need to
        verify without the side-effect, use known()."""
        if not candidate_token:
            return None

        with self._lock:
            matched = None
            for t in self._tokens:
                if secrets.compare_digest(candidate_token, secret_of(t)):
                    matched = t
                    break
            if matched is None:
                return None

            # Update last_used_at + persist. Best-effort: if persistence fails,
            # we still return the match (auth shouldn't fail because the disk
            # is full). Log + carry on.
            matched['last_used_at'] = _now_iso()
            self._save()  # ignore return; auth is the primary concern
            return matched

    def known(self, candidate_token: str) -> Optional[dict]:
        """The record for a real token, or None. Same constant-time match as
        verify(), with no last_used write: for a caller that only asks whether
        the token exists, ahead of the route's own verify()."""
        if not candidate_token:
            return None
        with self._lock:
            for t in self._tokens:
                if secrets.compare_digest(candidate_token, secret_of(t)):
                    return t
        return None

    def persona_of(self, candidate_token: str) -> Optional[str]:
        """The persona a token speaks as, or None (no such token, or a plain
        one). Same constant-time match as verify(), with no last_used write:
        the caller has already been through verify()."""
        if not candidate_token:
            return None
        with self._lock:
            for t in self._tokens:
                if secrets.compare_digest(candidate_token, secret_of(t)):
                    return t.get('persona') or None
        return None

    @staticmethod
    def _row(t) -> dict:
        from core import token_perms
        return {
            "id": t["id"],
            "name": t["name"],
            "persona": t.get("persona"),
            "last4": _last4(secret_of(t)),
            "created_at": t.get("created_at"),
            "last_used_at": t.get("last_used_at"),
            # the ticks in force, and whether they were ever set for this key
            "permissions": [p for p in token_perms.TICK_IDS if p in token_perms.held(t)],
            # a persona key: were its ticks set since the MCP door asks for them (else it holds the first ones)
            "permissions_set": bool(t.get(token_perms.DOOR_TICKS)) if t.get("persona") else t.get("permissions") is not None,
        }

    def list_safe(self) -> List[dict]:
        """List tokens with the secret MASKED. For UI display: the acting
        person's keys (every key for the house)."""
        with self._lock:
            return [self._row(t) for t in self._tokens if self._theirs(t)]

    def count(self) -> int:
        with self._lock:
            return len(self._tokens)

    def unasked_persona_count(self) -> int:
        """Persona keys from before the MCP door asked for ticks: each holds
        the first ones (token_perms.PERSONA_FIRST) until the person sets its own."""
        from core import token_perms
        with self._lock:
            return sum(1 for t in self._tokens if t.get('persona') and not t.get(token_perms.DOOR_TICKS))

    def unset_count(self) -> int:
        """Plain keys whose permissions were never set: made before the page."""
        with self._lock:
            return sum(1 for t in self._tokens if not t.get('persona') and t.get('permissions') is None)


# Module-level singleton — same pattern as credentials_manager.credentials
api_tokens = ApiTokensManager()
