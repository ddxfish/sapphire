"""Taking a data folder back from a newer Sapphire.

A later Sapphire moves the data folder into a new layout (core/layout.py).
Before it does, it keeps a copy of the folder as it was, in `.rollback/`
inside it, with a manifest that says what the copy is. Going back is that
copy, as it was, under this version. Nothing is reversed and nothing is
merged: what was made after the move is set aside whole, in
`.rollback/after-<stamp>/`, until the person deletes it.

This version knows nothing about the newer layout. The manifest says it all:

  .rollback/manifest-<stamp>.json
    {"format": 1, "stamp": "<stamp>", "sha256": "<of the archive>",
     "unpacked_bytes": 123, "data_version": "2.18.0", "moved_by": "3.0.0",
     "back_to": {"version": "2.18.0", "commit": "<sha>"},
     "stays": ["<top-level name>", ...],
     "carry": [{"from": "<path in the newer tree>", "to": "<its old place>"}, ...]}
  .rollback/before-<stamp>.tar.gz    the copy: a gzip tar of the folder, shaped like every backup
  .rollback/go-ahead.json            {"format": 1, "stamp": ..., "by": ..., "at": <seconds>}: a person
                                     asked (tools/rollback.py). Good for an hour.

`carry` is what the copy never held (models, caches): each is moved from the
newer tree back to its old place, when nothing is there. `stays` are names at
the top of the folder that are not swapped at all.

The swap never renames the data folder itself (a mount point in a container)
and never writes over or deletes anything of the person's:

  unpack   the copy, inside .rollback/. Nothing of the person's has moved yet.
  out      every top-level entry -> .rollback/after-<stamp>/
  in       every unpacked entry  -> the top of the folder
  carry    the left-out things back
  seal     updates put on hold, the layout marker back to this version's,
           the go-ahead and the journal removed

From `out` on, a journal (.swap-journal.json) holds the plan and the phase. A
start that finds it goes on from there, by what is on the disk. Because the
phase is recorded, something found under a name that was already set aside
can only have been made since (an old runner writes a fresh settings file):
it is set aside too, in .rollback/strays-<stamp>/, never written over.

Standard library only: sapphire.py asks here with the instance lock held,
before anything is imported that opens the folder.
"""
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
from pathlib import Path

from core import layout
from core.fs_utils import rmtree_robust, sync_dir, write_whole
from core.versions import is_newer, parse_version

FORMAT = 1                      # of the manifest, the go-ahead and the journal
DIR = '.rollback'
JOURNAL = '.swap-journal.json'
MOVE_JOURNAL = '.move-journal.json'
STATUS = '.status.json'
GO_AHEAD = 'go-ahead.json'
HOLD = 'hold.json'
GO_AHEAD_LIFE = 3600
TOOL = 'python tools/rollback.py'
ARC = 'user'                    # the one folder the copy holds, as every backup does
# Never swapped: the way back's own folder and files, and the old lock file.
ALWAYS_STAY = (DIR, layout.MARKER, JOURNAL, STATUS, '.instance.lock', '.config')
PHASES = ('out', 'in', 'carry', 'seal')
_STAMP = re.compile(r'[0-9A-Za-z][0-9A-Za-z_-]{0,39}')
_SHA256 = re.compile(r'[0-9a-f]{64}')


class Refused(Exception):
    """Not done, and nothing was changed. The words are for the person."""


class Stuck(Exception):
    """Half done, and it cannot go on by itself. The words say what to do."""


# ── the files ──

def _roll(user) -> Path:
    return Path(user) / DIR


def _after(user, stamp) -> Path:
    return _roll(user) / f'after-{stamp}'


def _unpacked(user, stamp=None) -> Path:
    return _roll(user) / 'unpack'           # short: on Windows every path in the copy has to fit under it


def _strays(user, stamp) -> Path:
    return _roll(user) / f'strays-{stamp}'


def archive(user, stamp) -> Path:
    return _roll(user) / f'before-{stamp}.tar.gz'


def _there(path) -> bool:
    return os.path.lexists(str(path))


def _json(path):
    """A file's JSON object, None when it is not there. ValueError when it is
    there and is not one; OSError when it cannot be read."""
    try:
        raw = Path(path).read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return None
    try:
        data = json.loads(raw)
    except RecursionError as e:
        raise ValueError(str(e))
    if not isinstance(data, dict):
        raise ValueError('not an object')
    return data


def _put(path, data) -> None:
    """One of our own files, whole or not at all."""
    write_whole(path, json.dumps(data, indent=1))


def _gone(path) -> None:
    """Remove one of OUR OWN files or folders (the go-ahead, the journal, what
    was unpacked). Never asked of anything of the person's."""
    path = Path(path)
    if path.is_dir() and not _link(path):
        rmtree_robust(path)                 # a read-only file in it (Windows) does not stop the rest
        if _there(path):
            raise OSError(f"{path} could not be removed: a file in it is held open or protected")
    else:
        try:
            path.unlink()                   # a link is removed as the link it is
        except FileNotFoundError:
            pass


def _link(path) -> bool:
    """A symlink, or a Windows junction (not seen by is_symlink, and Path.is_junction is only there from
    Python 3.12): the name under its resolved parent is the thing itself, unless the thing is a link."""
    path = Path(path)
    if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
        return True
    try:
        return os.path.normcase(str(path.resolve())) != os.path.normcase(str(path.parent.resolve() / path.name))
    except OSError:
        return False


def planted(user, stamp=None) -> str:
    """Words when one of the way back's own folders is a link, or not a
    folder: everything done "inside" it would land somewhere else, outside
    the data folder. Nothing is done through one."""
    rels = [DIR] + ([f'{DIR}/after-{stamp}', f'{DIR}/strays-{stamp}', f'{DIR}/unpack'] if stamp else [])
    for rel in rels:
        p = Path(user).joinpath(*rel.split('/'))
        if _there(p) and (_link(p) or not p.is_dir()):
            return (f"{rel} in the data folder is a link or is not a folder. The way back keeps its files there and "
                    f"does nothing through a link: what it moved would leave the data folder.\n"
                    f"Put a real folder there (or remove the link) and ask again.")
    return ''


def to_console(words) -> None:
    """Said where the person or the log will see it. A console that cannot
    show a character in a file name (Windows, cp1252) must not end the start."""
    try:
        print(words, file=sys.stderr, flush=True)
    except Exception:
        try:
            print(str(words).encode('ascii', 'backslashreplace').decode('ascii'), file=sys.stderr, flush=True)
        except Exception:
            pass


def _move(src, dst) -> None:
    """One rename, never onto something that is there (a POSIX rename would
    silently replace a file). Only this process moves things here: the
    instance lock is held. A short wait for a scanner that has it open."""
    if _there(dst):
        raise FileExistsError(f"{dst} is already there")
    for _ in range(19):
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            time.sleep(0.25)
    os.rename(src, dst)


def _status(user, state, **more) -> None:
    """Why it did not start, or what was done: for the person, and for the page a container shows."""
    try:
        _put(Path(user) / STATUS, {'what': 'rollback', 'state': state, 'at': time.strftime('%Y-%m-%dT%H:%M:%S'), **more})
    except Exception:
        pass


def _safe_rel(rel) -> bool:
    """A path inside the folder: relative, forward slashes, no '..', nothing odd."""
    if not isinstance(rel, str) or not rel or len(rel) > 400 or '\\' in rel or ':' in rel or rel.startswith('/'):
        return False
    return all(p and p not in ('.', '..') and p == p.strip() for p in rel.split('/'))


def _plain_name(name) -> bool:
    return _safe_rel(name) and '/' not in name


def _link_on_the_way(base: Path, rel: str) -> bool:
    """Whether a folder ABOVE base/rel is a link (the last name may be one:
    a link is moved as the link it is)."""
    at = base
    for part in rel.split('/')[:-1]:
        at = at / part
        if at.is_symlink() or (hasattr(at, 'is_junction') and at.is_junction()):
            return True
    return False


def _config_name(user) -> str:
    """The top-level name the machine's config folder sits in, on an install
    that keeps it inside the data folder (the managed image): the instance
    lock's own file is in there, open."""
    try:
        from core.setup import get_config_dir
        return Path(get_config_dir()).resolve().relative_to(Path(user).resolve()).parts[0]
    except Exception:
        return '.config'


# ── what is there ──

def manifests(user) -> list:
    """The stamps a manifest is there for, oldest first."""
    try:
        names = os.listdir(_roll(user))
    except OSError:
        return []
    out = [n[len('manifest-'):-len('.json')] for n in names if n.startswith('manifest-') and n.endswith('.json')]
    return sorted(s for s in out if _STAMP.fullmatch(s))


def half_done(user) -> str:
    """Words when a going-back was begun on this folder and is not finished, else ''."""
    if not _there(Path(user) / JOURNAL):
        return ''
    return ("Taking this data folder back from a newer Sapphire was begun and is not finished.\n"
            "Sapphire goes on with it when it starts. Nothing is lost: every file is in the data folder or "
            f"under {DIR}/ inside it.")


def last_refusal(user) -> str:
    """What the last attempt to go back said, when it was refused, else ''."""
    try:
        s = _json(Path(user) / STATUS) or {}
    except (OSError, ValueError):
        return ''
    if s.get('what') == 'rollback' and s.get('state') == 'refused' and isinstance(s.get('reason'), str):
        return f"The last attempt to go back ({s.get('at', '?')}) was refused: {s['reason'][:1500]}"
    return ''


def go_ahead(user, now=None) -> dict:
    """The go-ahead a person gave, when it is good. Refused, in words, when one
    is there and is not good; None when there is none."""
    try:
        data = _json(_roll(user) / GO_AHEAD)
    except (OSError, ValueError) as e:
        raise Refused(f"The go-ahead ({DIR}/{GO_AHEAD}) cannot be read ({e}).")
    if data is None:
        return None
    fmt, stamp, at = data.get('format'), data.get('stamp'), data.get('at')
    if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt < 1:
        raise Refused("The go-ahead names no format.")
    if fmt > FORMAT:
        raise Refused(f"The go-ahead is in a newer form (format {fmt}) than this version reads ({FORMAT}).")
    if not isinstance(stamp, str) or not _STAMP.fullmatch(stamp):
        raise Refused("The go-ahead does not say which copy to go back to.")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        raise Refused("The go-ahead does not say when it was given.")
    now = time.time() if now is None else now
    if now - at > GO_AHEAD_LIFE:
        raise Refused(f"The go-ahead was given more than an hour ago ({int((now - at) // 60)} minutes): it has run out.")
    if at - now > 300:
        raise Refused("The go-ahead is dated in the future: this machine's clock has changed since it was given.")
    return data


def withdraw(user) -> bool:
    """Take the go-ahead back. True when there was one."""
    path = _roll(user) / GO_AHEAD
    had = _there(path)
    try:
        _gone(path)
    except OSError:
        pass
    return had


def _sweep(user) -> None:
    """What an unpacking that was refused or cut short left: only ever a copy of the archive."""
    try:
        for name in os.listdir(_roll(user)):
            if name == 'unpack':
                _gone(_roll(user) / name)
    except OSError:
        pass


def read_manifest(user, stamp) -> dict:
    """The manifest for a stamp, checked. Refused, in words."""
    if not isinstance(stamp, str) or not _STAMP.fullmatch(stamp):
        raise Refused("That is not the name of a copy.")
    name = f'{DIR}/manifest-{stamp}.json'
    try:
        m = _json(_roll(user) / f'manifest-{stamp}.json')
    except (OSError, ValueError) as e:
        raise Refused(f"The copy's manifest ({name}) cannot be read ({e}).")
    if m is None:
        raise Refused(f"There is no copy named {stamp} to go back to (no {name}).")
    fmt = m.get('format')
    if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt < 1:
        raise Refused(f"The copy's manifest ({name}) names no format.")
    if fmt > FORMAT:
        raise Refused(f"The copy's manifest is in a newer form (format {fmt}) than this version reads ({FORMAT}).\n"
                      f"Update this version to the newest release of its line first; that one knows how to go back.")
    if m.get('stamp') != stamp:
        raise Refused(f"The manifest {name} is about another copy ({m.get('stamp')!r}).")
    if not isinstance(m.get('sha256'), str) or not _SHA256.fullmatch(m['sha256'].lower()):
        raise Refused(f"The manifest {name} does not hold the copy's checksum.")
    if parse_version(m.get('data_version')) is None or not isinstance(m.get('data_version'), str):
        raise Refused(f"The manifest {name} does not say which Sapphire the copy's data is from.")
    size = m.get('unpacked_bytes')
    if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
        raise Refused(f"The manifest {name} gives a size that is not a number.")
    stays = m.get('stays', [])
    if not isinstance(stays, list) or not all(_plain_name(n) for n in stays):
        raise Refused(f"The manifest {name} lists a name to leave in place that is not a plain name.")
    carry = m.get('carry', [])
    if not isinstance(carry, list):
        raise Refused(f"The manifest {name} has a carry list that is not a list.")
    pairs = []
    for c in carry:
        frm, to = (c.get('from'), c.get('to')) if isinstance(c, dict) else (None, None)
        if not _safe_rel(frm) or not _safe_rel(to):
            raise Refused(f"The manifest {name} would carry something from or to a path outside the data folder.")
        if os.path.normcase(to.split('/')[0]) in {os.path.normcase(n) for n in ALWAYS_STAY}:
            raise Refused(f"The manifest {name} would carry something into {to.split('/')[0]}, which is never swapped.")
        pairs.append([frm, to])
    return {**m, 'sha256': m['sha256'].lower(), 'stays': list(stays), 'carry': pairs}


def _sha256(path, log) -> str:
    h, done, size, said = hashlib.sha256(), 0, os.path.getsize(path), time.monotonic()
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            done += len(chunk)
            if time.monotonic() - said > 5:
                said = time.monotonic()
                log(f"  checking the copy: {done * 100 // max(size, 1)}%")
    return h.hexdigest()


def check(user, version, stamp=None, log=print) -> dict:
    """Everything that can be known before anything is changed. Returns the
    manifest. Refused, in words, when this folder cannot be taken back by this
    version as things are. Changes nothing."""
    user = Path(user)
    if _there(user / MOVE_JOURNAL):
        raise Refused("The newer Sapphire's move of this data folder is not finished (its journal is still there).\n"
                      "Start the newer version again and let it finish or undo the move; then go back.")
    moved = layout.moved_to(user)
    if moved <= 0:
        raise Refused("This data folder is not in a newer layout: there is nothing to go back from."
                      if moved == 0 else layout.refusal(moved))
    if stamp is None:
        try:
            mark = _json(user / layout.MARKER) or {}
        except (OSError, ValueError):
            mark = {}
        have = manifests(user)
        stamp = mark.get('move') if mark.get('move') in have else (have[-1] if have else None)
        if stamp is None:
            raise Refused(f"The newer Sapphire left no copy to go back to (no manifest in {DIR}/ inside the data folder).\n"
                          "The other way back is a backup this version made: see \"Restoring by hand\" in docs/BACKUPS.md.")
    m = read_manifest(user, stamp)
    bad = planted(user, stamp)
    if bad:
        raise Refused(bad)
    if is_newer(m['data_version'], version):
        raise Refused(f"The copy holds data from Sapphire {m['data_version']}, which is newer than this version ({version}).\n"
                      f"Go back to {m['data_version']} or later: this version would misread some of it.")
    arc = archive(user, stamp)
    if not arc.is_file():
        raise Refused(f"The copy itself is not there ({DIR}/{arc.name}). Without it there is nothing to go back to.")
    if _there(_after(user, stamp)) and any(os.scandir(_after(user, stamp))):
        raise Refused(f"{DIR}/{_after(user, stamp).name}/ is already there and holds files: this copy was gone back to "
                      f"before. Move that folder away first if you mean to do it again.")
    size = os.path.getsize(arc)
    need = (m['unpacked_bytes'] if isinstance(m.get('unpacked_bytes'), int) else size * 3) + (64 << 20)
    free = shutil.disk_usage(user).free
    if free < need:
        raise Refused(f"There is not enough room to unpack the copy: about {need >> 20} MB is needed and "
                      f"{free >> 20} MB is free on the data folder's disk.")
    log(f"Checking the copy the newer Sapphire kept ({DIR}/{arc.name}, {max(size >> 20, 1)} MB)...")
    if _sha256(arc, log) != m['sha256']:
        raise Refused(f"The copy ({DIR}/{arc.name}) is not the file its manifest describes (the checksum differs): "
                      f"it was changed or damaged after it was made. It is not used.")
    try:
        from core import restore
        restore.validate_tar(arc)           # its names, and that it is not itself in a newer form
    except Exception as e:
        raise Refused(f"The copy ({DIR}/{arc.name}) cannot be used: {e}")
    return m


def give(user, stamp, by) -> None:
    """The go-ahead: what tools/rollback.py writes once check() has passed and
    the person has said yes. Sapphire takes the folder back at its next start."""
    _put(_roll(user) / GO_AHEAD, {'format': FORMAT, 'stamp': stamp, 'by': str(by)[:60], 'at': time.time()})


# ── the swap ──

def _unpack(user, m, log) -> Path:
    import tarfile
    from core import restore
    dest = _unpacked(user, m['stamp'])
    if _there(dest):
        try:
            _gone(dest)                     # what an earlier try left: it is only ever a copy of the archive
        except OSError as e:
            raise Refused(f"What an earlier try unpacked could not be removed ({e}). Delete {DIR}/{dest.name} in the "
                          f"data folder by hand, then ask again.")
    dest.mkdir(parents=True)
    log("Unpacking the copy...")
    with tarfile.open(archive(user, m['stamp']), 'r:gz') as tar:
        restore._extract(tar, dest, True)
    if not (dest / ARC).is_dir():
        raise Refused("The copy holds no data folder.")
    _to_disk(dest)                          # the copy's bytes on the disk before anything of the person's moves
    return dest / ARC


def _to_disk(folder) -> None:
    if hasattr(os, 'sync'):
        os.sync()
        return
    for base, _dirs, files in os.walk(folder):      # Windows has no sync(): each file by itself
        for name in files:
            try:
                with open(os.path.join(base, name), 'r+b') as f:
                    os.fsync(f.fileno())
            except OSError:
                pass                        # a read-only file: its bytes get there when the system writes them


def _plan(user, m, fresh: Path) -> dict:
    norm = os.path.normcase
    stays = {norm(n) for n in (*ALWAYS_STAY, _config_name(user), *m['stays'])}
    live = sorted(os.listdir(user))
    out = [n for n in live if norm(n) not in stays and not os.path.ismount(user / n)]
    left = {norm(n) for n in live} - {norm(n) for n in out}        # what stays where it is, a mount point too
    arrived = sorted(os.listdir(fresh))
    into = [n for n in arrived if norm(n) not in stays and norm(n) not in left]
    if os.name == 'posix':
        # A folder goes to another parent only when this user may write IN it (its ".." changes). Found
        # now, it is a refusal; found half way, it would be a start that fails at the same file for ever.
        for base, names, where in ((user, out, 'the data folder'), (fresh, into, 'the copy')):
            for n in names:
                p = base / n
                if p.is_dir() and not p.is_symlink() and not os.access(p, os.W_OK):
                    raise Refused(f"{n} in {where} is a folder this user may not write in, so it cannot be moved. "
                                  f"Make it writable (chmod u+w) and ask again.")
    return {'format': FORMAT, 'what': 'rollback', 'stamp': m['stamp'], 'phase': 'out', 'started': time.time(),
            'moved_by': str(m.get('moved_by') or '')[:40], 'out': out, 'in': into,
            'stayed': sorted(n for n in live if n not in out),
            'not_brought': sorted(n for n in arrived if norm(n) in stays or norm(n) in left),
            'carry': m['carry'], 'not_carried': [], 'strays': []}


def _aside(user, j, path: Path, log) -> None:
    """Something under a name that was already set aside or is about to be
    filled: made since the swap began. Kept, beside the newer tree."""
    home = _strays(user, j['stamp'])
    home.mkdir(parents=True, exist_ok=True)
    dst, n = home / path.name, 1
    while _there(dst):
        n += 1
        dst = home / f'{path.name}.{n}'
    _move(path, dst)
    j['strays'].append(dst.name)
    _put(Path(user) / JOURNAL, j)           # so a later start's record still names it
    log(f"  {path.name} appeared in the data folder while it was being taken back; it is kept in {DIR}/{home.name}/")


def _out(user, j, log) -> None:
    after = _after(user, j['stamp'])
    after.mkdir(parents=True, exist_ok=True)
    log(f"Setting the newer Sapphire's files aside ({len(j['out'])} entries) in {DIR}/{after.name}/ ...")
    for name in j['out']:
        if _there(after / name):
            continue                        # set aside before a stop
        if _there(user / name):
            _move(user / name, after / name)
        else:
            log(f"  {name} was no longer there")
    sync_dir(after)
    sync_dir(user)


def _in(user, j, log) -> None:
    fresh = _unpacked(user, j['stamp']) / ARC
    log(f"Putting the data folder back as it was ({len(j['in'])} entries)...")
    quiet = {os.path.normcase(n) for n in ALWAYS_STAY}
    for name in j.get('not_brought', []):
        if os.path.normcase(str(name)) not in quiet:
            log(f"  {name} in the copy is NOT put back: that name stays as it is now (a mounted volume, the machine's "
                f"own folder, or named by the newer version). The copy still holds it: {DIR}/before-{j['stamp']}.tar.gz")
    for name in j['in']:
        if _there(fresh / name):
            if _there(user / name):
                _aside(user, j, user / name, log)
            _move(fresh / name, user / name)
        elif not _there(user / name):
            raise Stuck(f"{name} is neither in the unpacked copy nor in the data folder: something removed it while the "
                        f"folder was being taken back.\nThe copy itself is whole ({DIR}/before-{j['stamp']}.tar.gz) and "
                        f"the newer tree is in {DIR}/after-{j['stamp']}/. Nothing else was lost.")
    norm = os.path.normcase
    ours = {norm(n) for n in (*j['in'], *j['stayed'], *ALWAYS_STAY, _config_name(user))}
    for name in sorted(os.listdir(user)):
        if norm(name) not in ours and not os.path.ismount(user / name):
            _aside(user, j, user / name, log)
    sync_dir(user)


def _carry(user, j, log) -> None:
    after, left = _after(user, j['stamp']), []
    for frm, to in j['carry']:
        src, dst = after.joinpath(*frm.split('/')), user.joinpath(*to.split('/'))
        if not _there(src):
            continue                        # carried before a stop, or the newer tree never had it
        why = ''
        if _there(dst):
            why = 'a volume is mounted at its old place' if os.path.ismount(dst) else 'the copy holds its own'
        elif _link_on_the_way(after, frm) or _link_on_the_way(user, to):
            why = 'a link is on the way to it'
        else:
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                _move(src, dst)
            except OSError as e:
                why = f'{type(e).__name__}: {e}'
        if why:
            left.append({'from': frm, 'to': to, 'why': why[:200]})
            log(f"  not carried back: {to} ({why}); it is in {DIR}/{after.name}/{frm}")
    j['not_carried'] = left
    sync_dir(user)


def hold_updates(user, reason) -> bool:
    """Updates stay off for this data folder until the person lifts it
    (core/updater.py reads the file: nothing is offered or installed while it
    is there). A hold already there is left as it is. True when one is there
    when this returns."""
    roll = _roll(user)
    if _there(roll / HOLD):
        return True
    roll.mkdir(parents=True, exist_ok=True)
    _put(roll / HOLD, {'reason': reason, 'by': 'rollback', 'at': time.time()})
    return True


def _seal(user, j, version, log) -> None:
    roll = _roll(user)
    newer = j.get('moved_by') or 'a newer version'
    hold_updates(user, f"This install was taken back from Sapphire {newer} to {version} on "
                       f"{time.strftime('%Y-%m-%d')}. What the newer version made since then is kept in "
                       f"the data folder under {DIR}/after-{j['stamp']}/ until you delete it. Updates "
                       f"stay off until you lift this.")
    try:
        mark = _json(user / layout.MARKER) or {}
    except ValueError:                      # (a marker that cannot be READ stops the start: it is tried again,
        mark = {}                           #  and its other fields are not lost to a hiccup)
    if mark.get('layout') != layout.KNOWN:
        mark.update(went_back={'stamp': j['stamp'], 'from': newer, 'at': time.strftime('%Y-%m-%dT%H:%M:%S'),
                               'layout': mark.get('layout'), 'last_opened': mark.get('last_opened')},
                    layout=layout.KNOWN, last_opened=version)
        _put(user / layout.MARKER, mark)
    _gone(roll / GO_AHEAD)
    try:
        _gone(_unpacked(user, j['stamp']))
    except OSError as e:                    # only ever a copy of the archive: it does not hold the start up
        log(f"  what was left of the unpacked copy could not be removed ({e}); delete {DIR}/unpack by hand")
    quiet = {os.path.normcase(n) for n in ALWAYS_STAY}
    _status(user, 'done', stamp=j['stamp'], version=version, kept=f"{DIR}/after-{j['stamp']}",
            not_carried=j.get('not_carried', []), strays=j.get('strays', []), stayed=j.get('stayed', []),
            not_brought=[n for n in j.get('not_brought', []) if os.path.normcase(str(n)) not in quiet])
    _gone(user / JOURNAL)
    sync_dir(user)


def _go_on(user, j, version, log) -> None:
    """From the journal's phase to the end. Each phase can be run again."""
    bad = planted(user, j['stamp'])
    if bad:
        raise Stuck(bad)
    for name in os.listdir(user):           # what a kill inside a write of OUR OWN files left: half a copy of one
        if any(name.startswith(f'{own}.tmp.') for own in (JOURNAL, STATUS, layout.MARKER)):
            try:
                (user / name).unlink()
            except OSError:
                pass
    _status(user, 'under way', stamp=j['stamp'], phase=j['phase'], version=version)
    steps = {'out': _out, 'in': _in, 'carry': _carry}
    for phase in PHASES[PHASES.index(j['phase']):]:
        if j['phase'] != phase:
            j['phase'] = phase
            _put(user / JOURNAL, j)
        if phase == 'seal':
            _seal(user, j, version, log)
        else:
            steps[phase](user, j, log)


def _read_journal(user) -> dict:
    try:
        j = _json(Path(user) / JOURNAL)
    except (OSError, ValueError) as e:
        raise Stuck(f"The journal of the going-back (.swap-journal.json in the data folder) cannot be read ({e}).\n"
                    f"Nothing is lost: every file is in the data folder or under {DIR}/ inside it.")
    fmt = (j or {}).get('format')
    if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt > FORMAT:
        raise Stuck(f"The going-back on this data folder was begun by another Sapphire (journal format {fmt!r}). "
                    f"Start that version to finish it.")
    lists = all(isinstance(j.get(k), list) for k in ('out', 'in', 'carry', 'stayed', 'strays'))
    if j.get('phase') not in PHASES or not lists or not isinstance(j.get('stamp'), str) or not _STAMP.fullmatch(j['stamp']) \
            or not all(_plain_name(n) for n in (*j['out'], *j['in'], *j['stayed'])) \
            or {os.path.normcase(n) for n in (*j['out'], *j['in'])} & {os.path.normcase(n) for n in ALWAYS_STAY} \
            or not all(isinstance(n, str) for n in j['strays']) \
            or not all(isinstance(c, list) and len(c) == 2 and _safe_rel(c[0]) and _safe_rel(c[1]) for c in j['carry']):
        raise Stuck("The journal of the going-back (.swap-journal.json in the data folder) is not one this version wrote.\n"
                    f"Nothing is lost: every file is in the data folder or under {DIR}/ inside it.")
    j['moved_by'] = str(j.get('moved_by') or '')[:40]
    left = j.get('not_carried')             # report only: what the carry step found (it finds it again when it runs)
    j['not_carried'] = [c for c in left if isinstance(c, dict)] if isinstance(left, list) else []
    return j


def take_back(user, version, log=print) -> None:
    """The whole going-back, on a good go-ahead. Refused before anything of
    the person's has moved; after that it goes on, now or at the next start."""
    user = Path(user)
    ga = go_ahead(user)
    if ga is None:
        raise Refused("Nobody asked for this data folder to be taken back.")
    try:
        m = check(user, version, stamp=ga['stamp'], log=log)
    except OSError as e:
        raise Refused(f"The copy could not be read ({type(e).__name__}: {e}).")
    try:
        fresh = _unpack(user, m, log)
        j = _plan(user, m, fresh)
        _put(user / JOURNAL, j)             # from here on it is finished, never undone
    except Refused:
        raise
    except Exception as e:
        raise Refused(f"The copy could not be unpacked ({type(e).__name__}: {e}).")
    _go_on(user, j, version, log)


def in_the_slot(user, version, log=print):
    """Asked by sapphire.py at every start, with the instance lock held. None:
    nothing to do, or the folder was taken back; go on starting. A number:
    stop with this exit code; why has been said."""
    user = Path(user)
    begun = _there(user / JOURNAL)
    if not begun and not (layout.moved_to(user) > 0 and _there(_roll(user) / GO_AHEAD)):
        return None
    bad = planted(user)
    if bad:                                 # before anything is read, removed or made in there
        _status(user, 'refused', reason=bad, version=version)
        log(bad)
        return 44
    try:
        if begun:
            log("Taking this data folder back from a newer Sapphire was begun before: going on with it.")
            _go_on(user, _read_journal(user), version, log)
        else:
            log("A go-ahead is there: taking this data folder back from the newer Sapphire.")
            take_back(user, version, log)
    except Refused as e:
        withdraw(user)
        _sweep(user)
        _status(user, 'refused', reason=str(e), version=version)
        log(f"{e}\nNothing was changed, and the go-ahead was withdrawn. To ask again: {TOOL}")
        return 44
    except Stuck as e:
        _status(user, 'refused', reason=str(e), version=version)
        log(str(e))
        return 44
    except OSError as e:
        log(f"Taking the data folder back stopped half way ({type(e).__name__}: {e}).\n"
            f"Nothing is lost: every file is in the data folder or under {DIR}/ inside it. It goes on at the next start; "
            f"if a file is held open, close whatever holds it first.")
        return 1
    except Exception as e:                  # nothing of ours should get here; a start that loops on it helps nobody
        words = f"Taking the data folder back failed in a way this version did not expect ({type(e).__name__}: {e})."
        if _there(user / JOURNAL):
            words += f"\nNothing is lost: every file is in the data folder or under {DIR}/ inside it."
        else:
            withdraw(user)
            _sweep(user)
            words += f"\nNothing was changed, and the go-ahead was withdrawn. To ask again: {TOOL}"
        _status(user, 'refused', reason=words, version=version)
        log(words)
        return 44
    log(f"The data folder is back as it was before the newer Sapphire moved it. What that version made since is kept "
        f"in {DIR}/ inside it (after-...), and updates are on hold until you lift that on the Updates card (Dashboard).")
    return None
