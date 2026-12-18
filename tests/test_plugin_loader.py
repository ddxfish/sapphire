"""
Tests for core/plugin_loader.py — Plugin discovery and loading.

Run with: pytest tests/test_plugin_loader.py -v
"""
import pytest
import json
import sys
import tempfile
import shutil
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from core.hooks import HookRunner, HookEvent
from core.plugin_loader import PluginLoader, PluginState


@pytest.fixture(autouse=True)
def _allow_unsigned():
    """Tests use unsigned plugins — ensure sideloading is always on regardless of user settings."""
    with patch("config.ALLOW_UNSIGNED_PLUGINS", True):
        yield


@pytest.fixture
def temp_dirs():
    """Create temporary plugin and state directories."""
    base = Path(tempfile.mkdtemp())
    plugins_dir = base / "plugins"
    user_plugins_dir = base / "user_plugins"
    state_dir = base / "plugin_state"
    plugins_json = base / "plugins.json"
    plugins_dir.mkdir()
    user_plugins_dir.mkdir()
    state_dir.mkdir()
    yield {
        "base": base,
        "plugins": plugins_dir,
        "user_plugins": user_plugins_dir,
        "state": state_dir,
        "plugins_json": plugins_json,
    }
    shutil.rmtree(base, ignore_errors=True)


@pytest.fixture
def runner():
    """Fresh HookRunner for each test."""
    return HookRunner()


def _make_plugin(plugins_dir, name, manifest, hooks_code=None):
    """Helper: create a plugin directory with manifest and optional hook code."""
    plugin_dir = plugins_dir / name
    plugin_dir.mkdir(exist_ok=True)
    (plugin_dir / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    if hooks_code:
        hooks_dir = plugin_dir / "hooks"
        hooks_dir.mkdir(exist_ok=True)
        for filename, code in hooks_code.items():
            (hooks_dir / filename).write_text(code, encoding="utf-8")
    return plugin_dir


# =============================================================================
# PluginState Tests
# =============================================================================

class TestPluginState:
    def test_save_and_get(self, temp_dirs):
        with patch("core.plugin_loader.PLUGIN_STATE_DIR", temp_dirs["state"]):
            state = PluginState("test_plugin")
            state.save("key1", "value1")
            assert state.get("key1") == "value1"

    def test_get_default(self, temp_dirs):
        with patch("core.plugin_loader.PLUGIN_STATE_DIR", temp_dirs["state"]):
            state = PluginState("test_plugin")
            assert state.get("missing", "default") == "default"

    def test_delete(self, temp_dirs):
        with patch("core.plugin_loader.PLUGIN_STATE_DIR", temp_dirs["state"]):
            state = PluginState("test_plugin")
            state.save("key1", "value1")
            state.delete("key1")
            assert state.get("key1") is None

    def test_clear(self, temp_dirs):
        with patch("core.plugin_loader.PLUGIN_STATE_DIR", temp_dirs["state"]):
            state = PluginState("test_plugin")
            state.save("a", 1)
            state.save("b", 2)
            state.clear()
            assert state.all() == {}

    def test_persists_to_disk(self, temp_dirs):
        with patch("core.plugin_loader.PLUGIN_STATE_DIR", temp_dirs["state"]):
            state1 = PluginState("test_plugin")
            state1.save("persisted", True)
            # New instance reads from disk
            state2 = PluginState("test_plugin")
            assert state2.get("persisted") is True

    def test_complex_values(self, temp_dirs):
        with patch("core.plugin_loader.PLUGIN_STATE_DIR", temp_dirs["state"]):
            state = PluginState("test_plugin")
            state.save("nested", {"list": [1, 2, 3], "dict": {"a": "b"}})
            result = state.get("nested")
            assert result["list"] == [1, 2, 3]
            assert result["dict"]["a"] == "b"


# =============================================================================
# Plugin Discovery Tests
# =============================================================================

class TestPluginDiscovery:
    def test_scan_finds_system_plugins(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "test-plugin", {
            "name": "test-plugin",
            "version": "1.0.0",
            "description": "Test plugin"
        })
        # Enable it
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["test-plugin"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            assert "test-plugin" in loader.get_plugin_names()

    def test_scan_finds_user_plugins(self, temp_dirs, runner):
        _make_plugin(temp_dirs["user_plugins"], "user-plugin", {
            "name": "user-plugin",
            "version": "1.0.0",
            "description": "User plugin"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["user-plugin"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            info = loader.get_plugin_info("user-plugin")
            assert info is not None
            assert info["band"] == "user"

    def test_scan_skips_dirs_without_manifest(self, temp_dirs, runner):
        (temp_dirs["plugins"] / "no-manifest").mkdir()
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            assert len(loader.get_plugin_names()) == 0

    def test_scan_skips_bad_manifest(self, temp_dirs, runner):
        bad_dir = temp_dirs["plugins"] / "bad-plugin"
        bad_dir.mkdir()
        (bad_dir / "plugin.json").write_text("not json!!!", encoding="utf-8")
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            assert len(loader.get_plugin_names()) == 0

    def test_disabled_plugin_found_but_not_loaded(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "disabled-plugin", {
            "name": "disabled-plugin",
            "version": "1.0.0"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": []}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            assert "disabled-plugin" in loader.get_plugin_names()
            assert "disabled-plugin" not in loader.get_loaded_plugins()

    def test_missing_plugins_dir_no_error(self, temp_dirs, runner):
        missing = temp_dirs["base"] / "nonexistent"
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", missing), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()  # should not raise
            assert len(loader.get_plugin_names()) == 0


# =============================================================================
# Hook Loading Tests
# =============================================================================

class TestHookLoading:
    def test_loads_hook_handler(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "hook-test", {
            "name": "hook-test",
            "version": "1.0.0",
            "capabilities": {
                "hooks": {
                    "pre_chat": "hooks/intercept.py"
                }
            }
        }, hooks_code={
            "intercept.py": "def pre_chat(event): event.metadata['reached'] = True"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["hook-test"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            event = HookEvent()
            runner.fire("pre_chat", event)
            assert event.metadata.get("reached") is True

    def test_hooks_from_one_file_share_its_state(self, temp_dirs, runner):
        """tts_stream_start's state is tts_chunk_audio's: one module per file (2026-10-19,
        FlashHead's ready flag never reached its chunk hook)."""
        _make_plugin(temp_dirs["plugins"], "shared-hooks", {
            "name": "shared-hooks",
            "version": "1.0.0",
            "capabilities": {
                "hooks": {
                    "tts_stream_start": "hooks/voice.py",
                    "tts_chunk_audio": "hooks/voice.py",
                }
            }
        }, hooks_code={
            "voice.py": "seen = {'ok': False}\n"
                        "def tts_stream_start(event): seen['ok'] = True\n"
                        "def tts_chunk_audio(event): event.metadata['saw'] = seen['ok']\n"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["shared-hooks"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            runner.fire("tts_stream_start", HookEvent())
            event = HookEvent()
            runner.fire("tts_chunk_audio", event)
            assert event.metadata.get("saw") is True

    def test_voice_command_registers_as_pre_chat(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "stop", {
            "name": "stop",
            "version": "1.0.0",
            "priority": 1,
            "capabilities": {
                "voice_commands": [{
                    "triggers": ["stop", "halt"],
                    "match": "exact",
                    "bypass_llm": True,
                    "handler": "hooks/stop.py"
                }]
            }
        }, hooks_code={
            "stop.py": (
                "def pre_chat(event):\n"
                "    event.skip_llm = True\n"
                "    event.response = 'Stopped.'\n"
                "    event.stop_propagation = True\n"
            )
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["stop"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()

            # "stop" should trigger
            event = HookEvent(input="stop")
            runner.fire("pre_chat", event)
            assert event.skip_llm is True
            assert event.response == "Stopped."

            # "hello" should not trigger
            event2 = HookEvent(input="hello")
            runner.fire("pre_chat", event2)
            assert event2.skip_llm is False

    def test_missing_handler_file_no_crash(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "bad-handler", {
            "name": "bad-handler",
            "version": "1.0.0",
            "capabilities": {
                "hooks": {
                    "pre_chat": "hooks/nonexistent.py"
                }
            }
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["bad-handler"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()  # should not raise
            assert not runner.has_handlers("pre_chat")

    def test_broken_handler_code_no_crash(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "broken", {
            "name": "broken",
            "version": "1.0.0",
            "capabilities": {
                "hooks": {
                    "pre_chat": "hooks/broken.py"
                }
            }
        }, hooks_code={
            "broken.py": "this is not valid python!!!"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["broken"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()  # should not raise
            assert not runner.has_handlers("pre_chat")


# =============================================================================
# Unload / Reload Tests
# =============================================================================

class TestUnloadReload:
    def test_unload_removes_hooks(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "unload-test", {
            "name": "unload-test",
            "version": "1.0.0",
            "capabilities": {
                "hooks": {
                    "pre_chat": "hooks/test.py"
                }
            }
        }, hooks_code={
            "test.py": "def pre_chat(event): event.metadata['active'] = True"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["unload-test"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            assert runner.has_handlers("pre_chat")

            loader.unload_plugin("unload-test")
            assert not runner.has_handlers("pre_chat")

    def test_reload_refreshes_handler(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "reload-test", {
            "name": "reload-test",
            "version": "1.0.0",
            "capabilities": {
                "hooks": {
                    "pre_chat": "hooks/test.py"
                }
            }
        }, hooks_code={
            "test.py": "def pre_chat(event): event.metadata['version'] = 1"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["reload-test"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()

            # Verify v1
            event = HookEvent()
            runner.fire("pre_chat", event)
            assert event.metadata["version"] == 1

            # Update handler code
            hooks_dir = temp_dirs["plugins"] / "reload-test" / "hooks"
            (hooks_dir / "test.py").write_text(
                "def pre_chat(event): event.metadata['version'] = 2"
            )

            # Reload
            loader.reload_plugin("reload-test")

            event2 = HookEvent()
            runner.fire("pre_chat", event2)
            assert event2.metadata["version"] == 2


# =============================================================================
# Priority Band Tests
# =============================================================================

class TestPriorityBands:
    def test_system_before_user(self, temp_dirs, runner):
        """System plugins should always fire before user plugins."""
        order = []
        _make_plugin(temp_dirs["user_plugins"], "user-hook", {
            "name": "user-hook",
            "version": "1.0.0",
            "priority": 1,
            "capabilities": {
                "hooks": {"pre_chat": "hooks/h.py"}
            }
        }, hooks_code={
            "h.py": "def pre_chat(event): event.metadata.setdefault('order', []).append('user')"
        })
        _make_plugin(temp_dirs["plugins"], "sys-hook", {
            "name": "sys-hook",
            "version": "1.0.0",
            "priority": 99,
            "capabilities": {
                "hooks": {"pre_chat": "hooks/h.py"}
            }
        }, hooks_code={
            "h.py": "def pre_chat(event): event.metadata.setdefault('order', []).append('system')"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["sys-hook", "user-hook"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            event = HookEvent()
            runner.fire("pre_chat", event)
            # System (priority 99) should fire before user (priority 1+100=101)
            assert event.metadata["order"] == ["system", "user"]


# =============================================================================
# Query Method Tests
# =============================================================================

class TestQueryMethods:
    def test_get_all_plugin_info(self, temp_dirs, runner):
        _make_plugin(temp_dirs["plugins"], "alpha", {"name": "alpha", "version": "1.0.0"})
        _make_plugin(temp_dirs["plugins"], "beta", {"name": "beta", "version": "2.0.0"})
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["alpha"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            all_info = loader.get_all_plugin_info()
            assert len(all_info) == 2
            names = {p["name"] for p in all_info}
            assert names == {"alpha", "beta"}
            alpha = [p for p in all_info if p["name"] == "alpha"][0]
            assert alpha["enabled"] is True
            assert alpha["loaded"] is True
            beta = [p for p in all_info if p["name"] == "beta"][0]
            assert beta["enabled"] is False
            assert beta["loaded"] is False

    def test_get_plugin_info_missing(self, temp_dirs, runner):
        loader = PluginLoader()
        assert loader.get_plugin_info("nonexistent") is None


# =============================================================================
# Plugin Tool Loading Tests (Phase 3E)
# =============================================================================

def _make_tool_file(plugin_dir, rel_path, tools_list, execute_code="return 'ok', True"):
    """Helper: create a tool .py file inside a plugin directory."""
    full_path = plugin_dir / rel_path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    tool_defs = repr(tools_list)
    full_path.write_text(
        f"TOOLS = {tool_defs}\n\n"
        f"def execute(function_name, arguments, config):\n"
        f"    {execute_code}\n",
        encoding="utf-8"
    )
    return full_path


def _make_mock_fm():
    """Create a FunctionManager-like object with real register/unregister methods."""
    import threading
    from core.chat.function_manager import FunctionManager
    fm = object.__new__(FunctionManager)
    fm._tools_lock = threading.Lock()
    fm.function_modules = {}
    fm.all_possible_tools = []
    fm.execution_map = {}
    fm._network_functions = set()
    fm._hidden_tools = set()
    fm._is_local_map = {}
    fm._loop_warn_map = {}
    fm._function_module_map = {}
    fm._mode_filters = {}
    fm._settings_gates = {}
    return fm


SAMPLE_TOOL = {
    "type": "function",
    "function": {
        "name": "test_tool",
        "description": "A test tool",
        "parameters": {"type": "object", "properties": {}}
    }
}

SAMPLE_TOOL_2 = {
    "type": "function",
    "function": {
        "name": "another_tool",
        "description": "Another test tool",
        "parameters": {"type": "object", "properties": {}}
    }
}


class TestPluginToolRegistration:
    def test_register_plugin_tools(self, temp_dirs):
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "tool-plugin", {
            "name": "tool-plugin", "version": "1.0.0",
            "capabilities": {"tools": ["tools/my_tool.py"]}
        })
        _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL])

        fm.register_plugin_tools("tool-plugin", plugin_dir, ["tools/my_tool.py"])

        assert "test_tool" in fm.execution_map
        tool_names = [t['function']['name'] for t in fm.all_possible_tools]
        assert "test_tool" in tool_names

    def test_register_multiple_tools(self, temp_dirs):
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "multi-tool", {
            "name": "multi-tool", "version": "1.0.0",
            "capabilities": {"tools": ["tools/combo.py"]}
        })
        _make_tool_file(plugin_dir, "tools/combo.py", [SAMPLE_TOOL, SAMPLE_TOOL_2])

        fm.register_plugin_tools("multi-tool", plugin_dir, ["tools/combo.py"])

        assert "test_tool" in fm.execution_map
        assert "another_tool" in fm.execution_map
        assert len(fm.all_possible_tools) == 2

    def test_unregister_plugin_tools(self, temp_dirs):
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "unreg-test", {
            "name": "unreg-test", "version": "1.0.0",
            "capabilities": {"tools": ["tools/my_tool.py"]}
        })
        _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL])

        fm.register_plugin_tools("unreg-test", plugin_dir, ["tools/my_tool.py"])
        assert "test_tool" in fm.execution_map

        fm.unregister_plugin_tools("unreg-test")
        assert "test_tool" not in fm.execution_map
        assert len(fm.all_possible_tools) == 0

    def test_unregistered_tools_resolve_no_more(self, temp_dirs):
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "enabled-test", {
            "name": "enabled-test", "version": "1.0.0",
            "capabilities": {"tools": ["tools/my_tool.py"]}
        })
        _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL])

        fm.register_plugin_tools("enabled-test", plugin_dir, ["tools/my_tool.py"])
        # a chat on 'all' is given it at its next turn (resolved, not kept in a list)
        assert len(fm.resolve_tools("all")) == 1

        fm.unregister_plugin_tools("enabled-test")
        assert fm.resolve_tools("all") is None

    def test_missing_tool_file_no_crash(self, temp_dirs):
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "missing-tool", {
            "name": "missing-tool", "version": "1.0.0",
            "capabilities": {"tools": ["tools/nonexistent.py"]}
        })

        fm.register_plugin_tools("missing-tool", plugin_dir, ["tools/nonexistent.py"])
        assert len(fm.all_possible_tools) == 0

    def test_broken_tool_file_no_crash(self, temp_dirs, monkeypatch):
        # The load error is filed on the APP's one loader (function_manager
        # _tool_load_error), not on a loader this test made: without this it
        # stayed there for every test file after this one.
        from core.plugin_loader import plugin_loader as the_apps
        monkeypatch.setattr(the_apps, '_load_errors', [])
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "broken-tool", {
            "name": "broken-tool", "version": "1.0.0",
            "capabilities": {"tools": ["tools/bad.py"]}
        })
        bad_path = plugin_dir / "tools"
        bad_path.mkdir(exist_ok=True)
        (bad_path / "bad.py").write_text("this is not valid python!!!", encoding="utf-8")

        fm.register_plugin_tools("broken-tool", plugin_dir, ["tools/bad.py"])
        assert len(fm.all_possible_tools) == 0

    def test_tool_without_execute_skipped(self, temp_dirs):
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "no-exec", {
            "name": "no-exec", "version": "1.0.0",
            "capabilities": {"tools": ["tools/no_exec.py"]}
        })
        tools_dir = plugin_dir / "tools"
        tools_dir.mkdir(exist_ok=True)
        (tools_dir / "no_exec.py").write_text(
            f"TOOLS = {json.dumps([SAMPLE_TOOL])}\n# no execute function\n",
            encoding="utf-8"
        )

        fm.register_plugin_tools("no-exec", plugin_dir, ["tools/no_exec.py"])
        assert len(fm.all_possible_tools) == 0

    def test_duplicate_tool_name_skipped(self, temp_dirs):
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "dup-test", {
            "name": "dup-test", "version": "1.0.0",
            "capabilities": {"tools": ["tools/t1.py", "tools/t2.py"]}
        })
        _make_tool_file(plugin_dir, "tools/t1.py", [SAMPLE_TOOL])
        _make_tool_file(plugin_dir, "tools/t2.py", [SAMPLE_TOOL])  # same name

        fm.register_plugin_tools("dup-test", plugin_dir, ["tools/t1.py", "tools/t2.py"])
        # Should only have one copy
        assert len(fm.all_possible_tools) == 1

    def test_tool_execution_works(self, temp_dirs):
        fm = _make_mock_fm()
        plugin_dir = _make_plugin(temp_dirs["plugins"], "exec-test", {
            "name": "exec-test", "version": "1.0.0",
            "capabilities": {"tools": ["tools/my_tool.py"]}
        })
        _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL],
                        execute_code="return f'executed {function_name}', True")

        fm.register_plugin_tools("exec-test", plugin_dir, ["tools/my_tool.py"])
        executor = fm.execution_map.get("test_tool")
        assert executor is not None
        result, success = executor("test_tool", {}, None)
        assert result == "executed test_tool"
        assert success is True

    def test_network_flag_tracked(self, temp_dirs):
        fm = _make_mock_fm()
        net_tool = {
            "type": "function",
            "function": {"name": "net_tool", "description": "needs network",
                         "parameters": {"type": "object", "properties": {}}},
            "network": True
        }
        plugin_dir = _make_plugin(temp_dirs["plugins"], "net-test", {
            "name": "net-test", "version": "1.0.0",
            "capabilities": {"tools": ["tools/net.py"]}
        })
        _make_tool_file(plugin_dir, "tools/net.py", [net_tool])

        fm.register_plugin_tools("net-test", plugin_dir, ["tools/net.py"])
        assert "net_tool" in fm._network_functions


class TestPluginToolIntegration:
    """Test plugin tools through the full scan() pipeline."""

    def test_scan_loads_plugin_tools(self, temp_dirs, runner):
        plugin_dir = _make_plugin(temp_dirs["plugins"], "scan-tool", {
            "name": "scan-tool", "version": "1.0.0",
            "capabilities": {"tools": ["tools/scan_tool.py"]}
        })
        _make_tool_file(plugin_dir, "tools/scan_tool.py", [SAMPLE_TOOL])
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["scan-tool"]}), encoding="utf-8"
        )

        fm = _make_mock_fm()
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan(function_manager=fm)

            assert "test_tool" in fm.execution_map
            assert len(fm.all_possible_tools) == 1

    def test_unload_removes_tools(self, temp_dirs, runner):
        plugin_dir = _make_plugin(temp_dirs["plugins"], "unload-tool", {
            "name": "unload-tool", "version": "1.0.0",
            "capabilities": {"tools": ["tools/my_tool.py"]}
        })
        _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL])
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["unload-tool"]}), encoding="utf-8"
        )

        fm = _make_mock_fm()
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan(function_manager=fm)
            assert "test_tool" in fm.execution_map

            loader.unload_plugin("unload-tool")
            assert "test_tool" not in fm.execution_map
            assert len(fm.all_possible_tools) == 0

    def test_refused_plugin_reports_once_with_its_own_reason(self, temp_dirs, runner):
        """Two plugins sharing a tool name take turns (the memory engines).
        The second one's refusal used to get a second row beside it, reading
        "Blocked at boot: verified" (migration walk 2026-11-02)."""
        for name in ("engine-a", "engine-b"):
            plugin_dir = _make_plugin(temp_dirs["plugins"], name, {
                "name": name, "version": "1.0.0",
                "capabilities": {"tools": ["tools/my_tool.py"]}
            })
            _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL])
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["engine-a", "engine-b"]}), encoding="utf-8"
        )

        fm = _make_mock_fm()
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan(function_manager=fm)

        rows = [e for e in loader.get_load_errors() if e.get("plugin") == "engine-b"]
        assert len(rows) == 1, rows
        assert "verified" not in rows[0]["error"]
        assert "test_tool" in rows[0]["error"]      # the refusal names the clash
        assert not [e for e in loader.get_load_errors() if e.get("plugin") == "engine-a"]

    def test_disabled_plugin_tools_not_loaded(self, temp_dirs, runner):
        plugin_dir = _make_plugin(temp_dirs["plugins"], "disabled-tool", {
            "name": "disabled-tool", "version": "1.0.0",
            "capabilities": {"tools": ["tools/my_tool.py"]}
        })
        _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL])
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": []}), encoding="utf-8"
        )

        fm = _make_mock_fm()
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan(function_manager=fm)

            assert len(fm.all_possible_tools) == 0

    def test_plugin_with_hooks_and_tools(self, temp_dirs, runner):
        """Plugin can have both hooks and tools."""
        plugin_dir = _make_plugin(temp_dirs["plugins"], "combo", {
            "name": "combo", "version": "1.0.0",
            "capabilities": {
                "hooks": {"pre_chat": "hooks/intercept.py"},
                "tools": ["tools/my_tool.py"]
            }
        }, hooks_code={
            "intercept.py": "def pre_chat(event): event.metadata['hooked'] = True"
        })
        _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL])
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["combo"]}), encoding="utf-8"
        )

        fm = _make_mock_fm()
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan(function_manager=fm)

            # Hook works
            event = HookEvent()
            runner.fire("pre_chat", event)
            assert event.metadata.get("hooked") is True

            # Tool registered
            assert "test_tool" in fm.execution_map

    def test_no_function_manager_skips_tools(self, temp_dirs, runner):
        """If no function_manager passed, tools capability is ignored (no crash)."""
        plugin_dir = _make_plugin(temp_dirs["plugins"], "no-fm", {
            "name": "no-fm", "version": "1.0.0",
            "capabilities": {"tools": ["tools/my_tool.py"]}
        })
        _make_tool_file(plugin_dir, "tools/my_tool.py", [SAMPLE_TOOL])
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["no-fm"]}), encoding="utf-8"
        )

        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()  # no function_manager — should not crash
            assert "no-fm" in loader.get_loaded_plugins()


# =============================================================================
# Unsigned Policy Enforcement Tests
# =============================================================================

class TestEnforceUnsignedPolicy:
    def test_enforce_disables_unsigned_plugins(self, temp_dirs, runner):
        """enforce_unsigned_policy() should unload and disable unsigned plugins."""
        _make_plugin(temp_dirs["plugins"], "unsigned-plug", {
            "name": "unsigned-plug", "version": "1.0.0",
            "capabilities": {"hooks": {"pre_chat": "hooks/h.py"}}
        }, hooks_code={
            "h.py": "def pre_chat(event): event.metadata['alive'] = True"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["unsigned-plug"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            assert "unsigned-plug" in loader.get_loaded_plugins()

            affected = loader.enforce_unsigned_policy()
            assert "unsigned-plug" in affected
            assert "unsigned-plug" not in loader.get_loaded_plugins()
            info = loader.get_plugin_info("unsigned-plug")
            assert info["enabled"] is False

    def test_enforce_leaves_signed_plugins(self, temp_dirs, runner):
        """enforce_unsigned_policy() should not touch signed (verified) plugins."""
        _make_plugin(temp_dirs["plugins"], "signed-plug", {
            "name": "signed-plug", "version": "1.0.0"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["signed-plug"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            # Mark as verified to simulate a signed plugin
            loader._plugins["signed-plug"]["verified"] = True
            loader._plugins["signed-plug"]["verify_msg"] = "ok"

            affected = loader.enforce_unsigned_policy()
            assert "signed-plug" not in affected
            assert loader._plugins["signed-plug"]["enabled"] is True

    def test_enforce_updates_disk(self, temp_dirs, runner):
        """enforce_unsigned_policy() should remove disabled plugins from the JSON enabled list."""
        _make_plugin(temp_dirs["plugins"], "disk-test", {
            "name": "disk-test", "version": "1.0.0"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["disk-test", "other"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()

            loader.enforce_unsigned_policy()
            data = json.loads(temp_dirs["plugins_json"].read_text())
            assert "disk-test" not in data["enabled"]
            assert "other" in data["enabled"]  # Unrelated entry preserved

    def test_enforce_noop_when_none_unsigned(self, temp_dirs, runner):
        """enforce_unsigned_policy() returns empty list when no unsigned plugins exist."""
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            affected = loader.enforce_unsigned_policy()
            assert affected == []


class TestRemoveFromEnabledList:
    def test_removes_names_from_json(self, temp_dirs, runner):
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["a", "b", "c"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]):
            loader._remove_from_enabled_list(["a", "c"])
            data = json.loads(temp_dirs["plugins_json"].read_text())
            assert data["enabled"] == ["b"]

    def test_noop_when_no_json(self, temp_dirs, runner):
        """Should not crash when plugins.json doesn't exist."""
        missing = temp_dirs["base"] / "nonexistent.json"
        loader = PluginLoader()
        with patch("core.plugin_loader.USER_PLUGINS_JSON", missing):
            loader._remove_from_enabled_list(["x"])  # should not raise

    def test_preserves_other_json_keys(self, temp_dirs, runner):
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["a", "b"], "custom_key": 42}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]):
            loader._remove_from_enabled_list(["a"])
            data = json.loads(temp_dirs["plugins_json"].read_text())
            assert data["enabled"] == ["b"]
            assert data["custom_key"] == 42


# =============================================================================
# Hook Point Tests (post_stt, post_llm, post_tts, on_wake)
# =============================================================================

class TestNewHookPoints:
    """Test the 4 new hook points work through the HookRunner."""

    def test_post_stt_mutates_input(self, runner):
        """post_stt handlers can correct STT transcription."""
        def fix_stt(event):
            event.input = event.input.replace("creme", "Krem")

        runner.register("post_stt", fix_stt, priority=50, plugin_name="stt-fix")
        event = HookEvent(input="hello creme")
        runner.fire("post_stt", event)
        assert event.input == "hello Krem"

    def test_post_llm_mutates_response(self, runner):
        """post_llm handlers can filter/translate AI responses."""
        def clean_mode(event):
            event.response = event.response.replace("damn", "darn")

        runner.register("post_llm", clean_mode, priority=50, plugin_name="clean")
        event = HookEvent(response="well damn, that worked")
        runner.fire("post_llm", event)
        assert event.response == "well darn, that worked"

    def test_post_llm_none_response_safe(self, runner):
        """post_llm handles None response gracefully."""
        def noop(event):
            pass  # doesn't touch response

        runner.register("post_llm", noop, priority=50, plugin_name="noop")
        event = HookEvent(response=None)
        runner.fire("post_llm", event)
        assert event.response is None

    def test_post_tts_receives_text(self, runner):
        """post_tts handlers can read what was spoken."""
        spoken = []
        def log_speech(event):
            spoken.append(event.tts_text)

        runner.register("post_tts", log_speech, priority=50, plugin_name="tts-log")
        event = HookEvent(tts_text="Hello world", metadata={"duration": 1.5, "stopped_early": False})
        runner.fire("post_tts", event)
        assert spoken == ["Hello world"]
        assert event.metadata["duration"] == 1.5

    def test_on_wake_fires(self, runner):
        """on_wake handlers receive notification."""
        woke = []
        def on_wake(event):
            woke.append(True)

        runner.register("on_wake", on_wake, priority=50, plugin_name="wake-test")
        event = HookEvent()
        runner.fire("on_wake", event)
        assert woke == [True]

    def test_post_llm_priority_order(self, runner):
        """Multiple post_llm handlers fire in priority order."""
        def add_prefix(event):
            event.response = "[filtered] " + (event.response or "")

        def add_suffix(event):
            event.response = (event.response or "") + " [end]"

        runner.register("post_llm", add_prefix, priority=10, plugin_name="prefix")
        runner.register("post_llm", add_suffix, priority=90, plugin_name="suffix")
        event = HookEvent(response="hello")
        runner.fire("post_llm", event)
        assert event.response == "[filtered] hello [end]"

    def test_post_stt_stop_propagation(self, runner):
        """post_stt respects stop_propagation."""
        def first(event):
            event.input = "intercepted"
            event.stop_propagation = True

        def second(event):
            event.input = "should not reach"

        runner.register("post_stt", first, priority=10, plugin_name="first")
        runner.register("post_stt", second, priority=90, plugin_name="second")
        event = HookEvent(input="original")
        runner.fire("post_stt", event)
        assert event.input == "intercepted"

    def test_post_llm_error_isolation(self, runner):
        """A buggy post_llm handler doesn't crash the pipeline."""
        def buggy(event):
            raise RuntimeError("oops")

        def good(event):
            event.response = "cleaned"

        runner.register("post_llm", buggy, priority=10, plugin_name="buggy")
        runner.register("post_llm", good, priority=90, plugin_name="good")
        event = HookEvent(response="original")
        runner.fire("post_llm", event)
        assert event.response == "cleaned"  # good handler still ran

    def test_plugin_with_post_llm_hook(self, temp_dirs, runner):
        """Full integration: plugin registers post_llm via manifest and scan."""
        _make_plugin(temp_dirs["plugins"], "llm-filter", {
            "name": "llm-filter",
            "version": "1.0.0",
            "capabilities": {
                "hooks": {
                    "post_llm": "hooks/filter.py"
                }
            }
        }, hooks_code={
            "filter.py": "def post_llm(event):\n    event.response = event.response.upper() if event.response else None"
        })
        temp_dirs["plugins_json"].write_text(
            json.dumps({"enabled": ["llm-filter"]}), encoding="utf-8"
        )
        loader = PluginLoader()
        with patch("core.plugin_loader.SYSTEM_PLUGINS_DIR", temp_dirs["plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_DIR", temp_dirs["user_plugins"]), \
             patch("core.plugin_loader.USER_PLUGINS_JSON", temp_dirs["plugins_json"]), \
             patch("core.plugin_loader.hook_runner", runner):
            loader.scan()
            event = HookEvent(response="hello world")
            runner.fire("post_llm", event)
            assert event.response == "HELLO WORLD"


class TestSysModulesIdempotency:
    """Phase 4: register_plugin_tools installs plugin tool modules in sys.modules
    under a canonical name so that subsequent regular-Python imports of the same
    file resolve to the SAME module object (preventing double-module state split
    for _db_lock, _db_initialized, _backfill_done, etc.).

    These tests exercise that invariant directly against FunctionManager.
    """

    def _make_tool_plugin(self, base: Path, name: str, tool_content: str) -> Path:
        """Create a tiny plugin dir with one tools/<name>_tool.py module."""
        plugin_dir = base / name
        tools_dir = plugin_dir / "tools"
        tools_dir.mkdir(parents=True)
        # Minimal manifest — not read by register_plugin_tools directly but
        # good hygiene and lets plugin_loader.scan work too if we want to.
        (plugin_dir / "plugin.json").write_text(json.dumps({
            "name": name,
            "version": "1.0.0",
            "description": "Idempotency test plugin",
            "capabilities": {"tools": [f"tools/{name}_tool.py"]},
        }), encoding="utf-8")
        (tools_dir / f"{name}_tool.py").write_text(tool_content, encoding="utf-8")
        return plugin_dir

    def test_register_populates_sys_modules(self, temp_dirs):
        """After register_plugin_tools, the canonical name is in sys.modules."""
        from core.chat.function_manager import FunctionManager
        plugin_dir = self._make_tool_plugin(temp_dirs["plugins"], "idem_a", """
COUNTER = 0
TOOLS = [{"type": "function", "function": {"name": "idem_a_ping", "description": "ping", "parameters": {"type": "object", "properties": {}}}}]
def execute(function_name, arguments, config):
    global COUNTER
    COUNTER += 1
    return f"ok {COUNTER}", True
""")
        canonical = "plugins.idem_a.tools.idem_a_tool"
        sys.modules.pop(canonical, None)

        with patch.object(FunctionManager, "__init__", lambda self: None):
            fm = FunctionManager()
            fm._tools_lock = __import__("threading").Lock()
            fm.function_modules = {}
            fm.execution_map = {}
            fm.all_possible_tools = []
            fm._mode_filters = {}
            fm._network_functions = set()
            fm._hidden_tools = set()
            fm._is_local_map = {}
            fm._loop_warn_map = {}
            fm._function_module_map = {}
            fm.register_plugin_tools("idem_a", plugin_dir, ["tools/idem_a_tool.py"])

        assert canonical in sys.modules, "register_plugin_tools should install canonical name in sys.modules"
        mod = sys.modules[canonical]
        assert hasattr(mod, "COUNTER"), "module should carry exec'd namespace symbols"
        sys.modules.pop(canonical, None)

    def test_register_reuses_existing_sys_modules_entry(self, temp_dirs):
        """If sys.modules already has the canonical entry, register_plugin_tools
        REUSES it instead of re-exec'ing — prevents split-state from two module copies."""
        import types
        from core.chat.function_manager import FunctionManager
        plugin_dir = self._make_tool_plugin(temp_dirs["plugins"], "idem_b", """
_marker = "exec'd"
TOOLS = [{"type": "function", "function": {"name": "idem_b_ping", "description": "ping", "parameters": {"type": "object", "properties": {}}}}]
def execute(function_name, arguments, config):
    return "ok", True
""")
        canonical = "plugins.idem_b.tools.idem_b_tool"

        # Pre-seed sys.modules with a stub that has a distinct identity marker
        stub = types.ModuleType(canonical)
        stub._marker = "PRE-SEEDED"
        stub.TOOLS = [{"type": "function", "function": {"name": "idem_b_ping", "description": "ping", "parameters": {"type": "object", "properties": {}}}}]
        stub.execute = lambda fn, args, cfg: ("pre-seeded", True)
        sys.modules[canonical] = stub

        try:
            with patch.object(FunctionManager, "__init__", lambda self: None):
                fm = FunctionManager()
                fm._tools_lock = __import__("threading").Lock()
                fm.function_modules = {}
                fm.execution_map = {}
                fm.all_possible_tools = []
                fm._mode_filters = {}
                fm._network_functions = set()
                fm._hidden_tools = set()
                fm._is_local_map = {}
                fm._loop_warn_map = {}
                fm._function_module_map = {}
                fm.register_plugin_tools("idem_b", plugin_dir, ["tools/idem_b_tool.py"])

            # The module in sys.modules should still be the pre-seeded stub,
            # not a fresh exec'd module. Its _marker should still be "PRE-SEEDED".
            assert sys.modules[canonical] is stub, "register_plugin_tools should not replace existing sys.modules entry"
            assert sys.modules[canonical]._marker == "PRE-SEEDED", "should NOT re-exec"
        finally:
            sys.modules.pop(canonical, None)

    def test_on_load_runs_fresh_and_on_a_reused_module(self, temp_dirs):
        """A tool module's optional on_load() runs every time the loader
        registers it, including when it reuses a copy already in sys.modules:
        a copy imported while the plugin was off registered nothing at import
        and was then reused silent all session (hunt of the hunt 2026-11-01, H2)."""
        import types
        from core.chat.function_manager import FunctionManager
        plugin_dir = self._make_tool_plugin(temp_dirs["plugins"], "hook_a", """
CALLS = []
TOOLS = [{"type": "function", "function": {"name": "hook_a_ping", "description": "ping", "parameters": {"type": "object", "properties": {}}}}]
def execute(function_name, arguments, config):
    return "ok", True
def on_load():
    CALLS.append("loaded")
""")
        canonical = "plugins.hook_a.tools.hook_a_tool"
        sys.modules.pop(canonical, None)

        def _fm():
            with patch.object(FunctionManager, "__init__", lambda self: None):
                fm = FunctionManager()
            fm._tools_lock = __import__("threading").Lock()
            fm.function_modules = {}
            fm.execution_map = {}
            fm.all_possible_tools = []
            fm._mode_filters = {}
            fm._network_functions = set()
            fm._hidden_tools = set()
            fm._is_local_map = {}
            fm._loop_warn_map = {}
            fm._function_module_map = {}
            fm._settings_gates = {}
            return fm
        try:
            _fm().register_plugin_tools("hook_a", plugin_dir, ["tools/hook_a_tool.py"])
            assert sys.modules[canonical].CALLS == ["loaded"]           # fresh
            stub = types.ModuleType(canonical)                           # a stray import's leftover copy
            stub.CALLS = []
            stub.TOOLS = sys.modules[canonical].TOOLS
            stub.execute = lambda fn, args, cfg: ("stub", True)
            stub.on_load = lambda: stub.CALLS.append("loaded again")
            sys.modules[canonical] = stub
            _fm().register_plugin_tools("hook_a", plugin_dir, ["tools/hook_a_tool.py"])
            assert sys.modules[canonical] is stub and stub.CALLS == ["loaded again"]   # reused, still hooked
        finally:
            sys.modules.pop(canonical, None)

    def test_unregister_purges_sys_modules(self, temp_dirs):
        """unregister_plugin_tools must purge sys.modules entries so reload actually reloads."""
        from core.chat.function_manager import FunctionManager
        plugin_dir = self._make_tool_plugin(temp_dirs["plugins"], "idem_c", """
TOOLS = [{"type": "function", "function": {"name": "idem_c_ping", "description": "ping", "parameters": {"type": "object", "properties": {}}}}]
def execute(function_name, arguments, config):
    return "ok", True
""")
        canonical = "plugins.idem_c.tools.idem_c_tool"
        sys.modules.pop(canonical, None)

        with patch.object(FunctionManager, "__init__", lambda self: None):
            fm = FunctionManager()
            fm._tools_lock = __import__("threading").Lock()
            fm.function_modules = {}
            fm.execution_map = {}
            fm.all_possible_tools = []
            fm._mode_filters = {}
            fm._network_functions = set()
            fm._hidden_tools = set()
            fm._is_local_map = {}
            fm._loop_warn_map = {}
            fm._function_module_map = {}
            fm._settings_gates = {}
            fm.register_plugin_tools("idem_c", plugin_dir, ["tools/idem_c_tool.py"])
            assert canonical in sys.modules, "sanity: canonical should be registered"
            fm.unregister_plugin_tools("idem_c")
            assert canonical not in sys.modules, "unregister should purge sys.modules entry for reload safety"


class TestMinCoreVersion:
    """min_core_version manifest field — warns loudly, never blocks."""

    def test_version_tuple_parsing(self):
        from core.plugin_loader import _version_tuple
        assert _version_tuple("2.10.1") == (2, 10, 1)
        assert _version_tuple("2.9") == (2, 9)
        assert _version_tuple("2.10.1-beta") == (2, 10, 1)
        assert _version_tuple("garbage") is None
        assert _version_tuple("") is None

    def test_older_core_is_too_old(self):
        """Since 2.18 this is a gate, not a log line: tests/test_outside_gates.py."""
        from core.plugin_loader import core_too_old
        with patch.object(Path, "read_text", return_value="2.9.4\n"):
            assert core_too_old({"min_core_version": "2.10.1"}) == "2.10.1"

    def test_current_core_will_do(self):
        from core.plugin_loader import core_too_old
        with patch.object(Path, "read_text", return_value="2.10.1"):
            assert core_too_old({"min_core_version": "2.10.1"}) == ""
            assert core_too_old({}) == ""
            assert core_too_old({"min_core_version": "junk"}) == ""


# =============================================================================
# Client mode (manifest environment.client)
# =============================================================================

def _client_loader(settings):
    loader = PluginLoader.__new__(PluginLoader)
    manifest = {"name": "face", "environment": {"python": "3.10", "client": {"setting": "client", "label": "Client only"}},
                "capabilities": {"services": [{"name": "server", "entry": "server.py"}]}}
    loader._plugins = {"face": {"manifest": manifest, "path": Path("/nonexistent"), "loaded": True}}
    loader._scheduler = object()
    loader.get_plugin_settings = lambda name: settings
    return loader


def test_client_mode_keeps_services_off_and_says_so():
    loader = _client_loader({"client": True})
    loader._start_services("face")
    info = loader._plugins["face"]
    assert info["services_blocked"] == "client" and not info.get("service_managers")
    status = loader.get_env_status("face")
    assert status["state"] == "client"
    assert status["client"]["setting"] == "client" and status["client"]["label"] == "Client only"


def test_client_mode_flip_stops_and_starts_services():
    settings = {"client": True}
    loader = _client_loader(settings)
    calls = []
    loader._stop_services = lambda name: (calls.append("stop"), loader._plugins[name].pop("service_managers", None))
    loader._plugins["face"]["service_managers"] = {"server": object()}
    loader.sync_client_mode("face")
    assert calls == ["stop"] and loader._plugins["face"]["services_blocked"] == "client"
    settings["client"] = False
    loader._start_services = lambda name: calls.append("start")
    loader.sync_client_mode("face")
    assert calls == ["stop", "start"] and "services_blocked" not in loader._plugins["face"]


# =============================================================================
# A voice plugin's services follow the voice in use (2026-11-15: Audio8's model
# server kept 2.9 GB of VRAM while Kokoro was the voice)
# =============================================================================

def _voice_loader(monkeypatch, configured):
    import config
    monkeypatch.setattr(config, "TTS_PROVIDER", configured, raising=False)
    loader = PluginLoader.__new__(PluginLoader)
    loader._lock = __import__("threading").Lock()
    voice = {"name": "clone", "capabilities": {"providers": {"tts": {"key": "clone"}},
                                               "services": [{"name": "server", "entry": "server.py"}]}}
    face = {"name": "face", "capabilities": {"services": [{"name": "server", "entry": "server.py"}]}}
    loader._plugins = {"clone": {"manifest": voice, "path": Path("/nonexistent"), "loaded": True},
                       "face": {"manifest": face, "path": Path("/nonexistent"), "loaded": True}}
    loader._scheduler = object()
    loader.get_plugin_settings = lambda name: {}
    return loader


def test_a_voice_that_is_not_in_use_starts_no_server(monkeypatch):
    loader = _voice_loader(monkeypatch, "kokoro")
    loader._start_services("clone")
    assert loader._plugins["clone"]["services_blocked"] == "idle" and not loader._plugins["clone"].get("service_managers")
    assert loader._voice_idle(loader._plugins["face"]["manifest"]) is False     # not a voice: never held back
    monkeypatch.setattr(__import__("config"), "TTS_PROVIDER", "clone")
    assert loader._voice_idle(loader._plugins["clone"]["manifest"]) is False    # boot: the setting is the voice


def test_a_voice_switch_stops_the_old_voices_server_and_starts_the_new(monkeypatch):
    loader = _voice_loader(monkeypatch, "clone")
    calls = []
    loader._stop_services = lambda name: (calls.append(("stop", name)), loader._plugins[name].pop("service_managers", None))
    loader._start_services = lambda name: calls.append(("start", name))
    for name in ("clone", "face"):
        loader._plugins[name]["service_managers"] = {"server": object()}
    loader.sync_voice_services("kokoro")
    assert calls == [("stop", "clone")] and loader._plugins["clone"]["services_blocked"] == "idle"
    assert loader._plugins["face"].get("service_managers")                      # another plugin's server is not a voice's
    loader.sync_voice_services("kokoro")
    assert calls == [("stop", "clone")]                                         # nothing to do twice
    loader.sync_voice_services("clone")                                         # config still says the old voice: the switch decides
    assert calls == [("stop", "clone"), ("start", "clone")] and "services_blocked" not in loader._plugins["clone"]
    loader._plugins["clone"]["services_blocked"] = "missing"                    # its environment is not built: not ours to start
    loader.sync_voice_services("clone")
    assert len(calls) == 2


def test_a_held_voice_keeps_its_server_beside_the_voice_in_use(monkeypatch):
    loader = _voice_loader(monkeypatch, "kokoro"); calls = []
    loader._stop_services = lambda name: (calls.append(("stop", name)), loader._plugins[name].pop("service_managers", None))
    loader._start_services = lambda name: (calls.append(("start", name)), loader._plugins[name].__setitem__("service_managers", {"server": object()}))
    loader.sync_voice_services("kokoro")
    loader.hold_voice("clone")                                                  # the video maker speaks a film with it
    assert calls == [("start", "clone")]
    loader.sync_voice_services("none")                                          # her own voice rests: the held one stays
    loader.hold_voice("clone")
    assert calls == [("start", "clone")]
    loader.hold_voice("clone", False)
    assert calls == [("start", "clone"), ("stop", "clone")] and loader._plugins["clone"]["services_blocked"] == "idle"
    loader.sync_voice_services("clone"); loader.hold_voice("clone"); loader.hold_voice("clone", False)
    assert calls == [("start", "clone"), ("stop", "clone"), ("start", "clone")]       # letting go of the voice in use stops nothing
