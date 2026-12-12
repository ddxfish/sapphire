"""Rollout-1 ACCEPTANCE TEST — conversation-mode handoff is fail-safe.

The non-negotiable guarantee: a conversation-mode audio failure must NEVER break
the wakeword pipeline. We inject success / failing / None acquire stubs and assert
the wakeword recorder + detector end in the right state.

This runs on Linux, but the guarantee is pure control flow (no real audio), so a
green here means a Windows/WASAPI conversation-audio failure degrades to "feature
unavailable," never a deaf Sapphire. That's exactly why we can build without
testing Windows first.
"""
import sys
import pytest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sapphire import VoiceChatSystem


@pytest.fixture(autouse=True)
def _wake_word_is_on(monkeypatch):
    """These are the handoffs of an install whose wake word is ON (the restore
    leaves a switched-off mic closed: its own test turns it off)."""
    import config
    monkeypatch.setattr(config, 'WAKE_WORD_ENABLED', True, raising=False)


def _fake_system():
    """A VoiceChatSystem stand-in carrying only what the handoff touches, with the
    real methods bound to it. wake_detector is a plain mock (NOT a
    NullWakeWordDetector), so the 'wakeword active' guard passes."""
    s = MagicMock()
    s.conversation_mode_enabled = False
    s.conversation_session = None
    s.wake_detector = MagicMock()
    s.wake_word_recorder = MagicMock()
    s.wake_word_recorder.start_recording.return_value = True
    # the real settled reopen calls start_recording (hunt 21)
    s.wake_word_recorder.start_recording_settled.side_effect = lambda *a: s.wake_word_recorder.start_recording()
    import threading
    s._conv_lock = threading.RLock()
    for name in ('enter_conversation_mode', 'exit_conversation_mode', '_enter_conversation_mode', '_exit_conversation_mode',
                 'enter_conversation_mode_external', '_enter_conversation_mode_external'):
        setattr(s, name, getattr(VoiceChatSystem, name).__get__(s))
    s._restore_wakeword = VoiceChatSystem._restore_wakeword.__get__(s)
    return s


def test_failed_acquire_restores_wakeword():
    """Audio init raises (the WASAPI-dragon case) -> wakeword restored, mode off."""
    s = _fake_system()

    def boom():
        raise RuntimeError("WASAPI duplex clock failed")

    ok = s.enter_conversation_mode(boom)
    assert ok is False
    assert s.conversation_mode_enabled is False
    # released the mic...
    s.wake_detector.stop_listening.assert_called()
    s.wake_word_recorder.stop_recording.assert_called()
    # ...then RESTORED it (the fail-safe)
    s.wake_word_recorder.start_recording.assert_called()
    s.wake_detector.start_listening.assert_called()


def test_none_acquire_restores_wakeword():
    """acquire returns None (opened but dead) -> treated as failure, wakeword restored."""
    s = _fake_system()
    ok = s.enter_conversation_mode(lambda: None)
    assert ok is False
    assert s.conversation_mode_enabled is False
    s.wake_word_recorder.start_recording.assert_called()
    s.wake_detector.start_listening.assert_called()


def test_success_suppresses_then_exit_restores():
    """acquire succeeds -> wakeword suppressed; exit -> session closed + wakeword back."""
    s = _fake_system()
    session = MagicMock()

    ok = s.enter_conversation_mode(lambda: session)
    assert ok is True
    assert s.conversation_mode_enabled is True
    assert s.conversation_session is session
    s.wake_detector.stop_listening.assert_called()
    s.wake_word_recorder.stop_recording.assert_called()
    # success path must NOT have restarted the wakeword (it's yielded now)
    s.wake_word_recorder.start_recording.assert_not_called()

    s.exit_conversation_mode()
    assert s.conversation_mode_enabled is False
    assert s.conversation_session is None
    session.close.assert_called()
    # exit restores the wakeword
    s.wake_word_recorder.start_recording.assert_called()
    s.wake_detector.start_listening.assert_called()


def test_enter_when_already_active_is_noop_true():
    s = _fake_system()
    s.conversation_mode_enabled = True
    assert s.enter_conversation_mode(lambda: MagicMock()) is True
    # must not touch the wakeword if already in conversation mode
    s.wake_detector.stop_listening.assert_not_called()


def test_exit_when_inactive_is_noop():
    s = _fake_system()
    s.exit_conversation_mode()  # should not raise / not touch wakeword
    s.wake_word_recorder.start_recording.assert_not_called()


def test_ending_conversation_mode_does_not_reopen_a_mic_the_person_switched_off(monkeypatch):
    """Wake word switched OFF at runtime keeps the real detector, stopped. The
    restore asked only "is it the null one" and reopened the microphone (the
    mic light back on) with detection still off (hunt, pass 3)."""
    import config
    s = _fake_system()
    monkeypatch.setattr(config, 'WAKE_WORD_ENABLED', False, raising=False)
    s._restore_wakeword()
    s.wake_word_recorder.start_recording.assert_not_called()
    s.wake_detector.start_listening.assert_not_called()
    monkeypatch.setattr(config, 'WAKE_WORD_ENABLED', True, raising=False)
    s._restore_wakeword()
    s.wake_word_recorder.start_recording.assert_called()
    s.wake_detector.start_listening.assert_called()


def test_a_mic_that_stops_answering_ends_conversation_mode_and_says_so(monkeypatch):
    """The capture loop broke out on a read error and told nobody: the mode
    stayed ON with no ears and the wake word never came back."""
    import threading
    from unittest.mock import MagicMock
    from core.conversation.local_source import LocalMicSource
    from core.conversation.manager import ConversationManager
    src = LocalMicSource(MagicMock(), MagicMock(), device=0)
    src._stream = MagicMock()
    src._stream.read.side_effect = OSError("device unplugged")
    lost = threading.Event()
    why = []
    src.on_lost = lambda reason: (why.append(reason), lost.set())
    src._running = True
    src._loop()
    assert lost.wait(2) and why == ["device unplugged"]

    m = ConversationManager.__new__(ConversationManager)
    m.stop = MagicMock()
    rows = []
    monkeypatch.setattr('core.notify.notify', lambda title, *a, **kw: rows.append((title, kw.get('key'))))
    m._mic_lost("device unplugged")
    m.stop.assert_called_once()
    assert rows == [("Conversation mode stopped: the microphone stopped answering", 'conversation-mic-lost')]


def test_two_starts_at_once_open_one_microphone():
    """A double click, two tabs, the boot's resume racing a click: "is it on?" and "it is on now" were half
    a second apart. Each start opened a mic and the second overwrote the first: an orphan that went on
    hearing, and her answering, with the mode shown OFF, until a restart."""
    import threading
    import time
    s = _fake_system()
    opened, gate = [], threading.Barrier(2)

    def acquire():
        opened.append(MagicMock())
        time.sleep(0.3)                                 # the mic takes a moment to open
        return opened[-1]

    def start():
        gate.wait()
        s.enter_conversation_mode(acquire)
    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(opened) == 1, f"{len(opened)} microphones were opened"
    assert s.conversation_mode_enabled is True and s.conversation_session is opened[0]
    s.exit_conversation_mode()
    opened[0].close.assert_called_once()
    assert s.conversation_mode_enabled is False


def test_an_off_that_lands_during_a_start_is_not_lost():
    import threading
    import time
    s = _fake_system()
    session, opening = MagicMock(), threading.Event()

    def acquire():
        opening.set()
        time.sleep(0.3)
        return session
    t = threading.Thread(target=lambda: s.enter_conversation_mode(acquire))
    t.start()
    assert opening.wait(5)
    s.exit_conversation_mode()                          # clicked Off while the mic was still opening
    t.join(10)
    assert s.conversation_mode_enabled is False, "the Off did nothing and the start then switched it on"
    session.close.assert_called_once()
