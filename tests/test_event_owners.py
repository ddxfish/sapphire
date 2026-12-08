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
        async def async_subscribe(self, person=None):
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


# ── 7d: which keys name a chat, and whose store is asked about a sealed one ──

def test_the_keys_that_name_a_chat_are_per_event():
    from core.event_bus import chats_named
    assert chats_named('message_added', {'chat_name': 'den', 'role': 'user'}) == ['den']
    assert chats_named('ai_typing_end', {'chat': 'den', 'foreign': False}) == ['den']
    assert chats_named('documents_changed', {'scope': '__rag__:den'}) == ['den']
    assert chats_named('chat_switched', {'name': 'den', 'origin': None}) == ['den']
    assert chats_named('chat_created', {'name': 'den'}) == chats_named('chat_deleted', {'name': 'den'}) == ['den']
    assert sorted(chats_named('chat_renamed', {'old': 'den', 'new': 'attic'})) == ['attic', 'den']
    assert chats_named('game_state_changed', {'game': 'chess', 'session': 'den'}) == ['den']
    # `name` is a chat on those events only
    for other in ('prompt_changed', 'toolset_changed', 'scope_changed', 'tool_executing', 'agent_spawned'):
        assert chats_named(other, {'name': 'den'}) == [], other
    assert chats_named('mind_changed', {'scope': 'den'}) == [], "a memory scope is not a chat"
    assert chats_named('message_removed', None) == chats_named('x', 'junk') == chats_named('x', {'chat': 7}) == []


@pytest.fixture
def sealed(monkeypatch):
    """A bus where `secret` is sealed in the locked vault (an answer with no store behind it)."""
    monkeypatch.setattr(event_bus, '_hidden_chat_probes', [])
    event_bus.set_hidden_chat_probe(lambda name: name == 'secret')
    monkeypatch.setattr(event_bus, '_unowned', {})
    b = EventBus()
    q = queue.Queue()
    with b._lock:
        b._subscribers['tab'] = q
    return b, q


def _types(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait()['type'])
    return out


def test_a_sealed_chat_named_under_name_old_or_new_is_not_sent(sealed):
    """chat_switched / created / deleted name their chat under `name`,
    chat_renamed under `old` and `new`. The check read `chat`, `chat_name`
    and `scope`, so these went out with a sealed chat's name in them."""
    bus, q = sealed
    bus.publish('chat_deleted', {'name': 'secret', 'origin': None})
    bus.publish('chat_switched', {'name': 'secret'})
    bus.publish('chat_created', {'name': 'secret'})
    bus.publish('chat_renamed', {'old': 'secret', 'new': 'plain'})
    bus.publish('chat_renamed', {'old': 'plain', 'new': 'secret'})
    bus.publish('game_state_changed', {'game': 'chess', 'session': 'secret'})
    assert _types(q) == []
    bus.publish('chat_switched', {'name': 'desk'})
    bus.publish('prompt_changed', {'name': 'secret', 'action': 'loaded'})       # a PROMPT of that name
    bus.publish('scope_changed', {'kind': 'memory', 'name': 'secret'})          # a memory scope of that name
    assert _types(q) == ['chat_switched', 'prompt_changed', 'scope_changed']


class _Store:
    def __init__(self, person, sealed_names):
        self.person, self.sealed_names, self.asked = person, set(sealed_names), []

    def names_sealed_chat(self, name):
        self.asked.append(name)
        return name in self.sealed_names


@pytest.fixture
def two_stores(monkeypatch):
    """Alice's store has `diary` sealed in her locked vault. Bob has an ordinary chat `diary`."""
    monkeypatch.setattr(event_bus, '_hidden_chat_probes', [])
    monkeypatch.setattr(acting, 'store_owner', lambda store=None: getattr(store, 'person', acting.ONE))
    alice, bob = _Store('alice', {'diary'}), _Store('bob', ())
    event_bus.add_hidden_chat_probe(alice.names_sealed_chat)
    event_bus.add_hidden_chat_probe(bob.names_sealed_chat)
    b = EventBus()
    q = queue.Queue()
    with b._lock:
        b._subscribers['tab'] = q
    return b, q, alice, bob


@nobody
def test_a_persons_event_asks_only_that_persons_store(two_stores):
    """Every store was asked: Alice's sealed `diary` hid every event about
    Bob's ordinary `diary`, from Bob too."""
    bus, q, alice, bob = two_stores
    with acting.as_('bob', 'test'):
        bus.publish('message_added', {'chat_name': 'diary', 'role': 'user'})
    assert _types(q) == ['message_added'] and alice.asked == [] and bob.asked == ['diary']
    with acting.as_('alice', 'test'):
        bus.publish('message_added', {'chat_name': 'diary', 'role': 'user'})
        bus.publish('chat_deleted', {'name': 'diary'})
    assert _types(q) == [], "Alice's own sealed chat is still hidden, under either key"
    assert alice.asked == ['diary', 'diary'] and bob.asked == ['diary']


@nobody
def test_an_event_that_is_everyones_or_nobodys_asks_every_store(two_stores):
    """Hiding too much there loses a refresh; hiding too little shows a name."""
    bus, q, alice, bob = two_stores
    bus.publish('message_added', {'chat_name': 'diary'})                          # unowned
    bus.publish('settings_changed', {'key': 'X', 'chat': 'diary'})                # the house's
    bus.publish('message_added', {'chat_name': 'diary'}, owner=acting.EVERYONE)
    assert _types(q) == []
    bus.publish('message_added', {'chat_name': 'desk'})
    assert _types(q) == ['message_added']


@nobody
def test_an_answer_with_no_store_behind_it_is_asked_for_everyone(two_stores):
    bus, q, alice, bob = two_stores
    event_bus.add_hidden_chat_probe(lambda name: name == 'attic')
    with acting.as_('bob', 'test'):
        bus.publish('message_added', {'chat_name': 'attic'})
    assert _types(q) == []


@nobody
def test_a_store_whose_owner_cannot_be_told_is_asked(two_stores, monkeypatch):
    bus, q, alice, bob = two_stores

    def broken(store=None):
        raise RuntimeError('no owner')
    monkeypatch.setattr(acting, 'store_owner', broken)
    with acting.as_('bob', 'test'):
        bus.publish('message_added', {'chat_name': 'diary'})
    assert _types(q) == [], "cannot tell whose store: it is asked, and Alice's hides the name"


def test_with_one_person_every_store_is_asked_as_before(monkeypatch):
    """Every store's owner is the one person and so is every event's."""
    monkeypatch.setattr(event_bus, '_hidden_chat_probes', [])
    a, b = _Store(acting.ONE, {'secret'}), _Store(acting.ONE, ())
    event_bus.add_hidden_chat_probe(a.names_sealed_chat)
    event_bus.add_hidden_chat_probe(b.names_sealed_chat)
    assert event_bus._names_hidden_chat({'chat': 'secret'}, 'message_added', acting.ONE) is True
    assert event_bus._names_hidden_chat({'chat': 'desk'}, 'message_added', acting.ONE) is False
    assert a.asked == ['secret', 'desk'] and b.asked == ['desk']


def test_every_message_removed_names_its_chat():
    """Four sites in the chat store sent `message_removed` with no chat: a
    removal in a private chat could not be told from one in an ordinary chat,
    by the sealed-chat check or by a token's wall."""
    src = (ROOT / 'core' / 'chat' / 'history.py').read_text(encoding='utf-8')
    sites = re.findall(r'publish\(Events\.MESSAGE_REMOVED, \{[^}]*\}', src)
    assert len(sites) >= 6
    assert all('"chat_name"' in site for site in sites), [s for s in sites if '"chat_name"' not in s]


# ── 7e: `foreign`, one definition, against the owner's own open chat ──

def test_foreign_means_another_chat_than_the_one_open_in_its_owners_chat_view():
    from core.chat.history import foreign_to_open
    assert foreign_to_open('den', 'den') is False
    assert foreign_to_open('den', 'desk') is True
    assert foreign_to_open('den', None) is True, "the open chat could not be read: not known to be it"
    assert foreign_to_open('', 'desk') is False and foreign_to_open(None, None) is False, "no chat named: the open chat's own turn"


def test_every_door_that_publishes_foreign_asks_the_one_definition():
    """Eight places worked it out by hand, three ways (`bool(a) and a != b`,
    `bool(a != b)`, `a != b`). They agreed; nothing held them to it."""
    doors = {'core/chat/chat_streaming.py': 1, 'core/cadence.py': 1, 'core/conversation/driver.py': 1,
             'sapphire.py': 1, 'core/rooms.py': 4}
    for rel, n in doors.items():
        src = (ROOT / rel).read_text(encoding='utf-8')
        calls = len(re.findall(r'(?<!def )(?<!import )foreign_to_open\(', src))
        assert calls == n, (rel, calls)
    by_hand = re.compile(r"""['"]?_?foreign['"]?\s*[:=]\s*(bool\(|[\w.]+\s*!=)""")
    for path in [ROOT / 'sapphire.py', *(ROOT / 'core').rglob('*.py'), *(ROOT / 'functions').rglob('*.py')]:
        rel = path.relative_to(ROOT).as_posix()
        if '/tests/' in rel or '/mindpalace/' in rel:       # the palace's `foreign` is an instance id, not this flag
            continue
        for n, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
            assert not by_hand.search(line), f"{rel}:{n}: {line.strip()}"


@nobody
def test_a_turns_foreign_is_read_against_its_own_persons_open_chat():
    """Alice has `default` open; Bob has `den` open. A turn pinned to
    `default` is the open chat's for Alice and a turn elsewhere for Bob: each
    turn asks the store of whoever it is for."""
    from core.chat.chat_streaming import StreamingChat
    open_chat = {'alice': 'default', 'bob': 'den'}

    class _Chat:
        @property
        def session_manager(self):
            return SimpleNamespace(get_active_chat_name=lambda: open_chat[acting.person()])
    turn = StreamingChat.__new__(StreamingChat)
    turn.main_chat, turn.target_chat = _Chat(), 'default'
    with acting.as_('alice', 'test'):
        assert turn._typing_payload() == {'foreign': False, 'chat': 'default'}
    with acting.as_('bob', 'test'):
        assert turn._typing_payload() == {'foreign': True, 'chat': 'default'}
    turn.target_chat = None                              # the open chat's own typed turn
    with acting.as_('bob', 'test'):
        assert turn._typing_payload() == {'foreign': False, 'chat': 'den'}
