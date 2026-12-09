"""The turn's numbers under a reply (core/chat/display_format.py `_count_call`).

Every assistant row of a turn is stored with its own model call's usage; a
bubble showed the LAST row's, so a six-call turn whose first call read nothing
from the cache said "cache 99%" (Krem, 2026-12). The display fold adds `turn`:
the calls, the sums, and the first call apart. Made from the rows, so it holds
for old history, a forced final answer and a stopped turn."""
import copy

from core.chat.display_format import format_messages_for_display


def _meta(prompt=0, read=0, write=0, out=0, **more):
    tok = {"prompt": prompt, "content": out, "thinking": 0, "total": prompt + out, "estimated": False}
    if read:
        tok["cache_read_tokens"] = read
    if write:
        tok["cache_write_tokens"] = write
    return {"provider": "p", "model": "m", "tokens": tok, **more}


def _call(n, **usage):
    return [{"role": "assistant", "content": "", "metadata": _meta(**usage),
             "tool_calls": [{"id": f"t{n}", "function": {"name": "look", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"t{n}", "name": "look", "content": "seen"}]


def _final(text="done", **usage):
    return {"role": "assistant", "content": text, "metadata": _meta(**usage)}


def _bubbles(rows):
    return [m for m in format_messages_for_display(rows) if m["role"] == "assistant"]


def test_six_calls_first_one_cold():
    rows = [{"role": "user", "content": "go"}]
    rows += _call(1, prompt=20000, out=100)                       # nothing read from the cache
    for n in range(2, 6):
        rows += _call(n, prompt=200, read=19800, out=200)
    rows.append(_final(prompt=200, read=19800, out=300))
    [b] = _bubbles(rows)
    assert b["metadata"]["tokens"]["cache_read_tokens"] == 19800          # the last call's own, as before
    assert b["metadata"]["turn"] == {
        "calls": 6, "prompt": 21000, "cache_read": 99000, "cache_write": 0, "completion": 1200,
        "first": {"prompt": 20000, "cache_read": 0, "cache_write": 0}}


def test_one_call_is_a_turn_of_one():
    [b] = _bubbles([{"role": "user", "content": "hi"}, _final(prompt=300, read=9700, write=40, out=12)])
    assert b["metadata"]["turn"] == {"calls": 1, "prompt": 300, "cache_read": 9700, "cache_write": 40,
                                     "completion": 12, "first": {"prompt": 300, "cache_read": 9700, "cache_write": 40}}


def test_the_stored_rows_are_never_written_to():
    rows = [{"role": "user", "content": "go"}] + _call(1, prompt=10, out=1) + [_final(prompt=20, out=2)]
    before = copy.deepcopy(rows)
    format_messages_for_display(rows)
    format_messages_for_display(rows)                              # twice: nothing accumulates across loads
    assert rows == before
    assert "turn" not in rows[-1]["metadata"]


def test_a_forced_final_and_a_stopped_turn_count_from_their_rows():
    """Neither path stamps the loop's own total (no `cumulative_tokens`)."""
    rows = [{"role": "user", "content": "go"}] + _call(1, prompt=1000, out=10) + _call(2, prompt=50, read=1000, out=10)
    rows.append(_final("(forced)", prompt=60, read=1100, out=30))
    [b] = _bubbles(rows)
    assert "cumulative_tokens" not in b["metadata"]
    assert b["metadata"]["turn"]["calls"] == 3 and b["metadata"]["turn"]["cache_read"] == 2100
    # stopped after its tool calls: the bubble ends on a tool-call row
    [b] = _bubbles([{"role": "user", "content": "go"}] + _call(1, prompt=1000, out=10) + _call(2, prompt=50, read=1000, out=10))
    assert b["metadata"]["turn"]["calls"] == 2 and b["metadata"]["turn"]["first"]["prompt"] == 1000


def test_two_turns_in_one_bubble_count_the_last():
    """No person's line between them (a task's answer after her own reply):
    the bubble wears the last row's metadata, so `turn` is the last turn's."""
    rows = [{"role": "user", "content": "go"}] + _call(1, prompt=5000, out=10) + [_final("one", prompt=100, read=5000, out=20)]
    rows += _call(2, prompt=7000, out=5) + [_final("two", prompt=10, read=7000, out=6)]
    [b] = _bubbles(rows)
    assert b["metadata"]["turn"] == {"calls": 2, "prompt": 7010, "cache_read": 7000, "cache_write": 0,
                                     "completion": 11, "first": {"prompt": 7000, "cache_read": 0, "cache_write": 0}}


def test_a_new_person_line_starts_a_new_count():
    rows = [{"role": "user", "content": "a"}] + _call(1, prompt=900, out=1) + [_final(prompt=1, read=900, out=1)]
    rows += [{"role": "user", "content": "b"}, _final(prompt=5, read=950, out=7)]
    first, second = _bubbles(rows)
    assert first["metadata"]["turn"]["calls"] == 2
    assert second["metadata"]["turn"] == {"calls": 1, "prompt": 5, "cache_read": 950, "cache_write": 0,
                                          "completion": 7, "first": {"prompt": 5, "cache_read": 950, "cache_write": 0}}


def test_a_room_counts_each_speaker_apart():
    rows = [{"role": "user", "content": "all"},
            {**_final("a", prompt=100, out=1), "speaker": "ada", "name": "Ada"},
            {**_final("b", prompt=200, read=50, out=2), "speaker": "bo", "name": "Bo"}]
    ada, bo = _bubbles(rows)
    assert ada["metadata"]["turn"]["prompt"] == 100 and ada["metadata"]["turn"]["calls"] == 1
    assert bo["metadata"]["turn"]["prompt"] == 200 and bo["metadata"]["turn"]["cache_read"] == 50


def test_rows_that_are_not_generations_carry_no_turn():
    # a row with metadata but no usage (an import, a plugin's row) after a real turn
    rows = [{"role": "user", "content": "go"}, _final(prompt=10, out=1),
            {"role": "assistant", "content": "imported", "metadata": {"source": "import"}}]
    [b] = _bubbles(rows)
    assert b["metadata"] == {"source": "import"}                   # not the turn before it, mislabelled
    # no metadata at all
    [b] = _bubbles([{"role": "user", "content": "go"}, {"role": "assistant", "content": "old row"}])
    assert "metadata" not in b
    # hand-edited junk counts as nothing and never raises
    junk = {"role": "assistant", "content": "x", "metadata": {"provider": "p", "tokens": {
        "prompt": "many", "content": None, "cache_read_tokens": -4, "cache_write_tokens": True}}}
    [b] = _bubbles([{"role": "user", "content": "go"}, junk])
    assert b["metadata"]["turn"] == {"calls": 1, "prompt": 0, "cache_read": 0, "cache_write": 0, "completion": 0,
                                     "first": {"prompt": 0, "cache_read": 0, "cache_write": 0}}
    for bad in ("text", ["list"], 7):
        [b] = _bubbles([{"role": "user", "content": "go"}, {"role": "assistant", "content": "x", "metadata": bad}])
        assert b["metadata"] == bad


# ── end to end, on the real loop (tests/turn_rig.py) ─────────────────────────

import pytest


@pytest.fixture
def rig(tmp_path, monkeypatch):
    import turn_rig
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def _recorded(monkeypatch):
    from core.chat import chat_streaming
    seen = []
    monkeypatch.setattr(chat_streaming.token_metrics, 'record',
                        lambda label, provider, model, kind, meta, estimated=False: seen.append(kind))
    return seen


def _last_bubble(rig):
    with rig._acting():
        rows = rig.sm.get_messages()
    return [m for m in format_messages_for_display(rows) if m["role"] == "assistant"][-1]


def test_a_real_turn_of_three_calls_is_folded_from_its_rows(rig, monkeypatch):
    seen = _recorded(monkeypatch)
    rig.open('open')
    rig.say({'tool': 'mind_save', 'args': {'what': 'a'}}, {'tool': 'mind_save', 'args': {'what': 'b'}}, 'done.')
    rig.web('save two things')
    turn = _last_bubble(rig)["metadata"]["turn"]
    assert turn["calls"] == 3 and turn["prompt"] == 3 and turn["completion"] == 3      # the rig's provider: 1 and 1 a call
    assert turn["first"] == {"prompt": 1, "cache_read": 0, "cache_write": 0}
    assert seen == ['tool_call', 'tool_call', 'conversation']


def test_a_turn_that_ran_out_of_tool_rounds_counts_its_forced_final_call(rig, monkeypatch):
    """MAX_TOOL_ITERATIONS is 6 in the rig. The forced final answer stamped no
    turn total and never reached the metrics table: one call short everywhere."""
    seen = _recorded(monkeypatch)
    rig.open('open')
    rig.say(*[{'tool': 'mind_save', 'args': {'what': str(n)}} for n in range(6)], 'I ran out of rounds.')
    out = rig.web('keep saving')
    assert out['final']['text'].endswith('I ran out of rounds.'), out
    bubble = _last_bubble(rig)
    assert "cumulative_tokens" not in bubble["metadata"]          # the forced path stamps none: the fold is the truth
    assert bubble["metadata"]["turn"]["calls"] == 7
    assert seen == ['tool_call'] * 6 + ['conversation']           # the seventh call is in the metrics now
