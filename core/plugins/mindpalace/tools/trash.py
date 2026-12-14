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

THE CLOCK (2026-12-11, Krem's ruling). The sweep trusted the wall clock: a
backup older than KEEP_DAYS, restored to get back what was deleted, had its
whole trash removed at the first open, and a clock that jumped ahead emptied
it at once. Each store now keeps when it was last swept. A store that has
not been swept for more than GAP_DAYS (a restore, a long stop, a clock that
moved, the first start with this code) removes NOTHING for HOLD_DAYS: the
person has a week to take things back out. A gap this process can VOUCH for
(it swept before, and its stopwatch and its clock agree about the time since:
`vouch`) is only days with nobody asking, and holds nothing. While she is in
use the trash is swept twice a day (palace_tools.trash_tick).
And nothing leaves the trash for good without a ledger line that says which
numbers went, by whom and why: never their words.

All functions work on the caller's mind.db cursor, inside its transaction.
"""
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

KEEP_DAYS = 30
GAP_DAYS = 3            # not swept for longer than this: the store was away
HOLD_DAYS = 7           # ...and nothing is removed for this long after it comes back
SWEPT, HOLD = 'trash_swept', 'trash_hold'       # the two stamps, per store (palace_kv here, lib_meta in the library)

_EXTRA = (('trashed_at', 'TEXT'), ('trashed_by', 'TEXT'), ('trash_group', 'INTEGER'),
          ('edges_json', 'TEXT'), ('entity_name', 'TEXT'), ('entity_private', 'INTEGER'))


def _chunk_cols(cursor):
    return [r[1] for r in cursor.execute('PRAGMA table_info(chunks)').fetchall()]


def ensure(cursor):
    """The table, in step with `chunks`. Called as the store opens
    (palace_tools._ensure_db), which then seeds the number counter and only
    then sweeps: the sweep's ledger line takes a number."""
    cursor.execute('CREATE TABLE IF NOT EXISTS chunks_trash (id INTEGER PRIMARY KEY)')
    have = {r[1] for r in cursor.execute('PRAGMA table_info(chunks_trash)').fetchall()}
    for name, kind in ([(r[1], r[2] or '') for r in cursor.execute('PRAGMA table_info(chunks)').fetchall()]
                       + list(_EXTRA)):
        if name not in have:
            cursor.execute(f'ALTER TABLE chunks_trash ADD COLUMN {name} {kind}')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_trash_scope ON chunks_trash(scope, trashed_at)')
    cursor.execute('CREATE TABLE IF NOT EXISTS palace_kv (key TEXT PRIMARY KEY, value TEXT)')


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


STRANGER = ' AND COALESCE(wr_private, 0) = 0 AND COALESCE(entity_private, 0) = 0 AND private_key IS NULL'


def gone_line(record, rows, by, why, what='memory row'):
    """One ledger line per scope for rows removed from a trash for good.
    `rows`: (id, scope, layer, private). `record`: ledger.record with whatever
    cursor the caller rides. The numbers, who and why: never a row's words."""
    by_scope = {}
    for rid, scope, layer, private in rows:
        by_scope.setdefault(scope, []).append((rid, layer, private))
    for scope, mine in sorted(by_scope.items()):
        ids = sorted(r[0] for r in mine)
        shown = ', '.join(f'[{i}]' for i in ids[:12]) + (f' and {len(ids) - 12} more' if len(ids) > 12 else '')
        layers = {r[1] for r in mine}
        record(scope, by, 'deleted', layer=layers.pop() if len(layers) == 1 else None,
               private=any(r[2] for r in mine), detail={'ids': ids, 'why': why},
               summary=f"removed for good from the trash ({why}): {len(ids)} {what}{'' if len(ids) == 1 else 's'} {shown}")


def _record(cursor):
    from plugins.mindpalace.tools import ledger
    return lambda *a, **k: ledger.record(*a, cursor=cursor, **k)


def purge(cursor, tid=None, scope=None, layer=None, by=None, why='deleted for good', stranger=False):
    """Remove from the trash for good: one row with its group, or a scope's
    whole trash (the person's "empty trash"; a scope deleted or wiped), or one
    layer of it (that layer cleared). Returns how many rows. `by`: who, for
    the ledger line (None = no line: the scope's own end, which razes its
    ledger too). `stranger`: only what an API key is shown."""
    if tid is not None:
        ids = _group_ids(cursor, tid)
        where, args = f"id IN ({','.join('?' * len(ids))})", ids
    elif scope is not None:
        where, args = 'scope = ?' + (' AND layer = ?' if layer is not None else ''), [scope] + ([layer] if layer is not None else [])
        ids = True
    else:
        ids = []
    if not ids:
        return 0
    if stranger:
        where += STRANGER
    rows = cursor.execute(f'SELECT id, scope, layer, COALESCE(wr_private, 0) + COALESCE(entity_private, 0) '
                          f'FROM chunks_trash WHERE {where}', args).fetchall()
    if not rows:
        return 0
    cursor.execute(f'DELETE FROM chunks_trash WHERE {where}', args)
    if by:
        gone_line(_record(cursor), rows, by, why)
    return len(rows)


def _kv(cursor, key, value=None):
    if value is None:
        row = cursor.execute('SELECT value FROM palace_kv WHERE key = ?', (key,)).fetchone()
        return row[0] if row else None
    cursor.execute('INSERT OR REPLACE INTO palace_kv (key, value) VALUES (?, ?)', (key, value))


def _when(stamp):
    try:
        t = datetime.fromisoformat(stamp)
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


VOUCH_SLACK_S = 3600


def vouch(state, on_file=None, writing=None) -> bool:
    """Did THIS process sweep THIS FILE before, with its stopwatch and its
    clock agreeing about the time since? Then a long gap between two sweeps
    is days with nobody asking (she had no tool call, nobody opened the
    page), not a restore, a stop or a clock that moved: without this a
    long-running install used once a week held its trash for ever. `state`:
    the store's object in this process (PalaceStore, LibraryState); the mark
    lives there and nowhere on disk, so a new process never vouches for the
    last one. A machine that slept counts as away (the stopwatch stood).

    `on_file`: the swept stamp the file holds now; `writing`: the one this
    sweep is about to write. The process vouches only for the file it swept
    last: the stamp on the file must be the one it wrote. A file put back by
    hand while she runs (an older backup, copied in to get back what was
    deleted, then "check again") carries another stamp, and its trash was
    emptied at that first open, past the hold made for it (hunt 2026-12-13)."""
    now = (time.monotonic(), time.time(), writing)
    was = getattr(state, 'swept_at', None)
    try:
        state.swept_at = now
    except Exception:
        return False
    return (bool(was) and len(was) > 2 and was[2] == on_file
            and abs((now[1] - was[1]) - (now[0] - was[0])) < VOUCH_SLACK_S)


def hold_until(swept, hold, has_rows, now, vouched=False):
    """Until when this store's trash is held (a datetime), or None. `swept`,
    `hold`: the store's two stamps as it kept them. Shared by both stores.
     - never swept by this code, and rows in it: held (a file from before the
       stamps, or a backup of one);
     - last swept more than GAP_DAYS ago, and this process cannot vouch for
       the time between (`vouched`): held (it was away);
     - a hold never reaches further than HOLD_DAYS from now: a clock that
       jumped ahead and came back does not hold the trash for years.
    A clock that moved BACK holds nothing: rows only look younger."""
    cap = now + timedelta(days=HOLD_DAYS)
    held, last = _when(hold), _when(swept)
    if last is None:
        if has_rows:
            held = cap
    elif not vouched and now - last > timedelta(days=GAP_DAYS):
        held = cap
    if held is not None and held > cap:
        held = cap
    return held if held is not None and held > now else None


def held(cursor):
    """The hold as the last sweep left it (a datetime still ahead), or None."""
    t = _when(_kv(cursor, HOLD))
    return t if t is not None and t > datetime.now(timezone.utc) else None


def sweep(cursor, days=KEEP_DAYS, state=None):
    """What has been in the trash longer than its days is removed for good,
    unless the store is held (the clock rule above). The one place a memory is
    deleted by nobody's hand, and only a memory somebody already deleted
    (Krem, 2026-12-06). Each removal is a ledger line."""
    now = datetime.now(timezone.utc)
    has_rows = cursor.execute('SELECT 1 FROM chunks_trash LIMIT 1').fetchone() is not None
    swept, stamp = _kv(cursor, SWEPT), now.isoformat(timespec='seconds')
    until = hold_until(swept, _kv(cursor, HOLD), has_rows, now,
                       vouched=vouch(state, swept, stamp) if state is not None else False)
    _kv(cursor, SWEPT, stamp)
    _kv(cursor, HOLD, until.isoformat(timespec='seconds') if until else '')
    if until:
        if has_rows:
            logger.info(f"[MINDPALACE] the trash is held until {until.isoformat(timespec='minutes')}: nothing is removed")
        return 0
    cutoff = (now - timedelta(days=days)).isoformat(timespec='seconds')
    rows = cursor.execute('SELECT id, scope, layer, COALESCE(wr_private, 0) + COALESCE(entity_private, 0) '
                          'FROM chunks_trash WHERE trashed_at < ?', (cutoff,)).fetchall()
    if not rows:
        return 0
    cursor.execute('DELETE FROM chunks_trash WHERE trashed_at < ?', (cutoff,))
    gone_line(_record(cursor), rows, 'system', f'{days} days in the trash')
    logger.info(f"[MINDPALACE] {len(rows)} memory row(s) left the trash after {days} days")
    return len(rows)


def days_left(trashed_at, days=KEEP_DAYS, hold=None):
    """Days until this row is removed. `hold`: the store's hold (a datetime):
    while it stands nothing goes, so the page never says "gone today"."""
    try:
        now = datetime.now(timezone.utc)
        gone = _when(trashed_at) + timedelta(days=days)
        if hold is not None and hold > gone:
            gone = hold
        left = (gone - now).total_seconds() / 86400
        return max(0, math.ceil(left))          # "30 days" the moment it is deleted, "1 day" through its last one
    except (TypeError, ValueError):
        return None


def listing(cursor, scope, stranger=False, limit=500, state=None):
    """What is in a scope's trash, newest first. `stranger`: an API key reading
    the page is not shown private-model rows (its own mark, or its person's as
    it was when the row left) nor keyed ones, as on every Mind page."""
    sweep(cursor, state=state)
    hold = held(cursor)
    rows = cursor.execute(
        'SELECT id, layer, content, label, private_key, meta, created, trashed_at, trashed_by, trash_group, '
        'entity_name, wr_private FROM chunks_trash WHERE scope = ?' + (STRANGER if stranger else '')
        + ' ORDER BY trashed_at DESC, id DESC LIMIT ?', (scope, int(limit))).fetchall()
    return [{'id': r[0], 'layer': r[1], 'content': r[2], 'label': r[3], 'private_key': r[4],
             'created': r[6], 'trashed_at': r[7], 'trashed_by': r[8], 'group': r[9],
             'entity_name': r[10], 'private_model': bool(r[11]), 'days_left': days_left(r[7], hold=hold)} for r in rows]


def count(cursor, scope, stranger=False):
    return cursor.execute('SELECT COUNT(*) FROM chunks_trash WHERE scope = ?' + (STRANGER if stranger else ''),
                          (scope,)).fetchone()[0]
