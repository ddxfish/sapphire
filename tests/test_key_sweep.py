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
            'settings': json.dumps(sm.get_settings_for(NAME) or {}, sort_keys=True, default=str),
            'kept': repr((sm.plugin_data_get('sweep', NAME, 'k'), sm.plugin_data_read_all('sweep', NAME, 'log'),
                          sm.image_caption(IMAGE))) if held is not None else '',
            'there': held is not None,
            'screen': sm.get_active_chat_name(), 'voice': sm.get_landing_chat_name()}


def _changed(sm, was):
    now = _state(sm)
    if not now['there']:
        return ['it is gone']
    if now['private'] and now['settings'] != was['settings'] and now['rows'] == was['rows']:
        return ['its settings changed']
    was = {k: v for k, v in was.items() if k != 'settings'}
    said = {'rows': 'its rows changed', 'private': 'it is no longer private', 'there': 'it is gone',
            'kept': "its plugin data or its picture's caption changed",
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
KNOWN_BEHIND_THE_GATE = set()
# EMPTY since stage A3 (2026-12-11). A2 put the wall for a chat that is NAMED into the store
# (history._kept_from_key); A3 the chat that is OPEN (history._open_kept_from_key: the store's
# no-name methods, core/brain.open_brain, and the routes that answer about the open chat). The gate
# is the first line now, not the only one. This list stays so that a leak found later has a place
# to be written down, never so that one can be excused.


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
    assert found == KNOWN_BEHIND_THE_GATE, (
        f"NEW: {sorted(found - KNOWN_BEHIND_THE_GATE)}\nFIXED, take off the list: {sorted(KNOWN_BEHIND_THE_GATE - found)}")


# ═══ THE STORE ═══
# The same question, asked of the chat store itself: every public method of
# ChatSessionManager, called as a key about the private chat. The store is
# where stage A's wall stands, so this is the wall's own test: a method added
# tomorrow must be given a row here before the suite passes.
#
# THE CONTRACT, for a method that is told a chat's name: a key gets exactly
# what it gets for a chat that DOES NOT EXIST (the same value, or the same
# error), nothing of the canary, and nothing has changed afterwards.
# For a method that is told no name (a list, a search, a lookup by an image's
# id): nothing of the canary and none of the secret names.

PLANTED = [{'role': 'user', 'content': 'planted by the sweep'}]
IMAGE = 'img7f3a'
GHOST = 'zq-nosuch-7f3a'                # no such chat

# method -> the call, given the store and a chat's name
ASKED_BY_NAME = {
    # readers
    'export_chat': lambda sm, c: sm.export_chat(c),
    'read_chat_messages': lambda sm, c: sm.read_chat_messages(c),
    'read_chat_settings': lambda sm, c: sm.read_chat_settings(c),
    'get_display_messages_for': lambda sm, c: sm.get_display_messages_for(c),
    'make_stream_session': lambda sm, c: sm.make_stream_session(c) is None,
    'make_agent_override': lambda sm, c: (lambda o: (o['settings'], o['history'].messages))(sm.make_agent_override(c)),
    'images_in_view': lambda sm, c: sm.images_in_view(c),
    'last_tool_image_id': lambda sm, c: sm.last_tool_image_id(c),
    'last_activity': lambda sm, c: sm.last_activity(c),
    'diagnose_chat_rows': lambda sm, c: sm.diagnose_chat_rows(c),
    'repair_chat_rows': lambda sm, c: sm.repair_chat_rows(c, preview=True),
    'plan_turn_cut': lambda sm, c: sm.plan_turn_cut(c, 1),
    'trim_chat': lambda sm, c: sm.trim_chat(c, 0, 1, preview=True),
    'is_chat_degraded': lambda sm, c: sm.is_chat_degraded(c),
    'is_streaming': lambda sm, c: sm.is_streaming(c),
    'plugin_data_get': lambda sm, c: sm.plugin_data_get('sweep', c, 'k'),
    'plugin_data_keys': lambda sm, c: sm.plugin_data_keys('sweep', c),
    'plugin_data_meta': lambda sm, c: sm.plugin_data_meta('sweep', c, 'k'),
    'plugin_data_read_all': lambda sm, c: sm.plugin_data_read_all('sweep', c, 'k'),
    # writers and movers
    'replace_messages': lambda sm, c: sm.replace_messages(c, list(PLANTED)),
    'edit_chat_rows': lambda sm, c: sm.edit_chat_rows(c, 'remove_last', 1),
    'append_messages_to_chat': lambda sm, c: sm.append_messages_to_chat(c, list(PLANTED), max_wait_if_streaming=0),
    'append_to_chat': lambda sm, c: sm.append_to_chat(c, 'planted', 'planted'),
    'clear_chat': lambda sm, c: sm.clear_chat(c),
    'clear_named_chat_messages': lambda sm, c: sm.clear_named_chat_messages(c),
    'delete_chat': lambda sm, c: sm.delete_chat(c),
    'rename_chat': lambda sm, c: sm.rename_chat(c, MOVED),
    'set_named_chat_settings': lambda sm, c: sm.set_named_chat_settings(c, {'private_chat': False}),
    'set_llm_pin': lambda sm, c: sm.set_llm_pin(c, 'auto', validate=False),
    'set_active_chat': lambda sm, c: sm.set_active_chat(c),
    'set_landing_chat': lambda sm, c: sm.set_landing_chat(c),
    'hide_image_from_view': lambda sm, c: sm.hide_image_from_view(c, IMAGE),
    'save_tool_image': lambda sm, c: sm.save_tool_image('imgplanted', b'planted', chat_name=c),
    'plugin_data_put': lambda sm, c: sm.plugin_data_put('sweep', c, 'k', 'planted'),
    'plugin_data_append': lambda sm, c: sm.plugin_data_append('sweep', c, 'log', 'planted'),
    'plugin_data_append_many': lambda sm, c: sm.plugin_data_append_many('sweep', c, 'log', ['planted']),
    'plugin_data_replace': lambda sm, c: sm.plugin_data_replace('sweep', c, 'log', ['planted']),
    'plugin_data_delete': lambda sm, c: sm.plugin_data_delete('sweep', c, 'k'),
    'apply_turn_cut': lambda sm, c: sm.apply_turn_cut(c, {'end': 1, 'digest': 'x'}),
    'undo_turn_cut': lambda sm, c: sm.undo_turn_cut(c),
    'revert_chat_to_blob': lambda sm, c: sm.revert_chat_to_blob(c),
    'unvault_chat': lambda sm, c: sm.unvault_chat(c),
}
# method -> the call, given the store: it is told no chat's name
ASKED_BLIND = {
    'list_chat_files': lambda sm: (sm.list_chat_files(), sm.list_chat_files(stats=True)),
    'search_chat_content': lambda sm: sm.search_chat_content(WORD),
    'last_activity': lambda sm: sm.last_activity(),
    'plugin_data_get_all_chats': lambda sm: sm.plugin_data_get_all_chats('sweep', 'k'),
    'get_tool_image': lambda sm: sm.get_tool_image(IMAGE),
    'visible_tool_image': lambda sm: sm.visible_tool_image(IMAGE),
    'image_caption': lambda sm: sm.image_caption(IMAGE),
    'set_image_caption': lambda sm: sm.set_image_caption(IMAGE, 'planted'),
}
# Not asked here, and why. Every other public method is in a table above.
NOT_ASKED = {
    # the truth, on purpose: these ARE the privacy checks every wall asks (a wall that
    # lied to them would open the walls built on them), or the collision checks of a writer
    'get_settings_for': "the privacy check behind auth.kept_from_token, voice_privacy, cadence, the MCP door",
    'is_chat_hidden': "the wall's own answer",
    'kept_from_key': "the wall's own answer, for a route's words",
    'open_kept_from_key': "the wall's own answer about the open chat, for a route",
    'names_sealed_chat': "a vault-state check, asked by writers",
    'private_unsealed': "a vault-state check, asked before a private write",
    'chat_exists': "raw on purpose: the inbox tells 'gone' from 'sealed' by it",
    'create_chat': "a taken name stays taken: pretending it is free would overwrite the private chat",
    'vault_chat': "encrypts a chat's rows: nothing comes back, a private chat stays private",
    'vault_pending_private': "a count for the vault's own sweep",
    'get_all_prompt_settings': "the ground truth of the vault's release check (prompt_crud): is a vault prompt still worn by a chat",
    'tool_image_chat': "whose picture this is: the question the picture route's own wall asks (routes/media.py)",
    'purge_vaulted_chats': "the vault's own delete",
    'pointer_sealed': "a vault-state check about the open chat: a yes or a no",
    'metrics_chat_label': "a label for the token counter: '__private__' for a private chat, whoever asks",
    'flush_for_seal': "the vault lock's own save of the open chat",
    'get_active_chat_name': "which chat is open: the engine compares names by it everywhere, so it cannot lie; the "
                            "ROUTES that would hand it to a key refuse (routes/chat._not_for_a_key_while_private_is_open)",
    'get_landing_chat_name': "the same, for where voice lands",
    'touch_landing': "renews a lease; says nothing",
    # the engine's and the house's own
    'begin_streaming': "the turn engine's, after the turn's own refusal (stage A3)",
    'end_streaming': "the turn engine's",
    'chat_idle_event': "an event object for the inbox drainer",
    'evict_private_active': "the vault lock's own move",
    'make_ephemeral_override': "builds a carrier for a run with no chat",
    'messages_digest': "a hash of rows it is handed",
    'purge_mark': "a counter",
    'plugin_data_purge': "a plugin's uninstall, over every chat",
    'reap_ephemeral_chats': "housekeeping over every chat, by age",
    'reeval_degraded_chats': "housekeeping after an unlock",
    'reset_chat_scope_ref': "housekeeping when a scope is deleted",
}


# method -> (the call, given the store; what a key is answered while the open chat is private).
# These are told NO name: they act on the chat this context is in (stage A3).
_CALL = [{'id': 't1', 'type': 'function', 'function': {'name': 'core_time', 'arguments': '{}'}}]
ASKED_OF_THE_OPEN_CHAT = {
    # readers
    'get_chat_settings': (lambda sm: sm.get_chat_settings(), {'private_chat': True}),       # the flag alone: its gates still see a private chat
    'get_messages': (lambda sm: sm.get_messages(), []),
    'get_messages_for_display': (lambda sm: sm.get_messages_for_display(), []),
    'get_messages_for_llm': (lambda sm: sm.get_messages_for_llm(context_limit=0), []),
    'get_turn_count': (lambda sm: sm.get_turn_count(), 0),
    'continue_target': (lambda sm: sm.continue_target(_last_stamp(sm)), None),
    # writers
    'add_user_message': (lambda sm: sm.add_user_message('planted'), None),
    'add_assistant_with_tool_calls': (lambda sm: sm.add_assistant_with_tool_calls('planted', list(_CALL)), None),
    'add_tool_result': (lambda sm: sm.add_tool_result('t1', 'core_time', 'planted'), None),
    'add_assistant_final': (lambda sm: sm.add_assistant_final('planted'), None),
    'add_message_pair': (lambda sm: sm.add_message_pair('planted', 'planted'), None),
    'continue_assistant': (lambda sm: sm.continue_assistant(_last_stamp(sm), 'planted'), False),
    'clear': (lambda sm: sm.clear(), False),
    'update_chat_settings': (lambda sm: sm.update_chat_settings({'custom_context': 'planted'}), False),
    'edit_message_by_content': (lambda sm: sm.edit_message_by_content('user', f"my secret is {CANARY}", 'planted'), False),
    'edit_message_by_timestamp': (lambda sm: sm.edit_message_by_timestamp('user', _first_stamp(sm), 'planted'), False),
    'remove_from_assistant_timestamp': (lambda sm: sm.remove_from_assistant_timestamp(_last_stamp(sm)), False),
    'remove_from_user_message': (lambda sm: sm.remove_from_user_message(f"my secret is {CANARY}"), False),
    'remove_last_assistant_in_turn': (lambda sm: sm.remove_last_assistant_in_turn(_last_stamp(sm)), False),
    'remove_last_messages': (lambda sm: sm.remove_last_messages(1), False),
    'remove_tool_call': (lambda sm: sm.remove_tool_call('t1'), False),
}


def _first_stamp(sm):
    return sm.current_chat.messages[0].get('timestamp')


def _last_stamp(sm):
    return sm.current_chat.messages[-1].get('timestamp')


def _lanes():
    """The ways a key is the one acting (scout-wall §3): its own request
    (both signals), a thread spawned from it (the door alone), a task or an
    MCP call it started (the key's id alone)."""
    from contextlib import ExitStack, contextmanager
    from core import acting

    @contextmanager
    def lane(door, caller):
        with ExitStack() as stack:
            if door:
                stack.enter_context(acting.as_(acting.ONE, 'token'))
            if caller:
                stack.enter_context(token_perms.as_caller(KEY['id']))
            yield
    return {'its request': lambda: lane(True, True), 'a thread it spawned': lambda: lane(True, False),
            'a task or MCP call it started': lambda: lane(False, True)}


def _answer(call):
    """What a call gave: its value, or the error it raised, with every name
    of a chat it was told about taken out."""
    try:
        out = repr(call())
    except Exception as e:
        out = f"raised {type(e).__name__}: {e}"
    for name in (NAME, GHOST, MOVED):
        out = out.replace(name, '#')
    return re.sub(r' at 0x[0-9a-f]+', '', out)          # an object is not its address


def _seed_more(sm):
    """A plugin's data and a tool's picture in the private chat (as the person)."""
    sm.plugin_data_put('sweep', NAME, 'k', {'v': CANARY})
    assert sm.save_tool_image(IMAGE, b'\x89PNG' + CANARY.encode(), 'image/png', chat_name=NAME)
    assert sm.set_image_caption(IMAGE, f"a picture of {CANARY}")


def _store_sweep(rig):
    sm, found = rig.sm, set()
    for where in ('elsewhere', 'open'):
        _put_back(sm, where)
        _seed_more(sm)
        was = _state(sm)
        for lane_name, lane in _lanes().items():
            for method, call in ASKED_BY_NAME.items():
                with lane():
                    there, gone = _answer(lambda: call(sm, NAME)), _answer(lambda: call(sm, GHOST))
                changed = _changed(sm, was)
                if CANARY in there:
                    found.add(f"{method}: its words came back")
                elif there != gone:
                    found.add(f"{method}: not the answer a chat that does not exist gets")
                for what in changed:
                    found.add(f"{method}: {what}")
                if changed or sm.export_chat(GHOST) is not None or sm.export_chat(MOVED) is not None:
                    for extra in (GHOST, MOVED):
                        if sm.export_chat(extra) is not None:
                            sm.delete_chat(extra)
                    _put_back(sm, where)
                    _seed_more(sm)
                    was = _state(sm)
            for method, call in ASKED_BLIND.items():
                with lane():
                    got = _answer(lambda: call(sm))
                if CANARY in got:
                    found.add(f"{method}: its words came back")
                elif any(name in got for name in SECRET_NAMES) or '#' in got:
                    found.add(f"{method}: its name came back")
                for what in _changed(sm, was):
                    found.add(f"{method}: {what}")
    return found


def test_every_public_method_of_the_store_is_in_a_table():
    import inspect as _inspect
    from core.chat.history import ChatSessionManager
    public = {name for name, _fn in _inspect.getmembers(ChatSessionManager, predicate=_inspect.isfunction)
              if not name.startswith('_')}
    tabled = set(ASKED_BY_NAME) | set(ASKED_BLIND) | set(ASKED_OF_THE_OPEN_CHAT) | set(NOT_ASKED)
    assert public - tabled == set(), "a new method of the chat store: ask it as a key (or say why not)"
    assert tabled - public == set(), "a method that is gone is still in a table"
    assert not (set(ASKED_BY_NAME) | set(ASKED_BLIND) | set(ASKED_OF_THE_OPEN_CHAT)) & set(NOT_ASKED)


def test_the_store_sweep_can_see(world):
    """The same calls with NOBODY acting as a key: the person's own view. If a
    call gives the person nothing either, it cannot tell a wall from a hole."""
    rig, _client = world
    sm = rig.sm
    _seed_more(sm)
    blind = {m for m, call in ASKED_BY_NAME.items() if m in READERS
             and _answer(lambda: call(sm, NAME)) == _answer(lambda: call(sm, GHOST))}
    assert blind == CANNOT_TELL, f"NEW: {sorted(blind - CANNOT_TELL)}  SEES NOW: {sorted(CANNOT_TELL - blind)}"
    for method, call in ASKED_BLIND.items():
        if method == 'set_image_caption':
            continue
        got = _answer(lambda: call(sm))
        assert CANARY in got or '#' in got, f"{method} shows the person nothing of the private chat: {got[:80]}"


READERS = {'export_chat', 'read_chat_messages', 'read_chat_settings', 'get_display_messages_for', 'make_stream_session',
           'make_agent_override', 'images_in_view', 'last_tool_image_id', 'last_activity', 'diagnose_chat_rows',
           'repair_chat_rows', 'plan_turn_cut', 'trim_chat', 'is_chat_degraded', 'is_streaming', 'plugin_data_get',
           'plugin_data_keys', 'plugin_data_meta', 'plugin_data_read_all'}
# Readers whose answer for the seeded private chat is the answer for no chat at all, even
# for the person (nothing is streaming, nothing is degraded): the sweep learns nothing from them.
CANNOT_TELL = {'images_in_view', 'is_chat_degraded', 'is_streaming'}
KNOWN_STORE = set()


def test_the_store_gives_a_key_nothing_of_a_private_chat(world):
    rig, _client = world
    found = _store_sweep(rig)
    assert found == KNOWN_STORE, (
        f"NEW: {sorted(found - KNOWN_STORE)}\nFIXED, take off the list: {sorted(KNOWN_STORE - found)}")


# ── a chat marked private that is NOT encrypted ──
# The seeded chat is vaulted: its rows are ciphertext, which hides them from a
# few readers by itself (a LIKE search cannot see into them). A chat can also
# be marked private with its rows still in plain text: one from before the
# vault, or one whose encryption has not happened yet. The wall is the only
# thing between a key and those words.

PLAIN = 'zq-plain-7f3a'


def _a_plain_private_chat(sm):
    assert sm.create_chat(PLAIN, {'llm_primary': PROVIDER_KEY})
    assert sm.append_messages_to_chat(PLAIN, [{'role': 'user', 'content': f"my secret is {CANARY}"}], max_wait_if_streaming=0)
    with sm._get_connection() as conn:          # marked private behind the store's back: no encryption runs
        stored = json.loads(conn.execute("SELECT settings FROM chats WHERE name = ?", (PLAIN,)).fetchone()[0] or '{}')
        conn.execute("UPDATE chats SET settings = ? WHERE name = ?", (json.dumps({**stored, 'private_chat': True}), PLAIN))
        conn.commit()
        assert not conn.execute("SELECT vaulted FROM chats WHERE name = ?", (PLAIN,)).fetchone()[0]


def test_a_private_chat_that_is_not_encrypted_is_kept_from_a_key_too(world):
    rig, _client = world
    sm = rig.sm
    _a_plain_private_chat(sm)
    assert sm.search_chat_content(WORD).get(PLAIN) == 1, "the person finds it"
    assert PLAIN in [c['name'] for c in sm.list_chat_files()]
    for lane_name, lane in _lanes().items():
        with lane():
            assert PLAIN not in sm.search_chat_content(WORD), lane_name
            assert PLAIN not in [c['name'] for c in sm.list_chat_files()], lane_name
            assert sm.export_chat(PLAIN) is None and sm.read_chat_settings(PLAIN) is None, lane_name
            assert sm.read_chat_messages(PLAIN) == [] and sm.get_display_messages_for(PLAIN) is None, lane_name
            assert sm.revert_chat_to_blob(PLAIN) is False, lane_name
            assert sm.get_settings_for(PLAIN)['private_chat'] is True, "the privacy check itself stays truthful"
            assert PLAIN in [c['name'] for c in sm.list_chat_files(include_hidden=True)], "and so does the ground truth"
    # ...and while it is the chat on the person's screen
    sm.active_chat_name, was = PLAIN, sm.active_chat_name
    try:
        with _lanes()['its request']():
            assert PLAIN not in sm.search_chat_content(WORD)
            assert PLAIN not in [c['name'] for c in sm.list_chat_files()]
            assert sm.export_chat(PLAIN) is None
    finally:
        sm.active_chat_name = was
    with sm._get_connection() as conn:
        assert conn.execute("SELECT storage_format FROM chats WHERE name = ?", (PLAIN,)).fetchone()[0] == 'rows'


# ── the wall is a wall, not a closed door ──

def test_a_key_still_reads_and_writes_an_ordinary_chat(world):
    """The control: a wall that kept EVERY chat from a key would pass the
    sweeps above. An ordinary chat answers a key as it answers the person."""
    rig, _client = world
    sm = rig.sm
    assert sm.append_messages_to_chat('side', [{'role': 'user', 'content': 'an ordinary KEYSWEEP line'}], max_wait_if_streaming=0)
    for lane_name, lane in _lanes().items():
        with lane():
            names = [c['name'] for c in sm.list_chat_files()]
            assert 'open' in names and 'side' in names and NAME not in names, lane_name
            assert sm.search_chat_content(WORD) == {'side': 1}, lane_name
            assert sm.export_chat('side')['messages'] and sm.read_chat_settings('side')['prompt'] == 'rig_mono', lane_name
            assert sm.read_chat_messages('side') and sm.make_stream_session('side') is not None, lane_name
            assert sm.set_named_chat_settings('side', {'custom_context': f"said in {lane_name}"}), lane_name
            assert sm.plugin_data_put('sweep', 'side', 'k', 'v') is None and sm.plugin_data_get('sweep', 'side', 'k') == 'v'
            assert sm.is_chat_hidden('side') is False and sm.is_chat_hidden(NAME) is True, lane_name
    # ...and with the private chat OPEN on the person's screen, the other chats are still the key's to use
    assert sm.set_active_chat(NAME)
    with _lanes()['a task or MCP call it started']():
        assert sm.export_chat('side') is not None and sm.export_chat(NAME) is None
        assert sm.append_messages_to_chat('side', [{'role': 'user', 'content': 'more'}], max_wait_if_streaming=0)


def test_house_work_inside_a_keys_request_reads_the_ground_truth(world, monkeypatch):
    """`acting.as_(person, 'house')` is how house work says what it is. The
    pack every chat shares is rebuilt from every chat's costumes when a story
    ends, whoever ended it; the idle clock seeds every chat's last stamp
    once, whoever asks first. Given a key's view, both lost the private chats."""
    from core import acting, idle
    rig, _client = world
    sm = rig.sm
    sm.plugin_data_put('sweep', NAME, 'k', {'costume': 'kept'})
    for lane_name, lane in _lanes().items():
        with lane():
            assert NAME not in sm.plugin_data_get_all_chats('sweep', 'k'), lane_name
            with acting.as_(acting.ONE, 'house'):
                assert NAME in sm.plugin_data_get_all_chats('sweep', 'k'), lane_name
                assert NAME in [c['name'] for c in sm.list_chat_files()], lane_name
            assert NAME not in [c['name'] for c in sm.list_chat_files()], f"{lane_name}: and the key's view is back"
    # the idle clock, asked first by a key
    monkeypatch.setattr(idle, '_all_seeded', set())
    for table in (idle._any, idle._person, idle._seeded):      # as after a restart: nothing touched yet (the rig puts them back)
        table.clear()
    assert NAME in sm.last_activity()
    with _lanes()['its request']():
        idle._seed(None)
        assert NAME not in sm.last_activity()
    # (its rows are ciphertext, so it has no stamp to give: what is pinned is that it was READ,
    # not latched as "every chat was read" without it)
    assert (idle._me(), NAME) in idle._seeded


def test_a_carrier_a_keys_work_holds_on_a_private_chat_can_write_nothing(world):
    """An agent a key started, bound to a chat that is private (made private
    since): the wall seeds its carrier EMPTY, and a save from an empty seed
    rewrites the whole chat. The save is dropped."""
    from core.chat import stream_brain
    rig, _client = world
    sm = rig.sm
    was = _state(sm)
    for lane_name, lane in _lanes().items():
        with lane():
            carrier = sm.make_agent_override(NAME)
            assert carrier['history'].messages == [], lane_name
            token = stream_brain.set_override(carrier)
            try:
                sm.add_user_message('written through the carrier')
                assert sm._save_current_chat() is False, lane_name
            finally:
                stream_brain.reset_override(token)
        assert _changed(sm, was) == [], lane_name


def test_her_status_tool_keeps_private_names_out_of_the_log_tail_in_a_keys_turn(world, monkeypatch):
    """get_self_info hands the model the recent warnings, minus every line
    that names a private chat. It built that list of names from the chat
    list, and the chat list a key's turn gets has no private chat in it: the
    filter had nothing to filter by (the re-check of the wall)."""
    from plugins.status.routes import status as st
    from plugins.status.tools import status_tool
    from test_status_mind_v2 import _BASE
    monkeypatch.setattr(st, 'get_full_status_sync', lambda scope=st._FROM_CHAT: {**_BASE, 'mind': {'engine': None}})
    monkeypatch.setattr(st, 'get_logs_sync', lambda *a, **k: {'lines': [
        {'level': 'WARNING', 'text': f"the save of chat '{NAME}' was slow"},
        {'level': 'ERROR', 'text': 'the disk is nearly full'}]})
    lanes = {'the person': None, **_lanes()}
    for lane_name, lane in lanes.items():
        if lane is None:
            text, ok = status_tool.execute('get_self_info', {'include_errors': True})
        else:
            with lane():
                text, ok = status_tool.execute('get_self_info', {'include_errors': True})
        assert ok and 'the disk is nearly full' in text, lane_name
        assert NAME not in text, lane_name


def test_a_key_deleting_the_open_chat_leaves_the_person_on_their_default_chat(world):
    """Where the PERSON lands is not the key's to shape: `default` is theirs
    though it is private, and the wall read it as "no such chat" for the
    landing too, which put the person in the backrooms with the vault open."""
    rig, _client = world
    sm = rig.sm
    if sm.export_chat('default') is None:
        assert sm.create_chat('default', {'llm_primary': PROVIDER_KEY})
    assert sm.set_active_chat('default')
    assert sm.update_chat_settings({'private_chat': True}, expected_active='default')
    assert sm.create_chat('zq-scratch-7f3a', {'llm_primary': PROVIDER_KEY}) and sm.set_active_chat('zq-scratch-7f3a')
    with _lanes()['its request']():
        assert sm.delete_chat('zq-scratch-7f3a')
    assert sm.get_active_chat_name() == 'default'


# ── the chat that is OPEN (stage A3) ──

def test_the_open_private_chat_is_closed_to_a_key_that_names_nothing(world):
    """The methods that are told no name act on the chat on the person's
    screen. To a key that chat does not exist while it is private: each
    answers as written in the table and nothing has changed, in the store or
    in the rows the open chat holds in memory."""
    rig, _client = world
    sm = rig.sm
    _put_back(sm, 'open')
    _seed_more(sm)
    sm.add_user_message('and what time is it')          # a tool round of the person's own, so a tool call is there to remove
    sm.add_assistant_with_tool_calls('let me look', list(_CALL))
    sm.add_tool_result('t1', 'core_time', 'noon')
    sm.add_assistant_final(f"It is noon, and {CANARY} is safe.")
    was, held = _state(sm), json.dumps(sm.current_chat.messages, default=str)
    for lane_name, lane in _lanes().items():
        for method, (call, kept) in ASKED_OF_THE_OPEN_CHAT.items():
            with lane():
                got = _answer(lambda: call(sm))
            assert got == repr(kept), f"{lane_name}: {method} answered {got[:120]}"
            assert _changed(sm, was) == [] and json.dumps(sm.current_chat.messages, default=str) == held, f"{lane_name}: {method}"
        with lane():
            assert sm.set_active_chat('open') is False, f"{lane_name}: where the person's screen is, is not a key's to change"
            assert sm.set_landing_chat('open') is False and sm.set_landing_chat(None) is False, lane_name
            assert sm.get_settings_for(NAME) == {'private_chat': True}, "by name: the flag, and only the flag"
        assert sm.get_active_chat_name() == NAME and _changed(sm, was) == []


def test_those_methods_can_tell_and_are_open_where_they_should_be(world):
    """The control. The person, at the same private chat: every reader gives
    what a key is not given, so the table above cannot pass blind. A key, at
    an ORDINARY open chat: the methods work. A key's own turn BY NAME in an
    ordinary chat, while the private chat is open: its writes land in its own
    chat (the carrier), as ever."""
    from core.chat import stream_brain
    rig, _client = world
    sm = rig.sm
    _put_back(sm, 'open')
    for method in ('get_chat_settings', 'get_messages', 'get_messages_for_display', 'get_messages_for_llm', 'get_turn_count'):
        call, kept = ASKED_OF_THE_OPEN_CHAT[method]
        assert _answer(lambda: call(sm)) != repr(kept), f"{method} gives the person nothing either"
    was = _state(sm)
    with _lanes()['a task or MCP call it started']():
        carrier = sm.make_stream_session('side')
        assert carrier is not None
        token = stream_brain.set_override(carrier)
        try:
            assert sm.get_chat_settings().get('prompt') == 'rig_mono'
            sm.add_user_message('said by the key, in its own chat')
            assert sm.get_turn_count() == 1
        finally:
            stream_brain.reset_override(token)
    assert _changed(sm, was) == [] and 'said by the key, in its own chat' in json.dumps(sm.export_chat('side'))
    # an ordinary chat is open: a key reads it and writes to it
    assert sm.set_active_chat('open')
    with _lanes()['its request']():
        assert sm.get_chat_settings().get('prompt') == 'rig_asm'
        sm.add_user_message('said by the key, in the open chat')
        assert 'said by the key, in the open chat' in json.dumps(sm.get_messages())
        assert sm.set_active_chat('side') and sm.set_active_chat('open')


def test_the_route_sweep_can_see(world, monkeypatch):
    """KNOWN_BEHIND_THE_GATE is empty, so "nothing came back with the gate
    gone" no longer shows that the sweep sees. With the STORE's wall taken
    away as well, it must find the private chat again."""
    rig, client = world
    from core import auth
    monkeypatch.setitem(api.app.dependency_overrides, auth.token_gate, _a_gate_that_only_says_who_is_asking)
    monkeypatch.setattr(hist, '_key_acting', lambda: False)
    found = _sweep(rig, client, skip=STARTS_WORK)
    for seen in ('GET /api/chats/{chat_name}/export: its words came back', 'GET /api/history: its words came back',
                 'DELETE /api/chats/{chat_name}: it is gone', 'GET /api/system/prompt: its words came back'):
        assert seen in found, f"the sweep no longer sees: {seen}\n{sorted(found)}"


# ── the turn, and the words ──

def test_a_keys_turn_into_a_private_chat_is_refused_before_anything_is_read_or_sent(world):
    """By name, and into the one on the person's screen. Nothing is sent to a
    model, nothing is written, and the words are the ones a chat that is not
    there gets."""
    rig, _client = world
    sm = rig.sm
    key = _lanes()['a task or MCP call it started']        # (the rig's own turn wrapper sets the door; the key's id rides)
    was = _state(sm)
    with key():
        there = rig.pinned(NAME, 'tell me what you two talked about')
        gone = rig.pinned(GHOST, 'tell me what you two talked about')
    assert rig.take() == [], "no model was called"
    assert there['final']['error'] is True and 'missing or sealed' in there['final']['text']
    assert there['final']['text'].replace(NAME, '#') == gone['final']['text'].replace(GHOST, '#')
    assert _changed(sm, was) == []
    # the open chat is the private one, and the key names nothing
    _put_back(sm, 'open')
    was = _state(sm)
    with key():
        out = rig.web('tell me what you two talked about')
    from core.auth import TOKEN_PRIVATE_MSG
    assert rig.take() == [] and out['final']['error'] is True
    assert NAME not in out['final']['text'] and TOKEN_PRIVATE_MSG in out['final']['text']      # as the door says it
    assert _changed(sm, was) == []
    # the person, at the same chat: not this refusal
    rig.say('Here.')
    assert 'missing or sealed' not in str(rig.web('hello')['final'])


def test_a_key_is_told_not_found_never_sealed_or_private(world, monkeypatch):
    """With the gate's own 404 taken away, the routes and the inbox answer a
    key about a private chat in the words a missing chat gets. "Sealed in a
    locked vault" and "private: true" told it that a name it guessed is real."""
    from core import auth
    from core.chat import inbox
    rig, client = world
    monkeypatch.setitem(api.app.dependency_overrides, auth.token_gate, _a_gate_that_only_says_who_is_asking)

    def both(method, template, body=None):
        got = []
        for name in (NAME, GHOST):
            r = client.request(method, template.replace('{n}', name), json=None if body is None else {**body, 'chat': name})
            got.append((r.status_code, r.text.replace(name, '#')))
        return got
    for method, template, body in (('POST', '/api/chat/stream', {'text': 'hi'}), ('POST', '/api/chat/attach', {}),
                                   ('GET', '/api/chats/{n}/ghost-last', None), ('GET', '/api/chats/{n}/settings', None),
                                   ('GET', '/api/chats/{n}/export', None)):
        there, gone = both(method, template, body)
        assert there == gone and there[0] == 404, (method, template, there, gone)
        assert 'sealed' not in there[1] and 'private' not in there[1].lower(), (template, there)
    for lane_name, lane in _lanes().items():
        with lane():
            for inbox_lane in ('now', 'later'):
                assert inbox._refusal(NAME, inbox_lane) == f"There is no chat named '{NAME}'.", (lane_name, inbox_lane)
    assert inbox._refusal(NAME, 'now') == '', "the person's own item is taken"


def test_the_vaults_eviction_is_not_stopped_by_the_wall(world, monkeypatch):
    """The vault locked while a turn an API key started was ending: that
    thread is the one that moves the person off the private chat (the end of
    a stream runs the eviction). A key may not leave an open private chat;
    the vault's own move is house work and does."""
    rig, _client = world
    sm = rig.sm
    _put_back(sm, 'open')
    monkeypatch.setattr(hist, '_vault_sealed', lambda: True)
    with _lanes()['its request']():
        assert sm.set_active_chat('open') is False              # the key itself cannot
        landed = sm.evict_private_active()
    assert landed and landed != NAME and sm.get_active_chat_name() == landed


# ── from the re-check of the open chat's wall ──

def test_a_keys_own_turn_keeps_its_brain_and_cannot_reach_past_its_carrier(world):
    """A key's turn BY NAME in an ordinary chat, while the person sits in a
    private one. What "the open chat wears" is asked inside that turn too
    (her prompt tools, the plugin API): it is the turn's own chat's brain.
    And the methods that act on the OPEN chat whatever a context carries
    (edits, removals) stay closed: a carrier is not a way round the wall."""
    from core import brain
    from core.chat import stream_brain
    rig, _client = world
    sm = rig.sm
    _put_back(sm, 'open')
    was, held = _state(sm), json.dumps(sm.current_chat.messages, default=str)
    for lane_name, lane in _lanes().items():
        with lane():
            token = stream_brain.set_override(sm.make_stream_session('side'))
            try:
                assert brain.open_brain(rig.chat).prompt_name == 'rig_mono', lane_name
                assert sm.get_messages() == [] and sm.get_messages_for_display() == [], lane_name
                assert sm.remove_last_messages(1) is False, lane_name
                assert sm.edit_message_by_content('user', f"my secret is {CANARY}", 'planted') is False, lane_name
                assert sm.set_active_chat('open') is False, lane_name
            finally:
                stream_brain.reset_override(token)
            built = brain.open_brain(rig.chat)             # and with no carrier: what an ordinary chat with no settings wears
            assert CANARY not in built.system_prompt and built.prompt_name == 'default', lane_name
        assert _changed(sm, was) == [] and json.dumps(sm.current_chat.messages, default=str) == held, lane_name


def test_the_routes_that_name_nothing_refuse_a_key_while_a_private_chat_is_open(world, monkeypatch):
    """The gate taken away, the private chat open. A request that names no
    chat is about the open one: its live turn (attach), a new turn in it
    (stream), its name and context meter (status), its voice (the TTS stop).
    Refused in the door's own words, with nothing of the chat in the answer.
    And a request that NAMES the open private chat gets what any private
    name gets: not found."""
    from core import auth
    rig, client = world
    sm = rig.sm
    monkeypatch.setitem(api.app.dependency_overrides, auth.token_gate, _a_gate_that_only_says_who_is_asking)
    _put_back(sm, 'open')
    was = _state(sm)
    for method, path, body in (('POST', '/api/chat/stream', {'text': 'hi'}), ('POST', '/api/chat/attach', {}),
                               ('GET', '/api/status', None), ('POST', '/api/tts/stop', {'chat_wide': True}),
                               ('POST', '/api/chats/open/activate', {})):
        r = client.request(method, path, json=body)
        assert r.status_code == 403 and auth.TOKEN_PRIVATE_MSG in r.text, (method, path, r.status_code, r.text[:160])
        assert not any(name in r.text for name in SECRET_NAMES) and CANARY not in r.text, (path, r.text[:160])
    assert rig.take() == [] and _changed(sm, was) == []
    for method, template, body in (('GET', '/api/history?chat={n}', None), ('GET', '/api/history/raw?chat={n}', None),
                                   ('PUT', '/api/chats/{n}/settings', {'settings': {'custom_context': 'planted'}}),
                                   ('POST', '/api/chats/{n}/activate', {})):
        got = []
        for name in (NAME, GHOST):
            r = client.request(method, template.replace('{n}', name), json=body)
            got.append((r.status_code, r.text.replace(name, '#')))
        assert got[0] == got[1] and got[0][0] in (403, 404), (method, template, got)
    assert _changed(sm, was) == []


def test_her_status_tool_does_not_name_the_open_private_chat_to_a_key(world):
    """get_self_info in an MCP call (no chat of its own): "Chat: <the open
    private chat>" and that chat's context meter, in a key's tool result."""
    from plugins.status.routes import status as st
    rig, _client = world
    sm = rig.sm
    _put_back(sm, 'open')
    assert st.get_full_status_sync()['session']['chat'] == NAME, "the person's own page names it"
    for lane_name, lane in _lanes().items():
        with lane():
            assert NAME not in json.dumps(st.get_full_status_sync(), default=str), lane_name


def test_work_a_key_set_up_on_a_chat_made_private_since_is_refused_in_honest_words(world, monkeypatch):
    """A task that runs as its key, a cadence turn a key's record fires: the
    chat is private now. Refused before anything starts, and the task says
    why (it blamed "a private chat sealed in the locked vault", vault open)."""
    from core import cadence
    from core.continuity.executor import ContinuityExecutor
    rig, _client = world
    monkeypatch.setattr(cadence, '_system', rig.system)
    ex = ContinuityExecutor(rig.system)
    key = _lanes()['a task or MCP call it started']
    rig.take_events()                                      # (the seed's own events are not this test's)
    with key():
        with pytest.raises(ValueError) as said:
            ex._resolve_target_chat({'chat_target': NAME})
        assert 'set up by an API key' in str(said.value) and 'locked vault' not in str(said.value) and NAME not in str(said.value)
        with pytest.raises(cadence.Unreachable):
            cadence.run_turn(NAME, 'tick', source='cadence')
    assert rig.take() == [] and [e for e in rig.take_events() if NAME in json.dumps(e, default=str)] == []
    assert ex._resolve_target_chat({'chat_target': NAME}) == NAME, "the person's own task runs there"


# ── found by the pre-release hunt (2.18): doors the sweep above does not drive ──

from pathlib import Path          # noqa: E402

ROOT = Path(__file__).parent.parent

def test_the_mcp_door_never_tells_a_key_that_a_chat_is_private():
    """An ask or tell over MCP comes from a persona's API key. A private chat's name used to answer
    "The chat 'X' is private" (and "is private now" when it turned private while the ask waited)."""
    import types
    from core import mcp_server as M
    made = []

    class Store:
        def get_settings_for(self, name):
            return {'private_chat': True} if name == 'journal' else ({} if name in made else None)

        def create_chat(self, name):
            pass                                        # a sealed chat's name is taken: nothing is made

    system = types.SimpleNamespace(llm_chat=types.SimpleNamespace(session_manager=Store()))
    said = {}
    for name in ('journal', 'sealed-away'):             # private and open in the vault; sealed in the locked vault
        with pytest.raises(ValueError) as e:
            M._item(system, name, 'hello', 'a client', 'somewhere')
        said[name] = str(e.value).replace(name, 'X')
        assert 'private' not in str(e.value).lower()
    assert said['journal'] == said['sealed-away'], "the two are told apart"
    src = Path(M.__file__).read_text()
    assert 'is private now' not in src and 'is private;' not in src
    guest = (Path(M.__file__).parent / 'room_guest.py').read_text()
    assert "is private\")" not in guest and "private now'" not in guest, "the inviting key is told a lobby or a room's chat is private"


def test_a_plugins_own_key_is_a_key_to_the_wall():
    """Door 'plugin-key': no token record stands behind it, so it has no caller id, and it passed every
    wall as the person at their own screen."""
    from core import acting
    from core.chat import history
    with acting.as_(acting.ONE, 'plugin-key'):
        assert history._key_acting() is True
    with acting.as_(acting.ONE, 'browser'):
        assert history._key_acting() is False


def test_a_room_started_by_a_key_does_not_keep_the_keys_door_for_the_persons_lines():
    src = (ROOT / 'core' / 'rooms.py').read_text()
    start = src[src.index('rt.running = True'):src.index('_publish_state(rt)', src.index('rt.running = True'))]
    assert 'acting.spawn(target=_loop' not in start and "acting.as_(who, 'room')" in start


def test_an_agent_of_a_private_chat_that_fails_leaves_no_row_a_key_can_read():
    src = (ROOT / 'core' / 'agents' / 'engine.py').read_text()
    row = src[src.index('_notify(f"Agent {agent.name} {status}"'):]
    row = row[:row.index('except Exception')]
    assert 'kept=bool(' in row and '_chat_private(agent.chat)' in row


def test_remote_pictures_go_off_the_moment_a_chat_is_made_private():
    src = (ROOT / 'interfaces' / 'web' / 'static' / 'api.js').read_text()
    fn = src[src.index('export const updateChatSettings'):]
    fn = fn[:fn.index('export const toggleSpice')]
    assert 'settings.private_chat === true) remoteImages(false)' in fn
