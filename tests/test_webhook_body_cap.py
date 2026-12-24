# tests/test_webhook_body_cap.py - the webhook door reads at most 1 MB, by what arrives (2026-12-24).
# No login stands at this door: the size limit was asked of the Content-Length header after the signature
# check had read the whole body, and a JSON body sent in chunks was never asked at all.
import asyncio
import hashlib
import hmac
import json
import types

import pytest
from fastapi import HTTPException

import core.api_fastapi  # noqa: F401  (import order)
from core.routes import system as routes

MB = 1_048_576


def _system(secret=''):
    fired = []
    task = {'id': 'w1', 'name': 'Orders', 'trigger_config': {'path': 'orders', 'method': 'POST', 'secret': secret}}
    sched = types.SimpleNamespace(find_webhook_task=lambda path, method: task if path == 'orders' else None,
                                  fire_event_task=lambda tid, data: fired.append(data) or {'queued': True})
    return types.SimpleNamespace(continuity_scheduler=sched), fired


def _request(raw, headers=None, piece=65536):
    read = []

    async def stream():
        for i in range(0, len(raw), piece):
            read.append(piece)
            yield raw[i:i + piece]
    return types.SimpleNamespace(method='POST', headers=headers or {}, stream=stream, query_params={},
                                 client=types.SimpleNamespace(host='203.0.113.9')), read


def _call(system, req):
    return asyncio.run(routes.webhook_endpoint('orders', req, system))


@pytest.mark.parametrize('headers', [
    {'content-type': 'application/json'},                                     # chunked JSON: no length to ask
    {'content-type': 'text/plain', 'content-length': '10'},                   # a length that is not the truth
    {'content-type': 'application/json', 'x-hub-signature-256': 'sha256=00'},  # the signature check read it first
])
def test_a_body_past_the_limit_is_refused_while_it_arrives(headers):
    for secret in ('', 'hook-secret-not-real'):
        system, fired = _system(secret)
        req, read = _request(b'x' * (5 * MB), headers)
        with pytest.raises(HTTPException) as e:
            _call(system, req)
        assert e.value.status_code == 413 and fired == []
        assert sum(read) <= MB + 65536, f"read {sum(read)} bytes of a 5 MB body"


def test_a_body_inside_the_limit_is_read_once_and_runs_the_task():
    system, fired = _system()
    req, read = _request(json.dumps({'order': 7}).encode(), {'content-type': 'application/json'})
    assert _call(system, req)['status'] == 'triggered' and json.loads(fired[0]) == {'order': 7}
    system, fired = _system()
    req, read = _request(b'plain words', {'content-type': 'text/plain'})
    assert _call(system, req)['status'] == 'triggered' and fired == ['plain words']
    system, fired = _system()
    req, read = _request(b'{ not json', {'content-type': 'application/json'})
    assert _call(system, req)['status'] == 'triggered' and fired == ['{ not json']


def test_the_signature_is_checked_over_the_same_bytes():
    secret, raw = 'hook-secret-not-real', b'{"order": 7}'
    good = 'sha256=' + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    system, fired = _system(secret)
    req, _ = _request(raw, {'content-type': 'application/json', 'x-hub-signature-256': good})
    assert _call(system, req)['status'] == 'triggered' and json.loads(fired[0]) == {'order': 7}
    system, fired = _system(secret)
    req, _ = _request(raw + b' ', {'content-type': 'application/json', 'x-hub-signature-256': good})
    with pytest.raises(HTTPException) as e:
        _call(system, req)
    assert e.value.status_code == 403 and fired == []
    system, fired = _system(secret)
    req, _ = _request(raw, {'content-type': 'application/json'})
    with pytest.raises(HTTPException) as e:
        _call(system, req)
    assert e.value.status_code == 403 and fired == []
