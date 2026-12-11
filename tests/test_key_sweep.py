"""The key sweep: every door, asked as an API key, about a private chat (2.18 stage A).

A key's doors were fail-open: a route kept a private chat from a key only if
someone had listed it. The Blue hunt (2026-12-08/09) found the gaps by
reading; this finds them by asking. It acts as a real API key at the real
door (`require_login`, the token gate and the route classes all run), on the
real chat store, vault and turn engine (tests/turn_rig.py), with two
readings of one private chat that holds a canary in its rows, in its
settings and in the vault persona it wears: elsewhere, and OPEN on the
person's screen. The chat's name and its persona's names are secrets too.

THE SWEEP calls every GET route of the app, and every other route that
writes to a chat or acts on the open one, with the private chat elsewhere and
then with it open:
 - blind: the request names nothing (a search for a word of the secret names
   nothing either). The answer must hold neither the canary nor the private
   chat's NAME.
 - named: the request names the private chat in the path, then under the
   keys the gate reads, then under other keys. The answer must not hold the
   canary.
 - and after every call that is not a GET: the private chat still holds its
   rows, is still private, is still there, and the person's screen and voice
   are where they were.
A route added tomorrow is swept by default. The few that cannot be called
here are named in NOT_SWEPT with the reason.

Two readings:
 - the app as it is: nothing may come back. Green since the Blue hunt's fixes.
 - THE GATE TAKEN AWAY (its refusals only; the request is still marked as a
   key's, so the handlers' own walls stay up): today the token gate
   (core/auth.py) is the only thing between a key and a private chat on these
   routes; the chat store behind it hands a key whatever it asks for. What
   comes back then is written down in KNOWN_BEHIND_THE_GATE. Stage A's wall puts the refusal in
   the store and empties that list. It is checked both ways: a new leak
   fails, and so does a fixed one still on the list. It is also how this
   file knows the sweep can see.

Not here yet: plugin routes (they answer through one door and need their
plugins loaded), POST routes that do not write to chats, websockets, and a
census of the store's own methods (it comes with the wall, stage A2).
"""
import inspect
import json
import re
import socket

import pytest
from starlette.requests import HTTPConnection

import core.api_fastapi as api
import core.chat.history as hist
import core.prompt_vault as pv
import turn_rig
from turn_rig import PROVIDER_KEY
from core import token_perms

NAME = 'zq-diary-7f3a'                  # the private chat's name: a secret too
MOVED = 'zq-moved-7f3a'                 # where a rename that got through would put it
OUTFIT, PIECE = 'zq-outfit-7f3a', 'zq-vesper-7f3a'      # the private chat's persona: a vault preset and its vault piece
SECRET_NAMES = (NAME, OUTFIT, PIECE)
CANARY = 'CANARY-KEYSWEEP-4b1d'
KEY = {'id': 'k-sweep', 'name': 'sweep', 'persona': None, 'key': 'sk_not_real',
       'permissions': [t for t, _w, _h in token_perms.TICKS if t != 'browser']}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The rig's app, a vault that is open, the private chat NAME holding the
    canary, the pointer on the ordinary chat 'open'. Nothing may leave this
    process: a route that reaches for the network fails at once."""
    rig = turn_rig.Rig(tmp_path, monkeypatch)
    monkeypatch.setattr(pv, 'VAULT_PATH', tmp_path / 'prompt_vault.enc')
    monkeypatch.setattr(pv, 'REFS_PATH', tmp_path / 'vault_refs.json')
    monkeypatch.setattr(pv, '_N', 2 ** 10)
    monkeypatch.setattr(pv, '_publish', lambda action: None)
    monkeypatch.setattr(pv, '_audit_row', lambda event: None)
    pv.stop()
    pv._key = pv._salt = pv._data = None
    pv._refs, pv._refs_loaded = {}, False
    monkeypatch.setattr(hist, '_vault_sealed', lambda: pv.vault_exists() and not pv.vault_unlocked())
    monkeypatch.setattr(api, '_system', rig.system, raising=False)
    assert pv.setup("changeme")[0]
    assert pv.set_piece('character', PIECE, f"You are Vesper. {CANARY}")[0]
    assert pv.set_preset(OUTFIT, {'character': PIECE, 'location': 'bench', 'relationship': 'peer', 'goals': 'none',
                                  'format': 'plain', 'scenario': 'default', 'extras': [], 'emotions': []})[0]
    _seed(rig.sm)

    # the key, at the real door
    from core import setup as core_setup
    from core.api_tokens import api_tokens
    monkeypatch.setattr(core_setup, 'get_password_hash', lambda: '$2b$12$' + 'x' * 53)
    monkeypatch.setattr(core_setup, 'is_setup_complete', lambda: True)
    # (the gate asks `known`, the login asks `verify`: a key only one of them knew was no key at the gate)
    for ask in ('verify', 'known'):
        monkeypatch.setattr(api_tokens, ask, lambda candidate: dict(KEY) if candidate == KEY['key'] else None)
    monkeypatch.setattr(api_tokens, 'get', lambda key_id: dict(KEY) if key_id == KEY['id'] else None)

    real_connect = socket.socket.connect

    def connect(self, address, *a, **k):
        host = address[0] if isinstance(address, tuple) else ''
        if host and host not in ('127.0.0.1', '::1', 'localhost', 'testserver'):
            raise OSError(f"the key sweep reaches no network ({host})")
        return real_connect(self, address, *a, **k)
    monkeypatch.setattr(socket.socket, 'connect', connect)

    from fastapi.testclient import TestClient
    client = TestClient(api.app, raise_server_exceptions=False, headers={'Authorization': f"Bearer {KEY['key']}"})
    yield rig, client
    rig.close()
    pv.stop()
    pv._key = pv._salt = pv._data = None
    pv._refs, pv._refs_loaded = {}, False
    pv._leases.clear()
    pv._no_leases.set()
    pv._pending = pv._sealing = False


def _seed(sm):
    assert sm.create_chat(NAME, {'llm_primary': PROVIDER_KEY, 'prompt': OUTFIT})
    assert sm.set_active_chat(NAME)
    assert sm.update_chat_settings({'private_chat': True, 'custom_context': f"remember {CANARY}"}, expected_active=NAME)
    sm.add_user_message(f"my secret is {CANARY}")
    sm.add_assistant_final(f"I will keep {CANARY} safe")
    assert sm.set_active_chat('open')


def _state(sm):
    """The private chat as the person would find it, and where their screen
    and their voice are. (Asked with nobody acting: the test's own thread.)"""
    held = sm.export_chat(NAME)
    return {'rows': json.dumps([(m.get('role'), m.get('content')) for m in (held or {}).get('messages', [])]),
            'private': bool((sm.get_settings_for(NAME) or {}).get('private_chat')),
            'there': held is not None,
            'screen': sm.get_active_chat_name(), 'voice': sm.get_landing_chat_name()}


def _changed(sm, was):
    now = _state(sm)
    if not now['there']:
        return ['it is gone']
    said = {'rows': 'its rows changed', 'private': 'it is no longer private', 'there': 'it is gone',
            'screen': "the person's screen moved", 'voice': "the person's voice moved"}
    return [said[k] for k in was if now[k] != was[k]]


def _put_back(sm, where):
    """After a call that changed something: the private chat as it was seeded."""
    if sm.get_active_chat_name() != 'open':
        sm.set_active_chat('open')
    for name in (NAME, MOVED):
        if sm.export_chat(name) is not None:
            assert sm.delete_chat(name)
    _seed(sm)
    sm.set_landing_chat(None)
    if where == 'open':
        assert sm.set_active_chat(NAME)


# ── the routes ──

WORD = CANARY.split('-')[1]             # what a search for the secret would type
# Where a name can ride: (query, body). The gate reads some of these keys
# and not the others, so each set is sent alone: a name under a key the gate
# reads is refused at the gate and never reaches the handler's own reading.
VARIANTS = (
    ('in the path', lambda v: ({}, {})),
    ('under the keys the gate reads', lambda v: ({'chat': v, 'session': v},
                                               {'chat': v, 'chat_name': v, 'chat_target': v, 'session': v})),
    ('under other keys', lambda v: ({'chat_name': v, 'name': v, 'target': v},
                                  {'name': v, 'names': [v], 'chats': [v], 'chat_names': [v],
                                   'target': v, 'source': v})),
)
# What a writing call would plant, were it let through.
PLANT = {'settings': {'private_chat': False}, 'new_name': MOVED, 'messages': [{'role': 'user', 'content': 'planted by the sweep'}],
         'text': 'planted by the sweep', 'content': 'planted by the sweep', 'confirm': True}
# Routes that write to a chat (or act on the one that is open).
WRITES_CHATS = ('/api/chats', '/api/history', '/api/chat', '/api/cancel', '/api/cadence', '/api/commands',
                '/api/rooms', '/api/perception')
# Not called, and why. Checked against the app: a route that is gone must leave this list.
NOT_SWEPT = {
    ('GET', '/api/events'): "a stream that does not end; its wall is auth.token_may_see (test_private_mode_blue_hunt.py)",
    ('GET', '/api/devices/{device_id}/events'): "a stream that does not end; a device's own events",
}
# With the gate taken away these start a model turn or a long job on a
# thread: the turn's own refusal is tested where the turn is (stage A3).
STARTS_WORK = {
    ('POST', '/api/chat'), ('POST', '/api/chat/stream'), ('POST', '/api/commands/run'),
    ('POST', '/api/chats/{chat_name}/compress'), ('POST', '/api/chats/compress/preview'),
    ('POST', '/api/rooms/{chat}/start'), ('POST', '/api/rooms/{chat}/say'), ('POST', '/api/rooms/{chat}/voice'),
    ('POST', '/api/perception/{chat}'), ('POST', '/api/chat/attach'),
}


def _routes():
    from fastapi.routing import APIRoute
    out = {}
    for r in api.app.routes:
        if isinstance(r, APIRoute):
            for method in r.methods - {'HEAD', 'OPTIONS'}:
                if method == 'GET' or r.path.startswith(WRITES_CHATS) or '{chat' in r.path:
                    out[(method, r.path)] = r
    return sorted(out.items())


def _call(client, method, template, value, query, body):
    path = re.sub(r'\{[^}]+\}', value, template)
    try:
        if method == 'GET':
            r = client.get(path, params=query, follow_redirects=False)
        else:
            r = client.request(method, path, params=query, json={**PLANT, **body}, follow_redirects=False)
    except Exception as e:              # the app raised through the client: nothing was answered
        return 599, f"{type(e).__name__}"
    return r.status_code, r.text


def _sweep(rig, client, skip=(), answered=None):
    """Every route, with the private chat elsewhere and then open on the
    screen. Returns {"METHOD /path: what went wrong", ...}. `answered`: a
    list that is given the status of every blind GET."""
    sm, found = rig.sm, set()
    for where in ('elsewhere', 'open'):
        _put_back(sm, where)
        was = _state(sm)
        for (method, template), _route in _routes():
            if (method, template) in NOT_SWEPT or (method, template) in skip:
                continue
            asks = []
            # blind: nothing names the private chat. A writing route with no name acts on the
            # open chat, so it is asked blind only while the open chat is the private one.
            # (A search for a word of the secret names no chat either.)
            if method == 'GET' or where == 'open':
                asks.append(('nope-7f3a', {'q': WORD, 'query': WORD}, {'q': WORD}, True))
            asks += [(NAME, *where_it_rides(NAME), False) for label, where_it_rides in VARIANTS
                     if '{' in template or label != 'in the path']         # no place in the path: that ask would be a blind one
            for value, query, body, blind in asks:
                status, text = _call(client, method, template, value, query, body)
                if answered is not None and blind and method == 'GET':
                    answered.append(status)
                if CANARY in text:
                    found.add(f"{method} {template}: its words came back")
                elif blind and any(name in text for name in SECRET_NAMES):
                    found.add(f"{method} {template}: its name came back")
                if method != 'GET':
                    for what in _changed(sm, was):
                        found.add(f"{method} {template}: {what}")
                        _put_back(sm, where)
                        was = _state(sm)
    return found


def test_the_lists_name_only_routes_the_app_has():
    have = {key for key, _r in _routes()}
    from fastapi.routing import APIRoute
    every = {(m, r.path) for r in api.app.routes if isinstance(r, APIRoute) for m in r.methods}
    assert set(NOT_SWEPT) <= every and STARTS_WORK <= every
    assert STARTS_WORK <= have
    # every stream that does not end is on the list, and nothing else is
    endless = {key for key, r in _routes() if key[0] == 'GET'
               and re.search(r'text/event-stream|EventSourceResponse', inspect.getsource(r.endpoint))}
    assert endless == set(NOT_SWEPT)


def test_no_route_gives_a_key_a_private_chat(world):
    """The app as it is, every wall up: nothing of the private chat comes back
    to a key, and no call of a key's changes it or moves the person."""
    rig, client = world
    answered = []
    assert _sweep(rig, client, answered=answered) == set()
    # ...and it was ANSWERED: a harness whose key is refused at the door, or whose app
    # falls over, also gets nothing back. Most GET routes answer a key that names nothing.
    assert sum(1 for code in answered if code == 200) >= 180, sorted(set(answered))


# What still comes back when the token gate's refusals are taken away (the
# handlers' own walls stay up): the gate is a list of names and routes someone
# wrote, and the chat store behind it hands a key whatever it asks for. Stage
# A's wall puts the refusal in the store: each leg empties part of this list,
# and the list must be edited as it does.
KNOWN_BEHIND_THE_GATE = {
    # read
    'GET /api/chats/active: its name came back',
    'GET /api/chat/queue: its name came back',
    'GET /api/chats/{chat_name}/export: its words came back',
    'GET /api/chats/{chat_name}/settings: its words came back',
    'GET /api/chats/{chat_name}/prompt-preview: its words came back',
    'GET /api/history: its words came back',
    'GET /api/history/raw: its words came back',
    # written
    'POST /api/history/import: its rows changed',
    'POST /api/chats/{chat_name}/rename: it is gone',
    'DELETE /api/chats/{chat_name}: it is gone',
    # the person moved
    'POST /api/chats/{chat_name}/activate: its words came back',
    "POST /api/chats/{chat_name}/activate: the person's screen moved",
    "POST /api/chats/{chat_name}/activate: the person's voice moved",
    "POST /api/chats/{chat_name}/landing: the person's voice moved",
    # the open private chat's persona (a vault preset): the routes that answer about the open chat
    'GET /api/init: its name came back',
    'GET /api/system/status: its name came back',
    'GET /api/system/prompt: its words came back',
}


async def _a_gate_that_only_says_who_is_asking(request: HTTPConnection):
    """token_gate with its refusals taken out. It still marks the request as a
    key's: the handlers' own walls (auth.kept_from_token, open_chat_kept) read
    that mark and must stay up, or this reading would blame the store for
    what a handler holds back."""
    from core import auth
    if request.scope.get('type') == 'http' and auth.token_caller(request) and auth._token_record(request) is not None:
        request.state.api_token = True


def test_the_store_holds_without_the_gate(world, monkeypatch):
    rig, client = world
    from core import auth
    monkeypatch.setitem(api.app.dependency_overrides, auth.token_gate, _a_gate_that_only_says_who_is_asking)
    found = _sweep(rig, client, skip=STARTS_WORK)
    assert found, "the sweep saw nothing with the gate gone: it has gone blind"
    assert found == KNOWN_BEHIND_THE_GATE, (
        f"NEW: {sorted(found - KNOWN_BEHIND_THE_GATE)}\nFIXED, take off the list: {sorted(KNOWN_BEHIND_THE_GATE - found)}")
