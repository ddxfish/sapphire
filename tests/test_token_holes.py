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


def test_a_private_chat_sealed_in_the_locked_vault_is_still_kept_from_a_token(sm):  # noqa: F811
    """A sealed chat has no settings to read, and "no settings" was read as
    "not private": from the moment the vault locked, a key was given the
    private chat's name and the result of its compact (the compress status),
    could stop its stuck reply, and saw it as the landing chat."""
    token = _request('/api/chats/compress/status', headers=BEARER)
    _gate(token)
    sm.sealed.add('bedroom')
    assert auth.kept_from_token(token, 'bedroom') is True
    assert auth.kept_from_token(token, 'desk') is False and auth.kept_from_token(token, 'no-such-chat') is False
    sm.is_chat_hidden = lambda name: 1 / 0      # the store cannot be asked: kept
    assert auth.kept_from_token(token, 'desk') is True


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


# ── what every key can read (4T, the private view) ──

def test_a_tools_picture_from_a_private_chat_is_not_served_to_a_token(monkeypatch):
    from core.routes import media
    served = []
    sm_ = types.SimpleNamespace(tool_image_chat=lambda image_id: 'bedroom' if image_id.startswith('p') else 'desk',
                                get_tool_image=lambda image_id: (served.append(image_id), (b'img', 'image/png'))[1])
    monkeypatch.setattr(media, 'get_system', lambda: types.SimpleNamespace(llm_chat=types.SimpleNamespace(session_manager=sm_)))
    monkeypatch.setattr(media, 'kept_from_token', lambda request, chat: getattr(request, 'token', False) and chat == 'bedroom')
    with pytest.raises(HTTPException) as e:
        asyncio.run(media.serve_tool_image('p1.png', types.SimpleNamespace(token=True), True))
    assert e.value.status_code == 404 and served == []
    assert asyncio.run(media.serve_tool_image('d1.png', types.SimpleNamespace(token=True), True)).body == b'img'
    assert asyncio.run(media.serve_tool_image('p1.png', types.SimpleNamespace(token=False), True)).body == b'img', "the person sees their own"


def test_a_private_chats_clip_is_put_away_for_a_token_even_with_the_vault_open(monkeypatch):
    from core import acting, prompt_vault
    from plugins.comfyui import comfy
    monkeypatch.setattr(prompt_vault, 'vault_status', lambda: {'exists': True, 'unlocked': True})
    private, plain = f'clip{comfy.PRIVATE_MARK}.mp4', 'clip.mp4'
    with acting.as_(acting.ONE, 'browser'):
        assert comfy.put_away(private) is False and comfy.put_away(plain) is False
    with acting.as_(acting.ONE, 'token'):
        assert comfy.put_away(private) is True and comfy.put_away(plain) is False
    assert acting.by_token() is False, "a test acts through the door 'test'"


def test_a_keys_event_stream_ends_when_the_key_is_revoked(monkeypatch):
    """A stream is checked once, when it opens. A revoked key's stream kept
    carrying every event until the client hung up."""
    from core.routes import chat as rc
    import core.event_bus as eb
    import core.api_tokens as tokens_mod

    class _Bus:
        async def async_subscribe(self, person=None):
            for e in ({'type': 'a'}, {'type': 'b'}, {'type': 'c'}):
                yield e
    monkeypatch.setattr(eb, 'get_event_bus', lambda: _Bus())
    monkeypatch.setattr(rc, 'token_may_see', lambda event, reader=None: True)
    clock, live = {'t': 100.0}, {'k1': {'id': 'k1'}}
    monkeypatch.setattr(rc.time, 'monotonic', lambda: clock['t'])
    monkeypatch.setattr(tokens_mod, 'api_tokens', types.SimpleNamespace(get=lambda key_id: live.get(key_id)))

    def stream(revoke_after_first):
        req = types.SimpleNamespace(session={}, headers=BEARER, state=types.SimpleNamespace(token={'id': 'k1'}))
        resp = asyncio.run(rc.event_stream(req, _=True))

        async def drain():
            out = []
            async for chunk in resp.body_iterator:
                out.append(chunk)
                clock['t'] += 6                          # each event arrives six seconds after the last
                if len(out) == 1 and revoke_after_first:
                    live.clear()
            return out
        return asyncio.run(drain())
    assert len(stream(revoke_after_first=False)) == 3
    clock['t'] = 100.0
    assert len(stream(revoke_after_first=True)) == 1, "the revoked key's stream ends at the next event"
