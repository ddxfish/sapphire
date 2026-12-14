# core/devices/secret_store.py - Secrets that belong to devices (tmp/device-manager-plan.md)
#
# Not named secrets.py on purpose: that would shadow the standard library.
#
# SSH keys, passwords, device tokens. Own file beside credentials.json, so new
# code here can never damage the app's own credentials (that file is rewritten
# whole on every save). Same folder, same contract: outside user/, never in
# backups, scrambled with the machine-bound key - the scramble itself is the
# credentials manager's, not a copy.
#
# Plaintext leaves this module through ONE door: resolve(), which a transport
# calls at connect time. Everything else answers 'set' or 'not set'.
#
# File shape: {"devices": {device_id: {field: "enc:..."}}}

import json
import logging
import os
import re
import sys
from datetime import datetime

from core.setup import CONFIG_DIR
from core.settings_manager import _fsync_file, _fsync_dir
from core.fs_utils import replace_with_retry, file_sig, FreshLock, private_temp, sweep_temps, read_json_waiting
from core.credentials_manager import DecryptionError

logger = logging.getLogger(__name__)

SECRETS_FILE = CONFIG_DIR / 'device_secrets.json'
_ID_RE = re.compile(r'[a-z0-9][a-z0-9_-]{0,32}$')
_FIELD_RE = re.compile(r'[a-z0-9][a-z0-9_.-]{0,80}$')   # 'driver.field'

_data = None
_seen = None            # the file as it was last read or written here (core.fs_utils.file_sig)
_retry_at = 0.0         # it is there and could not be OPENED: looked at again after this (time.monotonic)
broken_error = None     # why the file can't be read; while set, every save is refused


def _keep_aside(sig):
    """A copy of the unreadable file beside it, named by the file's own time:
    one copy per version of it, however often it is met. The path, or ''."""
    try:
        import shutil
        stamp = datetime.fromtimestamp(sig[0] / 1e9).strftime('%Y%m%d_%H%M%S')
        kept = SECRETS_FILE.with_suffix(f'.json.corrupt.{stamp}')
        shutil.copy2(SECRETS_FILE, kept)
        return str(kept)
    except Exception as keep_err:
        logger.error(f"[DEVICE-SECRETS] could not keep a copy: {keep_err}")
        return ''


def _refresh():
    """With the lock just taken: read the file when it is not the one last
    read or written here. That is the first use, and every time another
    Sapphire under this OS user saved a device's secret since: this store
    used to read the file once and write its whole copy back, which removed
    theirs. Each version of the file is looked at once.

    A file that cannot be read is NEVER WRITTEN OVER (it used to be, at the
    next save: every device's stored secret gone). It is copied aside, what
    was already loaded is kept (or nothing, at boot), and every change is
    refused until the file reads again, is taken away, or start_fresh()."""
    global _data, _seen, broken_error, _retry_at
    import time
    if _data is not None and _retry_at and time.monotonic() < _retry_at:
        return                              # held open a moment ago: not asked on every use
    sig = file_sig(SECRETS_FILE)
    if _data is not None and sig == _seen:
        return
    first = _data is None
    if first:
        _data = {'devices': {}}
        sweep_temps(SECRETS_FILE)
    if sig is None:
        # Not there. At boot: no secrets yet. Later: gone for the moment an
        # editor takes to replace it (the next look finds what replaced it),
        # or taken away by hand, which also ends "unreadable".
        if broken_error:
            logger.info("[DEVICE-SECRETS] the unreadable file is gone: changes are allowed again")
        _seen, broken_error, _retry_at = None, None, 0.0
        return
    was_seen, _seen = _seen, sig
    try:
        loaded = read_json_waiting(SECRETS_FILE)
        if not isinstance(loaded, dict) or not isinstance(loaded.get('devices'), dict):
            raise ValueError("no 'devices' table")
    except FileNotFoundError:
        _seen = None
        return
    except OSError as e:
        # THERE, and it cannot be opened (a scanner's hold, a disk that is away): it may be whole.
        # Not "seen": it is looked at again in a few seconds, by itself. Nothing is copied aside
        # and nothing is saved over it meanwhile.
        _seen, _retry_at = was_seen, time.monotonic() + 5.0
        if not broken_error:
            logger.error(f"[DEVICE-SECRETS] {SECRETS_FILE} can't be opened right now ({e}); it is tried again")
        broken_error = (f"The stored secrets of your devices ({SECRETS_FILE}) can't be opened right now ({e}). "
                        "The file may be whole: Sapphire tries again by herself and won't save over the file.")
        return
    except Exception as e:
        _retry_at = 0.0
        logger.critical(f"[DEVICE-SECRETS] {SECRETS_FILE} is unreadable: {e}")
        kept = _keep_aside(sig)
        if kept:
            logger.critical(f"[DEVICE-SECRETS] unreadable file kept as {kept}")
        broken_error = (
            f"The stored secrets of your devices ({SECRETS_FILE}) can't be read ({e}). Sapphire is "
            + ("running without them" if first else "keeping the ones she already had")
            + " and won't save over the file. Fix the file (she reads it again by herself), or start fresh"
            + (f" (a copy is kept at {kept})." if kept else "."))
        return
    if broken_error:
        logger.info("[DEVICE-SECRETS] the file can be read again: changes are allowed again")
    _data, broken_error, _retry_at = loaded, None, 0.0


# Every read and change is made under this lock. Taking it follows the file
# (above) and holds an OS lock for the block (core.fs_utils.FreshLock).
_lock = FreshLock(_refresh, lambda: SECRETS_FILE.with_suffix('.lock'))


class Secrets:
    """One device's secrets, decrypted. Printing it never shows a value."""

    def __init__(self, device_id, values):
        self._device_id = device_id
        self._values = dict(values)

    def get(self, field, default=''):
        return self._values.get(field, default)

    def __contains__(self, field):
        return field in self._values

    def __bool__(self):
        return bool(self._values)

    def fields(self):
        return sorted(self._values)

    def scrub(self, text):
        """The text with every secret value (and each of its lines) replaced."""
        from core.redact import scrub
        return scrub(text, self._values.values())

    def __repr__(self):
        return f"<Secrets {self._device_id} fields={self.fields()} redacted>"

    __str__ = __repr__


def _crypto():
    from core.credentials_manager import credentials
    return credentials


def _load():
    """The table. Callers hold _lock, which has just brought it up to date."""
    if _data is None:
        _refresh()
    return _data


def _save():
    global _seen
    if broken_error:
        logger.error("[DEVICE-SECRETS] save refused: the file is unreadable - fix it or start fresh")
        return False
    tmp = None
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp, f = private_temp(SECRETS_FILE)          # this save's own, 0600 from the first byte
        with f:
            json.dump(_data, f, indent=2)
            _fsync_file(f)
        if sys.platform != 'win32':
            os.chmod(tmp, 0o600)
        wrote = file_sig(tmp)                         # what THIS save wrote (a rename keeps time, size and inode)
        replace_with_retry(tmp, SECRETS_FILE)
        _seen = wrote
        _fsync_dir(SECRETS_FILE.parent)
        return True
    except Exception as e:
        logger.error(f"[DEVICE-SECRETS] save failed: {e}")
        try:
            if tmp is not None:
                tmp.unlink()
        except Exception:
            pass
        return False


def unreadable():
    """Why the file can't be read (the words for the person), or None. Looks
    at the file."""
    with _lock:
        return broken_error


def start_fresh() -> str:
    """The repair for an unreadable file: begin again with no device secrets.
    Only while the file IS unreadable: the button that calls this stays on its
    notification after the file was fixed by hand, and a late click must not
    empty a file that reads. And only with a copy of the unreadable file kept."""
    global _data, _seen, broken_error, _retry_at
    with _lock:
        if not broken_error:
            return "The file can be read again. Nothing was changed."
        # Looked at again NOW. "Can't be read" is also a scanner's lock or a disk that was away for a
        # moment at start: the file is then whole, an unchanged file is not looked at twice by itself,
        # and this button wrote an empty store over every device's secret in it (hunt 2026-12-13; the
        # credentials file's button learned the same on 2026-12-04).
        try:
            loaded = read_json_waiting(SECRETS_FILE)
        except FileNotFoundError:
            loaded = None                   # gone: nothing to lose by starting fresh
        except OSError as e:
            raise RuntimeError(f"The file still cannot be READ ({e}). That is not a damaged file: it may be whole. "
                               "It was not replaced. Close whatever holds it open, or check the disk, and try again.")
        except ValueError:
            loaded = False                  # read whole, and it does not parse: damaged
        if isinstance(loaded, dict) and isinstance(loaded.get('devices'), dict):
            _data, _seen, broken_error, _retry_at = loaded, file_sig(SECRETS_FILE), None, 0.0
            return "The file can be read again, and was. Nothing was changed."
        if loaded is None:
            broken_error, _data, _seen, _retry_at = None, {'devices': {}}, None, 0.0
            return "Started fresh. There was no old file."
        kept = _keep_aside(_seen) if _seen else ''
        if not kept:
            raise RuntimeError("could not keep a copy of the unreadable file, so it was left as it is")
        was, broken_error = broken_error, None
        before, _data = _data, {'devices': {}}
        if not _save():
            _data, broken_error = before, was
            raise RuntimeError("could not write a fresh device secrets file")
    return (f"Started fresh. Your old file is kept as {kept}. "
            "Enter each device's password or key again in Settings > Devices.")


def _refused(what):
    """True while the file is unreadable (callers hold _lock): what is held
    then is not what is stored, so nothing is changed, and nothing is called
    done that would come back when the file is fixed."""
    if broken_error:
        logger.error(f"[DEVICE-SECRETS] {what} refused: the file is unreadable - fix it or start fresh")
        return True
    return False


def _ok(device_id, field=None):
    if not _ID_RE.fullmatch(str(device_id or '')):
        logger.warning(f"[DEVICE-SECRETS] bad device id {device_id!r}")
        return False
    if field is not None and not _FIELD_RE.fullmatch(str(field or '')):
        logger.warning(f"[DEVICE-SECRETS] bad field name {field!r}")
        return False
    return True


def put(device_id, field, value):
    """Store one secret, scrambled. An empty value is refused - use clear()."""
    if not _ok(device_id, field) or not isinstance(value, str) or not value:
        return False
    try:
        scrambled = _crypto().scramble(value)
    except Exception as e:
        logger.error(f"[DEVICE-SECRETS] cannot scramble {device_id}.{field}: {e}")
        return False
    if not scrambled.startswith('enc:'):
        logger.error(f"[DEVICE-SECRETS] refusing to store {device_id}.{field} unscrambled")
        return False
    with _lock:
        if _refused(f"storing {device_id}.{field}"):
            return False
        devices = _load()['devices']
        before = devices.get(device_id, {}).get(field)
        devices.setdefault(device_id, {})[field] = scrambled
        if _save():
            return True
        if before is None:      # the save failed: memory must match the disk
            devices[device_id].pop(field, None)
            if not devices[device_id]:
                devices.pop(device_id, None)        # and no empty row left for a later save to write
        else:
            devices[device_id][field] = before
        return False


def clear(device_id, field):
    """Forget one secret. True when it is gone (also when it never existed).
    False while the file is unreadable, as put, delete and rename are."""
    if not _ok(device_id, field):
        return False
    with _lock:
        if _refused(f"clearing {device_id}.{field}"):
            return False
        devices = _load()['devices']
        row = devices.get(device_id)
        if not row or field not in row:
            return True
        before = row.pop(field)
        if not row:
            devices.pop(device_id, None)
        if _save():
            return True
        devices.setdefault(device_id, {})[field] = before
        return False


def delete(device_id):
    """Forget every secret of a device (the device was deleted)."""
    if not _ok(device_id):
        return False
    with _lock:
        if _refused(f"forgetting {device_id}"):
            return False
        devices = _load()['devices']
        before = devices.pop(device_id, None)
        if before is None or _save():
            return True
        devices[device_id] = before
        return False


def rename(old_id, new_id):
    """Move a device's secrets to its new name. Never overwrites."""
    if not _ok(old_id) or not _ok(new_id):
        return False
    with _lock:
        if _refused(f"renaming {old_id}"):
            return False
        devices = _load()['devices']
        if old_id == new_id or old_id not in devices:
            return True
        if new_id in devices:
            logger.warning(f"[DEVICE-SECRETS] rename {old_id} -> {new_id}: target has secrets")
            return False
        devices[new_id] = devices.pop(old_id)
        if _save():
            return True
        devices[old_id] = devices.pop(new_id)
        return False


def status(device_id):
    """{field: 'set' | 'undecryptable'} - never a value."""
    if not _ok(device_id):
        return {}
    with _lock:
        row = dict(_load()['devices'].get(device_id, {}))
    out = {}
    for field, scrambled in row.items():
        try:
            _crypto().unscramble_strict(scrambled)
            out[field] = 'set'
        except Exception:
            out[field] = 'undecryptable'
    return out


def resolve(device_id):
    """The device's secrets in the clear, for a transport about to connect.
    Raises DecryptionError naming the field when one cannot be read."""
    if not _ok(device_id):
        return Secrets(str(device_id), {})
    with _lock:
        row = dict(_load()['devices'].get(device_id, {}))
    values = {}
    for field, scrambled in row.items():
        try:
            values[field] = _crypto().unscramble_strict(scrambled)
        except Exception as e:
            raise DecryptionError(
                f"The stored {field} of device '{device_id}' cannot be read on this "
                f"machine. Enter it again in Settings > Devices.") from e
    return Secrets(device_id, values)


def readable():
    """({device id: {field: value}}, [(device id, field)] that will not
    unscramble on this machine, why the file can't be read or None). Every
    device's secrets in the clear, for the person's own download
    (core/keys_export.py), the only caller. Changes nothing."""
    from core.credentials_manager import UNREADABLE
    with _lock:
        held = {d: (dict(row) if isinstance(row, dict) else None) for d, row in _load()['devices'].items()}
        why = broken_error
    # Unscrambled as the credentials are (their manager's readable(): no salt
    # is made, a salt put back by hand is tried), in one pass.
    rows, lost = _crypto().readable_of(held)
    for device_id, row in list(rows.items()):
        if row is None:                 # a row of a shape this version does not know: said, never dropped
            rows[device_id] = UNREADABLE
            lost.append((device_id, '(all of it)'))
    return rows, [tuple(p) for p in lost], why


def reload():
    """Drop the in-memory copy; the next call reads the file again."""
    global _data, _seen, broken_error
    with _lock:
        _data, _seen, broken_error = None, None, None
