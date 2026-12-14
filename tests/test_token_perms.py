"""What an API token may do: the permission classes and the check (v3 rung 4T).

Every route a token can reach has a class; each token carries ticks; a route
whose class the token's ticks do not cover answers 403 (core/token_perms.py,
core/auth.token_may). The rule is held the way the browser-only tier is: by
lists that must match the app exactly, in both directions.
"""
import asyncio
import json
import types

import pytest
from fastapi import HTTPException

import core.api_fastapi as api
import core.auth as auth
from core import token_perms
from core.api_tokens import secret_of

BEARER = {'Authorization': 'Bearer test-token'}


def _reachable():
    """(method, template) of every core route a token can reach: behind
    require_login, not behind require_browser. The plugin door is one route for
    every plugin's routes; those are classed in the manifests."""
    def walk(d, seen):
        for sub in d.dependencies:
            seen.add(sub.call)
            walk(sub, seen)
        return seen
    out = {}
    for r in api.app.routes:
        dep = getattr(r, 'dependant', None)
        if dep is None or not getattr(r, 'methods', None) or r.path == auth.PLUGIN_DOOR:
            continue
        deps = walk(dep, set())
        if auth.require_login in deps and auth.require_browser not in deps:
            for m in r.methods - {'HEAD', 'OPTIONS'}:
                out[f'{m} {r.path}'] = r
    return out


# ── the lists ──

def test_every_core_route_a_token_can_reach_has_a_class_and_the_table_holds_nothing_else():
    reach, table = set(_reachable()), set(token_perms._table())
    assert not sorted(reach - table), ("a route a token can reach with no permission class: add it to core/token_classes.json "
                                       f"(or put it behind require_browser): {sorted(reach - table)}")
    assert not sorted(table - reach), f"in the table, but no token can reach it (gone, renamed, or browser-only now): {sorted(table - reach)}"


def test_every_class_in_the_table_is_one_a_tick_carries():
    raw = json.loads((token_perms.Path(token_perms.__file__).parent / 'token_classes.json').read_text(encoding='utf-8'))['routes']
    bad = {k: v for k, v in raw.items() if v not in token_perms.CLASSES}
    assert not bad, bad
    assert set(token_perms.CLASS_TICK.values()) - {None} <= set(token_perms.TICK_IDS)
    assert token_perms.CLASS_TICK['read'] is None, "reading needs no tick: every token reads"


def test_every_shipped_plugin_route_has_a_class_unless_no_token_may_call_it():
    from core.paths import SYSTEM_PLUGINS_DIR
    bare, bad, both = [], [], []
    for manifest in sorted(SYSTEM_PLUGINS_DIR.glob('*/plugin.json')):
        caps = json.loads(manifest.read_text(encoding='utf-8')).get('capabilities') or {}
        for r in caps.get('routes') or []:
            if not isinstance(r, dict):
                continue
            where = f"{manifest.parent.name} {r.get('method')} {r.get('path')}"
            if r.get('browser'):
                if r.get('class'):
                    both.append(where)
            elif not r.get('class'):
                bare.append(where)
            elif r['class'] not in token_perms.CLASSES or r['class'] == 'plugin':
                bad.append(f"{where}: {r['class']}")
    assert not bare, f'give each a "class" in its plugin.json (core/token_perms.py lists them): {bare}'
    assert not bad, bad
    assert not both, f"browser-only AND classed: a class is for a route a token may call: {both}"


def test_the_loader_carries_the_class_to_the_dispatcher():
    import inspect
    import core.plugin_loader as pl
    assert "'class': route_def.get('class')" in inspect.getsource(pl)
    from core.routes import plugins as pr
    src = inspect.getsource(pr.plugin_route_dispatch)
    assert src.index("opts.get('browser')") < src.index("token_may_plugin(request, plugin_name, opts.get('class'))")


# ── the ticks ──

def test_a_token_reads_with_no_tick_and_everything_else_needs_its_own():
    nothing, talker = {'permissions': []}, {'permissions': ['talk']}
    assert token_perms.lacks(nothing, 'read') is None
    assert token_perms.lacks(nothing, 'chat') == ('talk', 'Talk to her')
    assert token_perms.lacks(talker, 'chat') is None and token_perms.lacks(talker, 'memory') is None
    assert token_perms.lacks(talker, 'shape')[0] == 'shape' and token_perms.lacks(talker, 'backup')[0] == 'bulk'
    assert token_perms.lacks({'permissions': list(token_perms.TICK_IDS)}, 'system') is None
    assert token_perms.lacks(talker, 'no-such-class') == ('', 'a permission Sapphire does not know'), "an unknown class: nobody"
    assert token_perms.lacks(talker, '')[0] == ''
    for cls, tick in token_perms.CLASS_TICK.items():
        if tick:
            assert token_perms.lacks(nothing, cls)[0] == tick and token_perms.lacks({'permissions': [tick]}, cls) is None


def test_what_is_stored_is_known_ticks_in_the_pages_order():
    assert token_perms.clean(['bulk', 'talk', 'made-up', 'talk']) == ['talk', 'bulk']
    assert token_perms.clean(None) == [] and token_perms.clean('talk') == []
    assert token_perms.held({'permissions': ['talk', 'made-up']}) == {'talk'}
    assert token_perms.held({'permissions': 'talk'}) == set(), "a value that is not a list gives nothing"
    assert token_perms.plugin_class('GET', None) == 'read' and token_perms.plugin_class('POST', None) == 'plugin'
    assert token_perms.plugin_class('POST', 'memory') == 'memory' and token_perms.plugin_class('GET', 'not-a-class') == 'read'
    assert token_perms.CLASS_TICK['plugin'] == 'machine', "a write route of a plugin that names no class is not free"


# ── the check, on the real app's routes ──

def _request(key, state=None):
    method, template = key.split(' ', 1)
    route = _reachable().get(key) or next(r for r in api.app.routes if getattr(r, 'path', None) == template
                                           and method in (getattr(r, 'methods', None) or ()))
    return types.SimpleNamespace(scope={'route': route}, method=method, headers=BEARER, session={},
                                 state=state or types.SimpleNamespace(), url=types.SimpleNamespace(path=template))


def _refused(key, record):
    with pytest.raises(HTTPException) as e:
        auth.token_may(_request(key), record)
    assert e.value.status_code == 403
    return e.value.detail


def test_the_check_refuses_a_route_whose_class_is_not_ticked_and_says_which_tick():
    reader = {'permissions': []}
    assert auth.token_may(_request('GET /api/status'), reader) is None
    assert auth.token_may(_request('GET /api/system/integrity'), reader) is None, "the health script's three reads need no tick"
    assert auth.token_may(_request('GET /api/webui/plugins'), reader) is None
    assert '"Talk to her"' in _refused('POST /api/chat', reader) and 'Settings > System > API Keys' in _refused('POST /api/chat', reader)
    assert '"Shape her"' in _refused('PUT /api/chats/{chat_name}/settings', reader)
    assert '"Backups and bulk data"' in _refused('GET /api/backup/download/{filename}', reader)
    assert '"Devices and this machine"' in _refused('POST /api/system/shutdown', reader)
    assert '"Accounts and the outside world"' in _refused('POST /api/events/emit/{source_name}', reader)
    assert '"Manage chats"' in _refused('DELETE /api/chats/{chat_name}', reader)
    assert auth.token_may(_request('POST /api/chat'), {'permissions': ['talk']}) is None
    assert auth.token_may(_request('DELETE /api/chats/{chat_name}'), {'permissions': ['talk', 'chats']}) is None


def test_the_check_leaves_the_never_list_and_the_plugin_door_to_their_own_guards():
    reader = {'permissions': []}
    assert auth.token_may(_request('POST /api/system/api-tokens'), reader) is None, "require_browser answers that one, in its own words"
    assert auth.token_may(_request('GET ' + auth.PLUGIN_DOOR), reader) is None, "the dispatcher knows which plugin route it is"


def test_a_route_with_no_class_is_refused_to_every_token(monkeypatch):
    monkeypatch.setattr(token_perms, '_routes', {k: v for k, v in token_perms._table().items() if k != 'GET /api/status'})
    full = {'permissions': list(token_perms.TICK_IDS)}
    assert 'no permission class' in _refused('GET /api/status', full)


def test_login_keeps_the_record_and_asks(monkeypatch):
    """require_login is the one place that has both the token's record and the
    route that was matched."""
    import core.setup as setup
    from core.api_tokens import api_tokens
    monkeypatch.setattr(setup, 'get_password_hash', lambda: '$2b$12$' + 'A' * 53)
    record = {'id': 'k1', 'name': 't', 'permissions': []}
    monkeypatch.setattr(api_tokens, 'verify', lambda c: record if c == 'test-token' else None)
    req = _request('GET /api/status')
    assert asyncio.run(auth.require_login(req)) is True and req.state.token is record
    with pytest.raises(HTTPException) as e:
        asyncio.run(auth.require_login(_request('POST /api/chat')))
    assert e.value.status_code == 403 and 'Talk to her' in e.value.detail
    record['permissions'] = ['talk']
    assert asyncio.run(auth.require_login(_request('POST /api/chat'))) is True
    persona_key = {'id': 'k2', 'name': 'p', 'persona': 'claude', 'permissions': []}
    monkeypatch.setattr(api_tokens, 'verify', lambda c: persona_key)
    assert asyncio.run(auth.require_login(_request('POST /mcp'))) is True, "a persona key's door is the MCP door: every key comes through it (class read), and each tool there asks for its own tick"


def test_a_plugin_route_is_checked_by_the_class_its_manifest_gives_it():
    def ask(method, declared, record):
        state = types.SimpleNamespace(token=record) if record is not None else types.SimpleNamespace()
        return auth.token_may_plugin(types.SimpleNamespace(method=method, state=state), 'mindpalace', declared)
    reader = {'permissions': []}
    assert ask('GET', 'read', reader) is None
    for method, declared, tick in (('POST', 'memory', 'Talk to her'), ('PUT', 'shape', 'Shape her'), ('GET', 'personal', 'outside world'),
                                   ('POST', None, 'Devices and this machine'), ('GET', 'data', 'Backups and bulk data')):
        with pytest.raises(HTTPException) as e:
            ask(method, declared, reader)
        assert e.value.status_code == 403 and tick in e.value.detail and "'mindpalace'" in e.value.detail
    assert ask('GET', None, reader) is None, "a plugin that names no class: its GETs are reads"
    assert ask('POST', 'memory', {'permissions': ['talk']}) is None
    assert ask('POST', 'shape', None) is None, "a browser, or the plugin's own key: no record, not asked"


# ── the record ──

@pytest.fixture
def tokens(tmp_path, monkeypatch):
    import core.api_tokens as mod
    monkeypatch.setattr(mod, 'API_TOKENS_FILE', tmp_path / 'api_tokens.json')
    return mod.ApiTokensManager(), tmp_path / 'api_tokens.json'


def test_a_new_key_keeps_its_secret_where_an_older_sapphire_does_not_look(tokens):
    """An older install sharing this config folder matches `token` and knows
    nothing of permissions: a key the person limited would be a full key there.
    Under `key` it is no key there at all."""
    manager, path = tokens
    made = manager.create('dashboard', permissions=['talk', 'made-up'])
    on_disk = json.loads(path.read_text(encoding='utf-8'))['tokens'][0]
    assert 'token' not in on_disk and on_disk['key'] == secret_of(made) and on_disk['permissions'] == ['talk']
    assert manager.verify(secret_of(made))['name'] == 'dashboard' and manager.known(secret_of(made)) is not None
    # the older reader, as it is written in every version before this one
    import secrets
    assert not any(secrets.compare_digest(secret_of(made), t.get('token', '')) for t in [on_disk])
    assert manager.verify('') is None and manager.known('') is None
    row = manager.list_safe()[0]
    assert row['last4'] == secret_of(made)[-4:] and row['permissions'] == ['talk'] and row['permissions_set'] is True
    assert secret_of(made) not in json.dumps(manager.list_safe())


def test_a_key_from_before_the_page_still_works_and_moves_the_first_time_it_is_limited(tokens):
    manager, path = tokens
    path.write_text(json.dumps({'version': 1, 'tokens': [
        {'id': 'old-1', 'name': 'script', 'token': 'sk_old_secret_value', 'persona': None,
         'created_at': '2026-11-02T10:00:00+00:00', 'last_used_at': None}]}), encoding='utf-8')
    manager._load()
    assert manager.verify('sk_old_secret_value')['id'] == 'old-1'
    row = manager.list_safe()[0]
    assert row['permissions_set'] is False and set(row['permissions']) == set(token_perms.ABSENT)
    assert manager.set_permissions('old-1', ['bulk', 'talk'])['permissions'] == ['talk', 'bulk']
    on_disk = json.loads(path.read_text(encoding='utf-8'))['tokens'][0]
    assert 'token' not in on_disk and on_disk['key'] == 'sk_old_secret_value', "moved, never left behind as null or empty"
    assert manager.verify('sk_old_secret_value')['permissions'] == ['talk', 'bulk']
    assert manager.set_permissions('no-such-id', ['talk']) is None
    assert manager.set_permissions('old-1', [])['permissions'] == [] and manager.list_safe()[0]['permissions_set'] is True


def test_a_token_is_shown_its_own_row_and_a_browser_all_of_them(tokens, monkeypatch):
    from core.routes import system as sr
    import core.api_tokens as mod
    manager, _ = tokens
    monkeypatch.setattr(mod, 'api_tokens', manager)
    mine, other = manager.create('mine'), manager.create('other', permissions=['shape'])
    as_token = types.SimpleNamespace(state=types.SimpleNamespace(token=manager.get(mine['id'])))
    as_browser = types.SimpleNamespace(state=types.SimpleNamespace())
    assert [t['name'] for t in asyncio.run(sr.list_api_tokens(as_token, True))['tokens']] == ['mine']
    seen = asyncio.run(sr.list_api_tokens(as_browser, True))
    assert [t['name'] for t in seen['tokens']] == ['mine', 'other']
    assert [t['id'] for t in seen['ticks']] == list(token_perms.TICK_IDS) and all(t['label'] and t['words'] for t in seen['ticks'])


def test_the_page_saves_ticks_and_refuses_what_is_not_one(tokens, monkeypatch):
    from core.routes import system as sr
    import core.api_tokens as mod
    manager, _ = tokens
    monkeypatch.setattr(mod, 'api_tokens', manager)
    made = manager.create('wake word tool')

    def put(token_id, body):
        async def _json():
            return body
        return asyncio.run(sr.set_api_token_permissions(token_id, types.SimpleNamespace(json=_json), True))
    assert put(made['id'], {'permissions': ['machine']})['token']['permissions'] == ['machine']
    for body, code in (({'permissions': ['admin']}, 400), ({'permissions': 'machine'}, 400), ({}, 400)):
        with pytest.raises(HTTPException) as e:
            put(made['id'], body)
        assert e.value.status_code == code
    with pytest.raises(HTTPException) as e:
        put('no-such-id', {'permissions': []})
    assert e.value.status_code == 404
    assert manager.get(made['id'])['permissions'] == ['machine']


# ── a body that carries more than its route's class ──

def test_a_chat_born_with_settings_needs_shape_and_a_plain_one_does_not():
    assert auth.token_lacks(types.SimpleNamespace(state=types.SimpleNamespace(token={'permissions': ['chats']})), 'shape') is True
    assert auth.token_lacks(types.SimpleNamespace(state=types.SimpleNamespace(token={'permissions': ['chats', 'shape']})), 'shape') is False
    assert auth.token_lacks(types.SimpleNamespace(state=types.SimpleNamespace()), 'shape') is False, "a browser is never asked"
    import inspect
    from core.routes import chat as rc, rooms as rr
    assert "token_lacks(request, 'shape')" in inspect.getsource(rc.create_chat)
    assert "token_lacks(request, 'outside')" in inspect.getsource(rr.add_seat)
    assert token_perms.class_of('POST', '/api/chats') == 'chats' and token_perms.class_of('POST', '/api/rooms/{chat}/seats') == 'shape'


# ── the day the page shipped: keys made before it ──

def test_a_key_made_before_the_page_reads_and_nothing_more():
    """Krem's ruling (2026-12-06): closed for every existing key, opened per key."""
    old = {'id': 'x', 'name': 'script', 'token': 'sk_old'}
    assert token_perms.ABSENT == () and token_perms.held(old) == set()
    assert token_perms.lacks(old, 'read') is None and token_perms.lacks(old, 'chat')[0] == 'talk'
    assert auth.token_may(_request('GET /api/status'), old) is None
    assert 'Talk to her' in _refused('POST /api/chat/stream', old)


def test_the_person_is_told_once_how_many_keys_now_only_read(tokens, monkeypatch):
    import core.api_tokens as mod
    from core import notify
    manager, path = tokens
    path.write_text(json.dumps({'version': 1, 'tokens': [
        {'id': 'a', 'name': 'script', 'token': 'sk_a', 'persona': None},
        {'id': 'b', 'name': 'mod', 'token': 'sk_b', 'persona': None},
        {'id': 'c', 'name': 'claude', 'token': 'sk_c', 'persona': 'claude'}]}), encoding='utf-8')
    manager._load()
    manager.create('new one')
    assert manager.unset_count() == 2, "persona keys and keys made on the page do not count"
    monkeypatch.setattr(mod, 'api_tokens', manager)
    said = []
    monkeypatch.setattr(notify, 'notify', lambda title, *a, **kw: said.append((title, a, kw)))
    notify._api_keys_notice()
    row = [s for s in said if s[2].get('key') == 'api-keys-permissions']
    assert len(row) == 1 and row[0][2]['once'] is True and '2 keys' in row[0][1][1]
    assert row[0][2]['go'] == {'view': 'settings', 'tab': 'system'}
    manager.set_permissions('a', [])
    manager.set_permissions('b', ['talk'])
    said.clear()
    notify._api_keys_notice()
    assert not [s for s in said if s[2].get('key') == 'api-keys-permissions'], "nothing to say once each key has been looked at"


# ── the key that started something (4T-3a) ──

def _login(monkeypatch, record, session=None):
    """What a request sees after require_login, asked INSIDE that request's
    context: (started_by() there, started_by() on a worker thread)."""
    import core.setup as setup
    from core.api_tokens import api_tokens
    stored = '$2b$12$' + 'A' * 53
    monkeypatch.setattr(setup, 'get_password_hash', lambda: stored)
    monkeypatch.setattr(api_tokens, 'verify', lambda c: record)
    monkeypatch.setattr(api_tokens, 'get', lambda key_id: record if record and record.get('id') == key_id else None)
    req = _request('POST /mcp' if (record or {}).get('persona') else 'GET /api/status')
    if session is not None:
        req.session = session if session != 'live' else {'logged_in': True, 'pw': stored[:29]}

    async def go():
        assert await auth.require_login(req) is True
        return token_perms.started_by(), await asyncio.to_thread(token_perms.started_by), req
    return asyncio.run(go())


def test_the_key_that_started_a_request_can_be_asked_for_past_the_route(monkeypatch):
    """The record used to end with the request object: the MCP door and a
    turn of hers could not ask which key started them."""
    record = {'id': 'k1', 'name': 'desk script', 'key': 'sk_secret_not_real', 'permissions': ['talk', 'shape', 'nonsense']}
    here, on_a_thread, _ = _login(monkeypatch, record)
    assert here == {'id': 'k1', 'name': 'desk script', 'persona': None, 'permissions': ['shape', 'talk'], 'gone': False, 'door_ticks': True}
    assert on_a_thread == here, "a worker thread (asyncio.to_thread copies the context) is asked the same"
    assert 'sk_secret_not_real' not in json.dumps(here), "the answer never carries the secret"
    assert token_perms.started_by() is None, "and outside that request nobody's key is here"


def test_it_is_read_from_the_store_at_the_ask_so_a_change_or_a_revoke_is_seen(monkeypatch):
    from core.api_tokens import api_tokens
    record = {'id': 'k1', 'name': 't', 'permissions': ['talk']}
    monkeypatch.setattr(api_tokens, 'get', lambda key_id: record if key_id == 'k1' else None)

    def later():
        token_perms.arrive(record)
        first = token_perms.started_by()['permissions']
        record['permissions'] = []                                     # unticked on the page meanwhile
        second = token_perms.started_by()['permissions']
        monkeypatch.setattr(api_tokens, 'get', lambda key_id: None)    # and then revoked
        return first, second, token_perms.started_by()
    import contextvars
    first, second, gone = contextvars.copy_context().run(later)
    assert first == ['talk'] and second == []
    assert gone == {'id': 'k1', 'name': '', 'persona': None, 'permissions': [], 'gone': True, 'door_ticks': True}, \
        "a revoked key holds nothing; it is never answered None, which is the person"


def test_a_persona_key_is_named_with_its_persona_and_a_browser_is_nobodys_key(monkeypatch):
    persona_key = {'id': 'k2', 'name': 'p', 'persona': 'claude', 'permissions': []}
    here, _, req = _login(monkeypatch, persona_key)
    assert here['persona'] == 'claude' and here['id'] == 'k2' and req.state.token is persona_key
    # a signed-in browser that also sends a key's Bearer is the person: no key started it
    here, on_a_thread, req = _login(monkeypatch, persona_key, session='live')
    assert here is None and on_a_thread is None and not hasattr(req.state, 'token')
    from core.routes import mcp as route
    assert route._persona(req) is None, "and the MCP door gives it no persona's tools"


def test_a_lookup_that_fails_holds_nothing(monkeypatch):
    from core.api_tokens import api_tokens
    monkeypatch.setattr(api_tokens, 'get', lambda key_id: (_ for _ in ()).throw(RuntimeError('store')))
    import contextvars

    def ask():
        token_perms.arrive({'id': 'k9'})
        return token_perms.started_by()
    assert contextvars.copy_context().run(ask)['gone'] is True


def test_no_key_removes_her_memories_way_back():
    """Hunt 6 (2026-12-13): emptying Mind Palace's trash, deleting a trashed
    memory for good and forgetting a whole day were class `memory`, the
    "Talk to her" tick: a chat bridge's key could delete a memory and then
    empty the trash. What removes the way back is the person's own, at a
    browser (core/auth.require_browser says so of every core route)."""
    import json
    from pathlib import Path
    routes = json.loads((Path(__file__).resolve().parent.parent / 'core/plugins/mindpalace/plugin.json')
                        .read_text(encoding='utf-8'))['capabilities']['routes']
    by = {(r.get('method', 'GET'), r['path']): r for r in routes}
    for door in (('POST', 'trash/empty'), ('DELETE', 'trash/{tid}'), ('DELETE', 'days')):
        assert by[door].get('browser') is True and 'class' not in by[door], door
    # ... and what a key with that tick still may: put a memory IN the trash, and take one back out
    assert by[('DELETE', 'chunks/{cid}')].get('class') == 'memory'
    assert by[('POST', 'trash/{tid}/restore')].get('class') == 'memory'
