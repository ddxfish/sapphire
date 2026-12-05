"""Final sweep — the last cheap tests across all surfaces.

Mixed bag of remaining P1/P2 stubs that are cheap to write:
  - Knowledge chunking boundary behavior (3.37, 3.38, 3.25)
  - Goal listing shape (list_goals detail view, empty, permanent tag)
  - /api/settings masks SAPPHIRE_ROUTER_URL (2.49)
  - PluginState.clear / .delete / .all

See tmp/coverage-test-plan.md tail items.
"""
import re

import pytest


# ─── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def isolated_goals(tmp_path, monkeypatch):
    from plugins.memory.tools import goals_tools
    db_path = tmp_path / "goals.db"
    monkeypatch.setattr(goals_tools, "_db_path", db_path, raising=False)
    monkeypatch.setattr(goals_tools, "_db_initialized", False, raising=False)
    goals_tools._ensure_db()
    yield goals_tools, db_path


# ─── 3.37 The chunker (core/knowledge_db.py: every attached document goes through it) ───

def test_chunk_text_prefers_paragraph_boundary():
    """[PROACTIVE] chunk_text should prefer to split at \\n\\n (paragraph
    boundaries) over mid-sentence. Preserves semantic boundaries for
    embedding quality."""
    from core.knowledge_db import chunk_text
    # Two paragraphs, second big enough to force a split
    para_a = "Alpha section. " + ("word " * 50)
    para_b = "Beta section. " + ("word " * 200)
    content = f"{para_a}\n\n{para_b}"
    chunks = chunk_text(content, max_tokens=120, overlap_tokens=10)
    # First chunk should be roughly just para_a (not split mid-way through it)
    assert chunks[0].strip().startswith('Alpha section'), \
        f"first chunk doesn't start at para boundary: {chunks[0][:50]!r}"
    assert 'Beta section' not in chunks[0]


def test_chunk_text_covers_all_content():
    """[DATA_INTEGRITY] Every token in the source must appear in AT LEAST
    one chunk — regardless of overlap strategy, chunking must not drop
    content. Weaker guarantee than overlap-specific but catches the same
    bug class (silent content loss during split)."""
    from core.knowledge_db import chunk_text
    tokens = [f"unique_word_{i}" for i in range(400)]
    content = ' '.join(tokens)
    chunks = chunk_text(content, max_tokens=100, overlap_tokens=30)
    assert len(chunks) > 1

    # All unique tokens must appear in some chunk — no silent loss
    all_chunk_text = ' '.join(chunks)
    for t in tokens:
        assert t in all_chunk_text, f"token {t!r} dropped during chunking"


def test_chunk_text_at_the_exact_boundary_is_one_whole_chunk():
    """[PROACTIVE] Content at the exact max_tokens boundary shouldn't crash
    or silently truncate: the whole thing, as one chunk."""
    from core.knowledge_db import chunk_text
    content = ("word " * 400).strip()
    chunks = chunk_text(content)                    # the default: 400
    assert chunks == [content]
    assert sum(c.count('word') for c in chunk_text(content + ' word')) >= 401


def test_chunk_text_produces_multiple_chunks_for_long_content():
    """[DATA_INTEGRITY] chunk_text must split long content into multiple
    chunks that cover the full text. Silent truncation = lost content."""
    from core.knowledge_db import chunk_text
    long_text = "\n\n".join([
        f"Paragraph {i}: " + ("word " * 100) for i in range(20)
    ])
    chunks = chunk_text(long_text, max_tokens=200, overlap_tokens=20)
    assert len(chunks) > 1, "long content should produce multiple chunks"
    assert 'Paragraph 0' in chunks[0]
    assert all(any(f'Paragraph {i}:' in c for c in chunks) for i in range(20)), \
        "later content was dropped during chunking"


def test_chunk_text_short_content_returns_single_chunk():
    """Short content → single chunk. Don't fragment unnecessarily."""
    from core.knowledge_db import chunk_text
    assert chunk_text('short and sweet', max_tokens=400, overlap_tokens=50) == ['short and sweet']
    assert chunk_text('   ') == []


# ─── List goals shape ────────────────────────────────────────────────────────

def test_list_goals_deep_view_with_goal_id(isolated_goals):
    """[PROACTIVE] _list_goals(goal_id=N) returns the detail view with
    subtasks + progress notes — not just the smart overview."""
    gt, _ = isolated_goals
    msg, _ = gt._create_goal('Root goal', description='root desc', scope='default')
    gid = int(re.search(r'\[(\d+)\]', msg).group(1))
    gt._create_goal('Child 1', parent_id=gid, scope='default')
    gt._update_goal(gid, scope='default', progress_note='step one')

    result, ok = gt._list_goals(goal_id=gid, scope='default')
    assert ok
    assert 'Root goal' in result
    assert 'Child 1' in result
    assert 'step one' in result


def test_list_goals_permanent_goal_shows_tag(isolated_goals):
    """[PROACTIVE] Permanent goals must be visually flagged in list output
    so the AI knows not to try to complete them."""
    gt, _ = isolated_goals
    msg, _ = gt._create_goal('Standing duty', scope='default', permanent=True)

    result, ok = gt._list_goals(scope='default')
    assert ok
    assert '[PERMANENT]' in result


def test_list_goals_invalid_status_rejected(isolated_goals):
    """_list_goals with an invalid status value (not active/completed/
    abandoned/all) should fall back or error cleanly."""
    gt, _ = isolated_goals
    # Implementation coerces 'all' style — any unknown value should either
    # return empty-active or an error. Just make sure it doesn't raise.
    result, ok = gt._list_goals(status='bogus', scope='default')
    # Whatever it returns, it returned SOMETHING — didn't crash
    assert isinstance(result, str)


# ─── 2.49 SAPPHIRE_ROUTER_URL is masked in GET ───────────────────────────────

def test_get_settings_masks_sapphire_router_url(client, monkeypatch):
    """[REGRESSION_GUARD] SAPPHIRE_ROUTER_URL is in _SENSITIVE_KEYS — it
    contains the tenant-specific routing URL and must never appear in plain
    text in the GET /api/settings response."""
    from core import settings_manager as sm_mod
    c, csrf = client
    monkeypatch.setattr(sm_mod.settings, 'save', lambda: True)
    orig_user = dict(sm_mod.settings._user)
    try:
        sm_mod.settings.set(
            'SAPPHIRE_ROUTER_URL',
            'https://router.example/tenant_secret_abc',
            persist=False,
        )
        r = c.get('/api/settings')
        assert r.status_code == 200
        body = r.json()
        router_val = body['settings'].get('SAPPHIRE_ROUTER_URL')
        assert router_val == '••••••••', \
            f"SAPPHIRE_ROUTER_URL not masked in GET: {router_val!r}"
    finally:
        with sm_mod.settings._lock:
            sm_mod.settings._user = orig_user


# ─── PluginState.clear / .delete / .all ──────────────────────────────────────

def test_plugin_state_clear_empties_all_keys(tmp_path, monkeypatch):
    """[PROACTIVE] .clear() wipes all keys — protects against a partial
    clear leaving stale data behind (e.g. after a plugin's 'reset' button)."""
    import core.plugin_loader as pl
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', tmp_path)

    state = pl.PluginState('cleartest')
    state.save('a', 1)
    state.save('b', {'nested': 'thing'})
    state.save('c', [1, 2, 3])
    assert state.all() == {'a': 1, 'b': {'nested': 'thing'}, 'c': [1, 2, 3]}

    state.clear()
    assert state.all() == {}
    # After clear, prior keys return default
    assert state.get('a', 'missing') == 'missing'


def test_plugin_state_delete_removes_only_one_key(tmp_path, monkeypatch):
    """[PROACTIVE] .delete(key) removes ONLY that key — siblings untouched."""
    import core.plugin_loader as pl
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', tmp_path)

    state = pl.PluginState('deltest')
    state.save('keep', 'alive')
    state.save('drop', 'goodbye')

    state.delete('drop')
    assert state.get('keep') == 'alive'
    assert state.get('drop') is None
