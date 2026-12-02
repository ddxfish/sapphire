"""The path registry (v3 rung 2, step A): core/paths.py is the one place that
knows where user/ is, and the one place that joins the word onto a root.
"""
import ast
import re
from pathlib import Path

import pytest

import core.paths as paths

ROOT = paths.PROJECT_ROOT


# ── the lookups ──

def test_the_data_folder_follows_the_base_and_nothing_else():
    assert paths.user() == paths.data_base() / 'user'
    assert paths.user('prompts', 'prompt_vault.enc') == paths.data_base() / 'user' / 'prompts' / 'prompt_vault.enc'
    assert paths.beside('user_backups') == paths.data_base() / 'user_backups'
    assert paths.USER_PLUGINS_DIR == paths.user('plugins')
    assert paths.PLUGIN_STATE_DIR == paths.user('plugin_state')


def test_the_suite_runs_on_a_temp_install_not_this_one():
    """The root conftest sets the base before the first core import."""
    assert paths.data_base() != ROOT
    assert ROOT not in paths.user().parents
    assert paths.SYSTEM_PLUGINS_DIR == ROOT / 'core' / 'plugins', "code stays where it is"


def test_another_tree_is_asked_for_by_its_own_base(tmp_path):
    assert paths.user('settings.json', base=tmp_path) == tmp_path / 'user' / 'settings.json'
    assert paths.beside('user.old', base=tmp_path) == tmp_path / 'user.old'


def test_only_the_known_folders_sit_beside_user():
    with pytest.raises(ValueError):
        paths.beside('somewhere_else')


def test_the_base_is_read_once_and_nothing_can_move_it(monkeypatch, tmp_path):
    """It comes from the environment at import (the test suite's only), so no
    call can leave half the app on one base and half on another."""
    import os
    before = paths.data_base()
    assert os.environ[paths.TEST_BASE_ENV] == str(before), "the suite's own temp install"
    monkeypatch.setenv(paths.TEST_BASE_ENV, str(tmp_path))
    assert paths.data_base() == before and paths.user().parent == before
    assert paths.USER_PLUGINS_DIR == before / 'user' / 'plugins'
    assert not hasattr(paths, 'set_base')


def test_a_child_process_lands_on_the_same_temp_install():
    """A child a test starts inherits the environment. When the base was set
    by a call in the parent only, the child saw the REAL data beside the temp
    config dir (bug hunt 2026-12-02)."""
    import subprocess, sys
    out = subprocess.run([sys.executable, '-c', 'from core import paths; print(paths.data_base())'],
                         cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == str(paths.data_base()), out.stderr


def test_without_the_variable_the_base_is_the_install(monkeypatch):
    """What every real run gets."""
    import subprocess, sys, os
    env = {k: v for k, v in os.environ.items() if k != paths.TEST_BASE_ENV}
    out = subprocess.run([sys.executable, '-c', 'from core import paths; print(paths.data_base() == paths.PROJECT_ROOT)'],
                         cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == 'True', out.stderr


# ── the table ──

@pytest.mark.parametrize('parts, home, moved', [
    (('history', 'sapphire_history.db'), 'person', ('p', 'history', 'sapphire_history.db')),
    (('memory', 'mind.db'), 'person', ('p', 'memory', 'mind.db')),
    (('knowledge.db',), 'person', ('p', 'knowledge.db')),
    (('prompts', 'prompt_vault.enc'), 'person', ('p', 'prompts', 'prompt_vault.enc')),
    (('avatar',), 'global', ('global', 'avatar')),
    (('plugin_state', 'devices.json'), 'system', ('system', 'plugin_state', 'devices.json')),
    (('logs', 'sapphire.log'), 'system', ('system', 'logs', 'sapphire.log')),
    # a longer row wins over the folder it sits in
    (('webui', 'plugins.json'), 'system', ('system', 'webui', 'plugins.json')),
    (('webui', 'dashboard.json'), 'person', ('p', 'webui', 'dashboard.json')),
    (('comfyui', 'workflows'), 'global', ('global', 'comfyui', 'workflows')),
    (('comfyui', 'outputs', 'a.png'), 'person', ('p', 'comfyui', 'outputs', 'a.png')),
    # pinned where a runner, an older version or the OS looks
    (('settings.json',), 'top', ('settings.json',)),
    (('pending_update.json',), 'top', ('pending_update.json',)),
    (('.config', 'sapphire', 'credentials.json'), 'top', ('.config', 'sapphire', 'credentials.json')),
    # retired, and anything nobody listed
    (('functions', 'old.py'), 'legacy', ('system', 'legacy', 'functions', 'old.py')),
    (('my-notes', 'a.txt'), 'legacy', ('system', 'legacy', 'my-notes', 'a.txt')),
])
def test_where_each_entry_goes_in_the_new_layout(parts, home, moved):
    assert paths.home(*parts) == home
    assert paths.moved(*parts, person='p') == moved


def test_a_path_given_in_one_piece_reads_the_same():
    assert paths.moved('comfyui/outputs/a.png', person='p') == ('p', 'comfyui', 'outputs', 'a.png')
    assert paths.moved(person='p') == ()


def test_no_row_is_named_like_a_home():
    """A person's folder, `global` and `system` sit at the top of the new
    layout: an old entry of the same name could not be told from one."""
    assert not {'system', 'global', 'legacy'} & {row.split('/')[0] for row in paths.HOMES}


# ── the tree-wide rule ──

_REL = re.compile(r"user/[\w.\-]")


def _is_user(n):
    return isinstance(n, ast.Constant) and n.value == 'user'


def _is_rel(n):
    return isinstance(n, ast.Constant) and isinstance(n.value, str) and bool(_REL.match(n.value))


_PATH_MAKERS = ('joinpath', 'Path', 'PurePath', 'PurePosixPath', 'PureWindowsPath', 'PosixPath', 'WindowsPath')


def _pieces(args):
    """Call arguments with one level of *[...] and [...] opened up."""
    for a in args:
        inner = a.value if isinstance(a, ast.Starred) else a
        if isinstance(inner, (ast.List, ast.Tuple)):
            yield from inner.elts
        else:
            yield a


def _hand_built(tree):
    """Lines that join the word `user` onto a root, or carry a `user/...`
    string outside a docstring. The lab's transform, used as a detector.

    What it cannot see, and no test can: the word held in a variable or a
    tuple and joined later (`rel = ('user', 'logs'); join(root, *rel)`: a
    tuple that starts with 'user' is as often a list of roles), and files that
    are not Python (shell, JS, JSON)."""
    lines, counted, docs = [], set(), set()
    for node in ast.walk(tree):
        if (isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)):
            docs.add(id(node.body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and (_is_user(node.right) or _is_rel(node.right)):
            lines.append(node.lineno)
            counted.add(id(node.right))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.JoinedStr) \
                and [getattr(v, 'value', None) for v in node.right.values] == ['user']:
            lines.append(node.lineno)                # root / f"user"
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and isinstance(node.right, ast.Constant) \
                and isinstance(node.right.value, str) and (
                    re.match(r"[\\/]user(?:[\\/]|$)", node.right.value)                       # root + '/user/x'
                    or (node.right.value == 'user' and 'sep' in ast.unparse(node.left))):     # root + os.sep + 'user'
            lines.append(node.lineno)
        elif isinstance(node, ast.JoinedStr):
            # f"user/{name}.json" and f"{root}/user/settings.json"
            parts = node.values
            for i, v in enumerate(parts):
                text = v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else None
                if text is None:
                    continue
                if (i == 0 and re.match(r"user[\\/]", text)) or (i > 0 and re.match(r"[\\/]user(?:[\\/]|$)", text)):
                    lines.append(node.lineno)
                    break
        elif isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')
            args = list(_pieces(node.args))
            if name == 'join':
                # os.path.join (under any name) takes the pieces one by one;
                # str.join takes ONE iterable, and is a path only on a separator
                by_piece = len(node.args) >= 2
                on_sep = isinstance(f, ast.Attribute) and ast.unparse(f.value).endswith('sep')
                if (by_piece or on_sep) and any(_is_user(a) for a in args):
                    lines.append(node.lineno)
            elif name in _PATH_MAKERS and any(_is_user(a) for a in args):
                lines.append(node.lineno)
            elif name in _PATH_MAKERS + ('open',) and node.args and _is_rel(node.args[0]):
                lines.append(node.lineno)
                counted.add(id(node.args[0]))
    for node in ast.walk(tree):
        if _is_rel(node) and id(node) not in counted and id(node) not in docs:
            lines.append(node.lineno)
    return sorted(set(lines))


@pytest.mark.parametrize('code', [
    "p = root / 'user' / 'x'",
    "p = root / 'user/x.json'",
    "p = root / f'user'",
    "p = os.path.join(root, 'user', 'x')",
    "from os.path import join\np = join(root, 'user')",
    "p = posixpath.join(root, 'user')",
    "p = os.sep.join([root, 'user'])",
    "p = Path(root, 'user')",
    "p = PurePosixPath(root, 'user')",
    "p = Path(*[root, 'user'])",
    "p = str(root) + '/user/x'",
    "p = root + os.sep + 'user'",
    "p = f'user/{name}.json'",
    "p = f'{root}/user/settings.json'",
    "p = open('user/x.json')",
])
def test_the_rule_sees_a_hand_built_path_however_it_is_spelled(code):
    assert len(_hand_built(ast.parse(code))) == 1, code


@pytest.mark.parametrize('code', [
    "if role in ('user', 'assistant'): pass",
    "m = {'role': 'user', 'content': x}",
    "s = ', '.join(['user', 'assistant'])",
    "p = paths.user('logs')",
    "log(f'the user/assistant pair {x}')",
    "u = f'{base}/users/{name}'",
    "def f():\n    'user/settings.json is the file'",
])
def test_the_rule_leaves_roles_and_prose_alone(code):
    assert _hand_built(ast.parse(code)) == [], code


def _sources():
    files = [ROOT / n for n in ('sapphire.py', 'main.py', 'plugins.py', 'config.py')]
    for top in ('core', 'tools', 'interfaces', 'functions'):
        files += (ROOT / top).rglob('*.py')
    for py in sorted(files):
        rel = py.relative_to(ROOT).as_posix()
        if '/tests/' in rel or '/__pycache__/' in rel or rel == 'core/paths.py' or not py.is_file():
            continue
        yield rel, py


# The shrinking list: file -> how many hand-built `user` paths it still has.
# A file leaves the list when its count reaches 0, and the count only goes
# down. Shipped plugins (core/plugins/) convert in step B.
STILL_HAND_BUILT = {
    'core/backup.py': 1,                # not a path on disk: the name a file gets INSIDE a backup archive
    'core/plugin_loader.py': 1,
    'core/plugins/coding-harness/tools/harness.py': 1,
    'core/single_instance.py': 3,
    'tools/css_census.py': 1,
    'tools/tool_descriptions.py': 1,
}


def test_no_hand_built_user_path_outside_the_registry():
    found = {}
    for rel, py in _sources():
        try:
            n = len(_hand_built(ast.parse(py.read_text(encoding='utf-8'))))
        except SyntaxError:
            continue
        if n:
            found[rel] = n
    new = {f: n for f, n in found.items() if n > STILL_HAND_BUILT.get(f, 0)}
    assert not new, (f"hand-built `user` paths (ask core.paths.user(...) instead): {new}")
    stale = {f: (n, found.get(f, 0)) for f, n in STILL_HAND_BUILT.items() if found.get(f, 0) < n}
    assert not stale, f"the list is out of date, lower or remove (listed, now): {stale}"


def test_every_path_core_asks_for_is_a_row_of_the_table():
    """A literal first piece that the table does not know would go to the
    legacy area on the day of the move."""
    unknown = []
    for rel, py in _sources():
        if rel.startswith('core/plugins/'):
            continue
        try:
            tree = ast.parse(py.read_text(encoding='utf-8'))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if (f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')) != 'user':
                continue
            if isinstance(f, ast.Attribute) and not (isinstance(f.value, ast.Name) and f.value.id in ('paths', '_paths')):
                continue
            lit = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if node.args and isinstance(node.args[0], ast.Constant) and paths.home(*lit) == paths.LEGACY \
                    and lit[0] not in ('functions', '.socks_config', 'user'):   # 'user': the loader's check for a stray user/user
                unknown.append(f"{rel}:{node.lineno} {lit}")
    assert not unknown, unknown
