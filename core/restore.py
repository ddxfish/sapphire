# core/restore.py — apply a staged backup over user/ at boot, BEFORE any DB opens.
#
# Flow: the web endpoint validates + decrypts + stages a plaintext .tar.gz into
# user_restore/ and writes pending_restore.json, then requests a restart. main.py
# calls apply_pending_restore() BEFORE re-spawning sapphire.py — the one window
# where nothing holds user/ open — so the swap is OFFLINE and safe. The current
# user/ is preserved as user.old for rollback; a broken restore never loops.
import errno
import json
import posixpath
import logging
import os
import shutil
import tarfile
import time
from pathlib import Path

from core.fs_utils import DB_SIDECARS, replace_with_retry, rmtree_robust, sync_dir, write_whole
from core import paths

logger = logging.getLogger(__name__)

RESTORE_DIR = paths.beside("user_restore")
MARKER = RESTORE_DIR / "pending_restore.json"
STAGED = RESTORE_DIR / "pending.tar.gz"
USER = paths.user()
USER_NEW = paths.beside("user.new")
USER_OLD = paths.beside("user.old")
USER_OLD_PREV = paths.beside("user.old.prev")
# Outcome of the last restore, written by apply_pending_restore() at boot and
# surfaced to the UI on reconnect. Lives in user_restore/ (survives the swap,
# gitignored, never in a backup).
RESULT = RESTORE_DIR / "last_restore_result.json"
REQUEST_LIFE = 24 * 3600        # a restore that was asked for and not applied within a day is not applied later


def _write_result(ok: bool, source: str = "", error: str = "", kept: int = 0, left: int = 0, not_kept=()):
    try:
        RESTORE_DIR.mkdir(parents=True, exist_ok=True)
        RESULT.write_text(json.dumps({
            "ok": bool(ok), "source": source, "error": error,
            # what a backup never holds (_keep_in_place): how many folders and
            # files stayed in place; how many the archive ALSO held (its copy
            # was restored, the newer one is in user.old); which could not be
            # moved and are in user.old (the first few names)
            "kept": int(kept or 0), "left": int(left or 0),
            "not_kept": [str(n)[:200] for n in list(not_kept or ())[:12]], "not_kept_count": len(list(not_kept or ())),
            "ts": time.strftime("%Y-%m-%d_%H%M%S"),
        }), encoding="utf-8")
    except Exception:
        pass  # feedback is best-effort; never let it break the boot


def read_restore_result(clear: bool = False):
    """Return the last restore outcome dict, or None. clear=True removes it."""
    if not RESULT.exists():
        return None
    try:
        data = json.loads(RESULT.read_text(encoding="utf-8"))
    except Exception:
        RESULT.unlink(missing_ok=True)
        return None
    if clear:
        RESULT.unlink(missing_ok=True)
    return data


def validate_tar(path):
    """Confirm `path` is a gzip tar rooted at `user/`, with no path-traversal in
    member NAMES (the safety floor for the trusted/fully-trusted extract). Returns
    sorted top-level entries. Link/device safety is enforced at extract time by the
    tarfile filter (strict for uploads). Raises ValueError / tarfile.TarError."""
    import sys
    _WIN_RESERVED = ({'con', 'prn', 'aux', 'nul'}
                     | {f'com{i}' for i in range(1, 10)}
                     | {f'lpt{i}' for i in range(1, 10)})
    with tarfile.open(path, "r:gz") as t:
        names = t.getnames()
        from core import datastamp, layout
        inside = {f"{_ARC}/{layout.MARKER}": "layout", f"{_ARC}/{datastamp.FILE}": "stamp"}   # their names in the archive
        marks = {}
        for n in names:         # by what the name comes to on disk: "user//.stamp.json" lands on the same file
            what = inside.get(posixpath.normpath(n))
            if what:
                marks[what] = _small_member(t, n)       # the last one wins, as it does when the archive is unpacked
    _refuse_newer(marks)
    for n in names:
        if n.startswith("/") or ".." in Path(n).parts:
            raise ValueError(f"unsafe path in archive: {n}")
        # Windows shapes the POSIX check never sees: drive-relative names
        # ('D:evil') escape containment, backslash '..' segments dodge the
        # Path.parts test above.
        if (len(n) > 1 and n[1] == ':') or '\\..' in n or n.startswith('..\\'):
            raise ValueError(f"unsafe path in archive: {n}")
        # Reserved device names (CON, NUL, COM1…) abort a Windows extract
        # mid-way with a cryptic OSError — refuse up front with a real
        # message. Linux restores of the same archive still work.
        if sys.platform == 'win32':
            for part in Path(n).parts:
                if part.split('.')[0].lower() in _WIN_RESERVED:
                    raise ValueError(
                        f"archive contains a Windows-reserved filename "
                        f"('{n}') — restore it on Linux, rename that file, "
                        f"and re-create the backup")
                # A Linux-made backup can hold names Windows can't (a colon
                # also makes an alternate data stream): refuse up front, not
                # mid-extract with a bare OSError (hunt 20).
                if any(c in part for c in ':*?"<>|') or (part != part.rstrip('. ')):
                    raise ValueError(
                        f"archive contains a name Windows can't hold ('{n}') — restore it "
                        f"on Linux, or rename that file there and make the backup again")
    roots = sorted({n.split("/", 1)[0] for n in names if n})
    if "user" not in roots:
        raise ValueError("archive has no top-level user/ folder")
    return roots


_ARC = "user"       # the one folder a backup archive holds


class NewerBackup(ValueError):
    """A whole, good backup that a newer Sapphire made in a form this version
    does not open. Its words are for the person as they are."""


def _small_member(tar, name):
    """The text of one small file of the archive. '' when it is not a plain
    file (a folder or a link by that name: a restore unpacks no link, so no
    marker arrives) or is not text. None when it is a file too large to be
    what it is named: that one WOULD be unpacked, unread."""
    try:
        m = tar.getmember(name)
        if not m.isfile():
            return ''
        if m.size > 65536:
            return None
        return tar.extractfile(m).read().decode('utf-8-sig')
    except (KeyError, OSError, ValueError, AttributeError, tarfile.TarError):
        return ''


def _refuse_newer(marks: dict) -> None:
    """A backup says what made it: the layout marker and the data stamp ride
    inside it (.layout.json and .stamp.json of its user folder; `marks` holds
    the text of each that is there). One from a NEWER layout
    or a newer data generation is refused HERE, before anything is staged:
    restored, it was swapped in, nothing started (this version refuses such
    a folder at its start), and the way back was by hand. A higher version
    alone restores: its files read the same."""
    from core import datastamp, layout
    if None in marks.values():
        raise NewerBackup("This backup holds a layout marker or a data stamp far larger than this version writes. It "
                          "was not made by this version, and it is not restored.")
    if "layout" in marks:
        n = layout.of_text(marks["layout"])
        if n == layout.UNREADABLE:
            raise NewerBackup("This backup holds a layout marker this version cannot read: it was made by a newer "
                              "Sapphire. Restore it with that version.")
        if n:
            raise NewerBackup(f"This backup was made by a newer Sapphire, after it moved the data folder to a newer "
                              f"layout (layout {n}). This version cannot open it. Restore it with that version.")
    if "stamp" in marks:
        try:
            stamp = json.loads(marks["stamp"])
        except (ValueError, RecursionError):
            stamp = None
        gen = datastamp.generation_above(stamp)
        if gen:
            who = f" ({stamp.get('version')})" if isinstance(stamp.get('version'), str) else ''
            raise NewerBackup(f"This backup was made by a newer Sapphire{who} that keeps some of its files in a newer "
                              f"form (data generation {gen}; this version reads {datastamp.GENERATION}). This version "
                              f"would misread them. Restore it with that version.")


# ── What a backup does not hold, a restore does not touch ───────────────────
# A restore swaps the whole data folder for the archive's. Everything a backup
# leaves out (downloaded models, her browser's logins, a plugin's media, the
# person's own excluded folders, this machine's MCP and health tokens) went
# into user.old with the rest, and the third restore after that deleted it.
# "Left out of backups" meant "lost at the next restore": 39 GB of models to
# download again, and since plugins can keep their media out (2026-12-09), a
# person's finished videos. The list is made HERE, in the running app (it
# needs the plugins' declarations and the person's patterns, which the runner
# that applies the restore does not have), and rides in the marker.
_NOT_KEPT = ('half-written and set-aside files', "this machine's config folder")     # the second has its own step below


def left_out_now(user_dir=None) -> list:
    """Every folder and file in the data folder that a backup leaves out right
    now, by the backup's own rule (core/backup._excluded_why): whole folders
    where the rule takes a folder, single files where it takes files. Paths
    relative to user/, forward slashes. Never raises: a list that cannot be
    made is empty, and the restore is then the plain swap it always was."""
    out = []
    try:
        from core import backup
        patterns = backup._exclude_patterns_setting()
        root = str(user_dir or USER)

        def stays(rel):
            why = backup._excluded_why(rel, patterns)
            if why is None:
                return None
            return not (why.get('kind') == 'always' and why.get('name') in _NOT_KEPT)

        for folder, dirs, files in os.walk(root):
            here = os.path.relpath(folder, root).replace(os.sep, '/')
            here = '' if here == '.' else here + '/'
            walk_into = []
            for d in dirs:
                if os.path.islink(os.path.join(folder, d)):
                    out.append(here + d)        # a link: no backup holds one (the archive filter drops links), so it stays
                    continue
                verdict = stays(here + d)
                if verdict is None:
                    walk_into.append(d)         # not left out as a folder: look inside
                elif verdict:
                    out.append(here + d)        # the whole folder stays
            dirs[:] = walk_into
            for f in files:
                if os.path.islink(os.path.join(folder, f)) or stays(here + f):
                    out.append(here + f)
    except Exception as e:
        logger.warning(f"[Restore] could not list what backups leave out ({type(e).__name__}): this restore keeps nothing in place")
        return []
    return out


def _keep_in_place(rels, old_user: Path, new_user: Path, log=print) -> dict:
    """After the swap: move back what a backup never holds, from the folder
    that was just set aside into the restored one. {'kept', 'left', 'failed'}.

    A path the restored folder lacks is moved whole. A FOLDER both have is
    merged: an older archive may hold part of it (made while its plugin's
    "include in backups" was on, or before the person excluded it), and
    skipping the whole folder left everything made since only in user.old,
    unsaid, to be deleted two restores later (the re-check of 2026-12-09).
    A FILE both have is the archive's to restore: the live copy stays in
    user.old and is counted in `left`. One that cannot be moved stays in
    user.old and is named in `failed`. Never raises."""
    out = {'kept': 0, 'left': 0, 'failed': []}

    def failed(rel, e):
        out['failed'].append(rel)
        log(f"[Restore] could not keep '{rel}' in place ({type(e).__name__ if isinstance(e, Exception) else e}): it is in user.old")

    def merge(src: Path, dst: Path, rel: str):
        if not os.path.lexists(dst):
            # A database's journal is that database's. The live -wal moved in beside the ARCHIVE's copy of
            # the database would be replayed into it at the next open: it stays with the one it belongs to.
            for suffix in DB_SIDECARS:
                if src.name.endswith(suffix) and os.path.lexists(dst.with_name(dst.name[:-len(suffix)])):
                    out['left'] += 1
                    return
            dst.parent.mkdir(parents=True, exist_ok=True)
            replace_with_retry(src, dst, attempts=5, delay=0.2)
            out['kept'] += 1
        elif src.is_dir() and not src.is_symlink() and dst.is_dir() and not dst.is_symlink():
            for name in sorted(os.listdir(src)):
                try:
                    merge(src / name, dst / name, f"{rel}/{name}")
                except Exception as e:
                    failed(f"{rel}/{name}", e)
        else:
            out['left'] += 1                    # the archive holds this one: its copy is the one restored

    for rel in rels if isinstance(rels, list) else []:
        try:
            # A path INSIDE the data folder and nothing else. The names come
            # from the live folder: a colon, a backslash or a tilde in one is
            # a file's own name on Linux ("render 10:30.mp4"), not a reason to
            # leave it behind.
            if not isinstance(rel, str) or not rel:
                continue
            parts = rel.split('/')
            if any(p in ('', '.', '..') for p in parts) or os.path.isabs(rel) or Path(rel).drive or Path(rel).anchor:
                failed(rel, 'not a path inside the data folder')
                continue
            src = old_user / rel
            if not os.path.lexists(src):
                continue
            merge(src, new_user / rel, rel)
        except Exception as e:
            failed(str(rel), e)
    return out


def _keep_marker() -> Path:
    return RESTORE_DIR / "pending_keep.json"


def _finish_keep(log=print):
    """A keep step that a stop interrupted (the swap was done, the request's
    marker already gone): finish it at the next start. Without this the list
    was lost with the marker and those folders stayed in user.old for good."""
    marker = _keep_marker()
    if not marker.exists():
        return None
    try:
        info = json.loads(marker.read_text(encoding="utf-8"))
        stats = _keep_in_place(info.get("keep"), USER_OLD, USER, log)
        _write_result(True, str(info.get("source") or ""), kept=stats['kept'], left=stats['left'], not_kept=stats['failed'])
        log(f"[Restore] finished keeping in place what backups never hold ({stats['kept']} kept)")
    except Exception as e:
        log(f"[Restore] could not finish keeping things in place ({type(e).__name__}): they are in user.old")
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def request_restore(staged_tar, source: str = "", trusted: bool = False) -> None:
    """Record a pending restore — `staged_tar` is an already-validated plaintext
    .tar.gz; it's moved into place and a marker written for main.py to apply.
    `trusted` = the user's own backup (restore faithfully, symlinks and all);
    False = an uploaded archive (extract under the strict 'data' filter)."""
    why = cannot_swap()
    if why:
        raise RuntimeError(why)
    RESTORE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        RESTORE_DIR.chmod(0o700)   # holds plaintext staging — owner-only
    except OSError:
        pass
    staged_tar = Path(staged_tar)
    if staged_tar != STAGED:
        if STAGED.exists():
            STAGED.unlink()
        shutil.move(str(staged_tar), str(STAGED))
    try:
        STAGED.chmod(0o600)
    except OSError:
        pass
    write_whole(MARKER, json.dumps({        # whole or not at all: a torn request cost the staged archive
        "staged": str(STAGED), "source": source, "trusted": bool(trusted),
        "ts": time.strftime("%Y-%m-%d_%H%M%S"),
        "keep": left_out_now(),             # what backups never hold: it stays in place (an older runner ignores this)
    }))


def _extract(tar, dest, trusted):
    # Extract regular files + dirs ONLY — skip symlinks/hardlinks/devices. They
    # leak target paths, need admin to recreate on Windows, and aren't data. New
    # backups no longer capture them; old/uploaded archives still might.
    members = [m for m in tar.getmembers() if m.isfile() or m.isdir()]
    filt = "fully_trusted" if trusted else "data"
    try:
        tar.extractall(dest, members=members, filter=filt)
    except TypeError:
        tar.extractall(dest, members=members)


CONFIG = '.config'      # the machine's config folder, on an install that keeps it inside the data folder


def config_name() -> str:
    """The name, at the top of user/, of the folder the machine's config
    folder is in, on an install that keeps it inside the data folder: `.config`
    on the managed image (XDG_CONFIG_HOME=<user>/.config), and whatever else
    an operator pointed it at. `.config` when it is outside, or cannot be told."""
    try:
        from core.setup import CONFIG_DIR
        return CONFIG_DIR.resolve().relative_to(USER.resolve()).parts[0]
    except Exception:
        return CONFIG


def _is_a_link(folder) -> bool:
    """Whether the folder ITSELF is a link to somewhere else: a symlink, or on
    Windows a junction (which needs no admin, so it is what people use to put
    the data on another drive, and which os.path.islink does not see before
    Python 3.12). Asked by resolving: the folder's own name under its
    resolved parent is the folder, unless the folder is a link."""
    try:
        p = Path(folder)
        if os.path.islink(p):
            return True
        return os.path.normcase(str(p.resolve())) != os.path.normcase(str(p.parent.resolve() / p.name))
    except OSError:
        return False


def cannot_swap() -> str:
    """Why an in-app restore cannot work on this install, or ''. A folder
    that is itself a mount point (the data volume of a container, mounted AT
    user/) cannot be renamed aside while it is mounted: the swap would only
    fail after the restart, having cost the person a restart and a staged
    copy of their whole backup. Said before anything is staged."""
    import os
    try:
        if _is_a_link(USER):
            return ("The data folder is a link to another place on this install. The swap would replace the link, "
                    "not the folder it points to. Restore by hand with Sapphire stopped: see \"Restoring by hand\" "
                    "in the Backups documentation.")
        if os.path.ismount(USER):
            return ("The data folder is a mounted volume on this install (a container's data volume), and a mounted "
                    "folder cannot be swapped while it is in use. Restore by hand with the container stopped: see "
                    "\"Restoring by hand\" in the Backups documentation.")
    except OSError:
        pass
    return _older_runner()


def _older_runner() -> str:
    """The runner applies a restore with the code IT started with, and after
    an update it is still the version from before until Sapphire is stopped
    and started. An older runner swaps the folder by its own, older rules
    (no resume after a stop, nothing kept in place), so the restore waits
    for a full restart. '' when there is no runner, or it is this version."""
    if not os.environ.get('SAPPHIRE_INSTANCE_LOCK'):
        return ''                               # no runner: whichever starts next applies it with its own code
    theirs = os.environ.get('SAPPHIRE_RUNNER_VERSION', '')
    try:
        mine = (paths.PROJECT_ROOT / 'VERSION').read_text(encoding='utf-8').strip()
    except OSError:
        return ''
    if theirs == mine:
        return ''
    return ("Sapphire was updated since it was last fully started, and the part that applies a restore is still "
            f"the version from before ({theirs or 'older than 2.18'}). Stop Sapphire completely (launcher Stop, or "
            "the service) and start it again, then restore.")


def _same_files(a: Path, b: Path) -> bool:
    """Do two trees hold the same files with the same bytes (and the same links)?"""
    import filecmp
    import os

    def listing(root):
        return {p.relative_to(root).as_posix(): p for p in root.rglob('*') if p.is_symlink() or p.is_file()}
    la, lb = listing(a), listing(b)
    if la.keys() != lb.keys():
        return False
    for k in la:
        if la[k].is_symlink() or lb[k].is_symlink():
            if not (la[k].is_symlink() and lb[k].is_symlink() and os.readlink(la[k]) == os.readlink(lb[k])):
                return False
        elif not filecmp.cmp(la[k], lb[k], shallow=False):
            return False
    return True


def _keep_this_machines_config(live_user: Path, new_user: Path, log=print) -> bool:
    """The config folder is this MACHINE'S (the login, the API tokens, the
    credential store and the salt that unscrambles it): a restore never
    brings one and never takes one away.

    Where it lives inside the data folder (the managed image), swapping
    user/ would swap it too. An archive made since rung 4-9h holds none, so
    the app would come back with no login at all and its setup page open to
    whoever reached it first; an older archive holds the one it was made
    with, and would put old keys and an old password back over today's. So
    whatever the archive carried there is dropped, and the live folder is
    copied into the tree that is about to become user/ and compared file by
    file (a folder that is a link is made as the same link). RAISES when
    that cannot be done: the caller then restores nothing. The old user/
    keeps its own copy, as the rollback point it is. True when one was kept."""
    import os
    names = {CONFIG, config_name()}
    kept = False
    for name in sorted(names):
        staged, live = new_user / name, live_user / name
        if staged.is_symlink() or staged.is_file():
            staged.unlink()
        elif staged.exists():
            log("[Restore] the backup carried a config folder from the install it was made on (its login and keys): "
                "left out, this machine's are kept")
            rmtree_robust(staged)
            if staged.exists():
                raise OSError("the config folder the backup carried could not be removed from the copy being restored")
        if live.is_symlink():
            os.symlink(os.readlink(live), staged)        # the same link: it points at where this machine keeps it
            kept = True
        elif live.is_dir():
            try:
                shutil.copytree(live, staged, symlinks=True)
            except Exception as e:
                raise OSError(f"this machine's config folder (the login and the saved keys) could not be copied into "
                              f"the data being restored: {e}") from e
            if not _same_files(live, staged):
                raise OSError("this machine's config folder (the login and the saved keys) could not be carried over whole")
            kept = True
    return kept


# ── The swap resumes ─────────────────────────────────────────────────────────
# The swap is four renames (the old rollback point aside, the live folder
# aside, the restored one in). A stop between two of them left the request's
# marker in place, and the next start applied the whole request again from the
# top: the folder that had been LIVE was rotated into user.old.prev (the
# rollback point before it deleted), and the keep step then looked for the
# models and media in the wrong folder; the restore after that deleted them
# (found 2026-12-09). So the swap writes down what the folders were before its
# first rename, and a start that finds that journal goes on from where the
# folders are. The journal is the last thing removed.

def _journal() -> Path:
    return RESTORE_DIR / "swap.json"


def _gone() -> Path:
    """Where the oldest rollback point waits while a swap is under way. It is
    deleted only once the swap is done: it used to be deleted first, so a
    restore that then failed (a file held open on Windows) had cost it."""
    return RESTORE_DIR / "rollback.gone"


def _drop(path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def _read(path):
    """A marker's dict, or None when it cannot be read as one."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _ident(path):
    """What a rename keeps: the folder's device and inode. None when the
    folder is not there or the filesystem gives no inode."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_dev, st.st_ino] if st.st_ino else None


def _swap(j: dict) -> None:
    """The renames, each done only if the folders say it has not been. The
    folders' being there decides, because it cannot lie: the restored copy
    waits under its own name until the LAST rename, and the live name is
    free from the moment the live folder is set aside until that rename.
        copy waits, live name taken  = nothing set aside yet
        copy waits, live name free   = set aside; only the last rename is left
        no copy,    live name taken  = done (or the copy was deleted, below)
    What the folders WERE (device and inode, in the journal) is used for the
    one case their being there cannot tell: the copy is gone and the folder
    under the live name is still the one that was live. Inode numbers are not
    kept by every filesystem (FAT, exFAT, some network mounts hand out new
    ones after a restart), so nothing else rests on them."""
    new_user = paths.user(base=USER_NEW)
    if not new_user.is_dir():
        if USER.exists() and not (j.get('live') and _ident(USER) == j.get('live')):
            return                              # the restored folder is in place: all of it was done
        raise ValueError("the restored copy (user.new) is gone, so there is nothing to swap in")
    live = j.get('live')
    if USER.exists() and live and _ident(USER) != live and _ident(USER_OLD) == live:
        # The live folder WAS set aside (user.old is it), and the folder under
        # its name is one made since: a start without the runner, which opens
        # a missing folder as a new install. Taken for the live one, the real
        # data went on to user.old.prev, one restore from deletion. It is not
        # the live folder: it is kept, beside, and the last rename goes ahead.
        stray = USER.with_name(f"{USER.name}.stray.{time.strftime('%Y%m%d_%H%M%S')}")
        logger.error(f"[Restore] a data folder was made while the real one was set aside; it is kept as {stray.name}")
        replace_with_retry(USER, stray, attempts=20, delay=0.25)
    elif USER.exists():
        # Not yet set aside, so a user.old that is there is the rollback
        # point of the restore BEFORE this one: it moves to .prev (and the
        # one before it goes), so restoring twice does not lose the first.
        # Windows: one open handle under these trees (Explorer, an AV scan,
        # an editor) fails a bare rename: the retried replaces outlast the
        # passing ones, and a real lock still stops the restore, by name.
        if USER_OLD.exists():
            if USER_OLD_PREV.exists():
                if _gone().exists():
                    rmtree_robust(_gone())      # an earlier restore's, never cleared
                try:
                    replace_with_retry(USER_OLD_PREV, _gone(), attempts=20, delay=0.25)
                except OSError as e:
                    if e.errno != errno.EXDEV:
                        raise                       # a file held open: the restore stops, the rollback point stays
                    rmtree_robust(USER_OLD_PREV)    # it cannot wait there (another disk): it goes now, as it always did
            replace_with_retry(USER_OLD, USER_OLD_PREV, attempts=20, delay=0.25)
        if USER.exists():
            replace_with_retry(USER, USER_OLD, attempts=20, delay=0.25)
            try:
                USER_OLD.chmod(0o700)   # full plaintext copy of private data — owner-only
            except OSError:
                pass
    replace_with_retry(new_user, USER, attempts=20, delay=0.25)   # AV scans a fresh tree


def _finish_swap(j: dict, log=print):
    """From the journal on: the renames, then the request is used up, then
    what backups never hold is moved back, then the journal goes. Every step
    can be done twice, so a stop anywhere is finished by running this again."""
    # A journal that could not be read says nothing: the request's own marker,
    # while it is still there, knows the source and what to keep in place.
    asked = (_read(MARKER) or {}) if MARKER.exists() else {}
    j = {**{k: asked.get(k) for k in ("source", "keep", "staged")}, **j}
    source = str(j.get("source") or "")
    try:
        _swap(j)
    except Exception as e:
        # Put back what was moved: the live folder first, then the rollback point's name.
        if USER_OLD.exists() and not USER.exists():
            try:
                replace_with_retry(USER_OLD, USER, attempts=40, delay=0.25)
            except Exception as back:
                # The data folder is whole, under the name user.old, and
                # nothing is under its own. The journal STAYS: the next start
                # goes on from here (the copy goes in, or this is tried
                # again). main.py does not start the app meanwhile (stranded):
                # it would make an empty data folder in the real one's place.
                log(f"[Restore] FAILED ({e}), and the data folder could not be put back ({back}). It is whole, "
                    f"as user.old. Sapphire is not started on an empty folder in its place: this is tried again.")
                _write_result(False, source, f"{e}; the data folder could not be put back ({back}) and is in user.old")
                return False
        if j.get("had_old") and not USER_OLD.exists() and USER_OLD_PREV.exists():
            try:
                replace_with_retry(USER_OLD_PREV, USER_OLD)
            except Exception:
                pass
        if j.get("had_prev") and not USER_OLD_PREV.exists() and _gone().exists():
            try:
                replace_with_retry(_gone(), USER_OLD_PREV)
            except Exception:
                pass
        _fail(j.get("staged"), source, e, log)
        return False
    sync_dir(USER.parent)
    try:                                # the swap is done: the oldest rollback point goes now
        if _gone().exists():
            rmtree_robust(_gone())      # (read-only files on Windows: a plain rmtree left the old data there)
    except Exception:
        pass
    shutil.rmtree(USER_NEW, ignore_errors=True)
    _drop(j.get("staged") or STAGED)        # the whole backup in plaintext: nothing reads it again
    _drop(MARKER)
    stats = _keep_in_place(j.get("keep"), USER_OLD, USER, log)
    _keep_the_folders_id(log)
    log("[Restore] applied — what it replaced is in user.old (delete it once you're happy)"
        + (f"; {stats['kept']} folder(s) and file(s) that backups never hold stayed in place" if stats['kept'] else "")
        + (f"; {stats['left']} that this backup also holds were restored from it (the newer copies are in user.old)" if stats['left'] else "")
        + (f"; {len(stats['failed'])} could NOT be moved and are in user.old: {', '.join(stats['failed'][:5])}" if stats['failed'] else ""))
    _write_result(True, source, kept=stats['kept'], left=stats['left'], not_kept=stats['failed'])
    _drop(_journal())
    return True


def _keep_the_folders_id(log=print) -> None:
    """An archive made before data folders had an id (person-id.json: before
    2.17) holds none. Restored, the folder would get a NEW id at the next
    start, and every key and token the credential store keeps under the old
    one (everything entered since the upgrade) would read as unset. The live
    folder's id is kept: copied, so the folder set aside keeps its own."""
    try:
        from core import person
        mine, was = USER / person.FILE, USER_OLD / person.FILE
        if not mine.exists() and was.is_file():
            shutil.copy2(was, mine)
            log("[Restore] this backup is from before data folders had an id: this folder keeps the one it has, "
                "so the keys saved since stay readable")
    except Exception as e:
        log(f"[Restore] the folder's id could not be kept ({e}): saved plugin keys may need entering again")


def _fail(staged, source, e, log):
    """A restore that did not happen: nothing is left that would try it again.
    The journal goes FIRST: deleting the extracted copy takes a while, and a
    stop part way through it left a journal beside a half-deleted copy, which
    the next start swapped in as the data folder."""
    _drop(_journal())
    _drop(MARKER)                           # never loop-retry a broken restore
    # With the marker gone nothing reads this again: it is the whole backup
    # in plaintext. The backup or upload it came from is untouched.
    _drop(staged or STAGED)
    if USER_NEW.exists():
        shutil.rmtree(USER_NEW, ignore_errors=True)
    hint = (" (a PermissionError here means another program holds a file "
            "open under user/: an Explorer window inside it, an editor, a sync "
            "client or antivirus. Close it, then restore again from Settings > Backup.)"
            if isinstance(e, PermissionError) else "")
    log(f"[Restore] FAILED — kept existing user/: {e}{hint}")
    _write_result(False, source, str(e))


def stranded() -> str:
    """Why Sapphire must not be started right now, or ''. A swap that failed
    with the data folder set aside and nothing under its own name: a start
    would make an empty data folder there, and the next restore would then
    treat the real one as an old rollback point."""
    try:
        if _journal().exists() and USER_OLD.exists() and not USER.exists():
            return ("Your data folder is set aside as user.old and could not be put back under its own name "
                    "(a restore was stopped or failed part way). Sapphire is not starting, so that no empty "
                    "data folder is made in its place. It is tried again at every start; to fix it by hand, "
                    "stop Sapphire and rename user.old to user.")
    except OSError:
        pass
    return ''


def _sweep_staging() -> None:
    """What a restore request that was killed left in user_restore/: the WHOLE
    backup, decrypted, as `staging.<id>.tar.gz` or `upload.<id>.tmp` (the
    route's own clean-up never ran), and a staged archive that no request
    names. Asked by the runner before the app is started, when no request can
    be in the middle of being made. Nothing else ever looked in that folder."""
    try:
        for p in RESTORE_DIR.iterdir():
            name = p.name
            if (name.startswith('staging.') and name.endswith('.tar.gz')) or (name.startswith('upload.') and name.endswith('.tmp')):
                _drop(p)
        if STAGED.exists() and not MARKER.exists() and not _journal().exists():
            _drop(STAGED)
    except OSError:
        pass


def apply_pending_restore(log=print):
    """Called by main.py before spawning sapphire.py. No-op without a marker.
    Returns True (applied) / False (failed, rolled back) / None (nothing to do)."""
    _sweep_staging()
    if _journal().exists():
        j = _read(_journal()) or {}
        asked = _read(MARKER) if MARKER.exists() else None
        if asked is None or not j.get("ts") or asked.get("ts") == j.get("ts"):
            log("[Restore] a restore was stopped part way through: finishing it")
            return _finish_swap(j, log)
        _drop(_journal())               # a finished restore's journal that could not be removed, and a NEWER request
    if not MARKER.exists():
        return _finish_keep(log)        # nothing asked for; a keep step a stop interrupted is finished
    try:
        info = json.loads(MARKER.read_text(encoding="utf-8"))
        if not isinstance(info, dict):
            raise ValueError("the restore marker is not an object")
    except Exception:
        # Nothing can be restored from a marker that cannot be read, and with
        # it gone nothing reads the staged archive again: the whole backup in
        # plaintext. (A marker that parsed to a list used to raise below, so
        # both files stayed and the same error came back at every boot.)
        log("[Restore] the restore request could not be read, so nothing was restored. "
            "Restore again from Settings > Backup.")
        _drop(MARKER)
        _drop(STAGED)
        return None

    source = info.get("source", "")
    staged = Path(info.get("staged") or STAGED)
    # A keep list written AFTER this request is its own: a runner older than
    # the journal finished the swap and was stopped before it removed the
    # request. Applying the request again would swap the restored folder out.
    keep = _keep_marker()
    try:
        done = keep.exists() and keep.stat().st_mtime >= MARKER.stat().st_mtime
    except OSError:
        done = False
    if done:
        _drop(staged)
        _drop(MARKER)
        _finish_keep(log)
        return True
    _finish_keep(log)                   # an older restore's keep step, before this one sets its folder aside
    # Asked for more than a day ago and never applied: Sapphire was started
    # without its runner, or not at all. It is not applied now, over everything
    # made since. (An update marker has always run out the same way.)
    try:
        age = time.time() - MARKER.stat().st_mtime
    except OSError:
        age = 0
    if age > REQUEST_LIFE:
        log("[Restore] the restore was asked for more than a day ago and never applied: it is not applied now")
        _drop(staged)
        _drop(MARKER)
        _write_result(False, source, "This restore was asked for more than a day ago and was never applied "
                                     "(Sapphire was not restarted in between). Nothing was restored. Ask again "
                                     "from Settings > Backup.")
        return False
    if not staged.exists():
        log("[Restore] staged backup missing — aborting")
        _drop(MARKER)
        _write_result(False, source, "staged backup file was missing")
        return False

    try:
        if USER_NEW.exists():
            rmtree_robust(USER_NEW)
        USER_NEW.mkdir(parents=True)
        try:
            USER_NEW.chmod(0o700)
        except OSError:
            pass
        with tarfile.open(staged, "r:gz") as t:
            _extract(t, USER_NEW, bool(info.get("trusted")))
        new_user = paths.user(base=USER_NEW)        # the archive holds one folder, user/
        if not new_user.is_dir():
            raise ValueError("archive has no user/ root after extract")
        # Asked again of what was unpacked: the request may have been staged by a NEWER Sapphire (which
        # takes its own archives) and the code changed back since. Applied, it would leave a folder this
        # version cannot open, with the one before it set aside.
        from core import datastamp, layout
        if layout.moved_to(new_user) or datastamp.newer_generation(new_user):
            raise NewerBackup("This backup was made by a newer Sapphire, in a form this version cannot open. "
                              "It was not restored; the data folder is as it was.")
        if _keep_this_machines_config(USER, new_user, log):
            log("[Restore] this machine's config folder (login, saved keys) is kept as it is: a backup does not replace it")
        if hasattr(os, "sync"):
            os.sync()                   # the restored files are on the disk before the live folder is set aside
        j = {"source": source, "keep": info.get("keep"), "staged": str(staged), "ts": info.get("ts"),
             "had_old": USER_OLD.exists(), "had_prev": USER_OLD_PREV.exists(), "live": _ident(USER)}
        RESTORE_DIR.mkdir(parents=True, exist_ok=True)
        write_whole(_journal(), json.dumps(j))      # on the disk BEFORE the first rename
    except Exception as e:
        _fail(staged, source, e, log)               # nothing was renamed yet
        return False
    return _finish_swap(j, log)
