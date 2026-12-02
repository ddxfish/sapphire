"""Every GET route answers on a fresh install.

It may answer 200, or refuse (4xx, or 503 while the app's engine is not up, as
here). It must never answer 500 and never raise. This is the net for the kind
of bug no unit test sees: a handler that reads a name another change removed
(2.17.2 broke in-app restore that way; 343 of 721 route functions had never
been entered by any test, measured 2026-12-02).

GET only, on purpose: a GET changes nothing, so every one of them can be called
blind. Path parameters are filled with a made-up value.
"""
import inspect
import re

import pytest

# Not called, each for a reason.
SKIP = {
    '/api/events': 'a live stream: it never ends',
}
STREAMS = ('StreamingResponse', 'EventSourceResponse', 'text/event-stream', 'multipart/x-mixed-replace')


def _get_routes():
    import core.api_fastapi as api
    out = []
    for r in api.app.routes:
        methods = getattr(r, 'methods', None) or ()
        if 'GET' not in methods or not getattr(r, 'endpoint', None):
            continue
        try:
            src = inspect.getsource(r.endpoint)
        except (OSError, TypeError):
            src = ''
        out.append((r.path, r.endpoint.__name__, any(s in src for s in STREAMS)))
    return sorted(set(out))


def _fill(path):
    return re.sub(r"\{[^}:]+(:path)?\}", "sweep-x", path)


@pytest.fixture
def offline(monkeypatch):
    """No network for the sweep: the store, the help videos, the update check
    and the font list all fetch when asked. Loopback stays (the test client).
    So this is also "every GET route answers with the network down"."""
    import socket
    real = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else ''
        if isinstance(address, tuple) and not (str(host).startswith('127.') or host in ('localhost', '::1')):
            raise OSError(101, 'no network in the route sweep')
        return real(self, address)
    monkeypatch.setattr(socket.socket, 'connect', connect)
    monkeypatch.setattr(socket, 'getaddrinfo', lambda host, *a, **k: (_ for _ in ()).throw(socket.gaierror(-3, 'no network in the route sweep'))
                        if str(host) not in ('localhost', '127.0.0.1', '::1', 'testserver') else [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 0))])


def test_every_get_route_answers(client, offline, capsys):
    c, _csrf = client
    routes = _get_routes()
    assert len(routes) > 150, "the route table was not found"
    tally, broke = {}, []
    for path, name, streams in routes:
        if path in SKIP or streams:
            tally['skipped'] = tally.get('skipped', 0) + 1
            continue
        try:
            status = c.get(_fill(path)).status_code
        except Exception as e:                           # the handler raised past the app
            broke.append(f"{path} ({name}): raised {type(e).__name__}: {e}")
            continue
        tally[status] = tally.get(status, 0) + 1
        if status >= 500 and status != 503:
            broke.append(f"{path} ({name}): {status}")
    with capsys.disabled():
        print(f"\n  GET sweep: {len(routes)} routes -> {dict(sorted(tally.items(), key=str))}")
    assert not broke, "these GET routes fail on a fresh install:\n  " + "\n  ".join(broke)
