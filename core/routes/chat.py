# core/routes/chat.py - Core chat, history, and chat management routes
import asyncio
import json
import os
import time
import logging
from pathlib import Path

from fastapi import APIRouter, Request, Depends, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse, Response

import config
from core.http_words import server_error
from core.auth import require_login, require_browser, check_endpoint_rate, token_caller, token_may_see, kept_from_token, token_lacks
from core.api_fastapi import get_system, _apply_chat_settings, PROJECT_ROOT
from core.event_bus import publish, Events
from core.request_context import session_origin
from core import prompts
from core.stt.stt_null import NullWhisperClient as _NullWhisperClient
from core.stt.utils import can_transcribe
from core.wakeword.wakeword_null import NullWakeWordDetector as _NullWakeWordDetector
from core.chat.display_format import format_messages_for_display
from core import paths
from core import acting

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/health")
async def health_check():
    """Health check endpoint. Open: no login. Says this instance's name when
    the user gave it one (Settings > Dashboard > INSTANCE_NAME) and whether
    the MCP door is on, so another Sapphire can tell who answered."""
    import config
    out = {"status": "ok"}
    name = str(getattr(config, 'INSTANCE_NAME', '') or '').strip()[:40]
    if name:
        out["name"] = name
    if getattr(config, 'MCP_SERVER_ENABLED', False):
        out["mcp"] = True
    return out


def _not_for_a_key_while_private_is_open(sm):
    """For a route that answers about the chat on the person's screen (its
    name, its rows): refused to an API key while that chat is private, in the
    token gate's own words (core/auth.py). The gate is the first line and a
    list someone keeps; this is the route's own, and tests/test_key_sweep.py
    takes the gate away to see that it holds."""
    asked = getattr(sm, 'open_kept_from_key', None)
    if callable(asked) and asked() is True:
        from core.auth import TOKEN_PRIVATE_MSG
        raise HTTPException(status_code=403, detail=TOKEN_PRIVATE_MSG)


def _gone_to_a_key(sm, chat) -> bool:
    """Is `chat` one the store keeps from the API key that is asking? Then the
    route answers in the words a chat that does not exist gets. "Sealed in a
    locked vault" told a key that a name it guessed is a private chat's."""
    asked = getattr(sm, 'kept_from_key', None)
    return bool(chat) and callable(asked) and asked(chat) is True


@router.get("/api/history")
async def get_history(request: Request, chat: str = None, _=Depends(require_login), system=Depends(get_system)):
    """Get history formatted for UI display with context usage info.

    `chat` (F1, 2026-09-08): read a chat BY NAME — a room's rail bound to
    its session while the operator's Chat view is elsewhere. Absent, or
    naming the active chat, reads the live singleton exactly as before."""
    from core.chat.history import count_tokens, count_message_tokens

    sm = system.llm_chat.session_manager
    chat = (chat or '').strip() or None
    if chat and chat != sm.get_active_chat_name():
        raw_messages = sm.get_display_messages_for(chat)
        if raw_messages is None:
            raise HTTPException(status_code=404, detail=f"Chat '{chat}' not found")
        chat_name = chat
        prompt_content = ""
        chat_private = True                  # cannot tell = private (the page then loads no remote picture)
        try:
            from core import prompts as _prompts
            _cs = sm.read_chat_settings(chat) or {}
            _pn = _cs.get("prompt") or 'default'
            _private = chat_private = bool(_cs.get("private_chat"))
            # rendered FOR that chat (the vault's reader rule), as its turn
            # builds it (core/brain.py): `default` and a prompt that is not
            # there are the outfit an ordinary chat may wear
            from core import prompt_vault as _pv
            with _pv.reading(_private):
                _pd = _prompts.get_prompt(_pn)
                if _pn == 'default':
                    _pd = _prompts.default_for(_private, _pd)
                elif not isinstance(_pd, dict):
                    _pd = _prompts.default_for(_private, _prompts.get_prompt('default'))
            prompt_content = (_pd.get("content", "") if isinstance(_pd, dict) else "") or ""
        except Exception:
            prompt_content = ""
    else:
        if _gone_to_a_key(sm, chat):         # it named the chat that happens to be open: a name like any other
            raise HTTPException(status_code=404, detail=f"Chat '{chat}' not found")
        _not_for_a_key_while_private_is_open(sm)
        raw_messages = sm.get_messages_for_display()
        chat_name = sm.get_active_chat_name()
        try:
            chat_private = bool((sm.get_chat_settings() or {}).get("private_chat"))
        except Exception:
            chat_private = True
        # the prompt its next turn builds (core/brain.py), for the context meter
        try:
            from core.brain import open_brain
            prompt_content = open_brain(system.llm_chat).system_prompt or ""
        except Exception:
            prompt_content = ""
    display_messages = format_messages_for_display(raw_messages)

    # Display rows already fold `thinking` INTO content (history.py
    # _reconstruct_thinking_content); adding it again double-counted every
    # reasoning turn and pinned the context bar (broadsword M-L8 / H17).
    history_tokens = sum(
        count_message_tokens(m.get("content", ""), include_images=False)
        for m in raw_messages
    )

    try:
        prompt_tokens = count_tokens(prompt_content) if prompt_content else 0
    except Exception:
        prompt_tokens = 0

    total_used = history_tokens + prompt_tokens
    from core.chat import budget        # what was really sent last, once a turn has run (the one meter)
    out = {
        "messages": display_messages,
        "chat_name": chat_name,
        "context": budget.meter(chat_name, total_used),
        # The page draws a remote picture (`![](https://…)`) only where this is False:
        # drawn in a private chat, the browser itself sends the address, and the chat's
        # words with it (interfaces/web/static/shared/inline-md.js).
        "private": chat_private,
    }
    # F2 latch: unreadable rows were skipped at load — chat is read-only.
    # Absent key = healthy (additive; old frontends unaffected).
    deg = sm.is_chat_degraded(out["chat_name"])
    if deg:
        out["degraded"] = deg
    return out


@router.post("/api/chat")
async def handle_chat(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Non-streaming chat endpoint."""
    check_endpoint_rate(request, 'chat', max_calls=30, window=60)
    # A chat turn is HER action, not the tab's: a tool save inside it must
    # repaint every palace view, this tab's included (origin belt, D4-B1).
    session_origin.set(None)

    data = await request.json()
    if not data or 'text' not in data:
        raise HTTPException(status_code=400, detail="No text provided")

    system.web_active_inc()
    try:
        response = await asyncio.to_thread(system.process_llm_query, data['text'], True, keep_notices=True)   # read below
    finally:
        system.web_active_dec()
    # Drain any UX notices the chat run wanted to surface (dangling toolset,
    # empty-content fallback). Notices are transient — read + clear so they
    # don't bleed into the next turn.
    notices = system.llm_chat.pending_notices
    system.llm_chat.pending_notices = []
    payload = {"response": response}
    if notices:
        payload["notices"] = notices
    return payload


PRIVATE_DRAFT_MSG = ("That message was written in a private chat, so it was not sent "
                     "here. Send it from that chat.")


def _private_draft_elsewhere(sm, draft_chat, target) -> bool:
    """Was a draft written in the private chat `draft_chat` sent into a
    different, PUBLIC chat? `target`: the chat named on the send, None = the
    active one. Private to private passes (the private picker moves a draft
    between private chats)."""
    try:
        active = sm.get_active_chat_name() or ''
        dest = target or active
        if not dest or draft_chat == dest:
            return False
        if sm.is_chat_hidden(draft_chat):
            came_private = True
        elif not sm.chat_exists(draft_chat):
            return False                      # a deleted chat's draft is just a draft
        else:
            s = sm.get_chat_settings() if draft_chat == active else sm.read_chat_settings(draft_chat)
            came_private = s is None or bool(s.get('private_chat'))
        if not came_private:
            return False
        d = sm.get_chat_settings() if dest == active else sm.read_chat_settings(dest)
        return not bool((d or {}).get('private_chat'))
    except Exception as e:
        logger.warning(f"[CHAT-STREAM] draft origin check failed (letting the send's own gates decide): {e}")
        return False


@router.post("/api/chat/stream")
async def handle_chat_stream(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Streaming chat endpoint (SSE)."""
    check_endpoint_rate(request, 'chat', max_calls=30, window=60)
    session_origin.set(None)   # her action, not the tab's (D4-B1)

    data = await request.json()
    if not data or 'text' not in data:
        raise HTTPException(status_code=400, detail="No text provided")

    logger.info(f"[CHAT-STREAM] Request received at {time.time():.3f}")

    prefill = data.get('prefill')
    skip_user_message = data.get('skip_user_message', False)
    # In-place Continue: the assistant turn's timestamp. The engine resumes
    # the chat's last reply from its own row (no user row, row edited on
    # success, untouched on Stop). prefill/skip_user_message stay as the
    # raw external-prefill lane.
    continue_from = str(data.get('continue_from') or '').strip() or None
    images = data.get('images', [])
    files = data.get('files', [])

    # F1 (2026-09-08): a turn addressed BY NAME — a room's rail bound to its
    # session. Absent = the active chat (unchanged). The name must be a
    # reachable chat: sealed or missing refuses HERE, never falls through
    # to whatever happens to be active.
    chat = str(data.get('chat') or '').strip() or None
    if not chat:
        # no name: the open chat. Its name rode the refusal ("There is no chat named ...") and the
        # ticket events to a key that never named it
        _not_for_a_key_while_private_is_open(system.llm_chat.session_manager)
    if chat:
        _sm = system.llm_chat.session_manager
        if _gone_to_a_key(_sm, chat):
            return JSONResponse({"error": f"Chat '{chat}' not found."}, status_code=404)
        if _sm.is_chat_hidden(chat):
            return JSONResponse({"error": f"Chat '{chat}' is sealed in a locked vault."},
                                status_code=409)
        if _sm.read_chat_settings(chat) is None:
            return JSONResponse({"error": f"Chat '{chat}' not found."}, status_code=404)

    # The composer says which chat its words were written in. Written in a
    # private chat and sent into a public one is refused: the vault locked
    # under a draft, the tab was moved to a public chat, and Enter sent the
    # private words there, cloud-eligible (isolation hunt C6, 2026-11-23).
    # A sealed chat counts as private; so does one that cannot be read.
    draft_chat = str(data.get('draft_chat') or '').strip() or None
    if draft_chat and _private_draft_elsewhere(system.llm_chat.session_manager, draft_chat, chat):
        logger.warning("[CHAT-STREAM] refused: a private chat's draft sent into a public chat")
        return JSONResponse({"error": PRIVATE_DRAFT_MSG, "code": "private_draft"}, status_code=409)

    # Inbox (2026-10-06, wave I-2): a typed turn WAITS ITS TURN instead of
    # being refused. The response opens at once; if the chat is busy its first
    # event is `queued` (ticket, position) and the turn's events follow when
    # the chat's inbox reaches it - typed, satellite, agent and MCP turns all
    # stand in the same line (core/chat/inbox.py). The turn itself is
    # server-owned (Turn, record tmp/server-owned-turns-plan.md), started by
    # the inbox's drainer under THIS request's context, exclusive like any
    # typed turn: a second send no longer interleaves rows into a live turn
    # (2026-08-29) and no longer bounces with a 409 either.
    from core.chat import inbox
    from core.chat.turn import Turn
    from core.chat.chat import ChatBusy
    import concurrent.futures as _cf
    import threading as _threading
    started = _cf.Future()
    chat_key = str(chat or (system.llm_chat.session_manager.get_active_chat_name() or '') or '')
    text_in, prefill_in, skip_in = data['text'], prefill, skip_user_message
    images_in, files_in, cont_in = images, files, continue_from
    payload = {'text': text_in, 'images': images or [], 'files': files or [], 'started': started}
    # The socket and the turn's head viewer (2026-10-08, second scout wave):
    # a send that has to WAIT does not hold its socket open while it waits -
    # every waiting send held an HTTP/1.1 connection, and six of them (two
    # tabs' event buses + a live turn + three queued sends) hit the browser's
    # per-host cap: Stop and × stalled, a seventh send never left. The
    # response says `queued` and CLOSES; the tab follows its ticket when the
    # bus says the turn started. So the head viewer (audio=True, the one that
    # hears her) is attached only while this socket is still here to read
    # it - `sock` decides that under one lock, in whichever order the drainer
    # and the response reach it.
    sock = {'waiting': True, 'taken': False}
    sock_lock = _threading.Lock()

    def _body(others=()):
        # `others`: typed turns that stood in line behind this one and fold
        # into it - three thoughts typed while she talked become ONE turn, one
        # user row, one reply (Krem 2026-10-06). Their responses hear `merged`.
        # ChatBusy here means a turn won the race: the inbox puts us back at
        # the head and tries again when the chat frees up.
        texts = [text_in] + [str((o.payload or {}).get('text') or '') for o in others]
        text_all = '\n\n'.join(t for t in texts if t.strip()) or text_in
        images_all = list(images_in or [])
        files_all = list(files_in or [])
        for o in others:
            images_all += list((o.payload or {}).get('images') or [])
            files_all += list((o.payload or {}).get('files') or [])
        # ALWAYS by name, the chat this item was queued on (chat_key = the chat
        # the user was in when they sent). This body runs later, on the drainer,
        # and the active pointer may have moved meanwhile (another tab, the
        # phone, a switch while an agent report held the chat) - an unpinned
        # begin_stream() here ran the words typed in chat A inside chat B, and
        # a private chat's words on B's cloud model (three scouts, 2026-10-07).
        # operator=True keeps today's path when the chat is still the active
        # one (pointer-bound) and pins it only once the pointer has moved.
        if chat_key:
            stream, sid, active_chat = system.llm_chat.begin_stream(
                chat_name=chat_key, exclusive=True, operator=True)
        else:
            stream, sid, active_chat = system.llm_chat.begin_stream(exclusive=True)
        stream.operator_lane = True   # a human typed this (private gate + vault touch ride)
        system.web_active_inc()

        # Release exactly once (end_stream is idempotent; web_active_dec is a
        # counter). Fires from the runner thread when the TURN ends — never when
        # a viewer leaves. Server-owned turns, 2026-09-15.
        _rel_lock = _threading.Lock()
        _released = [False]

        def _release():
            with _rel_lock:
                if _released[0]:
                    return
                _released[0] = True
            system.llm_chat.end_stream(sid, active_chat)
            system.web_active_dec()
            for t in [ticket_box.get('ticket')] + [o.ticket for o in others]:
                _ticket_note(t, ended=time.monotonic(), item=None)

        try:
            gen = stream.chat_stream(text_all, prefill=prefill_in, skip_user_message=skip_in,
                                     images=images_all or None, files=files_all or None, continue_from=cont_in)
            turn = Turn(stream, gen, on_end=_release, label=f"web:{active_chat}")
            with sock_lock:
                # BEFORE start: a fast engine must not outrun its first viewer.
                # No socket waiting → no head viewer: the owner tab attaches by
                # ticket (audio and all) and nothing fills a queue nobody reads.
                viewer = turn.attach(audio=True) if sock['waiting'] else None
                sock['taken'] = viewer is not None
            turn.start()
            if viewer is None:
                turn.mute_unless_heard(LISTEN_GRACE_S)   # a locked phone: she writes, nobody hears - don't synthesize for the wall
        except Exception as e:
            _release()
            started.set_exception(e)
            for o in others:
                (o.payload or {}).get('started', _cf.Future()).set_exception(e)
            raise
        for t in [ticket_box.get('ticket')] + [o.ticket for o in others]:
            _ticket_note(t, chat=chat_key, turn=turn, item=None)
        started.set_result((turn, viewer))
        for o in others:
            (o.payload or {}).get('started', _cf.Future()).set_result(('merged', turn))
        # The bus tells the tabs whose sockets have closed: the owner follows
        # its ticket (only when no socket took the head viewer - a socket that
        # did is already streaming it), a folded sender's bubble goes solid.
        # Tickets only - never a chat name on a wire every tab hears (privacy
        # scout, 2026-10-07).
        if viewer is None:
            _ticket_event(ticket_box.get('ticket'), 'started')
        for o in others:
            _ticket_event(o.ticket, 'merged')
        # The inbox's one-runner rule: hold the lane until her WORDS end, not her
        # voice. Past llm_done this stream is an audio tail begin_stream already
        # counts as free and preempts (the browser cuts over on the next turn's
        # first tts_stream_start); the registration itself (_release) still goes
        # when the turn ends. Nothing in line: the tail plays out untouched.
        # A tool that will not return after a Stop: begin_stream counts the
        # chat free again after CANCEL_GRACE_S (LLMChat._live), but this wait
        # had no end, so the lane's one runner sat here and every later turn in
        # the chat stayed "queued" (hunt, pass 3). The same rule ends the wait.
        while not turn.llm_done.wait(1.0):
            if not system.llm_chat._live(stream):
                logger.warning("[CHAT] a stopped turn is still inside a tool: its chat's line moves on without it")
                break
        return None

    ticket_box = {}
    # fold_key 'web': typed turns standing together fold (people with people,
    # never with a satellite's question or a machine's report)
    item = inbox.Item(run=_body, run_folded=_body, fold_key='web' if not (cont_in or prefill_in or skip_in) else '',
                      source='web', lane='now', payload=payload)
    ticket_box['ticket'] = item.ticket
    item.on_drop = lambda why: _ticket_dropped(item.ticket, why, kept=item.drop_kind == 'kept')    # × on the bubble, a sealed chat, a restart
    _ticket_note(item.ticket, chat=chat_key, item=item, started=started)
    try:
        inbox.put(chat_key, item)
    except inbox.InboxRefused as e:
        logger.info(f"[CHAT-STREAM] inbox refused a typed turn: {e}")
        _ticket_note(item.ticket, ended=time.monotonic(), item=None)
        return JSONResponse({"error": str(e)}, status_code=409)
    return _turn_response(item, started, chat_key, sock, sock_lock)


# ─── tickets: a typed turn's identity across a dropped socket ────────────────
# Krem's phone: the screen locks, Brave drops the SSE, the turn (or the item
# still waiting in the inbox) lives on. The tab reattaches BY TICKET - by chat
# it attached to whatever turn was live on the chat, another one's as often as
# not once the inbox started turns back to back (race scout, 2026-10-07).
import threading as _tl
# A ticket is its sender's (v3 rung 4): eight hex characters, and the queue
# listing shows every waiting one, so knowing a ticket proved nothing about
# whose turn it was. The person is stamped once, by the request that made the
# ticket, and a lookup by anyone else finds nothing.
_TICKETS = {}                     # ticket -> {'person', 'chat', 'item', 'started', 'turn', 'ended'}
_TICKETS_LOCK = _tl.Lock()
TICKET_KEEP_S = 180.0             # a finished ticket answers 'finished' this long, then is forgotten
START_WAIT_S = 0.25               # a send's socket waits this long for its turn to start before it says `queued` and closes
LISTEN_GRACE_S = 4.0              # a turn started with no socket: how long she waits for a listener before muting her voice
KEEPALIVE_S = 15.0                # a live wire proves itself this often through a silent tool call (the tab's stall watchdog is 45 s)


def _ticket_note(ticket, **fields):
    if not ticket:
        return
    now = time.monotonic()
    with _TICKETS_LOCK:
        for t, e in list(_TICKETS.items()):
            if e.get('ended') is not None and now - e['ended'] > TICKET_KEEP_S:
                _TICKETS.pop(t, None)
        e = _TICKETS.get(ticket)
        if e is None:
            e = _TICKETS[ticket] = {'person': acting.person(), 'chat': '', 'item': None, 'started': None,
                                    'turn': None, 'ended': None}
        e.update(fields)


def forget_private_tickets(private) -> int:
    """The vault locked (prompt_vault.lock). A finished turn's ticket keeps its
    replay ring (the reply, tool arguments and results) for TICKET_KEEP_S so a
    tab can reattach: a private chat's is let go now. The attach route already
    answers "sealed" for it; this is the plain copy in memory. `private(chat)`
    says which chats. Returns how many tickets were emptied."""
    n = 0
    with _TICKETS_LOCK:
        for e in _TICKETS.values():
            if (e.get('turn') is not None or e.get('item') is not None) and e.get('chat') and private(e['chat']):
                e['turn'] = e['item'] = None
                if e.get('ended') is None:
                    e['ended'] = time.monotonic()
                n += 1
    return n


def _ticket_lookup(ticket):
    """The ticket's note, for the person whose send it was; None for anyone else."""
    mine = acting.person()
    with _TICKETS_LOCK:
        e = _TICKETS.get(ticket)
        return dict(e) if e and e.get('person') == mine else None


def _ticket_event(ticket, state, reason=''):
    """`inbox_ticket` on the event bus: a send whose socket closed on `queued`
    learns its fate here - started (follow it), merged (the bubble goes solid),
    dropped (the text goes back in the box). Ephemeral, ticket only."""
    if not ticket:
        return
    try:
        with _TICKETS_LOCK:                      # whose send it was: a drop comes from the drainer, or a restart
            mine = (_TICKETS.get(ticket) or {}).get('person')
        publish('inbox_ticket', {'ticket': ticket, 'state': state, 'reason': reason}, ephemeral=True,
                owner=mine or acting.person())
    except Exception as e:
        logger.debug(f"[CHAT-STREAM] inbox_ticket not published: {e}")


def _ticket_dropped(ticket, why, kept=False):
    # A dropped item never ran: close its note (the payload - text, pasted
    # images - must not sit in memory for the process lifetime) and tell the tab.
    # kept: the vault locked and the line was written into its private chat,
    # unanswered (inbox.keep_private_lines): the tab must NOT put the words back.
    _ticket_note(ticket, ended=time.monotonic(), item=None)
    _ticket_event(ticket, 'kept' if kept else 'dropped', why)


def _sse_line(event):
    """One wire line per engine event — the SAME shapes the route always sent
    (the browser reader and the route tests hold them); `seq` rides every line
    so a viewer can reattach `since` it."""
    t = event.get("type")
    if t == "final":
        return None         # terminal blob for blocking consumers; SSE clients streamed it
    if t == "turn_end":
        if event.get("error"):
            out = {"error": event["error"]}
        elif event.get("cancelled"):
            out = {"cancelled": True}
        else:
            out = {"done": True, "ephemeral": bool(event.get("ephemeral"))}
    elif t == "stream_started":
        out = {"type": "stream_started"}
    elif t == "iteration_start":
        out = {"type": "iteration_start", "iteration": event.get("iteration", 1)}
    elif t == "content":
        out = {"type": "content", "text": event.get("text", "")}
    elif t == "tool_pending":
        out = {"type": "tool_pending", "name": event.get("name"), "index": event.get("index", 0)}
    elif t == "tool_start":
        out = {"type": "tool_start", "id": event.get("id"), "name": event.get("name"), "args": event.get("args", {})}
    elif t == "tool_end":
        out = {"type": "tool_end", "id": event.get("id"), "name": event.get("name"),
               "result": event.get("result", ""), "error": event.get("error", False)}
        if event.get("stage"):
            out["stage"] = event["stage"]                # open_stage payloads (core/ui_markers.stage_cards)
    elif t == "reload":
        out = {"type": "reload"}
    elif t == "notice":
        out = {"type": "notice", "message": event.get("message", ""), "severity": event.get("severity", "warning")}
    else:
        out = dict(event)   # llm_done, tts_*, resync, anything new — as-is
    if event.get("seq") is not None:
        out["seq"] = event["seq"]
    return f"data: {json.dumps(out)}\n\n"


def _turn_response(item, started, chat_key, sock, sock_lock):
    """SSE body for a typed turn: the turn's `ticket` first (its identity if
    this socket dies), then either the turn's events over its head viewer
    (it started within a breath) or ONE `queued` event (position, so the bubble
    can pulse and carry a ×) and the body CLOSES - the tab follows its ticket
    through the bus (`inbox_ticket`) and /api/chat/attach. A send dropped or
    folded within the breath hears `queued_dropped` / `merged` here; later,
    from the bus. No socket is held while a turn waits (2026-10-08)."""
    from core.chat import inbox

    def generate():
        turn = viewer = None
        try:
            yield f"data: {json.dumps({'type': 'ticket', 'ticket': item.ticket, 'chat': chat_key})}\n\n"
            deadline = time.monotonic() + START_WAIT_S
            while not started.done() and not item.reply.done() and time.monotonic() < deadline:
                time.sleep(0.02)
            with sock_lock:
                taken = sock['taken']
                if not taken:
                    sock['waiting'] = False      # from here the drainer attaches no head viewer for us
            if not taken:
                if item.reply.done() and not started.done():
                    # dropped before it ran: say why, and the browser puts the text back
                    why = 'dropped'
                    try:
                        item.reply.result(timeout=0)
                    except Exception as e:
                        why = str(e)
                    yield f"data: {json.dumps({'type': 'queued_dropped', 'reason': why, 'kept': item.drop_kind == 'kept'})}\n\n"
                    return
                if started.done():
                    # the drainer ran us in the gap with no socket waiting (folded, or
                    # started just past the breath): the bus already said so - follow it
                    try:
                        turn, _ = started.result()
                    except Exception as e:
                        yield f"data: {json.dumps({'error': str(e) or type(e).__name__})}\n\n"
                        return
                    if turn == 'merged':
                        yield f"data: {json.dumps({'type': 'merged'})}\n\n"
                        turn = None
                        return
                    turn = None
                yield f"data: {json.dumps({'type': 'queued', 'ticket': item.ticket, 'chat': chat_key, 'position': inbox.position(chat_key, item.ticket)})}\n\n"
                return
            try:
                turn, viewer = started.result()     # taken: the drainer is setting this right now
            except Exception as e:
                yield f"data: {json.dumps({'error': str(e) or type(e).__name__})}\n\n"
                return
            if turn == 'merged':
                # folded into the turn ahead of it: that response streams the reply
                yield f"data: {json.dumps({'type': 'merged'})}\n\n"
                turn = viewer = None
                return
            for event in viewer.events(KEEPALIVE_S):
                if event is None:
                    yield ": keepalive\n\n"
                    continue
                line = _sse_line(event)
                if line:
                    yield line
            if viewer.dropped:
                logger.warning(f"[CHAT-STREAM] viewer of {turn.label} dropped (too far behind) — the browser reattaches")
        finally:
            if turn is not None and viewer is not None:
                turn.detach(viewer)

    return StreamingResponse(
        generate(),
        media_type='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'X-Accel-Buffering': 'no'
        }
    )


@router.get("/api/chat/queue")
async def handle_queue_peek(chat: str = None, _=Depends(require_login), system=Depends(get_system)):
    """What waits in a chat's inbox: ids, sources, lanes, ages - never text
    (the chip by the input). A hidden chat answers like an empty one."""
    from core.chat import inbox
    sm = system.llm_chat.session_manager
    if not str(chat or '').strip():
        _not_for_a_key_while_private_is_open(sm)         # no name given: the open chat's, and its name rode the answer
    name = str(chat or '').strip() or (sm.get_active_chat_name() or '')
    try:
        if not name or sm.is_chat_hidden(name) is True:
            return {"chat": name, "items": []}
    except Exception:
        return {"chat": name, "items": []}
    return {"chat": name, "items": inbox.peek(name)}


@router.post("/api/chat/queue/drop")
async def handle_queue_drop(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Take a waiting typed turn out of the chat's inbox (the × on a queued
    bubble). {ticket, chat?}. The turn that is already live is Stop's job."""
    from core.chat import inbox
    data = await request.json() or {}
    ticket = str(data.get('ticket') or '').strip()
    chat = str(data.get('chat') or '').strip() or (system.llm_chat.session_manager.get_active_chat_name() or '')
    if not ticket:
        raise HTTPException(status_code=400, detail="ticket required")
    return {"dropped": inbox.drop(chat, ticket, 'removed from the queue')}


def _viewer_response(turn, viewer, first=None):
    """SSE body over one viewer. Its finally only detaches — the turn goes on.
    `first`: a line before the ring (`attached`: whether this viewer hears)."""
    def generate():
        try:
            if first:
                yield f"data: {json.dumps(first)}\n\n"
            for event in viewer.events(KEEPALIVE_S):
                if event is None:
                    yield ": keepalive\n\n"
                    continue
                line = _sse_line(event)
                if line:
                    yield line
            if viewer.dropped:
                logger.warning(f"[CHAT-STREAM] viewer of {turn.label} dropped (too far behind) — the browser reattaches")
        finally:
            turn.detach(viewer)

    return StreamingResponse(
        generate(),
        media_type='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'X-Accel-Buffering': 'no'
        }
    )


def _stuck_sealed(sm, chat) -> bool:
    """Is `chat` the open chat, private, with the vault locked (a reply that
    would not stop still holds it)? Its reply so far sits decrypted in the
    turn's ring: not replayed to a tab. Only THAT chat: a turn on any other
    chat is followed as ever (Blue hunt, the P2 re-check)."""
    try:
        return bool(chat) and chat == sm.get_active_chat_name() and sm.pointer_sealed() is True
    except Exception:
        return True


@router.post("/api/chat/attach")
async def handle_chat_attach(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Reattach a viewer to the live turn on a chat (server-owned turns).

    {chat?: name, since?: seq}. Replays the turn's ring exact-once after
    `since`, then follows live on the same wire format as /api/chat/stream —
    text only: audio is never replayed (the tab heard nothing while away; the
    browser speaks the finished reply once). 204 = no live turn on that chat
    (it ended while the tab was away — refresh history)."""
    data = await request.json() or {}
    chat = str(data.get('chat') or '').strip() or None
    try:
        since = int(data['since']) if data.get('since') is not None else None
    except (TypeError, ValueError):
        since = None
    _sm = system.llm_chat.session_manager
    ticket = str(data.get('ticket') or '').strip()
    if ticket:
        # BY TICKET (2026-10-07): the tab's own turn, whatever else runs on the chat
        e = _ticket_lookup(ticket)
        if e is None:
            return JSONResponse({"error": "That message is not known here any more (a restart, or long ago)."}, status_code=404)
        if _gone_to_a_key(_sm, e.get('chat')):
            # the ticket of a private chat's message, held by an API key: as a ticket nobody knows
            return JSONResponse({"error": "That message is not known here any more (a restart, or long ago)."}, status_code=404)
        if e.get('chat') and (_sm.is_chat_hidden(e['chat']) or _stuck_sealed(_sm, e['chat'])):
            return JSONResponse({"error": "That chat is sealed in a locked vault."}, status_code=409)
        if e.get('chat') and kept_from_token(request, e['chat']):
            # the request names a ticket, not a chat, so the token gate saw nothing to refuse:
            # a key could follow a private chat's reply live by its ticket (hunt, v3 rung 4)
            return JSONResponse({"error": "That message is in a private chat, which an API token is never shown."},
                                status_code=403)
        if e.get('chat') and _sm.read_chat_settings(e['chat']) is None:
            return Response(status_code=204)              # the chat is gone; so is anything to replay
        turn = e.get('turn')
        if turn is not None:
            # Live, or just finished: the ring replays what this tab missed,
            # exact-once. `audio`: the OWNER following its own turn asks to
            # hear it (2026-10-08) - granted only while nothing has been
            # spoken yet; past that the tab speaks the finished reply once
            # instead of hearing a tail with no head. `attached` says which.
            want_audio = bool(data.get('audio')) and not turn.done.is_set()
            hears = want_audio and not turn.audio_started
            logger.info(f"[CHAT-ATTACH] viewer rejoining its turn {ticket} since seq {since}{' (hears)' if hears else ''}")
            return _viewer_response(turn, turn.attach(since=since, audio=hears),
                                    first={'type': 'attached', 'audio': hears, 'seq': turn.seq})
        item = e.get('item')
        if item is not None and not item.reply.done():
            # still in line: no socket is held for a waiting turn (the tab
            # follows the bus; this answer is its check-in)
            from core.chat import inbox
            return JSONResponse({"state": "queued", "position": inbox.position(e.get('chat'), ticket)}, status_code=202)
        return Response(status_code=204)                  # it ran (or was dropped) while the tab was away
    if chat:
        if _gone_to_a_key(_sm, chat):
            return JSONResponse({"error": f"Chat '{chat}' not found."}, status_code=404)
        if _sm.is_chat_hidden(chat):
            return JSONResponse({"error": f"Chat '{chat}' is sealed in a locked vault."}, status_code=409)
        if _sm.read_chat_settings(chat) is None:
            return JSONResponse({"error": f"Chat '{chat}' not found."}, status_code=404)
    else:
        # no name, no ticket: the open chat's live turn, replayed from the Turn's own ring (reply
        # text, tool arguments and results), which the store's wall never sees
        _not_for_a_key_while_private_is_open(_sm)
        chat = _sm.get_active_chat_name()
    if _stuck_sealed(_sm, chat):
        return JSONResponse({"error": "That chat is sealed in a locked vault."}, status_code=409)
    turn = system.llm_chat.live_turn(chat)
    if turn is None:
        return Response(status_code=204)
    logger.info(f"[CHAT-ATTACH] viewer rejoining '{chat}' since seq {since}")
    return _viewer_response(turn, turn.attach(since=since, audio=False))


@router.post("/api/cancel")
async def handle_cancel(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Cancel ongoing streaming generation.

    Optional `chat` query param scopes the cancel to that chat's active
    streams (every tab concurrently on the chat gets cancelled together).
    Without the param, every active stream is flagged. H4/H5 2026-04-22.
    """
    try:
        requested_chat = request.query_params.get('chat')
        # Surface isolation (2026-07-05): a live phone call's chat may be the one
        # the operator is viewing — web cancel must never kill the caller's turn.
        # Scoped: no-op on a call-owned chat. Unscoped: flag everything EXCEPT them.
        try:
            _mgr = getattr(system, "_conversation_manager", None)
            _ext = _mgr.external_chats() if _mgr else set()
        except Exception:
            _ext = set()
        if requested_chat and requested_chat in _ext:
            logger.info(f"CANCEL: no-op — '{requested_chat}' belongs to a live phone call")
            return {"status": "no-op",
                    "message": "That chat belongs to a live phone call — web cancel won't touch it."}
        # a chat room: its seat speaks on HER OWN chat's stream (core/rooms.py, 2026-10-12),
        # so the room's Stop is the one that reaches her - the round ends, her line is dropped
        try:
            from core import rooms
            if requested_chat and rooms.is_room(requested_chat):
                st = rooms.stop(requested_chat)
                logger.info(f"CANCEL: room '{requested_chat}' stopped")
                return {"status": "cancelled", "message": f"The room '{requested_chat}' was stopped.", "room": st}
        except Exception as e:
            logger.warning(f"CANCEL: room stop for '{requested_chat}' failed: {e}")
        if not requested_chat and token_caller(request):
            # an API token's "stop everything" is everything it is shown: a
            # private chat's reply (a room seat, a task, a call) is not its to end
            _ext = set(_ext) | {c for c in system.llm_chat.streaming_chats() if kept_from_token(request, c)}
        count = system.llm_chat.cancel_streams(chat_name=requested_chat,
                                               exclude_chats=(None if requested_chat else _ext))
        if count == 0:
            if requested_chat:
                logger.info(f"CANCEL: no-op — no active stream for chat '{requested_chat}'")
                return {
                    "status": "no-op",
                    "message": f"No stream active for chat '{requested_chat}'.",
                }
            logger.info("CANCEL: no-op — no active streams")
            return {"status": "no-op", "message": "No active streams."}
        scope = f"chat '{requested_chat}'" if requested_chat else "all chats"
        logger.info(f"CANCEL: Flagged {count} stream(s) in {scope}")
        return {
            "status": "success",
            "message": f"Cancellation requested ({count} stream{'s' if count != 1 else ''} flagged).",
            "cancelled": count,
        }
    except Exception as e:
        raise server_error("stop the reply", e)


@router.get("/api/events")
async def event_stream(request: Request, _=Depends(require_login)):
    """SSE endpoint for real-time event streaming (async — no threadpool thread consumed).
    A stream carries what is published while it is open; nothing earlier is
    kept to replay (a `?replay=` on the address is ignored)."""
    from core.event_bus import get_event_bus

    # The login check runs once, when the stream opens. A session left open on
    # another device kept receiving every event (chat text, tool results) for as
    # long as its connection lived, after a password change that was meant to
    # end it. The stream carries the stamp its cookie was minted under and ends
    # when the password no longer matches. It asks at most every 5 s and at
    # least at every keepalive (15 s), so the stream outlives the change by
    # about 20 s at the longest. A token's stream has no stamp; it gets the
    # private-chat wall instead (core/auth.token_may_see).
    token = token_caller(request)
    stamp = None if token else request.session.get('pw')
    key_id = (getattr(getattr(request, 'state', None), 'token', None) or {}).get('id') if token else None
    # Whose stream this is, taken here: the login check set who is acting for
    # this request, and the generator below runs on after the route returned.
    # The stream carries that person's events and the house's, never another
    # person's (core/event_bus.is_for). This door is the ONLY place events are
    # filtered by owner: the listeners inside the server see them all.
    me = acting.person()

    async def generate():
        from core.setup import get_password_hash
        from core.event_bus import is_for
        bus = get_event_bus()
        checked = time.monotonic()
        async for event in bus.async_subscribe(person=me):
            if stamp and time.monotonic() - checked >= 5:
                checked = time.monotonic()
                if (get_password_hash() or '')[:29] != stamp:
                    return
            if key_id and time.monotonic() - checked >= 5:
                # the same for a key: revoked, its stream ends (it kept flowing until the client hung up)
                checked = time.monotonic()
                from core.api_tokens import api_tokens
                if api_tokens.get(key_id) is None:
                    return
            if not is_for(event, me):
                continue
            if token and not token_may_see(event, me):
                continue
            # default=str: one publisher passing a datetime/Path/set must
            # not tear down the SSE channel — hunt 2026-09-04 S2-03.
            yield f"data: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        generate(),
        media_type='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'X-Accel-Buffering': 'no'
        }
    )


@router.get("/api/status")
async def get_unified_status(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Unified status endpoint - single call for all UI state needs."""
    _not_for_a_key_while_private_is_open(system.llm_chat.session_manager)     # the open chat's name, its spice line, its context meter
    try:
        from core.chat.history import count_tokens, count_message_tokens

        chat_settings = system.llm_chat.session_manager.get_chat_settings()
        if system.llm_chat.session_manager.pointer_sealed():
            # locked, and a turn that would not stop still holds the pointer on
            # a private chat: its settings (Custom Context among them) are not
            # served. The flag stays, so the page knows where it stands.
            chat_settings = {'private_chat': True}

        chat_settings = _backfill_persona_visuals(chat_settings)

        # The brain this chat's next turn builds (core/brain.py): its prompt
        # and its tools. The page is shown THAT, not a name and pieces kept
        # beside it in the process. (A pointer still sealed on a private chat:
        # nothing of that chat's is built, as none of its settings are served.)
        from core import brain
        if chat_settings.get('private_chat') and system.llm_chat.session_manager.pointer_sealed():
            _built = brain.build_brain(system.llm_chat.function_manager, {'private_chat': True, 'toolset': 'none'})
        else:
            _built = brain.open_brain(system.llm_chat)
        _prompt = brain.prompt_shown(_built)
        # Piece names of a vault preset the open PRIVATE chat wears ride this
        # while unlocked — accepted (the unlocked world is open by design;
        # /api/prompts lists them too). An ordinary chat's build holds none.
        prompt_state = _prompt["components"]
        prompt_name = _prompt["name"]
        prompt_char_count = _prompt["char_count"]
        prompt_privacy_required = _prompt["privacy_required"] and not chat_settings.get('private_chat', False)
        is_assembled = _prompt["mode"] == 'assembled'

        from core import prompt_vault
        vault_state = prompt_vault.vault_status()

        toolset_info = brain.tools_shown(system.llm_chat.function_manager, _built)
        function_names = toolset_info["enabled_functions"]
        has_cloud_tools = toolset_info["has_network_tools"]

        spice_enabled = chat_settings.get('spice_enabled', True)
        # the open chat's own line and the one after it (core/chat/turn_spice.py); '' before its first turn
        from core.chat import turn_spice
        _spice = turn_spice.shown(system.llm_chat.session_manager.get_active_chat_name(), chat_settings)
        current_spice, next_spice = _spice['spice'], _spice['next']

        tts_playing = getattr(system.tts, '_is_playing', False)
        active_chat = system.llm_chat.get_active_chat()
        # H4 2026-04-22: was `streaming_chat.is_streaming` singleton read;
        # now aggregates across per-request streams.
        is_streaming = system.llm_chat.any_streaming() if hasattr(system.llm_chat, 'any_streaming') else False

        raw_messages = system.llm_chat.session_manager.get_messages()
        if system.llm_chat.session_manager.pointer_sealed():
            raw_messages = []       # locked with the pointer still on a private chat: not its size either
        message_count = len(raw_messages)
        # Thinking is not sent to the model (history.get_messages_for_llm), so
        # it doesn't count - /api/history agreed already; this route added it.
        history_tokens = sum(
            count_message_tokens(m.get("content", ""), include_images=False)
            for m in raw_messages
        )

        try:
            prompt_content = _built.system_prompt or ""
            prompt_tokens = count_tokens(prompt_content) if prompt_content else 0
        except Exception:
            prompt_tokens = 0

        total_used = history_tokens + prompt_tokens
        from core.chat import budget
        context = budget.meter(active_chat, total_used)

        user_tools = list(function_names)

        return {
            "prompt_name": prompt_name,
            "prompt_char_count": prompt_char_count,
            "prompt_privacy_required": prompt_privacy_required,
            "vault": vault_state,
            "prompt": prompt_state,
            "toolset": toolset_info,
            "functions": user_tools,
            "state_tools": [],
            "has_cloud_tools": has_cloud_tools,
            "tts_enabled": config.TTS_ENABLED,
            "tts_provider": getattr(config, 'TTS_PROVIDER', 'none'),
            "stt_enabled": config.STT_ENABLED,
            "stt_provider": getattr(config, 'STT_PROVIDER', 'none'),
            "stt_ready": not isinstance(system.whisper_client, _NullWhisperClient),
            "stt_why": getattr(system, 'stt_why', None),
            "wakeword_enabled": config.WAKE_WORD_ENABLED,
            "wakeword_ready": not isinstance(system.wake_detector, _NullWakeWordDetector),
            "tts_playing": tts_playing,
            "active_chat": active_chat,
            "is_streaming": is_streaming,
            "message_count": message_count,
            "spice": {
                "current": current_spice,
                "next": next_spice,
                "enabled": spice_enabled,
                "available": is_assembled
            },
            "context": context,
            "chat_settings": chat_settings
        }
    except Exception as e:
        logger.error(f"Error getting unified status: {e}")
        raise HTTPException(status_code=500, detail="Failed to get status")


@router.get("/api/init")
async def get_init_data(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Mega-endpoint for initial page load - combines all plugin init data."""
    _not_for_a_key_while_private_is_open(system.llm_chat.session_manager)      # it names the open chat and what it wears
    try:
        from core.toolsets import toolset_manager
        from core.routes.content import _build_spice_response
        from core.routes.plugins import _get_merged_plugins
        from core.plugin_loader import plugin_loader
        def _get_load_errors():
            try: return plugin_loader.get_load_errors()
            except Exception: return []

        function_manager = system.llm_chat.function_manager
        session_manager = system.llm_chat.session_manager

        # Toolsets data
        toolsets_set = set()
        toolsets_set.update(function_manager.get_available_toolsets())
        toolsets_set.update(toolset_manager.get_toolset_names())
        network_functions = set(function_manager.get_network_functions())
        hidden_functions = function_manager.get_hidden_functions()

        toolsets_list = []
        for ts_name in sorted(toolsets_set):
            if ts_name in ['all', 'none']:
                ts_type = 'builtin'
                func_list = [t['function']['name'] for t in function_manager.all_possible_tools
                             if t['function']['name'] not in hidden_functions] if ts_name == 'all' else []
            elif ts_name in function_manager.function_modules and not toolset_manager.toolset_exists(ts_name):
                ts_type = 'module'
                func_list = [n for n in function_manager.function_modules[ts_name]['available_functions']
                             if n not in hidden_functions]
            elif toolset_manager.toolset_exists(ts_name):
                ts_type = toolset_manager.get_toolset_type(ts_name)
                func_list = toolset_manager.get_toolset_functions(ts_name)
            else:
                ts_type = 'unknown'
                func_list = []

            toolsets_list.append({
                "name": ts_name,
                "function_count": len(func_list),
                "type": ts_type,
                "functions": func_list,
                "emoji": toolset_manager.get_toolset_emoji(ts_name) if toolset_manager.toolset_exists(ts_name) else "",
                "has_network_tools": bool(set(func_list) & network_functions)
            })

        from core import brain
        toolset_info = brain.tools_shown(function_manager, brain.open_brain(system.llm_chat))
        current_toolset = {
            "name": toolset_info["name"],
            "function_count": toolset_info["function_count"],
            "enabled_functions": toolset_info["enabled_functions"],
            "has_network_tools": toolset_info["has_network_tools"]
        }

        # Functions data
        enabled = set(toolset_info["enabled_functions"])
        modules = {}
        for module_name, module_info in function_manager.function_modules.items():
            for tool in module_info['tools']:
                func_name = tool['function']['name']
                if func_name in hidden_functions:
                    continue
                # one group per tool CATEGORY (mirrors /api/functions, 2026-10-08)
                meta = function_manager.tool_meta(func_name) or {}
                key = meta.get('category') or module_info.get('group') or module_name
                slot = modules.setdefault(key, {"functions": [], "count": 0, "emoji": ""})
                slot["functions"].append({
                    "name": func_name,
                    "description": tool['function'].get('description', ''),
                    "enabled": func_name in enabled,
                    "is_network": func_name in network_functions,
                    "writes": bool(meta.get('writes')),
                })
                slot["count"] += 1
                slot["emoji"] = slot["emoji"] or module_info.get('emoji', '')

        # Prompts data — the person's screen: it reads the vault while unlocked
        # (the reader rule, core/prompt_vault.py).
        from core import prompt_packs, prompt_vault as _pv_reader
        with _pv_reader.reading(_pv_reader.person_reads(request)):
            prompt_names = prompts.list_prompts()
            _hidden_prompts = prompts.hidden_prompt_kinds()
            if token_caller(request):       # an API token: no private chat's story costume (its name holds the chat's)
                _hidden_prompts = {n: k for n, k in _hidden_prompts.items() if not prompts.costume_kept(n)}
            pack_sources = prompt_packs.get_sources()
            user_prompt_names = set(prompts.prompt_manager._monoliths) | set(prompts.prompt_manager._scenario_presets)
            prompt_list = []
            for name in prompt_names:
                pdata = prompts.get_prompt(name)
                prompt_list.append({
                    'name': name,
                    'type': pdata.get('type', 'unknown') if isinstance(pdata, dict) else 'monolith',
                    'char_count': len(pdata.get('content', '')) if isinstance(pdata, dict) else len(str(pdata)),
                    'source': pack_sources.get(name) if name not in user_prompt_names else None,
                    'vault': prompts.is_vault_prompt(name)
                })
            from core import brain
            current_prompt_name = brain.prompt_shown(brain.open_brain(system.llm_chat))["name"]      # the open chat's own
            current_prompt_data = prompts.get_prompt(current_prompt_name) if current_prompt_name else None
            if current_prompt_name == 'default':
                # as the open chat's turn wears it (prompts.default_for), not the raw worn outfit
                current_prompt_data = prompts.default_for(
                    bool((system.llm_chat.session_manager.get_chat_settings() or {}).get('private_chat')),
                    current_prompt_data)
            # Visible view — hidden pack scaffolding stays out of UI payloads
            prompt_components = prompts.visible_components()
            prompt_presets = {k: v for k, v in prompts.prompt_manager.scenario_presets.items()
                              if k not in _hidden_prompts}

        # Spices data
        spice_data = _build_spice_response(system)

        # Spice sets data
        from core.spice_sets import spice_set_manager
        spice_sets_list = []
        for name in spice_set_manager.get_set_names():
            ss = spice_set_manager.get_set(name)
            spice_sets_list.append({
                "name": name,
                "categories": ss.get('categories', []),
                "category_count": len(ss.get('categories', [])),
                "emoji": ss.get('emoji', '')
            })
        from core.chat import turn_spice
        current_spice_set = turn_spice.set_name(system.llm_chat.session_manager.get_chat_settings())

        # Vault state + referenced names for the prompts init block
        try:
            from core import prompt_vault
            _vault_state = prompt_vault.vault_status()
            _vault_refs = prompt_vault.refs_names()
        except Exception:
            _vault_state = {"exists": False, "unlocked": False}
            _vault_refs = {}

        # Settings
        avatars_in_chat = getattr(config, 'AVATARS_IN_CHAT', False)
        # The setup wizard's boot gate (views/setup.js, main.js): complete, or the step to resume at
        setup_state = {"complete": bool(getattr(config, 'SETUP_COMPLETE', False)),
                       "step": getattr(config, 'SETUP_STEP', '') or ''}

        # Avatars
        STATIC_DIR = PROJECT_ROOT / "interfaces" / "web" / "static"
        avatar_dir = paths.user('public', 'avatars')
        static_dir = STATIC_DIR / 'users'
        avatars = {}
        for role in ('user', 'assistant'):
            custom = list(avatar_dir.glob(f'{role}.*')) if avatar_dir.exists() else []
            if custom:
                ext = custom[0].suffix
                avatars[role] = f"/user-assets/avatars/{role}{ext}"
            else:
                for ext in ('.webp', '.jpg', '.png'):
                    if (static_dir / f'{role}{ext}').exists():
                        avatars[role] = f"/static/users/{role}{ext}"
                        break
                else:
                    avatars[role] = None

        # Personas data
        from core.personas import persona_manager
        personas_list = persona_manager.get_list()

        # Plugins config (merged: static + user overrides)
        plugins_config = _get_merged_plugins()

        # Scope declarations — frontend uses this to render scope dropdowns dynamically
        # in the chat sidebar, trigger editor, persona editor, etc.
        #
        # After Phase 4: ALL scope declarations come from plugin manifests. The memory
        # plugin contributes memory/goal/knowledge/people (with `plugin: "memory"`).
        # The 5 other plugins (email/bitcoin/gcal/telegram/discord) contribute their
        # own scope each. This loop is now the ONLY source of scope declarations.
        scope_declarations = []
        # list() snapshot: a concurrent rescan() pops from _plugins mid-iteration
        for plugin_name, info in list(plugin_loader._plugins.items()):
            if not info.get("loaded") or not info.get("enabled"):
                continue
            manifest = info.get("manifest", {}) or {}
            for scope_def in manifest.get("capabilities", {}).get("scopes", []):
                # Defensive extraction: a sloppy third-party plugin manifest with
                # missing `key` or `endpoint` must not break /api/init for all users.
                # plugin_loader uses .get() and tolerates missing fields, so a
                # malformed scope makes it into _plugins — we skip it here with a
                # warning log instead of raising KeyError and bricking the sidebar.
                if not isinstance(scope_def, dict):
                    logger.warning(f"Plugin '{plugin_name}' has non-dict scope entry, skipping: {scope_def!r}")
                    continue
                key = scope_def.get("key")
                endpoint = scope_def.get("endpoint")
                if not key or not endpoint:
                    logger.warning(f"Plugin '{plugin_name}' has malformed scope (missing key or endpoint), skipping: {scope_def!r}")
                    continue
                scope_declarations.append({
                    "key": key,
                    "label": scope_def.get("label", key),
                    "plugin": plugin_name,
                    "endpoint": endpoint,
                    "data_key": scope_def.get("data_key", "accounts"),
                    "value_field": scope_def.get("value_field", "name"),
                    "name_field": scope_def.get("name_field", "name"),
                    "label_template": scope_def.get("label_template", "{name}"),
                    "format_js": (f"/plugin-web/{plugin_name}/{scope_def['format_js']}"
                                  if scope_def.get("format_js") else None),
                    "nav_target": scope_def.get("nav_target"),
                })

        # One-time frontend notice for pre-v2.8.4 global-privacy-mode users:
        # the whitelist system was removed and the old key is orphaned — without
        # this the privacy downgrade is silent (bug hunt 2026-07-15 #8, fork 1A).
        privacy_v2_notice = False
        try:
            _user_settings_path = paths.user('settings.json')
            if _user_settings_path.exists():
                _uset = json.loads(_user_settings_path.read_text(encoding='utf-8'))
                # The file is nested by category — a pre-v2.8.4 orphan lives
                # under 'privacy', not at root (root check kept for safety).
                privacy_v2_notice = bool(
                    _uset.get('START_IN_PRIVACY_MODE')
                    or (_uset.get('privacy') or {}).get('START_IN_PRIVACY_MODE'))
        except Exception:
            pass

        return {
            "privacy_v2_notice": privacy_v2_notice,
            "toolsets": {
                "list": toolsets_list,
                "current": current_toolset
            },
            "functions": {
                "modules": modules
            },
            "prompts": {
                "list": prompt_list,
                "current_name": current_prompt_name,
                "current": current_prompt_data,
                "components": prompt_components,
                "presets": prompt_presets,
                # Referenced vault names ONLY (ruling C amendment) — lets
                # dropdown synthesizers label dangling names "(vault 🗝)"
                # while locked instead of a bare mystery name.
                "vault_refs": _vault_refs,
                "vault": _vault_state,
                # Hidden pack prompts ({name: kind}, e.g. story costumes) —
                # dropdown synthesizers label a chat still pointing at one.
                "hidden": _hidden_prompts
            },
            "spices": spice_data,
            "spice_sets": {
                "list": spice_sets_list,
                "current": current_spice_set
            },
            "personas": {
                "list": personas_list,
                "default": getattr(config, 'DEFAULT_PERSONA', '') or ''
            },
            "settings": {
                "AVATARS_IN_CHAT": avatars_in_chat,
                "ICON_COLOR": getattr(config, 'ICON_COLOR', '') or '',
                "DEFAULT_BACKGROUND": getattr(config, 'DEFAULT_BACKGROUND', '') or '',
                "DEFAULT_USERNAME": getattr(config, 'DEFAULT_USERNAME', 'Human Protagonist'),
                "PERSONA_FAVORITES": list(getattr(config, 'PERSONA_FAVORITES', []) or []),
                "USER_TIMEZONE": getattr(config, 'USER_TIMEZONE', 'UTC') or 'UTC',
                "NOTIFY_TOAST_SECONDS": getattr(config, 'NOTIFY_TOAST_SECONDS', 4),
                "NOTIFY_TOAST_MIN_LEVEL": getattr(config, 'NOTIFY_TOAST_MIN_LEVEL', 'success') or 'success'
            },
            "setup": setup_state,
            "avatars": avatars,
            "plugins_config": plugins_config,
            "scope_declarations": scope_declarations,
            "load_errors": _get_load_errors()
        }
    except Exception as e:
        raise server_error("load the chat page", e)


# =============================================================================
# HISTORY MANAGEMENT ROUTES
# =============================================================================

def _edit_target(request: Request, system):
    """The chat a message-edit route works on: the rail's own (`?chat=`, a room's
    rail bound by name), else the active chat. F1's belt (2026-09-08) refused a
    bound chat that was not the active one; since the landing-chat split
    (2026-10-13) the Chat view's chat never moves for a room, so the edit goes
    to the bound chat BY NAME (_edit)."""
    return (request.query_params.get('chat') or '').strip() or system.llm_chat.get_active_chat()


def _edit(system, target, op, *args):
    """One message edit: the active chat through the manager's own methods, as
    ever; another chat by name (ChatSessionManager.edit_chat_rows). (ok, error)."""
    sm = system.llm_chat.session_manager
    own = {'remove_last': 'remove_last_messages', 'remove_from_user': 'remove_from_user_message',
           'remove_from_assistant': 'remove_from_assistant_timestamp',
           'remove_last_assistant': 'remove_last_assistant_in_turn',
           'edit': 'edit_message_by_timestamp', 'remove_tool_call': 'remove_tool_call'}
    if target == system.llm_chat.get_active_chat():            # the same truth _edit_target reads
        return (True, None) if getattr(sm, own[op])(*args) else (False, 'not found')
    return sm.edit_chat_rows(target, op, *args)


def _edited(ok, err, found_status, found_detail, failed_detail):
    """The edit routes' answer: success, or the status the route always gave."""
    if ok:
        return None
    if err == 'not found':
        raise HTTPException(status_code=found_status, detail=found_detail)
    raise HTTPException(status_code=500, detail=err or failed_detail)


@router.delete("/api/history/messages")
async def remove_history_messages(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Remove messages from history: the rail's own chat (`?chat=`), else the active chat."""
    target = _edit_target(request, system)
    sm = system.llm_chat.session_manager
    data = await request.json()
    count = data.get('count', 0) if data else 0
    user_message = data.get('user_message') if data else None

    # Method 1: Delete from specific user message
    if user_message:
        try:
            ok, err = _edit(system, target, 'remove_from_user', user_message, (data or {}).get('timestamp'))
        except Exception as e:
            raise server_error("remove those messages", e)
        _edited(ok, err, 404, "User message not found", "Failed to remove")
        return {"status": "success", "message": "Removed from user message"}

    # Method 2: Clear all
    if count == -1:
        try:
            # a chat room clears through its own door (core/rooms.py): the run settles, its
            # seats' own chats are wiped with it, each guest's box sets hers aside and starts
            # fresh. The sidebar's x on a bound room used to wipe the room's rows alone.
            try:
                from core import rooms
                if rooms.is_room(target):
                    rooms.clear(target)                      # publishes CHAT_CLEARED itself
                    return {"status": "success", "message": "The room was cleared."}
            except rooms.RoomError as e:
                raise HTTPException(status_code=409, detail=str(e))
            if target != sm.get_active_chat_name():          # a rail bound by name: that chat, never the pointer's
                if not sm.clear_chat(target):
                    raise HTTPException(status_code=409, detail=f"'{target}' could not be cleared (streaming, or sealed)")
            elif sm.clear() is False:
                # it refused (a private chat held after a lock): the route said
                # "cleared" and told every tab so, and the rows came back at unlock
                raise HTTPException(status_code=409, detail="This chat is private and the vault is locked. "
                                                            "Unlock it, then clear it.")
            origin = request.headers.get('X-Session-ID')
            publish(Events.CHAT_CLEARED, {"chat_name": target, "origin": origin})
            return {"status": "success", "message": "All chat history cleared."}
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error clearing history: {e}")
            raise HTTPException(status_code=500, detail="Failed to clear history")

    # Method 3: Delete last N
    if not isinstance(count, int) or count <= 0:
        raise HTTPException(status_code=400, detail="Invalid count")
    try:
        ok, err = _edit(system, target, 'remove_last', count)
    except Exception as e:
        raise server_error("remove those messages", e)
    _edited(ok, err, 500, "Failed to remove messages", "Failed to remove messages")
    return {"status": "success", "message": f"Removed {count} messages.", "deleted": count}


@router.post("/api/history/messages/remove-last-assistant")
async def remove_last_assistant(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Remove only the last assistant message in a turn."""
    target = _edit_target(request, system)
    data = await request.json()
    timestamp = data.get('timestamp')
    if not timestamp:
        raise HTTPException(status_code=400, detail="Timestamp required")
    try:
        ok, err = _edit(system, target, 'remove_last_assistant', timestamp)
    except Exception as e:
        raise server_error("remove that reply", e)
    _edited(ok, err, 500, "Failed to remove", "Failed to remove")
    return {"status": "success", "message": "Removed last assistant"}


@router.post("/api/history/messages/remove-from-assistant")
async def remove_from_assistant(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Remove assistant message and everything after it."""
    target = _edit_target(request, system)
    data = await request.json()
    timestamp = data.get('timestamp')
    if not timestamp:
        raise HTTPException(status_code=400, detail="Timestamp required")
    try:
        ok, err = _edit(system, target, 'remove_from_assistant', timestamp)
    except Exception as e:
        raise server_error("remove those messages", e)
    _edited(ok, err, 404, "Assistant message not found", "Failed to remove")
    return {"status": "success", "message": "Removed from assistant"}


@router.delete("/api/history/tool-call/{tool_call_id}")
async def remove_tool_call(tool_call_id: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Remove a specific tool call and its result."""
    target = _edit_target(request, system)
    try:
        ok, err = _edit(system, target, 'remove_tool_call', tool_call_id)
    except Exception as e:
        raise server_error("remove that tool call", e)
    _edited(ok, err, 404, "Tool call not found", "Failed to remove")
    return {"status": "success", "message": "Tool call removed"}


@router.post("/api/history/messages/edit")
async def edit_message(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Edit a message by timestamp."""
    target = _edit_target(request, system)
    data = await request.json()
    role = data.get('role')
    timestamp = data.get('timestamp')
    new_content = data.get('new_content')

    if not all([role, timestamp, new_content is not None]):
        raise HTTPException(status_code=400, detail="Missing required fields")
    if role not in ['user', 'assistant']:
        raise HTTPException(status_code=400, detail="Invalid role")
    if isinstance(new_content, str) and not new_content.strip():
        # An emptied message is DROPPED at provider-format time -> two
        # adjacent same-role messages -> alternation 400 on every later
        # send (S1 #8, hunt 2026-08-30).
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    try:
        ok, err = _edit(system, target, 'edit', role, timestamp, new_content)
    except Exception as e:
        raise server_error("save the edit", e)
    _edited(ok, err, 404, "Message not found", "Failed to edit")
    return {"status": "success", "message": "Message updated"}


@router.get("/api/history/raw")
async def get_raw_history(request: Request, chat: str = None, _=Depends(require_login), system=Depends(get_system)):
    """Get raw history structure: the active chat, or a chat by name (`?chat=`,
    a rail bound to it: Continue read the active chat's tail there, hunt 20).
    A sealed chat answers 404, like a missing one (export_chat)."""
    sm = system.llm_chat.session_manager
    chat = (chat or '').strip()
    if chat and chat != sm.get_active_chat_name():
        data = sm.export_chat(chat)
        if data is None:
            raise HTTPException(status_code=404, detail=f"Chat '{chat}' not found")
        return data.get("messages") or []
    if _gone_to_a_key(sm, chat):
        raise HTTPException(status_code=404, detail=f"Chat '{chat}' not found")
    _not_for_a_key_while_private_is_open(sm)
    if sm.pointer_sealed() is True:
        return []               # as the display history answers (get_messages_for_display)
    return sm.get_messages()


@router.post("/api/history/import")
async def import_history(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Import messages into current chat."""
    data = await request.json()
    messages = data.get('messages')
    if not messages or not isinstance(messages, list):
        raise HTTPException(status_code=400, detail="Invalid messages array")
    try:
        session_manager = system.llm_chat.session_manager
        # replace_messages instead of raw assignment: gains the streaming
        # guard (importing over an in-flight generation interleaved/corrupted)
        # and the full offset reset (a >cap chat kept its old head under raw
        # assignment — import wasn't actually a full replace).
        _not_for_a_key_while_private_is_open(session_manager)     # (the store refuses too, in words that name the chat)
        chat_name = session_manager.active_chat_name
        ok, err = session_manager.replace_messages(chat_name, messages)
        if not ok:
            raise HTTPException(status_code=409, detail=err)
        return {"status": "success", "message": f"Imported {len(messages)} messages"}
    except HTTPException:
        raise
    except Exception as e:
        raise server_error("import that chat", e)


# =============================================================================
# CHAT MANAGEMENT ROUTES
# =============================================================================

@router.get("/api/chats")
async def list_chats(request: Request, type: str = None, kind: str = None,
                     slim: int = 0, stats: int = 0,
                     _=Depends(require_login), system=Depends(get_system)):
    """List chats. stats=1 adds size_bytes per chat (Chat Manager view).

    kind= (F1, 2026-09-08) filters server-side on the chat's kind —
    'chat' | 'game' (game + story sessions) | 'limbo'; `type` is the legacy
    alias (sent for years, read for the first time today). slim=1 trims the
    per-chat settings blob to the keys a picker paints — a room listing 300
    sessions doesn't need every custom_context and ghost text."""
    try:
        chats = system.llm_chat.session_manager.list_chat_files(stats=bool(stats))
        if getattr(request.state, 'api_token', False):        # an API token is never shown a private chat (core/auth.token_gate)
            chats = [c for c in chats if not c.get('private_chat')]
        want = (kind or type or '').strip().lower()
        if want:
            chats = [c for c in chats if c.get('kind') == want]
        if slim:
            keep = ('mode', 'game_id', 'room', 'private_chat', 'archived', 'persona', 'prompt',
                    'llm_primary', 'llm_model', 'toolset', 'trim_color',
                    'private_display_name', 'memory_scope')
            # New dicts, never in-place: the store's entries are this
            # request's, but a projection that mutates its input is a trap
            # for the next caller who shares the list.
            chats = [{**c, 'settings': {k: (c.get('settings') or {})[k]
                                        for k in keep if k in (c.get('settings') or {})}}
                     for c in chats]
        active_chat = system.llm_chat.get_active_chat()
        if getattr(request.state, 'api_token', False) \
                and (system.llm_chat.session_manager.get_chat_settings() or {}).get('private_chat'):
            active_chat = None                # ...nor told the name of the private chat that is open
        return {"chats": chats, "active_chat": active_chat}
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to list chats")


@router.get("/api/chats/search")
async def search_chats(request: Request, q: str = "", _=Depends(require_login), system=Depends(get_system)):
    """Deep content search for the Chat Manager: which chats mention q, and
    in how many messages. Content-only; name filtering is the frontend's job.
    (Registered before the /api/chats/{chat_name} routes on purpose.)"""
    q = (q or "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="Search query required")
    try:
        hits = system.llm_chat.session_manager.search_chat_content(q)
        if getattr(request.state, 'api_token', False):        # nor told which private chats mention a word
            private = {c['name'] for c in system.llm_chat.session_manager.list_chat_files() if c.get('private_chat')}
            hits = {name: n for name, n in hits.items() if name not in private}
        return {"query": q, "hits": hits,
                "chats": len(hits), "messages": sum(hits.values())}
    except Exception:
        raise HTTPException(status_code=500, detail="Search failed")


@router.post("/api/chats")
async def create_chat(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Create a new chat."""
    try:
        data = await request.json() or {}
        chat_name = data.get('name')
        if not chat_name or not chat_name.strip():
            raise HTTPException(status_code=400, detail="Chat name required")
        # settings (F1, 2026-09-08): stamped at birth in the same INSERT —
        # a session is never a plain chat for a beat. private_chat is
        # refused there (vault flip owns private births).
        settings = data.get('settings')
        if settings is not None and not isinstance(settings, dict):
            raise HTTPException(status_code=400, detail="settings must be an object")
        from core.chat.request_keys import from_a_request
        settings = from_a_request(settings)          # the keys only code writes (a phone call's hold, a room's seats) are not a caller's
        if settings and token_lacks(request, 'shape'):
            # the route's class is `chats`; a chat BORN with settings (its toolset, persona, scopes) is shaping her
            raise HTTPException(status_code=403, detail="Creating a chat with settings needs the permission \"Shape her\", "
                                                        "which this API key does not have. Create it without, or tick it for the key.")
        if system.llm_chat.create_chat(chat_name, settings=settings):
            # Echo the SANITIZED name — the store lowercases/strips, and a
            # frontend keying on the raw input targets a nonexistent chat.
            from core.chat.history import sanitize_chat_name
            return {"status": "success", "name": sanitize_chat_name(chat_name)}
        else:
            raise HTTPException(status_code=409, detail=f"Chat '{chat_name}' already exists")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to create chat")


def _live_call_chats(system) -> set:
    """Chats currently owned by a live phone call — bulk/manage ops refuse them."""
    try:
        _mgr = getattr(system, "_conversation_manager", None)
        return _mgr.external_chats() if _mgr else set()
    except Exception:
        return set()


def _fire_chat_hook(hook_name: str, meta: dict):
    """Notify plugins that a chat's identity changed (core/hooks.py)."""
    from core.hooks import fire_chat_hook
    fire_chat_hook(hook_name, meta)


def _summarising(chat_name) -> bool:
    """Is a compress or extract job running on this chat? It reads the chat
    once and keeps sending its pieces to the provider it picked at the start,
    which for an ordinary chat may be a cloud one."""
    try:
        from core.chat import compress
        with compress._job_lock:
            job = dict(compress._job or {})
        return bool(job.get("running")) and job.get("chat") == chat_name
    except Exception:
        return False


def _held_by_a_task(system, chat_name) -> bool:
    """Is a turn or a held task running on this chat? The store's own rename
    and delete guards count only typed streams; a scheduled task's hold is
    registered with the chat engine and they never saw it. A rename or delete
    under a task on a private chat, followed by a new chat of the old name,
    let the task's reply (written from the private history) be appended to
    that new ORDINARY chat in plaintext (rename scout, 2026-11-26)."""
    try:
        return system.llm_chat.chat_busy(chat_name) is True
    except Exception:
        return False


def _delete_one_chat(system, chat_name: str, origin=None):
    """Single-chat delete with the FULL cleanup chain — the one true path,
    shared by the single route and bulk-delete. Returns (ok, message).

    Surface isolation (2026-07-06): deleting a chat that hosts a LIVE phone
    call silently drops the call's brain override on its next turn — the
    caller's turns would land in the operator's active chat with the
    operator's persona/tools/scopes. Refuse until the call ends."""
    if chat_name in _live_call_chats(system):
        return False, f"'{chat_name}' has a live phone call — hang up before deleting."
    if _held_by_a_task(system, chat_name):
        return False, f"'{chat_name}' is answering right now. Delete it once it has finished."
    # a chat room's seats have chats of their own and its guests a word coming
    # (core/rooms.py): the record is read BEFORE the row goes
    try:
        from core import rooms
        rooms.chat_deleting(chat_name)
    except Exception as e:
        logger.warning(f"rooms.chat_deleting('{chat_name}') failed: {e}")
    was_active = (chat_name == system.llm_chat.get_active_chat())
    if not system.llm_chat.delete_chat(chat_name):
        return False, f"Cannot delete '{chat_name}'"
    if was_active:
        # delete_chat rebinds the active chat BY HAND (history.py, not via
        # set_active_chat), so the store's on_switched hook never sees it —
        # this explicit apply stays. Don't "symmetrize" it away.
        settings = system.llm_chat.session_manager.get_chat_settings()
        _apply_chat_settings(system, settings)
    # Dismiss any agents spawned for this chat, and forget their rows
    try:
        if hasattr(system, 'agent_manager') and system.agent_manager:
            for agent in system.agent_manager.check_all(chat_name=chat_name):
                system.agent_manager.dismiss(agent['id'])
            if hasattr(system.agent_manager, 'chat_deleted'):
                system.agent_manager.chat_deleted(chat_name)
    except Exception:
        pass
    # Whatever was waiting in its inbox goes with it, and a room's rounds end
    try:
        from core.chat import inbox
        inbox.drop_chat(chat_name, 'chat deleted')
    except Exception:
        pass
    try:
        from core import rooms
        rooms.chat_deleted(chat_name)
    except Exception:
        pass
    _fire_chat_hook("chat_deleted", {"name": chat_name})
    publish(Events.CHAT_DELETED, {"name": chat_name, "origin": origin})
    if was_active:
        # F1 (2026-09-08): the pointer MOVED — say so. Delete published only
        # CHAT_DELETED, so every other tab kept painting the dead chat and a
        # room bound to it typed into 'default' without knowing.
        publish(Events.CHAT_SWITCHED, {"name": system.llm_chat.get_active_chat(),
                                       "origin": None})
    return True, f"Deleted: {chat_name}"


@router.delete("/api/chats/{chat_name}")
async def delete_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Delete a chat."""
    try:
        origin = request.headers.get('X-Session-ID')
        ok, message = _delete_one_chat(system, chat_name, origin)
        if not ok:
            code = 409 if "live phone call" in message else 400
            raise HTTPException(status_code=code, detail=message)
        return {"status": "success", "message": message}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to delete")


@router.post("/api/chats/bulk-delete")
async def bulk_delete_chats(request: Request, _=Depends(require_browser), system=Depends(get_system)):
    """Delete many chats in one call. Per-chat results — a refused chat
    (live call, protected) doesn't stop the rest."""
    data = await request.json()
    names = data.get('names') if data else None
    if not names or not isinstance(names, list):
        raise HTTPException(status_code=400, detail="names list required")
    origin = request.headers.get('X-Session-ID')
    results = {}
    for name in names:
        ok, message = _delete_one_chat(system, str(name), origin)
        results[str(name)] = {"ok": ok, "message": message}
    deleted = sum(1 for r in results.values() if r["ok"])
    return {"status": "success", "deleted": deleted, "results": results}


@router.post("/api/chats/bulk-clear")
async def bulk_clear_chats(request: Request, _=Depends(require_browser), system=Depends(get_system)):
    """Clear messages in many chats (chats survive, histories wiped)."""
    data = await request.json()
    names = data.get('names') if data else None
    if not names or not isinstance(names, list):
        raise HTTPException(status_code=400, detail="names list required")
    live = _live_call_chats(system)
    results = {}
    for name in names:
        name = str(name)
        if name in live:
            results[name] = {"ok": False, "message": "live phone call — hang up first"}
            continue
        # a chat room clears through its own door (core/rooms.py): the run settles,
        # its seats' own chats are wiped with it, its guests are told (2026-10-12)
        try:
            from core import rooms
            if rooms.is_room(name):
                rooms.clear(name)
                results[name] = {"ok": True, "message": "Cleared"}
                continue
        except Exception as e:
            results[name] = {"ok": False, "message": str(e) or type(e).__name__}
            continue
        ok = system.llm_chat.session_manager.clear_chat(name)
        results[name] = {"ok": ok, "message": "Cleared" if ok else "Not found or failed"}
    cleared = sum(1 for r in results.values() if r["ok"])
    return {"status": "success", "cleared": cleared, "results": results}


@router.get("/api/chats/{chat_name}/export")
async def export_single_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Full raw export of one chat: {name, settings, messages} — untrimmed."""
    data = system.llm_chat.session_manager.export_chat(chat_name)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
    return {"name": chat_name, **data}


@router.post("/api/chats/bulk-export")
async def bulk_export_chats(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Export many chats as one JSON document (safety valve before bulk ops).
    Each chat's messages array stays import-compatible with /api/history/import."""
    data = await request.json()
    names = data.get('names') if data else None
    if not names or not isinstance(names, list):
        raise HTTPException(status_code=400, detail="names list required")
    sm = system.llm_chat.session_manager
    chats, missing, private_skipped = {}, [], []
    for name in names:
        d = sm.export_chat(str(name))
        if d is None:
            missing.append(str(name))
        elif (d.get('settings') or {}).get('private_chat'):
            # Fork 2A stance: nothing readable leaves the DB for private
            # chats. Compress-backup already honors this; bulk export now
            # does too. Single-chat export stays available as the explicit
            # per-chat escape hatch.
            private_skipped.append(str(name))
        else:
            chats[str(name)] = d
    return {"chats": chats, "missing": missing, "private_skipped": private_skipped}


@router.post("/api/chats/bulk-export-zip")
async def bulk_export_chats_zip(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Export many chats as a zip — one {name}.json per chat (each file
    import-compatible with /api/history/import). Names are create_chat-
    sanitized (alnum/_/-) so entry paths are traversal-safe by construction."""
    import io
    import zipfile
    data = await request.json()
    names = data.get('names') if data else None
    if not names or not isinstance(names, list):
        raise HTTPException(status_code=400, detail="names list required")
    sm = system.llm_chat.session_manager
    buf = io.BytesIO()
    exported = 0
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            d = sm.export_chat(str(name))
            if d is None:
                continue
            if (d.get('settings') or {}).get('private_chat'):
                continue  # Fork 2A: private chats don't ride bulk exports
            # Windows reserved device basenames (CON, AUX, NUL, COM1...) make
            # the zip unextractable there — prefix them. Import reads content,
            # not the member name, so renamed members import fine (S5 #1 /
            # wave-3 C1, 2026-08-31). The avatar-side twin stays on the
            # Windows-hunt board (persona naming-convention ripple).
            base = str(name)
            if base.split('.')[0].upper() in (
                    'CON', 'PRN', 'AUX', 'NUL',
                    'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
                    'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9'):
                base = f"_{base}"
            zf.writestr(f"{base}.json", json.dumps({"name": str(name), **d}, indent=2))
            exported += 1
    if not exported:
        raise HTTPException(status_code=404, detail="No exportable chats in list")
    stamp = time.strftime("%Y-%m-%d_%H%M")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="sapphire_chats_{stamp}.zip"'})


@router.post("/api/chats/{chat_name}/rename")
async def rename_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Rename a chat. Carries tool images, rows, RAG scope, and the
    active-chat pointer along. Refuses live-call chats and chats with
    attached agents (they key on the chat name)."""
    data = await request.json()
    new_name = (data or {}).get('new_name', '')
    if chat_name in _live_call_chats(system):
        raise HTTPException(status_code=409,
                            detail=f"'{chat_name}' has a live phone call — hang up before renaming.")
    try:
        if hasattr(system, 'agent_manager') and system.agent_manager:
            if system.agent_manager.check_all(chat_name=chat_name):
                raise HTTPException(status_code=409,
                                    detail="Chat has agents attached — dismiss them first (they key on the chat name).")
    except HTTPException:
        raise
    except Exception:
        pass
    if _held_by_a_task(system, chat_name):
        raise HTTPException(status_code=409,
                            detail=f"'{chat_name}' is answering right now. Rename it once it has finished.")
    try:
        from core.chat import inbox as _inbox
        _waiting = _inbox.depth(chat_name)
    except Exception:
        _waiting = 0
    if _waiting:
        # A message waiting in its line kept the OLD name: run after the rename
        # it was refused as "not reachable" and its words were lost (pass 3).
        raise HTTPException(status_code=409,
                            detail=f"'{chat_name}' has a message waiting to be answered. Rename it once it has finished.")
    ok, result = system.llm_chat.session_manager.rename_chat(chat_name, new_name)
    if not ok:
        raise HTTPException(status_code=400, detail=result)
    # ...and its inbox, its room runtime, and its agents' rows
    try:
        from core.chat import inbox
        inbox.rename_chat(chat_name, result)
    except Exception:
        pass
    try:
        from core import rooms
        rooms.chat_renamed(chat_name, result)
    except Exception:
        pass
    try:
        if hasattr(system, 'agent_manager') and hasattr(system.agent_manager, 'chat_renamed'):
            system.agent_manager.chat_renamed(chat_name, result)
    except Exception:
        pass
    origin = request.headers.get('X-Session-ID')
    _fire_chat_hook("chat_renamed", {"old": chat_name, "new": result})
    publish(Events.CHAT_RENAMED, {"old": chat_name, "new": result, "origin": origin})
    return {"status": "success", "old": chat_name, "new": result}


@router.post("/api/chats/{chat_name}/archive")
async def archive_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Toggle a chat's archived flag. Archive is a UI shade, not a freeze:
    the chat vanishes from the sidebar dropdown but daemons/cron/heartbeat
    still reach it, and the Manager always shows it. Fully reversible."""
    data = await request.json()
    archived = bool((data or {}).get('archived', True))
    sm = system.llm_chat.session_manager
    if not sm.set_named_chat_settings(chat_name, {"archived": archived}, touch_updated=False):
        raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
    origin = request.headers.get('X-Session-ID')
    publish(Events.CHAT_ARCHIVED, {"chat_name": chat_name, "archived": archived, "origin": origin})
    return {"status": "success", "chat": chat_name, "archived": archived}


@router.get("/api/chats/compress/status")
async def compress_status(request: Request, _=Depends(require_login)):
    """Status of the one-at-a-time compress job (the UI polls this)."""
    from core.chat import compress
    status = compress.get_job_status()
    if kept_from_token(request, status.get('chat')):      # a token is told a job runs, not in which private chat or what it says
        status = {k: v for k, v in status.items() if k not in ('chat', 'progress', 'error', 'result')}
    return status


@router.get("/api/chats/compress/instructions")
async def get_compress_instructions(kind: str = '', _=Depends(require_login)):
    """The compress instructions in force, and the default a reset returns to.
    kind=daily: the day-summary wording of /compact-daily instead."""
    from core.chat import compress
    daily = kind == 'daily'
    default = compress.DAILY_INSTRUCTIONS if daily else compress.DEFAULT_INSTRUCTIONS
    try:
        return {"instructions": compress.load_instructions(daily=daily), "default": default}
    except (ValueError, OSError) as e:
        # The saved file cannot be read: the box still opens, on the default,
        # and says why, so a Save from here repairs it.
        return {"instructions": default, "default": default, "unreadable": str(e)}


@router.put("/api/chats/compress/instructions")
async def put_compress_instructions(request: Request, kind: str = '', _=Depends(require_login)):
    """Save the override (user/prompts/compress_instructions.txt, or
    compact_daily_instructions.txt for kind=daily). Blank or the default
    removes it."""
    from core.chat import compress
    daily = kind == 'daily'
    text = ((await request.json()) or {}).get('instructions', '')
    if not isinstance(text, str):
        raise HTTPException(status_code=400, detail="instructions must be text")
    try:
        compress.save_instructions(text, daily=daily)
        return {"status": "success", "instructions": compress.load_instructions(daily=daily)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=503, detail=f"The instructions file could not be written ({e}). Try again.")


@router.get("/api/chats/compress/preview")
async def preview_day_choices(chat: str = '', _=Depends(require_login), system=Depends(get_system)):
    """The days of a chat the day wording can be tried on (still raw turns,
    today included), newest first. No model call."""
    from core.chat import compress
    try:
        return {"days": await asyncio.to_thread(compress.preview_days, system.llm_chat.session_manager, chat)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/chats/compress/preview")
async def preview_day_summary(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Try the day wording: what /compact-daily would write for one day of a
    chat, with nothing written anywhere. Body: {chat, instructions?, day?}. One
    real model call with the chat's own model (several for a long day)."""
    from core import commands
    from core.chat import compress
    from core.personas import persona_manager
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="The body must be an object")
    chat, text = data.get('chat'), data.get('instructions')
    if not isinstance(chat, str) or not chat.strip() or (text is not None and not isinstance(text, str)):
        raise HTTPException(status_code=400, detail="chat (a name) is required; instructions must be text")
    sm = system.llm_chat.session_manager
    settings = sm.read_chat_settings(chat)
    if settings is None:
        raise HTTPException(status_code=404, detail=f"Chat '{chat}' not found")
    persona = settings.get('persona') or ''
    if persona and not persona_manager.exists(persona):
        persona = ''
    try:
        return await asyncio.to_thread(
            compress.preview_day, sm, chat, settings.get('llm_primary') or 'auto',
            settings.get('llm_model') or '', commands.DAILY_TOKENS, persona, text, data.get('day'))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise server_error("try the day summary", e)


@router.post("/api/chats/{chat_name}/trim")
async def trim_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Turn-snapped middle trim: keep the first A and last B turns, delete
    the span between. preview:true computes the report without writing."""
    data = await request.json()
    data = data or {}
    try:
        keep_first = int(data.get('keep_first_turns', 0))
        keep_last = int(data.get('keep_last_turns', 1))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="keep_first_turns/keep_last_turns must be integers")
    preview = bool(data.get('preview', False))
    if keep_last < 1:
        raise HTTPException(status_code=400,
                            detail="keep_last_turns must be at least 1 — deleting the recent end is turn surgery, use the chat view.")
    if not preview and chat_name in _live_call_chats(system):
        raise HTTPException(status_code=409,
                            detail=f"'{chat_name}' has a live phone call — hang up before trimming.")
    ok, result = system.llm_chat.session_manager.trim_chat(
        chat_name, keep_first, keep_last, preview=preview)
    if not ok:
        raise HTTPException(status_code=404 if 'not found' in str(result) else 400, detail=result)
    if not preview and not result.get('no_op'):
        origin = request.headers.get('X-Session-ID')
        publish(Events.CHAT_TRIMMED, {"chat_name": chat_name, "report": result, "origin": origin})
    return {"status": "success", "preview": preview, **result}


@router.post("/api/chats/{chat_name}/repair")
async def repair_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Diagnose/repair a chat's unreadable message rows (F2 Wave 4).

    preview:true → classification report only, nothing written. Real run
    quarantines unreadable rows (verbatim — recoverable if the matching
    vault backup returns), re-sequences survivors, unlatches the degraded
    flag. force:true overrides the vault-mismatch guard (>50% undecryptable
    → the right fix is restoring the matching vault backup, not repair)."""
    data = await request.json()
    data = data or {}
    preview = bool(data.get('preview', False))
    force = bool(data.get('force', False))
    if not preview and chat_name in _live_call_chats(system):
        raise HTTPException(status_code=409,
                            detail=f"'{chat_name}' has a live phone call — hang up before repairing.")
    ok, result = system.llm_chat.session_manager.repair_chat_rows(
        chat_name, preview=preview, force=force)
    if not ok:
        code = 404 if 'not found' in str(result) else 400
        raise HTTPException(status_code=code, detail=result)
    if not preview and not result.get('no_op'):
        origin = request.headers.get('X-Session-ID')
        publish(Events.CHAT_REPAIRED,
                {"chat_name": chat_name,
                 "quarantined": result.get("quarantined", 0),
                 "kept": result.get("kept", 0), "origin": origin})
    return {"status": "success", "preview": preview, **result}


@router.post("/api/chats/{chat_name}/compress")
async def compress_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Start the background compress job (whole = one summary pair,
    chunked = one pair per ~6k-token span). One job at a time — 409 if busy."""
    from core.chat import compress
    data = await request.json()
    data = data or {}
    mode = data.get('mode', 'whole')
    if mode not in ('whole', 'chunked'):
        raise HTTPException(status_code=400, detail="mode must be 'whole' or 'chunked'")
    provider_key = (data.get('provider') or '').strip()
    if not provider_key or provider_key in ('auto', 'none'):
        raise HTTPException(status_code=400, detail="A concrete provider is required")
    try:
        target_tokens = int(data.get('target_tokens', 5000))
        keep_last = int(data.get('keep_last_turns', 10))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="target_tokens/keep_last_turns must be integers")
    target_tokens = max(500, min(20000, target_tokens))
    if keep_last < 1:
        raise HTTPException(status_code=400, detail="keep_last_turns must be at least 1")
    # If the kept tail fills the LLM history window, the summary at position 0
    # is never sent to the model — compressed but invisible. LLM_MAX_HISTORY
    # counts single MESSAGES; get_messages_for_llm retains max_history // 2
    # user turns, so that halved value is the real ceiling for keep_last_turns.
    max_history = getattr(config, 'LLM_MAX_HISTORY', 30)
    max_turns = max_history // 2
    if max_turns and keep_last >= max_turns:
        raise HTTPException(status_code=400,
                            detail=f"keep_last_turns must be under {max_turns} (half the {max_history}-message LLM history window) or the summary never reaches the model.")
    if chat_name in _live_call_chats(system):
        raise HTTPException(status_code=409,
                            detail=f"'{chat_name}' has a live phone call — hang up before compressing.")
    sm = system.llm_chat.session_manager
    chat_settings = sm.read_chat_settings(chat_name)
    if chat_settings is None:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
    if chat_settings.get('private_chat'):
        # Private chat: the summarizing provider must be marked local/private-safe,
        # same rule as the chat's own turns (THE is_local rule, resolve.py).
        from core.chat.llm_providers.resolve import is_local
        try:
            _local = is_local(provider_key)
        except Exception:
            _local = False
        if not _local:
            raise HTTPException(status_code=400,
                                detail=f"'{chat_name}' is a private chat — compression needs a provider marked local/private-safe.")
    # Whose voice the summary speaks in. Only the NAME reaches the summarizer:
    # a persona's prompt can be private and this provider can be a cloud one.
    # No choice sent = the chat's own persona, dropped if it no longer exists.
    from core.personas import persona_manager
    chosen = 'persona' in data
    persona = (data['persona'] if chosen else chat_settings.get('persona')) or ''
    if persona and not (isinstance(persona, str) and persona_manager.exists(persona)):
        if chosen:
            raise HTTPException(status_code=400, detail="Unknown persona")
        persona = ''
    ok, err = compress.start_compress_job(
        sm, chat_name, mode=mode, provider_key=provider_key,
        model=(data.get('model') or '').strip(), target_tokens=target_tokens,
        keep_last_turns=keep_last, persona=persona,
        # Fork 2A (2026-07-16): private chats never write the plaintext
        # backup export — the whole point of the flag is nothing readable
        # leaves the DB.
        backup=bool(data.get('backup', True)) and not bool(chat_settings.get('private_chat')))
    if not ok:
        raise HTTPException(status_code=409, detail=err)
    return {"status": "started", "chat": chat_name, "mode": mode}


@router.post("/api/chats/{chat_name}/activate")
async def activate_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Activate/switch to a chat."""
    # before anything is muted or moved for it (the TTS tails below, the switch itself)
    # (the open-chat answer first: while a private chat is open EVERY name gets it, the open chat's
    # own included, so the answer says nothing about the name that was sent)
    _not_for_a_key_while_private_is_open(system.llm_chat.session_manager)
    if _gone_to_a_key(system.llm_chat.session_manager, chat_name):
        raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
    try:
        # User activity for the vault idle clock (ruling 2026-08-15). The
        # PERSON's: an API key doing this every few minutes kept the vault
        # open for good (the turn paths already ask; hunt, pass 3).
        try:
            from core import prompt_vault as _pv_touch, token_perms as _tp
            if _tp.caller_id() is None:
                _pv_touch.touch()
        except Exception:
            pass
        # A streaming-TTS tail (llm_done, row written, only audio draining)
        # still holds the stream counter, and switch_chat refused with a 400
        # for the whole tail — seconds on a slow CPU. Mute the active chat's
        # web tails and give the counter up to 1 s to reach zero (the pump
        # bails within ~200 ms). Pre-push hunt 2026-09-08, E1#3.
        try:
            sm = system.llm_chat.session_manager
            active = sm.get_active_chat_name()
            if chat_name != active:
                tails = [s for s in system.llm_chat.streams_for_chat(active)
                         if s.llm_done and not s.cancel_flag
                         and (not s.target_chat or getattr(s, 'pinned_open', False) is True)]   # the open chat's own, pinned or not
                for t in tails:
                    t.stop_tts()
                if tails:
                    await asyncio.to_thread(sm._no_streams_event.wait, 1.0)
        except Exception as e:
            logger.debug(f"activate: tail mute skipped: {e!r}")
        if system.llm_chat.switch_chat(chat_name):
            # SWITCH MEANS APPLY (2026-08-22): the store's on_switched hook
            # applied the landing chat's settings inside switch_chat — this
            # route used to be the only switch site that remembered to.
            settings = system.llm_chat.session_manager.get_chat_settings()
            origin = request.headers.get('X-Session-ID')
            publish(Events.CHAT_SWITCHED, {"name": chat_name, "origin": origin})
            # Same backfill as GET /settings — the frontend paints the sidebar
            # straight from this response, so the two payloads must match.
            return {"status": "success", "active_chat": chat_name,
                    "settings": _backfill_persona_visuals(settings)}
        else:
            _sm = system.llm_chat.session_manager
            if _sm.pointer_sealed() is True:
                # locked while a private reply would not stop: the move out of that chat lands when it ends
                raise HTTPException(status_code=409, detail=(
                    "The vault locked while a private reply was still being stopped. You are moved out of "
                    "that chat as soon as it ends, and chats can be switched again then."))
            if getattr(_sm, '_is_streaming', False) is True:
                raise HTTPException(status_code=409, detail=(
                    "A reply is still being written in the open chat. Wait for it or press Stop, then switch."))
            raise HTTPException(status_code=400, detail=f"Cannot switch to: {chat_name}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to switch")


@router.get("/api/chats/active")
async def get_active_chat(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Get active chat name - and where voice lands right now (the same, unless a room is open)."""
    from core.chat.history import landing_chat
    _not_for_a_key_while_private_is_open(system.llm_chat.session_manager)
    landing = landing_chat(system.llm_chat.session_manager)
    if kept_from_token(request, landing):
        landing = None              # a private room has the person's voice: an API token is not told its name
    return {"active_chat": system.llm_chat.get_active_chat(), "landing": landing}


@router.post("/api/chats/{chat_name}/landing")
async def set_landing_chat(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Where the person's VOICE lands while a surface other than the Chat view has
    them: a chat room says {on: true} while it is open and {on: false} on the way
    out (views/rooms.js). The wake word, a satellite and the browser conversation
    land there; typed turns in the Chat view stay on the active chat, which never
    moves for it (the one pointer used to play both parts, 2026-10-13)."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    on = bool((data or {}).get('on', True)) if isinstance(data, dict) else True
    sm = system.llm_chat.session_manager
    if kept_from_token(request, sm.get_landing_chat_name()):
        # a private room has the person's voice: an API token neither moves it
        # nor is told its name (the gate refuses this route while the OPEN chat
        # is private; the landing chat is another pointer)
        raise HTTPException(status_code=403, detail="A private chat has the voice, and API tokens can't read or use private chats.")
    if on:
        if not sm.set_landing_chat(chat_name):
            raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
    elif getattr(sm, 'landing_chat_name', None) == chat_name:
        sm.set_landing_chat(None)
    return {"status": "success", "landing": sm.get_landing_chat_name(), "active_chat": sm.get_active_chat_name()}


def _backfill_persona_visuals(chat_settings):
    """Backfill trim_color from the persona for pre-persona chats (migration crutch).

    Background is intentionally NOT backfilled. chat.background is the SINGLE source of
    truth: a scene name, or empty = no scene. Persona default scenes reach a chat by
    STAMPING at activation (load_persona), never by read-time inheritance — so an
    untouched chat shows no scene (privacy: no retroactive leak of a persona's scene)
    and an explicit 'None' sticks (empty isn't reinterpreted as 'inherit'). 2026-06-15.

    Returns a COPY when it changes anything (never mutates the live settings)."""
    if not isinstance(chat_settings, dict):
        return chat_settings
    if chat_settings.get('persona') and not chat_settings.get('trim_color'):
        try:
            from core.personas import persona_manager
            p = persona_manager.get(chat_settings['persona'])
            if p:
                out = dict(chat_settings)
                out['trim_color'] = p.get('settings', {}).get('trim_color', '')
                return out
        except Exception:
            pass
    return chat_settings


@router.get("/api/chats/{chat_name}/settings")
async def get_chat_settings(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Get settings for a specific chat.

    Reads from SQLite (same storage used by every other chat operation).
    Legacy pre-SQLite code path checked a JSON file that no longer exists
    post-migration, causing every non-active chat to 404 here — which in
    turn made `tools/ask-sapphire.sh` and any other external caller
    silently fall back to default scopes + sapphire persona. Root cause of
    the silent-default class we found on 2026-04-19."""
    try:
        session_manager = system.llm_chat.session_manager
        if chat_name == session_manager.active_chat_name:
            if session_manager.pointer_sealed() is True or session_manager.is_chat_hidden(chat_name) is True:
                # locked, and a reply that would not stop still holds the pointer
                # on a private chat: its settings (Custom Context, the prompt's
                # name) are decrypted in memory and were served here; "locked"
                # has to mean locked (Blue hunt, 2026-12-08). As a sealed chat answers.
                # The same for an API key that NAMES the open private chat: the
                # store keeps it from a key by name (is_chat_hidden), and this
                # branch read the open chat's settings in its place.
                raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
            return {"settings": _backfill_persona_visuals(session_manager.get_chat_settings())}

        settings = session_manager.read_chat_settings(chat_name)
        if settings is None:
            raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
        return {"settings": _backfill_persona_visuals(settings)}
    except HTTPException:
        raise
    except Exception as e:
        raise server_error("load this chat's settings", e)


@router.get("/api/chats/{chat_name}/prompt-preview")
async def chat_prompt_preview(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """The system prompt and ghost envelope EXACTLY as the next turn on this
    chat would carry them — persona template, custom context, spice, every
    plugin prompt_inject (surface-filtered), the ghost rail — plus the tool
    names. Built by the same assembly a turn uses (`_get_system_prompt` /
    `build_ghost_message`); a non-active chat rides the stream-brain
    override like any stream on it. Read-only: hooks fire as on a turn,
    nothing is persisted. (Krem 2026-08-23: the story room's 👁 preview was
    assembled client-side and never showed plugin injections.)"""
    from core.chat import stream_brain
    from core import prompts, ghost_messages
    llm = system.llm_chat
    sm = llm.session_manager
    token = own = None
    try:
        from core.brain import build_brain            # the same build a turn in that chat gets
        sess = worn = None
        if chat_name != sm.active_chat_name:
            sess = worn = sm.make_stream_session(chat_name)
            if not sess:
                raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
            b = build_brain(llm.function_manager, sess["settings"], single_tools=True)
            sess["system_prompt"], sess["tools"] = b.system_prompt, b.tools
            token = stream_brain.set_override(sess)
        else:
            if sm.pointer_sealed() is True or sm.is_chat_hidden(chat_name) is True:
                # locked means locked; and to an API key the open private chat is no chat at all
                raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
            # the open chat: its own turn builds its brain too, and wears it the same way
            b = build_brain(llm.function_manager, sm.get_chat_settings() or {}, single_tools=True, timed=True)
            if b.prompt is not None:
                worn = {"system_prompt": b.system_prompt, "tools": b.tools}
                own = stream_brain.set_own(worn)
        settings = sm.get_chat_settings()
        prompt, _user, _ = llm._get_system_prompt()       # (no prompt on the carrier: it builds once more, see there)
        ghost = ghost_messages.build_ghost_message(system, settings, "", chat_name=sm._effective_chat_name())
        # (the open chat's prompt could not be read: its tools are built all the same)
        names = sorted(t["function"]["name"] for t in ((worn["tools"] if worn is not None else b.tools) or []))
        from core.hooks import surface_for as _surface_for
        return {"chat": chat_name, "system_prompt": prompt, "ghost": ghost or "",
                "tools": names, "surface": _surface_for(settings)}
    except HTTPException:
        raise
    except Exception as e:
        raise server_error("build this chat's prompt preview", e)
    finally:
        if token is not None:
            stream_brain.reset_override(token)
        if own is not None:
            stream_brain.reset_own(own)


@router.get("/api/chats/{chat_name}/ghost-last")
async def chat_ghost_last(chat_name: str, _=Depends(require_login), system=Depends(get_system)):
    """The ghost envelope this chat's last turn actually sent (in memory since
    boot; prompt-preview is the prediction of the next one). ghost None = no
    turn since boot, "" = the last turn had none. A private chat is never
    kept; a sealed or unknown one answers 404 like every other chat route."""
    from core import ghost_messages
    settings = system.llm_chat.session_manager.get_settings_for(chat_name)
    if settings is None or _gone_to_a_key(system.llm_chat.session_manager, chat_name):
        # (get_settings_for answers a key truthfully: it is the walls' own privacy check.
        # The READER is asked here, or this answered a key "private: true" for a name it guessed.)
        raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
    if settings.get('private_chat'):
        return {"chat": chat_name, "private": True, "ghost": None, "at": None}
    got = ghost_messages.last(chat_name)
    return {"chat": chat_name, "private": False,
            "ghost": got[1] if got else None, "at": got[0] if got else None}


def _say_if_not_encrypted(session_manager, chat_name, new_settings):
    """A chat was just MADE private: if it could not be encrypted, the person
    is told at the click. The flag stays by ruling and nothing more is written
    to the chat in plain text (ChatSessionManager.private_unsealed), but what
    it already holds is still plain on disk: the flip answered success and
    showed the chat as private with nothing said (Blue hunt, the P2 re-check).
    A passing toast, never a stored row. Never raises."""
    try:
        if (new_settings or {}).get('private_chat') is not True:
            return
        words = session_manager.private_unsealed(chat_name)
        if isinstance(words, str) and words:
            from core import notify
            if "Couldn't check" in words:
                words = ("🔒 This chat is marked private, but I couldn't check that it was encrypted. "
                         "Its next message will check again.")
            notify.flash(words.replace("so nothing more is written to it until that is fixed",
                                       "so what it already holds is still stored unencrypted, "
                                       "and nothing more is written to it until that is fixed"), 'warning', seconds=20)
    except Exception as e:
        logger.debug(f"[VAULT] the not-encrypted notice was not shown: {e}")


@router.put("/api/chats/{chat_name}/settings")
async def update_chat_settings(chat_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Update settings for active chat."""
    try:
        data = await request.json()
        if not isinstance(data, dict) or not isinstance(data.get("settings"), dict):
            raise HTTPException(status_code=400, detail="Settings object required")

        session_manager = system.llm_chat.session_manager
        if _gone_to_a_key(session_manager, chat_name):
            raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
        from core.chat.request_keys import from_a_request
        new_settings = from_a_request(data["settings"])     # the keys only code writes are dropped; the stored ones stay
        if 'private_chat' in new_settings and not isinstance(new_settings['private_chat'], bool):
            # true or false, nothing else: 1 or "false" read as true in the store while the
            # checks here ask `is True`, so the flip skipped the busy check; null read as a release
            raise HTTPException(status_code=400, detail="private_chat is true or false.")

        # User activity for the vault idle clock (ruling 2026-08-15). The
        # PERSON's: an API key doing this every few minutes kept the vault
        # open for good (the turn paths already ask; hunt, pass 3).
        try:
            from core import prompt_vault as _pv_touch, token_perms as _tp
            if _tp.caller_id() is None:
                _pv_touch.touch()
        except Exception:
            pass

        if new_settings.get('private_chat'):
            from core.settings_manager import settings as sm_settings
            if sm_settings.is_managed():
                raise HTTPException(status_code=403, detail="Private chats are disabled in managed mode")
            # Ruling F1 refusal LIFTED (v1.3, 2026-08-15): game/story saves
            # live in plugin_chat_data now and seal with the chat — mode
            # chats flip private like any other (route caught late in the
            # lift; the two store chokepoints dropped theirs same day).

        if 'private_chat' in new_settings:
            # Vaulted chats Phase 1: vault MEMBERSHIP changes need the vault
            # OPEN (prompt-vault move parity — a walk-up must not hide your
            # chats, nor expose hidden ones, without the key). The ACTIVE
            # chat is exempt ONLY for the private→public direction: it's
            # already fully on screen, so flipping it public reveals nothing
            # new — the amber eyeball's escape hatch when lock-time eviction
            # failed. Flipping TO private while sealed is refused on every
            # lane (vault hunt R4: a locked vault has no private mode). No
            # vault at all keeps the pre-vault v1 meaning (local-only flag,
            # freely toggled). Hidden and nonexistent names answer identically.
            try:
                from core import prompt_vault as _pv
                _vs = _pv.vault_status()
            except Exception:
                _vs = {}
            if _vs.get('exists') and not _vs.get('unlocked'):
                _cur = session_manager.read_chat_settings(chat_name) or {}
                _want = bool(new_settings.get('private_chat'))
                _have = bool(_cur.get('private_chat'))
                if _want != _have:
                    _is_active = chat_name == session_manager.get_active_chat_name()
                    if not (_is_active and _have and not _want):
                        raise HTTPException(
                            status_code=403,
                            detail="The vault is locked — unlock it to change chat privacy.")

        if 'private_chat' in new_settings and not new_settings.get('private_chat'):
            # Turning the eyeball OFF while this chat's prompt demands privacy
            # would let the next turn run the private prompt on a cloud
            # provider. Switch prompts first, then disable private chat.
            try:
                from core import prompts as _prompts
                _current = (system.llm_chat.session_manager.read_chat_settings(chat_name)
                            or {})
                _pname = new_settings.get('prompt', _current.get('prompt'))
                _pdata = _prompts.get_prompt(_pname) if _pname else None
                if isinstance(_pdata, dict) and _pdata.get('privacy_required'):
                    raise HTTPException(
                        status_code=409,
                        detail=f"Prompt '{_pname}' requires private chat — switch "
                               f"prompts before disabling private mode")
            except HTTPException:
                raise
            except Exception as e:
                # Deliberately fail-OPEN: this is a courtesy guard, not the
                # enforcement gate. If it skips and privacy goes off anyway,
                # _select_provider (fail-closed) refuses the next turn loudly
                # — nothing leaks. (The old 0b lock-then-PUT sequence that
                # exploited the unresolvable-name pass died with vaulted
                # chats 2026-08-14 — locking now evicts and hides the chat;
                # the eyeball PUTs directly while unlocked and surfaces the
                # 409 instead.)
                logger.warning(f"privacy-required check on settings PUT skipped: {e}")

        # Making a chat private while something is running on it (Krem's
        # ruling 2026-11-26): a turn picks its provider and its tools once, at
        # its start, so a cloud task or turn already under way kept going to
        # the cloud for its remaining rounds after the flip. Refused until the
        # chat is idle; nothing is cancelled for the person.
        if new_settings.get('private_chat') is True:
            if chat_name in _live_call_chats(system):
                # A call between two utterances is not "answering", so the busy
                # check below let it through: the call went on in the private
                # chat, its history in the model's context and her replies
                # spoken down the line (Blue hunt). Calls use ordinary chats.
                raise HTTPException(status_code=409,
                                    detail="A phone call or voice channel is live on this chat. End it before making the chat private.")
            try:
                _was = (system.llm_chat.session_manager.read_chat_settings(chat_name) or {}).get('private_chat')
                _busy = (not _was) and (system.llm_chat.chat_busy(chat_name) is True or _summarising(chat_name))
            except Exception as e:
                logger.warning(f"busy check before making a chat private failed, refusing: {type(e).__name__}")
                _busy = True
            if _busy:
                raise HTTPException(
                    status_code=409,
                    detail="This chat is answering right now. Make it private once it has finished.")
            # A chat room between two seats' turns is not "answering", and the
            # rest of its round runs on brains built when the round began: a
            # cloud seat went on answering in the room made private under it.
            try:
                from core import rooms
                _round = (not _was) and rooms.in_a_round(chat_name)
            except Exception as e:
                logger.warning(f"round check before making a room private failed, refusing: {type(e).__name__}")
                _round = True
            if _round:
                raise HTTPException(
                    status_code=409,
                    detail="This room is in the middle of a round. Stop it, or let the round end, then make it private.")

        # A sealed vault name can't be stamped on ANY chat (store funnels
        # refuse too; this is the honest message). Name kept out of the
        # detail — the toast shouldn't repeat a sealed name.
        from core.chat.history import sealed_prompt_name
        if sealed_prompt_name(new_settings.get('prompt')):
            raise HTTPException(
                status_code=409,
                detail="That prompt is asleep in the locked vault — unlock it, "
                       "or pick another prompt")

        if 'llm_primary' in new_settings:
            # THE pin rule at the door (2026-09-21): an unknown key is refused
            # loudly (the sidebar used to re-inject a deleted provider as a
            # synthetic option and re-save it forever), and a key change
            # carries llm_model='' so the publish below tells every tab the
            # truth (the funnels normalize too — this keeps the event honest).
            from core.chat.llm_providers.resolve import providers_config
            from core.chat.history import normalize_llm_pin
            _pk = str(new_settings.get('llm_primary') or 'auto').strip() or 'auto'
            if _pk not in ('auto', 'none') and _pk not in providers_config():
                raise HTTPException(status_code=400,
                                    detail=f"Provider '{_pk}' no longer exists — pick another model")
            new_settings = normalize_llm_pin(
                session_manager.read_chat_settings(chat_name) or {}, new_settings)

        if chat_name != session_manager.get_active_chat_name():
            # Non-active chats write straight to storage — same path the Twilio
            # daemon uses to configure call chats it never activates. No live
            # apply / toolset sync: the chat isn't driving the brain. (The old
            # 400 guard predated set_named_chat_settings; game/story sessions
            # tag themselves at creation through here — mode-tagged chats,
            # tmp/chat-surface-plan.md.)
            if not session_manager.set_named_chat_settings(chat_name, new_settings):
                raise HTTPException(status_code=404, detail=f"Chat '{chat_name}' not found")
            _say_if_not_encrypted(session_manager, chat_name, new_settings)
            origin = request.headers.get('X-Session-ID')
            publish(Events.CHAT_SETTINGS_CHANGED, {"chat": chat_name, "settings": new_settings, "origin": origin})
            return {"status": "success", "message": f"Settings updated for '{chat_name}'",
                    "toolset": None, "functions": [], "state_tools": []}

        # expected_active (vault hunt R5): if an eviction retargeted the
        # active chat between the check above and this write, the store
        # refuses instead of merging this payload into the landing chat.
        if not session_manager.update_chat_settings(new_settings,
                                                    expected_active=chat_name):
            raise HTTPException(status_code=500, detail="Failed to update settings")
        _say_if_not_encrypted(session_manager, chat_name, new_settings)

        # Cosmetic-only writes (scene modal motion/background clicks) skip
        # the full brain re-apply — prompt, scope reset, spice re-roll (a
        # disk write that also re-rolls her queued pick), toolset re-apply,
        # and the origin-less TOOLSET_CHANGED that made every tab refetch
        # 7 endpoints per click (hunt 2026-08-17 M16). Nothing in
        # _apply_chat_settings reads these two keys.
        if new_settings and set(new_settings) <= {"motion", "background", "rag_context"}:
            origin = request.headers.get('X-Session-ID')
            publish(Events.CHAT_SETTINGS_CHANGED,
                    {"chat": chat_name, "settings": new_settings, "origin": origin})
            return {"status": "success",
                    "message": f"Settings updated for '{chat_name}'",
                    "toolset": None, "functions": [], "state_tools": []}

        _apply_chat_settings(system, session_manager.get_chat_settings())

        origin = request.headers.get('X-Session-ID')
        publish(Events.CHAT_SETTINGS_CHANGED, {"chat": chat_name, "settings": new_settings, "origin": origin})

        # Return updated tool state so frontend can sync pills immediately:
        # what this chat's next turn is given, built from the settings just saved
        from core import brain
        toolset_info = brain.tools_shown(system.llm_chat.function_manager, brain.open_brain(system.llm_chat))
        function_names = toolset_info["enabled_functions"]

        return {
            "status": "success",
            "message": f"Settings updated for '{chat_name}'",
            "toolset": toolset_info,
            "functions": list(function_names),
            "state_tools": [],
        }
    except HTTPException:
        raise
    except Exception as e:
        raise server_error("save this chat's settings", e)
