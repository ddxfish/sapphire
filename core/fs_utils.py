"""Small filesystem helpers shared by writers that atomic-replace files.

Import-light on purpose (stdlib only): migration.py runs before the
prompt_manager singleton loads, so this module must not pull in core state.
"""
import errno
import logging
import os
import secrets
import shutil
import stat
import sys
import threading
import time
from pathlib import Path, PurePath
from urllib.parse import quote

logger = logging.getLogger(__name__)


def rmtree_robust(path):
    """shutil.rmtree that survives Windows read-only files.

    Plain `shutil.rmtree` crashes on Windows the first time it hits a
    read-only file (.pyc, git-set permissions, AV-locked caches). The
    onerror handler clears the read-only bit and retries the single
    delete — if that still fails, we swallow the exception so a broken
    file doesn't abort the whole removal and leave a half-deleted tree.
    """
    def _on_error(func, p, exc_info):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception as e:
            logger.warning(f"rmtree could not remove {p}: {e}")
    shutil.rmtree(path, onerror=_on_error)


def replace_with_retry(tmp_path: Path, target_path: Path,
                       attempts: int = 5, delay: float = 0.1):
    """Path.replace with a short retry loop.

    Windows raises PermissionError on replace() while another process holds
    the target open (AV scanner, editor, search indexer). A few 100ms
    retries outlast the common transient holders; the final attempt
    re-raises so callers still see a real lock. No-op cost on POSIX.
    """
    for _ in range(attempts - 1):
        try:
            tmp_path.replace(target_path)
            return
        except PermissionError:
            time.sleep(delay)
    tmp_path.replace(target_path)


def sync_dir(folder):
    """Flush a folder's own entry to the disk, so a rename inside it outlasts a
    power cut. Nothing to do on Windows (a folder cannot be opened there)."""
    if sys.platform == 'win32':
        return
    try:
        fd = os.open(str(folder), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def flush_to_disk(f):
    """Before a temp file is renamed over the real one: its bytes on the disk.
    Without it the rename is only safe against a crash of this process; a
    power cut can leave the real name on a file with nothing in it."""
    try:
        f.flush()
        os.fsync(f.fileno())
    except OSError as e:
        logger.warning(f"fsync failed (the write may not survive a power cut): {e}")


def write_whole(path, text, encoding='utf-8', mode=None):
    """Write a whole file so that a kill or a power cut leaves the old file or
    the new one, never half of either and never an empty one: a temp beside
    it, flushed to the disk, renamed over, the folder flushed. The rename
    alone was only safe against a crash of this process: after a power cut
    the name could point at a file whose bytes never reached the disk.
    Bytes go in as they are (no newline translation on Windows). `mode`:
    the file's permissions; not given, the file keeps the ones it has."""
    path = Path(path)
    tmp = path.with_name(f'{path.name}.tmp.{os.getpid()}.{secrets.token_hex(3)}')
    data = text.encode(encoding) if isinstance(text, str) else bytes(text)
    if mode is None:
        try:
            # ...made writable for its owner: a file someone marked read-only gave a temp
            # this process could not write to (Windows: nor replace), and the save failed.
            mode = stat.S_IMODE(os.stat(path).st_mode) | stat.S_IWUSR | stat.S_IRUSR
        except OSError:
            mode = None
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0),
                     0o666 if mode is None else mode)
        if mode is not None and sys.platform != 'win32':
            try:
                os.fchmod(fd, mode)             # the umask does not narrow a mode that was asked for
            except OSError:
                pass
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError as e:
                logger.warning(f"fsync failed for {path.name} (the write may not survive a power cut): {e}")
        replace_with_retry(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    sync_dir(path.parent)


def read_json(path, encoding='utf-8-sig'):
    """The parsed JSON of a file, told apart the way a caller must act on it.
    OSError: the file could not be READ (a mount that dropped, a lock, a
    disk error). That is not corruption: leave the file alone and write
    nothing over it. ValueError: it was read whole, twice the same, and it
    does not parse: that one is damaged. The second read is for a writer
    caught mid-replace and for a short read from a network share."""
    import json
    path = Path(path)
    raw = path.read_bytes()
    def parse(data):
        try:
            return json.loads(data.decode(encoding))
        except RecursionError as e:             # nested too deep to be ours
            raise ValueError(str(e)) from e
    try:
        return parse(raw)
    except ValueError:
        time.sleep(0.05)
        again = path.read_bytes()
        if again == raw:
            raise
        return parse(again)


def ro_uri(path) -> str:
    """The `file:` URI that opens a SQLite store read-only:
    sqlite3.connect(ro_uri(p), uri=True). Path.as_uri() puts a UNC host
    (\\\\server\\share\\...) in the URI authority, which sqlite refuses
    ("invalid uri authority") unless built with SQLITE_ALLOW_URI_AUTHORITY,
    so an install on a Windows share could never read its own stores. Here
    the authority stays empty and //server/share rides in the path, which
    the parser accepts. '#', '?' and '%' in the install path are
    percent-encoded: a bare f'file:{p}' truncated at the first one and
    opened (created!) a different file read-write."""
    p = path if isinstance(path, PurePath) else Path(path)
    if isinstance(p, Path):
        p = p.absolute()
    s = p.as_posix()
    if not s.startswith('/'):           # a Windows drive: /C:/...
        s = '/' + s
    return 'file://' + quote(s, safe='/:') + '?mode=ro'


def rw_uri(path) -> str:
    """The `file:` URI that opens a SQLite store that IS THERE, read-write, and
    never makes one: sqlite3.connect(rw_uri(p), uri=True) raises
    OperationalError for a file that is missing, where a plain connect
    silently makes an empty one under the name."""
    return ro_uri(path)[:-len('mode=ro')] + 'mode=rw'


DB_SIDECARS = ('-wal', '-shm', '-journal')


def move_db_aside(db_path, target) -> bool:
    """Rename a SQLite file to `target` WITH its sidecars (-wal, -shm, -journal).

    The sidecars belong to the file they were written for. Left behind, a
    stale -wal is replayed by SQLite into whatever file next takes the name
    (the old pages land on top of the new DB, integrity_check still 'ok'),
    and the copy that was moved aside loses its newest, un-checkpointed
    writes. All or nothing: if a sidecar cannot follow, everything is put
    back and False is returned, so the caller never builds beside a stray."""
    db_path, target = Path(db_path), Path(target)
    moved = []
    try:
        db_path.rename(target)
        moved.append((target, db_path))
        for suffix in DB_SIDECARS:
            src = db_path.with_name(db_path.name + suffix)
            if src.exists():
                dst = target.with_name(target.name + suffix)
                src.rename(dst)
                moved.append((dst, src))
        return True
    except Exception as e:
        logger.error(f"Could not move {db_path} aside to {target}: {e}")
        for now, was in reversed(moved):
            try:
                now.rename(was)
            except Exception as back:
                logger.critical(f"Could not put {now} back at {was}: {back}")
        return False


def file_sig(path):
    """What a later look compares to tell that a file was replaced or
    rewritten: (mtime in ns, size, inode). None when it is not there."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def read_json_waiting(path, tries=5, wait=0.1):
    """read_json for a store whose file other programs touch. A file that is
    THERE and cannot be opened is asked for again for half a second before
    the OSError is raised: on Windows a scanner, an indexer or a backup tool
    holds a file for a moment, and that is not a damaged file (hunt
    2026-12-13: a store that met it once at start called its file unreadable
    for the whole run). A file that is not there, or does not parse, is
    raised at once."""
    for n in range(tries):
        try:
            return read_json(path)
        except FileNotFoundError:
            raise
        except OSError:
            if n == tries - 1:
                raise
            time.sleep(wait)


def private_temp(path):
    """(temp path, a text file open for writing) beside `path`, for a file of
    secrets that is written whole and renamed into place. The name is no other
    writer's (two containers sharing a folder can have the same pid, so the
    pid alone is not enough), and the file is made 0600: it used to be made
    at the umask and tightened after every key was already in it."""
    path = Path(path)
    tmp = path.with_name(f'{path.stem}.{os.getpid()}.{secrets.token_hex(3)}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
    # newline='': what json.dump writes is what lands (Windows turned each \n into two bytes, and without
    # O_BINARY the descriptor did it once more)
    return tmp, os.fdopen(fd, 'w', encoding='utf-8', newline='')


def sweep_temps(path, older=60.0):
    """Remove what a save that died left beside `path`: private_temp()'s
    files, and the one shared `<stem>.tmp` of versions before it. Each is a
    whole copy of the secrets. Old ones only: another process may be saving."""
    path = Path(path)
    try:
        for old in [*path.parent.glob(f'{path.stem}.*.tmp'), path.with_suffix('.tmp')]:
            try:
                if time.time() - old.stat().st_mtime > older:
                    old.unlink()
            except OSError:
                pass
    except OSError:
        pass


_BUSY = {errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, errno.EDEADLK}     # a lock that is HELD (EACCES, EDEADLK: msvcrt)


class FreshLock:
    """The lock of a store that keeps a file's content in memory while OTHER
    processes may write the same file (two installs under one OS user share
    the config dir). It is used like the RLock it replaces. Each time a thread
    takes it from outside (not a nested take):
      - an OS lock on lock_file() is held for the block, so another process's
        read, change and save of the same file waits its turn;
      - refresh() runs, where the store re-reads the file if it changed.
    So the body of every `with store._lock:` works on what is on disk NOW, and
    its save cannot wipe what another process saved since this one last read.
    (Before 2026-12-04 each store read its file once and wrote its whole copy
    back: one use of a token in install B removed a token just made in A.)

    The OS lock is best effort. Where it cannot be had (a folder that is not
    there or not writable, a filesystem without locks, WAIT seconds behind a
    stuck holder) the block still runs, with the re-read and without the wait
    in line: what the store did before, minus the stale copy."""
    WAIT = 2.0

    def __init__(self, refresh, lock_file):
        self._lock = threading.RLock()
        self._depth = 0             # changed only by the thread that holds _lock
        self._refresh = refresh
        self._lock_file = lock_file
        self._fh = None
        self._no_locks_said = False

    def __enter__(self):
        self._lock.acquire()
        self._depth += 1
        try:
            if self._depth == 1:
                self._fh = self._os_lock()
                try:
                    self._refresh()
                except Exception as e:
                    logger.error(f"a store could not re-read its file before a change ({e}); it goes on with what it had")
        except BaseException:       # an interrupt while waiting: `with` never calls __exit__ for a failed __enter__
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        self._depth -= 1
        if self._depth == 0 and self._fh is not None:
            fh, self._fh = self._fh, None
            try:
                if sys.platform == 'win32':
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass                # closing it lets go as well
            try:
                fh.close()
            except Exception:
                pass
        self._lock.release()
        return False

    def _os_lock(self):
        try:
            fh = open(self._lock_file(), 'a+b')
        except Exception:
            return None
        deadline = time.monotonic() + self.WAIT
        while True:
            try:
                if sys.platform == 'win32':
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fh
            except OSError as e:
                # Only these mean "someone else holds it". Anything else (a
                # filesystem with no locks: ENOLCK, EOPNOTSUPP) will say the
                # same in 2 s, and every take would wait them out.
                if e.errno not in _BUSY:
                    if not self._no_locks_said:
                        self._no_locks_said = True
                        logger.warning(f"{getattr(fh, 'name', 'the lock file')} cannot be locked here ({e}); "
                                       f"this store goes on without the lock")
                elif time.monotonic() < deadline:
                    time.sleep(0.01)
                    continue
                else:
                    logger.warning(f"no turn at {getattr(fh, 'name', 'the lock file')} within {self.WAIT:g} s; going on without it")
            except Exception:
                pass
            try:
                fh.close()
            except Exception:
                pass
            return None


def aside_name(path) -> Path:
    """<name>.bad-<stamp> for a damaged store set aside: a name nothing has
    yet (a second one in the same second is -2, a third -3), in digits only,
    the shape the backup knows a set-aside copy by (core/backup.py)."""
    path = Path(path)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    aside, n = path.with_name(f"{path.name}.bad-{stamp}"), 1
    while aside.exists():
        n += 1
        aside = path.with_name(f"{path.name}.bad-{stamp}-{n}")
    return aside


class Held(OSError):
    """A store's file is THERE and could not be read: held open by another
    program, a mount that dropped, a disk error. It is not damaged. It is
    left as it is, and nothing is saved over it."""


class JsonFile:
    """One small JSON file this process reads whole and writes whole: a list
    of rows, a table of names, a layout. The rule each of them needs, and each
    had written its own half of (every one started empty on ANY failed read
    and then saved that over the person's file):

      not there        read() gives fresh(): a store that has nothing yet.
      could not be     read() raises Held, after asking again for half a
      READ             second. The file is not touched, and write() is refused
                       until a read of it has worked: what is in memory then
                       is not what the file holds.
      read, and        the file is moved aside as <name>.bad-<stamp> (aside_name:
      DAMAGED          a name of its own each time, the next one does not write
                       over this one), `damaged` is told, and read() gives fresh().
                       A file that can be neither moved nor copied aside is
                       Held: it is still the only copy.

    write() is whole-or-nothing and on the disk before the rename (write_whole).
    Not a lock: a store that several threads change keeps its own.
    `path` may be a callable (a module constant a test moves).
    `ok(value)`: is this parsed JSON the shape the store keeps? Not given: the
    same type as fresh()."""

    def __init__(self, path, fresh, ok=None, what='', mode=None, damaged=None, indent=2):
        self._path, self._fresh, self._ok = path, fresh, ok
        self.what = what or 'a store'
        self._mode, self._damaged, self._indent = mode, damaged, indent
        self.held = None            # why the last read failed, while nothing has been read since
        self.found = False          # the last read found a file and took its value
        self._absent = False        # the last look found NO file, and this object has not written one since

    @property
    def path(self) -> Path:
        return Path(self._path() if callable(self._path) else self._path)

    def read(self):
        path = self.path
        try:
            value = read_json_waiting(path)
        except FileNotFoundError:
            self.held, self.found, self._absent = None, False, True
            return self._fresh()
        except OSError as e:
            self.held, self.found = f"{type(e).__name__}: {e}", False
            raise Held(f"{self.what} ({path.name}) could not be read ({type(e).__name__}). It is left as it is, "
                       f"and nothing is saved over it.") from e
        except ValueError as e:
            return self._set_aside(path, f"it does not parse ({e})")
        fits = self._ok(value) if self._ok is not None else isinstance(value, type(self._fresh()))
        if not fits:
            return self._set_aside(path, "it is not in the shape this store keeps")
        self.held, self.found, self._absent = None, True, False
        return value

    def _set_aside(self, path, why):
        aside, moved = aside_name(path), True
        try:
            try:
                replace_with_retry(path, aside)
            except OSError:
                shutil.copy2(path, aside)       # held for a rename: a copy keeps it, and the next save replaces the original
                moved = False
        except OSError as e:
            self.held, self.found = f"damaged, and it could not be set aside ({type(e).__name__})", False
            raise Held(f"{self.what} ({path.name}) is damaged ({why}) and could not be set aside "
                       f"({type(e).__name__}), so nothing is saved over it.") from e
        self.held, self.found, self._absent = None, False, moved
        logger.error(f"{self.what} ({path.name}) is damaged: {why}. It was set aside as {aside.name} and starts empty.")
        if self._damaged is not None:
            try:
                self._damaged(aside.name, why)
            except Exception as e:
                logger.debug(f"the notice for a damaged {path.name} was not sent: {e}")
        return self._fresh()

    def write(self, value):
        if self.held:
            raise Held(f"{self.what} ({self.path.name}) is not saved: the file could not be read ({self.held}), "
                       f"and what is in memory is not what it holds.")
        import json
        path = self.path
        if self._absent and path.exists():
            # Not there when this store looked, and there now: a folder that was
            # away for a moment (a mount that dropped and came back), or another
            # program's file. Its content was never taken, so it is "not read".
            self.held = "it was not there when it was last looked at, and is there now"
            raise Held(f"{self.what} ({path.name}) is not saved: the file appeared since it was last looked at, "
                       f"and what it holds has not been read.")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_whole(path, json.dumps(value, indent=self._indent, ensure_ascii=False), mode=self._mode)
        self._absent = False
