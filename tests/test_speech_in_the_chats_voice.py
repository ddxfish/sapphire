"""Her words are spoken in the voice of the chat that produced them (v3 rung 4, R4-6a).

Each chat keeps its own voice, speed and pitch. The chat switch writes the OPEN
chat's onto the one shared speech client, so a turn in another chat that spoke
after its stream ended (her unprompted line on the speakers, a wake-word line
that landed elsewhere, a Telegram voice note, a task) spoke in the open chat's
voice. Most of those callers already handed the client the producing chat's
settings, for the privacy gate. The voice now rides the same hand-off:

    what the caller gave  >  the producing chat's  >  the client's own

and the client's fields are never touched for it. One reader: tts.utils.voice_of.
"""
import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import config
from core.chat import stream_brain
from core.tts import tts_client as tc
from core.tts.stream_pump import StreamingTTSPump
from core.tts.utils import voice_of

DEN = {'voice': 'bf_emma', 'speed': 0.9, 'pitch': 1.1}          # another chat than the open one


@pytest.fixture(autouse=True)
def _local_engine(monkeypatch):
    monkeypatch.setattr(config, "TTS_PROVIDER", "kokoro", raising=False)
    monkeypatch.setattr(config, "STT_PROVIDER", "faster_whisper", raising=False)
    monkeypatch.setattr(config, "TTS_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TTS_LOCAL_PLAYBACK", True, raising=False)
    monkeypatch.setattr(config, "TTS_STREAMING_ENABLED", True, raising=False)


@pytest.fixture
def in_a_turn():
    """Run the test inside a turn in the chat `den` (its carrier is set)."""
    token = stream_brain.set_override({'chat': 'den', 'settings': dict(DEN)})
    yield
    stream_brain.reset_override(token)


# ── the one reader ──

def test_a_chats_voice_speed_and_pitch():
    assert voice_of(DEN) == {'voice': 'bf_emma', 'speed': 0.9, 'pitch': 1.1}


def test_what_a_chat_does_not_set_is_none():
    assert voice_of({}) == {'voice': None, 'speed': None, 'pitch': None}
    assert voice_of(None) == voice_of('nonsense') == voice_of({'private_chat': True})
    assert voice_of({'voice': '  ', 'speed': 'fast', 'pitch': True}) == {'voice': None, 'speed': None, 'pitch': None}
    assert voice_of({'speed': 0, 'pitch': -1})['speed'] is None


def test_a_phone_rules_voice_beats_the_chats_own():
    assert voice_of({'voice': 'af_heart', 'tts_voice': 'am_eric'})['voice'] == 'am_eric'


def test_a_voice_of_another_engine_becomes_this_engines_default(monkeypatch):
    monkeypatch.setattr(config, "TTS_PROVIDER", "kokoro", raising=False)
    eleven = '21m00Tcm4TlvDq8ikWAM'
    assert voice_of({'voice': eleven})['voice'] == 'af_heart'


def test_speed_is_held_to_the_engines_range_and_pitch_to_the_clients():
    engine = SimpleNamespace(SPEED_MIN=0.5, SPEED_MAX=1.2)
    assert voice_of({'speed': 3, 'pitch': 9}, engine) == {'voice': None, 'speed': 1.2, 'pitch': 2.0}
    assert voice_of({'speed': 3}, MagicMock())['speed'] == 3.0       # an engine that states no range


# ── the client: speak, speak_sync, render ──

def _client():
    t = tc.TTSClient.__new__(tc.TTSClient)
    t._provider = SimpleNamespace(generate=MagicMock(return_value=b'OggS....'), audio_content_type='audio/ogg',
                                  supports_pitch=True, supports_streaming=False, SPEED_MIN=0.5, SPEED_MAX=2.0)
    t.voice_name, t.speed, t.pitch_shift, t.temp_dir = 'af_heart', 1.3, 0.98, None
    t._generation = 0
    t._call = threading.local()
    t.audio_available = True
    t.should_stop = MagicMock()
    t.stop = MagicMock()
    t.spoke = []
    t._select_play_target = lambda: (lambda *a: t.spoke.append((t._cur('voice'), t._cur('speed'), t._cur('pitch'))))
    return t


def _speak(t, *args, **kw):
    """speak(), with its playback thread run to the end before returning."""
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        made = []
        real = tc.acting.spawn
        with patch.object(tc.acting, 'spawn', lambda **k: made.append(real(**k)) or made[-1]):
            ok = t.speak(*args, **kw)
        for thread in made:
            thread.join(5)
    return ok


def test_her_line_in_another_chat_is_spoken_in_that_chats_voice():
    t = _client()
    assert _speak(t, 'Hello there, friend.', chat_settings=DEN) is True
    assert t.spoke == [('bf_emma', 0.9, 1.1)]
    assert (t.voice_name, t.speed, t.pitch_shift) == ('af_heart', 1.3, 0.98), "the client's own are never touched"


def test_words_with_no_chat_named_are_spoken_in_the_clients_voice():
    t = _client()
    _speak(t, 'Hello there, friend.')
    assert t.spoke == [('af_heart', 1.3, 0.98)]


def test_a_chat_that_sets_only_a_voice_keeps_the_clients_speed_and_pitch():
    t = _client()
    _speak(t, 'Hello there, friend.', chat_settings={'voice': 'bf_emma'})
    assert t.spoke == [('bf_emma', 1.3, 0.98)]


def test_inside_a_turn_the_turns_chat_is_the_producing_chat(in_a_turn):
    t = _client()
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        assert t.speak_sync('Hello there, friend.') is True
    assert t.spoke == [('bf_emma', 0.9, 1.1)]


def test_the_voice_of_one_call_does_not_stay_on_the_thread():
    t = _client()
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        t.speak_sync('Hello there, friend.', chat_settings=DEN)
        t.speak_sync('And once more now.', chat_settings={'private_chat': False})
    assert t.spoke == [('bf_emma', 0.9, 1.1), ('af_heart', 1.3, 0.98)]


def test_a_tasks_own_voice_beats_the_chats_field_by_field():
    t = _client()
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        t.speak_sync('Hello there, friend.', chat_settings=DEN, voice={'voice': 'am_adam', 'speed': None, 'pitch': ''})
    assert t.spoke == [('am_adam', 0.9, 1.1)]


def test_render_speaks_in_the_producing_chats_voice():
    t = _client()
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        assert t.render('Hello there, friend.', chat_settings=DEN)[0] == b'OggS....'
    text, voice, speed = t._provider.generate.call_args.args
    assert (voice, speed, t._provider.generate.call_args.kwargs) == ('bf_emma', 0.9, {'pitch': 1.1})


def test_render_keeps_a_speakers_own_voice():
    """A persona at the MCP door, a chat-room seat: what the caller gives wins."""
    t = _client()
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        t.render('Hello there, friend.', chat_settings=DEN, voice='am_adam', speed=1.0)
    text, voice, speed = t._provider.generate.call_args.args
    assert (voice, speed, t._provider.generate.call_args.kwargs) == ('am_adam', 1.0, {'pitch': 1.1})


def test_render_for_no_chat_keeps_the_clients_voice():
    t = _client()
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        t.render('Hello there, friend.', chat_settings={'private_chat': False})
    text, voice, speed = t._provider.generate.call_args.args
    assert (voice, speed) == ('af_heart', 1.3)


# ── the stream pump ──

class _Engine:
    audio_content_type = "audio/ogg"
    supports_streaming = True
    SPEED_MIN, SPEED_MAX = 0.5, 2.0

    def __init__(self, mute=()):
        self.calls, self.mute = [], set(mute)

    def generate(self, text, voice, speed):
        self.calls.append((voice, speed))
        return b'' if voice in self.mute else b"OGGS\x00fake"


def _system(engine):
    system = MagicMock()
    system.tts._provider = engine
    system.tts.voice_name, system.tts.speed, system.tts.pitch_shift = 'af_heart', 1.3, 0.98
    return system


def _say(pump, text="One whole sentence here. And another one after it."):
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        out = list(pump.push(text)) + list(pump.flush_and_close())
    return out


def test_a_turn_in_its_own_chat_streams_in_that_chats_voice(in_a_turn):
    engine = _Engine()
    _say(StreamingTTSPump(system=_system(engine)))
    assert engine.calls and set(engine.calls) == {('bf_emma', 0.9)}


def test_replay_with_its_chat_named_streams_in_that_chats_voice():
    """/api/tts/stream hands the pump the named chat's settings: a request, no turn."""
    engine = _Engine()
    _say(StreamingTTSPump(system=_system(engine), chat_settings=dict(DEN)))
    assert engine.calls and set(engine.calls) == {('bf_emma', 0.9)}


def test_a_seats_own_voice_beats_the_chats():
    engine = _Engine()
    _say(StreamingTTSPump(system=_system(engine), chat_settings=dict(DEN), voice_override='am_adam', speed_override=1.0))
    assert set(engine.calls) == {('am_adam', 1.0)}


def test_no_chat_at_all_streams_in_the_clients_voice():
    engine = _Engine()
    _say(StreamingTTSPump(system=_system(engine)))
    assert set(engine.calls) == {('af_heart', 1.3)}


def test_a_chats_voice_the_engine_makes_nothing_with_degrades_to_the_clients(in_a_turn):
    """It was bound over the default itself, so the retry asked for the same dead voice: silence."""
    engine = _Engine(mute={'bf_emma'})
    out = _say(StreamingTTSPump(system=_system(engine)), "One whole sentence here.")
    assert ('af_heart', 0.9) in engine.calls, "the second try is the client's voice, at the chat's speed"
    assert any(ev.get('type') == 'tts_chunk' for ev in out), "she is heard"


def test_the_stream_start_hook_is_told_the_voice_it_will_hear(in_a_turn):
    from core.hooks import hook_runner
    snapshot = dict(hook_runner._hooks)
    hook_runner._hooks.clear()
    hook_runner._sorted.clear()
    try:
        seen = []
        hook_runner.register("tts_stream_start", lambda ev: seen.append(dict(ev.metadata)), plugin_name="t")
        _say(StreamingTTSPump(system=_system(_Engine())))
        assert (seen[0]['voice'], seen[0]['speed']) == ('bf_emma', 0.9)
    finally:
        hook_runner._hooks.clear()
        hook_runner._sorted.clear()
        hook_runner._hooks.update(snapshot)


# ── the doors that name a chat ──

class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


@pytest.fixture
def routes(monkeypatch):
    import core.api_fastapi  # noqa: F401 (the route module imports from it; this order avoids the cycle)
    import core.routes.tts as tts_routes
    from core import voice_privacy as vp
    monkeypatch.setattr(tts_routes, 'check_endpoint_rate', lambda *a, **k: None)
    monkeypatch.setattr(vp, 'tts_gate_reason', lambda s=None: '')
    return tts_routes


def _system_with(chats):
    system = MagicMock()
    system.llm_chat.session_manager.get_settings_for = lambda name: chats.get(name)
    system.tts.render = MagicMock(return_value=(b'OggS....', 'audio/ogg'))
    system.tts.generate_audio_data = MagicMock(return_value=b'OggS....')
    system.tts.audio_content_type = 'audio/ogg'
    system.tts._provider = SimpleNamespace(SPEED_MIN=0.5, SPEED_MAX=2.0)
    return system


def test_the_browsers_whole_reply_names_its_chat_to_the_speech_door(routes):
    """It named the chat for its own gate only: render then judged the OPEN chat
    again, and spoke in the open chat's voice."""
    system = _system_with({'den': dict(DEN)})
    asyncio.run(routes.handle_tts_speak(_Req({'text': 'hello world', 'output_mode': 'file', 'chat': 'den'}),
                                        _=None, system=system))
    assert system.tts.render.call_args.kwargs['chat_settings'] == DEN
    assert system.tts.render.call_args.kwargs['voice'] is None, "none in the request: the chat's, inside render"


def test_the_browsers_whole_reply_with_no_chat_named_is_the_effective_chats(routes):
    system = _system_with({})
    asyncio.run(routes.handle_tts_speak(_Req({'text': 'hello world', 'output_mode': 'file'}), _=None, system=system))
    assert system.tts.render.call_args.kwargs['chat_settings'] is None


def test_a_chat_that_cannot_be_read_is_private_at_the_speech_door(routes):
    system = _system_with({})
    asyncio.run(routes.handle_tts_speak(_Req({'text': 'hello world', 'output_mode': 'file', 'chat': 'gone'}),
                                        _=None, system=system))
    assert system.tts.render.call_args.kwargs['chat_settings'] == {'private_chat': True}


def test_a_preview_for_a_named_chat_fills_what_the_request_left_out(routes):
    system = _system_with({'den': dict(DEN)})
    asyncio.run(routes.tts_preview(_Req({'text': 'hello world', 'chat': 'den', 'speed': 1.5}), _=None, system=system))
    assert system.tts.generate_audio_data.call_args.kwargs == {'voice': 'bf_emma', 'speed': 1.5, 'pitch': 1.1}


def test_a_preview_with_no_chat_is_what_the_request_said(routes):
    system = _system_with({})
    asyncio.run(routes.tts_preview(_Req({'text': 'hello world', 'voice': 'am_adam'}), _=None, system=system))
    assert system.tts.generate_audio_data.call_args.kwargs == {'voice': 'am_adam', 'speed': None, 'pitch': None}


# ── a task ──

def _executor():
    from core.continuity.executor import ContinuityExecutor
    ex = ContinuityExecutor.__new__(ContinuityExecutor)
    ex.system = SimpleNamespace(tts=SimpleNamespace(_provider=SimpleNamespace(SPEED_MIN=0.5, SPEED_MAX=2.0),
                                                    voice_name='af_heart', speed=1.3, pitch_shift=0.98))
    return ex


def test_a_task_with_no_voice_of_its_own_speaks_in_its_chats_voice():
    assert _executor()._task_voice({'name': 't'}, DEN) == {'voice': 'bf_emma', 'speed': 0.9, 'pitch': 1.1}


def test_a_tasks_own_voice_fields_win_over_its_chats():
    said = _executor()._task_voice({'voice': 'am_adam', 'pitch': 1.0}, DEN)
    assert said == {'voice': 'am_adam', 'speed': 0.9, 'pitch': 1.0}


def test_a_task_that_ran_in_no_chat_leaves_the_voice_to_the_client():
    assert _executor()._task_voice({'name': 't'}) == {'voice': None, 'speed': None, 'pitch': None}


def test_a_tasks_spoken_answer_carries_its_chats_voice_to_both_speakers():
    ex = _executor()
    ex.system.tts.speak_sync = MagicMock()
    ex._deliver({'name': 't'}, 'The answer.', False, None, True, False, chat_settings=DEN)
    assert ex.system.tts.speak_sync.call_args.kwargs['voice'] == {'voice': 'bf_emma', 'speed': 0.9, 'pitch': 1.1}
    with patch('core.continuity.executor.publish') as publish:
        ex._deliver({'name': 't'}, 'The answer.', False, None, True, True, chat_settings=DEN)
    payload = publish.call_args.args[1]
    assert (payload['voice'], payload['speed'], payload['pitch']) == ('bf_emma', 0.9, 1.1)
    with patch('core.continuity.executor.publish') as publish:
        ex._deliver({'name': 't'}, 'The answer.', False, None, True, True)      # no chat: the client's, as before
    payload = publish.call_args.args[1]
    assert (payload['voice'], payload['speed'], payload['pitch']) == ('af_heart', 1.3, 0.98)


# ── the doors that already named their chat for the gate: the voice now rides with it ──

def test_the_doors_that_speak_after_their_turn_hand_over_the_producing_chat():
    import inspect
    import sapphire
    from core import cadence
    from core.devices import voice
    assert "system.tts.speak(final, chat_settings=gate_settings)" in inspect.getsource(cadence)
    assert "self.tts.speak(response_text, chat_settings=self._settings_of(_chat_name))" in inspect.getsource(sapphire)
    assert "tts.render(text, chat_settings=_speaking_for.get()" in inspect.getsource(voice.render)
