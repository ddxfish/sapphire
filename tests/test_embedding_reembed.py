"""Re-embed pipeline tests (2026-04-19, Phase B).

Covers:
  #11 Background re-embed worker:
      - counts orphaned rows (here: core's own, the chunks of chats' documents)
      - re-stamps under the active provider
      - publishes progress events
      - cancellable
      - refuses concurrent starts
  Route wiring for start / status / cancel.
"""
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

import _old_rows as old


@pytest.fixture
def docs(tmp_path, monkeypatch):
    """core's knowledge file on tmp (the chunks of chats' attached documents:
    core's own vectors on every install), on an install that runs no classic
    memory plugin. Returns add(*texts, embedder=None)."""
    monkeypatch.setattr('core.knowledge_db._db_path', tmp_path / 'know.db')
    monkeypatch.setattr('core.plugin_loader.plugin_loader.classic_memory_on', lambda: False)
    tab = old.tab('notes.txt', scope='__rag__:desk', description='{}')
    n = [0]

    def add(*texts, embedder=None):
        for t in texts:
            old.entry(tab, t, n[0], embedder=embedder)
            n[0] += 1
    return add


def _stamps():
    from core import knowledge_db as kdb
    with kdb.connection() as conn:
        return conn.execute('SELECT embedding_provider, embedding_dim FROM knowledge_entries ORDER BY id').fetchall()


def _embedder(dim=64, pid='test:reembed'):
    e = MagicMock()
    e.available = True
    e.provider_id = pid
    e.dimension = dim
    e.is_far = False            # on this machine: nothing is held back from it
    base = np.zeros(dim, dtype=np.float32)
    base[0] = 1.0
    e.embed = MagicMock(side_effect=lambda texts, prefix='search_document':
                        np.stack([base.copy() for _ in texts]).astype(np.float32))
    return e


def _active(monkeypatch, e):
    import core.embeddings as emb
    monkeypatch.setattr(emb, '_embedder', e)
    monkeypatch.setattr(emb, 'get_embedder', lambda: e)
    return e


def _reset_state():
    """The re-embed module holds module-level state — reset between tests."""
    from core.embeddings import reembed
    reembed._state.running = False
    reembed._state.cancel_requested = False
    reembed._state.thread = None
    reembed._state.total = 0
    reembed._state.done = 0
    reembed._state.current_table = None
    reembed._state.errors = 0
    reembed._state.last_error = None
    reembed._state.started_at = None
    reembed._state.finished_at = None


def _wait_for_done(timeout=5.0):
    from core.embeddings import reembed
    start = time.time()
    while time.time() - start < timeout:
        if not reembed._state.running:
            return True
        time.sleep(0.02)
    return False


# ─── Pipeline behavior ────────────────────────────────────────────────────

def test_reembed_processes_mismatched_rows(docs, monkeypatch):
    """[REGRESSION_GUARD] Rows stamped with a different provider get re-stamped
    under the active provider after re-embed runs."""
    _reset_state()
    docs('m1', 'm2', 'm3', embedder=_embedder(dim=64, pid='test:OLD'))
    assert {r[0] for r in _stamps()} == {'test:OLD'}
    new = _active(monkeypatch, _embedder(dim=64, pid='test:NEW'))

    from core.embeddings.reembed import start_reembed, get_status
    ok, msg = start_reembed()
    assert ok, msg
    assert _wait_for_done(timeout=5), "re-embed worker didn't finish"

    assert all(r[0] == 'test:NEW' for r in _stamps()), f"not all rows re-stamped: {_stamps()}"
    assert get_status()['total'] == 3 and get_status()['done'] == 3
    assert sorted(t for call in new.embed.call_args_list for t in call.args[0]) == ['m1', 'm2', 'm3']


def test_reembed_processes_legacy_unstamped_rows(docs, monkeypatch):
    """[REGRESSION_GUARD] NULL-provenance rows (pre-migration data) get
    stamped on re-embed run."""
    _reset_state()
    docs('legacy 0', 'legacy 1', 'legacy 2')
    from core import knowledge_db as kdb
    with kdb.connection() as conn:
        conn.execute("UPDATE knowledge_entries SET embedding = ?", (np.zeros(64, dtype=np.float32).tobytes(),))
        conn.commit()
    _active(monkeypatch, _embedder(dim=64, pid='test:CURRENT'))

    from core.embeddings.reembed import start_reembed
    ok, _ = start_reembed()
    assert ok
    assert _wait_for_done()

    assert all(r[0] == 'test:CURRENT' and r[1] == 64 for r in _stamps())


def test_reembed_leaves_the_classic_tables_alone_where_classic_does_not_run(docs, monkeypatch):
    """`memories` and `people` are a classic memory plugin's tables. On an
    install that does not run one, the job neither counts nor opens them."""
    import sys
    _reset_state()
    docs('e1', embedder=_embedder(dim=64, pid='test:OLD'))
    for name in ('plugins.memory.tools.memory_tools', 'plugins.memory.tools.knowledge_tools',
                 'plugins.memory.tools', 'plugins.memory'):
        monkeypatch.setitem(sys.modules, name, None)        # an import of it would raise, and the worker would report the crash
    _active(monkeypatch, _embedder(dim=64, pid='test:NEW'))

    from core.embeddings.reembed import start_reembed, get_status, _count_pending
    assert _count_pending(_embedder(dim=64, pid='test:NEW')) == {'memories': 0, 'knowledge_entries': 1, 'people': 0}
    ok, _ = start_reembed()
    assert ok
    assert _wait_for_done()
    status = get_status()
    assert status['errors'] == 0 and not status['last_error'], status
    assert _stamps() == [('test:NEW', 64)]


def test_reembed_noop_when_all_current(docs, monkeypatch):
    """When every row is already stamped with the active provider, re-embed
    runs to completion with total=0 and doesn't call the embedder."""
    _reset_state()
    emb_obj = _active(monkeypatch, _embedder(dim=64, pid='test:ACTIVE'))
    docs('already current', embedder=emb_obj)

    from core.embeddings.reembed import start_reembed, get_status
    emb_obj.embed.reset_mock()
    ok, _ = start_reembed()
    assert ok
    assert _wait_for_done()
    status = get_status()
    assert status['total'] == 0
    # counting uses SQL only: the embedder is never asked
    assert emb_obj.embed.call_count == 0


def test_reembed_refuses_concurrent_start(docs, monkeypatch):
    """[REGRESSION_GUARD] Two clicks must not fire two workers."""
    _reset_state()
    # Slow embedder so the first call is still processing when the second fires
    slow_emb = _embedder(dim=64, pid='test:slow')
    import threading
    release = threading.Event()

    def _slow_embed(texts, prefix='search_document'):
        release.wait(timeout=2)
        return np.stack([np.eye(64, dtype=np.float32)[0] for _ in texts])

    slow_emb.embed = MagicMock(side_effect=_slow_embed)
    docs('pending', embedder=_embedder(dim=64, pid='test:old'))      # a row stamped with the old provider
    _active(monkeypatch, slow_emb)

    from core.embeddings.reembed import start_reembed
    ok1, msg1 = start_reembed()
    ok2, msg2 = start_reembed()
    release.set()
    _wait_for_done(timeout=5)
    assert ok1 is True
    assert ok2 is False, "second start call must be refused while running"
    assert 'already' in msg2.lower()


def test_reembed_publishes_progress_events(docs, monkeypatch, event_bus_capture):
    _reset_state()
    docs(*[f'row {i}' for i in range(5)], embedder=_embedder(dim=64, pid='test:OLD'))
    _active(monkeypatch, _embedder(dim=64, pid='test:NEW'))

    from core.embeddings.reembed import start_reembed
    ok, _ = start_reembed()
    assert ok
    _wait_for_done()

    events = [t for t, _ in event_bus_capture.events if t == 'reembed_progress']
    # At least one start event + one finish event
    assert len(events) >= 2, f"expected progress events, got {events}"


def test_reembed_event_bus_constant_exists():
    from core.event_bus import Events
    assert Events.REEMBED_PROGRESS == 'reembed_progress'


# ─── Module-level plumbing ────────────────────────────────────────────────

def test_reembed_routes_wired():
    """[REGRESSION_GUARD] Start / status / cancel routes all exist."""
    src = (Path(__file__).parent.parent / 'core/routes/knowledge.py').read_text()
    assert '/api/embedding/reembed' in src
    assert '/api/embedding/reembed/status' in src
    assert '/api/embedding/reembed/cancel' in src


def test_frontend_subscribes_to_reembed_progress():
    src = (Path(__file__).parent.parent / 'interfaces/web/static/views/settings-tabs/embedding.js').read_text()
    assert 'REEMBED_PROGRESS' in src
    assert 'wireReembedControls' in src
