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
    roots = [_GUARD_ROOT / n for n in ('user', 'user_backups', 'user_restore', 'user.old', 'user.old.prev', 'user.new')]
    roots.append(_REAL_CONFIG_DIR)
    out = set()
    for r in roots:
        out.add(str(r))
        try:
            out.add(str(r.resolve()))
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
                 'shutil.move', 'shutil.copyfile',
                 # looking, not changing
                 'os.listdir', 'os.scandir', 'os.walk', 'glob.glob', 'glob.glob/2',
                 'pathlib.Path.glob', 'pathlib.Path.rglob', 'shutil.copytree'}
_GUARD_LOOKS = {'os.listdir', 'os.scandir', 'os.walk', 'glob.glob', 'glob.glob/2',
                'pathlib.Path.glob', 'pathlib.Path.rglob', 'shutil.copytree'}
_GUARD_CODE = str(_GUARD_ROOT / 'user' / 'plugins')      # plugin code kept in this checkout: reading it is fine
# The only DATA a test may read from the real install, each with its reason.
_GUARD_MAY_READ = {
    # the developer's own list of strings that must never be committed, kept
    # out of git on purpose; tests/test_no_private_leaks.py sweeps the tree for them
    str(_GUARD_ROOT / 'user' / 'megashark_needles.txt'),
}


class RealInstallRefused(PermissionError):
    """A test (or an import, or a thread a test left behind) reached for the
    real install. Point it at tmp_path, or ask core.paths for the path."""
# Where each event carries its dir_fd arguments (CPython's audit event table).
_GUARD_DIR_FD = {'os.remove': (1,), 'os.rmdir': (1,), 'os.mkdir': (2,), 'os.chmod': (2,), 'os.utime': (3,),
                 'os.rename': (2, 3), 'os.link': (2, 3), 'os.symlink': (2,)}


def _guard_inside(p):
    """The absolute path when p is under a guarded place, else None."""
    try:
        if isinstance(p, int):
            return None                              # an fd: its open was already seen
        s = os.fsdecode(p)
        if s.startswith('file:'):                    # a sqlite URI
            s = s[5:].split('?', 1)[0]
        s = os.path.abspath(s)
    except Exception:
        return None
    if os.sep + '__pycache__' in s:
        return None                                  # the import system's bytecode cache, not data:
                                                     # a user plugin whose source changed is recompiled on import
    for root in _GUARD_ROOTS:
        if s == root or s.startswith(root + os.sep):
            return s
    return None


def _guard_note(what, path):
    who = os.environ.get('PYTEST_CURRENT_TEST', 'collection, an import, or a stray thread').split(' (')[0]
    seen = _GUARD_TOUCHES.setdefault((what, path), [])
    if who not in seen and len(seen) < 25:
        seen.append(who)
    _guard_live.append((what, path))


def _guard_is_code(path):
    """A place under a guarded root that may be READ."""
    if sys.platform == 'darwin' and path.startswith(str(_REAL_CONFIG_DIR)):
        return True
    return path == _GUARD_CODE or path.startswith(_GUARD_CODE + os.sep) or path in _GUARD_MAY_READ


def _guard_see(event, args):
    """Record what this event does to a guarded place. Returns the hits it added
    (what, absolute path); empty for everything else."""
    if event not in _GUARD_EVENTS:
        return ()
    before = len(_guard_live)
    try:
        # A name given relative to an open directory (dir_fd), the way
        # shutil.rmtree removes a tree's children, is not relative to the cwd.
        # Read as if it were, a temp tree's child named `user` was taken for
        # the real one. The call that started it carries the whole path.
        if any(isinstance(args[i], int) and args[i] >= 0 for i in _GUARD_DIR_FD.get(event, ()) if len(args) > i):
            return ()
        if event == 'open':
            path, mode, flags = (args + (None, None, None))[:3]
            writes = (isinstance(mode, str) and any(c in mode for c in 'wax+')) or \
                     (mode is None and isinstance(flags, int) and flags & _WRITE_FLAGS)
            hit = _guard_inside(path)
            if hit and not writes and mode is None and not os.path.isabs(os.fsdecode(path)):
                # os.open() of a bare name to read: the event does not carry
                # dir_fd, and this is how shutil.rmtree walks into a temp
                # tree's child (one named `user_backups`, with the cwd at the
                # repo root, read as the real one). The app reads with open().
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
            hit = _guard_inside(args[0])
            if hit and not os.path.isdir(hit):       # makedirs(exist_ok=True) on a folder that is there changes nothing
                _guard_note('mkdir', hit)
        elif event in ('os.rename', 'shutil.move', 'shutil.copyfile', 'os.link', 'os.symlink'):
            for i, side in ((0, 'from'), (1, 'to')):
                hit = _guard_inside(args[i]) if len(args) > i else None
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
        else:                                        # remove, rmdir, truncate, chmod, utime, rmtree
            hit = _guard_inside(args[0]) if args else None
            if hit:
                _guard_note(event, hit)
    except Exception:
        pass                                         # reading the event must never break the code it watches
    return tuple(_guard_live[before:])


def _guard_hook(event, args):
    hits = _guard_see(event, args)
    if hits:
        what, path = hits[0]
        if sys.platform == 'darwin' and path.startswith(str(_REAL_CONFIG_DIR)):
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
import core.paths as _paths  # noqa: E402
_paths.set_base(_SESSION_TMP / 'install')
(_SESSION_TMP / 'install' / 'user').mkdir(parents=True)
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


# Her real data is never a test fixture (2026-11-14). The full suite was found
# writing the dev box's real install on every run: user/history/.active_chat
# (a ChatSessionManager() built on the default folder also OPENS the real
# history database), user/settings.json (read and written back about 25 times
# by one fixture), and a 150 MB "manual" backup in user_backups/ whose rotation
# can delete a backup the person made. These refuse at the class, for the whole
# process and from import time, so a fresh instance, the module singleton and a
# thread that outlives its test's monkeypatch all meet the same refusal, and
# every attempt is listed at the end of the run with the test that made it.
import os

_REAL = Path(__file__).parent.resolve()
_LEAKS = []


def _same(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, TypeError):
        return False


def _refuse(what):
    line = f"{what}  [{os.environ.get('PYTEST_CURRENT_TEST', 'no test running: collection or a stray thread')}]"
    _LEAKS.append(line)
    raise RuntimeError(f"a test reached the real install: {line}. Point it at tmp_path.")


try:
    from core.chat import history as _hist_mod
    _real_history_init = _hist_mod.ChatSessionManager.__init__

    def _guarded_history_init(self, *a, **k):
        given = k.get('history_dir', a[1] if len(a) > 1 else None)
        folder = Path(given) if given is not None else _REAL / "user" / "history"     # the default: the install's own
        if _same(folder if folder.is_absolute() else _REAL / folder, _REAL / "user" / "history"):
            _refuse("ChatSessionManager() on the real user/history (pass history_dir=str(tmp_path))")
        return _real_history_init(self, *a, **k)

    _hist_mod.ChatSessionManager.__init__ = _guarded_history_init
except Exception:
    pass

try:
    from core import settings_manager as _sm_mod

    def _guard_settings(name):
        real = getattr(_sm_mod.SettingsManager, name)

        def guarded(self, *a, **k):
            if _same(Path(self.BASE_DIR) / 'user' / 'settings.json', _REAL / 'user' / 'settings.json'):
                _refuse(f"SettingsManager.{name} would write the real user/settings.json")
            return real(self, *a, **k)
        setattr(_sm_mod.SettingsManager, name, guarded)

    for _name in ('save', '_remove_key_from_file', 'reset_to_defaults'):
        _guard_settings(_name)
except Exception:
    pass

try:
    from core import backup as _bk_mod

    def _guard_backup(name):
        real = getattr(_bk_mod.Backup, name)

        def guarded(self, *a, **k):
            dest = (k.get('dest_dir') or (a[2] if len(a) > 2 else None)) if name == 'create_backup' else None
            if _same(dest or self.backup_dir, _REAL / 'user_backups'):
                _refuse(f"Backup.{name} in the real user_backups/")
            if name == 'create_backup' and _same(self.user_dir, _REAL / 'user'):
                _refuse("Backup.create_backup of the real user/ folder")
            return real(self, *a, **k)
        setattr(_bk_mod.Backup, name, guarded)

    for _name in ('create_backup', 'rotate_backups', 'delete_backup'):
        _guard_backup(_name)
except Exception:
    pass


# Her personas and the new-chat defaults (2026-11-16): the persona manager is
# one singleton on the real user/personas/personas.json, and a scope delete now
# releases the personas that held the scope (core/referrers.py scope_deleted).
# A test that deletes a scope a real persona happens to hold would have
# rewritten her file. Reading stays allowed; a write is refused.
try:
    from core.personas import persona_manager as _pm_singleton     # the package exports the INSTANCE under the module's name
    _PersonaManager = type(_pm_singleton)
    _real_persona_save = _PersonaManager._save_to_user

    def _guarded_persona_save(self, *a, **k):
        if _same(Path(self.USER_DIR) / 'personas.json', _REAL / 'user' / 'personas' / 'personas.json'):
            _refuse("PersonaManager._save_to_user would write the real user/personas/personas.json")
        return _real_persona_save(self, *a, **k)

    _PersonaManager._save_to_user = _guarded_persona_save
except Exception:
    pass

try:
    import json as _json
    _real_repoint_defaults = _hist_mod.repoint_chat_defaults

    def _guarded_repoint_defaults(key, old, new):
        path = _hist_mod._user_chat_defaults_path()
        if _same(path, _REAL / 'user' / 'settings' / 'chat_defaults.json'):
            try:
                held = _json.loads(path.read_text(encoding='utf-8-sig')).get(key) == old
            except Exception:
                held = False
            if held:
                _refuse("repoint_chat_defaults would rewrite the real user/settings/chat_defaults.json")
            return False
        return _real_repoint_defaults(key, old, new)

    _hist_mod.repoint_chat_defaults = _guarded_repoint_defaults
except Exception:
    pass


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
        if path == root or path.startswith(root + os.sep):
            base = os.path.dirname(root)
            rel = os.path.relpath(path, base) if base.startswith(str(_GUARD_ROOT)) else 'CONFIG/' + os.path.relpath(path, root)
            return rel.replace(os.sep, '/')
    return path


def _guard_unknown(hits, at_import=False):
    """The writes nothing excuses. The known list excuses only what happened
    outside any test (at_import)."""
    return sorted({f"{what}: {_guard_rel(path)}" for what, path in hits
                   if not (at_import and (what, _guard_rel(path)) in _GUARD_KNOWN)})


def pytest_runtest_setup(item):
    del _guard_live[:]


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
    if _LEAKS:
        terminalreporter.section("REAL INSTALL REACHED BY TESTS (refused)")
        for line in dict.fromkeys(_LEAKS):
            terminalreporter.write_line(line)
    if _GUARD_TOUCHES:
        terminalreporter.section(f"REAL INSTALL TOUCHED DURING THE RUN ({len(_GUARD_TOUCHES)} places, path guard)")
        for (what, path), tests in sorted(list(_GUARD_TOUCHES.items()), key=lambda kv: (kv[0][1], kv[0][0])):
            terminalreporter.write_line(f"{what}: {_guard_rel(path)}")
            for t in tests:
                terminalreporter.write_line(f"    {t}")


_classic_n = [0]
try:
    # Pinned for the whole process too (see the metrics pin above): between tests
    # these went back to None, which means the real file.
    from plugins.memory.tools import knowledge_tools as _ck, memory_tools as _cm, goals_tools as _cg
    for _mod, _name in ((_ck, 'knowledge.db'), (_cm, 'memory.db'), (_cg, 'goals.db')):
        _mod._db_path = _SESSION_TMP / 'classic' / '0' / _name
except Exception:
    pass


@pytest.fixture(autouse=True)
def _no_real_classic_stores(monkeypatch):
    """The three classic stores (core/plugins/memory) find their file once and keep
    it in a module global. core/documents.py keeps every chat's attached documents
    in the classic knowledge store, so ANY test that deleted or renamed a chat was
    deleting or renaming that chat's documents in the dev box's real
    user/knowledge.db (the path guard found more than 25 such tests, 2026-12-01).
    Every test gets its own empty files; a test that sets the path itself still wins."""
    try:
        from plugins.memory.tools import knowledge_tools, memory_tools, goals_tools
    except Exception:
        return
    # A folder of its own, outside the test's tmp_path (a test that lists its
    # tmp_path must not find ours), and not created until a store opens.
    _classic_n[0] += 1
    here = _SESSION_TMP / 'classic' / str(_classic_n[0])
    for mod, name in ((knowledge_tools, 'knowledge.db'), (memory_tools, 'memory.db'), (goals_tools, 'goals.db')):
        monkeypatch.setattr(mod, '_db_path', here / name)
        monkeypatch.setattr(mod, '_db_initialized', False)
        if hasattr(mod, '_backfill_done'):
            monkeypatch.setattr(mod, '_backfill_done', False)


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
def pytest_configure(config):
    config.addinivalue_line('markers', 'nobody_acting: start with nobody acting (a test that proves a door sets them)')


@pytest.fixture(autouse=True)
def _somebody_is_acting(request):
    from core import acting
    if request.node.get_closest_marker('nobody_acting'):
        yield
        return
    with acting.as_(acting.ONE, 'test'):
        yield
