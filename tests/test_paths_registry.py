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


def test_the_base_cannot_move_once_the_app_is_imported(tmp_path):
    before = paths.data_base()
    with pytest.raises(RuntimeError) as e:
        paths.set_base(tmp_path)
    assert 'too late' in str(e.value)
    assert paths.data_base() == before and paths.USER_PLUGINS_DIR == before / 'user' / 'plugins'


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


def _hand_built(tree):
    """Lines that join the word `user` onto a root, or carry a `user/...`
    string outside a docstring. The lab's transform, used as a detector."""
    lines, counted, docs = [], set(), set()
    for node in ast.walk(tree):
        if (isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)):
            docs.add(id(node.body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and (_is_user(node.right) or _is_rel(node.right)):
            lines.append(node.lineno)
            counted.add(id(node.right))
        elif isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')
            if name in ('join', 'joinpath', 'Path', 'PurePath') and any(_is_user(a) for a in node.args):
                if name == 'join' and not (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Attribute)
                                           and f.value.attr == 'path'):
                    continue                         # str.join, not os.path.join
                lines.append(node.lineno)
            elif name in ('Path', 'open') and node.args and _is_rel(node.args[0]):
                lines.append(node.lineno)
                counted.add(id(node.args[0]))
    for node in ast.walk(tree):
        if _is_rel(node) and id(node) not in counted and id(node) not in docs:
            lines.append(node.lineno)
    return sorted(lines)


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
    'core/plugin_loader.py': 1,
    'core/plugins/avatar/build_avatar.py': 1,
    'core/plugins/avatar/build_avatar_sapphire.py': 1,
    'core/plugins/avatar/hooks/prompt_inject.py': 1,
    'core/plugins/avatar/routes/api.py': 1,
    'core/plugins/browser/engine.py': 1,
    'core/plugins/claude-code/agent_kind.py': 1,
    'core/plugins/claude-code/tools/claude_code_tools.py': 2,
    'core/plugins/coding-harness/tools/harness.py': 1,
    'core/plugins/comfyui/comfy.py': 2,
    'core/plugins/discord/accounts.py': 1,
    'core/plugins/game-room/gameroom_story/art.py': 1,
    'core/plugins/game-room/gameroom_story/rooms.py': 2,
    'core/plugins/github/tools/github.py': 2,
    'core/plugins/homeassistant/hooks/ready.py': 1,
    'core/plugins/mcp_client/mcp_bridge.py': 1,
    'core/plugins/mcp_client/routes/servers.py': 1,
    'core/plugins/memory/tools/goals_tools.py': 1,
    'core/plugins/memory/tools/knowledge_tools.py': 1,
    'core/plugins/memory/tools/memory_tools.py': 1,
    'core/plugins/midi/midi_songs.py': 1,
    'core/plugins/mindpalace/tools/geonames.py': 1,
    'core/plugins/mindpalace/tools/import_tools.py': 1,
    'core/plugins/mindpalace/tools/importance_report.py': 1,
    'core/plugins/mindpalace/tools/palace_tools.py': 1,
    'core/plugins/mindpalace/tools/templates.py': 1,
    'core/plugins/piper/provider.py': 1,
    'core/plugins/remembrance/ops.py': 1,
    'core/plugins/ssh/tools/ssh_tool.py': 1,
    'core/plugins/status/routes/status.py': 2,
    'core/plugins/toolmaker/tools/toolmaker.py': 2,
    'core/plugins/wakeword-maker/routes/api.py': 1,
    'core/plugins/wakeword-maker/wakeword_maker/cli.py': 2,
    'core/single_instance.py': 3,
    'tools/css_census.py': 2,
    'tools/tool_descriptions.py': 2,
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
