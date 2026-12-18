"""The three kinds of key on a call, through the tool (2026-12-17).

Password (as before), authenticator and mental key. The last two are spent
when heard: the same words, or the same code, never open twice, in the next
call or after a restart (what was used is in the plugin's state).
"""
import base64
import importlib.util
import types
from datetime import datetime
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parent.parent


def _load(rel, name):
    spec = importlib.util.spec_from_file_location(name, _PLUGIN / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


el = _load("tools/elevate_tool.py", "twilio_elevate_kinds")
daemon = _load("daemon.py", "twilio_daemon_kinds")

PHRASE = ("amber brook cedar delta ember fable grove harbor island jungle kettle lantern meadow nectar orchard "
          "pebble quartz ripple saddle timber umbrella velvet walnut xylem yonder zephyr anchor basket candle "
          "dagger eagle falcon garnet hammer indigo jasper kernel ladder magnet needle")
SEED = base64.b32encode(b"12345678901234567890").decode()      # RFC 6238: "287082" at t=59
AT = datetime(2026, 12, 16, 13, 30)


class Store:
    def __init__(self):
        self.chats = {"den": {"toolset": "self"}}

    def read_chat_settings(self, name):
        return dict(self.chats[name])

    def set_named_chat_settings(self, name, patch):
        self.chats[name].update(patch)
        return True

    def _effective_chat_name(self):
        return "den"


@pytest.fixture
def line(monkeypatch):
    """A live inbound call in chat 'den' whose rule takes every kind of key.
    Returns a maker of call records: each is a NEW call on the same rule."""
    fm = types.SimpleNamespace(resolve_tool_names=lambda names: (names, "", None))
    system = types.SimpleNamespace(llm_chat=types.SimpleNamespace(session_manager=Store(), function_manager=fm),
                                   _twilio_active_calls={})
    monkeypatch.setattr("core.api_fastapi.get_system", lambda: system)
    clock = {"now": AT, "ts": 59.0}
    monkeypatch.setattr(el, "_now", lambda: (clock["now"], clock["ts"]))

    def call(**more):
        rec = {"caller": "+15551234567", "chat": "den", "direction": "inbound", "scope": "acct1", "rule": "rule-1",
               "allow_elevation": True, "elevate_methods": ["password", "authenticator", "mental"],
               "elevate_key": "alligator3", "elevate_totp": SEED, "elevate_phrase": PHRASE,
               "elevate_toolset": "house", "rails": "RAILS", "public": True, "verified": False}
        rec.update(more)
        system._twilio_active_calls["den"] = rec
        return rec
    call.clock = clock
    return call


def _in(spoken):
    return el._elevate(spoken)[1]


# ── each kind opens ──

def test_any_ticked_kind_opens_the_call(line):
    for spoken, how in (("alligator three", "password"), ("two eight seven zero eight two", "authenticator"),
                        ("pebble meadow 1", "mental")):
        call = line()
        msg, ok = el._elevate(spoken)
        assert ok is True and "house" in msg, spoken
        assert call["verified"] is True and call["elevate_how"] == how


def test_a_kind_the_rule_did_not_tick_opens_nothing(line, plugin_state):
    line(elevate_methods=["authenticator"])
    assert _in("alligator three") is False, "the passphrase is still stored, and not ticked"
    assert _in("pebble meadow 1") is False
    assert plugin_state.data["elevate"]["rule-1"].get("used") is None, "and nothing of the mental key was spent"
    assert _in("287082") is True


def test_a_record_with_no_ticks_is_a_passphrase_rule(line):
    """A call record from before the ticks (and every older test's)."""
    line(elevate_methods=None, elevate_totp="", elevate_phrase="")
    assert _in("alligator three") is True
    assert el._kinds({"elevate_key": "k", "elevate_totp": SEED}) == ["password"]


# ── a key heard on the line is spent ──

def test_a_mental_key_never_opens_twice_and_the_next_is_not_plus_one(line, plugin_state):
    line()
    assert _in("pebble meadow 1") is True
    assert plugin_state.data["elevate"]["rule-1"]["used"] == {"2026-12-16 13": 1}
    line()                                   # the next call, the same hour: somebody who listened to the first
    assert _in("pebble meadow 1") is False, "played back"
    assert _in("pebble meadow 2") is False, "plus one"
    line()
    assert _in("pebble nectar 2") is True, "the owner: the word after the hour's, and the count"
    assert plugin_state.data["elevate"]["rule-1"]["used"] == {"2026-12-16 13": 2}


def test_the_next_hour_starts_at_one_and_old_counts_are_dropped(line, plugin_state):
    line()
    assert _in("pebble meadow 1") is True
    line.clock["now"] = datetime(2026, 12, 16, 14, 30)
    line()
    assert _in("pebble nectar 1") is True
    assert plugin_state.data["elevate"]["rule-1"]["used"] == {"2026-12-16 14": 1}


def test_an_authenticator_code_opens_once(line, plugin_state):
    line()
    assert _in("287082") is True
    assert plugin_state.data["elevate"]["rule-1"]["totp_step"] == 1
    line()
    assert _in("287082") is False, "the same code, in the same half minute, from somebody who heard it"


def test_a_key_that_cannot_be_marked_spent_is_not_taken(line, plugin_state):
    """It would open again for whoever heard it."""
    plugin_state.refuse = True
    call = line()
    assert _in("pebble meadow 1") is False and _in("287082") is False
    assert call["verified"] is False
    assert _in("alligator three") is True, "a passphrase spends nothing: nothing to write"


def test_two_rules_count_apart(line):
    line(rule="rule-1")
    assert _in("pebble meadow 1") is True
    line(rule="rule-2")
    assert _in("pebble meadow 1") is True


# ── wrong keys ──

def test_three_wrong_keys_end_a_calls_tries_and_six_close_the_rule_to_the_next_call(line, plugin_state):
    call = line()
    for _ in range(3):
        assert _in("crocodile four") is False
    assert call["elevate_attempts"] == 3
    assert _in("alligator three") is False, "this call is out of tries"
    call = line()                            # a new call used to bring three fresh tries, for ever
    for _ in range(3):
        assert _in("crocodile four") is False
    assert len(plugin_state.data["elevate"]["rule-1"]["fails"]) == 6
    line()
    assert _in("alligator three") is False, "closed: six wrong keys within the hour"
    assert _in("pebble meadow 1") is False
    assert "used" not in plugin_state.data["elevate"]["rule-1"], "and a good key said into a closed rule is not spent"
    line.clock["ts"] += 3601
    line()
    assert _in("alligator three") is True, "an hour later they have aged out"


def test_a_good_key_clears_the_wrong_ones(line, plugin_state):
    line()
    assert _in("crocodile four") is False and _in("crocodile five") is False
    assert _in("alligator three") is True
    assert "rule-1" not in plugin_state.data["elevate"], "nothing left to keep for this rule"


def test_every_refusal_reads_the_same(line):
    line()
    said = {el._elevate(s)[0] for s in ("crocodile four", "287083", "pebble meadow 2")}
    assert said == {el._REFUSAL}


# ── what the daemon stamps on a call ──

def test_a_call_takes_the_kinds_its_rule_ticked_that_have_a_secret():
    tc = {"elevate_methods": ["authenticator", "mental", "password"], "elevate_key": " alligator3 ",
          "elevate_totp": SEED, "elevate_phrase": ""}
    assert daemon._elevate_keys(tc) == {"password": "alligator3", "authenticator": SEED}
    assert daemon._elevate_keys({"elevate_methods": ["mental"], "elevate_key": "alligator3"}) == {}
    assert daemon._elevate_keys({"elevate_key": "alligator3", "elevate_totp": SEED}) == {"password": "alligator3"}, \
        "a rule from before the ticks: its passphrase and nothing else"
    assert daemon._elevate_keys({"elevate_methods": "all", "elevate_key": "k"}) == {"password": "k"}
    assert daemon._elevate_keys({"elevate_methods": [], "elevate_key": "k"}) == {}
