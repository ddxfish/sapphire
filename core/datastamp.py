"""Which Sapphire last ran on this data folder.

`user/.stamp.json` = {"version": "2.18.0", "generation": 1, "highest": "2.18.0", "at": "...", "first": "..."}

`first` is when a stamping version first ran on this folder, kept for ever. It
is also the moment secrets left the data folder for the encrypted store, so a
backup can tell a file set aside before then from one set aside since.

Written at every start, once the folder has been opened by this version. It
rides in every backup, so an archive says what made it.

GENERATION is the number that matters. FROZEN: it is a JSON integer, always
(a version that wrote "2" or 2.0 would be opened by this one as its own).
A release that changes a stored format
in a way an older Sapphire would misread or trim (the vault's contents, a chat
store's shape, a settings map) raises it. A Sapphire that finds a HIGHER
generation than its own does not start: it would read newer data with older
rules and save what it understood over the rest. A higher VERSION alone is
only said, never refused: most releases change no format.

No stamp = a folder last run by a version older than 2.18.

Standard library only (core.versions has no imports): main.py and sapphire.py
ask here before anything else is imported, beside the layout check.
"""
import json
import os
import time
from pathlib import Path

from core.versions import is_newer

FILE = '.stamp.json'
GENERATION = 1


def read(user_dir):
    """The stamp as a dict, or None when there is none or it cannot be read
    as one. Never raises."""
    try:
        data = json.loads((Path(user_dir) / FILE).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def newer_generation(user_dir) -> int:
    """The generation a NEWER Sapphire left on this folder, or 0 when this
    version can open it (no stamp, an unreadable one, the same or a lower
    number). An unreadable stamp is not refused: this version writes the file
    at every start, so a torn one is likelier its own than a newer version's,
    and the layout check has already stopped a folder that was moved."""
    return generation_above(read(user_dir))


def generation_above(stamp) -> int:
    """The generation a stamp names when it is above this version's, else 0.
    Also asked of the stamp inside a backup archive (core/restore.py)."""
    n = stamp.get('generation') if isinstance(stamp, dict) else None
    if isinstance(n, int) and not isinstance(n, bool) and n > GENERATION:
        return n
    return 0


def refusal(n: int, version: str = '') -> str:
    return (f"This data folder was last used by a newer Sapphire{' (' + version + ')' if version else ''} that "
            f"keeps some of its files in a newer form (data generation {n}; this version reads {GENERATION}).\n"
            f"This version would misread them and save over what it did not understand, so it is not starting.\n"
            f"Nothing was touched. Start the newer version again, or restore a backup made by this one.")


def newer_version(user_dir, version: str) -> str:
    """The higher version that has run on this folder, or '' when this one
    is the newest it has seen."""
    was = read(user_dir) or {}
    for key in ('highest', 'version'):
        v = was.get(key)
        if isinstance(v, str) and is_newer(v, version):
            return v
    return ''


def write(user_dir, version: str) -> bool:
    """Stamp the folder as opened by `version`. Whole or not at all (a temp
    beside it, flushed, renamed). Never raises: a stamp that cannot be written
    stops nothing."""
    try:
        folder = Path(user_dir)
        try:
            (folder / FILE).read_bytes()
        except FileNotFoundError:
            pass
        except OSError:
            # There, and not readable this moment: read() says None for that too, and a
            # stamp written from None starts the folder's history over (`first`, `highest`,
            # the generation an older Sapphire is turned away by). Not written this time.
            return False
        was = read(folder) or {}
        highest = was.get('highest') if isinstance(was.get('highest'), str) else was.get('version')
        if not isinstance(highest, str) or not is_newer(highest, version):
            highest = version
        now = time.strftime('%Y-%m-%dT%H:%M:%S')
        data = {'version': version, 'generation': GENERATION, 'highest': highest, 'at': now,
                'first': was.get('first') if isinstance(was.get('first'), str) else now}
        path = folder / FILE
        tmp = folder / f'{FILE}.tmp.{os.getpid()}'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        from core.fs_utils import replace_with_retry
        replace_with_retry(tmp, path)       # Windows: a scanner holding the old stamp for a moment
        return True
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        return False
