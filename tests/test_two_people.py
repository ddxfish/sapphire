"""Two people, one process: the tables where they meet.

tests/module_tables.json sorts every in-memory table by whose it is. The ones
classed PERSON are keyed by a name both people can use (each has a chat called
`default`, a timer called `tea`), or hold one person's state with no key at
all. This file is the proof for the worst of them, in the order rung 4 takes
them (tmp/v3/RUNG4-RECON.md). Every test has the same shape:

    Alice does something. Bob, acting as himself, must not see it, take it,
    replace it or stop it.

A table still keyed by a bare name has its test marked an expected failure
that MUST fail (strict). The step that keys it by person turns the test green
and removes the mark. Rung 4-5 did that for what she is shown, the inbox, the
live turns, the tickets, the idle clock and her own armed turns, through
`acting.key(name)` (phone calls and devices: tests/test_conversation_manager.py,
tests/test_devices_voice.py); one
person alone sees no change (the turn golden and the whole suite hold that),
and a thread with nobody acting is noted and still reads the one person's
entry until the refusal is switched on (tests/test_acting.py).

The same `default` for both is the point: with different names every test
here would pass and prove nothing.
"""

import pytest

import core.api_fastapi  # noqa: F401  (import order: a route module alone trips a circular import)

XFAIL = dict(strict=True)


# ── perception: the latest camera frames or screen text for a chat ──

def test_what_alice_showed_her_chat_is_not_taken_by_bobs(two_people, monkeypatch):
    from core import perception
    monkeypatch.setattr(perception, '_inbox', {})
    with two_people.alice():
        perception.deposit('default', text='the page Alice has open', source='test')
    with two_people.bob():
        assert perception.peek('default') is None
        assert perception.take('default') is None
    with two_people.alice():
        assert perception.take('default')['text'] == 'the page Alice has open', "and it is still there for her"


# ── the inbox: what waits to be said to her in a chat ──

@pytest.fixture
def quiet_inbox(monkeypatch):
    """The inbox with no app behind it: nothing is refused and nothing drains."""
    from core.chat import inbox
    monkeypatch.setattr(inbox, '_chats', {})
    monkeypatch.setattr(inbox, '_refusal', lambda chat, lane='now': None)
    monkeypatch.setattr(inbox, '_chat_private', lambda chat: False)
    monkeypatch.setattr(inbox, '_is_room', lambda chat: False)
    monkeypatch.setattr(inbox, '_seat_room', lambda chat: '')
    monkeypatch.setattr(inbox, '_changed', lambda c: None)
    monkeypatch.setattr(inbox, '_drain', lambda c: None)
    return inbox


def test_what_waits_in_alices_chat_is_not_in_bobs_line(two_people, quiet_inbox):
    inbox = quiet_inbox
    with two_people.alice():
        hers = inbox.put('default', inbox.Item(text='a report for Alice', source='agent:test', coalesce=True))
    with two_people.bob():
        assert inbox.depth('default') == 0
        assert inbox.peek('default') == []
        assert inbox.position('default', hers.ticket) == 0
        his = inbox.put('default', inbox.Item(text='a report for Bob', source='agent:test', coalesce=True))
        assert [i['ticket'] for i in inbox.peek('default')] == [his.ticket], "his line holds his alone"
    with two_people.alice():
        assert [i['ticket'] for i in inbox.peek('default')] == [hers.ticket]


# ── live streams: the turns in flight, by chat ──

@pytest.fixture
def chat_engine(tmp_path, monkeypatch):
    import turn_rig
    rig = turn_rig.Rig(tmp_path, monkeypatch)
    yield rig.chat
    rig.close()


def test_alices_stop_does_not_cancel_bobs_turn_in_a_chat_of_the_same_name(two_people, chat_engine):
    with two_people.bob():
        his, sid, name = chat_engine.begin_stream('side')
    try:
        with two_people.alice():
            assert chat_engine.cancel_streams('side') == 0
        assert his.cancel_flag is False
    finally:
        chat_engine.end_stream(sid, name)


def test_stop_everything_means_everything_of_mine(two_people, chat_engine):
    with two_people.bob():
        his, sid, name = chat_engine.begin_stream('side')
    try:
        with two_people.alice():
            assert chat_engine.cancel_streams() == 0
        assert his.cancel_flag is False
    finally:
        chat_engine.end_stream(sid, name)


def test_a_turn_that_ends_on_another_thread_frees_its_own_persons_chat(two_people, chat_engine, monkeypatch):
    """A turn ends wherever its engine ended. Whose chat came free is read off
    the registration, never off who is acting at that moment."""
    from core.chat import inbox
    kicked = []
    monkeypatch.setattr(inbox, 'kick', lambda chat, person=None: kicked.append((person, chat)))
    with two_people.alice():
        _hers, a_sid, name = chat_engine.begin_stream('side')
    with two_people.bob():
        _his, b_sid, _ = chat_engine.begin_stream('side')
    try:
        chat_engine.end_stream(a_sid, name)             # as neither of them
        assert kicked == [('alice', 'side')], "her line is told, his is not"
        with two_people.alice():
            assert chat_engine.chat_busy('side') is False
        with two_people.bob():
            assert chat_engine.chat_busy('side') is True, "his turn is still his chat's"
    finally:
        chat_engine.end_stream(b_sid, name)
    assert chat_engine.any_streaming() is False


def test_the_house_closing_stops_every_persons_turn(two_people, chat_engine):
    """Shutdown is the one caller that means everyone (sapphire.py)."""
    with two_people.alice():
        hers, a_sid, name = chat_engine.begin_stream('side')
    with two_people.bob():
        his, b_sid, _ = chat_engine.begin_stream('side')
    try:
        assert chat_engine.cancel_streams(everyone=True) == 2
        assert hers.cancel_flag is True and his.cancel_flag is True
    finally:
        chat_engine.end_stream(a_sid, name)
        chat_engine.end_stream(b_sid, name)


def test_a_line_is_served_as_its_person_and_an_item_runs_as_whoever_put_it(two_people, monkeypatch):
    """Each line has a house thread of its own. Its checks (is the chat sealed,
    is it free) are done as the person whose line it is; the turn itself runs
    in the context it was queued with, door and all."""
    from core import acting
    from core.chat import inbox
    monkeypatch.setattr(inbox, '_chats', {})
    monkeypatch.setattr(inbox, '_system', lambda: None)
    served, ran = [], []
    gated = inbox._gated
    monkeypatch.setattr(inbox, '_gated', lambda c, picked: served.append((c.person, acting.person())) or gated(c, picked))
    try:
        with two_people.alice('browser'):
            hers = inbox.put('default', inbox.Item(run=lambda: ran.append(acting.who()) or 'hers', source='web', lane='now'))
        with two_people.bob('device'):
            his = inbox.put('default', inbox.Item(run=lambda: ran.append(acting.who()) or 'his', source='device:x', lane='now'))
        assert hers.reply.result(5) == 'hers' and his.reply.result(5) == 'his'
        assert sorted(served) == [('alice', 'alice'), ('bob', 'bob')]
        assert {(w.person, w.door) for w in ran} == {('alice', 'browser'), ('bob', 'device')}
    finally:
        inbox.shutdown('test over')


def test_a_renamed_chat_takes_its_own_persons_line_with_it(two_people, quiet_inbox):
    inbox = quiet_inbox
    with two_people.alice():
        hers = inbox.put('default', inbox.Item(text='for Alice', source='agent:test'))
    with two_people.bob():
        his = inbox.put('default', inbox.Item(text='for Bob', source='agent:test'))
        inbox.rename_chat('default', 'den')
        assert [i['ticket'] for i in inbox.peek('den')] == [his.ticket] and inbox.peek('default') == []
    with two_people.alice():
        assert [i['ticket'] for i in inbox.peek('default')] == [hers.ticket] and inbox.peek('den') == []
    assert inbox.shutdown('test over') == 2, "the house closing drops every person's line, with notice"


# ── her unprompted turns: armed on a chat ──

def test_what_alice_armed_on_her_chat_is_not_bobs_to_pause_or_fire(two_people, monkeypatch):
    """core/cadence.py: a game room, a film, a timer arms her own turns on a
    chat. The record keeps who armed it, and her turn fires as them: before,
    the owner was looked up again by the chat's bare name."""
    from core import acting, cadence
    monkeypatch.setattr(cadence, '_records', {})
    fired = []
    monkeypatch.setattr(cadence, '_fire_as_owner', lambda rec: fired.append((acting.who(), rec['chat'])))
    with two_people.alice():
        assert cadence.arm('default', min_s=60, max_s=60)['armed'] is True
    with two_people.bob():
        assert cadence.status('default') == {'armed': False, 'chat': 'default'}
        assert cadence.pause('default') is None and cadence.poke('default') is None
        assert cadence.disarm('default') is False and cadence.armed() == []
        assert cadence.arm('default', mode='event')['mode'] == 'event'
    with two_people.alice():
        assert cadence.status('default')['mode'] == 'timer' and cadence.armed() == ['default']
        hers = cadence._rec('default')
    with two_people.bob():
        his = cadence._rec('default')
    assert hers is not his
    cadence._fire(hers)                                 # the organ's own thread: nobody is acting there
    cadence._fire(his)
    assert [(w.person, w.door, chat) for w, chat in fired] == [('alice', 'cadence', 'default'), ('bob', 'cadence', 'default')]
    with two_people.bob():
        assert cadence.disarm('default') is True
    with two_people.alice():
        assert cadence.status('default')['armed'] is True, "his disarm left hers"


# ── a typed turn's ticket ──

def test_alices_ticket_is_not_known_to_bob(two_people):
    """A tab follows its own send by ticket (/api/chat/attach): eight hex
    characters, listed by the queue. Knowing one is not owning it."""
    import core.routes.chat as route
    with two_people.alice():
        route._ticket_note('tk-alice', chat='default')
    try:
        with two_people.bob():
            assert route._ticket_lookup('tk-alice') is None
        route._ticket_note('tk-alice', ended=1.0)       # the turn's own thread closes it, as whoever
        with two_people.alice():
            e = route._ticket_lookup('tk-alice')
            assert e['chat'] == 'default' and e['ended'] == 1.0, "still hers"
    finally:
        route._TICKETS.pop('tk-alice', None)


# ── her idle clock: when the person last said anything ──

def test_bob_talking_does_not_reset_alices_idle_clock(two_people, monkeypatch, tmp_path):
    from core import idle
    for table in ('_any', '_person'):
        monkeypatch.setattr(idle, table, {})
    monkeypatch.setattr(idle, '_seeded', set())
    monkeypatch.setattr(idle, '_all_seeded', {'alice', 'bob'})      # nothing stored to read
    monkeypatch.setattr(idle, '_hw', {})
    monkeypatch.setattr(idle, '_hw_loaded', {'alice', 'bob'})
    monkeypatch.setattr(idle, '_save_hw', lambda t: None)
    with two_people.alice():
        idle.touch('default', 'user', at=1000.0)
    with two_people.bob():
        idle.touch('default', 'user', at=5000.0)
        assert idle.since('default', person=True) == 5000.0
    with two_people.alice():
        assert idle.since('default', person=True) == 1000.0, "her chat's clock"
        assert idle.since(None, person=True) == 1000.0, "her last word anywhere"


# ── clock timers ──

def test_bobs_timer_does_not_cancel_alices_of_the_same_name(two_people, monkeypatch):
    """Was an expected failure until R4-10: `_timers` was keyed by the timer's
    name, and Bob's `tea` REPLACED Alice's, silently cancelled."""
    import time
    from core import acting
    import plugins.clock.tools.clock_tools as clock
    monkeypatch.setattr(clock, '_timers', {})
    monkeypatch.setattr(clock, '_ping_unavailable', lambda: '')
    running = {}                        # whose timer -> the event that cancels it (the thread carries its person)

    def a_timer(name, seconds, cancel):
        running[acting.person()] = cancel
        cancel.wait(30)
    monkeypatch.setattr(clock, '_timer_thread', a_timer)
    try:
        with two_people.alice():
            clock._set_timer({'name': 'tea', 'time': '5m'})
        with two_people.bob():
            clock._set_timer({'name': 'tea', 'time': '1m'})
        deadline = time.monotonic() + 5
        while len(running) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert set(running) == {'alice', 'bob'}
        assert not running['alice'].is_set(), "Alice's tea timer is still running"
        assert not running['bob'].is_set()
    finally:
        for cancel in running.values():
            cancel.set()                # both waiting threads end here


def test_each_person_sees_stops_and_times_only_their_own(two_people, monkeypatch):
    """get_time listed everyone's timers and stopwatches, and a delete took
    whichever carried the name."""
    import plugins.clock.tools.clock_tools as clock
    monkeypatch.setattr(clock, '_timers', {})
    monkeypatch.setattr(clock, '_stopwatches', {})
    monkeypatch.setattr(clock, '_ping_unavailable', lambda: '')
    monkeypatch.setattr(clock, '_timer_thread', lambda key, seconds, cancel: cancel.wait(30))
    monkeypatch.setattr(clock, '_list_alarm_tasks', lambda: [])
    try:
        with two_people.alice():
            clock._set_timer({'name': 'tea', 'time': '5m'})
            clock._set_stopwatch({'name': 'run'})
        with two_people.bob():
            text, _ = clock._get_time({})
            assert '`tea`' not in text and '`run`' not in text, "Alice's are not Bob's to see"
            assert clock._set_timer({'name': 'tea', 'delete': True}) == ("No timer named 'tea'.", False)
            assert clock._set_stopwatch({'name': 'run', 'delete': True})[1] is False
            assert clock._set_stopwatch({'name': 'run'}) == ("Stopwatch 'run' started.", True), "his own, not 'already running'"
        with two_people.alice():
            text, _ = clock._get_time({})
            assert '`tea`' in text and '`run`' in text
            assert clock._set_timer({'name': 'tea', 'delete': True}) == ("Timer 'tea' cancelled.", True)
    finally:
        for t in list(clock._timers.values()):
            t['cancel_event'].set()


def test_an_alarm_of_the_same_name_is_each_persons_own(two_people, monkeypatch):
    """set_alarm found "the" alarm by its name across every task: Bob setting
    `wake` deleted Alice's, and get_time listed hers to him."""
    import plugins.clock.tools.clock_tools as clock
    from core import acting
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})     # who the stored ids are
    tasks = [{'id': 'a1', 'name': '(alarm) wake', 'schedule': '0 7 * * *', 'person': 'a' * 32},
             {'id': 'b1', 'name': '(alarm) wake', 'schedule': '30 8 * * *', 'person': 'b' * 32}]
    with two_people.alice():
        assert [a['fires_at'] for a in _alarms(clock, monkeypatch, tasks)] == ['07:00']
    with two_people.bob():
        assert [a['fires_at'] for a in _alarms(clock, monkeypatch, tasks)] == ['08:30']


def _alarms(clock, monkeypatch, tasks):
    import types
    import core.api_fastapi as api
    monkeypatch.setattr(api, 'get_system', lambda: types.SimpleNamespace(
        continuity_scheduler=types.SimpleNamespace(list_tasks=lambda: [dict(t) for t in tasks])))
    return clock._list_alarm_tasks()


def test_another_persons_open_tab_is_not_a_browser_on_your_chat(two_people):
    """ask_user asks "is a browser on this chat" to decide whether to say the
    card's options aloud. Any open tab counted: Bob's meant Alice's card was
    never read out."""
    import asyncio
    from core.event_bus import EventBus
    bus = EventBus()

    async def watch(person, after):
        stream = bus.async_subscribe(person=person)
        await stream.__anext__()                     # the "connected" event: the stream is registered
        try:
            return after()
        finally:
            await stream.aclose()
    assert bus.subscriber_count('alice') == 0
    assert asyncio.run(watch('bob', lambda: (bus.subscriber_count(), bus.subscriber_count('alice'), bus.subscriber_count('bob')))) == (1, 0, 1)
    assert asyncio.run(watch(None, lambda: bus.subscriber_count('alice'))) == 1, "a stream nobody named counts for anyone, as before"
    assert bus.subscriber_count() == 0 and bus._watchers == {}


def test_a_paired_browser_is_its_owners_alone(two_people, monkeypatch):
    """A person's own Brave or Chrome, paired as a device, with their logins.
    `may()` answered True for ANY person's turn: Bob's turn drove Alice's
    browser."""
    from core import acting
    from core.devices import engine as devices
    from plugins.browser import engine
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    rows = {'alices-brave': {'id': 'alices-brave', 'person': 'a' * 32, 'enabled': True,
                             'parts': [{'driver': 'browser', 'config': {'tasks': True}}]}}
    monkeypatch.setattr(devices, 'rows', lambda: rows)
    with two_people.alice():
        assert engine.may('desk', 'alices-brave') is True, "her own turn, her own browser"
        assert engine.may(('task', 't1', 1), 'alices-brave') is True, "her scheduled task, where she switched that on"
    with two_people.bob():
        assert engine.may('desk', 'alices-brave') is False
        assert engine.may(('task', 't1', 1), 'alices-brave') is False
    with two_people.alice():
        assert engine.may(None, 'alices-brave') is False, "a turn nobody started gets nothing, as before"
        rows['alices-brave']['parts'][0]['config']['tasks'] = False
        assert engine.may(('task', 't1', 1), 'alices-brave') is False and engine.may('desk', 'alices-brave') is True


# ── keyed by person from its first day ──

def test_two_peoples_chats_of_one_name_each_wear_their_own_spice(two_people, monkeypatch):
    """core/chat/turn_spice.py was written in rung 4 and never knew a bare chat
    name as a key. Not an expected failure: this is the shape the others get."""
    from core import prompts
    from core.chat import turn_spice
    from core.spice_sets import spice_set_manager
    monkeypatch.setattr(turn_spice, '_held', {})
    monkeypatch.setattr(prompts.prompt_manager, '_spices', {'tone': ['Be dry.', 'Be warm.', 'Be brisk.']})
    monkeypatch.setattr(spice_set_manager, '_sets', {'default': {'categories': ['tone'], 'emoji': ''}})
    settings = {'spice_enabled': True, 'spice_turns': 1000}            # once picked, a line stays for this test
    with two_people.alice():
        hers = turn_spice.line_for('default', settings, turn_count=1)
        assert turn_spice.line_for('default', settings, turn_count=2) == hers
    with two_people.bob():
        turn_spice.line_for('default', {'spice_enabled': False}, turn_count=1)      # Bob switches spice off in HIS `default`
    with two_people.alice():
        assert turn_spice.line_for('default', settings, turn_count=3) == hers, "hers is still worn"
    assert set(turn_spice._held) == {('alice', 'default')}


# ── what a person is wearing: the `default` outfit, a mood for some minutes, the name on the prompt (R4-6c) ──

@pytest.fixture
def wardrobe(monkeypatch):
    """core/prompt_state.py with nobody dressed yet, on the real prompt manager
    holding two presets and nothing else."""
    from core import prompt_state
    pm = prompt_state.prompt_manager
    monkeypatch.setattr(prompt_state, '_people', {})
    monkeypatch.setattr(pm, '_scenario_presets', {'pirate': {'character': 'pirate', 'location': 'ship'},
                                                  'clerk': {'character': 'clerk', 'location': 'office'}})
    return prompt_state


def test_the_outfit_alice_last_wore_is_not_what_bobs_default_means(two_people, wardrobe):
    """Krem's vote 1: a chat whose prompt is `default` wears what THAT person
    last wore. It was one outfit for the house: Bob's `default` chat answered
    as Alice's pirate."""
    ps = wardrobe
    with two_people.alice():
        assert ps.apply_scenario('pirate') is True
    with two_people.bob():
        assert ps._assembled_state['character'] == 'sapphire', "Bob has put nothing on: the stock outfit"
        assert ps.apply_scenario('clerk') is True
    with two_people.alice():
        assert (ps._assembled_state['character'], ps._assembled_state['location']) == ('pirate', 'ship')
    with two_people.bob():
        assert (ps._assembled_state['character'], ps._assembled_state['location']) == ('clerk', 'office')
    assert set(ps._people) == {'alice', 'bob'}


def test_the_name_on_alices_prompt_is_not_the_name_on_bobs(two_people, wardrobe):
    ps = wardrobe
    with two_people.alice():
        ps.apply_scenario('pirate')
    with two_people.bob():
        assert ps.get_active_preset_name() == 'default' == ps._assembled_state['active_preset']
        ps.apply_scenario('clerk')
    with two_people.alice():
        assert ps.get_active_preset_name() == 'pirate' == ps._assembled_state['active_preset']
        assert not hasattr(ps.prompt_manager, '_active_preset_name'), "one name, the outfit's own: no second one on the manager"


def test_a_mood_alice_tried_on_is_not_worn_by_bob(two_people, wardrobe):
    ps = wardrobe
    with two_people.alice():
        ps.set_transient_piece('location', 'beach', 5)
        ps.set_transient_piece('emotions', 'giddy', 5)
        assert ps.live_state()['location'] == 'beach' and ps.live_state()['emotions'] == ['giddy']
    with two_people.bob():
        assert ps.get_transients() == {}
        assert ps.live_state()['location'] == 'default' and ps.live_state()['emotions'] == []
        assert ps.wear_timed({'location': 'office'}) == {'location': 'office'}, "nor laid over what his turn builds"
        assert ps.clear_transients() is False, "and his reset clears nothing of hers"
    with two_people.alice():
        assert ps.get_transients().keys() == {'location', 'emotions'}
        assert ps.wear_timed({'location': 'office'})['location'] == 'beach'


def test_the_spice_of_the_chat_on_alices_screen_is_not_bobs(two_people, monkeypatch):
    """The open chat's line is held like every chat's, by person and chat
    (core/chat/turn_spice.py): what a page reads for Alice is hers."""
    from core import prompts
    from core.chat import turn_spice
    from core.spice_sets import spice_set_manager
    monkeypatch.setattr(turn_spice, '_held', {})
    monkeypatch.setattr(prompts.prompt_manager, '_spices', {'tone': ['Be dry.']})
    monkeypatch.setattr(spice_set_manager, '_sets', {'default': {'categories': ['tone'], 'emoji': ''}})
    with two_people.alice():
        assert turn_spice.line_for('default', {'spice_enabled': True}, 1) == 'Be dry.'
        assert turn_spice.held('default')['spice'] == 'Be dry.'
    with two_people.bob():
        assert turn_spice.held('default') == {'spice': '', 'next': ''}
        turn_spice.line_for('default', {'spice_enabled': False}, 1)
    with two_people.alice():
        assert turn_spice.held('default')['spice'] == 'Be dry.'


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_with_nobody_acting_it_is_the_one_persons_and_the_place_is_noted(wardrobe):
    """Nothing is refused yet (tests/test_acting.py): a house thread that reads
    what is worn gets the one person's, and is on the list of doors to name."""
    from core import acting
    ps = wardrobe
    noted = lambda: sum(n for place, n in acting.missing().items() if 'what a person is wearing' in place)
    before = noted()
    ps._assembled_state['character'] = 'set by a house thread'
    with acting.as_(acting.ONE, 'test'):
        assert ps._assembled_state['character'] == 'set by a house thread'
    assert set(ps._people) == {acting.ONE}
    assert noted() == before + 1, "the write with nobody acting, counted; the read as the person, not"


# ── the house's work that is each person's own (v3 rung 4-11a) ───────────────

def test_house_work_that_is_each_persons_runs_once_for_each_as_them(monkeypatch):
    from core import acting
    seen = []

    @acting.each('boot')
    def tidy(what):
        """Tidy a person's things."""
        seen.append((acting.who().person, acting.who().door, what))
        return f"tidied {what}"

    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    assert acting.nobody(tidy)('chats') is None             # the house gets nothing back: there is no one answer
    assert seen == [('alice', 'boot', 'chats'), ('bob', 'boot', 'chats')]
    assert acting.nobody(acting.person)() is None           # and nobody is acting again afterwards
    assert tidy.__name__ == 'tidy' and tidy.__doc__ == "Tidy a person's things."


def test_asked_by_a_person_it_is_theirs_alone(two_people, monkeypatch):
    from core import acting
    seen = []

    @acting.each('boot')
    def tidy():
        seen.append(acting.who())
        return 'mine'

    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    with two_people.bob('browser'):
        assert tidy() == 'mine'
    assert [(w.person, w.door) for w in seen] == [('bob', 'browser')]     # as he came, not as "boot"


def test_one_persons_failure_does_not_cost_the_next_their_turn(monkeypatch):
    from core import acting
    done = []

    @acting.each('boot')
    def tidy():
        done.append(acting.person())
        if acting.person() == 'alice':
            raise RuntimeError('her store is unreadable')

    def house():
        try:
            tidy()
        except RuntimeError as e:
            return str(e), acting.person()

    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    assert acting.nobody(house)() == ('her store is unreadable', None)   # still raised, and nobody left acting
    assert done == ['alice', 'bob']


def test_the_boot_steps_that_are_a_persons_are_marked_so():
    """Boot is the house's. These read the open chat, the outfit or the
    documents of ONE person, so each runs per person (acting.each). This pins
    the seven known ones; a NEW step of that kind is caught by the running
    app, not here: it shows up as a "nobody is acting" line at boot."""
    import ast
    from pathlib import Path
    tree = ast.parse((Path(__file__).resolve().parent.parent / 'sapphire.py').read_text(encoding='utf-8'))
    marked = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for d in node.decorator_list:
                if isinstance(d, ast.Call) and ast.unparse(d.func) == 'acting.each':
                    marked.add(node.name)
    assert marked >= {'_say_open_tools', '_hook_the_switch', '_cleanup_orphaned_rag', '_hand_back_game_chat',
                      'reprime_pack_prompt', '_prime_default_prompt', '_apply_initial_chat_settings'}


# ── the rest of the tables by bare chat name (v3 rung 4, the tail, T-a) ──────

def test_bobs_default_is_not_cut_by_alices_watermark_nor_metered_by_hers(two_people):
    """core/chat/budget.py: two people each have a chat called `default`."""
    from core.chat import budget
    with two_people.alice():
        budget._watermark[budget._k('default')] = (9, 8000)
        budget._remember('default', 7000, None, 9, 0)
        budget._record('default', ('p', 'm'), ['r1'])
    with two_people.bob():
        assert budget._watermark.get(budget._k('default')) is None
        assert budget._last.get(budget._k('default')) is None and not budget.warm('default')
        budget._remember('default', 100, None, 0, 0)
        budget.forget('default')                                # Bob clears HIS chat
    with two_people.alice():
        assert budget._watermark[budget._k('default')] == (9, 8000) and budget.warm('default')
        budget.forget()                                         # everything of hers
        assert budget._k('default') not in budget._watermark and not budget.warm('default')


def test_the_last_ghost_message_of_alices_chat_is_not_shown_on_bobs(two_people, monkeypatch):
    from core import ghost_messages as gm
    monkeypatch.setattr(gm, '_last', {})
    monkeypatch.setattr(gm, '_is_private', lambda chat: False)
    with two_people.alice():
        gm.remember('default', 'what her chat was sent')
    with two_people.bob():
        assert gm.last('default') is None                       # CONTENT of another person's turn
        gm.remember('default', 'his')
        gm.forget_all()                                         # his vault locked: his entries go
    with two_people.alice():
        assert gm.last('default')[1] == 'what her chat was sent'
        gm.forget('default', 'renamed')
        assert gm.last('default') is None and gm.last('renamed')[1] == 'what her chat was sent'


def test_a_command_waiting_on_alices_chat_is_not_run_by_bobs_turn_ending(two_people, monkeypatch):
    from core import commands
    monkeypatch.setattr(commands, '_pending', {})
    monkeypatch.setattr(commands, '_asking_streams', lambda chat: [])
    ran = []
    quiet = __import__('types').SimpleNamespace(is_streaming=lambda chat: False)
    with two_people.alice():
        commands.defer('default', lambda: ran.append('alice'))
    with two_people.bob():
        assert not commands.has_deferred('default')
        commands.finish_turn(quiet, 'default')                  # Bob's turn on his `default` ends
    assert ran == []
    with two_people.alice():
        assert commands.has_deferred('default')
        commands.finish_turn(quiet, 'default')
    assert ran == ['alice']


def test_bobs_documents_heal_while_alices_chat_of_the_same_name_is_healing(two_people, monkeypatch):
    from core import documents as docs
    started = []
    monkeypatch.setattr(docs, '_healing', set())
    monkeypatch.setattr(docs, '_kept_near', {})
    monkeypatch.setattr(docs.acting, 'spawn', lambda target, args=(), **kw: __import__('types').SimpleNamespace(
        start=lambda: started.append((docs.acting.person(), args[0]))))
    with two_people.alice():
        docs._heal_later('default')
        docs._heal_later('default')                             # already healing: one thread
    with two_people.bob():
        docs._heal_later('default')
    assert started == [('alice', 'default'), ('bob', 'default')]


def test_two_rooms_of_one_name_are_two_runtimes_each_looping_as_its_person(two_people, monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core import acting, rooms
    monkeypatch.setattr(rooms, '_rooms', {})
    with two_people.alice():
        ra = rooms._rt('kitchen')
    with two_people.bob():
        rb = rooms._rt('kitchen')
        assert rooms._rt('kitchen') is rb
    assert ra is not rb and (ra.person, rb.person) == ('alice', 'bob')
    seen = []
    monkeypatch.setattr(rooms, '_loop_as_owner', lambda rt: seen.append((acting.person(), rt.chat)))
    acting.nobody(rooms._loop)(rb)                              # the loop's thread: as the room's own person
    assert seen == [('bob', 'kitchen')]
    with two_people.bob():
        rooms.chat_renamed('kitchen', 'den')
        assert rooms._rooms.get(rooms._rk('den')) is rb
    with two_people.alice():
        assert rooms._rooms.get(rooms._rk('kitchen')) is ra     # hers did not move


def test_the_compress_job_is_one_persons_to_see_and_to_stop(two_people, monkeypatch):
    """One job at a time stays the rule for the house. Whose it is decides
    who sees its chat's name and progress, who may stop it, whose row it is."""
    import threading
    import types
    import core.notify as notify
    from core.chat import compress
    monkeypatch.setattr(compress, '_job', {"running": False, "done": False})
    monkeypatch.setattr(compress, '_job_owner', None)
    rows, gate = [], threading.Event()
    monkeypatch.setattr(notify, 'begin', lambda title, **kw: rows.append(kw) or 'n1')
    monkeypatch.setattr(notify, 'tick', lambda *a, **k: None)
    monkeypatch.setattr(notify, 'finish', lambda *a, **k: None)
    sm = types.SimpleNamespace(read_chat_settings=lambda chat: {})
    with two_people.alice():
        ok, err = compress._start_job(sm, 'diary', 'extract', lambda on_progress: gate.wait(5) or {'days': 1},
                                      begin='x', done=lambda r: 'done', failed='failed', go={})
        assert ok and rows[0]['owner'] == 'alice'
        assert compress.get_job_status()['chat'] == 'diary'
    with two_people.bob():
        seen = compress.get_job_status()
        assert seen == {"running": True, "done": False, "someone_elses": True}          # not her chat's name, not her progress
        assert compress.stop_extract() is False                                     # not his to stop
        ok, err = compress._start_job(sm, 'notes', 'extract', lambda on_progress: {}, begin='x', done=str, failed='f', go={})
        assert not ok and 'diary' not in err and "Another person's" in err
    with two_people.alice():
        assert compress.stop_extract() is True
    gate.set()
    for _ in range(100):
        if not compress._job.get('running'):
            break
        __import__('time').sleep(0.02)
    with two_people.bob():
        assert compress.get_job_status() == {"running": False, "done": False, "someone_elses": False}   # her result is not his
    with two_people.alice():
        assert compress.get_job_status()['done'] is True


# ── one slot where two are needed (v3 rung 4, the tail, T-b) ─────────────────

def _voice_house(owner, source='browser'):
    import types
    from core.conversation.manager import ConversationManager
    system = types.SimpleNamespace(conversation_mode_enabled=True, conversation_source=source,
                                   conversation_owner=owner, conversation_session=object())
    mgr = ConversationManager.__new__(ConversationManager)
    mgr.system = system
    return mgr, system


def test_the_browser_voice_session_is_its_own_persons(two_people):
    """Any logged-in socket adopted it: Bob's tab took Alice's session, his
    words became turns in her chat as her, and her replies streamed to him."""
    mgr, system = _voice_house('alice')
    with two_people.alice():
        assert not mgr.anothers_browser()                       # her own second tab still adopts it
    with two_people.bob():
        assert mgr.anothers_browser()
    system.conversation_source, system.conversation_owner = 'local', None
    with two_people.bob():
        assert not mgr.anothers_browser()                       # the house's own mic is nobody's to be kept from
    system.conversation_mode_enabled = False
    with two_people.bob():
        assert not mgr.anothers_browser()


def test_another_persons_socket_is_turned_away_not_handed_the_session(two_people, monkeypatch):
    import asyncio
    import core.api_fastapi as api
    from core.routes import conversation as route
    mgr, system = _voice_house('alice')
    system.get_conversation_manager = lambda: mgr
    adopted = []
    mgr.adopt_browser = lambda send_fn: adopted.append(send_fn)
    monkeypatch.setattr(route, 'get_system', lambda: system)

    async def let_in(ws):
        return True
    monkeypatch.setattr(route, 'require_login_ws', let_in)

    class Socket:
        def __init__(self):
            self.sent, self.closed = [], None

        async def accept(self):
            pass

        async def send_json(self, msg):
            self.sent.append(msg)

        async def close(self, code=1000):
            self.closed = code

    ws = Socket()
    with two_people.bob():
        asyncio.run(route.conversation_ws(ws))
    assert ws.closed == 4409 and 'Someone else' in ws.sent[0]['msg'] and adopted == []


def test_the_switch_reads_off_for_another_person_and_cannot_end_the_session(two_people):
    import asyncio
    import types
    import core.api_fastapi  # noqa: F401
    from core.routes import system as routes
    mgr, system = _voice_house('alice')
    system.get_conversation_manager = lambda: mgr
    stopped = []
    mgr.stop = lambda: stopped.append(1)
    mgr.start_local = lambda: stopped.append('local') or True

    class Req:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    with two_people.bob():
        assert asyncio.run(routes.get_true_speech(system=system)) == {"enabled": False, "source": None, "last_mode": "off", "busy": True}
        for body in ({"enabled": False}, {"enabled": True}):
            r = asyncio.run(routes.toggle_true_speech(Req(body), system=system))
            assert r.status_code == 409 and b'Someone else' in r.body
    assert stopped == []
    with two_people.alice():
        assert asyncio.run(routes.get_true_speech(system=system))["enabled"] is True


def test_a_browser_session_is_announced_to_its_person_and_the_local_mic_to_the_house(two_people, monkeypatch):
    import sapphire
    from sapphire import VoiceChatSystem
    from core import acting
    sent = []
    monkeypatch.setattr('core.event_bus.publish', lambda name, data=None, **kw: sent.append((data, kw.get('owner', 'the house'))))
    s = VoiceChatSystem.__new__(VoiceChatSystem)
    s.conversation_mode_enabled, s.conversation_session, s.conversation_source, s.conversation_owner = False, None, None, None
    s._restore_wakeword = lambda: None
    from core.wakeword.wakeword_null import NullWakeWordDetector
    s.wake_detector = NullWakeWordDetector(None)
    with two_people.alice():
        assert s.enter_conversation_mode_external(lambda: object(), source_label='browser')
    assert s.conversation_owner == 'alice'
    acting.nobody(s.exit_conversation_mode)()                   # ended by the house (a park that ran out)
    assert s.conversation_owner is None
    assert [(d['enabled'], who) for d, who in sent] == [(True, 'alice'), (False, 'alice')]


def test_one_blocking_turn_at_a_time_for_each_person_not_for_the_house(two_people):
    import threading
    from unittest.mock import MagicMock
    from sapphire import VoiceChatSystem
    s = VoiceChatSystem.__new__(VoiceChatSystem)
    s._processing_locks, s._processing_guard = {'alice': threading.Lock()}, threading.Lock()
    s._processing_locks['alice'].acquire()                      # Alice's turn is running
    s.llm_chat = MagicMock()
    s.llm_chat.get_active_chat.return_value = 'default'
    s.llm_chat.chat.return_value = 'hi Bob'
    with two_people.alice():
        assert s.process_llm_query('again', True) is None       # her own second turn waits, as before
    with two_people.bob():
        s.process_llm_query('hello', True)
    s.llm_chat.chat.assert_called_once()                        # Bob's ran: it used to come back empty


def test_a_notice_is_kept_for_the_person_whose_turn_made_it(two_people):
    from core.chat.chat import LLMChat
    llm = LLMChat.__new__(LLMChat)
    with two_people.alice():
        llm.pending_notices.append({'message': 'your toolset "work" is missing'})
    with two_people.bob():
        assert llm.pending_notices == []                        # the next turn to end used to take them
        llm.pending_notices = [{'message': 'his'}]
    with two_people.alice():
        assert [n['message'] for n in llm.pending_notices] == ['your toolset "work" is missing']
        llm.pending_notices = []
    with two_people.bob():
        assert llm.pending_notices == [{'message': 'his'}]


# ── v3 rung 4 tail, T-d: a person's rows and events that went out as the house's ──

def _sent(monkeypatch, *modules):
    """What is published, and to whom ('the house': no owner was named)."""
    sent = []
    def publish(name, data=None, ephemeral=False, **kw):
        sent.append((name, dict(data or {}), kw.get('owner', 'the house')))
    for m in modules:
        monkeypatch.setattr(m, publish)
    return sent


def test_what_is_put_on_alices_chat_is_told_to_her_pages_alone(two_people, monkeypatch):
    """The chat page's toolset pill takes the name from the event. Sent to
    everyone, Alice opening a chat showed her toolset on Bob's page."""
    import core.api_fastapi as api
    from core import acting
    sent = _sent(monkeypatch, 'core.api_fastapi.publish', 'core.event_bus.publish')
    monkeypatch.setattr('core.prompt_state.drop_vault_pieces', lambda: False)
    # on the CLASS: a stand-in set on the one manager stays on it as its own attribute after the undo
    monkeypatch.setattr(type(api.prompts.prompt_manager), 'full_scenario_presets', lambda self: {})
    monkeypatch.setattr(api.prompts, 'is_vault_prompt', lambda name: False)
    monkeypatch.setattr('core.brain.may_name', lambda name: True)
    with two_people.alice():
        api._apply_chat_settings(None, {'prompt': 'hers', 'toolset': 'work'})
    assert [(n, d.get('name'), who) for n, d, who in sent] == [
        ('prompt_changed', 'hers', 'alice'), ('toolset_changed', 'work', 'alice')]
    del sent[:]
    acting.nobody(api._apply_chat_settings_rest)(None, {'toolset': 'all'})      # nobody acting: as its name says
    assert [who for _, _, who in sent] == [acting.EVERYONE]


def test_a_plugin_that_came_or_went_is_everyones_news_without_anyones_chat_in_it(two_people, monkeypatch):
    import core.api_fastapi as api
    from core import acting
    from unittest.mock import MagicMock
    sent = _sent(monkeypatch, 'core.api_fastapi.publish')
    monkeypatch.setattr('core.brain.tools_shown', lambda fm, built: {'function_count': 7})
    monkeypatch.setattr('core.brain.open_brain', lambda llm: None)
    monkeypatch.setattr('core.brain.toolset_setting', lambda settings: 'work')
    system = MagicMock()
    with two_people.alice():                                    # one person in the house: one event, as it always was
        api.tools_changed(system, 'plugin_toggle')
    assert sent == [('toolset_changed', {'name': 'work', 'function_count': 7, 'action': 'plugin_toggle'}, 'alice')]
    del sent[:]
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    with two_people.alice():
        api.tools_changed(system, 'plugin_toggle')
    assert sent == [('toolset_changed', {'name': 'work', 'function_count': 7, 'action': 'plugin_toggle'}, 'alice'),
                    ('toolset_changed', {'action': 'plugin_toggle'}, 'the house')]


def test_a_repaired_toolset_is_not_announced_as_the_one_a_chat_wears(monkeypatch):
    """The pill took the name: after Repair it showed the last toolset repaired, on every page."""
    from core.toolsets import engine_drift, toolset_manager
    sent = _sent(monkeypatch, 'core.event_bus.publish', 'core.api_fastapi.publish')
    monkeypatch.setattr(engine_drift, '_engine', lambda: next(iter(engine_drift.SWAPS)))
    monkeypatch.setattr(toolset_manager, 'repair_engine_drift', lambda engine: ['work', 'home'])
    monkeypatch.setattr('core.api_fastapi.get_system', lambda: None)
    engine_drift.repair()
    assert [(n, d) for n, d, _ in sent] == [('toolset_changed', {'action': 'repaired'})]


def test_a_spice_set_put_on_alices_chat_is_told_to_her_pages(two_people):
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / 'core/routes/content.py').read_text(encoding='utf-8')
    fn = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.AsyncFunctionDef) and n.name == 'activate_spice_set')
    calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and getattr(c.func, 'id', '') == 'publish']
    assert len(calls) == 1 and any(k.arg == 'owner' for k in calls[0].keywords)


def test_a_voice_sessions_own_error_goes_to_its_person(two_people, monkeypatch):
    from core.conversation.driver import ConversationDriver
    sent = _sent(monkeypatch, 'core.event_bus.publish', 'core.conversation.driver.publish')
    monkeypatch.setattr('core.voice_privacy.voice_lands', lambda system: ('default', False))
    d = ConversationDriver.__new__(ConversationDriver)
    d.system, d._chat_name, d._session_over, d._cue = None, '', True, lambda name: None
    with two_people.bob():
        assert d._voice_gone()
    assert [(n, who) for n, _, who in sent] == [('stt_error', 'bob')]


def test_a_locked_task_secret_is_told_to_the_tasks_owner(two_people, monkeypatch):
    from core import acting
    from core.continuity.scheduler import ContinuityScheduler
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    rows = []
    monkeypatch.setattr('core.notify.notify', lambda title, *a, **kw: rows.append((kw['key'], kw['owner'])))
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks = {'t1': {'name': 'hook', 'person': 'b' * 32}, 't2': {'name': 'old'}}
    acting.nobody(s._say_locked)([('t1', 'hook', 'secret'), ('t2', 'old', 'passphrase')])    # the scheduler loads as the house
    assert rows == [('task-secret-locked:t1:secret', 'bob'), ('task-secret-locked:t2:passphrase', acting.ONE)]


# A row about one person's own work (their memory scope, their chat's days,
# their import, their voice session) names its owner: `owner=` at the call.
# (file, words that are in that call and no other)
_PERSON_ROWS = [
    ('core/plugins/mindpalace/tools/librarian.py', 'librarian:'),
    ('core/plugins/mindpalace/tools/librarian.py', 'librarian-run:'),
    ('core/plugins/mindpalace/tools/daily.py', 'daily-intro'),
    ('core/plugins/mindpalace/tools/daily.py', 'daily-full'),
    ('core/plugins/mindpalace/tools/daily.py', 'daily-cap-80'),
    ('core/plugins/mindpalace/tools/daily.py', 'daily-record'),
    ('core/plugins/mindpalace/tools/import_tools.py', 'Classic memories are waiting to be imported'),
    ('core/plugins/mindpalace/tools/import_tools.py', 'Importing classic memories'),
    ('core/continuity/scheduler.py', 'task-secret-locked:'),
    ('core/conversation/manager.py', 'conversation-no-stt'),
    ('core/chat/compress.py', 'compress'),
    ('core/notify.py', "'stt'"),
    ('core/plugins/bitcoin/send.py', 'btc-send-'),
    ('core/auth.py', 'api-key-never-ticked:'),
    ('core/devices/health.py', 'device:'),
    ('core/commands.py', "'commands'"),
    ('core/documents.py', 'document-'),
]


def _row_calls(src, words):
    """The notify/begin/progress calls in `src` with `words` in them: a whole
    string, or part of one when it is long enough to be nobody else's."""
    import ast
    want = words.strip("'")
    def said(call):
        return any(v == want or (len(want) > 8 and want in v) for v in
                   (n.value for n in ast.walk(call) if isinstance(n, ast.Constant) and isinstance(n.value, str)))
    return [c for c in ast.walk(ast.parse(src)) if isinstance(c, ast.Call)
            and getattr(c.func, 'attr', getattr(c.func, 'id', '')) in ('notify', 'begin', 'progress') and said(c)]


@pytest.mark.parametrize('path,words', _PERSON_ROWS, ids=[w for _, w in _PERSON_ROWS])
def test_a_persons_row_names_its_owner(path, words):
    from pathlib import Path
    calls = _row_calls((Path(__file__).resolve().parent.parent / path).read_text(encoding='utf-8'), words)
    assert len(calls) == 1, f"{path}: {len(calls)} notify calls with {words!r} in them"
    assert any(k.arg == 'owner' for k in calls[0].keywords), f"{path}: the row with {words!r} is posted as the house's"


def test_the_owner_check_sees_a_row_with_no_owner():
    src = "notify.notify('x', key=f\"librarian:{scope}\")\n_notify.begin('y', key='compress', owner=me)\n"
    assert [any(k.arg == 'owner' for k in c.keywords) for w in ('librarian:', 'compress') for c in _row_calls(src, w)] == [False, True]


# ── pass 3 of the rung 4 hunt: the two tables that asked the raw person ──

@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_a_turn_with_nobody_acting_and_the_persons_page_read_one_table(monkeypatch):
    """Her notices and a chat's spice were keyed by `acting.person()`: nobody
    acting wrote under None, the page read the one person's, and the two never
    met. Every other per-person table asks acting.key (nobody is the one
    person, and the place is noted)."""
    from core import acting
    from core.chat import turn_spice
    from core.chat.chat import LLMChat
    llm = LLMChat.__new__(LLMChat)
    llm.pending_notices.append({'message': 'made by a house thread'})
    monkeypatch.setattr(turn_spice, '_held', {})
    monkeypatch.setattr(turn_spice, '_pick', lambda *a, **k: 'paprika', raising=False)
    turn_spice._held[acting.key('default', 'test')] = {'spice': 'paprika', 'next': ''}
    with acting.as_(acting.ONE, 'browser'):
        assert [n['message'] for n in llm.pending_notices] == ['made by a house thread']
        assert turn_spice.held('default')['spice'] == 'paprika'
    assert set(llm._notices) == {acting.ONE} and set(turn_spice._held) == {(acting.ONE, 'default')}


def test_a_manifest_schedule_keeps_no_key_whoever_switches_the_plugin_on():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / 'core/continuity/scheduler.py').read_text(encoding='utf-8')
    block = src.split('if str(task.get("source") or "").startswith("plugin:") and not task["runtime"]:')[1][:400]
    assert 'else:\n            acting.stamped(task)\n            self._keep_key(task)' in block


# ── pass 3, wave B2: the chat routes ──

def test_the_rest_door_is_handed_the_notices_of_its_own_turn():
    """The blocking turn emptied the notices in its finally for every caller,
    and the REST route read them after it returned: it never got one."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    turn = (root / 'sapphire.py').read_text(encoding='utf-8').split('    def _process_llm_query(')[1].split('\n    def ')[0]
    assert 'if not keep_notices:\n                self.llm_chat.pending_notices = []' in turn
    route = (root / 'core/routes/chat.py').read_text(encoding='utf-8')
    assert "system.process_llm_query, data['text'], True, keep_notices=True)" in route


def test_a_stopped_turn_stuck_in_a_tool_does_not_hold_its_chats_line_for_ever():
    """The wait for her words had no end. The chat is counted free again 15 s
    after a Stop (LLMChat._live); the lane's one runner was not."""
    from pathlib import Path
    from core.chat.chat import LLMChat, CANCEL_GRACE_S
    from types import SimpleNamespace
    route = (Path(__file__).resolve().parent.parent / 'core/routes/chat.py').read_text(encoding='utf-8')
    assert 'turn.llm_done.wait()\n' not in route
    assert 'while not turn.llm_done.wait(1.0):\n            if not system.llm_chat._live(stream):' in route
    hung = SimpleNamespace(llm_done=False, cancel_flag=True, writes_done=False)
    assert LLMChat._live(hung) is True                                  # inside the grace: still hers
    hung.__dict__['_cancel_seen'] -= CANCEL_GRACE_S + 1
    assert LLMChat._live(hung) is False                                 # past it: the line moves on
    assert LLMChat._live(SimpleNamespace(llm_done=False, cancel_flag=False)) is True     # a turn nobody stopped is never abandoned


def test_a_key_switching_chats_is_not_the_person_keeping_the_vault_open():
    from pathlib import Path
    route = (Path(__file__).resolve().parent.parent / 'core/routes/chat.py').read_text(encoding='utf-8')
    assert route.count('_pv_touch.touch()') == route.count('if _tp.caller_id() is None:\n                _pv_touch.touch()') == 2
