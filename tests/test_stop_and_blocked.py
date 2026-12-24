"""Krem's chat-view checklist (2026-12):
- "Stop button on LLM isn't releasing ... so I dont have to f5 when I stop the LLM"
- "Display metadata in Chat for chats that blocked with classifier name"
and the side bug beside it: a reply kept from a turn that failed part way was
labelled "token limit" and its real reason never drew."""
import types
from pathlib import Path

import pytest

from core.chat import chat_streaming
from core.chat.llm_errors import explain, explain_block, explain_finish
from core.chat.llm_providers.base import BLOCK_FINISH, LLMResponse, block_details

STATIC = Path(__file__).resolve().parent.parent / 'interfaces' / 'web' / 'static'


def _src(rel):
    return (STATIC / rel).read_text(encoding='utf-8')


def _between(src, start, end):
    a = src.index(start)
    return src[a:src.index(end, a)]


# ── Stop gives the composer back ─────────────────────────────────────────────

def test_the_composer_is_released_in_one_place():
    """Stop called setProc(false), which cleared the abort slot; the send's own
    cleanup then found it owned nothing and never re-enabled Send. The hold
    and its release live in state.js now, and setProc(false) is the release."""
    state = _src('core/state.js')
    hold = _between(state, 'export function holdSend()', 'function freeSend()')
    assert 'sendHeld = true;' in hold and 'btn.disabled = true;' in hold and "setSendLabel('busy');" in hold
    free = _between(state, 'function freeSend()', 'export function setProc(')
    assert 'if (!sendHeld) return;' in free                       # the boot hold and a question card's lock are not ours
    assert 'btn.disabled = false;' in free and "setSendLabel('send');" in free
    proc = _between(state, 'export function setProc(proc) {', '\n}\n')
    off = proc[proc.index('} else {'):]
    assert 'freeSend();' in off and 'currentAbortController = null;' in off
    assert 'freeSend' not in proc[:proc.index('} else {')]         # only when the turn ENDS


def test_a_send_no_longer_keeps_its_own_copy_of_the_release():
    send = _src('handlers/send-handlers.js')
    arm = _between(send, 'const armLive = () => {', '};')
    assert 'holdSend();' in arm and 'sendBtn.disabled' not in arm and 'setSendLabel' not in arm
    release = _between(send, 'const release = () => {', '};')
    assert 'setProc(false);' in release and 'sendBtn.disabled' not in release and 'setSendLabel' not in release
    stop = _between(send, 'export async function handleStop() {', 'export async function triggerSendWithText')
    assert 'setProc(false);' in stop                               # Stop's own call is now enough
    # nobody else writes the button behind state.js's back while a turn runs
    assert 'sendBtn.disabled' not in send and 'setSendLabel' not in send


# ── a blocked reply says so ──────────────────────────────────────────────────

def test_a_stop_by_the_provider_is_explained_in_its_own_words():
    out = explain_block('refusal', {'category': 'cyber', 'explanation': 'This request  was flagged\nby a classifier.'})
    assert out == {'text': "The provider's safety check stopped this reply (cyber). "
                           "It said: This request was flagged by a classifier. Delete or reword the message that "
                           "led to it before going on, or the next replies may be stopped too.", 'category': 'cyber'}
    plain = explain_block('content_filter')
    assert plain == {'text': 'The provider stopped this reply (content_filter).', 'category': ''}
    assert explain_block('CONTENT_FILTER')['category'] == ''           # compared lower-case
    for fine in ('stop', 'end_turn', 'length', 'max_tokens', 'tool_calls', 'tool_use', '', None):
        assert explain_block(fine) is None
    long = explain_block('refusal', {'category': 'c' * 200, 'explanation': 'e' * 2000})
    assert len(long['category']) == 60 and len(long['text']) < 600    # their words are capped, never trusted for size
    # Claude's category and explanation can both be null (its docs): our own words then
    assert explain_block('refusal', {'category': None, 'explanation': None})['text'].startswith(
        'The provider stopped this reply (refusal). Delete or reword')
    assert explain_block('refusal', 'not a dict')['category'] == ''
    assert {'refusal', 'content_filter'} <= set(BLOCK_FINISH) and not set(BLOCK_FINISH) & {'stop', 'length', 'max_tokens'}


def test_claudes_stop_details_are_read_from_a_message_or_a_delta():
    msg = types.SimpleNamespace(stop_details=types.SimpleNamespace(type='refusal', category='bio', explanation='why'))
    assert block_details(msg) == {'category': 'bio', 'explanation': 'why'}
    assert block_details(types.SimpleNamespace(stop_details={'category': 'cyber', 'explanation': None})) == {'category': 'cyber'}
    assert block_details(types.SimpleNamespace(stop_details=None)) is None
    assert block_details(types.SimpleNamespace()) is None                # an SDK from before the field
    assert block_details(None) is None
    assert block_details(types.SimpleNamespace(stop_details=types.SimpleNamespace(category=None, explanation=None))) is None


def test_the_row_carries_the_block_and_a_ceiling_cut_says_it_is_one():
    meta = {'model': 'm'}
    resp = LLMResponse(content='', finish_reason='refusal', finish_details={'category': 'cyber', 'explanation': 'x'})
    chat_streaming._stamp_finish(meta, 'refusal', '', 'nope', response=resp)
    assert meta['finish'] == 'refusal' and meta['blocked']['category'] == 'cyber' and 'cutoff' not in meta
    plain = {}
    chat_streaming._stamp_finish(plain, 'stop', 'hello', 'nope', response=LLMResponse(content='hello', finish_reason='stop'))
    assert plain == {'finish': 'stop'}
    cut = {}
    chat_streaming._stamp_finish(cut, 'length', 'half a sent', 'nope')    # no response handed in: still fine
    assert cut['cutoff']['limit'] is True and 'blocked' not in cut
    assert explain_finish('length', False)['limit'] is True and explain_finish('stop', True) is None


def test_a_request_the_content_filter_refused_says_so():
    class Refused(Exception):
        status_code = 400
    out = explain(Refused("Error code: 400 - {'error': {'code': 'content_filter', 'message': 'The response was filtered'}}"))
    assert 'content filter refused this request' in out['text'] and out['known'] is True
    assert 'content_filter' in out['detail']                          # the provider's words stay under Details
    other = explain(Refused('Error code: 400 - something else entirely'))
    assert 'turned the request down (400)' in other['text'] and other['known'] is False


def test_the_page_draws_the_block_as_text_and_the_chip_only_for_a_real_ceiling():
    ui = _src('ui.js')
    note = _between(ui, 'const blocked = role', '// A reply kept from a turn')
    assert "createElem('div', { class: 'message-cutoff message-blocked row-note' }" in note
    assert 'innerHTML' not in note                                     # the provider's words, never as markup
    assert "const cutoff = typeof cutRaw === 'string' ? { text: cutRaw } : cutRaw;" in ui
    assert "(meta.cutoff.limit || meta.cutoff.go)" in ui                # an error-cut reply is not a "token limit"
    chip = _between(ui, 'if (blockedBy) line.appendChild(', '));')
    assert "blocked${blockedBy.category ? ': ' + blockedBy.category : ''}" in chip and 'innerHTML' not in chip


# ── end to end on the real loop ──────────────────────────────────────────────

@pytest.fixture
def rig(tmp_path, monkeypatch):
    import turn_rig
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def test_a_reply_the_safety_check_stopped_is_a_row_that_says_so(rig, monkeypatch):
    import turn_rig

    def stream(self, messages, tools=None, generation_params=None):
        self._record('stream', messages, tools, generation_params)
        yield {'type': 'content', 'text': 'Here is how you'}
        yield {'type': 'done', 'response': LLMResponse(
            content='Here is how you', finish_reason='refusal',
            usage={'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2},
            finish_details={'category': 'cyber', 'explanation': 'Stopped by a safety classifier.'})}
    monkeypatch.setattr(turn_rig.Recorder, 'chat_completion_stream', stream)
    rig.open('open')
    rig.web('tell me something')
    with rig._acting():
        row = rig.sm.get_messages()[-1]
    assert row['role'] == 'assistant' and row['content'] == 'Here is how you'    # the words before the stop stay
    blocked = row['metadata']['blocked']
    assert blocked['category'] == 'cyber' and 'It said: Stopped by a safety classifier. Delete or reword' in blocked['text']
    assert row['metadata']['finish'] == 'refusal'


# ── Stop keeps what she had ──────────────────────────────────────────────────

def _from_the_web_door(rig, monkeypatch):
    """The rig's turns are marked as the web door marks one a person typed (routes/chat.py: operator_lane)."""
    real = rig.chat.begin_stream

    def begin(*a, **kw):
        out = real(*a, **kw)
        out[0].operator_lane = True
        return out
    monkeypatch.setattr(rig.chat, 'begin_stream', begin)


def _stopped_mid(rig, monkeypatch, events):
    """A typed turn whose provider stream gives `events`, then is stopped
    (the Stop button: cancel_streams) before the stream ends."""
    import time
    import turn_rig
    from core.chat.llm_providers import call as llm_call
    pumps, real_init = [], llm_call.Pump.__init__

    def remembered(self, *a, **kw):
        pumps.append(self)
        real_init(self, *a, **kw)
    monkeypatch.setattr(llm_call.Pump, '__init__', remembered)

    def stream(self, messages, tools=None, generation_params=None):
        self._record('stream', messages, tools, generation_params)
        for ev in events:
            yield ev
        # The model's stream is read on a thread of its own now (llm_providers/call.py), so "then Stop"
        # means: once the turn HAS these pieces. (Pressed earlier, Stop drops what is still on its way.)
        end = time.monotonic() + 5
        while pumps[-1].handled < len(events) and time.monotonic() < end:
            time.sleep(0.005)
        assert pumps[-1].handled == len(events)
        with rig._acting():
            assert rig.chat.cancel_streams() == 1
        yield {'type': 'content', 'text': ' (never seen: the flag is read first)'}
    monkeypatch.setattr(turn_rig.Recorder, 'chat_completion_stream', stream)
    rig.open('open')
    out = rig.web('think hard about lighthouses')
    with rig._acting():
        return out, rig.sm.get_messages()


def test_a_stop_while_she_is_thinking_keeps_the_thinking(rig, monkeypatch):
    """With a reasoning model most Stops land here. Nothing was saved, and the
    bubble vanished from the page (found live on Purple, 2026-12)."""
    from core.chat.llm_errors import is_error_row
    out, rows = _stopped_mid(rig, monkeypatch, [{'type': 'thinking', 'text': 'A lighthouse is a tower. '},
                                                {'type': 'thinking', 'text': 'Its keeper is alone.'}])
    assert out['final']['cancelled'] is True
    row = rows[-1]
    assert row['role'] == 'assistant' and row['content'] == chat_streaming.STOPPED_THINKING
    assert row['thinking'] == 'A lighthouse is a tower. Its keeper is alone.'
    assert row['metadata'] == {'error': {'stopped': True}}
    assert is_error_row(row)                                       # a row for the person...
    with rig._acting():
        sent = rig.sm.get_messages_for_llm()
    assert [m['role'] for m in sent][-1] == 'user'                 # ...that the model is never sent
    assert chat_streaming.STOPPED_THINKING not in str(sent) and 'Its keeper is alone' not in str(sent)


def test_a_stop_mid_reply_still_keeps_the_words_as_a_reply(rig, monkeypatch):
    from core.chat.llm_errors import is_error_row
    out, rows = _stopped_mid(rig, monkeypatch, [{'type': 'thinking', 'text': 'plan it'},
                                                {'type': 'content', 'text': 'Once, on a rock,'}])
    row = rows[-1]
    assert row['content'] == 'Once, on a rock,' and row.get('thinking') == 'plan it'
    assert not is_error_row(row)                                   # a real reply: she reads it next turn


def test_a_stop_before_anything_at_all_leaves_the_reason(rig, monkeypatch):
    """There is no reply to keep, so the reason is kept: the person's message used to sit alone, as if
    nothing had been asked (Krem, 2026-12-24: "a stop reason of course"). For the person, never the model."""
    from core.chat.llm_errors import is_error_row
    _from_the_web_door(rig, monkeypatch)
    out, rows = _stopped_mid(rig, monkeypatch, [])
    assert out['final']['cancelled'] is True
    assert rows[-2]['role'] == 'user' and rows[-1]['role'] == 'assistant'
    assert rows[-1]['content'] == chat_streaming.STOPPED_EARLY and rows[-1]['metadata'] == {'error': {'stopped': True}}
    assert is_error_row(rows[-1])
    with rig._acting():
        sent = rig.sm.get_messages_for_llm()
    assert [m['role'] for m in sent][-1] == 'user' and chat_streaming.STOPPED_EARLY not in str(sent)


def test_a_stop_before_anything_on_a_turn_nobody_typed_leaves_no_row(rig, monkeypatch):
    """A call that was hung up, a barge-in, the house stopping a turn of hers: nobody's Stop button."""
    out, rows = _stopped_mid(rig, monkeypatch, [])
    assert rows[-1]['role'] == 'user' and out['final']['cancelled'] is True


def test_a_stop_that_lands_between_two_of_the_engines_events_still_keeps_what_she_had(rig, monkeypatch):
    """The turn runner used to close the engine at the first event it got after a Stop. When the Stop had
    landed between two events the engine gives back to back (the opening of her thinking, then its first
    words), the engine never reached its own save: the stopped reply was gone at the next reload."""
    import turn_rig
    from core.chat import turn as turn_mod
    from core.chat.llm_errors import is_error_row
    pressed = []
    real = turn_mod.Turn._fanout

    def fanout(self, ev):
        real(self, ev)
        # Stop, the moment the opening of her thinking has been shown: the engine's very next step is to
        # give the thinking's first words, with no look at the flag in between
        if not pressed and ev.get('type') == 'content' and '<think' in str(ev.get('text')):
            pressed.append(1)
            with rig._acting():
                assert rig.chat.cancel_streams() == 1
    monkeypatch.setattr(turn_mod.Turn, '_fanout', fanout)

    def stream(self, messages, tools=None, generation_params=None):
        self._record('stream', messages, tools, generation_params)
        yield {'type': 'thinking', 'text': 'A lighthouse is a tower.'}
        import time
        time.sleep(5)                                    # she is silent from here: Stop ends the wait
        yield {'type': 'content', 'text': 'never seen'}
    monkeypatch.setattr(turn_rig.Recorder, 'chat_completion_stream', stream)
    rig.open('open')
    with rig._acting():                                  # under the real turn runner, as the web door runs one
        live, sid, chat = rig.chat.begin_stream(exclusive=True)
        try:
            t = turn_mod.Turn(live, live.chat_stream('think hard about lighthouses'), label='race').start()
            assert t.done.wait(10), "the turn never ended"
        finally:
            rig.chat.end_stream(sid, chat)
    assert pressed == [1] and t.terminal == {'type': 'turn_end', 'cancelled': True, 'seq': t.terminal.get('seq')}
    with rig._acting():
        rows = rig.sm.get_messages()
    row = rows[-1]
    assert row['role'] == 'assistant' and row['content'] == chat_streaming.STOPPED_THINKING, "the stopped reply is gone"
    assert row['thinking'] == 'A lighthouse is a tower.' and is_error_row(row)


def test_the_page_paints_a_stop_as_a_stop_not_a_failure():
    ui = _src('ui.js')
    assert "if (failed.stopped) msgEl.classList.add('llm-stopped');" in ui
    css = _src('style.css')
    assert '.message.llm-error.llm-stopped .message-content {' in css


# ── a stopped turn that a newer turn outran writes nothing more (the 2.16.7 list, L326) ──

def test_admitting_a_new_turn_past_a_stopped_one_marks_it_outrun(rig):
    """After Stop, a tool that will not return holds its chat for the grace
    only; then the next turn is let in. The old stream is told so, in the
    same locked step, and only when it was stopped and still has rows to write."""
    with rig._acting():
        old, old_id, chat = rig.chat.begin_stream(exclusive=True)
        assert old.outrun is False
        old.cancel_flag = True
        old.__dict__['_cancel_seen'] = -1e9                 # its grace ran out long ago
        new, new_id, _ = rig.chat.begin_stream(exclusive=True)
        assert old.outrun is True and new.outrun is False
        rig.chat.end_stream(old_id, chat)
        # a stream that finished its writes, or was never stopped, is not marked
        new.cancel_flag, new.writes_done = True, True       # stopped, and every row already written
        third, third_id, _ = rig.chat.begin_stream(exclusive=True)
        assert new.outrun is False
        rig.chat.end_stream(new_id, chat), rig.chat.end_stream(third_id, chat)


def _tool_that_returns_late(rig, monkeypatch):
    """A turn that calls a tool; while the tool runs the person presses Stop,
    the grace runs out, and a newer turn writes its rows. Then the tool returns."""
    import turn_rig
    fm = rig.fm
    real = fm.execute_function
    seen = {}

    def slow(name, args, **kw):
        with rig._acting():
            mine = next(iter(rig.chat._streams_by_id.values()))
            mine.cancel_flag = True                                   # Stop
            mine.__dict__['_cancel_seen'] = -1e9                      # the grace is over
            newer, newer_id, chat = rig.chat.begin_stream(exclusive=True)
            rig.sm.add_user_message('the newer turn')
            rig.sm.add_assistant_final(content='the newer reply')
            rig.chat.end_stream(newer_id, chat)
            seen['outrun'] = mine.outrun
        return real(name, args, **kw)                                 # and only now the tool comes back
    monkeypatch.setattr(fm, 'execute_function', slow)
    rig.open('open')
    rig.say({'tool': 'mind_save', 'args': {'what': 'slow'}}, 'never asked for')
    out = rig.web('do the slow thing')
    with rig._acting():
        return out, rig.sm.get_messages(), seen


def test_a_tool_that_returns_after_a_newer_turn_writes_nothing_under_it(rig, monkeypatch):
    out, rows, seen = _tool_that_returns_late(rig, monkeypatch)
    assert seen['outrun'] is True and out['final']['cancelled'] is True
    assert [r['role'] for r in rows][-2:] == ['user', 'assistant']
    assert rows[-1]['content'] == 'the newer reply'                    # the newer turn's reply is still the last row
    after = rows[[r.get('content') for r in rows].index('the newer turn'):]
    assert not any(r['role'] == 'tool' for r in after)                # no late tool result, no "[Cancelled...]" filler
    assert 'Cancelled' not in str(after)
    # what the model is sent stays valid: the old call with no result is dropped from the view
    with rig._acting():
        sent = rig.sm.get_messages_for_llm()
    assert not any(m.get('tool_calls') for m in sent) and not any(m['role'] == 'tool' for m in sent)


def test_a_stop_with_no_newer_turn_still_closes_its_own_tool_cycle(rig, monkeypatch):
    """The guard only refuses a stream that was OUTRUN. An ordinary Stop keeps
    its tool's result and stays a whole turn (release hunt 2026-11-06)."""
    fm = rig.fm
    real = fm.execute_function

    def stop_during(name, args, **kw):
        with rig._acting():
            next(iter(rig.chat._streams_by_id.values())).cancel_flag = True
        return real(name, args, **kw)
    monkeypatch.setattr(fm, 'execute_function', stop_during)
    rig.open('open')
    rig.say({'tool': 'mind_save', 'args': {'what': 'x'}}, 'never asked for')
    rig.web('save it')
    with rig._acting():
        rows = rig.sm.get_messages()
    tools = [r for r in rows if r['role'] == 'tool']
    assert len(tools) == 1 and 'mind_save ran' in tools[0]['content']  # its real result, written as before


def test_a_stopped_reply_has_a_footer_that_says_stopped(rig, monkeypatch):
    out, rows = _stopped_mid(rig, monkeypatch, [{'type': 'content', 'text': 'Once, on a rock, a keeper lit'}])
    meta = rows[-1]['metadata']
    assert meta['stopped'] is True and meta['provider'] and meta['tokens']['estimated'] is True
    assert 'cumulative_tokens' not in meta
    ui = _src('ui.js')
    assert "if (meta.stopped) line.appendChild(" in ui


# ── the re-check's finds (Opus, 2026-12) ─────────────────────────────────────

def _web_lane(rig, text):
    """A typed turn as the REAL web lane runs it (core/chat/turn.py Turn._run):
    the wrapper stops reading at the first event it is handed after a Stop,
    and closes the engine there. turn_rig.web drains every event instead."""
    with rig._acting():
        stream, sid, chat = rig.chat.begin_stream(exclusive=True)
        gen = stream.chat_stream(text)
        try:
            for _ev in gen:
                if stream.cancel_flag and not stream.llm_done:
                    break
        finally:
            gen.close()
            rig.chat.end_stream(sid, chat)
        return rig.sm.get_messages()


def test_a_stop_during_a_tool_keeps_the_tools_real_result_on_the_web_lane(rig, monkeypatch):
    """The tool's row was written AFTER its event went out; the wrapper closed
    the engine at that event, so a tool that had really run (a memory saved, a
    mail sent) left "[Cancelled by user]" and the model was told it had not."""
    fm = rig.fm
    real = fm.execute_function

    def stop_during(name, args, **kw):
        with rig._acting():
            next(iter(rig.chat._streams_by_id.values())).cancel_flag = True
        return real(name, args, **kw)
    monkeypatch.setattr(fm, 'execute_function', stop_during)
    rig.open('open')
    rig.say({'tool': 'mind_save', 'args': {'what': 'kept'}}, 'never asked for')
    rows = _web_lane(rig, 'save it')
    tools = [r for r in rows if r['role'] == 'tool']
    assert len(tools) == 1 and 'mind_save ran' in tools[0]['content'], [r.get('content') for r in rows]
    assert '[Cancelled by user]' not in str(rows)


def test_the_remaining_late_writes_are_behind_the_same_guard():
    import inspect
    from core import cadence, commands
    from core.chat import chat_tool_calling
    src = inspect.getsource(chat_streaming.StreamingChat)
    add_user = src[src.index('def _add_user'):src.index('def _keep_partial')]
    assert 'if self._outrun("user row"):' in add_user
    assert 'if self._outrun("forced final answer"):' in src
    assert 'late=lambda' in src and 'if not self.outrun:' in src      # the text-tool path; the stray "typing ended"
    tool = inspect.getsource(chat_tool_calling)
    assert 'if late is not None and late():' in tool and 'history = image_sink = None' in tool
    # cadence's row drop counted the NEWER turn's rows as its own, and deleted them
    cad = inspect.getsource(cadence)
    assert "if not keep_prompt and getattr(stream, 'outrun', False):" in cad
    assert cad.index("getattr(stream, 'outrun', False)") < cad.index("dropped = _drop_last_turn(chat, 'thinking never finished'")
    assert "not getattr(s, 'outrun', False)" in inspect.getsource(commands._asking_streams)


def test_a_stop_after_a_tool_step_with_thinking_writes_no_second_thinking_row(rig, monkeypatch):
    """The tool-call row already holds that round's thinking. The break after
    the tools cleared the round's words and not its thinking, so the cancel
    path stored it again in a "Stopped while thinking" row, after a tool step
    that had finished. Then the next turn: its row follows a tool row, and
    goes out closed (tool -> user is refused by strict chat templates)."""
    import json
    import turn_rig
    fm = rig.fm
    real = fm.execute_function

    def stop_during(name, args, **kw):
        with rig._acting():
            next(iter(rig.chat._streams_by_id.values())).cancel_flag = True
        return real(name, args, **kw)
    monkeypatch.setattr(fm, 'execute_function', stop_during)
    usage = {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}
    turns = []

    def stream(self, messages, tools=None, generation_params=None):
        self._record('stream', messages, tools, generation_params)
        turns.append(1)
        if len(turns) == 1:
            yield {'type': 'thinking', 'text': 'I will save it first.'}
            yield {'type': 'tool_call', 'index': 0, 'id': 'call_1', 'name': 'mind_save',
                   'arguments': json.dumps({'what': 'x'})}
            yield {'type': 'done', 'response': LLMResponse(content='', finish_reason='tool_calls', usage=usage)}
            return
        yield {'type': 'content', 'text': 'fine.'}
        yield {'type': 'done', 'response': LLMResponse(content='fine.', finish_reason='stop', usage=usage)}
    monkeypatch.setattr(turn_rig.Recorder, 'chat_completion_stream', stream)
    rig.open('open')
    out = rig.web('save it')
    assert out['final']['cancelled'] is True
    with rig._acting():
        rows = rig.sm.get_messages()
    assert [r['role'] for r in rows][-2:] == ['tool', 'assistant'] and 'mind_save ran' in rows[-2]['content']
    assert rows[-1]['content'] == '[Cancelled during tool execution]'       # the step is closed by its own filler
    assert chat_streaming.STOPPED_THINKING not in [r.get('content') for r in rows]
    assert sum('I will save it first.' in str(r.get('thinking') or '') for r in rows) == 1


def test_a_turn_after_a_history_that_ends_on_a_tool_row_goes_out_closed(rig):
    """A crash mid-step, or the error row after a tool step deleted by the
    person, leaves history ending on a tool row. This turn's own row then
    followed it on the wire: tool -> user, refused by strict chat templates
    (Gemma, Mistral on LM Studio, llama.cpp, Ollama) until one failed turn
    had stored its row."""
    import turn_rig
    rig.open('open')
    with rig._acting():
        rig.sm.add_user_message('look it up')
        rig.sm.add_assistant_with_tool_calls('', [{'id': 'c1', 'type': 'function',
                                                   'function': {'name': 'mind_save', 'arguments': '{}'}}])
        rig.sm.add_tool_result('c1', 'mind_save', 'saved')
    rig.say('fine.')
    rig.web('and now?')
    sent = [m for m in turn_rig.Recorder.calls[-1]['messages'] if not m.get('_ghost')]
    roles = [m['role'] for m in sent]
    at = roles.index('tool')
    assert roles[at + 1:at + 3] == ['assistant', 'user'], roles
    assert sent[at + 1]['content'] == '(no response)'
    with rig._acting():
        stored = [r['role'] for r in rig.sm.get_messages()]
    assert stored == ['user', 'assistant', 'tool', 'user', 'assistant']       # the stand-in is on the wire only
