"""knowledge.db is core's own file (core/knowledge_db.py): every chat's attached
documents live there, whatever the memory engine. v3 rung 3, step 3A: chat
documents no longer import the classic memory plugin."""
import ast
import sqlite3
import sys
from pathlib import Path

import pytest

from core import knowledge_db as kdb

ROOT = Path(__file__).resolve().parent.parent

# The shared tables exactly as the classic plugin built them on an empty file
# the day before this step (captured from that code, whitespace squeezed). A
# file from any earlier version has these, so nothing is rewritten on upgrade.
BEFORE = {
    "index idx_entries_tab": "CREATE INDEX idx_entries_tab ON knowledge_entries(tab_id)",
    "index idx_tabs_scope": "CREATE INDEX idx_tabs_scope ON knowledge_tabs(scope)",
    "table knowledge_entries": "CREATE TABLE knowledge_entries ( id INTEGER PRIMARY KEY AUTOINCREMENT, tab_id INTEGER NOT NULL REFERENCES knowledge_tabs(id) ON DELETE CASCADE, content TEXT NOT NULL, chunk_index INTEGER DEFAULT 0, source_filename TEXT, embedding BLOB, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP , embedding_provider TEXT, embedding_dim INTEGER)",
    "table knowledge_fts": "CREATE VIRTUAL TABLE knowledge_fts USING fts5( content, content=knowledge_entries, content_rowid=id )",
    "table knowledge_scopes": "CREATE TABLE knowledge_scopes ( name TEXT PRIMARY KEY, created DATETIME DEFAULT CURRENT_TIMESTAMP )",
    "table knowledge_tabs": "CREATE TABLE knowledge_tabs ( id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, description TEXT, type TEXT NOT NULL DEFAULT 'user', scope TEXT NOT NULL DEFAULT 'default', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(name, scope) )",
    "trigger knowledge_fts_delete": "CREATE TRIGGER knowledge_fts_delete AFTER DELETE ON knowledge_entries BEGIN INSERT INTO knowledge_fts(knowledge_fts, rowid, content) VALUES ('delete', old.id, old.content); END",
    "trigger knowledge_fts_insert": "CREATE TRIGGER knowledge_fts_insert AFTER INSERT ON knowledge_entries BEGIN INSERT INTO knowledge_fts(rowid, content) VALUES (new.id, new.content); END",
    "trigger knowledge_fts_update": "CREATE TRIGGER knowledge_fts_update AFTER UPDATE OF content ON knowledge_entries BEGIN INSERT INTO knowledge_fts(knowledge_fts, rowid, content) VALUES ('delete', old.id, old.content); INSERT INTO knowledge_fts(rowid, content) VALUES (new.id, new.content); END",
}
CLASSIC_ADDS = {
    "index idx_people_name_scope": "CREATE UNIQUE INDEX idx_people_name_scope ON people(LOWER(name), scope)",
    "index idx_people_scope": "CREATE INDEX idx_people_scope ON people(scope)",
    "table people": "CREATE TABLE people ( id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, relationship TEXT, phone TEXT, email TEXT, address TEXT, notes TEXT, scope TEXT NOT NULL DEFAULT 'default', embedding BLOB, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP , email_whitelisted INTEGER DEFAULT 0, call_whitelisted INTEGER DEFAULT 0, embedding_provider TEXT, embedding_dim INTEGER)",
    "table people_scopes": "CREATE TABLE people_scopes ( name TEXT PRIMARY KEY, created DATETIME DEFAULT CURRENT_TIMESTAMP )",
}


def _schema(path):
    """What the file holds, without the search index's own shadow tables."""
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND name NOT IN "
                            "('knowledge_fts_config', 'knowledge_fts_data', 'knowledge_fts_docsize', 'knowledge_fts_idx')").fetchall()
    return {f"{t} {n}": ' '.join((s or '').split()) for t, n, s in rows}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(kdb, '_db_path', tmp_path / 'knowledge.db')
    return tmp_path / 'knowledge.db'


def test_core_alone_builds_the_tables_exactly_as_they_were(db):
    kdb.ensure()
    assert _schema(db) == BEFORE
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == 'wal'
        assert [r[0] for r in conn.execute("SELECT name FROM knowledge_scopes")] == ['default']


def _old_file(path):
    """A knowledge.db as the classic plugin made it, from the statements above:
    the shared tables and its own people tables."""
    made = {**BEFORE, **CLASSIC_ADDS}
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        for kind in ('table', 'index', 'trigger'):           # tables first: the rest are built on them
            for key in sorted(k for k in made if k.startswith(kind + ' ')):
                conn.execute(made[key])
        conn.execute("INSERT INTO knowledge_scopes (name) VALUES ('default')")
        conn.execute("INSERT INTO people_scopes (name) VALUES ('default')")


def test_opening_a_file_from_before_changes_nothing_in_it(db):
    """A file the old code made, with a document and an ordinary tab in it."""
    _old_file(db)
    assert _schema(db) == {**BEFORE, **CLASSIC_ADDS}
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO knowledge_scopes (name) VALUES ('__rag__:desk')")
        conn.execute("INSERT INTO knowledge_tabs (name, description, type, scope) VALUES ('notes.txt', '{}', 'user', '__rag__:desk')")
        conn.execute("INSERT INTO knowledge_entries (tab_id, content, chunk_index) VALUES (1, 'the kettle is blue', 0)")
        conn.execute("INSERT INTO people (name, scope) VALUES ('Ada', 'default')")
    before = (_schema(db), sqlite3.connect(db).execute("SELECT * FROM knowledge_entries").fetchall())
    kdb._ready.discard(str(db))                             # another process, another day
    with kdb.connection() as conn:
        found = conn.execute("SELECT rowid FROM knowledge_fts WHERE knowledge_fts MATCH 'kettle'").fetchall()
        people = conn.execute("SELECT name FROM people").fetchall()
    assert found == [(1,)] and people == [('Ada',)]
    assert (_schema(db), sqlite3.connect(db).execute("SELECT * FROM knowledge_entries").fetchall()) == before


def test_two_files_are_each_checked_and_the_override_is_never_written(tmp_path, monkeypatch):
    one, two = tmp_path / 'a' / 'knowledge.db', tmp_path / 'b' / 'knowledge.db'
    for f in (one, two, one):
        monkeypatch.setattr(kdb, '_db_path', f)
        with kdb.connection() as conn:
            conn.execute("INSERT INTO knowledge_scopes (name) VALUES (?)", (f.parent.name + str(len(kdb._ready)),))
            conn.commit()
        assert kdb._db_path == f
    assert {str(one), str(two)} <= kdb._ready
    names = lambda f: {r[0] for r in sqlite3.connect(f).execute("SELECT name FROM knowledge_scopes")}
    assert not (names(one) - {'default'}) & (names(two) - {'default'})
    monkeypatch.setattr(kdb, '_db_path', None)
    from core import paths
    assert kdb.path() == paths.user('knowledge.db') and kdb._db_path is None      # production asks the registry, every time


def test_scopes_create_rename_delete(db):
    assert kdb.create_scope('__rag__:desk') and kdb.create_scope('__rag__:desk')
    with kdb.connection() as conn:
        conn.execute("INSERT INTO knowledge_tabs (name, scope) VALUES ('a.txt', '__rag__:desk')")
        conn.execute("INSERT INTO knowledge_entries (tab_id, content) VALUES (1, 'one'), (1, 'two')")
        conn.commit()
    assert kdb.rename_scope('__rag__:nobody', '__rag__:x') is True          # nothing to move
    assert kdb.create_scope('__rag__:taken') and kdb.rename_scope('__rag__:desk', '__rag__:taken') is False
    assert kdb.rename_scope('__rag__:desk', '__rag__:study') is True
    assert kdb.rename_scope('default', 'x') is False and kdb.delete_scope('default') == {"error": "Cannot delete the default scope"}
    assert kdb.delete_scope('__rag__:study') == {"deleted_tabs": 1, "deleted_entries": 2}
    with kdb.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM knowledge_entries").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM knowledge_fts").fetchone()[0] == 0


def test_a_chats_documents_work_with_no_classic_plugin_to_import(db, tmp_path, monkeypatch):
    """The step's point: attach, list, read back, rename the chat, delete it,
    with `plugins.memory` impossible to import."""
    import core.documents as docs
    for name in [n for n in sys.modules if n == 'plugins.memory' or n.startswith('plugins.memory.')]:
        monkeypatch.setitem(sys.modules, name, None)        # `import plugins.memory...` raises ImportError
    monkeypatch.setitem(sys.modules, 'plugins.memory', None)
    monkeypatch.setattr(kdb, 'embedder', lambda: None)
    monkeypatch.setattr(docs, '_dir', lambda: tmp_path / 'documents')
    monkeypatch.setattr(docs, '_heal_later', lambda chat: None)
    monkeypatch.setattr(docs, '_changed', lambda chat: None)
    with pytest.raises(ImportError):
        import plugins.memory.tools.knowledge_tools  # noqa: F401
    docs.add('desk', 'notes.txt', b'The kettle is blue.\n\nThe lamp is green.')
    assert [d['filename'] for d in docs.listing('desk')] == ['notes.txt']
    docs.rename_chat('desk', 'study')
    assert docs.listing('desk') == [] and [d['filename'] for d in docs.listing('study')] == ['notes.txt']
    assert docs.remove('study', 'notes.txt') is True and docs.listing('study') == []


# ── core and the classic plugin ──

def _imports_classic(py):
    """An import of it, or its module name as a string (importlib takes one)."""
    try:
        tree = ast.parse(py.read_text(encoding='utf-8'))
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or '').startswith('plugins.memory'):
            return True
        if isinstance(node, ast.Import) and any(a.name.startswith('plugins.memory') for a in node.names):
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith('plugins.memory'):
            return True
    return False


def test_nothing_shipped_imports_the_classic_plugin():
    """The list that only shrank is empty (v3 rung 3I): the classic plugin left
    core, and neither core nor a shipped plugin reaches for it, by import or by
    module name. Someone who still runs a copy of it gets its tools and nothing
    of core's: it registers itself where core offers a registry (core.contacts)."""
    found = set()
    for py in list((ROOT / 'core').rglob('*.py')) + [ROOT / 'sapphire.py', ROOT / 'main.py'] + list((ROOT / 'tools').glob('*.py')):
        rel = py.relative_to(ROOT).as_posix()
        if '/tests/' in rel:
            continue
        if _imports_classic(py):
            found.add(rel)
    assert found == set(), f"the classic plugin is reached from: {found}"
    assert not (ROOT / 'core' / 'plugins' / 'memory' / 'plugin.json').exists()


def test_a_copy_of_the_classic_plugin_may_be_installed_under_its_old_name():
    from core.plugin_loader import core_name_collision
    assert core_name_collision('memory') is None
    assert core_name_collision('mindpalace')                 # a shipped plugin's name is still refused


def test_a_test_that_points_the_old_name_at_a_file_is_told():
    """Root conftest: `_db_path` on a classic knowledge module is gone, and
    setting it (raising=False would hide that) fails the test that did."""
    src = (ROOT / 'conftest.py').read_text(encoding='utf-8')
    assert "assert not hasattr(knowledge_tools, '_db_path')" in src
    assert "monkeypatch.setattr('core.knowledge_db._db_path', here / 'knowledge.db')" in src


# ── core never opens a memory engine's files (step 3B: not on an install that
#    does not run classic memory; step 3I: not at all) ──

class _Untouched:
    """Stands where a classic tool module would be. Asking it for anything
    fails the test, through any `except Exception` in the caller."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attr):
        if attr.startswith('__'):
            raise AttributeError(attr)                       # the import system's own questions
        pytest.fail(f"core reached for {self._name}.{attr}: the classic engine is not core's to ask")


@pytest.fixture
def no_classic(tmp_path, monkeypatch):
    """Whatever engine runs, and whether or not a classic plugin can be
    imported here (it is not in core since v3 rung 3I; a copy may be
    installed), core must not ask it for anything: every name core knew it by
    answers with a failure."""
    import types
    monkeypatch.setattr(kdb, '_db_path', tmp_path / 'knowledge.db')
    tools = types.ModuleType('plugins.memory.tools')
    for leaf in ('memory_tools', 'goals_tools', 'knowledge_tools'):
        trap = _Untouched(f'plugins.memory.tools.{leaf}')
        setattr(tools, leaf, trap)
        monkeypatch.setitem(sys.modules, f'plugins.memory.tools.{leaf}', trap)
    package = types.ModuleType('plugins.memory')
    package.tools = tools
    monkeypatch.setitem(sys.modules, 'plugins.memory', package)
    monkeypatch.setitem(sys.modules, 'plugins.memory.tools', tools)
    return tmp_path


def test_the_trap_itself_works(no_classic):
    """Core's own way of asking, so a pass above means "did not ask"."""
    from plugins.memory.tools import memory_tools as mt
    with pytest.raises(BaseException, match='not core.s to ask'):
        try:
            mt._get_connection()
        except Exception:                                    # what core wraps such a call in
            pass
    with pytest.raises(BaseException, match='not core.s to ask'):
        from plugins.memory.tools.knowledge_tools import get_people  # noqa: F401


class _Emb:
    available, provider_id, dimension, is_far = True, 'local:test', 3, False     # near: text does not leave this machine

    def embed(self, texts, prefix=None):
        import numpy as np
        return np.ones((len(texts), 3), dtype='float32')


def _a_document(chat='desk'):
    with kdb.connection() as conn:
        conn.execute("INSERT OR IGNORE INTO knowledge_scopes (name) VALUES (?)", (f'__rag__:{chat}',))
        cur = conn.execute("INSERT INTO knowledge_tabs (name, description, scope) VALUES ('notes.txt', '{}', ?)", (f'__rag__:{chat}',))
        conn.executemany("INSERT INTO knowledge_entries (tab_id, content, chunk_index) VALUES (?, ?, ?)",
                         [(cur.lastrowid, 'the kettle is blue', 0), (cur.lastrowid, 'the lamp is green', 1)])
        conn.commit()


def test_the_embeddings_report_counts_documents_and_opens_no_classic_file(no_classic, monkeypatch):
    import core.embeddings as emb
    _a_document()
    with kdb.connection() as conn:
        conn.execute("UPDATE knowledge_entries SET embedding = x'00', embedding_provider = 'local:test', embedding_dim = 3 WHERE chunk_index = 0")
        conn.commit()
    monkeypatch.setattr(emb, 'get_embedder', lambda: _Emb())
    tables = emb.integrity_report()['tables']
    assert tables['knowledge_entries']['total'] == 1                 # the document's embedded chunk: counted, through core
    assert 'memories' not in tables and 'people' not in tables       # the classic engine's: not core's to count
    assert sorted(p.name for p in no_classic.iterdir() if p.suffix == '.db') == ['knowledge.db']


def test_the_reembed_job_walks_documents_and_opens_no_classic_file(no_classic, monkeypatch):
    from core.embeddings import reembed
    _a_document()
    e = _Emb()
    assert reembed._count_pending(e) == {'knowledge_entries': 2}
    monkeypatch.setattr(reembed, '_publish', lambda: None)
    reembed._process_knowledge_entries(e)
    with kdb.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM knowledge_entries WHERE embedding_provider = 'local:test'").fetchone()[0] == 2
    assert reembed._count_pending(e)['knowledge_entries'] == 0
    assert sorted(p.name for p in no_classic.iterdir() if p.suffix == '.db') == ['knowledge.db']


def test_a_provider_switch_touches_nothing_of_the_classic_plugin():
    """It reset the classic engine's backfill latches, first by importing its
    modules (which ran its code on every switch), then through sys.modules."""
    for name in ('__init__.py', 'reembed.py'):
        assert 'plugins.memory' not in (ROOT / 'core' / 'embeddings' / name).read_text(encoding='utf-8')


def test_contacts_ask_nobody_when_no_engine_has_registered(no_classic, monkeypatch):
    from core import contacts
    monkeypatch.setattr(contacts, '_providers', {})
    assert contacts.get_people('default') == []
    monkeypatch.setattr('core.plugin_loader.plugin_loader.get_plugin_info',
                        lambda name: {'enabled': True, 'loaded': True})         # even with a classic plugin on: it registers, or nobody
    assert contacts.get_people('default') == []


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_reaching_the_knowledge_file_with_nobody_acting_is_noted_and_still_answered(db, monkeypatch):
    """v3 rung 4: one knowledge file for the process is right only while there
    is one person. A house thread that reaches it names nobody; the place is
    written down (the work list), and nothing is refused."""
    from core import acting
    monkeypatch.setattr(acting, '_missing', {})
    monkeypatch.setattr(acting, '_CHECKING', True)
    assert kdb.path() == db
    assert [k.split(' <- ')[0] for k in acting.missing()] == ['the knowledge file (chat documents)']
    with acting.as_(acting.ONE, 'task'):
        assert kdb.path() == db
    assert sum(acting.missing().values()) == 1
