"""The legacy-path rewrite (core/legacy_paths.py): on today's layout it must
change NOTHING. Same value, same type, same error, same order, same lines.
v3 part 2, step T1: built, not wired in."""
import ast
import importlib.util
import os
import posixpath
import traceback
from pathlib import Path, PurePosixPath

import pytest

from core import legacy_paths as lp

ROOT = Path(__file__).resolve().parent.parent


def _run(src, env, rewritten):
    g = dict(env)
    if rewritten:
        code, hits = lp.code(src, '/plugins/x/tool.py')
        assert hits, f"expected a rewrite: {src!r}"
    else:
        code = compile(src, '/plugins/x/tool.py', 'exec', dont_inherit=True)
    exec(code, g)
    return g.get('out')


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / 'user').mkdir()
    (tmp_path / 'user' / 'x.json').write_text('{"here": 1}', encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    return {'root': tmp_path, 'sroot': str(tmp_path), 'name': 'x', 'os': os, 'posixpath': posixpath,
            'Path': Path, 'PurePosixPath': PurePosixPath}


SITES = [
    "out = root / 'user' / 'x'",
    "out = root / 'user/x.json'",
    "out = root / f'user'",
    "out = os.path.join(sroot, 'user', 'x')",
    "from os.path import join\nout = join(sroot, 'user')",
    "out = posixpath.join(sroot, 'user')",
    "out = os.sep.join([sroot, 'user'])",
    "out = Path(sroot, 'user')",
    "out = PurePosixPath(sroot, 'user')",
    "out = Path(*[sroot, 'user'])",
    "out = sroot + '/user/x'",
    "out = sroot + os.sep + 'user'",
    "out = f'user/{name}.json'",
    "out = f'{sroot}/user/settings.json'",
    "out = Path('user/x.json')",
    "out = open('user/x.json', encoding='utf-8').read()",
    "out = root.joinpath('user', 'plugin_state')",
    "out = Path(sroot).joinpath('user')",
    "out = os.path.join(sroot, 'user', *['a', 'b'])",
    "out = [root / 'user' / n for n in ('a', 'b')]",
    "out = (lambda r: r / 'user')(root)",
    "class K:\n    P = root / 'user'\nout = K.P",
    "def f(r=root / 'user'):\n    return r\nout = f()",
    "out = f'{root / \"user\"!s:>80}'",
    "out = {'p': root / 'user' / 'plugin_state' / 'x.json'}",
    "USER = root / 'user'\nout = (USER / 'models', USER.parent / 'user_backups')",
    "out = Path('user/x.json').read_text(encoding='utf-8')",
]


@pytest.mark.parametrize('src', SITES)
def test_a_rewritten_site_gives_the_same_value_of_the_same_type(src, env):
    plain, new = _run(src, env, False), _run(src, env, True)
    assert type(new) is type(plain) and new == plain, src
    for a, b in zip(new, plain) if isinstance(plain, (list, tuple)) else ():
        assert type(a) is type(b)


@pytest.mark.parametrize('src', [
    "if role in ('user', 'assistant'): pass",
    "m = {'role': 'user', 'content': x}",
    "s = ', '.join(['user', 'assistant'])",
    "p = paths.user('logs')",
    "log(f'the user/assistant pair {x}')",
    "u = f'{base}/users/{name}'",
    "def f():\n    'user/settings.json is the file'",
    "x = 'user/settings.json'",                 # a bare string: as often a URL or prose (stated limit)
    "url = api + '/users'",
    "a = b / 'users'",
    "w = {'user': 1}['user']",
    "p /= 'user'",                              # stated limit
    "nothing here at all",
])
def test_everything_else_is_left_alone_and_not_even_parsed_twice(src):
    try:
        ast.parse(src)
    except SyntaxError:
        assert lp.transform("x = 1  # no such word") == (None, [])
        return
    assert lp.transform(src) == (None, [])


def test_the_same_error_comes_from_the_same_line(env):
    src = "\n\ndef build(thing):\n    # a comment\n    return thing / 'user' / 'x'\n\nout = build(None)\n"
    seen = []
    for rewritten in (False, True):
        with pytest.raises(TypeError) as e:
            _run(src, env, rewritten)
        frames = [f for f in traceback.extract_tb(e.value.__traceback__) if f.filename == '/plugins/x/tool.py']
        seen.append((str(e.value), [(f.lineno, f.name) for f in frames]))
    assert seen[0] == seen[1] and seen[0][1][-1] == (5, 'build')


def test_each_piece_is_evaluated_once_and_in_the_plugin_s_own_order(env):
    src = ("log = []\n"
           "def r():\n    log.append('root'); return sroot\n"
           "def n():\n    log.append('name'); return 'x'\n"
           "def j():\n    log.append('join'); return os.path.join\n"
           "a = j()(r(), 'user', n())\n"
           "b = Path(r()) / 'user' / n()\n"
           "out = log\n")
    assert _run(src, env, True) == _run(src, env, False) == ['join', 'root', 'name', 'root', 'name']


def test_keywords_and_a_function_of_the_plugin_s_own_pass_through(env):
    src = ("def join(*pieces, sep='|'):\n    return sep.join(pieces)\n"         # the plugin's own join, not os.path's
           "out = join(sroot, 'user', sep='::')\n")
    assert _run(src, env, True) == _run(src, env, False) == f"{env['sroot']}::user"


def test_a_plugin_s_own_names_cannot_get_in_the_way(env):
    src = "core = 5\ndiv = call = text = None\nout = (root / 'user', core)\n"
    assert _run(src, env, True) == (env['root'] / 'user', 5)


def test_a_future_import_in_the_plugin_still_counts(env):
    src = "from __future__ import annotations\ndef f(a: NotDefinedAnywhere) -> AlsoNot:\n    return root / 'user'\nout = f(1)\n"
    assert _run(src, env, True) == env['root'] / 'user'


def test_the_report_names_each_line_and_kind():
    tree, hits = lp.transform("a = r / 'user'\n\nb = os.path.join(r, 'user')\nc = f'{r}/user/x'\nd = open('user/x')\n")
    assert hits == [(1, 'div'), (3, 'join'), (4, 'text'), (5, 'open')] and isinstance(tree, ast.Module)


def test_a_rewrite_that_fails_falls_back_to_the_plain_compile(monkeypatch, env):
    def too_deep(source, path='<plugin>'):
        raise RecursionError("maximum recursion depth exceeded")
    monkeypatch.setattr(lp, 'transform', too_deep)
    code, hits = lp.code("out = root / 'user'", '/plugins/x/tool.py')
    g = dict(env)
    exec(code, g)
    assert hits == [] and g['out'] == env['root'] / 'user'


def test_a_mistake_in_the_plugin_is_still_the_plugin_s(env):
    with pytest.raises(SyntaxError) as e:
        lp.code("x = root / 'user'\ndef broken(:\n", '/plugins/x/tool.py')
    assert e.value.filename == '/plugins/x/tool.py' and e.value.lineno == 2


def test_the_code_object_keeps_the_plugin_s_file_name_and_first_lines(env):
    code, _ = lp.code("def f():\n    return root / 'user'\n", '/plugins/x/tool.py')
    assert code.co_filename == '/plugins/x/tool.py'
    f = next(c for c in code.co_consts if hasattr(c, 'co_name') and c.co_name == 'f')
    assert f.co_firstlineno == 1 and f.co_filename == '/plugins/x/tool.py'


# ── our own code is the free identity check: step B converted it, so the
# rewrite must find nothing to do in what ships ──

def _shipped():
    """What the app loads. A plugin's own tests are left out: three of them
    build a stand-in `tmp / 'user'` tree on purpose, and nothing loads them."""
    for top in ('core/plugins', 'functions'):
        yield from sorted(p for p in (ROOT / top).rglob('*.py') if 'tests' not in p.relative_to(ROOT).parts)


def test_nothing_that_ships_is_rewritten():
    touched = {}
    for py in _shipped():
        try:
            _tree, hits = lp.transform(py.read_text(encoding='utf-8-sig'), str(py))
        except SyntaxError:
            continue
        if hits:
            touched[str(py.relative_to(ROOT))] = hits
    assert touched == {}, touched


def test_the_rewrite_sees_no_line_the_tree_wide_rule_does_not():
    """tests/test_paths_registry.py has the detector every hand-built path in
    core is held to. The rewrite is the same eye: a line it would change that
    the rule cannot see would be a path nobody was ever asked to convert."""
    spec = importlib.util.spec_from_file_location('_registry_rule', ROOT / 'tests' / 'test_paths_registry.py')
    rule = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rule)
    for src in SITES:
        tree = ast.parse(src)
        assert {line for line, _k in lp.transform(src)[1]} <= set(rule._hand_built(tree)), src
    extra = {}
    for rel, py in rule._sources():
        try:
            text = py.read_text(encoding='utf-8-sig')
            hits = lp.transform(text, str(py))[1]
            if hits:
                more = {line for line, _k in hits} - set(rule._hand_built(ast.parse(text)))
                if more:
                    extra[rel] = sorted(more)
        except SyntaxError:
            continue
    assert extra == {}, extra


# ── wired into the compile seam (step T3): the user band only, and only where
# the switch is on. The suite runs with it on. ──

PLUGIN = '''\
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
STATE = ROOT / 'user' / 'plugin_state' / 'zz.json'
WEBUI = os.path.join(str(ROOT), 'user', 'webui', 'plugins')


def where(name):
    return ROOT / 'user' / 'models' / name


def broken():
    return None / 'user'
'''


@pytest.fixture
def band(tmp_path, monkeypatch):
    import core.plugin_loader as pl
    from core import plugin_code as pc
    folder = tmp_path / 'user_band'
    folder.mkdir()
    monkeypatch.setattr(pl, 'USER_PLUGINS_DIR', folder)
    monkeypatch.setattr(pc, 'rewritten', {})
    return folder


def _module(code, path):
    g = {'__file__': str(path), '__name__': 'zz_legacy'}
    exec(code, g)
    return g


def test_a_user_plugin_with_hand_built_paths_means_what_it_meant(band, monkeypatch):
    from core import plugin_code as pc
    path = band / 'zz-old' / 'tools' / 't.py'
    path.parent.mkdir(parents=True)
    path.write_text(PLUGIN, encoding='utf-8')
    on = _module(pc.plugin_code(path), path)
    assert pc.rewritten[str(path)] == [(5, 'div'), (6, 'join'), (10, 'div'), (14, 'div')]
    monkeypatch.setattr(pc, '_REWRITE', False)
    monkeypatch.setattr(pc, 'rewritten', {})
    off = _module(pc.plugin_code(path), path)
    assert pc.rewritten == {}
    for name in ('ROOT', 'STATE', 'WEBUI'):
        assert type(on[name]) is type(off[name]) and on[name] == off[name]
    assert on['where']('m') == off['where']('m') == on['ROOT'] / 'user' / 'models' / 'm'
    lines = []
    for g in (on, off):
        with pytest.raises(TypeError) as e:
            g['broken']()
        lines.append([f.lineno for f in traceback.extract_tb(e.value.__traceback__) if f.filename == str(path)])
    assert lines[0] == lines[1] == [14]


def test_with_the_switch_off_the_rewrite_is_never_asked(band, monkeypatch):
    from core import plugin_code as pc
    path = band / 'zz-old' / 't.py'
    path.parent.mkdir(parents=True)
    path.write_text(PLUGIN, encoding='utf-8')
    monkeypatch.setattr(pc, '_REWRITE', False)
    monkeypatch.setattr(lp, 'code', lambda *a: pytest.fail("the rewrite ran with the switch off"))
    pc.plugin_code(path)


def test_code_outside_the_user_band_is_never_rewritten(band, tmp_path, monkeypatch):
    from core import plugin_code as pc
    path = tmp_path / 'shipped' / 'zz' / 't.py'
    path.parent.mkdir(parents=True)
    path.write_text(PLUGIN, encoding='utf-8')
    monkeypatch.setattr(lp, 'code', lambda *a: pytest.fail("a file outside the user band was rewritten"))
    pc.plugin_code(path)
    assert pc.rewritten == {}


def test_an_ordinary_import_in_the_user_band_goes_through_it_too(band, monkeypatch):
    import importlib
    import inspect
    import sys
    from core import plugin_code as pc
    pkg = band / 'zz_legacy_pkg'
    pkg.mkdir()
    (pkg / '__init__.py').write_text('', encoding='utf-8')
    path = pkg / 'helper.py'
    path.write_text(PLUGIN, encoding='utf-8')
    monkeypatch.syspath_prepend(str(band))
    importlib.invalidate_caches()
    try:
        helper = importlib.import_module('zz_legacy_pkg.helper')
        assert [k for _n, k in pc.rewritten[str(path)]] == ['div', 'join', 'div', 'div']
        assert helper.STATE == helper.ROOT / 'user' / 'plugin_state' / 'zz.json'
        assert helper.__file__ == str(path) and not (pkg / '__pycache__').exists()
        assert "return ROOT / 'user' / 'models' / name" in inspect.getsource(helper.where)     # her own line, not ours
    finally:
        for name in [n for n in sys.modules if n.startswith('zz_legacy_pkg')]:
            sys.modules.pop(name, None)


def test_the_log_says_it_once_per_file(band, caplog):
    import logging
    from core import plugin_code as pc
    path = band / 'zz-old' / 't.py'
    path.parent.mkdir(parents=True)
    path.write_text(PLUGIN, encoding='utf-8')
    with caplog.at_level(logging.INFO, logger='core.plugin_code'):
        pc.plugin_code(path)
        pc.plugin_code(path)
    said = [r for r in caplog.records if 'by hand' in r.getMessage()]
    assert len(said) == 1 and '5, 6, 10, 14' in said[0].getMessage()


def test_the_switch_is_its_own_and_the_dev_switch_does_not_set_it():
    src = (ROOT / 'core' / 'plugin_code.py').read_text(encoding='utf-8')
    assert "os.environ.get('SAPPHIRE_LEGACY_PATHS')" in src
    assert "environ.get('SAPPHIRE_DEV')" not in src


# ── what the rung-3 hunt found (2026-12-04)

@pytest.mark.parametrize('src', [
    "import os\nROOT = '/r'\nSTATE = os.path.join(ROOT,\n                     'user',\n                     None)\n",
    "from pathlib import Path\nP = (None\n     / 'user')\n",
    "from pathlib import Path\nP = Path('/r',\n         'user',\n         None,\n         'x')\n",
    "f = open('user/nope-%s.json' % 1) if False else open(\n    'user/no-such-file.json',\n    'r',\n    -7)\n",
])
def test_an_error_in_a_path_written_over_several_lines_names_the_same_line(env, src):
    """The call to the helper was reported on the LAST line of the place it
    stands in for (Python puts a call through an attribute where the
    attribute ends, and the helper had been given the whole span)."""
    seen = []
    for rewritten in (False, True):
        with pytest.raises(Exception) as e:
            _run(src, env, rewritten)
        frames = [f.lineno for f in traceback.extract_tb(e.value.__traceback__) if f.filename == '/plugins/x/tool.py']
        seen.append((type(e.value), frames))
    assert seen[0] == seen[1], seen
    assert lp.transform(src)[1], "nothing was rewritten: this proves nothing"


def test_a_rewrite_that_gives_up_says_so_and_names_no_home_folder(monkeypatch, caplog):
    def boom(source, path='<plugin>'):
        raise RecursionError("too deep")
    monkeypatch.setattr(lp, 'transform', boom)
    with caplog.at_level('WARNING'):
        code, hits = lp.code("x = ROOT / 'user' / 'a'\n", '/home/someone/sapphire/user/plugins/thing/tool.py')
    assert hits == [] and code.co_filename.endswith('tool.py')
    said = [r.getMessage() for r in caplog.records if 'could not be rewritten' in r.getMessage()]
    assert len(said) == 1 and 'thing/tool.py' in said[0] and 'someone' not in said[0]
    caplog.clear()
    monkeypatch.undo()
    with caplog.at_level('WARNING'):
        lp.code("def broken(:\n    'user'\n", '/p/thing/tool.py') if False else None
        with pytest.raises(SyntaxError):
            lp.code("x = ('/user/'\n", '/p/thing/tool.py')
    assert not [r for r in caplog.records if 'could not be rewritten' in r.getMessage()], "the plugin's own error is not ours"
