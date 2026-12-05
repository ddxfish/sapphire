"""What a turn sends to the model, held word for word, lane by lane.

v3 rung 4 moves a turn's prompt, tools and voice from the state the chat
switch leaves in the process to a brain built for that turn. Nothing the model
is sent may change for one person, and the only honest way to say so is to
have the sent request on file. tests/turn_rig.py runs the real engine against
a recorder; this file drives it through each lane and compares what arrived
with tests/turn_golden.json, captured from the code as it stood BEFORE rung 4
(2026-12-05).

Each step also holds every EVENT the turn published, in order, with its payload
(the rig keeps them and delivers none). Rung 4 puts an owner on each event and
filters at the stream's door; what is published must not change on the way.

Each step also writes down HOW MANY calls reached the provider. A turn that
was refused or dropped sends nothing, and "nothing changed in what was sent"
would pass. The count is part of the picture.

Four things in that picture are known to be wrong today, each visible to one
person. They are in the golden as they are, and each has a test below marked
as an expected failure that MUST fail (strict): the step that fixes one turns
its test green and changes exactly those lines of the golden.

To take a new picture on purpose:
    TURN_GOLDEN_WRITE=1 pytest tests/test_turn_golden.py
and read the diff of the JSON like any other change to what she is told.
"""
import json
import os
from pathlib import Path

import pytest

import core.api_fastapi  # noqa: F401  (the switch lives there; a route module imported alone trips a circular import)
import turn_rig
from turn_rig import MOD

GOLDEN = Path(__file__).with_name('turn_golden.json')
TASK = {'prompt': 'rig_mono', 'toolset': 'all', 'inject_datetime': False}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


# ── the scenarios: each returns its steps, [{did, result, calls, live}] ──

def _step(rig, did, result):
    calls = rig.take()
    return {'did': did, 'result': result, 'calls_made': len(calls), 'calls': calls,
            'events': rig.take_events(), 'live_after': rig.live()}


def a_typed_turn(rig):
    return [_step(rig, 'typed in the open chat', rig.web('hello there'))]


def a_typed_turn_with_a_tool(rig):
    rig.say({'tool': 'core_time', 'args': {'what': 'now'}}, 'It is three.')
    return [_step(rig, 'typed in the open chat; she calls a tool and then answers', rig.web('what time is it'))]


def three_typed_turns(rig):
    """The spice turns over on its own rhythm (every 2 turns in this chat)."""
    return [_step(rig, f'typed turn {n}', rig.web(f'turn {n}')) for n in (1, 2, 3)]


def a_blocking_turn(rig):
    return [_step(rig, 'REST or the wake word, on the open chat', rig.blocking('hello from the kitchen'))]


def a_turn_named_for_another_chat(rig):
    first = _step(rig, 'typed in the open chat', rig.web('first'))
    return [first, _step(rig, "a satellite's turn in 'side' (a monolith, spice off) while 'open' is on screen",
                         rig.pinned('side', 'ping from the satellite'))]


def typed_then_another_chats_turn_then_typed(rig):
    return [_step(rig, 'typed in the open chat', rig.web('one')),
            _step(rig, "her cadence tick in 'aside' (spice on, its own set and rhythm)", rig.pinned('aside', 'tick')),
            _step(rig, 'typed in the open chat again', rig.web('two'))]


def one_chat_through_two_lanes(rig):
    rig.open('side')
    typed = _step(rig, "'side' is on screen and typed into", rig.web('typed here'))
    rig.open('open')
    return [typed, _step(rig, "'side' gets a turn by name while 'open' is on screen", rig.pinned('side', 'by name'))]


def a_task_in_the_background(rig):
    return [_step(rig, 'a scheduled task on a monolith prompt, no chat', rig.task(TASK, 'do the nightly thing'))]


def a_task_with_a_chats_history(rig):
    history = [{'role': 'user', 'content': 'earlier words'}, {'role': 'assistant', 'content': 'an earlier reply'}]
    settings = {**TASK, 'toolset': MOD + 'rig_mind', 'extra_toolsets': [MOD + 'rig_story']}
    return [_step(rig, 'a task that runs in a chat, with its history', rig.task(settings, 'carry on', history))]


def a_turn_for_a_chat_that_is_not_there(rig):
    return [_step(rig, 'a turn named for a chat that does not exist: refused, nothing sent',
                  rig.pinned('nowhere', 'is anyone there'))]


SCENARIOS = [a_typed_turn, a_typed_turn_with_a_tool, three_typed_turns, a_blocking_turn, a_turn_named_for_another_chat,
             typed_then_another_chats_turn_then_typed, one_chat_through_two_lanes, a_task_in_the_background,
             a_task_with_a_chats_history, a_turn_for_a_chat_that_is_not_there]


def _picture(tmp_path_factory, monkeypatch_factory, scenario):
    with monkeypatch_factory() as mp:
        rig = turn_rig.Rig(tmp_path_factory.mktemp(scenario.__name__), mp)
        try:
            return json.loads(json.dumps(scenario(rig), default=str))
        finally:
            rig.close()


@pytest.fixture(scope='module')
def pictures(tmp_path_factory):
    """Every scenario run on a rig of its own; with TURN_GOLDEN_WRITE the file is rewritten."""
    taken = {s.__name__: _picture(tmp_path_factory, pytest.MonkeyPatch.context, s) for s in SCENARIOS}
    if os.environ.get('TURN_GOLDEN_WRITE') == '1':
        GOLDEN.write_text(json.dumps(taken, indent=1, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf-8')
    return taken


@pytest.mark.parametrize('scenario', [s.__name__ for s in SCENARIOS])
def test_what_is_sent_is_what_was_sent_before(pictures, scenario):
    golden = json.loads(GOLDEN.read_text(encoding='utf-8'))
    assert scenario in golden, "a new scenario: take the picture with TURN_GOLDEN_WRITE=1 and read it"
    assert pictures[scenario] == golden[scenario]


def test_the_golden_holds_no_scenario_that_is_gone():
    assert set(json.loads(GOLDEN.read_text(encoding='utf-8'))) == {s.__name__ for s in SCENARIOS}


def test_the_rig_gives_the_same_picture_twice(pictures, tmp_path_factory):
    """Run again in the same process: nothing in a picture may depend on the
    clock, the dice, or what an earlier scenario left behind."""
    for scenario in SCENARIOS:
        again = _picture(tmp_path_factory, pytest.MonkeyPatch.context, scenario)
        assert again == pictures[scenario.__name__], scenario.__name__


def test_every_step_says_how_many_calls_reached_the_model(pictures):
    made = {name: [step['calls_made'] for step in steps] for name, steps in pictures.items()}
    assert made['a_typed_turn'] == [1] and made['a_typed_turn_with_a_tool'] == [2]
    assert made['a_turn_for_a_chat_that_is_not_there'] == [0], "a refused turn sends nothing, and the picture says so"
    assert all(n >= 1 for name, counts in made.items() if name != 'a_turn_for_a_chat_that_is_not_there' for n in counts)


def test_the_rig_touches_no_install_and_puts_the_app_back(tmp_path, monkeypatch):
    """The switch saves the spice file. It must be this rig's, and the app's
    own prompt state must be as it was once the rig is closed."""
    from core import prompts, prompt_state
    real_dir = prompts.prompt_manager.USER_DIR
    before = (dict(prompt_state._assembled_state), dict(prompts.prompt_manager._monoliths))
    rig = turn_rig.Rig(tmp_path, monkeypatch)
    rig.web('hello')
    assert prompts.prompt_manager.USER_DIR == tmp_path / 'prompts' != real_dir
    assert (tmp_path / 'prompts' / 'prompt_spices.json').exists(), "the switch's write landed in the rig's folder"
    rig.close()
    monkeypatch.undo()
    assert (dict(prompt_state._assembled_state), dict(prompts.prompt_manager._monoliths)) == before
    assert prompts.prompt_manager.USER_DIR == real_dir


def test_the_events_of_a_turn_are_in_the_picture(pictures):
    kinds = lambda step: [e['type'] for e in step['events']]
    tool_turn = pictures['a_typed_turn_with_a_tool'][0]
    assert kinds(tool_turn) == ['ai_typing_start', 'message_added', 'tool_executing', 'tool_complete',
                                'message_added', 'ai_typing_end']
    by_name = pictures['a_turn_named_for_another_chat'][1]
    assert {e['data'].get('chat') for e in by_name['events'] if e['type'].startswith('ai_typing')} == {'side'}
    assert all(e['data']['foreign'] for e in by_name['events'] if e['type'].startswith('ai_typing'))
    refused = pictures['a_turn_for_a_chat_that_is_not_there'][0]
    assert not any(e['type'] == 'message_added' for e in refused['events']), "a refused turn writes nothing"


def test_every_event_in_the_picture_is_on_the_event_table(pictures):
    """The two proof tools agree: nothing a turn publishes is missing from tests/event_table.json."""
    table = json.loads(Path(__file__).with_name('event_table.json').read_text(encoding='utf-8'))['events']
    seen = {e['type'] for steps in pictures.values() for step in steps for e in step['events']}
    assert seen and seen <= set(table), sorted(seen - set(table))


# ── the four things in the picture that are wrong today ──

def _tools(step, call=0):
    return step['calls'][call]['tools']


@pytest.mark.xfail(strict=True, reason="chat_streaming.py:621: any turn with no brain of its own runs the spice rail, "
                   "which writes the OPEN chat's spice from the other chat's settings (R4-1, the spice gate)")
def test_a_turn_in_another_chat_leaves_the_open_chats_spice_alone(pictures):
    typed, satellite = pictures['a_turn_named_for_another_chat']
    assert typed['live_after']['spice'], "the open chat wears a spice after its own turn"
    assert satellite['live_after']['spice'] == typed['live_after']['spice']
    assert satellite['live_after']['next_spice'] == typed['live_after']['next_spice']


def _spice_sent(step):
    rows = [m['content'] for m in step['calls'][0]['messages'] if '- Spice: ' in str(m.get('content'))]
    return rows[0].split('- Spice: ')[1].splitlines()[0] if rows else None


@pytest.mark.xfail(strict=True, reason="the same rail, seen from the other chat: its rhythm (every turn) moves the OPEN "
                   "chat's spice on a turn early (R4-1, the spice gate)")
def test_a_turn_in_another_chat_does_not_move_the_open_chats_spice_on(pictures):
    """What the other chat's turn should WEAR is Krem's to decide (nothing, the
    open chat's line as it stands, or a spice of its own from its own set). The
    picture holds what it wears today: a line from the OPEN chat's set, though
    'aside' keeps a set with nothing in common with it. This test is only the
    half that is wrong under every answer."""
    first, tick, second = pictures['typed_then_another_chats_turn_then_typed']
    assert _spice_sent(tick) in turn_rig.SPICES['length'], "today: the open chat's set, not its own ('tone')"
    assert tick['live_after']['spice'] == first['live_after']['spice']
    assert _spice_sent(second) == _spice_sent(first), "the open chat changes its spice every 2 turns of its OWN"


@pytest.mark.xfail(strict=True, reason="function_manager._apply_mode_filter reads the process-wide prompt mode: a turn or "
                   "task on a monolith is offered the assembled-only tool while an assembled prompt is on screen (R4-1)")
def test_the_tools_offered_follow_the_prompt_the_turn_wears(pictures):
    satellite = pictures['a_turn_named_for_another_chat'][1]
    task = pictures['a_task_in_the_background'][0]
    for step in (satellite, task):                    # both wear the monolith; 'open' (assembled) is on screen
        assert 'edit_whole' in _tools(step) and 'edit_pieces' not in _tools(step)


@pytest.mark.xfail(strict=True, reason="the live setter appends extras, resolve_tools returns registry order: one chat, two "
                   "tool orders, a full prompt-cache miss each time the lanes alternate (R4-1, one order)")
def test_one_chat_is_sent_one_tool_order_on_every_lane(pictures):
    typed, by_name = pictures['one_chat_through_two_lanes']
    plain = lambda step: [t for t in _tools(step) if not t.startswith('edit_')]    # those two are the test above
    assert sorted(plain(typed)) == sorted(plain(by_name)), "the same tools either way"
    assert plain(typed) == plain(by_name)
