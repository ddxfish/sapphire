"""Embedding provenance regression tests (2026-04-19).

Phase 0 + Phase 1 of the embeddings safety pass. Named after the scout
finding they guard so when one fails, it's obvious which bug is back.

Covered (core's half; the classic engine's stores took their tests with them
when it left core, v3 rung 3I):
  #1  sapphire_router ghost — registry actually registers it now
  #2  the stamp itself: stamp_embedding returns (blob, provider_id, dim)
  #9  SapphireRouterEmbedder L2-normalizes its output
"""
import json
import sqlite3
from unittest.mock import MagicMock, patch

import numpy as np
import pytest


# ─── #1 ghost provider registered ─────────────────────────────────────────

def test_sapphire_router_is_registered_in_core():
    """[REGRESSION_GUARD] embedding.js offers `sapphire_router`; the registry
    must recognize the key. If it falls through to NullEmbedder, every
    save after selection writes embedding=NULL (active bug)."""
    from core.embeddings import embedding_registry
    assert embedding_registry.has_key('sapphire_router'), \
        "sapphire_router must be registered — otherwise selecting it in the UI silently disables embeddings"
    entry = embedding_registry.get_entry('sapphire_router')
    assert entry and entry.get('class').__name__ == 'SapphireRouterEmbedder'


def test_sapphire_router_listed_in_ui_config():
    """UI config and backend registry agree that sapphire_router is a valid choice."""
    from pathlib import Path
    js_src = (Path(__file__).parent.parent / 'interfaces/web/static/views/settings-tabs/embedding.js').read_text()
    assert 'sapphire_router' in js_src


# ─── #9 SapphireRouterEmbedder normalizes output ──────────────────────────

def test_sapphire_router_l2_normalizes():
    """[REGRESSION_GUARD] SapphireRouterEmbedder must L2-normalize its output.
    Other core providers do; a non-normalized vector wrecks cosine-sim
    ranking when mixed with normalized vectors. Source-level + smoke check."""
    import inspect
    from core.embeddings import SapphireRouterEmbedder
    # Source-level guard: the normalization code must be present
    src = inspect.getsource(SapphireRouterEmbedder.embed)
    assert 'linalg.norm' in src, "SapphireRouterEmbedder must L2-normalize"
    assert 'norms[norms == 0] = 1' in src, "must guard zero-norm edge case"

    # Smoke: patch net.post (the embedder now rides the net facade)
    import core.embeddings as emb
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {'embeddings': [[10.0, 0.0, 0.0, 0.0]]}
    with patch.object(emb.net, 'post', return_value=resp):
        import os as _os
        _os.environ['SAPPHIRE_ROUTER_URL'] = 'http://fake-router'
        try:
            e = SapphireRouterEmbedder()
            out = e.embed(['test'])
        finally:
            _os.environ.pop('SAPPHIRE_ROUTER_URL', None)
    assert out is not None
    norm = float(np.linalg.norm(out[0]))
    assert abs(norm - 1.0) < 1e-5, f"router output must be unit-normalized, got norm={norm}"


# ─── Provider identity ────────────────────────────────────────────────────

def test_provider_id_and_dimension_exposed_on_core_providers():
    """[REGRESSION_GUARD] All core providers must expose `provider_id` so
    stored vectors carry a stable identity. Dimension may be None until the
    first embed for remote providers; static for local."""
    from core.embeddings import LocalEmbedder, RemoteEmbedder, SapphireRouterEmbedder, NullEmbedder
    for cls in (LocalEmbedder, RemoteEmbedder, SapphireRouterEmbedder, NullEmbedder):
        inst = cls()
        assert hasattr(inst, 'provider_id')
        assert isinstance(inst.provider_id, str) and inst.provider_id, f"{cls.__name__}.provider_id must be a non-empty string"
        assert hasattr(inst, 'dimension')


def test_stamp_embedding_returns_triple():
    """stamp_embedding(vec, embedder) returns (blob, provider_id, dim)."""
    from core.embeddings import stamp_embedding
    embedder = MagicMock()
    embedder.provider_id = 'test:fake'
    vec = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    blob, pid, dim = stamp_embedding(vec, embedder)
    assert pid == 'test:fake'
    assert dim == 3
    assert blob == vec.tobytes()


def test_stamp_embedding_none_returns_triple_none():
    from core.embeddings import stamp_embedding
    # embedder arg is now required (race #6 fix 2026-04-20) to prevent the
    # default-path from silently reading the post-swap provider singleton.
    # None vector still short-circuits to triple-None regardless of embedder.
    assert stamp_embedding(None, MagicMock()) == (None, None, None)
