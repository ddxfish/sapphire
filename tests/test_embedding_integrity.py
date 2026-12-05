"""integrity_report and UI swap-confirmation guards (2026-04-19, Phase A).

Covers:
  #5 Settings UI warns before EMBEDDING_PROVIDER swap — integrity endpoint
      provides the counts, save-time confirm blocks the swap if user cancels
"""
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

import _old_rows as old


# ─── integrity_report core function ───────────────────────────────────────
# Over core's own vectors: the chunks of each chat's attached documents
# (core/knowledge_db.py), on every install whatever the memory engine.

@pytest.fixture
def store(tmp_path, monkeypatch):
    """core's knowledge file on tmp."""
    monkeypatch.setattr('core.knowledge_db._db_path', tmp_path / 'know.db')
    return old.tab('notes.txt', scope='__rag__:desk', description='{}')


def _embedder(dim=128, pid='test:alpha'):
    e = MagicMock()
    e.available = True
    e.provider_id = pid
    e.dimension = dim
    base = np.zeros(dim, dtype=np.float32)
    base[0] = 1.0
    e.embed = MagicMock(side_effect=lambda texts, prefix='search_document':
                        np.stack([base.copy() for _ in texts]).astype(np.float32))
    return e


def _active(monkeypatch, fake):
    import core.embeddings as emb
    monkeypatch.setattr(emb, '_embedder', fake)
    monkeypatch.setattr(emb, 'get_embedder', lambda: fake)
    return emb


def test_integrity_report_empty_db(store, monkeypatch):
    emb = _active(monkeypatch, _embedder(dim=128, pid='test:alpha'))
    report = emb.integrity_report()
    assert report['active']['provider'] == 'test:alpha'
    assert report['active']['dim'] == 128
    table = report['tables']['knowledge_entries']
    assert table['total'] == 0 and table['matching_active'] == 0 and table['legacy_unstamped'] == 0
    # A memory engine's own tables are not core's to count: the classic
    # engine's two (`memories`, `people`) left the report with it (v3 rung 3I).
    assert set(report['tables']) <= {'knowledge_entries', 'palace_chunks'}


def test_integrity_report_counts_matching_vectors(store, monkeypatch):
    fake = _embedder(dim=128, pid='test:alpha')
    emb = _active(monkeypatch, fake)
    old.entry(store, 'e1', 0, embedder=fake)
    old.entry(store, 'e2', 1, embedder=fake)
    old.entry(store, 'no vector yet', 2)
    table = emb.integrity_report()['tables']['knowledge_entries']
    assert table['matching_active'] == 2 and table['total'] == 2      # a row with no vector is not a vector to lose


def test_integrity_report_detects_other_stamps(store, monkeypatch):
    """[REGRESSION_GUARD] Rows stamped with a non-active provider must show
    as 'other_stamps', not as matching. This is what powers the swap warning."""
    old.entry(store, 'e1', embedder=_embedder(dim=128, pid='test:provider-A'))
    emb = _active(monkeypatch, _embedder(dim=128, pid='test:provider-B'))
    table = emb.integrity_report()['tables']['knowledge_entries']
    assert table['matching_active'] == 0
    assert table['other_stamps'] == 1


def test_integrity_report_detects_legacy_unstamped(store, monkeypatch):
    """[REGRESSION_GUARD] Rows with NULL provenance (pre-migration data) show
    as legacy_unstamped so the UI can prompt for backfill."""
    from core import knowledge_db as kdb
    with kdb.connection() as conn:
        conn.execute("INSERT INTO knowledge_entries (tab_id, content, embedding) VALUES (?, 'legacy', ?)",
                     (store, np.zeros(128, dtype=np.float32).tobytes()))
        conn.commit()
    emb = _active(monkeypatch, _embedder(dim=128, pid='test:alpha'))
    table = emb.integrity_report()['tables']['knowledge_entries']
    assert table['legacy_unstamped'] == 1
    assert table['matching_active'] == 0


# ─── settings.js pre-save confirm guard ───────────────────────────────────

def test_settings_save_warns_before_embedding_provider_swap():
    """[REGRESSION_GUARD] settings.js saveChanges must invoke the integrity
    endpoint before committing an EMBEDDING_PROVIDER change, and must let
    the user back out via confirm()."""
    # The batch save moved to the HOST, shared/settings-host.js (2026-10-22).
    src = (Path(__file__).parent.parent / 'interfaces/web/static/shared/settings-host.js').read_text()
    # Must fetch the integrity endpoint
    assert "/api/embedding/integrity" in src, \
        "settings-host.js must call /api/embedding/integrity before committing a swap"
    # Must gate on EMBEDDING_PROVIDER
    assert "'EMBEDDING_PROVIDER'" in src
    # Must confirm() and respect cancel
    assert 'confirm(' in src


def test_embedding_tab_shows_integrity_status():
    """[REGRESSION_GUARD] Embedding tab renders a status block so the user
    can see how many vectors are orphaned at any time."""
    src = (Path(__file__).parent.parent / 'interfaces/web/static/views/settings-tabs/embedding.js').read_text()
    assert '#embedding-integrity' in src
    assert "/api/embedding/integrity" in src


# ─── hunt on the 3I cut: what the swap warning can and cannot see ──────────

import sqlite3
import types


def _palace_file(tmp_path, monkeypatch, rows=None, garbage=False):
    """A Mind Palace file where integrity_report looks for one. rows: (provider, dim) per chunk."""
    import core.embeddings as emb
    monkeypatch.setattr(emb, 'paths', types.SimpleNamespace(user=lambda *parts, **k: tmp_path.joinpath(*parts)))
    (tmp_path / 'memory').mkdir(exist_ok=True)
    path = tmp_path / 'memory' / 'mind.db'
    if garbage:
        path.write_bytes(b'this is not a database, ' * 64)
        return path
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE chunks (id INTEGER PRIMARY KEY, embedding BLOB, embedding_provider TEXT, embedding_dim INTEGER)')
    conn.executemany('INSERT INTO chunks (embedding, embedding_provider, embedding_dim) VALUES (?, ?, ?)',
                     [(b'\x00', p, d) for p, d in rows or []])
    conn.commit()
    conn.close()
    return path


def test_the_report_counts_mind_palaces_vectors(store, tmp_path, monkeypatch):
    """Her memory is the store this warning is for, and no test counted it:
    the palace branch could have been deleted with every test still passing."""
    _palace_file(tmp_path, monkeypatch, rows=[('test:alpha', 128), ('test:alpha', 128), (None, None), ('test:other', 128)])
    emb = _active(monkeypatch, _embedder(dim=128, pid='test:alpha'))
    t = emb.integrity_report()['tables']['palace_chunks']
    assert (t['total'], t['matching_active'], t['legacy_unstamped'], t['other_stamps']) == (4, 2, 1, 1)
    assert 'error' not in t


def _swap(new='test:beta', confirmed=False):
    import asyncio
    import core.api_fastapi  # noqa: F401  (a route module imported alone trips a circular import)
    from core.routes.settings import _guard_embedding_swap
    return asyncio.run(_guard_embedding_swap(types.SimpleNamespace(get=lambda key, default=None: 'test:alpha'), new, confirmed))


def test_a_palace_that_will_not_open_is_uncounted_and_the_swap_asks_first(store, tmp_path, monkeypatch):
    from fastapi import HTTPException
    _palace_file(tmp_path, monkeypatch, garbage=True)
    emb = _active(monkeypatch, _embedder(dim=128, pid='test:alpha'))
    t = emb.integrity_report()['tables']['palace_chunks']
    assert t['total'] == 0 and t.get('error'), "unreadable is not empty"
    with pytest.raises(HTTPException) as refused:
        _swap()
    assert refused.value.status_code == 409 and 'palace_chunks could not be counted' in refused.value.detail['message']
    assert _swap(confirmed=True) is None               # the person can still say yes, knowing


def test_a_locked_knowledge_file_is_uncounted_not_zero(store, monkeypatch):
    """"database is locked" is an OperationalError, and every OperationalError
    was read as "the table is not there yet": zero vectors, swap allowed."""
    from contextlib import contextmanager
    from fastapi import HTTPException
    from core import knowledge_db as kdb
    fake = _embedder(dim=128, pid='test:alpha')
    emb = _active(monkeypatch, fake)
    old.entry(store, 'e1', 0, embedder=fake)

    @contextmanager
    def locked():
        raise sqlite3.OperationalError('database is locked')
        yield
    monkeypatch.setattr(kdb, 'connection', locked)
    t = emb.integrity_report()['tables']['knowledge_entries']
    assert t['total'] == 0 and 'locked' in t['error']
    with pytest.raises(HTTPException) as refused:
        _swap()
    assert refused.value.status_code == 409 and 'knowledge_entries could not be counted' in refused.value.detail['message']


def test_a_table_that_is_not_there_yet_is_simply_empty(tmp_path, monkeypatch):
    """The one OperationalError that does mean "nothing to count"."""
    from contextlib import contextmanager
    from core import knowledge_db as kdb
    empty = tmp_path / 'bare.db'
    sqlite3.connect(empty).close()

    @contextmanager
    def bare():
        conn = sqlite3.connect(empty)
        try:
            yield conn
        finally:
            conn.close()
    monkeypatch.setattr(kdb, 'connection', bare)
    emb = _active(monkeypatch, _embedder(dim=128, pid='test:alpha'))
    t = emb.integrity_report()['tables']['knowledge_entries']
    assert t['total'] == 0 and 'error' not in t
