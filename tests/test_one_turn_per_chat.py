"""One operator turn per chat — 2026-08-29.

Enter walked past the Stop button (handleKeyDown never checked isProc) and
the server minted a second StreamingChat on the same chat. Both streams
kept their own message lists, so nothing corrupted — history INTERLEAVED:
user2 landed inside turn 1's open tool cycle, and turn 2's final could
land between a tool_use and its tool_result → provider 400 on the next
turn (Claude/OpenAI-strict). Two tabs on one chat opened the same hole.

Fix: `LLMChat.begin_stream(exclusive=True)` refuses (ChatBusy) while the
chat has a live, un-cancelled stream; check + register are one critical
section. `/api/chat/stream` opts in and answers 409 {"error"} before
counting the request. A cancelled stream occupies until its writes are done
(2026-11-06) — Stop→immediate-Send waits in the inbox for it. The chat() consumer and the phone driver stay non-exclusive.
"""
import threading
from unittest.mock import MagicMock, patch

import json
import time
import pytest

from core import acting

from core.chat.chat import LLMChat, ChatBusy


# ─── registry-level ─────────────────────────────────────────────────────────

@pytest.fixture
def llm():
    """LLMChat with the REAL begin/end/cancel registry, nothing else."""
    with patch.object(LLMChat, '__init__', lambda self: None):
        obj = LLMChat()
    obj._streams_by_id = {}
    obj._streams_by_chat = {}
    obj._streams_lock = threading.Lock()
    obj.tool_engine = MagicMock()          # StreamingChat.__init__ reads it
    obj.session_manager = MagicMock()
    obj.session_manager.get_active_chat_name.return_value = 'trinity'
    return obj


def test_exclusive_refuses_while_chat_has_live_stream(llm):
    llm.begin_stream(exclusive=True)
    with pytest.raises(ChatBusy) as ei:
        llm.begin_stream(exclusive=True)
    assert ei.value.chat_name == 'trinity'
    assert len(llm._streams_by_id) == 1, "refused stream must not register"


def test_exclusive_refuses_even_when_first_was_non_exclusive(llm):
    """A wake/REST turn (chat() lane, non-exclusive) still occupies the chat
    for a typed send — the interleave is the same regardless of the door."""
    llm.begin_stream()
    with pytest.raises(ChatBusy):
        llm.begin_stream(exclusive=True)


def test_cancelled_stream_occupies_until_its_writes_are_done(llm, monkeypatch):
    """Stop→immediate-Send (release hunt 2026-11-06): a stopped stream mid-tool
    still writes its tool result and closes its cycle; a new turn admitted
    before that landed between its call and its result. It holds the chat
    until writes_done - the inbox requeues the Send - and a tool that never
    returns holds it CANCEL_GRACE_S at most."""
    import core.chat.chat as cc
    from core.chat.chat import ChatBusy
    s, _, _ = llm.begin_stream(exclusive=True)
    assert llm.cancel_streams(chat_name='trinity') == 1
    with pytest.raises(ChatBusy):
        llm.begin_stream(exclusive=True)             # still writing
    s.writes_done = True
    stream2, sid2, _ = llm.begin_stream(exclusive=True)
    assert sid2 in llm._streams_by_id and stream2.cancel_flag is False
    # a hung tool: the grace lets the chat go
    stream2.cancel_flag = True
    now = [100.0]
    monkeypatch.setattr(cc.time, 'monotonic', lambda: now[0])
    assert llm.chat_free('trinity') is False
    now[0] += cc.CANCEL_GRACE_S + 1
    assert llm.chat_free('trinity') is True


def test_exclusive_releases_after_end_stream(llm):
    _, sid, chat = llm.begin_stream(exclusive=True)
    llm.end_stream(sid, chat)
    llm.begin_stream(exclusive=True)      # no raise


def test_exclusive_scoped_per_chat(llm):
    """A live turn on the active chat doesn't block a phone stream on its
    own chat (explicit chat_name), and vice versa."""
    llm.begin_stream(exclusive=True)                      # active: trinity
    llm.begin_stream('phone-line-1', exclusive=True)      # different chat
    assert {chat for _person, chat in llm._streams_by_chat} == {'trinity', 'phone-line-1'}


def test_non_exclusive_lanes_unaffected(llm):
    """chat() consumer + conversation driver pass no flag — their concurrency
    contract is unchanged this wave."""
    llm.begin_stream()
    llm.begin_stream()
    llm.begin_stream('phone-line-1')
    assert len(llm._streams_by_id) == 3


def test_chat_free_is_begin_streams_own_rule(llm):
    """The inbox's idle hint asks THIS (2026-10-08): a live stream occupies the
    chat; past llm_done it is an audio tail and the chat is free; cancelled is
    free once its writes are done. The session counters it used to read stay
    up through the tail - the line waited for her voice, not her words."""
    assert llm.chat_free('trinity') is True
    s, sid, _ = llm.begin_stream(exclusive=True)
    assert llm.chat_free('trinity') is False
    s.llm_done = True
    assert llm.chat_free('trinity') is True
    assert llm.chat_free('other') is True
    s.llm_done = False
    s.cancel_flag = True
    assert llm.chat_free('trinity') is False         # stopped, still writing
    s.writes_done = True
    assert llm.chat_free('trinity') is True


def test_the_next_turn_mutes_a_typed_turns_tail_even_when_pinned(llm):
    """A typed turn whose view moved runs pinned (target_chat set, operator_lane).
    Its tail is the operator's own voice: the next typed turn on that chat cuts
    it, like an unpinned web tail. A phone/driver tail (target_chat, no operator
    lane) is still never muted by a web send (E1#4)."""
    llm.session_manager.get_active_chat_name.return_value = 'elsewhere'
    pinned, sid, _ = llm.begin_stream(chat_name='trinity', exclusive=True, operator=True)
    pinned.operator_lane = True
    pinned.llm_done = True
    pinned.stop_tts = MagicMock()
    phone, psid, _ = llm.begin_stream(chat_name='phone-1', exclusive=True)
    phone.llm_done = True
    phone.stop_tts = MagicMock()
    llm.begin_stream(chat_name='trinity', exclusive=True, operator=True)
    llm.begin_stream(chat_name='phone-1', exclusive=True)
    pinned.stop_tts.assert_called_once()
    phone.stop_tts.assert_not_called()


def test_simultaneous_exclusive_sends_exactly_one_wins(llm):
    """Check + register are one critical section: N racing sends → 1 stream."""
    n = 12
    gate = threading.Barrier(n)
    wins, refusals = [], []

    def go():
        gate.wait()
        try:
            wins.append(llm.begin_stream(exclusive=True)[1])
        except ChatBusy:
            refusals.append(1)

    threads = [threading.Thread(target=acting.carry(go)) for _ in range(n)]     # each send is a person's, as a request's is
    for t in threads: t.start()
    for t in threads: t.join()
    assert len(wins) == 1
    assert len(refusals) == n - 1
    assert len(llm._streams_by_id) == 1


# ─── route-level ────────────────────────────────────────────────────────────

def test_stream_route_queues_when_busy_closes_and_the_tab_follows_by_ticket(client, mock_system, monkeypatch):
    """Inbox (2026-10-06, wave I-2): a typed turn on a busy chat is no longer
    bounced with a 409 - it waits its turn. The body opens with the ticket, says
    `queued` (position) and CLOSES (2026-10-08: no socket is held while a turn
    waits - six held sockets hit the browser's per-host cap). When the turn
    starts the bus says so by ticket, and /api/chat/attach by ticket replays
    it from the start."""
    from core.chat import inbox
    from core.routes import chat as route
    monkeypatch.setattr(inbox, 'BACKOFF_MIN', 0.2)     # the wait must outlast the route's 0.25 s grace
    monkeypatch.setattr(inbox, 'BACKOFF_MAX', 0.2)
    bus = []
    monkeypatch.setattr(route, 'publish', lambda name, data=None, **kw: bus.append((name, data, kw)))
    c, csrf = client
    stream = MagicMock()
    stream.cancel_flag = False
    stream.ephemeral = False
    stream.llm_done = False
    stream.chat_stream.return_value = iter([
        {"type": "content", "text": "later"},
        {"type": "final", "text": "later", "cancelled": False, "error": False},
    ])
    # a live turn wins the race three times, then the chat is free
    mock_system.llm_chat.begin_stream.side_effect = [ChatBusy('trinity'), ChatBusy('trinity'),
                                                     ChatBusy('trinity'), (stream, 'sid1', 'trinity')]
    mock_system.llm_chat.session_manager.get_active_chat_name.return_value = 'trinity'
    mock_system.llm_chat.session_manager.is_chat_hidden.return_value = False
    mock_system.llm_chat.session_manager.read_chat_settings.return_value = {}
    r = c.post('/api/chat/stream', json={'text': 'hi'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200
    lines = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith('data: ')]
    # the turn's identity first (a dropped socket reattaches by it), then the queue - and nothing else
    assert lines[0]['type'] == 'ticket' and lines[0]['ticket']
    assert lines[1]['type'] == 'queued' and lines[1]['ticket'] == lines[0]['ticket'] and lines[1]['position'] == 1
    assert len(lines) == 2
    ticket = lines[0]['ticket']
    # the drainer runs it; the bus names the ticket (never the chat) when it starts
    deadline = time.time() + 5
    while time.time() < deadline and not any(n == 'inbox_ticket' and d.get('state') == 'started' for n, d, _ in bus):
        time.sleep(0.05)
    started = [d for n, d, kw in bus if n == 'inbox_ticket' and d.get('state') == 'started']
    assert started and started[0]['ticket'] == ticket and 'chat' not in started[0]
    assert all(kw.get('ephemeral') for n, d, kw in bus if n == 'inbox_ticket')
    # the owner follows: the ring replays from the start (no head viewer was attached for a closed socket)
    e = route._ticket_lookup(ticket)
    assert e['turn'] is not None and e['turn'].done.wait(5)
    r = c.post('/api/chat/attach', json={'ticket': ticket, 'since': 0}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200
    follow = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith('data: ')]
    assert follow[0]['type'] == 'attached'
    assert any(l.get('type') == 'content' and l.get('text') == 'later' for l in follow)
    assert follow[-1].get('done') is True
    assert mock_system.llm_chat.begin_stream.call_count == 4


def test_the_web_door_frees_the_inbox_lane_at_llm_done_not_at_the_end_of_the_tail(client, mock_system, monkeypatch):
    """Krem, server Sapph 2026-10-08: he asked for a three-paragraph story,
    queued three messages, and they popped only after he stopped her TTS. The
    web door's item must return when her WORDS end (llm_done) while the
    streaming-TTS tail is still on the wire; begin_stream counts a tail as free
    and preempts it, the browser cuts over on the next tts_stream_start."""
    from core.chat import inbox
    from core.routes import chat as route
    monkeypatch.setattr(route, 'publish', lambda name, data=None, **kw: None)
    c, csrf = client
    stream = MagicMock()
    stream.cancel_flag = False
    stream.ephemeral = False
    stream.llm_done = False
    tail_gate, lane_free, seen = threading.Event(), threading.Event(), {}

    def engine():
        yield {"type": "content", "text": "a story"}
        stream.llm_done = True
        yield {"type": "llm_done", "tts_streamed": True}
        tail_gate.wait(5)                                  # the audio tail, held by the test
        yield {"type": "tts_stream_end", "stream_id": "s1"}
        yield {"type": "final", "text": "a story", "cancelled": False, "error": False}

    stream.chat_stream.return_value = engine()
    mock_system.llm_chat.begin_stream.return_value = (stream, 'sid1', 'trinity')
    mock_system.llm_chat.session_manager.get_active_chat_name.return_value = 'trinity'
    mock_system.llm_chat.session_manager.is_chat_hidden.return_value = False
    mock_system.llm_chat.session_manager.read_chat_settings.return_value = {}
    real_run = inbox._run

    def run_and_tell(ch, picked):
        real_run(ch, picked)
        lane_free.set()                                    # the drainer got its lane back
    monkeypatch.setattr(inbox, '_run', run_and_tell)

    def watcher():
        seen['freed_during_tail'] = lane_free.wait(5)      # must happen while the gate still holds the tail
        tail_gate.set()
    threading.Thread(target=watcher, daemon=True).start()
    r = c.post('/api/chat/stream', json={'text': 'tell me a story'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200
    lines = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith('data: ')]
    assert any(l.get('type') == 'llm_done' for l in lines) and lines[-1].get('done') is True
    assert seen.get('freed_during_tail') is True, "the lane waited for the tail to end"


def test_stream_route_returns_409_error_json_when_the_inbox_refuses(client, mock_system, monkeypatch):
    """The 409 lane survives for a chat that cannot take the turn at all (a
    sealed chat): {"error"} shape, the frontend toast reads err.error. A FULL
    inbox is no longer one of those for a person: the depth cap counts machine
    items only (Krem: typed-while-busy is never refused; 2026-10-07)."""
    from core.chat import inbox
    c, csrf = client
    monkeypatch.setattr(inbox, 'DEPTH_MAX', 0)
    mock_system.llm_chat.session_manager.get_active_chat_name.return_value = 'trinity'
    mock_system.llm_chat.session_manager.is_chat_hidden.return_value = True
    r = c.post('/api/chat/stream', json={'text': 'hi'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 409
    assert 'sealed' in r.json()['error']
    mock_system.web_active_inc.assert_not_called()
    mock_system.llm_chat.end_stream.assert_not_called()


def test_stream_route_opts_into_exclusive(client, mock_system):
    c, csrf = client
    stream = MagicMock()
    stream.cancel_flag = False
    stream.ephemeral = False
    stream.chat_stream.return_value = iter([
        {"type": "content", "text": "hello"},
        {"type": "final", "text": "hello", "cancelled": False, "error": False},
    ])
    mock_system.llm_chat.session_manager.get_active_chat_name.return_value = 'trinity'
    mock_system.llm_chat.begin_stream.return_value = (stream, 'sid1', 'trinity')
    r = c.post('/api/chat/stream', json={'text': 'hi'},
               headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200
    assert '"done": true' in r.text
    # by NAME - the chat the turn was queued on, pointer-bound while it is
    # still the active one, pinned once the pointer moved (2026-10-07)
    mock_system.llm_chat.begin_stream.assert_called_once_with(chat_name='trinity', exclusive=True, operator=True)
    mock_system.llm_chat.end_stream.assert_called_once_with('sid1', 'trinity')


def test_stopped_stream_cleanup_never_stamps_a_newer_turns_tool_calls():
    """Release hunt 2026-11-06: the finally's cleanup picked the LAST tool_calls
    row - a newer turn's - and wrote '[Cancelled by user]' for its calls. It
    closes only the ids this stream wrote."""
    from core.chat.chat_streaming import StreamingChat
    main = MagicMock()
    msgs = [{'role': 'assistant', 'tool_calls': [{'id': 'old1', 'function': {'name': 'f'}}]},
            {'role': 'user', 'content': 'next'},
            {'role': 'assistant', 'tool_calls': [{'id': 'new1', 'function': {'name': 'g'}}]}]
    main.session_manager._effective_chat.return_value.messages = msgs
    s = StreamingChat(main)
    s._my_tool_ids = {'old1'}
    assert s._close_dangling_tool_calls() is False
    main.session_manager.add_tool_result.assert_not_called()
    s._my_tool_ids = {'new1'}
    assert s._close_dangling_tool_calls() is True
    main.session_manager.add_tool_result.assert_called_once_with('new1', 'g', '[Cancelled by user]')
