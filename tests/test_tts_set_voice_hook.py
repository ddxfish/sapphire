"""TTSClient.warm -> provider.on_voice_selected (core, 2026-06-16; v3 rung 4-6d).

A provider that needs to get a voice ready before the first words (Piper
fetching a model) opts in with on_voice_selected. It used to hang off
TTSClient.set_voice, which the chat switch called to write the open chat's
voice onto the shared client. The client holds no voice any more, so the
chat switch and her set_voice tool call warm(), which sets nothing. The call
is isolated: a provider bug must not break opening a chat.

set_voice / set_speed / set_pitch stay as names for plugins that call them,
and set nothing.
"""
import logging
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def tts_client(monkeypatch):
    from core.tts.tts_client import TTSClient
    # Skip real audio-device probing in the test env
    monkeypatch.setattr(TTSClient, "_init_output_device", lambda self: None)
    prov = MagicMock()
    client = TTSClient(provider=prov)
    prov.reset_mock()  # ignore anything touched during __init__
    return client, prov


def test_warm_notifies_provider_and_sets_nothing(tts_client):
    client, prov = tts_client
    before = client.house()
    client.warm("en_US-lessac-low")
    prov.on_voice_selected.assert_called_once_with("en_US-lessac-low")
    assert client.house() == before and client.voice_name == before['voice']


def test_warm_with_no_voice_does_not_notify(tts_client):
    client, prov = tts_client
    client.warm("")
    client.warm(None)
    prov.on_voice_selected.assert_not_called()


def test_warm_isolates_provider_exception(tts_client):
    client, prov = tts_client
    prov.on_voice_selected.side_effect = RuntimeError("boom")
    client.warm("en_US-amy-low")        # exception swallowed


def test_warm_provider_without_hook_is_fine(monkeypatch):
    """A provider without on_voice_selected (Kokoro/gtts/elevenlabs) must not error."""
    from core.tts.tts_client import TTSClient
    monkeypatch.setattr(TTSClient, "_init_output_device", lambda self: None)

    class _Bare:
        audio_content_type = "audio/ogg"
        SPEED_MIN, SPEED_MAX = 0.5, 2.0
        supports_streaming = False
        def generate(self, *a, **k): return b""
        def is_available(self): return True

    TTSClient(provider=_Bare()).warm("af_heart")


def test_the_old_setters_set_nothing_and_say_so(tts_client, caplog):
    """A plugin that still calls them is told in the log; nothing it passes is
    kept, the engine is not asked for anything, and no speech changes."""
    client, prov = tts_client
    before = client.house()
    with caplog.at_level(logging.WARNING):
        assert client.set_voice("bf_emma") is False
        assert client.set_speed(0.5) is False
        assert client.set_pitch(1.5) is False
    assert client.house() == before
    assert (client.voice_name, client.speed, client.pitch_shift) == (before['voice'], before['speed'], before['pitch'])
    prov.on_voice_selected.assert_not_called()
    assert caplog.text.count("sets nothing") == 3


def test_the_three_names_cannot_be_written(tts_client):
    """Nothing may put "the open chat's voice" back on the shared client."""
    client, _ = tts_client
    for name in ('voice_name', 'speed', 'pitch_shift'):
        with pytest.raises(AttributeError):
            setattr(client, name, 'x')
