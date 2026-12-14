# conftest.py (repo root) - fixtures that must reach BOTH test paths in
# pytest.ini (tests/ and core/plugins/*/tests). tests/conftest.py only
# covers tests/; a plugin's own tests were writing real rows into the dev
# box's user/notifications.json the first time the full suite ran after the
# notification center landed (2026-10-20).
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

# ── The path guard (v3 rung 1, 2026-12-01) ──
# The guards further down each protect ONE object (a class method, a module
# constant). They are installed inside try/except, compare hand-built paths,
# and go blind the day a store is renamed or reached another way. This one
# watches the PLACES instead: any write, by any code, under the real user/,
# the backup and restore folders, or the OS config dir. It is an audit hook,
# installed before the first core import, so import-time writers are seen too.
#
# It REFUSES: the call raises RealInstallRefused (a PermissionError) before the
# system call is made, and it is recorded, so the test that tried FAILS, named,
# with the path, even when the code under test swallows the error. Reads are
# refused as well as writes (2026-12-01): the run lives on a temp install (set
# up below), so nothing has a reason to open the real one, and a guard that
# only watched writes let a test read the whole real user/ on its way to a
# network call. One thing under user/ is code, not data, and may be read: the
# plugins kept in this checkout's user/plugins, whose own tests import them.
# (It only recorded until the temp install existed: import-time writers such
# as the metrics database would have broken collection.)
_GUARD_ROOT = Path(__file__).parent.resolve()
_GUARD_HERE = Path(__file__).parent.absolute()     # the spelling the app itself builds on (core/paths.py never resolves)
_IS_MAC = sys.platform == 'darwin'                 # read ONCE: tests patch sys.platform, and the guard must not follow them
_norm = os.path.normcase                           # Windows and its drive letters: compare the way the OS does


def _real_config_dir():
    """The OS config dir (credentials, tokens, the password hash), found the
    way core/setup.py finds it but without importing it: that import fixes
    CONFIG_DIR, and it has to be fixed on the TEMP one set below. A test holds
    the two rules together (tests/test_path_guard.py)."""
    if sys.platform == 'win32':
        base = os.environ.get('APPDATA')
        return Path(base) / 'Sapphire' if base else Path.home() / 'AppData' / 'Roaming' / 'Sapphire'
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'Sapphire'
    xdg = os.environ.get('XDG_CONFIG_HOME')
    return Path(xdg) / 'sapphire' if xdg else Path.home() / '.config' / 'sapphire'


_REAL_CONFIG_DIR = _real_config_dir()
_REAL_CONFIG_ENV = {k: os.environ.get(k) for k in ('APPDATA', 'XDG_CONFIG_HOME')}


def _guard_roots():
    # `wakeword` is the wake word maker's default data folder: a person's own
    # recordings, kept beside user/ (never moved by the temp install below).
    names = ('user', 'user_backups', 'user_restore', 'user.old', 'user.old.prev', 'user.new', 'wakeword')
    roots = [here / n for here in (_GUARD_ROOT, _GUARD_HERE) for n in names]
    roots.append(_REAL_CONFIG_DIR)
    out = set()
    for r in roots:
        out.add(_norm(str(r)))
        try:
            out.add(_norm(str(r.resolve())))
        except OSError:
            pass
    return tuple(sorted(out))


_GUARD_ROOTS = _guard_roots()
_GUARD_TOUCHES = {}          # (what, absolute path) -> the tests that did it (the first 25)
_guard_live = []             # what the test now running has written
# The shrinking list. Each entry: (what, path as the report prints it) -> why it is still here.
# It excuses a write made OUTSIDE any test (an import) and nothing else: the same
# write from inside a test fails that test.
# EMPTY since v3 rung 2: the run lives on a temp install (below), so the last
# entry, core/metrics.py opening its database when it is imported, lands there.
_GUARD_KNOWN = {}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_GUARD_EVENTS = {'open', 'sqlite3.connect', 'os.mkdir', 'os.rename', 'os.remove', 'os.rmdir',
                 'os.truncate', 'os.chmod', 'os.utime', 'os.link', 'os.symlink', 'shutil.rmtree',
                 'shutil.move', 'shutil.copyfile', 'os.chown',
                 # looking, not changing
                 'os.listdir', 'os.scandir', 'os.walk', 'os.fwalk', 'glob.glob', 'glob.glob/2',
                 'pathlib.Path.glob', 'pathlib.Path.rglob', 'shutil.copytree'}
_GUARD_LOOKS = {'os.listdir', 'os.scandir', 'os.walk', 'os.fwalk', 'glob.glob', 'glob.glob/2',
                'pathlib.Path.glob', 'pathlib.Path.rglob', 'shutil.copytree'}
# Folders under the real user/ that hold no person's data and may be READ:
# plugin code kept in this checkout (its own tests import it), and downloaded
# model weights (the echo-cancel tests load the real DTLN model; nothing else
# ships it).
_GUARD_READABLE = tuple(_norm(str(here / 'user' / n)) for here in (_GUARD_ROOT, _GUARD_HERE) for n in ('plugins', 'models'))
# The only DATA a test may read from the real install, each with its reason.
_GUARD_MAY_READ = {
    # the developer's own list of strings that must never be committed, kept
    # out of git on purpose; tests/test_no_private_leaks.py sweeps the tree for them
    _norm(str(here / 'user' / 'megashark_needles.txt')) for here in (_GUARD_ROOT, _GUARD_HERE)
}


class RealInstallRefused(PermissionError):
    """A test (or an import, or a thread a test left behind) reached for the
    real install. Point it at tmp_path, or ask core.paths for the path."""
# For each event: which path argument is relative to which dir_fd argument
# (CPython's audit event table).
_GUARD_DIR_FD = {'os.remove': {0: 1}, 'os.rmdir': {0: 1}, 'os.mkdir': {0: 2}, 'os.chmod': {0: 2}, 'os.utime': {0: 3},
                 'os.chown': {0: 3}, 'os.rename': {0: 2, 1: 3}, 'os.link': {0: 2, 1: 3}, 'os.symlink': {1: 2}}


def _guard_fd(fd):
    """What an open handle points at, where the OS can say (Linux). A walk
    done through directory handles (shutil.rmtree, os.fwalk) names its children
    relative to one: without this, an rmtree started ABOVE user/ deleted its
    way through it unseen."""
    try:
        return os.readlink(f'/proc/self/fd/{fd}')
    except (OSError, ValueError):
        return None


def _guard_inside(p, dir_fd=None):
    """The absolute path when p is under a guarded place, else None. p may be
    an open handle; a relative p may come with the directory handle it is
    relative to."""
    try:
        if isinstance(p, int):
            s = _guard_fd(p)
            if s is None:
                return None
        else:
            s = os.fsdecode(p)
            if s.startswith('file:'):                # a sqlite URI
                s = s[5:].split('?', 1)[0]
            if isinstance(dir_fd, int) and dir_fd >= 0 and not os.path.isabs(s):
                held = _guard_fd(dir_fd)
                if held is None:
                    return None                      # cannot tell where it is relative to: not the cwd, that much is known
                s = os.path.join(held, s)
            s = os.path.abspath(s)
    except Exception:
        return None
    if os.sep + '__pycache__' in s:
        return None                                  # the import system's bytecode cache, not data:
                                                     # a user plugin whose source changed is recompiled on import
    n = _norm(s)
    for root in _GUARD_ROOTS:
        if n == root or n.startswith(root + os.sep):
            return s
    return None


def _guard_holds(p):
    """A guarded place that sits INSIDE p, else None: a tree removed or moved
    from above takes it along."""
    try:
        n = _norm(os.path.abspath(os.fsdecode(p))).rstrip(os.sep) + os.sep
    except Exception:
        return None
    for root in _GUARD_ROOTS:
        if root.startswith(n) and os.path.lexists(root):
            return root
    return None


def _guard_note(what, path):
    who = os.environ.get('PYTEST_CURRENT_TEST', 'collection, an import, or a stray thread').split(' (')[0]
    seen = _GUARD_TOUCHES.setdefault((what, path), [])
    if who not in seen and len(seen) < 25:
        seen.append(who)
    _guard_live.append((what, path))


def _guard_is_code(path):
    """A place under a guarded root that may be READ."""
    if _IS_MAC and path.startswith(str(_REAL_CONFIG_DIR)):
        return True
    n = _norm(path)
    return n in _GUARD_MAY_READ or any(n == folder or n.startswith(folder + os.sep) for folder in _GUARD_READABLE)


def _guard_see(event, args):
    """Record what this event does to a guarded place. Returns the hits it added
    (what, absolute path); empty for everything else."""
    if event not in _GUARD_EVENTS:
        return ()
    before = len(_guard_live)
    try:
        # A name given relative to an open directory (dir_fd), the way
        # shutil.rmtree removes a tree's children, is not relative to the cwd:
        # read as if it were, a temp tree's child named `user` was taken for
        # the real one. `at(i)` reads path argument i against its own dir_fd.
        fds = _GUARD_DIR_FD.get(event, {})

        def at(i):
            if len(args) <= i or args[i] is None:
                return None
            j = fds.get(i)
            return _guard_inside(args[i], args[j] if j is not None and len(args) > j else None)
        if event == 'open':
            path, mode, flags = (args + (None, None, None))[:3]
            writes = (isinstance(mode, str) and any(c in mode for c in 'wax+')) or \
                     (mode is None and isinstance(flags, int) and flags & _WRITE_FLAGS)
            hit = _guard_inside(path)
            if hit and not writes and mode is None and not isinstance(path, int) \
                    and not os.path.dirname(os.fsdecode(path)):
                # os.open() of a BARE NAME to read: the event does not carry
                # dir_fd, and this is how shutil.rmtree walks into a temp
                # tree's child (one named `user_backups`, with the cwd at the
                # repo root, read as the real one). What is then done through
                # the handle is seen (listdir, scandir, remove, rmdir, mkdir).
                # The one thing left unseen: os.open(name, dir_fd=handle).
                hit = None
            if hit and (writes or not _guard_is_code(hit)):
                _guard_note('write' if writes else 'read', hit)
        elif event == 'sqlite3.connect':
            raw = os.fsdecode(args[0]) if args else ''
            hit = _guard_inside(raw)
            if hit:
                looking = 'mode=ro' in raw or 'immutable=1' in raw
                _guard_note('database opened to read' if looking else 'database opened for writing', hit)
        elif event == 'os.mkdir':
            hit = at(0)
            if hit and not os.path.isdir(hit):       # makedirs(exist_ok=True) on a folder that is there changes nothing
                _guard_note('mkdir', hit)
        elif event in ('os.rename', 'shutil.move', 'shutil.copyfile', 'os.link', 'os.symlink'):
            for i, side in ((0, 'from'), (1, 'to')):
                hit = at(i)
                if not hit and event == 'shutil.move' and side == 'from' and len(args) > i:
                    held = _guard_holds(args[i])
                    if held:
                        _guard_note('shutil.move of a folder that holds', held)
                if not hit:
                    continue
                if event == 'shutil.copyfile' and side == 'from':     # copying OUT is a read
                    if not _guard_is_code(hit):
                        _guard_note('read', hit)
                else:
                    _guard_note(f'{event} {side}', hit)
        elif event in _GUARD_LOOKS:
            hit = _guard_inside(args[0]) if args and args[0] is not None else None
            if hit and not _guard_is_code(hit):
                _guard_note('looked in', hit)
        else:                                        # remove, rmdir, truncate, chmod, chown, utime, rmtree
            hit = at(0)
            if hit:
                _guard_note(event, hit)
            elif event == 'shutil.rmtree' and args:
                held = _guard_holds(args[0])
                if held:
                    _guard_note('shutil.rmtree of a folder that holds', held)
    except Exception:
        pass                                         # reading the event must never break the code it watches
    return tuple(_guard_live[before:])


# What the run reaches on the NETWORK, for the report only (nothing is refused
# here): a fresh temp install has no fonts, models or caches, so code that
# "fetches when missing" now fetches on every run. Loopback is the suite's own.
_NET_REACHED = {}            # "host:port" -> the tests that did it (the first 5)


def _net_see(args):
    try:
        addr = args[1]
        if not isinstance(addr, tuple) or len(addr) < 2:
            return                                   # a unix socket
        host = str(addr[0])
        if host in ('localhost', '::1', '0.0.0.0', '') or host.startswith('127.'):
            return
        who = os.environ.get('PYTEST_CURRENT_TEST', 'collection, an import, or a stray thread').split(' (')[0]
        seen = _NET_REACHED.setdefault(f"{host}:{addr[1]}", [])
        if who not in seen and len(seen) < 5:
            seen.append(who)
    except Exception:
        pass


def _guard_hook(event, args):
    if event == 'socket.connect':
        return _net_see(args)
    hits = _guard_see(event, args)
    if hits:
        what, path = hits[0]
        if _IS_MAC and path.startswith(str(_REAL_CONFIG_DIR)):
            return        # macOS: the config dir cannot be moved for the run (see below), so there it is only recorded
        raise RealInstallRefused(f"a test reached the real install ({what}: {path}). "
                                 "Use tmp_path, or ask core.paths for the path.")


sys.addaudithook(_guard_hook)

# ── The whole run lives on a temp install (v3 rung 2, 2026-12-01) ──
# The guard above catches a WRITE to the real install. Nothing caught a READ:
# the suite built its settings, prompts, personas and credentials from the dev
# box's real files at import, so every config value a test saw was that
# machine's, and its real secrets sat in the test process. Before the first
# core import, the data folder (core/paths.py) and the OS config dir are
# pointed at one temp folder for the session, and the app's own code builds a
# fresh install there. Path constants are fixed at import, so this cannot be a
# fixture; a test still redirects a single store the way it always has.
_SESSION_TMP = Path(tempfile.mkdtemp(prefix='sapphire-test-stores-'))
atexit.register(shutil.rmtree, str(_SESSION_TMP), True)
if sys.platform == 'win32':
    os.environ['APPDATA'] = str(_SESSION_TMP / 'config')
elif sys.platform != 'darwin':                     # macOS finds it from the home folder: the guard still watches it
    os.environ['XDG_CONFIG_HOME'] = str(_SESSION_TMP / 'config')
# The data folder moves by ENVIRONMENT (core/paths.py reads it once, at import)
# for the same reason the config dir does: a child process a test starts
# inherits it and lands on the same temp install. When it was set by a call in
# this process only, a child saw the REAL data beside the temp config dir.
_early = sorted(m for m in sys.modules if m in ('config', 'plugins') or m == 'core' or m.startswith('core.'))
if _early:
    raise RuntimeError("the app was imported before the root conftest could move the run onto a temp install "
                       f"(first: {', '.join(_early[:5])}). Run tests through pytest from the project root, "
                       "never `python tests/test_x.py`.")
os.environ['SAPPHIRE_TEST_BASE'] = str(_SESSION_TMP / 'install')

# The shell's own provider keys never ride into a run (2026-12-13). The credential store answers an
# LLM key from the environment when none is stored (ANTHROPIC_API_KEY and the like): a failing
# assert on get_llm_api_key() printed the real key of whoever ran the suite into the test report,
# and a test that reached a provider would have spent on it. A test that wants one sets its own.
for _name in [n for n in os.environ if n.endswith(('_API_KEY', '_API_TOKEN', '_AUTH_TOKEN')) or n in ('HF_TOKEN', 'GITHUB_TOKEN')]:
    os.environ.pop(_name, None)
# A fresh install's first provider is LM Studio on this machine's port 1234,
# and "auto" asks it whether it is up. So four task tests passed or failed by
# whether someone had LM Studio open on the box that afternoon (2026-12-02).
# For the run it lives on the discard port: never there, on any machine.
os.environ['LMSTUDIO_BASE_URL'] = 'http://127.0.0.1:9/v1'
import core.paths as _paths  # noqa: E402
if _paths.TEST_BASE_ENV != 'SAPPHIRE_TEST_BASE' or _paths.data_base() != (_SESSION_TMP / 'install').absolute():
    raise RuntimeError("the run is NOT on the temp install: core/paths.py did not take SAPPHIRE_TEST_BASE")
(_SESSION_TMP / 'install' / 'user').mkdir(parents=True)
# The voice-activity model is fetched from GitHub when it is missing, and on a
# fresh temp install it always is: every run downloaded it (found 2026-12-02).
# Model weights are no person's data: a copy of this checkout's, when it has one.
_vad_here = _GUARD_ROOT / 'user' / 'models' / 'silero_vad.onnx'
if _vad_here.is_file():
    (_SESSION_TMP / 'install' / 'user' / 'models').mkdir()
    shutil.copyfile(_vad_here, _SESSION_TMP / 'install' / 'user' / 'models' / 'silero_vad.onnx')
# What the app's own first boot does before anything loads (sapphire.py): the
# prompt files and the new-chat defaults are copied in from the shipped ones.
# Without them the prompt manager's first load fails and it refuses every save.
from core.setup import ensure_prompt_files as _seed_prompts, ensure_chat_defaults as _seed_chat  # noqa: E402
_seed_prompts()
_seed_chat()
# Plugin CODE is not data. The temp install has no user plugins, so the loader
# scans none; but the tests of a plugin kept in this checkout's user/plugins
# (flashhead, vidavatar, musicvideo) import its modules by name, and that name
# is looked up along plugins.__path__.
import plugins as _plugins_pkg  # noqa: E402
_plugins_pkg.__path__.append(str(_GUARD_ROOT / 'user' / 'plugins'))

# A fresh install fetches the dashboard fonts from Google when core.api_fastapi
# is imported. On the temp install that was EVERY run (found 2026-12-02). The
# fetch is parked for the session; its own tests call the live one by name.
try:
    from core import font_bootstrap as _fonts_mod
    _fonts_mod._ensure_dashboard_fonts_live = _fonts_mod.ensure_dashboard_fonts
    _fonts_mod.ensure_dashboard_fonts = lambda *a, **k: {}
except Exception:
    pass

# The same for the list of authorized plugin signing keys: with no cached copy
# (a fresh install) the first signature check fetches it from GitHub. Parked:
# a run is offline unless a test says otherwise, and the keys shipped in the
# code decide. Its own tests call the live one by name.
try:
    from core import plugin_verify as _pv_mod
    _pv_mod._fetch_remote_keys_live = _pv_mod._fetch_remote_keys
    _pv_mod._fetch_remote_keys = lambda *a, **k: None
except Exception:
    pass

# The store path for the WHOLE test process, pinned at IMPORT time: a test
# module that imports core.api_fastapi at collection runs notify.init() before
# any fixture exists, and that read the real store and wrote the dev box's
# boot-result rows into it (2026-10-20). A scheduler or daemon thread that
# finishes after its test's teardown finds this path too, never the real one.
# The per-test fixture below layers a fresh file over it. The boot-result
# reader is parked for the session (the dev box has real result files); the
# unit test calls the live one by its other name.
try:
    from core import notify as _notify_mod
    _notify_mod.STORE = Path(tempfile.mkdtemp(prefix='sapphire-test-notify-')) / 'notifications.json'
    _notify_mod._boot_results_live = _notify_mod._boot_results
    _notify_mod._boot_results = lambda: None
except Exception:
    pass

# The same for the token metrics database and the three classic stores: one
# place for the WHOLE process, so a thread that outlives its test, a finalizer
# with a wider scope, or a plugin's own tests (tests/conftest.py does not reach
# them) never fall back to the install's own file. Per-test fixtures layer
# fresh files on top.
try:
    import core.metrics as _metrics_mod
    (_SESSION_TMP / 'metrics').mkdir()
    _metrics_mod.DB_PATH = _SESSION_TMP / 'metrics' / 'token_usage.db'
except Exception:
    pass


# The per-class guards that stood here (2026-11-14 and 11-16: the history
# manager, the settings writer, Backup, the persona save, the chat defaults)
# each compared a hand-built path with the real install. With the run on a temp
# install those paths are never the real ones, so three of them could not fire
# and two fired on the TEMP files, refusing saves the suite should exercise
# (bug hunt 2026-12-02). The path guard above watches the places themselves.
try:
    from core.personas import persona_manager as _pm_singleton     # the package exports the INSTANCE under the module's name
except Exception:
    _pm_singleton = None


@pytest.fixture(autouse=True)
def _real_personas_hold_no_scope(monkeypatch):
    """A scope delete releases the personas that held the scope, and any test that deletes
    a scope reaches the persona singleton, which is loaded from the real personas.json: a
    Mind Palace test deleting a scope one of her personas really holds changed it in memory
    and was refused at the write (the guard above, 2026-11-16). In tests the real singleton
    holds nothing; a test of the release builds its own manager."""
    try:
        monkeypatch.setattr(_pm_singleton, 'repoint_setting', lambda key, old, new: [], raising=False)
    except Exception:
        pass


def _guard_rel(path):
    """The path as the report prints it, with forward slashes on every OS (the
    known list is keyed by it)."""
    for root in _GUARD_ROOTS:
        if _norm(path) == root or _norm(path).startswith(root + os.sep):
            base = os.path.dirname(root)
            rel = (os.path.relpath(path, base) if base in (_norm(str(_GUARD_ROOT)), _norm(str(_GUARD_HERE)))
                   else 'CONFIG/' + os.path.relpath(path, root))
            return rel.replace(os.sep, '/')
    return path


def _guard_unknown(hits, at_import=False):
    """The writes nothing excuses. The known list excuses only what happened
    outside any test (at_import)."""
    return sorted({f"{what}: {_guard_rel(path)}" for what, path in hits
                   if not (at_import and (what, _guard_rel(path)) in _GUARD_KNOWN)})


def _thaw_config():
    """`config` is a proxy: it has no settings of its own, a module `__getattr__`
    asks the settings manager each time. `monkeypatch.setattr(config, 'X', v)`
    reads the old value THROUGH the proxy, and on undo writes it back as a real
    attribute of the module. From then on `config.X` is that frozen value for
    the rest of the run, whatever the settings hold: a later test that changes
    the setting itself is not seen by code that reads `config.X`, and which
    tests are affected depends on the order they ran in. (Found 2026-12-05: the
    turn golden passed alone and failed after tests/test_room_guest.py, which
    had frozen LLM_CUSTOM_PROVIDERS.) The proxy holds no upper-case name of its
    own, so any found here is such a leftover: before each test they go."""
    module = sys.modules.get('config')
    if module is not None:
        for name in [n for n in vars(module) if n.isupper()]:
            del vars(module)[name]


def pytest_runtest_setup(item):
    del _guard_live[:]
    _thaw_config()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    # Charged twice: at the end of the test's body (its setup included), and
    # again after its teardown, where a fixture's code after `yield` runs with
    # the real paths already put back. A teardown write used to fail nothing.
    if rep.when in ('call', 'teardown'):
        bad = _guard_unknown(_guard_live)
        del _guard_live[:]
        if bad and rep.passed:
            rep.outcome = 'failed'
            rep.longrepr = (("This test's teardown" if rep.when == 'teardown' else "This test")
                            + " (or a thread an earlier test left running) wrote to the REAL install:\n  "
                            + "\n  ".join(bad) + "\nPoint it at tmp_path. (The path guard, top of the root conftest.py.)")


def pytest_sessionfinish(session, exitstatus):
    # Red for anything not excused, whoever did it: a write from a test that
    # failed for another reason, was skipped or was expected to fail is charged
    # to no report above, and neither is one made outside any test.
    rows = list(_GUARD_TOUCHES.items())
    outside = [k for k, tests in rows if all(t.startswith('collection') for t in tests)]
    inside = [k for k, tests in rows if not all(t.startswith('collection') for t in tests)]
    if (_guard_unknown(outside, at_import=True) or _guard_unknown(inside)) and session.exitstatus == 0:
        session.exitstatus = 1
    """SAPPHIRE_GUARD_REPORT=<file>: the path guard's list as JSON, for a runner
    that keeps only pytest's last line (the health script does)."""
    dest = os.environ.get('SAPPHIRE_GUARD_REPORT')
    if dest:
        import json
        rows = [{'what': what, 'path': _guard_rel(path), 'tests': tests,
                 'known': (what, _guard_rel(path)) in _GUARD_KNOWN and all(t.startswith('collection') for t in tests)}
                for (what, path), tests in sorted(rows, key=lambda kv: (kv[0][1], kv[0][0]))]
        with open(dest, 'w', encoding='utf-8') as f:
            json.dump(rows, f, indent=1)


def pytest_terminal_summary(terminalreporter):
    if _NET_REACHED:
        terminalreporter.section(f"NETWORK REACHED DURING THE RUN ({len(_NET_REACHED)} addresses; reported, not refused)")
        for addr, tests in sorted(_NET_REACHED.items()):
            terminalreporter.write_line(addr)
            for t in tests:
                terminalreporter.write_line(f"    {t}")
    if _GUARD_TOUCHES:
        terminalreporter.section(f"REAL INSTALL TOUCHED DURING THE RUN ({len(_GUARD_TOUCHES)} places, path guard)")
        for (what, path), tests in sorted(list(_GUARD_TOUCHES.items()), key=lambda kv: (kv[0][1], kv[0][0])):
            terminalreporter.write_line(f"{what}: {_guard_rel(path)}")
            for t in tests:
                terminalreporter.write_line(f"    {t}")


_classic_n = [0]


def _is_classic_there():
    try:
        import plugins.memory  # noqa: F401
    except ImportError:
        return False
    return True


_CLASSIC_THERE = _is_classic_there()        # asked once: a missing module is searched for on every import


def _classic_plugin():
    """The classic memory engine's three tool modules, or None when no classic
    plugin can be imported. It is not in core (v3 rung 3I); one installed from
    the store into this checkout's user/plugins is imported by the same name
    (plugins.__path__ above) and keeps its files in module globals, so it is
    pinned like any store. ONLY "not there" is quiet: a classic plugin that is
    there and will not import stops the run here, because its stores would be
    the real ones.

    Imported afresh at each ask, never kept: a test that drops these modules
    from sys.modules (a plugin reload) leaves NEW module objects behind for the
    next test, with no file named."""
    if not _CLASSIC_THERE:
        return None
    from plugins.memory.tools import knowledge_tools, memory_tools, goals_tools
    return knowledge_tools, memory_tools, goals_tools


# Pinned for the whole process too (see the metrics pin above): between tests
# these went back to None, which means the real file.
if _CLASSIC_THERE:
    for _mod, _name in zip(_classic_plugin()[1:], ('memory.db', 'goals.db')):
        _mod._db_path = _SESSION_TMP / 'classic' / '0' / _name
# knowledge.db is core's own (core/knowledge_db.py): every chat's attached
# documents, with a classic plugin or without one.
import core.knowledge_db as _kdb
_kdb._db_path = _SESSION_TMP / 'classic' / '0' / 'knowledge.db'


@pytest.fixture(autouse=True)
def _no_real_classic_stores(monkeypatch):
    """knowledge.db (core/knowledge_db.py) holds every chat's attached documents,
    so ANY test that deleted or renamed a chat was deleting or renaming that chat's
    documents in the dev box's real user/knowledge.db (the path guard found more
    than 25 such tests, 2026-12-01). A classic memory plugin's stores keep
    their file in a module global the same way (_classic_plugin above). Every
    test gets its own empty files; a test that sets the path itself still wins.

    The knowledge file's path is core's since v3 rung 3. A test that still sets
    `_db_path` on the classic knowledge module would be pointing at nothing, and
    with raising=False it would not even say so: that is refused here."""
    # A folder of its own, outside the test's tmp_path (a test that lists its
    # tmp_path must not find ours), and not created until a store opens.
    _classic_n[0] += 1
    here = _SESSION_TMP / 'classic' / str(_classic_n[0])
    monkeypatch.setattr('core.knowledge_db._db_path', here / 'knowledge.db')
    classic = _classic_plugin()
    if not classic:
        yield
        return
    knowledge_tools, memory_tools, goals_tools = classic
    for mod, name in ((memory_tools, 'memory.db'), (goals_tools, 'goals.db')):
        monkeypatch.setattr(mod, '_db_path', here / name)
    for mod in (knowledge_tools, memory_tools, goals_tools):
        monkeypatch.setattr(mod, '_db_initialized', False)
        if hasattr(mod, '_backfill_done'):
            monkeypatch.setattr(mod, '_backfill_done', False)
    yield
    assert not hasattr(knowledge_tools, '_db_path'), (
        "this test set _db_path on plugins.memory.tools.knowledge_tools; the file is core's now: "
        "monkeypatch.setattr('core.knowledge_db._db_path', path)")


@pytest.fixture(autouse=True)
def _one_tests_stores_are_not_the_next_ones():
    """A store is an object kept per FILE since v3 rung 3, and a test's file
    is gone when the test is: its object is not.
    - A vault a test left unlocked kept its key and its idle timer (60 s at
      least). When that fired, minutes into some other test, it ran the real
      lock(): the chat flush, the hand-offs, the hooks. While the
      vault was one set of module globals, the stale timer found the key
      already cleared by a later test and did nothing.
    - A value a test gave an old module name before naming its file is the
      starting value of every store made after it (`_seed`)."""
    for name in ('plugins.mindpalace.tools.palace_tools', 'plugins.mindpalace.tools.library'):
        mod = sys.modules.get(name)
        if mod is not None:
            mod.__dict__['_seed'].clear()
    yield
    pv = sys.modules.get('core.prompt_vault')
    if pv is not None:
        for vault in list(pv.__dict__['_vaults'].values()):
            for slot in ('timer', 'defer_timer'):
                timer = getattr(vault, slot, None)
                if timer is not None:
                    timer.cancel()
                    setattr(vault, slot, None)


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    """A test's body runs in its OWN COPY of the context, as a turn does.

    Every test runs on the one main thread, so a context variable a test set
    and did not put back was still set for every test after it in the process:
    the scopes a turn applied (the social plugin's tests then read `social` as
    `none`), who is calling a tool, a turn's brain. Which test met which
    leftovers depended on the order the files ran in, so the suite passed in
    one process and failed here and there in parallel. Fixtures still set
    theirs before the copy is taken, and take them back themselves."""
    import contextvars
    import inspect
    fn = pyfuncitem.obj
    if inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn):
        return None                                   # pytest's own answer for those
    args = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
    contextvars.copy_context().run(fn, **args)
    return True


@pytest.fixture(autouse=True)
def _no_database_stays_closed_for_the_next_test():
    """core/backup keeps, for the process, the databases a store CLOSED after a failed check (the Mind
    Palace's file): while one is there, no backup is rotated out. A palace test that closed its own temp
    file left it in that set, and every later test of the same worker found rotation held (a backup test
    that passed alone and failed in the suite, 2026-12-12)."""
    yield
    import sys
    backup = sys.modules.get('core.backup')
    if backup is not None:
        getattr(backup, '_left_alone', set()).clear()


@pytest.fixture(autouse=True)
def _what_a_test_registered_ends_with_it():
    """Two of the app's registries are one object for the process, and a test
    that loads a plugin files things on them that outlive it:
    - core/prompt_packs `_packs`: a plugin's prompts and pieces. A game-room
      test left its story pack registered, and a later test file that asserted
      "the pieces are exactly these" found the pack's pieces among them.
    - the plugin loader's `_load_errors`: a broken test plugin's load error was
      replayed as a notification row by the next file that started the
      notification center.
    Both showed only when the files met in one process in the other order,
    which is what running the suite in parallel does (2026-12-06). Put back
    after every test: to what it held before, or to empty when the test was
    the first to import it.
    And the context variables a turn sets for itself, when a FIXTURE set them
    (a test's body runs in its own copy of the context, pytest_pyfunc_call
    above; a fixture runs on the main thread, which every test shares): every
    scope in the registry (a rig built by a fixture opens a chat, and the chat
    switch set the document scope to that chat for every test after it), the
    tool context (who is calling a tool: with a turn's left behind, the memory
    ledger filed the NEXT file's page edits as hers), the tools of the turn,
    and the two turn-brain carriers (core/chat/stream_brain.py)."""
    carried = {key: _held(var) for key, (var, _default) in _turn_variables().items()}
    packs = sys.modules.get('core.prompt_packs')
    was_packs = dict(packs.__dict__.get('_packs') or {}) if packs is not None else {}
    loader = getattr(sys.modules.get('core.plugin_loader'), 'plugin_loader', None)
    was_errors = list(getattr(loader, '_load_errors', None) or [])
    yield
    packs = sys.modules.get('core.prompt_packs')
    held = packs.__dict__.get('_packs') if packs is not None else None
    if isinstance(held, dict) and held != was_packs:
        held.clear()
        held.update(was_packs)
    loader = getattr(sys.modules.get('core.plugin_loader'), 'plugin_loader', None)
    errors = getattr(loader, '_load_errors', None)
    if isinstance(errors, list) and errors != was_errors:
        errors[:] = was_errors
    for key, (var, default) in _turn_variables().items():
        was = carried.get(key, default)             # first registered by this test: back to its default
        if _held(var) is not was:
            var.set(was)


def _held(var):
    try:
        return var.get()
    except LookupError:
        return None


def _turn_variables():
    """{key: (context variable, its default)} of what a turn sets for itself,
    in the modules already imported."""
    found = {}
    fm = sys.modules.get('core.chat.function_manager')
    if fm is not None:
        for name, reg in list(getattr(fm, 'SCOPE_REGISTRY', {}).items()):
            var = reg.get('var') if isinstance(reg, dict) else None
            if hasattr(var, 'get') and hasattr(var, 'set'):       # (a test's stand-in entry may hold none)
                found[('scope', name)] = (var, reg.get('default'))
        if hasattr(fm, 'turn_tools'):
            found[('turn', 'tools')] = (fm.turn_tools, None)
    sb = sys.modules.get('core.chat.stream_brain')
    if sb is not None:
        for name in ('_override', '_own'):
            if hasattr(sb, name):
                found[('brain', name)] = (getattr(sb, name), None)
    return found


@pytest.fixture(autouse=True)
def _hermetic_notify(tmp_path, monkeypatch):
    """The notification center (core/notify.py) is module state with a store
    file under user/. Every producer a test exercises (extras, env builds,
    device health, re-embed, the flasher, a scheduler publishing task events
    into the bus hooks) would otherwise write real rows. Each test gets an
    empty store in tmp and starts with no rows."""
    try:
        from core import notify as _n
    except Exception:
        return
    monkeypatch.setattr(_n, 'STORE', tmp_path / 'notifications.json')
    monkeypatch.setattr(_n, '_rows', {})
    monkeypatch.setattr(_n, '_last_tick', {})
    monkeypatch.setattr(_n, '_loaded', False)


@pytest.fixture(autouse=True)
def _no_real_toolset_repair(monkeypatch):
    """Toolset engine drift (core/toolsets/engine_drift.py) reads the dev box's
    real memory-engine.json and rewrites the real user/toolsets.json; the Mind
    Palace import runs it at the end of every run. In tests no engine runs
    unless a test says which (monkeypatch engine_drift._engine)."""
    try:
        from core.toolsets import engine_drift as _ed
    except Exception:
        return
    monkeypatch.setattr(_ed, '_engine', lambda: None)


class _AlwaysOld(dict):
    """Every key a board from before signing: it is sent Bearer, one call per request."""
    def get(self, k, default=None):
        return dict.get(self, k, float('inf'))


@pytest.fixture(autouse=True)
def _hermetic_satellite_signing(tmp_path, monkeypatch):
    """The satellite driver remembers in user/device_signed.json which boards sign; a fake
    board answering 200 would write the dev box's real file. Boards in tests take the key
    itself unless a test says otherwise (tests/test_devices_satellite_signed.py sets _old)."""
    try:
        from core.devices.drivers import satellite as _s
    except Exception:
        return
    monkeypatch.setattr(_s, 'SIGNED_FILE', tmp_path / 'device_signed.json')
    monkeypatch.setattr(_s, '_signed', set())
    monkeypatch.setattr(_s, '_old', _AlwaysOld())
    monkeypatch.setattr(_s, '_skew', {})


# ── Somebody is acting (v3 rung 2) ──
# core/acting.py names who a turn, task or request is done for. The day "nobody
# acting" refuses (rung 4), thousands of tests that call a route or a tool
# straight would fail at once, so every test acts as the one person, through a
# door called 'test'. That default would also hide a door that forgot to set
# anyone, so the proof of each door is a test marked `nobody_acting`: it starts
# with nobody, goes in through the door, and asserts who it found inside.
#
# RULE 1 IS ON FOR EVERY TEST (v3 rung 4-11c). The install ships with the
# refusal off until its list of unnamed doors has stayed empty (core/acting.py);
# the suite holds the code to the rule already. Whatever a test starts that
# reaches a turn, a tool or a person's data with nobody acting is refused, and
# the test fails: a new house loop that forgets to name its person is caught
# here, not on someone's install. A thread a test starts itself carries the
# test's person (acting.spawn, acting.carry). A test of what the shipped
# install does today (noted, and still answered) is marked `noting_only`.
def pytest_configure(config):
    config.addinivalue_line('markers', 'nobody_acting: start with nobody acting (a test that proves a door sets them)')
    config.addinivalue_line('markers', 'noting_only: nobody acting is noted, not refused (the install as it ships today)')


@pytest.fixture(autouse=True)
def _somebody_is_acting(request):
    # The switch is set and put back BY HAND, and no test patches it: a
    # `monkeypatch` of it is undone after this fixture has gone, and left the
    # refusal on between tests, where other fixtures are put away with nobody
    # acting (a patched palace attribute is put back through the palace). Off
    # is what every process starts with, so off is what is left behind.
    from core import acting
    acting._REFUSING = not request.node.get_closest_marker('noting_only')
    try:
        if request.node.get_closest_marker('nobody_acting'):
            yield
        else:
            with acting.as_(acting.ONE, 'test'):
                yield
    finally:
        acting._REFUSING = False


# core/plugin_settings.home() is the data folder's own id: everything a plugin
# or a task keeps in the credential store is kept under it. The suite's temp
# user folder is given an id file by whichever test first boots enough of the
# app to mint one, and from then on every later test in that worker would
# move its fixtures' secrets into the session's credential store (a
# byte-for-byte test of tasks.json failed that way in a parallel run,
# 2026-12-08). So: no id unless a test names one (it patches `home` itself).
@pytest.fixture(autouse=True)
def _no_data_folder_id_unless_a_test_names_one(monkeypatch):
    import core.plugin_settings as _ps
    monkeypatch.setattr(_ps, 'home', lambda: None)
    yield
