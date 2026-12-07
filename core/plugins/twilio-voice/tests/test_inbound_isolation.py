"""B1 inbound-call isolation (2026-07-09).

_resolve_chat decides the chat + settings an inbound caller runs in. A stranger's
line is locked down BY DEFAULT: unset toolset -> 'none', unset scopes -> isolated
per-caller (never the owner's 'default'), and a non-ephemeral rule with no
chat_target REFUSES rather than dropping the caller into the owner's 'default'
chat. This guards the privacy fix for a public release where Sapphire answers
strangers — a silent regression here would re-expose the owner's tools + memory.
"""
import importlib.util
import types
from pathlib import Path
from unittest.mock import MagicMock

from core.chat.function_manager import scope_setting_keys


def _ensure_scopes():
    """Scopes register dynamically at app boot (or via tests/conftest for the core
    suite). For a standalone `pytest plugins/twilio-voice/tests/` run the registry
    is empty, so register the core Mind scopes. Idempotent — skipped if already set
    (e.g. during a full-suite run where tests/conftest already registered them)."""
    from core.chat.function_manager import register_plugin_scope
    if not scope_setting_keys():
        for _k in ("memory", "goal", "knowledge", "people"):
            register_plugin_scope(_k, plugin_name="pytest-twilio-b1")


_ensure_scopes()

_DAEMON = Path(__file__).resolve().parent.parent / "daemon.py"


def _load_daemon():
    spec = importlib.util.spec_from_file_location("twilio_daemon_undertest", _DAEMON)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


daemon = _load_daemon()


def _system(existing_chats=()):
    system = MagicMock()
    system.llm_chat.list_chats.return_value = [{"name": n} for n in existing_chats]
    system.llm_chat.session_manager.read_chat_settings.return_value = {}
    return system


def _capture_patch(system):
    """Record the settings patch written to the caller's ephemeral chat."""
    calls = {}

    def sncs(name, patch):
        calls["name"], calls["patch"] = name, patch
        return True

    system.llm_chat.session_manager.set_named_chat_settings.side_effect = sncs
    return calls


# ── ephemeral (per-caller) path — locked down by default ─────────────────────

def test_ephemeral_unset_toolset_defaults_to_none():
    system = _system()
    calls = _capture_patch(system)
    chat, ephemeral = daemon._resolve_chat(
        system, "acct1", "+15551234567", {"trigger_config": {"ephemeral": True}})
    assert ephemeral is True
    assert calls["patch"]["toolset"] == "none"           # not the 'all' create_chat inherits


def test_ephemeral_unset_scopes_isolated_never_default():
    system = _system()
    calls = _capture_patch(system)
    chat, _ = daemon._resolve_chat(
        system, "acct1", "+15551234567", {"trigger_config": {"ephemeral": True}})
    keys = scope_setting_keys()
    assert keys, "no scope keys registered — test would be vacuous"
    for sk in keys:
        assert calls["patch"][sk] == chat                # isolated to the caller's own chat
        assert calls["patch"][sk] != "default"           # never the owner's default scope


def test_ephemeral_rule_toolset_and_scope_honored():
    """Opt-in still works: a rule that DOES set toolset/scope is respected."""
    system = _system()
    calls = _capture_patch(system)
    daemon._resolve_chat(system, "acct1", "+15551234567", {
        "trigger_config": {"ephemeral": True},
        "toolset": "phone_helpers", "memory_scope": "shared_line"})  # canonical {key}_scope form
    assert calls["patch"]["toolset"] == "phone_helpers"
    assert calls["patch"]["memory_scope"] == "shared_line"


# ── the passphrase tool is not a toolset (2026-12-03) ────────────────────────
# "Allow elevation" used to make the bare tool name the chat's TOOLSET, which
# the one toolset rule reads as "no tools" (dead from 2026-09-18). The tool now
# rides on top of the rule's toolset for the call (_arm_key_tool, in _on_call):
# tests/test_key_tool.py runs that through the real rule. Here: _resolve_chat
# stamps the rule's toolset and nothing else, whatever the elevation fields say.

def test_elevation_fields_never_change_the_stamped_toolset():
    for toolset, want in (("none", "none"), ("phone_helpers", "phone_helpers"), ("", "none")):
        system = _system()
        calls = _capture_patch(system)
        daemon._resolve_chat(system, "acct1", "+15551234567", {
            "trigger_config": {"ephemeral": True, "allow_elevation": True,
                               "elevate_key": "alligator3"},
            "toolset": toolset})
        assert calls["patch"]["toolset"] == want


def test_every_call_starts_with_no_tool_left_over_from_the_last():
    """A per-caller chat is reused: a call that died armed or elevated heals here."""
    system = _system(existing_chats=("_phone_acct1_15551234567",))
    calls = _capture_patch(system)
    daemon._resolve_chat(system, "acct1", "+15551234567", {"trigger_config": {"ephemeral": True}})
    assert calls["patch"]["extra_tools"] == []
    assert calls["patch"]["twilio_hold"] is None


# ── call LLM timeout rides the ephemeral chat's settings (2026-07-16) ────────

def test_ephemeral_chat_gets_llm_timeout():
    """Plugin setting (default 20s with no loader) lands as llm_request_timeout
    so _select_provider builds the call's provider with a snappy read deadline."""
    system = _system()
    calls = _capture_patch(system)
    daemon._resolve_chat(system, "acct1", "+15551234567",
                         {"trigger_config": {"ephemeral": True}})
    assert calls["patch"]["llm_request_timeout"] == 20.0


def test_llm_timeout_zero_leaves_settings_alone(monkeypatch):
    monkeypatch.setattr(daemon, "_llm_timeout", lambda: 0.0)
    system = _system()
    calls = _capture_patch(system)
    daemon._resolve_chat(system, "acct1", "+15551234567",
                         {"trigger_config": {"ephemeral": True}})
    assert "llm_request_timeout" not in calls["patch"]


def test_ephemeral_setup_failure_refuses_not_default():
    system = _system()
    system.llm_chat.session_manager.set_named_chat_settings.side_effect = RuntimeError("boom")
    chat, ephemeral = daemon._resolve_chat(
        system, "acct1", "+1555", {"trigger_config": {"ephemeral": True}})
    assert chat is None                                  # refuse, never fall back to 'default'


# ── non-ephemeral (persistent chat_target) path — refuse if unnamed ──────────

def test_non_ephemeral_no_chat_target_refuses():
    system = _system()
    chat, ephemeral = daemon._resolve_chat(
        system, "acct1", "+1555", {"trigger_config": {"ephemeral": False}})
    assert chat is None                                  # never drop a stranger into 'default'


def test_non_ephemeral_with_chat_target_uses_it():
    system = _system()
    chat, ephemeral = daemon._resolve_chat(
        system, "acct1", "+1555",
        {"trigger_config": {"ephemeral": False}, "chat_target": "support_line"})
    assert chat == "support_line"
    assert ephemeral is False


# ── the call's voice: one rule for the greeting and her turns (2026-11-13) ────

def test_default_voice_rule_speaks_in_her_voice_as_of_this_call(monkeypatch):
    """The caller's chat is reused between calls and kept the voice it was
    created with: changing her voice never reached a caller who had rung before."""
    monkeypatch.setattr(daemon, "_default_voice", lambda: "ash")
    system = _system(existing_chats=("_phone_acct1_15551234567",))      # rang before
    calls = _capture_patch(system)
    daemon._resolve_chat(system, "acct1", "+15551234567", {"trigger_config": {"ephemeral": True}})
    assert calls["patch"]["voice"] == "ash"
    assert calls["patch"]["tts_voice"] == ""             # a rule voice set back to default is cleared


def test_a_rule_that_names_a_voice_keeps_it(monkeypatch):
    monkeypatch.setattr(daemon, "_default_voice", lambda: "ash")
    system = _system()
    calls = _capture_patch(system)
    daemon._resolve_chat(system, "acct1", "+15551234567",
                         {"trigger_config": {"ephemeral": True, "tts_voice": "af_heart"}})
    assert calls["patch"]["tts_voice"] == "af_heart" and "voice" not in calls["patch"]


def test_an_unreadable_default_voice_leaves_the_chats_own(monkeypatch):
    monkeypatch.setattr(daemon, "_default_voice", lambda: "")
    system = _system()
    calls = _capture_patch(system)
    daemon._resolve_chat(system, "acct1", "+15551234567", {"trigger_config": {"ephemeral": True}})
    assert "voice" not in calls["patch"]


def test_the_greeting_and_her_turns_read_the_voice_the_same_way():
    """She answered in one voice and went on in another: the greeting read the
    call chat's tts_voice only and fell to the global voice (the web chat on
    screen), while her turns read tts_voice, else voice. Speed and pitch too:
    the greeting asks the one reader for all three and hands them over."""
    src = _DAEMON.read_text(encoding="utf-8")
    greeting = src.split("greeting_audio = None")[1].split("except Exception as e:")[0]
    assert "voice_of(system.llm_chat.session_manager.read_chat_settings(chat)" in greeting
    assert greeting.count("speed=_own.get('speed'), pitch=_own.get('pitch')") == 2   # the line, and its no-voice retry
    # her turns: the pump asks the one reader of a chat's voice (core/tts/utils.py voice_of)
    pump = (_DAEMON.parents[3] / "core" / "tts" / "stream_pump.py").read_text(encoding="utf-8")
    assert 'voice_of(self._producing())["voice"]' in pump
    reader = (_DAEMON.parents[3] / "core" / "tts" / "utils.py").read_text(encoding="utf-8")
    assert "s.get('tts_voice') or s.get('voice')" in reader


def test_an_outbound_call_goes_out_in_the_origin_chats_voice():
    system = _system()
    system.llm_chat.session_manager.read_chat_settings.return_value = {"prompt": "sapphire", "voice": "ash"}
    calls = _capture_patch(system)
    daemon._setup_outbound_chat(system, "acct1", "+15551234567", "", "main")
    assert calls["patch"]["tts_voice"] == "ash"


# ── who is acting when a call reports back (v3 rung 2) ──

def test_a_calls_report_is_queued_as_the_accounts_owner(monkeypatch):
    """The call ran on a house thread: nobody is acting there. The report is a
    turn in a person's chat, so the door names the account's owner. A caller
    who already is someone keeps their own."""
    from core import acting
    from core.chat import inbox
    seen = []
    monkeypatch.setattr(inbox, 'put', lambda chat, item: seen.append((chat, acting.who())))
    system = types.SimpleNamespace(get_conversation_manager=lambda: types.SimpleNamespace(external_chats=lambda: set()))
    nobody = []
    acting.nobody(lambda: nobody.append(daemon._report_back(system, 'the-chat', 'the call went well')))()
    with acting.as_(acting.ONE, 'browser'):
        daemon._report_back(system, 'the-chat', 'again')
    assert seen == [('the-chat', acting.Who(acting.ONE, 'phone')), ('the-chat', acting.Who(acting.ONE, 'browser'))]
