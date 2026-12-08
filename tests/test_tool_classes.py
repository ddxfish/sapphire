"""Her tools carry a class, the vocabulary of core/token_perms.py (v3 rung 4T-3b).

A route a token can reach has a class, and a token is refused one its ticks do
not cover. Her TOOLS had none, so nothing could say what a key may do through
her. Each tool's entry now declares `"class"` beside `"function"`.

NOTHING ENFORCES IT YET (the cap on a key's turn and the MCP door's per-tool
check are the next steps). What is pinned here:
  - every tool that ships declares a class the vocabulary knows;
  - the tools that can hurt are not filed under what every talking key holds;
  - the function manager answers a loaded tool's class, and the defaults for a
    tool that declares none (a plugin that does not ship; an outside MCP
    server's tool);
  - an outside MCP server's tool keeps the privacy flag it declares.
"""
import ast
from pathlib import Path

import pytest

from core import token_perms
from test_function_manager import _bare

ROOT = Path(__file__).resolve().parent.parent
# Built at run time from what an outside MCP server offers: no class can be written down for them.
DYNAMIC = {'core/plugins/mcp_client/daemon.py'}


def _entries():
    """(file, line, name or None, declared class or None) of every tool entry
    written in a shipped file: a dict with "type": "function" and a
    "function" dict, wherever it stands (a TOOLS list, or a function that
    builds the list)."""
    lit = lambda n: n.value if isinstance(n, ast.Constant) else None
    out = []
    files = list((ROOT / 'functions').glob('*.py')) + [p for p in (ROOT / 'core' / 'plugins').rglob('*.py')
                                                         if 'tests' not in p.parts]
    for f in sorted(files):
        rel = f.relative_to(ROOT).as_posix()
        if rel in DYNAMIC:
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding='utf-8'))):
            if not isinstance(node, ast.Dict):
                continue
            d = {lit(k): v for k, v in zip(node.keys, node.values) if k is not None}
            if lit(d.get('type')) != 'function' or not isinstance(d.get('function'), ast.Dict):
                continue
            fd = {lit(k): v for k, v in zip(d['function'].keys, d['function'].values) if k is not None}
            out.append((rel, node.lineno, lit(fd.get('name')), lit(d.get('class')) if 'class' in d else None))
    return out


def test_every_tool_that_ships_declares_a_class_the_vocabulary_knows():
    entries = _entries()
    assert len(entries) >= 170, "the scan found far fewer tools than ship: it is the oracle here"
    bad = [f"{rel}:{line} {name}: {cls!r}" for rel, line, name, cls in entries if cls not in token_perms.CLASSES]
    assert not bad, ("a shipped tool with no class (add \"class\" beside \"function\" in its entry; the classes "
                     "are listed at the top of core/token_perms.py):\n  " + "\n  ".join(bad))


def test_no_two_shipped_tools_of_one_name_disagree():
    seen = {}
    for rel, line, name, cls in _entries():
        if name:
            seen.setdefault(name, set()).add(cls)
    assert not {n: c for n, c in seen.items() if len(c) > 1}


# A key that may only talk holds `read`, `chat` and `memory`. None of these may ever be filed there.
NEVER_FOR_A_TALKING_KEY = {
    'run_command', 'ssh_run_command', 'blender_code', 'tool_save', 'tool_load', 'store_install', 'activate_plugin',
    'agent_spawn', 'agent_action', 'write_file', 'edit_file', 'read_file', 'device_action', 'get_screenshot', 'capture_webcam',
    'prompt_edit', 'prompt_create', 'prompt_switch', 'prompt_pieces', 'switch_toolset', 'switch_model', 'set_voice',
    'schedule_task', 'set_alarm', 'elevate_toolset', 'reset_chat', 'slash_command',
    'send_email', 'forward_email', 'delete_emails', 'get_inbox', 'read_email', 'search_emails',
    'discord_send_message', 'telegram_send', 'social_post', 'social_delete', 'phone_call', 'bitcoin_send', 'send_bitcoin',
    'bitcoin_wallet', 'calendar_today', 'calendar_delete', 'wp_delete_blog', 'wp_delete_user', 'wp_settings',
    'github_file', 'github_repo', 'browser_act', 'browser_js', 'browser_open', 'remembrance_backup', 'import_v2',
    'comfy_generate', 'generate_image',
}


def test_the_tools_that_can_hurt_need_more_than_talking():
    declared = {name: cls for _, _, name, cls in _entries() if name}
    missing = NEVER_FOR_A_TALKING_KEY - set(declared)
    assert not missing, f"a tool on the list no longer ships under that name (update the list): {sorted(missing)}"
    talking = {'permissions': ['talk']}
    free = sorted(n for n in NEVER_FOR_A_TALKING_KEY if token_perms.lacks(talking, declared[n]) is None)
    assert not free, f"filed under what a talk-only key holds: {free}"


def test_what_a_talking_key_holds_is_reading_talking_and_remembering():
    """The other side: her memory, the web, a story move and a card stay with
    a key that may talk, or every key would need every tick to be of use."""
    declared = {name: cls for _, _, name, cls in _entries() if name}
    talking = {'permissions': ['talk']}
    for name in ('save_memory', 'search_memory', 'update_goal', 'web_search', 'get_website', 'ask_user', 'story_act',
                 'get_time', 'set_timer', 'notepad_append_lines', 'search_help_docs', 'list_tools', 'device_list'):
        assert token_perms.lacks(talking, declared[name]) is None, name
    reading = {'permissions': []}
    assert token_perms.lacks(reading, declared['search_memory']) is None
    assert token_perms.lacks(reading, declared['save_memory']) == ('talk', 'Talk to her')


# ── the function manager ──

def _tool(name, **extra):
    return {'type': 'function', 'function': {'name': name}, **extra}


def test_the_manager_answers_a_loaded_tools_class_and_the_defaults():
    mgr = _bare()
    mgr._record_tool_meta([_tool('classed', **{'class': 'outbound'}), _tool('unclassed'),
                           _tool('nonsense', **{'class': 'admin'}), _tool('not_text', **{'class': ['read']})],
                          'a_module', None, 'a_plugin')
    mgr.register_dynamic_tools('mcp:far', [_tool('far_tool'), _tool('far_classed', **{'class': 'read'})],
                               executor=lambda *a, **k: None, plugin_name='mcp_client')
    assert mgr.tool_class('classed') == 'outbound'
    assert mgr.tool_class('unclassed') == 'plugin', "a plugin's tool that declares none needs the machine tick"
    assert mgr.tool_class('nonsense') == 'plugin' and mgr.tool_class('not_text') == 'plugin'
    assert mgr.tool_class('far_tool') == 'outbound', "an outside MCP server's tool runs over there"
    assert mgr.tool_class('far_classed') == 'read', "what a tool declares is what it is"
    assert mgr.tool_class('no_such_tool') == '', "not a tool here: an unknown class, which no key holds"
    full = {'permissions': list(token_perms.TICK_IDS)}
    assert token_perms.lacks(full, mgr.tool_class('no_such_tool')) is not None
    assert token_perms.CLASS_TICK[mgr.tool_class('unclassed')] == 'machine'
    mgr.unregister_dynamic_tools('mcp:far')
    assert mgr.tool_class('far_tool') == ''


def test_the_class_never_goes_over_the_wire():
    """Only `type` and `function` reach a provider: a strict local server
    refuses a request with a field it does not know."""
    from core.chat.llm_providers.base import BaseProvider
    sent = BaseProvider.convert_tools_for_api(None, [_tool('t', **{'class': 'read', 'is_local': True})])
    assert sent == [{'type': 'function', 'function': {'name': 't'}}]


def test_an_outside_mcp_servers_tool_keeps_the_privacy_flag_it_declares(monkeypatch):
    """register_dynamic_tools never read `is_local`: a far server's tool
    (declared is_local False by the MCP client) came out unflagged, and ran in
    a private chat wherever unflagged tools are allowed."""
    import config
    from core.chat import function_manager as fm
    mgr = _bare()
    mgr.register_dynamic_tools('mcp:far', [_tool('far_tool', is_local=False), _tool('near_tool')],
                               executor=lambda *a, **k: None, plugin_name='mcp_client')
    monkeypatch.setattr(config, 'PRIVATE_ALLOW_UNFLAGGED_TOOLS', True, raising=False)
    tok = fm.scope_private.set(True)
    try:
        assert mgr._check_privacy_allowed('far_tool')[0] is False
        assert mgr._check_privacy_allowed('near_tool')[0] is True       # unflagged, and the person allows those
    finally:
        fm.scope_private.reset(tok)
    mgr.unregister_dynamic_tools('mcp:far')
    assert 'far_tool' not in mgr._is_local_map
