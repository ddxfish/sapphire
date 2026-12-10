"""v2 → v3 mind palace importer tests.

Synthetic old-format fixture DBs are built in tmp_path (never real user data).
palace_tools' mind.db path and the importer's source-DB anchor are both
redirected to tmp_path via monkeypatch, and palace module globals are reset
between tests so each test gets a fresh, isolated mind.db.

Coverage:
  - counts (copied / skipped / failed) per store
  - provenance triple carried byte-identical when all three present
  - all-or-nothing triple rule (embedding present but provider NULL → all NULL)
  - timestamps → ISO-8601 UTC, tz-aware, both source formats
  - layer / tier / entity mapping (people → entities row + tier-1 chunk)
  - knowledge (label, source, chunk_index) preserved
  - idempotent re-run copies 0
  - source DB bytes UNCHANGED after import (hash before/after)
  - scopes registered in mind_scopes
  - embedder unavailable in test env → import still succeeds
"""
import sys
import json
import types
import hashlib
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# conftest pre-registers the 'memory' scope; grab the ContextVar lazily.
import core.chat.function_manager as fm


# ─── Synthetic source-DB builders (real v2 schemas) ──────────────────────────

# A tiny, valid float32 blob (4 floats = 16 bytes). Byte-identity is what we
# assert, not that it's a "real" embedding.
_EMB_BLOB = bytes(range(16))


def _build_memory_db(path: Path):
    conn = sqlite3.connect(path)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            timestamp TEXT,
            importance INTEGER DEFAULT 5,
            keywords TEXT,
            context TEXT,
            scope TEXT NOT NULL DEFAULT 'default',
            label TEXT,
            embedding BLOB,
            embedding_provider TEXT,
            embedding_dim INTEGER,
            private_key TEXT
        )
    ''')
    rows = [
        # id 1: SQLite CURRENT_TIMESTAMP format (space separator, UTC-naive)
        ("space-format memory", "2026-01-15 08:30:00", 5, "kw", "ctx",
         "default", "family", None, None, None, None),
        # id 2: T-separated legacy local-time isoformat, naive
        ("t-format memory", "2026-02-20T14:45:30", 5, "kw", "ctx",
         "work", "technical", None, None, None, None),
        # id 3: private_key row
        ("secret memory", "2026-03-01 12:00:00", 5, "kw", "ctx",
         "default", "opinions", None, None, None, "hunter2"),
        # id 4: full provenance triple present → carried byte-for-byte
        ("embedded memory", "2026-03-05 09:00:00", 5, "kw", "ctx",
         "default", "stories", _EMB_BLOB, "provX", 4, None),
        # id 5: embedding present but provider NULL → all-three-NULL rule
        ("half-embedded memory", "2026-03-06 10:00:00", 5, "kw", "ctx",
         "default", None, _EMB_BLOB, None, 4, None),
        # id 6: global scope (import copies it verbatim, no write-block)
        ("global memory", "2026-03-07 11:00:00", 5, "kw", "ctx",
         "global", None, None, None, None, None),
    ]
    c.executemany(
        'INSERT INTO memories (content, timestamp, importance, keywords, context, '
        'scope, label, embedding, embedding_provider, embedding_dim, private_key) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', rows)
    conn.commit()
    conn.close()


def _build_knowledge_db(path: Path):
    conn = sqlite3.connect(path)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE people (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            relationship TEXT,
            phone TEXT,
            email TEXT,
            address TEXT,
            notes TEXT,
            scope TEXT NOT NULL DEFAULT 'default',
            embedding BLOB,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            email_whitelisted INTEGER DEFAULT 0,
            call_whitelisted INTEGER DEFAULT 0,
            embedding_provider TEXT,
            embedding_dim INTEGER
        )
    ''')
    people = [
        # multi-column descriptive text + whitelist flag → meta bag
        ("Krem", "creator", "555-1000", "krem@example.com", "Boat, someday",
         "loves Sapphire", "default", None, "2026-01-01 10:00:00",
         "2026-01-01 10:00:00", 1, 0, None, None),
        # duplicate-differing-case name in SAME scope → one entity only
        ("krem", "duplicate case", None, None, None, "second row",
         "default", None, "2026-01-02 10:00:00",
         "2026-01-02 10:00:00", 0, 0, None, None),
    ]
    c.executemany(
        'INSERT INTO people (name, relationship, phone, email, address, notes, '
        'scope, embedding, created_at, updated_at, email_whitelisted, '
        'call_whitelisted, embedding_provider, embedding_dim) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', people)

    c.execute('''
        CREATE TABLE knowledge_tabs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            description TEXT,
            type TEXT NOT NULL DEFAULT 'user',
            scope TEXT NOT NULL DEFAULT 'default',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(name, scope)
        )
    ''')
    c.execute("INSERT INTO knowledge_tabs (name, type, scope) VALUES (?, ?, ?)",
              ("Recipes", "user", "default"))
    # A chat's attached document: core's per-chat RAG, scoped by CHAT NAME.
    # Never memory — the importer must leave it in place.
    c.execute("INSERT INTO knowledge_tabs (name, type, scope) VALUES (?, ?, ?)",
              ("Documents", "user", "__rag__:secret chat"))

    c.execute('''
        CREATE TABLE knowledge_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tab_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            chunk_index INTEGER DEFAULT 0,
            source_filename TEXT,
            embedding BLOB,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            embedding_provider TEXT,
            embedding_dim INTEGER
        )
    ''')
    # 3 chunked entries sharing one source_filename (sub-chunk group)
    entries = [
        (1, "chunk zero", 0, "cookbook.pdf", None, "2026-01-03 10:00:00",
         "2026-01-03 10:00:00", None, None),
        (1, "chunk one", 1, "cookbook.pdf", None, "2026-01-03 10:00:00",
         "2026-01-03 10:00:00", None, None),
        (1, "chunk two", 2, "cookbook.pdf", None, "2026-01-03 10:00:00",
         "2026-01-03 10:00:00", None, None),
        (2, "attached pdf text", 0, "a.pdf", None, "2026-01-04 10:00:00",
         "2026-01-04 10:00:00", None, None),
    ]
    c.executemany(
        'INSERT INTO knowledge_entries (tab_id, content, chunk_index, '
        'source_filename, embedding, created_at, updated_at, embedding_provider, '
        'embedding_dim) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', entries)
    conn.commit()
    conn.close()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ─── Fixture: isolated palace + redirected source paths ──────────────────────

def _fake_config_for(tmp_path):
    # The importer computes Path(config.__file__).parent / "user" / X.
    return types.SimpleNamespace(__file__=str(tmp_path / "config.py"))


@pytest.fixture
def palace_env(tmp_path, monkeypatch):
    """Redirect palace mind.db to tmp_path, build synthetic source DBs there,
    reset palace module globals, and hand back a fake `config` whose __file__
    anchors the importer's source paths at tmp_path/user/."""
    from plugins.mindpalace.tools import palace_tools
    from plugins.mindpalace.tools import import_tools

    user_dir = tmp_path / "user"
    (user_dir / "memory").mkdir(parents=True)

    # Redirect palace destination DB.
    mind_db = user_dir / "memory" / "mind.db"
    monkeypatch.setattr(palace_tools, "_db_path", mind_db, raising=False)
    monkeypatch.setattr(palace_tools, "_db_initialized", False, raising=False)
    monkeypatch.setattr(palace_tools, "_backfill_done", False, raising=False)

    # Import now kicks a backfill thread — keep it off the REAL embedder.
    class _NoEmb:
        provider_id = "fake"
        available = False

        def embed(self, texts, prefix=""):
            return None
    monkeypatch.setattr(palace_tools, "_get_embedder", lambda: _NoEmb(),
                        raising=False)
    # The import also kicks a doc-edge walk over the Library in a daemon
    # thread; left live it races the NEXT test's fresh library path ("no
    # such table: documents", order-dependent). No Library here — no walk.
    from plugins.mindpalace.tools import library as _lib
    monkeypatch.setattr(_lib, "backfill_doc_edges", lambda: None)
    # The run posts a progress row and the nudge reads/dismisses rows in the
    # notification center — never the real user/notifications.json from a
    # test. Tests that care re-patch these to capture.
    import core.notify as _notify
    from contextlib import contextmanager

    class _H:
        def update(self, *a, **k): pass
        def set(self, *a, **k): pass
        def text(self, *a, **k): pass

    @contextmanager
    def _noprog(*a, **k):
        yield _H()
    monkeypatch.setattr(_notify, "progress", _noprog)
    monkeypatch.setattr(_notify, "notify", lambda *a, **k: None)
    monkeypatch.setattr(_notify, "rows", lambda **k: [])
    monkeypatch.setattr(_notify, "dismiss", lambda rid, **k: True)
    import_tools._run_state.update(running=False, result=None, finished=None,
                                   error=None, stage=None, done=0, total=0)
    # The routes resolve `config` themselves — pin them to THIS fixture's
    # fake. A route test that reached the real config scrubbed 28 rows from
    # the dev box's classic database (2026-10-30). Never again.
    from plugins.mindpalace.routes import import_routes
    monkeypatch.setattr(import_routes, "_config", lambda: fake_config)
    # Plugin settings otherwise come from the dev box's LIVE file: the
    # 'done with Import' switch flipped there failed the nudge test
    # (2026-11-02). Manifest defaults only; a test that needs a knob sets it.
    import json as _json
    import pathlib as _pathlib
    from core.plugin_loader import plugin_loader as _pl
    _schema = _json.loads((_pathlib.Path(__file__).parent.parent / "plugin.json")
                          .read_text(encoding="utf-8"))["capabilities"]["settings"]
    _defaults = {f["key"]: f["default"] for f in _schema if "default" in f}
    monkeypatch.setattr(_pl, "get_plugin_settings", lambda name: dict(_defaults))

    # Build synthetic source DBs.
    _build_memory_db(user_dir / "memory.db")
    _build_knowledge_db(user_dir / "knowledge.db")

    fake_config = _fake_config_for(tmp_path)

    # Activate the shared memory scope for the executor gate.
    fm.register_plugin_scope("memory", plugin_name="pytest-mindpalace")
    fm.scope_memory.set("default")

    return types.SimpleNamespace(
        tmp_path=tmp_path, user_dir=user_dir, mind_db=mind_db,
        config=fake_config, palace_tools=palace_tools, import_tools=import_tools,
    )


def _mind_conn(env):
    return sqlite3.connect(env.mind_db)


# ─── Tests ────────────────────────────────────────────────────────────────────

def test_import_all_counts(palace_env):
    env = palace_env
    out, ok = env.import_tools.execute("import_v2", {"what": "all"}, env.config)
    assert ok, out

    conn = _mind_conn(env)
    c = conn.cursor()
    # 6 memories (all valid) → events
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE layer='events'").fetchone()[0] == 6
    # 2 people rows → both produce a tier-1 entities chunk; entity deduped
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE layer='entities'").fetchone()[0] == 2
    # 3 knowledge entries
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE layer='knowledge'").fetchone()[0] == 3
    conn.close()


def test_provenance_triple_byte_identical(palace_env):
    env = palace_env
    env.import_tools.execute("import_v2", {"what": "memories"}, env.config)

    conn = _mind_conn(env)
    c = conn.cursor()
    row = c.execute(
        "SELECT embedding, embedding_provider, embedding_dim FROM chunks "
        "WHERE content='embedded memory'").fetchone()
    conn.close()
    assert row[0] == _EMB_BLOB          # byte-for-byte
    assert row[1] == "provX"
    assert row[2] == 4


def test_all_or_nothing_triple(palace_env):
    env = palace_env
    env.import_tools.execute("import_v2", {"what": "memories"}, env.config)

    conn = _mind_conn(env)
    c = conn.cursor()
    # embedding present but provider NULL in source → all three land NULL.
    row = c.execute(
        "SELECT embedding, embedding_provider, embedding_dim FROM chunks "
        "WHERE content='half-embedded memory'").fetchone()
    conn.close()
    assert row == (None, None, None)


def test_timestamps_iso_utc_tzaware(palace_env):
    env = palace_env
    env.import_tools.execute("import_v2", {"what": "memories"}, env.config)

    conn = _mind_conn(env)
    c = conn.cursor()
    rows = c.execute("SELECT created FROM chunks WHERE layer='events'").fetchall()
    conn.close()
    assert rows
    for (created,) in rows:
        dt = datetime.fromisoformat(created)
        assert dt.tzinfo is not None, f"{created} is not tz-aware"
        # normalized to UTC → zero offset
        assert dt.utcoffset() == timezone.utc.utcoffset(None)

    # The space-format row was already UTC; verify exact conversion.
    conn = _mind_conn(env)
    c = conn.cursor()
    space_created = c.execute(
        "SELECT created FROM chunks WHERE content='space-format memory'").fetchone()[0]
    conn.close()
    assert space_created == "2026-01-15T08:30:00+00:00"


def test_people_entity_and_tier_mapping(palace_env):
    env = palace_env
    env.import_tools.execute("import_v2", {"what": "people"}, env.config)

    conn = _mind_conn(env)
    c = conn.cursor()
    # duplicate-case name → exactly ONE entity in the scope
    ents = c.execute(
        "SELECT COUNT(*) FROM entities WHERE name='Krem' COLLATE NOCASE "
        "AND scope='default'").fetchone()[0]
    assert ents == 1
    ekind = c.execute("SELECT kind FROM entities WHERE scope='default'").fetchone()[0]
    assert ekind == "person"

    # both people rows → tier-1 entities chunks, entity_id points at the entity
    chunks = c.execute(
        "SELECT tier, entity_id, layer FROM chunks WHERE layer='entities'").fetchall()
    assert len(chunks) == 2
    ent_id = c.execute("SELECT id FROM entities WHERE scope='default'").fetchone()[0]
    for tier, entity_id, layer in chunks:
        assert tier == 1
        assert entity_id == ent_id
        assert layer == "entities"

    # whitelist flags landed in meta; the headline is WHO they are (the v1
    # notes slot), never the contact fields — those live on the entity's
    # card fields only (2026-10-31)
    krem_chunk = c.execute(
        "SELECT content, meta FROM chunks WHERE layer='entities' "
        "AND content = 'loves Sapphire'").fetchone()
    assert krem_chunk is not None
    meta = json.loads(krem_chunk[1])
    assert meta.get("email_whitelisted") == 1
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE layer='entities' "
                     "AND content LIKE '%krem@example.com%'").fetchone()[0] == 0
    efields = json.loads(c.execute("SELECT meta FROM entities WHERE id = ?",
                                   (ent_id,)).fetchone()[0])['fields']
    conn.close()
    assert efields['email'] == 'krem@example.com' and efields['relationship'] == 'creator'


def test_knowledge_group_identity_preserved(palace_env):
    env = palace_env
    env.import_tools.execute("import_v2", {"what": "knowledge"}, env.config)

    conn = _mind_conn(env)
    c = conn.cursor()
    rows = c.execute(
        "SELECT chunk_index, source, label FROM chunks WHERE layer='knowledge' "
        "ORDER BY chunk_index").fetchall()
    conn.close()
    assert [r[0] for r in rows] == [0, 1, 2]           # chunk_index carried
    assert all(r[1] == "cookbook.pdf" for r in rows)   # shared source
    assert all(r[2] == "recipes" for r in rows)        # tab name lowercased → label


def test_idempotent_rerun_copies_zero(palace_env):
    env = palace_env
    env.import_tools.execute("import_v2", {"what": "all"}, env.config)

    conn = _mind_conn(env)
    total_first = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    ent_first = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    conn.close()

    out2, ok2 = env.import_tools.execute("import_v2", {"what": "all"}, env.config)
    assert ok2

    conn = _mind_conn(env)
    total_second = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    ent_second = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    conn.close()

    assert total_second == total_first, "re-run must not add chunks"
    assert ent_second == ent_first, "re-run must not add entities"
    assert "already imported" in out2


def test_source_dbs_unchanged(palace_env):
    env = palace_env
    mem = env.user_dir / "memory.db"
    know = env.user_dir / "knowledge.db"
    mem_before, know_before = _sha256(mem), _sha256(know)

    env.import_tools.execute("import_v2", {"what": "all"}, env.config)
    # run twice to be sure the read-only guarantee holds on re-run too
    env.import_tools.execute("import_v2", {"what": "all"}, env.config)

    assert _sha256(mem) == mem_before, "memory.db bytes changed — read-only violated"
    assert _sha256(know) == know_before, "knowledge.db bytes changed — read-only violated"


def test_scopes_registered(palace_env):
    env = palace_env
    env.import_tools.execute("import_v2", {"what": "all"}, env.config)

    conn = _mind_conn(env)
    c = conn.cursor()
    names = {r[0] for r in c.execute("SELECT name FROM mind_scopes").fetchall()}
    conn.close()
    # default (seeded) + work + global encountered in the memory fixture
    assert {"default", "work", "global"}.issubset(names)
    assert not any(n.startswith("__rag__") for n in names)


def test_preview_counts_source_against_palace(palace_env):
    """The Import tab's numbers: per store × scope, what the classic DBs
    hold, what the palace already carries, the difference — read-only on
    both sides, attachment tabs counted aside, absent stores flagged."""
    env = palace_env
    p = env.import_tools.preview(env.config)
    assert p['stores']['memories']['total'] == 6
    assert p['stores']['memories']['pending'] == 6
    assert p['stores']['people']['total'] == 2
    assert p['stores']['knowledge']['total'] == 3 and p['rag_rows'] == 1
    assert p['stores']['goals']['absent'] is True
    assert p['pending'] == 11 and p['running'] is False
    assert p['files']['memory.db']['present'] and not p['files']['goals.db']['present']
    assert set(p['stores']['memories']['scopes']) >= {'default', 'work', 'global'}
    env.import_tools.execute("import_v2", {"what": "all"}, env.config)
    p = env.import_tools.preview(env.config)
    assert p['pending'] == 0
    assert p['stores']['memories']['imported'] == 6
    assert all(v['pending'] == 0 for v in p['stores']['knowledge']['scopes'].values())


def test_start_runs_and_reports(palace_env):
    env = palace_env
    from plugins.mindpalace.routes import import_routes
    msg, ok = env.import_tools.start(env.config, sync=True)
    assert ok, msg
    st = env.import_tools.status()
    assert st['running'] is False and st['finished'] and st['error'] is None
    assert '6 copied' in st['result']
    assert env.import_tools.preview(env.config)['pending'] == 0
    assert import_routes.status()['result'] == st['result']
    env.import_tools._run_state['running'] = True
    try:
        out, code = import_routes.run(body={'what': 'all'})
        assert code == 409 and 'already' in out['error']
    finally:
        env.import_tools._run_state['running'] = False
    assert import_routes.run(body={'what': 'bogus'})[1] == 400


def test_nudge_fires_while_pending_and_dismisses_after(palace_env, monkeypatch):
    """Boot nudge (Krem 2026-10-30, B): a row every boot while classic rows
    are pending, keyed so it re-fires rather than piles up, pointing at
    the Import tab; the import itself takes it down."""
    env = palace_env
    import core.notify as notify
    calls, dismissed = [], []
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: calls.append((a, k)) or 'rid')
    monkeypatch.setattr(notify, 'rows',
                        lambda **k: [{'id': 'old', 'key': env.import_tools.NUDGE_KEY}])
    monkeypatch.setattr(notify, 'dismiss', lambda rid, **k: dismissed.append(rid))
    assert env.import_tools.nudge_if_pending(env.config) == 'rid'
    (title, level, body), kw = calls[-1]
    assert level == 'warning' and kw['key'] == env.import_tools.NUDGE_KEY
    assert kw['go'] == {'view': 'import'} and kw['source'] == 'mindpalace'
    assert '6 memories' in body and '3 knowledge' in body
    env.import_tools.start(env.config, sync=True)
    assert 'old' in dismissed                       # the import clears it
    assert env.import_tools.nudge_if_pending(env.config) is None
    assert len(calls) == 1


def test_import_finished_silences_the_nudge_and_rides_the_status_probe(palace_env, monkeypatch):
    """The human's 'done with Import' switch (2026-11-02): rows may still be
    pending, yet the boot reminder stays quiet and any old row comes down;
    the palace status probe carries the flag so the strip can hide the tab.
    Off again, both behave as before."""
    env = palace_env
    import core.notify as notify
    from core.plugin_loader import plugin_loader
    from plugins.mindpalace.routes import browse
    calls, dismissed = [], []
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: calls.append(1) or 'rid')
    monkeypatch.setattr(notify, 'rows',
                        lambda **k: [{'id': 'old', 'key': env.import_tools.NUDGE_KEY}])
    monkeypatch.setattr(notify, 'dismiss', lambda rid, **k: dismissed.append(rid))
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings',
                        lambda n: {'import_finished': True})
    assert env.import_tools.nudge_if_pending(env.config) is None
    assert calls == [] and dismissed == ['old']
    assert browse.status()['import_finished'] is True
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda n: {})
    assert browse.status()['import_finished'] is False
    assert env.import_tools.nudge_if_pending(env.config) == 'rid'


def _classes(env):
    rows, _rag = env.import_tools._classify(env.config)
    return {r['key']: r['cls'] for r in rows}


def test_removed_before_is_told_apart_and_stays_out(palace_env):
    """Krem's terror (2026-10-30): 444 'pending' on Prime were the rows he
    trimmed after the first import — the idempotency set was the palace's
    own keys. A row not in the palace and saved BEFORE its scope's first
    import came through once and was removed since: listed apart, never
    imported by default, back only on an explicit ask."""
    env = palace_env
    assert set(_classes(env).values()) == {'new'}
    env.import_tools.start(env.config, sync=True)
    assert set(_classes(env).values()) == {'imported'}
    conn = _mind_conn(env)
    cid = conn.execute("SELECT id FROM chunks WHERE content = 'space-format memory'"
                       ).fetchone()[0]
    conn.execute('DELETE FROM chunks WHERE id = ?', (cid,))       # trimmed by hand, no tombstone
    conn.commit()
    conn.close()
    assert _classes(env)['v2:memories:1'] == 'removed'
    p = env.import_tools.preview(env.config)
    assert p['pending'] == 0 and p['removed'] == 1
    assert p['stores']['memories']['scopes']['default']['removed'] == 1
    lst = env.import_tools.removed_list(env.config)
    assert [(r['key'], r['preview']) for r in lst] == [('v2:memories:1', 'space-format memory')]
    assert env.import_tools.removed_list(env.config, scope='work') == []
    env.import_tools.start(env.config, sync=True)
    assert _classes(env)['v2:memories:1'] == 'removed'               # stays out
    assert 'left out: 1 removed' in env.import_tools.status()['result']
    env.import_tools.start(env.config, sync=True, include_removed=True)
    assert _classes(env)['v2:memories:1'] == 'imported'              # explicit ask


def test_removed_before_is_per_store_not_per_scope(palace_env):
    """A run that copied only memories says nothing about that scope's
    people: they are new, not removed (the restored dev box showed 23
    never-imported rows as 'removed before' under a per-scope rule)."""
    env = palace_env
    env.import_tools.start(env.config, sync=True, what='memories')
    cls = _classes(env)
    assert cls['v2:memories:1'] == 'imported'
    assert cls['v2:people:1'] == 'new' and cls['v2:knowledge:1'] == 'new'
    p = env.import_tools.preview(env.config)
    assert p['removed'] == 0 and p['pending'] == 5


def test_deletes_tombstone_and_the_importer_skips_them(palace_env):
    """A deleted palace row that came from classic never comes back: the UI
    delete, her delete_memory, and an entity delete all keep the key."""
    env = palace_env
    from plugins.mindpalace.routes import browse
    env.import_tools.start(env.config, sync=True)
    conn = _mind_conn(env)
    a = conn.execute("SELECT id FROM chunks WHERE content = 't-format memory'").fetchone()[0]
    b = conn.execute("SELECT id FROM chunks WHERE content = 'global memory'").fetchone()[0]
    eid = conn.execute("SELECT id FROM entities WHERE name = 'Krem'").fetchone()[0]
    conn.close()
    assert browse.delete_chunk(cid=a)['success'] is True          # to the trash (tools/trash.py); the tombstone is written all the same
    assert env.palace_tools._delete_memory(b, 'global')[1]
    assert browse.delete_entity(eid=eid)['success']
    cls = _classes(env)
    assert cls['v2:memories:2'] == 'tombstoned' and cls['v2:memories:6'] == 'tombstoned'
    assert cls['v2:people:1'] == 'tombstoned' and cls['v2:people:2'] == 'tombstoned'
    p = env.import_tools.preview(env.config)
    assert p['pending'] == 0 and p['removed'] == 0 and p['tombstoned'] == 4
    env.import_tools.start(env.config, sync=True, include_removed=True)
    assert _classes(env)['v2:memories:2'] == 'tombstoned'             # never again
    conn = _mind_conn(env)
    assert conn.execute("SELECT COUNT(*) FROM chunks WHERE content = 't-format memory'"
                        ).fetchone()[0] == 0
    conn.close()


def test_scope_import_takes_one_scope(palace_env):
    env = palace_env
    msg, ok = env.import_tools.start(env.config, sync=True, scope='work')
    assert ok and 'work' in msg
    conn = _mind_conn(env)
    scopes = {r[0] for r in conn.execute("SELECT DISTINCT scope FROM chunks WHERE layer = 'events'")}
    conn.close()
    assert scopes == {'work'}
    p = env.import_tools.preview(env.config)
    assert p['stores']['memories']['scopes']['work']['pending'] == 0
    assert p['stores']['memories']['scopes']['default']['pending'] == 4
    assert 'other scopes' in env.import_tools.status()['result']


def test_scrub_deletes_removed_rows_from_the_old_database_only(palace_env):
    """THE one classic write: rows the user already removed, on an explicit
    typed ask. Everything else in the old database is byte-identical
    afterwards in spirit — the other rows survive untouched; the keys are
    tombstoned; the ledger carries counts, never content."""
    env = palace_env
    from plugins.mindpalace.routes import import_routes
    env.import_tools.start(env.config, sync=True)
    conn = _mind_conn(env)
    cid = conn.execute("SELECT id FROM chunks WHERE content = 'space-format memory'"
                       ).fetchone()[0]
    conn.execute('DELETE FROM chunks WHERE id = ?', (cid,))
    conn.commit()
    conn.close()
    assert import_routes.scrub(body={'scope': 'default', 'confirm': 'wrong'})[1] == 400
    out = import_routes.scrub(body={'scope': 'default', 'confirm': 'default'})
    assert out['success'] and out['scrubbed'] == 1 and out['memories'] == 1
    src = sqlite3.connect(env.user_dir / 'memory.db')
    rows = {r[0] for r in src.execute('SELECT content FROM memories')}
    src.close()
    assert 'space-format memory' not in rows and len(rows) == 5
    cls = _classes(env)
    assert 'v2:memories:1' not in cls                                 # gone from the source
    conn = _mind_conn(env)
    assert conn.execute("SELECT COUNT(*) FROM import_tombstones WHERE key = 'v2:memories:1'"
                        ).fetchone()[0] == 1
    led = conn.execute("SELECT summary FROM ledger WHERE action = 'scrubbed'").fetchone()[0]
    conn.close()
    assert 'scrubbed 1' in led and 'space-format' not in led
    assert env.import_tools.preview(env.config)['removed'] == 0


def test_rag_attachment_tabs_stay_with_the_chat(palace_env):
    """Scout find 2026-10-30: per-chat attachments (knowledge_tabs scoped
    '__rag__:<chat>') imported as knowledge AND minted a palace scope per
    chat — a private chat's name in the scope list. Core keeps attachments
    under either engine; the importer leaves them alone and never counts
    them."""
    env = palace_env
    out, ok = env.import_tools.execute("import_v2", {"what": "knowledge"}, env.config)
    assert ok, out
    assert "3 copied" in out
    conn = _mind_conn(env)
    c = conn.cursor()
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE scope LIKE '__rag__:%'"
                     ).fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE content = 'attached pdf text'"
                     ).fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM mind_scopes WHERE name LIKE '__rag__:%'"
                     ).fetchone()[0] == 0
    conn.close()


def test_missing_source_is_skipped_not_error(palace_env):
    env = palace_env
    # remove memory.db → its store should skip with a friendly note, others run
    (env.user_dir / "memory.db").unlink()

    out, ok = env.import_tools.execute("import_v2", {"what": "all"}, env.config)
    assert ok, out
    assert "not found" in out

    conn = _mind_conn(env)
    c = conn.cursor()
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE layer='events'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE layer='knowledge'").fetchone()[0] == 3
    conn.close()


def test_scope_disabled_returns_false(palace_env):
    env = palace_env
    # simulate unresolved scope → executor must refuse cleanly
    fm.scope_memory.set(None)
    out, ok = env.import_tools.execute("import_v2", {"what": "all"}, env.config)
    assert ok is False
    assert "disabled" in out.lower()


def _lib_keys(monkeypatch, keys):
    from plugins.mindpalace.tools import library
    monkeypatch.setattr(library, '_existing_import_keys', lambda: set(keys))


def _knowledge_flags(env):
    conn = _mind_conn(env)
    rows = dict(conn.execute(
        "SELECT content, json_extract(meta,'$.library_migrated') FROM chunks "
        "WHERE layer='knowledge'").fetchall())
    conn.close()
    return rows


def test_knowledge_defers_to_library_when_migrated(palace_env, monkeypatch):
    """Fresh-cycle order: the Library's boot migration ingests knowledge.db
    BEFORE import_v1 runs — the imported palace copies of the groups the
    Library holds must flag library_migrated so the same knowledge isn't
    served from two systems at once."""
    env = palace_env
    _lib_keys(monkeypatch, ['libmig:v1:default:1:cookbook.pdf'])
    out, ok = env.import_tools.execute("import_v2", {"what": "knowledge"}, env.config)
    assert ok, out
    flags = _knowledge_flags(env)
    assert flags and all(v == 'v1-boot' for v in flags.values())


def test_knowledge_serves_normally_without_library_migration(palace_env, monkeypatch):
    """No Library document for the group → no flag: doubled surface beats
    dark content when unsure."""
    env = palace_env
    _lib_keys(monkeypatch, [])
    out, ok = env.import_tools.execute("import_v2", {"what": "knowledge"}, env.config)
    assert ok, out
    flags = _knowledge_flags(env)
    assert flags and all(v is None for v in flags.values())


def test_only_the_groups_the_library_holds_are_flagged(palace_env, monkeypatch):
    """One whole-run flag hid knowledge added AFTER the Library's migration:
    in mind.db, out of every read, in no Library (migration hunt C1)."""
    env = palace_env
    c = sqlite3.connect(env.user_dir / 'knowledge.db')
    c.execute("INSERT INTO knowledge_entries (tab_id, content, chunk_index, source_filename) "
              "VALUES (1, 'added after the migration', 0, NULL)")
    c.commit(); c.close()
    _lib_keys(monkeypatch, ['libmig:v1:default:1:cookbook.pdf'])
    out, ok = env.import_tools.execute("import_v2", {"what": "knowledge"}, env.config)
    assert ok, out
    flags = _knowledge_flags(env)
    assert flags['chunk zero'] == 'v1-boot' and flags['added after the migration'] is None


def test_a_scope_deleted_from_the_palace_mutes_the_nudge_until_imported_again(palace_env, monkeypatch):
    """delete_scope forgets the scope's seen rows (a tester may bring them
    back) and used to re-arm "memories are waiting" every boot, forever, for
    what the user had just deleted (migration hunt C2). The Import tab stays
    honest; the boot row stays quiet; asking for the scope again lifts it."""
    env = palace_env
    import core.notify as notify
    calls = []
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: calls.append(a) or 'rid')
    env.import_tools.start(env.config, sync=True)
    assert env.import_tools.nudge_if_pending(env.config) is None
    env.palace_tools.delete_scope('work')
    p = env.import_tools.preview(env.config)
    assert p['pending'] == 0 and p['pending_muted'] == 1 and p['muted'] == ['work']
    assert env.import_tools.nudge_if_pending(env.config) is None and calls == []
    env.import_tools.start(env.config, sync=True)           # Import all leaves the deleted scope out (H14)
    p = env.import_tools.preview(env.config)
    assert p['pending_muted'] == 1 and p['muted'] == ['work']
    env.import_tools.start(env.config, sync=True, scope='work')   # asked for by name: back, and unmuted
    p = env.import_tools.preview(env.config)
    assert p['pending'] == 0 and p['pending_muted'] == 0 and p['muted'] == []


@pytest.mark.parametrize('active, carried', [(('provX', 4), True), (('provY', 4), False),
                                             (('provX', 8), False), ((None, None), True)])
def test_vectors_from_another_provider_are_left_for_the_backfill(palace_env, monkeypatch, active, carried):
    """Recall filters by the active provider and the backfill filled NULLs
    only: a classic vector copied verbatim from a provider the user has left
    was invisible to semantic search for good (migration hunt C3)."""
    env = palace_env
    monkeypatch.setattr(env.import_tools, '_active_provenance', lambda: active)
    env.import_tools.execute("import_v2", {"what": "memories"}, env.config)
    conn = _mind_conn(env)
    row = conn.execute("SELECT embedding, embedding_provider, embedding_dim FROM chunks "
                       "WHERE content='embedded memory'").fetchone()
    conn.close()
    assert tuple(row) == ((_EMB_BLOB, 'provX', 4) if carried else (None, None, None))


# ─── Hunt 2026-10-31: removed-before needs positive evidence ─────────────────

def _build_goals_db(path: Path):
    conn = sqlite3.connect(path)
    c = conn.cursor()
    c.execute('''CREATE TABLE goals (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT,
                 description TEXT, status TEXT, priority TEXT, parent_id INTEGER,
                 scope TEXT DEFAULT 'default', permanent INTEGER DEFAULT 0,
                 created_at TEXT, updated_at TEXT, completed_at TEXT)''')
    c.execute('''CREATE TABLE goal_progress (id INTEGER PRIMARY KEY AUTOINCREMENT,
                 goal_id INTEGER, note TEXT, created_at TEXT)''')
    c.execute("INSERT INTO goals (title, status, priority, parent_id, scope, created_at) "
              "VALUES ('learn the cello', 'active', 'medium', NULL, 'default', '2026-01-10 10:00:00')")
    c.execute("INSERT INTO goals (title, status, priority, parent_id, scope, created_at) "
              "VALUES ('buy rosin', 'active', 'low', 1, 'default', '2026-01-11 10:00:00')")
    c.execute("INSERT INTO goal_progress (goal_id, note, created_at) "
              "VALUES (1, 'first lesson booked', '2026-01-12 10:00:00')")
    conn.commit()
    conn.close()


def _run_maintenance(env, action, scope='default', **extra):
    from plugins.mindpalace.routes import browse
    out = browse.maintenance(body={'action': action, 'scope': scope, 'confirm': scope, **extra})
    assert not (isinstance(out, tuple) and out[1] >= 400), out
    return out


def test_removed_before_is_evidence_not_inference(palace_env):
    """A fresh palace pointed at ANY classic database has nothing to call
    removed (the 28-row incident). After an import the key is recorded;
    clearing the ledger keeps the record; a classic row whose text changed
    since is new again, not removed."""
    env = palace_env
    assert env.import_tools.preview(env.config)['removed'] == 0
    env.import_tools.start(env.config, sync=True)
    conn = _mind_conn(env)
    assert conn.execute("SELECT COUNT(*) FROM import_seen WHERE src = 'run'").fetchone()[0] == 11
    cid = conn.execute("SELECT id FROM chunks WHERE content = 'space-format memory'").fetchone()[0]
    conn.execute('DELETE FROM chunks WHERE id = ?', (cid,))
    conn.commit()
    conn.close()
    assert _classes(env)['v2:memories:1'] == 'removed'
    _run_maintenance(env, 'clear_ledger')
    assert _classes(env)['v2:memories:1'] == 'removed'              # the ledger is not the evidence
    src = sqlite3.connect(env.user_dir / 'memory.db')
    src.execute("UPDATE memories SET content = 'space-format memory, edited since' WHERE id = 1")
    src.commit()
    src.close()
    assert _classes(env)['v2:memories:1'] == 'new'                  # not the row this palace saw


def test_tester_resets_make_rows_new_again(palace_env):
    """wipe_scope and clear_layer exist to re-import: their rows must read
    new on the Import tab, never 'removed before'."""
    env = palace_env
    env.import_tools.start(env.config, sync=True)
    _run_maintenance(env, 'clear_layer', layer='events')
    cls = _classes(env)
    assert cls['v2:memories:1'] == 'new' and cls['v2:people:1'] == 'imported'
    _run_maintenance(env, 'wipe_scope')
    cls = _classes(env)
    assert cls['v2:people:1'] == 'new' and cls['v2:knowledge:1'] == 'new'
    assert cls['v2:memories:2'] == 'imported'                        # the work scope kept its rows
    assert env.import_tools.preview(env.config)['removed'] == 0


def test_goal_deletes_tombstone_and_notes_follow_their_parent(palace_env):
    env = palace_env
    _build_goals_db(env.user_dir / 'goals.db')
    env.import_tools.start(env.config, sync=True, what='goals')
    assert {k: v for k, v in _classes(env).items() if k.startswith('v2:goal')} == {
        'v2:goal:1': 'imported', 'v2:goal:2': 'imported', 'v2:goalnote:1': 'imported'}
    from plugins.mindpalace.tools import goal_tools
    conn = _mind_conn(env)
    gid = conn.execute("SELECT id FROM chunks WHERE content = 'learn the cello'").fetchone()[0]
    conn.close()
    assert goal_tools._delete('default', gid)[1]
    cls = _classes(env)
    assert cls['v2:goal:1'] == cls['v2:goal:2'] == cls['v2:goalnote:1'] == 'tombstoned'
    p = env.import_tools.preview(env.config)['stores']['goals']
    assert p['pending'] == 0 and p['tombstoned'] == 3      # no note nudging forever


def test_note_under_a_removed_goal_reads_removed_not_new(palace_env):
    env = palace_env
    _build_goals_db(env.user_dir / 'goals.db')
    env.import_tools.start(env.config, sync=True, what='goals')
    conn = _mind_conn(env)
    conn.execute("DELETE FROM chunks WHERE content IN ('learn the cello', 'first lesson booked')")
    conn.commit()
    conn.close()
    cls = _classes(env)
    assert cls['v2:goal:1'] == 'removed' and cls['v2:goalnote:1'] == 'removed'
    env.import_tools.start(env.config, sync=True, what='goals', include_removed=True)
    conn = _mind_conn(env)
    g = conn.execute("SELECT id FROM chunks WHERE content = 'learn the cello'").fetchone()[0]
    n = conn.execute("SELECT json_extract(meta, '$.progress_of') FROM chunks "
                     "WHERE content = 'first lesson booked'").fetchone()[0]
    conn.close()
    assert n == g                                                    # hierarchy back together


def test_scrub_tombstones_only_what_it_deleted(palace_env):
    env = palace_env
    from plugins.mindpalace.routes import import_routes
    env.import_tools.start(env.config, sync=True)
    conn = _mind_conn(env)
    conn.execute("DELETE FROM chunks WHERE content = 'space-format memory'")
    conn.commit()
    conn.close()
    src = sqlite3.connect(env.user_dir / 'memory.db')
    src.execute("DELETE FROM memories WHERE id = 1")   # gone from the source already
    src.commit()
    src.close()
    assert env.import_tools.preview(env.config)['removed'] == 0
    out = import_routes.scrub(body={'scope': 'default', 'confirm': 'default'})
    assert out['success'] and out['scrubbed'] == 0
    conn = _mind_conn(env)
    assert conn.execute("SELECT COUNT(*) FROM import_tombstones").fetchone()[0] == 0
    conn.close()


def test_her_import_goes_through_the_tabs_door(palace_env):
    """import_v2 runs via start(): the tab's status sees it and a second
    run while one is live is a refusal, not a success message."""
    env = palace_env
    out, ok = env.import_tools.execute('import_v2', {'what': 'all'}, env.config)
    assert ok and '6 copied' in out
    assert env.import_tools.status()['result'] == out
    env.import_tools._run_state['running'] = True
    try:
        out, ok = env.import_tools.execute('import_v2', {'what': 'all'}, env.config)
        assert not ok and 'already running' in out
    finally:
        env.import_tools._run_state['running'] = False


def test_no_classic_databases_means_no_run_and_no_row(palace_env, monkeypatch):
    env = palace_env
    import core.notify as notify
    from contextlib import contextmanager
    rows = []

    @contextmanager
    def _prog(*a, **k):
        rows.append(a)
        yield types.SimpleNamespace(update=lambda *a, **k: None, text=lambda *a, **k: None)
    monkeypatch.setattr(notify, 'progress', _prog)
    for f in ('memory.db', 'knowledge.db'):
        (env.user_dir / f).unlink()
    msg, ok = env.import_tools.start(env.config, sync=True)
    assert not ok and 'nothing to import' in msg and rows == []


def test_nudge_fires_at_boot_only(palace_env, monkeypatch):
    env = palace_env
    from plugins.mindpalace.hooks import ready
    calls = []
    monkeypatch.setattr(env.import_tools, 'nudge_if_pending', lambda cfg: calls.append(1))
    ready.plugins_ready(types.SimpleNamespace(metadata={'reason': 'toggle', 'plugin': 'discord'}))
    ready.plugins_ready(types.SimpleNamespace(metadata={'reason': 'reload'}))
    assert calls == []
    ready.plugins_ready(types.SimpleNamespace(metadata={'reason': 'scan'}))
    assert calls == [1]
    ready.plugins_ready(types.SimpleNamespace(metadata={'reason': 'toggle', 'plugin': 'mindpalace'}))
    assert calls == [1, 1]                                  # the palace's own switch: the one swap that matters (B6)


def test_import_drops_her_today_stamp(palace_env):
    """A classic row that opens with the date she last saw (chats span days)
    arrives without it; the copied vector was for the stamped text, so the
    provenance triple is NULLed for the backfill to re-embed (2026-10-31)."""
    env = palace_env
    src = sqlite3.connect(env.user_dir / "memory.db")
    src.execute("INSERT INTO memories (content, timestamp, scope, embedding, "
                "embedding_provider, embedding_dim) VALUES (?, ?, ?, ?, ?, ?)",
                ("March 3 2026: today we fixed the bug", "2026-03-05 14:30:00",
                 "default", _EMB_BLOB, "provX", 4))
    src.commit()
    src.close()
    out, ok = env.import_tools.execute("import_v2", {"what": "all"}, env.config)
    assert ok, out
    conn = _mind_conn(env)
    row = conn.execute("SELECT content, embedding, embedding_provider, embedding_dim "
                       "FROM chunks WHERE content LIKE '%fixed the bug%'").fetchone()
    conn.close()
    assert row == ('today we fixed the bug', None, None, None)


# ─── v3 rung 3I-2: the import is the ONE door out of classic memory ──────────

def _edit_classic(env, sql, args=()):
    src = sqlite3.connect(env.user_dir / 'memory.db')
    src.execute(sql, args)
    src.commit()
    src.close()


def _events(env):
    conn = _mind_conn(env)
    rows = [r[0] for r in conn.execute("SELECT content FROM chunks WHERE layer = 'events' ORDER BY id")]
    conn.close()
    return rows


def test_a_row_changed_in_the_old_database_after_its_import_comes_in_again_beside_the_copy(palace_env):
    """'Imported' was the key alone. An install that tried the palace, went
    back to classic and kept writing lost every later edit: the row read as
    imported and was skipped, with no word said."""
    env = palace_env
    env.import_tools.start(env.config, sync=True)
    assert len(_events(env)) == 6 and env.import_tools.preview(env.config)['verified']
    _edit_classic(env, "UPDATE memories SET content = 'space-format memory, and the kettle is blue now' WHERE id = 1")
    p = env.import_tools.preview(env.config)
    assert (p['changed'], p['pending'], p['verified']) == (1, 1, False)
    env.import_tools.start(env.config, sync=True)
    text = env.import_tools.status()['result']
    assert '1 had changed in the old database' in text and 'nothing here was overwritten' in text
    rows = _events(env)
    assert len(rows) == 7 and 'space-format memory' in rows
    assert 'space-format memory, and the kettle is blue now' in rows
    p = env.import_tools.preview(env.config)
    assert (p['changed'], p['pending'], p['verified']) == (0, 0, True)
    env.import_tools.start(env.config, sync=True)                   # and only once
    assert len(_events(env)) == 7
    _edit_classic(env, "UPDATE memories SET content = 'space-format memory, and the kettle is red' WHERE id = 1")
    env.import_tools.start(env.config, sync=True)                   # a second edit is a third row
    assert len(_events(env)) == 8


def test_another_database_whose_ids_repeat_is_not_read_as_already_imported(palace_env):
    """A restored older classic database, or a different one put in its place."""
    env = palace_env
    env.import_tools.start(env.config, sync=True)
    (env.user_dir / 'memory.db').unlink()
    src = sqlite3.connect(env.user_dir / 'memory.db')
    src.execute('CREATE TABLE memories (id INTEGER PRIMARY KEY, content TEXT NOT NULL, '
                "timestamp DATETIME, scope TEXT NOT NULL DEFAULT 'default')")
    src.executemany('INSERT INTO memories (id, content, timestamp) VALUES (?, ?, ?)',
                    [(i, f'a different memory {i}', '2026-04-01 10:00:00') for i in (1, 2, 3)])
    src.commit()
    src.close()
    assert env.import_tools.preview(env.config)['changed'] == 3
    env.import_tools.start(env.config, sync=True)
    rows = _events(env)
    assert len(rows) == 9 and all(f'a different memory {i}' in rows for i in (1, 2, 3))
    assert 'space-format memory' in rows                            # what was here stays


def test_a_private_turns_memory_stays_private(palace_env):
    """Classic kept one mark of a private turn: no vector, on purpose
    (KEPT_NEAR). Every imported row was stamped public, so a cloud model
    was shown what a private model had written."""
    from core.embeddings import KEPT_NEAR
    env = palace_env
    _edit_classic(env, "INSERT INTO memories (content, timestamp, scope, embedding_provider) "
                       "VALUES ('said to the private model only', '2026-03-09 10:00:00', 'default', ?)", (KEPT_NEAR,))
    env.import_tools.start(env.config, sync=True)
    conn = _mind_conn(env)
    marks = dict(conn.execute("SELECT content, wr_private FROM chunks WHERE layer = 'events'"))
    conn.close()
    assert marks.pop('said to the private model only') == 1
    assert set(marks.values()) == {0}


def test_nothing_a_classic_row_held_is_dropped(palace_env):
    env = palace_env
    env.import_tools.start(env.config, sync=True)
    conn = _mind_conn(env)
    meta = json.loads(conn.execute("SELECT meta FROM chunks WHERE content = 'space-format memory'").fetchone()[0])
    assert meta['classic'] == {'context': 'ctx', 'importance': 5, 'keywords': 'kw'}
    assert conn.execute("SELECT importance FROM chunks WHERE content = 'space-format memory'").fetchone()[0] is None, \
        "classic's 1-10 number was put on the palace's own scale"
    conn.close()


def test_who_may_reach_her_by_email_and_phone_survives_the_import(palace_env):
    """Through the door email and Twilio use (core.contacts), not the chunk's
    meta: the provider reads entities.meta.fields."""
    env = palace_env
    src = sqlite3.connect(env.user_dir / 'knowledge.db')
    src.execute("INSERT INTO people (name, email, phone, scope, email_whitelisted, call_whitelisted) "
                "VALUES ('Ada Example', 'ada@example.com', '+15550100', 'default', 1, 1)")
    src.execute("INSERT INTO people (name, email, scope, email_whitelisted, call_whitelisted) "
                "VALUES ('Bo Example', 'bo@example.com', 'default', 0, 0)")
    src.commit()
    src.close()
    env.import_tools.start(env.config, sync=True)
    from core import contacts
    contacts.register_provider('mindpalace', env.palace_tools._get_people_provider)
    try:
        people = {p['name']: p for p in contacts.get_people('default')}
    finally:
        contacts.unregister_provider('mindpalace') if hasattr(contacts, 'unregister_provider') else None
    assert (people['Ada Example']['email_whitelisted'], people['Ada Example']['call_whitelisted']) == (True, True)
    assert people['Ada Example']['email'] == 'ada@example.com' and people['Ada Example']['phone'] == '+15550100'
    assert (people['Bo Example']['email_whitelisted'], people['Bo Example']['call_whitelisted']) == (False, False)


def test_the_old_books_tick_does_not_land_over_an_address_the_palace_already_holds(palace_env):
    """The palace's own fields win over the old store's. The old tick came
    along all the same and sat over the palace's address: one it was never
    given for (a tick is for ONE address, palace_tools.honest_ticks)."""
    env = palace_env
    pt = env.palace_tools
    assert pt._ensure_db()
    with pt._get_connection() as conn:
        cur = conn.cursor()
        eid = pt.upsert_entity(cur, 'Ada Example', 'default', kind='person')
        cur.execute('UPDATE entities SET meta = ? WHERE id = ?',
                    (json.dumps({'fields': {'email': 'ada@new.example'}}), eid))
        conn.commit()
    src = sqlite3.connect(env.user_dir / 'knowledge.db')
    src.execute("INSERT INTO people (name, email, phone, scope, email_whitelisted, call_whitelisted) "
                "VALUES ('Ada Example', 'ada@old.example', '+15550100', 'default', 1, 1)")
    src.commit()
    src.close()
    env.import_tools.start(env.config, sync=True)
    with pt._get_connection() as conn:
        f = json.loads(conn.execute("SELECT meta FROM entities WHERE name = 'Ada Example'").fetchone()[0])['fields']
    assert f['email'] == 'ada@new.example' and f['allow_email'] is False    # the palace's address, and no leave for it
    assert f['phone'] == '+15550100' and f['allow_call'] is True            # the number came whole from the old book


def test_the_old_databases_are_not_scrubbed_while_rows_in_them_still_wait(palace_env):
    env = palace_env
    from plugins.mindpalace.routes import import_routes
    env.import_tools.start(env.config, sync=True)
    conn = _mind_conn(env)
    conn.execute("DELETE FROM chunks WHERE content = 'space-format memory'")       # removed here: scrub has something to do
    conn.commit()
    conn.close()
    _edit_classic(env, "INSERT INTO memories (content, timestamp, scope) VALUES ('not brought across yet', '2026-05-01 10:00:00', 'default')")
    out = import_routes.scrub(body={'scope': 'default', 'confirm': 'default'})
    assert out[1] == 409 and 'import them first' in out[0]['error']
    src = sqlite3.connect(env.user_dir / 'memory.db')
    assert src.execute("SELECT COUNT(*) FROM memories WHERE content = 'space-format memory'").fetchone()[0] == 1
    src.close()
    env.import_tools.start(env.config, sync=True)
    assert import_routes.scrub(body={'scope': 'default', 'confirm': 'default'})['success']


def test_the_library_files_classic_knowledge_before_the_import_copies_it(palace_env, monkeypatch):
    """The one-click import starts the moment the palace is on; the Library's
    own migration ran 15 s later and filed the same knowledge a second time."""
    env = palace_env
    from plugins.mindpalace.tools import library
    order = []
    monkeypatch.setattr(library, 'migrate_all', lambda force=False: order.append('library'))
    real = library._existing_import_keys
    monkeypatch.setattr(library, '_existing_import_keys', lambda: (order.append('keys'), real())[1])
    env.import_tools.start(env.config, what='knowledge', sync=True)
    assert order[:2] == ['library', 'keys']
    order.clear()
    env.import_tools.start(env.config, what='memories', sync=True)
    assert 'library' not in order


# ─── v3 rung 3I: two things an import leaves for the person to look at ───────

def _add_knowledge(env, tab, scope, text):
    src = sqlite3.connect(env.user_dir / 'knowledge.db')
    cur = src.execute("INSERT INTO knowledge_tabs (name, type, scope) VALUES (?, 'user', ?)", (tab, scope))
    src.execute("INSERT INTO knowledge_entries (tab_id, content, chunk_index, created_at, updated_at) "
                "VALUES (?, ?, 0, '2026-02-01 10:00:00', '2026-02-01 10:00:00')", (cur.lastrowid, text))
    src.commit()
    src.close()


def _add_goal(env, title, scope, note=None):
    src = sqlite3.connect(env.user_dir / 'goals.db')
    cur = src.execute("INSERT INTO goals (title, status, priority, scope, created_at) "
                      "VALUES (?, 'active', 'medium', ?, '2026-02-02 10:00:00')", (title, scope))
    if note:
        src.execute("INSERT INTO goal_progress (goal_id, note, created_at) VALUES (?, ?, '2026-02-03 10:00:00')",
                    (cur.lastrowid, note))
    src.commit()
    src.close()


def test_goals_and_knowledge_that_no_chat_reads_are_named(palace_env, monkeypatch):
    """Classic gave a chat a scope per store; the palace reads every layer from
    the chat's memory scope. What sits under a name no chat has is in the
    palace and seen by nobody: the scope is named, before the import and after."""
    env = palace_env
    it = env.import_tools
    _build_goals_db(env.user_dir / 'goals.db')                       # two goals + a note, scope default
    _add_goal(env, 'restore the lathe', 'workshop', note='ordered the belt')
    _add_goal(env, 'a goal every chat sees', 'global')
    _add_knowledge(env, 'House rules', 'global', 'shoes off at the door')
    monkeypatch.setattr(it, '_memory_scopes_read', lambda: {'default'})
    want = [{'scope': 'global', 'goals': 0, 'knowledge': 1},         # goals: every chat's overlay. The Library has none.
            {'scope': 'workshop', 'goals': 1, 'knowledge': 0}]       # the goal, not its progress note
    assert it.preview(env.config)['unread_scopes'] == want           # said before anything is copied
    it.start(env.config, sync=True)
    assert it.preview(env.config)['unread_scopes'] == want           # and still true once it is all across
    said = it.status()['result']
    assert "'global', 'workshop'" in said and 'read by no chat' in said
    monkeypatch.setattr(it, '_memory_scopes_read', lambda: {'default', 'workshop', 'global'})
    assert it.preview(env.config)['unread_scopes'] == []             # a chat was pointed there: nothing to say
    monkeypatch.setattr(it, '_memory_scopes_read', lambda: None)
    assert it.preview(env.config)['unread_scopes'] is None           # nobody to ask is not "none are unread"
    assert not any('read by no chat' in line for line in it.look_lines(it.preview(env.config)))


def test_a_scope_deleted_from_the_palace_is_not_called_unread(palace_env, monkeypatch):
    env = palace_env
    it = env.import_tools
    _build_goals_db(env.user_dir / 'goals.db')
    _add_goal(env, 'restore the lathe', 'workshop')
    monkeypatch.setattr(it, '_memory_scopes_read', lambda: {'default'})
    it.start(env.config, sync=True)
    with env.palace_tools._get_connection() as conn:
        it.mute_scope(conn.cursor(), 'workshop')                     # the person deleted that scope here, on purpose
        conn.commit()
    assert it.preview(env.config)['unread_scopes'] == []


def test_the_scopes_somebody_reads_are_the_readable_chats_and_the_personas(monkeypatch):
    from plugins.mindpalace.tools import import_tools as it
    import core.api_fastapi as af
    from core.personas.persona_manager import persona_manager
    settings = {'desk': {'memory_scope': 'work'}, 'attic': {'memory_scope': 'none'}, 'diary': None}   # None: sealed
    sm = types.SimpleNamespace(list_chat_files=lambda: [{'name': n} for n in settings],
                               read_chat_settings=lambda name: settings[name])
    monkeypatch.setattr(af, 'get_system', lambda: types.SimpleNamespace(llm_chat=types.SimpleNamespace(session_manager=sm)))
    monkeypatch.setattr(persona_manager, 'get_all', lambda: {'smith': {'settings': {'memory_scope': 'forge'}},
                                                             'plain': {'settings': {}}})
    assert it._memory_scopes_read() == {'work', 'none', 'forge'}
    monkeypatch.setattr(af, 'get_system', lambda: None)                                # the app is not up
    assert it._memory_scopes_read() is None


def test_people_whose_old_details_the_palace_does_not_hold_are_counted_and_named(palace_env, monkeypatch):
    """The palace's own fields win at import and either side may be edited
    later. Nothing brings them in line, so it is said: how many, which
    details, who. The names stay on the tab; a run's summary has the count."""
    env = palace_env
    it = env.import_tools
    monkeypatch.setattr(it, '_memory_scopes_read', lambda: None)
    src = sqlite3.connect(env.user_dir / 'knowledge.db')
    src.execute("INSERT INTO people (name, email, phone, scope) VALUES ('Ada Example', 'ada@example.com', '+15550100', 'default')")
    src.execute("INSERT INTO people (name, email, scope) VALUES ('Bo Example', 'bo@example.com', 'default')")
    src.commit()
    src.close()
    assert it.preview(env.config)['people_differ']['count'] == 0     # nothing imported: nothing to compare
    it.start(env.config, sync=True)
    base = it.preview(env.config)['people_differ']
    assert base['count'] == 1 and set(base['fields']) == {'relationship', 'notes'}    # the seed's two rows with one name became ONE person: the second row's details were not taken
    assert 'Ada Example' not in base['names'] and 'Bo Example' not in base['names']   # copied whole: no difference

    src = sqlite3.connect(env.user_dir / 'knowledge.db')
    src.execute("UPDATE people SET email = 'ada@new.example', email_whitelisted = 1 WHERE name = 'Ada Example'")   # the old book was edited afterwards
    src.commit()
    src.close()
    with env.palace_tools._get_connection() as conn:                                  # and a detail added in the palace alone
        row = conn.execute("SELECT id, meta FROM entities WHERE name = 'Bo Example'").fetchone()
        meta = json.loads(row[1] or '{}')
        meta.setdefault('fields', {})['address'] = '1 Example Lane'
        conn.execute('UPDATE entities SET meta = ? WHERE id = ?', (json.dumps(meta), row[0]))
        conn.commit()
    now = it.preview(env.config)['people_differ']
    assert now['count'] == base['count'] + 1 and 'Ada Example' in now['names'] and 'Bo Example' not in now['names']
    assert now['fields']['email'] == 1 and now['fields']['may email'] == 1
    lines = it.look_lines(it.preview(env.config))
    assert any(line.startswith('2 people have details in the old book') for line in lines)
    assert 'Ada Example' not in ' '.join(lines), "a summary is kept and may be logged: names stay on the tab"
    assert it.preview(env.config)['pending'] == 0, "a person's changed detail is not a row waiting to be imported"


def test_done_with_import_is_reopened_when_the_engine_changes(palace_env, monkeypatch):
    """An install that tried the palace, pressed "done with Import", went back
    to classic and kept writing: when Mind Palace takes over for good, that
    old "done" would hide the tab and silence the reminder over rows that were
    never imported. Core calls reopen() at that moment."""
    env = palace_env
    it = env.import_tools
    import core.api_fastapi  # noqa: F401
    import core.routes.plugins as routes
    from core.plugin_loader import plugin_loader
    stored, nudged = {'import_finished': True}, []
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: dict(stored))
    monkeypatch.setattr(routes, 'patch_plugin_settings', lambda name, patch: stored.update(patch) or dict(stored))
    monkeypatch.setattr(it, 'nudge_if_pending', lambda config: nudged.append(it.import_finished()))
    it.reopen(env.config)
    assert stored == {'import_finished': False} and nudged == [False]      # the reminder is asked AFTER the switch is back
    writes = []
    monkeypatch.setattr(routes, 'patch_plugin_settings', lambda name, patch: writes.append(patch))
    it.reopen(env.config)
    assert writes == [] and nudged == [False, False]                       # nothing to put back: nothing is written


def test_the_boot_nudge_looks_in_every_persons_palace_as_them(palace_env, monkeypatch):
    """v3 rung 4-11a: the loader's ready call is made with nobody acting."""
    from core import acting
    env = palace_env
    seen = []
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    monkeypatch.setattr(env.import_tools, 'import_finished', lambda: False)
    monkeypatch.setattr(env.import_tools, 'preview',
                        lambda config: seen.append((acting.person(), acting.who().door)) or
                        {'pending': 0, 'stores': {}})
    assert acting.nobody(env.import_tools.nudge_if_pending)(env.config) is None
    assert seen == [('alice', 'boot'), ('bob', 'boot')]
