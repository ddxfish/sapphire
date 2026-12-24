"""Conversation-mode turn driver (v3 Rollout 2b — STREAMING).

Bridges the pure-logic ConversationEngine to Sapphire's streaming pipeline:
  on_turn(pcm)   -> STT (whisper) -> drive chat_stream():
                      content   -> event bus (VOICE_TURN_CHUNK)  [web UI streams in]
                      tts_chunk -> PumpkinChunker                [local audio streams out]
                    -> wait for audio to finish -> engine.turn_finished()
  on_barge_in()  -> cancel_generation() (halts chat_stream) + sink.stop() (cuts audio)

Routing voice through chat_stream (instead of the blocking chat()) is what makes
the reply stream to the UI AND makes the LLM cancellable for real barge-in.

With Settings > TTS "Stream speech" off the pump makes the reply whole and then
emits the same tts_chunk events, so she speaks once the reply is finished (a phone
call's sentence split streams whatever the switch says). STT/stream/sink are
injectable for tests.
"""
import difflib
import logging
import os

from core import acting
import re
import tempfile
import threading
import uuid
import wave

from core.conversation.engine import ConversationEngine
from core.event_bus import publish, Events

logger = logging.getLogger(__name__)


def _norm(s):
    return re.sub(r"[^\w\s]", "", s.lower()).strip()


def _is_room(chat) -> bool:
    try:
        from core import rooms
        return isinstance(chat, str) and bool(chat) and bool(rooms.is_room(chat))
    except Exception:
        return False


def match_start_word(text, phrases_csv, threshold=0.7):
    """STT-based start-word gate (no wakeword pause). `phrases_csv` = comma-separated start phrases
    (e.g. "hey sapphire, sapphire"). If `text` fuzzily begins with any phrase, return the remainder
    with that prefix stripped (may be ""). Return None if none match. Empty phrases_csv = feature
    OFF -> returns `text` unchanged so the caller doesn't gate."""
    phrases = [p.strip() for p in (phrases_csv or "").split(",") if p.strip()]
    if not phrases:
        return text                                # feature off
    words = text.split()
    best_ratio, best_strip = 0.0, 0
    for phrase in phrases:
        pn = _norm(phrase)
        base = len(pn.split())
        if base == 0:
            continue
        # Try a few leading-word windows so STT splitting one word into two still matches
        # (e.g. "sapphire" -> "staff fire" makes a 2-word phrase span 3 leading words).
        for k in range(max(1, base - 1), base + 3):
            if k > len(words):
                break
            r = difflib.SequenceMatcher(None, _norm(" ".join(words[:k])), pn).ratio()
            if r > best_ratio:
                best_ratio, best_strip = r, k
    if best_ratio >= threshold:
        return " ".join(words[best_strip:]).strip()  # strip the matched prefix
    return None                                      # no phrase matched -> gate


class ConversationDriver:
    def __init__(self, system, transcribe_fn=None, sink_factory=None,
                 sample_rate=16000, start_word="", start_word_fuzzy=0.7,
                 chat_name=None, tts_split=None, person=None, **engine_kw):
        self.system = system
        self.sample_rate = sample_rate
        self._chat_name = chat_name     # None = default chat (local/browser); set for phone calls
        # Whose session this is, kept from where it was made (a person's
        # switch or socket, a call's chat): the microphone threads that feed
        # it are the house's and name nobody (core/acting.py).
        self.person = person if person is not None else acting.key(chat_name or '', 'a voice session starting')[0]
        # ... and the API key it was started under, if any (a phone call a key's
        # turn placed): the session's turns run with that key's permissions.
        from core import token_perms
        self.key = token_perms.caller_id()
        # Hands-free follows the open chat. It remembers the chat it last
        # heard the person in: if that was a PRIVATE chat and it is no longer
        # where voice lands (the vault locked, a restart, an eviction), the
        # session is over until the person turns it on again
        # (core/voice_privacy). None until the first utterance of a session.
        self._heard_in = None
        self._session_over = False
        self._tts_split = (tts_split or "").strip().lower() or None   # per-surface pump split mode
        self._cue_fn = None             # optional turn-cue player (v2.9 soundscape)
        self._llm_timeout = 0.0         # >0 arms the one-shot silent regen on first-token timeout
        self._transcribe_fn = transcribe_fn or self._whisper_transcribe
        self._sink_factory = sink_factory          # injectable; default = PumpkinChunker
        self._sink = None
        self._active_sink = None                   # set during a turn so barge-in can reach it
        self._turn_gen = 0                         # bumped per claimed turn / abandon_turn (H14)
        self._start_word = start_word or ""        # STT start-word gate (off when empty)
        self._start_word_fuzzy = float(start_word_fuzzy)
        self._privacy_gate_logged = False          # one loud log per session, not per turn
        self.engine = ConversationEngine(
            on_turn=self._on_turn,
            on_barge_in=self._on_barge_in,
            sample_rate=sample_rate,
            **engine_kw,
        )

    # ── front-door entry ────────────────────────────────────────────────────
    def push_frame(self, pcm, is_speech):
        self.engine.push_frame(pcm, is_speech)

    def reset(self):
        self.engine.reset()

    def set_sink(self, sink):
        """Use an externally-built sink. The duplex source is its own sink (one stream,
        both directions), so the manager wires it here instead of building a PumpkinChunker."""
        self._sink = sink

    def set_cues(self, fn):
        """Optional turn-cue player: fn(name) with name in {'think','barge','error'}.
        think = still working (fires ~1/s from capture until her first audio),
        barge = user interrupted and the floor is theirs,
        error = the turn failed (canned spoken apology). Wired per-surface
        (phone today; conversation/wakeword modes join in the v2.9 soundscape)."""
        self._cue_fn = fn

    def set_llm_timeout(self, seconds):
        """Per-surface LLM deadline (phone today). The actual read timeout rides
        the call chat's `llm_request_timeout` setting into the provider client;
        this arms the matching one-shot SILENT retry on the stream — the caller
        hears a quick triple think-tick, never an apology, unless the retry
        also dies (then the 'error' cue speaks as usual)."""
        self._llm_timeout = float(seconds or 0)

    def _retry_cue(self):
        for _ in range(3):              # triple-tick: the line's alive, still working
            self._cue("think")

    def _cue(self, name):
        if self._cue_fn is None:
            return
        try:
            self._cue_fn(name)
        except Exception as e:
            logger.debug(f"[CONV] cue '{name}' failed: {e}")

    # ── engine callbacks ────────────────────────────────────────────────────
    def _on_turn(self, pcm):
        self._spawn(self._run_turn, pcm)           # non-blocking: STT/LLM/TTS off the audio path

    def _on_barge_in(self):
        # on the source's thread: as the session's person, like the turn it cuts
        with acting.unless_someone(getattr(self, 'person', None), 'voice'):
            self._barge_in()

    def _barge_in(self):
        logger.info("[CONV] barge-in fired -> cancelling LLM + cutting audio")
        try:
            # Scope the cancel to THIS conversation's chat. cancel_streams
            # treats chat_name=None as EVERY stream in the process (the old
            # comment here said "None = active chat" — it never was), so a
            # local/browser barge-in killed a live phone call / Discord turn
            # / cadence turn mid-sentence (broadsword H9 ×2). Resolve the
            # active chat for the operator's own driver; if even that fails,
            # at least spare the external (phone) chats like the web routes do.
            # The chat the live turn actually runs in, first: with a room open,
            # the landing chat is the room while the turn ran in the Chat
            # view's chat - the cancel found no stream, her LLM kept going and
            # the old answer resumed after the person spoke over it (hunt 21).
            chat = self._chat_name or getattr(self, '_turn_chat', None)
            exclude = None
            if chat is None:
                try:
                    from core.chat.history import landing_chat
                    chat = landing_chat(self.system.llm_chat.session_manager)   # a chat room open on the screen, else the active chat
                except Exception:
                    chat = None
                if chat is None:
                    try:
                        exclude = list(self.system.get_conversation_manager().external_chats())
                    except Exception:
                        exclude = None
            self.system.cancel_generation(chat_name=chat, exclude_chats=exclude)
        except Exception as e:
            logger.warning(f"[CONV] barge-in cancel_generation failed: {e}")
        sink = self._active_sink
        if sink is not None:
            try:
                sink.stop()                        # cut local audio now
            except Exception as e:
                logger.warning(f"[CONV] barge-in sink.stop failed: {e}")
        self._cue("barge")                         # floor's yours — she heard you

    # ── the streaming turn ──────────────────────────────────────────────────
    def _voice_gone(self) -> bool:
        """Before anything is transcribed: may this hands-free utterance be
        heard at all? False for a call (its chat is fixed)."""
        if self._chat_name:
            return False
        from core.voice_privacy import voice_lands, VOICE_SESSION_OVER_MSG
        now = voice_lands(self.system)
        was = getattr(self, '_heard_in', None)
        if not getattr(self, '_session_over', False) and was and was[1] and (now[0] != was[0]):
            self._session_over = True
            logger.warning("[CONV] the private chat this session was talking in is no longer open — "
                           "conversation mode stopped for this session")
        if getattr(self, '_session_over', False):
            try:
                from core.event_bus import publish, Events
                publish(Events.STT_ERROR, {"message": VOICE_SESSION_OVER_MSG},
                        owner=acting.person() or acting.EVERYONE)       # this session's person
            except Exception:
                pass
            self._cue("error")
            return True
        self._heard_in = now                 # an ordinary chat switch: hands-free follows, as it always did
        return False

    def _run_turn(self, pcm):
        """A spoken turn, as whoever the voice session belongs to: the person
        whose browser started it (that source's thread carries them), else the
        person the session was made for (self.person)."""
        from core import token_perms
        with acting.unless_someone(getattr(self, 'person', None), 'voice'), \
                token_perms.as_caller(getattr(self, 'key', None) or token_perms.caller_id()):
            return self._run_turn_as_owner(pcm)

    def _run_turn_as_owner(self, pcm):
        # A turn refused HERE (before the try below, whose finally gives the
        # floor back) must give it back itself: the engine went to RESPONDING
        # with barge-in off when the utterance ended, and in that state every
        # later frame is dropped. One refusal and conversation mode was deaf
        # for good, the switch still reading ON (hunt, pass 3).
        if self._voice_gone():
            self.engine.turn_finished()
            return
        _spoken_in = getattr(self, '_heard_in', None)
        # ONE chat for the whole turn: a call's own, else where the person's
        # voice lands (a chat room open on the screen, else the open chat),
        # as read when they began to speak. The gates judge it, the turn is
        # queued on it and its events name it. Before, the gate and the queue
        # used the Chat view's chat while a room was open: hands-free talked
        # to a chat nobody was looking at (Krem's vote A, 2026-12-06).
        _lands = self._chat_name or (_spoken_in[0] if _spoken_in else None)
        _room = not self._chat_name and _is_room(_lands)
        # Voice privacy gate (vault v1.1): a private chat refuses cloud STT
        # (voice in) AND cloud TTS (speech out). Either leak kills the whole
        # turn — a half-voice call is a dead line, not privacy.
        # A chat that cannot be read (sealed, a database error) is judged as
        # private, and a check that fails refuses the turn. Before, both were
        # taken as "ordinary" and the words went to a cloud transcriber before
        # the turn itself refused (bug hunt 2026-11-26). This driver is also
        # the person's own conversation mode at the desk, where a private
        # chat with local speech is fine: calls into private chats are turned
        # away where they start (manager.start_external).
        try:
            sm = self.system.llm_chat.session_manager
            _settings = sm.get_settings_for(_lands) if _lands else sm.get_chat_settings()
        except Exception:
            _settings = None
        if _settings is None:
            _settings = {'private_chat': True}
        try:
            from core.voice_privacy import stt_gate_reason, tts_gate_reason
            # (a room: nothing is spoken at this door, the seats' own turns are gated where they speak)
            _gate = stt_gate_reason(_settings) or ('' if _room else tts_gate_reason(_settings))
            if not _gate and self._chat_name and _settings.get('private_chat') is True:
                # A CALL (a phone, a voice channel) is turned away from a private
                # chat where it starts (manager.start_external), once. A chat
                # made private while the call was live kept being served: local
                # speech passes the two gates above, and her replies went down
                # the line (Blue hunt). The desk's own hands-free is not a call.
                _gate = "this chat is private now, and a call cannot go on in a private chat"
        except Exception:
            _gate = "voice privacy could not be checked"
        if _gate:
            if not self._privacy_gate_logged:
                logger.warning(f"[CONV] {_gate} — this voice turn is refused (said once per session here)")
                self._privacy_gate_logged = True
            # Said to the person every time, and the floor given back: the next
            # utterance is judged afresh (they may have moved to an ordinary chat).
            try:
                publish(Events.STT_ERROR, {"message": _gate[:1].upper() + _gate[1:]},
                        owner=acting.person() or acting.EVERYONE)
            except Exception:
                pass
            self._cue("error")
            self.engine.turn_finished()
            return

        message_id = uuid.uuid4().hex
        # Turn cues: a soft think-pulse every second until her audio starts
        # flowing — fills the STT+LLM dead air that reads as a hung line on a
        # phone call. (No capture-tick: it sat too close to the first pulse to
        # read as a separate signal — Krem's live-call verdict 2026-07-15.)
        pulse_stop = threading.Event()
        if self._cue_fn is not None:
            def _pulse():
                while not pulse_stop.wait(1.0):
                    self._cue("think")
            acting.spawn(target=_pulse, daemon=True, name="conv-think-pulse").start()
        # Turn ownership (H14, Discord hunt 2026-09-12): a surface that replaces
        # a live turn (new addressed utterance, stop command) calls abandon_turn(),
        # which bumps the generation. The replaced turn's `finally` below then
        # sees a mismatch and leaves the NEW turn's sink and engine state alone.
        entry_gen = self._turn_gen
        my_gen = None
        _foreign, _queue_chat = False, ''
        try:
            # stt_audio: plugins read the voice while Whisper reads the words.
            # Skipped when Discord's per-speaker bridge already holds the text
            # (pcm is a second of placeholder silence then). A call carries
            # someone else's voice: its own lane, so plugins can tell.
            utterance = None
            if not getattr(self, '_discord_pending_text', None):
                from core.stt.utterance import heard
                utterance = heard(pcm, rate=self.sample_rate, chat=_lands,
                                  lane='call' if self._chat_name else 'conversation')
            text = self._transcribe_fn(pcm)
            if not (text and text.strip()):
                logger.info("[CONV] turn: no usable speech, skipping")
                return
            # post_stt hook — same contract as the wakeword and /api/stt
            # lanes (H8 class): plugins can correct/translate/normalize the
            # transcription. Conversation mode was the only STT lane that
            # bypassed it. Fires before start-word matching so a correction
            # can rescue a mis-heard start word.
            from core.hooks import hook_runner, HookEvent
            if hook_runner.has_handlers("post_stt"):
                import config as _config
                # `lane` as on stt_audio: 'call' = a bound session (a phone
                # call, a voice channel), one per chat - a plugin can tell its
                # own caller's words from a desk mic's in the same chat.
                stt_event = HookEvent(input=text, config=_config,
                                      metadata={"system": self.system, "utterance": utterance,
                                                "lane": 'call' if self._chat_name else 'conversation'})
                if self._chat_name or _lands:
                    # A call's own chat, or where the desk's voice lands (a
                    # room on the screen): never whatever the pointer is on.
                    # Privacy is resolved for the chat this turn runs in.
                    stt_event.chat_name = self._chat_name or _lands
                hook_runner.fire("post_stt", stt_event)
                text = stt_event.input
                if not (text and text.strip()):
                    logger.info("[CONV] turn: post_stt hook emptied the utterance, skipping")
                    return
            gated = match_start_word(text, self._start_word, self._start_word_fuzzy)
            if gated is None:
                logger.info("[CONV] turn: start word not matched, ignoring utterance")
                return
            text = gated.strip()
            if not text:
                logger.info("[CONV] turn: start word only, nothing to act on")
                return
            # ...and again now the words are ready: transcription took time,
            # and the chat they were spoken to may have left meanwhile
            if not self._chat_name:
                from core.voice_privacy import voice_moved, VOICE_MOVED_MSG
                if voice_moved(self.system, _spoken_in):
                    logger.warning("[CONV] the chat changed while the person was speaking — utterance dropped")
                    try:
                        publish(Events.STT_ERROR, {"message": VOICE_MOVED_MSG},
                                owner=acting.person() or acting.EVERYONE)
                    except Exception:
                        pass
                    self._cue("error")
                    return
            logger.info("[CONV] turn: transcribed user utterance -> streaming")

            try:
                _active = self.system.llm_chat.session_manager.get_active_chat_name()
            except Exception:
                _active = None
            _queue_chat = _lands or _active or ''
            from core.chat.history import foreign_to_open
            _foreign = foreign_to_open(_queue_chat, _active)
            if _room:
                # A chat room is open: the words are the person's LINE there
                # and the seats answer with their own turns and voices
                # (core/rooms.py), as with the wake word and a satellite.
                # No turn of hers runs at this door and nothing is spoken here.
                from core.chat import inbox
                inbox.turn(_queue_chat, lambda: None, source='conversation', lane='now', text=text)
                logger.info("[CONV] turn: the words went to the open chat room as the person's line")
                return

            sink = self._ensure_sink()
            self._turn_gen += 1
            my_gen = self._turn_gen
            sink.start()
            self._active_sink = sink
            # `foreign`: this turn runs in a chat that is not the open one (a
            # phone call's side chat) — the web UI must NOT render it into
            # whatever chat is being viewed (it streamed in, then vanished on
            # reconcile). The events NAME the chat the turn is queued on: the
            # desk microphone's used to carry no chat at all, so every tab
            # painted them and nothing could tell whose they were.
            publish(Events.VOICE_TURN_START, {"message_id": message_id, "user_text": text,
                                              "chat": _queue_chat or None, "foreign": _foreign})

            def _body():
                # Inbox (2026-10-06): this runs when it is the chat's turn, on
                # the inbox's drainer thread in this caller's context, and
                # exclusive — it used to begin a NON-exclusive stream that
                # could land on top of a live turn in the same chat.
                # A newer utterance superseded this one while it waited in line
                # (the caller said "hello?" twice): its turn is moot — running it
                # would feed a stale reply into the newer turn's sink (2026-10-07).
                if my_gen != self._turn_gen:
                    logger.info("[CONV] queued utterance superseded before it ran — skipped")
                    return
                # The chat this utterance was queued on, not whatever is active
                # when the line reaches it: a bound rail's own chat, else the
                # active chat AT QUEUE TIME (pinned only if the pointer moved).
                target = self._chat_name or self.system.llm_chat.queued_target(_queue_chat)
                stream, sid, chat = self.system.llm_chat.begin_stream(target, exclusive=True)
                self._turn_chat = chat                  # what a barge-in cancels
                if self._tts_split:
                    # Phone surface: force the sentence-split pump so the first
                    # sentence synthesizes while the rest still generates, whatever
                    # the global streaming switch says (dead air on a call otherwise).
                    stream.tts_split_override = self._tts_split
                if self._chat_name:
                    # A phone call or a bot's channel is elsewhere: Settings >
                    # Voice > Play speech here does not govern this stream.
                    stream.tts_plays_here = False
                if self._llm_timeout > 0:
                    # One silent regen if the provider never sends a first token
                    # before the read timeout — the caller only hears the tick.
                    stream.timeout_retry = 1
                    stream.on_timeout_retry = self._retry_cue
                try:
                    armed = False    # barge-in stays blocked until AUDIO actually flows
                    # Play speech here off on the local/browser sink: no audio
                    # will come this turn. The pulse covers the wait for her
                    # first token and stops there; nothing to barge into, so
                    # the turn stays unarmed and ends on its own. 2026-10-17.
                    from core.tts.tts_client import local_playback_on
                    muted_here = not self._chat_name and not local_playback_on()
                    for event in stream.chat_stream(text):
                        if getattr(stream, "cancel_flag", False):
                            # A barge-in, or Stop. Nothing more of this turn is played or shown, and the
                            # engine is left to end ITSELF: on its way out it saves what she had said.
                            # Leaving this loop closed it wherever it stood, before that save, and a
                            # reply she was cut off in could be gone from the chat (core/chat/turn.py).
                            continue
                        et = event.get("type") if isinstance(event, dict) else None
                        # D1: arm only on tts_chunk (real audio), NOT "content". Thinking
                        # is streamed as <think>-wrapped content events with no audio, so
                        # arming on content let a caller's talk-pause-talk cadence cancel a
                        # reasoning model's turn during its silent thinking phase.
                        if not armed and et == "tts_chunk":
                            pulse_stop.set()          # her voice takes over from the pulse
                            self.engine.arm_barge()   # she's speaking now — interruptible
                            armed = True
                        if muted_here and et == "content" and not pulse_stop.is_set():
                            pulse_stop.set()          # she answered; the answer plays elsewhere
                        if et == "content":
                            publish(Events.VOICE_TURN_CHUNK,
                                    {"message_id": message_id, "text": event.get("text", ""),
                                     "chat": _queue_chat or None, "foreign": _foreign})
                        elif et == "tts_chunk":
                            sink.feed_chunk(event)
                        elif et == "error":
                            # chat_stream signals some faults as yielded events, not
                            # raises (e.g. private-prompt block). Surface them like
                            # any other turn failure instead of ending in silence.
                            raise RuntimeError(event.get("text") or "stream error event")
                finally:
                    self.system.llm_chat.end_stream(sid, chat)
                    # _turn_chat is kept until her audio has finished (the
                    # outer finally): a barge-in during her last words used to
                    # find it gone and cancel wherever voice lands instead,
                    # which with a chat room open was the ROOM's live turns.

            from core.chat import inbox
            if _queue_chat:
                # (a bound rail's own chat, else the active chat right now)
                inbox.turn(_queue_chat, _body, source='conversation', lane='now', text=text)
            else:
                _body()
        except Exception as e:
            logger.error(f"[CONV] streaming turn failed: {e}")
            # Spoken failure cue: a dead provider must not read as a hung line.
            # Surfaces that wired cues (phone) play a canned "sorry, I glitched"
            # — pre-synthesized, so it works even when TTS is the thing that died.
            self._cue("error")
        finally:
            pulse_stop.set()
            owner = my_gen if my_gen is not None else entry_gen
            if self._turn_gen == owner:
                if my_gen is not None:
                    # finish / wait / TURN_END used to sit in the try body, so any
                    # provider or TTS error skipped all three: playback never
                    # finished, the phone's armed <<HANG UP>> never fired, the local
                    # chunker's worker spun forever, the browser's Stop stayed lit
                    # (Discord hunt 2.13.0, row 64). my_gen is None = an early
                    # return before sink.start(): nothing to finish. Guarded by the
                    # generation so a replaced turn never finishes the NEW turn's
                    # stream (row 11).
                    try:
                        sink.finish()
                    except Exception as _e:
                        logger.debug(f"[CONV] sink.finish failed: {_e}")
                    try:
                        self._wait_sink(sink)          # stay RESPONDING until audio finishes
                    except Exception as _e:
                        logger.debug(f"[CONV] sink wait failed: {_e}")
                    publish(Events.VOICE_TURN_END, {"message_id": message_id,
                                                    "chat": _queue_chat or None, "foreign": _foreign})
                # Re-check AFTER the drain: a surface can replace this turn while
                # its audio is still playing (H14's test), and then the sink and
                # engine belong to the newer turn.
                if self._turn_gen == owner:
                    self._active_sink = None
                    if my_gen is not None:
                        self._turn_chat = None     # her audio is over: nothing of this turn is left to cancel
                    self.engine.turn_finished()    # no-op if a barge-in already moved us on
                else:
                    logger.debug("[CONV] turn replaced during its drain — cleanup left to the newer turn")
            else:
                logger.debug("[CONV] stale turn cleanup skipped — a newer turn owns the sink")

    def abandon_turn(self):
        """A surface is replacing the live turn: retire it now. Clears the sink
        hand-off, returns the engine to IDLE, and bumps the generation so the
        old turn thread's own cleanup cannot touch what comes next."""
        self._turn_gen += 1
        self._active_sink = None
        self.engine.turn_finished()

    # ── external speech (call greetings) ────────────────────────────────────
    def speak_direct(self, audio_bytes, on_begin=None):
        """Play pre-synthesized audio as an engine-aware pseudo-turn. The engine
        holds RESPONDING while it plays (barge armed), so a listener talking over
        it interrupts cleanly instead of spawning a parallel turn. Blocks until
        the audio drains or a barge-in cuts it. Returns False if the engine was
        already mid-turn (audio is skipped — never stomp a live utterance).
        `on_begin` fires once the engine commits, before the first frame plays —
        the caller's hook for recording what is about to be said."""
        import base64
        if not audio_bytes:
            return False
        if not self.engine.begin_response():
            logger.info("[CONV] speak_direct skipped — engine not idle")
            return False
        if on_begin is not None:
            try:
                on_begin()
            except Exception as e:
                logger.warning(f"[CONV] speak_direct on_begin failed: {e}")
        sink = self._ensure_sink()
        sink.start()
        self._active_sink = sink
        self.engine.arm_barge()
        try:
            sink.feed_chunk({"audio_b64": base64.b64encode(audio_bytes).decode()})
        finally:
            # Same leg as _run_turn (row 64): a feed failure must still finish
            # and drain the sink, or the surface stays "speaking" forever.
            try:
                sink.finish()
            except Exception as _e:
                logger.debug(f"[CONV] speak_direct finish failed: {_e}")
            try:
                self._wait_sink(sink)
            except Exception as _e:
                logger.debug(f"[CONV] speak_direct wait failed: {_e}")
            self._active_sink = None
            self.engine.turn_finished()    # no-op if a barge-in already moved us on
        return True

    # ── sink ────────────────────────────────────────────────────────────────
    def _ensure_sink(self):
        if self._sink is None:
            if self._sink_factory is not None:
                self._sink = self._sink_factory()
            else:
                from core.tts.pumpkin_chunker import PumpkinChunker
                tts = getattr(self.system, "tts", None)
                self._sink = PumpkinChunker(
                    output_device=getattr(tts, "output_device", None),
                    output_rate=getattr(tts, "output_rate", None) or 48000,
                )
        return self._sink

    def _wait_sink(self, sink, timeout=180):
        waiter = getattr(sink, "wait", None)   # duplex sink: poll-drain (no per-turn worker)
        if callable(waiter):
            waiter(timeout=timeout)
            return
        w = getattr(sink, "_worker", None)     # PumpkinChunker: join the playback worker
        if w is not None and hasattr(w, "join"):
            w.join(timeout=timeout)

    # ── helpers ─────────────────────────────────────────────────────────────
    def _spawn(self, target, *args):
        acting.spawn(target=target, args=args, daemon=True).start()

    def _whisper_transcribe(self, pcm):
        wc = getattr(self.system, "whisper_client", None)
        if wc is None:
            return None
        fd, path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(self.sample_rate)
                w.writeframes(pcm)
            return wc.transcribe_file(path)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
