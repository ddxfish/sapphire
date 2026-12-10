"""Shared pytest fixtures for Sapphire tests."""
import sys
import json
from pathlib import Path

# Add project root to path BEFORE any other imports
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Pre-register dynamic plugin scopes BEFORE test collection imports any test module.
# Real plugin_loader.scan() doesn't run during pytest, so we fake the scopes that
# plugins would register. This lets test modules do
# `from core.chat.function_manager import scope_memory` and have the import resolve
# via the module's __getattr__ shim.
#
# After Phase 4: all 9 dynamic scopes (memory/goal/knowledge/people come from the
# memory plugin manifest; email/bitcoin/gcal/telegram/discord come from their
# respective plugin manifests) need pre-registration. Only `rag` and `private` remain
# hardcoded in function_manager.py's module-level declaration.
try:
    from core.chat.function_manager import register_plugin_scope
    _TEST_PLUGIN_SCOPES = (
        'memory', 'goal', 'knowledge', 'people',
        'email', 'bitcoin', 'gcal', 'telegram', 'discord', 'social',
    )
    for _scope_key in _TEST_PLUGIN_SCOPES:
        register_plugin_scope(_scope_key, plugin_name='pytest-conftest')
except Exception as _e:
    # Don't crash collection if function_manager can't be imported — let
    # individual tests surface the real error.
    import warnings
    warnings.warn(f"conftest scope pre-registration failed: {_e}")

import pytest


# ─── Destructive-git safety net (2026-07-09) ─────────────────────────────────
# integrity._repair_git runs `git checkout HEAD -- <file>` — reverting a file to
# HEAD, which silently eats uncommitted local edits. That is exactly the
# 2026-07-05 incident (a test reached repair() on a dev tree and reverted staged
# work mid-session). This net replaces it with a LOUD RuntimeError for the whole
# suite, so no test — present or future — can `git checkout` the working tree.
# The one test that legitimately exercises repair's git path stubs _repair_git
# itself, which overrides this. Makes the suite structurally safe with uncommitted
# work, not merely safe because each test happens to be careful.
#
# (updater is NOT wrapped here: it defers pulls to boot-time apply_pending_update
# and every test stubs _run_git for tree-mutating ops, so it's hermetic already —
# and a source-inspection test reads _run_git's source, which a wrapper would break.)
@pytest.fixture(autouse=True)
def _no_destructive_git(monkeypatch):
    def _blocked_repair(rel):
        raise RuntimeError(
            f"BLOCKED: real integrity._repair_git({rel!r}) during a test — would "
            "`git checkout` the working tree. Stub _repair_git in your test.")
    try:
        import core.integrity as _integ
        monkeypatch.setattr(_integ, "_repair_git", _blocked_repair, raising=False)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _no_real_metrics_db(tmp_path, monkeypatch):
    """Vaulted chats Phase 3: vault_chat's full-scrub (and metrics tests)
    reach core.metrics — redirect its DB_PATH so no test can UPDATE the dev
    box's real user/metrics/token_usage.db."""
    try:
        import core.metrics as _m
        _p = tmp_path / "metrics" / "token_usage.db"
        _p.parent.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(_m, "DB_PATH", _p)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _no_real_git_lock_sweep(monkeypatch):
    """core.updater clears a stale .git/index.lock on entry: never the dev
    repo's from a test."""
    try:
        import core.updater as _u
        monkeypatch.setattr(_u, "_clear_stale_index_lock", lambda *a, **k: None)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _no_real_idle_clock(tmp_path, monkeypatch):
    """core.idle keeps the person's app-wide clock in user/idle.json; every
    history test that lands a user row would move the dev box's real one."""
    try:
        import core.idle as _i
        monkeypatch.setattr(_i, "HW_FILE", tmp_path / "idle.json")
        monkeypatch.setattr(_i, "_hw", {})
        monkeypatch.setattr(_i, "_hw_loaded", set())
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _no_stale_sealed_rows_probe():
    """Vault hunt G3 (2026-08-15): ChatSessionManager registers a global
    sealed-rows probe with prompt_vault at construction. Hermetic managers
    built on tmp dirs leak that probe across test files — a later REAL
    chat_data_key() mint then probes a dead DB and refuses. Reset around
    every test; a test's own manager re-registers when it constructs."""
    def _reset():
        try:
            from core import prompt_vault as _pv
            _pv.set_sealed_rows_probe(None)
        except Exception:
            pass
        try:        # the bus asks EVERY live chat store "is this chat hidden": an earlier test's is not this test's
            from core import event_bus as _bus
            _bus.set_hidden_chat_probe(None)
        except Exception:
            pass
    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _days_keeper_off_unless_said(monkeypatch):
    """With no day keeper registered, the daily compact asks the plugin loader
    whether the plugin that keeps days is switched on (core/chat/compress.py,
    keeps_days). The loader is one object for the whole run: a test that
    scanned the real plugins turned every later compact test's "the palace is
    off" into "it is reloading", and their old days stayed in the chat. Off,
    unless a test says otherwise."""
    try:
        from core.chat import compress as _c
        monkeypatch.setattr(_c, "_keeper_switched_on", lambda: False)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _no_real_vault_seal(monkeypatch):
    """Vaulted chats (Phase 1, 2026-08-14): the dev box usually has a REAL
    locked prompt vault, which would flip core.chat.history._vault_sealed()
    True for every test — hiding private chats from store tests on this
    machine but not in CI (no vault file). Pin the baseline to 'no vault'
    so the suite is environment-independent; sealed-state tests monkeypatch
    _vault_sealed (or prompt_vault.vault_status for route gates) explicitly."""
    try:
        import core.chat.history as _hist
        monkeypatch.setattr(_hist, "_vault_sealed", lambda: False)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _core_local_voice_engines(monkeypatch):
    """The voice-privacy gate reads the LIVE TTS/STT_PROVIDER, and a plugin's
    engine (unregistered under pytest) reads as cloud. On a dev box running
    Audio8 or Piper every test that drives a voice turn with a mock chat was
    refused ("voice turns disabled") - nine failures that were this machine's
    settings, not the code (2026-11-13). Pin the baseline to the core local
    engines; a test about another engine sets its own."""
    try:
        import config as _config
        monkeypatch.setattr(_config, "TTS_PROVIDER", "kokoro", raising=False)
        monkeypatch.setattr(_config, "STT_PROVIDER", "faster_whisper", raising=False)
    except Exception:
        pass


# _hermetic_notify (the notification center's tmp store) lives in the REPO ROOT
# conftest.py so core/plugins/*/tests get it too.


@pytest.fixture(autouse=True)
def _fresh_inbox(monkeypatch):
    """The per-chat inbox (core/chat/inbox.py, 2026-10-06) is module state
    with drainer threads: every test starts with it empty and leaves nothing
    waiting for the next one, and its clocks are short so a requeue costs
    milliseconds, not seconds."""
    try:
        from core.chat import inbox
    except Exception:
        yield
        return
    inbox.shutdown('test start')
    inbox._chats.clear()
    monkeypatch.setattr(inbox, 'SWEEP_S', 0.05)
    monkeypatch.setattr(inbox, 'BACKOFF_MIN', 0.005)
    monkeypatch.setattr(inbox, 'BACKOFF_MAX', 0.05)
    yield
    inbox.shutdown('test over')
    inbox._chats.clear()


@pytest.fixture(autouse=True)
def _agents_store_in_memory(monkeypatch):
    """The agent engine's rows live in user/plugin_state/agents.json. A test
    that builds a bare AgentManager must never write there (one did, 2026-10-06,
    and wiped the real rows). Every test gets a dict-backed store instead."""
    try:
        from core.agents import engine
    except Exception:
        yield
        return
    from types import SimpleNamespace
    store = {}
    monkeypatch.setattr(engine, '_store', lambda: SimpleNamespace(
        get=lambda k, d=None: store.get(k, d), save=lambda k, v: store.__setitem__(k, v)))
    # the one-time migration out of the Agents plugin's namespace must never
    # read (or empty) the REAL legacy file from a test either
    legacy = {}
    monkeypatch.setattr(engine, '_legacy_store', lambda: SimpleNamespace(
        get=lambda k, d=None: legacy.get(k, d), save=lambda k, v: legacy.__setitem__(k, v)))
    yield


# ─── Thread leak guard ────────────────────────────────────────────────────────
# Default every threading.Thread created during tests to daemon=True. Some
# concurrency tests (SQLite write stress in test_220_regression, scope-bleed
# 10-thread CRUD tests) occasionally deadlock under contention. With non-
# daemon threads the stuck thread blocks interpreter shutdown, leaving the
# pytest process alive forever — and under `conda run -n sapphire pytest …`
# the wrapper also hangs, accumulating stuck shells that Krem has been
# reporting for months.
#
# Tests that explicitly want non-daemon threads can still pass `daemon=False`.
import threading as _threading
_orig_thread_init = _threading.Thread.__init__
def _daemon_default_thread_init(self, *args, **kwargs):
    kwargs.setdefault('daemon', True)
    _orig_thread_init(self, *args, **kwargs)
_threading.Thread.__init__ = _daemon_default_thread_init


@pytest.fixture
def settings_defaults():
    """Minimal settings defaults for testing."""
    return {
        "identity": {
            "DEFAULT_USERNAME": "TestUser"
        },
        "features": {},
        "llm": {
            "LLM_MAX_HISTORY": 10,
            "CONTEXT_LIMIT": 4000,
            "LLM_PRIMARY": {
                "base_url": "http://test:1234",
                "enabled": True
            }
        },
        "wakeword": {
            "RECORDER_PREFERRED_DEVICES": ["default"],
            "RECORDER_PREFERRED_DEVICES_LINUX": ["pipewire", "pulse", "default"],
            "RECORDER_PREFERRED_DEVICES_WINDOWS": ["default", "speakers"]
        }
    }


@pytest.fixture
def settings_defaults_file(tmp_path, settings_defaults):
    """Create a temporary settings_defaults.json file."""
    core_dir = tmp_path / "core"
    core_dir.mkdir()
    defaults_file = core_dir / "settings_defaults.json"
    defaults_file.write_text(json.dumps(settings_defaults), encoding='utf-8')
    return defaults_file


@pytest.fixture
def user_settings_file(tmp_path):
    """Create a temporary user settings.json file."""
    user_dir = tmp_path / "user"
    user_dir.mkdir()
    settings_file = user_dir / "settings.json"
    settings_file.write_text('{}', encoding='utf-8')
    return settings_file


@pytest.fixture
def sample_messages():
    """Sample conversation messages for history tests."""
    return [
        {"role": "user", "content": "Hello", "timestamp": "2025-01-01T10:00:00"},
        {"role": "assistant", "content": "Hi there!", "timestamp": "2025-01-01T10:00:01"},
        {"role": "user", "content": "How are you?", "timestamp": "2025-01-01T10:00:02"},
        {"role": "assistant", "content": "I'm doing well!", "timestamp": "2025-01-01T10:00:03"},
    ]


@pytest.fixture
def sample_tool_messages():
    """Messages with tool calls for history tests."""
    return [
        {"role": "user", "content": "Search for cats", "timestamp": "2025-01-01T11:00:00"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call_123", "type": "function", "function": {"name": "web_search", "arguments": '{"query": "cats"}'}}],
            "timestamp": "2025-01-01T11:00:01"
        },
        {
            "role": "tool",
            "tool_call_id": "call_123",
            "name": "web_search",
            "content": "Found 10 results about cats",
            "timestamp": "2025-01-01T11:00:02"
        },
        {"role": "assistant", "content": "I found info about cats!", "timestamp": "2025-01-01T11:00:03"},
    ]


@pytest.fixture
def prompts_dir(tmp_path):
    """Create a temporary prompts directory with sample files."""
    prompts_path = tmp_path / "user" / "prompts"
    prompts_path.mkdir(parents=True)
    
    # Create sample prompt files
    pieces = {
        "components": {
            "character": {"default": "You are a helpful AI assistant."},
            "goals": {"helpful": "Be helpful and informative."},
            "location": {},
            "relationship": {},
            "format": {},
            "scenario": {},
            "extras": {},
            "emotions": {}
        },
        "scenario_presets": {}
    }
    (prompts_path / "prompt_pieces.json").write_text(
        json.dumps(pieces), encoding='utf-8'
    )
    
    monoliths = {
        "_comment": "Test monoliths",
        "default": "You are a helpful AI assistant named Sapphire."
    }
    (prompts_path / "prompt_monoliths.json").write_text(
        json.dumps(monoliths), encoding='utf-8'
    )
    
    spices = {
        "_comment": "Test spices",
        "humor": ["Be witty", "Use puns"]
    }
    (prompts_path / "prompt_spices.json").write_text(
        json.dumps(spices), encoding='utf-8'
    )
    
    return prompts_path


@pytest.fixture
def unicode_content():
    """Sample unicode content for encoding tests."""
    return {
        "japanese": "日本語テスト",
        "chinese": "中文测试",
        "korean": "한국어 테스트",
        "emoji": "Hello 👋 World 🌍",
        "mixed": "Test テスト 测试 🎉"
    }


@pytest.fixture
def mock_bcrypt_hash():
    """A valid bcrypt hash for testing (password: 'testpass')."""
    return '$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/X4.kPQCHLxNKUQIMe'

# =============================================================================
# PHASE 0 FIXTURES (2026-04-18)
# Shared scaffolding for route integration, plugin lifecycle, agent system,
# and data-path tests. See tmp/coverage-test-plan.md for context.
# =============================================================================


@pytest.fixture
def client(tmp_path, monkeypatch):
    """FastAPI TestClient with auth bypassed.

    Yields (client, csrf_token). state-changing routes need the CSRF header
    even though auth is bypassed — use client.post(url, headers={'X-CSRF-Token': csrf}).

    IMPORTANT: This mounts the real app with its real middleware stack. Tests
    should use `mock_system` fixture if they need a controllable system singleton.
    """
    from fastapi.testclient import TestClient
    from core.api_fastapi import app
    from core.auth import require_login

    # Override auth dependency for test client
    def _no_auth():
        return {"logged_in": True}

    app.dependency_overrides[require_login] = _no_auth
    try:
        c = TestClient(app)
        csrf_token = "test-csrf-token"
        yield c, csrf_token
    finally:
        app.dependency_overrides.pop(require_login, None)


@pytest.fixture
def temp_user_dir(tmp_path, monkeypatch):
    """tmp_path-backed user/ dir with webui/plugins/, plugin_state/, webui/plugins.json scaffolded.

    Monkeypatches every USER_* path constant across core.plugin_loader and
    core.routes.plugins so tests write to an isolated FS, not the real user/ dir.

    Returns the `user` directory Path. Subdirs: `user/webui/plugins/`,
    `user/plugin_state/`, `user/plugins/`. plugins.json seeded empty.
    """
    user = tmp_path / "user"
    webui = user / "webui"
    webui_plugins = webui / "plugins"
    plugin_state = user / "plugin_state"
    user_plugins = user / "plugins"
    for d in (user, webui, webui_plugins, plugin_state, user_plugins):
        d.mkdir(parents=True, exist_ok=True)

    plugins_json = webui / "plugins.json"
    plugins_json.write_text('{"enabled": [], "disabled": []}', encoding='utf-8')

    # Monkeypatch every module-level path constant we can reach
    import core.plugin_loader as pl
    import core.routes.plugins as rp_plugins
    monkeypatch.setattr(pl, "USER_PLUGINS_JSON", plugins_json, raising=False)
    monkeypatch.setattr(pl, "USER_PLUGINS_DIR", user_plugins, raising=False)
    monkeypatch.setattr(rp_plugins, "USER_PLUGINS_JSON", plugins_json, raising=False)
    monkeypatch.setattr(rp_plugins, "USER_WEBUI_DIR", webui, raising=False)
    monkeypatch.setattr(rp_plugins, "USER_PLUGIN_SETTINGS_DIR", webui_plugins, raising=False)

    return user


@pytest.fixture
def mock_system(monkeypatch):
    """Stub VoiceChatSystem wired into core.api_fastapi via set_system().

    Exposes commonly-needed sub-objects as MagicMocks:
      mock_system.llm_chat.function_manager
      mock_system.llm_chat.session_manager
      mock_system.agent_manager
      mock_system.tts
      mock_system.history

    Route tests can assign behavior: e.g. `mock_system.llm_chat.session_manager.get_active_chat_name.return_value = 'trinity'`.
    Auto-clears on teardown.
    """
    from unittest.mock import MagicMock
    import core.api_fastapi as apifa

    sys_mock = MagicMock()
    sys_mock.llm_chat = MagicMock()
    sys_mock.llm_chat.function_manager = MagicMock()
    sys_mock.llm_chat.session_manager = MagicMock()
    sys_mock.agent_manager = MagicMock()
    sys_mock.tts = MagicMock()
    sys_mock.history = MagicMock()

    # Prior set_system value to restore on teardown
    old = getattr(apifa, "_system", None) or getattr(apifa, "system", None)
    apifa.set_system(sys_mock) if hasattr(apifa, "set_system") else monkeypatch.setattr(apifa, "_system", sys_mock, raising=False)
    try:
        yield sys_mock
    finally:
        # Restore ALWAYS — including back to None. The old `if old is not
        # None` guard left the MagicMock installed for the REST OF THE
        # SUITE once the first mock_system test ran; every later
        # get_system() caller (the P3 vault gates in game-room, notably)
        # then saw truthy Mocks and mis-gated. Caught 2026-08-15.
        if hasattr(apifa, "set_system"):
            try:
                apifa.set_system(old)
            except Exception:
                pass


@pytest.fixture
def scope_snapshot():
    """Snapshot SCOPE_REGISTRY before test, restore full entries (incl. ContextVar identity) after.

    Matches the pattern proven in test_memory_plugin_integration.py — reload_plugin
    replaces ContextVars under the same key, so we must restore the ORIGINAL entry
    dicts, not just re-add missing keys.
    """
    from core.chat.function_manager import SCOPE_REGISTRY
    snapshot = dict(SCOPE_REGISTRY)
    yield snapshot
    # Restore every original entry (preserves ContextVar identity)
    for k, v in snapshot.items():
        SCOPE_REGISTRY[k] = v
    # Remove any keys added during the test
    for k in list(SCOPE_REGISTRY.keys()):
        if k not in snapshot:
            SCOPE_REGISTRY.pop(k, None)


@pytest.fixture
def event_bus_capture(monkeypatch):
    """Every event published during the test, in order, and still delivered.

        .events   [(type, data)]
        .full     [{'type', 'data', 'ephemeral', 'hidden', 'owner'}]: data copied
                  as it was at the publish, `hidden` when the bus dropped it
                  for naming a sealed chat, `owner` whose the bus says it is
                  (a person, acting.EVERYONE, or None: nobody was acting and
                  the site named no one)
        .types()  the type names

    It wraps EventBus.publish itself, where every publish ends whichever way a
    module got hold of it. (It used to replace the module-level function and the
    name `publish` in ten modules listed here: an event from any other module was
    never seen, and a publish with `ephemeral=` raised TypeError.) The tests that
    read the bus's replay ring read this now; the ring is gone (v3 rung 4-7).

    Usage:
        def test_something(event_bus_capture):
            # do something that should publish
            assert 'toolset_changed' in event_bus_capture.types()
    """
    import copy
    from core import event_bus
    from types import SimpleNamespace

    captured, full = [], []
    real = event_bus.EventBus.publish

    def _capturing_publish(self, event_type, data=None, ephemeral=False, owner=event_bus._UNSET):
        captured.append((event_type, data))
        try:
            kept = copy.deepcopy(data)
        except Exception:
            kept = data
        whose = event_bus.whose(event_type, owner, count=False)
        full.append({'type': event_type, 'data': kept, 'ephemeral': bool(ephemeral),
                     'hidden': event_bus._names_hidden_chat(data, event_type, whose), 'owner': whose})
        return real(self, event_type, data, ephemeral=ephemeral, owner=owner)

    monkeypatch.setattr(event_bus.EventBus, 'publish', _capturing_publish)

    yield SimpleNamespace(events=captured, full=full, types=lambda: [t for t, _ in captured])


@pytest.fixture
def two_people():
    """Alice and Bob in one process, each with a chat called `default`.

        with two_people.alice():
            perception.deposit('default', text='her camera')
        with two_people.bob():
            assert perception.take('default') is None

    A block runs as that person through `acting.as_`, the same door every real
    turn uses. Rung 4 keys each in-memory table by person; until a table is,
    its test in tests/test_two_people.py is an expected failure. The ids are
    plain strings: nothing here is saved, and a table must not care what a
    person's id looks like."""
    from core import acting
    from types import SimpleNamespace
    return SimpleNamespace(alice=lambda door='test': acting.as_('alice', door),
                           bob=lambda door='test': acting.as_('bob', door))


@pytest.fixture
def fake_popen(monkeypatch):
    """Drop-in replacement for subprocess.Popen returning a configurable fake proc.

    Default: returncode=0, stdout='{"result":"ok","session_id":"test-session"}', stderr=''.
    Customize via fake_popen.returncode / .stdout / .stderr / .communicate_raises before
    the code under test invokes Popen.

    The returned object tracks .terminate / .kill / .wait / killpg calls via .calls dict.
    """
    import subprocess
    from types import SimpleNamespace

    state = SimpleNamespace(
        returncode=0,
        stdout='{"result":"ok","session_id":"test-session"}',
        stderr='',
        communicate_raises=None,
        pid=12345,
        calls={"terminate": 0, "kill": 0, "wait": 0, "killpg": 0},
    )

    class _FakeProc:
        def __init__(self, args, **kwargs):
            self.args = args
            self.pid = state.pid
            self.returncode = None
            self._alive = True

        def communicate(self, timeout=None):
            if state.communicate_raises:
                raise state.communicate_raises
            self._alive = False
            self.returncode = state.returncode
            return (state.stdout, state.stderr)

        def poll(self):
            return self.returncode if not self._alive else None

        def terminate(self):
            state.calls["terminate"] += 1
            self._alive = False
            self.returncode = -15

        def kill(self):
            state.calls["kill"] += 1
            self._alive = False
            self.returncode = -9

        def wait(self, timeout=None):
            state.calls["wait"] += 1
            return self.returncode if self.returncode is not None else 0

    monkeypatch.setattr(subprocess, "Popen", _FakeProc)
    # os.killpg also tracked
    import os as _os
    orig_killpg = getattr(_os, "killpg", None)
    def _fake_killpg(pid, sig):
        state.calls["killpg"] += 1
    if orig_killpg:
        monkeypatch.setattr(_os, "killpg", _fake_killpg)

    return state


@pytest.fixture
def blocking_agent_cls():
    """core.agents.base.Agent subclass with a threading.Event gate, for
    deterministic engine tests. finish_with_result / finish_with_error /
    finish release it. Needs an engine; agent_world provides one."""
    from core.agents.base import Agent
    import threading

    class _BlockingAgent(Agent):
        def __init__(self, row, engine):
            super().__init__(row, engine)
            self._gate = threading.Event()
            self._queued_result = None
            self._queued_raise = None
            self.said = []

        def run(self, mission):
            ask = self.options.get('ask')
            if ask:
                got = self.ask(ask, timeout=float(self.options.get('ask_timeout', 5)))
                self.event('note', f'answer={got!r}')
            self._gate.wait(timeout=5)
            if self._queued_raise:
                raise self._queued_raise
            if self._queued_result is not None and not self.cancelled:
                self.report(self._queued_result)

        def say(self, text):
            self.said.append(text)
            return f'{self.name} took it', True

        def finish_with_result(self, result):
            self._queued_result = result
            self._gate.set()

        def finish_with_error(self, exc):
            self._queued_raise = exc
            self._gate.set()

        def finish(self):
            self._gate.set()

        def stop(self):
            super().stop()
            self._gate.set()               # a stopped agent does not sit out its gate

    return _BlockingAgent


@pytest.fixture
def agent_world(monkeypatch, blocking_agent_cls):
    """A fresh AgentManager with three fake kinds - `probe` (local, blocking
    agent), `cloudy` (cloud: true) and `flagless` (no cloud key = cloud) -
    a dict store, a fake session manager with a public 'desk' chat and a
    private 'vault' chat, the inbox recorded instead of run, and events
    recorded. Returns a namespace: mgr, store, content, chats, tells, events."""
    import threading
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from core.agents import registry, engine
    from core.chat import inbox

    registry._kinds.clear()
    registry._generation += 1
    base = {'module': 'probe.py', 'label': 'Probe', 'description': 'a test agent',
            'spawn_schema': [{'key': 'ask', 'type': 'string'}, {'key': 'ask_timeout', 'type': 'number'}],
            'names': ['Spark', 'Alpha']}
    registry.register_kind('probe', dict(base, cloud=False), 'probe-plugin')
    registry.register_kind('cloudy', dict(base, cloud=True, conversational=True), 'probe-plugin')
    registry.register_kind('flagless', {k: v for k, v in base.items()}, 'probe-plugin')
    registry.register_kind('talker', dict(base, cloud=False, conversational=True), 'probe-plugin')

    mod = SimpleNamespace(Agent=blocking_agent_cls)
    mgr = engine.AgentManager()
    monkeypatch.setattr(mgr, '_module', lambda spec: mod)
    store = {}
    monkeypatch.setattr(engine, '_store', lambda: SimpleNamespace(
        get=lambda k, d=None: store.get(k, d), save=lambda k, v: store.__setitem__(k, v)))
    chats = {'desk': {'private_chat': False}, 'other': {'private_chat': False}, 'vault': {'private_chat': True}}
    content = {}
    sm = SimpleNamespace(
        get_settings_for=lambda c: chats.get(c),
        read_chat_settings=lambda c: chats.get(c),
        is_chat_hidden=lambda c: False,
        plugin_data_get=lambda plugin, chat, key, default=None: content.get((chat, key), default),
        plugin_data_put=lambda plugin, chat, key, value: content.__setitem__((chat, key), value),
        make_agent_override=lambda chat, privacy_required=False: {'chat': chat, 'privacy_required': privacy_required},
        make_ephemeral_override=lambda task_settings=None, privacy_required=False: {'chat': None, 'privacy_required': privacy_required},
        _effective_chat_name=lambda: 'desk',
    )
    monkeypatch.setattr(engine, '_sm', lambda: sm)
    monkeypatch.setattr(engine, '_system', lambda: SimpleNamespace(
        llm_chat=SimpleNamespace(session_manager=sm, function_manager=MagicMock()), agent_manager=mgr))
    monkeypatch.setattr(engine, '_settings', lambda: {'max_concurrent': 3})
    monkeypatch.setattr(engine, '_plugin_info', lambda name: {'enabled': True, 'loaded': True})
    tells = []

    def _tell(chat, text, source, header_line='', coalesce=True, **kw):
        tells.append({'chat': chat, 'text': text, 'source': source, 'header': header_line, 'coalesce': coalesce})
        return 'ticket'
    monkeypatch.setattr(inbox, 'tell', _tell)
    events = []
    monkeypatch.setattr(engine, 'publish', lambda t, d=None, ephemeral=False: events.append((t, d or {}, ephemeral)))
    from core.chat import stream_brain
    monkeypatch.setattr(stream_brain, 'set_override', lambda ov: ov)
    monkeypatch.setattr(stream_brain, 'reset_override', lambda tok: None)

    def wait_for(pred, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if pred():
                return True
            time.sleep(0.01)
        return pred()
    import time
    yield SimpleNamespace(mgr=mgr, store=store, content=content, chats=chats, tells=tells, events=events,
                          wait_for=wait_for, sm=sm)
    mgr.shutdown(timeout=2)
    registry._kinds.clear()


@pytest.fixture
def a_provider_is_up(monkeypatch):
    """A task picks its provider when its context is BUILT, and on a fresh
    install "auto" means asking LM Studio on this machine whether it is up.
    Tests that run a task without caring which model answers passed only on a
    box with LM Studio open and a model loaded (found 2026-12-02, the day it
    was not). They say so with this fixture instead."""
    from unittest.mock import MagicMock
    from core.continuity.execution_context import ExecutionContext
    monkeypatch.setattr(ExecutionContext, '_resolve_provider', lambda self: ('test-provider', MagicMock(), ''))


@pytest.fixture
def palace_store(tmp_path, monkeypatch):
    """Mind Palace, the memory engine in core, on a temp file of its own with
    its library beside it and no embedder (full-text search answers). For a
    core test that needs a real memory store behind a real tool call.

    Gives (palace_tools, goal_tools, path of mind.db). The palace's own tests
    are in core/plugins/mindpalace/tests with their own fixtures."""
    from plugins.mindpalace.tools import palace_tools as pt, goal_tools, library

    class _NoEmbedder:
        provider_id = 'test:none'
        available = False

        def embed(self, texts, prefix=None):
            return None

    (tmp_path / 'memory').mkdir()
    db = tmp_path / 'memory' / 'mind.db'
    monkeypatch.setattr(pt, '_db_path', db, raising=False)
    monkeypatch.setattr(pt, '_get_embedder', lambda: _NoEmbedder(), raising=False)
    monkeypatch.setattr(library, '_db_path', None, raising=False)          # the library sits beside its palace
    monkeypatch.setattr(library, '_db_initialized', False, raising=False)
    monkeypatch.setattr(library, '_embedder', lambda: _NoEmbedder())
    monkeypatch.setattr(library, 'ensure_worker', lambda: None)
    monkeypatch.setattr(library, 'ensure_scan_async', lambda min_interval=0: False)
    pt._ensure_db()
    return pt, goal_tools, db
