"""A few routes have no place for an integration: the workspace runner takes a
raw shell command and a restore replaces all the data. They take a signed-in
browser, never an API token (v3 rung 1, 2026-12-01).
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


@pytest.mark.parametrize('module, func', [
    ('core.routes.agents', 'workspace_run'),
    ('core.routes.system', 'restore_backup'),
    ('core.routes.system', 'restore_backup_upload'),
    # the folder it serves from is a plugin setting a token can change, so a
    # token could point it anywhere and read any file (hunt, 2026-12-01)
    ('core.api_fastapi', 'serve_workspace'),
])
def test_these_routes_take_a_browser_only(module, func):
    import importlib
    import core.api_fastapi  # noqa: F401  (a route module imported alone trips a circular import)
    fn = getattr(importlib.import_module(module), func)
    deps = [p.default.dependency for p in inspect.signature(fn).parameters.values()
            if hasattr(p.default, 'dependency')]
    assert auth.require_browser in deps
    assert auth.require_login not in deps
