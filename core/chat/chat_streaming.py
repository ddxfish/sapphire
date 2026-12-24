import json
import logging
from core import log_safe
import re
import time
from typing import Generator, Union, Dict, Any
import config
from .chat_tool_calling import strip_ui_markers, _extract_tool_images, filter_to_thinking_only, cap_tool_result_text, bad_args_result, cut_call
from core.ui_markers import stage_cards, for_browser
from core import think as _think
from .llm_providers import LLMResponse, get_generation_params
from .llm_providers.base import LENGTH_FINISH
from .llm_providers.call import Pump, near_limit
from .llm_errors import explain_block, explain_finish, is_context_error
from . import budget
from core import documents
from core.event_bus import publish, Events
from core.hooks import hook_runner, HookEvent
from core.metrics import metrics as token_metrics
from core.tts.stream_pump import StreamingTTSPump

logger = logging.getLogger(__name__)


def _whole(value, default):
    """A count from the settings as a whole number above zero. Saved as "10" or 10.5 (a hand-edited file,
    a typed 5.5), it was handed to range() and to a slice, and every turn on every lane failed until the
    setting was fixed by hand."""
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return default
    return n if n > 0 else default


PRIVATE_GATE_WORDS = ("🔒 Private mode is on, but this chat isn't private, so nothing "
                      "was sent. Pick a private chat or make this one private. "
                      "To talk here, lock the vault.")


def private_gate(session_manager):
    """THE gate (2026-11-07, replaces the talk-stamp): an operator turn in a
    PUBLIC chat while the vault is OPEN is refused — returns the refusal
    words, or None to let the turn run. A private expectation never routes
    public, and nothing decides privacy for the person: they choose in the
    app (shared/private-picker.js), which flips the chat through the
    settings PUT (that encrypts it). Voice can't show a picker, so voice
    hears these words. Skips: no/locked vault (no private mode), managed
    mode, already-private, MODE-TAGGED chats (game/story/room/limbo are
    plugin surfaces, public by nature — Krem 2026-11-07). Reads the
    override-aware settings, so a by-name operator turn is gated on ITS
    chat. Unreadable state REFUSES (fail closed)."""
    try:
        from core import prompt_vault
        vs = prompt_vault.vault_status()
        if not (vs.get('exists') and vs.get('unlocked')):
            return None
        from core.settings_manager import settings as sm_settings
        if sm_settings.is_managed():
            return None
        cur = session_manager.get_chat_settings() or {}
        if cur.get('private_chat') or cur.get('mode'):
            return None
        logger.info("[VAULT] turn refused — public chat while the vault is open")
        return PRIVATE_GATE_WORDS
    except Exception as e:
        logger.warning(f"[VAULT] private gate couldn't check — turn refused: {e}")
        return ("🔒 Couldn't check whether this chat is private, so nothing was "
                "sent. Try again in a moment.")


def _stash_pasted(images):
    """One img: handle per pasted image, or None where the store refused (that
    one stays inline in the row). Bytes are stored as they arrive — the upload
    route already applied IMAGE_UPLOAD_MAX_WIDTH; nothing resizes twice."""
    import base64
    from core import images as ci
    out = []
    for img in images:
        try:
            out.append(ci.stash(base64.b64decode(img.get("data", "")), visible=True))
        except Exception as e:
            logger.warning(f"[STREAM] pasted image kept inline (store refused: {e})")
            out.append(None)
    return out



def usage_metadata(provider_key, model, response, content, thinking, start, end):
    """The metrics block an assistant row carries (the ui.js footer): the
    provider's usage when it sent one, else chars/4 estimates. ONE builder:
    the chat turn, the forced final and the game room's seat all stamp it."""
    usage = getattr(response, 'usage', None) if response else None
    thinking_tokens = len(thinking) // 4 if thinking else 0
    if usage:
        content_tokens = usage.get("completion_tokens", 0)
        prompt_tokens = usage.get("prompt_tokens", 0)
        total_tokens = usage.get("total_tokens", 0)
    else:
        content_tokens = len(content) // 4 if content else 0
        prompt_tokens = 0
        total_tokens = content_tokens + thinking_tokens
    duration = round(end - start, 2)
    meta = {
        "provider": provider_key,
        "model": model,
        "start_time": time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(start)),
        "end_time": time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(end)),
        "duration_seconds": duration,
        "tokens": {
            "content": content_tokens,
            "thinking": thinking_tokens,
            "prompt": prompt_tokens,
            "total": total_tokens,
            "estimated": not usage
        },
        "tokens_per_second": round(content_tokens / duration, 1) if duration > 0 else 0
    }
    for k in ("cache_read_tokens", "cache_write_tokens"):
        if usage and usage.get(k):
            meta["tokens"][k] = usage[k]
    return meta


# The words of the row a Stop leaves when it came before any reply (the
# thinking so far is kept beside them; see the cancel path).
STOPPED_THINKING = "Stopped while thinking, before any reply."
# ... and of the row a Stop leaves when a TYPED turn had nothing at all yet: the
# reason, where there is no reply to keep. For the person, never for the model.
STOPPED_EARLY = "Stopped before any reply."


def _stamp_finish(metadata, finish, content, provider_key, note=True, response=None):
    """A row's metadata learns how its generation ended: `finish`, plus the
    cutoff words (llm_errors.explain_finish, ui.js renders them) when that was
    the reply token ceiling, or `blocked` (llm_errors.explain_block) when the
    provider or its safety check stopped it. `response`: the provider's
    LLMResponse, for its own word on a block. The one stamp every row builder
    here calls."""
    if metadata is None or not finish:
        return
    metadata["finish"] = finish
    blocked = explain_block(finish, getattr(response, 'finish_details', None), provider_key)
    if blocked:
        metadata["blocked"] = blocked
    cutoff = (explain_finish(finish, bool((_think.split(content)[0] or '').strip()), provider_key,
                             metadata.get("model")) if note else None)
    if cutoff:
        metadata["cutoff"] = cutoff

class StreamingChat:
    def __init__(self, main_chat):
        self.main_chat = main_chat
        self.tool_engine = main_chat.tool_engine
        self.cancel_flag = False
        self.current_stream = None
        # Voice-mute for the current message (left-button "stop TTS"): drops this
        # stream's TTS without cancelling the LLM. Read by the pump's cancel_check
        # (flush_and_close bails) + set on the pump's _skip_turn (push no-ops). NOT
        # the same as cancel_flag, which stops the LLM — TTS/STT is the left button's
        # domain; the LLM has its own Stop button.
        self.tts_stopped = False
        self.tts_pump = None
        # LLM half of the turn is over (history row + metrics written); only
        # the streaming-TTS drain may still be running. begin_stream(exclusive)
        # stops counting a stream as live once this is set. See _emit_llm_done.
        self.llm_done = False
        # Every history write of this turn is behind it (end of chat_stream's
        # finally). A STOPPED stream holds its chat until then, so a Send right
        # after Stop can't land inside its open tool cycle (ChatManager._live).
        self.writes_done = False
        # A stopped stream whose chat a NEWER turn has taken (set by
        # ChatManager._register_stream, under its lock, when that turn is
        # admitted past this one's grace). Its rows from here on would land
        # after the newer turn's: its tool's late result, its "[Cancelled...]"
        # fillers, its partial reply. An outrun stream writes nothing more to
        # history (_outrun). Never unset.
        self.outrun = False
        self._outrun_said = False
        self._my_tool_ids = set()   # tool_call ids THIS stream wrote: cleanup closes only these
        self._typing_ended = False
        self.ephemeral = False
        self.is_streaming = False
        # Name of the chat currently streaming — lets /api/cancel refuse to
        # cancel a DIFFERENT chat's stream (was global, cross-chat tabs
        # interfered). Full per-request streaming state is H4 architecture
        # work; this is the narrow scoping fix. H5 2026-04-22.
        self.active_chat_name = None
        # A1: the explicit chat this stream targets (None = web/active chat). When
        # set to a non-active chat (a phone call), the turn runs a per-stream brain
        # override so it reads/writes ITS chat, not the UI's active one.
        self.target_chat = None
        # PIN IT: this turn is pinned (target_chat set) AND it is the open
        # chat's own: a turn that would have been pointer-bound, in a private
        # chat (LLMChat._pins). It wears what the open chat's turn wears.
        self.pinned_open = False
        # A caller-built brain (core/rooms.py, 2026-10-11): a complete stream-brain
        # carrier the A1 block installs INSTEAD of the target chat's stored
        # settings. Set alongside target_chat; the engine runs it and, on an
        # ephemeral carrier, persists nothing.
        self.brain = None

    def _effective_enabled_tools(self):
        """The tool list for THIS turn: its own brain's. A turn in a chat by
        name carries it in the stream override (A1), the open chat's own turn
        in its own-brain carrier (R4-6b). tools=None means that chat's
        toolset is 'none' → no tools this turn. With neither (the open chat's
        brain could not be built at all), none: there is no other list."""
        try:
            from core.chat.stream_brain import get_override, get_own
            o = get_override()
            if o is None:
                o = get_own()
            if o is not None:
                return o.get("tools") or []
        except Exception:
            pass
        return []

    def _wear_own_brain(self, spice=''):
        """Build the open chat's brain for this turn and put it on, with the
        spice line its rail gave it (core/chat/turn_spice.py worn). Returns the
        token to take it off with (None: it could not be built at all, and the
        turn has no tools). When only the prompt store could not be read, the
        built TOOLS are worn and `system_prompt` is None: chat.py
        _get_system_prompt then tries the build once more, and failing that
        sends "System prompt not loaded.", as every by-name lane does."""
        try:
            from core.brain import build_brain
            from core.chat import stream_brain
            sm = self.main_chat.session_manager
            built = build_brain(self.main_chat.function_manager, sm.get_chat_settings() or {},
                                single_tools=True, timed=True)
            if built.prompt is None:
                logger.warning("[BRAIN] the open chat's prompt could not be read for this turn")
                return stream_brain.set_own({"system_prompt": None, "tools": built.tools,
                                             "dangling": built.dangling, "spice": spice})
            return stream_brain.set_own({"system_prompt": built.system_prompt, "tools": built.tools,
                                         "dangling": built.dangling, "missing_prompt": built.missing_prompt,
                                         "spice": spice})
        except Exception as e:
            logger.warning(f"[BRAIN] the open chat's brain was not built, this turn has no tools: {e}")
            return None

    def _follow_her_edits(self, messages):
        """After a tool call: build this turn's brain again from its chat's
        settings, which her tools may have just written (prompt_switch,
        switch_toolset, an edit of her own prompt, a mood put on for some
        minutes). The tools are picked up by the refresh that follows;
        when the prompt text changed, the system row is sent again with the
        same per-turn additions as the first one. Only a brain that was built
        from a chat's stored settings follows them: a room seat's and a
        guest's were built by their caller, and stay."""
        try:
            from core.chat.stream_brain import get_override
            from core.brain import rebuild
            carrier = get_override()
            if carrier is None:
                # the open chat's own turn: its settings are the store's live ones
                from core.chat.stream_brain import get_own
                mine = get_own()
                if not mine or not rebuild(self.main_chat.function_manager, mine,
                                           settings=self.main_chat.session_manager.get_chat_settings() or {},
                                           single_tools=True, timed=True):
                    return
            elif not carrier.get("follows") or not rebuild(self.main_chat.function_manager, carrier,
                                                           single_tools=True, timed=bool(carrier.get("timed"))):
                return
            row = messages[0] if messages else None
            if isinstance(row, dict) and row.get("role") == "system" and not row.get("_dynamic"):
                messages[0] = {**row, "content": self.main_chat._get_system_prompt()[0]}
                logger.info("[BRAIN] her prompt changed mid-turn: the rest of this turn wears the new one")
        except Exception as e:
            logger.warning(f"[BRAIN] mid-turn edits not followed, the turn keeps what it has: {e}")

    def _add_user(self, content, **kw):
        """The turn's user row, written: from here an error row follows it."""
        self._user_row_pending = None
        if self._outrun("user row"):        # stopped in a slow start, and a newer turn has the chat
            return None
        return self.main_chat.session_manager.add_user_message(content, **kw)

    def _keep_partial(self, e, provider_key, partial, thinking=None):
        """A turn that died after some of the reply streamed keeps it: the
        prose as a real reply (she sees it, Continue can finish it) with the
        failure as its note (metadata.cutoff, the amber line), not an error
        row in its place. The person deletes it if they want (Krem, hunt 20).
        True when it was saved."""
        partial = (partial or '').strip()
        if not partial or self.llm_done:        # llm_done: her row is already written
            return False
        if self._outrun("partial reply"):
            return False
        from core.chat.llm_errors import history_row
        try:
            sm = self.main_chat.session_manager
            if sm._in_tool_cycle:
                self._close_dangling_tool_calls()
            words, _meta = history_row(e, provider_key)
            # {'text'}: the shape the page reads (ui.js). It was a bare string,
            # so the note never drew and the footer said "token limit".
            sm.add_assistant_final(content=partial, thinking=thinking or None,
                                   metadata={'cutoff': {'text': f"{words} What came before it is kept."}})
            return True
        except Exception as se:
            logger.warning(f"[STREAMING] partial reply not kept: {se}")
            return False

    def _save_error_row(self, e, provider_key):
        """A failed turn's row: plain words that show, the raw text under its
        Details fold, marked so it never reaches the LLM (a model repeats the
        errors it reads). Also keeps history from ending on a dangling user
        row. Returns the words.

        A failure before the user row was written (building the prompt, the
        ghost, a paste) wrote it first now: the error row followed her
        previous reply, the person's words were lost, and Regen on it redid
        the turn before (hunt 20)."""
        from core.chat.llm_errors import history_row
        if self._outrun("error row"):
            return history_row(e, provider_key)[0]
        pending = getattr(self, '_user_row_pending', None)
        if pending:
            try:
                self._add_user(pending, source=getattr(self, 'turn_source', None))
            except Exception as ue:
                logger.warning(f"[STREAMING] the failed turn's user row was not saved: {ue}")
        text, meta = history_row(e, provider_key)
        self.main_chat.session_manager.add_assistant_final(text, metadata=meta)
        return text

    def _cleanup_stream(self):
        """Safely close current stream if it exists."""
        if self.current_stream:
            try:
                self.current_stream.close()
                logger.info("[CLEANUP] Stream closed")
            except Exception as e:
                logger.warning(f"[CLEANUP] Stream close warning: {e}")
            finally:
                self.current_stream = None

    def stop_tts(self):
        """Left-button "stop TTS": mute her voice for THIS message without cancelling
        the LLM. Sets tts_stopped (pump's flush_and_close bails within ~100ms via
        cancel_check) + the pump's _skip_turn (push() stops submitting new synth).
        Both are bool writes — safe from the API thread while the stream runs in its
        own thread (no cross-thread list mutation). Idempotent."""
        self.tts_stopped = True
        p = self.tts_pump
        if p is not None:
            try:
                p._skip_turn = True
            except Exception as e:
                logger.warning(f"[STREAMING] stop_tts failed: {e}")

    def _emit_llm_done(self, tts_pump, refused=False):
        """The LLM half of the turn is over — history row written, metrics
        saved. Returns the wire event. The audio tail (flush_and_close) can
        take seconds on a slow CPU and nothing that isn't audio should wait
        on it: the browser flips Stop→Send + paints metrics on this event,
        mirror tabs + avatar get AI_TYPING_END now (once — the finally covers
        cancel/error exits), and begin_stream(exclusive) stops counting this
        stream as live. `tts_streamed` = the pump ran this turn (streamed,
        user-muted, plugin-skipped alike); False only when no pump ever
        started — the ONE case the browser falls back to whole-blob playback.
        Every clean-exit `done` on the wire is preceded by exactly one of
        these. 2026-09-08, record tmp/llm-done-split-plan.md."""
        self.llm_done = True
        if not self._typing_ended:
            self._typing_ended = True
            publish(Events.AI_TYPING_END, self._typing_payload())
        # `ephemeral` rides here, not only on `done`: the browser settles the
        # turn at llm_done, so a flag that only arrived on the later `done`
        # was never read (pre-push hunt 2026-09-08, E1#2).
        # `refused`: the turn never ran (vault, a Continue the provider can't
        # do). The browser neither speaks nor swaps in the previous reply
        # as if it were this turn's (hunt 20: a refused Continue re-read it).
        return {"type": "llm_done",
                "ephemeral": bool(getattr(self, "ephemeral", False)),
                "tts_streamed": bool(getattr(tts_pump, "_stream_started", False)),
                "refused": bool(refused or getattr(self, "_refused", False))}

    def _typing_payload(self):
        """AI_TYPING_* payload. `foreign` = this turn's chat is NOT the one
        the operator's Chat view shows — ONE definition (F1, 2026-09-08),
        the same `chat != active` the driver and wake doors compute. Before
        this any target-chat stream was foreign even when the operator was
        watching that very chat. `chat` = the turn's chat, so a rail bound
        by name can filter on it."""
        from core.chat.history import foreign_to_open
        tgt, active = self._whose_turn()
        return {"foreign": foreign_to_open(tgt, active), "chat": tgt or active}

    def _whose_turn(self):
        """(the chat this turn is pinned to or None, the open chat's name)."""
        tgt = getattr(self, "target_chat", None)
        try:
            active = self.main_chat.session_manager.get_active_chat_name()
        except Exception:
            active = None
        return tgt, active

    def _private_gate(self):
        """Streaming-lane wrapper — see private_gate (module level)."""
        return private_gate(self.main_chat.session_manager)

    def _outrun(self, what):
        """True when this stopped stream may no longer write to its chat (a
        newer turn has it). Said once in the log, without a word of the chat."""
        if not self.outrun:
            return False
        if not self._outrun_said:
            self._outrun_said = True
            logger.info(f"[STREAMING] a stopped turn was outrun by a newer one: its {what} "
                        f"and anything after it are not written to the chat")
        return True

    def _close_dangling_tool_calls(self):
        """Inject dummy tool_results for tool_calls that never got one, so
        provider history stays valid (tool_use without tool_result -> 400).
        Idempotent; call while the tool cycle is still open. Shared by the
        cancel partial-save and the finally (S1 #2, hunt 2026-08-30).
        Only THIS stream's own cycle: when the open one belongs to a newer
        turn, stamping "[Cancelled]" on its calls mangled that turn (release
        hunt 2026-11-06). True when the open cycle was ours. An outrun stream
        closes nothing: its fillers would land after the newer turn's rows
        (the view the model is sent already drops a call with no result)."""
        if self._outrun("tool cycle fillers"):
            return False
        try:
            msgs = self.main_chat.session_manager._effective_chat().messages
            for msg in reversed(msgs):
                if msg.get("role") == "assistant" and msg.get("tool_calls"):
                    if not any(tc.get("id") in self._my_tool_ids for tc in msg["tool_calls"]):
                        return False
                    existing = {m.get("tool_call_id") for m in msgs if m.get("role") == "tool"}
                    for tc in msg["tool_calls"]:
                        tc_id = tc.get("id", "")
                        if tc_id and tc_id not in existing:
                            self.main_chat.session_manager.add_tool_result(
                                tc_id, tc.get("function", {}).get("name", "unknown"),
                                "[Cancelled by user]"
                            )
                    return True
        except Exception as e:
            logger.warning(f"[CLEANUP] Failed to inject cancel tool results: {e}")
        return False

    def chat_stream(self, user_input: str, prefill: str = None, skip_user_message: bool = False, images: list = None, files: list = None, continue_from: str = None) -> Generator[Union[str, Dict[str, Any]], None, None]:
        """
        Stream chat responses. Yields typed events:
        - {"type": "stream_started"} immediately when processing begins
        - {"type": "content", "text": "..."} for text content
        - {"type": "thinking", "text": "..."} for thinking content (rendered with tags by UI)
        - {"type": "tool_start", "id": "...", "name": "...", "args": {...}} when tool begins
        - {"type": "tool_end", "id": "...", "result": "...", "error": bool} when tool completes
        - {"type": "iteration_start", "iteration": N} before each LLM call
        - {"type": "reload"} for page reload signal
        - {"type": "final", "text": str, "cancelled": bool, "error": bool}
          terminal event on every clean exit — the definitive turn text for
          blocking consumers (LLMChat.chat). Raise paths emit none; consumers
          catch the raise instead. SSE drops it (clients already streamed
          the content); the phone driver ignores it.
        - str for legacy compatibility (module responses, prefills)

        Args:
            user_input: Text input from user
            prefill: Optional assistant prefill for continue mode
            skip_user_message: Don't add user message to history (continue mode)
            continue_from: In-place Continue — the assistant turn's timestamp. The
                chat's last reply is resumed from its OWN row (no user row, the row
                is edited on success, untouched on Stop). Sets prefill/skip itself.
            images: Optional list of {"type": "image", "data": "...", "media_type": "..."}
            files: Optional list of {"filename": "...", "text": "..."}
        """
        logger.info(f"[START] [STREAMING START] cancel_flag={self.cancel_flag}, prefill={bool(prefill)}, skip_user={skip_user_message}, continue_from={continue_from!r}, images={len(images) if images else 0}, files={len(files) if files else 0}")
        # the person's words until their row is written (_save_error_row)
        self._user_row_pending = None if (skip_user_message or continue_from or not user_input) else user_input

        # Publish typing start event. D4: tag the surface so the operator's browser
        # ignores a phone call / background conversation's typing (target_chat set =
        # foreign stream). Untagged, a live call flickered the operator's avatar +
        # Stop button and re-fetched their active chat.
        self.is_streaming = True
        publish(Events.AI_TYPING_START, self._typing_payload())

        # Immediate feedback that backend received the request
        yield {"type": "stream_started"}

        # Streaming TTS pump — emits per-chunk audio SSE events alongside
        # LLM token content. With TTS_STREAMING_ENABLED off (or an engine
        # with no streaming door) it holds the reply and emits it whole at
        # the flush: same events, same hooks. Single pump spans the whole
        # turn (across tool iterations); only the final-content iteration
        # actually feeds it text and closes it. Defined here (outside the
        # main try) so the cleanup-finally can always reach it. The
        # cancel_check lambda lets flush_and_close bail mid-drain when
        # the user hits Stop AFTER the LLM is done but synth is still
        # finishing (M7 stop coordination).
        tts_pump = StreamingTTSPump(
            system=self.main_chat.system,
            cancel_check=lambda: self.cancel_flag or self.tts_stopped,
            # Set by the conversation driver for phone calls (sentence-split =
            # first audio at the first sentence, not end-of-generation). None
            # everywhere else — global Settings > TTS behavior unchanged.
            split_override=getattr(self, "tts_split_override", None),
            # Blocking consumer lane (LLMChat.chat, merge 2026-08-17): the
            # door speaks the returned blob itself (process_llm_query →
            # tts.speak), so the pump stays inert — no synth, no tts hooks,
            # no double-speak. Must gate HERE, not via tts_stopped: the
            # generator resets tts_stopped just below.
            disabled=bool(getattr(self, "suppress_tts", False)),
            # A device's turn (cadence.run_turn stream_speech): the pump runs
            # whatever the streaming switch says, gated by THAT chat's settings.
            force=bool(getattr(self, "tts_force", False)),
            chat_settings=getattr(self, "tts_chat_settings", None),
            # Where the chunks play. A web turn plays here (the browser), so
            # Settings > Voice > Play speech here governs it; a satellite's
            # turn (cadence) or a phone's (the conversation driver) stamps
            # False - elsewhere, never muted by that switch.
            plays_here=bool(getattr(self, "tts_plays_here", True)),
            device=str(getattr(self, "tts_device", "") or ""),
        )
        self.tts_pump = tts_pump   # expose for stop_tts() (left-button voice mute)

        # Prompt-privacy enforcement moved to _select_provider (2026-08-09) —
        # one server-side gate covering ALL doors (web, /api/chat, voice,
        # phone target-chats), target-chat aware. The old pre-flight here
        # checked only this door, read the GLOBAL active prompt (wrong chat
        # for phone streams), and silently self-disabled on ImportError.

        _brain_token = None   # A1: declared before the try so the finally is always safe
        _own_token = None     # the open chat's own brain (R4-6b), the same way
        _reg_chat, _reg_pinned = None, False   # F1: what begin_streaming was told; the finally mirrors it
        provider_key = None   # named in a failed turn's words (llm_errors)

        try:
            # H4 counter, moved to the TOP of the try (vault hunt R3 2026-08-15):
            # count this stream BEFORE any setup so (a) a vault lock's eviction
            # defers to end_streaming instead of racing the setup below, and
            # (b) the unconditional end_streaming in the finally can never
            # double-decrement a concurrent stream's count when setup throws.
            # (H4 2026-04-22 history: single bool let two concurrent streams
            # corrupt mid-turn history; counter fix.)
            # F1 (2026-09-08): count under THIS stream's chat. A pinned
            # by-name turn (target_chat) never blocks a pointer switch; the
            # chat it writes to still refuses delete/rename/clear/append.
            _reg_chat = getattr(self, "active_chat_name", None) or None
            _reg_pinned = bool(getattr(self, "target_chat", None))
            self.main_chat.session_manager.begin_streaming(_reg_chat, pinned=_reg_pinned)
            # No cancel_flag reset here: StreamingChat is per-request
            # (__init__ starts it False) -- a reset only EATS a /api/cancel
            # that landed between registration and this generator's first
            # next() (S1 #5, hunt 2026-08-30).
            self.tts_stopped = False
            self.current_stream = None
            self.ephemeral = False
            self._refused = False      # set when the turn ends having changed nothing (see _emit_llm_done)
            # begin_stream() stamped the route-accept active chat on us; the
            # gap between that and this generator starting is UNCOUNTED — an
            # eviction may have landed in it.
            _intended_chat = getattr(self, "active_chat_name", None) or None
            try:
                self.active_chat_name = self.main_chat.session_manager.get_active_chat_name()
            except Exception:
                self.active_chat_name = None

            # A turn an API KEY started, into a private chat: one it named, or
            # the one on the person's screen. The store keeps such a chat from
            # a key (history.kept_from_key / open_kept_from_key), so the turn is
            # refused here, before anything of the chat is read, encrypted or
            # written for it, and in the words a chat that is not there gets.
            try:
                _sm0 = self.main_chat.session_manager
                _named0 = getattr(self, "target_chat", None)
                if getattr(self, "pinned_open", False) is True:
                    # Pinned to the open chat by the house (PIN IT), not NAMED by the caller: asked
                    # and answered as the open chat always was. Said as a named chat, the refusal
                    # handed a key the name of the private chat on the person's screen.
                    _named0 = None
                _asked0 = getattr(_sm0, 'kept_from_key' if _named0 else 'open_kept_from_key', None)
                _kept0 = callable(_asked0) and (_asked0(_named0) if _named0 else _asked0()) is True
            except Exception as _ke:
                logger.warning(f"could not tell whether an API key's turn is into a private chat, refused: {type(_ke).__name__}")
                _kept0 = True
            if _kept0:
                logger.warning("A turn an API key started was refused: its chat is private")
                # named: the words a chat that is not there gets. Not named: the open chat cannot be
                # "missing", so it is said as the door says it (auth.TOKEN_PRIVATE_MSG).
                from core.auth import TOKEN_PRIVATE_MSG
                _refusal = (f"🔒 Chat '{_named0}' isn't reachable right now (missing or sealed) — the turn was not run."
                            if _named0 else f"🔒 {TOKEN_PRIVATE_MSG}")
                yield {"type": "content", "text": _refusal}
                yield self._emit_llm_done(tts_pump, refused=True)
                yield {"type": "final", "text": _refusal, "cancelled": False, "error": True}
                return

            # Vault hunt R3/R4: operator lane — if a lock's eviction moved the
            # world in that uncounted gap, refuse the turn instead of writing
            # the user's private-intent text into the eviction landing chat.
            # Same refusal when the active chat is private in a sealed world
            # (failed-eviction state): its turns can't persist honestly.
            if not getattr(self, "target_chat", None):
                if _intended_chat and self.active_chat_name \
                        and _intended_chat != self.active_chat_name:
                    logger.warning("[VAULT] active chat changed during stream "
                                   "setup — turn refused")
                    _refusal = ("🔒 The vault locked while this message was "
                                "in flight and the active chat changed. "
                                "Please resend.")
                    yield {"type": "content", "text": _refusal}
                    yield self._emit_llm_done(tts_pump, refused=True)
                    yield {"type": "final", "text": _refusal,
                           "cancelled": False, "error": True}
                    return
                try:
                    from core import prompt_vault as _pv
                    _vs_gate = _pv.vault_status()
                    if _vs_gate.get('exists') and not _vs_gate.get('unlocked') \
                            and self.main_chat.session_manager.get_chat_settings().get('private_chat'):
                        logger.warning("[VAULT] turn refused — active chat is "
                                       "private and the vault is sealed")
                        _refusal = ("🔒 The vault is locked and this chat is "
                                    "private — unlock the vault to continue "
                                    "here.")
                        yield {"type": "content", "text": _refusal}
                        yield self._emit_llm_done(tts_pump, refused=True)
                        yield {"type": "final", "text": _refusal,
                               "cancelled": False, "error": True}
                        return
                except Exception:
                    pass

            # EVERY lane of a TURN: a chat marked private is encrypted before this
            # turn writes a row to it (ChatSessionManager.private_unsealed), asked
            # by name. What reaches a chat without a turn of its own (a task's
            # transcript, a room's lines, a tool image, a plugin's chat data)
            # asks at its own writer in the store.
            try:
                _unsealed = self.main_chat.session_manager.private_unsealed(
                    getattr(self, "target_chat", None) or self.active_chat_name)
            except Exception as _ue:
                logger.warning(f"[VAULT] the encrypted-before-writing check failed, turn refused: {type(_ue).__name__}")
                _unsealed = ("🔒 Couldn't check that this private chat is encrypted, so nothing was sent. "
                             "Try again in a moment.")
            if isinstance(_unsealed, str) and _unsealed:
                yield {"type": "content", "text": _unsealed}
                yield self._emit_llm_done(tts_pump, refused=True)
                yield {"type": "final", "text": _unsealed, "cancelled": False, "error": True}
                return

            # A1: if this stream has an EXPLICIT target chat (driver/phone — web
            # passes None), install a per-context brain override so the whole turn
            # — messages, provider, persona, tools, scopes — runs in THAT chat from
            # its STORED settings. Unconditional on the target: comparing against
            # the active chat let a phone call inherit the UI session's in-memory
            # brain whenever the user was WATCHING the call's chat (2026-07-03:
            # Alfred greeting, Sapphire brain). Reset in the outer finally.
            _brain_token = None
            _tgt = getattr(self, "target_chat", None)
            _gate_words = None   # phone/background targets never gate
            if _tgt:
                _installed = False
                try:
                    from core.chat import stream_brain
                    # A caller-built brain wins over the chat's stored settings
                    # (core/rooms.py: a seat's settings, prompt, tools and a
                    # projected history on an ephemeral carrier, 2026-10-11).
                    _given = getattr(self, "brain", None)
                    sess = _given or self.main_chat.session_manager.make_stream_session(_tgt)
                    if sess and not _given:
                        # this chat's own prompt and tools, built for this turn (core/brain.py)
                        from core.brain import build_brain
                        # the open chat's own turn wears the person's timed mood, pinned or not
                        # (core/brain.py `timed`): a private chat lost it the day its turns were pinned
                        _mood = getattr(self, "pinned_open", False) is True
                        _b = build_brain(self.main_chat.function_manager, sess["settings"], single_tools=True,
                                         timed=_mood)
                        sess["system_prompt"], sess["tools"] = _b.system_prompt, _b.tools
                        sess["dangling"], sess["missing_prompt"] = _b.dangling, _b.missing_prompt
                        # built here from the chat's stored settings, so it FOLLOWS them:
                        # built again after every tool call (_follow_her_edits)
                        sess["follows"], sess["timed"] = True, _mood
                    if sess:
                        _brain_token = stream_brain.set_override(sess)
                        _installed = True
                        logger.info(f"[A1] stream brain override → chat '{_tgt}' "
                                    f"({'caller-built' if _given else 'stored'}; "
                                    f"provider={sess['settings'].get('llm_primary')}, "
                                    f"tools={len(sess['tools']) if sess['tools'] else 0})")
                except Exception as _e:
                    logger.warning(f"[A1] stream brain override failed for '{_tgt}': {_e}")
                    _brain_token = None
                if not _installed:
                    # F1 (2026-09-08): a by-name turn whose brain can't be
                    # built (chat missing, sealed, read error) REFUSES —
                    # never falls through to the operator's active chat.
                    # That fall-through is the cross-chat class this door
                    # exists to close.
                    logger.warning(f"[A1] turn refused — no brain for '{_tgt}'")
                    _refusal = (f"🔒 Chat '{_tgt}' isn't reachable right now "
                                f"(missing or sealed) — the turn was not run.")
                    if getattr(self, "pinned_open", False) is True:
                        # the open private chat's own turn, and the vault locked between its accept
                        # and here: said as that lane always said it
                        _refusal = ("🔒 The vault locked while this message was "
                                    "in flight and the active chat changed. "
                                    "Please resend.")
                    yield {"type": "content", "text": _refusal}
                    yield self._emit_llm_done(tts_pump, refused=True)
                    yield {"type": "final", "text": _refusal,
                           "cancelled": False, "error": True}
                    return
                _typed = getattr(self, "operator_lane", False)
                _hers_open = getattr(self, "pinned_open", False) is True     # the open chat's own turn, pinned (PIN IT)
                try:
                    # The PERSON is here, so the vault's idle clock restarts:
                    # typed by name, a satellite, a phone call. Her own lanes
                    # (cadence, an agent's report, a task) hold the seal off
                    # while they run but never feed the clock, or a heartbeat
                    # on a private chat would keep the vault open for good.
                    # A private voice session on an ordinary prompt used to
                    # meet the idle lock mid-conversation (isolation hunt D1).
                    from core.idle import is_person
                    from core import token_perms as _tp
                    # ... and never an API key's turn: a key that sent a line
                    # to a named chat every few minutes held the vault open
                    # for good (hunt, v3 rung 4). /api/vault/touch refuses a
                    # token for the same reason.
                    if _tp.caller_id() is None and (_typed or _hers_open or is_person(getattr(self, "turn_source", None))):
                        from core import prompt_vault as _pv_touch
                        _pv_touch.touch()
                except Exception:
                    pass
                if _typed or _hers_open:
                    # A human typed this by name (a room's bound rail while
                    # the pointer is elsewhere): the private gate rides on
                    # THIS chat (mode-tagged sessions pass the gate). Phone
                    # and background lanes never gate.
                    _gate_words = self._private_gate()
            else:
                # THE private gate (2026-11-07, replaced talk-marks-private):
                # an operator turn in a public chat while the vault is open
                # is refused — the person chooses in the app, nothing
                # decides for them. Operator lanes only: web typing, browser
                # voice and wake word ride target_chat=None; phone/background
                # streams carry an explicit target and never gate. Runs
                # BEFORE the user row is written, so refused words never
                # land in the public chat.
                # An operator turn is USER ACTIVITY for the vault idle clock
                # (Krem's ruling 2026-08-15): chatting in a private chat must
                # not read as "idle" to the auto-lock.
                try:
                    from core import prompt_vault as _pv_touch, token_perms as _tp
                    if _tp.caller_id() is None:          # the person's activity, not a key's
                        _pv_touch.touch()
                except Exception:
                    pass
                _gate_words = self._private_gate()

            if _gate_words:
                # private_gate first: the web tab opens the picker and
                # restores the draft; voice hears the words.
                yield {"type": "private_gate"}
                yield {"type": "content", "text": _gate_words}
                yield self._emit_llm_done(tts_pump, refused=True)
                yield {"type": "final", "text": _gate_words,
                       "cancelled": False, "error": True}
                return

            # NULL ROOM (2026-09-03): a mode:limbo chat ('backrooms') is the
            # vault-eviction holding room — a pointer parking space, not a
            # conversation. It only ever hosts the active pointer when EVERY
            # chat is private and sealed, so anything said in it is by
            # construction the continuation of a private life in a plaintext
            # row (the private gate passes mode chats). Refuse the turn — same
            # yield-refusal shape as the vault gates above; the outer finally
            # handles end_streaming/AI_TYPING_END. After the A1 install so a
            # stream pinned to the room reads its mode through the override.
            try:
                _mode = (self.main_chat.session_manager.get_chat_settings()
                         or {}).get('mode')
            except Exception:
                _mode = None
            if _mode == 'limbo':
                logger.info("[LIMBO] turn refused — mode:limbo is a null room")
                _refusal = ("🔒 Your chats are private and the vault is "
                            "locked, so this is just a holding room. Unlock "
                            "the vault with the 🔒 button to get them back, "
                            "or create a new chat to talk.")
                yield {"type": "content", "text": _refusal}
                yield self._emit_llm_done(tts_pump, refused=True)
                yield {"type": "final", "text": _refusal,
                       "cancelled": False, "error": True}
                return

            # Spice rail AFTER the A1 override install: before this, a phone
            # turn's spice cadence read the OPERATOR'S chat settings and turn
            # count (the ContextVar wasn't set yet) and could rewrite the
            # global prompt from a foreign stream. Never under a caller-built
            # brain: the rail rewrites the GLOBAL prompt and spice state, which
            # a room's seat must not touch (core/rooms.py, 2026-10-11).
            # And never for a turn in a chat that is not the open one (v3 rung
            # 4): the rail read THAT chat's settings and turn count and wrote
            # the OPEN chat's spice with them. A satellite's turn in a chat
            # with spice off cleared it; a cadence tick moved it on early. A
            # pinned turn in the open chat itself (voice) still rotates it.
            # Every chat wears a spice of its OWN: from its set, at its
            # rhythm, kept between its turns (core/chat/turn_spice.py). The
            # turn carries the line: on its stream override when it is pinned
            # to a chat (the open one included: a voice turn), in its own
            # brain when it is the open chat's typed turn.
            _pinned_to, _open = self._whose_turn()
            if getattr(self, "brain", None) is None:
                _line = ''
                if not (_pinned_to and _pinned_to != _open):
                    # the open chat: its rail also takes off timed pieces that ran out
                    _line = self.main_chat.refresh_spice_if_needed() or ''
                else:
                    try:
                        from core.chat import turn_spice
                        _sm = self.main_chat.session_manager
                        _line = turn_spice.line_for(_pinned_to, _sm.get_chat_settings() or {}, _sm.get_turn_count())
                    except Exception as _e:
                        logger.warning(f"[SPICE] no spice for this turn in '{_pinned_to}': {_e}")
                if _pinned_to:
                    try:
                        from core.chat import stream_brain as _sb
                        _carrier = _sb.get_override()
                        if _carrier is not None:
                            _carrier['spice'] = _line
                    except Exception as _e:
                        logger.warning(f"[SPICE] the line was not put on this turn in '{_pinned_to}': {_e}")
                else:
                    # The open chat's own turn builds its brain as every other turn does
                    # (core/brain.py), from this chat's settings, and wears it in place of
                    # the process-wide one the switch left behind. After the spice rail:
                    # a timed piece that ran out a moment ago is already off.
                    _own_token = self._wear_own_brain(_line)

            # In-place Continue (2026-09-10): the reply's row stays in history.
            # Resolve the prose she resumes from; refuse — nothing touched —
            # unless that turn is the chat's last row and ends in plain prose.
            if continue_from:
                prefill = self.main_chat.session_manager.continue_target(continue_from)
                if prefill is None:
                    logger.info(f"[CONTINUE] refused — turn {continue_from} is not the chat's last prose row")
                    yield {"type": "notice", "severity": "warning",
                           "message": "Continue works on the last reply only, and only when it ended in prose."}
                    yield self._emit_llm_done(tts_pump, refused=True)
                    yield {"type": "final", "text": "", "cancelled": False, "error": True}
                    return
                skip_user_message = True

            # Plugin pre_chat hook — can modify input, bypass LLM, or stop propagation
            # (not on a Continue: there is no new input to react to).
            if hook_runner.has_handlers("pre_chat") and not continue_from:
                hook_event = HookEvent(input=user_input, config=config,
                                       metadata={"system": self.main_chat.system})
                hook_runner.fire("pre_chat", hook_event)
                if hook_event.skip_llm:
                    response = hook_event.response or ""
                    if response:
                        if not hook_event.ephemeral:
                            self._add_user(user_input, source=getattr(self, 'turn_source', None))
                            self.main_chat.session_manager.add_assistant_final(response)
                        else:
                            self.ephemeral = True
                        yield {"type": "content", "text": response}
                    yield self._emit_llm_done(tts_pump)   # publishes AI_TYPING_END
                    yield {"type": "final", "text": response,
                           "cancelled": False, "error": False}
                    self.is_streaming = False
                    return
                user_input = hook_event.input  # may have been mutated

            # Pasted images → the chat's image store NOW (visible=1: the model
            # sees them this turn and the vision window can replay them), so
            # the persisted row carries handles + receipts, never base64 (image
            # upgrade 2026-09-10). Perception frames (images_ephemeral) stay
            # model-only: never stashed, never persisted.
            image_handles = []
            if images and not skip_user_message and not getattr(self, 'images_ephemeral', False):
                image_handles = _stash_pasted(images)
            extra = {'image_handles': image_handles} if image_handles else {}   # old call shape otherwise
            if continue_from:
                extra['continue_mode'] = True
            messages = self.main_chat._build_base_messages(user_input, images=images, files=files, **extra)
            # The ghost (the time, the spice, plugin context): built ONCE, here,
            # before this turn's row is written (a plugin on `ghost_inject` may
            # count rows or tick a journal), and never put into `messages`: it
            # rides at the end of every model call of the turn (budget.with_tail
            # via _fitted). A Continue resumes a reply and opens no turn: none.
            _ghost = None if continue_from else self.main_chat.turn_ghost(user_input)
            if not isinstance(_ghost, dict):
                _ghost = None
            if continue_from:
                # History's own tail IS the prefill row. Trailing whitespace off
                # (Claude rejects it), string content (llama.cpp continues a
                # string tail only), no thinking keys on the row being resumed.
                if not messages or messages[-1].get("role") != "assistant":
                    messages.append({"role": "assistant", "content": ""})
                messages[-1]["content"] = prefill.rstrip()
                messages[-1].pop("thinking", None)
                messages[-1].pop("thinking_raw", None)
            # This turn's own row: the person's message - for a Continue, the
            # question whose reply it resumes. It and all after it stay whole
            # in every fit (budget.py).
            _live = messages[-1] if messages else None
            if continue_from:
                _live = next((m for m in reversed(messages[:-1]) if budget._is_person(m)), _live)

            if not skip_user_message:
                # Build content list if files or images present, otherwise just text
                if files or images:
                    user_content = []
                    if user_input:
                        user_content.append({"type": "text", "text": user_input})
                    for f in (files or []):
                        user_content.append({
                            "type": "file",
                            "filename": f.get("filename", ""),
                            "text": f.get("text", "")
                        })
                    # images_ephemeral (cadence organ, F3 2026-09-09): perception
                    # frames reach the MODEL this turn only (they're already in
                    # `messages`); the persisted row keeps the words. F2's blob
                    # lane replaces this with a marker per frame.
                    if not getattr(self, 'images_ephemeral', False):
                        handles = image_handles or [None] * len(images or [])
                        for img, handle in zip(images or [], handles):
                            part = {"type": "image", "media_type": img.get("media_type", "image/jpeg")}
                            if handle:
                                part["handle"] = handle          # the store has the bytes
                            else:
                                part["data"] = img.get("data", "")   # store refused → inline, as before
                            user_content.append(part)
                    if len(user_content) == 1 and user_content[0].get("type") == "text":
                        self._add_user(user_input, source=getattr(self, 'turn_source', None))
                    else:
                        self._add_user(user_content, source=getattr(self, 'turn_source', None))
                else:
                    self._add_user(user_input, source=getattr(self, 'turn_source', None))
            else:
                logger.info("[CONTINUE] Skipping user message addition (continuing from existing)")
            
            # Prefill lanes. External prefill (the raw API lane): appended as the
            # tail message, echoed to the wire, and PREFIXED onto whatever row
            # this turn writes (inline_prefill). In-place Continue: the prefill
            # already is a row and stays on the page — nothing echoed, nothing
            # prefixed onto tool rows; the final prose goes INTO that row.
            has_prefill = bool(prefill)
            inline_prefill = has_prefill and not continue_from
            if inline_prefill:
                # Strip trailing whitespace - Claude API rejects it
                clean_prefill = prefill.rstrip()
                messages.append({"role": "assistant", "content": clean_prefill})
                logger.info(f"[CONTINUE] Continuing with {len(clean_prefill)} char prefill")
                yield {"type": "content", "text": prefill}  # Show original to user
            elif has_prefill:
                logger.info(f"[CONTINUE] in place from {continue_from}: {len(prefill)} char prefill")
            
            # Set scopes for this chat context
            # Reset first to prevent bleed across chats when plugin scopes come and go
            # (a chat saved before a plugin was enabled wouldn't have its scope key in settings,
            # and apply_scopes only sets keys present in the dict → stale value survives).
            from core.chat.function_manager import reset_scopes
            reset_scopes()
            chat_settings = self.main_chat.session_manager.get_chat_settings()
            self.main_chat.function_manager.apply_scopes(chat_settings)
            # Effective chat (matches the get_chat_settings() applied above) — a phone
            # call reads ITS RAG scope, never the operator's active-chat documents.
            chat_name = self.main_chat.session_manager._effective_chat_name()
            self.main_chat.function_manager.set_rag_scope(f"__rag__:{chat_name}")

            # Snapshot scopes as a plain dict — survives across Starlette's
            # per-yield context resets, re-applied in execute_function()
            _scopes = self.main_chat.function_manager.snapshot_scopes()

            # Send only enabled tools - model should only know about active tools
            # Snapshot names too — used to validate tool calls against what LLM actually received
            # Snapshot executors to protect against reload yanking executors mid-chat
            # tools_filter hook (2026-08-24): plugins subtract tools from THIS
            # turn's schema — the game-room scenario fence. Subtract-only by
            # construction (intersection against the resolved list), fail-open
            # on any error. Sits at the ONE seam both lanes cross (active
            # chat + stream-brain override), so _allowed_tool_names below is
            # derived from the FILTERED list — a hallucinated call to a
            # fenced tool is refused like any unknown tool.
            # Closure so the post-tool-cycle refresh applies the SAME filter:
            # pre-fix the refresh rebuilt from the RAW list, so the fence
            # evaporated after the first tool call of every turn — and
            # story_act is NEVER_FENCED, so essentially every story turn
            # disarmed it (negspace N4, 2026-08-31).
            def _filtered_enabled_tools():
                tools = documents.fence_tools(self._effective_enabled_tools(), chat_name,
                                              self.main_chat.function_manager.all_possible_tools,
                                              chat_settings.get('rag_context'))
                try:
                    # NO local import here: binding hook_runner OR HookEvent
                    # locally shadows the module-level names for the WHOLE
                    # function → UnboundLocal at the pre_chat fire above
                    # (both bitten and caught by --long, 2026-08-24).
                    _ev = HookEvent(chat_name=chat_name, tools=list(tools))
                    hook_runner.fire("tools_filter", _ev)
                    # A handler that left `tools` as something that is not a
                    # list (None: it forgot to hand the list back) is a broken
                    # handler, and this seam fails open: `None or []` took every
                    # tool away for the turn. An empty LIST still means "none".
                    if not isinstance(_ev.tools, list):
                        raise TypeError(f"a handler left tools as {type(_ev.tools).__name__}")
                    _kept = {t["function"]["name"] for t in _ev.tools
                             if isinstance(t, dict) and "function" in t}
                    tools = [t for t in tools
                             if t.get("function", {}).get("name") in _kept]
                except Exception as e:
                    logger.warning(f"tools_filter hook failed (unfiltered list ships): {e}")
                # and what the API key that started this turn may use, when a
                # key did (v3 rung 4T-3c). In this closure, so the refresh
                # after every tool cycle applies it again.
                return self.main_chat.function_manager.cap_tools(tools)

            enabled_tools = _filtered_enabled_tools()
            _allowed_tool_names = {t["function"]["name"] for t in enabled_tools if "function" in t}
            _executor_snapshot = self.main_chat.function_manager.snapshot_executors()

            # THIS turn's chat names a toolset that does not exist: say so. Read
            # from the brain the turn built for itself (core/brain.py), so it is
            # about the chat the turn runs in, on every lane, for as long as the
            # setting is broken. (It was a flag the chat switch left on the
            # manager, drained by whichever turn came next, in any chat.)
            bad_ts = gone_prompt = None
            try:
                from core.chat import stream_brain as _sb
                _worn = _sb.get_override()
                if _worn is None:
                    _worn = _sb.get_own()
                bad_ts = (_worn or {}).get("dangling")
                gone_prompt = (_worn or {}).get("missing_prompt")
            except Exception:
                pass
            if gone_prompt:
                # THIS turn's chat names a prompt that is not there right now, and
                # wears the default outfit instead (core/brain.py). Said by the
                # turn it happens to: the chat switch used to say it, once per
                # switch or settings save, and never for a turn by name. The
                # name stays out of it while a locked vault may hold it.
                from core.brain import may_name
                _named = f" '{gone_prompt}'" if may_name(gone_prompt) else ""
                logger.warning("[BRAIN] this turn's chat names a prompt that is not there: the default outfit this turn")
                yield {
                    "type": "notice",
                    "message": (f"Prompt{_named} isn't available right now (vault locked, or re-registering "
                                f"after a restart) — using the default prompt this turn. This chat's setting is kept."),
                    "severity": "info",
                }
            if bad_ts:
                logger.warning(f"[BRAIN] toolset '{bad_ts}' does not exist: this turn runs with no tools from it")
                yield {
                    "type": "notice",
                    "message": f"Toolset '{bad_ts}' is missing — tools disabled for this chat. Fix in chat settings.",
                    "severity": "warning",
                }

            provider_key, provider, model_override = self.main_chat._select_provider()

            # Continue only where the provider really resumes a reply: elsewhere
            # refuse with words, history untouched (resolve.continues_in_place).
            # A local server is asked once whether it really does (continues_reply):
            # one that answers fresh would splice a new reply onto the old row.
            if continue_from:
                from .llm_providers.resolve import continues_in_place, display_name
                why = None
                if not continues_in_place(provider_key):
                    why = "can't continue a reply in place"
                else:
                    probe = getattr(provider, 'continues_reply', None)
                    if callable(probe) and probe() is False:
                        why = "starts a new reply when asked to continue one"
                if why:
                    logger.info(f"[CONTINUE] refused - {provider_key} {why}")
                    yield {"type": "notice", "severity": "warning",
                           "message": f"{display_name(provider_key)} {why}. "
                                      f"Ask it to go on in a new message instead."}
                    yield self._emit_llm_done(tts_pump, refused=True)
                    yield {"type": "final", "text": "", "cancelled": False, "error": True}
                    return

            # The chat's documents, now the real window is known (core/documents.py).
            # For a Continue the person's row is the question, so they sit before it.
            self.main_chat.insert_documents(
                messages, _live,
                user_input if not continue_from else (_live.get('content') if isinstance(_live.get('content'), str) else ''),
                provider, tools=any(t.get('function', {}).get('name') in documents.TOOL_NAMES for t in enabled_tools))

            # A model with no vision reads a description in place of each stored
            # image on the wire — pasted this turn or replayed by the vision
            # window (Settings › Images › Image describer). The caption lives on
            # the image's row: described once. 2026-09-26.
            try:
                from core import image_describe
                image_describe.caption_blind(messages, provider,
                                             store=self.main_chat.session_manager)
            except Exception as e:
                logger.warning(f"[DESCRIBE] caption pass skipped: {e}")

            # Determine effective model (per-chat override or provider default)
            effective_model = model_override if model_override else provider.model

            # Provenance for tool executors (mindpalace metadata). Patches the
            # _scopes snapshot taken above, since the model resolves only here.
            from core.chat.function_manager import set_tool_context
            from .llm_providers.resolve import read_by_cloud
            set_tool_context(_scopes, chat=chat_name,
                             persona=chat_settings.get('prompt'),
                             model=effective_model,
                             # what this turn says is read by a cloud model: a room with
                             # a cloud seat (core/rooms.heard_by_cloud), or a chat whose
                             # later turns can land on one (Auto with a cloud provider in
                             # reach, resolve.read_by_cloud). Private-model memory stays
                             # out of it, whatever model this turn is on
                             reader='cloud' if chat_settings.get('reads_as_cloud') or read_by_cloud(chat_settings) else None,
                             provider=provider_key)   # the key resolve() picked: is_local needs it (Mind Palace private-model rows)

            gen_params = get_generation_params(
                provider_key,
                effective_model,
                {**getattr(config, 'LLM_PROVIDERS', {}), **getattr(config, 'LLM_CUSTOM_PROVIDERS', {})}
            )
            
            # Pass model override to provider if set
            if model_override:
                gen_params['model'] = model_override
            
            # CRITICAL: Disable thinking for continue operations
            # Claude requires thinking blocks with signatures - we can't fake them
            if has_prefill:
                gen_params['disable_thinking'] = True
                logger.info("[CONTINUE] Disabled thinking for continue (can't replay signatures)")

            # The one budgeter (core/chat/budget.py): every call below sends what
            # fit() makes of `messages` - the real window, room for the reply,
            # expired tool results as one line, the oldest turns out of view.
            # `messages` itself keeps everything, so each round fits afresh.
            _fm = self.main_chat.function_manager

            def _expiry(name):
                meta = _fm.tool_meta(name) if hasattr(_fm, 'tool_meta') else None
                return meta.get('expires') if isinstance(meta, dict) else False   # False: not loaded, never expires

            try:
                _label = self.main_chat.session_manager.metrics_chat_label()      # '__private__' for a private chat
            except Exception:
                _label = None

            def _fitted(tools):
                f = budget.fit(messages, tools, provider, provider_key, effective_model,
                               gen_params.get('max_tokens'), chat=chat_name, live=_live, expiry=_expiry,
                               label=_label if isinstance(_label, str) else None,
                               tail=[_ghost] if _ghost else None)
                gp = gen_params if f.max_tokens == gen_params.get('max_tokens') else {**gen_params, 'max_tokens': f.max_tokens}
                return f, gp
            _fit, _ctx_retried = None, False

            tool_call_count = 0
            loop_counts = {}  # per-turn per-tool call counts (loop guard); turn-local by design
            # Accumulate token usage across all iterations for final summary
            cumulative_tokens = {"prompt": 0, "completion": 0, "thinking": 0, "total": 0,
                                 "cache_read": 0, "cache_write": 0, "iterations": 0}

            # Bind the per-iteration vars the cancel-save path (below) reads, so a barge-in that
            # sets cancel_flag before iteration 0 reaches their in-loop init can't UnboundLocalError.
            current_content = ""
            current_thinking = ""
            metadata = None
            finish = None          # how the last LLM call ended (finish_reason); rides on the row and on `final`
            cut_streak, cut_stop = 0, False   # tool-call rounds cut at max_tokens, in a row

            for iteration in range(_whole(config.MAX_TOOL_ITERATIONS, 10)):
                if self.cancel_flag:
                    logger.info(f"[STOP] [STREAMING] Cancelled at iteration {iteration + 1}")
                    break
                
                logger.info(f"--- Streaming Iteration {iteration + 1}/{config.MAX_TOOL_ITERATIONS} ---")
                
                # Signal UI that we're starting a new LLM call (useful after tool completion)
                yield {"type": "iteration_start", "iteration": iteration + 1}
                
                # Track content and thinking separately
                current_content = ""
                current_thinking = ""
                thinking_raw = None
                metadata = None
                in_thinking = False
                
                tool_calls = []
                tool_pending_sent = set()  # Track which tool indices got early UI hint
                _spoke_before_tools = False     # this round's words before its tool calls were handed to the voice
                final_response = None
                first_chunk_time = None  # Track when generation actually starts
                chunk_count = 0  # init BEFORE the try — the except reads it, and creation can raise

                try:
                    _fit, _gp = _fitted(enabled_tools)
                    logger.info(f"[STREAM] Creating provider stream [{provider.provider_name}] (effective_model={effective_model})")
                    # The provider's stream is read on a thread of its own (llm_providers/call.py): this
                    # loop waits on a queue, so Stop ends the turn at once whatever the model is doing, and
                    # the call is hung up. Reading it here, the flag was only seen when a piece arrived.
                    self.current_stream = Pump(
                        lambda: provider.chat_completion_stream(
                            _fit.messages,
                            tools=enabled_tools if enabled_tools else None,
                            generation_params=_gp),
                        stopped=lambda: self.cancel_flag,
                        # A near call has no HTTP wait limit of its own, so the pump holds it. Before her
                        # first word there is none for a turn a person TYPED (a slow machine reads a long
                        # prompt as long as it takes, the page counts the wait, Stop works). Every other
                        # lane keeps its limit: a task, a call or a turn of her own has nobody at a Stop
                        # button, and the phone's silent second try starts from that timeout.
                        first=None if getattr(self, "operator_lane", False) else near_limit(provider),
                        between=near_limit(provider),
                        label=f"{provider_key}")
                    for event in self.current_stream:
                        if event.get("type") == "waiting":
                            # she has not said her first word yet: the page counts the wait instead of a
                            # bare "Processing". Not a piece of the reply: no counter moves.
                            yield event
                            continue
                        chunk_count += 1
                        
                        # Start timing from first actual chunk (not stream creation)
                        if first_chunk_time is None:
                            first_chunk_time = time.time()
                        
                        if self.cancel_flag:
                            logger.info(f"[STOP] [STREAMING] Cancelled at chunk {chunk_count}")
                            self._cleanup_stream()
                            break
                        
                        event_type = event.get("type")
                        
                        if event_type == "content":
                            text = event.get("text", "")
                            # Close thinking tag if transitioning from think to prose
                            if in_thinking:
                                yield {"type": "content", "text": _think.CLOSE + "\n\n"}
                                in_thinking = False
                            current_content += text
                            yield {"type": "content", "text": text}
                            # Streaming TTS: push the same text to the chunker.
                            # Returned events are tts_stream_start (first push)
                            # and any tts_chunks whose synth completed in time.
                            for tts_ev in tts_pump.push(text):
                                yield tts_ev

                        elif event_type == "thinking":
                            # Thinking from Claude - emit as content with tags for UI
                            text = event.get("text", "")
                            current_thinking += text

                            # Emit thinking wrapped in tags for UI rendering
                            if not in_thinking:
                                yield {"type": "content", "text": _think.OPEN}
                                in_thinking = True
                            yield {"type": "content", "text": text}

                        elif event_type == "tool_call":
                            # Close thinking tag if open before tool calls
                            if in_thinking:
                                yield {"type": "content", "text": _think.CLOSE + "\n\n"}
                                in_thinking = False
                            
                            idx = event.get("index", 0)
                            while len(tool_calls) <= idx:
                                tool_calls.append({
                                    "id": "",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""}
                                })
                            
                            if event.get("id"):
                                tool_calls[idx]["id"] = event["id"]
                            if event.get("name"):
                                tool_calls[idx]["function"]["name"] = event["name"]
                            if event.get("arguments"):
                                tool_calls[idx]["function"]["arguments"] = event["arguments"]
                            if event.get("extra_content"):   # Gemini thought_signature — rides into history
                                tool_calls[idx]["extra_content"] = event["extra_content"]

                            # She is about to use a tool: the words before it are
                            # asked of the voice engine now (tts pump pause), made
                            # while the tool's arguments arrive.
                            if not _spoke_before_tools:
                                _spoke_before_tools = True
                                for tts_ev in tts_pump.pause():
                                    yield tts_ev

                            # Early UI hint: show accordion as soon as we know the tool name
                            # Only for indices within MAX_PARALLEL_TOOLS — excess tools won't execute
                            tc = tool_calls[idx]
                            if idx not in tool_pending_sent and tc["function"]["name"] and idx < _whole(config.MAX_PARALLEL_TOOLS, 3):
                                tool_pending_sent.add(idx)
                                yield {"type": "tool_pending", "name": tc["function"]["name"], "index": idx}
                        
                        elif event_type == "done":
                            # Close thinking tag if still open
                            if in_thinking:
                                yield {"type": "content", "text": _think.CLOSE + "\n\n"}
                                in_thinking = False
                            
                            final_response = event.get("response")
                            # Capture thinking data from done event
                            if event.get("thinking"):
                                current_thinking = event["thinking"]
                            if event.get("thinking_raw"):
                                thinking_raw = event["thinking_raw"]
                            if event.get("metadata"):
                                metadata = event["metadata"]
                    
                    logger.info(f"[STREAM] Stream iteration complete ({chunk_count} chunks)")
                    # how the call ended and how much of it was thinking: the line that tells
                    # a length-death (a reasoning model thinking to max_tokens, no words) from
                    # a short answer. The blocking lane has had it since 2026-04-24; here a
                    # silent turn left nothing to read (room field report, 2026-10-12).
                    finish = getattr(final_response, 'finish_reason', None)
                    _said, _thought = _think.split(current_content)
                    logger.info(f"[STREAM] iteration {iteration + 1} ended: finish={finish or '?'}, "
                                f"{len(_said)} chars said, {len(_thought) + len(current_thinking)} chars thinking")
                    self._cleanup_stream()
                    
                    if self.cancel_flag:
                        break
                
                except Exception as e:
                    # Silent regen (surface opt-in via stream attrs, set by the
                    # conversation driver for phone calls): a timeout with ZERO
                    # chunks received retries once with a fresh provider stream —
                    # same messages, no error row in history, no spoken apology.
                    _en = type(e).__name__.lower()
                    _timeoutish = "timeout" in _en or "timed out" in str(e).lower()
                    if (_timeoutish and chunk_count == 0 and not self.cancel_flag
                            and int(getattr(self, "timeout_retry", 0) or 0) > 0):
                        self.timeout_retry = int(self.timeout_retry) - 1
                        logger.warning("[STREAMING] first-token timeout — silent retry with a fresh stream")
                        self._cleanup_stream()
                        _cb = getattr(self, "on_timeout_retry", None)
                        if _cb:
                            try:
                                _cb()
                            except Exception:
                                pass
                        continue    # burns one tool-iteration slot; messages unchanged
                    # The server says it's too long though we counted it in: count
                    # this model heavier and fit again, once (budget.tighten).
                    if (is_context_error(e) and chunk_count == 0 and not _ctx_retried and not self.cancel_flag
                            and _fit is not None and _fit.window):     # no window = nothing to fit tighter into
                        _ctx_retried = True
                        self._cleanup_stream()
                        budget.tighten(provider_key, effective_model, provider)
                        continue
                    logger.error(f"[ERR] [STREAMING] Iteration {iteration + 1} failed: {log_safe.err(e)}", exc_info=log_safe.exc(e))
                    self._cleanup_stream()
                    raise
                
                # Build metadata if not provided by provider
                if not metadata:
                    metadata = usage_metadata(provider_key, effective_model, final_response, current_content,
                                              current_thinking, first_chunk_time or time.time(), time.time())
                budget.learn(_fit, (metadata or {}).get("tokens"))
                
                # a tool-call row gets no "Press Continue" note: its bad-args result is the signal
                _stamp_finish(metadata, finish, (prefill or '') + current_content if has_prefill else current_content,
                              provider_key, note=not tool_calls, response=final_response)

                # Accumulate tokens across iterations
                if metadata and metadata.get("tokens"):
                    t = metadata["tokens"]
                    cumulative_tokens["prompt"] += t.get("prompt", 0)
                    cumulative_tokens["completion"] += t.get("content", 0)
                    cumulative_tokens["thinking"] += t.get("thinking", 0)
                    cumulative_tokens["total"] += t.get("total", 0)
                    cumulative_tokens["cache_read"] += t.get("cache_read_tokens", 0)
                    cumulative_tokens["cache_write"] += t.get("cache_write_tokens", 0)
                    cumulative_tokens["iterations"] += 1

                    # Record per-call metrics
                    call_type = "tool_call" if tool_calls else "conversation"
                    estimated = metadata["tokens"].get("estimated", False)
                    try:
                        # effective chat: a phone call's tokens attribute to ITS
                        # chat ('__private__' for private chats — plaintext deposit).
                        _label = self.main_chat.session_manager.metrics_chat_label()   # never chat_name: the turn reads that after
                        token_metrics.record(_label, provider_key, effective_model,
                                             call_type, metadata, estimated=estimated)
                    except Exception:
                        pass  # Metrics are best-effort

                # Generate fallback IDs for tool calls missing them (GLM, some OpenAI-compat APIs)
                for tc in tool_calls:
                    if tc.get("function", {}).get("name") and not tc.get("id"):
                        tc["id"] = f"call_{iteration}_{tool_calls.index(tc)}"
                        logger.info(f"[TOOL] Generated fallback ID for tool call: {tc['function']['name']}")

                # Drop sparse-index padding stubs (id="" name="") BEFORE anything
                # persists: they used to ride into history whole and emit a
                # dangling tool_use next turn on providers with non-contiguous
                # tool-call indexes. openai_compat filters its OWN final list;
                # the accumulator that writes history didn't (negspace N18,
                # 2026-08-31).
                tool_calls = [tc for tc in tool_calls
                              if tc.get("id") and tc.get("function", {}).get("name")]

                if tool_calls and any(tc.get("id") and tc.get("function", {}).get("name") for tc in tool_calls):
                    logger.info(f"[TOOL] Processing {len(tool_calls)} tool call(s)")
                    
                    tool_calls_to_execute = tool_calls[:_whole(config.MAX_PARALLEL_TOOLS, 3)]
                    
                    # Combine prefill with current content for history
                    full_content = prefill + current_content if inline_prefill else current_content

                    # When the content carries inline <think> reasoning (Qwen/GLM-style),
                    # keep only the thinking and drop the trailing decision-prose ("okay,
                    # I'll generate the image"). Replaying that prose as committed history
                    # nudges the model to repeat the action — the non-streaming path
                    # already filters here; streaming didn't. Gated on inline think tags
                    # so providers whose reasoning lives in thinking_raw (Claude) are
                    # untouched and never get their prose wrapped. Only `content` changes;
                    # thinking_raw/thinking are preserved. 2026-06-14.
                    if _think.has(full_content):
                        stored_content = filter_to_thinking_only(full_content)
                    else:
                        stored_content = full_content

                    # Store message with tool calls - include thinking_raw for Claude
                    # tool cycles, AND `thinking` for DeepSeek-reasoner's required
                    # reasoning_content round-trip on subsequent iterations. Without
                    # the `thinking` field here, the in-memory messages list omits
                    # it, the openai_compat sanitizer's gate at line 427-430 finds
                    # `msg.get('thinking') == None`, and the next API call after
                    # tool execution hits 400 "Missing reasoning_content". 2026-05-14.
                    messages.append({
                        "role": "assistant",
                        "content": stored_content,
                        "tool_calls": tool_calls_to_execute,
                        "thinking_raw": thinking_raw,  # Has signatures for Claude API
                        "thinking": current_thinking if current_thinking else None,
                    })

                    # Save to history with new schema
                    self._my_tool_ids.update(tc.get("id") for tc in tool_calls_to_execute if tc.get("id"))
                    self.main_chat.session_manager.add_assistant_with_tool_calls(
                        content=stored_content,
                        tool_calls=tool_calls_to_execute,
                        thinking=current_thinking if current_thinking else None,
                        thinking_raw=thinking_raw,
                        metadata=metadata
                    )
                    
                    iteration_tool_images = []

                    # What she said before the tools is heard before they run:
                    # this thread yields the pump's audio and is about to be
                    # busy in the tool. ("Let me check" used to be spoken after
                    # the check, with her answer.)
                    for tts_ev in tts_pump.pause():
                        yield tts_ev
                    for tts_ev in tts_pump.wait_spoken():
                        yield tts_ev

                    for tool_call in tool_calls_to_execute:
                        if self.cancel_flag:
                            logger.info(f"[STOP] [STREAMING] Cancelled before tool execution")
                            break

                        if not tool_call.get("id") or not tool_call.get("function", {}).get("name"):
                            continue

                        tool_call_count += 1
                        function_name = tool_call["function"]["name"]
                        tool_call_id = tool_call["id"]
                        # Loop guard: count every attempt this turn (success, throw, or bad JSON).
                        self.main_chat.function_manager.bump_loop_count(loop_counts, function_name)

                        raw_args = tool_call.get("function", {}).get("arguments", "")
                        # Empty string is valid for no-arg tools — Claude/Anthropic
                        # sends arguments='' (not '{}') when a tool has no params.
                        # json.loads('') would fail. Treat empty as {} explicitly.
                        # 2026-05-15.
                        # A response cut at max_tokens right after its last call's name
                        # leaves '' args: a cut-off call, never a no-arg run (cut_call).
                        function_args = None
                        if not cut_call(tool_call, tool_calls, finish):
                            try:
                                function_args = json.loads(raw_args) if raw_args not in ("", None) else {}
                            except json.JSONDecodeError:
                                pass
                        if not isinstance(function_args, dict):
                            # Mirror the non-streaming path (chat_tool_calling.py:372-385):
                            # surface the parse error back to the LLM as a tool result
                            # instead of silently calling the tool with empty args.
                            # Smaller/quantized models occasionally emit malformed JSON;
                            # without feedback the LLM can't self-correct and the tool
                            # runs with default args (potentially destructive for tools
                            # with permissive defaults). 2026-05-14.
                            logger.error(
                                f"[STREAMING] Failed to parse tool arguments for "
                                f"{function_name} (finish={finish}): {log_safe.words(raw_args)}"
                            )
                            error_result = bad_args_result(finish)
                            # Loop-warn to the LLM only; history keeps raw error.
                            llm_result = error_result + self.main_chat.function_manager.loop_warn_suffix(function_name, loop_counts)
                            # CRITICAL: also append to messages — without this, the next
                            # LLM call sees a tool_use with no matching tool_result and
                            # Anthropic returns a 400 that kills the whole turn.
                            # 2026-05-15.
                            wrapped_err = provider.format_tool_result(
                                tool_call_id, function_name, llm_result
                            )
                            messages.append(wrapped_err)
                            self.main_chat.session_manager.add_tool_result(
                                tool_call_id, function_name, error_result, error=True
                            )
                            yield {
                                "type": "tool_end",
                                "id": tool_call_id,
                                "name": function_name,
                                "result": error_result,
                                "error": True,   # was `is_error` — a key with zero consumers, so the failed tool rendered green (broadsword M-C6)
                            }
                            continue

                        # Emit typed tool_start event
                        yield {
                            "type": "tool_start",
                            "id": tool_call_id,
                            "name": function_name,
                            "args": function_args
                        }

                        # Publish to event bus for avatar/plugins
                        publish(Events.TOOL_EXECUTING, {"name": function_name})

                        try:
                            # the tool's own verdict (a failure returns text, it doesn't raise):
                            # live accordion, stored row and TOOL_COMPLETE all say the same
                            function_result, tool_ok = self.main_chat.function_manager.execute_function(function_name, function_args, scopes=_scopes, allowed_tools=_allowed_tool_names, executor_snapshot=_executor_snapshot, with_success=True)
                            # The tool came back after a newer turn took the
                            # chat (Stop, then a tool that ran on past the
                            # grace): its row and its images are not this
                            # chat's next rows any more. Before 2026-12 they
                            # were written under the newer turn's reply.
                            if self._outrun(f"late result of {function_name}"):
                                publish(Events.TOOL_COMPLETE, {"name": function_name, "success": False})
                                break
                            result_str, tool_imgs = _extract_tool_images(function_result, self.main_chat.session_manager, provider, function_name)
                            if tool_imgs:
                                iteration_tool_images.extend(tool_imgs)
                                logger.info(f"[TOOL] {function_name} returned {len(tool_imgs)} image(s)")
                            clean_result = strip_ui_markers(result_str)
                            clean_result += self.main_chat.function_manager.loop_warn_suffix(function_name, loop_counts)

                            publish(Events.TOOL_COMPLETE, {"name": function_name, "success": tool_ok})

                            # Emit typed tool_end event: the browser's copy (history's
                            # form, markers kept), never the model's clean_result
                            end = {
                                "type": "tool_end",
                                "id": tool_call_id,
                                "name": function_name,
                                "result": for_browser(result_str),
                                "error": not tool_ok
                            }
                            # open_stage's own card only: a STAGE marker in a web page or an email is not one
                            stage = stage_cards(result_str) if function_name == 'open_stage' else None
                            if stage:
                                end["stage"] = stage

                            wrapped_msg = provider.format_tool_result(
                                tool_call_id,
                                function_name,
                                clean_result
                            )
                            messages.append(wrapped_msg)
                            logger.info(f"[OK] [STREAMING] Tool {function_name} executed successfully")

                            # The row is written BEFORE the event goes out. The
                            # web lane's wrapper (core/chat/turn.py) closes this
                            # generator at the first event it is handed after a
                            # Stop: with the write after the yield, a tool that
                            # had really run (a memory saved, a mail sent) left
                            # "[Cancelled by user]" in its place, and the model
                            # was told it had not run (re-check, 2026-12).
                            # Asked again here: the images above took a moment.
                            if self._outrun(f"late result of {function_name}"):
                                break
                            self.main_chat.session_manager.add_tool_result(
                                tool_call_id,
                                function_name,
                                result_str,
                                inputs=function_args,
                                error=not tool_ok
                            )
                            yield end

                        except Exception as tool_error:
                            logger.error(f"Tool execution error: {log_safe.err(tool_error)}", exc_info=log_safe.exc(tool_error))
                            # Exception strings can embed whole payloads — this
                            # path bypasses _extract_tool_images, so cap here.
                            error_result = cap_tool_result_text(f"Error: {str(tool_error)}", function_name)
                            # Loop-warn to the LLM only; history + SSE keep the raw error.
                            llm_result = error_result + self.main_chat.function_manager.loop_warn_suffix(function_name, loop_counts)

                            publish(Events.TOOL_COMPLETE, {"name": function_name, "success": False})

                            wrapped_msg = provider.format_tool_result(
                                tool_call_id,
                                function_name,
                                llm_result
                            )
                            messages.append(wrapped_msg)

                            # written before the event goes out, as above
                            if self._outrun(f"late error of {function_name}"):
                                break
                            self.main_chat.session_manager.add_tool_result(
                                tool_call_id,
                                function_name,
                                error_result,
                                inputs=function_args,
                                error=True
                            )
                            yield {
                                "type": "tool_end",
                                "id": tool_call_id,
                                "name": function_name,
                                "result": error_result,
                                "error": True
                            }

                    # Inject tool-returned images for next LLM turn
                    if iteration_tool_images:
                        from .chat import _inject_tool_images
                        _inject_tool_images(messages, iteration_tool_images, provider)

                    # Her own edits take hold in THIS turn (Krem, v3 rung 4): the
                    # prompt she switched to, the toolset she chose.
                    self._follow_her_edits(messages)

                    # Refresh tools list — tool_load may have added new tools.
                    # Also refresh the allowed_tool_names guard set and the
                    # executor snapshot so newly-loaded tools become callable
                    # on the next iteration. Without this, the LLM would see
                    # new tools in tools= but execute_function would reject
                    # them as "not in active toolset". Mirrors chat.py:680.
                    enabled_tools = _filtered_enabled_tools()  # re-fence (N4)
                    _allowed_tool_names = {t["function"]["name"] for t in enabled_tools if "function" in t}
                    _executor_snapshot = self.main_chat.function_manager.snapshot_executors()

                    if self.cancel_flag:
                        # This iteration's prose is already persisted on the
                        # tool_calls row -- clear it or the cancel partial-
                        # save stores it a second time as a standalone
                        # assistant message (S1 #2b). Its thinking is on that
                        # row too: left here, the cancel path wrote a second
                        # copy in a "Stopped while thinking" row, after a tool
                        # step that had finished.
                        current_content = ""
                        current_thinking = ""
                        break

                    # Two tool-call rounds in a row cut at max_tokens: the model keeps
                    # writing more than one reply holds, and each retry costs a full
                    # max_tokens. Stop the tools; the forced final says why.
                    cut_streak = cut_streak + 1 if finish in LENGTH_FINISH else 0
                    if cut_streak >= 2:
                        logger.warning(f"[STREAMING] {cut_streak} tool-call rounds in a row cut at max_tokens - stopping tools")
                        cut_stop = True
                        break

                    continue

                # Check for text-based tool calls (LM Studio, Qwen, GLM compatibility)
                # Check both content AND thinking - GLM puts tool calls in reasoning_content
                else:
                    function_call_data = None
                    # No tools offered this turn = nothing to call: tool-shaped
                    # text (a caller reading one aloud) is just text.
                    _offered = bool(_allowed_tool_names)
                    # Check content first
                    if _offered and current_content:
                        function_call_data = self.tool_engine.extract_function_call_from_text(current_content)
                    # Also check thinking content (GLM reasoning_content may contain tool calls)
                    if _offered and not function_call_data and current_thinking:
                        function_call_data = self.tool_engine.extract_function_call_from_text(current_thinking)
                        if function_call_data:
                            logger.info("[TOOL] Found text-based tool call in thinking/reasoning content")
                    if function_call_data:
                        text_tool_name = function_call_data["function_call"]["name"]
                        logger.info(f"[TOOL] Text-based tool call detected: {text_tool_name}")

                        tool_call_count += 1
                        full_content = prefill + current_content if inline_prefill else current_content

                        # Execute text-based tool call (function_manager returns error if not active).
                        # allowed_tools + executor_snapshot were missing here for a year
                        # (validation-bypass drift vs the native tool_calls path above and
                        # the old blocking lane) — closed in the 2026-08-17 merge.
                        text_tool_id, text_tool_images, text_tool_result, text_tool_ok = self.tool_engine.execute_text_based_tool_call(
                            function_call_data,
                            full_content,
                            messages,
                            self.main_chat.session_manager,
                            provider,
                            scopes=_scopes,
                            allowed_tools=_allowed_tool_names,
                            executor_snapshot=_executor_snapshot,
                            loop_counts=loop_counts,
                            late=lambda _n=function_call_data: self._outrun("late result of a tool")
                        )

                        # Inject tool-returned images for next LLM turn
                        if text_tool_images:
                            from .chat import _inject_tool_images
                            _inject_tool_images(messages, text_tool_images, provider)

                        # Emit tool events for UI
                        tool_name = function_call_data["function_call"]["name"]
                        tool_args = function_call_data["function_call"].get("arguments", {})
                        # The real call id (the one history keeps), so the live
                        # accordion's delete button removes the right row
                        tid = text_tool_id or f"text_{iteration}"
                        yield {"type": "tool_start", "id": tid, "name": tool_name, "args": tool_args}

                        # The browser's copy and the tool's own verdict, as on the native
                        # path above (a sniff for "Error:" drew real failures green and a
                        # web page that said "Error:" red)
                        end = {"type": "tool_end", "id": tid, "name": tool_name,
                               "result": for_browser(text_tool_result or ""), "error": not text_tool_ok}
                        stage = stage_cards(text_tool_result) if tool_name == 'open_stage' else None
                        if stage:
                            end["stage"] = stage      # the stage opens on this path too, not only natively
                        yield end

                        logger.info(f"[TOOL] Text-based tool iteration {iteration + 1} completed")
                        continue

                    logger.info(f"[OK] Final response received after {iteration + 1} iteration(s)")

                    full_content = current_content

                    # In-place continue writes INTO the prefill row when the
                    # continuation was pure prose (no tools ran); once tools
                    # ran, the prefill row stays as-is and this is a new row.
                    in_place = bool(continue_from) and tool_call_count == 0
                    if has_prefill and (inline_prefill or in_place):
                        full_content = prefill + full_content

                    # post_llm hook — plugins can mutate response before save + TTS
                    if hook_runner.has_handlers("post_llm"):
                        llm_event = hook_runner.fire("post_llm", HookEvent(
                            input=user_input, response=full_content,
                            config=config, metadata={"system": self.main_chat.system}
                        ))
                        full_content = llm_event.response or full_content

                    # Attach cumulative token stats from all iterations
                    if cumulative_tokens["iterations"] > 1 and metadata:
                        metadata["cumulative_tokens"] = {
                            "prompt": cumulative_tokens["prompt"],
                            "completion": cumulative_tokens["completion"],
                            "thinking": cumulative_tokens["thinking"],
                            "total": cumulative_tokens["total"],
                            "iterations": cumulative_tokens["iterations"]
                        }
                        if cumulative_tokens["cache_read"]:
                            metadata["cumulative_tokens"]["cache_read"] = cumulative_tokens["cache_read"]
                        if cumulative_tokens["cache_write"]:
                            metadata["cumulative_tokens"]["cache_write"] = cumulative_tokens["cache_write"]

                    # Save final response with thinking separated
                    if in_place and not current_content.strip():
                        # Providers without prefill (Fireworks, OpenAI, GLM/Z.AI)
                        # answer a trailing assistant message with nothing. The
                        # row is untouched — say so instead of a silent no-op.
                        logger.info("[CONTINUE] provider added nothing — row left as it was")
                        self._refused = True
                        yield {"type": "notice", "severity": "warning",
                               "message": "Nothing to add — this provider doesn't continue a reply in place. The message is unchanged."}
                    elif in_place:
                        self.main_chat.session_manager.continue_assistant(
                            continue_from, full_content,
                            thinking=current_thinking if current_thinking else None,
                            metadata=metadata)
                    else:
                        self.main_chat.session_manager.add_assistant_final(
                            content=full_content,
                            thinking=current_thinking if current_thinking else None,
                            metadata=metadata
                        )

                    if hook_runner.has_handlers("post_chat"):
                        hook_runner.fire("post_chat", HookEvent(
                            input=user_input, response=full_content,
                            config=config, metadata={"system": self.main_chat.system}
                        ))

                    # The turn's history is complete — tell the wire BEFORE the
                    # audio drain below, which blocks on synth (seconds on a
                    # slow CPU; the whole reply in paragraph split mode).
                    yield self._emit_llm_done(tts_pump)

                    # Flush remaining audio chunks (blocks on synth) + tts_stream_end
                    for tts_ev in tts_pump.flush_and_close():
                        yield tts_ev

                    yield {"type": "final", "text": full_content,
                           "cancelled": False, "error": False, "finish": finish}
                    return
            
            # If cancelled, KEEP whatever she generated before the interrupt (was:
            # discard the whole turn — barge-in left a hole in the history). Save the
            # partial prose as a TEXT assistant message — never a tool_use, so the
            # tool_use->tool_result contract is untouched. Then fall through. 2026-06-19.
            if self.cancel_flag:
                # Stop with a tool cycle still open (e.g. between parallel
                # tool calls): close dangling ids BEFORE the partial save --
                # add_assistant_final clears _in_tool_cycle, which disarmed
                # the finally's injector and left tool_calls without results
                # -> next-turn repair orphaned the tool rows -> provider 400
                # (S1 #2, hunt 2026-08-30).
                if self.main_chat.session_manager._in_tool_cycle:
                    self._close_dangling_tool_calls()
                partial = (current_content or "").strip()
                save_content = ""
                if self._outrun("partial reply"):
                    yield {"type": "final", "text": "", "cancelled": True, "error": False, "finish": finish}
                    return
                # In-place continue: partial prose goes INTO the prefill row;
                # nothing generated → the row never left history, nothing lost.
                in_place = bool(continue_from) and tool_call_count == 0
                if partial and not metadata:
                    # A stopped reply had no footer at all: no model, no time.
                    # The call never ended, so the provider sent no usage:
                    # these counts are the chars/4 estimate, and say so.
                    try:
                        metadata = usage_metadata(provider_key, effective_model, None, current_content,
                                                  current_thinking, first_chunk_time or time.time(), time.time())
                        metadata["stopped"] = True
                    except Exception as e:
                        logger.debug(f"[STREAMING] no footer for the stopped reply: {e}")
                        metadata = None
                if partial:
                    save_content = (prefill + current_content
                                    if has_prefill and (inline_prefill or in_place)
                                    else current_content)
                    try:
                        if in_place:
                            self.main_chat.session_manager.continue_assistant(
                                continue_from, save_content,
                                thinking=current_thinking if current_thinking else None,
                                metadata=metadata)
                        else:
                            self.main_chat.session_manager.add_assistant_final(
                                content=save_content,
                                thinking=current_thinking if current_thinking else None,
                                metadata=metadata,
                            )
                    except Exception as e:
                        logger.warning(f"[STREAMING] partial save on cancel failed: {e}")
                elif (current_thinking or "").strip() and not in_place:
                    # Stopped while she was still THINKING: no word of a reply
                    # yet. The thinking she had is kept, in a row of its own
                    # that is for the person and never for the model (the mark
                    # a failed turn's row carries: history skips it, Try again
                    # replaces it). Before 2026-12 nothing was saved and the
                    # bubble vanished at Stop: with a reasoning model that is
                    # most Stops.
                    try:
                        self.main_chat.session_manager.add_assistant_final(
                            content=STOPPED_THINKING, thinking=current_thinking,
                            metadata={'error': {'stopped': True}})
                    except Exception as e:
                        logger.warning(f"[STREAMING] thinking not kept on cancel: {e}")
                elif not in_place and getattr(self, "operator_lane", False):
                    # Stopped before she had said or thought anything. There is no
                    # reply to keep, so what is kept is the REASON: without it the
                    # person's message sat alone, as if nothing had been asked. A
                    # typed turn only: a call that was hung up, a barge-in or the
                    # house stopping a turn of hers is nobody's Stop button.
                    try:
                        self.main_chat.session_manager.add_assistant_final(
                            content=STOPPED_EARLY, metadata={'error': {'stopped': True}})
                    except Exception as e:
                        logger.warning(f"[STREAMING] the stop was not noted in the chat: {e}")
                yield {"type": "final", "text": save_content,
                       "cancelled": True, "error": False, "finish": finish}
                return

            # Loop exhausted (or stopped on repeated cut-offs) - force final response
            if not cut_stop:
                logger.warning(f"[STREAMING] Exceeded max iterations ({config.MAX_TOOL_ITERATIONS}). Forcing final answer.")

            messages.append({
                "role": "user", "_inject": True,
                "content": ("Your last two tool calls were cut off: each reply hit its max_tokens limit while "
                            "writing the arguments, so those tools did not run. Stop using tools now. Briefly "
                            "tell the user what you were trying to do and that it was too long for one reply."
                            if cut_stop else
                            "You've used tools multiple times. Stop using tools now and provide your final answer based on the information you gathered.")
            })
            
            forced_finish = None     # how the forced final ended; rides the `final` event
            try:
                yield {"type": "content", "text": "\n\n"}
                
                _fit, _gp = _fitted(None)
                final_stream = self.current_stream = Pump(       # pumped as every call of the turn is: Stop hangs it up
                    lambda: provider.chat_completion_stream(_fit.messages, tools=None, generation_params=_gp),
                    stopped=lambda: self.cancel_flag,
                    first=None if getattr(self, "operator_lane", False) else near_limit(provider),
                    between=near_limit(provider),
                    label=f"{provider_key}")
                
                final_content = ""
                final_thinking = ""
                final_metadata = None
                forced_final_response = None
                in_thinking = False
                final_start_time = time.time()
                
                for event in final_stream:
                    if self.cancel_flag:
                        break
                    
                    event_type = event.get("type")
                    if event_type == "waiting":
                        yield event
                        continue
                    
                    if event_type == "content":
                        chunk = event.get("text", "")
                        if in_thinking:
                            yield {"type": "content", "text": _think.CLOSE + "\n\n"}
                            in_thinking = False
                        final_content += chunk
                        yield {"type": "content", "text": chunk}
                        for tts_ev in tts_pump.push(chunk):
                            yield tts_ev

                    elif event_type == "thinking":
                        text = event.get("text", "")
                        final_thinking += text
                        if not in_thinking:
                            yield {"type": "content", "text": _think.OPEN}
                            in_thinking = True
                        yield {"type": "content", "text": text}
                    
                    elif event_type == "done":
                        if in_thinking:
                            yield {"type": "content", "text": _think.CLOSE + "\n\n"}
                        if event.get("thinking"):
                            final_thinking = event["thinking"]
                        if event.get("metadata"):
                            final_metadata = event["metadata"]
                        forced_final_response = event.get("response")
                        break

                # Stopped during the forced final answer, and a newer turn has the
                # chat: this row would land after that turn's (re-check, 2026-12).
                if self._outrun("forced final answer"):
                    yield {"type": "final", "text": "", "cancelled": True, "error": False, "finish": None}
                    return

                if not final_metadata:
                    final_metadata = usage_metadata(provider_key, effective_model, forced_final_response,
                                                    final_content, final_thinking, final_start_time, time.time())
                
                budget.learn(_fit, (final_metadata or {}).get("tokens"))
                forced_finish = getattr(forced_final_response, 'finish_reason', None)
                _stamp_finish(final_metadata, forced_finish, final_content, provider_key,
                              response=forced_final_response)
                # This call is a call like the others: the metrics table missed
                # it (2026-12), so a turn that ran out of tool rounds was one
                # call short in every total. The reply's own footer needs no
                # total stamped here: it is folded from the turn's rows
                # (display_format._count_call).
                if final_metadata and final_metadata.get("tokens"):
                    try:
                        token_metrics.record(self.main_chat.session_manager.metrics_chat_label(), provider_key,
                                             effective_model, "conversation", final_metadata,
                                             estimated=final_metadata["tokens"].get("estimated", False))
                    except Exception:
                        pass  # Metrics are best-effort

                if final_content:
                    full_final = final_content
                else:
                    # Empty content after tool calls — short placeholder + toast.
                    # Old text ("I used N tools and gathered information") was
                    # a confident lie when tools had silently errored. Mirrors
                    # non-streaming chat.py fix. 2026-05-16. A token-ceiling death
                    # says so instead of blaming a tool.
                    full_final = "(no response)"
                    yield {"type": "content", "text": full_final}
                    _cut = (final_metadata or {}).get("cutoff")
                    yield {
                        "type": "notice",
                        "message": _cut["text"] if _cut else (
                            f"The reply came back empty after {tool_call_count} tool call(s). "
                            f"A tool may have failed. Try again, or ask a different way."
                        ),
                        "severity": "warning",
                    }

                # post_llm hook — plugins can mutate forced-final response
                if hook_runner.has_handlers("post_llm"):
                    llm_event = hook_runner.fire("post_llm", HookEvent(
                        input=user_input, response=full_final,
                        config=config, metadata={"system": self.main_chat.system}
                    ))
                    full_final = llm_event.response or full_final

                self.main_chat.session_manager.add_assistant_final(
                    content=full_final,
                    thinking=final_thinking if final_thinking and final_content else None,
                    metadata=final_metadata
                )
                _post_response = full_final

                if hook_runner.has_handlers("post_chat"):
                    hook_runner.fire("post_chat", HookEvent(
                        input=user_input, response=_post_response,
                        config=config, metadata={"system": self.main_chat.system}
                    ))

                yield self._emit_llm_done(tts_pump)

                # Flush streaming TTS for the forced-final path too.
                for tts_ev in tts_pump.flush_and_close():
                    yield tts_ev

                _forced_text, _forced_error = full_final, False

            except Exception as final_error:
                logger.error(f"[STREAMING] Forced final response failed: {log_safe.err(final_error)}")
                error_msg = self._save_error_row(final_error, provider_key)
                yield {"type": "content", "text": error_msg}
                _forced_text, _forced_error = error_msg, True

            if not self.llm_done:   # the except path above saved its row too
                yield self._emit_llm_done(tts_pump)
            yield {"type": "final", "text": _forced_text,
                   "cancelled": False, "error": _forced_error, "finish": forced_finish}

        except ConnectionError as e:
            logger.warning(f"[STREAMING] {e}")
            # Save error so history doesn't end with a dangling user message
            # (a Continue's history already ends on the reply row — leave it).
            # What streamed before the failure is kept as her reply (hunt 20).
            if not continue_from and not self._keep_partial(
                    e, provider_key, locals().get('current_content'), locals().get('current_thinking')):
                self._save_error_row(e, provider_key)
            # Synthetic tts_stream_end so the frontend's audio queue can
            # finalize even though we're aborting before flush_and_close.
            # Without this, isStreaming stays true / mute pill orphaned
            # until the next stream. 2026-05-18 herring-table #10.
            #
            # WIRE-ONLY — DO NOT FIRE THE HOOK HERE. Looks tempting to also
            # call _fire_hook("tts_stream_end", ...) but the `finally` block
            # below calls `tts_pump.cancel()` which fires the hook exactly
            # once (cancel() respects `_closed` guard at stream_pump.py:290,
            # so flush_and_close's normal-path hook fire is also single-fire).
            # The wire-vs-hook split is intentional: SSE goes to the browser
            # for UI cleanup; the hook goes to plugins for state finalize.
            # Three scouts independently flagged this as a "double fire" —
            # they were wrong; the wiring is asymmetric on purpose. 2026-05-20.
            if tts_pump._stream_started and not tts_pump._closed:
                yield {
                    "type": "tts_stream_end",
                    "stream_id": tts_pump._stream_id,
                    "chunk_count": tts_pump._chunk_count,
                    "interrupted": True,
                }
            self._cleanup_stream()
            raise
        except Exception as e:
            logger.error(f"[ERR] [STREAMING FATAL] Unhandled error: {log_safe.err(e)}", exc_info=log_safe.exc(e))
            # Learn-once proxy hint — this is the one catcher every streaming
            # provider failure funnels through (claude stream-enter included),
            # so proxy-blocked errors get named here. (SOCKS-for-all, 2026-08-31)
            try:
                from core.socks_proxy import maybe_llm_proxy_hint
                maybe_llm_proxy_hint('LLM provider', str(e))
            except Exception:
                pass
            # Save error so history doesn't end with a dangling user message
            # (consecutive user messages break Claude's alternating requirement;
            # a Continue's history already ends on the reply row — leave it).
            # What streamed before the failure is kept as her reply (hunt 20).
            if not continue_from and not self._keep_partial(
                    e, provider_key, locals().get('current_content'), locals().get('current_thinking')):
                self._save_error_row(e, provider_key)
            if tts_pump._stream_started and not tts_pump._closed:
                yield {
                    "type": "tts_stream_end",
                    "stream_id": tts_pump._stream_id,
                    "chunk_count": tts_pump._chunk_count,
                    "interrupted": True,
                }
            self._cleanup_stream()
            raise
        
        finally:
            logger.info(f"[CLEANUP] [STREAMING FINALLY] Cleaning up, cancel_flag={self.cancel_flag}")
            # Drop any in-flight TTS synth — no events flow after this point.
            try:
                tts_pump.cancel()
            except Exception as _tts_e:
                logger.warning(f"[CLEANUP] TTS pump cancel failed: {_tts_e!r}")
            # Close any open tool cycle so history isn't left in a broken state
            # (e.g. user hit Stop mid-tool-execution)
            # Past llm_done this stream's own cycle is provably closed
            # (add_assistant_final precedes the emit) — an open cycle then
            # belongs to a NEWER stream admitted past this audio tail; don't
            # inject "[Cancelled…]" rows into its turn (E1#5).
            if self.main_chat.session_manager._in_tool_cycle and not self.llm_done \
                    and self._close_dangling_tool_calls():
                logger.info("[CLEANUP] Closing orphaned tool cycle from cancelled stream")
                self.main_chat.session_manager.add_assistant_final(
                    content="[Cancelled during tool execution]"
                )
            self._cleanup_stream()
            # cancel_flag intentionally NOT reset (S1 #5): flipping it False
            # here made a cancelled stream read as live-not-cancelled in the
            # gap before the route's end_stream.
            self.is_streaming = False
            self.active_chat_name = None
            # A1: drop the per-stream brain override AFTER the cleanup that
            # persists via the effective chat (tool-cycle close above) but
            # BEFORE end_streaming — the 1→0 boundary inside end_streaming
            # runs the vault eviction (set_active_chat → flush/load of the
            # ACTIVE chat) and must not resolve through this stream's
            # override: it would skip the outgoing chat's flush and resync
            # the override chat's store from a trimmed in-memory window
            # (day-ruiner hunt 2026-08-17).
            if _own_token is not None:
                from core.chat import stream_brain as _sb_own
                _sb_own.reset_own(_own_token)
            if _brain_token is not None:
                try:
                    from core.chat import stream_brain
                    stream_brain.reset_override(_brain_token)
                except Exception:
                    pass
            self.main_chat.session_manager.end_streaming(_reg_chat, pinned=_reg_pinned)
            # What her slash_command asked for lands now the store allows it, unless
            # the turn that asked was stopped.
            # Never raises into the turn's end.
            try:
                from core import commands
                _sm = self.main_chat.session_manager
                commands.finish_turn(_sm, _reg_chat or _sm.active_chat_name)
            except Exception as _cmd_e:
                logger.error(f"[CLEANUP] Waiting commands failed: {_cmd_e!r}")
            # Clean exits already published this at llm_done; cancel/error
            # exits land here.
            if not self._typing_ended:
                self._typing_ended = True
                if not self.outrun:         # the newer turn is the one typing now
                    publish(Events.AI_TYPING_END, self._typing_payload())
            self.writes_done = True
            # The rows are written: a private turn stops holding the vault
            # open HERE, not at the route's end_stream, which waits for her
            # voice to finish (core/prompt_vault.py, the leases).
            _lease = self.__dict__.pop('vault_lease', None)
            if _lease is not None:
                try:
                    from core import prompt_vault as _pv_lease
                    _pv_lease.release(_lease)
                except Exception as _lease_e:
                    logger.error(f"[CLEANUP] vault lease release failed: {_lease_e!r}")