"""Rows in core's knowledge.db (core/knowledge_db.py), written with plain SQL.

Core owns that file and its tables on every install: a chat's attached
documents are tabs in scope '__rag__:<chat>' with their chunks as entries.
Tests used to borrow the classic memory plugin's functions to put rows there;
classic memory left core in v3 rung 3I, and a core test never needed it."""
from datetime import datetime

from core import knowledge_db as kdb


def tab(name, scope='default', description=None, tab_type='user'):
    """A tab's id. The scope is registered too, as every writer did."""
    with kdb.connection() as conn:
        conn.execute("INSERT OR IGNORE INTO knowledge_scopes (name) VALUES (?)", (scope,))
        cur = conn.execute('INSERT INTO knowledge_tabs (name, description, type, scope) VALUES (?, ?, ?, ?)',
                           (name, description, tab_type, scope))
        conn.commit()
        return cur.lastrowid


def entry(tab_id, content, chunk_index=0, source_filename=None, embedder=None):
    """An entry's id. With an embedder the row is stamped the way core's own
    writers stamp it (a vector, or KEPT_NEAR when the turn's privacy held the
    text back); with none it has no vector."""
    blob = provider = dim = None
    if embedder is not None and getattr(embedder, 'available', False):
        from core.embeddings import stamp_embedding, kept_stamp
        embs = embedder.embed([content], prefix='search_document')
        if embs is not None:
            blob, provider, dim = stamp_embedding(embs[0], embedder)
        else:
            provider = kept_stamp(embedder)
    with kdb.connection() as conn:
        cur = conn.execute(
            'INSERT INTO knowledge_entries (tab_id, content, chunk_index, source_filename, '
            'embedding, embedding_provider, embedding_dim) VALUES (?, ?, ?, ?, ?, ?, ?)',
            (tab_id, content, chunk_index, source_filename, blob, provider, dim))
        conn.execute('UPDATE knowledge_tabs SET updated_at = ? WHERE id = ?', (datetime.now().isoformat(), tab_id))
        conn.commit()
        return cur.lastrowid


def texts(scope):
    with kdb.connection() as conn:
        return [r[0] for r in conn.execute(
            'SELECT e.content FROM knowledge_entries e JOIN knowledge_tabs t ON e.tab_id = t.id '
            'WHERE t.scope = ? ORDER BY e.id', (scope,))]


def classic_dbs(folder, only=None):
    """The classic memory engine's three files in `folder`, empty, built from
    the statements captured the day it left core (fixtures/classic_schema.json):
    the real tables, indexes and search triggers. No classic code runs."""
    import json
    import sqlite3
    from pathlib import Path
    made = json.loads((Path(__file__).parent / 'fixtures' / 'classic_schema.json').read_text(encoding='utf-8'))
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name in only or ('memory.db', 'goals.db', 'knowledge.db'):
        conn = sqlite3.connect(folder / name)
        try:
            for sql in made[name]['schema']:
                conn.execute(sql)
            for table, names in made[name]['seed'].items():
                conn.executemany(f'INSERT INTO {table} (name) VALUES (?)', [(n,) for n in names])
            conn.commit()
        finally:
            conn.close()
    return folder
