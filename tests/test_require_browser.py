"""Some routes have no place for an integration. They take a signed-in browser,
never an API token (v3 rung 1, 2026-12-01; the tier in rung 2).

The rule for what belongs here: the route runs code the caller supplies,
changes who can get in, or destroys or locks data. Everything else a token may
do stays open until tokens get scopes (rung 4).
"""
import asyncio
import inspect
import types

import pytest
from fastapi import HTTPException

import core.auth as auth

BEARER = {'Authorization': 'Bearer test-token'}

HASH = '$2b$12$' + 'A' * 22 + 'x' * 31          # the password in force; a session carries its first 29 characters


@pytest.fixture(autouse=True)
def _a_password_and_one_real_token(monkeypatch):
    import core.setup as setup
    from core.api_tokens import api_tokens
    monkeypatch.setattr(setup, 'get_password_hash', lambda: HASH)
    monkeypatch.setattr(api_tokens, 'known', lambda c: {'name': 't'} if c == 'test-token' else None)


def _request(headers=None, logged_in=False):
    return types.SimpleNamespace(session={'logged_in': True, 'pw': HASH[:29]} if logged_in else {},
                                 headers=headers or {})


def test_a_token_is_refused():
    with pytest.raises(HTTPException) as e:
        asyncio.run(auth.require_browser(_request(headers=BEARER), True))
    assert e.value.status_code == 403
    assert 'API token' in e.value.detail


def test_a_signed_in_browser_passes_whatever_headers_it_sends():
    assert asyncio.run(auth.require_browser(_request(logged_in=True), True)) is True
    assert asyncio.run(auth.require_browser(_request(headers=BEARER, logged_in=True), True)) is True


def test_login_still_comes_first():
    """require_login rides as a dependency: a caller with no login at all is
    turned away by it, and a test's override of require_login still applies."""
    dep = inspect.signature(auth.require_browser).parameters['_'].default
    assert dep.dependency is auth.require_login


BROWSER_ONLY = {
    # runs code the caller supplies, or replaces the app's own
    ('POST', '/api/workspace/run'),
    ('POST', '/api/plugins/install'),
    ('POST', '/api/system/update'),
    ('POST', '/api/system/integrity/repair'),
    # the folder it serves from is a plugin setting a token can change, so a
    # token could point it anywhere and read any file (hunt, 2026-12-01)
    ('GET', '/workspace/{project}/{path:path}'),
    # who can get in
    ('POST', '/api/system/api-tokens'),
    ('DELETE', '/api/system/api-tokens/{token_id}'),
    ('POST', '/api/system/password'),
    # destroys or locks data
    ('POST', '/api/backup/restore'),
    ('POST', '/api/backup/restore-upload'),
    ('DELETE', '/api/backup/delete/{filename}'),
    ('PUT', '/api/backup/password'),
    ('DELETE', '/api/plugins/{plugin_name}/uninstall'),
    ('POST', '/api/plugins/{plugin_name}/purge'),
    ('POST', '/api/settings/reset'),
    ('POST', '/api/vault/setup'),
    ('POST', '/api/vault/rekey'),
    ('POST', '/api/vault/move'),
    ('POST', '/api/vault/move-batch'),
    ('POST', '/api/vault/delete'),
    # a whole memory scope in one call (single memories and chats stay open)
    ('DELETE', '/api/memory/scopes/{scope_name}'),
    ('DELETE', '/api/goals/scopes/{scope_name}'),
    ('DELETE', '/api/knowledge/scopes/{scope_name}'),
    ('DELETE', '/api/knowledge/people/scopes/{scope_name}'),
}

# Plugin routes go through one dispatcher, so the same tier is a manifest
# option there. Remembrance's three were a way around core's own: the backup
# password, a restore over everything, and an offsite backup's deletion.
PLUGIN_BROWSER_ONLY = {
    ('remembrance', 'PUT', 'password'),
    ('remembrance', 'POST', 'restore'),
    ('remembrance', 'DELETE', 'backup/{backup_id}'),
    ('mindpalace', 'DELETE', 'scopes/{name}'),
}


def _routes():
    """(method, path) -> the dependencies the app really runs for it."""
    import core.api_fastapi as api
    out = {}
    for r in api.app.routes:
        dependant = getattr(r, 'dependant', None)
        if dependant is None or not getattr(r, 'methods', None):
            continue

        def walk(d, seen):
            for sub in d.dependencies:
                seen.add(sub.call)
                walk(sub, seen)
            return seen
        deps = walk(dependant, set())
        for m in r.methods - {'HEAD', 'OPTIONS'}:
            # the same method and path registered twice: Starlette serves the
            # FIRST, so only checks that EVERY copy carries count
            out[(m, r.path)] = deps & out[(m, r.path)] if (m, r.path) in out else deps
    return out


def test_the_browser_only_tier_is_exactly_this_list():
    """Both ways: a listed route that lost the check is a door reopened, and a
    route that gained it without being listed changed what an integration can
    do without anyone deciding so."""
    routes = _routes()
    missing = sorted(k for k in BROWSER_ONLY if k not in routes)
    assert not missing, f"listed but not in the app: {missing}"
    have = {k for k, deps in routes.items() if auth.require_browser in deps}
    assert have == BROWSER_ONLY, (f"lost the check: {sorted(BROWSER_ONLY - have)}; "
                                  f"gained it unlisted: {sorted(have - BROWSER_ONLY)}")


def test_what_stays_open_to_a_token_on_purpose():
    """Decided, not forgotten (Krem 2026-12-01): a backup download and an
    event emit; the cancel of a scheduled update (the safe direction); the
    vault's lock; and the fixed-recipe installers a script drives."""
    routes = _routes()
    for key in [('POST', '/api/events/emit/{source_name}'), ('DELETE', '/api/system/update'),
                ('POST', '/api/vault/lock'), ('POST', '/api/system/gpu/install'),
                ('POST', '/api/system/restart'), ('GET', '/api/system/api-tokens')]:
        assert key in routes, key
        assert auth.require_browser not in routes[key], key
        assert auth.require_login in routes[key], key


def test_the_shipped_plugin_routes_in_the_tier_are_exactly_these():
    import json
    from core.paths import SYSTEM_PLUGINS_DIR
    have = set()
    for manifest in sorted(SYSTEM_PLUGINS_DIR.glob('*/plugin.json')):
        data = json.loads(manifest.read_text(encoding='utf-8'))
        for r in (data.get('capabilities') or {}).get('routes') or []:
            if isinstance(r, dict) and r.get('browser'):
                have.add((manifest.parent.name, r.get('method'), r.get('path')))
    assert have == PLUGIN_BROWSER_ONLY


def _dispatch(monkeypatch, opts, headers=None, session=None, plugin_key=False):
    import core.api_fastapi  # noqa: F401
    from core.routes import plugins as pr
    import core.plugin_loader as pl
    ran = []

    def handler(**kw):
        ran.append(1)
        return {'ok': True}
    fake = types.SimpleNamespace(get_route_handler=lambda name, method, path: (handler, {}, opts),
                                 get_plugin_settings=lambda name: {}, get_credentials=lambda: None)
    monkeypatch.setattr(pl, 'plugin_loader', fake)
    monkeypatch.setattr(pr, '_check_plugin_bearer', lambda name, request: plugin_key)
    monkeypatch.setattr(pr, 'check_endpoint_rate', lambda *a, **k: None, raising=False)
    import core.auth as a
    monkeypatch.setattr(a, 'check_endpoint_rate', lambda *a_, **k: None)

    async def _login(request):
        return True
    monkeypatch.setattr(pr, 'require_login', _login)

    async def _json():
        return {}
    request = types.SimpleNamespace(method='POST', headers=headers or {}, session=session or {}, json=_json,
                                    query_params={}, client=types.SimpleNamespace(host='10.0.0.9'),
                                    state=types.SimpleNamespace())
    return asyncio.run(pr.plugin_route_dispatch('p', 'restore', request)), ran


LIVE = {'logged_in': True, 'pw': HASH[:29]}


def test_a_plugin_route_marked_browser_refuses_a_token_and_the_plugins_own_key(monkeypatch):
    for kw in ({'headers': BEARER}, {'headers': {'Authorization': 'Bearer the-plugin-key'}, 'plugin_key': True}):
        with pytest.raises(HTTPException) as e:
            _dispatch(monkeypatch, {'browser': True}, **kw)
        assert e.value.status_code == 403 and 'signed-in browser' in e.value.detail


def test_a_plugin_route_marked_browser_serves_the_person_at_the_screen(monkeypatch):
    out, ran = _dispatch(monkeypatch, {'browser': True}, session=LIVE)
    assert out == {'ok': True} and ran == [1]


def test_a_plugin_route_not_marked_still_takes_a_token(monkeypatch):
    out, ran = _dispatch(monkeypatch, {'browser': False}, headers=BEARER)
    assert out == {'ok': True} and ran == [1]
