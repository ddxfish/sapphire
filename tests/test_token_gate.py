"""API tokens and private chats (Krem's ruling 2026-11-26, after the blind
route scout): a bearer token is an integration, not the person at their own
screen. It gets the locked-vault view: no vault prompt or piece text and no
private chat, even while the vault is open.
"""
import asyncio
import types

import pytest
from fastapi import HTTPException

import core.api_fastapi as af
import core.auth as auth
import core.prompt_vault as pv
from test_vault_isolation_hunt import world, SECRET   # noqa: F401  (fixture rides along)

BEARER = {'Authorization': 'Bearer test-token'}

HASH = '$2b$12$' + 'A' * 22 + 'x' * 31          # the password in force; a session carries its first 29 characters


@pytest.fixture(autouse=True)
def _a_password_and_one_real_token(monkeypatch):
    import core.setup as setup
    from core.api_tokens import api_tokens
    monkeypatch.setattr(setup, 'get_password_hash', lambda: HASH)
    monkeypatch.setattr(api_tokens, 'known', lambda c: {'name': 't'} if c == 'test-token' else None)


class _SM:
    def __init__(self, active='desk'):
        self.chats = {'desk': {'private_chat': False}, 'bedroom': {'private_chat': True}}
        self.active = active
        self.sealed = set()             # private chats whose vault is locked: hidden, and no settings to read

    def get_settings_for(self, name):
        return None if name in self.sealed else self.chats.get(name)

    def is_chat_hidden(self, name):
        return name in self.sealed

    def get_chat_settings(self):
        return self.chats.get(self.active)

    def list_chat_files(self, **kw):
        return [{'name': n, **s} for n, s in self.chats.items()]

    def search_chat_content(self, q):
        return {'desk': 2, 'bedroom': 5}


def _request(path, method='GET', headers=None, logged_in=False, query=None, params=None, body=None, pw=None,
             label='application/json', length=None):
    from starlette.datastructures import QueryParams
    async def json():
        return body

    async def stream():                 # the gate reads the body as bytes, a capped piece at a time (auth._gate_body)
        raw = b'' if body is None else (body if isinstance(body, bytes) else __import__('json').dumps(body).encode())
        for i in range(0, len(raw), 1024):
            yield raw[i:i + 1024]
    said = {'content-type': label} if body is not None and label else {}
    if length is not None:
        said['content-length'] = str(length)
    return types.SimpleNamespace(
        session={'logged_in': True, 'pw': pw or HASH[:29]} if logged_in else {},
        headers={**(headers or {}), **said},
        url=types.SimpleNamespace(path=path), method=method, state=types.SimpleNamespace(), scope={'type': 'http'},
        query_params=QueryParams(query or {}), path_params=params or {}, json=json, stream=stream)     # the real class: the gate reads every value sent


@pytest.fixture
def sm(monkeypatch):
    s = _SM()
    monkeypatch.setattr(af, 'get_system', lambda: types.SimpleNamespace(
        llm_chat=types.SimpleNamespace(session_manager=s)))
    return s


def _gate(req):
    return asyncio.run(auth.token_gate(req))


def _refused(req):
    with pytest.raises(HTTPException) as e:
        _gate(req)
    return e.value.status_code


# ── who is a token ──

def test_a_logged_in_browser_is_the_person_whatever_headers_it_sends():
    assert auth.token_caller(_request('/api/history', headers=BEARER, logged_in=True)) is False
    assert auth.token_caller(_request('/api/history', headers=BEARER)) is True
    assert auth.token_caller(_request('/api/history')) is False
    assert pv.person_reads(_request('/x', logged_in=True)) is True
    assert pv.person_reads(_request('/x', headers=BEARER)) is False
    assert pv.person_reads(None) is False


def test_a_cookie_from_before_a_password_change_is_not_a_browser():
    """token_caller is asked before require_login (by the gate, and by the vault
    reader). It used to take any cookie that said logged_in, so a device put out
    by a password change, still holding a token, read private chats as the
    person at the screen."""
    stale = '$2b$12$' + 'B' * 22
    assert auth.token_caller(_request('/api/history', headers=BEARER, logged_in=True, pw=stale)) is True
    assert pv.person_reads(_request('/x', headers=BEARER, logged_in=True, pw=stale)) is False
    assert auth.token_caller(_request('/api/history', logged_in=True, pw=stale)) is False, "no token either: login decides"


def test_a_made_up_token_is_told_nothing_before_login(sm):
    """The gate runs ahead of the route's login check. A header that is not a
    real token used to be answered 404 for a private chat's name and 403 while
    a private chat was open, where every other stranger gets 401."""
    fake = {'Authorization': 'Bearer made-up'}
    sm.chats['diary'] = {'private_chat': True}
    req = _request('/api/history', headers=fake, query={'chat': 'diary'})
    assert _gate(req) is None and not getattr(req.state, 'api_token', False)
    sm.active = 'diary'
    assert _gate(_request('/api/status', headers=fake)) is None
    assert _refused(_request('/api/history', headers=BEARER, query={'chat': 'diary'})) == 404, "a real token still is"


# ── a private chat named by a token ──

def test_a_token_naming_a_private_chat_gets_the_answer_for_a_chat_that_is_not_there(sm):
    assert _refused(_request('/api/chats/bedroom/export', headers=BEARER, params={'chat_name': 'bedroom'})) == 404
    assert _refused(_request('/api/history', headers=BEARER, query={'chat': 'bedroom'})) == 404
    assert _refused(_request('/api/chat/stream', 'POST', BEARER, body={'chat': 'bedroom', 'text': 'hi'})) == 404
    assert _refused(_request('/api/embedding/integrity', headers=BEARER, query={'scope': '__rag__:bedroom'})) == 404     # any route: its documents' scope names it too


def test_a_token_naming_an_ordinary_chat_passes_even_while_a_private_chat_is_open(sm):
    """An integration set to its own ordinary chat keeps working while the
    person sits in a private chat, as a device does."""
    sm.active = 'bedroom'
    assert _gate(_request('/api/chat/stream', 'POST', BEARER, body={'chat': 'desk', 'text': 'hi'})) is None
    assert _gate(_request('/api/history', headers=BEARER, query={'chat': 'desk'})) is None


# ── the chat that is open ──

def test_a_token_acting_on_the_open_chat_is_refused_while_that_chat_is_private(sm):
    sm.active = 'bedroom'
    for path in ('/api/history', '/api/chat', '/api/chat/stream', '/api/status', '/api/init',
                 '/api/history/raw', '/api/chats/active', '/api/commands/run'):
        assert _refused(_request(path, headers=BEARER)) == 403, path
    assert _gate(_request('/api/chats', headers=BEARER)) is None, "the chat list is not the open chat (it is filtered)"
    assert _gate(_request('/api/health', headers=BEARER)) is None


def test_naming_an_ordinary_chat_does_not_open_the_open_private_one(sm):
    """Any name anywhere spared every route on the list from the open-chat
    check, and most of them read no name: a key sent "chat": "desk" to POST
    /api/chat and talked INTO the open private chat (getting its reply
    back), read its status with ?chat=desk, and could replace its messages
    through /api/history/import (Blue hunt, 2026-12-08). A name spares the
    check only where the route serves the named chat, given where it reads it."""
    sm.active = 'bedroom'
    post = lambda path, **kw: _request(path, 'POST', BEARER, **kw)
    # routes that read no name: the dummy name changes nothing
    assert _refused(post('/api/chat', body={'text': 'hi', 'chat': 'desk'})) == 403
    assert _refused(post('/api/chat', body={'text': 'hi'}, query={'chat': 'desk'})) == 403
    assert _refused(_request('/api/status', headers=BEARER, query={'chat': 'desk'})) == 403
    assert _refused(_request('/api/init', headers=BEARER, query={'chat': 'desk'})) == 403
    assert _refused(post('/api/history/import', body={'chat': 'desk', 'messages': []})) == 403
    assert _refused(_request('/api/plugin/status/full', headers=BEARER, query={'chat': 'desk'})) == 403
    assert _refused(_request('/api/system/status', headers=BEARER, query={'chat': 'desk'})) == 403
    assert _refused(_request('/api/functions', headers=BEARER, query={'session': 'desk'})) == 403
    assert _refused(post('/api/toolsets/work/activate', body={'chat': 'desk'})) == 403
    # routes that DO serve a named chat: the name counts only where each reads it
    assert _refused(post('/api/chat/stream', body={'text': 'hi'}, query={'chat': 'desk'})) == 403      # it reads the body
    assert _refused(_request('/api/history', headers=BEARER, query={'session': 'desk'})) == 403          # it reads ?chat=
    assert _refused(post('/api/cancel', body={'chat': 'desk'})) == 403                                   # it reads ?chat=
    assert _gate(post('/api/cancel', query={'chat': 'desk'})) is None
    assert _gate(post('/api/chat/queue/drop', body={'chat': 'desk', 'ticket': 't1'})) is None
    assert _gate(post('/api/tts', body={'chat': 'desk', 'text': 'hello'})) is None
    assert _gate(post('/api/commands/run', body={'line': '/help'}, query={'chat': 'desk'})) is None
    assert _gate(_request('/api/history/tool-call/abc', 'DELETE', BEARER, query={'chat': 'desk'})) is None
    # the game room names its chat `session`
    assert _gate(_request('/api/plugin/game-room/state', headers=BEARER, query={'session': 'desk'})) is None
    assert _refused(_request('/api/plugin/game-room/state', headers=BEARER, query={'chat': 'desk'})) == 403


def test_every_route_spared_by_a_name_reads_that_name(sm):
    """The list is a promise about the routes: each one on it takes its chat
    from the place the list says. A route added to it that reads no name is
    the hole above again."""
    import re
    from pathlib import Path
    root = Path(auth.__file__).resolve().parent
    src = {p.name: p.read_text(encoding='utf-8') for p in (root / 'routes').glob('*.py')}
    for (method, path), where in auth._SERVES_NAMED.items():
        deco = f'@router.{method.lower()}("{path}")'
        owner = next((text for text in src.values() if deco in text), None)
        assert owner is not None, f"{method} {path} is on the list and no route has it"
        body = owner.split(deco, 1)[1].split('\n@router.', 1)[0]
        if where == 'query':
            assert re.search(r"chat: str = None|query_params\.get\('chat'\)|_edit_target\(request, system\)", body), (method, path)
        else:
            assert re.search(r"data\.get\('chat'\)|body\.get\('chat'\)|get\(\"chat\"\)", body), (method, path)


def test_the_open_chat_is_a_tokens_to_use_while_it_is_ordinary(sm):
    assert _gate(_request('/api/history', headers=BEARER)) is None
    assert _gate(_request('/api/chat', 'POST', BEARER, body={'text': 'hi'})) is None


def test_the_person_at_the_browser_is_never_gated(sm):
    sm.active = 'bedroom'
    assert _gate(_request('/api/history', logged_in=True)) is None
    assert _gate(_request('/api/chats/bedroom/export', logged_in=True, params={'chat_name': 'bedroom'})) is None


def test_a_check_that_fails_refuses(sm, monkeypatch):
    def broken(name):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(sm, 'get_settings_for', broken)
    assert _refused(_request('/api/history', headers=BEARER, query={'chat': 'desk'})) == 403


def test_the_mcp_door_keeps_its_own_rules(sm):
    sm.active = 'bedroom'
    assert _gate(_request('/mcp', 'POST', BEARER, body={'chat': 'bedroom'})) is None


# ── through the real app ──

def test_a_token_gets_the_locked_view_of_the_vault_and_the_person_gets_it_all(world, client):
    assert pv.set_monolith('private-persona', SECRET)[0]
    c, _ = client
    assert SECRET in c.get('/api/prompts/components').text, "setup: the person's screen reads the vault"
    r = c.get('/api/prompts/components', headers=BEARER)
    assert r.status_code == 200 and SECRET not in r.text
    assert 'tender' not in r.json()['components'].get('emotions', {})
    assert SECRET not in c.get('/api/prompts/private-persona', headers=BEARER).text
    assert SECRET not in c.get('/api/prompts', headers=BEARER).text


def test_a_token_is_not_shown_private_chats_in_the_list_or_the_search():
    """The gate marks the request; the two routes that hand out every chat
    leave private ones out for a marked request."""
    import inspect
    import core.routes.chat as routes
    listing = inspect.getsource(routes.list_chats)
    assert "getattr(request.state, 'api_token', False)" in listing
    assert "if not c.get('private_chat')" in listing
    search = inspect.getsource(routes.search_chats)
    assert "getattr(request.state, 'api_token', False)" in search and 'name not in private' in search
    req = _request('/api/chats', headers=BEARER)
    _gate(req)
    assert req.state.api_token is True


def test_a_tokens_event_stream_carries_nothing_of_a_private_chat(sm, monkeypatch):
    """The gate only sees the stream open. Spoken-turn chunks (the text, and
    the chat's name) and settings changes went to any token listening while
    the vault was open."""
    ok = auth.token_may_see
    assert ok({'type': 'keepalive'}) is True
    assert ok({'type': 'voice_turn_chunk', 'data': {'chat': 'desk', 'text': 'hello'}}) is True
    assert ok({'type': 'voice_turn_chunk', 'data': {'chat': 'bedroom', 'text': 'secret'}}) is False
    assert ok({'type': 'chat_settings_changed', 'data': {'chat_name': 'bedroom'}}) is False
    assert ok({'type': 'documents_changed', 'data': {'scope': '__rag__:bedroom'}}) is False
    assert ok({'type': 'ai_typing_start', 'data': {}}) is True
    sm.active = 'bedroom'                         # the open chat is private: an unnamed event is about it
    assert ok({'type': 'ai_typing_start', 'data': {}}) is False
    assert ok({'type': 'message_added', 'data': {'chat': 'desk'}}) is False, "cannot tell = refused"
    assert ok({'type': 'keepalive'}) is True
    sm.active = 'desk'

    def broken(name):
        raise RuntimeError('store unreadable')
    monkeypatch.setattr(sm, 'get_settings_for', broken)
    assert ok({'type': 'voice_turn_chunk', 'data': {'chat': 'desk'}}) is False


def test_the_gate_asks_the_store_of_whose_token_it_is(monkeypatch):
    """The gate runs BEFORE the login check, so nobody is acting in it. It
    asked "the chat store", which answered with the one store by fallback (and
    noted the place). It reads the token's own record now, and asks the store
    of whoever that token belongs to (v3 rung 4-8b)."""
    from core import acting
    from core.api_tokens import api_tokens
    record = {'name': 't', 'person': 'b' * 32}
    monkeypatch.setattr(api_tokens, 'known', lambda c: record if c == 'test-token' else None)
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    stores = {'alice': _SM(), 'bob': _SM()}
    stores['alice'].chats = {'diary': {'private_chat': False}}
    stores['bob'].chats = {'diary': {'private_chat': True}}
    asked = []

    class _Chat:
        def manager_for(self, person):
            asked.append(person)
            return stores[person]

        @property
        def session_manager(self):
            raise AssertionError("the gate asked 'the chat store' with nobody acting")
    monkeypatch.setattr(af, 'get_system', lambda: types.SimpleNamespace(llm_chat=_Chat()))
    with pytest.raises(HTTPException) as e:
        _gate(_request('/api/chats/diary/settings', headers=BEARER, params={'chat_name': 'diary'}))
    assert e.value.status_code == 404 and asked == ['bob'], "Bob's token, Bob's private chat"
    record['person'] = 'a' * 32
    _gate(_request('/api/chats/diary/settings', headers=BEARER, params={'chat_name': 'diary'}))      # Alice's `diary` is ordinary
    assert asked == ['bob', 'alice']
    del record['person']
    monkeypatch.setattr(acting, '_people', {})
    stores[acting.ONE] = stores['bob']
    with pytest.raises(HTTPException):
        _gate(_request('/api/chats/diary/settings', headers=BEARER, params={'chat_name': 'diary'}))
    assert asked[-1] is acting.ONE, "a token of today: the one person's store"


def test_a_tokens_stream_carries_no_private_chat_named_under_another_key(sm):
    """A private chat created, switched to, deleted or renamed names itself
    under `name` / `old` / `new`. The wall read `chat`, `chat_name` and `scope`
    only, so a token watching the stream saw those names (v3 rung 4-7d). The
    keys are per event: `name` is a prompt on prompt_changed."""
    ok = auth.token_may_see
    assert ok({'type': 'chat_created', 'data': {'name': 'bedroom'}}) is False
    assert ok({'type': 'chat_switched', 'data': {'name': 'bedroom'}}) is False
    assert ok({'type': 'chat_deleted', 'data': {'name': 'bedroom'}}) is False
    assert ok({'type': 'chat_renamed', 'data': {'old': 'bedroom', 'new': 'den'}}) is False
    assert ok({'type': 'chat_renamed', 'data': {'old': 'den', 'new': 'bedroom'}}) is False
    assert ok({'type': 'game_state_changed', 'data': {'session': 'bedroom'}}) is False
    assert ok({'type': 'chat_switched', 'data': {'name': 'desk'}}) is True
    assert ok({'type': 'chat_renamed', 'data': {'old': 'desk', 'new': 'den'}}) is True
    assert ok({'type': 'prompt_changed', 'data': {'name': 'bedroom'}}) is True, "a prompt of that name is not the chat"
    assert ok({'type': 'scope_changed', 'data': {'name': 'bedroom', 'kind': 'memory'}}) is True


def test_the_wall_asks_the_store_of_whose_event_it_is(monkeypatch):
    """Two people, each with a chat `diary`: private for Alice, ordinary for
    Bob. A token's stream is judged by the event OWNER's store when a person
    owns it, by the reader's when it is the house's or nobody's."""
    from core import acting
    from core.event_bus import Event
    stores = {'alice': _SM(), 'bob': _SM()}
    stores['alice'].chats = {'diary': {'private_chat': True}, 'desk': {'private_chat': False}}
    stores['bob'].chats = {'diary': {'private_chat': False}, 'desk': {'private_chat': False}}
    asked = []
    chat = types.SimpleNamespace(manager_for=lambda person: asked.append(person) or stores[person])
    monkeypatch.setattr(af, 'get_system', lambda: types.SimpleNamespace(llm_chat=chat))

    def event(owner, **data):
        e = Event(type='message_added', data=data, timestamp=0.0)
        e.owner = owner
        return e
    assert auth.token_may_see(event('alice', chat_name='diary'), 'alice') is False
    assert auth.token_may_see(event('bob', chat_name='diary'), 'bob') is True
    assert asked == ['alice', 'bob']
    assert auth.token_may_see(event(acting.EVERYONE, chat_name='diary'), 'alice') is False, "the house's: the reader's store"
    assert auth.token_may_see(event(None, chat_name='diary'), 'bob') is True
    assert asked[2:] == ['alice', 'bob']


def test_the_event_stream_route_asks_for_a_token(monkeypatch):
    import inspect
    import core.routes.chat as routes
    src = inspect.getsource(routes.event_stream)
    assert 'token_may_see(event, me)' in src and 'token = token_caller(request)' in src


def test_a_websocket_route_is_not_the_gates_business(sm):
    """The gate is app-wide, so it also runs for websocket routes. Those are
    session-cookie only; it must pass them untouched and never need a Request
    (five plugin-socket tests failed on exactly that)."""
    ws = types.SimpleNamespace(scope={'type': 'websocket'}, headers=BEARER, session={})
    assert _gate(ws) is None


# ── typing counts as being here (timing scout, 2026-11-26) ──

def test_typing_resets_the_idle_clock_for_the_person_and_never_for_a_token(client, monkeypatch):
    c, csrf = client
    touched = []
    monkeypatch.setattr(pv, 'vault_unlocked', lambda: True)
    monkeypatch.setattr(pv, 'touch', lambda: touched.append(1))
    assert c.post('/api/vault/touch', headers={'X-CSRF-Token': csrf}).status_code == 200
    assert touched == [1], "the person's keystrokes are activity"
    assert c.post('/api/vault/touch', headers={'X-CSRF-Token': csrf, **BEARER}).status_code == 200
    assert touched == [1], "an API token cannot hold the vault open"
    monkeypatch.setattr(pv, 'vault_unlocked', lambda: False)
    c.post('/api/vault/touch', headers={'X-CSRF-Token': csrf})
    assert touched == [1], "a locked vault has no clock to reset"


def test_the_composer_tells_the_vault_someone_is_typing():
    from pathlib import Path
    static = Path(__file__).parent.parent / "interfaces" / "web" / "static"
    send = (static / "handlers" / "send-handlers.js").read_text(encoding='utf-8')
    assert 'if (input.value) vaultTouch();' in send
    api = (static / "shared" / "vault-api.js").read_text(encoding='utf-8')
    assert "now - _lastTouch < 20000" in api and "post('/api/vault/touch')" in api


# ── a name the gate read differently from the route (the random-sample hunt, 2026-12-09) ──

def test_a_name_with_a_space_around_it_is_the_same_chat(sm):
    """Routes strip a chat's name; the gate looked it up byte for byte. `?chat=%20bedroom` was no chat here and the
    private one there: a key read a private chat's whole history."""
    assert _refused(_request('/api/history', headers=BEARER, query={'chat': ' bedroom'})) == 404
    assert _refused(_request('/api/history', headers=BEARER, query={'chat': 'bedroom  '})) == 404
    assert _refused(_request('/api/plugin/game-room/play/holdem/state', headers=BEARER, query={'session': '\tbedroom'})) == 404
    assert _refused(_request('/api/chats/x/export', headers=BEARER, params={'chat_name': ' bedroom'})) == 404
    assert _refused(_request('/api/chat/stream', 'POST', BEARER, body={'chat': ' bedroom ', 'text': 'hi'})) == 404
    assert _refused(_request('/api/embedding/integrity', headers=BEARER, query={'scope': ' __rag__:bedroom'})) == 404
    assert _gate(_request('/api/history', headers=BEARER, query={'chat': ' desk'})) is None, "an ordinary chat: as ever"


def test_every_name_sent_is_read_not_only_one_of_them(sm):
    from starlette.datastructures import QueryParams
    for sent in ('chat=desk&chat=bedroom', 'chat=bedroom&chat=desk'):
        req = _request('/api/history', headers=BEARER)
        req.query_params = QueryParams(sent)
        assert _refused(req) == 404, sent


def test_a_body_is_read_whatever_its_label_says(sm):
    """A route's request.json() never asks for the content type. A key sent the name labelled text/plain, the gate
    read no body, and the key talked into a private chat and was answered."""
    for label in ('text/plain', 'application/x-www-form-urlencoded', 'multipart/form-data; boundary=x', ''):
        req = _request('/api/chat/stream', 'POST', BEARER, body={'chat': 'bedroom', 'text': 'hi'}, label=label, length=40)
        assert _refused(req) == 404, label
    req = _request('/api/plugin/game-room/play/holdem/act', 'POST', BEARER, body={'session': 'bedroom'}, label='text/plain')
    assert _refused(req) == 404, "no length said: read to see"


def test_a_number_is_a_name_too(sm):
    sm.chats['123'] = {'private_chat': True}
    assert _refused(_request('/api/plugin/game-room/play/holdem/act', 'POST', BEARER, body={'session': 123})) == 404
    assert _gate(_request('/api/plugin/game-room/play/holdem/act', 'POST', BEARER, body={'session': True})) is None


def test_an_upload_too_big_to_hold_is_not_read_unless_it_says_it_is_json(sm):
    read = []
    req = _request('/api/backup/upload', 'POST', BEARER, body={'chat': 'bedroom'}, label='multipart/form-data; boundary=x',
                   length=auth._GATE_READS + 1)
    inner = req.stream                      # (the gate reads the body through stream(), not json(): count that)
    async def stream():
        async for piece in inner():
            read.append(1)
            yield piece
    req.stream = stream
    assert _gate(req) is None and read == [], "left for the route: a 2 GB backup is not held in memory to look for a name"
    req = _request('/api/history/import', 'POST', BEARER, body={'chat': 'bedroom'}, length=auth._GATE_READS + 1)
    assert _refused(req) == 404, "a body that says it is JSON is read at any size, as before"


# ── the gate holds a capped piece of the body, never all of it (hunt 6; built 2026-12-24) ──

def test_a_body_larger_than_the_gate_holds_is_refused_not_read_whole(sm, monkeypatch):
    """A body sent in chunks, with no length, was read to its end whatever its size: a key could make
    Sapphire hold any amount. (One that says its length is read whole when it is JSON, as before, and is
    left for its route when it is a large upload.)"""
    monkeypatch.setattr(auth, '_GATE_READS', 4096)
    big = b'{"chat": "desk", "pad": "' + b'x' * 10000 + b'"}'
    assert _refused(_request('/api/chat', 'POST', headers=BEARER, body=big)) == 413                     # chunked, labelled JSON
    assert _refused(_request('/api/chat', 'POST', headers=BEARER, body=big, label='text/plain')) == 413  # chunked, any label
    said = _request('/api/chat', 'POST', headers=BEARER, body=big, length=len(big))                      # JSON that says its size:
    assert _gate(said) is None and len(said._body) == len(big)                                           # read whole, as before
    read = []
    req = _request('/api/upload', 'POST', headers=BEARER, body=big, label='multipart/form-data', length=len(big))
    real = req.stream

    async def counting():
        async for c in real():
            read.append(len(c))
            yield c
    req.stream = counting
    assert _gate(req) is None and read == [], "an upload that says its size is left for its route to read"
    small = _request('/api/chat', 'POST', headers=BEARER, body={'chat': 'bedroom'})
    assert _refused(small) == 404 and small._body == b'{"chat": "bedroom"}', "what was read is kept for the route"
    again = _request('/api/chat', 'POST', headers=BEARER, body={'chat': 'desk'})
    again._body = b'{"chat": "bedroom"}'                    # already read by someone: that is the body
    assert _refused(again) == 404


def test_a_plugins_own_key_is_a_key(sm, monkeypatch):
    """A plugin may keep a bearer key of its own for its routes (user/plugin_state/<plugin>_mcp_key.json). It
    has no token record, so the gate let it through as "not a token" and every check that asks
    `request.state.api_token` read it as the person at their screen (hunt 5 H5-2)."""
    from core.routes import plugins as plugin_routes
    monkeypatch.setattr(plugin_routes, '_check_plugin_bearer',
                        lambda plugin, request: plugin == 'diary' and request.headers.get('Authorization') == 'Bearer plugin-own-key')
    own = {'Authorization': 'Bearer plugin-own-key'}
    assert _refused(_request('/api/plugin/diary/notes', 'POST', headers=own, body={'chat': 'bedroom'})) == 404
    assert _refused(_request('/api/plugin/diary/notes', headers=own, query={'chat': ' bedroom'})) == 404
    ok = _request('/api/plugin/diary/notes', 'POST', headers=own, body={'chat': 'desk'})
    assert _gate(ok) is None and ok.state.api_token is True
    assert auth.kept_from_token(ok, 'bedroom') is True
    # the key is that plugin's, on that plugin's routes: anywhere else it is a made-up header, told nothing here
    other = _request('/api/plugin/other/notes', 'POST', headers=own, body={'chat': 'bedroom'})
    assert _gate(other) is None and not getattr(other.state, 'api_token', False)
    core = _request('/api/chat', 'POST', headers=own, body={'chat': 'bedroom'})
    assert _gate(core) is None and not getattr(core.state, 'api_token', False)
