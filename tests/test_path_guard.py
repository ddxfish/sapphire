"""The path guard (top of the root conftest.py) watches the PLACES tests must
never touch: the real user/, the backup and restore folders, the OS config dir.
It refuses the call and fails the test. These canaries prove it is installed
and sees what it should, without ever touching those places (v3 rung 1,
2026-12-01; reads and the refusal, rung 2).

`_guard_see` is the half that reads an event and records it; `_guard_hook` is
what Python calls: it runs `_guard_see` and raises when something was recorded.
"""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / 'user'


@pytest.fixture
def guard(request):
    """The root conftest as a module. The run's own report is put back afterwards."""
    mod = next(p for p in request.config.pluginmanager.get_plugins()
               if getattr(p, '__file__', None) and Path(p.__file__).resolve() == ROOT / 'conftest.py')
    seen = {k: list(v) for k, v in mod._GUARD_TOUCHES.items()}
    yield mod
    mod._GUARD_TOUCHES.clear()
    mod._GUARD_TOUCHES.update(seen)


@contextmanager
def watching(guard):
    """What the guard saw inside the block, as (what, file name). The entries are
    taken back out before the test body ends: the guard fails a test at the end
    of its body, and a canary must not fail itself."""
    del guard._guard_live[:]
    box = []
    try:
        yield box
    finally:
        box.extend((what, Path(path).name) for what, path in guard._guard_live)
        box.append(list(guard._guard_live))          # last item: the raw hits
        del guard._guard_live[:]


def test_the_hook_is_really_installed_in_this_interpreter(guard):
    """A real open() for writing, on a path under the real user/: the audit
    event fires before the system call, the guard refuses it, and nothing is
    created."""
    ghost = REAL / 'no-such-folder-path-guard-canary' / 'x.txt'
    with watching(guard) as saw:
        with pytest.raises(guard.RealInstallRefused) as e:
            open(ghost, 'w')
    assert ('write', 'x.txt') in saw
    assert 'tmp_path' in str(e.value) and isinstance(e.value, PermissionError)
    assert not ghost.parent.exists()


def test_reading_the_real_install_is_seen_too(guard):
    """The run has its own temp install, so nothing has a reason to open the
    real one. A guard that only watched writes let a test read the whole real
    user/ on its way to a network call (2026-12-01)."""
    with watching(guard) as saw:
        guard._guard_see('open', (str(REAL / 'settings.json'), 'r', 0))
        guard._guard_see('open', (str(REAL / 'settings.json'), None, os.O_RDONLY))
        guard._guard_see('sqlite3.connect', (f"file:{REAL / 'memory' / 'mind.db'}?mode=ro",))
        guard._guard_see('shutil.copyfile', (str(REAL / 'a'), '/tmp/elsewhere'))
        guard._guard_see('os.scandir', (str(REAL / 'history'),))
        guard._guard_see('pathlib.Path.rglob', (REAL, '*'))
        guard._guard_see('glob.glob', (str(REAL / 'prompts' / '*.json'), False))
    assert saw[:-1] == [('read', 'settings.json'), ('read', 'settings.json'), ('database opened to read', 'mind.db'),
                        ('read', 'a'), ('looked in', 'history'), ('looked in', 'user'), ('looked in', '*.json')]


def test_the_real_read_calls_are_refused_before_anything_is_read(guard):
    """Real calls, on the real folder itself: each is stopped at the audit
    event, so not one name or byte of it is read."""
    import glob
    calls = [lambda: open(REAL / 'settings.json', encoding='utf-8'),
             lambda: os.listdir(REAL),
             lambda: os.scandir(REAL),
             lambda: list(os.walk(REAL)),
             lambda: list(REAL.rglob('*')),
             lambda: list(REAL.glob('*.json')),
             lambda: glob.glob(str(REAL / '*')),
             lambda: sqlite3.connect(f"file:{REAL / 'no-such.db'}?mode=ro", uri=True),
             lambda: (REAL / 'settings.json').read_bytes()]
    for call in calls:
        with watching(guard) as saw:
            with pytest.raises(guard.RealInstallRefused):
                call()
        assert saw[:-1], "and it is recorded, so the test fails even if the code swallows the refusal"


def test_plugin_code_kept_in_this_checkout_may_be_read(guard):
    """user/plugins holds code: the tests of a plugin kept there import it."""
    with watching(guard) as saw:
        guard._guard_see('open', (str(REAL / 'plugins' / 'someplugin' / 'tools' / 'x.py'), 'r', 0))
        guard._guard_see('os.listdir', (str(REAL / 'plugins'),))
        guard._guard_see('os.scandir', (str(REAL / 'plugins' / 'someplugin'),))
    assert saw == [[]]
    with watching(guard) as saw:                         # reading only: a write there is still a write
        guard._guard_see('open', (str(REAL / 'plugins' / 'someplugin' / 'plugin.json'), 'w', 0))
        guard._guard_see('open', (str(REAL / 'plugin_state' / 'x.json'), 'r', 0))      # and its neighbour is data
    assert saw[:-1] == [('write', 'plugin.json'), ('read', 'x.json')]


def test_every_kind_of_write_is_seen(guard):
    g = guard._guard_see
    with watching(guard) as saw:
        g('open', (str(REAL / 'a.json'), 'a', 0))
        g('open', (str(REAL / 'b.json'), None, os.O_WRONLY | os.O_CREAT))
        g('sqlite3.connect', (str(REAL / 'memory' / 'mind.db'),))
        g('os.rename', (str(REAL / 'c.tmp'), str(REAL / 'c.json')))
        g('os.remove', (str(REAL / 'd.json'),))
        g('shutil.rmtree', (str(REAL / 'history'),))
        g('os.mkdir', (str(REAL / 'not-there-yet'),))
    assert saw[:-1] == [('write', 'a.json'), ('write', 'b.json'),
                        ('database opened for writing', 'mind.db'),
                        ('os.rename from', 'c.tmp'), ('os.rename to', 'c.json'),
                        ('os.remove', 'd.json'), ('shutil.rmtree', 'history'),
                        ('mkdir', 'not-there-yet')]


def test_making_a_folder_that_is_already_there_changes_nothing(guard):
    with watching(guard) as saw:
        guard._guard_see('os.mkdir', (str(REAL),))
    assert saw == [[]]


def test_the_other_guarded_places(guard):
    with watching(guard) as saw:
        for place in (ROOT / 'user_backups' / 'x.tar.gz', ROOT / 'user_restore' / 'pending.tar.gz',
                      guard._REAL_CONFIG_DIR / 'credentials.json'):
            guard._guard_see('open', (str(place), 'w', 0))
    assert [n for _w, n in saw[:-1]] == ['x.tar.gz', 'pending.tar.gz', 'credentials.json']


def test_a_relative_path_is_resolved_like_the_app_would(guard, monkeypatch):
    monkeypatch.chdir(ROOT)
    with watching(guard) as saw:
        guard._guard_see('open', ('user/history/x.db', 'w', 0))
    assert saw[:-1] == [('write', 'x.db')]


def test_a_tmp_path_and_the_repo_itself_are_free(guard, tmp_path):
    with watching(guard) as saw:
        (tmp_path / 'user').mkdir()
        (tmp_path / 'user' / 'settings.json').write_text('{}', encoding='utf-8')
        sqlite3.connect(tmp_path / 'x.db').close()
        guard._guard_see('open', (str(ROOT / 'core' / 'x.py'), 'w', 0))
    assert saw == [[]]


def test_the_import_systems_bytecode_cache_is_not_data(guard):
    """A user plugin whose source changed is recompiled when a test imports it."""
    with watching(guard) as saw:
        guard._guard_see('os.mkdir', (str(REAL / 'plugins' / 'someplugin' / '__pycache__'),))
        guard._guard_see('open', (str(REAL / 'plugins' / 'someplugin' / '__pycache__' / 'x.cpython-311.pyc.123'), 'wb', 0))
        guard._guard_see('os.rename', (str(REAL / 'plugins' / 'someplugin' / '__pycache__' / 'x.pyc.123'),
                                        str(REAL / 'plugins' / 'someplugin' / '__pycache__' / 'x.pyc')))
    assert saw == [[]]


def test_the_one_private_file_a_test_may_read(guard):
    """Exactly one, named: the developer's own never-commit list."""
    assert [Path(f).name for f in guard._GUARD_MAY_READ] == ['megashark_needles.txt']
    with watching(guard) as saw:
        guard._guard_see('open', (str(REAL / 'megashark_needles.txt'), 'r', 0))
    assert saw == [[]]
    with watching(guard) as saw:
        guard._guard_see('open', (str(REAL / 'megashark_needles.txt'), 'w', 0))
    assert saw[:-1] == [('write', 'megashark_needles.txt')]


def test_the_known_list_is_short_and_says_why(guard):
    """Every entry is a debt with a reason. It only ever shrinks, and since
    the run moved onto a temp install (v3 rung 2) it is empty: nothing in the
    suite, an import included, writes the real install."""
    assert guard._GUARD_KNOWN == {}


def test_a_write_fails_the_test_that_made_it(guard, monkeypatch):
    """What the report hook reads. The known list excuses a write made outside
    any test (an import) and nothing else: the same write from inside a test
    fails it."""
    monkeypatch.setitem(guard._GUARD_KNOWN, ('database opened for writing', 'user/metrics/token_usage.db'),
                        'an example entry: the list itself is empty')
    with watching(guard) as saw:
        guard._guard_see('open', (str(REAL / 'settings.json'), 'w', 0))
        guard._guard_see('sqlite3.connect', (str(REAL / 'metrics' / 'token_usage.db'),))     # known, at import
    assert guard._guard_unknown(saw[-1], at_import=True) == ['write: user/settings.json']
    assert guard._guard_unknown(saw[-1]) == ['database opened for writing: user/metrics/token_usage.db',
                                             'write: user/settings.json']


class _Report:
    def __init__(self, when, passed=True):
        self.when, self.passed, self.outcome, self.longrepr = when, passed, 'passed' if passed else 'failed', None


def _through_the_report_hook(guard, rep, hits):
    """Run the real report hook over a report, with `hits` recorded as the phase's writes."""
    del guard._guard_live[:]
    gen = guard.pytest_runtest_makereport(None, None)
    next(gen)
    guard._guard_live.extend(hits)
    try:
        gen.send(type('Outcome', (), {'get_result': lambda self: rep})())
    except StopIteration:
        pass
    if rep.when != 'setup':
        assert guard._guard_live == [], "the next phase starts from nothing"
    return rep


def test_the_report_hook_charges_the_body_and_the_teardown(guard):
    """A fixture's code after `yield` runs with the real paths already put
    back. A write there used to be listed at the end and fail nothing."""
    hit = [('write', str(REAL / 'settings.json'))]
    for when in ('call', 'teardown'):
        rep = _through_the_report_hook(guard, _Report(when), hit)
        assert rep.outcome == 'failed' and 'user/settings.json' in rep.longrepr, when
    assert 'teardown' in rep.longrepr
    assert _through_the_report_hook(guard, _Report('call'), []).outcome == 'passed'
    assert _through_the_report_hook(guard, _Report('setup'), hit).outcome == 'passed', "setup's writes are charged with the body"
    del guard._guard_live[:]


def test_the_real_events_have_the_shape_the_hook_reads(guard, tmp_path):
    """Every other canary hands the guard a tuple written by hand. These are the
    real calls, each on a path under the real user/ (in a folder that does not
    exist, for good measure): the audit event fires and the guard refuses the
    call, so nothing is made or changed."""
    import shutil
    gone = REAL / 'no-such-folder-path-guard-canary'
    here = tmp_path / 'mine.txt'
    here.write_text('x', encoding='utf-8')
    calls = {
        'database opened for writing': lambda: sqlite3.connect(str(gone / 'x.db')),
        'os.rename from': lambda: os.rename(gone / 'a', tmp_path / 'b'),
        'os.rename to': lambda: os.rename(tmp_path / 'never', gone / 'b'),
        'os.remove': lambda: os.remove(gone / 'x'),
        'os.rmdir': lambda: os.rmdir(gone / 'd'),
        'mkdir': lambda: os.mkdir(gone / 'd'),
        'os.truncate': lambda: os.truncate(gone / 'x', 0),
        'os.chmod': lambda: os.chmod(gone / 'x', 0o600),
        'os.utime': lambda: os.utime(gone / 'x'),
        'shutil.rmtree': lambda: shutil.rmtree(gone / 'tree'),
        'shutil.move from': lambda: shutil.move(str(gone / 'x'), str(tmp_path / 'y')),
        'shutil.copyfile to': lambda: shutil.copyfile(here, gone / 'copy.txt'),
        'os.link to': lambda: os.link(here, gone / 'hard'),
        'os.symlink to': lambda: os.symlink(here, gone / 'soft'),
    }
    for what, call in calls.items():
        with watching(guard) as saw:
            with pytest.raises((OSError, sqlite3.Error)):
                call()
        assert what in [w for w, _ in saw[:-1]], f"{what}: the guard saw {saw[:-1]}"
    assert not gone.exists() and here.read_text(encoding='utf-8') == 'x'


def test_a_temp_tree_with_a_folder_named_user_is_not_the_real_one(guard, tmp_path, monkeypatch):
    """shutil.rmtree removes a tree's children by bare name, relative to an
    open directory. Read as relative to the cwd, the child `user` of a temp
    tree was `./user`: the real one, from the repo root. (Every restore and
    every move of the data folder in a test builds exactly such a tree.)"""
    import shutil
    monkeypatch.chdir(ROOT)
    tree = tmp_path / 'install'
    for name in ('user', 'user.old', 'user.new', 'user_backups'):
        (tree / name / 'history').mkdir(parents=True)
        (tree / name / 'settings.json').write_text('{}', encoding='utf-8')
    with watching(guard) as saw:
        shutil.rmtree(tree)
    assert saw == [[]], f"the guard took a temp tree for the real install: {saw[:-1]}"
    assert not tree.exists() and REAL.is_dir()


def test_the_stores_that_open_by_themselves_are_pinned_for_the_whole_run(guard):
    """Between tests a per-test redirect is gone. A thread that outlives its
    test, or a plugin's own tests, then found the real file."""
    import core.metrics as m
    assert not str(m.DB_PATH).startswith(str(REAL))
    import core.knowledge_db as knowledge_db            # chat documents: every install, with or without a classic plugin
    for mod in (knowledge_db, *_classic_stores()):
        assert mod._db_path is not None and not str(mod._db_path).startswith(str(REAL))


def _classic_stores():
    """The classic memory engine's two own files, where a classic plugin can be
    imported at all: it is not in core (v3 rung 3I), but one installed from the
    store into this checkout's user/plugins is imported by the same name, and
    the root conftest pins it the same way."""
    try:
        from plugins.memory.tools import memory_tools, goals_tools
    except ImportError:
        return ()
    return (memory_tools, goals_tools)


def test_the_knowledge_file_never_points_at_the_real_install():
    """core/documents.py keeps chat attachments in knowledge.db: a chat delete
    in a test was a delete in the real user/knowledge.db."""
    import core.knowledge_db as knowledge_db
    assert REAL not in Path(knowledge_db.path()).resolve().parents
    for mod in _classic_stores():
        assert REAL not in Path(mod._get_db_path()).resolve().parents


def test_the_guard_finds_the_config_dir_the_way_the_app_does(guard, monkeypatch):
    """The conftest moves the config dir to a temp folder before core/setup.py
    is imported, so it works out the REAL one (the one to watch) with its own
    copy of the rule. This holds the two copies together."""
    from core.setup import get_config_dir
    for key, value in guard._REAL_CONFIG_ENV.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    assert get_config_dir() == guard._REAL_CONFIG_DIR


def test_the_run_has_its_own_config_dir(guard):
    import sys
    from core.setup import get_config_dir, CONFIG_DIR
    if sys.platform == 'darwin':
        pytest.skip('macOS finds the config dir from the home folder; the guard watches the real one')
    assert guard._SESSION_TMP in get_config_dir().parents
    assert CONFIG_DIR == get_config_dir(), "fixed at import on the temp one"
    assert get_config_dir() != guard._REAL_CONFIG_DIR


# ── the holes the 2026-12-02 hunt found ──

@pytest.mark.parametrize('name', ['user.old', 'user.old.prev', 'user.new', 'wakeword'])
def test_the_old_copies_and_the_wake_word_folder_are_guarded(guard, name):
    """user.old is a whole earlier user/ in plain files; wakeword/ is a
    person's own recordings, kept beside user/ and not moved by the temp install."""
    with watching(guard) as saw:
        guard._guard_see('open', (str(ROOT / name / 'x.json'), 'w', 0))
        guard._guard_see('os.listdir', (str(ROOT / name),))
    assert saw[:-1] == [('write', 'x.json'), ('looked in', name)]


def test_a_tree_removed_or_moved_from_above_is_refused(guard):
    """shutil.rmtree walks through directory handles: started one folder too
    high it deleted its way down through user/ with no event naming it."""
    if not REAL.is_dir():
        pytest.skip('no user/ in this checkout')
    with watching(guard) as saw:
        guard._guard_see('shutil.rmtree', (str(ROOT),))
        guard._guard_see('shutil.rmtree', (str(ROOT.parent),))
        guard._guard_see('shutil.move', (str(ROOT), '/somewhere/else'))
        guard._guard_see('shutil.rmtree', (str(ROOT / 'core'),))           # holds nothing guarded
    kinds = [what for what, _n in saw[:-1]]
    assert kinds == ['shutil.rmtree of a folder that holds'] * 2 + ['shutil.move of a folder that holds']


def test_a_name_relative_to_a_directory_handle_is_read_against_the_handle(guard, tmp_path):
    """Both ways. A temp tree's child named `user` is NOT the real one (the
    cwd is the repo root here); a name relative to a handle on the real folder IS."""
    if not os.path.isdir('/proc/self/fd'):
        pytest.skip('needs /proc to ask what a handle points at')
    (tmp_path / 'user').mkdir()
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        with watching(guard) as saw:
            guard._guard_see('os.rmdir', ('user', fd))
            guard._guard_see('os.remove', ('user_backups', fd))
            guard._guard_see('os.scandir', (fd,))
        assert saw == [[]]
        # an ABSOLUTE path ignores the handle it came with, as the OS does
        with watching(guard) as saw:
            guard._guard_see('os.remove', (str(REAL / 'settings.json'), fd))
        assert saw[:-1] == [('os.remove', 'settings.json')]
    finally:
        os.close(fd)


def test_what_is_done_through_a_handle_on_the_real_folder_is_refused(guard, monkeypatch):
    """os.open() of a bare name to read is the one thing the guard lets by (the
    event carries no dir_fd; see the conftest). Everything then done THROUGH
    that handle is seen."""
    if not REAL.is_dir() or not os.path.isdir('/proc/self/fd'):
        pytest.skip('needs a user/ folder and /proc')
    monkeypatch.chdir(ROOT)
    fd = os.open('user', os.O_RDONLY)                    # a handle only: nothing is listed or read
    try:
        with watching(guard) as saw:
            for call in (lambda: os.listdir(fd), lambda: os.scandir(fd),
                         lambda: os.remove('no-such-file-path-guard-canary', dir_fd=fd),
                         lambda: os.mkdir('no-such-folder-path-guard-canary', dir_fd=fd)):
                with pytest.raises(guard.RealInstallRefused):
                    call()
        assert [what for what, _n in saw[:-1]] == ['looked in', 'looked in', 'os.remove', 'mkdir']
    finally:
        os.close(fd)
    assert not (REAL / 'no-such-folder-path-guard-canary').exists()


def test_a_relative_path_with_a_folder_in_it_is_not_the_bare_name_exception(guard, monkeypatch):
    monkeypatch.chdir(ROOT)
    with watching(guard) as saw:
        with pytest.raises(guard.RealInstallRefused):
            os.open(os.path.join('user', 'no-such-file-path-guard-canary'), os.O_RDONLY)
    assert saw[:-1] == [('read', 'no-such-file-path-guard-canary')]


def test_both_spellings_of_this_checkout_are_watched(guard):
    """The app builds on .absolute(), the guard used to know only .resolve():
    in a checkout reached through a link the two differ."""
    for here in (guard._GUARD_ROOT, guard._GUARD_HERE):
        assert os.path.normcase(str(here / 'user')) in guard._GUARD_ROOTS


def test_the_guard_does_not_follow_a_patched_platform(guard, monkeypatch):
    """Tests patch sys.platform. On 'darwin' the guard used to treat the real
    config dir as readable and stop refusing writes to it."""
    import sys
    if guard._IS_MAC:
        pytest.skip('a real mac: the config dir cannot be moved there')
    monkeypatch.setattr(sys, 'platform', 'darwin')
    with watching(guard) as saw:
        with pytest.raises(guard.RealInstallRefused):
            open(guard._REAL_CONFIG_DIR / 'no-such-file-path-guard-canary', 'r')
    assert saw[:-1] == [('read', 'no-such-file-path-guard-canary')]


def test_model_weights_may_be_read_and_nothing_else_new(guard):
    with watching(guard) as saw:
        guard._guard_see('open', (str(REAL / 'models' / 'dtln' / 'model_1.onnx'), 'rb', 0))
        guard._guard_see('open', (str(REAL / 'models' / 'dtln' / 'model_1.onnx'), 'wb', 0))
        guard._guard_see('open', (str(REAL / 'modelsX' / 'a.onnx'), 'rb', 0))
    assert saw[:-1] == [('write', 'model_1.onnx'), ('read', 'a.onnx')]
