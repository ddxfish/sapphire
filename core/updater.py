"""Auto-updater — checks GitHub for new versions, schedules a `git pull`-on-restart.

Architecture: updates are DEFERRED. `do_update()` runs a strict pre-flight,
takes a backup, writes a pending-update marker, and requests restart. The
runner (`main.py`) calls `apply_pending_update()` before the new sapphire.py
process is spawned, while no Python code holds files open — that's the only
way `git pull` works reliably on Windows, and it makes the Linux flow more
deterministic too. Result of the deferred attempt is written to
`user/last_update_result.json` and surfaced to the UI on next load.
"""
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from core import net

from core.github_files import fetch_github_file, fetch_github_file_state
from core.fs_utils import write_whole
from core.versions import is_clean, is_newer, parse_version
from core import paths
from core import acting

logger = logging.getLogger(__name__)

VERSION_FILE = Path(__file__).parent.parent / 'VERSION'
REPO_DIR = VERSION_FILE.parent
GITHUB_REPO = 'ddxfish/sapphire'
CHECK_INTERVAL = 86400  # 24 hours

PENDING_UPDATE_FILE = paths.user('pending_update.json')
UPDATE_RESULT_FILE = paths.user('last_update_result.json')

# Branches the auto-update button will pull. Allowlist, not blocklist —
# the check compares against main's VERSION, so pulling any OTHER branch
# would apply commits nobody advertised (2026-08-06 hunt, M5). Dev/feature
# builds pull manually.
_ALLOWED_BRANCHES = {'main'}

# Minimum free disk for a safe update (backup + pull headroom).
_MIN_FREE_MB = 200


# ─── The release pointer, the hold, the person's choice (2.18) ──────────────
# Until 2.18 an install obeyed two things: the VERSION file at the head of its
# branch, and whatever commit that head was. Nothing could tell it "this
# release needs you to pass through that one first", "this one is a major
# version, ask", or "stay where you are". So a file beside VERSION:
#
#   release.json = {"format": 1, "releases": [
#       {"version": "3.0.0", "commit": "<sha>", "from": "2.18.4", "major": true,
#        "data_change": true, "note": "one line shown to the person"},
#       {"version": "2.18.4", "commit": "<sha>"}]}
#
# An install is offered the NEWEST release in the list that is newer than
# itself and whose `from` it has reached, at exactly that commit. A list with
# nothing for it (the everyday state: an empty list) = the branch head and its
# VERSION, as always. `major` (or a higher first number with no entry at all)
# is never the plain "update available": it is offered, and taken only by an
# explicit yes.
#
# A pointer that is missing, cannot be fetched or cannot be read = NOTHING is
# offered, and the card says why. Guessing "no pointer, so the head" is the
# one thing this file exists to prevent.
#
# FROZEN: an install that is never updated again reads this file with this
# code for ever. Never raise `format` on a branch old installs watch (they
# stop updating); add keys, which are ignored, or a second file.
POINTER_FILE = 'release.json'
# FROZEN TOO, for the same reason: the runner applies an update with the code it STARTED with (a runner
# that could not replace itself: Windows), so a later version's do_update is read by this version's
# apply_pending_update. The marker (user/pending_update.json) keeps its keys: branch, target_sha (the exact
# commit; without one the branch head is merged), from_sha, requested_at, from_version, to_version. And pip
# gets this long, whatever a later requirements.txt asks of a slow line:
PIP_TIMEOUT = 1800
_STOPPED = (-2, -15, 130, 143, 3221225786)      # SIGINT, SIGTERM (as a signal or 128+n), Windows CTRL_C / CTRL_BREAK
POINTER_FORMAT = 1
# The hold lives in the folder the way back keeps its own files in
# (tmp/v3/ROLLBACK.md): it is about this INSTALL (it was taken back on
# purpose), not about the data, so an ordinary restore must not bring one
# or take one away.
HOLD_FILE = paths.user('.rollback', 'hold.json')
CHOICE_FILE = paths.user('update_choice.json')
_SHA = re.compile(r'[0-9a-f]{7,64}')        # (64: a repository that moves to SHA-256 objects)


def _vkey(v):
    t = parse_version(v) or ()
    return t + (0,) * (6 - len(t))


def _major(v) -> int:
    t = parse_version(v)
    return t[0] if t else 0


def parse_pointer(text) -> list:
    """The releases a pointer offers, as clean dicts. ValueError, in words
    for the person, when it is not a pointer this version can obey: one
    entry it cannot read makes the whole file unreadable (an offer it
    skipped could be the stepping stone the others depend on)."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError, TypeError):
        raise ValueError("it is not valid JSON")
    if not isinstance(data, dict):
        raise ValueError("it is not an object")
    fmt = data.get('format')
    if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt < 1:
        raise ValueError("it names no format")
    if fmt > POINTER_FORMAT:
        raise ValueError(f"it is in a newer form (format {fmt}) than this version reads ({POINTER_FORMAT})")
    rels = data.get('releases', [])
    if not isinstance(rels, list):
        raise ValueError("its releases are not a list")
    out = []
    for r in rels:
        if not isinstance(r, dict):
            raise ValueError("a release in it is not an object")
        version, commit, frm = r.get('version'), r.get('commit'), r.get('from', '0')
        # STRICT: a version here is digits and dots. Read leniently, "from": ">=2.18.4" was 0.18.4 (every
        # install could reach the release) and "major": 1 was not a major at all.
        if not is_clean(version):
            raise ValueError("a release in it has no version")
        if not isinstance(commit, str) or not _SHA.fullmatch(commit.strip().lower()):
            raise ValueError(f"release {version} names no commit")
        if not is_clean(frm):
            raise ValueError(f"release {version} has a 'from' that is not a version")
        for flag in ('major', 'data_change'):
            if flag in r and not isinstance(r[flag], bool):
                raise ValueError(f"release {version} has a '{flag}' that is not true or false")
        out.append({'version': version.strip(), 'commit': commit.strip().lower(), 'from': frm.strip(),
                    'major': r.get('major') is True, 'data_change': r.get('data_change') is True,
                    'note': str(r.get('note') or '')[:300]})
    return out


def choose(releases, current):
    """(offer, too_old). offer: the newest release in the pointer that an
    install at `current` may go to, or None. too_old: words, when the pointer
    holds newer releases and none of them takes an install this old."""
    newer = [r for r in releases if is_newer(r['version'], current)]
    reachable = [r for r in newer if not is_newer(r['from'], current)]
    # An ordinary release comes before a major one: with 2.18.5 and 3.0.0 both in reach, the newest alone
    # was 3.0.0, which is only ever taken by name, and someone who did not take it was never offered 2.18.5.
    ordinary = [r for r in reachable if not (r['major'] or _major(r['version']) > _major(current))]
    if ordinary or reachable:
        return max(ordinary or reachable, key=lambda r: _vkey(r['version'])), ''
    if newer:
        first = min(newer, key=lambda r: _vkey(r['from']))
        return None, (f"Sapphire {first['version']} is out, and it can only be reached from version {first['from']} "
                      f"or later; this is {current}. No release that takes this version there is offered, so "
                      f"nothing is updated by itself. See the release notes for how to update by hand.")
    return None, ''


def read_hold():
    """{'reason', 'by', 'at'} while updates are on hold, else None. A hold
    file that is there and cannot be read still holds: it was put there to
    stop an update, and the safe reading of a torn one is that it still does."""
    try:
        if not HOLD_FILE.exists():
            return None
        data = json.loads(HOLD_FILE.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError('not an object')
    except Exception:
        return {'reason': 'the hold file (user/.rollback/hold.json) cannot be read', 'by': '', 'at': None}
    return {'reason': str(data.get('reason') or 'no reason was given')[:300],
            'by': str(data.get('by') or '')[:40], 'at': data.get('at')}


def set_hold(reason, by='user'):
    """Put updates on hold: nothing is offered, scheduled or applied until
    the person lifts it (Settings > Dashboard)."""
    HOLD_FILE.parent.mkdir(parents=True, exist_ok=True)
    write_whole(HOLD_FILE, json.dumps({'reason': str(reason)[:300], 'by': str(by)[:40], 'at': time.time()}))


def lift_hold() -> bool:
    try:
        if not HOLD_FILE.exists():
            return False
        HOLD_FILE.unlink()
        return True
    except OSError as e:
        logger.error(f"The update hold could not be lifted: {e}")
        raise


def read_choice() -> dict:
    """What the person said about an offer: {'skip': '<version>'} or {}."""
    try:
        data = json.loads(CHOICE_FILE.read_text(encoding='utf-8-sig'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def runner_version() -> str:
    """The version of the runner this process was started by ('' = none, or a
    runner older than 2.18, which does not say). The runner applies updates
    and restores with the code IT started with."""
    return os.environ.get('SAPPHIRE_RUNNER_VERSION', '')


# ─── Subprocess helpers ─────────────────────────────────────────────────────
# Shared env/flags make git subprocesses Windows-safe: no credential prompts
# (blocks a GUI dialog forever under GCM), no pagers, utf-8 output, no stdin.

def _git_env():
    env = dict(os.environ)
    env['GIT_TERMINAL_PROMPT'] = '0'
    env['GCM_INTERACTIVE'] = 'Never'
    env['GIT_PAGER'] = 'cat'
    return env


def _run_git(args, timeout=60):
    """Run a git command with safe defaults. Returns CompletedProcess.

    Raises FileNotFoundError if git isn't on PATH — caller decides how to
    surface that. TimeoutExpired bubbles up so the caller can clean up
    `.git/index.lock` if needed.
    """
    return subprocess.run(
        ['git', *args],
        cwd=str(REPO_DIR),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        stdin=subprocess.DEVNULL,
        env=_git_env(),
        timeout=timeout,
    )


def _say(msg):
    """One line on the runner's console per update step: fetch, merge and pip
    can take minutes with nothing printed, which is exactly when people kill it."""
    logger.info(f"[update] {msg}")
    try:
        print(f"[update] {msg}", flush=True)
    except Exception:
        pass


def _clear_stale_index_lock(max_age_s=600):
    """A `.git/index.lock` older than any git run of ours is a killed git's
    leftover: every later update failed on it until removed by hand."""
    try:
        lock = REPO_DIR / '.git' / 'index.lock'
        if lock.exists() and time.time() - lock.stat().st_mtime > max_age_s:
            lock.unlink()
    except Exception:
        pass


def _clear_index_lock():
    """Clear a stale `.git/index.lock` left behind by a killed/timed-out git.

    Safe to call anytime — only unlinks if it exists, ignores errors.
    """
    try:
        lock = REPO_DIR / '.git' / 'index.lock'
        if lock.exists():
            lock.unlink()
    except Exception:
        pass


# ─── Fork detection ─────────────────────────────────────────────────────────

def _parse_github_slug(url: str):
    """Extract owner/repo from any GitHub URL shape. Returns lowercased
    'owner/repo' or None if we can't parse it."""
    if not url:
        return None
    url = url.strip()
    # SSH form: git@github.com:owner/repo.git
    m = re.match(r'^git@github\.com:([^/]+)/([^/\s]+?)(?:\.git)?/?$', url)
    if m:
        return f"{m.group(1).lower()}/{m.group(2).lower()}"
    # HTTPS / git-protocol form: parse via urlparse
    try:
        p = urlparse(url)
        if 'github.com' not in (p.netloc or '').lower():
            return None
        path = (p.path or '').strip('/').lower()
        if path.endswith('.git'):
            path = path[:-4]
        parts = path.split('/')
        if len(parts) >= 2 and parts[0] and parts[1]:
            return f"{parts[0]}/{parts[1]}"
    except Exception:
        pass
    return None


# ─── Result file helpers (called from main.py, no heavy deps) ───────────────

def _write_result(success, message, from_version=None, to_version=None):
    try:
        UPDATE_RESULT_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = UPDATE_RESULT_FILE.with_suffix('.json.tmp')
        tmp.write_text(json.dumps({
            'success': bool(success),
            'message': str(message),
            'from_version': from_version,
            'to_version': to_version,
            'timestamp': time.time(),
        }), encoding='utf-8')
        tmp.replace(UPDATE_RESULT_FILE)
    except Exception:
        pass  # Best-effort; don't fail boot over a result write


def read_last_update_result(clear: bool = False):
    """Read the last deferred-update result (written by main.py post-apply).
    If `clear=True`, deletes the file after reading so the UI only shows it once."""
    if not UPDATE_RESULT_FILE.exists():
        return None
    try:
        data = json.loads(UPDATE_RESULT_FILE.read_text(encoding='utf-8'))
    except Exception:
        data = None
    if clear:
        try:
            UPDATE_RESULT_FILE.unlink()
        except Exception:
            pass
    return data


def _clear_pending():
    try:
        if PENDING_UPDATE_FILE.exists():
            PENDING_UPDATE_FILE.unlink()
    except Exception:
        pass


# ─── Main entry point called from main.py ───────────────────────────────────

def apply_pending_update():
    """Apply a pending update if one was scheduled.

    Called by main.py BEFORE spawning sapphire.py, so no Python code holds
    files open (critical on Windows). Always returns silently — the result
    is written to UPDATE_RESULT_FILE for the UI to display on next load.
    Never blocks boot on failure; on any error we clear the pending marker
    and continue booting the previous version.
    """
    if not PENDING_UPDATE_FILE.exists():
        return

    try:
        data = json.loads(PENDING_UPDATE_FILE.read_text(encoding='utf-8'))
    except Exception as e:
        _write_result(False, f"Pending update marker unreadable: {e}")
        _clear_pending()
        return

    branch = data.get('branch') or 'main'
    from_version = data.get('from_version')
    from_sha = data.get('from_sha')
    target_sha = data.get('target_sha')

    # Resume (hunt 21): a run killed after the merge landed - during pip -
    # left HEAD at the target with deps half-synced. The old path then said
    # "expired" or "fetch failed... Kept previous version" (false: the code
    # IS new) and never re-ran pip. HEAD at the target = go straight to pip,
    # offline or not.
    _clear_stale_index_lock()
    resumed = False
    if target_sha:
        try:
            head = _run_git(['rev-parse', 'HEAD'], timeout=15)
            resumed = head.returncode == 0 and head.stdout.strip() == target_sha
        except Exception:
            resumed = False
    held = None if resumed else read_hold()
    if held:
        # Not a merge that already landed: that one is finished (its packages
        # installed) whatever the hold says, or the new code runs on the old ones.
        _write_result(False, f"Updates are on hold ({held['reason']}), so the scheduled update was not applied. "
                             "Kept this version.")
        _clear_pending()
        return
    if resumed:
        _say(f"Update to {target_sha[:8]} already merged; finishing its dependencies")
    else:
        _say(f"Applying the pending update ({branch}): fetching, then merging")

    if not resumed:
        # Markers can be days old (crashed restart, manual boot much later). A
        # stale marker fast-forwarding through releases nobody reviewed is worse
        # than asking again — refuse and let the user re-run the check.
        requested_at = data.get('requested_at') or 0
        if requested_at and (time.time() - requested_at) > 86400:
            _write_result(False, "Pending update expired (scheduled more than 24h ago). "
                                 "Kept previous version — run the update check again.")
            _clear_pending()
            return

        # Slim re-preflight: the full check ran at schedule time, but the tree can
        # change between then and this boot. A merge over local edits half-applies
        # — the one outcome worse than not updating.
        try:
            status = _run_git(['status', '--porcelain'], timeout=15)
            if status.returncode == 0 and status.stdout.strip():
                _write_result(False, "Working tree changed while the update was pending. "
                                     "Kept previous version.")
                _clear_pending()
                return
        except FileNotFoundError:
            _write_result(False, "git is not installed. Update skipped.")
            _clear_pending()
            return
        except Exception:
            pass  # advisory probe — fetch/merge below still gate hard

        # Fetch + ff-only merge to the EXACT SHA advertised at check time. A bare
        # `git pull` lands whatever origin HEAD is at restart time — target_sha
        # was written-but-never-read before the 2026-08-06 hunt (H5). No SHA in
        # the marker (older format) → merge the fetched branch head instead.
        try:
            fetch = _run_git(['fetch', 'origin', branch], timeout=180)
        except subprocess.TimeoutExpired:
            _clear_index_lock()
            _write_result(False, "git fetch timed out after 180s. Kept previous version.")
            _clear_pending()
            return
        except FileNotFoundError:
            _write_result(False, "git is not installed. Update skipped.")
            _clear_pending()
            return
        if fetch.returncode != 0:
            err = (fetch.stderr or '').strip() or (fetch.stdout or '').strip() or 'unknown error'
            _write_result(False, f"git fetch failed: {err}. Kept previous version.")
            _clear_pending()
            return

        merge_ref = target_sha or f'origin/{branch}'
        try:
            merge = _run_git(['merge', '--ff-only', merge_ref], timeout=120)
        except subprocess.TimeoutExpired:
            _clear_index_lock()
            _write_result(False, "git merge timed out. Kept previous version.")
            _clear_pending()
            return
        if merge.returncode != 0:
            err = (merge.stderr or '').strip() or (merge.stdout or '').strip() or 'unknown error'
            _write_result(False, f"Could not fast-forward to the advertised release: {err}. "
                                 "Kept previous version.")
            _clear_pending()
            return

    _say("Installing the update's dependencies (pip)")
    # Pip sync — new deps are a silent-brick risk if skipped.
    req_file = REPO_DIR / 'requirements.txt'

    def _rollback_after_pip(reason):
        """The merge landed but deps didn't — put the code back (C1). Without
        this, new code + old deps died at import and systemd looped forever,
        with the explanation in a file only the dead web UI rendered."""
        if not from_sha:
            _write_result(False, f"{reason} Code is updated but dependencies are not — "
                                 "run pip install -r requirements.txt manually.")
            return
        try:
            reset = _run_git(['reset', '--hard', from_sha], timeout=60)
        except Exception:
            reset = None
        if reset is None or reset.returncode != 0:
            _write_result(False, f"{reason} Automatic rollback ALSO failed — run "
                                 f"`git reset --hard {from_sha}` then "
                                 "pip install -r requirements.txt manually.")
            return
        # Old code restored. Best-effort re-sync in case pip half-upgraded
        # packages before failing; the old env usually still satisfies it.
        try:
            subprocess.run(
                [sys.executable, '-m', 'pip', 'install', '-r', str(req_file), '--quiet'],
                cwd=str(REPO_DIR), capture_output=True, stdin=subprocess.DEVNULL,
                timeout=120,
            )
        except Exception:
            pass
        _write_result(False, f"{reason} Rolled back to "
                             f"{from_version or 'the previous version'} — old code intact and running.")

    if req_file.exists():
        try:
            pip_env = dict(os.environ)
            pip_env['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
            pip = subprocess.run(
                [sys.executable, '-m', 'pip', 'install', '-r', str(req_file), '--quiet'],
                cwd=str(REPO_DIR),
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                stdin=subprocess.DEVNULL,
                env=pip_env,
                timeout=PIP_TIMEOUT,
            )
            if pip.returncode in _STOPPED:
                # Not a failure: Sapphire is being stopped (a launcher Stop reaches every process of the
                # console; systemd signals the whole service) and pip died with it. Read as a failure, the
                # update was rolled back, minutes into the stop. The marker stays: the code is at its
                # target, and the next start goes straight on to this step.
                print("[update] the dependency install was interrupted by a stop: it is finished at the next start")
                return
            if pip.returncode != 0:
                err = (pip.stderr or '').strip() or (pip.stdout or '').strip() or 'unknown'
                _rollback_after_pip(f"Update failed at dependency install: {err}.")
                _clear_pending()
                return
        except subprocess.TimeoutExpired:
            _rollback_after_pip(f"pip install timed out after {PIP_TIMEOUT} seconds.")
            _clear_pending()
            return
        except Exception as e:
            _rollback_after_pip(f"pip install raised: {e}.")
            _clear_pending()
            return

    # Read the new version that just landed.
    new_version = '?'
    try:
        new_version = (REPO_DIR / 'VERSION').read_text(encoding='utf-8').strip()
    except Exception:
        pass

    _write_result(
        True,
        f"Updated {from_version or '?'} → {new_version}",
        from_version=from_version,
        to_version=new_version,
    )
    _clear_pending()


# ─── Updater class (lifecycle + UI-facing methods) ──────────────────────────

class Updater:
    # what the last check found to offer (set in check_for_update); here as
    # well so an object made without __init__ reads as "nothing on offer"
    _offer = None
    major_available = False
    pointer_problem = ''
    too_old = ''

    def __init__(self):
        self.current_version = self._read_local_version()
        self.latest_version = None
        self.update_available = False
        self.last_check = 0
        self.checking = False
        self._check_thread = None
        self._bg_thread = None
        # Lock serializes do_update so two clicks / two tabs don't double-fire.
        self._update_lock = threading.Lock()
        # Check git availability once at startup; surfaces cleanly in status().
        self.git_available = self._detect_git_available()
        self.branch = self._detect_branch()
        self.is_fork = self._detect_fork()
        # Target SHA for the currently-advertised `latest_version`. Set when
        # check_for_update finds an update, used by pre-flight to verify
        # upstream hasn't moved between check time and click time.
        self._target_sha = None
        # What the last check found to offer: {'version', 'commit' (None = the
        # branch head), 'major', 'data_change', 'note'}, or None. `commit` set
        # = the release pointer named it, and that exact commit is the target.
        self._offer = None
        self.major_available = False
        self.pointer_problem = ''       # why nothing can be offered: the pointer is missing or unreadable
        self.too_old = ''               # why nothing is offered: no release takes a version this old

    def _read_local_version(self):
        try:
            return VERSION_FILE.read_text(encoding='utf-8').strip()
        except Exception:
            return '?'

    def _detect_git_available(self):
        """Returns True if the `git` binary is callable. False on 'git not on
        PATH' (common on Windows). Stored for status() so the UI can say
        'Install git' instead of lying about the branch."""
        try:
            result = subprocess.run(
                ['git', '--version'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                stdin=subprocess.DEVNULL,
                timeout=5,
            )
            return result.returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return False
        except Exception:
            return False

    def _detect_branch(self):
        if not self.git_available:
            return 'main'
        try:
            result = _run_git(['rev-parse', '--abbrev-ref', 'HEAD'], timeout=5)
            if result.returncode == 0:
                return result.stdout.strip() or 'main'
        except Exception:
            pass
        return 'main'

    def _detect_fork(self):
        if not self.git_available:
            return False
        try:
            result = _run_git(['remote', 'get-url', 'origin'], timeout=5)
            if result.returncode == 0:
                slug = _parse_github_slug(result.stdout.strip())
                if slug is None:
                    # Non-GitHub origin or unparseable — safer to treat as fork
                    # so we don't auto-pull from mystery remotes.
                    return True
                return slug != GITHUB_REPO.lower()
        except Exception:
            pass
        return False

    def has_git(self):
        """True if this is a git repo AND git is installed. Two separate
        conditions — the UI currently only needs the combined view."""
        if not self.git_available:
            return False
        git_dir = REPO_DIR / '.git'
        return git_dir.exists()

    # ─── Version check ──────────────────────────────────────────────────

    def check_for_update_async(self):
        if self.checking or (self._check_thread and self._check_thread.is_alive()):
            return
        now = time.time()
        if self.last_check and (now - self.last_check) < 300:
            return
        self._check_thread = acting.house(
            target=self._check_sync, daemon=True, name='updater-check'
        )
        self._check_thread.start()

    def _check_sync(self):
        try:
            self.check_for_update(force=False)
        except Exception as e:
            logger.warning(f"Background update check failed: {e}")

    def check_for_update(self, force=False):
        """Check GitHub for a newer version. Returns status dict. BLOCKING."""
        if self.checking:
            return self.status()

        now = time.time()
        if not force and self.last_check and (now - self.last_check) < 300:
            return self.status()

        self.checking = True
        try:
            # Always check official repo — branch-aware
            candidate_branches = [self.branch]
            if self.branch != 'main':
                candidate_branches.append('main')  # fall back if branch not on official
            for br in candidate_branches:
                # Contents-API-first fetch — raw.githubusercontent lags pushes
                # by ~5 min, which read as "no updates" right after a release.
                text = fetch_github_file(GITHUB_REPO, br, 'VERSION')
                if text is None or not text.strip():
                    logger.warning(f"Version check failed for branch '{br}'")
                    continue
                head = text.strip()
                offer, problem, too_old = None, '', ''
                ptr, state = fetch_github_file_state(GITHUB_REPO, br, POINTER_FILE)
                if state == 'failed':
                    problem = "the release pointer (release.json) could not be fetched"
                elif state != 'ok':
                    problem = f"branch '{br}' has no release pointer (release.json)"
                else:
                    try:
                        offer, too_old = choose(parse_pointer(ptr), self.current_version)
                    except ValueError as e:
                        problem = f"the release pointer (release.json) cannot be read: {e}"
                self.latest_version = head
                self.last_check = now
                self.pointer_problem, self.too_old = problem, too_old
                if problem or too_old:
                    logger.warning(f"Nothing is offered as an update: {problem or too_old}")
                    self._offer, self._target_sha = None, None
                elif offer:
                    # the pointer names this install's next release, and the commit it is
                    self._offer = dict(offer)
                    self._offer['major'] = offer['major'] or _major(offer['version']) > _major(self.current_version)
                    self._target_sha = offer['commit']
                    self.latest_version = offer['version']
                elif is_newer(head, self.current_version) and _major(head) > _major(self.current_version):
                    # A MAJOR version is offered through a pointer entry and never through the branch head:
                    # the entry is what says which version it may be reached from and that it changes the
                    # data. The head alone (VERSION pushed a moment before its pointer, an entry removed
                    # later, a pointer minutes stale) used to offer it to any install that typed its name.
                    self.pointer_problem = (f"Sapphire {head} is on '{br}', a new major version, and the release "
                                            f"pointer has no entry for it. A major version is only offered by its entry")
                    logger.warning(f"Nothing is offered as an update: {self.pointer_problem}")
                    self._offer, self._target_sha = None, None
                elif is_newer(head, self.current_version):
                    # nothing in the pointer for this install: the branch head, as always (never a major: above)
                    self._offer = {'version': head, 'commit': None, 'data_change': False, 'note': '',
                                   'major': False}
                    # Record the target SHA at check time so pre-flight can
                    # refuse if upstream moves before the user clicks Update.
                    self._target_sha = self._fetch_remote_sha(br)
                else:
                    self._offer, self._target_sha = None, None
                self._refresh()
                if self.update_available or self.major_available:
                    logger.info(f"Update available: {self.current_version} -> {self.latest_version}"
                                + (" (a major version: offered, not pushed)" if self.major_available else ""))
                    if self.latest_version != getattr(self, '_told_version', None):
                        self._told_version = self.latest_version
                        self._tell()
                break
        finally:
            self.checking = False

        return self.status()

    def _refresh(self):
        """What is on offer NOW, from the last check, the hold and the
        person's choice (each can change between two checks). A major version
        is never `update_available`: nothing that only knows that word (the
        version badge, the dashboard's mood) pushes one."""
        offer = self._offer
        on = bool(offer) and not read_hold() and read_choice().get('skip') != (offer or {}).get('version')
        self.update_available = on and not offer['major']
        self.major_available = on and bool(offer['major'])

    def _tell(self):
        """The bell row for a new offer, once per version."""
        offer = self._offer or {}
        note = f" {offer['note']}" if offer.get('note') else ''
        try:
            from core.notify import notify as _notify
            if offer.get('major'):
                change = " It changes how your data is stored, once." if offer.get('data_change') else ''
                _notify(f"Sapphire {self.latest_version} is here when you want it", 'info',
                        f"This is v{self.current_version}. {self.latest_version} is a major version.{change}{note} "
                        f"Nothing changes unless you choose it in Settings > Dashboard.",
                        key='update', go={'view': 'settings', 'tab': 'dashboard'})
            else:
                _notify(f"Update available: v{self.latest_version}", 'success',
                        f"This is v{self.current_version}. Settings > Dashboard installs it.{note}",
                        key='update', go={'view': 'settings', 'tab': 'dashboard'})
        except Exception:
            pass

    def skip(self, version=None):
        """Skip the release on offer (no bell, no badge) until a newer one is
        out; version=None takes the skip back. Returns the status."""
        if version is None:
            try:
                CHOICE_FILE.unlink(missing_ok=True)
            except OSError as e:
                logger.warning(f"The skipped version could not be cleared: {e}")
        else:
            CHOICE_FILE.parent.mkdir(parents=True, exist_ok=True)
            write_whole(CHOICE_FILE, json.dumps({'skip': str(version)[:40]}))
        return self.status()

    def _fetch_remote_sha(self, branch):
        """Fetch the latest commit SHA for a branch via GitHub's API. Returns
        the SHA string or None. Used by pre-flight to verify upstream hasn't
        force-pushed between check and click."""
        try:
            resp = net.get(
                f'https://api.github.com/repos/{GITHUB_REPO}/commits/{branch}',
                headers={'Accept': 'application/vnd.github.sha'},
                timeout=10,
            )
            if resp.status_code == 200:
                sha = resp.text.strip()
                # Sanity check — should be a 40-char hex string
                if re.fullmatch(r'[0-9a-f]{7,40}', sha):
                    return sha.lower()
        except Exception as e:
            logger.debug(f"Remote SHA fetch failed: {e}")
        return None

    # ─── Status ──────────────────────────────────────────────────────────

    def status(self):
        self._refresh()
        offer = self._offer or {}
        skipped = read_choice().get('skip')
        return {
            'current': self.current_version,
            'latest': self.latest_version,
            'available': self.update_available,
            # a major version on offer: shown on the card, taken only by an explicit yes
            'major_available': self.major_available,
            'data_change': bool(offer.get('data_change')),
            'note': offer.get('note') or '',
            'pinned': bool(offer.get('commit')),
            'skipped': skipped if offer and skipped == offer.get('version') else None,
            'hold': read_hold(),
            'pointer_problem': self.pointer_problem,
            'too_old': self.too_old,
            'runner_version': runner_version() or None,
            'has_git': self.has_git(),
            'git_available': self.git_available,
            'last_check': self.last_check,
            'branch': self.branch,
            'is_fork': self.is_fork,
            'blocked_branch': self.branch not in _ALLOWED_BRANCHES,
            'pending_update': PENDING_UPDATE_FILE.exists(),
        }

    # ─── Pre-flight + schedule ──────────────────────────────────────────

    def _preflight_check(self):
        """Return (ok, message) for whether an update is safe to schedule.

        Philosophy: if ANYTHING looks weird, refuse with a specific, actionable
        message. We'd rather a user click Update a second time than pull into
        a broken state silently.
        """
        if not self.git_available:
            return False, "Git is not installed or not on PATH. Install git, restart Sapphire, and try again."
        if not self.has_git():
            return False, "This install isn't a git repository. Download the latest release from GitHub."
        if self.is_fork:
            return False, "Fork detected — pull updates from upstream manually."
        if self.branch not in _ALLOWED_BRANCHES:
            return False, (f"Auto-update only runs on 'main' (you're on '{self.branch}'). "
                           "Use `git pull` manually when you're ready.")

        # Working-tree state: uncommitted changes + mid-operation markers
        try:
            status = _run_git(['status', '--porcelain=v2', '--branch'], timeout=10)
        except Exception as e:
            return False, f"Sapphire couldn't check its own files before updating ({e}). Try again."
        if status.returncode != 0:
            err = (status.stderr or '').strip() or 'unknown error'
            return False, f"Sapphire couldn't check its own files before updating ({err}). Try again."

        dirty = []
        detached = False
        for line in status.stdout.splitlines():
            if line.startswith('# branch.head'):
                head = line.split(' ', 2)[-1].strip()
                if head == '(detached)':
                    detached = True
            elif line and not line.startswith('#'):
                # Porcelain v2 entry lines never start with '#'; last field is path
                parts = line.split()
                if parts:
                    dirty.append(parts[-1])
        if detached:
            return False, "Repository is in detached-HEAD state. Check out a branch first."

        # Mid-operation markers (rebase/merge/cherry-pick/bisect in progress)
        git_dir = REPO_DIR / '.git'
        for marker, label in [
            ('MERGE_HEAD', 'merge'),
            ('REBASE_HEAD', 'rebase'),
            ('rebase-apply', 'rebase'),
            ('rebase-merge', 'rebase'),
            ('CHERRY_PICK_HEAD', 'cherry-pick'),
            ('BISECT_LOG', 'bisect'),
        ]:
            if (git_dir / marker).exists():
                return False, f"Repository is mid-{label}. Finish or abort that first."

        if dirty:
            sample = ', '.join(dirty[:3])
            more = '' if len(dirty) <= 3 else f' (and {len(dirty) - 3} more)'
            return False, (f"Some of Sapphire's own files were changed on this computer ({sample}{more}), "
                           "so updating would overwrite them. Put them back, or commit or stash them with git, "
                           "then update.")

        # Disk space
        try:
            free_mb = shutil.disk_usage(str(REPO_DIR)).free / (1024 * 1024)
            if free_mb < _MIN_FREE_MB:
                return False, f"Not enough disk space to update ({free_mb:.0f} MB free, {_MIN_FREE_MB} MB needed). Free some space, then try again."
        except Exception:
            pass  # shutil.disk_usage can fail on exotic filesystems; don't block on that

        # Verify upstream hasn't force-pushed between check and click. We do a
        # lightweight fetch first so local refs know about origin HEAD.
        try:
            fetch = _run_git(['fetch', 'origin', self.branch], timeout=30)
        except subprocess.TimeoutExpired:
            _clear_index_lock()
            return False, "Couldn't reach GitHub to download the update (it timed out). Check your internet connection, then try again."
        except Exception as e:
            return False, f"Couldn't download the update ({e}). Check your internet connection, then try again."
        if fetch.returncode != 0:
            err = (fetch.stderr or '').strip() or 'unknown'
            return False, f"Couldn't reach GitHub to download the update ({err}). Check your internet connection, then try again."

        try:
            rev = _run_git(['rev-parse', f'origin/{self.branch}'], timeout=5)
            remote_sha = rev.stdout.strip().lower() if rev.returncode == 0 else None
        except Exception:
            remote_sha = None

        if (self._offer or {}).get('commit'):
            pass        # the pointer named the commit: do_update checks that one, the head may be past it
        elif self._target_sha and remote_sha:
            # Target SHA from GitHub API may be longer/shorter; compare prefix.
            t, r = self._target_sha, remote_sha
            min_len = min(len(t), len(r))
            if t[:min_len] != r[:min_len]:
                return False, ("Upstream moved since the update check. "
                               "Refresh 'Check for updates' and try again.")

        return True, "ok"

    def _fresh_offer(self):
        """Ask again what is on offer, right before acting on it: the offer
        on the card can be a day old, and the pointer may have changed. ''
        or why nothing can be scheduled."""
        if self.checking:
            return "Sapphire is checking for updates right now. Try again in a moment."
        before = self.last_check
        self.last_check = 0
        try:
            self.check_for_update(force=True)
        finally:
            if not self.last_check:
                self.last_check = before
                return "Couldn't reach GitHub to see what the update is. Check your internet connection, then try again."
        return ''

    def _landing(self, offer):
        """(sha, '') for the commit an update would merge, or (None, why).
        Asked after the pre-flight's fetch, with the offer do_update acts on.

        The commit must BE the version that was offered, or, with nothing on
        offer (a pull of the same version), the one running now. The version
        on the card comes from a file fetched over the web, which can be
        minutes behind the branch: without this, a branch that had just moved
        on to a major version was merged on the strength of an older offer."""
        pinned = offer.get('commit')
        try:
            if pinned:
                on_branch = _run_git(['merge-base', '--is-ancestor', pinned, f'origin/{self.branch}'], timeout=15)
                if on_branch.returncode != 0:
                    return None, (f"The release pointer names a commit ({pinned[:8]}) that is not on "
                                  f"'{self.branch}'. Nothing was changed.")
            rev = _run_git(['rev-parse', f"{pinned}^{{commit}}" if pinned else f'origin/{self.branch}'], timeout=5)
            sha = rev.stdout.strip().lower() if rev.returncode == 0 else ''
            if not sha:
                # never "the branch head instead": the pointer named a commit for a reason
                return None, ("Sapphire couldn't find the release's commit after downloading it. Nothing was changed."
                              if pinned else "Sapphire couldn't read what it downloaded. Nothing was changed.")
            said = _run_git(['show', f'{sha}:VERSION'], timeout=15)
        except Exception as e:
            return None, f"Sapphire couldn't check the release it was offered ({e}). Try again."
        found = said.stdout.strip() if said.returncode == 0 else '?'
        want = offer.get('version') or self.current_version
        if parse_version(found) is None or _vkey(found) != _vkey(want):     # ("v3.0.0" and "3.0" are 3.0.0)
            if pinned:
                return None, (f"The release pointer offers {want}, but the commit it names is version {found}. "
                              "Nothing was changed.")
            return None, (f"What is on '{self.branch}' now is version {found}, not the {want} "
                          + ("that was offered" if offer else "this already is")
                          + ". Nothing was changed: check for updates again.")
        return sha, ''

    def do_update(self, accept_major=None):
        """Schedule a deferred update. Does NOT pull here — the pull runs in
        main.py before the next sapphire.py spawn.

        Flow:
          0. A hold refuses; the offer is asked for again (the release
             pointer); a major version needs accept_major = ITS version, as
             the person typed it (a yes to 3.0 is not a yes to 3.1)
          1. Acquire lock (reject if another update is already scheduled)
          2. Run pre-flight; refuse with specific message if anything's weird
          3. Create backup; REFUSE if backup fails (no silent update)
          4. Write pending-update marker
          5. Return success; caller triggers restart

        Returns (success: bool, message: str).
        """
        # Non-blocking acquire — concurrent calls reject cleanly instead of
        # queueing and creating two backups / two pulls.
        if not self._update_lock.acquire(blocking=False):
            return False, "An update is already being scheduled. Please wait."
        try:
            if PENDING_UPDATE_FILE.exists():
                return False, "An update is already pending a restart."

            held = read_hold()
            if held:
                return False, (f"Updates are on hold: {held['reason']}. Lift the hold in Settings > Dashboard "
                               "to update.")
            why = self._fresh_offer()
            if why:
                return False, why
            if self.pointer_problem:
                return False, f"Not updating: {self.pointer_problem}. Nothing was changed; check again later."
            if self.too_old:
                return False, self.too_old
            offer = dict(self._offer or {})     # the one this call acts on, whatever a check does meanwhile
            said_yes = str(accept_major or '').strip().lstrip('vV') == offer.get('version', '').lstrip('vV')
            if offer.get('major') and not said_yes:
                return False, (f"Sapphire {offer['version']} is a major version"
                               + (" and changes how your data is stored, once" if offer.get('data_change') else "")
                               + ". It is only installed when you choose it by name in Settings > Dashboard.")

            ok, msg = self._preflight_check()
            if not ok:
                return False, msg
            target_sha, why = self._landing(offer)
            if not target_sha:
                return False, why

            # Backup must succeed COMPLETELY — a pre-update snapshot that had
            # to skip WAL-busy databases isn't insurance (H6). If we can't
            # capture everything, we don't update.
            try:
                from core.backup import backup_manager
                result = backup_manager.create_backup('pre_update', require_complete=True)
            except Exception as e:
                return False, f"Pre-update backup raised: {e}. Refusing to update."
            if not result:
                why = getattr(backup_manager, 'last_backup_error', None)
                detail = f" ({why} — try again in a moment)" if isinstance(why, str) and why else ""
                return False, f"Pre-update backup failed{detail}. Refusing to update."

            # Pre-update SHA — the rollback anchor if pip fails after the
            # merge lands (C1, 2026-08-06 hunt).
            from_sha = None
            try:
                head = _run_git(['rev-parse', 'HEAD'], timeout=5)
                if head.returncode == 0:
                    from_sha = head.stdout.strip().lower()
            except Exception:
                pass

            try:
                PENDING_UPDATE_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = PENDING_UPDATE_FILE.with_suffix('.json.tmp')
                tmp.write_text(json.dumps({
                    'branch': self.branch,
                    'target_sha': target_sha,
                    'from_sha': from_sha,
                    'requested_at': time.time(),
                    'from_version': self.current_version,
                    'to_version': offer.get('version') or self.latest_version,
                }), encoding='utf-8')
                tmp.replace(PENDING_UPDATE_FILE)
            except Exception as e:
                return False, f"Could not schedule update: {e}"
            if read_choice().get('skip'):
                self.skip(None)             # updating is the person's answer to a version they had skipped

            return True, (f"Update scheduled: {self.current_version} → {self.latest_version or '?'}. "
                          "Restarting to apply.")
        finally:
            self._update_lock.release()

    def cancel_pending_update(self):
        """Clear a scheduled-but-not-applied update marker. Returns True if
        one existed. (H4, 2026-08-06 hunt — a stranded marker used to lock
        out updates forever with no recourse in the UI.)"""
        if not PENDING_UPDATE_FILE.exists():
            return False
        _clear_pending()
        return True

    # ─── Background checker ─────────────────────────────────────────────

    def start_background_checker(self):
        def _checker():
            import config
            time.sleep(30)
            while True:
                try:
                    # Off switch (negspace N29, 2026-08-31): the privacy-
                    # focused app had an unconditional daily GitHub poll with
                    # no setting to disable it. Checked per-iteration so a
                    # toggle takes effect without restart (within a day).
                    if getattr(config, 'UPDATE_CHECK_ENABLED', True):
                        self.check_for_update()
                except Exception as e:
                    logger.warning(f"Background version check failed: {e}")
                time.sleep(CHECK_INTERVAL)

        self._bg_thread = acting.house(
            target=_checker, daemon=True, name='updater'
        )
        self._bg_thread.start()
        logger.info("Background update checker started (24h interval)")


# Singleton
updater = Updater()
