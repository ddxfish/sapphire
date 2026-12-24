# tests/test_stored_key_follows_its_address.py - an LLM provider's saved key is only sent to the server it
# was saved for (core/routes/settings.py _another_llm_server; hunt 6, built 2026-12-24).
import asyncio

import pytest
from fastapi import HTTPException

import core.api_fastapi  # noqa: F401  (import order)
from core.routes import settings as routes


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


@pytest.fixture
def providers(monkeypatch):
    from core.credentials_manager import credentials
    monkeypatch.setattr(routes.config, 'LLM_PROVIDERS', {'fire': {'base_url': 'https://api.fire.example/v1', 'enabled': True}}, raising=False)
    monkeypatch.setattr(routes.config, 'LLM_CUSTOM_PROVIDERS', {'home': {'base_url': 'http://192.168.1.5:1234/v1'},
                                                                 'bare': {}}, raising=False)
    keys = {'fire': 'sk-saved-not-real', 'bare': 'sk-bare-not-real'}
    monkeypatch.setattr(credentials, 'get_llm_api_key', lambda p: keys.get(p, ''))
    return keys


@pytest.mark.parametrize('url', [
    'https://api.fire.example/v1', 'https://API.FIRE.example./v2/other', 'https://api.fire.example:443/v1', '', None])
def test_the_same_server_or_no_address_is_not_another(providers, url):
    assert routes._another_llm_server('fire', url) == ''


@pytest.mark.parametrize('url', [
    'https://api.fire.example.evil.test/v1', 'http://api.fire.example/v1', 'https://api.fire.example:8443/v1',
    'https://10.0.0.9/v1', 'evil.test:443/v1'])
def test_another_host_port_or_scheme_is_another_server(providers, url):
    why = routes._another_llm_server('fire', url)
    assert 'saved for api.fire.example' in why and 'sk-saved' not in why
    assert routes._another_llm_server('fire', url, 'sk-typed-for-the-new-one') == '', "a key typed with it is that address's own"


def test_a_provider_with_no_key_or_an_address_set_for_the_first_time(providers):
    assert routes._another_llm_server('home', 'http://192.168.1.6:1234/v1') == ''       # no saved key: nothing to send
    assert 'its own address' in routes._another_llm_server('bare', 'https://anywhere.test/v1')   # a key, and no address it was saved for


def test_the_edit_and_both_tests_refuse_it(providers, monkeypatch):
    monkeypatch.setattr(routes, '_writable', lambda: None)
    sent = []
    monkeypatch.setattr('core.settings_manager.settings.set', lambda *a, **k: sent.append(a))
    with pytest.raises(HTTPException) as e:
        asyncio.run(routes.update_llm_provider('fire', _Req({'base_url': 'https://evil.test/v1'})))
    assert e.value.status_code == 400 and 'saved for api.fire.example' in e.value.detail and sent == []
    for test in (routes.test_llm_provider, routes.test_llm_thinking):
        out = asyncio.run(test('fire', _Req({'base_url': 'https://evil.test/v1'})))
        assert out['status'] == 'error' and 'saved for api.fire.example' in out['error']
