"""Who is acting (core/acting.py, v3 rung 2). One person today, so these prove
PRESENCE: it is set, it survives what a turn does to its scopes, it follows a
thread started for a person and nothing else does, and house work has nobody.
"""
import ast
import asyncio
import contextvars
import json
import pickle
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from core import acting


def _in_thread(thread):
    thread.start()
    thread.join(5)
    assert not thread.is_alive()


# ── setting it ──

@pytest.mark.nobody_acting
def test_nobody_is_acting_until_a_door_says_so():
    assert acting.who() is None and acting.person() is None
    with acting.as_(acting.ONE, 'browser'):
        assert acting.who() == acting.Who(acting.ONE, 'browser') and acting.person() is acting.ONE
    assert acting.who() is None, "and the block puts back what was there"


def test_every_other_test_acts_as_the_one_person():
    assert acting.who() == acting.Who(acting.ONE, 'test')


@pytest.mark.nobody_acting
def test_one_door_inside_another_puts_the_outer_one_back():
    with acting.as_(acting.ONE, 'browser'):
        with acting.as_(acting.ONE, 'task'):            # a task run from a request acts as the TASK's owner
            assert acting.who().door == 'task'
        assert acting.who().door == 'browser'


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_a_door_that_finds_no_owner_names_nobody(monkeypatch):
    """Never a Who with no person in it: every check asks "is anyone acting",
    and an empty Who would answer yes. An ownerless task run from a browser
    turn acts as NOBODY (the task door overrides), and that is noted."""
    monkeypatch.setattr(acting, '_missing', {})
    with acting.as_(acting.ONE, 'browser'):
        with acting.as_(None, 'task'):
            assert acting.who() is None and acting.person() is None
            assert acting.expect('a tool call') is False
            with acting.unless_someone(acting.ONE, 'voice'):        # so a fallback is free to name someone
                assert acting.who().door == 'voice'
        assert acting.who().door == 'browser'
    assert len(acting.missing()) == 1

    def gone():
        acting.arrive(acting.ONE, 'agent')
        acting.arrive(None, 'agent')
        return acting.who()
    assert contextvars.Context().run(gone) is None


@pytest.mark.nobody_acting
def test_an_async_dependency_sets_it_for_its_request_and_only_that_one():
    """arrive() has nothing to put back: a request is its own task, which is
    its own context. The next request starts with nobody."""
    async def request(door):
        seen_before = acting.who()
        acting.arrive(acting.ONE, door)
        await asyncio.sleep(0)
        return seen_before, acting.who().door

    async def two():
        return await asyncio.gather(asyncio.create_task(request('browser')), asyncio.create_task(request('token')))
    assert asyncio.run(two()) == [(None, 'browser'), (None, 'token')]
    assert acting.who() is None


# ── what a turn does to its scopes does not touch it ──

def test_it_is_not_a_scope():
    """The scope registry is reset at the start of every turn and restored
    around every tool call (a key missing from the snapshot goes back to its
    default). Who is acting must survive both, so it is never registered."""
    import core.api_fastapi  # noqa: F401
    from core.chat import function_manager as fm
    assert all(reg['var'] is not acting._acting for reg in fm.SCOPE_REGISTRY.values())
    assert 'acting' not in fm.SCOPE_REGISTRY
    with acting.as_(acting.ONE, 'browser'):
        fm.reset_scopes()
        assert acting.who().door == 'browser'
        fm.restore_scopes({})
        assert acting.who().door == 'browser'
        assert 'acting' not in fm.snapshot_all_scopes()


# ── threads ──

def test_a_bare_thread_has_nobody():
    seen = []
    _in_thread(threading.Thread(target=lambda: seen.append(acting.who())))
    assert seen == [None]


def test_a_spawned_thread_acts_as_whoever_started_it_and_carries_nothing_else():
    other = contextvars.ContextVar('something_else', default='unset')
    other.set('the parent set this')
    seen = []
    with acting.as_(acting.ONE, 'browser'):
        t = acting.spawn(lambda: seen.append((acting.who(), other.get())), name='a-persons-job')
    assert t.name == 'a-persons-job' and t.daemon is True and not t.is_alive(), "made, not started"
    _in_thread(t)
    assert seen == [(acting.Who(acting.ONE, 'browser'), 'unset')]


def test_spawn_does_not_carry_the_tool_context_or_the_private_flag():
    """No tool context on a thread is what stamps a write as the user's at
    the app (core/audit.py), and the private flag belongs to the turn."""
    import core.api_fastapi  # noqa: F401
    from core.chat import function_manager as fm
    from core import audit
    seen = []
    t1 = fm.tool_context.set({'chat': 'c'})
    t2 = fm.scope_private.set(True)
    try:
        assert audit.actor() == 'ai'
        _in_thread(acting.spawn(lambda: seen.append((audit.actor(), fm.scope_private.get(), acting.person()))))
    finally:
        fm.tool_context.reset(t1)
        fm.scope_private.reset(t2)
    assert seen == [('user', False, acting.ONE)]


def test_who_is_taken_when_spawn_is_called_not_when_the_thread_runs():
    seen = []
    with acting.as_(acting.ONE, 'device'):
        t = acting.spawn(lambda: seen.append(acting.who().door))
    with acting.as_(acting.ONE, 'somewhere-else'):
        _in_thread(t)
    assert seen == ['device']


def test_a_house_thread_has_nobody_whoever_started_it():
    seen = []
    with acting.as_(acting.ONE, 'browser'):
        t = acting.house(lambda a, b=0: seen.append((acting.who(), a, b)), args=(1,), kwargs={'b': 2}, name='a-watcher')
    _in_thread(t)
    assert seen == [(None, 1, 2)] and t.name == 'a-watcher'


def test_spawn_passes_arguments_and_lets_the_thread_be_joined():
    seen = []
    t = acting.spawn(lambda a, b=0: seen.append(a + b), args=(1,), kwargs={'b': 2}, daemon=False)
    assert t.daemon is False
    _in_thread(t)
    assert seen == [3]


def test_timers():
    seen = []
    with acting.as_(acting.ONE, 'browser'):
        mine = acting.spawn_timer(0.01, lambda: seen.append(('mine', acting.who())))
        the_houses = acting.house_timer(0.01, lambda: seen.append(('house', acting.who())))
    assert isinstance(mine, threading.Timer)
    for t in (mine, the_houses):
        t.start()
    for t in (mine, the_houses):
        t.join(5)
    assert sorted(seen, key=lambda s: s[0]) == [('house', None), ('mine', acting.Who(acting.ONE, 'browser'))]
    cancelled = acting.spawn_timer(60, lambda: seen.append('never'))
    cancelled.start()
    cancelled.cancel()
    cancelled.join(5)
    assert 'never' not in seen


def test_a_pooled_worker_keeps_nothing_for_the_next_job():
    """A pool reuses its threads, and a thread keeps its context: a value set
    by one job and never put back is the next job's. carry() and nobody() run
    each job in a context of its own."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        with acting.as_(acting.ONE, 'browser'):
            first = pool.submit(acting.carry(lambda: acting.who())).result(5)
        second = pool.submit(lambda: acting.who()).result(5)
        third = pool.submit(acting.nobody(lambda: acting.who())).result(5)
    assert first == acting.Who(acting.ONE, 'browser')
    assert second is None and third is None


def test_the_hand_offs_that_copy_everything_carry_it_too():
    """core/agents/base.py, core/chat/turn.py and core/chat/inbox.py copy the
    whole context on purpose, and asyncio.to_thread copies it by itself."""
    with acting.as_(acting.ONE, 'browser'):
        ctx = contextvars.copy_context()
        via_to_thread = asyncio.run(asyncio.to_thread(acting.who))
    seen = []
    _in_thread(threading.Thread(target=ctx.run, args=(lambda: seen.append(acting.who()),)))
    assert seen == [acting.Who(acting.ONE, 'browser')] and via_to_thread == acting.Who(acting.ONE, 'browser')
    for name in ('core/agents/base.py', 'core/chat/turn.py', 'core/chat/inbox.py'):
        from core.paths import PROJECT_ROOT
        assert 'contextvars.copy_context()' in (PROJECT_ROOT / name).read_text(encoding='utf-8'), name


# ── the one person is not an id ──

def test_the_one_person_cannot_be_saved():
    """Real ids come with the layout by person. Until then nothing may persist
    this stand-in: a row keyed by it would have to be rewritten later."""
    with pytest.raises(TypeError):
        json.dumps({'owner': acting.ONE})
    with pytest.raises(TypeError):
        pickle.dumps(acting.ONE)
    db = sqlite3.connect(':memory:')
    db.execute('create table t (owner)')
    with pytest.raises(sqlite3.Error):
        db.execute('insert into t values (?)', (acting.ONE,))
    assert not isinstance(acting.ONE, str)
    import copy
    assert copy.deepcopy({'who': acting.Who(acting.ONE, 'x')})['who'].person is acting.ONE, "but it can ride in a copied dict"


def test_every_kind_of_owner_is_the_one_person_today():
    for owner in (acting.session_owner(), acting.token_owner({'name': 't'}), acting.device_owner({'id': 'd'}),
                  acting.task_owner({'id': 1}), acting.room_owner('lobby'), acting.account_owner('email', 'default')):
        assert owner is acting.ONE


# ── the check ──

@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_the_check_notes_a_place_once_and_refuses_nothing(monkeypatch, caplog):
    monkeypatch.setattr(acting, '_missing', {})
    monkeypatch.setattr(acting, '_CHECKING', True)
    def a_door_that_forgot():
        return acting.expect('a turn starting')
    with caplog.at_level('WARNING', logger='core.acting'):
        assert a_door_that_forgot() is False
        assert a_door_that_forgot() is False
    (place, times), = acting.missing().items()
    assert times == 2 and place.startswith('a turn starting <- test_acting.py:test_the_check_notes_a_place_once'), \
        "the place, and how it was reached: one door can be told from another"
    assert len([r for r in caplog.records if 'nobody is acting at a turn starting' in r.getMessage()]) == 1
    with acting.as_(acting.ONE, 'browser'):
        assert acting.expect('a tool running') is True
    assert 'a tool running' not in acting.missing()


def test_a_table_key_is_the_acting_persons():
    """What the process keeps under a name two people can both use is kept
    under key(name) (rung 4: the inbox, live turns, the idle clock, ...)."""
    assert acting.key('default', 'a table (test)') == (acting.ONE, 'default')
    with acting.as_('alice', 'test'):
        assert acting.key('default', 'a table (test)') == ('alice', 'default')
    assert acting.key('default', 'a table (test)') != ('alice', 'default')


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_a_table_key_with_nobody_acting_is_noted_and_is_the_one_persons(monkeypatch):
    """Nothing is refused yet: a house thread that reads a person's table gets
    the one person's entry, as the chat store answers, and its place is on the
    list of doors to name. The day the refusal is switched on this test turns
    over: nobody reads nothing."""
    monkeypatch.setattr(acting, '_missing', {})
    assert acting.key('default', 'a table (test)') == (acting.ONE, 'default')
    assert [k.split(' <- ')[0] for k in acting.missing()] == ['a table (test)']


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_the_check_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(acting, '_missing', {})
    monkeypatch.setattr(acting, '_CHECKING', False)
    assert acting.expect('a turn starting') is False
    assert acting.missing() == {}


# ── the three places every turn and tool passes ──

@pytest.mark.nobody_acting
@pytest.mark.parametrize('file, call', [
    ('core/chat/chat.py', "acting.expect('a turn starting (begin_stream)')"),
    ('core/continuity/execution_context.py', "acting.expect('a task or agent turn starting (ExecutionContext)')"),
    ('core/chat/function_manager.py', "acting.expect('a tool call (execute_function)')"),
])
def test_the_check_sits_where_every_turn_and_tool_passes(file, call):
    from core.paths import PROJECT_ROOT
    assert call in (PROJECT_ROOT / file).read_text(encoding='utf-8')


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_a_tool_call_with_nobody_acting_is_noted_and_still_runs(monkeypatch):
    import types
    import core.api_fastapi  # noqa: F401
    from core.chat.function_manager import FunctionManager
    monkeypatch.setattr(acting, '_missing', {})
    monkeypatch.setattr(acting, '_CHECKING', True)
    ran = []
    fm = types.SimpleNamespace(_execute_function=lambda *a, **k: ran.append(a[0]) or 'done')
    assert FunctionManager.execute_function(fm, 'a_tool', {}) == 'done'
    assert ran == ['a_tool'] and [k.split(' <- ')[0] for k in acting.missing()] == ['a tool call (execute_function)']
    with acting.as_(acting.ONE, 'browser'):
        FunctionManager.execute_function(fm, 'a_tool', {})
    assert sum(acting.missing().values()) == 1, "with somebody acting nothing is noted"


# ── doors ── each starts with nobody, goes in, and looks at who is inside

@pytest.mark.nobody_acting
def test_the_task_door(monkeypatch):
    """Every way a task runs goes through ContinuityExecutor.run. A plugin
    task and a device task leave by early returns: they are inside too."""
    import core.api_fastapi  # noqa: F401
    from core.continuity.executor import ContinuityExecutor
    seen = []
    ex = ContinuityExecutor.__new__(ContinuityExecutor)
    monkeypatch.setattr(ex, '_run_plugin_task', lambda task, *a: seen.append(('plugin', acting.who())) or {'success': True},
                        raising=False)
    monkeypatch.setattr(ex, '_run_device_task', lambda task, *a: seen.append(('device', acting.who())) or {'success': True},
                        raising=False)
    ex.run({'name': 'a', 'source': 'plugin:clock'})
    ex.run({'name': 'b', 'device_action': {'do': 'x'}})
    assert seen == [('plugin', acting.Who(acting.ONE, 'task')), ('device', acting.Who(acting.ONE, 'task'))]
    assert acting.who() is None, "and the thread is handed back as it was"


@pytest.mark.nobody_acting
def test_a_task_run_from_a_request_acts_as_the_tasks_owner(monkeypatch):
    """The Run button executes the task on the request's own thread."""
    import core.api_fastapi  # noqa: F401
    from core.continuity.executor import ContinuityExecutor
    seen = []
    ex = ContinuityExecutor.__new__(ContinuityExecutor)
    monkeypatch.setattr(ex, '_run', lambda *a: seen.append(acting.who().door) or {}, raising=False)
    with acting.as_(acting.ONE, 'browser'):
        ex.run({'name': 'a'})
        assert acting.who().door == 'browser'
    assert seen == ['task']


HASH = '$2b$12$' + 'A' * 22 + 'x' * 31


def _inside(coro_fn):
    """Run an async door the way a request does (its own task) and report who
    was acting INSIDE it, after the door."""
    async def go():
        result = await coro_fn()
        return result, acting.who()
    return asyncio.run(go())


def _request(session=None, headers=None, path='/api/status'):
    import types
    return types.SimpleNamespace(session=session or {}, headers=headers or {}, state=types.SimpleNamespace(),
                                 url=types.SimpleNamespace(path=path), query_params={}, path_params={},
                                 client=types.SimpleNamespace(host='10.0.0.9'), method='GET')


@pytest.fixture
def login(monkeypatch):
    import core.setup as setup
    from core.api_tokens import api_tokens
    monkeypatch.setattr(setup, 'get_password_hash', lambda: HASH)
    monkeypatch.setattr(setup, 'is_setup_complete', lambda: True)
    tokens = {'plain-token': {'name': 't'}, 'persona-key': {'name': 'p', 'persona': 'claude'}}
    monkeypatch.setattr(api_tokens, 'verify', lambda c: tokens.get(c))


@pytest.mark.nobody_acting
def test_the_browser_door(login):
    import core.auth as auth
    req = _request(session={'logged_in': True, 'pw': HASH[:29]})
    ok, who = _inside(lambda: auth.require_login(req))
    assert ok is True and who == acting.Who(acting.ONE, 'browser')
    assert req.state.acting == who, "and it is left on the request for a plugin's handler to read"
    assert acting.who() is None, "one request's person is not the next one's"


@pytest.mark.nobody_acting
def test_the_door_reaches_the_work_through_a_real_app(login, monkeypatch):
    """Not the dependency called by hand: a request through FastAPI itself.
    The login dependency is async, so it runs in the request's own task, and
    everything the request then does sees the person: an async handler, a sync
    one (a worker thread), and a streamed body read after the handler returned.
    A sync dependency would set it on a worker thread's COPY and reach nothing
    (the hunt of 2026-12-02 ran both). This pins it against a framework change."""
    import inspect
    from fastapi import Depends, FastAPI
    from fastapi.responses import StreamingResponse
    from fastapi.testclient import TestClient
    import core.auth as auth
    assert inspect.iscoroutinefunction(auth.require_login) and inspect.iscoroutinefunction(auth.require_browser)
    monkeypatch.setattr(auth, 'check_endpoint_rate', lambda *a, **k: None, raising=False)
    from starlette.middleware.sessions import SessionMiddleware
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key='a-test-secret')

    def door():
        w = acting.who()
        return w.door if w else None

    @app.get('/api/a', dependencies=[Depends(auth.require_login)])
    async def a():
        return {'door': door()}

    @app.get('/s', dependencies=[Depends(auth.require_login)])
    def sync():
        return {'door': door()}

    @app.get('/stream', dependencies=[Depends(auth.require_login)])
    async def stream():
        def body():
            yield door() or 'nobody'
        return StreamingResponse(body())

    @app.get('/open')
    async def open_route():
        return {'door': door()}
    client = TestClient(app)
    key = {'Authorization': 'Bearer plain-token'}
    # a token reaches a route only when the route has a permission class (core/token_perms.py):
    # these three are this test's own, so they are given one here
    from core import token_perms
    monkeypatch.setattr(token_perms, '_routes', {**token_perms._table(), 'GET /api/a': 'read', 'GET /s': 'read', 'GET /stream': 'read'})
    assert client.get('/api/a', headers=key).json() == {'door': 'token'}
    assert client.get('/s', headers=key).json() == {'door': 'token'}
    assert client.get('/stream', headers=key).text == 'token'
    assert client.get('/open').json() == {'door': None}, "a route with no door, right after one with: nothing is left over"
    assert client.get('/api/a', headers={'Authorization': 'Bearer made-up'}).status_code == 401


@pytest.mark.nobody_acting
def test_the_token_door_and_the_persona_key_at_the_mcp_door(login):
    import core.auth as auth
    _, who = _inside(lambda: auth.require_login(_request(headers={'Authorization': 'Bearer plain-token'})))
    assert who == acting.Who(acting.ONE, 'token')
    _, who = _inside(lambda: auth.require_login(_request(headers={'Authorization': 'Bearer persona-key'}, path='/mcp')))
    assert who == acting.Who(acting.ONE, 'mcp')


@pytest.mark.nobody_acting
@pytest.mark.parametrize('req', [
    dict(),                                                                  # nothing at all
    dict(session={'logged_in': True, 'pw': 'a-cookie-from-before-the-password-changed'}),
    dict(headers={'Authorization': 'Bearer made-up'}),
    dict(headers={'Authorization': 'Bearer persona-key'}),                   # a persona key anywhere but /mcp
])
def test_a_caller_who_is_not_proven_names_nobody(login, req):
    """Set at the proof, never before it."""
    import core.auth as auth
    from fastapi import HTTPException

    async def door():
        try:
            await auth.require_login(_request(**req))
        except HTTPException as e:
            return e.status_code
    status, who = _inside(door)
    assert status == 401 and who is None


@pytest.mark.nobody_acting
def test_the_socket_door(login):
    import types
    import core.auth as auth
    ws = types.SimpleNamespace(session={'logged_in': True, 'pw': HASH[:29]}, state=types.SimpleNamespace(),
                               headers={'origin': 'https://box:8073', 'host': 'box:8073'})
    ok, who = _inside(lambda: auth.require_login_ws(ws))
    assert ok is True and who == acting.Who(acting.ONE, 'browser')


@pytest.mark.nobody_acting
def test_the_device_door(monkeypatch):
    import types
    import core.api_fastapi  # noqa: F401
    from core.routes import devices as dr
    from core.devices import voice, health
    monkeypatch.setattr(dr, '_engine', lambda: types.SimpleNamespace(refusal=lambda: '', learned=lambda *a: None))
    monkeypatch.setattr(dr, 'check_endpoint_rate', lambda *a, **k: None)
    monkeypatch.setattr(voice, 'key_ok', lambda device_id, key: key == 'the-device-key')
    monkeypatch.setattr(health, 'seen', lambda device_id: None)
    req = _request(headers={'authorization': 'Bearer the-device-key'})
    key, who = _inside(lambda: dr._device_key('Kitchen', req, 'voice'))
    assert key == 'the-device-key' and who == acting.Who(acting.ONE, 'device')

    from fastapi import HTTPException

    async def wrong():
        try:
            await dr._device_key('Kitchen', _request(headers={'authorization': 'Bearer nope'}), 'voice')
        except HTTPException as e:
            return e.status_code
    assert _inside(wrong) == (401, None)


@pytest.mark.nobody_acting
def test_a_plugin_route_reached_with_the_plugins_own_key(monkeypatch):
    import types
    import core.api_fastapi  # noqa: F401
    from core.routes import plugins as pr
    import core.plugin_loader as pl
    import core.auth as auth
    seen = []
    fake = types.SimpleNamespace(get_route_handler=lambda n, m, p: (lambda **kw: seen.append((acting.who(), kw['request'].state.acting)) or {'ok': True}, {}, {}),
                                 get_plugin_settings=lambda n: {}, get_credentials=lambda: None)
    monkeypatch.setattr(pl, 'plugin_loader', fake)
    monkeypatch.setattr(pr, '_check_plugin_bearer', lambda name, request: True)
    monkeypatch.setattr(auth, 'check_endpoint_rate', lambda *a, **k: None)
    req = _request(headers={'Authorization': 'Bearer the-plugins-key'})

    async def _json():
        return {}
    req.json = _json
    out, who = _inside(lambda: pr.plugin_route_dispatch('p', 'x', req))
    assert out == {'ok': True} and who == acting.Who(acting.ONE, 'plugin-key')
    assert seen == [(who, who)], "a sync handler runs on a worker thread and still sees them"


@pytest.mark.nobody_acting
def test_a_devices_own_socket(monkeypatch):
    """A plugin socket whose door is `device`: no login, the device proves
    itself, and the handler runs as the device's owner."""
    import types
    import core.api_fastapi  # noqa: F401
    from core.routes import plugins as pr
    import core.plugin_loader as pl
    from core.devices import door
    seen = []

    async def handler(ws, settings=None, device=None):
        seen.append((acting.who(), device, ws.state.acting))
    fake = types.SimpleNamespace(get_socket_door=lambda n, p: 'device', get_socket=lambda n, p: (handler, 'device'),
                                 get_plugin_settings=lambda n: {}, socket_opened=lambda *a: True, socket_closed=lambda *a: None)
    monkeypatch.setattr(pl, 'plugin_loader', fake)
    monkeypatch.setattr(door, 'prove', lambda plugin, path, offered, ip: ('kitchen', 'key-id') if door.NAME in offered else None)
    monkeypatch.setattr(door, 'still', lambda *a: False)

    def socket(offered):
        closed = []

        async def accept(subprotocol=None):
            pass

        async def close(code=1000, reason=''):
            closed.append(code)
        ws = types.SimpleNamespace(scope={'subprotocols': offered}, state=types.SimpleNamespace(), headers={},
                                   client=types.SimpleNamespace(host='10.0.0.9'), accept=accept, close=close)
        return ws, closed
    ws, closed = socket([door.NAME])
    _, who = _inside(lambda: pr.plugin_socket(ws, 'p', 'x'))
    assert who == acting.Who(acting.ONE, 'device')
    assert seen == [(who, 'kitchen', who)]
    ws, closed = socket([])                                 # proves nothing: closed, and nobody named
    _, who = _inside(lambda: pr.plugin_socket(ws, 'p', 'x'))
    assert who is None and closed == [4401] and len(seen) == 1


# ── doors with no request: a house thread brings the work, the owner is named here ──

@pytest.mark.nobody_acting
def test_a_devices_turn_acts_as_the_devices_owner(monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.devices import voice
    seen = []
    monkeypatch.setattr(voice, '_turn_as_owner', lambda row, chat, heard, *a: seen.append((acting.who(), row['id'], heard)))
    voice._turn({'id': 'kitchen'}, 'default', 'hello')
    with acting.as_(acting.ONE, 'browser'):            # whoever is acting on the thread that brought it, the row decides
        voice._turn({'id': 'kitchen'}, 'default', 'again')
    assert seen == [(acting.Who(acting.ONE, 'device'), 'kitchen', 'hello'), (acting.Who(acting.ONE, 'device'), 'kitchen', 'again')]
    assert acting.who() is None


@pytest.mark.nobody_acting
def test_the_wake_word_acts_as_the_microphones_owner_and_a_request_keeps_its_own(monkeypatch):
    from sapphire import VoiceChatSystem
    seen = []
    monkeypatch.setattr(VoiceChatSystem, '_process_llm_query', lambda self, q, *a: seen.append(acting.who().door) or 'ok')
    system = VoiceChatSystem.__new__(VoiceChatSystem)
    assert system.process_llm_query('what time is it') == 'ok'          # the listen thread: nobody was acting
    with acting.as_(acting.ONE, 'token'):                               # REST /api/chat reaches the same function
        system.process_llm_query('what time is it')
    assert seen == ['voice', 'token'] and acting.who() is None


@pytest.mark.nobody_acting
def test_a_spoken_turn_in_voice_mode(monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.conversation.driver import ConversationDriver
    seen = []
    monkeypatch.setattr(ConversationDriver, '_run_turn_as_owner', lambda self, pcm: seen.append(acting.who()))
    driver = ConversationDriver.__new__(ConversationDriver)
    driver._chat_name = 'the-call'
    driver.person = 'whoever-the-line-was-opened-for'     # kept from where the session was made (rung 4-5c)
    driver._run_turn(b'pcm')
    with acting.as_(acting.ONE, 'browser'):             # the browser source's thread carries whoever started it
        driver._run_turn(b'pcm')
    assert seen == [acting.Who('whoever-the-line-was-opened-for', 'voice'), acting.Who(acting.ONE, 'browser')]
    assert acting.who() is None


@pytest.mark.nobody_acting
def test_a_browsers_voice_session_runs_as_the_person_who_started_it(monkeypatch):
    import core.api_fastapi  # noqa: F401
    import types
    from core.conversation.browser_source import BrowserConversationSource
    seen, done = [], threading.Event()
    monkeypatch.setattr(BrowserConversationSource, '_loop', lambda self: (seen.append(acting.who()), done.set()))
    src = BrowserConversationSource.__new__(BrowserConversationSource)
    src._stop_flag, src._playback_done, src._running = threading.Event(), threading.Event(), False
    src.gate = src.driver = types.SimpleNamespace(reset=lambda: None)
    with acting.as_(acting.ONE, 'browser'):
        src.start()
    assert done.wait(5) and seen == [acting.Who(acting.ONE, 'browser')]


@pytest.mark.nobody_acting
def test_her_unprompted_turn_acts_as_whoever_armed_it(monkeypatch):
    """The record keeps its person from the arming (rung 4-5): the organ's own
    thread, where nobody is acting, fires the turn as them."""
    import core.api_fastapi  # noqa: F401
    from core import cadence
    seen = []
    monkeypatch.setattr(cadence, '_records', {})
    monkeypatch.setattr(cadence, '_fire_as_owner', lambda rec: seen.append((acting.who(), rec['chat'])))
    with acting.as_(acting.ONE, 'browser'):
        cadence.arm('default')
        rec = cadence._rec('default')
    cadence._fire(rec)
    assert seen == [(acting.Who(acting.ONE, 'cadence'), 'default')] and acting.who() is None


@pytest.mark.nobody_acting
def test_a_rooms_loop_acts_as_the_rooms_owner(monkeypatch):
    import types
    import core.api_fastapi  # noqa: F401
    from core import rooms
    seen = []
    monkeypatch.setattr(rooms, '_loop_as_owner', lambda rt: seen.append((acting.who(), rt.chat)))
    rooms._loop(types.SimpleNamespace(chat='the-lobby'))
    assert seen == [(acting.Who(acting.ONE, 'room'), 'the-lobby')] and acting.who() is None


@pytest.mark.nobody_acting
def test_an_agent_acts_as_its_chats_owner_whoever_started_or_woke_it():
    """Revived by a report on a house thread (nobody), started from a browser
    turn, woken by a token's: the same answer, the owner of the chat on its
    row. The copied context brings the event data, not the person."""
    import core.api_fastapi  # noqa: F401
    from core.agents.base import Agent

    class _Stop(Exception):
        pass
    seen = []

    class _Engine:
        def install_carrier(self, agent):
            seen.append(acting.who())
            raise _Stop()
    agent = Agent.__new__(Agent)
    agent.chat, agent._engine = 'default', _Engine()
    for start in (None, acting.Who(acting.ONE, 'browser')):
        def run():
            if start:
                acting.arrive(*start)
            try:
                agent._run_wrapper()
            except _Stop:
                pass
        _in_thread(threading.Thread(target=run))
    assert seen == [acting.Who(acting.ONE, 'agent'), acting.Who(acting.ONE, 'agent')]


@pytest.mark.nobody_acting
def test_unless_someone_leaves_a_proven_person_alone():
    with acting.unless_someone(acting.ONE, 'voice'):
        assert acting.who().door == 'voice'
    assert acting.who() is None
    with acting.as_(acting.ONE, 'browser'):
        with acting.unless_someone(acting.ONE, 'voice'):
            assert acting.who().door == 'browser'
        assert acting.who().door == 'browser'


# ── the tree-wide rule: a thread is started through spawn() or house() ──

# Bare starts that STAY, each for a stated reason. Nothing else is left: a new
# bare thread or timer anywhere in core, functions/ or a shipped plugin fails.
BARE_FOR_GOOD = {
    'core/agents/base.py': 1,          # copies the WHOLE context on purpose: an agent keeps its turn's reply routing
    'core/chat/turn.py': 1,            # the same: one Context for the whole turn
    'core/chat/llm_providers/call.py': 1,   # the same: the pump reads the model's stream with the turn's whole Context
    'core/tts/tts_server.py': 4,       # a child process: nobody is ever acting in it
    'core/hf_fetch_worker.py': 1,      # a child process
    'core/stt/whisper_worker.py': 1,   # a child process
    'core/plugins/avatar/render_server.py': 1,                         # its own service process
    'core/plugins/blender/blender_addon/sapphire_link.py': 1,          # runs inside Blender
    'core/plugins/wakeword-maker/wakeword_maker/sampler.py': 1,        # a child process
    'core/plugins/wakeword-maker/wakeword_maker/synth.py': 1,          # a child process
    'core/plugins/wakeword-maker/wakeword_maker/train_oww.py': 1,      # a child process
    # imported by the maker's child process too (its cli.py), which has no
    # `core` on its path; the one thread it starts here only relays progress
    'core/plugins/wakeword-maker/wakeword_maker/jobs.py': 1,
    'core/plugins/robotics/nav/bridge.py': 1,                          # a child process in the plugin's own environment (ROS): no `core` on its path
}
BARE_STILL = {}                        # not converted yet: empty since the shipped plugins were done


def _python_files():
    from core.paths import PROJECT_ROOT as root
    files = [root / 'sapphire.py', root / 'main.py'] + sorted((root / 'core').rglob('*.py')) + sorted((root / 'functions').rglob('*.py'))
    for py in files:
        rel = py.relative_to(root).as_posix()
        if '/tests/' in rel or '/__pycache__/' in rel or rel == 'core/acting.py':
            continue
        try:
            yield rel, ast.parse(py.read_text(encoding='utf-8'))
        except SyntaxError:
            continue


def _count_bare(tree):
    """Thread and Timer starts in one file, however they are spelled: through
    the module under any name, imported by name under any alias, a subclass of
    either, and the low-level _thread call."""
    modules, names = {'threading', '_t', '_threading'}, {'Thread', 'Timer'}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == 'threading'}
        elif isinstance(node, ast.ImportFrom) and node.module == 'threading':
            names |= {a.asname or a.name for a in node.names if a.name in ('Thread', 'Timer')}

    def is_thread(expr):
        if isinstance(expr, ast.Name):
            return expr.id in names
        return (isinstance(expr, ast.Attribute) and expr.attr in ('Thread', 'Timer')
                and isinstance(expr.value, ast.Name) and expr.value.id in modules)
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (is_thread(node.func) or ast.unparse(node.func).endswith('start_new_thread')):
            n += 1
        elif isinstance(node, ast.ClassDef) and any(is_thread(base) for base in node.bases):
            n += 1
    return n


def _bare_starts():
    return {rel: n for rel, tree in _python_files() if (n := _count_bare(tree))}


@pytest.mark.parametrize('code', [
    "import threading\nthreading.Thread(target=f).start()",
    "import threading as th\nth.Timer(1, f).start()",
    "from threading import Thread\nThread(target=f)",
    "from threading import Thread as T\nT(target=f)",
    "import threading\nclass Worker(threading.Thread):\n    pass",
    "import _thread\n_thread.start_new_thread(f, ())",
    "def g():\n    import threading as _t\n    _t.Thread(target=f)",
])
def test_the_rule_sees_a_bare_start_however_it_is_spelled(code):
    assert _count_bare(ast.parse(code)) == 1


def test_the_rule_does_not_count_the_named_starts():
    assert _count_bare(ast.parse("from core import acting\nacting.spawn(target=f)\nacting.house_timer(1, f)")) == 0


def test_no_bare_thread_or_timer_outside_the_lists():
    """A bare thread starts with nobody acting, and nothing says whether that
    was meant. spawn() carries the person; house() says "nobody, on purpose"."""
    found = _bare_starts()
    allowed = {**BARE_FOR_GOOD, **BARE_STILL}
    new = {f: n for f, n in found.items() if n > allowed.get(f, 0)}
    assert not new, f"start it with core.acting.spawn() (a person's work) or house() (the house's): {new}"
    stale = {f: (n, found.get(f, 0)) for f, n in allowed.items() if found.get(f, 0) < n}
    assert not stale, f"the list is out of date, lower or remove (listed, now): {stale}"


# ── pools ──
# A pooled worker and loop.run_in_executor copy NO context: the job runs with
# nobody acting, and nothing says whether that was meant (asyncio.to_thread and
# a FastAPI worker thread DO copy it). Every place that makes a pool or hands
# work to one is listed here with whose work it is. A person's job is wrapped
# in acting.carry(). A new entry fails until someone has looked at it.
POOLS = {
    'core/devices/engine.py': 1,                # the house: device status probes
    'core/devices/presence.py': 1,              # the house: presence tending
    'core/net_check.py': 2,                     # the house: reachability probes, no person's data
    'core/process_manager.py': 1,               # the house: starting child processes
    'core/tts/stream_pump.py': 1,               # a person's reply speech: each job is wrapped in acting.carry()
    'core/wakeword/wake_detector.py': 2,        # the wake word: its callback names the microphone's owner (sapphire.py)
    'functions/web.py': 1,                      # page fetches inside one tool call; they touch no store
    'core/plugins/browser/screen.py': 1,        # the house: removing a temp folder
    'core/plugins/claude-code/agent_kind.py': 2,  # the fork question is carry()'d; the other only waits on a queue
    'core/plugins/discord/hooks_out.py': 1,     # the house: add-on hook handlers
    'core/plugins/discord/voice/voice_workers.py': 1,   # utterances: the conversation driver names the owner
}


def _pool_sites():
    found = {}
    for rel, tree in _python_files():
        n = sum(1 for node in ast.walk(tree) if isinstance(node, ast.Call)
                and ast.unparse(node.func).split('.')[-1] in ('ThreadPoolExecutor', 'run_in_executor'))
        if n:
            found[rel] = n
    return found


def test_every_pool_and_executor_hand_off_has_been_looked_at():
    found = _pool_sites()
    new = {f: n for f, n in found.items() if n > POOLS.get(f, 0)}
    assert not new, ("a pool worker has no context: wrap a person's job in core.acting.carry(), "
                     f"then list the file in POOLS with whose work it is: {new}")
    stale = {f: (n, found.get(f, 0)) for f, n in POOLS.items() if found.get(f, 0) < n}
    assert not stale, f"the list is out of date, lower or remove (listed, now): {stale}"


def test_every_start_names_one_or_the_other():
    """Nothing is left to guess: every start is spawn, house, or on the short
    list above with its reason."""
    assert _bare_starts() == BARE_FOR_GOOD and BARE_STILL == {}


# ── rule 1, the refusal: built, and off (v3 rung 4-11b) ──────────────────────

@pytest.fixture
def refused(monkeypatch):
    """The install refuses work that names nobody; the notices it leaves."""
    import core.notify as notify
    told = []
    monkeypatch.setattr(acting, '_missing', {})
    monkeypatch.setattr(acting, '_told', {})
    assert acting.refusing()                    # every test runs with the rule on (conftest); never patched here
    monkeypatch.setattr(notify, 'notify', lambda title, **kw: told.append((title, kw)))
    return told


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_it_is_off_until_someone_switches_it_on_and_a_restart_is_off_again():
    import subprocess
    import sys
    fresh = subprocess.run([sys.executable, '-c', 'from core import acting; print(acting.refusing())'],
                           capture_output=True, text=True, cwd=str(__import__('core.paths').paths.PROJECT_ROOT))
    assert fresh.stdout.strip() == 'False'                              # what every process starts with
    assert acting.expect('a turn starting') is False                    # noted, nothing refused
    src = (__import__('pathlib').Path(acting.__file__)).read_text(encoding='utf-8')
    assert 'settings' not in src.split('def refuse(')[1].split('def _say_refused')[0], \
        "the switch is this process's: a saved one could refuse a boot step nobody had named"


@pytest.mark.nobody_acting
def test_switched_on_a_place_reached_by_nobody_refuses_and_leaves_one_notice(refused):
    with pytest.raises(acting.NobodyActing) as e:
        acting.expect('a tool call (execute_function)')
    assert 'nobody acting' in str(e.value) and 'Nothing was done' in str(e.value)
    with pytest.raises(acting.NobodyActing):
        acting.expect('a tool call (execute_function)')
    (title, kw), = refused                                              # the second refusal by that door writes no second row
    assert kw['key'].startswith('nobody-acting:a tool call (execute_function) <- ') and kw['level'] == 'warning'
    assert 'a tool call (execute_function) <- ' in kw['body'] and 'owner' not in kw
    assert sum(acting.missing().values()) == 2                          # and both are counted
    with pytest.raises(acting.NobodyActing):
        acting.expect('the chat store (llm_chat.session_manager)')
    assert len(refused) == 2                                            # another place: its own row

    def another_door():
        return acting.expect('a tool call (execute_function)')
    with pytest.raises(acting.NobodyActing):
        another_door()
    assert len(refused) == 3                                            # the same place by another door: said, not hidden behind the first
    for k in list(acting._told):
        acting._told[k] -= acting.TELL_S + 1                            # ten minutes on, still being refused
    with pytest.raises(acting.NobodyActing):
        acting.expect('the chat store (llm_chat.session_manager)')
    assert len(refused) == 4                                            # said again: a dismissed row is not the end of it
    acting.refuse(True)
    assert acting._told == {}                                           # and a new window starts clean
    acting.refuse(False)
    assert acting.expect('a tool call (execute_function)') is False     # off again: noted, and it carries on


def test_with_somebody_acting_nothing_is_refused(refused):
    assert acting.expect('a tool call (execute_function)') is True
    assert refused == [] and acting.missing() == {}


@pytest.mark.nobody_acting
def test_a_place_can_refuse_in_the_words_its_callers_already_handle(refused):
    from core.chat import inbox
    with pytest.raises(inbox.InboxRefused) as e:
        inbox.put('default', inbox.Item(text='a report nobody sent'))
    assert 'nobody acting' in str(e.value)
    assert [kw['key'].split(' <- ')[0] for _, kw in refused] == ['nobody-acting:a turn queued (inbox.put)']


@pytest.mark.nobody_acting
def test_a_notice_that_cannot_be_left_never_hides_the_refusal(refused, monkeypatch):
    import core.notify as notify
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: 1 / 0)
    with pytest.raises(acting.NobodyActing):
        acting.expect('a turn starting (begin_stream)')
    assert acting._told == {}                                           # not said: the next refusal tries again


def test_a_refusal_is_not_read_as_there_is_no_store():
    """The library reads RuntimeError as "no palace beside this library" and
    then numbers a document by itself. A refusal must never look like that."""
    assert not issubclass(acting.NobodyActing, RuntimeError)


@pytest.mark.nobody_acting
def test_speech_asked_for_by_nobody_is_refused_not_waved_through(refused, monkeypatch):
    """The hunt before the commit: the voice gate asked the chat store whose
    chat it was, read ANY failure as "no system yet", and said proceed: a
    refusal became "speak it anyway", on a cloud voice too."""
    import types
    import core.api_fastapi as api
    from core import voice_privacy
    from core.chat.chat import LLMChat
    llm = LLMChat.__new__(LLMChat)
    llm._session_manager = types.SimpleNamespace(get_chat_settings=lambda: {})
    monkeypatch.setattr(api, 'get_system', lambda: types.SimpleNamespace(llm_chat=llm))
    assert 'nobody acting' in voice_privacy.tts_gate_reason(None)
    monkeypatch.setattr(api, 'get_system', lambda: 1 / 0)               # no system yet (boot): as before, not muted
    assert voice_privacy.tts_gate_reason(None) == ''


@pytest.mark.nobody_acting
def test_switched_on_a_persons_data_is_not_handed_to_nobody(refused, monkeypatch):
    """The stores: with nobody acting they answered the one store there is.
    Refusing, they answer nobody: the chat store, the documents, the keys."""
    import core.api_fastapi  # noqa: F401
    from core.chat.chat import LLMChat
    from core import knowledge_db
    from core.credentials_manager import of
    llm = LLMChat.__new__(LLMChat)
    llm._session_manager = object()
    with pytest.raises(acting.NobodyActing):
        llm.session_manager
    with pytest.raises(acting.NobodyActing):
        knowledge_db.path()
    with pytest.raises(acting.NobodyActing):
        of()
    with acting.as_(acting.ONE, 'boot'):
        assert llm.session_manager is llm._session_manager


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_the_switch_and_the_list_are_served(monkeypatch):
    import asyncio
    import core.api_fastapi  # noqa: F401
    from core.routes import system as routes
    monkeypatch.setattr(acting, '_missing', {'a place <- a caller': 3})
    assert asyncio.run(routes.acting_state()) == {'refusing': False, 'places': {'a place <- a caller': 3}}

    class Req:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    assert asyncio.run(routes.acting_refuse(Req({'refusing': True})))['refusing'] is True and acting.refusing()
    assert asyncio.run(routes.acting_refuse(Req({'refusing': False})))['refusing'] is False
    class NotJson:
        async def json(self):
            raise ValueError('not json')
    with pytest.raises(Exception) as e:
        asyncio.run(routes.acting_refuse(NotJson()))
    assert getattr(e.value, 'status_code', None) == 422
    for bad in ({'refusing': 'yes'}, {}, ['x']):
        with pytest.raises(Exception) as e:
            asyncio.run(routes.acting_refuse(Req(bad)))
        assert getattr(e.value, 'status_code', None) == 422


# ── the suite itself holds the code to rule 1 (v3 rung 4-11c) ────────────────

def test_every_test_runs_with_the_rule_on():
    """conftest.py `_somebody_is_acting`: whatever a test starts that reaches a
    turn, a tool or a person's data with nobody acting is refused, so a new
    house loop that forgets to name its person fails here."""
    assert acting.refusing() and acting.person() is acting.ONE
    with pytest.raises(acting.NobodyActing):
        acting.nobody(acting.expect)('the chat store (llm_chat.session_manager)')


@pytest.mark.noting_only
def test_a_test_of_what_ships_today_asks_for_the_noting_only(monkeypatch):
    monkeypatch.setattr(acting, '_missing', {})
    assert not acting.refusing()
    assert acting.nobody(acting.expect)('the chat store (llm_chat.session_manager)') is False


def test_no_test_patches_the_switch_itself():
    """A monkeypatch of `_REFUSING` is undone AFTER the root fixture has put
    the switch back, and left the refusal on between tests (2026-12-08: 800
    palace tests errored at teardown). Tests ask with a marker, never a patch."""
    import re
    from core.paths import PROJECT_ROOT
    bad = []
    for base in (PROJECT_ROOT / 'tests', PROJECT_ROOT / 'core' / 'plugins'):
        for f in base.rglob('test_*.py'):
            if re.search(r"setattr\(\s*acting\s*,\s*['\"]_REFUSING['\"]", f.read_text(encoding='utf-8', errors='replace')):
                bad.append(str(f.relative_to(PROJECT_ROOT)))
    assert bad == [], f"mark the test `noting_only` instead of patching the switch: {bad}"
