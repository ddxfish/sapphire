"""What she says before a tool call is heard before the tool runs (2026-12-07).

"Let me check the weather." -> tool (4 s) -> "It is 40 and raining."
was heard as four seconds of silence and then both sentences. Two causes:

1. The chunker knows a sentence has ended only when the next words arrive.
   Before a tool call none arrive, so the sentence sat in its buffer.
2. The turn's own thread runs the tool, and that thread is the only one that
   hands the pump's audio on. Even audio already made waited for the tool.

So: when a tool call begins to arrive the chunker gives up what it holds
(SpeechChunker.pause, the pump's pause), and right before the tools run the
pump waits for that audio and hands it over (wait_spoken). What follows the
tool starts as a reply does: its first sentence alone.

Every lane that speaks through the pump has it: the web chat, a satellite, a
phone call, a room seat. Not the wake word on this computer's speakers: that
door speaks the whole reply once the turn is over.
"""
import threading
from unittest.mock import MagicMock, patch

import pytest

import config
import turn_rig
from core.tts.stream_pump import StreamingTTSPump
from core.tts.streaming import SpeechChunker

BEFORE = "Let me check the weather."
AFTER = "It is 40 and raining. Bring a coat, it is cold out there today."


# ── the chunker ──

def test_a_sentence_with_nothing_after_it_is_held():
    """The cause, pinned: this is right while words are still coming."""
    c = SpeechChunker()
    assert c.push(BEFORE) == []


def test_pause_gives_up_what_is_held():
    c = SpeechChunker()
    c.push(BEFORE)
    out = c.pause()
    assert [ch["text"] for ch in out] == [BEFORE]
    assert out[0]["index"] == 0
    assert c.pause() == [], "nothing held, nothing made"


def test_what_follows_a_pause_starts_with_its_first_sentence_alone():
    """As a reply does: the audio ahead of it has long played out, so first
    audio must not wait on a whole paragraph."""
    c = SpeechChunker()
    c.push("One. Two is a longer sentence than one. Three is here as well. ")
    c.pause()
    out = c.push(AFTER + " ")
    assert out and out[0]["text"] == "It is 40 and raining."
    rest = out[1:] + c.flush()
    assert " ".join(ch["text"] for ch in rest) == "Bring a coat, it is cold out there today."


def test_chunk_numbers_run_on_across_a_pause():
    c = SpeechChunker()
    c.push(BEFORE)
    chunks = c.pause() + c.push(AFTER + " ") + c.flush()
    assert [ch["index"] for ch in chunks] == list(range(len(chunks)))
    assert " ".join(ch["text"] for ch in chunks) == BEFORE + " " + AFTER


def test_a_half_arrived_block_waits_for_its_closer_across_a_pause():
    """A tag that opened before the tool call and closes after it is still
    one block: none of it is spoken."""
    c = SpeechChunker()
    c.push("Sure thing, one moment. <tools>half of a")
    paused = c.pause()
    assert [ch["text"] for ch in paused] == ["Sure thing, one moment."]
    rest = c.push(" block</tools> All done now.") + c.flush()
    said = " ".join(ch["text"] for ch in paused + rest)
    assert "half" not in said and "block" not in said and said.endswith("All done now.")


def test_a_reply_with_no_pause_is_cut_as_it_always_was():
    """The first chunk is the first sentence alone, the rest follows the ramp."""
    a, b = SpeechChunker(), SpeechChunker()
    text = "First one here. Second one follows it. Third comes after that. Fourth ends the lot. "
    plain = a.push(text) + a.flush()
    fed = []
    for word in text.split(" "):
        fed += b.push(word + " ")
    fed += b.flush()
    assert plain[0]["text"] == fed[0]["text"] == "First one here."
    assert " ".join(c["text"] for c in plain) == " ".join(c["text"] for c in fed) == text.strip()


# ── the pump ──

class _Engine:
    audio_content_type = "audio/ogg"
    supports_streaming = True
    SPEED_MIN, SPEED_MAX = 0.5, 2.0

    def __init__(self, hold=None):
        self.asked, self.hold = [], hold

    def generate(self, text, voice, speed):
        self.asked.append(text)
        if self.hold is not None:
            self.hold.wait(5)
        return b"OGGS\x00fake"


def _pump(engine, **kw):
    system = MagicMock()
    system.tts._provider = engine
    system.tts.voice_name, system.tts.speed, system.tts.pitch_shift = 'af_heart', 1.0, 1.0
    return StreamingTTSPump(system=system, **kw)


@pytest.fixture(autouse=True)
def _voice_on(monkeypatch):
    monkeypatch.setattr(config, "TTS_PROVIDER", "kokoro", raising=False)
    monkeypatch.setattr(config, "TTS_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TTS_LOCAL_PLAYBACK", True, raising=False)
    monkeypatch.setattr(config, "TTS_STREAMING_ENABLED", True, raising=False)
    with patch('core.voice_privacy.tts_gate_reason', return_value=''):
        yield


def _texts(events):
    return [e["text"] for e in events if e.get("type") == "tts_chunk"]


def test_the_pump_hands_over_her_words_before_the_tool_and_goes_on_after():
    engine = _Engine()
    pump = _pump(engine)
    started = pump.push(BEFORE)
    assert [e["type"] for e in started] == ["tts_stream_start"] and engine.asked == [], "held: the sentence may go on"
    before = pump.pause() + list(pump.wait_spoken())
    assert _texts(before) == [BEFORE], "made and handed over, with the tool not yet started"
    after = pump.push(AFTER + " ") + list(pump.flush_and_close())
    assert " ".join(_texts(after)) == AFTER
    assert [e["type"] for e in before + after].count("tts_stream_end") == 1, "one stream, paused, not two"
    chunks = [e for e in before + after if e.get("type") == "tts_chunk"]
    assert [e["index"] for e in chunks] == sorted(e["index"] for e in chunks)


def test_wait_spoken_waits_for_audio_still_being_made():
    """pause() comes when the tool call begins to arrive and does not wait:
    the audio is made while the tool's arguments stream in. wait_spoken()
    comes right before the tool runs and does."""
    gate = threading.Event()
    engine = _Engine(hold=gate)
    pump = _pump(engine)
    pump.push(BEFORE)
    assert _texts(pump.pause()) == [], "asked of the engine, not ready yet"
    threading.Timer(0.3, gate.set).start()
    assert _texts(list(pump.wait_spoken())) == [BEFORE]
    list(pump.flush_and_close())


def test_a_reply_made_whole_is_left_whole(monkeypatch):
    """Stream speech off: nothing plays before the whole reply is made, so
    there is nothing to gain by cutting it at the tool."""
    monkeypatch.setattr(config, "TTS_STREAMING_ENABLED", False, raising=False)
    engine = _Engine()
    pump = _pump(engine)
    pump.push(BEFORE)
    assert pump.pause() == [] and list(pump.wait_spoken()) == [] and engine.asked == []
    out = pump.push(" " + AFTER) + list(pump.flush_and_close())
    assert " ".join(_texts(out)) == BEFORE + " " + AFTER


def test_a_pump_that_is_off_or_stopped_does_nothing():
    off = _pump(_Engine(), disabled=True)
    off.push(BEFORE)
    assert off.pause() == [] and list(off.wait_spoken()) == []
    engine = _Engine()
    stopped = _pump(engine, cancel_check=lambda: True)
    stopped.push(BEFORE)
    assert stopped.pause() == [] and list(stopped.wait_spoken()) == [] and engine.asked == []
    never = _pump(_Engine())
    assert never.pause() == [] and list(never.wait_spoken()) == [], "no words yet: no stream to pause"


# ── the turn: the real engine, a scripted model ──

@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def _turn(rig, text):
    with rig._acting():
        stream, sid, chat = rig.chat.begin_stream(exclusive=True)
        try:
            return [ev for ev in stream.chat_stream(text) if isinstance(ev, dict)]
        finally:
            rig.chat.end_stream(sid, chat)


def _voice(rig, monkeypatch):
    from core.settings_manager import settings
    engine = _Engine()
    rig.system.tts._provider = engine
    monkeypatch.setitem(settings._config, 'TTS_ENABLED', True)
    return engine


def test_in_a_turn_her_words_are_heard_before_the_tool_runs(rig, monkeypatch):
    _voice(rig, monkeypatch)
    rig.say({'say': BEFORE, 'tool': 'core_time', 'args': {'what': 'now'}}, AFTER)
    events = _turn(rig, "what is it like out?")
    kinds = [(e["type"], e.get("text")) for e in events if e["type"] in ("tts_chunk", "tool_start", "tool_end")]
    assert kinds[0] == ("tts_chunk", BEFORE), kinds
    assert [k for k, _ in kinds[:3]] == ["tts_chunk", "tool_start", "tool_end"], kinds
    assert " ".join(t for k, t in kinds[3:] if k == "tts_chunk") == AFTER
    assert [e["type"] for e in events].count("tts_stream_end") == 1


def test_a_tool_call_with_no_words_before_it_starts_no_speech_early(rig, monkeypatch):
    engine = _voice(rig, monkeypatch)
    rig.say({'tool': 'core_time', 'args': {'what': 'now'}}, AFTER)
    events = _turn(rig, "what is it like out?")
    kinds = [e["type"] for e in events if e["type"] in ("tts_stream_start", "tts_chunk", "tool_start", "tool_end")]
    assert kinds[:2] == ["tool_start", "tool_end"], kinds
    assert BEFORE not in engine.asked and " ".join(_texts(events)) == AFTER


def test_with_the_voice_off_a_tool_round_is_as_it_was(rig):
    rig.say({'say': BEFORE, 'tool': 'core_time', 'args': {'what': 'now'}}, AFTER)
    events = _turn(rig, "what is it like out?")
    assert not [e for e in events if e["type"].startswith("tts_")]
    assert [e["type"] for e in events if e["type"] in ("tool_start", "tool_end")] == ["tool_start", "tool_end"]
