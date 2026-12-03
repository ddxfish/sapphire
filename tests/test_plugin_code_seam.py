"""Where plugin source becomes code (v3 rung 2, step E).

Four places turn a plugin's file into running code: the loader's own exec
(hooks, commands, routes, providers), the tool loader, the schedule runner and
the daemon loader. These tests pin what each leaves behind today (the module's
name, its file, whether a bytecode cache appears), so one seam can be put under
all of them without anything a plugin can see changing.
"""
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_plugin_loader import _make_mock_fm  # noqa: E402


def write(folder, rel, text):
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding='utf-8')
    return path


@pytest.fixture
def clean_modules():
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        if name.startswith(('plugins.zz', 'plugin_zz', 'zz_')):
            sys.modules.pop(name, None)


TOOL = '''
    import sys
    RUNS = globals().get('RUNS', 0) + 1
    SEEN_WHILE_RUNNING = __name__ in sys.modules
    ENABLED = True
    TOOLS = [{"type": "function", "function": {"name": "zz_seam_tool", "description": "d",
              "parameters": {"type": "object", "properties": {}}}}]
    def execute(function_name, arguments, config):
        return "ok", True
'''


# ── the loader's own exec: hooks, commands, routes, providers ──

def test_exec_as_module_registers_the_name_and_leaves_no_cache(tmp_path, clean_modules):
    from core.plugin_loader import _exec_as_module
    path = write(tmp_path, 'zz/hooks/h.py', '''
        from __future__ import annotations
        import sys
        from dataclasses import dataclass
        HERE = __name__ in sys.modules          # a module can look itself up while it is being defined
        @dataclass
        class Row:
            n: int
        def run(event):
            return Row(1)
    ''')
    ns = _exec_as_module(path, 'plugin_zz_h')
    assert ns['HERE'] is True and ns['run'](None).n == 1
    mod = sys.modules['plugin_zz_h']
    assert mod.__dict__ is ns and mod.__file__ == str(path)
    assert getattr(mod, '__spec__', None) is None and not hasattr(mod, '__cached__')
    assert not (path.parent / '__pycache__').exists()


def test_exec_as_module_reads_a_file_with_a_byte_order_mark(tmp_path, clean_modules):
    from core.plugin_loader import _exec_as_module
    path = tmp_path / 'bom.py'
    path.write_bytes(b'\xef\xbb\xbfVALUE = 7\n')
    assert _exec_as_module(path, 'plugin_zz_bom')['VALUE'] == 7


def test_a_file_that_fails_does_not_stay_importable(tmp_path, clean_modules):
    from core.plugin_loader import _exec_as_module
    path = write(tmp_path, 'bad.py', 'X = 1\nraise RuntimeError("half way")\n')
    with pytest.raises(RuntimeError):
        _exec_as_module(path, 'plugin_zz_bad')
    assert 'plugin_zz_bad' not in sys.modules
    path = write(tmp_path, 'worse.py', 'def broken(:\n')
    with pytest.raises(SyntaxError) as e:
        _exec_as_module(path, 'plugin_zz_worse')
    assert e.value.filename == str(path) and e.value.lineno == 1, "the error names the plugin's own file and line"


# ── the tool loader ──

def test_a_tool_file_becomes_the_module_an_import_would_find(tmp_path, clean_modules):
    """Its name is the import path (plugins.<folder>.<file>), registered before
    it runs, so `from plugins.x.tools import t` anywhere gets this same module."""
    plugin = tmp_path / 'zz-seam'
    path = write(plugin, 'tools/t.py', TOOL)
    fm = _make_mock_fm()
    fm.register_plugin_tools('zz-seam', plugin, ['tools/t.py'])
    mod = sys.modules['plugins.zz-seam.tools.t']                # the hyphen is kept, verbatim
    assert mod.__file__ == str(path) and mod.SEEN_WHILE_RUNNING is True and mod.RUNS == 1
    assert 'zz_seam_tool' in fm.execution_map
    assert not (path.parent / '__pycache__').exists()
    fm.register_plugin_tools('zz-seam', plugin, ['tools/t.py'])  # already imported: reused, not run again
    assert sys.modules['plugins.zz-seam.tools.t'] is mod and mod.RUNS == 1


def test_a_tool_file_that_fails_is_not_left_half_imported(tmp_path, clean_modules):
    plugin = tmp_path / 'zz-broken'
    write(plugin, 'tools/t.py', 'TOOLS = []\nraise RuntimeError("no")\n')
    _make_mock_fm().register_plugin_tools('zz-broken', plugin, ['tools/t.py'])     # logged and skipped, as before
    assert 'plugins.zz-broken.tools.t' not in sys.modules


# ── the daemon loader ──

def test_a_daemon_is_loaded_under_its_import_name(tmp_path, clean_modules):
    from core.plugin_loader import plugin_loader
    plugin = tmp_path / 'zz-daemon'
    path = write(plugin, 'daemon.py', 'import sys\nNAME = __name__\nHERE = __name__ in sys.modules\ndef start(*a, **k):\n    return 1\n')
    mod = plugin_loader._load_daemon_module(plugin, 'daemon.py', 'plugins.zz-daemon')
    assert mod.NAME == 'plugins.zz-daemon.daemon' and mod.HERE is True
    assert sys.modules['plugins.zz-daemon.daemon'] is mod and mod._pkg_name == 'plugins.zz-daemon.daemon'
    assert mod.__file__ == str(path) and type(mod.__spec__.loader).__name__ == 'SourceFileLoader'


# ── what step E adds ──

def test_one_compile_for_every_site():
    """The three exec sites call the seam; none reads and compiles on its own."""
    root = Path(__file__).resolve().parent.parent
    for rel in ('core/plugin_loader.py', 'core/chat/function_manager.py', 'core/continuity/executor.py'):
        text = (root / rel).read_text(encoding='utf-8')
        assert 'exec(plugin_code(' in text, rel
        assert 'exec(compile(' not in text, f"{rel} compiles plugin source on its own"


def test_the_seam_does_not_pass_its_own_language_flags_on():
    """compile() takes on the __future__ flags of the module that calls it. A
    plugin's annotations are evaluated unless the PLUGIN asks otherwise."""
    from core.plugin_code import plugin_code
    ns = {}
    exec(compile("from __future__ import annotations\n"
                 "def inherit(text): return compile(text, 'x', 'exec')\n"
                 "def clean(path, text):\n    from core.plugin_code import plugin_code\n    return plugin_code(path, text)\n",
                 'caller', 'exec'), ns)
    src = "def f(n: int): pass\nKIND = type(f.__annotations__['n']).__name__\n"
    leaked, kept = {}, {}
    exec(ns['inherit'](src), leaked)
    exec(ns['clean']('plugin.py', src), kept)
    assert leaked['KIND'] == 'str', "the hazard is real: an inherited flag postpones the plugin's annotations"
    assert kept['KIND'] == 'type'
    assert plugin_code('there/plugin.py', 'x = 1').co_filename == 'there/plugin.py'


def test_a_tool_file_with_a_byte_order_mark_loads_now(tmp_path, clean_modules):
    """It loaded as a hook and failed as a tool: two readers, two encodings."""
    plugin = tmp_path / 'zz-bom'
    (plugin / 'tools').mkdir(parents=True)
    (plugin / 'tools' / 't.py').write_bytes(b'\xef\xbb\xbf' + textwrap.dedent(TOOL).replace('zz_seam_tool', 'zz_bom_tool').encode())
    fm = _make_mock_fm()
    fm.register_plugin_tools('zz-bom', plugin, ['tools/t.py'])
    assert 'zz_bom_tool' in fm.execution_map


@pytest.fixture
def user_band(tmp_path, monkeypatch):
    """A folder the loader treats as user/plugins, importable as a package path."""
    import core.plugin_loader as pl
    band = tmp_path / 'user_band'
    band.mkdir()
    monkeypatch.setattr(pl, 'USER_PLUGINS_DIR', band)
    return band


def _plant_stale_cache(source_path, stale_text):
    """A .pyc that Python would accept for `source_path` (same size and
    timestamp) but that was compiled from OTHER code: what a left-over or
    planted cache is."""
    import importlib.util
    import py_compile
    real = source_path.read_text(encoding='utf-8')
    assert len(stale_text) == len(real), "same size, or Python rejects the cache by itself"
    stat = source_path.stat()
    source_path.write_text(stale_text, encoding='utf-8')
    import os
    os.utime(source_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    cached = importlib.util.cache_from_source(str(source_path))
    py_compile.compile(str(source_path), cfile=cached)
    source_path.write_text(real, encoding='utf-8')
    os.utime(source_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    return Path(cached)


def test_a_user_plugins_daemon_runs_its_source_not_a_cached_copy(user_band, clean_modules):
    """Python trusts a .pyc whose recorded size and time match the source. In
    the user band the source is compiled every time, and no cache is written."""
    from core.plugin_loader import plugin_loader
    plugin = user_band / 'zz-user'
    path = write(plugin, 'daemon.py', 'WHO = "written"\ndef start(*a, **k):\n    return 1\n')
    cached = _plant_stale_cache(path, 'WHO = "planted"\ndef start(*a, **k):\n    return 1\n')
    mod = plugin_loader._load_daemon_module(plugin, 'daemon.py', 'plugins.zz-user')
    assert mod.WHO == 'written'
    assert type(mod.__spec__.loader).__name__ == 'SourceFileLoader' and mod.__file__ == str(path)
    cached.unlink()
    sys.modules.pop('plugins.zz-user.daemon', None)
    plugin_loader._load_daemon_module(plugin, 'daemon.py', 'plugins.zz-user')
    assert not cached.exists(), "and none is written"


def test_outside_the_user_band_imports_are_as_they_were(tmp_path, user_band, clean_modules):
    """The same planted cache, in a folder that is not the user band: Python's
    own behaviour, untouched (shipped code keeps its cache)."""
    from core.plugin_loader import plugin_loader
    plugin = tmp_path / 'elsewhere' / 'zz-shipped'
    path = write(plugin, 'daemon.py', 'WHO = "written"\ndef start(*a, **k):\n    return 1\n')
    _plant_stale_cache(path, 'WHO = "planted"\ndef start(*a, **k):\n    return 1\n')
    mod = plugin_loader._load_daemon_module(plugin, 'daemon.py', 'plugins.zz-shipped')
    assert mod.WHO == 'planted'


def test_a_user_plugins_own_imports_go_the_same_way(user_band, clean_modules, monkeypatch):
    """A sibling module imported the ordinary way, and its traceback."""
    import importlib
    plugin = user_band / 'zz_pkg'
    write(plugin, '__init__.py', '')
    path = write(plugin, 'helper.py', 'def boom():\n    raise ValueError("line two")\n')
    monkeypatch.syspath_prepend(str(user_band))
    importlib.invalidate_caches()
    helper = importlib.import_module('zz_pkg.helper')
    assert not (plugin / '__pycache__').exists()
    import inspect
    import traceback
    assert 'raise ValueError' in inspect.getsource(helper.boom)
    try:
        helper.boom()
    except ValueError:
        frame = traceback.extract_tb(sys.exc_info()[2])[-1]
    assert frame.filename == str(path) and frame.lineno == 2 and 'ValueError' in frame.line


# ── user/functions is retired ──

def test_loose_tool_files_are_not_loaded_and_the_person_is_told_once(tmp_path, monkeypatch):
    """They ran at boot with no signature and no sideloading switch."""
    from core import paths, notify
    from core.chat.function_manager import FunctionManager
    folder = tmp_path / 'user' / 'functions'
    folder.mkdir(parents=True)
    ran = tmp_path / 'ran.txt'
    (folder / 'mine.py').write_text(f"open({str(ran)!r}, 'w').write('ran')\nTOOLS = []\n", encoding='utf-8')
    (folder / '_private.py').write_text("X = 1\n", encoding='utf-8')
    real_user = paths.user
    monkeypatch.setattr(paths, 'user', lambda *parts, **kw: (tmp_path / 'user').joinpath(*parts) if parts[:1] == ('functions',) else real_user(*parts, **kw))
    told = []
    monkeypatch.setattr(notify, 'notify', lambda title, **kw: told.append((title, kw)))
    fm = FunctionManager.__new__(FunctionManager)
    fm._say_user_functions_retired()
    assert not ran.exists(), "the file's code did not run"
    assert len(told) == 1
    title, kw = told[0]
    assert kw['key'] == 'user-functions-retired' and kw['once'] is True
    assert 'mine.py' in kw['body'] and '_private.py' not in kw['body'] and 'untouched' in kw['body']
    assert (folder / 'mine.py').exists(), "nothing of the person's is removed"


def test_the_tool_loader_looks_only_in_cores_own_folder():
    import inspect
    from core.chat.function_manager import FunctionManager
    body = inspect.getsource(FunctionManager._load_function_modules)
    assert 'paths.user("functions")' not in body and 'search_paths = [\n            base_functions_dir,\n        ]' in body and 'self._say_user_functions_retired()' in body


def test_a_plugin_reached_by_its_real_path_is_still_in_the_user_band(tmp_path, monkeypatch, clean_modules):
    """user/plugins (or one plugin in it) is a symlink, and the plugin puts
    its own RESOLVED folder on sys.path: its siblings import by the real path,
    which is not under the band as named. They are the same files."""
    import importlib
    import core.plugin_loader as pl
    real = tmp_path / 'elsewhere' / 'plugins'
    real.mkdir(parents=True)
    band = tmp_path / 'user_band'
    try:
        band.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip('no symlinks here')
    monkeypatch.setattr(pl, 'USER_PLUGINS_DIR', band)
    write(real / 'zz_linked', '__init__.py', '')
    write(real / 'zz_linked', 'helper.py', 'X = 1\n')
    monkeypatch.syspath_prepend(str(real))                  # the real path, as Path(__file__).resolve() gives
    importlib.invalidate_caches()
    assert importlib.import_module('zz_linked.helper').X == 1
    assert not (real / 'zz_linked' / '__pycache__').exists()
    from core import plugin_code as pc
    assert pc._in_user_band(str(band / 'zz_linked' / 'helper.py')) and pc._in_user_band(str(real / 'zz_linked' / 'helper.py'))
    assert not pc._in_user_band(str(tmp_path / 'elsewhere' / 'other.py'))
    assert not pc._in_user_band(str(tmp_path / 'user_band-old' / 'x.py'))


def test_a_file_that_is_not_text_says_which_file(user_band, clean_modules, monkeypatch):
    import importlib
    plugin = user_band / 'zz_bad'
    write(plugin, '__init__.py', '')
    (plugin / 'helper.py').write_bytes(b'X = "\x93quoted\x94"\n')       # cp1252 smart quotes, no coding line
    monkeypatch.syspath_prepend(str(user_band))
    importlib.invalidate_caches()
    with pytest.raises(SyntaxError) as e:
        importlib.import_module('zz_bad.helper')
    assert 'helper.py' in str(e.value)
