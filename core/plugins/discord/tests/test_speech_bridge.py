from types import SimpleNamespace
import struct
import wave
import io

import pytest

from plugins.discord.sapphire.speech_bridge import SapphireSpeechBridge


class FakeWhisper:
    def __init__(self):
        self.last_path = None

    def transcribe_file(self, path):
        self.last_path = path
        return 'hello voice'

    def is_available(self):
        return True


class _FakeSegment:
    def __init__(self, text, *, no_speech_prob=0.0, avg_logprob=0.0):
        self.text = text
        self.no_speech_prob = no_speech_prob
        self.avg_logprob = avg_logprob


class FakeWhisperWithModel(FakeWhisper):
    def __init__(self, segments=None):
        super().__init__()
        self.model = _FakeWhisperModel(segments or [_FakeSegment('hello voice')])
        self._lock = None


class _FakeWhisperModel:
    def __init__(self, segments):
        self._segments = segments

    def transcribe(self, path, **params):
        return self._segments, None


class FakeTts:
    def generate_audio_data(self, text):
        return f'audio:{text}'.encode()


class FakeSystem:
    def __init__(self):
        self.whisper_client = FakeWhisper()
        self.tts = FakeTts()


class FakePluginLoader:
    pass


def _tiny_wav() -> bytes:
    buffer = io.BytesIO()
    frames = struct.pack('<400h', *([5000, -5000] * 200))
    with wave.open(buffer, 'wb') as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(frames)
    return buffer.getvalue()


def test_speech_bridge_transcribes_wav_via_system():
    system = FakeSystem()
    bridge = SapphireSpeechBridge(object())
    bridge._system = lambda: system
    result = bridge.transcribe_audio(_tiny_wav())
    assert result['text'] == 'hello voice'
    assert system.whisper_client.last_path


def test_speech_bridge_uses_model_path_when_available():
    pytest.importorskip('soundfile')
    system = FakeSystem()
    system.whisper_client = FakeWhisperWithModel()
    bridge = SapphireSpeechBridge(object())
    bridge._system = lambda: system
    result = bridge.transcribe_audio(_tiny_wav())
    assert result['text'] == 'hello voice'


def test_speech_bridge_rejects_near_silent_wav():
    pytest.importorskip('soundfile')
    system = FakeSystem()
    bridge = SapphireSpeechBridge(object())
    bridge._system = lambda: system
    silent = io.BytesIO()
    with wave.open(silent, 'wb') as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(b'\x00\x00' * 200)
    result = bridge.transcribe_audio(silent.getvalue())
    assert result['text'] == ''


def test_speech_bridge_synthesizes_via_system():
    system = FakeSystem()
    bridge = SapphireSpeechBridge(object())
    bridge._system = lambda: system
    result = bridge.synthesize_speech('test')
    assert result['audio_bytes'] == b'audio:test'


class _GatedTts:
    """A speech client with the gated door (render), as the real one has."""
    def __init__(self):
        self.rendered = []

    def generate_audio_data(self, text):
        raise AssertionError("the raw engine: no privacy gate, and the open chat's voice")

    def render(self, text, chat_settings=None):
        self.rendered.append((text, chat_settings))
        if (chat_settings or {}).get('private_chat'):
            return None, "This chat is private and the voice engine is a cloud one."
        return f'audio:{text}'.encode(), 'audio/wav'


def _gated_bridge(chats):
    system = FakeSystem()
    system.tts = _GatedTts()
    system.llm_chat = SimpleNamespace(session_manager=SimpleNamespace(get_settings_for=lambda name: chats.get(name)))
    bridge = SapphireSpeechBridge(object())
    bridge._system = lambda: system
    return bridge, system


def test_the_batch_fallback_goes_through_the_gated_door_with_the_calls_chat():
    """It called the raw engine: when a private chat's streamed reply was withheld
    from a cloud voice, this fallback sent the same words to it, and in the voice
    of whatever chat was open (v3 R4-6a)."""
    call_chat = {'voice': 'bf_emma', 'private_chat': False}
    bridge, system = _gated_bridge({'vc-room': call_chat})
    assert bridge.synthesize_speech('Talk soon.', chat='vc-room')['audio_bytes'] == b'audio:Talk soon.'
    assert system.tts.rendered == [('Talk soon.', call_chat)]


def test_the_batch_fallback_makes_nothing_for_a_private_chat_or_one_it_cannot_read():
    bridge, system = _gated_bridge({'secret': {'private_chat': True}})
    assert bridge.synthesize_speech('Talk soon.', chat='secret')['audio_bytes'] == b''
    assert bridge.synthesize_speech('Talk soon.', chat='gone')['audio_bytes'] == b''
    assert system.tts.rendered[-1] == ('Talk soon.', {'private_chat': True})
