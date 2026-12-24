# core/credentials_manager.py
r"""
Credentials Manager - Secure storage for API keys and secrets

Stores credentials in platform-appropriate config directory:
- Linux: ~/.config/sapphire/credentials.json
- macOS: ~/Library/Application Support/Sapphire/credentials.json
- Windows: %APPDATA%\Sapphire\credentials.json

This keeps credentials OUT of the project directory and backups.
"""

import copy
import json
import os
import sys
import hashlib
import base64
import getpass
import logging
import re
import secrets
import socket
import threading
import time
from pathlib import Path
from typing import Optional
from core.setup import CONFIG_DIR, SOCKS_CONFIG_FILE, CLAUDE_API_KEY_FILE
from core.settings_manager import _fsync_file, _fsync_dir
from core.fs_utils import replace_with_retry, file_sig, FreshLock, private_temp, sweep_temps, read_json_waiting
from core import acting, paths

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:
    Fernet = None
    InvalidToken = Exception


UNREADABLE = '(stored, but it cannot be read on this computer)'     # in a download, in place of such a value


class DecryptionError(Exception):
    """Raised by `_unscramble_strict` when an encrypted credential field
    can't be decrypted. Signals 'this value exists on disk and is encrypted
    but we can't read it right now' — distinct from 'this value is empty
    or absent'. Routes that read-existing-then-save MUST distinguish these
    because saving an empty value back through the encrypt path commits
    real data loss (`refresh_token` / `app_password` permanently gone after
    a routine field edit). Day-ruiner scout 2026-05-07 #C.
    """
    pass

logger = logging.getLogger(__name__)

CREDENTIALS_FILE = CONFIG_DIR / 'credentials.json'
SCRAMBLE_SALT_FILE = CONFIG_DIR / '.scramble_salt'
SCRAMBLE_IDENTITY_FILE = CONFIG_DIR / '.scramble_identity'


def _pinned_identity(live: str) -> str:
    """Docker only: the identity the scramble key was FIRST made with, kept
    beside the salt. A container's hostname is its id and is new on every
    recreate, so a key made from the live hostname lost every scrambled secret
    at each `pull && up -d` (design hunt 2026-11-29). Pinning the live value
    on first sight keeps whatever this container can still read readable."""
    try:
        pinned = SCRAMBLE_IDENTITY_FILE.read_text(encoding='utf-8').strip()
        if pinned:
            return pinned
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:          # ValueError: not text (a damaged file)
        logger.error(f"Scramble identity unreadable, using the live hostname: {e}")
        return live
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        SCRAMBLE_IDENTITY_FILE.write_text(live, encoding='utf-8')
        if sys.platform != 'win32':
            os.chmod(SCRAMBLE_IDENTITY_FILE, 0o600)
        logger.info("Pinned the scramble identity beside the salt")
    except OSError as e:
        logger.error(f"Could not pin the scramble identity: {e}")
    return live

_salt_lock = threading.Lock()
_BYTES = getattr(os, 'O_BINARY', 0)      # Windows: without it a descriptor writes every 0x0A as two bytes


def _read_salt() -> bytes:
    """The salt as the file holds it. Whatever is there is the salt, even
    nothing at all: every secret already stored was scrambled with exactly
    those bytes. One shorter than a salt is ever made is given a moment
    first: on a folder that cannot hard-link, its maker may be between naming
    the file and filling it."""
    salt = SCRAMBLE_SALT_FILE.read_bytes()
    for _ in range(5):
        if len(salt) >= 32:
            break
        time.sleep(0.02)
        salt = SCRAMBLE_SALT_FILE.read_bytes()
    return salt


def _salt() -> bytes:
    """The scramble salt, made on first use and never made twice. Every
    manager in this process and every Sapphire under this OS user has to end
    up with the SAME one: a second salt written over the first leaves
    everything scrambled with the first unreadable at the next start. It used
    to be "not there? write it", and two first uses at one moment could both
    write. Now the bytes are whole under a temp name before a hard link gives
    them the real one, and a link never overwrites (as core/person.py mints
    its id): of two makers exactly one wins and the other takes the winner's.
    A salt that is there is only ever read."""
    with _salt_lock:
        try:
            return _read_salt()
        except FileNotFoundError:
            pass
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        salt = os.urandom(32)
        tmp = SCRAMBLE_SALT_FILE.with_name(f'{SCRAMBLE_SALT_FILE.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp')
        new = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BYTES
        try:
            with os.fdopen(os.open(tmp, new, 0o600), 'wb') as f:
                f.write(salt)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, SCRAMBLE_SALT_FILE)
            except FileExistsError:
                return _read_salt()                  # another Sapphire made it first: theirs is the salt
            except OSError:
                # A folder that cannot hard-link: make the name itself, still
                # never over another's. (A reader can meet it empty for an
                # instant: _read_salt waits for that.)
                try:
                    fd = os.open(SCRAMBLE_SALT_FILE, new, 0o600)
                except FileExistsError:
                    return _read_salt()
                with os.fdopen(fd, 'wb') as f:
                    f.write(salt)
                    f.flush()
                    os.fsync(f.fileno())
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        logger.info("Created scramble salt file")
        return salt


# Schema for credentials.json
DEFAULT_CREDENTIALS = {
    "llm": {
        "claude": {"api_key": ""},
        "fireworks": {"api_key": ""},
        "openai": {"api_key": ""},
        "other": {"api_key": ""},
        "grok": {"api_key": ""},
        "featherless": {"api_key": ""},
        "gemini": {"api_key": ""}
    },
    "socks": {
        "username": "",
        "password": ""
    },
    "homeassistant": {
        "token": ""
    },
    "email_accounts": {},
    "bitcoin_wallets": {},
    "gcal_accounts": {},
    "github_accounts": {},
    "twilio_accounts": {},
    "discord_accounts": {},
    "plugin_accounts": {},
    "ssh": {
        "servers": []
    },
    "services": {
        "stt_fireworks": {"api_key": ""},
        "tts_elevenlabs": {"api_key": ""},
        "embedding": {"api_key": ""},
        "decision": {"api_key": ""}
    }
}

# Core provider env vars (static fallback — custom providers use api_key_env from config)
PROVIDER_ENV_VARS = {
    'claude': 'ANTHROPIC_API_KEY',
    'openai': 'OPENAI_API_KEY',
    'gemini': 'GOOGLE_API_KEY',
}


def _get_env_var_for_provider(provider: str) -> str:
    """Get env var name for a provider — checks static map, then provider config."""
    if provider in PROVIDER_ENV_VARS:
        return PROVIDER_ENV_VARS[provider]
    # Check custom provider config for api_key_env
    try:
        from core.settings_manager import settings
        custom = settings.get('LLM_CUSTOM_PROVIDERS', {})
        config = custom.get(provider, {})
        return config.get('api_key_env', '')
    except ImportError:
        return ''


class _KeptFile:
    """The file of what each data folder's plugins and tasks keep (the section
    "What a data folder's plugins keep" of the manager below): `credentials
    .kept.json`, BESIDE the credentials file and not inside it.

    Why a file of its own: every Sapphire before 2.18 reads credentials.json
    once, at its start, and writes its whole copy back at every save. One of
    them running beside this one under the same OS user wrote the file back
    without what was kept in it, and the plain copies those secrets replaced
    were already gone from user/ (hunt 2026-12-13). No older Sapphire opens
    this file.

        {"v": 1,
         "folders": {<key>: {"settings": .., "accounts": .., "tasks": ..}},     every leaf "enc:..."
         "homes":   {<key>: {"person": <id>, "at": <its user/ folder>, "since": <when>}}}

    Followed the way the credentials file is: every change is made under
    `lock` (an OS lock, and a re-read when another Sapphire changed the file),
    a reader looks at the file's signature first, and a file that cannot be
    read is never written over."""

    def __init__(self, beside):
        self._beside = beside             # a call: the credentials file is looked up at each use (a test moves it)
        self._held = self._seen = self._from = None
        self.error = None                 # why the file can't be read; while set, every save is refused
        self._retry_at = 0.0              # it is there and could not be OPENED: looked at again after this (monotonic)
        self.lock = FreshLock(self._refresh, lambda: self.path.with_suffix('.lock'))

    @property
    def path(self) -> Path:
        base = self._beside()
        return base.with_name(base.stem + '.kept.json')

    def table(self) -> dict:
        """The table, after a look at the file: one stat per read."""
        path = self.path
        if self._held is None or path != self._from:
            with self.lock:
                pass
        elif not self._retry_at or time.monotonic() >= self._retry_at:
            sig = file_sig(path)
            if (sig != self._seen) if sig is not None else bool(self.error):
                with self.lock:
                    pass
        return self._held

    def _refresh(self):
        """With the lock just taken: follow the file. Each version of it is
        looked at once, whatever comes of the look."""
        path = self.path
        fresh = self._held is None or path != self._from
        if fresh:
            self._held, self.error, self._from, self._seen = {'v': 1, 'folders': {}, 'homes': {}}, None, path, None
            sweep_temps(path)
        elif self._retry_at and time.monotonic() < self._retry_at:
            return                        # held open a moment ago: not asked on every read
        sig = file_sig(path)
        if sig is None:
            if self.error:                # the unreadable file was moved away: begin again
                self._held, self.error, self._seen = {'v': 1, 'folders': {}, 'homes': {}}, None, None
            self._retry_at = 0.0
            return                        # none yet (the first value kept makes it), or gone for the moment a save takes
        if sig == self._seen:
            return
        try:
            loaded = read_json_waiting(path)
            if not isinstance(loaded, dict) or not isinstance(loaded.setdefault('folders', {}), dict) \
                    or not isinstance(loaded.setdefault('homes', {}), dict):
                raise ValueError("it is not the table it should be")
        except FileNotFoundError:
            return
        except OSError as e:
            # THERE, and it cannot be opened (a scanner's hold, a disk that is away): it may be whole.
            # Not "seen": it is looked at again in a few seconds, by itself. Until then nothing is
            # saved, because what is held is not what the file holds.
            self._retry_at = time.monotonic() + 5.0
            if not self.error:
                logger.error(f"The kept secrets file can't be opened right now ({e}); it is tried again")
            self.error = (f"The keys and passwords your plugins and tasks keep ({path}) can't be opened right now "
                          f"({e}). The file may be whole: Sapphire tries again by herself and saves nothing over it.")
            return
        except Exception as e:
            self._seen, self._retry_at = sig, 0.0
            self._unreadable(path, e)
            return
        if self.error:
            logger.info("[CREDENTIALS] the kept secrets can be read again: saves are allowed again")
        self._held, self.error, self._seen, self._retry_at = loaded, None, sig, 0.0

    def _unreadable(self, path, e):
        """Never written over. She keeps what was read before (or runs with
        none of them), and refuses every save until the file reads again or
        is moved away."""
        logger.critical(f"The kept secrets file can't be read: {e}")
        aside = ''
        try:
            from datetime import datetime
            import shutil
            aside = path.with_suffix(f".json.corrupt.{datetime.now().strftime('%Y%m%d_%H%M%S')}")
            shutil.copy2(path, aside)
        except Exception as copy_err:
            logger.error(f"Could not copy the unreadable kept secrets: {copy_err}")
            aside = ''
        self.error = (f"The keys and passwords your plugins and tasks keep ({path}) can't be read ({e}). Sapphire "
                      "won't save over the file. Fix it (she reads it again by herself), or move it away and enter "
                      "them again" + (f" (a copy is kept at {aside})." if aside else "."))

    def save(self) -> bool:
        """The table to its file; the caller holds `lock`. True when it is on disk."""
        if self.error:
            logger.error("[CREDENTIALS] kept secrets not saved: their file is unreadable - fix it or move it away")
            return False
        path, tmp = self.path, None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp, f = private_temp(path)       # made 0600, under a name no other writer has
            with f:
                json.dump(self._held, f, indent=2)
                _fsync_file(f)
            wrote = file_sig(tmp)             # what THIS save wrote: a rename keeps time, size and inode
            replace_with_retry(tmp, path)
            self._seen, self._from = wrote, path
            _fsync_dir(path.parent)
            return True
        except Exception as e:
            logger.error(f"Failed to save the kept secrets to {path}: {e}")
            try:
                if tmp is not None:
                    tmp.unlink()
            except Exception:
                pass
            return False

    def put_back(self, table):
        """A save failed: what was held before the change is held again."""
        self._held = table


class CredentialsManager:
    """One credentials file and everything in it. The first person's is
    CREDENTIALS_FILE and is the module's `credentials`; each later person has
    a manager of their own on a file beside it (`of`, at the end of this
    module). Every manager scrambles with the same key: the salt and the
    machine identity are the OS user's, not a person's."""

    corrupt_error = None     # why the file can't be read; while set, every save is refused

    _seen = None             # the file as this manager last read or wrote it (core.fs_utils.file_sig)
    _retry_at = 0.0          # it is there and could not be OPENED: looked at again after this (monotonic)
    _held = None             # the table itself; everything reads it as self._credentials

    @property
    def _credentials(self):
        """The table, after a look at the file. Readers take no lock, and
        without this look a reader kept answering from a copy another Sapphire
        had since replaced: a route that read an account, changed one field
        and saved it put the other install's new password back to the old
        one. One stat per read. The re-read itself is the lock's: taking it
        from outside is what follows the file."""
        if self._held is not None and (not self._retry_at or time.monotonic() >= self._retry_at):
            sig = file_sig(self._path)
            if sig is not None and sig != self._seen:
                with self._lock:
                    pass
        return self._held

    @_credentials.setter
    def _credentials(self, table):
        self._held = table

    def __init__(self, path=None, migrate=True):
        """`path`: this manager's file; none given is the first person's.
        `migrate=False` is for a later person's file: nothing is carried into
        it from the house's old key files or from settings.json (those are the
        first person's keys), and no file is written until there is something
        to save."""
        self._own_path = Path(path) if path else None
        self._migrate = migrate
        self._credentials = None
        self._scramble_key = None
        self._kept = _KeptFile(lambda: self._path)      # what the data folders' plugins keep: a file of its own
        self._arrived = set()                           # (the kept file, a folder's key): settled in this process
        # Every change here is made under this lock. Taking it re-reads the
        # file when another Sapphire under this OS user changed it, and holds
        # an OS lock for the change (core.fs_utils.FreshLock): a save never
        # writes an old copy over what the other one saved.
        self._lock = FreshLock(self._refresh, lambda: self._path.with_suffix('.lock'))
        with self._lock:
            self._load()
            sweep_temps(self._path)

    @property
    def _path(self) -> Path:
        """This manager's file. The first person's is looked up at each use,
        never kept: CREDENTIALS_FILE is what a test points somewhere else."""
        return self._own_path or CREDENTIALS_FILE

    def _refresh(self):
        """With the lock just taken: follow the file if it changed on disk.
        Not during the first load. Each version of the file is looked at ONCE
        (`_seen` is set whatever comes of it): a reader comes through here on
        every read, and a file that kept failing was opened, parsed and logged
        on every one of them.
        This never goes through _load(): a file that is gone for the moment an
        editor takes to replace it is not a first run (that branch writes an
        empty file), and the migrations there take the settings lock."""
        if self._held is None or (self._retry_at and time.monotonic() < self._retry_at):
            return
        sig = file_sig(self._path)
        if sig is None or sig == self._seen:
            return
        try:
            loaded = read_json_waiting(self._path)
            if not isinstance(loaded, dict):
                raise ValueError("the file is not a JSON object")
        except FileNotFoundError:
            return                   # it was there a moment ago: the next look finds what replaced it
        except OSError as e:
            # THERE, and it cannot be opened (a scanner's hold, a disk that is away): it may be whole.
            # Not "seen": looked at again in a few seconds. Said once; saves are refused meanwhile.
            self._retry_at = time.monotonic() + 5.0
            if not self.corrupt_error:
                self._unreadable(e)
            return
        except Exception as e:
            self._retry_at = 0.0
            self._seen = sig
            self._unreadable(e)      # copied aside, saves refused; she keeps what she had
            return
        try:
            self._fill_schema(loaded)    # in memory, and BEFORE a reader can see it; the change about to be made saves it
        except Exception as e:           # readable, with a section of the wrong shape: as a boot takes it
            logger.error(f"Credentials re-read, but the schema pass failed (file left as it is): {e}")
        was_unreadable = self.corrupt_error
        self._held, self._seen, self.corrupt_error, self._retry_at = loaded, sig, None, 0.0
        logger.info("[CREDENTIALS] the file was changed by another process: re-read"
                    + (" (it can be read again: saves are allowed again)" if was_unreadable else ""))
    
    def _load(self):
        """Load credentials from file, migrating legacy files if needed."""
        path = self._path
        logger.info(f"Loading credentials, checking {path}")
        self._seen = file_sig(path)     # before the read: a write in between is re-read later

        if path.exists():
            try:
                # utf-8-sig: a BOM from a Notepad edit must not make every key unreadable
                loaded = read_json_waiting(path)
                if not isinstance(loaded, dict):
                    raise ValueError("the file is not a JSON object")
            except Exception as e:
                self._unreadable(e)
                if isinstance(e, OSError) and not isinstance(e, FileNotFoundError):
                    # it could not be OPENED: it may be whole. Not "seen", so it is read again by itself
                    self._seen, self._retry_at = None, time.monotonic() + 5.0
                return
            self._credentials = loaded
            self.corrupt_error = None
            try:
                self._ensure_schema()      # fills what a newer version expects
            except Exception as e:
                logger.error(f"Credentials loaded, but the schema pass failed (file left as it is): {e}")
            logger.info(f"Loaded credentials from {path}")
        elif not self._migrate:
            self._credentials = self._deep_copy(DEFAULT_CREDENTIALS)     # in memory: the first save makes the file
        else:
            logger.info(f"Credentials file does not exist, creating with defaults")
            self._credentials = self._deep_copy(DEFAULT_CREDENTIALS)
            self._migrate_legacy()
            if not self._save():
                logger.warning("Could not save initial credentials file - will operate in memory only")
    
    def _unreadable(self, e):
        """Never written over: the file is the person's keys. She keeps what
        was loaded before (a re-read), or runs with none (boot), and refuses
        every save until the file can be read again or start_fresh()."""
        logger.critical(f"Credentials file can't be read: {e}")
        backup = ''
        try:
            from datetime import datetime
            import shutil
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            backup = self._path.with_suffix(f'.json.corrupt.{timestamp}')
            shutil.copy2(self._path, backup)
            logger.critical(f"Unreadable credentials copied to {backup}")
        except Exception as backup_err:
            logger.error(f"Could not copy the unreadable credentials: {backup_err}")
        kept = self._held is not None
        if not kept:
            self._held = self._deep_copy(DEFAULT_CREDENTIALS)
        self.corrupt_error = (
            f"Your saved keys and passwords ({self._path}) can't be read ({e}). Sapphire is "
            + ("keeping the ones she already had" if kept else "running without them")
            + " and won't save over the file. Fix the file (she reads it again by herself), or start fresh"
            + (f" (a copy is kept at {backup})." if backup else "."))

    def unreadable(self) -> Optional[str]:
        """Why the credentials file cannot be read, after a look at it (None:
        it reads). A file that was only held open reads again by itself, and
        asking here is what notices."""
        _ = self._credentials
        return self.corrupt_error

    def start_fresh(self) -> str:
        """The repair for an unreadable file: begin again with no saved keys.
        The unreadable file was already copied aside by _load(). Only while
        the file IS unreadable: the button that calls this stays on its
        notification after the file was fixed by hand, and a late click must
        not empty a file that reads (taking the lock has just re-read it)."""
        with self._lock:
            if not self.corrupt_error:
                return "Your saved keys can be read again. Nothing was changed."
            # Looked at again NOW. "Can't be read" is also a scanner's lock or a disk that was not there
            # for a moment at start: the file is then whole, an unchanged file is not looked at twice by
            # itself, and this button used to write an empty store over every key in it.
            try:
                with open(self._path, 'r', encoding='utf-8-sig') as f:
                    loaded = json.load(f)
            except FileNotFoundError:
                loaded = None                   # gone: nothing to lose by starting fresh
            except OSError as e:
                raise RuntimeError(f"The file still cannot be READ ({e}). That is not a damaged file: it may be whole. "
                                   f"It was not replaced. Close whatever holds it open, or check the disk, and try again.")
            except ValueError:
                loaded = False                  # read whole, and it does not parse: damaged
            if isinstance(loaded, dict):
                self._credentials, self._seen, self.corrupt_error, self._retry_at = loaded, file_sig(self._path), None, 0.0
                try:
                    self._ensure_schema()
                except Exception as e:
                    logger.error(f"Credentials read again, but the schema pass failed (file left as it is): {e}")
                return "Your saved keys can be read again, and were. Nothing was changed."
            kept = ''
            if loaded is not None:              # damaged (or not an object): never replaced without a copy of it
                try:
                    from datetime import datetime
                    import shutil
                    copy = self._path.with_suffix(f".json.corrupt.{datetime.now().strftime('%Y%m%d_%H%M%S')}")
                    shutil.copy2(self._path, copy)
                    kept = copy.name
                except Exception as e:
                    raise RuntimeError(f"No copy of the damaged file could be kept ({e}), so it was not replaced.")
            self.corrupt_error, self._retry_at = None, 0.0
            self._credentials = self._deep_copy(DEFAULT_CREDENTIALS)
            if not self._save():
                raise RuntimeError("could not write a fresh credentials file")
        return ("Started fresh." + (f" Your old file is kept beside it as {kept}." if kept else " There was no old file."))

    def _deep_copy(self, d: dict) -> dict:
        """Deep copy a nested dict."""
        return json.loads(json.dumps(d))
    
    def _fill_schema(self, table=None) -> bool:
        """Every section this version expects, added in memory (to `table`,
        or to the one held). True when something was added."""
        c = self._held if table is None else table
        changed = False
        for section, defaults in DEFAULT_CREDENTIALS.items():
            if section not in c:
                c[section] = self._deep_copy(defaults)
                changed = True
            elif isinstance(defaults, dict):
                for key, val in defaults.items():
                    if key not in c[section]:
                        c[section][key] = self._deep_copy(val) if isinstance(val, dict) else val
                        changed = True
        # Migrate old single "email" key -> "email_accounts"
        if "email" in c and "email_accounts" not in c:
            old = c.pop("email")
            c["email_accounts"] = {}
            if old.get("address"):
                c["email_accounts"]["default"] = old
                logger.info("Migrated single email credentials to email_accounts['default']")
            changed = True
        elif "email" in c:
            old = c.pop("email")
            if old.get("address") and "default" not in c["email_accounts"]:
                c["email_accounts"]["default"] = old
                logger.info("Migrated single email credentials to email_accounts['default']")
            changed = True
        return changed

    def _ensure_schema(self):
        """Ensure all expected keys exist in loaded credentials."""
        if self._fill_schema():
            if not self._save():
                logger.warning("Schema update could not be saved to disk")
        # Always sweep stale api_keys from settings.json into credentials
        # (the first person's file only: settings.json's keys are theirs)
        if self._migrate:
            self._migrate_settings_api_keys()
            self._migrate_service_api_keys()

    def _migrate_legacy(self):
        """Migrate from legacy credential files."""
        migrated = False
        
        # Migrate SOCKS credentials from socks_config file
        if SOCKS_CONFIG_FILE.exists():
            try:
                lines = SOCKS_CONFIG_FILE.read_text(encoding='utf-8-sig').splitlines()
                if len(lines) >= 2:
                    username = self._parse_legacy_line(lines[0])
                    password = self._parse_legacy_line(lines[1])
                    if username and password:
                        self._credentials['socks']['username'] = username
                        self._credentials['socks']['password'] = password
                        logger.info(f"Migrated SOCKS credentials from {SOCKS_CONFIG_FILE}")
                        migrated = True
            except Exception as e:
                logger.warning(f"Failed to migrate socks_config: {e}")
        
        # Migrate Claude API key from dedicated file
        if CLAUDE_API_KEY_FILE.exists():
            try:
                # utf-8-sig: a PowerShell-written key file carries a BOM, and
                # .strip() does NOT remove U+FEFF — the key 401s pointing nowhere.
                api_key = CLAUDE_API_KEY_FILE.read_text(encoding='utf-8-sig').strip()
                if api_key:
                    self._credentials['llm']['claude']['api_key'] = api_key
                    logger.info(f"Migrated Claude API key from {CLAUDE_API_KEY_FILE}")
                    migrated = True
            except Exception as e:
                logger.warning(f"Failed to migrate claude_api_key: {e}")
        
        # Migrate API keys from user/settings.json LLM_PROVIDERS
        self._migrate_settings_api_keys()
        self._migrate_service_api_keys()

        if migrated:
            logger.info("Legacy credential migration complete")
    
    def _migrate_settings_api_keys(self):
        """Migrate api_key fields from user/settings.json to credentials."""
        settings_file = paths.user('settings.json')
        if not settings_file.exists():
            return
        
        try:
            with open(settings_file, 'r', encoding='utf-8-sig') as f:
                user_settings = json.load(f)
            
            # Settings file can be nested (llm.LLM_PROVIDERS) or flat (LLM_PROVIDERS)
            providers = user_settings.get('LLM_PROVIDERS', {})
            if not providers:
                providers = user_settings.get('llm', {}).get('LLM_PROVIDERS', {})
            # Also check LLM_CUSTOM_PROVIDERS
            custom_providers = user_settings.get('LLM_CUSTOM_PROVIDERS', {})
            if not custom_providers:
                custom_providers = user_settings.get('llm', {}).get('LLM_CUSTOM_PROVIDERS', {})
            # Merge both for migration scan
            all_providers = {**providers, **custom_providers}
            migrated_any = False

            for provider_key, prov_config in all_providers.items():
                api_key = prov_config.get('api_key', '').strip()
                if api_key:
                    # Only migrate if we don't already have a key for this provider
                    if not self._credentials.get('llm', {}).get(provider_key, {}).get('api_key'):
                        if 'llm' not in self._credentials:
                            self._credentials['llm'] = {}
                        if provider_key not in self._credentials['llm']:
                            self._credentials['llm'][provider_key] = {}
                        self._credentials['llm'][provider_key]['api_key'] = api_key
                        logger.info(f"Migrated {provider_key} API key from settings.json")
                        migrated_any = True

            # Persist credentials BEFORE blanking settings.json (crash safety)
            if migrated_any:
                if not self._save():
                    logger.error("Failed to save migrated credentials — aborting settings.json cleanup")
                    return

            # Always clear api_key fields from settings.json (even if already in
            # credentials). The settings manager is the file's ONE writer: this
            # used to rewrite it here with no lock, on the temp name save() uses.
            # It strips its own memory too, so the next save cannot write them back.
            if any(prov_config.get('api_key') for prov_config in list(providers.values()) + list(custom_providers.values())
                   if isinstance(prov_config, dict)):
                from core.settings_manager import settings as sm
                if sm.forget_secrets(llm=True):
                    logger.info("Cleared stale API keys from settings.json")

        except Exception as e:
            logger.warning(f"Failed to migrate settings.json API keys: {e}")
    
    # Settings keys that should live in credentials, mapped to services section
    _SERVICE_KEY_MAP = {
        'STT_FIREWORKS_API_KEY': 'stt_fireworks',
        'TTS_ELEVENLABS_API_KEY': 'tts_elevenlabs',
        'EMBEDDING_API_KEY': 'embedding',
        'DECISION_API_KEY': 'decision',
    }

    def _migrate_service_api_keys(self):
        """Migrate standalone API key settings (STT/TTS/Embedding) to credentials."""
        settings_file = paths.user('settings.json')
        if not settings_file.exists():
            return

        try:
            with open(settings_file, 'r', encoding='utf-8-sig') as f:
                user_settings = json.load(f)

            migrated_any = False
            services = self._credentials.setdefault('services', {})

            # Search all nested sections for service API keys
            for settings_key, service_name in self._SERVICE_KEY_MAP.items():
                value = self._find_setting_value(user_settings, settings_key)
                if not value:
                    continue
                svc = services.setdefault(service_name, {})
                if not svc.get('api_key'):
                    svc['api_key'] = value
                    logger.info(f"Migrated {settings_key} to credentials")
                    migrated_any = True

            if migrated_any:
                if not self._save():
                    logger.error("Failed to save migrated service credentials — aborting cleanup")
                    return

            # Clear from settings.json, through its one writer (see above)
            if any(self._find_setting_value(user_settings, k) for k in self._SERVICE_KEY_MAP):
                from core.settings_manager import settings as sm
                if sm.forget_secrets(services=tuple(self._SERVICE_KEY_MAP)):
                    logger.info("Cleared service API keys from settings.json")

        except Exception as e:
            logger.warning(f"Failed to migrate service API keys: {e}")

    @staticmethod
    def _find_setting_value(user_settings: dict, key: str) -> str:
        """Find a setting value in nested or flat settings dict."""
        # Flat
        val = user_settings.get(key, '')
        if val:
            return val.strip() if isinstance(val, str) else ''
        # Nested — search all sections
        for section in user_settings.values():
            if isinstance(section, dict) and key in section:
                val = section[key]
                if val:
                    return val.strip() if isinstance(val, str) else ''
        return ''

    def get_service_api_key(self, service: str) -> str:
        """Get API key for a service (stt_fireworks, tts_elevenlabs, embedding)."""
        services = self._credentials.get('services', {})
        return services.get(service, {}).get('api_key', '').strip()

    def set_service_api_key(self, service: str, api_key: str) -> bool:
        """Set API key for a service."""
        with self._lock:
            try:
                services = self._credentials.setdefault('services', {})
                services.setdefault(service, {})['api_key'] = api_key
                if not self._save():
                    logger.error(f"Failed to persist API key for service '{service}'")
                    return False
                logger.info(f"Set API key for service '{service}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set API key for service '{service}': {e}")
                return False

    def _parse_legacy_line(self, line: str) -> str:
        """Parse legacy config line, stripping key= prefix if present."""
        line = line.strip()
        if '=' in line:
            return line.split('=', 1)[1].strip()
        return line
    
    def _save(self) -> bool:
        """Save credentials to file with restrictive permissions. Returns True on success.
        Uses atomic write (temp + rename) to prevent corruption on crash.
        Thread-safe: acquires _lock to serialize all mutation+save cycles."""
        with self._lock:
            if self.corrupt_error:
                logger.error("[CREDENTIALS] save refused: the credentials file is unreadable - fix it or start fresh")
                return False
            path = self._path
            try:
                path.parent.mkdir(parents=True, exist_ok=True)

                # A temp file of this save's own: two installs that both
                # missed the OS lock wrote ONE credentials.tmp, and a rename
                # could put half a file in place of everyone's keys.
                tmp_path, f = private_temp(path)
                with f:
                    json.dump(self._held, f, indent=2)
                    _fsync_file(f)

                # Set restrictive permissions on Unix (before rename so file is protected)
                if sys.platform != 'win32':
                    os.chmod(tmp_path, 0o600)

                # What THIS save wrote (a rename keeps time, size and inode):
                # a look at the file afterwards could record another process's
                # save as seen, and the next save here would wipe it.
                wrote = file_sig(tmp_path)
                replace_with_retry(tmp_path, path)
                self._seen = wrote
                _fsync_dir(path.parent)

                logger.info(f"Saved credentials to {path}")
                return True
            except Exception as e:
                logger.error(f"Failed to save credentials to {path}: {e}")
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
                return False

    # =========================================================================
    # Backup encryption password — scrambled at rest in credentials.json
    # (~/.config/sapphire), never inside the user/ backup archive.
    # =========================================================================

    def set_backup_password(self, password: str) -> bool:
        """Store (or clear with '') the backup-encryption password."""
        with self._lock:
            try:
                self._credentials['backup_password'] = self._scramble(password) if password else ''
                if not self._save():
                    return False
                logger.info("Backup encryption password " + ("set" if password else "cleared"))
                return True
            except Exception as e:
                logger.error(f"Failed to set backup password: {e}")
                return False

    def get_backup_password(self) -> str:
        """Plaintext backup password (machine-bound unscramble), or '' if unset."""
        raw = (self._credentials or {}).get('backup_password', '')
        return self._unscramble(raw) if raw else ''

    def has_backup_password(self) -> bool:
        return bool((self._credentials or {}).get('backup_password'))

    def backup_password_status(self) -> str:
        """'missing' (none stored), 'unreadable' (stored but won't decrypt — salt
        lost / machine moved), or 'ok'. Lets the UI shout when encryption is on but
        the saved password can no longer be read (silent-plaintext guard)."""
        raw = (self._credentials or {}).get('backup_password', '')
        if not raw:
            return 'missing'
        try:
            self._unscramble_strict(raw)
            return 'ok'
        except Exception:
            return 'unreadable'

    # =========================================================================
    # Remembrance offsite-backup vault — connection lives here (api_key scrambled),
    # never inside user/ backups. Single vault (v1).
    # =========================================================================

    def get_offsite_account(self) -> dict:
        """Vault connection with api_key unscrambled. Empty strings if unset."""
        acct = (self._credentials or {}).get('offsite_account', {})
        return {
            'server_url': acct.get('server_url', ''),
            'tenant_id': acct.get('tenant_id', ''),
            'api_key': self._unscramble(acct.get('api_key', '')),
        }

    def set_offsite_account(self, server_url: str, tenant_id: str, api_key: str = '') -> bool:
        """Store the vault connection; api_key scrambled. An empty api_key keeps the
        existing one (so URL/tenant can be edited without re-entering the secret)."""
        with self._lock:
            try:
                existing = self._credentials.get('offsite_account', {})
                stored_key = existing.get('api_key', '') if not api_key else self._scramble(api_key)
                self._credentials['offsite_account'] = {
                    'server_url': (server_url or '').strip().rstrip('/'),
                    'tenant_id': (tenant_id or '').strip(),
                    'api_key': stored_key,
                }
                if not self._save():
                    return False
                logger.info("Set Remembrance offsite account")
                return True
            except Exception as e:
                logger.error(f"Failed to set offsite account: {e}")
                return False

    def has_offsite_account(self) -> bool:
        acct = (self._credentials or {}).get('offsite_account', {})
        return bool(acct.get('server_url') and acct.get('tenant_id') and acct.get('api_key'))

    # =========================================================================
    # Scramble (reversible encryption for sensitive fields)
    # =========================================================================

    def _get_scramble_key(self) -> bytes:
        """Derive Fernet key from salt + machine identity. Cached after first call."""
        if self._scramble_key:
            return self._scramble_key

        if Fernet is None:
            raise RuntimeError("cryptography package not installed — cannot scramble")

        self._scramble_key = self._key_from(_salt())
        return self._scramble_key

    @staticmethod
    def _key_from(salt: bytes) -> bytes:
        """The Fernet key for a salt and this machine's identity."""
        # Machine identity: hostname + OS username. In Docker the hostname is
        # the container id, so the first one seen is pinned beside the salt.
        identity = f"{socket.gethostname()}:{getpass.getuser()}"
        # (The managed image is a container too and sets only SAPPHIRE_MANAGED.)
        if os.environ.get('SAPPHIRE_DOCKER') or os.environ.get('SAPPHIRE_MANAGED'):
            identity = _pinned_identity(identity)
        derived = hashlib.pbkdf2_hmac('sha256', identity.encode(), salt, 100_000)
        return base64.urlsafe_b64encode(derived)

    def _scramble(self, value: str) -> str:
        """Encrypt a value. Returns 'enc:...' string."""
        if not value:
            return value
        key = self._get_scramble_key()
        f = Fernet(key)
        encrypted = f.encrypt(value.encode()).decode()
        return f"enc:{encrypted}"

    def _unscramble(self, value: str) -> str:
        """Decrypt an 'enc:...' value. Plaintext passes through unchanged.

        Returns '' on decrypt failure for read paths that just want a
        best-effort display value. CALLERS THAT WRITE BACK should use
        `_unscramble_strict` (raises) — silently rewriting a successfully-
        encrypted credential as `''` is a routine-edit data-loss class.
        Day-ruiner scout 2026-05-07 #C.
        """
        if not value or not value.startswith('enc:'):
            return value
        try:
            key = self._get_scramble_key()
            f = Fernet(key)
            return f.decrypt(value[4:].encode()).decode()
        except (InvalidToken, Exception) as e:
            logger.critical(f"Failed to decrypt credential — encryption key may have changed or salt file lost: {e}")
            return ''

    def _unscramble_strict(self, value: str) -> str:
        """Like `_unscramble` but raises `DecryptionError` on failure
        instead of returning ''. Use this from any code that will WRITE
        BACK the result — the route handler "preserve untouched fields"
        flow is the canonical example. Pre-fix, those routes pulled
        encrypted fields, got '' on decrypt failure (e.g. salt file lost
        after backup restore), and silently committed empty back through
        the encrypt path → data loss on a routine save. With strict, the
        route catches DecryptionError and refuses to save."""
        if not value or not value.startswith('enc:'):
            return value
        try:
            key = self._get_scramble_key()
            f = Fernet(key)
            return f.decrypt(value[4:].encode()).decode()
        except (InvalidToken, Exception) as e:
            logger.critical(
                f"Strict decrypt failed — encryption key may have changed "
                f"or salt file lost: {e}"
            )
            raise DecryptionError(
                "Credential is encrypted but cannot be decrypted "
                "(salt file may be missing or rotated)"
            ) from e

    def check_stored(self, section: str, name: str, field: str) -> None:
        """Raise DecryptionError when the secret stored at
        [section][name][field] is there and will not decrypt; nothing when it
        reads or is not there. For a route that keeps a secret the person did
        not retype: the lenient getters answer '' for one that will not
        decrypt, and saving that back would be the loss."""
        entry = (self._credentials.get(section) or {}).get(name) or {}
        self._unscramble_strict(entry.get(field, '') if isinstance(entry, dict) else '')

    def scramble(self, value: str) -> str:
        """Public door to the machine-bound scramble (core/devices/secret_store)."""
        return self._scramble(value)

    def unscramble_strict(self, value: str) -> str:
        """Public door to the strict decrypt - raises DecryptionError."""
        return self._unscramble_strict(value)

    def readable(self) -> tuple:
        """(table, unreadable): a COPY of everything this manager holds with
        every scrambled value in the clear, and the path of each one that
        will not unscramble on this machine. For the person's own download
        (core/keys_export.py), the only caller. Such a value is replaced by
        UNREADABLE, never by '': an empty field in the download would say
        "nothing was set" for a password that is there and lost. Nothing
        held is changed and nothing is written: NO SALT IS MADE HERE (the
        key this process already uses is tried, then one made from the salt
        file as it is now: a salt put back by hand since the start opens
        what it opens without a restart)."""
        with self._lock:
            table = copy.deepcopy(self._held or {})
        return self.readable_of(table)

    def readable_of(self, table) -> tuple:
        """readable() for a table of the caller's own (core/devices/secret_store
        scrambles with this manager's key): unscrambled IN PLACE, so hand it a
        copy. Returns (table, unreadable paths)."""
        keys = [self._scramble_key] if self._scramble_key else []
        try:
            on_disk = self._key_from(_read_salt())
            if on_disk not in keys:
                keys.append(on_disk)
        except Exception as e:
            if not keys:
                logger.error(f"[CREDENTIALS] no key to unscramble with ({type(e).__name__}): every scrambled value reads as unreadable")
        fernets = [Fernet(k) for k in keys] if Fernet is not None else []
        unreadable = []

        def clear(value):
            for f in fernets:
                try:
                    return f.decrypt(value[4:].encode()).decode()
                except Exception:
                    pass
            return None

        def walk(node, path):
            for k, v in (node.items() if isinstance(node, dict) else enumerate(node)):
                if isinstance(v, (dict, list)):
                    walk(v, path + (str(k),))
                elif isinstance(v, str) and v.startswith('enc:'):
                    got = clear(v)
                    if got is None:
                        node[k] = UNREADABLE
                        unreadable.append(path + (str(k),))
                    else:
                        node[k] = got
        walk(table, ())
        return table, unreadable

    # =========================================================================
    # LLM API Keys
    # =========================================================================
    
    def get_llm_api_key(self, provider: str) -> str:
        """
        Get API key for an LLM provider.
        
        Priority (DRY - all credential logic centralized here):
        1. Stored credential in credentials.json (user set in Sapphire UI)
        2. Environment variable fallback
        
        Returns empty string if neither is set.
        """
        # Check stored credential first (takes priority - user explicitly set it)
        stored_key = self._get_stored_api_key(provider)
        if stored_key:
            return stored_key
        
        # Fall back to environment variable (static + dynamic lookup)
        env_var = _get_env_var_for_provider(provider)
        if env_var:
            env_value = os.environ.get(env_var, '')
            if env_value and env_value.strip():
                logger.debug(f"Using API key from env var {env_var} for {provider}")
                return env_value

        return ''
    
    def _get_stored_api_key(self, provider: str) -> str:
        """Get API key stored in credentials.json only (not env)."""
        llm = self._credentials.get('llm', {})
        provider_creds = llm.get(provider, {})
        return provider_creds.get('api_key', '').strip()
    
    def has_stored_api_key(self, provider: str) -> bool:
        """Check if provider has a key stored in credentials.json."""
        return bool(self._get_stored_api_key(provider))
    
    def has_env_api_key(self, provider: str) -> bool:
        """Check if provider has a key from environment variable."""
        env_var = _get_env_var_for_provider(provider)
        if env_var:
            return bool(os.environ.get(env_var, '').strip())
        return False
    
    def get_api_key_source(self, provider: str) -> str:
        """
        Get the source of the API key for UI display.
        
        Returns: 'stored', 'env', or 'none'
        """
        if self.has_stored_api_key(provider):
            return 'stored'
        if self.has_env_api_key(provider):
            return 'env'
        return 'none'
    
    def get_env_var_name(self, provider: str) -> str:
        """Get the environment variable name for a provider."""
        return _get_env_var_for_provider(provider)
    
    def set_llm_api_key(self, provider: str, api_key: str) -> bool:
        """Set API key for an LLM provider."""
        with self._lock:
            try:
                if 'llm' not in self._credentials:
                    self._credentials['llm'] = {}
                if provider not in self._credentials['llm']:
                    self._credentials['llm'][provider] = {}

                self._credentials['llm'][provider]['api_key'] = api_key

                if not self._save():
                    logger.error(f"Failed to persist API key for '{provider}' to disk")
                    return False

                logger.info(f"Set API key for provider '{provider}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set API key for '{provider}': {e}")
                return False
    
    def clear_llm_api_key(self, provider: str) -> bool:
        """Remove the stored credential entry for an LLM provider (not just blank it),
        so a deleted provider leaves no dangling entry behind."""
        with self._lock:
            try:
                llm = self._credentials.get('llm', {})
                if provider not in llm:
                    return True  # nothing stored — already clear
                del llm[provider]
                if not self._save():
                    logger.error(f"Failed to persist credential removal for '{provider}'")
                    return False
                logger.info(f"Removed stored credential for provider '{provider}'")
                return True
            except Exception as e:
                logger.error(f"Failed to clear API key for '{provider}': {e}")
                return False
    
    def has_llm_api_key(self, provider: str) -> bool:
        """Check if provider has an API key (from either stored or env)."""
        return bool(self.get_llm_api_key(provider))
    
    # =========================================================================
    # SOCKS Credentials
    # =========================================================================
    
    def get_socks_credentials(self) -> tuple[str, str]:
        """
        Get SOCKS credentials.
        
        Returns (username, password) tuple. Empty strings if not set.
        Caller should check env vars as fallback.
        """
        socks = self._credentials.get('socks', {})
        return socks.get('username', ''), socks.get('password', '')
    
    def set_socks_credentials(self, username: str, password: str) -> bool:
        """Set SOCKS credentials."""
        with self._lock:
            try:
                if 'socks' not in self._credentials:
                    self._credentials['socks'] = {}

                self._credentials['socks']['username'] = username
                self._credentials['socks']['password'] = password

                if not self._save():
                    logger.error("Failed to persist SOCKS credentials to disk")
                    return False

                logger.info("Set SOCKS credentials")
                return True
            except Exception as e:
                logger.error(f"Failed to set SOCKS credentials: {e}")
            return False
    
    def clear_socks_credentials(self) -> bool:
        """Clear SOCKS credentials."""
        return self.set_socks_credentials('', '')
    
    def has_socks_credentials(self) -> bool:
        """Check if SOCKS credentials are stored."""
        username, password = self.get_socks_credentials()
        return bool(username and password)
    
    # =========================================================================
    # Home Assistant
    # =========================================================================
    
    def get_ha_token(self) -> str:
        """
        Get Home Assistant long-lived access token.
        
        Priority:
        1. Stored credential in credentials.json
        2. HA_TOKEN environment variable
        """
        # Check stored credential first
        ha = self._credentials.get('homeassistant', {})
        stored_token = ha.get('token', '').strip()
        if stored_token:
            return stored_token
        
        # Fall back to environment variable
        env_token = os.environ.get('HA_TOKEN', '').strip()
        if env_token:
            logger.debug("Using HA token from HA_TOKEN env var")
            return env_token
        
        return ''
    
    def set_ha_token(self, token: str) -> bool:
        """Set Home Assistant token."""
        with self._lock:
            try:
                if 'homeassistant' not in self._credentials:
                    self._credentials['homeassistant'] = {}

                self._credentials['homeassistant']['token'] = token

                if not self._save():
                    logger.error("Failed to persist HA token to disk")
                    return False

                logger.info("Set Home Assistant token")
                return True
            except Exception as e:
                logger.error(f"Failed to set HA token: {e}")
                return False
    
    def clear_ha_token(self) -> bool:
        """Clear Home Assistant token."""
        return self.set_ha_token('')
    
    def has_ha_token(self) -> bool:
        """Check if Home Assistant token is available."""
        return bool(self.get_ha_token())
    
    # =========================================================================
    # Email Accounts (multi-account, keyed by scope)
    # =========================================================================

    def get_email_account(self, scope: str = 'default') -> dict:
        """Get email account for a scope. Secrets are unscrambled on read."""
        accounts = self._credentials.get('email_accounts', {})
        acct = accounts.get(scope, {})
        result = {
            'address': acct.get('address', ''),
            'app_password': self._unscramble(acct.get('app_password', '')),
            'auth_type': acct.get('auth_type', 'password'),
            'imap_server': acct.get('imap_server', ''),
            'smtp_server': acct.get('smtp_server', ''),
            'imap_port': acct.get('imap_port', 993),
            'smtp_port': acct.get('smtp_port', 465),
        }
        # Include OAuth fields if present
        if result['auth_type'] == 'oauth2':
            result.update({
                'oauth_client_id': acct.get('oauth_client_id', ''),
                'oauth_client_secret': self._unscramble(acct.get('oauth_client_secret', '')),
                'oauth_tenant_id': acct.get('oauth_tenant_id', 'common'),
                'oauth_refresh_token': self._unscramble(acct.get('oauth_refresh_token', '')),
                'oauth_access_token': acct.get('oauth_access_token', ''),
                'oauth_expires_at': acct.get('oauth_expires_at', 0),
            })
        return result

    def set_email_account(self, scope: str, address: str, app_password: str,
                          imap_server: str = 'imap.gmail.com',
                          smtp_server: str = 'smtp.gmail.com',
                          imap_port: int = 993,
                          smtp_port: int = 465) -> bool:
        """Set email account for a scope. App password is scrambled before save."""
        with self._lock:
            try:
                if 'email_accounts' not in self._credentials:
                    self._credentials['email_accounts'] = {}

                self._credentials['email_accounts'][scope] = {
                    'address': address,
                    'app_password': self._scramble(app_password) if app_password else '',
                    'imap_server': imap_server,
                    'smtp_server': smtp_server,
                    'imap_port': imap_port,
                    'smtp_port': smtp_port,
                }

                if not self._save():
                    logger.error(f"Failed to persist email account '{scope}' to disk")
                    return False

                logger.info(f"Set email account for scope '{scope}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set email account '{scope}': {e}")
                return False

    def delete_email_account(self, scope: str) -> bool:
        """Remove an email account by scope."""
        with self._lock:
            accounts = self._credentials.get('email_accounts', {})
            if scope not in accounts:
                return False
            del accounts[scope]
            if not self._save():
                logger.error(f"Failed to persist deletion of email account '{scope}'")
                return False
            logger.info(f"Deleted email account '{scope}'")
            return True

    def list_email_accounts(self) -> list:
        """List all email accounts (no passwords/tokens)."""
        accounts = self._credentials.get('email_accounts', {})
        result = []
        for scope, acct in accounts.items():
            addr = acct.get('address', '')
            result.append({
                'scope': scope,
                'name': scope,
                'value': scope,
                'label': addr or scope,
                'address': addr,
                'auth_type': acct.get('auth_type', 'password'),
                'imap_server': acct.get('imap_server', ''),
                'smtp_server': acct.get('smtp_server', ''),
                'imap_port': acct.get('imap_port', 993),
                'smtp_port': acct.get('smtp_port', 465),
            })
        return result

    # ── Twilio voice accounts (multi-number SIP) ──────────────────────────────
    def get_twilio_account(self, scope: str = 'default') -> dict:
        """Get a Twilio SIP account by scope. Secrets are unscrambled on read."""
        acct = self._credentials.get('twilio_accounts', {}).get(scope, {})
        return {
            'sip_domain': acct.get('sip_domain', ''),
            'sip_user': acct.get('sip_user', ''),
            'sip_pass': self._unscramble(acct.get('sip_pass', '')),
            'number': acct.get('number', ''),
            'chat': acct.get('chat', 'default'),
            'greeting': acct.get('greeting', ''),
            'account_sid': acct.get('account_sid', ''),
            'auth_token': self._unscramble(acct.get('auth_token', '')),
            'transport': acct.get('transport', 'tls'),
            'call_provider': acct.get('call_provider', ''),
            'call_model': acct.get('call_model', ''),
            'elevate_key': self._unscramble(acct.get('elevate_key', '')),
            'elevate_toolset': acct.get('elevate_toolset', ''),
        }

    def set_twilio_account(self, scope: str, sip_domain: str, sip_user: str,
                           sip_pass: Optional[str], number: str = '', chat: str = 'default',
                           greeting: str = '', account_sid: str = '',
                           auth_token: Optional[str] = '', transport: str = 'tls',
                           call_provider: str = '', call_model: str = '',
                           elevate_key: Optional[str] = '', elevate_toolset: str = '') -> bool:
        """Create/update a Twilio account. sip_pass and auth_token (the REST
        API secret for outbound calls) are scrambled before save.

        A secret given as None is KEPT as it is stored, without being read:
        that is how a page says "I did not retype this one". ('' clears it.)
        The page's route used to read the stored one and hand it back, and a
        secret that would not decrypt read as '' and was saved as ''."""
        with self._lock:
            try:
                if 'twilio_accounts' not in self._credentials:
                    self._credentials['twilio_accounts'] = {}
                stored = self._credentials['twilio_accounts'].get(scope, {})

                def secret(name, value):
                    if value is None:
                        return stored.get(name, '')
                    return self._scramble(value) if value else ''
                self._credentials['twilio_accounts'][scope] = {
                    'sip_domain': sip_domain,
                    'sip_user': sip_user,
                    'sip_pass': secret('sip_pass', sip_pass),
                    'number': number,
                    'chat': chat,
                    'greeting': greeting,
                    'account_sid': account_sid,
                    'auth_token': secret('auth_token', auth_token),
                    'transport': transport if transport in ('tls', 'udp') else 'tls',
                    'call_provider': call_provider,
                    'call_model': call_model,
                    'elevate_key': secret('elevate_key', elevate_key),
                    'elevate_toolset': elevate_toolset,
                }
                if not self._save():
                    logger.error(f"Failed to persist twilio account '{scope}'")
                    return False
                logger.info(f"Set twilio account for scope '{scope}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set twilio account '{scope}': {e}")
                return False

    def delete_twilio_account(self, scope: str) -> bool:
        """Remove a Twilio account by scope."""
        with self._lock:
            accounts = self._credentials.get('twilio_accounts', {})
            if scope not in accounts:
                return False
            del accounts[scope]
            if not self._save():
                logger.error(f"Failed to persist deletion of twilio account '{scope}'")
                return False
            logger.info(f"Deleted twilio account '{scope}'")
            return True

    # ── Discord bot accounts (plugins/discord, 2026-09-22): label → bot token ──

    def get_discord_account(self, name: str) -> dict:
        """One Discord bot account by its label; the token is unscrambled on read.
        Empty dict when unknown."""
        acct = self._credentials.get('discord_accounts', {}).get(name)
        if not acct:
            return {}
        return {
            'name': name,
            'token': self._unscramble(acct.get('token', '')),
            'bot_name': acct.get('bot_name', ''),
            'bot_id': acct.get('bot_id', ''),
            'created_at': acct.get('created_at', 0.0),
        }

    def set_discord_account(self, name: str, *, token: str = None, bot_name: str = None,
                            bot_id: str = None, created_at: float = None) -> bool:
        """Create or update a Discord bot account. Fields left None keep their
        stored value; the token is scrambled before save; created_at is set once."""
        import time as _time
        with self._lock:
            try:
                accounts = self._credentials.setdefault('discord_accounts', {})
                acct = dict(accounts.get(name) or {})
                if token is not None:
                    acct['token'] = self._scramble(token) if token else ''
                if bot_name is not None:
                    acct['bot_name'] = str(bot_name)
                if bot_id is not None:
                    acct['bot_id'] = str(bot_id)
                if not acct.get('created_at'):
                    acct['created_at'] = float(created_at) if created_at else _time.time()
                accounts[name] = acct
                if not self._save():
                    logger.error(f"Failed to persist discord account '{name}'")
                    return False
                logger.info(f"Set discord account '{name}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set discord account '{name}': {e}")
                return False

    def delete_discord_account(self, name: str) -> bool:
        with self._lock:
            accounts = self._credentials.get('discord_accounts', {})
            if name not in accounts:
                return False
            del accounts[name]
            if not self._save():
                logger.error(f"Failed to persist deletion of discord account '{name}'")
                return False
            logger.info(f"Deleted discord account '{name}'")
            return True

    def list_discord_accounts(self) -> list:
        """Discord bot accounts (no tokens) — for the accounts page and the scope dropdown."""
        accounts = self._credentials.get('discord_accounts', {})
        return [{'name': name, 'bot_name': acct.get('bot_name', ''), 'bot_id': acct.get('bot_id', ''),
                 'created_at': acct.get('created_at', 0.0)} for name, acct in sorted(accounts.items())]

    # ── Plugin accounts (2026-11-02): ONE encrypted account store for every plugin ──
    # plugin_accounts[plugin][name] = {'fields': {plain}, 'secrets': {k: 'enc:..'}, 'created_at': t}
    # A new plugin with accounts uses this instead of a hand-written section above
    # (social is the first). Plugin state (user/plugin_state) is plaintext and inside
    # backups; this file is neither. Names may hold '/' so "profile/connection" works.

    _PLUGIN_ACCT_RE = re.compile(r'[a-z0-9][a-z0-9_./-]{0,80}$')

    def _plugin_acct_ok(self, plugin: str, name: str = None) -> bool:
        if not self._PLUGIN_ACCT_RE.fullmatch(str(plugin or '')):
            logger.warning(f"plugin account: bad plugin name {plugin!r}")
            return False
        if name is not None and not self._PLUGIN_ACCT_RE.fullmatch(str(name or '')):
            logger.warning(f"plugin account: bad account name {name!r}")
            return False
        return True

    def get_plugin_account(self, plugin: str, name: str) -> dict:
        """One account with its secrets in the clear: {'name', 'fields', 'secrets',
        'created_at'}; {} when unknown. A secret this machine cannot unscramble
        comes back as '' (the warning names it) - the caller sees 'not set'."""
        if not self._plugin_acct_ok(plugin, name):
            return {}
        acct = self._credentials.get('plugin_accounts', {}).get(plugin, {}).get(name)
        if not acct:
            return {}
        secrets = {}
        for k, v in (acct.get('secrets') or {}).items():
            try:
                secrets[k] = self._unscramble_strict(v) if v else ''
            except DecryptionError:
                logger.warning(f"plugin account {plugin}/{name}: secret '{k}' cannot be read on this machine")
                secrets[k] = ''
        return {'name': name, 'fields': dict(acct.get('fields') or {}),
                'secrets': secrets, 'created_at': acct.get('created_at', 0.0)}

    def set_plugin_account(self, plugin: str, name: str, fields: dict = None,
                           secrets: dict = None) -> bool:
        """Create or update one account. `fields` (plain) merge over the stored
        ones; `secrets` merge too: a str replaces, '' clears, None keeps.
        Secrets are scrambled before save; created_at is set once."""
        import time as _time
        if not self._plugin_acct_ok(plugin, name):
            return False
        if fields is not None and not isinstance(fields, dict):
            return False
        if secrets is not None and not isinstance(secrets, dict):
            return False
        with self._lock:
            table, had, before = None, False, None
            try:
                table = self._credentials.setdefault('plugin_accounts', {}).setdefault(plugin, {})
                had, before = name in table, copy.deepcopy(table.get(name))
                acct = dict(table.get(name) or {})
                acct['fields'] = dict(acct.get('fields') or {})
                acct['secrets'] = dict(acct.get('secrets') or {})
                for k, v in (fields or {}).items():
                    if v is None:
                        acct['fields'].pop(k, None)
                    else:
                        acct['fields'][str(k)] = v
                for k, v in (secrets or {}).items():
                    if v is None:
                        continue
                    if v == '':
                        acct['secrets'].pop(k, None)
                    else:
                        acct['secrets'][str(k)] = self._scramble(str(v))
                json.dumps(acct['fields'])              # JSON-safe or refused
                if not acct.get('created_at'):
                    acct['created_at'] = _time.time()
                table[name] = acct
                if self._save():
                    logger.info(f"Set plugin account {plugin}/{name}")
                    return True
                logger.error(f"Failed to persist plugin account {plugin}/{name}")
            except Exception as e:
                logger.error(f"Failed to set plugin account {plugin}/{name}: {e}")
            # Not saved: memory goes back to what the file has. A refused
            # save used to leave the new secret answering from memory until a
            # restart ("nothing was changed", and the tool signed in with it).
            if table is not None:
                if had:
                    table[name] = before
                else:
                    table.pop(name, None)
                return False

    def delete_plugin_account(self, plugin: str, name: str) -> bool:
        if not self._plugin_acct_ok(plugin, name):
            return False
        with self._lock:
            table = self._credentials.get('plugin_accounts', {}).get(plugin, {})
            if name not in table:
                return False
            before = table.pop(name)
            if not self._save():
                table[name] = before            # not saved: memory as the file is
                logger.error(f"Failed to persist deletion of plugin account {plugin}/{name}")
                return False
            logger.info(f"Deleted plugin account {plugin}/{name}")
            return True

    def forget_plugin_accounts(self, plugin: str) -> int:
        """Every account of a plugin, gone (its data was purged, or it was
        uninstalled). Returns how many went; -1 when the store could not be
        saved (nothing is changed then). A purged Calendar kept every CalDAV
        login here for good, and a plugin of the same name installed later
        would have been answered them."""
        if not self._plugin_acct_ok(plugin):
            return 0
        with self._lock:
            tables = self._credentials.get('plugin_accounts')
            if not isinstance(tables, dict) or not tables.get(plugin):
                return 0
            before = tables.pop(plugin)
            if not self._save():
                tables[plugin] = before         # not saved: memory as the file is
                logger.error(f"Failed to persist removal of the accounts of plugin {plugin}")
                return -1
            logger.info(f"Removed {len(before)} stored account(s) of plugin {plugin}")
            return len(before)

    def rename_plugin_account(self, plugin: str, old: str, new: str) -> bool:
        """Move an account to a new name. Never overwrites."""
        if not self._plugin_acct_ok(plugin, old) or not self._plugin_acct_ok(plugin, new):
            return False
        with self._lock:
            table = self._credentials.get('plugin_accounts', {}).get(plugin, {})
            if old == new or old not in table:
                return old == new and old in table
            if new in table:
                return False
            table[new] = table.pop(old)
            if self._save():
                return True
            table[old] = table.pop(new)
            return False

    def list_plugin_accounts(self, plugin: str) -> list:
        """Every account of a plugin, no secret values: [{'name', 'fields',
        'secrets': [names set], 'created_at'}], sorted by name."""
        if not self._plugin_acct_ok(plugin):
            return []
        table = self._credentials.get('plugin_accounts', {}).get(plugin, {})
        return [{'name': n, 'fields': dict(a.get('fields') or {}),
                 'secrets': sorted((a.get('secrets') or {}).keys()),
                 'created_at': a.get('created_at', 0.0)} for n, a in sorted(table.items())]

    def has_plugin_account(self, plugin: str, name: str) -> bool:
        if not self._plugin_acct_ok(plugin, name):
            return False
        return name in self._credentials.get('plugin_accounts', {}).get(plugin, {})

    def list_twilio_accounts(self) -> list:
        """List Twilio accounts (no secrets) — for the account dropdown + UI."""
        accounts = self._credentials.get('twilio_accounts', {})
        result = []
        for scope, acct in accounts.items():
            result.append({
                'scope': scope,
                'name': scope,
                'value': scope,
                'label': acct.get('number') or acct.get('sip_user') or scope,
                'number': acct.get('number', ''),
                'sip_domain': acct.get('sip_domain', ''),
                'sip_user': acct.get('sip_user', ''),
                'chat': acct.get('chat', 'default'),
                'greeting': acct.get('greeting', ''),
                'configured': bool(acct.get('sip_domain') and acct.get('sip_user') and acct.get('sip_pass')),
                'account_sid': acct.get('account_sid', ''),
                'rest_configured': bool(acct.get('account_sid') and acct.get('auth_token')),
                'transport': acct.get('transport', 'tls'),
                'call_provider': acct.get('call_provider', ''),
                'call_model': acct.get('call_model', ''),
                'elevate_configured': bool(acct.get('elevate_key')),
                'elevate_toolset': acct.get('elevate_toolset', ''),
            })
        return result

    def set_email_oauth_account(self, scope: str, address: str,
                                imap_server: str, smtp_server: str,
                                imap_port: int, smtp_port: int,
                                oauth_client_id: str, oauth_client_secret: str,
                                oauth_tenant_id: str, oauth_refresh_token: str,
                                oauth_access_token: str = '', oauth_expires_at: float = 0) -> bool:
        """Set an OAuth2-authenticated email account for a scope."""
        with self._lock:
            try:
                if 'email_accounts' not in self._credentials:
                    self._credentials['email_accounts'] = {}

                self._credentials['email_accounts'][scope] = {
                    'address': address,
                    'auth_type': 'oauth2',
                    'imap_server': imap_server,
                    'smtp_server': smtp_server,
                    'imap_port': imap_port,
                    'smtp_port': smtp_port,
                    'oauth_client_id': oauth_client_id,
                    'oauth_client_secret': self._scramble(oauth_client_secret) if oauth_client_secret else '',
                    'oauth_tenant_id': oauth_tenant_id,
                    'oauth_refresh_token': self._scramble(oauth_refresh_token) if oauth_refresh_token else '',
                    'oauth_access_token': oauth_access_token,
                    'oauth_expires_at': oauth_expires_at,
                }

                if not self._save():
                    logger.error(f"Failed to persist OAuth email account '{scope}' to disk")
                    return False

                logger.info(f"Set OAuth email account for scope '{scope}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set OAuth email account '{scope}': {e}")
                return False

    def update_email_oauth_tokens(self, scope: str, access_token: str, expires_at: float,
                                   refresh_token: str = '') -> bool:
        """Update OAuth tokens for an existing email account (called after token refresh)."""
        with self._lock:
            accounts = self._credentials.get('email_accounts', {})
            if scope not in accounts:
                return False
            acct = accounts[scope]
            acct['oauth_access_token'] = access_token
            acct['oauth_expires_at'] = expires_at
            if refresh_token:
                acct['oauth_refresh_token'] = self._scramble(refresh_token)
            return self._save()

    def has_email_account(self, scope: str = 'default') -> bool:
        """Check if email account exists and has credentials."""
        acct = self.get_email_account(scope)
        if acct.get('auth_type') == 'oauth2':
            return bool(acct['address'] and acct.get('oauth_refresh_token'))
        return bool(acct['address'] and acct['app_password'])

    # Backwards-compat wrappers (existing code uses these)
    def get_email_credentials(self) -> dict:
        return self.get_email_account('default')

    def set_email_credentials(self, address: str, app_password: str,
                              imap_server: str = 'imap.gmail.com',
                              smtp_server: str = 'smtp.gmail.com',
                              imap_port: int = 993,
                              smtp_port: int = 465) -> bool:
        return self.set_email_account('default', address, app_password, imap_server, smtp_server, imap_port, smtp_port)

    def clear_email_credentials(self) -> bool:
        return self.delete_email_account('default')

    def has_email_credentials(self) -> bool:
        return self.has_email_account('default')

    # =========================================================================
    # Bitcoin Wallets (multi-wallet, keyed by scope)
    # =========================================================================

    def get_bitcoin_wallet(self, scope: str = 'default') -> dict:
        """Get bitcoin wallet for a scope. WIF is unscrambled on read."""
        wallets = self._credentials.get('bitcoin_wallets', {})
        w = wallets.get(scope, {})
        return {
            'label': w.get('label', scope),
            'wif': self._unscramble(w.get('wif', '')),
        }

    def set_bitcoin_wallet(self, scope: str, wif: str, label: str = '') -> bool:
        """Set bitcoin wallet for a scope. WIF is scrambled before save."""
        with self._lock:
            try:
                if 'bitcoin_wallets' not in self._credentials:
                    self._credentials['bitcoin_wallets'] = {}

                self._credentials['bitcoin_wallets'][scope] = {
                    'label': label or scope,
                    'wif': self._scramble(wif) if wif else '',
                }

                if not self._save():
                    logger.error(f"Failed to persist bitcoin wallet '{scope}' to disk")
                    return False

                logger.info(f"Set bitcoin wallet for scope '{scope}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set bitcoin wallet '{scope}': {e}")
                return False

    def delete_bitcoin_wallet(self, scope: str) -> bool:
        """Remove a bitcoin wallet by scope."""
        with self._lock:
            wallets = self._credentials.get('bitcoin_wallets', {})
            if scope not in wallets:
                return False
            del wallets[scope]
            if not self._save():
                logger.error(f"Failed to persist deletion of bitcoin wallet '{scope}'")
                return False
            logger.info(f"Deleted bitcoin wallet '{scope}'")
            return True

    def list_bitcoin_wallets(self) -> list:
        """List all bitcoin wallets (no WIFs). Derives address from stored key."""
        wallets = self._credentials.get('bitcoin_wallets', {})
        result = []
        for scope, w in wallets.items():
            # Derive address from WIF for display
            address = ''
            wif = self._unscramble(w.get('wif', ''))
            if wif:
                try:
                    from bit import Key
                    address = Key(wif).address
                except Exception:
                    address = '(invalid key)'
            result.append({
                'scope': scope,
                'label': w.get('label', scope),
                'address': address,
            })
        return result

    def has_bitcoin_wallet(self, scope: str = 'default') -> bool:
        """Check if bitcoin wallet exists for scope."""
        w = self.get_bitcoin_wallet(scope)
        return bool(w['wif'])

    # =========================================================================
    # Google Calendar
    # =========================================================================

    def get_gcal_account(self, scope: str = 'default') -> dict:
        """Get Google Calendar account for a scope. Tokens are unscrambled on read."""
        accounts = self._credentials.get('gcal_accounts', {})
        acct = accounts.get(scope, {})
        return {
            'client_id': acct.get('client_id', ''),
            'client_secret': self._unscramble(acct.get('client_secret', '')),
            'refresh_token': self._unscramble(acct.get('refresh_token', '')),
            'calendar_id': acct.get('calendar_id', 'primary'),
            'label': acct.get('label', scope),
            'auth_mode': acct.get('auth_mode', 'byo'),
            'relay_url': acct.get('relay_url', ''),
        }

    def set_gcal_account(self, scope: str, client_id: str, client_secret: str,
                         calendar_id: str = 'primary', refresh_token: str = '',
                         label: str = '', auth_mode: str = 'byo',
                         relay_url: str = '') -> bool:
        """Set Google Calendar account for a scope. Secrets are scrambled before save.

        auth_mode 'byo' = user's own Google client (client_id/secret stored
        here); 'relay' = easy connect — no local client creds, token exchange
        and refresh go through relay_url (frozen at connect time, same as
        client creds are for byo)."""
        with self._lock:
            try:
                if 'gcal_accounts' not in self._credentials:
                    self._credentials['gcal_accounts'] = {}

                self._credentials['gcal_accounts'][scope] = {
                    'client_id': client_id,
                    'client_secret': self._scramble(client_secret) if client_secret else '',
                    'refresh_token': self._scramble(refresh_token) if refresh_token else '',
                    'calendar_id': calendar_id or 'primary',
                    'label': label or scope,
                    'auth_mode': auth_mode or 'byo',
                    'relay_url': relay_url,
                }

                if not self._save():
                    logger.error(f"Failed to persist gcal account '{scope}' to disk")
                    return False

                logger.info(f"Set gcal account for scope '{scope}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set gcal account '{scope}': {e}")
                return False

    def update_gcal_tokens(self, scope: str, refresh_token: str, access_token: str = '', expires_at: float = 0) -> bool:
        """Update OAuth tokens for an existing gcal account (called after OAuth callback).

        Truthy-guard on refresh_token: if caller passes empty string, the
        existing refresh_token is PRESERVED — this is deliberate for the
        routine refresh path (new access_token, same refresh_token). To
        actually clear (disconnect), use `clear_gcal_tokens(scope)` instead
        — passing empty strings here does NOT clear. Scout finding (GCal #3
        follow-up) — the disconnect path was accidentally preserving the
        refresh_token because of this exact guard.
        """
        with self._lock:
            accounts = self._credentials.get('gcal_accounts', {})
            if scope not in accounts:
                return False
            accounts[scope]['refresh_token'] = self._scramble(refresh_token) if refresh_token else accounts[scope].get('refresh_token', '')
            accounts[scope]['access_token'] = access_token  # Short-lived, no need to encrypt
            accounts[scope]['expires_at'] = expires_at
            return self._save()

    def clear_gcal_tokens(self, scope: str) -> bool:
        """Unconditionally clear all OAuth tokens for a scope — disconnect path.
        Keeps the account config (client_id, client_secret, calendar_id) so the
        user can re-authorize without re-entering credentials, but the refresh
        token is really gone. See update_gcal_tokens docstring for why this
        dedicated method exists."""
        with self._lock:
            accounts = self._credentials.get('gcal_accounts', {})
            if scope not in accounts:
                return False
            accounts[scope]['refresh_token'] = ''
            accounts[scope]['access_token'] = ''
            accounts[scope]['expires_at'] = 0
            return self._save()

    def get_gcal_tokens_snapshot(self, scope: str) -> dict:
        """Return access_token + expires_at for a gcal scope under the
        credentials lock. Used by the token-refresh path so read/write on
        the short-lived cache don't race with concurrent updates.
        Refresh_token is returned separately via get_gcal_account()."""
        with self._lock:
            accounts = self._credentials.get('gcal_accounts', {})
            acct = accounts.get(scope, {})
            return {
                'access_token': acct.get('access_token', ''),
                'expires_at': acct.get('expires_at', 0),
            }

    def delete_gcal_account(self, scope: str) -> bool:
        """Remove a Google Calendar account by scope."""
        with self._lock:
            accounts = self._credentials.get('gcal_accounts', {})
            if scope not in accounts:
                return False
            del accounts[scope]
            if not self._save():
                return False
            logger.info(f"Deleted gcal account '{scope}'")
            return True

    def list_gcal_accounts(self) -> list:
        """List all gcal accounts (no secrets)."""
        accounts = self._credentials.get('gcal_accounts', {})
        result = []
        for scope, acct in accounts.items():
            result.append({
                'scope': scope,
                'label': acct.get('label', scope),
                'client_id': acct.get('client_id', ''),  # Not secret — shown in OAuth URLs
                'calendar_id': acct.get('calendar_id', 'primary'),
                'has_token': bool(acct.get('refresh_token', '')),
            })
        return result

    def has_gcal_account(self, scope: str = 'default') -> bool:
        """Check if gcal account exists and has a refresh token.
        Relay (easy-connect) accounts have no local client_id by design."""
        acct = self.get_gcal_account(scope)
        if not acct['refresh_token']:
            return False
        return bool(acct['client_id']) or acct['auth_mode'] == 'relay'

    # =========================================================================
    # GitHub
    # =========================================================================

    def get_github_account(self, scope: str = 'default') -> dict:
        """Get GitHub account for a scope. PAT is unscrambled on read."""
        accounts = self._credentials.get('github_accounts', {})
        acct = accounts.get(scope, {})
        return {
            'username': acct.get('username', ''),
            'pat': self._unscramble(acct.get('pat', '')),
            'label': acct.get('label', scope),
        }

    def set_github_account(self, scope: str, username: str, pat: str, label: str = '') -> bool:
        """Set GitHub account for a scope. PAT is scrambled before save.
        If pat is empty string, the existing stored PAT is preserved."""
        with self._lock:
            try:
                if 'github_accounts' not in self._credentials:
                    self._credentials['github_accounts'] = {}

                existing = self._credentials['github_accounts'].get(scope, {})
                stored_pat = existing.get('pat', '') if not pat else self._scramble(pat)

                self._credentials['github_accounts'][scope] = {
                    'username': username,
                    'pat': stored_pat,
                    'label': label or scope,
                }

                if not self._save():
                    logger.error(f"Failed to persist github account '{scope}' to disk")
                    return False

                logger.info(f"Set github account for scope '{scope}'")
                return True
            except Exception as e:
                logger.error(f"Failed to set github account '{scope}': {e}")
                return False

    def delete_github_account(self, scope: str) -> bool:
        """Remove a GitHub account by scope."""
        with self._lock:
            accounts = self._credentials.get('github_accounts', {})
            if scope not in accounts:
                return False
            del accounts[scope]
            if not self._save():
                return False
            logger.info(f"Deleted github account '{scope}'")
            return True

    def list_github_accounts(self) -> list:
        """List all github accounts (no PATs)."""
        accounts = self._credentials.get('github_accounts', {})
        result = []
        for scope, acct in accounts.items():
            result.append({
                'scope': scope,
                'label': acct.get('label', scope),
                'username': acct.get('username', ''),
                'has_token': bool(acct.get('pat', '')),
            })
        return result

    def has_github_account(self, scope: str = 'default') -> bool:
        """Check if github account exists and has a PAT."""
        acct = self.get_github_account(scope)
        return bool(acct['pat'])

    # =========================================================================
    # What a data folder's plugins keep here (v3 rung 4-9f)
    #
    # A plugin's secret settings, and the secret fields of its state, used to
    # sit in user/ in plain text, in every backup. They are kept scrambled
    # in a file beside this one (_KeptFile above: why it is not IN this one):
    #
    #     folders[<folder key>][...path...] = "enc:..."
    #
    # KEYED BY THE DATA FOLDER THEY CAME OUT OF (kept_home below: the id that
    # lives inside user/ and travels with it, core/person.py, and where the
    # folder is). The config dir is one for every Sapphire under the OS user,
    # and what lived in user/ was each install's own: stored under a bare
    # plugin and account name, two installs wrote over each other's, and
    # one's password was handed to the other's site (scout hunt 2026-12-08;
    # Krem chose the key). core/plugin_settings.py is the only caller and
    # owns the paths. A folder's table is made by the first value kept and
    # removed with the last.
    #
    # Until 2026-12-13 they were the `data_folders` section of THIS file,
    # keyed by the id alone: kept_home takes a folder's own out of it, once.
    #
    # The two legacy sections these replaced for a few commits on the dev
    # branch (`plugin_secrets`, and `plugin_accounts` entries of plugins that
    # declare state secrets) are read once: what was moved into them is taken
    # under this data folder's id and removed from them.
    # =========================================================================

    _unreadable_said = ()

    @staticmethod
    def _kept_path_ok(path) -> bool:
        return (isinstance(path, (tuple, list)) and len(path) >= 2
                and all(isinstance(x, str) and 0 < len(x) <= 200 for x in path))

    def _kept_node(self, path):
        node = self._kept.table()['folders']
        for k in path:
            node = node.get(k) if isinstance(node, dict) else None
        return node

    def get_kept(self, path) -> Optional[str]:
        """One kept value in the clear, or None when none is stored. Raises
        DecryptionError when one IS stored and cannot be unscrambled here:
        whoever is about to decide "it is not there" must know."""
        if not self._kept_path_ok(path):
            return None
        stored = self._kept_node(path)
        if not stored or not isinstance(stored, str):
            return None
        return self._unscramble_strict(stored)

    def list_kept(self, path) -> dict:
        """{name: value} of the values directly under `path`, in the clear.
        One that cannot be unscrambled on this machine is left out, and said
        once (a plugin's settings are read on every call it makes)."""
        if not self._kept_path_ok(path):
            return {}
        node, out = self._kept_node(path), {}
        for name, stored in (node.items() if isinstance(node, dict) else ()):
            if not stored or not isinstance(stored, str):
                continue
            try:
                out[name] = self._unscramble_strict(stored)
            except DecryptionError:
                where = tuple(path) + (name,)
                if where not in self._unreadable_said:
                    self._unreadable_said = set(self._unreadable_said) | {where}
                    logger.error(f"{'.'.join(where[1:])} is stored but cannot be read on this machine: enter it again")
        return out

    def keep(self, values: dict) -> bool:
        """Keep several values, scrambled: {path: value}, '' removes one.
        ALL of them in one save, or none. True when they are on disk; a
        failed save puts back what was held, so memory never says "stored"
        for a value the file does not have."""
        if not isinstance(values, dict) or not values \
                or not all(self._kept_path_ok(p) and isinstance(v, str) for p, v in values.items()):
            return False
        kept = self._kept
        with kept.lock:
            table = kept.table()
            before = table['folders']
            try:
                root = copy.deepcopy(before)
                for path, value in values.items():
                    if value:
                        scrambled = self._scramble(value)
                        if not scrambled.startswith('enc:'):
                            raise ValueError("refusing to keep a value unscrambled")
                        node = root
                        for k in path[:-1]:
                            nxt = node.get(k)
                            if not isinstance(nxt, dict):
                                nxt = node[k] = {}
                            node = nxt
                        node[path[-1]] = scrambled
                    else:
                        self._prune(root, list(path))
                table['folders'] = root
                if kept.save():
                    return True
                logger.error(f"Failed to persist {len(values)} kept value(s)")
            except Exception as e:
                logger.error(f"Failed to keep {len(values)} value(s): {e}")
            table['folders'] = before
            return False

    @staticmethod
    def _prune(root: dict, path: list):
        """Remove root[path...] and every table that it leaves empty."""
        chain, node = [], root
        for k in path[:-1]:
            if not isinstance(node, dict) or not isinstance(node.get(k), dict):
                return
            chain.append((node, k))
            node = node[k]
        if isinstance(node, dict):
            node.pop(path[-1], None)
        for parent, k in reversed(chain):
            if parent[k]:
                break
            del parent[k]

    def forget_kept(self, path) -> bool:
        """Remove everything kept under `path` (a plugin's settings were reset,
        its data purged, an account removed). True when nothing is left there."""
        if not self._kept_path_ok(path):
            return False
        kept = self._kept
        with kept.lock:
            if self._kept_node(path) is None:
                return True
            table = kept.table()
            before = table['folders']
            root = copy.deepcopy(before)
            self._prune(root, list(path))
            table['folders'] = root
            if kept.save():
                return True
            table['folders'] = before
            return False

    def kept_on_disk(self, path) -> Optional[str]:
        """What the next start will read for one kept value (None: nothing
        there). For the check a move makes before it removes the only other
        copy, so nothing here is taken from memory: the credentials FILE is
        read fresh, and the key is made again from the salt file AS IT IS NOW
        (never made if it is gone), not from the key this process holds. A
        salt that was replaced or removed since this process started fails
        here, where it can still be acted on. Raises when either cannot be
        read or the value will not unscramble. (No kept file at all is
        "nothing there": it is made by the first value kept.)"""
        try:
            return self._read_on_disk(self._kept.path, ('folders',) + tuple(path))
        except FileNotFoundError:
            return None

    @property
    def kept_error(self) -> Optional[str]:
        """Why the kept secrets cannot be read, in words for the person, or None."""
        self._kept.table()
        return self._kept.error

    def kept_readable(self) -> tuple:
        """readable() for what the data folders keep: ({folder key: its table
        in the clear}, the paths that will not unscramble)."""
        with self._kept.lock:
            folders = copy.deepcopy(self._kept.table()['folders'])
        return self.readable_of(folders)

    @staticmethod
    def _still_at(at, person, mine) -> bool:
        """Is the data folder of this id still at `at`, as a folder OTHER than
        `mine`? Gone, another person's now, or this very folder under another
        spelling: no. Whatever cannot be asked: yes (a folder taken for still
        there is copied from, never emptied)."""
        try:
            there = Path(str(at))
            if not there.is_dir():
                return False
            try:
                if os.path.samefile(there, mine):
                    return False
            except OSError:
                pass
            from core import person as _person
            try:
                held = read_json_waiting(there / _person.FILE)
            except FileNotFoundError:
                return False
            # an id file that is there and cannot be opened or parsed is NOT "gone": that folder may be
            # a running Sapphire's, and what it keeps would be taken from under it
            return held.get('id') == person if isinstance(held, dict) and isinstance(held.get('id'), str) else True
        except Exception:
            return True

    def kept_home(self, person, folder) -> Optional[str]:
        """The key everything THIS data folder keeps is stored under: made
        from its id (core/person.py: it lives inside user/ and travels with
        it) and from where the folder is. None when the store cannot say.

        The id alone was the key until 2026-12-13, and a COPY of a data folder
        (a second install made to try a new version) has the same id: the two
        shared one set of secrets, and a plugin reset in the copy forgot the
        original's key. So the first time a folder is seen in a place it
        ARRIVES, under the file's lock:
          - a folder of its id was kept at a place where it no longer is: it
            moved, and what it kept comes with it;
          - a folder of its id is still at another place: this one is a copy
            and starts with a copy of what that one keeps. From here on each
            has its own;
          - nobody of its id is here: it takes what an older build kept for
            it inside the credentials file (`data_folders`, keyed by the id).
        One write records the arrival, so it is decided once: that section
        coming back later (an older Sapphire writing its old copy of the
        file) is removed, never taken twice, and a secret that was reset
        stays reset. Nothing is removed from anywhere before it has been read
        back from this file."""
        if not isinstance(person, str) or not person:
            return None
        at = os.path.normcase(str(Path(folder).absolute()))
        key = hashlib.sha256(f"{person}\n{at}".encode('utf-8')).hexdigest()[:32]
        kept = self._kept
        if (str(kept.path), key) in self._arrived:
            return key
        if self.corrupt_error:
            return None                 # what the credentials file holds for this folder cannot be seen: not decided blind
        section = self._credentials.get('data_folders')
        legacy = copy.deepcopy(section.get(person)) if isinstance(section, dict) else None
        with kept.lock:
            table = kept.table()
            if kept.error:
                return None
            homes, folders = table['homes'], table['folders']
            if key not in homes:
                was = copy.deepcopy(table)
                kin = sorted((str(h.get('since') or ''), k) for k, h in homes.items()
                             if isinstance(h, dict) and h.get('person') == person)
                gone = [k for _, k in kin if not self._still_at(homes[k].get('at'), person, at)]
                there = [k for _, k in kin if k not in gone]
                mine, how = None, 'nothing was kept for it yet'
                if folders.get(key):
                    # It keeps values already, under an arrival that was never written (the save failed,
                    # and she went on). They are its own and newer than anything a sibling or the older
                    # place holds: never replaced (hunt 2026-12-13).
                    how = 'it already keeps its own'
                elif gone:
                    mine, how = folders.pop(gone[-1], None), 'the folder moved here, and what it kept came with it'
                    homes.pop(gone[-1], None)
                elif there:
                    mine, how = copy.deepcopy(folders.get(there[0])), 'a copy of a folder that is still in its place: it starts with a copy of what that one keeps'
                elif isinstance(legacy, dict) and legacy:
                    mine, how = legacy, 'what it kept inside the credentials file was taken'
                if isinstance(mine, dict) and mine:
                    folders[key] = mine
                else:
                    mine = None
                from datetime import datetime, timezone
                homes[key] = {'person': person, 'at': at, 'since': datetime.now(timezone.utc).isoformat(timespec='seconds')}
                on_disk = None
                if kept.save():
                    try:
                        on_disk = read_json_waiting(kept.path)
                    except Exception:
                        on_disk = None
                ok = isinstance(on_disk, dict) and key in (on_disk.get('homes') or {}) \
                    and (mine is None or (on_disk.get('folders') or {}).get(key) == mine)
                if not ok:
                    kept.put_back(was)
                    if mine is not None:
                        logger.error("[CREDENTIALS] this data folder's kept secrets could not be settled in their file; "
                                     "they stay where they were and are asked for again")
                        return None
                    # nothing to carry: she goes on, and the arrival is written at a later start
                else:
                    logger.info(f"[CREDENTIALS] this data folder arrived in the kept secrets: {how}")
            arrived = key in kept.table()['homes']      # asked again: a failed save put the old table back
        self._arrived.add((str(kept.path), key))
        if arrived and legacy is not None:
            self._drop_data_folder(person)
        return key

    def _drop_data_folder(self, person):
        """Remove one folder's `data_folders` entry from the credentials file
        (the older build's place; taken, or stale: see kept_home)."""
        with self._lock:
            section = self._credentials.get('data_folders')
            if not isinstance(section, dict) or person not in section:
                return
            before = copy.deepcopy(section)
            del section[person]
            if not section:
                self._credentials.pop('data_folders', None)
            if not self._save():
                self._credentials['data_folders'] = before

    def on_disk(self, *keys) -> Optional[str]:
        """The scrambled value at [keys...] of the credentials FILE as the
        next start will read it (see kept_on_disk), or None. For a caller
        about to remove the last other copy of a secret."""
        return self._on_disk(*keys)

    def _on_disk(self, *keys) -> Optional[str]:
        return self._read_on_disk(self._path, keys)

    def _read_on_disk(self, file, keys) -> Optional[str]:
        """The scrambled value at table[keys...] of a FILE, read fresh and
        unscrambled with a key re-made from the salt file as it is now. None
        when nothing is there."""
        node = read_json_waiting(file)
        for k in keys:
            node = node.get(k) if isinstance(node, dict) else None
        if not node or not isinstance(node, str):
            return None
        if not node.startswith('enc:'):
            raise DecryptionError("the stored value is not scrambled")
        try:
            return Fernet(self._key_from(_read_salt())).decrypt(node[4:].encode()).decode()
        except Exception as e:
            raise DecryptionError("the stored value does not unscramble with the salt on disk") from e

    def legacy_plugin_secret(self, plugin: str, key: str) -> Optional[str]:
        """A secret setting as the dev branch kept it for a few commits
        (`plugin_secrets[plugin][key]`, not keyed by data folder), for the one
        adoption core/plugin_settings.py makes. None when there is none or it
        cannot be read."""
        row = (self._credentials.get('plugin_secrets') or {}).get(plugin) or {}
        stored = row.get(key) if isinstance(row, dict) else None
        try:
            return self._unscramble_strict(stored) if stored and isinstance(stored, str) else None
        except DecryptionError:
            return None

    def legacy_account_secret(self, plugin: str, account: str, field: str) -> Optional[str]:
        """The same for a state secret the dev branch kept under
        `plugin_accounts[plugin][account].secrets[field]`."""
        acct = ((self._credentials.get('plugin_accounts') or {}).get(plugin) or {}).get(account) or {}
        stored = (acct.get('secrets') or {}).get(field) if isinstance(acct, dict) else None
        try:
            return self._unscramble_strict(stored) if stored and isinstance(stored, str) else None
        except DecryptionError:
            return None

    def drop_legacy(self, plugin: str, key: str = None, account: str = None, field: str = None) -> bool:
        """Remove a legacy copy (see above) once it has been adopted: one
        secret setting (`key`), or one field of one account's secrets
        (`account` + `field`; the entry goes too when nothing else is in it).
        True when it is gone."""
        with self._lock:
            c, changed = self._credentials, False
            before = {k: copy.deepcopy(c.get(k)) for k in ('plugin_secrets', 'plugin_accounts')}
            table = c.get('plugin_secrets')
            if key is not None and isinstance(table, dict) and isinstance(table.get(plugin), dict):
                changed = table[plugin].pop(key, None) is not None or changed
                if not table[plugin]:
                    del table[plugin]
                if not table:
                    del c['plugin_secrets']
            table = c.get('plugin_accounts')
            if account is not None and field is not None and isinstance(table, dict) and isinstance(table.get(plugin), dict):
                entry = table[plugin].get(account)
                if isinstance(entry, dict) and isinstance(entry.get('secrets'), dict):
                    changed = entry['secrets'].pop(field, None) is not None or changed
                    if not entry['secrets'] and not entry.get('fields'):
                        del table[plugin][account]
                if not table[plugin]:
                    del table[plugin]
            if not changed or self._save():
                return True
            for k, v in before.items():
                if v is None:
                    c.pop(k, None)
                else:
                    c[k] = v
            return False

    # =========================================================================
    # SSH
    # =========================================================================

    def get_ssh_servers(self) -> list:
        """The configured SSH servers: a copy. It was the list itself, and a
        caller that changed what it was given changed what the next save of
        ANY section wrote to the file."""
        ssh = self._credentials.get('ssh', {})
        return copy.deepcopy(ssh.get('servers', []))

    def get_ssh_server(self, name: str) -> dict | None:
        """Get a single SSH server by friendly name (case-insensitive)."""
        for s in self.get_ssh_servers():
            if s.get('name', '').lower() == name.lower():
                return s
        return None

    def set_ssh_servers(self, servers: list) -> bool:
        """Replace the full SSH servers list."""
        with self._lock:
            try:
                if 'ssh' not in self._credentials:
                    self._credentials['ssh'] = {}
                self._credentials['ssh']['servers'] = copy.deepcopy(servers)
                if not self._save():
                    logger.error("Failed to persist SSH servers to disk")
                    return False
                logger.info(f"Saved {len(servers)} SSH servers")
                return True
            except Exception as e:
                logger.error(f"Failed to set SSH servers: {e}")
                return False

    # =========================================================================
    # Utility
    # =========================================================================
    
    def get_masked_summary(self) -> dict:
        """
        Get credentials summary with masked values for UI display.
        
        Shows which credentials are set without exposing actual values.
        """
        summary = {
            "llm": {},
            "socks": {
                "has_credentials": self.has_socks_credentials()
            },
            "homeassistant": {
                "has_token": self.has_ha_token()
            },
            "email": {
                "has_credentials": self.has_email_account('default'),
                "accounts": len(self._credentials.get('email_accounts', {}))
            },
            "plugins": {p: len(t) for p, t in self._credentials.get('plugin_accounts', {}).items()}
        }
        
        for provider in self._credentials.get('llm', {}):
            summary['llm'][provider] = {
                "has_key": self.has_llm_api_key(provider)
            }
        
        return summary


# Singleton instance
credentials = CredentialsManager()

# ── One file per person (v3 rung 4-9) ──
# The first person's credentials are `credentials` above, on the file every
# version before this one wrote: nothing about it moves. Each later person
# has their own file beside it, `credentials.<their id>.json`, read and
# written by a manager of its own. No such file exists on a one-person
# install, and a later person's is made when they first save something (an
# empty `.lock` file beside it appears the first time they are asked for).

_others = {}                      # a later person's id -> their manager, made on first ask
_others_lock = threading.Lock()
_ID_RE = re.compile(r'[0-9a-f]{32}')


def of(person=None) -> CredentialsManager:
    """The credentials of `person` (default: whoever is acting).

    The one person and the house are answered with `credentials`, and so is
    nobody acting: nothing is refused for a missing person yet (rung 4-11),
    and with one person it is the only answer there is. A person NAMED here
    that this install does not know is refused: a wrong name must never be
    answered with someone else's keys. `person` is a person (acting.person(),
    acting.owner_of(a stored id)), never the stored id itself."""
    if person is None:
        acting.expect('credentials.of')         # asked for "whoever is acting" with nobody acting: noted
    who = acting.person() if person is None else person
    if who is None or who is acting.ONE or who is acting.EVERYONE:
        return credentials
    pid = acting.stamp(who)
    if pid is None or not _ID_RE.fullmatch(pid):        # it names a file: never anything but an id
        raise ValueError("not a person this install knows")
    with _others_lock:
        theirs = _others.get(pid)
        if theirs is None:
            theirs = _others[pid] = CredentialsManager(CONFIG_DIR / f'credentials.{pid}.json', migrate=False)
        return theirs
