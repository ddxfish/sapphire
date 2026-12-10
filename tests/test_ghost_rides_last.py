"""The ghost rides LAST (2026-12-10).

The ghost is the app's own per-turn context: the time, the spice, plugin
lines (core/ghost_messages.py). It was a row INSIDE the turn's message list,
right before the person's message. The next turn's prompt then had the
person's old message where the old ghost had been, so every provider that
caches a prompt prefix read the whole previous turn again at full price, on
every turn.

Now it is in no list. budget.with_tail puts it at the END of each call's own
copy, so everything before it is the same from call to call and from turn to
turn. These tests hold that, lane by lane and provider by provider."""
from unittest.mock import patch

import pytest

import core.api_fastapi  # noqa: F401  (a route module imported alone trips a circular import)
import turn_rig
from core import ghost_messages
from core.chat import budget
from core.chat.llm_providers import openai_compat as oc
from core.chat.llm_providers.claude import ClaudeProvider
from core.ghost_messages import _ENVELOPE_FOOTER, _ENVELOPE_HEADER, row
from test_context_budget import Prov, chat_of, user
from test_execctx_retry import _build_ctx, _text_response, _tool_call_response

GHOST = row(f"{_ENVELOPE_HEADER}\n- Time: noon\n{_ENVELOPE_FOOTER}")


@pytest.fixture(autouse=True)
def clean():
    budget.forget()
    yield
    budget.forget()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def _compat():
    return oc.OpenAICompatProvider({'provider': 'openai', 'base_url': 'http://127.0.0.1:1234/v1', 'model': 'm', 'api_key': 'x'})


def _tool_round(i=1, result='RESULT'):
    return [{'role': 'assistant', 'content': '', 'tool_calls': [{'id': f'c{i}', 'type': 'function',
             'function': {'name': 'core_time', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': f'c{i}', 'name': 'core_time', 'content': result}]


# ── the tail itself ──

def test_the_tail_goes_last_and_the_turns_list_is_left_alone():
    msgs = [{'role': 'system', 'content': 's'}, user('hi')]
    out = budget.with_tail(msgs, [GHOST])
    assert out == msgs + [GHOST] and len(msgs) == 2 and out is not msgs
    after_tools = msgs + _tool_round()
    assert budget.with_tail(after_tools, [GHOST])[-1] is GHOST          # an assistant row WITH tool calls is no prefill


def test_a_prefill_stays_the_last_row():
    """An assistant row with no tool calls at the end is what the model
    continues from: providers key on it being last."""
    prefill = {'role': 'assistant', 'content': 'Sure,'}
    out = budget.with_tail([{'role': 'system', 'content': 's'}, user('hi'), prefill], [GHOST])
    assert out[-1] is prefill and out[-2] is GHOST and out[-3] == user('hi')


def _signed(i=1):
    """Her tool call with a signed thinking block, as Claude returns it."""
    called = _tool_round(i)
    called[0]['thinking_raw'] = [{'type': 'thinking', 'thinking': 'hm', 'signature': f'sig{i}'}]
    return called


def test_signed_thinking_pins_the_tail_where_it_was_when_the_block_was_made():
    """Claude signs a thinking block against every message before it, and the
    block goes back during the tool round. The re-check scout caught the first
    build moving the ghost from before that block to after the tool result:
    "bound to a different conversation", a 400 on Fable 5.2. Each call must be
    the call that made the block, plus rows appended after it."""
    turn = [{'role': 'system', 'content': 's'}, user('old'), {'role': 'assistant', 'content': 'yes'}, user('hi')]
    first = budget.with_tail(turn, [GHOST])
    assert first[-1] is GHOST
    turn += _signed(1)                                                  # the reply to `first`: signed against all of it
    second = budget.with_tail(turn, [GHOST])
    at = next(i for i, m in enumerate(second) if m.get('thinking_raw'))
    assert second[:at] == first and second[at:] == turn[-2:]            # nothing before the signed block moved
    turn += _signed(2)
    third = budget.with_tail(turn, [GHOST])
    assert third[:len(second)] == second and third[len(second):] == turn[-2:]
    assert sum(1 for m in third if m.get('_ghost')) == 1


def test_a_first_step_without_thinking_leaves_the_tail_at_the_end_until_one_is_signed():
    turn = [{'role': 'system', 'content': 's'}, user('hi'), *_tool_round(1)]
    second = budget.with_tail(turn, [GHOST])
    assert second[-1] is GHOST                                          # nothing signed yet: the end
    turn += _signed(2)                                                  # signed against `second`
    third = budget.with_tail(turn, [GHOST])
    at = next(i for i, m in enumerate(third) if m.get('thinking_raw'))
    assert third[:at] == second and third[at:] == turn[-2:]


def test_an_earlier_turns_signed_block_pins_nothing():
    """Only this turn's rows count: the scan stops at the row the person wrote."""
    msgs = [{'role': 'system', 'content': 's'}, user('before'), *_signed(1), {'role': 'assistant', 'content': 'done'}, user('hi')]
    assert budget.with_tail(msgs, [GHOST])[-1] is GHOST
    cue = {'role': 'user', 'content': 'Answer now.', '_inject': True}  # the app's own row is not the person's: the scan goes on
    pinned = budget.with_tail([{'role': 'system', 'content': 's'}, user('hi'), *_signed(1), cue], [GHOST])
    assert [m.get('_ghost') or m['role'] for m in pinned] == ['system', 'user', True, 'assistant', 'tool', 'user']


def test_no_tail_is_the_list_as_it_was():
    msgs = [{'role': 'system', 'content': 's'}, user('hi')]
    for nothing in (None, [], [None], ['text'], [0]):
        assert budget.with_tail(msgs, nothing) == msgs


def test_fit_counts_the_tail_and_never_cuts_it():
    msgs, live = chat_of(400)
    bare = budget.fit(msgs, None, Prov(56320), 'lmstudio', 'qwen', 4096, chat='a', live=live)
    big = row(_ENVELOPE_HEADER + '\n' + 'word ' * 2000 + '\n' + _ENVELOPE_FOOTER)
    f = budget.fit(msgs, None, Prov(56320), 'lmstudio', 'qwen', 4096, chat='b', live=live, tail=[big])
    assert f.out_of_view > 0                                            # the chat really was cut
    assert f.messages[-1] is big and f.messages[-2] is live             # ... and the tail and the person's row were not
    assert f.out_of_view > bare.out_of_view                             # its tokens were counted: more history had to go
    assert f.estimate + f.max_tokens <= 56320
    assert not any(m.get('_ghost') for m in msgs)                       # never written into the caller's list


def test_a_tail_too_big_for_the_window_is_a_full_context_not_a_silent_cut():
    live = user('now')
    huge = row(_ENVELOPE_HEADER + '\n' + 'word ' * 20000)
    with pytest.raises(budget.ContextFull):
        budget.fit([{'role': 'system', 'content': 's'}, live], None, Prov(8000), 'k', 'm', 1024, live=live, tail=[huge])


# ── the chat lane, through the real engine ──

def _bare(messages):
    return [m for m in messages if not m.get('_ghost')]


def _up_to_the_ghost(sent):
    """The request an OpenAI-shaped provider really sends for `sent`, cut where
    the ghost's text begins: what a prefix cache can still read next time."""
    wire = _compat()._sanitize_messages(sent)
    ghost = '\n\n' + sent[-1]['content']
    assert wire[-1]['content'].endswith(ghost), wire[-1]              # folded onto the last row, at its end
    assert sum(str(m.get('content')).count(_ENVELOPE_HEADER) for m in wire) == 1
    return wire[:-1] + [{**wire[-1], 'content': wire[-1]['content'][:-len(ghost)]}], wire


def test_every_call_ends_on_the_ghost_and_the_prefix_never_changes(rig):
    """Turn 1 calls a tool, turn 2 is plain. Held on the REAL wire of an
    OpenAI-shaped provider, ghost and all: everything a call sends before its
    ghost's first word is the start of the next call, inside a turn and
    across turns. That is the whole point: a prefix cache reads all of it."""
    rig.say({'tool': 'core_time', 'args': {'what': 'now'}}, 'It is three.')
    rig.web('what time is it')
    rig.web('thanks')
    calls = [c['messages'] for c in rig.calls]
    assert len(calls) == 3
    for sent in calls:
        assert sent[-1].get('_ghost') is True and sent[-1].get('_inject') is True
        assert sent[-1]['content'].startswith(_ENVELOPE_HEADER) and sent[-1]['content'].endswith(_ENVELOPE_FOOTER)
        assert sum(1 for m in sent if m.get('_ghost')) == 1
    (first, _), (after_tool, wire2), (next_turn, wire3) = (_up_to_the_ghost(sent) for sent in calls)
    assert first[-1]['role'] == 'user' and first[-1]['content'] == 'what time is it'
    assert wire2[:len(first)] == first and len(wire2) == len(first) + 2                    # + her tool call, + its result
    assert after_tool[-1]['role'] == 'tool' and wire2[-1]['content'].startswith(after_tool[-1]['content'] + '\n\n')
    assert wire3[:len(after_tool)] == after_tool                                           # the whole tool turn, read again from cache
    assert next_turn[len(after_tool):] == [{'role': 'assistant', 'content': 'It is three.'},
                                           {'role': 'user', 'content': 'thanks'}]


def test_the_ghost_is_built_once_a_turn_however_many_calls(rig, monkeypatch):
    """A plugin on `ghost_inject` may tick a journal (the game room does): once
    per turn, never once per model call."""
    real, built = ghost_messages.build_ghost_message, []
    monkeypatch.setattr(ghost_messages, 'build_ghost_message', lambda *a, **k: (built.append(a[2]), real(*a, **k))[1])
    rig.say({'tool': 'core_time', 'args': {'what': 'now'}}, {'tool': 'core_time', 'args': {'what': 'now'}}, 'It is three.')
    rig.web('what time is it')
    assert len(rig.calls) == 3 and built == ['what time is it']
    ghosts = {c['messages'][-1]['content'] for c in rig.calls}
    assert len(ghosts) == 1                                             # the same row on every call of the turn


def test_the_ghost_is_never_stored(rig):
    rig.say({'tool': 'core_time', 'args': {'what': 'now'}}, 'It is three.')
    rig.web('what time is it')
    stored = rig.sm.get_messages_for_llm(context_limit=0)
    assert stored and not any(_ENVELOPE_HEADER in str(m.get('content')) for m in stored)
    assert [m['role'] for m in stored] == ['user', 'assistant', 'tool', 'assistant']


def test_an_inline_prefill_stays_last_with_the_ghost_before_it(rig):
    rig.web('finish my sentence', prefill='Sure,')
    sent = rig.calls[0]['messages']
    assert sent[-1] == {'role': 'assistant', 'content': 'Sure,'}
    assert sent[-2].get('_ghost') is True and sent[-3]['content'] == 'finish my sentence'


# ── the task lane ──

def _task(responses, settings=None):
    ctx, te = _build_ctx({'prompt': 'agent', 'toolset': 'x', 'inject_datetime': True, **(settings or {})}, responses)
    with patch('core.chat.history.count_tokens', return_value=10):
        ctx.run('hello', history_messages=[user('earlier'), {'role': 'assistant', 'content': 'yes'}])
    return ctx, [c[0][1] for c in te.call_llm_with_metrics.call_args_list]


def test_a_task_carries_the_ghost_at_the_end_of_every_round(monkeypatch):
    real, built = ghost_messages.build_ghost_message, []
    monkeypatch.setattr(ghost_messages, 'build_ghost_message', lambda *a, **k: (built.append(1), real(*a, **k))[1])
    ctx, calls = _task([_tool_call_response(), _tool_call_response('tc2'), _text_response('done.')])
    assert len(calls) == 3 and built == [1]
    for sent in calls:
        assert sent[-1].get('_ghost') is True and 'Time:' in sent[-1]['content']
        assert sum(1 for m in sent if m.get('_ghost')) == 1
    for a, b in zip(calls, calls[1:]):
        assert _bare(b)[:len(_bare(a))] == _bare(a)                     # each round starts with all of the one before
    assert _bare(calls[0])[-1] == user('hello')
    assert ctx.new_messages[0] == user('hello') and not any(m.get('_inject') for m in ctx.new_messages)


# ── OpenAI-shaped providers ──

def test_after_tool_results_the_ghost_joins_the_last_result():
    """A user row after tool rows is what strict chat templates refuse, and
    with the ghost at the end it would be there on every tool round."""
    msgs = [{'role': 'system', 'content': 's'}, user('hi'), *_tool_round(1, 'one'), *_tool_round(2, 'two'), GHOST]
    clean = _compat()._sanitize_messages(msgs)
    assert [m['role'] for m in clean] == ['system', 'user', 'assistant', 'tool', 'assistant', 'tool']
    assert clean[3]['content'] == 'one'
    assert clean[5]['content'] == 'two\n\n' + GHOST['content'] and clean[5]['tool_call_id'] == 'c2'
    assert msgs[5]['content'] == 'two'                                  # the turn's own row is not written on


def test_after_the_persons_row_the_ghost_joins_it_person_first():
    clean = _compat()._sanitize_messages([{'role': 'system', 'content': 's'}, user('hi'), GHOST])
    assert clean[-1] == {'role': 'user', 'content': 'hi\n\n' + GHOST['content']}
    assert clean[-1]['content'].endswith('Not a message to answer.]')


def test_only_the_ghost_folds_into_a_tool_result():
    """The forced final answer's cue is the app's row too (`_inject`), and it
    stays a row of its own after the results, as it always was."""
    cue = {'role': 'user', 'content': 'Answer now.', '_inject': True}
    clean = _compat()._sanitize_messages([{'role': 'system', 'content': 's'}, user('hi'), *_tool_round(), cue])
    assert clean[-1] == {'role': 'user', 'content': 'Answer now.'} and clean[-2]['content'] == 'RESULT'
    both = _compat()._sanitize_messages([{'role': 'system', 'content': 's'}, user('hi'), *_tool_round(), cue, GHOST])
    assert both[-1] == {'role': 'user', 'content': 'Answer now.\n\n' + GHOST['content']} and both[-2]['content'] == 'RESULT'


def test_no_key_of_the_apps_reaches_the_wire():
    for m in _compat()._sanitize_messages([{'role': 'system', 'content': 's'}, user('hi'), *_tool_round(), GHOST]):
        assert not any(k.startswith('_') for k in m)


# ── Claude: where the cached prefix ends ──

def _marked(msgs):
    return [i for i, m in enumerate(msgs)
            if isinstance(m.get('content'), list) and any(isinstance(b, dict) and b.get('cache_control') for b in m['content'])]


def _claude(msgs):
    ClaudeProvider._apply_history_cache_control(None, msgs, '5m')
    return _marked(msgs)


G = {'role': 'user', 'content': GHOST['content']}
RESULT = {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'RESULT'}]}
CALLED = {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'core_time', 'input': {}}]}


def _history():
    return [user('first'), {'role': 'assistant', 'content': 'first reply'}]


def test_claude_marks_the_persons_row_on_a_turns_first_call():
    msgs = _history() + [user('new'), dict(G)]
    assert _claude(msgs) == [2]
    assert msgs[3]['content'] == G['content']                           # the ghost is never marked: it differs every turn


def test_claude_marks_the_last_tool_result_on_a_later_call():
    msgs = _history() + [user('new'), dict(CALLED), {**RESULT, 'content': [dict(RESULT['content'][0])]}, dict(G)]
    assert _claude(msgs) == [4]
    assert msgs[4]['content'][-1]['cache_control'] == {'type': 'ephemeral'}


def test_claude_marks_the_persons_row_under_a_prefill():
    msgs = _history() + [user('new'), dict(G), {'role': 'assistant', 'content': 'Sure,'}]
    assert _claude(msgs) == [2]


def test_claude_with_documents_marks_the_history_too():
    """This turn's documents sit before the person's row and are gone from
    there next turn. Without a marker on the history before them, the next
    turn finds nothing it can read."""
    docs = user('[Reference Documents]\n\na page')
    msgs = _history() + [docs, user('new'), dict(G)]
    assert _claude(msgs) == [1, 3]
    assert msgs[2]['content'] == docs['content']
    later = _history() + [dict(docs), user('new'), dict(CALLED), {**RESULT, 'content': [dict(RESULT['content'][0])]}, dict(G)]
    assert _claude(later) == [1, 5]


def test_claude_with_the_ghost_pinned_by_signed_thinking():
    """After a signed block the ghost stays before it (budget.with_tail): the
    marker goes where it went before the ghost ever moved, and the person's
    row keeps one too (what the next turn can still read)."""
    thought = {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': 'hm', 'signature': 's'}, dict(CALLED['content'][0])]}
    msgs = _history() + [user('new'), dict(G), thought, {**RESULT, 'content': [dict(RESULT['content'][0])]}]
    assert _claude(msgs) == [2, 4]
    assert msgs[3]['content'] == G['content']
    assert 'cache_control' not in msgs[4]['content'][0] and msgs[4]['content'][-1]['type'] == 'tool_use'   # never on a thinking block


def test_claude_never_sends_more_than_four_markers_in_a_request():
    """The API's limit is four per request: system, tools, and these two."""
    p = ClaudeProvider({'base_url': 'https://api.anthropic.com', 'api_key': 'k', 'model': 'claude-sonnet-4', 'timeout': 60, 'enabled': True})
    system = p._build_system_blocks('You are Rig. ' * 50, None, True, True, '5m')
    tools = p._convert_tools([{'type': 'function', 'function': {'name': 'core_time', 'description': 'd', 'parameters': {'type': 'object', 'properties': {}}}}], True, '5m')
    msgs = _history() + [user('[Reference Documents]\n\na page'), user('new'), dict(CALLED),
                         {**RESULT, 'content': [dict(RESULT['content'][0])]}, dict(G)]
    p._apply_history_cache_control(msgs, '5m')
    count = lambda rows: sum(1 for r in rows for b in (r.get('content') if isinstance(r.get('content'), list) else [r]) if isinstance(b, dict) and b.get('cache_control'))
    assert isinstance(system, list) and count(system) == 1 and count(tools) == 1 and count(msgs) == 2


def test_claude_with_no_ghost_marks_as_it_always_did():
    assert _claude(_history() + [user('new')]) == [1]
    assert _claude([user('only')]) == []
    assert _claude([dict(G), user('only')]) == []                       # nothing but per-turn rows before the new one


def test_claude_one_hour_marker_and_never_more_than_two():
    msgs = _history() + [user('[Reference Documents]\n\na page'), user('new'), dict(G)]
    ClaudeProvider._apply_history_cache_control(None, msgs, '1h')
    marks = [b['cache_control'] for m in msgs if isinstance(m['content'], list) for b in m['content'] if b.get('cache_control')]
    assert marks == [{'type': 'ephemeral', 'ttl': '1h'}] * 2


def test_claude_keeps_the_ghost_a_row_of_its_own():
    """The marker finds the ghost by its first words, as a user row of its
    own: the conversion must not fold it into the row before it."""
    p = ClaudeProvider({'base_url': 'https://api.anthropic.com', 'api_key': 'k', 'model': 'claude-sonnet-4', 'timeout': 60, 'enabled': True})
    _, out, _, _ = p._convert_messages([{'role': 'system', 'content': 's'}, user('hi'), *_tool_round(), GHOST])
    assert out[-1] == {'role': 'user', 'content': GHOST['content']}
    assert out[-2]['content'][0]['type'] == 'tool_result'


# ── the words ──

def test_the_closer_says_it_is_not_a_message_to_answer():
    """After the fold it is the last thing she reads before she answers."""
    assert _ENVELOPE_FOOTER == '[End of system context. Not a message to answer.]'
    text = ghost_messages.build_ghost_message(None, {'spice_enabled': False, 'inject_datetime': True}, '', chat_name=None)
    assert text.startswith(_ENVELOPE_HEADER) and text.endswith(_ENVELOPE_FOOTER)


def test_the_page_still_finds_the_closer():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / 'interfaces/web/static/features/ghost-last.js').read_text(encoding='utf-8')
    assert "const FOOTER = '[End of system context';" in js and _ENVELOPE_FOOTER.startswith('[End of system context')

