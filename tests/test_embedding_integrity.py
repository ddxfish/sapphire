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
    """core's knowledge file on tmp, on an install that does not run a classic
    memory plugin (its two tables then read zero)."""
    monkeypatch.setattr('core.knowledge_db._db_path', tmp_path / 'know.db')
    monkeypatch.setattr('core.plugin_loader.plugin_loader.classic_memory_on', lambda: False)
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
    for t in ('memories', 'knowledge_entries', 'people'):
        assert report['tables'][t]['total'] == 0
        assert report['tables'][t]['matching_active'] == 0
        assert report['tables'][t]['legacy_unstamped'] == 0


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
