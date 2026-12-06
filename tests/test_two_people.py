"""Two people, one process: the tables where they meet.

tests/module_tables.json sorts every in-memory table by whose it is. The ones
classed PERSON are keyed by a name both people can use (each has a chat called
`default`, a timer called `tea`), or hold one person's state with no key at
all. This file is the proof for the worst of them, in the order rung 4 takes
them (tmp/v3/RUNG4-RECON.md). Every test has the same shape:

    Alice does something. Bob, acting as himself, must not see it, take it,
    replace it or stop it.

None of that holds today, so each test is an expected failure that MUST fail
(strict). The step that keys a table by person turns its test green and
removes the mark, and that step also adds the two tests this file cannot
hold yet: one person alone sees no change, and a house thread with nobody
acting reads nothing and is noted.

The same `default` for both is the point: with different names every test
here would pass and prove nothing.
"""

import pytest

import core.api_fastapi  # noqa: F401  (import order: a route module alone trips a circular import)

XFAIL = dict(strict=True)


# ── perception: the latest camera frames or screen text for a chat ──

@pytest.mark.xfail(**XFAIL, reason="perception._inbox is keyed by a bare chat name: Bob's cadence turn on his `default` "
                   "takes Alice's frames and sends them to HIS model (R4-5)")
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


@pytest.mark.xfail(**XFAIL, reason="inbox._chats is keyed by a bare chat name: Bob's message to his `default` stands in "
                   "the same line as Alice's, and a folded batch runs as the FIRST item's person (R4-5, the worst one)")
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


@pytest.mark.xfail(**XFAIL, reason="LLMChat._streams_by_chat is keyed by a bare chat name: Alice's Stop in her chat sets "
                   "the cancel flag on Bob's turn in his chat of the same name (R4-5)")
def test_alices_stop_does_not_cancel_bobs_turn_in_a_chat_of_the_same_name(two_people, chat_engine):
    with two_people.bob():
        his, sid, name = chat_engine.begin_stream('side')
    try:
        with two_people.alice():
            assert chat_engine.cancel_streams('side') == 0
        assert his.cancel_flag is False
    finally:
        chat_engine.end_stream(sid, name)


@pytest.mark.xfail(**XFAIL, reason="cancel_streams(None) means EVERY stream in the process: the wake word's 'stop' "
                   "(sapphire.py) ends every person's turn; it must come to mean this person's (R4-5)")
def test_stop_everything_means_everything_of_mine(two_people, chat_engine):
    with two_people.bob():
        his, sid, name = chat_engine.begin_stream('side')
    try:
        with two_people.alice():
            assert chat_engine.cancel_streams() == 0
        assert his.cancel_flag is False
    finally:
        chat_engine.end_stream(sid, name)


# ── her idle clock: when the person last said anything ──

@pytest.mark.xfail(**XFAIL, reason="idle._person, idle._any and the one saved 'last word' are keyed by a bare chat name "
                   "or by nothing: Bob talking makes Alice look present, so nothing idle-driven reaches her (R4-5)")
def test_bob_talking_does_not_reset_alices_idle_clock(two_people, monkeypatch, tmp_path):
    from core import idle
    for table in ('_any', '_person'):
        monkeypatch.setattr(idle, table, {})
    monkeypatch.setattr(idle, '_seeded', set())
    monkeypatch.setattr(idle, '_all_seeded', True)
    monkeypatch.setattr(idle, '_hw', None)
    monkeypatch.setattr(idle, '_hw_loaded', True)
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

@pytest.mark.xfail(**XFAIL, reason="clock_tools._timers is keyed by the timer's name: Bob's `tea` REPLACES Alice's, "
                   "silently cancelled (R4-10, the newer doors)")
def test_bobs_timer_does_not_cancel_alices_of_the_same_name(two_people, monkeypatch):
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
