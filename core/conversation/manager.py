"""Conversation-mode manager (v3 Rollout 2b) — "true speech mode".

Ties the driver + VAD gate + front-door to the fail-safe handoff. `start_local`
enters true speech mode using the local mic (headphone tier); `stop` exits and
restores wakeword. One manager per system; lives on the VoiceChatSystem.

The engine/gate tunables (VAD threshold, barge-hold, min-speech, endpoint-silence)
are read FRESH from settings on each `start_local`, so changing them in
Settings > Conversation takes effect on the next activation — no restart. The gate
and source_factory are injectable so this is unit-testable without silero or a mic.
"""
import logging
import threading

from core.conversation.driver import ConversationDriver
from core import acting

logger = logging.getLogger(__name__)

# A browser socket that drops without an Off is held this long for the tab to
# reconnect and resume — no mode exit, no wakeword flap. A dead tab still ends.
BROWSER_GRACE_S = 45


class ConversationManager:
    def __init__(self, system, gate=None, source_factory=None):
        self.system = system
        self._injected_gate = gate                 # tests inject; prod builds fresh per start
        self.driver = None                         # the OPERATOR's driver (local/browser)
        self._source_factory = source_factory or self._default_local_source
        # External sessions (phone calls) run OUTSIDE the operator's conversation
        # mode: they never touch conversation_mode_enabled or the wakeword — a call
        # doesn't contend for any local audio device, so the operator keeps their
        # ears (and can run local/browser mode concurrently). session_id -> record.
        self.external = {}
        self._external_lock = threading.Lock()     # slot-cap check races endpoint threads
        self._start_lock = threading.Lock()        # one start at a time: the second finds the mode on and builds nothing
        self._parked = None                        # browser source waiting out BROWSER_GRACE_S
        self._park_timer = None
        self._park_lock = threading.RLock()        # WS loop, the timer, and stop() all touch it

    def _default_local_source(self, driver, gate):
        import config
        # CONVERSATION_DTLN picks the local audio path: "none" = headphone tier (no echo cancel),
        # "256"/"512" = duplex DTLN AEC for open speakers. OFF (none) by default. If duplex can't load
        # (commonly the onnx models are absent — they live in gitignored user/) it soft-falls-back to
        # the headphone tier so conversation mode never breaks.
        dtln = str(getattr(config, "CONVERSATION_DTLN", "none")).lower()
        if dtln in ("256", "512"):
            src = None
            try:
                from core.conversation.duplex_source import DuplexConversationSource
                delay = float(getattr(config, "CONVERSATION_AEC_DELAY_MS", 0))     # 0 off; <0 auto; >0 manual
                guard = float(getattr(config, "CONVERSATION_BARGE_GUARD_MS", 300))
                floor = float(getattr(config, "CONVERSATION_BARGE_RMS_FLOOR", 0.03))
                src = DuplexConversationSource(driver, gate, dtln_model=dtln, aec_delay_ms=delay,
                                               barge_guard_ms=guard, barge_rms_floor=floor)
                src.start()
                driver.set_sink(src)               # the SAME object is the TTS sink
                logger.info(f"[CONV] using duplex/DTLN-{dtln} audio tier")
                return src
            except Exception as e:
                logger.warning(f"[CONV] duplex/DTLN tier unavailable ({e}); falling back to headphone tier")
                if src is not None:
                    try:
                        src.close()                # release any partial duplex stream before fallback
                    except Exception:
                        pass
        # headphone tier (default, dtln=none): input-only mic, no DTLN, no model dependency
        from core.conversation.local_source import LocalMicSource
        src = LocalMicSource(driver, gate)
        src.on_lost = self._mic_lost
        src.start()                                # raises on failure -> handoff restores wakeword
        return src

    def _build_gate(self, tuning=None):
        if self._injected_gate is not None:
            return self._injected_gate
        import config
        from core.conversation.vad import SpeechGate
        t = tuning or {}
        threshold = float(t.get("vad_threshold") or
                          getattr(config, "CONVERSATION_VAD_THRESHOLD", 0.5))
        return SpeechGate(threshold=threshold)

    def remember(self, mode):
        """Persist the Off/Local/Browser switch's choice so a restart resumes it.
        Callers record deliberate choices only — a drop or a dead tab is not 'off'."""
        import config
        if getattr(config, "CONVERSATION_LAST_MODE", "off") == mode:
            return                                 # browser reconnects re-confirm; skip the disk write
        from core.settings_manager import settings
        settings.set("CONVERSATION_LAST_MODE", mode, persist=True)

    def resume(self):
        """Boot: bring local mode back if it was on at shutdown. Browser mode
        resumes from its own tab (it owns the mic), so there is nothing to do here.
        Nobody is at the switch at boot: the session is the microphone's owner's."""
        with acting.unless_someone(acting.mic_owner(), 'voice'):
            self._resume()

    def _resume(self):
        import config
        if getattr(config, "CONVERSATION_LAST_MODE", "off") != "local":
            return
        # A restart always comes up with the vault locked, on an ordinary
        # chat. If the chat that was open when the app went down was private
        # (the store blanks its marker for one), the person was talking
        # hands-free to a private chat: the mic does not come back on by
        # itself in the ordinary chat (crash scout, 2026-11-26).
        try:
            from core import prompt_vault
            sm = self.system.llm_chat.session_manager
            if prompt_vault.vault_exists() and not getattr(sm, 'boot_last_active', 'unknown'):
                logger.warning("[CONV] local conversation mode NOT resumed: the chat open at shutdown was private. "
                               "Turn it on again when you are ready.")
                return
        except Exception as e:
            logger.warning(f"[CONV] local conversation mode not resumed (could not check the last chat: {type(e).__name__})")
            return
        logger.info("[CONV] resuming local conversation mode (it was on at shutdown)")
        if not self.start_local():
            logger.warning("[CONV] local conversation mode did not resume — "
                           "it needs wakeword on and a free mic; it will try again next boot")

    @property
    def active(self):
        return bool(getattr(self.system, "conversation_mode_enabled", False))

    def _build_driver(self, chat_name=None, tuning=None, tts_split=None, person=None):
        """Fresh driver from current settings so tuning applies without restart.
        chat_name targets a specific chat (phone calls); None = default (local/browser).
        `tuning` overrides individual engine knobs per session (a phone profile);
        falsy/absent values inherit the global Settings > Conversation keys.
        `tts_split` forces the TTS pump's split mode for this surface (phone =
        'sentence' so first audio doesn't wait for full generation)."""
        import config
        t = tuning or {}
        kw = {}
        if t.get("max_utterance_ms"):
            kw["max_utterance_ms"] = int(t["max_utterance_ms"])
        return ConversationDriver(
            self.system,
            chat_name=chat_name,
            tts_split=tts_split,
            person=person,
            # A surface may pin its own start word — "" for a Discord voice
            # channel, where everything said is already addressed by the plugin's
            # own gate (S6, 2026-09-22). Absent from tuning = the global setting.
            start_word=(str(t["start_word"]) if "start_word" in t
                        else str(getattr(config, "CONVERSATION_START_WORD", ""))),
            start_word_fuzzy=float(getattr(config, "CONVERSATION_START_WORD_FUZZY", 0.7)),
            endpoint_silence_ms=int(t.get("endpoint_silence_ms") or
                                    getattr(config, "CONVERSATION_ENDPOINT_SILENCE_MS", 700)),
            min_speech_ms=int(t.get("min_speech_ms") or
                              getattr(config, "CONVERSATION_MIN_SPEECH_MS", 200)),
            barge_hold_ms=int(t.get("barge_hold_ms") or
                              getattr(config, "CONVERSATION_BARGE_HOLD_MS", 90)),
            **kw,
        )

    def _mic_lost(self, why=''):
        """The local microphone stopped answering mid-session (unplugged, the
        sound server restarted): conversation mode ends, the wake word comes
        back if it can, and the person is told. Never raises."""
        try:
            with acting.unless_someone(acting.mic_owner(), 'voice'):
                logger.error(f"[CONV] the microphone stopped answering ({why}): conversation mode ended")
                self.stop()
                from core import notify
                notify.notify("Conversation mode stopped: the microphone stopped answering", 'warning',
                              "Check that it is plugged in and picked in Settings > Audio, then start "
                              "conversation mode again.", source='conversation', key='conversation-mic-lost',
                              go={'view': 'settings', 'tab': 'audio'}, owner=acting.person())
        except Exception as e:
            logger.error(f"[CONV] could not end conversation mode after the microphone was lost: {e}")

    def _refuse_without_stt(self):
        """Conversation mode is speech in, speech out: with speech recognition
        off every utterance was heard and dropped without a word. Refuse to
        start, and say why (self.refused, a toast and a notification)."""
        self.refused = ""
        from core.stt.stt_null import NullWhisperClient
        if not isinstance(getattr(self.system, "whisper_client", None), NullWhisperClient):
            return False
        self.refused = ("Conversation mode needs speech recognition, and it is off. "
                        "Pick a speech-to-text provider in Settings › STT, then try again.")
        logger.warning(f"[CONV] not started: {self.refused}")
        try:
            from core import notify
            notify.notify("Conversation mode did not start", 'warning', self.refused, source='conversation',
                          key='conversation-no-stt', go={'view': 'settings', 'tab': 'stt'},
                          owner=acting.person())          # whoever tried to start it
        except Exception as e:
            logger.debug(f"[CONV] notice skipped: {e}")
        return True

    def start_local(self):
        """Enter true speech mode on the local mic. Returns True if active."""
        with self._start_lock:                      # (a second start used to put its own driver over the running one's)
            if self.active:
                return True
            if self._refuse_without_stt():
                return False
            self.driver = self._build_driver()
            gate = self._build_gate()

            def acquire():
                return self._source_factory(self.driver, gate)

            ok = self.system.enter_conversation_mode(acquire)
            logger.info(f"[CONV] start_local -> {'ON' if ok else 'failed (wakeword intact)'}")
            return ok

    def start_browser(self, send_fn):
        """Enter true speech mode fed by a connected browser WS (v3 browser endpoint).

        `send_fn(dict)` must be thread-safe and never raise — the WS route bridges
        it onto its asyncio loop. Returns the BrowserConversationSource (the route
        pumps PCM/control into it) or None if the mode couldn't start.
        """
        if self.active or self._refuse_without_stt():
            return None
        self.driver = self._build_driver()
        gate = self._build_gate()
        from core.conversation.browser_source import BrowserConversationSource
        src = BrowserConversationSource(self.driver, gate, send_fn)

        def acquire():
            src.start()
            self.driver.set_sink(src)      # source IS the sink (duplex pattern)
            return src

        ok = self.system.enter_conversation_mode_external(acquire, source_label="browser")
        logger.info(f"[CONV] start_browser -> {'ON' if ok else 'failed'}")
        return src if ok else None

    def anothers_browser(self) -> bool:
        """Is a BROWSER session running that is another person's? One browser
        session runs at a time, on one tab's microphone. Any logged-in socket
        used to adopt it: a second person's tab took the first one's session,
        spoke into their chat as them and was sent their replies (hunt, v3
        rung 4). The local microphone's session is the house's: never
        another's."""
        if not self.active or getattr(self.system, "conversation_source", None) != "browser":
            return False
        me, owner = acting.person(), getattr(self.system, "conversation_owner", None)
        return me is not None and owner is not None and owner != me

    ANOTHERS = ("Someone else is using voice mode in their browser. One browser voice session runs at a time: "
                "try again when they have switched it off.")

    def park_browser(self, src):
        """The browser WS dropped without an Off: keep the mode, hold `src` for
        BROWSER_GRACE_S. False if src no longer owns the mode (already replaced/off)."""
        with self._park_lock:
            if self.system.conversation_session is not src:
                return False
            self._unpark()
            src.detach()
            self._parked = src
            self._park_timer = acting.spawn_timer(BROWSER_GRACE_S, self._park_expired, args=(src,))
            self._park_timer.daemon = True
            self._park_timer.start()
        logger.info(f"[CONV] browser session parked — waiting {BROWSER_GRACE_S}s for the tab to reconnect")
        return True

    def adopt_browser(self, send_fn):
        """A new socket takes the browser session over, with no stop/start (no
        mode or wakeword flap). A parked session resumes. A live one is taken
        from its socket - another tab, or this tab back before the server saw
        its old socket die (half-open: the client's retry often wins that
        race) - which is cut mid-turn and told bye. Returns the session, or
        None when there is no browser session to adopt."""
        from core.conversation.browser_source import BrowserConversationSource
        with self._park_lock:
            src = self.system.conversation_session
            if not isinstance(src, BrowserConversationSource):
                return None
            parked = self._parked is src
            self._unpark()
            if not parked:
                old = src._send
                src.detach()
                old({"type": "bye"})
            src.resume(send_fn)
        logger.info(f"[CONV] browser session {'resumed' if parked else 'taken over by a new socket'}")
        return src

    def _unpark(self):
        """Caller holds _park_lock."""
        if self._park_timer is not None:
            self._park_timer.cancel()
        self._parked = self._park_timer = None

    def _park_expired(self, src):
        # check + stop under one lock: a tab reconnecting right now either
        # resumed first (we bail) or waits and starts fresh after this stop
        with self._park_lock:
            if self._parked is not src:
                return
            self._unpark()
            logger.info(f"[CONV] browser tab didn't reconnect within {BROWSER_GRACE_S}s — ending conversation mode")
            if self.system.conversation_session is src:
                self.stop()

    def start_external(self, source_ctor, chat_name=None, source_label="external",
                       session_id=None, tuning=None, tts_split=None):
        """Start an external conversation session (a phone call). Each session gets
        its OWN driver + gate + source — N sessions run concurrently up to the slot
        cap (CONVERSATION_EXTERNAL_SLOTS). `source_ctor(driver, gate)` builds a
        source that is ALSO the TTS sink (duplex pattern) and must be `.start()`-ed
        by the ctor. Returns the source or None (slot cap / build failure).
        `tuning` (optional dict: vad_threshold / endpoint_silence_ms / min_speech_ms /
        barge_hold_ms / max_utterance_ms) overrides the global conversation knobs
        for THIS session only — the caller's audio profile (phone lines are noisier
        than a desk mic). Falsy entries inherit the global settings.

        Unlike the operator path this never touches conversation_mode_enabled or
        the wakeword — a call brings its own transport and contends for nothing
        local. End it with stop_external(session_id)."""
        import config
        import time
        import uuid
        cap = int(getattr(config, "CONVERSATION_EXTERNAL_SLOTS", 2))
        sid = session_id or uuid.uuid4().hex[:12]
        # A call rule or a voice channel pointed at a private chat: refused at
        # the door, like a device (core/devices/voice.chat_for). Its audio
        # crosses a carrier or a voice service both ways, and its replies
        # would draw on the private chat's history. Never named in the log.
        try:
            sm = self.system.llm_chat.session_manager
            _s = sm.get_settings_for(chat_name) if chat_name else sm.get_chat_settings()
        except Exception:
            _s = None
        if _s is None or (isinstance(_s, dict) and _s.get('private_chat')):
            logger.warning(f"[CONV] start_external({source_label}) refused: its chat is private "
                           f"or can't be read, and calls use ordinary chats")
            return None
        from core import acting
        whose = acting.key(chat_name, 'a call starting (start_external)')[0]
        with self._external_lock:
            if len(self.external) >= cap:
                logger.warning(f"[CONV] start_external({source_label}) refused — "
                               f"{len(self.external)}/{cap} slots in use")
                return None
            # A2: serialize per chat. Two live sessions on one chat each seed from a
            # start-of-session snapshot and persist the WHOLE messages column, so the
            # last writer silently erases the other's turns. One live stream per chat
            # name; a second caller targeting an already-live chat is refused here and
            # rejected by the caller like a busy line. One PERSON's chat: another
            # person's call on their own chat of the same name is not this line.
            if chat_name and any(r.get("chat") == chat_name and r.get("person") == whose
                                 for r in self.external.values()):
                logger.warning(f"[CONV] start_external({source_label}) refused — "
                               f"chat '{chat_name}' already has a live session")
                return None
            driver = self._build_driver(chat_name=chat_name, tuning=tuning,
                                        tts_split=tts_split, person=whose)
            gate = self._build_gate(tuning=tuning)
            try:
                src = source_ctor(driver, gate)
                driver.set_sink(src)       # source IS the sink (duplex pattern)
            except Exception as e:
                logger.error(f"[CONV] start_external({source_label}) source build failed: {e}")
                return None
            self.external[sid] = {"driver": driver, "src": src, "chat": chat_name, "person": whose,
                                  "label": source_label, "started": time.time()}
        logger.info(f"[CONV] start_external({source_label}) -> ON "
                    f"(session {sid}, {len(self.external)}/{cap} slots)")
        return src

    def stop_external(self, session_id):
        """End one external session: close its source, reset its driver (idempotent)."""
        with self._external_lock:
            rec = self.external.pop(session_id, None)
        if rec is None:
            return
        try:
            close = getattr(rec["src"], "close", None)
            if callable(close):
                close()
        except Exception as e:
            logger.warning(f"[CONV] external session {session_id} close error: {e}")
        rec["driver"].reset()
        logger.info(f"[CONV] external session {session_id} ended "
                    f"({len(self.external)} still active)")

    def external_chats(self):
        """Chat names owned by the acting person's live external sessions (phone
        calls). Web-origin stop/cancel must leave these chats' streams alone
        even when the operator is viewing one (viewing makes it the ACTIVE chat —
        chat-scoping alone can't tell the surfaces apart). Another person's call
        on a chat of the same name shields nothing of mine."""
        from core import acting
        mine = acting.key('', "whose calls are live (external_chats)")[0]
        with self._external_lock:
            return {rec.get("chat") for rec in self.external.values()
                    if rec.get("chat") and rec.get("person", mine) == mine}

    def stop(self):
        """Exit the OPERATOR's true speech mode and restore wakeword (idempotent).
        External sessions (phone calls) are untouched — they end individually via
        stop_external()."""
        with self._park_lock:
            self._unpark()
        self.system.exit_conversation_mode()
        if self.driver is not None:
            self.driver.reset()
