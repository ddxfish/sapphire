"""A whole plugin through the REAL PluginLoader and FunctionManager, nothing
on the load path faked:

  1. PluginLoader.scan() discovers it and reads its manifest
  2. its scopes are registered (four of them)
  3. its tool files (three of them) are run
  4. the tools are in FunctionManager.execution_map and can be called
  5. the modules are in sys.modules under their canonical names
     (plugins.<name>.tools.<file>): without that, a plain
     `from plugins.<name>.tools import <file>` elsewhere makes a SECOND module
     with its own locks and its own "already opened" flags
  6. reload_plugin() runs the chain again and loses no tool
  7. unload_plugin() takes the tools and the scopes away

The plugin is made here, in a temp folder: three tool files, four scopes, a
state kept in a module global. It has the shape of the classic memory plugin,
which this test loaded until that plugin left core (v3 rung 3I).
"""
import json
import sys

import pytest

NAME = 'ledgerbook'
FILES = {'notes': ('note_save', 'note_find'), 'facts': ('fact_save',), 'plans': ('plan_make',)}
SCOPES = ('lb_note', 'lb_fact', 'lb_plan', 'lb_folk')
TOOLS = [t for names in FILES.values() for t in names]
MODULES = [f'plugins.{NAME}.tools.{f}_tools' for f in FILES]

TOOL_FILE = '''
ENABLED = True
TOOL_CATEGORY = 'memory'
CALLS = []          # this module's own state: one copy of it per process, or the plugin is split in two

TOOLS = [{{"type": "function", "is_local": True,
           "function": {{"name": n, "description": n, "parameters": {{"type": "object", "properties": {{}}}}}}}}
         for n in {names!r}]
AVAILABLE_FUNCTIONS = list({names!r})


def execute(function_name, arguments, config):
    CALLS.append(function_name)
    return f"{{function_name}} ran ({{len(CALLS)}})", True
'''


@pytest.fixture
def chain(tmp_path, monkeypatch):
    """(loader, function manager) that see ONLY the plugin made here."""
    import config
    import core.plugin_loader as pl
    from core.chat.function_manager import FunctionManager, SCOPE_REGISTRY

    system, user = tmp_path / 'system_plugins', tmp_path / 'user_plugins'
    (system / NAME / 'tools').mkdir(parents=True)
    user.mkdir()
    (system / NAME / 'plugin.json').write_text(json.dumps({
        'name': NAME, 'version': '1.0.0', 'description': 'three tool files and four scopes',
        'default_enabled': False,
        'capabilities': {'tools': [f'tools/{f}_tools.py' for f in FILES],
                         'scopes': [{'key': k, 'label': k} for k in SCOPES]},
    }), encoding='utf-8')
    for f, names in FILES.items():
        (system / NAME / 'tools' / f'{f}_tools.py').write_text(TOOL_FILE.format(names=names), encoding='utf-8')
    state = tmp_path / 'plugins.json'
    state.write_text(json.dumps({'enabled': [NAME], 'disabled': []}), encoding='utf-8')
    monkeypatch.setattr(pl, 'SYSTEM_PLUGINS_DIR', system)
    monkeypatch.setattr(pl, 'USER_PLUGINS_DIR', user)
    monkeypatch.setattr(pl, 'USER_PLUGINS_JSON', state)
    monkeypatch.setattr(config, 'ALLOW_UNSIGNED_PLUGINS', True, raising=False)      # the load chain, not the signature gate
    before = dict(SCOPE_REGISTRY)

    yield pl.PluginLoader(), FunctionManager()

    for key in [k for k in sys.modules if k == f'plugins.{NAME}' or k.startswith(f'plugins.{NAME}.')]:
        sys.modules.pop(key, None)
    # Every key back as it was: a reload registers a NEW ContextVar under the
    # same key, and a test that imported the old one at module level would read
    # one variable while the registry sets another.
    for key in [k for k in SCOPE_REGISTRY if k not in before]:
        SCOPE_REGISTRY.pop(key, None)
    SCOPE_REGISTRY.update(before)


def test_scan_finds_it_and_loads_it(chain):
    loader, fm = chain
    loader.scan(function_manager=fm)
    info = loader._plugins.get(NAME)
    assert info, f"not discovered: {sorted(loader._plugins)}"
    assert info['loaded'] and info['enabled'], info.get('verify_msg')


def test_its_scopes_are_registered_for_it(chain):
    from core.chat.function_manager import SCOPE_REGISTRY
    loader, fm = chain
    assert not any(k in SCOPE_REGISTRY for k in SCOPES)
    loader.scan(function_manager=fm)
    for key in SCOPES:
        assert SCOPE_REGISTRY[key]['plugin'] == NAME and SCOPE_REGISTRY[key]['setting'] == f'{key}_scope'


def test_every_tool_of_every_file_is_registered_and_runs(chain):
    loader, fm = chain
    loader.scan(function_manager=fm)
    for tool in TOOLS:
        run = fm.execution_map.get(tool)
        assert callable(run), f"execution_map[{tool!r}] is {run!r}; have {sorted(fm.execution_map)[:20]}"
    out = fm.execution_map['fact_save']('fact_save', {}, None)
    assert out == ('fact_save ran (1)', True)


def test_the_modules_are_in_sys_modules_under_their_canonical_names(chain):
    """...and a plain import elsewhere gets that SAME module, state and all."""
    import importlib
    loader, fm = chain
    loader.scan(function_manager=fm)
    for name in MODULES:
        assert name in sys.modules, f"{name} is not in sys.modules: a second import would be a second copy"
    fm.execution_map['note_save']('note_save', {}, None)
    notes = importlib.import_module(f'plugins.{NAME}.tools.notes_tools')
    assert notes is sys.modules[f'plugins.{NAME}.tools.notes_tools'] and notes.CALLS == ['note_save']


def test_a_reload_keeps_every_tool_and_every_module(chain):
    loader, fm = chain
    loader.scan(function_manager=fm)
    assert set(TOOLS) <= set(fm.execution_map)
    loader.reload_plugin(NAME)
    assert set(TOOLS) <= set(fm.execution_map), f"lost in the reload: {set(TOOLS) - set(fm.execution_map)}"
    for name in MODULES:
        assert name in sys.modules, f"after the reload {name} is missing from sys.modules"
    assert fm.execution_map['plan_make']('plan_make', {}, None)[1] is True


def test_an_unload_takes_the_tools_and_the_scopes_away(chain):
    from core.chat.function_manager import SCOPE_REGISTRY
    loader, fm = chain
    loader.scan(function_manager=fm)
    assert 'note_save' in fm.execution_map
    loader.unload_plugin(NAME)
    assert not set(TOOLS) & set(fm.execution_map), f"still registered: {set(TOOLS) & set(fm.execution_map)}"
    assert not any(k in SCOPE_REGISTRY for k in SCOPES)
