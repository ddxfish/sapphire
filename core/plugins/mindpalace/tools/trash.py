"""The trash: a deleted memory waits here before it is gone.

Until 2026-12-06 every delete was for good. A number she misread, a memory
she meant to edit: gone, and the ledger kept sixty characters of it. Now her
delete_memory and delete_goal, and the person's delete on the Mind pages, MOVE
the row here. It stays `KEEP_DAYS` days, the person sees it on Mind > Memories
(restore, delete for good, empty the trash), and after that it is removed for
good by itself (Krem's ruling: the trash is a grace period, not a store).

MOVED, not marked. A row in the trash is not in `chunks`, so no search, no
recall, no wake, no export, no librarian and no tool of hers can see it, by
construction. A "trashed" flag would have had to be honoured by every one of
the ~230 statements that read `chunks`, and the first one that forgot would
have told her a deleted memory.

`chunks_trash` mirrors the columns of `chunks` (ensure() adds any column
chunks gains later), so the two writers that rewrite rows after the fact reach
it with the same statement: the vault's chat-name scrub (hooks/chat_vaulted.py)
and the instance-name follow (palace_tools._follow_instance_name). Beside
them: when, by whom, the group (a goal goes with its subtasks and notes and
comes back with them), the row's graph links, and its person's name and
privacy as they were, because that person may be gone by the time it returns.

A restored row takes its OWN number back: the palace's counter never hands a
number out twice (tools/ids.py), so it is still free.

All functions work on the caller's mind.db cursor, inside its transaction.
"""
import json
import logging
import math
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

KEEP_DAYS = 30

_EXTRA = (('trashed_at', 'TEXT'), ('trashed_by', 'TEXT'), ('trash_group', 'INTEGER'),
          ('edges_json', 'TEXT'), ('entity_name', 'TEXT'), ('entity_private', 'INTEGER'))


def _chunk_cols(cursor):
    return [r[1] for r in cursor.execute('PRAGMA table_info(chunks)').fetchall()]


def ensure(cursor):
    """The table, in step with `chunks`, and anything past its days removed.
    Called as the store opens (palace_tools._ensure_db)."""
    cursor.execute('CREATE TABLE IF NOT EXISTS chunks_trash (id INTEGER PRIMARY KEY)')
    have = {r[1] for r in cursor.execute('PRAGMA table_info(chunks_trash)').fetchall()}
    for name, kind in ([(r[1], r[2] or '') for r in cursor.execute('PRAGMA table_info(chunks)').fetchall()]
                       + list(_EXTRA)):
        if name not in have:
            cursor.execute(f'ALTER TABLE chunks_trash ADD COLUMN {name} {kind}')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_trash_scope ON chunks_trash(scope, trashed_at)')
    sweep(cursor)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def put(cursor, ids, by='user', group=None):
    """Move these chunk rows to the trash, with their graph links. `group`:
    rows that go and come back together (a goal's id for the goal, its
    subtasks and its notes). Returns how many were moved. The caller writes
    the ledger line and the import tombstone, as it did for a delete."""
    ids = [int(i) for i in ids]
    if not ids:
        return 0
    cols = ', '.join(_chunk_cols(cursor))
    now, moved = _now(), 0
    for cid in ids:
        if not cursor.execute('SELECT 1 FROM chunks WHERE id = ?', (cid,)).fetchone():
            continue
        edges = cursor.execute(
            "SELECT src_type, src_id, dst_type, dst_id, kind, weight, created FROM edges "
            "WHERE (src_type = 'chunk' AND src_id = ?) OR (dst_type = 'chunk' AND dst_id = ?)", (cid, cid)).fetchall()
        ent = cursor.execute('SELECT e.name, e.wr_private FROM chunks c JOIN entities e ON e.id = c.entity_id '
                             'WHERE c.id = ?', (cid,)).fetchone()
        cursor.execute(
            f'INSERT OR REPLACE INTO chunks_trash ({cols}, trashed_at, trashed_by, trash_group, edges_json, '
            f'entity_name, entity_private) SELECT {cols}, ?, ?, ?, ?, ?, ? FROM chunks WHERE id = ?',
            (now, str(by or 'user'), group, json.dumps([list(e) for e in edges]) if edges else None,
             ent[0] if ent else None, int(bool(ent[1])) if ent else None, cid))
        cursor.execute("DELETE FROM edges WHERE (src_type = 'chunk' AND src_id = ?) "
                       "OR (dst_type = 'chunk' AND dst_id = ?)", (cid, cid))
        cursor.execute('DELETE FROM chunks WHERE id = ?', (cid,))
        moved += 1
    return moved


def _group_ids(cursor, tid):
    """The row and whatever went into the trash with it."""
    row = cursor.execute('SELECT trash_group FROM chunks_trash WHERE id = ?', (int(tid),)).fetchone()
    if not row:
        return []
    if row[0] is None:
        return [int(tid)]
    return [r[0] for r in cursor.execute('SELECT id FROM chunks_trash WHERE trash_group = ? ORDER BY id', (row[0],))]


def _exists(cursor, kind, rid):
    table = {'chunk': 'chunks', 'entity': 'entities'}.get(kind)
    if table is None:
        return True                     # a document lives in the library's file: its link is kept as it was
    return cursor.execute(f'SELECT 1 FROM {table} WHERE id = ?', (rid,)).fetchone() is not None


def restore(cursor, tid):
    """Put a trashed row back, under its own number, with the rows of its
    group. Returns (ids restored, error). Its person: the same entity when it
    is still there, else one of that name in its scope, else none (the memory
    is whole without it). A graph link comes back when both its ends exist."""
    ids = _group_ids(cursor, tid)
    if not ids:
        return [], 'That is not in the trash (it may have been removed after its 30 days).'
    cols = ', '.join(_chunk_cols(cursor))
    for cid in ids:
        if cursor.execute('SELECT 1 FROM chunks WHERE id = ?', (cid,)).fetchone():
            return [], f"[{cid}] is already among her memories: nothing was changed."
    links = []
    for cid in ids:
        ent_id, ent_name, scope, edges = cursor.execute(
            'SELECT entity_id, entity_name, scope, edges_json FROM chunks_trash WHERE id = ?', (cid,)).fetchone()
        cursor.execute(f'INSERT INTO chunks ({cols}) SELECT {cols} FROM chunks_trash WHERE id = ?', (cid,))
        if ent_id is not None:
            keep = cursor.execute('SELECT id FROM entities WHERE id = ? AND scope = ?', (ent_id, scope)).fetchone()
            if not keep and ent_name:
                keep = cursor.execute('SELECT id FROM entities WHERE name = ? COLLATE NOCASE AND scope = ?',
                                      (ent_name, scope)).fetchone()
            cursor.execute('UPDATE chunks SET entity_id = ? WHERE id = ?', (keep[0] if keep else None, cid))
            if keep and keep[0] != ent_id:      # links to the person it had are links to the one it has now
                edges = json.dumps([[s, (keep[0] if s == 'entity' and si == ent_id else si),
                                     d, (keep[0] if d == 'entity' and di == ent_id else di), k, w, c]
                                    for s, si, d, di, k, w, c in json.loads(edges or '[]')])
        links += json.loads(edges or '[]')
        cursor.execute('DELETE FROM chunks_trash WHERE id = ?', (cid,))
    for src_type, src_id, dst_type, dst_id, kind, weight, created in links:     # after every row is back
        if not (_exists(cursor, src_type, src_id) and _exists(cursor, dst_type, dst_id)):
            continue
        if cursor.execute('SELECT 1 FROM edges WHERE src_type = ? AND src_id = ? AND dst_type = ? AND dst_id = ? '
                          'AND kind = ?', (src_type, src_id, dst_type, dst_id, kind)).fetchone():
            continue
        cursor.execute('INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) '
                       'VALUES (?, ?, ?, ?, ?, ?, ?)', (src_type, src_id, dst_type, dst_id, kind, weight, created))
    return ids, None


def purge(cursor, tid=None, scope=None, layer=None):
    """Remove from the trash for good: one row with its group, or a scope's
    whole trash (the person's "empty trash"; a scope deleted or wiped), or one
    layer of it (that layer cleared). Returns how many rows."""
    if tid is not None:
        ids = _group_ids(cursor, tid)
        if not ids:
            return 0
        cursor.execute(f"DELETE FROM chunks_trash WHERE id IN ({','.join('?' * len(ids))})", ids)
        return len(ids)
    if scope is None:
        return 0
    if layer is not None:
        cursor.execute('DELETE FROM chunks_trash WHERE scope = ? AND layer = ?', (scope, layer))
    else:
        cursor.execute('DELETE FROM chunks_trash WHERE scope = ?', (scope,))
    return cursor.rowcount


def sweep(cursor, days=KEEP_DAYS):
    """What has been in the trash longer than its days is removed for good.
    The one place a memory is deleted by nobody's hand, and only a memory
    somebody already deleted (Krem, 2026-12-06)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec='seconds')
    cursor.execute('DELETE FROM chunks_trash WHERE trashed_at < ?', (cutoff,))
    if cursor.rowcount:
        logger.info(f"[MINDPALACE] {cursor.rowcount} memory row(s) left the trash after {days} days")
    return cursor.rowcount


STRANGER = ' AND COALESCE(wr_private, 0) = 0 AND COALESCE(entity_private, 0) = 0 AND private_key IS NULL'


def days_left(trashed_at, days=KEEP_DAYS):
    try:
        gone = datetime.fromisoformat(trashed_at) + timedelta(days=days)
        left = (gone - datetime.now(timezone.utc)).total_seconds() / 86400
        return max(0, math.ceil(left))          # "30 days" the moment it is deleted, "1 day" through its last one
    except (TypeError, ValueError):
        return None


def listing(cursor, scope, stranger=False, limit=500):
    """What is in a scope's trash, newest first. `stranger`: an API key reading
    the page is not shown private-model rows (its own mark, or its person's as
    it was when the row left) nor keyed ones, as on every Mind page."""
    sweep(cursor)
    rows = cursor.execute(
        'SELECT id, layer, content, label, private_key, meta, created, trashed_at, trashed_by, trash_group, '
        'entity_name, wr_private FROM chunks_trash WHERE scope = ?' + (STRANGER if stranger else '')
        + ' ORDER BY trashed_at DESC, id DESC LIMIT ?', (scope, int(limit))).fetchall()
    return [{'id': r[0], 'layer': r[1], 'content': r[2], 'label': r[3], 'private_key': r[4],
             'created': r[6], 'trashed_at': r[7], 'trashed_by': r[8], 'group': r[9],
             'entity_name': r[10], 'private_model': bool(r[11]), 'days_left': days_left(r[7])} for r in rows]


def count(cursor, scope, stranger=False):
    return cursor.execute('SELECT COUNT(*) FROM chunks_trash WHERE scope = ?' + (STRANGER if stranger else ''),
                          (scope,)).fetchone()[0]
