# core/restore.py — apply a staged backup over user/ at boot, BEFORE any DB opens.
#
# Flow: the web endpoint validates + decrypts + stages a plaintext .tar.gz into
# user_restore/ and writes pending_restore.json, then requests a restart. main.py
# calls apply_pending_restore() BEFORE re-spawning sapphire.py — the one window
# where nothing holds user/ open — so the swap is OFFLINE and safe. The current
# user/ is preserved as user.old for rollback; a broken restore never loops.
import json
import logging
import os
import shutil
import tarfile
import time
from pathlib import Path

from core.fs_utils import replace_with_retry, rmtree_robust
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
    MARKER.write_text(json.dumps({
        "staged": str(STAGED), "source": source, "trusted": bool(trusted),
        "ts": time.strftime("%Y-%m-%d_%H%M%S"),
        "keep": left_out_now(),             # what backups never hold: it stays in place (an older runner ignores this)
    }), encoding="utf-8")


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


def cannot_swap() -> str:
    """Why an in-app restore cannot work on this install, or ''. A folder
    that is itself a mount point (the data volume of a container, mounted AT
    user/) cannot be renamed aside while it is mounted: the swap would only
    fail after the restart, having cost the person a restart and a staged
    copy of their whole backup. Said before anything is staged."""
    import os
    try:
        if os.path.ismount(USER):
            return ("The data folder is a mounted volume on this install (a container's data volume), and a mounted "
                    "folder cannot be swapped while it is in use. Restore by hand with the container stopped: see "
                    "\"Restoring by hand\" in the Backups documentation.")
    except OSError:
        pass
    return ''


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


def apply_pending_restore(log=print):
    """Called by main.py before spawning sapphire.py. No-op without a marker.
    Returns True (applied) / False (failed, rolled back) / None (nothing to do)."""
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
        MARKER.unlink(missing_ok=True)
        try:
            STAGED.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    source = info.get("source", "")
    staged = Path(info.get("staged") or STAGED)
    if not staged.exists():
        log("[Restore] staged backup missing — aborting")
        MARKER.unlink(missing_ok=True)
        _write_result(False, source, "staged backup file was missing")
        return False

    rotated = False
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
        if _keep_this_machines_config(USER, new_user, log):
            log("[Restore] this machine's config folder (login, saved keys) is kept as it is: a backup does not replace it")

        # Snapshot current user/ → user.old (rollback). Rotate the previous
        # user.old → user.old.prev first, so restoring twice in a row doesn't
        # silently destroy the first rollback point (the panic-recovery footgun).
        # Windows: a single open handle anywhere under these trees (Explorer,
        # AV scan, an editor) fails a bare rename/rmtree — robust rmtree
        # clears read-only bits, and the retried replaces outlast transient
        # holders. A real lock still aborts, with the cause named.
        rotated = False
        if USER_OLD.exists():
            if USER_OLD_PREV.exists():
                rmtree_robust(USER_OLD_PREV)
            replace_with_retry(USER_OLD, USER_OLD_PREV, attempts=20, delay=0.25)
            rotated = True
        if USER.exists():
            replace_with_retry(USER, USER_OLD, attempts=20, delay=0.25)
            try:
                USER_OLD.chmod(0o700)   # full plaintext copy of private data — owner-only
            except OSError:
                pass
        replace_with_retry(new_user, USER, attempts=20, delay=0.25)   # AV scans a fresh tree

        shutil.rmtree(USER_NEW, ignore_errors=True)
        try:        # the keep list outlives the request's marker: a stop during the keep step is finished at the next start
            _keep_marker().write_text(json.dumps({"keep": info.get("keep"), "source": source}), encoding="utf-8")
        except Exception:
            pass
        MARKER.unlink(missing_ok=True)
        try:
            staged.unlink()
        except OSError:
            pass
        stats = _keep_in_place(info.get("keep"), USER_OLD, USER, log)
        try:
            _keep_marker().unlink(missing_ok=True)
        except OSError:
            pass
        log("[Restore] applied — what it replaced is in user.old (delete it once you're happy)"
            + (f"; {stats['kept']} folder(s) and file(s) that backups never hold stayed in place" if stats['kept'] else "")
            + (f"; {stats['left']} that this backup also holds were restored from it (the newer copies are in user.old)" if stats['left'] else "")
            + (f"; {len(stats['failed'])} could NOT be moved and are in user.old: {', '.join(stats['failed'][:5])}" if stats['failed'] else ""))
        _write_result(True, source, kept=stats['kept'], left=stats['left'], not_kept=stats['failed'])
        return True
    except Exception as e:
        # If we moved user aside but didn't finish, put it back.
        if USER_OLD.exists() and not USER.exists():
            try:
                replace_with_retry(USER_OLD, USER)
            except Exception:
                pass
        if rotated and not USER_OLD.exists():      # the rollback point keeps its name
            try:
                replace_with_retry(USER_OLD_PREV, USER_OLD)
            except Exception:
                pass
        if USER_NEW.exists():
            shutil.rmtree(USER_NEW, ignore_errors=True)
        MARKER.unlink(missing_ok=True)  # never loop-retry a broken restore
        try:
            # With the marker gone nothing reads this again: it is the whole
            # backup in plaintext. The backup or upload it came from is untouched.
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        hint = (" (a PermissionError here means another program holds a file "
                "open under user/: an Explorer window inside it, an editor, a sync "
                "client or antivirus. Close it, then restore again from Settings > Backup.)"
                if isinstance(e, PermissionError) else "")
        log(f"[Restore] FAILED — kept existing user/: {e}{hint}")
        _write_result(False, source, str(e))
        return False
