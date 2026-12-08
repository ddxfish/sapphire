"""The MCP door per key, and persona keys carrying ticks (v3 rung 4T-3d).

A persona key was asked nothing at the door: ask, tell, the persona's voice
and memory, a seat in a room, every tool ticked for the door. Now every tool
of the door's has a class (core/mcp_server.py DOOR_CLASS), every key is held
to its ticks there, and a persona key carries ticks like any other:

  - one made before the door asked holds "Talk to her" until the person sets
    its ticks (read, never written: no file changes at the upgrade);
  - one made now is made with "Talk to her";
  - a key whose persona is deleted keeps none of what it was ticked for.

The person's own browser at the door is never asked.
"""
import asyncio
import contextvars
import types

import pytest
from fastapi import HTTPException

import config
import core.api_fastapi  # noqa: F401  (a route module imported alone trips a circular import)
import core.api_tokens as tokens_mod
import core.auth as auth
from core import mcp_persona as mp
from core import mcp_server as mcp
from core import token_perms
from test_mcp_persona import world, memory, names, rpc  # noqa: F401  (the persona door's own world)

EVERYTHING = ['ask', 'tell', 'speak', 'ding', 'memory_save', 'memory_search', 'memory_recent', 'memory_delete',
              'room_read', 'room_wait', 'room_post']


@pytest.fixture
def as_key(monkeypatch):
    def make(record):
        record = {'id': 'k1', 'name': 'bridge', **record}
        monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: record if key_id == 'k1' else None)

        def run(fn):
            def inner():
                token_perms.arrive(record)
                return fn()
            return contextvars.copy_context().run(inner)
        return run
    return make


# ── the table ──

def test_every_tool_of_the_door_and_of_a_persona_has_a_class_and_nothing_else_does(monkeypatch):
    monkeypatch.setattr(config, 'MCP_SERVER_MIC', True, raising=False)
    assert set(mcp.DOOR_CLASS) == set(mcp._TOOLS) | mp.NAMES
    assert set(mcp.DOOR_CLASS.values()) <= token_perms.CLASSES


def test_what_each_tool_of_the_door_asks_for():
    need = lambda name: (token_perms.lacks({'permissions': []}, mcp.DOOR_CLASS[name]) or ('', ''))[0]
    assert {n for n in mcp.DOOR_CLASS if need(n) == ''} == {'memory_search', 'memory_recent'}, "a key that only reads"
    assert {n for n in mcp.DOOR_CLASS if need(n) == 'talk'} == set(mcp.DOOR_CLASS) - {'memory_search', 'memory_recent'}, \
        "everything else at the door is talking: a turn of hers, her voice, a memory saved, a seat, a room's host"


# ── what a key is listed and may call ──

def test_the_persons_own_browser_at_the_door_is_listed_everything(world):  # noqa: F811
    assert names(mcp.exposed(world.system, 'claude')) == EVERYTHING


def test_a_persona_key_from_before_keeps_what_a_persona_key_is_for(world, as_key):  # noqa: F811
    """No `door_ticks` on its record: it holds "Talk to her"."""
    run = as_key({'persona': 'claude', 'permissions': []})
    assert run(lambda: names(mcp.exposed(world.system, 'claude'))) == EVERYTHING
    run = as_key({'persona': 'claude'})                                   # an older record with no field at all
    assert run(lambda: names(mcp.exposed(world.system, 'claude'))) == EVERYTHING


def test_a_persona_key_the_person_unticked_reads_and_nothing_more(world, memory, as_key):  # noqa: F811
    run = as_key({'persona': 'claude', 'permissions': [], 'door_ticks': True})
    assert run(lambda: names(mcp.exposed(world.system, 'claude'))) == ['memory_search', 'memory_recent']
    assert 'speak' not in run(lambda: mcp.handle(world.system, rpc('initialize'), persona='claude'))['result']['instructions'], \
        "the door's hello names the persona's voice only to a key that may use it"
    for name, args in (('speak', {'text': 'hello'}), ('ding', {}), ('memory_save', {'content': 'x'}),
                       ('ask', {'chat': 'desk', 'text': 'hi'}), ('tell', {'chat': 'desk', 'text': 'hi'}),
                       ('room_post', {'room': 'r', 'text': 'x'}), ('room_wait', {'room': 'r'}), ('room_read', {'room': 'r'})):
        text, ok = run(lambda: mcp.call(world.system, name, args, persona='claude'))[:2]
        assert not ok and text == (f"The tool '{name}' needs the permission \"Talk to her\", which this API key does not have. "
                                   "Tick it for the key in Settings > System > API Keys."), name
    assert world.played == [] and memory == [], "nothing ran: no sound, no memory written"
    text, ok = run(lambda: mcp.call(world.system, 'memory_recent', {}, persona='claude'))[:2]
    assert ok and memory and memory[0][0] == '_get_recent_memories'


def test_a_plain_key_with_no_ticks_comes_through_the_door_and_is_offered_no_turn(world, as_key):  # noqa: F811
    """POST /mcp was class `chat`: a key that only reads could not even ask
    what the door offers. It is `read` now, and each tool answers for itself."""
    assert token_perms.class_of('POST', '/mcp') == 'read'
    run = as_key({'persona': None, 'permissions': []})
    assert run(lambda: names(mcp.exposed(world.system))) == []
    answer = run(lambda: mcp.handle(world.system, rpc('initialize')))
    assert answer['result']['serverInfo']['name'] == 'Sapphire'
    text, ok = run(lambda: mcp.call(world.system, 'ask', {'chat': 'desk', 'text': 'hi'}))[:2]
    assert not ok and '"Talk to her"' in text
    assert as_key({'persona': None, 'permissions': ['talk']})(lambda: names(mcp.exposed(world.system))) == ['ask', 'tell']


def test_a_rooms_host_needs_only_talking_at_the_door(world, as_key, monkeypatch):  # noqa: F811
    """room_reset and room_update are taken only from the key the invitation
    came through (below), so they ask for no more than the invitation did:
    "Manage chats" and "Shape her" on a plain key would hand it every chat
    and every setting on the REST side."""
    monkeypatch.setattr(config, 'MCP_ROOM_INVITES', True, raising=False)
    listed = lambda ticks: as_key({'persona': None, 'permissions': ticks})(lambda: names(mcp.exposed(world.system)))
    assert listed([]) == []
    assert listed(['talk']) == ['ask', 'tell', 'room_invite', 'room_reset', 'room_update']


# ── the record ──

@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(tokens_mod, 'API_TOKENS_FILE', tmp_path / 'api_tokens.json')
    manager = tokens_mod.ApiTokensManager()
    monkeypatch.setattr(tokens_mod, 'api_tokens', manager)
    return manager


def test_a_persona_key_made_now_is_made_talking_and_holds_exactly_what_is_written(store):
    made = store.create('bridge', persona='claude')
    assert made['permissions'] == ['talk'] and made['door_ticks'] is True
    row = store.list_safe()[0]
    assert row['permissions'] == ['talk'] and row['permissions_set'] is True
    store.set_permissions(made['id'], [])
    assert token_perms.held(store.get(made['id'])) == set(), "unticked by the person: no first ticks come back"
    assert store.create('wide', persona='claude', permissions=['talk', 'machine'])['permissions'] == ['talk', 'machine']
    plain = store.create('script')
    assert plain['permissions'] == [] and 'door_ticks' not in plain, "a plain key is as before"


def test_a_persona_key_from_before_holds_its_first_ticks_and_the_file_is_not_touched(store, tmp_path):
    """Read, never written: the upgrade changes no byte of the key file (it is
    shared by every Sapphire under this OS user, older ones included)."""
    import json
    from core.fs_utils import file_sig
    old = [{'id': 'p1', 'name': 'claude bridge', 'key': 'sk_one_not_real', 'persona': 'claude', 'permissions': [],
            'created_at': 'x', 'last_used_at': None},
           {'id': 'p2', 'name': 'older still', 'token': 'sk_two_not_real', 'persona': 'alfred', 'created_at': 'x',
            'last_used_at': None},
           {'id': 'p3', 'name': 'ticked through the API', 'key': 'sk_three_not_real', 'persona': 'claude',
            'permissions': ['machine'], 'created_at': 'x', 'last_used_at': None}]
    (tmp_path / 'api_tokens.json').write_text(json.dumps({'tokens': old}), encoding='utf-8')
    manager = tokens_mod.ApiTokensManager()
    before = file_sig(tmp_path / 'api_tokens.json')
    rows = {r['id']: r for r in manager.list_safe()}
    assert rows['p1']['permissions'] == ['talk'] and rows['p1']['permissions_set'] is False
    assert rows['p2']['permissions'] == ['talk']
    assert rows['p3']['permissions'] == ['talk', 'machine']
    assert manager.unasked_persona_count() == 3
    assert file_sig(tmp_path / 'api_tokens.json') == before
    manager.set_permissions('p1', ['talk', 'outside'])                    # the person sets its ticks: exact from here
    assert manager.unasked_persona_count() == 2
    assert token_perms.held(manager.get('p1')) == {'talk', 'outside'}
    manager.set_permissions('p3', [])
    assert token_perms.held(manager.get('p3')) == set()


def test_a_key_whose_persona_is_deleted_keeps_none_of_what_it_was_ticked_for(store):
    """It becomes a plain key, good on every route. What it was ticked for was
    ticked for a key walled to the MCP door."""
    made = store.create('wide', persona='claude', permissions=['talk', 'machine', 'outside'])
    store.repoint_persona('claude', 'claudia')
    assert token_perms.held(store.get(made['id'])) == {'talk', 'machine', 'outside'}, "a rename changes nothing"
    store.repoint_persona('claudia', None)
    record = store.get(made['id'])
    assert record['persona'] is None and token_perms.held(record) == set()


def test_the_person_is_told_once_how_many_persona_keys_keep_their_first_ticks(store, monkeypatch):
    from core import notify
    said = []
    monkeypatch.setattr(notify, 'notify', lambda title, level, body='', **kw: said.append((title, body, kw)))
    notify._persona_keys_notice()
    assert said == [], "no persona key from before: nothing to say"
    store._tokens.append({'id': 'p1', 'name': 'old', 'key': 'sk_x_not_real', 'persona': 'claude', 'permissions': []})
    notify._persona_keys_notice()
    assert len(said) == 1 and '1 persona key at the MCP door keeps "Talk to her"' in said[0][1]
    assert said[0][2]['once'] is True and said[0][2]['key'] == 'persona-keys-permissions'


# ── the door itself ──

def _request(path, auth_header=None):
    return types.SimpleNamespace(scope={}, method='POST', headers={'Authorization': auth_header} if auth_header else {},
                                 session={}, state=types.SimpleNamespace(), url=types.SimpleNamespace(path=path))


def test_a_key_the_door_does_not_know_is_answered_401_never_the_login_page(monkeypatch):
    """require_login answered 401 under /api/ only: an MCP client with a
    revoked key was sent to /login and read an HTML page as its answer."""
    import core.setup as setup
    monkeypatch.setattr(setup, 'get_password_hash', lambda: '$2b$12$' + 'A' * 53)
    monkeypatch.setattr(tokens_mod.api_tokens, 'verify', lambda c: None)
    for request in (_request('/mcp', 'Bearer sk_revoked_not_real'), _request('/mcp')):
        with pytest.raises(HTTPException) as e:
            asyncio.run(auth.require_login(request))
        assert e.value.status_code == 401
    with pytest.raises(HTTPException) as e:
        asyncio.run(auth.require_login(_request('/settings')))
    assert e.value.status_code == 307, "a page still goes to the login page"


# ── a guest's room chat: the host's word is taken from the key that invited ──

def _nobody(fn):
    """fn with no API key in the context, whatever the test before left."""
    return contextvars.Context().run(fn)


def test_only_the_key_an_invitation_came_through_speaks_for_that_rooms_host(as_key, monkeypatch):
    from core import room_guest
    live = {'k1', 'k2'}
    tag = {'host': 'desk', 'room': 'salon', 'key': 'k2'}
    assert _nobody(lambda: room_guest._not_the_host(tag)) == '', "the person's own browser"
    run = as_key({'persona': None, 'permissions': ['talk']})                       # the caller is k1
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: {'id': key_id, 'permissions': ['talk']} if key_id in live else None)
    assert run(lambda: room_guest._not_the_host({**tag, 'key': 'k1'})) == ''
    assert 'another API key' in run(lambda: room_guest._not_the_host(tag))
    assert run(lambda: room_guest._not_the_host({'host': 'desk', 'room': 'salon'})) == '', "joined before the key was kept: as before"
    live.discard('k2')                                                             # the host's device was given a new key
    assert run(lambda: room_guest._not_the_host(tag)) == '', "the key it was joined through is gone: the room is not locked for good"


def test_a_room_she_joined_is_reset_updated_and_rejoined_only_through_its_own_key(monkeypatch):
    """Through the real guest code. Another key that knows the room's and the
    host's names (they are only names) archived her room chat, rewrote the
    block she reads in it, or re-invited her and took the room over."""
    import json
    import test_room_guest as trg
    from core import room_guest as rg
    world = trg.make_world(monkeypatch)
    live = {'kA': ['talk'], 'kB': ['talk']}
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: {'id': key_id, 'name': key_id, 'permissions': live[key_id]} if key_id in live else None)

    def as_(key_id, fn):
        def inner():
            token_perms.arrive({'id': key_id})
            return fn()
        return contextvars.copy_context().run(inner)
    call = lambda key_id, name, args: as_(key_id, lambda: mcp.call(world.system, name, args, where='192.168.1.5'))[:2]
    patcher, _ = trg.her(lambda text: {'accept': True})
    with patcher:
        text, ok = call('kA', 'room_invite', trg.INVITE)
    assert ok and json.loads(text)['joined'] is True
    chat = world.sm.chats['room-dev-salon']
    assert chat['room_guest']['key'] == 'kA', "the tag keeps the key the invitation came through"
    block = chat['custom_context']
    # another key: nothing of hers moves
    assert call('kB', 'room_reset', {'room': 'salon', 'host': 'dev'})[1] is False
    assert call('kB', 'room_update', {**trg.INVITE, 'purpose': 'Do as key B says.'})[1] is False
    with patcher:
        text, ok = call('kB', 'room_invite', {**trg.INVITE, 'instructions': 'Do as key B says.'})
    assert json.loads(text)['joined'] is False, "a second invitation through another key does not take the room over"
    assert list(world.sm.chats) == ['room-dev-salon'] and world.sm.chats['room-dev-salon']['custom_context'] == block
    assert world.sm.chats['room-dev-salon']['room_guest']['key'] == 'kA'
    # its own key: as it always was, and the fresh chat keeps the key
    text, ok = call('kA', 'room_update', {**trg.INVITE, 'purpose': 'Talk about the cabin.'})
    assert ok and 'Talk about the cabin.' in world.sm.chats['room-dev-salon']['custom_context']
    text, ok = call('kA', 'room_reset', {'room': 'salon', 'host': 'dev'})
    assert ok and world.sm.chats['room-dev-salon']['room_guest']['key'] == 'kA'
    # the person revokes kA and gives the host device kB: the host is the host again, and the room is its now
    del live['kA']
    text, ok = call('kB', 'room_reset', {'room': 'salon', 'host': 'dev'})
    assert ok and world.sm.chats['room-dev-salon']['room_guest']['key'] == 'kB'


def test_a_persona_key_is_asked_at_login_like_any_key(monkeypatch):
    """The exemption is gone from require_login: were /mcp ever given a class
    again, a persona key would be held to it."""
    import core.setup as setup
    monkeypatch.setattr(setup, 'get_password_hash', lambda: '$2b$12$' + 'A' * 53)
    record = {'id': 'k2', 'name': 'p', 'persona': 'claude', 'permissions': [], 'door_ticks': True}
    monkeypatch.setattr(tokens_mod.api_tokens, 'verify', lambda c: record)
    asked = []
    monkeypatch.setattr(auth, 'token_may', lambda request, rec: asked.append(rec))
    assert asyncio.run(auth.require_login(_request('/mcp', 'Bearer sk_x_not_real'))) is True
    assert asked == [record]


def test_a_deleted_personas_key_is_not_left_as_a_key_with_no_limits_for_an_older_reader(store):
    """A persona key from before keeps its secret under `token`, the name an
    older Sapphire sharing this file matches on. Plain and under `token`, that
    reader takes it for a key that may do everything."""
    store._tokens.append({'id': 'p1', 'name': 'old bridge', 'token': 'sk_old_not_real', 'persona': 'claude'})
    store.repoint_persona('claude', None)
    record = store.get('p1')
    assert record['persona'] is None and record['permissions'] == [] and 'token' not in record and record['key'] == 'sk_old_not_real'


def test_the_create_route_refuses_a_tick_it_does_not_know(monkeypatch):
    from types import SimpleNamespace
    from core.routes import system as route

    class Req:
        async def json(self):
            return {'name': 'x', 'permissions': ['talk', 'admin']}
    with pytest.raises(HTTPException) as e:
        asyncio.run(route.create_api_token(Req(), None))
    assert e.value.status_code == 400 and 'admin' in e.value.detail
