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

Four things in that picture were wrong on the day it was first taken, each
visible to one person, and each had a test below marked as an expected failure
that MUST fail (strict). R4-1 fixed them one at a time; each fix turned its
test green and changed exactly those lines of the golden (the diffs are in
tmp/v3/PART2.md).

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
# RETAKEN ONCE, 2026-12-07 (v3 rung 4-6d, leg 4a), for one key: `live_after.prompt` was a hash of the
# process-wide prompt cache, and is now a hash of the prompt the open chat's next turn builds (tests/turn_rig.py
# live). A key-by-key diff of the file before and after: 14 differences, every one that key, every one the same
# pair of hashes (the cache held the same prompt two ways: as stored, and with the names filled in after a spice
# turn-over; the build is always the stored text). No `calls`, `events`, `result` or other `live_after` key moved.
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


def a_voice_turn_in_the_open_chat(rig):
    """A satellite or the cadence names the chat even when it IS the open one:
    that turn is the open chat's own, and its spice turns over as if typed."""
    return [_step(rig, 'typed in the open chat', rig.web('one')),
            _step(rig, "a satellite's turn named for 'open', the chat on screen", rig.pinned('open', 'two, by voice')),
            _step(rig, 'typed in the open chat again', rig.web('three'))]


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
             typed_then_another_chats_turn_then_typed, a_voice_turn_in_the_open_chat, one_chat_through_two_lanes, a_task_in_the_background,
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
    # in a context of its own: a module fixture is set up once, on the main thread, and
    # what its turns set there (scopes, the tool context) would stay for every file after
    import contextvars
    taken = contextvars.copy_context().run(
        lambda: {s.__name__: _picture(tmp_path_factory, pytest.MonkeyPatch.context, s) for s in SCENARIOS})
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
    """The prompt store is this rig's own folder, and the app's own prompt
    state must be as it was once the rig is closed. (The chat switch used to
    SAVE the spice file on every switch: it writes no file now, v3 rung 4-6d.)"""
    from core import prompts, prompt_state
    real_dir = prompts.prompt_manager.USER_DIR
    before = (dict(prompt_state._assembled_state), dict(prompts.prompt_manager._monoliths))
    rig = turn_rig.Rig(tmp_path, monkeypatch)
    rig.web('hello')
    assert prompts.prompt_manager.USER_DIR == tmp_path / 'prompts' != real_dir
    rig.open('side')
    rig.open('open')
    assert not (tmp_path / 'prompts' / 'prompt_spices.json').exists(), "opening a chat writes no file"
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


# ── the four things in the first picture that were wrong (fixed in R4-1) ──

def _tools(step, call=0):
    return step['calls'][call]['tools']


def test_a_turn_in_another_chat_leaves_the_open_chats_spice_alone(pictures):
    """Was wrong until R4-1 (2026-12-05): a satellite's turn in a chat with
    spice off cleared the open chat's spice."""
    typed, satellite = pictures['a_turn_named_for_another_chat']
    assert typed['live_after']['spice'], "the open chat wears a spice after its own turn"
    assert satellite['live_after']['spice'] == typed['live_after']['spice']
    assert satellite['live_after']['next_spice'] == typed['live_after']['next_spice']


def _spice_sent(step):
    rows = [m['content'] for m in step['calls'][0]['messages'] if '- Spice: ' in str(m.get('content'))]
    return rows[0].split('- Spice: ')[1].splitlines()[0] if rows else None


def test_a_turn_in_another_chat_wears_its_own_spice_and_leaves_the_open_chats_alone(pictures):
    """Was wrong until R4-1 and R4-4 (2026-12): the other chat's turn ran the
    open chat's rail. It moved the open chat's spice on a turn early, and was
    itself sent a line from the OPEN chat's set. Krem's ruling (fork C): a
    chat that is not the open one wears a spice of its own, from its own set
    ('aside' keeps `dry`, which holds only tone lines) at its own rhythm."""
    first, tick, second = pictures['typed_then_another_chats_turn_then_typed']
    assert _spice_sent(tick) in turn_rig.SPICES['tone'], "its own set, which shares no line with the open chat's"
    assert tick['live_after']['spice'] == first['live_after']['spice'], "the open chat's spice is not touched"
    assert _spice_sent(second) == _spice_sent(first), "the open chat changes its spice every 2 turns of its OWN"


def test_the_tools_offered_follow_the_prompt_the_turn_wears(pictures):
    """Was wrong until R4-1 (2026-12-05): the filter read the mode of whatever
    chat was open, so these two were offered the assembled-only tool."""
    satellite = pictures['a_turn_named_for_another_chat'][1]
    task = pictures['a_task_in_the_background'][0]
    for step in (satellite, task):                    # both wear the monolith; 'open' (assembled) is on screen
        assert 'edit_whole' in _tools(step) and 'edit_pieces' not in _tools(step)


def test_the_one_order_is_the_toolset_then_its_extras_then_single_tools(rig):
    """Registry order here is core, story, mind, mode. A toolset later in the
    registry than its extras is where the two builders used to disagree."""
    fm = rig.fm
    names = lambda tools: [t['function']['name'] for t in tools or []]
    got = fm.resolve_tools(MOD + 'rig_story', [MOD + 'rig_core'], add_tools=['mind_find'], drop_tools=['core_note'],
                           mode='assembled')
    assert names(got) == ['story_act', 'story_look', 'core_time', 'mind_find']
    assert names(fm.resolve_tools(MOD + 'rig_story', [MOD + 'rig_core'], mode='assembled')) \
        == ['story_act', 'story_look', 'core_time', 'core_note']
    # the mode is the caller's, whatever prompt is live (an assembled one, in the rig)
    assert 'edit_whole' in names(fm.resolve_tools(MOD + 'rig_mode', mode='monolith'))
    assert 'edit_pieces' in names(fm.resolve_tools(MOD + 'rig_mode', mode='assembled'))
    assert 'edit_pieces' in names(fm.resolve_tools(MOD + 'rig_mode')), "no mode given: the live prompt's, as before"


def test_a_turn_named_for_the_open_chat_itself_still_turns_its_spice_over(pictures):
    """The gate is "a chat that is not the open one", not "a pinned lane": the
    cadence and every satellite pin their turn by name even on the open chat,
    and a voice conversation's spice must not freeze."""
    typed = [_spice_sent(step) for step in pictures['three_typed_turns']]
    mixed = [_spice_sent(step) for step in pictures['a_voice_turn_in_the_open_chat']]
    assert mixed == typed and len(set(mixed)) == 2, (typed, mixed)
    assert pictures['a_voice_turn_in_the_open_chat'][1]['calls'][0]['conversation'] == 'open'


def test_every_lane_that_resolves_tools_for_a_turn_says_which_prompt_mode():
    """The class, closed: a call to `resolve_tools` with no `mode=` filters by
    the open chat's prompt. Two callers only ask whether one tool, which no
    mode filters, is in a toolset; they are named here. A new caller gives the
    mode of the prompt it renders, or it fails this."""
    import ast
    root = Path(__file__).resolve().parent.parent
    only_ask_if_a_tool_is_there = {('core/room_guest.py', 'join'), ('core/plugins/discord/reminders.py', '_resolve_via_core')}
    bare = []
    for py in sorted((root / 'core').rglob('*.py')):
        rel = py.relative_to(root).as_posix()
        if '/tests/' in rel:
            continue
        tree = ast.parse(py.read_text(encoding='utf-8'))
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            for call in [n for n in ast.walk(fn) if isinstance(n, ast.Call)]:
                name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, 'id', '')
                if name in ('resolve_tools', '_resolve_toolset_tools') and not any(k.arg == 'mode' for k in call.keywords) \
                        and (rel, fn.name) not in only_ask_if_a_tool_is_there:
                    bare.append(f'{rel}:{call.lineno} in {fn.name}')
    assert not bare, bare


def test_one_chat_is_sent_one_tool_order_on_every_lane(pictures):
    """Was wrong until R4-1 (2026-12-05): typed into, a chat with extras sent
    its toolset then the extras; on every other lane, the union in registry
    order. One order now, the typed lane's, so most turns did not move."""
    typed, by_name = pictures['one_chat_through_two_lanes']
    plain = lambda step: [t for t in _tools(step) if not t.startswith('edit_')]    # those two are the test above
    assert sorted(plain(typed)) == sorted(plain(by_name)), "the same tools either way"
    assert plain(typed) == plain(by_name)
