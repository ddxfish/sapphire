#!/usr/bin/env python3
"""Go back from a newer Sapphire to this one.

A newer Sapphire moved the data folder into a layout this version cannot open,
and kept a copy of the folder as it was. This tool checks that copy and, when
you say so, gives the go-ahead: Sapphire then takes the folder back the next
time it starts. Nothing is changed before you have read what comes back.

    python tools/rollback.py              check, ask, then give the go-ahead
    python tools/rollback.py --yes        the same, without the question
    python tools/rollback.py --status     what is there; changes nothing
    python tools/rollback.py --abort      take a go-ahead back (Sapphire stopped, and not yet started on it)
    python tools/rollback.py --code-only  put only the CODE back on the version the newer one came from
                                          (for a folder the newer version never moved); needs git

Docker:  docker compose run --rm sapphire python tools/rollback.py

Standard library only: any Python 3 runs it.
"""
import argparse
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import layout, paths, rollback      # noqa: E402  (standard library only, all three)
from core.rollback import Refused             # noqa: E402
from core.versions import is_newer            # noqa: E402

USER = paths.user()
_COMMIT = re.compile(r'[0-9a-f]{7,40}')


def version() -> str:
    try:
        return (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
    except OSError:
        return '0'


def _lock():
    """The instance lock, or None when a Sapphire is running (or starting) on this folder."""
    from core.single_instance import InstanceLock
    lock = InstanceLock(ROOT)
    return lock if lock.acquire() else None


def _ago(at) -> str:
    try:
        mins = int((time.time() - float(at)) // 60)
    except (TypeError, ValueError):
        return 'at an unknown time'
    return 'just now' if mins < 1 else f'{mins} minute{"s" if mins != 1 else ""} ago'


def status() -> int:
    print(f"Sapphire {version()} in {ROOT}")
    print(f"Data folder: {USER}")
    moved = layout.moved_to(USER)
    if moved > 0:
        print(f"  layout: moved to layout {moved} by a newer Sapphire (this version cannot open it)")
    elif moved == 0:
        print("  layout: this version's own")
    else:
        print("  layout: " + layout.refusal(moved).splitlines()[0])
    half = rollback.half_done(USER)
    if half:
        print("  " + half.replace("\n", "\n  "))
    if (USER / rollback.MOVE_JOURNAL).exists():
        print("  the newer version's move is not finished (its journal is there)")
    stamps = rollback.manifests(USER)
    for stamp in stamps:
        try:
            m = rollback.read_manifest(USER, stamp)
            arc = rollback.archive(USER, stamp)
            size = f"{max(arc.stat().st_size >> 20, 1)} MB" if arc.is_file() else "THE COPY ITSELF IS MISSING"
            print(f"  a copy to go back to: {stamp} (data from Sapphire {m['data_version']}, kept by "
                  f"{m.get('moved_by') or 'a newer version'}, {size})")
        except Refused as e:
            print(f"  a copy that cannot be used: {stamp}: {e}")
    if not stamps:
        print("  no copy to go back to")
    try:
        ga = rollback.go_ahead(USER)
        if ga:
            left = int((rollback.GO_AHEAD_LIFE - (time.time() - ga['at'])) // 60)
            print(f"  go-ahead: given {_ago(ga['at'])} by {ga.get('by') or '?'} for copy {ga['stamp']} "
                  f"(good for {max(left, 0)} more minutes)")
        else:
            print("  go-ahead: none")
    except Refused as e:
        print(f"  go-ahead: there, and not good: {e}")
    hold = USER / rollback.DIR / rollback.HOLD
    print("  updates: on hold" if hold.exists() else "  updates: not on hold")
    last = rollback.last_refusal(USER)
    if last:
        print("  " + last.replace("\n", "\n  "))
    return 0


def ask(yes: bool) -> int:
    if rollback.half_done(USER):
        print(rollback.half_done(USER))
        print("Start Sapphire to finish it.")
        return 1
    # Only with Sapphire STOPPED. The go-ahead makes the next start swap the whole data folder, and it
    # must be a person's: whatever runs INSIDE a running Sapphire (her own shell tool, a plugin) can
    # never hold this lock, because the runner that started it does.
    lock = _lock()
    if not lock:
        raise Refused("A Sapphire is running on this data folder (in a container: the page that says why it did "
                      "not start counts). Stop it first, then run this again.\n"
                      "Docker: docker compose stop, then docker compose run --rm sapphire python tools/rollback.py")
    try:
        return _ask(yes)
    finally:
        lock.release()


def _ask(yes: bool) -> int:
    m = rollback.check(USER, version())
    stamp, newer = m['stamp'], m.get('moved_by') or 'the newer version'
    print(f"""
The copy is whole. Going back means:

  - The data folder becomes what it was when Sapphire {newer} moved it (copy {stamp},
    data from Sapphire {m['data_version']}).
  - Chats, memories and settings made SINCE then do not come back. They are not deleted:
    the newer version's whole tree is kept in {USER / rollback.DIR / ('after-' + stamp)}
    until you delete it.
  - Models and other large files the copy never held are carried over as they are now.
  - Updates are put on hold, so the newer version is not installed again by itself.
    Lift the hold on the Updates card (Dashboard) when you want to upgrade again.
""")
    if not yes:
        if _typed("Type  go back  to continue, anything else to leave everything as it is: ") != 'go back':
            print("Nothing was changed.")
            return 1
    rollback.give(USER, stamp, by='tools/rollback.py')
    print("The go-ahead is given, and is good for an hour.")
    print("Start Sapphire now: it takes the folder back before it opens it.")
    print(f"To change your mind before that: {rollback.TOOL} --abort")
    return 0


def abort(yes: bool = False) -> int:
    lock = _lock()
    if not lock:
        raise Refused("A Sapphire is running (or starting) on this data folder. Stop it first.")
    try:
        if rollback.half_done(USER):
            raise Refused("The going-back has begun, and it is finished, never undone: start Sapphire and let it. "
                          "The newer version's tree stays whole under .rollback/ in the data folder.")
        bad = rollback.planted(USER)
        if bad:
            raise Refused(bad)
        try:
            was = rollback._json(USER / rollback.DIR / rollback.GO_AHEAD) or {}
        except (OSError, ValueError):
            was = {}
        had = rollback.withdraw(USER)
        print("The go-ahead was taken back. The data folder is as it was." if had else "There was no go-ahead.")
        # The newer version switches the code back before this version swaps the
        # data, and writes down what the code was. A go-ahead taken back in
        # between leaves this older code on a folder it cannot open: offer to
        # put the newer code back. The note is a file in the data folder, so
        # it is believed only so far: FORWARD on this install's own history,
        # to a version that is named and is newer than this one, and asked.
        code = was.get('code_was') if isinstance(was.get('code_was'), dict) else {}
        commit, ver = code.get('commit'), code.get('version')
        if had and isinstance(commit, str) and layout.moved_to(USER) > 0:
            print(f"\nThe code in this folder is Sapphire {version()}, which cannot open the data folder as it is now.")
            if not isinstance(ver, str) or not is_newer(ver, version()):
                print("The go-ahead did not name a newer version to put the code back on. Start the newer version, "
                      "or update by hand (git pull).")
                return 1
            said = 'yes' if yes else _typed(f"Put the code back on Sapphire {ver} (commit {commit[:12]})? Type  yes : ")
            if said != 'yes':
                print("The code was left as it is. Start the newer version, or update by hand (git pull).")
                return 1
            try:
                switch_code(commit, ver, forward_only=True)
            except Refused as e:
                print(f"\n{e}\n\nThe go-ahead is taken back, but the code is still Sapphire {version()}. "
                      f"Update by hand (git pull) to get the newer version back.")
                return 1
        return 0
    finally:
        lock.release()


def _typed(question) -> str:
    try:
        return input(question).strip().lower()
    except EOFError:
        return ''


def _git(*args, timeout=120):
    r = subprocess.run(['git', '-C', str(ROOT), *args], capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=timeout)
    return r.returncode, (r.stdout or '').strip(), (r.stderr or '').strip()


def switch_code(commit, expect_version=None, forward_only=False) -> None:
    """Put the code in this folder on one exact commit of its own history.
    No packages are installed: a version one can go back to runs on what the
    newer one has installed."""
    commit = str(commit).strip().lower()
    if not _COMMIT.fullmatch(commit):
        raise Refused("That is not a commit.")
    if not shutil.which('git') or not (ROOT / '.git').exists():
        raise Refused("There is no git here (a Docker image, or a folder that was not cloned), so the code cannot be "
                      "switched by this tool.\nDocker: set the image's tag to the version you want and pull it.")
    rc, head, err = _git('rev-parse', 'HEAD')
    if rc != 0:
        raise Refused(f"git could not read this folder ({err}).")
    if head.startswith(commit):
        print(f"The code is already on {commit[:12]}.")
        return
    rc, dirty, _ = _git('status', '--porcelain', '--untracked-files=no')
    if rc != 0 or dirty:
        raise Refused(f"{len(dirty.splitlines())} of Sapphire's own files were changed by hand. Switching the code "
                      f"would discard that, so it is not done. `git status` lists them.")
    rc, branch, _ = _git('symbolic-ref', '--short', '-q', 'HEAD')
    if rc != 0 or not branch:
        raise Refused("The code is not on a branch (a detached checkout), so it is not switched by this tool.")
    if _git('cat-file', '-e', commit + '^{commit}')[0] != 0:
        print("Fetching the history...")
        _git('fetch', 'origin', branch, timeout=600)
        if _git('cat-file', '-e', commit + '^{commit}')[0] != 0:
            raise Refused(f"The commit {commit[:12]} is not in this folder's history, and fetching did not bring it.")
    full = _git('rev-parse', commit + '^{commit}')[1]
    back = _git('merge-base', '--is-ancestor', full, 'HEAD')[0] == 0
    forth = _git('merge-base', '--is-ancestor', 'HEAD', full)[0] == 0
    if not back and not forth:
        raise Refused(f"The commit {commit[:12]} is not on this install's own line of history.")
    if forward_only and not forth:
        raise Refused(f"The commit {commit[:12]} is not ahead of the code that is here.")
    rc, there, _ = _git('show', f'{full}:VERSION')
    if rc != 0 or (expect_version and there.strip() != str(expect_version).strip()):
        raise Refused(f"The commit {commit[:12]} is Sapphire {there.strip() or '?'}, not {expect_version} as was said.")
    # A file git does not know, where that commit has a file of its own, would be written over without a word.
    rc, loose, _ = _git('ls-files', '--others', '--exclude-standard')
    rc2, theirs, _ = _git('ls-tree', '-r', '--name-only', full)
    lost = sorted(set(loose.splitlines()) & set(theirs.splitlines())) if rc == 0 and rc2 == 0 else ['?']
    if lost:
        raise Refused(f"{len(lost)} file(s) here that git does not track would be written over ({', '.join(lost[:3])}). "
                      f"Move them away first.")
    print(f"Switching the code to Sapphire {there.strip()} ({full[:12]})...")
    rc, _, err = _git('reset', '--hard', full)
    if rc != 0:
        raise Refused(f"git could not switch the code ({err}). `git status` shows where it stands.")
    print(f"The code is now Sapphire {there.strip()} ({full[:12]}), on branch {branch}.")


def code_only(commit=None) -> int:
    lock = _lock()
    if not lock:
        raise Refused("A Sapphire is running (or starting) on this data folder. Stop it first.")
    try:
        if layout.moved_to(USER) != 0 or rollback.half_done(USER):
            raise Refused("This data folder is in the newer layout (or half way back). Switching only the code would "
                          f"leave a version that cannot open it. Go back whole: {rollback.TOOL}")
        expect = None
        if not commit:
            stamps = rollback.manifests(USER)
            back_to = rollback.read_manifest(USER, stamps[-1]).get('back_to') if stamps else None
            if not isinstance(back_to, dict) or not isinstance(back_to.get('commit'), str):
                raise Refused("Nothing here says which version to put the code back on. Name the commit: "
                              f"{rollback.TOOL} --code-only --commit <sha>")
            commit, expect = back_to['commit'], back_to.get('version')
        switch_code(commit, expect)
        # As after a whole go-back: without a hold, the version just left was offered again at the next
        # start (and installed again, where updates are automatic). A version older than 2.18 does not
        # read it, and nothing is lost by its being there.
        try:
            rollback.hold_updates(USER, f"The code of this install was put back to Sapphire {expect or commit[:12]} on "
                                        f"{time.strftime('%Y-%m-%d')} ({rollback.TOOL} --code-only). Updates stay off "
                                        "until you lift this.")
            print("Updates are held until you lift the hold (the Updates card on the dashboard).")
        except OSError as e:
            print(f"The code is switched, but the hold on updates could not be written ({e}): the newer version "
                  "will be offered again.")
        return 0
    finally:
        lock.release()


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Go back from a newer Sapphire to this one.")
    ap.add_argument('--yes', action='store_true', help='do not ask before giving the go-ahead')
    ap.add_argument('--status', action='store_true', help='say what is there; change nothing')
    ap.add_argument('--abort', action='store_true', help='take a go-ahead back')
    ap.add_argument('--code-only', action='store_true', help='only switch the code back (needs git)')
    ap.add_argument('--commit', help='with --code-only: the commit to switch to')
    args = ap.parse_args(argv)
    try:
        if args.status:
            return status()
        if args.abort:
            return abort(args.yes)
        if args.code_only:
            return code_only(args.commit)
        return ask(args.yes)
    except Refused as e:
        print(f"\n{e}\n\nNothing was changed.")
        return 1
    except OSError as e:
        print(f"\nThe data folder could not be read ({type(e).__name__}: {e}).\n\nNothing was changed.")
        return 1


if __name__ == '__main__':
    sys.exit(main())
