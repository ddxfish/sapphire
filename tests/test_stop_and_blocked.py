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
                           "It said: This request was flagged by a classifier.", 'category': 'cyber'}
    plain = explain_block('content_filter')
    assert plain == {'text': 'The provider stopped this reply (content_filter).', 'category': ''}
    assert explain_block('CONTENT_FILTER')['category'] == ''           # compared lower-case
    for fine in ('stop', 'end_turn', 'length', 'max_tokens', 'tool_calls', 'tool_use', '', None):
        assert explain_block(fine) is None
    long = explain_block('refusal', {'category': 'c' * 200, 'explanation': 'e' * 2000})
    assert len(long['category']) == 60 and len(long['text']) < 480    # their words are capped, never trusted for size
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
    assert blocked['category'] == 'cyber' and blocked['text'].endswith('It said: Stopped by a safety classifier.')
    assert row['metadata']['finish'] == 'refusal'


# ── Stop keeps what she had ──────────────────────────────────────────────────

def _stopped_mid(rig, monkeypatch, events):
    """A typed turn whose provider stream gives `events`, then is stopped
    (the Stop button: cancel_streams) before the stream ends."""
    import turn_rig

    def stream(self, messages, tools=None, generation_params=None):
        self._record('stream', messages, tools, generation_params)
        for ev in events:
            yield ev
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


def test_a_stop_before_anything_at_all_leaves_no_row(rig, monkeypatch):
    out, rows = _stopped_mid(rig, monkeypatch, [])
    assert rows[-1]['role'] == 'user' and out['final']['cancelled'] is True


def test_the_page_paints_a_stop_as_a_stop_not_a_failure():
    ui = _src('ui.js')
    assert "if (failed.stopped) msgEl.classList.add('llm-stopped');" in ui
    css = _src('style.css')
    assert '.message.llm-error.llm-stopped .message-content {' in css
