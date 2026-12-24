# tests/test_bodies_that_are_not_objects.py - a body of the wrong shape is the caller's mistake (400),
# not ours (500 and a traceback): core.api_fastapi.json_object and the routes found answering 500
# (hunt 6, 2026-12-13).
import asyncio

import pytest
from fastapi import HTTPException

import core.api_fastapi as api
from core.routes import chat as chat_routes
from core.routes import content as content_routes
from core.routes import settings as settings_routes


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _status(coro):
    with pytest.raises(HTTPException) as e:
        asyncio.run(coro)
    return e.value.status_code


@pytest.mark.parametrize('body', [[], [{'a': 1}], 'words', 3, None, True, ValueError('not JSON')])
def test_a_body_that_is_no_object_is_a_400(body):
    assert _status(api.json_object(_Req(body))) == 400


def test_an_object_is_handed_over_as_it_is():
    assert asyncio.run(api.json_object(_Req({'a': [1]}))) == {'a': [1]}
    assert asyncio.run(api.json_object(_Req({}))) == {}


@pytest.mark.parametrize('body', [[], 'words', None])
def test_a_persona_edit_with_a_list_for_a_body(monkeypatch, body):
    from core.personas import persona_manager
    monkeypatch.setattr(persona_manager, 'exists', lambda name: True)
    monkeypatch.setattr(persona_manager, 'update', lambda *a, **k: pytest.fail('a body of the wrong shape was saved'))
    assert _status(content_routes.update_persona('anyone', _Req(body), system=None)) == 400


@pytest.mark.parametrize('body', [{'settings': 'private_chat'}, {'settings': ['a']}, {'settings': None}, [], 'x', {}])
def test_chat_settings_that_are_no_object(body):
    assert _status(chat_routes.update_chat_settings('anychat', _Req(body), system=None)) == 400


@pytest.mark.parametrize('body', [[], 'words', {'api_key': 5}, {'api_key': ['k']}, {'api_key': {'k': 1}}])
def test_a_provider_edit_with_a_key_that_is_not_text(monkeypatch, body):
    from core.credentials_manager import credentials
    monkeypatch.setattr(settings_routes, '_writable', lambda: None)
    monkeypatch.setattr(credentials, 'set_llm_api_key', lambda *a, **k: pytest.fail('a key that is not text was saved'))
    assert _status(settings_routes.update_llm_provider('openai', _Req(body))) == 400
