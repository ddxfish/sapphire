"""Her words are spoken in the voice of the chat they belong to (v3 rung 4: R4-6a, then 6d leg 5).

Each chat keeps its own voice, speed and pitch. The chat switch used to write
the OPEN chat's onto the one shared speech client, and everything that named
no chat spoke in it: a turn in another chat that spoke after its stream ended,
and also every reply of the open chat itself, the wake word, her speaking
tools, the test button, a task with no chat. R4-6a made the callers that
already named their chat (for the privacy gate) carry its voice too. Leg 5
took the voice off the client: the switch writes none, and

    what the caller gave  >  the chat the words belong to  >  the house voice

where "the chat" is the one the caller named, else the chat of the turn this
is called in (a chat by name, or the open chat's own turn), and the house
voice is what a new chat would speak in. Nothing is read from the chat on
screen unless the words are its own. One reader: tts.utils.voice_of.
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
    t.house, t.temp_dir = (lambda: {'voice': 'af_heart', 'speed': 1.3, 'pitch': 0.98}), None    # the house voice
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


def test_words_with_no_chat_named_are_spoken_in_the_house_voice():
    t = _client()
    _speak(t, 'Hello there, friend.')
    assert t.spoke == [('af_heart', 1.3, 0.98)]


def test_a_chat_that_sets_only_a_voice_takes_the_house_speed_and_pitch():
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


def test_render_for_no_chat_is_the_house_voice():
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


def test_no_chat_at_all_streams_in_the_house_voice():
    engine = _Engine()
    _say(StreamingTTSPump(system=_system(engine)))
    assert set(engine.calls) == {('af_heart', 1.3)}


def test_a_chats_voice_the_engine_makes_nothing_with_degrades_to_the_house_voice(in_a_turn):
    """It was bound over the default itself, so the retry asked for the same dead voice: silence."""
    engine = _Engine(mute={'bf_emma'})
    out = _say(StreamingTTSPump(system=_system(engine)), "One whole sentence here.")
    assert ('af_heart', 0.9) in engine.calls, "the second try is the house voice, at the chat's speed"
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


def test_a_task_that_ran_in_no_chat_leaves_the_voice_to_the_house():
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
        ex._deliver({'name': 't'}, 'The answer.', False, None, True, True)      # no chat: the house voice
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


# ── leg 5: the open chat's own turn, and the house voice ──

OPEN = {'voice': 'am_adam', 'speed': 1.1, 'pitch': 1.05}        # the chat on screen


@pytest.fixture
def open_chat(monkeypatch):
    """The chat on screen has a voice of its own. Returns its live settings:
    change them and the store answers with the change."""
    live = dict(OPEN)
    sm = SimpleNamespace(get_chat_settings=lambda: dict(live))
    from core import api_fastapi
    monkeypatch.setattr(api_fastapi, 'get_system', lambda: SimpleNamespace(llm_chat=SimpleNamespace(session_manager=sm)))
    return live


@pytest.fixture
def in_its_own_turn(open_chat):
    """Inside the open chat's own turn: it wears its own brain, and no chat is
    named (core/chat/stream_brain.py set_own)."""
    token = stream_brain.set_own({'system_prompt': 'x', 'tools': None})
    yield open_chat
    stream_brain.reset_own(token)


def test_the_open_chats_own_turn_speaks_in_its_chats_voice(in_its_own_turn):
    """Her speaking tools inside the turn (a device's `say`, a voice note)
    and anything else that speaks there with no chat named."""
    t = _client()
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        assert t.speak_sync('Hello there, friend.') is True
        audio, kind = t.render('Hello there, friend.')
    assert t.spoke == [('am_adam', 1.1, 1.05)]
    assert audio and t._provider.generate.call_args.args[1:] == ('am_adam', 1.1)
    assert t._provider.generate.call_args.kwargs == {'pitch': 1.05}


def test_the_open_chats_own_turn_streams_in_its_chats_voice(in_its_own_turn):
    """Every typed reply and every hands-free reply in the open chat: the
    pump is built with no chat named, and the switch no longer leaves the
    chat's voice on the client for it to find."""
    engine = _Engine()
    pump = StreamingTTSPump(system=_system(engine))
    _say(pump)
    assert engine.calls and set(engine.calls) == {('am_adam', 1.1)}
    assert pump._pitch == 1.05


def test_a_voice_she_sets_mid_reply_is_heard_in_the_rest_of_it(in_its_own_turn):
    """Her set_voice tool saves the chat's setting and nothing else. The pump
    reads the chat for each chunk, so the next words are in the new voice."""
    engine = _Engine()
    pump = StreamingTTSPump(system=_system(engine), split_override='sentence')
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        list(pump.push("One whole sentence here. And another one after it. "))
        in_its_own_turn['voice'] = 'bf_emma'
        list(pump.push("Then a third one comes along. And a fourth to end on. "))
        list(pump.flush_and_close())
    voices = [voice for voice, _ in engine.calls]
    assert voices[0] == 'am_adam' and voices[-1] == 'bf_emma', voices


def test_with_no_turn_and_no_chat_named_it_is_the_house_voice_not_the_screens(open_chat):
    """The test button, a setup line, /api/tts play, a chatless task: they
    spoke in whatever chat was on screen (its voice sat on the client)."""
    t = _client()
    _speak(t, 'Hello there, friend.')
    assert t.spoke == [('af_heart', 1.3, 0.98)]
    engine = _Engine()
    _say(StreamingTTSPump(system=_system(engine)))
    assert set(engine.calls) == {('af_heart', 1.3)}


def test_a_turn_in_a_chat_by_name_is_never_the_open_chats(in_its_own_turn):
    """Both carriers set (cannot happen, but the order is the rule): the chat by name wins."""
    token = stream_brain.set_override({'chat': 'den', 'settings': dict(DEN)})
    try:
        t = _client()
        with patch('core.voice_privacy.tts_gate_reason', return_value=''):
            t.speak_sync('Hello there, friend.')
        assert t.spoke == [('bf_emma', 0.9, 1.1)]
    finally:
        stream_brain.reset_override(token)


# the house voice

def test_the_house_voice_is_what_a_new_chat_would_speak_in(monkeypatch):
    from core.chat import history
    from core.tts.utils import house_voice
    monkeypatch.setattr(history, 'get_user_defaults', lambda: {'voice': 'bf_emma', 'speed': 1.0, 'pitch': 1.2, 'prompt': 'p'})
    assert house_voice() == {'voice': 'bf_emma', 'speed': 1.0, 'pitch': 1.2}
    engine = SimpleNamespace(SPEED_MIN=0.5, SPEED_MAX=1.2)
    monkeypatch.setattr(history, 'get_user_defaults', lambda: {'voice': 'bf_emma', 'speed': 3})
    assert house_voice(engine) == {'voice': 'bf_emma', 'speed': 1.2, 'pitch': 0.98}, "held to the engine, a missing field is the factory one"


def test_the_house_voice_is_always_whole(monkeypatch):
    from core.chat import history
    from core.tts.utils import house_voice
    factory = {'voice': 'af_heart', 'speed': 1.3, 'pitch': 0.98}
    for bad in ({}, None, {'voice': '', 'speed': 'fast', 'pitch': None}, {'voice': 7, 'speed': 0, 'pitch': True}):
        monkeypatch.setattr(history, 'get_user_defaults', lambda bad=bad: bad)
        assert house_voice() == factory, bad
    def broken():
        raise OSError('the defaults file is unreadable')
    monkeypatch.setattr(history, 'get_user_defaults', broken)
    assert house_voice() == factory


def test_the_house_voice_is_checked_against_the_engine_in_use(monkeypatch):
    from core.chat import history
    from core.tts.utils import house_voice
    monkeypatch.setattr(history, 'get_user_defaults', lambda: {'voice': '21m00Tcm4TlvDq8ikWAM'})     # an ElevenLabs id, on Kokoro
    assert house_voice()['voice'] == 'af_heart'


def test_the_factory_house_voice_is_the_factory_new_chat_voice():
    """Two lists of the same three numbers: they must not drift apart."""
    from core.chat.history import _STATIC_SYSTEM_DEFAULTS as chat
    from core.tts.utils import _HOUSE
    assert _HOUSE == {k: chat[k] for k in ('voice', 'speed', 'pitch')}


# the client keeps none, and nothing writes one

def _real_client(monkeypatch, provider=None):
    monkeypatch.setattr(tc.TTSClient, "_init_output_device", lambda self: None)
    provider = provider or MagicMock(SPEED_MIN=0.5, SPEED_MAX=2.0)
    client = tc.TTSClient(provider=provider)
    provider.reset_mock()
    return client, provider


def test_a_client_is_born_with_no_voice_of_its_own(monkeypatch):
    client, _ = _real_client(monkeypatch)
    assert not {'voice_name', 'speed', 'pitch_shift'} & set(vars(client))
    house = client.house()
    assert (client.voice_name, client.speed, client.pitch_shift) == (house['voice'], house['speed'], house['pitch'])


def test_opening_a_chat_writes_no_voice_and_tells_the_engine_which_is_coming(monkeypatch):
    """The whole of the switch's voice leg now: Piper fetches a voice it does
    not have before her first words. The house voice is what it was."""
    from core import api_fastapi
    client, engine = _real_client(monkeypatch)
    before = client.house()
    system = MagicMock()
    system.tts = client
    monkeypatch.setattr(api_fastapi, '_apply_prompt_setting', lambda *a: None)
    monkeypatch.setattr(api_fastapi, '_apply_chat_settings_rest', lambda *a: None)
    api_fastapi._apply_chat_settings_unlocked(system, {'voice': 'bf_emma', 'speed': 0.7, 'pitch': 1.4})
    engine.on_voice_selected.assert_called_once_with('bf_emma')
    assert client.house() == before
    api_fastapi._apply_chat_settings_unlocked(system, {'speed': 0.7})       # no voice in it: nothing to tell
    assert engine.on_voice_selected.call_count == 1


def test_nothing_in_the_tree_writes_a_voice_onto_the_client():
    """Not the switch, not her tool, not boot, not a provider swap, not a
    plugin. A write here is "the voice of the chat on screen" coming back."""
    import re
    from pathlib import Path
    root = Path(tc.__file__).resolve().parents[2]
    files = [root / 'sapphire.py', *root.glob('core/**/*.py'), *root.glob('functions/**/*.py'),
             *root.glob('interfaces/**/*.py')]
    write = re.compile(r"tts\.set_(voice|speed|pitch)\(|tts\.(voice_name|speed|pitch_shift)\s*=[^=]")
    found = []
    for path in files:
        if 'tests' in path.parts or path.name == 'tts_client.py':
            continue
        for n, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
            if write.search(line) and not line.lstrip().startswith('#'):
                found.append(f"{path.relative_to(root)}:{n}: {line.strip()}")
    assert found == []


def test_her_set_voice_tool_saves_the_chats_setting_and_retunes_nothing(monkeypatch):
    from functions import meta
    client, engine = _real_client(monkeypatch)
    engine.list_voices.return_value = [{'voice_id': 'bf_emma', 'name': 'Emma', 'category': 'British'}]
    before = client.house()
    saved = []
    sm = SimpleNamespace(_effective_chat_name=lambda: 'default', get_chat_settings=lambda: dict(OPEN),
                         update_chat_settings=lambda updates, expected_active=None: saved.append(dict(updates)) or True)
    system = SimpleNamespace(tts=client, llm_chat=SimpleNamespace(session_manager=sm))
    monkeypatch.setattr(meta, '_system', lambda: system)
    said = []
    with patch('core.event_bus.publish', lambda event, data=None, **kw: said.append((event, data))):
        text, ok = meta._set_voice({'name': 'Emma', 'speed': 0.8})
    assert ok and saved == [{'voice': 'bf_emma', 'speed': 0.8}]
    assert client.house() == before
    engine.on_voice_selected.assert_called_once_with('bf_emma')
    assert [data['settings'] for _, data in said] == [{'voice': 'bf_emma', 'speed': 0.8}]


# the wake word's own words

def _wake_door(lands, settings):
    from sapphire import VoiceChatSystem
    door = VoiceChatSystem.__new__(VoiceChatSystem)
    door.tts = MagicMock()
    sm = MagicMock()
    sm.get_landing_chat_name.return_value = lands
    sm.get_settings_for.side_effect = settings
    door.llm_chat = SimpleNamespace(session_manager=sm)
    return door, sm


def test_a_wake_error_is_spoken_in_the_voice_of_the_chat_the_wake_word_lands_in():
    """"I didn't hear anything" came in whatever voice the client held; the
    reply to the same wake word comes in the landing chat's."""
    door, sm = _wake_door('den', lambda chat: dict(DEN))
    door.speak_error('no_speech_captured')
    sm.get_settings_for.assert_called_once_with('den')
    door.tts.speak.assert_called_once_with("I didn't hear anything.", chat_settings=DEN)


def test_a_wake_error_with_no_readable_chat_names_none():
    """None is the client's own resolution: the gate judges the effective
    chat, the voice is the house's. The error is still spoken."""
    def unreadable(chat):
        raise RuntimeError('store down')
    door, _ = _wake_door('den', unreadable)
    door.speak_error('speech')
    door.tts.speak.assert_called_once_with("No speech heard", chat_settings=None)
