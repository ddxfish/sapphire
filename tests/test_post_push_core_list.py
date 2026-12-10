"""Proofs for bugs that are known, listed and not fixed yet (the pre-push hunt
of 2026-11-24; the list is tmp/core-v-2-16-7.txt, core was in code lock).
Each test asserts the RIGHT behaviour and is expected to fail, strictly: the
fix makes it pass, and the suite then says to take the mark off.
"""
import sys
from pathlib import Path

import numpy as np
import pytest

REPO = Path(__file__).resolve().parent.parent


def test_a_paragraph_pause_of_zero_is_zero():            # fixed 2026-12 (stream_pump._pause_ms): the mark is off
    # the help text for this setting says "set 0 for gapless flow"
    src = (REPO / 'core' / 'tts' / 'stream_pump.py').read_text(encoding='utf-8')
    line = next(l for l in src.splitlines() if 'TTS_STREAMING_PAUSE_PARAGRAPH_MS' in l)
    assert 'or 80' not in line


def test_the_stop_voice_command_tells_the_faces():        # fixed 2026-12 (stream_pump.hush): the mark is off
    # the browser's stop (core/routes/tts.py) and the wake word's barge-in both fire it
    src = (REPO / 'core' / 'plugins' / 'voice-commands' / 'hooks' / 'stop.py').read_text(encoding='utf-8')
    assert 'tts_stop' in src and 'stream_pump.hush(system, chat)' in src
    wake = (REPO / 'core' / 'wakeword' / 'wake_detector.py').read_text(encoding='utf-8')
    assert 'stream_pump.hush(system)' in wake                # the same function, not a second copy


def test_hush_mutes_the_pumps_and_tells_the_faces_but_never_a_live_call(monkeypatch):
    import types
    from core.tts import stream_pump
    from core import hooks
    muted, told = [], []
    calls = {'phone-chat'}
    system = types.SimpleNamespace(
        llm_chat=types.SimpleNamespace(
            session_manager=types.SimpleNamespace(get_active_chat_name=lambda: 'den'),
            stop_tts_streams=lambda chat_name=None, exclude_chats=None: muted.append((chat_name, exclude_chats))),
        _conversation_manager=types.SimpleNamespace(external_chats=lambda: calls))
    monkeypatch.setattr(hooks.hook_runner, 'has_handlers', lambda name: name == 'tts_stop')
    monkeypatch.setattr(hooks.hook_runner, 'fire', lambda name, ev: told.append((name, ev.metadata)))
    assert stream_pump.hush(system) is True
    assert muted == [('den', None)]
    assert told and told[0][0] == 'tts_stop' and told[0][1]['chat_wide'] is True and told[0][1]['stream_id'] is None
    assert stream_pump.hush(system, 'phone-chat') is False and len(muted) == 1 and len(told) == 1   # the caller's voice
    broken = types.SimpleNamespace(llm_chat=None)
    assert stream_pump.hush(broken) is False                 # never raises into a stop


def test_heard_audio_is_brought_to_16k_without_scipy(monkeypatch):     # fixed 2026-12 (utterance._resample): the mark is off
    from core.stt import utterance
    monkeypatch.setitem(sys.modules, 'scipy', None)             # a minimal or Docker install
    monkeypatch.setitem(sys.modules, 'scipy.signal', None)
    one_second = (np.zeros(48000, dtype='<i2')).tobytes()
    assert len(utterance.to_16k(one_second, rate=48000)) == 16000
