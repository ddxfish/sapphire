"""The person this data folder belongs to: an id nobody types.

Minted once, by the first boot that finds none, and never rewritten. It lives
INSIDE user/ (a person's own in core/paths.py HOMES), so it travels with the
folder, with a backup and with a restore: the same data on another machine is
the same person. That is the opposite of the install id (core/instance.py),
which is kept out of user/ so that two Sapphires never share one.

Nothing reads it yet. It is what her rows will record as "whose" (v3 rung 3),
and the folder move reads it: the move never mints one of its own.

A file that is there but cannot be read is NEVER replaced. A new id would
orphan every row stamped with the old one, so person_id() answers None and
the log says so until someone looks.

Standard library only.
"""
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone

from core import paths

logger = logging.getLogger(__name__)

FILE = 'person-id.json'

_lock = threading.Lock()
_cache = {}           # the file's path -> id


def _read(path):
    try:
        pid = json.loads(path.read_text(encoding='utf-8-sig')).get('id')      # -sig: a BOM from a Notepad save must not hide the id
        return pid if isinstance(pid, str) and len(pid) == 32 else None
    except (OSError, ValueError, AttributeError):
        return None


def _mint(path):
    """Write a new id unless a file is already there. The whole text is on disk
    under a temp name before the hard link gives it its real one, and a link
    never overwrites: of two processes minting at once exactly one wins, and
    nobody can read half a file. (The same way as core/instance.py.)
    True when THIS call wrote the file."""
    body = json.dumps({'v': 1, 'id': uuid.uuid4().hex,
                       'created': datetime.now(timezone.utc).isoformat(timespec='seconds')})
    tmp = path.with_name(f'{path.stem}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp')
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)
            return True
        except FileExistsError:
            return False
        except OSError:               # no hard links on this filesystem
            try:
                with open(path, 'x', encoding='utf-8') as f:
                    f.write(body)
                    f.flush()
                    os.fsync(f.fileno())    # a crash must not leave an empty file: it would never be replaced
                return True
            except FileExistsError:
                return False
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _sweep(path):
    """A mint that died between its link and its unlink left its temp file: a
    SECOND NAME for the id file. A backup that meets the temp name first
    stores the id as a link to a file it leaves out, and the id is in no
    backup. Old ones only: another process may be minting right now."""
    try:
        for old in path.parent.glob(f'{path.stem}.*.tmp'):
            if time.time() - old.stat().st_mtime > 60:
                old.unlink()
    except OSError:
        pass


def _get(base, mint):
    path = paths.user(FILE, base=base)
    key = str(path)
    with _lock:
        if key in _cache:
            return _cache[key]
        try:
            if mint:
                _sweep(path)
            if mint and not path.exists() and _mint(path):
                logger.info(f"[PERSON] this data folder had no person id: one was written to {FILE}")
            if not path.exists():
                return None
            pid = _read(path)
        except Exception as e:
            logger.error(f"[PERSON] the person id is unavailable ({e}); nothing is stamped with one until it is")
            return None
        if pid is None:
            logger.error(f"[PERSON] {FILE} is there but cannot be read. It is left exactly as it is: a new id "
                         f"would cut her rows off from this person. Restore the file from a backup.")
            return None
        _cache[key] = pid
        return pid


def ensure(base=None):
    """The id, minted now if this data folder has none. Called once at start,
    before anything that could want to stamp a row. None when it can be
    neither read nor written."""
    return _get(base, mint=True)


def person_id(base=None):
    """The id, or None while there is none or it cannot be read. Never mints."""
    return _get(base, mint=False)
