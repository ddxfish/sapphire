"""
Phase 1: Function Manager Tests

Tests tool loading, ability resolution, execution dispatch, and mode filtering.
Focus on catching refactor breakages, not exhaustive edge cases.

Run with: pytest tests/test_function_manager.py -v
"""
import pytest
import sys
import threading
from pathlib import Path
from unittest.mock import patch, MagicMock

# Add project root before any imports
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Import the module we're testing - this triggers all dependencies
from core.chat.function_manager import FunctionManager


# =============================================================================
# Ability Resolution Tests
# =============================================================================

def _bare(tools=(), modules=None):
    """A manager that is only its registry: no __init__, no plugins."""
    with patch.object(FunctionManager, '__init__', lambda self: None):
        mgr = FunctionManager()
    mgr._tools_lock = threading.Lock()
    mgr.function_modules = dict(modules or {})
    mgr.all_possible_tools = [{'function': {'name': n}} for n in tools]
    mgr._mode_filters = {}
    mgr._settings_gates = {}
    mgr._hidden_tools = set()
    mgr._network_functions = set()
    mgr._is_local_map = {}
    mgr._function_module_map = {}
    mgr._loop_warn_map = {}
    mgr.execution_map = {}
    return mgr


def _resolved(mgr, toolset, extras=None, **kw):
    return [t['function']['name'] for t in (mgr.resolve_tools(toolset, extras, **kw) or [])]


class TestAbilityResolution:
    """A toolset name to its tools. The manager keeps no "enabled" list (v3
    rung 4-6d): a name is RESOLVED each time it is asked (resolve_tools,
    resolve_tool_names), for whichever chat or task asks."""

    def test_ability_all_enables_everything(self):
        mgr = _bare(['func1', 'func2', 'func3'])
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            assert mgr.resolve_tool_names(['all'])[1:] == ('all', None)
            assert _resolved(mgr, 'all') == ['func1', 'func2', 'func3']

    def test_ability_none_disables_everything(self):
        mgr = _bare(['func1'])
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            assert mgr.resolve_tool_names(['none']) == ([], 'none', None)
            assert mgr.resolve_tools('none') is None

    def test_ability_module_name_loads_module_functions(self):
        mgr = _bare(['search', 'fetch', 'view_prompt', 'reset_chat'],
                    {'web': {'available_functions': ['search', 'fetch']},
                     'meta': {'available_functions': ['view_prompt', 'reset_chat']}})
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            assert mgr.resolve_tool_names(['web'])[1] == 'web'
            assert _resolved(mgr, 'web') == ['search', 'fetch']

    def test_ability_toolset_name_loads_toolset_functions(self):
        mgr = _bare(['test_func', 'network_func', 'other_func'])
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = True
            mock_ts.get_toolset_functions.return_value = ['test_func']
            assert mgr.resolve_tool_names(['basic'])[1] == 'basic'
            assert _resolved(mgr, 'basic') == ['test_func']

    def test_a_name_that_is_nothing_resolves_to_none_and_is_named(self):
        """A deleted toolset, a plugin that is gone: no tools, and the name
        comes back so the turn can say so (core/brain.py Brain.dangling)."""
        mgr = _bare(['func_a'])
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            assert mgr.resolve_tool_names(['gone']) == ([], 'none', 'gone')
            assert mgr.resolve_tools('gone', warn=False) is None

    def test_extras_are_laid_over_the_toolset_in_the_one_order(self):
        mgr = _bare(['a1', 'b1', 'b2'], {'mod_a': {'available_functions': ['a1']},
                                         'mod_b': {'available_functions': ['b1', 'b2']}})
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            assert _resolved(mgr, 'mod_b', ['mod_a']) == ['b1', 'b2', 'a1']
            assert _resolved(mgr, 'none', ['mod_a']) == ['a1'], "'none' + extras is the story default"


class TestNewToolIsThereForTheToolsetThatNamesIt:
    """A plugin's tools registered AFTER a chat chose its toolset. There used
    to be an "enabled" copy that each registration had to be patched into (and
    was not, when the toolset was a saved one: the model never saw the tool,
    2026-05-16). Resolving at the turn needs no such step."""

    def test_a_saved_toolset_that_names_new_tools_resolves_them(self):
        mgr = _bare()
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = True
            mock_ts.get_toolset_functions.return_value = ['body_speak', 'memory_save', 'body_see']
            assert _resolved(mgr, 'evelyn') == []
            mgr.register_dynamic_tools('test_module', [
                {'type': 'function', 'function': {'name': 'body_speak'}},
                {'type': 'function', 'function': {'name': 'body_see'}},
                {'type': 'function', 'function': {'name': 'unrelated_tool'}},
            ], executor=lambda *a, **k: None)
            assert _resolved(mgr, 'evelyn') == ['body_speak', 'body_see']
            mgr.unregister_dynamic_tools('test_module')
            assert _resolved(mgr, 'evelyn') == []

    def test_all_includes_a_tool_registered_later(self):
        mgr = _bare(['old_tool'])
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            mgr.register_dynamic_tools('test_module', [{'type': 'function', 'function': {'name': 'fresh_tool'}}],
                                       executor=lambda *a, **k: None)
            assert _resolved(mgr, 'all') == ['old_tool', 'fresh_tool']


# =============================================================================
# Validation Tests
# =============================================================================

class TestValidation:
    """Test ability validation methods."""
    
    def test_is_valid_toolset_special_names(self):
        """'all' and 'none' should always be valid."""
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = FunctionManager()
            mgr.function_modules = {}
            
            with patch('core.chat.function_manager.toolset_manager') as mock_ts:
                mock_ts.toolset_exists.return_value = False
                assert mgr.is_valid_toolset('all') is True
                assert mgr.is_valid_toolset('none') is True
    
    def test_is_valid_toolset_module_name(self):
        """Module names should be valid abilities."""
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = FunctionManager()
            mgr.function_modules = {'web': {}, 'meta': {}}
            
            with patch('core.chat.function_manager.toolset_manager') as mock_ts:
                mock_ts.toolset_exists.return_value = False
                assert mgr.is_valid_toolset('web') is True
                assert mgr.is_valid_toolset('meta') is True
                assert mgr.is_valid_toolset('nonexistent') is False
    
    def test_is_valid_toolset_toolset_name(self):
        """Toolset names should be valid abilities."""
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = FunctionManager()
            mgr.function_modules = {}
            
            with patch('core.chat.function_manager.toolset_manager') as mock_ts:
                mock_ts.toolset_exists.side_effect = lambda n: n in ['basic', 'research']
                assert mgr.is_valid_toolset('basic') is True
                assert mgr.is_valid_toolset('research') is True
                assert mgr.is_valid_toolset('fake_toolset') is False
    
    def test_get_available_toolsets(self):
        """Should return all valid ability names."""
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = FunctionManager()
            mgr.function_modules = {'web': {}, 'meta': {}}
            
            with patch('core.chat.function_manager.toolset_manager') as mock_ts:
                mock_ts.get_toolset_names.return_value = ['basic', 'research']
                abilities = mgr.get_available_toolsets()
            
            assert 'all' in abilities
            assert 'none' in abilities
            assert 'web' in abilities
            assert 'meta' in abilities
            assert 'basic' in abilities
            assert 'research' in abilities


# =============================================================================
# Execution Tests
# =============================================================================

class TestExecution:
    """Test function execution dispatch. Every caller names the tools its turn
    was given (`allowed_tools`); there is no process-wide list to fall back to."""

    def _mgr(self, executors, local=()):
        mgr = _bare()
        mgr.execution_map = dict(executors)
        mgr._is_local_map = {n: True for n in local}
        mgr.tool_history = []
        mgr.tool_history_file = '/tmp/test.json'
        return mgr

    def _run(self, mgr, name, **kw):
        with patch('core.chat.function_manager.config') as mock_cfg:
            mock_cfg.TOOL_HISTORY_MAX_ENTRIES = 0
            return mgr.execute_function(name, {'arg': 'value'}, **kw)

    def test_execute_function_dispatches_correctly(self):
        mock_executor = MagicMock(return_value=("result_data", True))
        mgr = self._mgr({'test_func': mock_executor}, local=['test_func'])
        assert self._run(mgr, 'test_func', allowed_tools={'test_func'}) == "result_data"
        mock_executor.assert_called_once()

    def test_execute_function_rejects_disabled_function(self):
        """Should reject execution of a function the turn was not given."""
        disabled = MagicMock()
        mgr = self._mgr({'disabled_func': disabled})
        result = self._run(mgr, 'disabled_func', allowed_tools={'allowed_func'})
        # Error message must be LLM-actionable — explicitly say the tool
        # isn't in the toolset AND tell the LLM what to do next. The old
        # terse "not currently available" caused models to bail to empty
        # content, hitting the canned "I have completed the requested
        # actions" fallback (the silent-conk-out symptom). 2026-05-16.
        assert 'disabled_func' in result
        assert 'not in the active toolset' in result
        assert 'respond directly to the user' in result
        disabled.assert_not_called()

    def test_execute_function_handles_missing_executor(self):
        mgr = self._mgr({}, local=['orphan_func'])
        assert "no execution logic" in self._run(mgr, 'orphan_func', allowed_tools={'orphan_func'}).lower()

    def test_execute_function_handles_executor_exception(self):
        def failing_executor(*args):
            raise ValueError("Executor crashed!")
        mgr = self._mgr({'crashy_func': failing_executor}, local=['crashy_func'])
        assert "error" in self._run(mgr, 'crashy_func', allowed_tools={'crashy_func'}).lower()

    def test_a_call_that_names_no_tools_outside_any_turn_may_run_what_the_chat_on_screen_has(self, monkeypatch):
        """A plugin's own code calling `execute_function(name, args)`. It was
        checked against the process-wide "enabled" list; the same answer is
        now read from the open chat's settings (tools_here)."""
        executor = MagicMock(return_value=("ran", True))
        mgr = self._mgr({'test_func': executor, 'other': executor}, local=['test_func', 'other'])
        monkeypatch.setattr(mgr, 'tools_here', lambda: ['test_func'])
        assert self._run(mgr, 'test_func') == "ran"
        assert 'not in the active toolset' in self._run(mgr, 'other')
        assert executor.call_count == 1

    def test_with_no_system_and_no_list_nothing_runs(self, monkeypatch):
        import core.api_fastapi as api

        def no_system():
            raise RuntimeError('not up yet')
        monkeypatch.setattr(api, 'get_system', no_system)
        executor = MagicMock(return_value=("ran", True))
        mgr = self._mgr({'test_func': executor}, local=['test_func'])
        result = self._run(mgr, 'test_func')
        assert 'not in the active toolset' in result and 'No tools are currently enabled' in result
        executor.assert_not_called()

    def test_a_tool_that_runs_another_tool_may_run_what_its_turn_was_given(self, monkeypatch):
        import core.api_fastapi as api
        from core.chat.function_manager import turn_tools
        executor = MagicMock(return_value=("ran", True))
        mgr = self._mgr({'inner': executor, 'other': executor}, local=['inner', 'other'])
        system = MagicMock()
        system.llm_chat.function_manager = mgr
        monkeypatch.setattr(api, 'get_system', lambda: system)
        mgr.all_possible_tools = [{'function': {'name': n}} for n in ('outer', 'inner', 'other')]
        token = turn_tools.set(frozenset({'outer', 'inner'}))       # the turn's own, set by the outer call
        try:
            assert self._run(mgr, 'inner') == "ran"
            assert 'not in the active toolset' in self._run(mgr, 'other')
        finally:
            turn_tools.reset(token)
        assert executor.call_count == 1


# =============================================================================
# Network Tool Detection Tests
# =============================================================================

class TestNetworkToolDetection:
    """Test network-requiring tool detection."""
    
    def test_get_network_functions(self):
        """Should return list of network function names."""
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = FunctionManager()
            mgr._network_functions = {'web_search', 'web_fetch', 'api_call'}
            
            network_funcs = mgr.get_network_functions()
            
            assert set(network_funcs) == {'web_search', 'web_fetch', 'api_call'}


# =============================================================================
# Mode Filtering Tests
# =============================================================================

class TestModeFiltering:
    """Test prompt mode-based tool filtering: the mode of the prompt the turn
    wears, given by the caller (core/brain.py)."""

    FILTERS = {'test_module': {'monolith': ['mono_only', 'both_modes'],
                               'assembled': ['assembled_only', 'both_modes']}}
    MODULES = {'test_module': {'available_functions': ['mono_only', 'assembled_only', 'both_modes']},
               'other_module': {'available_functions': ['no_filter']}}

    def _mgr(self):
        mgr = _bare(['mono_only', 'assembled_only', 'both_modes', 'no_filter'], self.MODULES)
        mgr._mode_filters = dict(self.FILTERS)
        return mgr

    def test_mode_filter_monolith(self):
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            assert _resolved(self._mgr(), 'all', mode='monolith') == ['mono_only', 'both_modes', 'no_filter']

    def test_mode_filter_assembled(self):
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            assert _resolved(self._mgr(), 'all', mode='assembled') == ['assembled_only', 'both_modes', 'no_filter']

    def test_no_mode_filters_returns_all(self):
        mgr = _bare(['func_a', 'func_b'])
        with patch('core.chat.function_manager.toolset_manager') as mock_ts:
            mock_ts.toolset_exists.return_value = False
            assert _resolved(mgr, 'all', mode='monolith') == ['func_a', 'func_b']


# =============================================================================
# Integration Tests
# =============================================================================

class TestIntegration:
    """Integration tests with real FunctionManager."""
    
    def test_function_manager_imports(self):
        """FunctionManager should import without errors."""
        assert FunctionManager is not None
    
    def test_real_function_manager_has_expected_methods(self):
        """FunctionManager should have all expected public methods."""
        expected_methods = [
            'resolve_tools',
            'resolve_tool_names',
            'is_valid_toolset',
            'get_available_toolsets',
            'execute_function',
            'get_network_functions',
        ]

        for method in expected_methods:
            assert hasattr(FunctionManager, method), f"Missing method: {method}"

    def test_the_manager_holds_no_enabled_list(self):
        """The registry is what exists. What a turn is given is resolved from
        its chat's settings (core/brain.py); nothing here says "enabled"."""
        for gone in ('enabled_tools', 'has_network_tools_enabled', 'get_current_toolset_info'):
            assert not hasattr(FunctionManager, gone), gone
        mgr = _bare(['func_a'])
        assert '_enabled_tools' not in vars(mgr) and 'current_toolset_name' not in vars(mgr)

    def test_the_two_names_kept_for_plugins(self, monkeypatch, caplog):
        """docs/plugin-author/hooks.md promised these to plugin authors."""
        mgr = _bare(['func_a'])
        monkeypatch.setattr(mgr, 'tools_here', lambda: ['func_a'])
        assert mgr.get_enabled_function_names() == ['func_a']
        before = dict(vars(mgr))
        with caplog.at_level('WARNING'):
            assert mgr.update_enabled_functions(['all']) is None
        assert vars(mgr) == before, "it changes nothing"
        assert any('does nothing since v3' in r.getMessage() for r in caplog.records)


class TestPrivateUnflaggedToggle:
    """PRIVATE_ALLOW_UNFLAGGED_TOOLS (Settings > Privacy, 2026-08-15):
    plugins that predate the per-tool is_local flag were blocked wholesale
    in private chats (fail-closed). The opt-in treats a MISSING flag as
    local; tools that explicitly declare non-local stay blocked either way."""

    def _gate(self, is_local_map):
        from core.chat.function_manager import FunctionManager
        mgr = FunctionManager.__new__(FunctionManager)
        mgr._is_local_map = is_local_map
        return mgr

    def _check(self, is_local_map, name, toggle, monkeypatch):
        import config
        from core.chat import function_manager as fm
        monkeypatch.setattr(config, 'PRIVATE_ALLOW_UNFLAGGED_TOOLS', toggle,
                            raising=False)
        tok = fm.scope_private.set(True)
        try:
            return self._gate(is_local_map)._check_privacy_allowed(name)
        finally:
            fm.scope_private.reset(tok)

    def test_unflagged_blocked_by_default(self, monkeypatch):
        ok, msg = self._check({}, 'mystery_tool', False, monkeypatch)
        assert not ok
        assert 'no locality flag' in msg
        assert 'Settings > Privacy' in msg   # the hint that the toggle exists

    def test_unflagged_allowed_with_toggle(self, monkeypatch):
        ok, msg = self._check({}, 'mystery_tool', True, monkeypatch)
        assert ok and msg is None

    def test_declared_nonlocal_blocked_despite_toggle(self, monkeypatch):
        ok, _ = self._check({'web_tool': False}, 'web_tool', True, monkeypatch)
        assert not ok
        ok, _ = self._check({'ep_tool': 'endpoint'}, 'ep_tool', True, monkeypatch)
        assert not ok

    def test_declared_local_allowed_regardless(self, monkeypatch):
        ok, _ = self._check({'local_tool': True}, 'local_tool', False, monkeypatch)
        assert ok

    def test_public_chat_never_gated(self, monkeypatch):
        import config
        from core.chat import function_manager as fm
        monkeypatch.setattr(config, 'PRIVATE_ALLOW_UNFLAGGED_TOOLS', False,
                            raising=False)
        assert fm.scope_private.get() is False
        ok, _ = self._gate({})._check_privacy_allowed('mystery_tool')
        assert ok


# =============================================================================
# with_success - a tool that runs another tool (device drivers)
# =============================================================================

class TestExecuteWithSuccess:
    """execute_function(with_success=True) returns (result, success); the
    default return shape is unchanged."""

    def _mgr(self, executor):
        mgr = FunctionManager()
        mgr._mode_filters = {}
        mgr._settings_gates = {}
        mgr._hidden_tools = set()
        mgr._story_engine = None
        mgr._story_engine_enabled = False
        mgr.execution_map = {'test_func': executor} if executor else {}
        mgr._is_local_map = {'test_func': True}
        mgr._function_module_map = {}
        mgr.tool_history = []
        mgr.tool_history_file = '/tmp/test.json'
        return mgr

    def _run(self, mgr, name='test_func', **kw):
        kw.setdefault('allowed_tools', {'test_func'})        # what the turn was given
        with patch('core.chat.function_manager.config') as mock_cfg:
            mock_cfg.TOOL_HISTORY_MAX_ENTRIES = 0
            return mgr.execute_function(name, {}, **kw)

    def test_default_shape_unchanged(self):
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = self._mgr(MagicMock(return_value=("fine", True)))
            assert self._run(mgr) == "fine"

    def test_success_and_failure_are_reported(self):
        with patch.object(FunctionManager, '__init__', lambda self: None):
            ok = self._mgr(MagicMock(return_value=("fine", True)))
            assert self._run(ok, with_success=True) == ("fine", True)
            bad = self._mgr(MagicMock(return_value=("port not found", False)))
            assert self._run(bad, with_success=True) == ("port not found", False)

    def test_exception_is_a_failure(self):
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = self._mgr(MagicMock(side_effect=RuntimeError("boom")))
            result, success = self._run(mgr, with_success=True)
            assert success is False and "boom" in result

    def test_refusals_are_failures(self):
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = self._mgr(MagicMock(return_value=("fine", True)))
            result, success = self._run(mgr, name='other_func', with_success=True)
            assert success is False and "not in the active toolset" in result
            missing = self._mgr(None)
            result, success = self._run(missing, with_success=True)
            assert success is False and "no execution logic" in result

    def test_allowed_tools_runs_a_tool_outside_the_toolset(self):
        with patch.object(FunctionManager, '__init__', lambda self: None):
            mgr = self._mgr(MagicMock(return_value=("played", True)))
            assert self._run(mgr, allowed_tools={'test_func'},
                             with_success=True) == ("played", True)

    def test_empty_allowed_tools_means_no_tools(self):
        """A turn that was given no tools (toolset 'none') runs none."""
        with patch.object(FunctionManager, '__init__', lambda self: None):
            fn = MagicMock(return_value=("ran", True))
            mgr = self._mgr(fn)
            result, success = self._run(mgr, allowed_tools=set(), with_success=True)
            assert success is False
            fn.assert_not_called()


# =============================================================================
# A rebuild of tool text: the front of the cached prompt (2026-12)
# =============================================================================

class TestToolTextRebuild:
    """A tool's description and parameters are the first thing in the prompt a
    provider caches. A rebuild that changed nothing must be silent and count
    as nothing; one that changed something says which tool, once."""

    @staticmethod
    def _tool(name, text):
        return {'type': 'function', 'function': {'name': name, 'description': text,
                                                 'parameters': {'type': 'object', 'properties': {}}}}

    def _mgr(self, said, plugin=''):
        live = [self._tool('lamp', 'Lamp.'), self._tool('door', 'Door.')]
        info = {'tools': live, 'get_tools': lambda: [self._tool('lamp', said['lamp']), self._tool('door', 'Door.')]}
        if plugin:
            info['_plugin'] = plugin
        return _bare(modules={'m': info}), live

    @pytest.mark.parametrize('plugin', ['', 'house'])
    def test_same_text_is_silent_and_changed_text_names_the_tool(self, plugin, caplog):
        said = {'lamp': 'Lamp.'}
        mgr, live = self._mgr(said, plugin)
        run = (lambda: mgr.refresh_plugin_tools(plugin)) if plugin else mgr.refresh_core_tool_descriptions
        with caplog.at_level('INFO', logger='core.chat.function_manager'):
            assert run() == 0
            assert caplog.records == []                              # nothing changed: not a word
            said['lamp'] = 'Lamp. Rooms: den.'
            assert run() == 1
            assert [r.getMessage() for r in caplog.records] == ['[CACHE] tool text changed: lamp']
            assert live[0]['function']['description'] == 'Lamp. Rooms: den.'     # in place, the same dict
            assert run() == 0                                        # said once, not on every rebuild
            assert len(caplog.records) == 1
