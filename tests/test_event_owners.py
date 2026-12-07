"""Every event has an owner (v3 rung 4-7b).

The bus stamped nothing, so an event went to every tab of every login. Now
each event carries whose it is, as an attribute (`event.owner`), never a key:
the event is sent to a browser as JSON, and an owner is not a thing that can
be written down (core/acting.py ONE, EVERYONE).

- The NAME says whether an event is the house's (core/event_bus.py
  EVERYONE_EVENTS, held to tests/event_table.json by tests/test_event_table.py).
- Any other event is a person's: the one acting where it is published, or the
  owner the site names (a store, a task, an account, where a house thread
  publishes for someone).
- One published with nobody acting and no owner named is UNOWNED: counted, and
  still delivered to everyone.

The owner is used in ONE place: the SSE door (`/api/events`, 7c) sends a
stream its own person's events and the house's, never another person's. The
listeners inside the server (`on()`) see every event.
"""
import asyncio
import json
import logging
import queue
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import turn_rig
from core import acting, event_bus
from core.event_bus import EventBus, Event

ROOT = Path(__file__).resolve().parent.parent
nobody = pytest.mark.nobody_acting


@pytest.fixture
def bus(monkeypatch):
    monkeypatch.setattr(event_bus, '_unowned', {})
    return EventBus()


def _heard(bus, *names):
    out = []
    bus.on(names, out.append)
    return out


# ── the event ──

def test_the_owner_rides_on_the_event_and_never_in_it(bus):
    heard = _heard(bus, 'message_added')
    bus.publish('message_added', {'chat_name': 'default'})
    event = heard[0]
    assert isinstance(event, Event) and event.owner is acting.ONE
    assert set(event) == {'type', 'data', 'timestamp'}
    assert event == {'type': 'message_added', 'data': {'chat_name': 'default'}, 'timestamp': event['timestamp']}
    wire = json.dumps(event, default=str)
    assert 'owner' not in wire and 'the one person' not in wire and 'everyone' not in wire


def test_a_subscriber_and_a_listener_get_the_same_owned_event(bus):
    heard = _heard(bus, 'room_state')
    q = queue.Queue()
    with bus._lock:
        bus._subscribers['tab'] = q
    bus.publish('room_state', {'chat': 'den'})
    assert q.get_nowait() is heard[0] and heard[0].owner is acting.ONE


# ── whose ──

def test_a_house_name_is_everyones_whoever_publishes_it(bus):
    heard = _heard(bus, 'settings_changed', 'plugin_reloaded', 'notification')
    bus.publish('settings_changed', {'key': 'TTS_PROVIDER'})         # a person saved it: still everyone's
    bus.publish('plugin_reloaded', {'plugin': 'x'})
    bus.publish('notification', {'id': '1'})
    assert [e.owner for e in heard] == [acting.EVERYONE] * 3


@nobody
def test_a_persons_event_is_whoever_acts_where_it_is_published(bus):
    heard = _heard(bus, 'tool_executing')
    with acting.as_(acting.ONE, 'test'):
        bus.publish('tool_executing', {'name': 'x'})
    assert heard[0].owner is acting.ONE


@nobody
def test_the_owner_a_site_names_wins(bus):
    alice = object()
    heard = _heard(bus, 'continuity_task_starting', 'continuity_task_error', 'prompt_changed')
    bus.publish('continuity_task_starting', {'task_id': 't'}, owner=alice)        # nobody acting: the task's owner
    bus.publish('continuity_task_error', {'task': 'Wake Word'}, owner=acting.EVERYONE)
    with acting.as_(acting.ONE, 'test'):
        bus.publish('prompt_changed', {'name': 'mine'}, owner=alice)              # a house name, a person's own layer
    assert [e.owner for e in heard] == [alice, acting.EVERYONE, alice]
    assert event_bus.unowned() == {}


@nobody
def test_nobody_acting_and_no_owner_named_is_unowned_counted_and_still_delivered(bus, caplog):
    heard = _heard(bus, 'message_added')
    with caplog.at_level(logging.WARNING, logger='core.event_bus'):
        bus.publish('message_added', {'chat_name': 'default'})
        bus.publish('message_added', {'chat_name': 'default'})
    assert [e.owner for e in heard] == [None, None], "delivered, to everyone, until every site is named"
    counted = event_bus.unowned()
    assert list(counted.values()) == [2]
    assert list(counted)[0].startswith('message_added < test_event_owners.py:')
    assert caplog.text.count("published with nobody acting") == 1, "said once per place, counted every time"


def test_the_module_publish_hands_an_owner_on_only_when_one_is_named(monkeypatch):
    """A stand-in for EventBus.publish written before owners existed still works."""
    seen = []

    class Old:
        def publish(self, event_type, data=None, ephemeral=False):
            seen.append((event_type, data, ephemeral))
    monkeypatch.setattr(event_bus, '_bus', Old())
    event_bus.publish('x', {'a': 1}, ephemeral=True)
    assert seen == [('x', {'a': 1}, True)]
    with pytest.raises(TypeError):
        event_bus.publish('x', {'a': 1}, owner=acting.ONE)


def test_everyone_like_the_one_person_cannot_be_saved():
    import copy
    import pickle
    assert copy.deepcopy(acting.EVERYONE) is acting.EVERYONE and repr(acting.EVERYONE) == '<everyone>'
    with pytest.raises(TypeError):
        pickle.dumps(acting.EVERYONE)
    with pytest.raises(TypeError):
        json.dumps({'owner': acting.EVERYONE})


# ── the sites where nobody acts ──

@nobody
def test_the_vaults_idle_clock_acts_as_the_vaults_owner():
    """The idle lock runs on a house timer. Its flush, its eviction, the
    outfit it hands back and every event of it are for the person whose vault
    it is; they went out unowned, and the outfit went onto whoever a fallback
    picked."""
    import core.prompt_vault as pv
    vault = pv.Vault(Path('nowhere.vault'), Path('nowhere.refs'))
    seen = []
    vault.tending(lambda: seen.append((acting.who(), pv._v() is vault)))()
    assert seen == [(acting.Who(acting.ONE, 'vault'), True)]
    assert acting.person() is None, "put back when the clock's work is done"


def test_someone_already_acting_keeps_acting_through_the_vaults_clock():
    import core.prompt_vault as pv
    vault = pv.Vault(Path('nowhere.vault'), Path('nowhere.refs'))
    seen = []
    with acting.as_(acting.ONE, 'browser'):
        vault.tending(lambda: seen.append(acting.who()))()
    assert seen == [acting.Who(acting.ONE, 'browser')]


@nobody
def test_a_scheduled_tasks_events_are_the_tasks_owners_and_a_queued_run_announces_nothing(tmp_path, monkeypatch, event_bus_capture):
    from core.continuity.scheduler import ContinuityScheduler
    monkeypatch.setattr(event_bus, '_bus', EventBus())      # a bus of its own: no listener another test left (notify turns a task error into a row)
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks = {'t1': {'id': 't1', 'name': 'Morning'}}
    s._activity, s._lock = [], threading.RLock()
    s._save_activity = lambda: None
    for status in ('started', 'queued', 'cancel_requested', 'complete', 'error'):
        try:
            s._log_activity('t1', 'Morning', status)
        except TypeError:
            s._log_activity('t1', 'Morning', status, {})
    sent = [(e['type'], e['owner']) for e in event_bus_capture.full]
    assert sent == [('continuity_task_starting', acting.ONE), ('continuity_task_complete', acting.ONE),
                    ('continuity_task_error', acting.ONE)], \
        "queued fell through to COMPLETE: a waiting task was announced as a finished one"


@nobody
def test_the_inbox_names_its_own_person(event_bus_capture, monkeypatch):
    from core.chat import inbox
    monkeypatch.setattr(inbox, '_system', lambda: None)
    alice = object()
    c = SimpleNamespace(name='default', person=alice, items=[1, 2])
    src = (ROOT / 'core' / 'chat' / 'inbox.py').read_text(encoding='utf-8')
    assert "publish('inbox_changed', {'chat': c.name, 'depth': n}, ephemeral=True, owner=c.person)" in src
    event_bus.publish('inbox_changed', {'chat': c.name, 'depth': 2}, ephemeral=True, owner=c.person)
    assert event_bus_capture.full[-1]['owner'] is alice


@nobody
def test_a_tickets_event_is_the_senders_even_from_the_drainer(event_bus_capture):
    import core.api_fastapi  # noqa: F401  (the routes import through it)
    from core.routes import chat as rc
    with rc._TICKETS_LOCK:
        rc._TICKETS['tk-owned'] = {'person': acting.ONE, 'chat': 'default', 'item': None, 'started': None,
                                   'turn': None, 'ended': None}
    try:
        rc._ticket_event('tk-owned', 'dropped', 'restart')          # nobody acting here
    finally:
        with rc._TICKETS_LOCK:
            rc._TICKETS.pop('tk-owned', None)
    last = event_bus_capture.full[-1]
    assert (last['type'], last['owner'], last['data']['state']) == ('inbox_ticket', acting.ONE, 'dropped')


def test_this_machines_speakers_are_everyones():
    """tts_playing / tts_stopped with surface 'local': the speakers in the
    room. (A browser's or a phone call's are the person's whose reply it is.)"""
    for rel in ('core/tts/tts_client.py', 'core/tts/pumpkin_chunker.py'):
        src = (ROOT / rel).read_text(encoding='utf-8')
        local = re.findall(r'publish\(Events\.TTS_(?:PLAYING|STOPPED), \{"surface": "local"\}([^)]*)\)', src)
        assert local and all(rest == ', owner=acting.EVERYONE' for rest in local), (rel, local)


def test_house_errors_on_the_task_error_name_say_they_are_everyones():
    """continuity_task_error is one name for unrelated things. A task's own
    error is its owner's (acting); these three are the house's and say so."""
    for rel, what in (('sapphire.py', '"task": "Wake Word"'), ('core/wakeword/wake_detector.py', '"task": "Wake Word"'),
                      ('core/personas/persona_manager.py', '"task": "Personas"')):
        src = (ROOT / rel).read_text(encoding='utf-8')
        at = src.index(what)
        assert 'publish(Events.CONTINUITY_TASK_ERROR, owner=acting.EVERYONE, data={' in src[at - 200:at], rel


def test_the_dead_active_prompt_event_is_gone():
    """A settings_changed for a key `active_prompt` that no page read; its
    `reason` carried the deleted prompt's name, a vault preset's included."""
    for path in list((ROOT / 'core').rglob('*.py')) + list((ROOT / 'functions').rglob('*.py')):
        if '/tests/' in path.as_posix():
            continue
        src = path.read_text(encoding='utf-8')
        assert '"key": "active_prompt"' not in src and 'deleted_active:' not in src.replace('`reason`', ''), path


# ── the real engine: no turn publishes an unowned event ──

@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def test_no_golden_turn_publishes_an_unowned_event(rig):
    """Every lane the turn golden flies: typed, with a tool, blocking, a turn
    named for another chat, a voice turn, a task in the background, a task
    with a chat's history, a turn for a chat that is not there."""
    import test_turn_golden as golden
    for scenario in golden.SCENARIOS:
        scenario(rig)
    assert rig.owners, "the scenarios publish events"
    unowned = sorted({name for name, owner in rig.owners if owner is None})
    assert unowned == [], f"published with nobody acting and no owner named: {unowned}"
    house = {name for name, owner in rig.owners if owner is acting.EVERYONE}
    assert house <= event_bus.EVERYONE_EVENTS
    assert {name for name, owner in rig.owners if owner is acting.ONE} >= {'ai_typing_start', 'message_added'}


# ── 7c: the stream door ──

def _event(name, owner, **data):
    e = Event(type=name, data=data, timestamp=0.0)
    e.owner = owner
    return e


def test_whose_stream_may_carry_what():
    from core.event_bus import is_for
    mine, theirs = _event('message_added', 'alice'), _event('message_added', 'bob')
    assert is_for(mine, 'alice') and not is_for(theirs, 'alice')
    assert is_for(_event('settings_changed', acting.EVERYONE), 'alice')
    assert is_for(_event('mind_changed', None), 'alice'), "unowned: counted where it is published, never dropped here"
    assert is_for({'type': 'keepalive'}, 'alice') and is_for({'type': 'connected', 'data': {}}, None)
    assert not is_for(mine, None), "a stream with nobody behind it gets nothing that is a person's"
    assert is_for(_event('plugin_reloaded', acting.EVERYONE), None)


def _stream(person, events):
    """The real /api/events route for `person`'s tab, fed these events; the type names it sent."""
    import core.api_fastapi  # noqa: F401
    from core.routes import chat as chatr

    class _Bus:
        async def async_subscribe(self):
            for e in events:
                yield e
    req = SimpleNamespace(session={'logged_in': True}, headers={})
    real = event_bus.get_event_bus
    event_bus.get_event_bus = lambda: _Bus()
    try:
        async def go():
            if person is None:
                resp = await chatr.event_stream(req, _=True)
            else:
                with acting.as_(person, 'browser'):
                    resp = await chatr.event_stream(req, _=True)        # the generator runs on after this block
            return [chunk async for chunk in resp.body_iterator]
        chunks = asyncio.run(go())
    finally:
        event_bus.get_event_bus = real
    return [json.loads(c[len('data: '):]) for c in chunks]


@nobody
def test_two_people_each_get_their_own_events_and_the_houses():
    """THE FIRST TWO-PERSON DELIVERY. Both have a chat called `default`: no
    check in the page could have told these apart."""
    events = [
        {'type': 'connected', 'data': {'sub_id': 'x'}},
        _event('message_added', 'alice', chat_name='default', role='user'),
        _event('message_added', 'bob', chat_name='default', role='user'),
        _event('voice_turn_chunk', 'bob', chat='default', text="Bob's words"),
        _event('chat_settings_changed', 'alice', chat='default', settings={'custom_context': "Alice's notes"}),
        _event('settings_changed', acting.EVERYONE, key='TTS_PROVIDER'),
        _event('mind_changed', None, scope='default'),
        {'type': 'keepalive'},
    ]
    alice, bob = _stream('alice', events), _stream('bob', events)
    assert [e['type'] for e in alice] == ['connected', 'message_added', 'chat_settings_changed', 'settings_changed',
                                         'mind_changed', 'keepalive']
    assert [e['type'] for e in bob] == ['connected', 'message_added', 'voice_turn_chunk', 'settings_changed',
                                       'mind_changed', 'keepalive']
    assert "Bob's words" not in json.dumps(alice) and "Alice's notes" not in json.dumps(bob)
    for sent in alice + bob:
        assert 'owner' not in sent and set(sent) <= {'type', 'data', 'timestamp'}


@nobody
def test_a_stream_with_nobody_behind_it_gets_only_the_houses():
    events = [_event('message_added', acting.ONE, chat_name='default'), _event('plugin_reloaded', acting.EVERYONE)]
    assert [e['type'] for e in _stream(None, events)] == ['plugin_reloaded']


def test_with_one_person_the_stream_carries_what_it_always_did():
    """Every owner is the one person and every stream is theirs: nothing is held back."""
    events = [_event('ai_typing_start', acting.ONE, chat='default'), _event('tts_playing', acting.EVERYONE, surface='local'),
              _event('inbox_changed', acting.ONE, chat='default', depth=1), _event('mind_changed', None)]
    assert [e['type'] for e in _stream(acting.ONE, events)] == ['ai_typing_start', 'tts_playing', 'inbox_changed', 'mind_changed']


@nobody
def test_the_real_bus_to_a_real_stream_two_people(monkeypatch):
    """End to end: the real EventBus, the real route, events published while the stream is open."""
    import core.api_fastapi  # noqa: F401
    from core.routes import chat as chatr
    bus = EventBus()
    monkeypatch.setattr(event_bus, '_bus', bus)

    async def go():
        req = SimpleNamespace(session={'logged_in': True}, headers={})
        with acting.as_('alice', 'browser'):
            resp = await chatr.event_stream(req, _=True)
        stream = resp.body_iterator.__aiter__()
        first = json.loads((await asyncio.wait_for(stream.__anext__(), 5))[6:])
        with acting.as_('bob', 'task'):
            bus.publish('message_added', {'chat_name': 'default', 'role': 'assistant'})      # Bob's turn, stamped by the bus
        with acting.as_('alice', 'task'):
            bus.publish('message_added', {'chat_name': 'default', 'role': 'user'})
        bus.publish('settings_changed', {'key': 'X'})
        got = [json.loads((await asyncio.wait_for(stream.__anext__(), 5))[6:]) for _ in range(2)]
        await stream.aclose()
        return first, got
    first, got = asyncio.run(go())
    assert first['type'] == 'connected'
    assert [(e['type'], e['data'].get('role')) for e in got] == [('message_added', 'user'), ('settings_changed', None)]


def test_a_listener_inside_the_server_hears_everyones_events(bus):
    """The filter is the door's alone. In publish it would starve cadence
    (her clock restarts on anyone's typing end), the voice doors (a deleted
    chat), notify, the glass and the daily record."""
    heard = _heard(bus, 'ai_typing_end', 'chat_deleted')
    with acting.as_('alice', 'test'):
        bus.publish('ai_typing_end', {'chat': 'default'})
    with acting.as_('bob', 'test'):
        bus.publish('chat_deleted', {'name': 'den'})
    assert [e.owner for e in heard] == ['alice', 'bob']
    src = (ROOT / 'core' / 'event_bus.py').read_text(encoding='utf-8')
    body = src.split('    def publish(self')[1].split('    def on(self')[0]
    assert 'is_for' not in body, "publish() must not filter by owner"
