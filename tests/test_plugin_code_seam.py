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
