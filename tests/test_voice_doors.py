"""The voice doors (v3 rung 4-5c): who is acting at each, and which chat each reads.

A voice door is a way her ears are reached without a typed turn: the wake word
on this computer's microphone, hands-free conversation (the desk microphone, a
browser tab's, a call), a board's screen following its chat, the `listen` an
MCP client asks for, and REST /api/chat (it shares the wake word's blocking
turn). Two rules, each pinned here:

  1. The person is named at the TOP of the door, before any chat, setting or
     gate is read for them. The threads that bring the audio are the house's
     and name nobody (core/acting.py).
  2. One chat per spoken turn: the chat the words LAND in (history.landing_chat:
     a chat room open on the screen, else the open chat). It is what the
     privacy gates judge, where the turn is queued, and what its events name.
"""
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from core import acting
from core.event_bus import Events

MIC = acting.Who(acting.ONE, 'voice')


# ── 1. who is acting ─────────────────────────────────────────────────────────

@pytest.mark.nobody_acting
def test_a_wake_is_the_microphone_owners_from_its_first_read(monkeypatch):
    """The listen thread names nobody. Her voice being stopped, the privacy
    gate, where the words land, the echo claim: all of it used to be read for
    nobody, and the owner was named only when the turn itself began."""
    from core.wakeword import wake_detector as wd
    det = wd.WakeWordDetector.__new__(wd.WakeWordDetector)
    det.system = SimpleNamespace(_web_active=False)
    seen = []
    det._stop_her_voice = lambda: seen.append(('stop', acting.who())) or False
    det.wake_word_detected = lambda: seen.append(('wake', acting.who()))
    det._reset_detection_state = lambda: None
    monkeypatch.setattr(wd.config, 'WAKE_WORD_ENABLED', True, raising=False)
    monkeypatch.setattr(wd, 'publish', lambda *a, **k: None)
    with patch('core.hooks.hook_runner.has_handlers', return_value=False):
        det._on_activation()
    assert seen == [('stop', MIC), ('wake', MIC)]
    assert acting.who() is None, "the listen thread is the house's again afterwards"


def _driver(**kw):
    from core.conversation.driver import ConversationDriver
    return ConversationDriver(MagicMock(), transcribe_fn=lambda p: 'x', sink_factory=lambda: MagicMock(), **kw)


@pytest.mark.nobody_acting
def test_a_hands_free_session_is_its_starters_on_every_thread(two_people, monkeypatch):
    """The session keeps the person who started it. Its turns and its barge-ins
    arrive on the microphone's thread, where nobody is acting."""
    from core.conversation.driver import ConversationDriver
    with two_people.alice('browser'):
        d = _driver()
    assert d.person == 'alice'
    seen = []
    monkeypatch.setattr(ConversationDriver, '_run_turn_as_owner', lambda self, pcm: seen.append(acting.who()))
    d.system.cancel_generation.side_effect = lambda **k: seen.append(acting.who())
    d._run_turn(b'pcm')
    d._active_sink = None
    d._on_barge_in()
    assert seen == [acting.Who('alice', 'voice')] * 2 and acting.who() is None


@pytest.mark.nobody_acting
def test_a_call_keeps_the_person_its_line_was_opened_for(two_people):
    from core.conversation.manager import ConversationManager
    system = MagicMock()
    system.llm_chat.session_manager.get_settings_for.return_value = {}
    mgr = ConversationManager(system, gate=MagicMock())
    with two_people.bob('phone'):
        src = mgr.start_external(lambda driver, gate: SimpleNamespace(driver=driver), chat_name='default', session_id='b')
    assert src.driver.person == 'bob' == mgr.external['b']['person']


@pytest.mark.nobody_acting
def test_hands_free_resumed_at_boot_is_the_microphone_owners(monkeypatch):
    """Nobody is at the switch when a restart brings local mode back."""
    import config
    from core.conversation.manager import ConversationManager
    monkeypatch.setattr(config, 'CONVERSATION_LAST_MODE', 'local', raising=False)
    system = MagicMock()
    system.llm_chat.session_manager.boot_last_active = 'default'
    mgr = ConversationManager(system, gate=MagicMock())
    seen = []
    mgr.start_local = lambda: seen.append(acting.who()) or True
    with patch('core.prompt_vault.vault_exists', return_value=False):
        mgr.resume()
    assert seen == [MIC] and acting.who() is None


@pytest.mark.nobody_acting
def test_a_boards_screen_is_worked_out_as_its_owner(monkeypatch):
    """What a board's screen should show is its owner's chat. The screen sync
    and the health keeper's level check run on house threads."""
    from core.devices import glass, engine
    from core.devices.drivers import satellite
    seen = []
    monkeypatch.setattr(glass, 'wanted', lambda part: seen.append(acting.who())
                        or {'chat': 'default', 'scene': '', 'brain': '', 'trim': ''})
    row = {'id': 'pi2', 'enabled': True, 'parts': [{'driver': 'satellite', 'config': {}}]}
    monkeypatch.setattr(engine, 'rows', lambda: {'pi2': row})
    monkeypatch.setattr(engine, '_part_secrets', lambda *a: {})
    monkeypatch.setattr(engine, '_brief', lambda r: {'id': r['id']})
    screen = {'chat': 'default', 'brain': '', 'trim': ''}
    monkeypatch.setattr(satellite, '_health', lambda *a, **k: {'screen': screen})
    assert glass.sync('pi2') == []
    satellite.status({'id': 'pi2'}, {}, {})
    assert seen == [acting.Who(acting.ONE, 'device')] * 2 and acting.who() is None


# ── 2. which chat ────────────────────────────────────────────────────────────

def _wake_system(active='default', landing=None, reply='Hello'):
    """VoiceChatSystem with the blocking turn's own code and nothing else."""
    from sapphire import VoiceChatSystem
    s = VoiceChatSystem.__new__(VoiceChatSystem)
    s._processing_locks, s._processing_guard = {}, threading.Lock()
    s.llm_chat = MagicMock()
    s.llm_chat.get_active_chat.return_value = active
    sm = s.llm_chat.session_manager
    sm.get_active_chat_name.return_value = active
    sm.get_landing_chat_name.return_value = landing or active
    sm.get_settings_for.side_effect = lambda chat: {'chat': chat}

    def chat(query, on_event=None):
        if on_event:
            on_event({'type': 'content', 'text': reply})
        return reply
    s.llm_chat.chat.side_effect = chat
    s.llm_chat.pending_notices = []
    s.tts = MagicMock()
    return s


def _published(target):
    out = []
    return out, patch(target, side_effect=lambda et, data=None, **kw: out.append((et, data)))


def test_a_wake_turns_events_name_the_chat_it_runs_in():
    """No room open: the open chat, as it always was. Its reply is spoken
    after the turn, so the chat is named there too: its own voice speaks it
    (the shared client holds none, v3 rung 4-6d)."""
    s = _wake_system(active='default')
    out, pub = _published('sapphire.publish')
    with pub:
        assert s.process_llm_query('hi', voice_turn=True) == 'Hello'
    assert [et for et, _ in out] == ['voice_turn_start', 'voice_turn_chunk', 'voice_turn_end']
    assert {d['chat'] for _, d in out} == {'default'} and not any(d['foreign'] for _, d in out)
    s.tts.speak.assert_called_once_with('Hello', chat_settings={'chat': 'default'})


def test_a_wake_line_that_lands_in_a_room_is_not_framed_as_her_turn():
    """The words become the person's line in the room and the seats answer
    with their own turns (core/rooms.py). No turn of hers runs at this door:
    the events used to name the Chat view's chat as "not foreign", and a tab
    on the Chat view painted a bubble for a turn that never happened there."""
    s = _wake_system(active='default', landing='salon', reply='Posted to the room.')
    out, pub = _published('sapphire.publish')
    with pub, patch('core.rooms.is_room', side_effect=lambda c: c == 'salon'):
        assert s.process_llm_query('hi all', voice_turn=True) == 'Posted to the room.'
    assert out == []
    assert s.llm_chat.chat.call_args.kwargs.get('on_event') is None
    s.tts.speak.assert_not_called()


def test_a_wake_turn_landing_in_another_ordinary_chat_names_it_and_is_gated_by_it():
    """A surface that holds the landing for a chat that is not a room (the API
    allows it): the turn runs there, so its events say so, and the reply is
    judged by THAT chat's privacy, not the open chat's."""
    s = _wake_system(active='default', landing='den')
    out, pub = _published('sapphire.publish')
    with pub, patch('core.rooms.is_room', return_value=False):
        s.process_llm_query('hi', voice_turn=True)
    assert {d['chat'] for _, d in out} == {'den'} and all(d['foreign'] for _, d in out)
    s.tts.speak.assert_called_once_with('Hello', chat_settings={'chat': 'den'})


def test_the_wake_word_as_stop_button_mutes_the_open_chats_speech_and_no_call():
    """What plays on this computer's speakers is the open chat's reply. A
    call's voice is the caller's, never the wake word's to stop."""
    from core.wakeword.wake_detector import WakeWordDetector
    det = WakeWordDetector.__new__(WakeWordDetector)
    chat = MagicMock()
    chat.session_manager.get_active_chat_name.return_value = 'main'
    calls = MagicMock()
    calls.external_chats.return_value = set()
    det.system = SimpleNamespace(tts=SimpleNamespace(_is_playing=True, stop=MagicMock()), llm_chat=chat,
                                 _conversation_manager=calls)
    fired = []
    # no reply of this process is named: a pump another test left live in this worker, known to be an ordinary
    # chat's, made the stop an "ordinary" one that carries no chat name (this test then passed only alone)
    with patch('core.hooks.hook_runner.has_handlers', return_value=True), \
         patch('core.tts.stream_pump.stopped', return_value=[]), \
         patch('core.hooks.hook_runner.fire', side_effect=lambda name, ev: fired.append((name, ev.metadata))):
        assert det._stop_her_voice() is True
    chat.stop_tts_streams.assert_called_once_with(chat_name='main', exclude_chats=None)
    assert [(n, m['chat'], m['chat_wide'], m['stream_id']) for n, m in fired] == [('tts_stop', 'main', True, None)]

    calls.external_chats.return_value = {'main'}            # the open chat IS a live call
    chat.stop_tts_streams.reset_mock()
    assert det._stop_her_voice() is True                    # the speakers stopped...
    chat.stop_tts_streams.assert_not_called()               # ...the caller still hears her


def test_the_blocking_door_queues_on_the_landing_chat():
    """The wake word and REST /api/chat: one function, one queue."""
    from core.chat.chat import LLMChat
    llm = MagicMock()
    llm.session_manager.get_active_chat_name.return_value = 'default'
    llm.session_manager.get_landing_chat_name.return_value = 'salon'
    queued = []
    with patch('core.chat.inbox.turn', side_effect=lambda chat, fn, **kw: queued.append((chat, kw)) or 'note'):
        assert LLMChat.chat(llm, 'hello') == 'note'
    assert queued[0][0] == 'salon' and queued[0][1]['source'] == 'voice' and queued[0][1]['text'] == 'hello'


def test_a_blocking_turn_asked_for_while_another_runs_answers_nothing():
    """REST /api/chat during a wake turn: half a second, then None (the route
    answers {"response": null}). One blocking turn at a time for each PERSON
    (it was one lock for the house: v3 rung 4, the tail)."""
    s = _wake_system()
    s._processing_locks[acting.ONE] = threading.Lock()
    s._processing_locks[acting.ONE].acquire()
    out, pub = _published('sapphire.publish')
    with pub:
        assert s.process_llm_query('hi', True) is None
    s.llm_chat.chat.assert_not_called()
    assert out == []


def test_listen_asks_the_same_gate_as_the_wake_word(monkeypatch):
    """An MCP client's `listen` opens this room's microphone. A private chat
    room on the screen with a cloud transcriber refused the wake word and let
    the listen through: it judged the Chat view's chat instead."""
    from core.stt import listen
    system = SimpleNamespace(whisper_client=object(), whisper_recorder=object(), conversation_mode_enabled=False)
    asked = []
    monkeypatch.setattr('core.stt.utils.can_transcribe', lambda client: (True, ''))
    monkeypatch.setattr('core.routes.tts._stt_gate_for', lambda s: asked.append(s) or 'private chat, cloud speech')
    assert listen._refusal(system) == 'private chat, cloud speech'
    assert asked == [system]


# ── hands-free: one chat per turn ────────────────────────────────────────────

def _hands_free(active='desk', landing=None, events=None):
    from core.conversation.driver import ConversationDriver
    system = MagicMock()
    sm = system.llm_chat.session_manager
    sm.get_active_chat_name.return_value = active
    sm.get_landing_chat_name.return_value = landing or active
    sm.get_chat_settings.return_value = {}
    sm.get_settings_for.side_effect = lambda chat: {}
    stream = MagicMock()
    stream.cancel_flag = False
    stream.chat_stream.return_value = iter(events or [{'type': 'content', 'text': 'Hi'},
                                                      {'type': 'tts_chunk', 'audio_b64': 'x'}, {'type': 'done'}])
    system.llm_chat.queued_target.side_effect = lambda chat: None
    system.llm_chat.begin_stream.side_effect = lambda target, **kw: (stream, 'sid', target or active)
    sink = MagicMock()
    sink._worker = None
    d = ConversationDriver(system, transcribe_fn=lambda p: 'what is for dinner', sink_factory=lambda: sink)
    return d, system, sink


def _run(d, rooms=()):
    queued, out = [], []

    def turn(chat, fn, **kw):
        queued.append((chat, kw.get('source'), kw.get('text')))
        return 'Posted to the room.' if chat in rooms else fn()       # a room takes the words as a line: fn never runs
    with patch('core.chat.inbox.turn', side_effect=turn), \
         patch('core.rooms.is_room', side_effect=lambda chat: chat in rooms), \
         patch('core.conversation.driver.publish', side_effect=lambda et, data=None, **kw: out.append((et, data))), \
         patch('core.stt.utterance.heard', return_value=None), \
         patch('core.hooks.hook_runner.has_handlers', return_value=False), \
         patch('core.tts.tts_client.local_playback_on', return_value=True):
        d._run_turn(b'\x00\x00' * 1600)
    return queued, out


def test_a_hands_free_turn_queues_on_the_chat_it_was_heard_in_and_its_events_name_it():
    """The desk microphone used to publish its turn with no chat at all: every
    tab of every chat painted it, and nothing could say whose it was."""
    d, system, sink = _hands_free(active='desk')
    queued, out = _run(d)
    assert queued == [('desk', 'conversation', 'what is for dinner')]
    turn = [(et, data) for et, data in out if et in (Events.VOICE_TURN_START, Events.VOICE_TURN_CHUNK, Events.VOICE_TURN_END)]
    assert [et for et, _ in turn] == [Events.VOICE_TURN_START, Events.VOICE_TURN_CHUNK, Events.VOICE_TURN_END]
    assert {data['chat'] for _, data in turn} == {'desk'} and not any(data['foreign'] for _, data in turn)
    sink.start.assert_called_once()
    sink.finish.assert_called_once()


def test_hands_free_with_a_chat_room_open_puts_the_words_in_the_room():
    """Krem's vote A (2026-12-06). The room on the screen is where voice
    lands: the wake word and a satellite put their words there as the person's
    line, and hands-free ran its turn in the Chat view's chat behind the room
    instead, answered aloud by a chat nobody was looking at."""
    d, system, sink = _hands_free(active='desk', landing='salon')
    queued, out = _run(d, rooms={'salon'})
    assert queued == [('salon', 'conversation', 'what is for dinner')]
    system.llm_chat.begin_stream.assert_not_called()          # no turn of hers at this door
    sink.start.assert_not_called()                            # and nothing spoken here: the seats answer
    assert not [et for et, _ in out if str(et).startswith('voice_turn')]
    assert d._active_sink is None


def test_hands_free_is_judged_by_the_chat_the_words_land_in():
    """One chat per turn: the privacy gate reads the landing chat's settings
    (it read the Chat view's chat while the session's end was judged by the
    room). In a room only the way IN is judged: nothing is spoken at this door."""
    d, system, sink = _hands_free(active='desk', landing='salon')
    asked = []
    system.llm_chat.session_manager.get_settings_for.side_effect = lambda chat: asked.append(chat) or {'private_chat': True}
    with patch('core.voice_privacy.stt_gate_reason', return_value=''), \
         patch('core.voice_privacy.tts_gate_reason', return_value='cloud speech, private chat') as tts_gate:
        queued, out = _run(d, rooms={'salon'})
        assert queued and queued[0][0] == 'salon'             # local STT, private room: the line lands
        tts_gate.assert_not_called()
        d2, system2, sink2 = _hands_free(active='desk')       # no room: her reply would be spoken, so both ways count
        system2.llm_chat.session_manager.get_settings_for.side_effect = lambda chat: asked.append(chat) or {'private_chat': True}
        queued2, _ = _run(d2)
        assert queued2 == [] and tts_gate.called
    assert 'salon' in asked and 'desk' in asked
    system2.llm_chat.session_manager.get_chat_settings.assert_not_called()


def test_a_calls_turn_still_runs_in_its_own_chat_whatever_is_open():
    d, system, sink = _hands_free(active='desk')
    d._chat_name = 'call-7'
    queued, out = _run(d)
    assert queued == [('call-7', 'conversation', 'what is for dinner')]
    assert {data['chat'] for et, data in out if et == Events.VOICE_TURN_START} == {'call-7'}
    assert all(data['foreign'] for et, data in out if et == Events.VOICE_TURN_START)


def test_a_barge_in_during_her_last_words_cancels_her_own_chat_not_the_room():
    """Her answer is written, its audio is still playing, the person speaks
    over it. The driver had already forgotten which chat the turn ran in and
    fell back to where voice lands: with a room open, the ROOM's live turns
    were cancelled."""
    d, system, sink = _hands_free(active='desk', landing='salon')
    cancelled = []
    system.cancel_generation.side_effect = lambda **kw: cancelled.append(kw['chat_name'])
    sink.finish.side_effect = lambda: d._on_barge_in()        # the drain: the stream is over, the audio is not
    d._heard_in = ('desk', False)                             # the room opened after she began to answer
    with patch('core.voice_privacy.voice_lands', return_value=('desk', False)):
        _run(d)
    assert cancelled == ['desk']
    assert getattr(d, '_turn_chat', None) is None, "and forgotten once the turn is over"
