"""knowledge.db: the file, its connection, and the tables a chat's attached
documents live in.

Every install has this file, whatever its memory engine: core/documents.py
keeps each chat's documents here (one tab per file in scope `__rag__:<chat>`,
chunks as entries). Until v3 rung 3 the classic memory plugin built the file
and core borrowed its connection, so core imported a plugin on every install.
Now core owns the file and the tables below. The classic plugin left core
(rung 3I); a copy of it that someone still runs borrows these tables for its
own knowledge tabs and adds its people tables beside them.

The tables are exactly the ones the classic plugin made (a test compares the
statements), so a file from any earlier version opens as it is and nothing is
rewritten.

`_db_path` is the tests' override and nothing else: production never writes
it. The "tables checked" verdict is kept per FILE, so two files can be open in
one process.
"""
import logging
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from core import acting, paths

logger = logging.getLogger(__name__)

MAX_ENTRIES_PER_SCOPE = 50_000      # ~20MB of text + embeddings

# The rows of knowledge_entries that are CORE's: the chunks of chats' attached
# documents (scope `__rag__:<chat>`). The file can also hold the classic memory
# engine's knowledge tabs, on an install that ran it: those are that engine's
# rows (history once imported, or a copy of it still in use), and core's jobs
# leave them alone. The re-embed job walked them too: it sent their text to a
# new embedder and rewrote their vectors on an install where "nothing is
# changed until the import" (hunt on the 3I cut, 2026-12-05).
DOCS_ONLY_SQL = " AND tab_id IN (SELECT id FROM knowledge_tabs WHERE substr(scope, 1, 8) = '__rag__:')"

_db_path = None             # a test points this at its own file
_ready = set()              # files whose tables were checked in this process
_lock = threading.Lock()


def path() -> Path:
    # One file for the process, the right one only while there is one person.
    # Reached with nobody acting (a house thread), the place is noted; it
    # refuses nothing yet (v3 rung 4, core/acting.py).
    acting.expect("the knowledge file (chat documents)")
    return Path(_db_path) if _db_path is not None else paths.user('knowledge.db')


def build(cursor):
    """The tables, as they have always been. Every statement can run on a file
    that already has them."""
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS knowledge_tabs (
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
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_tabs_scope ON knowledge_tabs(scope)')

    # Entries (within tabs, chunked + embedded)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS knowledge_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tab_id INTEGER NOT NULL REFERENCES knowledge_tabs(id) ON DELETE CASCADE,
            content TEXT NOT NULL,
            chunk_index INTEGER DEFAULT 0,
            source_filename TEXT,
            embedding BLOB,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_entries_tab ON knowledge_entries(tab_id)')

    # Which embedder made a row's vector: without (provider, dim) on each row a
    # provider swap silently invalidates every stored vector (2026-04-19).
    try:
        cursor.execute('SELECT embedding_provider FROM knowledge_entries LIMIT 1')
    except sqlite3.OperationalError:
        cursor.execute("ALTER TABLE knowledge_entries ADD COLUMN embedding_provider TEXT")
        cursor.execute("ALTER TABLE knowledge_entries ADD COLUMN embedding_dim INTEGER")
        logger.info("Migrated knowledge_entries: added embedding_provider, embedding_dim")

    try:
        _fts(cursor)
    except sqlite3.DatabaseError as e:
        logger.warning(f"Knowledge FTS5 corrupted, rebuilding: {e}")
        cursor.execute("DROP TABLE IF EXISTS knowledge_fts")
        cursor.execute("DROP TRIGGER IF EXISTS knowledge_fts_insert")
        cursor.execute("DROP TRIGGER IF EXISTS knowledge_fts_delete")
        cursor.execute("DROP TRIGGER IF EXISTS knowledge_fts_update")
        cursor.connection.commit()
        _fts(cursor)

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS knowledge_scopes (
            name TEXT PRIMARY KEY,
            created DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute("INSERT OR IGNORE INTO knowledge_scopes (name) VALUES ('default')")


def _fts(cursor):
    cursor.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
            content,
            content=knowledge_entries, content_rowid=id
        )
    """)

    cursor.execute("DROP TRIGGER IF EXISTS knowledge_fts_insert")
    cursor.execute("DROP TRIGGER IF EXISTS knowledge_fts_delete")
    cursor.execute("DROP TRIGGER IF EXISTS knowledge_fts_update")

    cursor.execute("""
        CREATE TRIGGER knowledge_fts_insert
        AFTER INSERT ON knowledge_entries BEGIN
            INSERT INTO knowledge_fts(rowid, content) VALUES (new.id, new.content);
        END
    """)
    cursor.execute("""
        CREATE TRIGGER knowledge_fts_delete
        AFTER DELETE ON knowledge_entries BEGIN
            INSERT INTO knowledge_fts(knowledge_fts, rowid, content)
            VALUES ('delete', old.id, old.content);
        END
    """)
    cursor.execute("""
        CREATE TRIGGER knowledge_fts_update
        AFTER UPDATE OF content ON knowledge_entries BEGIN
            INSERT INTO knowledge_fts(knowledge_fts, rowid, content)
            VALUES ('delete', old.id, old.content);
            INSERT INTO knowledge_fts(rowid, content) VALUES (new.id, new.content);
        END
    """)

    # Populate if empty
    cursor.execute("SELECT COUNT(*) FROM knowledge_entries")
    entry_count = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM knowledge_fts")
    fts_count = cursor.fetchone()[0]
    if entry_count > 0 and fts_count == 0:
        logger.info(f"Populating knowledge FTS5 from {entry_count} entries...")
        cursor.execute("INSERT INTO knowledge_fts(rowid, content) SELECT id, content FROM knowledge_entries")


def ensure():
    """Check the file's tables, once per file per process."""
    here = path()
    key = str(here)
    if key in _ready:
        return
    with _lock:
        if key in _ready:
            return
        here.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(here, timeout=10)
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            build(cursor)
            conn.commit()
        finally:
            conn.close()
        _ready.add(key)
        logger.info(f"Knowledge database ready at {here}")


@contextmanager
def connection():
    ensure()
    conn = sqlite3.connect(str(path()), timeout=10)
    try:
        # busy_timeout IS honored during active transactions; sqlite3.connect's
        # `timeout=` is ignored once BEGIN fires (CPython #124510). WAL is set
        # once in ensure() and stays in the file's header. foreign_keys is per
        # connection in SQLite, so it is set here.
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    finally:
        conn.close()


def embedder():
    """The embedder, or None when there is none to be had."""
    try:
        from core.embeddings import get_embedder
        return get_embedder()
    except Exception as e:
        logger.warning(f"Could not get embedder: {e}")
        return None


# ── scopes ──

def create_scope(name: str) -> bool:
    try:
        with connection() as conn:
            conn.execute("INSERT OR IGNORE INTO knowledge_scopes (name) VALUES (?)", (name,))
            conn.commit()
            return True
    except Exception as e:
        logger.error(f"Failed to create knowledge scope '{name}': {e}")
        return False


def rename_scope(old_name: str, new_name: str) -> bool:
    """Rename a scope in place (tabs follow; entries key on tab_id). A chat
    rename carries its `__rag__:{name}` scope along this way. True when the old
    scope does not exist: a chat without documents has nothing to move. False
    only on a real failure or when the new name is taken."""
    if old_name == 'default':
        return False
    try:
        with connection() as conn:
            cursor = conn.cursor()
            if not cursor.execute('SELECT 1 FROM knowledge_scopes WHERE name = ?',
                                  (old_name,)).fetchone():
                return True  # nothing to rename
            if cursor.execute('SELECT 1 FROM knowledge_scopes WHERE name = ?',
                              (new_name,)).fetchone():
                logger.warning(f"rename_scope: target '{new_name}' already exists")
                return False
            cursor.execute('UPDATE knowledge_scopes SET name = ? WHERE name = ?',
                           (new_name, old_name))
            cursor.execute('UPDATE knowledge_tabs SET scope = ? WHERE scope = ?',
                           (new_name, old_name))
            conn.commit()
        logger.info(f"Renamed knowledge scope '{old_name}' -> '{new_name}'")
        return True
    except Exception as e:
        logger.error(f"Failed to rename scope '{old_name}' -> '{new_name}': {e}")
        return False


def delete_scope(name: str) -> dict:
    """Delete a scope, ALL its tabs, and ALL entries within those tabs. What
    else named the scope (a persona, a task) is the caller's to tidy: a chat's
    document scope is named by nothing."""
    if name == 'default':
        return {"error": "Cannot delete the default scope"}
    try:
        with connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT COUNT(*) FROM knowledge_tabs WHERE scope = ?', (name,))
            tab_count = cursor.fetchone()[0]
            cursor.execute('SELECT COUNT(*) FROM knowledge_entries WHERE tab_id IN (SELECT id FROM knowledge_tabs WHERE scope = ?)', (name,))
            entry_count = cursor.fetchone()[0]
            cursor.execute('DELETE FROM knowledge_entries WHERE tab_id IN (SELECT id FROM knowledge_tabs WHERE scope = ?)', (name,))
            cursor.execute('DELETE FROM knowledge_tabs WHERE scope = ?', (name,))
            cursor.execute('DELETE FROM knowledge_scopes WHERE name = ?', (name,))
            conn.commit()
            logger.info(f"Deleted knowledge scope '{name}' with {tab_count} tabs and {entry_count} entries")
        return {"deleted_tabs": tab_count, "deleted_entries": entry_count}
    except Exception as e:
        logger.error(f"Failed to delete knowledge scope '{name}': {e}")
        return {"error": str(e)}


# ── chunking ──

def chunk_text(text, max_tokens=400, overlap_tokens=50):
    """Split text into chunks respecting token limits.

    Cascade: split on \\n\\n → \\n → sentence boundaries → hard word split.
    """
    text = text.strip()
    if not text:
        return []

    # --- Break into atomic segments using cascading splitters ---

    # 1. Paragraph breaks (best semantic boundary)
    segments = [p.strip() for p in text.split('\n\n') if p.strip()]
    if not segments:
        return [text]

    # 2. Single line breaks for oversized paragraphs
    refined = []
    for seg in segments:
        if len(seg.split()) <= max_tokens:
            refined.append(seg)
        else:
            refined.extend(l.strip() for l in seg.split('\n') if l.strip())
    segments = refined

    # 3. Sentence boundaries for oversized lines
    refined = []
    for seg in segments:
        if len(seg.split()) <= max_tokens:
            refined.append(seg)
        else:
            parts = re.split(r'(?<=[.!?])\s+(?=[A-Z])', seg)
            refined.extend(s.strip() for s in parts if s.strip())
    segments = refined

    # 4. Hard word-boundary split (last resort)
    refined = []
    for seg in segments:
        if len(seg.split()) <= max_tokens:
            refined.append(seg)
        else:
            words = seg.split()
            for i in range(0, len(words), max_tokens):
                piece = ' '.join(words[i:i + max_tokens])
                if piece:
                    refined.append(piece)
    segments = refined

    # --- Accumulate segments into chunks with overlap ---
    chunks = []
    current = []
    current_len = 0

    for seg in segments:
        seg_len = len(seg.split())
        if current and current_len + seg_len > max_tokens:
            chunks.append('\n\n'.join(current))
            if overlap_tokens > 0 and current:
                last = current[-1]
                if len(last.split()) <= overlap_tokens:
                    current = [last]
                    current_len = len(last.split())
                else:
                    current = []
                    current_len = 0
            else:
                current = []
                current_len = 0
        current.append(seg)
        current_len += seg_len

    if current:
        chunks.append('\n\n'.join(current))

    return chunks if chunks else [text]
