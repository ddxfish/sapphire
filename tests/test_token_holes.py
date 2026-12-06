"""Holes the token-permissions recon found (v3 rung 4, step 4T-0, 2026-12-06).

Six scouts read all 653 routes a token could still reach, to class them for
the permissions page (tmp/v3/RUNG4T.md). These are the things they found that
were wrong whatever the page looks like. Each test names its hole.
"""
import asyncio
import types

import pytest
from fastapi import HTTPException

import core.api_fastapi as af  # noqa: F401  (import order)
import core.auth as auth
from test_token_gate import BEARER, HASH, _request, _gate, _refused, sm  # noqa: F401  (the gate's own harness)

LIVE = {'logged_in': True, 'pw': HASH[:29]}


@pytest.fixture(autouse=True)
def _a_password_and_one_real_token(monkeypatch):
    import core.setup as setup
    from core.api_tokens import api_tokens
    monkeypatch.setattr(setup, 'get_password_hash', lambda: HASH)
    monkeypatch.setattr(api_tokens, 'known', lambda c: {'name': 't'} if c == 'test-token' else None)


# ── the gate ──

def test_the_game_rooms_name_for_a_chat_is_read_by_the_gate(sm):  # noqa: F811
    """Its routes name their chat `session`. The gate read `chat`, `chat_name`
    and `chat_target`, so a token named ANY chat on some fifty routes: read
    her story prompt in a private one, dressed it, made her talk there."""
    assert _refused(_request('/api/plugin/game-room/story/inspect', headers=BEARER, query={'session': 'bedroom'})) == 404
    assert _refused(_request('/api/plugin/game-room/room/session-settings', 'POST', BEARER,
                             body={'session': 'bedroom', 'toolset': 'all'})) == 404
    assert _gate(_request('/api/plugin/game-room/story/inspect', headers=BEARER, query={'session': 'desk'})) is None
    sm.active = 'bedroom'                    # no session named: the game room falls back to the open chat
    assert _refused(_request('/api/plugin/game-room/story/status', headers=BEARER)) == 403
    assert _gate(_request('/api/plugin/game-room/story/status', headers=BEARER, query={'session': 'desk'})) is None


@pytest.mark.parametrize('path,method', [('/api/system/status', 'GET'), ('/api/system/prompt', 'GET'),
                                         ('/api/toolsets/current', 'GET'), ('/api/functions', 'GET'),
                                         ('/api/personas/from-chat', 'POST')])
def test_routes_that_show_or_copy_the_open_chat_are_closed_while_it_is_private(sm, path, method):  # noqa: F811
    """`/api/system/prompt` returned the LIVE prompt, vault text included;
    `personas/from-chat` copied a private chat's settings into a public persona."""
    body = {} if method == 'POST' else None
    assert _gate(_request(path, method, BEARER, body=body)) is None
    sm.active = 'bedroom'
    assert _refused(_request(path, method, BEARER, body=body)) == 403
    assert _gate(_request(path, method, logged_in=True, body=body)) is None


def test_a_list_that_names_chats_keeps_private_ones_from_a_token(sm):  # noqa: F811
    token = _request('/api/rooms', headers=BEARER)
    _gate(token)                             # the gate marks a real token
    browser = _request('/api/rooms', logged_in=True)
    _gate(browser)
    assert auth.kept_from_token(token, 'bedroom') is True and auth.kept_from_token(token, 'desk') is False
    assert auth.kept_from_token(browser, 'bedroom') is False, "the person sees their own"
    assert auth.kept_from_token(token, '') is False and auth.kept_from_token(token, 'no-such-chat') is False


def test_the_lists_that_named_private_chats_ask(monkeypatch):
    """Agents (with their missions and questions), rooms, and the compress job
    listed a private chat's name to a token whenever the vault was open: the
    gate cannot see into an answer, so each list asks."""
    import inspect
    from core.routes import agents, rooms as rr, chat as rc
    for fn in (agents.agent_status, agents.agent_chats, rr.list_rooms, rc.compress_status):
        assert 'kept_from_token(request' in inspect.getsource(fn), fn.__name__
    from core.chat import compress
    monkeypatch.setattr(compress, 'get_job_status', lambda: {'running': True, 'chat': 'bedroom', 'progress': 'day 3 of 9', 'mode': 'compress'})
    monkeypatch.setattr(rc, 'kept_from_token', lambda request, name: name == 'bedroom')
    assert asyncio.run(rc.compress_status(types.SimpleNamespace(), True)) == {'running': True, 'mode': 'compress'}


# ── a second door onto a closed read ──

def test_saving_a_plugins_settings_does_not_read_the_whole_file_back_to_a_token(monkeypatch, tmp_path):
    """R4-3 closed the GET. The PUT answered with the whole stored file, so a
    token sent `{}` and read every key in it."""
    import json
    from core.routes import plugins as pr
    import core.plugin_loader as pl
    monkeypatch.setattr(pl, 'plugin_loader', types.SimpleNamespace(get_plugin_info=lambda name: {'manifest': {'capabilities': {}}}))
    monkeypatch.setattr(pr, '_require_known_plugin', lambda name: None)
    monkeypatch.setattr(pr, 'USER_PLUGIN_SETTINGS_DIR', tmp_path)
    monkeypatch.setattr(pr, '_propagate_settings_change', lambda name, merged: None)
    (tmp_path / 'voices.json').write_text(json.dumps({'api_key': 'stored-secret', 'voice': 'a'}), encoding='utf-8')

    def save(body, token):
        async def _json():
            return {'settings': body}
        req = types.SimpleNamespace(headers=BEARER if token else {}, session={} if token else LIVE, json=_json)
        return asyncio.run(pr.update_plugin_settings('voices', req, True))['settings']
    assert save({}, token=True) == {}
    assert save({'voice': 'b'}, token=True) == {'voice': 'b'}
    assert save({'voice': 'c'}, token=False) == {'api_key': 'stored-secret', 'voice': 'c'}, "the person's page gets the file"
    assert json.loads((tmp_path / 'voices.json').read_text())['api_key'] == 'stored-secret'


# ── devices ──

def test_a_token_does_not_run_a_device_as_its_owner(monkeypatch):
    """`owner` skips the device's lock list and the owner-only and dangerous
    actions: the host's power, a satellite's card format, a firmware push."""
    from core.routes import devices as dr
    seen = []
    monkeypatch.setattr(dr, '_open', lambda request, write=False: None)
    monkeypatch.setattr(dr, '_engine', lambda: types.SimpleNamespace(
        run=lambda *a, owner=None: (seen.append(owner), ('done', True))[1], text_of=lambda r: str(r)))

    def run(token):
        async def _json():
            return {'capability': 'power', 'action': 'shutdown'}
        req = types.SimpleNamespace(headers={**BEARER, 'content-type': 'application/json'} if token else {'content-type': 'application/json'},
                                    session={} if token else LIVE, json=_json)
        return asyncio.run(dr.devices_run('this-computer', req, True))
    run(token=True)
    run(token=False)
    assert seen == [False, True]


# ── backups ──

def test_a_token_makes_manual_backups_only(monkeypatch):
    """Every create rotates its own tier: seven `daily` creates by a token
    aged out every real daily."""
    from core.routes import system as sr

    def create(kind, token):
        async def _json():
            return {'type': kind}
        return asyncio.run(sr.create_backup(types.SimpleNamespace(headers=BEARER if token else {}, session={} if token else LIVE, json=_json), True))
    for kind in ('daily', 'weekly', 'monthly'):
        with pytest.raises(HTTPException) as e:
            create(kind, token=True)
        assert e.value.status_code == 403


# ── the vault's text in the palace's ledger ──

def test_the_palace_ledger_gives_a_token_the_locked_view():
    from plugins.mindpalace.routes import self_routes
    import inspect
    src = inspect.getsource(self_routes.get_ledger)
    assert 'person_reads(request)' in src and src.count('person=person') == 2
    from core import prompt_vault
    assert prompt_vault.person_reads(types.SimpleNamespace(headers=BEARER, session={})) is False
    assert prompt_vault.person_reads(types.SimpleNamespace(headers={}, session=LIVE)) is True


# ── rooms ──

def test_a_tokens_room_import_seats_no_guest_and_nobody_at_the_door(monkeypatch):
    """A person's own export keeps its guests (a room travels whole). From a
    token, a guest seat in the file aimed the room's lines at any
    Another-Sapphire device with no invitation and no yes from her."""
    from core.routes import rooms as rr
    from core import rooms
    got = []
    monkeypatch.setattr(rooms, 'is_room', lambda chat: True)
    monkeypatch.setattr(rooms, 'import_room', lambda chat, data: got.append(data) or {})
    file = {'room': {'purpose': 'Open house', 'seats': [
        {'id': 'g1', 'kind': rooms.GUEST, 'device': 'someone-elses-box', 'name': 'Guest'},
        {'id': 'd1', 'kind': rooms.DOOR, 'persona': 'cobalt', 'name': 'At the door'},
        {'id': 'l1', 'persona': 'cobalt', 'name': 'Cobalt', 'settings': {'toolset': 'none', 'twilio_hold': {}}}]}}

    def send(token):
        async def _json():
            return file
        req = types.SimpleNamespace(headers=BEARER if token else {}, session={} if token else LIVE, json=_json)
        asyncio.run(rr.import_room('visitors', req, True))
        return got[-1]['room']['seats']
    assert [s['name'] for s in send(token=True)] == ['Cobalt']
    assert [s['name'] for s in send(token=False)] == ['Guest', 'At the door', 'Cobalt']
    assert all('twilio_hold' not in (s.get('settings') or {}) for s in send(token=False)), "code-only keys go for everyone"
