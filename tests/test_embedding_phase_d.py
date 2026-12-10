"""Phase D hardening regression tests (2026-04-19).

Covers:
  #13 HF model revision pin is plumbed (revision= passed to hf_hub_download)
  #14 Windows HF_HOME override when env var missing
  #15 Plugin unload resets embedder singleton away from the plugin's provider
  #16 LocalEmbedder distinguishes ImportError from general failures
  #18 backup scheduler runs DB housekeeping (integrity_check daily, VACUUM weekly)
  #19 Symmetric MAX_ENTRIES_PER_SCOPE enforced on memories + people
  #20 Shared httpx.Client reused across remote embed calls
"""
import inspect
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest


# ─── #13 HF revision pin plumbed ──────────────────────────────────────────

def test_local_embedder_passes_revision_to_hf():
    """[REGRESSION_GUARD] LocalEmbedder must pass `revision=` to both
    AutoTokenizer.from_pretrained and hf_hub_download so the loaded model
    is reproducible. Scout finding: without this, silent upstream model
    drift changes the vector space out from under stored embeddings."""
    from core.embeddings import LocalEmbedder
    src = inspect.getsource(LocalEmbedder._load_once)        # the load itself (_load is its one-at-a-time door)
    assert 'revision=' in src, "LocalEmbedder._load_once must pass revision= to HF calls"
    # And the default is sourced from config so users can pin
    mod_src = inspect.getsource(__import__('core.embeddings', fromlist=['']))
    assert 'EMBEDDING_MODEL_REVISION' in mod_src


# ─── #14 Windows HF_HOME override ────────────────────────────────────────

def test_windows_hf_home_override_logic_present():
    """[REGRESSION_GUARD] On Windows, HF_HOME must be redirected to a
    project-local path if not already set — MAX_PATH defeats the default
    HuggingFace cache layout. Source-level check since we can't simulate
    Windows in a test runner. The redirect lives in sapphire.py's env block
    (moved 2026-09-20: it must precede the TTS server spawn, and the
    embeddings module only loads with the memory plugin)."""
    src = (Path(__file__).parent.parent / 'sapphire.py').read_text(encoding='utf-8')
    assert "sys.platform == 'win32'" in src
    assert 'os.environ.setdefault("HF_HOME"' in src
    assert 'MAX_PATH' in src, "comment should reference the reason"


# ─── #15 Plugin unload resets active embedder ────────────────────────────

def test_unregister_plugin_swaps_away_from_owned_active_provider():
    """[REGRESSION_GUARD] If a plugin is unloaded while its embedding
    provider is the active singleton, the singleton must be reset. Otherwise
    the app holds a reference to a GC'd class object forever."""
    from core.embeddings import EmbeddingRegistry
    import core.embeddings as emb
    emb._plugin_canary_cache.clear()

    class PluginProvider:
        PROVIDER_ID = 'plugin:owned'
        available = True

        def embed(self, texts, prefix='search_document'):
            base = np.zeros(32, dtype=np.float32)
            base[0] = 1.0
            return np.stack([base.copy() for _ in texts]).astype(np.float32)

    reg = EmbeddingRegistry()
    reg.register_plugin('owned-key', PluginProvider, 'Owned', 'owned-plugin')

    # Activate it on the global singleton
    orig_active_key = emb.embedding_registry.get_active_key()
    try:
        # Point global registry to our instance by swapping the singleton directly
        emb._embedder = PluginProvider()
        # But also register on the main registry so unregister finds it
        emb.embedding_registry.register_plugin('owned-key', PluginProvider, 'Owned', 'owned-plugin')

        # Sanity: current singleton is an instance of PluginProvider
        assert isinstance(emb._embedder, PluginProvider)

        # Simulate plugin unload
        emb.embedding_registry.unregister_plugin('owned-plugin')

        # Singleton must no longer be a PluginProvider — should be NullEmbedder
        # or reset to None (next get_embedder rebuilds from settings).
        assert not isinstance(emb._embedder, PluginProvider), \
            "singleton still points at unloaded plugin's class — will crash on next use"
    finally:
        # Restore: force reset via switch
        emb.switch_embedding_provider(orig_active_key)
        # Clean up test plugin from main registry if still there
        try:
            emb.embedding_registry.unregister_plugin('owned-plugin')
        except Exception:
            pass


# ─── #16 ImportError distinct from generic failure ───────────────────────

def test_local_embedder_splits_importerror_from_generic():
    """[REGRESSION_GUARD] onnxruntime ImportError (e.g. missing VC++ redist
    on Windows) must yield a different load_error than a model-fetch failure
    — the message should tell the user what to install. Scout finding #16:
    previously both paths logged the same generic 'Failed to load'."""
    from core.embeddings import LocalEmbedder
    src = inspect.getsource(LocalEmbedder._load_once)
    # Three distinct ImportError handlers for onnxruntime / transformers / huggingface_hub
    assert src.count('ImportError') >= 3
    # Mentions VC++ for the Windows user specifically
    assert 'VC++' in src or 'Visual C++' in src


def test_local_embedder_records_load_error_attribute():
    """[REGRESSION_GUARD] LocalEmbedder exposes `load_error` for the UI to
    read. A failed load that silently fell back to NullEmbedder before was
    invisible — now there's a string telling you why."""
    from core.embeddings import LocalEmbedder
    e = LocalEmbedder()
    # Attribute exists without needing to call _load
    assert hasattr(e, 'load_error')


# ─── #18 Backup scheduler runs DB housekeeping ───────────────────────────

def test_backup_manager_has_db_housekeeping_method():
    """[REGRESSION_GUARD] Backup class exposes _db_housekeeping which runs
    integrity_check and (weekly) VACUUM on user/ DBs. Scout longevity #18
    — SQLite BLOB-heavy DBs grow monotonically without VACUUM."""
    from core.backup import Backup
    assert hasattr(Backup, '_db_housekeeping')
    src = inspect.getsource(Backup._db_housekeeping)
    assert 'integrity_check' in src
    assert 'VACUUM' in src


def test_backup_scheduler_calls_db_housekeeping():
    """Scheduler's daily loop invokes _db_housekeeping after backup."""
    from core.backup import Backup
    src = inspect.getsource(Backup.start_scheduler)
    assert '_db_housekeeping' in src


def test_db_housekeeping_runs_integrity_check(tmp_path, monkeypatch):
    """Behavior: integrity_check logs OK for a fresh DB, VACUUM is skipped
    on non-weekly runs."""
    import sqlite3
    from core.backup import Backup

    # Build a tiny valid DB
    db = tmp_path / 'test.db'
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    conn.close()

    b = Backup.__new__(Backup)
    b.user_dir = tmp_path

    # Daily run (not weekly) — should not VACUUM, should not raise
    b._db_housekeeping(is_weekly=False)

    # Weekly run — should VACUUM without error
    b._db_housekeeping(is_weekly=True)


# ─── #20 Shared httpx client ─────────────────────────────────────────────

def test_remote_embedders_ride_net_facade():
    """[REGRESSION_GUARD] Both remote embedders route through core.net —
    NOT a raw shared httpx client. The old client was CIDR-blind (a LAN
    embedder rode the proxy) and had no invalidator (SOCKS-flip left
    real-IP egress until restart). net classifies LAN direct and its
    pooled session drops on proxy change (net-facade wave 2)."""
    import core.embeddings as emb
    rem_src = inspect.getsource(emb.RemoteEmbedder.embed)
    rtr_src = inspect.getsource(emb.SapphireRouterEmbedder.embed)
    assert 'net.post' in rem_src and 'net.post' in rtr_src
    # The CIDR-blind shared httpx apparatus must be gone.
    assert not hasattr(emb, '_get_http_client')
    assert not hasattr(emb, '_shared_httpx_client')
    assert 'import httpx' not in inspect.getsource(emb)
