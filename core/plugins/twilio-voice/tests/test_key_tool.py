"""The passphrase tool on a call, end to end (2026-12-03).

From 2026-09-18 to 2026-12-03 elevation was dead and every test here passed:
the daemon stamped the call chat's toolset as the bare tool name, the one
toolset rule (function_manager.resolve_tool_names) reads an unknown single
name as "no tools", and the tests only checked the stamp. These run the stamp
THROUGH the real rule, by the same call the stream lane makes.

Also here: who is calling (a People match in the call chat's own scope), the
stamp on each spoken line, and what a good key changes.
"""
import importlib.util
import types
from pathlib import Path
from unittest.mock import patch

import pytest

_PLUGIN = Path(__file__).resolve().parent.parent
_ROOT = _PLUGIN.parents[2]


def _load(rel, name):
    spec = importlib.util.spec_from_file_location(name, _PLUGIN / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


daemon = _load("daemon.py", "twilio_daemon_keytool")
el = _load("tools/elevate_tool.py", "twilio_elevate_keytool")
stamp = _load("hooks/caller_stamp.py", "twilio_stamp_keytool")
ctx = _load("hooks/phone_context.py", "twilio_ctx_keytool")

KEY = daemon._KEY_TOOL
RULE = {"trigger_config": {"ephemeral": True, "allow_elevation": True, "elevate_key": "alligator3",
                           "elevate_toolset": "house"}}


class Store:
    """A session manager's two settings calls, over a dict."""
    def __init__(self, **chats):
        self.chats = {k: dict(v) for k, v in chats.items()}
        self.current = next(iter(self.chats), None)

    def read_chat_settings(self, name):
        return dict(self.chats[name]) if name in self.chats else None

    def set_named_chat_settings(self, name, patch):
        if name not in self.chats:
            return False
        self.chats[name].update(patch)
        return True

    def _effective_chat_name(self):
        return self.current


def _tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {}}}


def _system(**chats):
    """A system whose function manager is the REAL rule over the plugin's
    real tool schema (hidden, as shipped) and two ordinary tools."""
    from core.chat.function_manager import FunctionManager
    fm = FunctionManager.__new__(FunctionManager)
    fm.all_possible_tools = [_tool("read_self"), _tool("lights"), *el.TOOLS]
    fm._hidden_tools = {t["function"]["name"] for t in el.TOOLS if t.get("hidden")}
    fm.function_modules = {}
    fm._mode_filters = {}
    fm._settings_gates = {}
    sm = Store(**chats)
    llm = types.SimpleNamespace(session_manager=sm, function_manager=fm,
                                list_chats=lambda: [{"name": n} for n in sm.chats])
    return types.SimpleNamespace(llm_chat=llm, _twilio_active_calls={})


def _offered(system, chat):
    """The tools a call turn in `chat` is offered: the stream lane's own call
    (core/chat/chat_streaming.py), on the chat's stored settings."""
    from core.chat.chat import LLMChat
    s = system.llm_chat.session_manager.read_chat_settings(chat)
    tools = LLMChat._resolve_toolset_tools(system.llm_chat, s.get("toolset", "all"),
                                           s.get("extra_toolsets"), s.get("extra_tools"))
    return {t["function"]["name"] for t in (tools or [])}


@pytest.fixture
def saved():
    """Saved toolsets: 'self' (read_self) and 'house' (lights)."""
    with patch("core.chat.function_manager.toolset_manager") as tm:
        sets = {"self": ["read_self"], "house": ["lights"]}
        tm.toolset_exists.side_effect = lambda n: n in sets
        tm.get_toolset_functions.side_effect = lambda n: list(sets[n])
        yield tm


# ── the tool reaches the call ────────────────────────────────────────────────

def test_the_key_tool_is_the_tool_the_daemon_names():
    assert [t["function"]["name"] for t in el.TOOLS] == [KEY]
    assert el.TOOLS[0].get("hidden") is True             # out of 'all' and the UI, as designed


def test_the_stream_lane_reads_extra_tools():
    """A turn by name builds its brain in core/brain.py since v3 rung 4; the lane asks for the chat's
    single tools (`single_tools=True`) and the builder reads `extra_tools`."""
    src = (_ROOT / "core" / "chat" / "chat_streaming.py").read_text(encoding="utf-8")
    assert 'build_brain(self.main_chat.function_manager, sess["settings"], single_tools=True)' in src
    builder = (_ROOT / "core" / "brain.py").read_text(encoding="utf-8")
    assert "settings.get('extra_tools')" in builder and "single_tools" in builder


def test_a_toolset_named_after_the_bare_tool_offers_nothing(saved):
    """What the daemon used to stamp. This is the dead state, kept as proof."""
    system = _system(call={"toolset": KEY})
    assert _offered(system, "call") == set()


def test_a_per_caller_call_is_offered_the_key_tool_and_nothing_else(saved):
    system = _system()
    system.llm_chat.create_chat = lambda name: system.llm_chat.session_manager.chats.setdefault(name.lower(), {})
    chat, _ = daemon._resolve_chat(system, "acct1", "+15551234567", dict(RULE, toolset="none"))
    assert _offered(system, chat) == set()               # before the call arms it
    assert daemon._arm_key_tool(system, chat) is True
    assert _offered(system, chat) == {KEY}


def test_a_rule_with_a_real_toolset_keeps_it_beside_the_key(saved):
    """read_self AND the key: they used to be one or the other."""
    system = _system()
    system.llm_chat.create_chat = lambda name: system.llm_chat.session_manager.chats.setdefault(name.lower(), {})
    chat, _ = daemon._resolve_chat(system, "acct1", "+15551234567", dict(RULE, toolset="self"))
    daemon._arm_key_tool(system, chat)
    assert _offered(system, chat) == {"read_self", KEY}


def test_a_saved_chat_gets_the_key_for_the_call_and_loses_it_after(saved):
    """The checkbox did nothing for a rule that routes to a saved chat."""
    system = _system(den={"toolset": "self", "extra_tools": ["lights"]})
    daemon._arm_key_tool(system, "den")
    assert _offered(system, "den") == {"read_self", "lights", KEY}
    daemon._release(system, "den")
    assert _offered(system, "den") == {"read_self", "lights"}
    s = system.llm_chat.session_manager.chats["den"]
    assert s["toolset"] == "self" and s["extra_tools"] == ["lights"] and s[daemon._HOLD] is None


def test_a_rule_without_elevation_changes_nothing_on_a_per_caller_chat(saved):
    system = _system()
    system.llm_chat.create_chat = lambda name: system.llm_chat.session_manager.chats.setdefault(name.lower(), {})
    chat, _ = daemon._resolve_chat(system, "acct1", "+15551234567",
                                   {"trigger_config": {"ephemeral": True}, "toolset": "self"})
    assert _offered(system, chat) == {"read_self"}


# ── the key itself ───────────────────────────────────────────────────────────

def _call(system, chat, **more):
    rec = {"caller": "+15551234567", "chat": chat, "direction": "inbound", "scope": "acct1",
           "allow_elevation": True, "elevate_key": "alligator3", "elevate_toolset": "house",
           "rails": "RAILS", "public": True, "caller_name": "Sam", "verified": False}
    rec.update(more)
    system._twilio_active_calls[chat] = rec
    system.llm_chat.session_manager.current = chat
    return rec


def test_a_good_key_unlocks_verifies_and_hangup_puts_it_all_back(saved, monkeypatch):
    system = _system(den={"toolset": "self"})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    daemon._arm_key_tool(system, "den")
    call = _call(system, "den")

    msg, ok = el._elevate("alligator three")
    assert ok is True and "house" in msg
    assert _offered(system, "den") == {"lights"}         # the unlocked set; the key tool is done
    assert call["verified"] is True and call["rails"] == ""

    daemon._release(system, "den")
    assert _offered(system, "den") == {"read_self"}
    assert system.llm_chat.session_manager.chats["den"][daemon._HOLD] is None


def test_a_wrong_key_changes_nothing(saved, monkeypatch):
    system = _system(den={"toolset": "self"})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    daemon._arm_key_tool(system, "den")
    call = _call(system, "den")
    assert el._elevate("crocodile three") == (el._REFUSAL, False)
    assert call["verified"] is False and call["rails"] == "RAILS"
    assert _offered(system, "den") == {"read_self", KEY}


def test_a_toolset_that_does_not_exist_is_said_after_a_good_key(saved, monkeypatch):
    system = _system(den={"toolset": "self"})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    daemon._arm_key_tool(system, "den")
    call = _call(system, "den", elevate_toolset="gone")
    msg, ok = el._elevate("alligator three")
    assert ok is False and "no toolset named 'gone'" in msg
    assert call["verified"] is False


def test_a_key_with_nothing_to_unlock_still_verifies_and_keeps_her_tools(saved, monkeypatch):
    """The modal saves "Unlocks toolset" as 'none' when nothing is picked:
    switching to it took the rule's own toolset away."""
    system = _system(den={"toolset": "self"})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    daemon._arm_key_tool(system, "den")
    call = _call(system, "den", elevate_toolset="none")
    msg, ok = el._elevate("alligator three")
    assert ok is True and "verified" in msg
    assert call["verified"] is True and call["rails"] == ""
    assert "read_self" in _offered(system, "den")
    daemon._release(system, "den")
    assert _offered(system, "den") == {"read_self"}


def test_a_restart_mid_call_is_healed_at_start(saved, monkeypatch):
    """The pre-call values live in the chat's settings, not in the dead process."""
    system = _system(den={"toolset": "self"}, other={"toolset": "house"})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    daemon._arm_key_tool(system, "den")
    _call(system, "den")
    el._elevate("alligator three")
    system._twilio_active_calls.clear()                  # the process died here
    assert _offered(system, "den") == {"lights"}

    daemon._heal_holds()
    assert _offered(system, "den") == {"read_self"}
    assert system.llm_chat.session_manager.chats["other"] == {"toolset": "house"}   # untouched


def test_the_next_call_heals_a_chat_before_it_arms(saved):
    system = _system(den={"toolset": "house", "extra_tools": [KEY],
                          daemon._HOLD: {"extra_tools": [], "toolset": "self"}})
    daemon._arm_key_tool(system, "den")
    assert _offered(system, "den") == {"read_self", KEY}
    assert system.llm_chat.session_manager.chats["den"][daemon._HOLD] == {"extra_tools": []}


def test_a_live_call_is_not_healed_from_under_itself(saved, monkeypatch):
    system = _system(den={"toolset": "self"})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    daemon._arm_key_tool(system, "den")
    _call(system, "den")
    daemon._heal_holds()
    assert _offered(system, "den") == {"read_self", KEY}


def test_calls_never_inherit_the_hands_free_start_word():
    """With a start word set in Settings > Conversation, every caller line
    that did not begin with it was dropped (and the line stamp comes first)."""
    assert daemon._call_tuning()["start_word"] == ""


# ── who is calling ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("a,b,same", [
    ("+15551234567", "(555) 123-4567", True),
    ("+15551234567", "1-555-123-4567", True),
    ("+15551234567", "555-123-4568", False),
    ("+15551234567", "123-4567", False),                 # 7 digits is not a number, it is a suffix
    ("anonymous", "555-123-4567", False),
    ("", "", False),
])
def test_same_number(a, b, same):
    assert daemon._same_number(a, b) is same


def _people(monkeypatch, by_scope):
    from core.chat.function_manager import SCOPE_REGISTRY
    monkeypatch.setitem(SCOPE_REGISTRY, "people",
                        {"var": None, "default": "default", "setting": "people_scope", "plugin": "t"})
    seen = []

    def get_people(scope):
        seen.append(scope)
        return by_scope.get(scope, [])
    monkeypatch.setattr("core.contacts.get_people", get_people)
    return seen


def test_the_caller_is_matched_in_the_call_chats_own_people_scope(monkeypatch):
    seen = _people(monkeypatch, {"default": [{"name": "Sam [home]", "phone": "555-000-1111 / (555) 123-4567"}],
                                 "line": []})
    system = _system(mine={"people_scope": "default"}, unset={}, walled={"people_scope": "line"},
                     off={"people_scope": "none"})
    assert daemon._caller_contact(system, "mine", "+15551234567") == "Sam (home)"   # brackets can't close a stamp
    assert daemon._caller_contact(system, "unset", "+15551234567") == "Sam (home)"
    assert daemon._caller_contact(system, "walled", "+15551234567") == ""           # an isolated line sees nobody
    assert daemon._caller_contact(system, "off", "+15551234567") == ""
    assert seen == ["default", "default", "line"]                                   # 'none' never asks


def test_the_book_is_asked_as_the_call_chats_model(monkeypatch):
    """The name rides the ghost and every spoken line to the call's model, so
    the memory engine must know who that is: asked with no turn it answers
    as the app and names a person kept for private models."""
    from core.chat.function_manager import SCOPE_REGISTRY, tool_context
    monkeypatch.setitem(SCOPE_REGISTRY, "people",
                        {"var": None, "default": "default", "setting": "people_scope", "plugin": "t"})
    asked = []

    def get_people(scope):
        asked.append(dict(tool_context.get() or {}))
        return [{"name": "Sam", "phone": "555-123-4567"}]
    monkeypatch.setattr("core.contacts.get_people", get_people)
    system = _system(pinned={"llm_primary": "claude", "llm_model": "opus"}, unset={})
    assert daemon._caller_contact(system, "pinned", "+15551234567") == "Sam"
    assert daemon._caller_contact(system, "unset", "+15551234567") == "Sam"
    assert [(a["provider"], a["chat"], a["channel"]) for a in asked] == [("claude", "pinned", "phone"),
                                                                         ("auto", "unset", "phone")]
    assert tool_context.get() is None           # put back: this thread lives on


def test_a_lookup_that_fails_is_no_match_never_a_guess(monkeypatch):
    _people(monkeypatch, {})
    monkeypatch.setattr("core.contacts.get_people", lambda scope: 1 / 0)
    assert daemon._caller_contact(_system(mine={}), "mine", "+15551234567") == ""


# ── the stamp on each spoken line ────────────────────────────────────────────

def test_the_stamp_says_what_the_phone_system_knows():
    base = {"caller": "+15551234567", "direction": "inbound", "public": True}
    assert stamp.line(dict(base, caller_name="Sam")) == \
        "[Phone call from +15551234567 (number matches contact Sam, not verified)]"
    assert stamp.line(base) == "[Phone call from +15551234567 (no matching contact, not verified)]"
    assert stamp.line(dict(base, caller_name="Sam", public=False)) == \
        "[Phone call from +15551234567 (number matches contact Sam, trusted line)]"
    assert stamp.line(dict(base, caller_name="Sam", verified=True)) == \
        "[Phone call from +15551234567 (Sam, verified by passphrase)]"
    assert stamp.line({"caller": "+15550001111", "direction": "outbound", "caller_name": "Dr. Lee"}) == \
        "[Phone call you placed to Dr. Lee, +15550001111]"
    assert stamp.line({"direction": "inbound"}).startswith("[Phone call from an unknown number")


def _heard(system, chat, text, lane="call"):
    ev = types.SimpleNamespace(input=text, chat_name=chat, metadata={"system": system, "lane": lane})
    stamp.post_stt(ev)
    return ev.input


def test_only_the_calls_own_words_are_stamped():
    system = _system(den={})
    _call(system, "den")
    assert _heard(system, "den", "hello there") == \
        "[Phone call from +15551234567 (number matches contact Sam, not verified)]\nhello there"
    assert _heard(system, "den", "hello there", lane="conversation") == "hello there"   # a desk mic, same chat
    assert _heard(system, "den", "hello there", lane=None) == "hello there"             # the browser mic
    assert _heard(system, "elsewhere", "hello there") == "hello there"                  # no call in that chat
    assert _heard(system, "den", "   ") == "   "


# ── what the ghost tells her about the caller ────────────────────────────────

def _ghost(call):
    system = types.SimpleNamespace(_twilio_active_calls={"den": call})
    ev = types.SimpleNamespace(metadata={"system": system}, chat_name="den", ghost_text=None)
    ctx.ghost_inject(ev)
    return ev.ghost_text


def test_a_public_line_with_a_key_is_a_stranger_until_the_key():
    g = _ghost({"caller": "+15551234567", "direction": "inbound", "rails": "RAILS", "public": True,
                "caller_name": "Sam", "allow_elevation": True, "verified": False})
    assert "matches your contact Sam" in g and "Caller ID can be faked" in g
    assert KEY in g and "stay a stranger" in g and "RAILS" in g
    assert "[Phone call from ...]" in g


def test_a_public_line_without_a_key_never_mentions_one():
    g = _ghost({"caller": "+15551234567", "direction": "inbound", "rails": "RAILS", "public": True,
                "caller_name": "", "allow_elevation": False})
    assert "matches no contact" in g and "passphrase" not in g and KEY not in g


def test_a_verified_caller_is_her_user_and_the_rails_are_gone():
    g = _ghost({"caller": "+15551234567", "direction": "inbound", "rails": "", "public": True,
                "caller_name": "Sam", "allow_elevation": True, "verified": True})
    assert "gave the correct passphrase" in g and "your own user (Sam)" in g
    assert "stranger" not in g and "Caller ID can be faked" not in g


def test_a_trusted_line_says_so():
    g = _ghost({"caller": "+15551234567", "direction": "inbound", "rails": "", "public": False,
                "caller_name": "Sam"})
    assert "marked this line as trusted" in g and "stranger" not in g


def test_a_long_rule_note_never_costs_her_the_hang_up():
    """The rail cuts a plugin's text at 2048 characters from the end, and the
    end is the hang-up instruction."""
    g = _ghost({"caller": "+15551234567", "direction": "inbound", "note": "N" * 5000,
                "rails": "RAILS", "public": True, "allow_elevation": True})
    assert len(g) <= 2048 and g.rstrip().endswith("even quoting it triggers it.")
    assert "RAILS" in g and "<<HANG UP>>" in g


def test_a_second_call_from_the_same_number_never_restamps_the_live_one(saved):
    """It is turned away as busy, but _resolve_chat runs first: it used to
    reset the live call's chat on the way."""
    system = _system()
    system.llm_chat.create_chat = lambda name: system.llm_chat.session_manager.chats.setdefault(name.lower(), {})
    chat, _ = daemon._resolve_chat(system, "acct1", "+15551234567", dict(RULE, toolset="self"))
    daemon._arm_key_tool(system, chat)
    _call(system, chat)
    assert daemon._resolve_chat(system, "acct1", "+15551234567", dict(RULE, toolset="self")) == (chat, True)
    assert _offered(system, chat) == {"read_self", KEY}


# ── whose a call is (v3 rung 4-10d) ──────────────────────────────────────────

def test_the_start_up_heal_walks_every_persons_chats_as_that_person(saved, monkeypatch):
    """It runs on the house's thread. Asked with nobody acting, the chat store
    answers the first person's chats: a second person's call chat kept the
    passphrase tool and the toolset a caller had unlocked."""
    from core import acting
    stores = {"alice": Store(den={"toolset": "self"}),
              "bob": Store(den={"toolset": "house", "extra_tools": [KEY],
                                daemon._HOLD: {"extra_tools": [], "toolset": "self"}})}
    seen = []

    class Llm:
        @property
        def session_manager(self):
            return stores[acting.person()]

        def list_chats(self):
            seen.append(acting.who())
            return [{"name": n} for n in stores[acting.person()].chats]

    system = types.SimpleNamespace(llm_chat=Llm(), _twilio_active_calls={})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    monkeypatch.setattr(acting, "people", lambda: ["alice", "bob"])
    acting.nobody(daemon._heal_holds)()
    assert [(w.person, w.door) for w in seen] == [("alice", "phone"), ("bob", "phone")]
    assert stores["bob"].chats["den"] == {"toolset": "self", "extra_tools": [], daemon._HOLD: None}
    assert stores["alice"].chats["den"] == {"toolset": "self"}          # nothing of hers was held: untouched


def test_a_call_acts_as_the_accounts_owner_from_its_first_line(monkeypatch):
    """The SIP thread is the house's. Everything a call reads (its chat's
    settings, People, the passphrase tool) used to be read with nobody acting."""
    from core import acting
    seen = []
    monkeypatch.setattr(daemon, "_serve_call", lambda scope, caller, session, ob=None: seen.append((acting.who(), scope)))
    monkeypatch.setattr(acting, "account_owner", lambda plugin=None, account=None: f"owner of {plugin}/{account}")
    acting.nobody(daemon._on_call)("work", "+15551234567", object())
    who, scope = seen[0]
    assert (who.person, who.door, scope) == ("owner of twilio-voice/work", "phone", "work")
    assert acting.nobody(acting.person)() is None                        # and nobody again once the call is over


def test_the_reaper_of_per_caller_chats_goes_through_every_persons(monkeypatch):
    from core import acting
    reaped = []

    class Llm:
        @property
        def session_manager(self):
            me = acting.who()
            return types.SimpleNamespace(
                reap_ephemeral_chats=lambda now, exclude=None: reaped.append((me.person, me.door, exclude)))

    system = types.SimpleNamespace(llm_chat=Llm(), _twilio_active_calls={"on the line": {}})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    monkeypatch.setattr(acting, "people", lambda: ["alice", "bob"])
    acting.nobody(daemon._reap_ephemeral)()
    assert reaped == [("alice", "phone", {"on the line"}), ("bob", "phone", {"on the line"})]


def test_a_call_an_api_key_placed_is_that_keys_when_it_comes_back(monkeypatch):
    """The hunt of rung 4: `place_call` kept no key, and the call comes back on
    the house's SIP thread. The call's turns (the callee's words driving them)
    and the report it sends to the chat that asked ran with every tool."""
    from core import acting, token_perms
    seen = []
    monkeypatch.setattr(daemon, "_serve_call",
                        lambda scope, caller, session, ob=None: seen.append((token_perms.caller_id(), bool(ob))))
    monkeypatch.setattr(daemon, "_outbound_take", lambda scope, x=None: {"key": "kPhone", "chat": "c"})
    acting.nobody(daemon._on_call)("work", "+15551234567", types.SimpleNamespace(x_header="tok"))
    monkeypatch.setattr(daemon, "_outbound_take", lambda scope, x=None: None)       # an inbound call: nobody's key
    acting.nobody(daemon._on_call)("work", "+15551234567", types.SimpleNamespace(x_header=None))
    assert seen == [("kPhone", True), (None, False)]
    with token_perms.as_caller("kPhone"):
        assert daemon._caller_key() == "kPhone"                                     # what place_call writes on the record
    import inspect
    assert '"key": _caller_key()' in inspect.getsource(daemon.place_call)
