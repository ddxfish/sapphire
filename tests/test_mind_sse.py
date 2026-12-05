"""MIND_CHANGED event wiring (2026-04-19).

AIX bug class: AI writes to memory/goal/knowledge/people via a tool, Sapphire
says "done," but the Mind tab stays stale until the user switches tabs or
reloads. User can't tell "tool silently failed" from "tool worked, view
stale." Scout 3 finding.

These tests verify:
  - Events.MIND_CHANGED constant exists
  - core.mind_events.publish_mind_changed validates domain/action, swallows errors
  - Each mutation site publishes MIND_CHANGED with the correct domain/scope/action
"""
import pytest


# ─── publish_mind_changed helper ─────────────────────────────────────────────

def test_mind_changed_event_constant_exists():
    from core.event_bus import Events
    assert hasattr(Events, 'MIND_CHANGED')
    assert Events.MIND_CHANGED == 'mind_changed'


def test_publish_mind_changed_fires_event(event_bus_capture):
    from core.mind_events import publish_mind_changed
    publish_mind_changed('goal', 'default', 'save')
    types = [t for t, _ in event_bus_capture.events]
    assert 'mind_changed' in types
    # Payload shape — `origin` is the requesting tab's X-Session-ID (None from
    # a tool / cron / test: no request in flight), see tests/test_mind_origin.py.
    for t, data in event_bus_capture.events:
        if t == 'mind_changed':
            assert data == {'domain': 'goal', 'scope': 'default', 'action': 'save', 'origin': None}
            break


def test_publish_mind_changed_rejects_unknown_domain(event_bus_capture):
    from core.mind_events import publish_mind_changed
    publish_mind_changed('not-a-domain', 'x', 'save')
    types = [t for t, _ in event_bus_capture.events]
    assert 'mind_changed' not in types


def test_publish_mind_changed_rejects_unknown_action(event_bus_capture):
    from core.mind_events import publish_mind_changed
    publish_mind_changed('goal', 'x', 'bogus-action')
    types = [t for t, _ in event_bus_capture.events]
    assert 'mind_changed' not in types


def test_publish_mind_changed_swallows_publish_failure(monkeypatch):
    """Tool saves must never fail because the publish path errored."""
    from core import mind_events
    import core.event_bus as eb

    def _boom(*a, **k):
        raise RuntimeError("publish broken")

    monkeypatch.setattr(eb, 'publish', _boom)
    # Should not raise
    mind_events.publish_mind_changed('goal', 'default', 'save')


# ─── The memory engine in core announces what it changes (Mind Palace) ──────
# Through the tool entry point, the scope taken from the turn: what a real
# tool call does. Without the event the open Mind page shows stale rows.

def _mind_events(capture, **match):
    """Return mind_changed events whose data matches the given keys."""
    out = []
    for t, data in capture.events:
        if t != 'mind_changed':
            continue
        if all(data.get(k) == v for k, v in match.items()):
            out.append(data)
    return out


@pytest.fixture
def her_scope():
    from core.chat.function_manager import scope_memory
    token = scope_memory.set('personal')
    yield 'personal'
    scope_memory.reset(token)


def _row_id(db, content):
    import sqlite3
    conn = sqlite3.connect(db)
    try:
        return conn.execute('SELECT id FROM chunks WHERE content = ?', (content,)).fetchone()[0]
    finally:
        conn.close()


def test_palace_save_update_and_delete_memory_each_fire_mind_changed(palace_store, her_scope, event_bus_capture):
    pt, _goals, db = palace_store
    out, ok = pt.execute('save_memory', {'content': 'remember this'}, None)
    assert ok, out
    assert _mind_events(event_bus_capture, domain='memory', scope='personal', action='save')
    rid = _row_id(db, 'remember this')
    event_bus_capture.events.clear()
    out, ok = pt.execute('update_memory', {'memory_id': rid, 'content': 'remember that'}, None)
    assert ok, out
    assert _mind_events(event_bus_capture, domain='memory', scope='personal', action='update')
    event_bus_capture.events.clear()
    out, ok = pt.execute('delete_memory', {'memory_id': rid}, None)
    assert ok, out
    assert _mind_events(event_bus_capture, domain='memory', scope='personal', action='delete')


def test_palace_goal_create_update_and_delete_each_fire_mind_changed(palace_store, her_scope, event_bus_capture):
    _pt, goals, db = palace_store
    out, ok = goals.execute('create_goal', {'title': 'learn the rig'}, None)
    assert ok, out
    assert _mind_events(event_bus_capture, domain='goal', scope='personal', action='save')
    gid = _row_id(db, 'learn the rig')
    event_bus_capture.events.clear()
    out, ok = goals.execute('update_goal', {'goal_id': gid, 'progress_note': 'first flight'}, None)
    assert ok, out
    assert _mind_events(event_bus_capture, domain='goal', scope='personal', action='update')
    event_bus_capture.events.clear()
    out, ok = goals.execute('delete_goal', {'goal_id': gid}, None)
    assert ok, out
    assert _mind_events(event_bus_capture, domain='goal', scope='personal', action='delete')


def test_a_refused_palace_call_announces_nothing(palace_store, event_bus_capture):
    """No scope this turn: nothing was changed, so nothing is announced."""
    from core.chat.function_manager import scope_memory
    pt, _goals, _db = palace_store
    token = scope_memory.set(None)
    try:
        assert pt.execute('save_memory', {'content': 'nowhere'}, None)[1] is False
    finally:
        scope_memory.reset(token)
    assert _mind_events(event_bus_capture) == []


# ─── Frontend wiring guard ───────────────────────────────────────────────────

def test_mind_view_subscribes_to_mind_changed():
    """[REGRESSION_GUARD] Mind view must subscribe to MIND_CHANGED over SSE,
    otherwise the server-side publishes above are noise. Source-level check
    so a future refactor that drops the handler is caught in CI.

    The subscription moved from views/mind.js to shared/mind-common.js
    (subscribeMindDomain) when the Mind view was split into dispatch + per-domain
    views — the guarded behavior lives there now."""
    from pathlib import Path
    mind_js = Path(__file__).parent.parent / 'interfaces/web/static/shared/mind-common.js'
    src = mind_js.read_text()
    assert 'MIND_CHANGED' in src, "mind-common.js must reference MIND_CHANGED event"
    assert 'subscribeMindSse' in src or 'onBusEvent' in src, \
        "mind-common.js must subscribe to the event bus for MIND_CHANGED"


def test_mind_changed_listed_on_frontend_event_bus_constants():
    from pathlib import Path
    eb_js = Path(__file__).parent.parent / 'interfaces/web/static/core/event-bus.js'
    src = eb_js.read_text()
    assert 'MIND_CHANGED' in src, "frontend event-bus.js must export MIND_CHANGED"
    assert "'mind_changed'" in src, "frontend must use exact wire name 'mind_changed'"
