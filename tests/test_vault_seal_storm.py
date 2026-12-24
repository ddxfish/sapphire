"""Try to make the vault leak (Krem, 2026-11-26): close it at awkward moments
and then look everywhere plaintext lives.

Real pieces: vault crypto, the chat store on a tmp database, LLMChat's
begin_stream / end_stream (the leases) and THE turn engine (chat_stream).
Doubles: the provider (a generator this file steers) and the tool manager.

Every scenario plants CANARY in a private chat's turn (the words the person
typed and the words she answered), seals the vault somewhere it hurts, and
then asserts the canary is in none of:
  - the chat database's raw bytes (file + WAL): plaintext at rest
  - the public chat's rows and the pointer's in-memory buffer
  - the plaintext prompt store
  - the event bus's replay ring (what a tab opened later is handed)
and that the vault really is locked. `test_the_scan_can_see_plaintext` proves
the scan is not blind.
"""
import json
import logging
import threading
import time
import types
from unittest.mock import MagicMock, patch

import pytest

from core import acting

import core.api_fastapi  # noqa: F401  (route modules trip circular imports alone)
import core.prompt_crud as pc
import core.prompt_vault as pv
from core.prompt_manager import prompt_manager as pm
from test_vault_isolation_hunt import store, _idle_seal_done  # noqa: F401  (the fixture rides along)

CANARY = "CANARY-7f3a-PRIVATE-WORDS"
TYPED = f"my secret is {CANARY} (typed)"
SAID = [f"I will keep {CANARY} ", "safe ", "with me."]


# ── the log: every scenario in this file and in test_vault_day_in_the_life runs under it ──

def _log_lines(caplog):
    """Every captured record of the test's own run, as the file handler would
    write it: the message, and the traceback when one is logged. Read by
    phase: inside a fixture's teardown `caplog.records` is the TEARDOWN
    phase's list and is empty (this check was blind for that reason at
    first; `test_the_log_check_can_see` keeps it honest)."""
    import traceback
    out = []
    for phase in ('setup', 'call'):
        for r in caplog.get_records(phase):
            text = r.getMessage()
            if r.exc_info:
                text += '\n' + ''.join(traceback.format_exception(*r.exc_info))
            out.append((r.name, r.levelname, text))
    return out


@pytest.fixture(autouse=True)
def the_log_holds_no_private_words(caplog, request):
    """Every logger, every level, for the whole journey."""
    caplog.set_level(logging.DEBUG)
    yield
    if request.node.name == 'test_the_log_check_can_see':     # the one test that plants it on purpose
        return
    bad = [(name, level, text[:160]) for name, level, text in _log_lines(caplog) if CANARY in text]
    assert not bad, f"private words in the log: {bad[:3]}"


def test_the_log_check_can_see(caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger('some.plugin').info(f"said {CANARY}")
    try:
        raise ValueError(f"quoting {CANARY}")
    except ValueError:
        logging.getLogger('some.other').error("it failed", exc_info=True)
    seen = [t for _n, _l, t in _log_lines(caplog) if CANARY in t]
    assert len(seen) == 2, "the check must see a plain line and a traceback"



# ── the rig ──

def _rig(sm):
    """LLMChat's real front door and leases over a MagicMock body."""
    from core.chat.chat import LLMChat
    llm = MagicMock()
    llm.session_manager = sm
    llm.system = None
    llm.closing = False
    llm._streams_lock = threading.Lock()
    llm._streams_by_id, llm._streams_by_chat = {}, {}
    for name in ('begin_stream', 'end_stream', '_vault_lease', '_register_stream', '_pins'):
        setattr(llm, name, types.MethodType(getattr(LLMChat, name), llm))
    llm._vault_release = LLMChat._vault_release
    llm._live = LLMChat._live
    llm._stream_key = LLMChat._stream_key
    fm = llm.function_manager
    fm.snapshot_scopes.return_value = {}
    fm.snapshot_executors.return_value = {}
    llm._build_base_messages.return_value = [{"role": "system", "content": "s"},
                                             {"role": "user", "content": "hi"}]
    llm.tool_engine.extract_function_call_from_text.return_value = None
    return llm


class Turn:
    """One turn on its own thread. The provider yields SAID[0]; once the turn
    HAS it, `mid` is raised and the turn holds until `go` (or, with obey=True,
    until the engine is told to stop); then the provider yields the rest.
    `late`: something the turn does after the hold, still inside the turn (a
    tool's write).

    Where the hold is (2026-12-24): the model's stream is read on a thread of
    its own now (core/chat/llm_providers/call.py), and Stop ends the turn
    whatever the MODEL is doing. A turn that will not stop is one whose own
    thread is stuck (a tool that never returns), so obey=False holds the
    turn's thread itself, between two of the engine's events, and `late` runs
    there. With obey=True the model is what is waited on, and Stop ends it."""

    def __init__(self, llm, chat=None, by_name=False, obey=True, late=None, text=TYPED):
        self.llm, self.sm = llm, llm.session_manager
        self.mid, self.go, self.done = threading.Event(), threading.Event(), threading.Event()
        self.obey, self.late, self.text = obey, late, text
        self.events, self.error, self.late_result = [], None, None
        self.stream, self.sid, self.chat = llm.begin_stream(chat, exclusive=True)
        if by_name:
            brain = self.sm.make_stream_session(self.chat)
            assert brain, "setup: the chat must be readable when the turn is accepted"
            brain["system_prompt"], brain["tools"] = "s", []
            self.stream.target_chat = self.chat
            self.stream.brain = brain
        self.thread = threading.Thread(target=acting.carry(self._run), daemon=True)     # a turn is a person's: its thread carries them, as core/chat/turn.py does

    def _provider(self, *a, **k):
        yield {"type": "content", "text": SAID[0]}
        if self.obey:
            end = time.monotonic() + 5              # until the turn has taken the piece: what Stop keeps is what it had
            while getattr(self.stream.current_stream, 'handled', 0) < 1 and time.monotonic() < end:
                time.sleep(0.002)
            self.mid.set()
        while not self.go.is_set() and not (self.obey and self.stream.cancel_flag):
            time.sleep(0.005)
        for part in SAID[1:]:
            yield {"type": "content", "text": part}
        yield {"type": "done", "response": None}

    def _run(self):
        provider = MagicMock()
        provider.provider_name, provider.model = "test", "test-model"
        provider.chat_completion_stream.side_effect = self._provider
        self.llm._select_provider.return_value = ("test", provider, "")
        try:
            # get_generation_params is stood in for by the `rig` fixture, on the
            # test's own thread. It was patched HERE, on the turn's thread:
            # mock.patch swaps a module global and puts back what it found, so
            # two turns overlapping (or one outliving its test) left the stand-in
            # in place for the rest of the process, and every later test's turn
            # was sent no max_tokens. The turn golden failed after this file.
            for ev in self.stream.chat_stream(self.text):
                self.events.append(ev)
                if not self.obey and not self.mid.is_set() and isinstance(ev, dict) and ev.get('type') == 'content':
                    self.mid.set()                  # the turn's own thread is stuck here, and no Stop reaches it
                    self.go.wait(30)
                    if self.late is not None:
                        try:
                            self.late_result = self.late()
                        except Exception as e:
                            self.late_result = e
        except Exception as e:
            self.error = e
        finally:
            self.llm.end_stream(self.sid, self.chat)
            self.done.set()

    def start(self, to_mid=True):
        self.thread.start()
        if to_mid:
            assert self.mid.wait(5), f"the turn never reached the provider: {self.error!r} {self.words()!r}"
        return self

    def finish(self, timeout=5):
        self.go.set()
        assert self.done.wait(timeout), "the turn never ended"
        return self

    def words(self):
        return ''.join(e.get('text', '') for e in self.events
                       if isinstance(e, dict) and e.get('type') == 'content')


# The test's event capture, and where in it the count starts: the vault's last
# seal, or the pointer's last eviction from a private chat when that came later.
_SENT = {'cap': None, 'mark': 0}


@pytest.fixture
def rig(store, monkeypatch, event_bus_capture):
    """store: private chat 'secret', public chat 'desk' (the pointer is on
    it), vault open. Plaintext prompt store swapped for an empty one."""
    monkeypatch.setattr(pv, 'STOP_WAIT_S', 0.4)
    monkeypatch.setattr('core.chat.chat_streaming.get_generation_params', lambda *a, **k: {})   # for every Turn (see Turn._run)
    monkeypatch.setattr(pm, '_components', {'emotions': {}})
    monkeypatch.setattr(pm, '_monoliths', {})
    monkeypatch.setattr(pm, '_scenario_presets', {})
    monkeypatch.setattr(pm, 'save_components', lambda **kw: True)
    monkeypatch.setattr(pm, 'save_monoliths', lambda **kw: True)
    _SENT.update(cap=event_bus_capture, mark=0)
    real_handoff = pv._handoff_active      # lock()'s first step once the key is gone

    def handoff(*a, **kw):
        _SENT['mark'] = len(event_bus_capture.full)
        return real_handoff(*a, **kw)
    monkeypatch.setattr(pv, '_handoff_active', handoff)
    from core.chat.history import ChatSessionManager
    real_evict = ChatSessionManager.evict_private_active

    def evict(self):
        landed = real_evict(self)
        if landed:      # its last event is the switch every tab follows: the count starts there
            switches = [i for i, e in enumerate(event_bus_capture.full) if e['type'] == 'chat_switched']
            _SENT['mark'] = max(_SENT['mark'], switches[-1] if switches else 0)
        return landed
    monkeypatch.setattr(ChatSessionManager, 'evict_private_active', evict)
    yield _rig(store)


# ── the scan ──

def _at_rest(sm):
    """Every byte of the chat database as it sits on disk, WAL included."""
    out = []
    for p in sorted(sm._db_path.parent.glob(sm._db_path.name + '*')):
        try:
            out.append(p.read_bytes())
        except FileNotFoundError:
            pass                    # sqlite drops its -wal / -shm when the last connection closes
    return b''.join(out)


def _rows(sm, name):
    with sm._get_connection() as conn:
        return [r[0] for r in conn.execute(
            "SELECT message_json FROM chat_messages WHERE chat_name = ? ORDER BY seq", (name,))]


def _sent_since_the_seal():
    """Every event the bus delivered since the vault's key was last dropped,
    or since the pointer was moved off a private chat when that came later
    (a turn that would not stop holds the pointer there until it ends, and
    its own last events name the chat to the tab that still shows it). What
    an open tab and every server listener were handed: one the bus dropped
    for naming a sealed chat was handed to nobody. This read the replay ring,
    which was emptied at those same two points and kept no event marked
    ephemeral: this sees those too."""
    sent = [e for e in _SENT['cap'].full[_SENT['mark']:] if not e['hidden']]
    return json.dumps(sent, default=str)


def assert_sealed_and_clean(sm, private=("secret",)):
    canary = CANARY.encode()
    assert not pv.vault_unlocked(), "the vault must be locked"
    assert pv.leases_held() == 0
    assert canary not in _at_rest(sm), "private words in plaintext in the chat database"
    for name in ("desk", "default"):
        assert not any(CANARY in r for r in _rows(sm, name)), f"private words in public chat '{name}'"
    assert sm.get_active_chat_name() not in private, "the pointer is still on a private chat"
    assert CANARY not in json.dumps(sm.current_chat.messages, default=str), \
        "private words in the pointer's in-memory buffer"
    assert CANARY not in json.dumps(sm.current_settings, default=str)
    assert CANARY not in json.dumps([pm._components, pm._monoliths, pm._scenario_presets])
    sent = _sent_since_the_seal()
    assert CANARY not in sent, "private words in an event sent after the seal"
    for name in private:
        assert f'"{name}"' not in sent, "a private chat's name in an event sent after the seal"


def _unlocked_rows(sm, name):
    """What the private chat really holds, read the honest way."""
    assert pv.unlock("changeme")[0]
    try:
        return json.dumps(sm.read_chat_messages(name), default=str)
    finally:
        assert pv.lock("check done")


# ── the scan is not blind ──

def test_the_scan_can_see_plaintext(rig):
    sm = rig.session_manager
    sm.add_user_message(TYPED)                       # the PUBLIC chat: plaintext by design
    assert CANARY.encode() in _at_rest(sm)
    with pytest.raises(AssertionError):
        pv.lock("user")
        assert_sealed_and_clean(sm)


def test_an_untouched_private_turn_is_ciphertext_at_rest(rig):
    """The baseline: no lock at all during the turn."""
    sm = rig.session_manager
    t = Turn(rig, "secret", by_name=True).start().finish()
    assert t.error is None and CANARY in t.words()
    assert pv.lock("user")
    assert_sealed_and_clean(sm)
    kept = _unlocked_rows(sm, "secret")
    assert TYPED in kept and "with me." in kept


# ── a clicked lock in the middle of a private reply ──

def test_lock_mid_reply_in_a_private_chat_running_by_name(rig):
    """A satellite, a phone call, a room seat: the turn the old lock could not
    see. It is stopped, what it had is saved encrypted, then the key drops."""
    sm = rig.session_manager
    t = Turn(rig, "secret", by_name=True).start()
    assert pv.lock("user") is True
    assert t.done.wait(2) and t.error is None
    assert_sealed_and_clean(sm)
    kept = _unlocked_rows(sm, "secret")
    assert TYPED in kept, "the person's words are kept"
    assert SAID[0].strip() in kept, "and what she had said so far"
    assert "with me." not in kept, "the rest was cut"


def test_lock_mid_reply_in_the_open_private_chat(rig):
    sm = rig.session_manager
    assert sm.set_active_chat("secret")
    t = Turn(rig).start()                            # typed, in the open chat: PINNED to it, because it is private (PIN IT)
    assert t.stream.target_chat == "secret" and t.stream.pinned_open is True
    assert pv.lock("user") is True
    assert t.done.wait(2) and t.error is None
    assert sm.get_active_chat_name() in ("desk", "default"), "moved out to a public chat"
    assert_sealed_and_clean(sm)
    kept = _unlocked_rows(sm, "secret")
    assert TYPED in kept and SAID[0].strip() in kept


def test_two_private_turns_and_a_public_one(rig):
    """The lock stops every private turn and leaves the public one alone."""
    sm = rig.session_manager
    sm.create_chat("also-secret")
    assert sm.set_active_chat("also-secret")
    assert sm.update_chat_settings({'private_chat': True}, expected_active="also-secret")
    assert sm.set_active_chat("desk")
    a = Turn(rig, "secret", by_name=True).start()
    b = Turn(rig, "also-secret", by_name=True).start()
    c = Turn(rig, "desk", by_name=True, text="public hello").start()
    assert pv.leases_held() == 2
    assert pv.lock("user") is True
    assert a.done.wait(2) and b.done.wait(2)
    assert not c.done.is_set() and not c.stream.cancel_flag, "a public turn is not the vault's to stop"
    c.finish()
    # the public turn answered with the provider's canned words: they are not private there
    assert not pv.vault_unlocked() and pv.leases_held() == 0
    assert CANARY not in _unlocked_rows(sm, "desk").replace(SAID[0], '')
    for name in ("secret", "also-secret"):
        assert TYPED in _unlocked_rows(sm, name)


# ── a turn that will not stop ──

def test_a_by_name_turn_that_ignores_the_stop(rig):
    """A tool that never returns: the lock waits its limit, seals anyway, and
    whatever the turn writes afterwards is refused, not written in plaintext."""
    sm = rig.session_manager
    t = Turn(rig, "secret", by_name=True, obey=False).start()
    started = time.monotonic()
    assert pv.lock("user") is True
    assert 0.3 < time.monotonic() - started < 3, "it waited the limit, no longer"
    assert not pv.vault_unlocked() and not t.done.is_set()
    t.finish()                                       # now it writes the rest, keyless
    assert_sealed_and_clean(sm)
    assert TYPED in _unlocked_rows(sm, "secret"), "what was saved before the seal is still there"


def test_an_open_chat_turn_that_ignores_the_stop(rig):
    """A typed turn in the open private chat that will not stop. It is pinned
    to its chat (PIN IT), so it does not hold the pointer: the lock moves the
    person out to a public chat AT ONCE, with the turn still alive. Before,
    the private chat stayed on screen until the turn ended (LOCKRACE). Its
    late writes are refused."""
    sm = rig.session_manager
    assert sm.set_active_chat("secret")
    t = Turn(rig, obey=False).start()
    assert pv.lock("user") is True
    assert not pv.vault_unlocked()
    assert not t.done.is_set() and sm.get_active_chat_name() in ("desk", "default"), \
        "the lock waited on a private turn's pointer"
    assert CANARY.encode() not in _at_rest(sm), "sealed means sealed at rest, even with the turn alive"
    t.finish()
    assert sm.get_active_chat_name() in ("desk", "default")
    assert_sealed_and_clean(sm)


def test_the_person_can_leave_a_private_chat_while_its_reply_is_being_written(rig):
    """PIN IT: a typed private turn no longer blocks a chat switch (Krem's vote, 2026-12-24). The reply goes
    on, and lands in ITS chat: nothing of it reaches the chat the person went to."""
    sm = rig.session_manager
    assert sm.set_active_chat("secret")
    t = Turn(rig).start()
    assert sm._is_streaming is False, "a pinned turn must not hold the pointer"
    assert sm.set_active_chat("desk"), "the switch was refused while a private reply was being written"
    t.finish()
    assert t.error is None and t.words().strip() == ''.join(SAID).strip()
    assert CANARY not in json.dumps(_rows(sm, "desk")), "her private reply was written into the chat the person went to"
    kept = _unlocked_rows(sm, "secret")
    assert TYPED in kept and "with me." in kept


def test_the_open_private_chats_turn_still_wears_the_persons_timed_mood(rig, monkeypatch):
    """The open chat's own turn wears the timed pieces (a mood tried on for some minutes); a turn pinned by
    name never did. PIN IT moved a private chat's typed turns to the pinned lane: they keep the mood, and a
    turn that is merely pinned to the same chat (her own, a call) still does not."""
    import core.brain as brain
    seen, real = [], brain.build_brain

    def build(fm, settings, **kw):
        seen.append(bool(kw.get('timed')))
        return real(fm, settings, **kw)
    monkeypatch.setattr(brain, 'build_brain', build)
    sm = rig.session_manager
    assert sm.set_active_chat("secret")
    Turn(rig).start().finish()                          # typed in the open private chat
    assert seen == [True], seen
    seen.clear()
    Turn(rig, "secret").start().finish()                # pinned by name, by a lane that is not the person's
    assert seen == [False], seen


def test_only_the_open_private_chat_is_pinned_this_way(rig):
    sm = rig.session_manager
    typed, sid, chat = rig.begin_stream(exclusive=True)                  # the open chat is `desk`, an ordinary one
    assert typed.target_chat is None and typed.pinned_open is False
    rig.end_stream(sid, chat)
    assert sm.set_active_chat("secret")
    hers, sid, chat = rig.begin_stream("secret")                         # a driver lane (her own turn, a call): pinned
    assert hers.target_chat == "secret" and hers.pinned_open is False    # as ever, and not the open chat's own turn
    rig.end_stream(sid, chat)
    by_name, sid, chat = rig.begin_stream("secret", exclusive=True, operator=True)   # the web door, by name
    assert by_name.target_chat == "secret" and by_name.pinned_open is True
    rig.end_stream(sid, chat)
    assert pv.lock("user") is True
    assert sm.get_active_chat_name() != "secret"


def test_a_stuck_turns_tool_cannot_write_private_words_into_the_prompt_store(rig):
    """Her prompt tools, called by a private turn after the key is gone."""
    from core.chat.function_manager import scope_private
    sm = rig.session_manager

    def late_tool():
        token = scope_private.set(True)
        try:
            with pv.reading(True):
                return (pc.save_component('emotions', 'aftermath', TYPED),
                        pc.save_prompt('aftermath', {'type': 'monolith', 'content': TYPED}))
        finally:
            scope_private.reset(token)

    t = Turn(rig, "secret", by_name=True, obey=False, late=late_tool).start()
    with patch.object(core.api_fastapi, 'get_system', return_value=types.SimpleNamespace(llm_chat=rig)):
        assert pv.lock("user") is True
        t.finish()
    assert [ok for ok, _ in t.late_result] == [False, False], t.late_result
    assert_sealed_and_clean(sm)


def test_a_stuck_turns_settings_write_does_not_land_anywhere_public(rig):
    """Custom Context written by a private turn after the seal (her own
    settings tools reach the same funnel)."""
    sm = rig.session_manager
    t = Turn(rig, "secret", by_name=True, obey=False,
             late=lambda: sm.update_chat_settings({'custom_context': TYPED})).start()
    assert pv.lock("user") is True
    t.finish()
    assert t.late_result is not True, "a keyless settings write must not report success"
    assert_sealed_and_clean(sm)
    assert CANARY not in json.dumps(sm.read_chat_settings("desk"))


# ── the lock lands before the turn starts ──

def test_lock_between_accept_and_start_by_name(rig):
    """The message was accepted (the chat is held) but the engine has not run
    yet: a queue, a slow thread. The words are in flight, written nowhere."""
    sm = rig.session_manager
    t = Turn(rig, "secret", by_name=True)            # accepted, not started
    assert pv.leases_held() == 1
    assert pv.lock("user") is True                   # waits its limit for a turn that is not running
    t.start(to_mid=False).finish()
    assert_sealed_and_clean(sm)
    assert CANARY not in _unlocked_rows(sm, "desk")


def test_lock_between_accept_and_start_in_the_open_chat(rig):
    sm = rig.session_manager
    assert sm.set_active_chat("secret")
    t = Turn(rig)                                    # typed in the private chat, accepted
    assert pv.lock("user") is True                   # evicts: the pointer is on 'desk' now
    assert sm.get_active_chat_name() in ("desk", "default")
    t.start(to_mid=False).finish()
    assert "🔒" in t.words(), "the turn is refused in words, not run in the public chat"
    assert_sealed_and_clean(sm)


def test_a_turn_sent_while_the_seal_is_under_way_is_refused(rig):
    """Enter pressed in the instant the lock is working: the door says busy
    and nothing is taken in."""
    from core.chat.chat import ChatBusy
    sm = rig.session_manager
    slow = Turn(rig, "secret", by_name=True, obey=False).start()
    refused = {}

    def send_during_seal():
        while not pv._sealing:
            time.sleep(0.002)
        try:
            rig.begin_stream("secret", exclusive=False)
            refused['r'] = False
        except ChatBusy:
            refused['r'] = True
    sender = threading.Thread(target=acting.carry(send_during_seal), daemon=True)   # a person's send, as a request's is
    sender.start()
    assert pv.lock("user") is True
    sender.join(2)
    assert refused == {'r': True}
    slow.finish()
    assert_sealed_and_clean(sm)


# ── the idle lock ──

def test_the_idle_lock_lets_a_private_reply_finish_then_seals(rig):
    sm = rig.session_manager
    t = Turn(rig, "secret", by_name=True, obey=False).start()
    pv._last_activity = 0.0
    pv._on_idle()
    assert pv.vault_unlocked() and not t.stream.cancel_flag, "the idle lock waits"
    t.finish()
    _idle_seal_done()
    assert_sealed_and_clean(sm)
    kept = _unlocked_rows(sm, "secret")
    assert TYPED in kept and "with me." in kept, "the whole reply was kept"


# ── delete vault under a turn ──

def test_delete_vault_under_a_turn_on_a_private_default(rig):
    """The purge brings `default` back as a PUBLIC chat. A turn that read the
    private one and would not stop must not save its window into it."""
    sm = rig.session_manager
    assert sm.set_active_chat("default")
    assert sm.update_chat_settings({'private_chat': True}, expected_active="default")
    sm.add_user_message(f"earlier private history {CANARY}")
    assert sm.set_active_chat("desk")
    t = Turn(rig, "default", by_name=True, obey=False).start()
    # a turn that will not stop: the vault locks and the delete WAITS (it used
    # to purge under the turn and lean on the purge mark alone)
    assert pv.destroy() == (False, 'busy')
    assert pv.vault_exists() and not pv.vault_unlocked() and sm.chat_exists("secret")
    t.finish()
    assert pv.destroy() == (True, '')
    assert sm.chat_exists("default") and not sm.chat_exists("secret")
    assert not pv.vault_exists()
    assert CANARY.encode() not in _at_rest(sm)
    assert _rows(sm, "default") == [], "the new public default starts empty and stays that way"
    assert CANARY not in _sent_since_the_seal()


# ── while typing ──

def test_a_sidebar_save_typed_for_the_private_chat_lands_nowhere_after_the_lock(rig):
    """Custom Context being typed when the vault locks: the save names the
    chat it was typed for, and the store refuses rather than write it onto
    the chat the pointer was moved to."""
    sm = rig.session_manager
    assert sm.set_active_chat("secret")
    assert pv.lock("user") is True                   # the pointer is on 'desk' now
    assert sm.update_chat_settings({'custom_context': TYPED}, expected_active="secret") is False
    assert sm.set_named_chat_settings("secret", {'custom_context': TYPED}) is False
    assert_sealed_and_clean(sm)
    assert CANARY not in json.dumps(sm.read_chat_settings("desk"))


def test_a_draft_typed_in_the_private_chat_is_not_taken_in_after_the_lock(rig):
    from core.routes.chat import _private_draft_elsewhere
    sm = rig.session_manager
    assert sm.set_active_chat("secret")
    assert pv.lock("user") is True
    assert _private_draft_elsewhere(sm, "secret", None) is True
    assert _private_draft_elsewhere(sm, "secret", "desk") is True


# ── a storm ──

@pytest.mark.parametrize("seed", [1, 7, 23, 101])
def test_lock_unlock_storm_against_private_writers(rig, monkeypatch, seed):
    """Hundreds of steps in a seeded random order: a private chat is taken,
    written to, let go, and the vault is locked and unlocked in between at
    every point of that. Whatever the order: a write either lands encrypted
    or is refused, nothing private is plaintext at rest right after any lock,
    and every write that reported success is in the chat exactly once.

    One thread on purpose. This store opens a connection per call, and many
    threads doing that at once is its known close hang (a separate, owed
    fix); the threaded cases are the scenarios above, two threads each."""
    import random
    from core.chat.chat import ChatBusy
    monkeypatch.setattr(pv, 'STOP_WAIT_S', 0.01)
    sm, rnd = rig.session_manager, random.Random(seed)
    held, written, n = [], 0, 0

    def take():
        try:
            held.append(rig.begin_stream("secret", exclusive=False)[1])
        except ChatBusy:
            pass

    def write():
        nonlocal written, n
        n += 1
        if sm.append_messages_to_chat("secret", [{"role": "user", "content": f"{TYPED} #{n}"}],
                                      max_wait_if_streaming=0.01):
            written += 1

    def let_go():
        if held:
            rig.end_stream(held.pop(rnd.randrange(len(held))), "secret")
            _idle_seal_done()        # the last one back may wake a waiting idle seal: one thread at a time

    def lock():
        pv.lock("user")
        assert not pv.vault_unlocked()
        assert CANARY.encode() not in _at_rest(sm), f"plaintext at rest right after a lock (seed {seed})"

    def idle():
        pv._last_activity = 0.0
        pv._on_idle()

    steps = [take, write, write, let_go, lock, idle, lambda: pv.unlock("changeme")]
    for _ in range(300):
        rnd.choice(steps)()
    while held:
        let_go()
    _idle_seal_done()                # a waiting idle seal runs on its own thread when the last turn ends
    pv.lock("user")
    assert written > 0, "the storm never wrote anything"
    assert_sealed_and_clean(sm)
    kept = _unlocked_rows(sm, "secret")
    assert kept.count(CANARY) == written, "every write that reported success is there, once"


# ── what the web API hands out afterwards ──

def test_the_web_api_after_a_lock_in_the_middle_of_a_private_reply(rig, client, mock_system):
    """Every read door a browser tab uses, asked right after the seal: none
    may hand back the private words, list the private chat, or answer for it
    by name. The PUT a mid-typing sidebar would send is refused too."""
    sm = rig.session_manager
    mock_system.llm_chat.session_manager = sm
    mock_system.llm_chat.get_active_chat.side_effect = sm.get_active_chat_name
    assert sm.set_active_chat("secret")
    t = Turn(rig).start()
    assert pv.lock("user") is True and t.done.wait(2)
    c, csrf = client
    seen = {}
    for url in ('/api/chats', '/api/chats?stats=1', '/api/chats?slim=1', '/api/history',
                '/api/history?chat=secret', '/api/history/raw', '/api/chats/active',
                '/api/chats/secret/settings', '/api/chats/search?q=CANARY',
                '/api/chats/search?q=secret', '/api/chats/secret/export'):
        r = c.get(url)
        seen[url] = (r.status_code, r.text)
    blob = json.dumps(seen)
    assert CANARY not in blob, [u for u, (_, body) in seen.items() if CANARY in body]
    assert seen['/api/chats'][0] == 200
    assert 'secret' not in [x['name'] for x in json.loads(seen['/api/chats'][1])['chats']]
    for url in ('/api/history?chat=secret', '/api/chats/secret/settings', '/api/chats/secret/export'):
        assert seen[url][0] in (403, 404, 409), (url, seen[url][0])
    r = c.put('/api/chats/secret/settings', json={'settings': {'custom_context': TYPED}},
              headers={'X-CSRF-Token': csrf})
    assert r.status_code >= 400, "a save typed for the sealed chat must be refused"
    assert_sealed_and_clean(sm)
