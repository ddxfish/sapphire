"""Brain-side streaming TTS pump.

Wraps SpeechChunker + a small ThreadPoolExecutor to synthesize audio chunks
in the background while the LLM is still streaming tokens. Each finished
chunk becomes a `tts_chunk` SSE event. The pump is per-iteration: created
when streaming TTS is enabled+available, fed text from the LLM content
stream, and flushed at end-of-iteration to drain remaining audio.

Boundaries / chunking live in core.tts.streaming.SpeechChunker — this module
just orchestrates synth scheduling and event emission.
"""
import base64
import concurrent.futures
import logging
import queue
import re
import threading
import time
import uuid

from core import acting
import weakref
from collections import OrderedDict, deque
from typing import Callable, Optional

import config
from core.hooks import hook_runner, HookEvent
from core.tts.streaming import SpeechChunker

# Quick "is this worth synthesizing?" check — drops pure-emoji /
# pure-punctuation chunks before paying the synth round-trip. 2026-05-18
# fix for regen-with-emoji responses that were 400ing Kokoro.
# Unicode-aware: matches any letter in any script + digits, excludes
# underscore (which Kokoro would reject as noise). Originally Latin-only
# `[a-zA-Z0-9]`; widened 2026-05-20 so non-English content reaches the
# provider — Kokoro will still 400 unsupported scripts but the chunk
# accounting (_dropped_chunks) surfaces that visibly rather than dropping
# silently at the pump.
_HAS_SPEECH_RE = re.compile(r"[^\W_]", re.UNICODE)

logger = logging.getLogger(__name__)

# How long flush_and_close waits per pending future before polling the
# cancel_check. Short enough to feel snappy on user-stop, long enough
# to not burn CPU when synth is the normal-case bottleneck.
_FLUSH_POLL_TIMEOUT_S = 0.1
# Stall ceiling per chunk: no progress for this long = the engine hung, bail.
# Counted from when the worker STARTED synth and reset on every segment, so
# queue time behind earlier chunks and a slow-but-steady engine never trip it
# (2026-11-08: a 746-char Audio8 chunk waited 18s for the GPU, synthesized in
# 22s, and was dropped at 30s with its audio 11s from done).
_FLUSH_HARD_TIMEOUT_S = 30.0
# ...or this long per character of the chunk, if longer: an engine that hands
# a long chunk back in one piece (Audio8 groups, blob providers) reports no
# progress until it's done, and a slow GPU making 750 chars passed 30 s with
# nothing wrong (2026-11-10). ~0.1 s/char = two-thirds of real time.
_STALL_S_PER_CHAR = 0.1


def _stall_limit(meta) -> float:
    return max(_FLUSH_HARD_TIMEOUT_S, len(meta.get("text") or "") * _STALL_S_PER_CHAR)


# Every started pump by stream id, whoever owns it (a chat turn, /api/tts/stream,
# a room seat): /api/tts/stop names the one the browser hears and stop_stream
# finds it. Weak: a pump nobody holds anymore is gone from here too.
_LIVE: "weakref.WeakValueDictionary[str, StreamingTTSPump]" = weakref.WeakValueDictionary()


# Whose each spoken reply is, by stream id: the person whose turn started the
# pump (acting.EVERYONE when nobody was acting: the house's). It outlives the
# pump: a face draws a reply, and a stop names it, after it is made. A face is
# ONE renderer for everyone, so what it draws comes back with only this id on
# it, and this is how core knows whose words they are (core/avatar_door.py).
_OWNERS: "OrderedDict[str, object]" = OrderedDict()    # stream id -> whose reply it is
_OWNERS_MAX = 512
_owners_lock = threading.Lock()


def _remember(stream_id, person):
    with _owners_lock:
        _OWNERS[stream_id] = acting.EVERYONE if person is None else person
        while len(_OWNERS) > _OWNERS_MAX:
            _OWNERS.popitem(last=False)


def whose(stream_id):
    """Who a spoken reply is for: a person, acting.EVERYONE (the house's), or
    None for an id no pump of this process started."""
    with _owners_lock:
        return _OWNERS.get(str(stream_id or ""))


def of(person) -> list:
    """The replies being spoken for that person, newest first: their newest
    (a reply made whole is over at the pump before it is heard) and every
    pump of theirs still making speech. What an unnamed stop of theirs is
    about: one id nearly always, so a face is told to drop one reply."""
    with _owners_lock:
        mine = [sid for sid, who in reversed(_OWNERS.items()) if who == person]
    return mine[:1] + [sid for sid in mine[1:] if sid in _LIVE]


def reach(person) -> list:
    """The replies an unnamed stop of that person's is about: their own (of)
    and the HOUSE's, which theirs() already lets them stop. A reply started
    with nobody acting (a plugin's own thread speaking, a door that names
    nobody) is the house's: left out, the person's stop named no reply and a
    face went on talking (hunt, v3 rung 4 pass 3)."""
    mine = of(person)
    return mine + [sid for sid in of(acting.EVERYONE) if sid not in mine]


def theirs(stream_id) -> bool:
    """May whoever is acting stop that reply? Their own, the house's, and one
    no pump here started (nobody's to protect). The house (nobody acting) may
    stop any."""
    me, owner = acting.person(), whose(stream_id)
    return (me is None or me is acting.EVERYONE or owner is None
            or owner is acting.EVERYONE or owner == me)


def stopped(stream_id=None):
    """The replies a stop is about, for the `tts_stop` hook's `streams`: the
    one named, else the acting person's own and the house's (reach): the wake word's stop is the
    microphone's owner's. None = every reply: a stop with nobody acting."""
    if stream_id:
        return [str(stream_id)]
    me = acting.person()
    return None if me is None or me is acting.EVERYONE else reach(me)


# Whether each spoken reply was a private chat's, by stream id (True, False,
# None = could not be said when it started). Like _OWNERS it outlives the pump:
# a reply made whole is over at the pump before the page has played it, and a
# stop or a lock names it afterwards.
_PRIVACY: "OrderedDict[str, object]" = OrderedDict()
_PRIVATE_NAMED = 32          # how many recent private replies a lock names


def _note_privacy(stream_id, private):
    with _owners_lock:
        _PRIVACY[str(stream_id)] = private
        while len(_PRIVACY) > _OWNERS_MAX:
            _PRIVACY.popitem(last=False)


def privacy_of(stream_id):
    """True / False for a reply this process spoke, None when it is not known."""
    with _owners_lock:
        return _PRIVACY.get(str(stream_id or ""))


def stamp_for(streams):
    """`chat_private` for a `tts_stop` about these replies: True when any is a
    private chat's (or could not be said), False when every one is known and
    ordinary, None when nothing here is known (the hook runner then judges).
    A stop was judged on the OPEN chat: with a private chat open, the stop of
    an ordinary room's or task's reply was withheld from a face that had been
    handed the reply itself, and it went on talking (the P4 re-check)."""
    with _owners_lock:
        seen = [_PRIVACY[str(s)] for s in (streams or []) if str(s) in _PRIVACY]
    if not seen:
        return None                 # no reply this process spoke is named
    return any(private is not False for private in seen)


def hush(system, chat=None) -> bool:
    """Stop her voice for a whole chat, everywhere it is being played: the
    pumps still making speech for it are muted, and every plugin that plays
    her voice itself (an avatar, a talking face) is told through `tts_stop`.
    `chat`: default the open chat. A live phone call's voice is the caller's,
    never stopped from here. ONE function for a spoken stop: the wake word's
    barge-in had this inline, and the "stop" voice command had neither half,
    so a face played the reply out after "stop" (2026-12). Never raises.
    True when the chat's voice was stopped."""
    try:
        if chat is None:
            chat = system.llm_chat.session_manager.get_active_chat_name()
        mgr = getattr(system, '_conversation_manager', None)
        calls = mgr.external_chats() if mgr else set()
        if chat in calls:
            return False
        system.llm_chat.stop_tts_streams(chat_name=chat, exclude_chats=(None if chat else calls))
        from core.hooks import hook_runner, HookEvent
        if hook_runner.has_handlers("tts_stop"):
            streams = stopped()
            stamp = stamp_for(streams)
            hook_runner.fire("tts_stop", HookEvent(config=config, chat_private=stamp, metadata={
                "stream_id": None, "chat_wide": True, "chat": None if stamp is False else chat,
                "system": system, "streams": streams}))
        return True
    except Exception as e:
        logger.warning(f"[TTS] her voice could not be stopped for the chat: {e!r}")
        return False


def stop_private() -> list:
    """For the vault's lock: mute every live pump whose words are a private
    chat's, or of unknown privacy, and that the acting person may stop
    (theirs: their own and the house's). Returns the ids of those and of the
    recent private replies already made (the newest _PRIVATE_NAMED): a page
    still holds their audio in its queue, and a face is still drawing them."""
    with _owners_lock:
        recent = [sid for sid, private in reversed(_PRIVACY.items()) if private is not False]
    ids = []
    for sid in recent:
        if not theirs(sid):
            continue
        pump = _LIVE.get(sid)
        if pump is not None:
            pump._skip_turn = True
        if pump is not None or len(ids) < _PRIVATE_NAMED:
            ids.append(sid)
    return ids


def stop_stream(stream_id) -> bool:
    """Mute one pump by id (no new synth; its drain bails as interrupted).
    Another person's pump is not theirs to mute."""
    pump = _LIVE.get(str(stream_id or ""))
    if pump is None or not theirs(stream_id):
        return False
    pump._skip_turn = True
    return True

# What the chunker's ramp (core.tts.streaming) needs to know, kept across
# turns: each engine's measured speed (x realtime, smoothed; keyed by the
# provider class) and whether the last turn's audio went to a plugin that
# plays it itself (FlashHead): its player starts on the first chunk with a
# shallow queue while the engine makes the rest on the same GPU, so a turn
# after one like that starts in whole paragraphs (2026-11-10).
_SPEEDS: dict = {}
_TAKEN = {"last": False}


def _ogg_seconds(data: bytes) -> Optional[float]:
    """Length of one Ogg/Opus file from its last page's granule position
    (48 kHz for Opus, less the pre-skip); None for anything else."""
    head = data.find(b"OpusHead", 0, 512)
    last = data.rfind(b"OggS")
    if not data.startswith(b"OggS") or head < 0 or len(data) < last + 14:
        return None
    granule = int.from_bytes(data[last + 6:last + 14], "little")
    pre = int.from_bytes(data[head + 10:head + 12], "little")
    sec = (granule - pre) / 48000
    return sec if 0 < sec < 3600 else None



def _pause_ms(value, default):
    """A pause setting as whole milliseconds. 0 is a real answer ("set 0 for
    gapless flow", the setting's own help): `or 80` turned it back into 80.
    Only a value that is missing or not a number falls back."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


class StreamingTTSPump:
    """Push-based pump: feed it LLM content text via `push(text)`, get back
    a list of SSE event dicts (zero-or-more `tts_chunk`s plus an initial
    `tts_stream_start` on the first push). Call `flush_and_close()` at end
    of stream to drain remaining synth + emit `tts_stream_end`.

    `cancel()` aborts outstanding work and fires `tts_stream_end` with
    `interrupted=True` — used when the user hits Stop.

    Hook surface (fired in this order, see docs/PLUGINS.md):
        tts_stream_start: once per turn, before any synth. metadata has
            `voice`, `speed`, `stream_id`. Plugin may set `skip_tts` to
            disable the whole turn's streaming TTS.
        tts_chunk_text:   once per chunk, before synth. `event.tts_text`
            is the chunk text (mutable). metadata: `chunk_index`,
            `boundary`, `pause_after_ms`, `stream_id`. `skip_tts` skips
            this single chunk.
        tts_chunk_audio:  once per chunk, after synth returns, before
            SSE emission. The audio carrier is a dict at
            `event.metadata['audio']` == {'audio_bytes', 'content_type'};
            mutate `metadata['audio']['audio_bytes']` (and optionally
            'content_type') to transform or replace the audio. Set
            `skip_tts` to take the chunk (sent elsewhere): not emitted
            here, counted as voiced, no drop notice. metadata
            also has: `chunk_index`, `chunk_text`, `boundary`,
            `pause_after_ms`, `stream_id`, `plays_here` (False on a
            device or phone lane: the audio is already going elsewhere).
        tts_stream_end:   once per turn. metadata: `chunk_count`,
            `total_chars`, `interrupted`, `stream_id`. Observational.
    """

    def __init__(self, system, cancel_check: Optional[Callable[[], bool]] = None,
                 voice_override: Optional[str] = None,
                 speed_override: Optional[float] = None,
                 pitch_override: Optional[float] = None,
                 split_override: Optional[str] = None,
                 disabled: bool = False,
                 chat_settings: Optional[dict] = None,
                 force: bool = False,
                 plays_here: bool = True,
                 device: str = ''):
        self.system = system
        self.tts = getattr(system, "tts", None)
        # plays_here=True: this pump's chunks play on this computer or in its
        # browser (a web turn, the Replay button, the local conversation
        # sink), so Settings > Voice > Play speech here governs them: hooks
        # still fire, no audio is emitted. False = a satellite's or a phone's
        # pump, elsewhere, never muted by that switch. 2026-10-17.
        self._plays_here = bool(plays_here)
        self._device = str(device or '')   # a satellite's own pump names it: a face stream carries her voice to that board alone (2026-11-03)
        # force=True: the owner wants speech as it is made whatever the
        # Settings > TTS streaming switch says (a satellite's turn: the only
        # way its speaker gets the first sentence early). A provider without
        # a streaming door still works - _stream_synth renders each chunk
        # with generate(). Only "no provider at all" stops a forced pump.
        self._force = bool(force)
        # Settings of the chat that PRODUCED the text, when the owner knows
        # (/api/tts/stream with `chat`). The privacy gate judges these instead
        # of the effective chat (broadsword H3), and the words are spoken in
        # that chat's voice (_producing). None = the chat of the turn.
        self._chat_settings = chat_settings
        self.provider = getattr(self.tts, "_provider", None) if self.tts else None
        # Explicit per-pump voice (e.g. /api/tts/stream `voice` param). Beats
        # the producing chat's voice and the house voice. None = unchanged
        # legacy chain — chat streaming never passes this.
        self.voice_override = (voice_override or "").strip() or None
        # Decide ONCE whether to use the streaming Kokoro endpoint
        # (multi-segment yield per chunk) or the legacy single-blob path.
        # Providers without a real streaming impl fall through to
        # provider.generate(). 2026-05-18 herring-table #7 — wires the
        # M2 endpoint that was previously orphaned in the brain pipeline.
        self._provider_streams = (
            self.provider is not None
            and hasattr(self.provider, "generate_stream")
            and getattr(self.provider, "supports_streaming", False)
        )
        # Whole: Settings > TTS "Stream speech" is off, or the engine has no
        # streaming door. The reply is made after the LLM is done and none of
        # it is released (hooks, browser) until all of it is made - the same
        # pump, hooks and events as a streamed reply, so an avatar plugin gets
        # her voice either way. Before 2026-11-10 this pump went inert and the
        # browser fetched one blob no audio hook ever saw (FlashHead: she
        # spoke, the face never heard it). It also keeps a face renderer off
        # the GPU until the voice engine is done with it. A satellite (force)
        # or a phone call (split_override) needs its first sentence early and
        # streams whatever the switch says.
        self._whole = not self._force and not split_override and not (
            getattr(config, "TTS_STREAMING_ENABLED", True)
            and getattr(self.provider, "supports_streaming", False))
        self._held: list = []           # whole: the chunks cut so far, not yet asked of the engine
        # Voice/speed/pitch SNAPSHOT — bound ONCE at stream start. Chunks used
        # to read live client state at synth time, so a chat switch, a
        # continuity task's set→restore, or a second concurrent stream retuned
        # the remaining chunks of THIS stream mid-speech (2026-08-08).
        # ...or the caller's own (a chat-room seat's voice, /api/tts/stream speed/pitch).
        # Here: the house voice (tts.house), which is all the client answers
        # with; the producing chat's own goes on at the first chunk (_bind_own).
        self._speed = speed_override or getattr(self.tts, "speed", None) or 1.0
        self._pitch = pitch_override or getattr(self.tts, "pitch_shift", None) or 1.0
        self._default_voice = getattr(self.tts, "voice_name", None) or "af_heart"
        self._explicit = (bool(speed_override), bool(pitch_override))
        self._own_bound = False     # _bind_own, at the first chunk
        self._provider_pitch = getattr(self.provider, "supports_pitch", False)
        # Chunker bounds — user-tunable via Settings → TTS. Sensible
        # clamps so a typo in settings can't yield zero-size chunks or
        # unbounded buffers.
        min_chars = max(5, int(getattr(config, "TTS_STREAMING_MIN_CHARS", 15) or 15))
        max_chars = max(min_chars + 5, int(getattr(config, "TTS_STREAMING_MAX_CHARS", 750) or 750))
        # Split mode + pause overrides — see Settings → TTS → Streaming.
        # 'auto' (default): the first sentence alone, then chunks grow as
        #   fast as the engine stays ahead (the chunker's ramp); an engine
        #   slower than speech goes a sentence at a time.
        # 'whole_paragraph': each paragraph made whole, no ramp: the smoothest
        #   prosody and the slowest start (what 'paragraph' did on a slow
        #   engine until 2026-11-14, kept as a choice).
        # 'sentence': every sentence its own chunk, flatter prosody.
        # A stored 'paragraph' is 'auto': that is what it has done since the
        # ramp (2026-11-10), and every install that ever saved the TTS tab
        # holds it. Its meaning never flips under them; the strict mode got a
        # name of its own.
        # split_override: per-pump forcing (phone calls force 'sentence' —
        # paragraph mode defers ALL synth to end-of-generation on a typical
        # one-paragraph spoken reply, which is seconds of dead air on a call).
        split_mode = ((split_override or "").strip().lower()
                      or (getattr(config, "TTS_STREAMING_SPLIT_MODE", "auto") or "auto").strip().lower())
        strict = split_mode == "whole_paragraph"
        split_mode = "sentence" if split_mode == "sentence" else "paragraph"   # the chunker's two cuts; auto = paragraph + ramp
        if self._whole:
            split_mode = "paragraph"    # nothing plays early: the best prosody is free
        pause_overrides = {
            "sentence":  int(getattr(config, "TTS_STREAMING_PAUSE_SENTENCE_MS", 0) or 0),
            "paragraph": _pause_ms(getattr(config, "TTS_STREAMING_PAUSE_PARAGRAPH_MS", 80), 80),
        }
        # Stage-direction prosody style — controls how *X* and (X) sound.
        # 'comma' adds gentle breath, 'period' adds full sentence-end pause,
        # 'ellipsis' adds longer narrative pause, 'none' = no marker (legacy).
        stage_pause_style = (getattr(config, "TTS_STREAMING_STAGE_PAUSE_STYLE", "comma") or "comma").strip().lower()
        if getattr(self.provider, "stage_cues", False):
            stage_pause_style = "cue"       # a voice that acts performs her directions instead of reading them aloud
        self.chunker = SpeechChunker(
            max_chars=max_chars,
            min_chars=min_chars,
            split_mode=split_mode,
            pause_overrides=pause_overrides,
            stage_pause_style=stage_pause_style,
        )
        self._engine = type(self.provider).__name__ if self.provider is not None else ""
        self.chunker.speed = _SPEEDS.get(self._engine)
        # A provider whose engine runs on another computer (`remote`) never shares
        # the face's GPU: the ramp stays (first words early) whoever plays them.
        self._remote = bool(getattr(self.provider, "remote", False))
        self.chunker.ramp = not (_TAKEN["last"] and not self._remote) and not self._whole and not strict
        self._taken = False             # a plugin took this turn's audio (see _TAKEN)
        self.pending: deque = deque()
        self.executor = None
        self._stream_started = False
        self._closed = False
        # Set when the pump gives up on the engine (a chunk past the flush hard
        # timeout) or closes: workers neither start nor retry after it. An
        # abandoned worker used to keep its place in Kokoro's one-at-a-time queue
        # AND queue its retries and the queued chunks behind it, so one slow
        # chunk grew a backlog no later line could get through (Prime, 2026-11-04).
        self._abandoned = threading.Event()
        # Stable id for this turn — plugins correlate events across hooks.
        self._stream_id = uuid.uuid4().hex
        self._chunk_count = 0
        self._total_chars = 0
        # Plugin can disable the whole turn via tts_stream_start skip_tts.
        self._skip_turn = False
        # External cancel signal (e.g. self.cancel_flag on the stream).
        # flush_and_close() polls this so a Stop pressed AFTER the LLM is
        # done but BEFORE all synth completes can short-circuit cleanly.
        self._cancel_check = cancel_check
        self._was_interrupted = False  # set when flush bails on cancel signal
        # Indexes of chunks that dropped on synth failure / hard-timeout.
        # flush_and_close emits a single SSE `notice` if any present, so
        # the user sees "lost audio for N chunk(s)" instead of silent gap.
        self._dropped_chunks: list = []
        # disabled=True: the pump's owner voices the final text itself (the
        # blocking chat() consumer speaks the returned blob via tts.speak).
        # Same state as a plugin tts_stream_start skip: push() no-ops,
        # flush_and_close()/cancel() are silent, no tts hooks ever fire.
        if disabled:
            self._skip_turn = True
            self._closed = True

    @property
    def enabled(self) -> bool:
        if self._force:
            return self.provider is not None
        return bool(getattr(config, "TTS_ENABLED", False) and self.provider is not None)

    def _unheard(self) -> bool:
        """Would this pump's audio reach nobody? It plays here, the switch
        is off, and no plugin listens for the chunks (their text or audio)."""
        if not self._plays_here or getattr(config, "TTS_LOCAL_PLAYBACK", True):
            return False
        from core.hooks import hook_runner
        return not (hook_runner.has_handlers("tts_chunk_audio") or hook_runner.has_handlers("tts_chunk_text"))

    def push(self, text: str) -> list:
        """Push LLM content text; return SSE event dicts to yield."""
        if not self.enabled or not text or self._closed or self._skip_turn:
            return []
        if not self._stream_started:
            # Voice privacy gate (vault v1.1): private chat + cloud TTS = the
            # response text leaves the machine as a synthesis request. Checked
            # on first push, not at construction, so it runs inside the
            # stream's brain context (effective chat resolved in the gate) and
            # covers every pump owner — web turns and /api/tts/stream alike.
            # State mirrors the plugin skip_tts cancel; no hooks fired yet, so
            # none need closing.
            from core.voice_privacy import tts_gate_reason, is_private
            # Whose words these are, for every hook this pump fires: taken HERE
            # (the first push runs in the turn's own context) because the hooks
            # fire from the pump's worker thread, where "this chat" was the OPEN
            # one: a private room's reply, or a replay asked by name, handed its
            # text and audio to plugins that are not privacy_aware (Blue hunt).
            self._hook_private = is_private(self._chat_settings)
            _note_privacy(self._stream_id, self._hook_private)
            _gate = tts_gate_reason(self._chat_settings)
            if _gate:
                logger.info(f"[TTS-STREAM] {_gate} — streaming TTS skipped")
                self._skip_turn = True
                self._closed = True
                return [{"type": "notice", "severity": "warning", "message": _gate}]
            # A WHOLE reply nobody would get: it plays here, "Play speech
            # here" is off, and no plugin takes the chunks. Not asked of the
            # engine. The blob lane this pump replaced (2026-11-10) answered
            # before it called the engine; the pump then made every reply
            # anyway - a cloud voice was billed, and her words left the box,
            # for speech that was dropped (scout hunt 2026-11-13). A streamed
            # reply is still made, as Settings > Voice says.
            if self._whole and self._unheard():
                logger.info("[TTS-STREAM] whole reply not made: speech is not played here and no plugin takes it")
                self._skip_turn = True
                self._closed = True
                return []
        out: list = []
        if not self._stream_started:
            self._stream_started = True
            _remember(self._stream_id, acting.person())     # before any hook hears of it
            # Fire tts_stream_start hook — plugin can cancel whole turn.
            # The voice it is told is the one this stream will speak in.
            self._bind_own()
            ev = self._fire_hook(
                "tts_stream_start",
                metadata={
                    "voice": self._voice_now(),
                    "speed": self._speed,
                    "stream_id": self._stream_id,
                    "plays_here": self._plays_here,
                    "device": self._device,
                    "system": self.system,
                },
            )
            if ev and ev.skip_tts:
                logger.info(f"[TTS-STREAM] Plugin cancelled stream {self._stream_id} via tts_stream_start")
                # Fire tts_stream_end so plugins that opened state on start
                # (recording file, captions banner, etc.) can finalize. Without
                # this, plugin state across skip-turn cancels accumulates and
                # leaks. 2026-05-18 herring-table #12.
                self._fire_hook(
                    "tts_stream_end",
                    metadata={
                        "stream_id": self._stream_id,
                        "chunk_count": 0,
                        "total_chars": 0,
                        "interrupted": True,
                        "system": self.system,
                    },
                )
                self._skip_turn = True
                self._closed = True
                return []
            out.append({"type": "tts_stream_start", "stream_id": self._stream_id})
            _LIVE[self._stream_id] = self
            self._executor()  # lazy-create
        if self._whole:
            self._held.extend(self.chunker.push(text))
            return out
        for chunk in self.chunker.push(text):
            self._submit(chunk)
        out.extend(self._drain_ready())
        return out

    def pause(self) -> list:
        """Her words stop for a while (a tool call begins to arrive): what
        the chunker still holds is asked of the engine now, so it is made
        while the model writes the tool's arguments. Returns the events
        ready so far. A reply made whole (streaming off) is left whole."""
        if (not self.enabled or self._closed or self._skip_turn or not self._stream_started
                or self._whole or self._is_cancelled()):
            return []
        for chunk in self.chunker.pause():
            self._submit(chunk)
        return self._drain_ready()

    def wait_spoken(self):
        """Before the turn's thread runs a tool: hand over everything asked
        of the engine so far, waiting for it. That thread is the only one
        that yields this pump's audio, and it is about to be busy until the
        tool returns: what she said before the tool would be heard after it.
        The tool starts later by what is left to make of those words (the
        same stall rule and Stop as the end of a reply)."""
        if not self.enabled or self._closed or self._skip_turn or not self._stream_started or self._whole:
            return
        yield from self._wait_pending()

    def _wait_pending(self):
        """Hand over everything asked of the engine so far, waiting for it,
        in order. Yields the events; returns True when a Stop cut it short."""
        interrupted = False
        # Drain pump-chunks in order. For each, fully drain its segment
        # queue (waiting on the worker if needed), polling cancel between
        # checks so a user Stop bails within ~100ms.
        while self.pending:
            if self._is_cancelled():
                interrupted = True
                break
            seg_queue, done_evt, fut, meta = self.pending[0]
            chunk_idx = meta.get("index")
            waiting_since = time.monotonic()
            # Cumulative counter on meta — picks up any segments already
            # emitted by _drain_ready for this same chunk during prior
            # push() calls. Without this, flush_and_close would log only
            # its own slice of the total. 2026-05-26.
            meta.setdefault("segments_emitted", 0)
            while True:
                if self._is_cancelled():
                    interrupted = True
                    break
                # Block on the queue up to the poll interval — wakes
                # IMMEDIATELY when a segment is put. After processing a
                # segment, peek done_evt + empty to break without wasting
                # another 100ms wait on a finished worker.
                try:
                    segment = seg_queue.get(timeout=_FLUSH_POLL_TIMEOUT_S)
                except queue.Empty:
                    # Empty + worker done = we're finished with this chunk.
                    if done_evt.is_set():
                        break
                    # Stalled = nothing for the timeout since the LATEST of:
                    # reaching the head of the line, the first synth attempt
                    # starting, the last segment. A chunk queued behind
                    # another isn't charged for the wait, and retries don't
                    # restart the clock — a chunk that keeps failing still
                    # trips (ultrareview 2026-11-08).
                    last = max(waiting_since, meta.get("started_at") or 0.0,
                               meta.get("progress_at") or 0.0)
                    if time.monotonic() - last > _stall_limit(meta):
                        logger.warning(
                            f"[TTS-STREAM] flush hard-timeout for chunk {chunk_idx} — "
                            f"the engine is behind: this stream asks it for nothing more"
                        )
                        self._abandoned.set()
                        self._dropped_chunks.append(chunk_idx)
                        break
                    continue
                event = self._build_chunk_event(segment, meta)
                if event:
                    yield event
                    meta["segments_emitted"] += 1
                # Fast-exit: if worker has finished AND queue is now empty,
                # this chunk is fully drained. Avoids the wasted 100ms wait
                # after the LAST segment of a fast synth.
                if done_evt.is_set() and seg_queue.empty():
                    break
            if interrupted:
                break
            # Final post-done drain (race-safe against last put before set)
            while True:
                try:
                    segment = seg_queue.get_nowait()
                except queue.Empty:
                    break
                event = self._build_chunk_event(segment, meta)
                if event:
                    yield event
                    meta["segments_emitted"] += 1
            # If this chunk yielded zero playable segments, count it as
            # dropped (Kokoro 400 / network / decode failure all land here)
            total = meta["segments_emitted"]
            if total == 0 and chunk_idx not in self._dropped_chunks:   # a hard-timeout already counted it
                self._dropped_chunks.append(chunk_idx)
                logger.warning(
                    f"[TTS-STREAM] chunk {chunk_idx} dropped: zero playable segments emitted"
                )
            else:
                logger.info(
                    f"[TTS-STREAM] chunk {chunk_idx} emitted {total} segment(s)"
                )
            self.pending.popleft()
        return interrupted

    def flush_and_close(self):
        """Flush + block-drain remaining synth + emit `tts_stream_end`.

        Yields events incrementally as segments complete — on slow CPUs,
        this lets the browser start playing sentence 2 while sentence 3 is
        still synthesizing, instead of hoarding all events until every
        chunk finishes. 2026-05-20.

        Polls `cancel_check` (if provided) between futures so a Stop
        pressed during the drain (LLM done, synth still finishing) bails
        cleanly — the pending in-flight thread will still complete its
        HTTP call but we discard the result and fire the end hook with
        interrupted=True. No more thread leaks than `cancel()` alone."""
        if not self._stream_started or self._closed:
            self._close()
            return
        # Stopped already (the ⏹ while the LLM wrote): nothing more is asked of
        # the engine, and the end says interrupted (a held whole reply was made
        # anyway, a billed blob provider included).
        stopped = self._is_cancelled()
        for chunk in ([] if stopped else self._held + self.chunker.flush()):
            self._submit(chunk)
        self._held = []
        if self._whole and not stopped:
            self._wait_whole()
        interrupted = (yield from self._wait_pending()) or stopped
        # Cancel remaining workers on interrupt
        if interrupted:
            for _seg_queue, _done_evt, fut, _meta in self.pending:
                try:
                    fut.cancel()
                except Exception:
                    pass
            self.pending.clear()
        self._fire_hook(
            "tts_stream_end",
            metadata={
                "stream_id": self._stream_id,
                "chunk_count": self._chunk_count,
                "total_chars": self._total_chars,
                "interrupted": interrupted,
                "avatar_tail": list(self.chunker.tail),   # tags after her last words
                "system": self.system,
            },
        )
        if self._chunk_count:
            _TAKEN["last"] = self._taken
        logger.info(
            f"[TTS-STREAM] stream {self._stream_id[:8]} done: "
            f"{self._chunk_count} chunks emitted, "
            f"{len(self._dropped_chunks)} dropped, "
            f"{self._total_chars} chars, interrupted={interrupted}"
        )
        # Surface drops as a notice — single SSE message regardless of how
        # many chunks fell. Avoids spamming the toast lane for a flaky run.
        # Wording leads with the most common cause (unsupported characters
        # in the text — e.g. CJK, emoji, symbols outside the active voice's
        # phoneme set) rather than blaming server health. The synthesizer
        # is shared across users worldwide; Sapphire often emits non-English
        # characters that English-only voices can't render. Text itself is
        # always delivered — only the audio for those chunks is missing.
        if self._dropped_chunks and not interrupted:
            n = len(self._dropped_chunks)
            chunk_word = "chunk" if n == 1 else "chunks"
            yield {
                "type": "notice",
                "severity": "warning",
                "message": (
                    # a timeout is the engine falling behind, never the words: the old
                    # wording sent a slow GPU hunting for odd characters (2026-11-04)
                    f"{n} TTS {chunk_word} couldn't be voiced — the voice engine fell behind "
                    f"(busy GPU or CPU). Text is unaffected."
                    if self._abandoned.is_set() else
                    f"{n} TTS {chunk_word} couldn't be voiced — likely contains "
                    f"characters or symbols the current voice doesn't support. "
                    f"Text is unaffected."
                ),
            }
        yield {
            "type": "tts_stream_end",
            "stream_id": self._stream_id,
            "chunk_count": self._chunk_count,
            "interrupted": interrupted,
        }
        self._was_interrupted = interrupted
        self._close()

    def _wait_whole(self):
        """Whole (see __init__): wait until every chunk is made before the
        first is released. A Stop ends the wait (the drain after it sees the
        same Stop). An engine that stalls drops that chunk and the ones behind
        it: what was made is still spoken, and the notice says the rest fell."""
        for at, (_seg_queue, done_evt, _fut, meta) in enumerate(list(self.pending)):
            since = time.monotonic()
            while not done_evt.wait(_FLUSH_POLL_TIMEOUT_S):
                if self._is_cancelled():
                    return
                last = max(since, meta.get("started_at") or 0.0, meta.get("progress_at") or 0.0)
                if time.monotonic() - last > _stall_limit(meta):
                    logger.warning(f"[TTS-STREAM] chunk {meta.get('index')} stalled while the reply "
                                   f"was made whole: it and what's unmade after it are not voiced")
                    self._abandoned.set()
                    kept = deque(list(self.pending)[:at])
                    for item in list(self.pending)[at:]:
                        if item[1].is_set():
                            kept.append(item)       # made already: still spoken
                        else:
                            item[2].cancel()
                            self._dropped_chunks.append(item[3].get("index"))
                    self.pending = kept
                    return

    def _is_cancelled(self) -> bool:
        if self._skip_turn:                 # muted: stop_tts, or stop_stream by id
            return True
        if self._cancel_check is None:
            return False
        try:
            return bool(self._cancel_check())
        except Exception:
            return False

    # _await_with_cancel and _CANCELLED sentinel — removed 2026-05-18 when
    # _synth switched from "return one bytes blob" to "stream segments via
    # Queue." The new flush_and_close drain loop blocks on queue.get with
    # cancel polling baked in directly. (herring-table #7 wiring)

    def cancel(self):
        """Drop in-flight synth; fire tts_stream_end(interrupted=True) so
        plugins can finalize state (e.g. close a recording file)."""
        if self._closed:
            return
        for _seg_queue, _done_evt, fut, _meta in self.pending:
            try:
                fut.cancel()
            except Exception:
                pass
        self.pending.clear()
        if self._stream_started:
            self._fire_hook(
                "tts_stream_end",
                metadata={
                    "stream_id": self._stream_id,
                    "chunk_count": self._chunk_count,
                    "total_chars": self._total_chars,
                    "interrupted": True,
                    "system": self.system,
                },
            )
        self._close()

    def _executor(self) -> concurrent.futures.ThreadPoolExecutor:
        if self.executor is None:
            # 2 workers = enough to pipeline against LLM token rate; more
            # would just contend on Kokoro's single-process bottleneck. A
            # provider whose engine runs one synth at a time declares
            # synth_workers=1: a second worker only races it for the engine,
            # and an unfair lock let chunk N+1 go first (2026-11-08).
            try:
                workers = max(1, int(getattr(self.provider, "synth_workers", 2)))
            except (TypeError, ValueError):
                workers = 2
            self.executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=workers,
                thread_name_prefix="tts-stream",
            )
        return self.executor

    def _producing(self):
        """Settings of the chat whose words these are: the chat of the turn
        this pump speaks for (a chat by name, or the open chat's own turn;
        read live, so a voice she sets mid-reply is in it), else the one the
        owner named (a route's `chat`). None = neither: the house voice."""
        from core.tts.utils import turn_settings
        own = turn_settings()
        if isinstance(own, dict):
            return own
        return self._chat_settings if isinstance(self._chat_settings, dict) else None

    def _voice_now(self):
        """The voice for the next chunk: the caller's own, else the producing
        chat's (read per chunk, so a voice she sets mid-reply is heard in it),
        else the house voice. Checked against the engine in use (voice_of)."""
        from core.tts.utils import voice_of
        return self.voice_override or voice_of(self._producing())["voice"] or self._default_voice

    def _bind_own(self):
        """A turn speaks with ITS chat's speed and pitch (the open chat's own
        turn, a satellite, a room seat, a tab on another chat, Replay with
        its chat named), bound once at the stream's start, inside the turn
        (the turn's carrier is put on after this pump is built).
        `_default_voice` stays the house voice: it is what a chat's own voice
        degrades to when the engine makes nothing with it."""
        self._own_bound = True
        from core.tts.utils import voice_of
        own = voice_of(self._producing(), self.provider)
        if not self._explicit[0] and own["speed"]:
            self._speed = own["speed"]
        if not self._explicit[1] and own["pitch"]:
            self._pitch = own["pitch"]

    def _submit(self, chunk: dict):
        # Fire tts_chunk_text hook BEFORE synth — plugin can mutate text
        # or skip this chunk entirely via skip_tts.
        ev = self._fire_hook(
            "tts_chunk_text",
            tts_text=chunk["text"],
            metadata={
                "stream_id": self._stream_id,
                "chunk_index": chunk["index"],
                "boundary": chunk["boundary"],
                "pause_after_ms": chunk["pause_after_ms"],
                "system": self.system,
            },
        )
        if ev and ev.skip_tts:
            logger.debug(f"[TTS-STREAM] Plugin skipped chunk {chunk['index']} via tts_chunk_text")
            return
        # Plugin contract for tts_text:
        #   None         → plugin didn't set it (or no plugin) → use original
        #   ""/whitespace → plugin meant to mute this chunk → skip synth
        #   non-string   → plugin bug; log + use original (don't crash whole turn)
        #   string       → use the plugin's mutation
        # Old `or chunk["text"]` clobber silently restored original on empty
        # (defeating content-mod plugins) and crashed with TypeError on
        # non-string (killing the LLM turn). 2026-05-18 herring-table #4 #8.
        plugin_text = ev.tts_text if ev else None
        if plugin_text is None:
            text_to_synth = chunk["text"]
        elif not isinstance(plugin_text, str):
            logger.warning(
                f"[TTS-STREAM] Plugin returned non-string tts_text "
                f"({type(plugin_text).__name__}) for chunk {chunk['index']}; "
                f"using original text"
            )
            text_to_synth = chunk["text"]
        elif not plugin_text.strip():
            logger.info(
                f"[TTS-STREAM] Plugin emptied chunk {chunk['index']} text — "
                f"skipping synth"
            )
            return
        else:
            text_to_synth = plugin_text
        # Skip chunks that Kokoro will reject (no a-zA-Z0-9 = empty after
        # its whitelist filter = HTTP 400). Common case: chunks that are
        # pure emoji, unicode-only, or all-punctuation. We strip in
        # _clean_piece but markup-free emoji slips through. Skip silently
        # so the LLM's emoji-only sentences just don't get spoken (which
        # is what the user would expect anyway).
        if not _HAS_SPEECH_RE.search(text_to_synth or ""):
            # Never the words: this line once carried them, and a private
            # chat's reply sat in the plaintext log (live check 2026-11-26).
            logger.info(
                f"[TTS-STREAM] Skipping chunk {chunk['index']} — no speakable "
                f"chars ({len(text_to_synth or '')} chars)"
            )
            return
        meta = {
            "index": chunk["index"],
            "boundary": chunk["boundary"],
            "pause_after_ms": chunk["pause_after_ms"],
            "text": text_to_synth,
            "avatar": chunk.get("avatar"),      # tags this chunk carries (streaming.py)
        }
        if not self._own_bound:
            self._bind_own()
        # Per-stream voice: the producing chat's (a phone rule's persona
        # voice, a tab on another chat) beats the client's. Resolved here in
        # _submit — still inside the stream's context, so the brain override
        # ContextVar is visible.
        voice = self._voice_now()
        speed = self._speed
        logger.info(
            f"[TTS-STREAM] submit chunk {chunk['index']} "
            f"({chunk['boundary']}, {len(text_to_synth)} chars, "
            f"stream={self._provider_streams})"
        )
        # New shape: per-chunk Queue holds Kokoro pipeline segments as they
        # arrive over chunked-transfer. done flags when the worker has
        # finished iterating (or errored). Order preserved at the deque
        # level — segments from chunk N+1 don't emit until chunk N is fully
        # drained. 2026-05-18 herring-table #7.
        seg_queue: queue.Queue = queue.Queue()
        done_evt = threading.Event()
        fut = self._executor().submit(
            acting.carry(self._stream_synth), text_to_synth, voice, speed,      # a reply's speech: the person's, on a pooled worker
            seg_queue, done_evt, chunk["index"], meta,
        )
        self.pending.append((seg_queue, done_evt, fut, meta))

    def _stream_synth(self, text: str, voice: str, speed: float,
                      seg_queue: "queue.Queue", done_evt: threading.Event,
                      chunk_index: int, meta: Optional[dict] = None):
        """Worker-thread body: iterate provider.generate_stream() and push
        each segment into the chunk's Queue. On a non-streaming provider,
        fall back to a single generate() call and push one blob.

        The base class default of generate_stream yields a single blob
        from generate(), so this is also safe if a provider declares
        supports_streaming=True but ships the default impl."""
        n_segments = 0
        total_bytes = 0
        seconds = 0.0                   # audio made, when every segment is Ogg/Opus
        progress = meta if meta is not None else {}

        def _put(segment):
            nonlocal n_segments, total_bytes, seconds
            seg_queue.put(segment)
            n_segments += 1
            total_bytes += len(segment)
            if seconds is not None:
                sec = _ogg_seconds(segment)
                seconds = None if sec is None else seconds + sec
            progress["progress_at"] = time.monotonic()      # alive: resets the stall clock

        def _run(v):
            progress.setdefault("started_at", time.monotonic())   # first attempt only
            kw = {"pitch": self._pitch} if self._provider_pitch else {}
            if self._provider_streams:
                gen = self.provider.generate_stream(text, v, speed, **kw)
                try:
                    for segment in gen:
                        if self._abandoned.is_set():
                            break            # a Stop: the close below drops the provider's socket, its server stops
                        if segment:
                            _put(segment)
                finally:
                    close = getattr(gen, "close", None)
                    if close:
                        close()
            else:
                audio = self.provider.generate(text, v, speed, **kw)
                if audio:
                    _put(audio)

        try:
            if self._abandoned.is_set():
                return                       # given up on (or closed): never ask the engine
            try:
                _run(voice)
            except Exception as e:
                logger.warning(
                    f"[TTS-STREAM] chunk {chunk_index} voice '{voice}' synth failed: {e!r}"
                )
            # Transient failure ≠ bad voice: retry the stream's OWN voice once
            # before degrading, so a hiccup doesn't swap the speaker for one
            # chunk mid-reply (2026-08-08 — "retries being weird").
            if n_segments == 0 and not self._abandoned.is_set():
                try:
                    _run(voice)
                except Exception as e:
                    logger.warning(
                        f"[TTS-STREAM] chunk {chunk_index} same-voice retry failed: {e!r}"
                    )
            # A bad per-stream voice (wrong id, other provider's id, undownloaded
            # model) must degrade to the DEFAULT voice, not to silence — a muted
            # call reads as a dead line (2026-07-03: 'Eric' vs 'am_eric').
            # Default from the stream snapshot, not live state.
            default_voice = self._default_voice
            if n_segments == 0 and voice != default_voice and not self._abandoned.is_set():
                logger.warning(
                    f"[TTS-STREAM] chunk {chunk_index} produced nothing with "
                    f"'{voice}' — retrying with default '{default_voice}'"
                )
                _run(default_voice)
            rate = ""
            took = time.monotonic() - progress.get("started_at", time.monotonic())
            if n_segments and seconds and took > 0.05:
                r = seconds / took
                old = _SPEEDS.get(self._engine)
                _SPEEDS[self._engine] = r if old is None else 0.5 * old + 0.5 * r
                self.chunker.speed = _SPEEDS[self._engine]
                rate = f", {seconds:.1f}s audio at {r:.1f}x"
            logger.info(
                f"[TTS-STREAM] chunk {chunk_index} synth done: voice={voice} "
                f"streams={self._provider_streams} {n_segments} segments, {total_bytes} bytes{rate}"
            )
        except Exception as e:
            logger.warning(
                f"[TTS-STREAM] chunk {chunk_index} synth raised after "
                f"{n_segments} segments / {total_bytes} bytes: {e!r}"
            )
        finally:
            done_evt.set()

    def _drain_ready(self) -> list:
        """Non-blocking: drain Kokoro pipeline segments from the front-of-deque
        chunk's queue, emitting one tts_chunk SSE event per segment. Advance
        to the next pump-chunk only when the current one's done flag is set
        AND its queue is empty — preserves global segment order."""
        out: list = []
        while self.pending:
            seg_queue, done_evt, fut, meta = self.pending[0]
            # Cumulative counter on meta — survives across push() calls.
            # A chunk whose segments arrive split across multiple push()
            # invocations would otherwise reset the count between calls
            # and undercount (or, if all segments arrived in a PRIOR call
            # and the worker finishes between calls, falsely account a
            # successfully-emitted chunk as dropped). 2026-05-26.
            meta.setdefault("segments_emitted", 0)
            # Drain any segments already in the queue
            while True:
                try:
                    segment = seg_queue.get_nowait()
                except queue.Empty:
                    break
                event = self._build_chunk_event(segment, meta)
                if event:
                    out.append(event)
                    meta["segments_emitted"] += 1
            # Only advance to next chunk when this one is fully done
            if done_evt.is_set() and seg_queue.empty():
                # Mirror flush_and_close drop accounting: a chunk that
                # produced ZERO playable segments (Kokoro 400, decode fail,
                # plugin nulled audio_bytes) counts as a drop so the
                # end-of-stream notice surfaces it. Was a `pass` no-op until
                # 2026-05-20 — mid-stream drops were silently invisible.
                idx = meta.get("index")
                total = meta["segments_emitted"]
                if total == 0 and idx not in self._dropped_chunks:
                    self._dropped_chunks.append(idx)
                    logger.warning(
                        f"[TTS-STREAM] chunk {idx} dropped: zero playable segments emitted"
                    )
                else:
                    logger.info(
                        f"[TTS-STREAM] chunk {idx} emitted {total} segment(s)"
                    )
                self.pending.popleft()
            else:
                break  # hold here — preserve order
        return out

    def _build_chunk_event(self, audio_bytes, meta: dict):
        """Fire tts_chunk_audio hook (mutable bytes), then build the SSE
        event dict. Returns None when audio is empty, non-bytes (e.g. a
        misbehaving provider returned junk), or a plugin nulls it."""
        if not audio_bytes or not isinstance(audio_bytes, (bytes, bytearray)):
            return None
        content_type = getattr(self.provider, "audio_content_type", "audio/ogg")
        # A chunk can arrive as several segments (Kokoro streams long text in
        # pieces): `seg` tells them apart wherever (stream_id, index) was the key.
        seg = meta.get("seg_n", 0)
        meta["seg_n"] = seg + 1
        # Hook event uses a dict carrier so plugins can mutate or replace.
        carrier = {"audio_bytes": audio_bytes, "content_type": content_type}
        ev = self._fire_hook(
            "tts_chunk_audio",
            metadata={
                "stream_id": self._stream_id,
                "chunk_index": meta["index"],
                "segment": seg,
                "chunk_text": meta["text"],
                "avatar": meta.get("avatar"),
                "boundary": meta["boundary"],
                "pause_after_ms": meta["pause_after_ms"],
                "audio": carrier,
                "plays_here": self._plays_here,
                "device": self._device,
                "system": self.system,
            },
        )
        final_bytes = carrier.get("audio_bytes")
        final_ct = carrier.get("content_type") or content_type
        if not final_bytes:
            return None
        self._chunk_count += 1
        self._total_chars += len(meta["text"] or "")
        # Voiced, just not here: a plugin took the chunk (skip_tts in
        # tts_chunk_audio = "I sent this somewhere else"), or Play speech
        # here is off and this pump plays here. Counted as spoken, so the
        # end-of-stream drop notice stays honest. 2026-10-17.
        consumed = bool(ev is not None and ev.skip_tts)
        if consumed and not self._taken:
            self._taken = True
            if not self._remote:
                self.chunker.ramp = False   # its player may not start well on a short chunk while the engine shares its GPU
            logger.info(f"[TTS-STREAM] stream {self._stream_id[:8]}: a plugin plays the audio"
                        + ("" if self._remote else ", whole paragraphs from here (and next turn)"))
        if consumed or (self._plays_here and not getattr(config, "TTS_LOCAL_PLAYBACK", True)):
            meta["segments_emitted"] = meta.get("segments_emitted", 0) + 1
            return None
        return {
            "type": "tts_chunk",
            "audio_b64": base64.b64encode(final_bytes).decode("ascii"),
            "content_type": final_ct,
            "index": meta["index"],
            "seg": seg,
            "boundary": meta["boundary"],
            "pause_after_ms": meta["pause_after_ms"],
            "text": meta["text"],
            "stream_id": self._stream_id,
        }

    def _fire_hook(self, hook_name: str, tts_text: str = None, metadata: dict = None):
        """Fire a hook if any handlers exist. Returns the (possibly mutated)
        event for callers to read tts_text / skip_tts back, or None if no
        handlers were registered (cheap no-op path)."""
        if not hook_runner.has_handlers(hook_name):
            return None
        ev = HookEvent(
            tts_text=tts_text,
            config=config,
            metadata=metadata or {},
            chat_private=getattr(self, '_hook_private', None),
        )
        try:
            hook_runner.fire(hook_name, ev)
        except Exception as e:
            logger.warning(f"[TTS-STREAM] {hook_name} hook fire failed: {e!r}")
        return ev

    def _close(self):
        self._abandoned.set()                # its workers retry nothing past this
        _LIVE.pop(self._stream_id, None)
        if self._closed:
            return
        self._closed = True
        if self.executor is not None:
            # cancel_futures=True (Py 3.9+) prevents queued-but-not-started
            # futures from running on shutdown — reduces socket leaks in
            # CLOSE_WAIT on Windows after many stop-mid-stream cycles.
            # 2026-05-18 herring-table #16.
            self.executor.shutdown(wait=False, cancel_futures=True)
            self.executor = None
