"""Mind > Memories > Trash: what was deleted and can still come back.

tools/trash.py is the trash itself. These are the person's hands on it: see
it, restore one, delete one for good, empty it. An API key reading the page
is the stranger it is on every Mind page: it is not shown private-model rows
or keyed ones, and cannot restore or remove what it is not shown.
"""
import logging

logger = logging.getLogger(__name__)

_MIND_DOMAIN = {'entities': 'people', 'knowledge': 'knowledge', 'goals': 'goal'}


def _pt():
    from plugins.mindpalace.tools import palace_tools
    return palace_tools


def _trash():
    from plugins.mindpalace.tools import trash
    return trash


def _publish(layer, scope, action):
    try:
        from core.mind_events import publish_mind_changed
        publish_mind_changed(_MIND_DOMAIN.get(layer, 'memory'), scope, action)
    except Exception:
        pass


def _row(cur, tid, stranger):
    """(layer, scope, content, private_key, wr_private, group) of a trashed
    row the caller may act on, or None."""
    return cur.execute('SELECT layer, scope, content, private_key, wr_private, trash_group FROM chunks_trash '
                       'WHERE id = ?' + (_trash().STRANGER if stranger else ''), (tid,)).fetchone()


def _lib():
    from plugins.mindpalace.tools import library
    return library


def list_trash(query=None, **_):
    """Memories, goals and library documents deleted in this scope, newest
    first: one list, because one counter numbers them all."""
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    scope = (query or {}).get('scope') or 'default'
    stranger = pt.token_at_the_page()
    with pt._get_connection() as conn:
        cur = conn.cursor()
        rows = _trash().listing(cur, scope, stranger=stranger, state=pt._store())
        conn.commit()                       # the listing removes what is past its days
    try:
        rows += _lib().trash_listing(scope, stranger=stranger)
    except Exception as e:
        logger.warning(f"[MINDPALACE] the library's trash could not be read: {e}")
    rows.sort(key=lambda r: (r.get('trashed_at') or '', r['id']), reverse=True)
    return {'trash': rows, 'count': len(rows), 'keep_days': _trash().KEEP_DAYS, 'held_days': _held_days(pt)}


def _held_days(pt):
    """Days the trash is still held (either store), or 0: tools/trash.py, the clock."""
    import math
    from datetime import datetime, timezone
    ends = []
    try:
        with pt._get_connection() as conn:
            ends.append(_trash().held(conn.cursor()))
        lib = _lib()
        with lib.get_connection() as lconn:
            ends.append(lib._trash_held(lconn))
    except Exception as e:
        logger.warning(f"[MINDPALACE] the trash's hold could not be read: {e}")
    ends = [e for e in ends if e]
    return math.ceil((max(ends) - datetime.now(timezone.utc)).total_seconds() / 86400) if ends else 0


def _kind(query, body):
    """Which trash a number is meant for, when the page says ('document' or
    'memory'). One counter numbers both, but a counter that once started over
    left the same number in each: "delete for good" on a document's card then
    removed the MEMORY of that number, because the memories' trash was looked
    in first. The page says which card was clicked; nothing said = as before."""
    kind = str((query or {}).get('kind') or (body or {}).get('kind') or '').strip().lower()
    return kind if kind in ('document', 'memory') else None


def _document(tid, stranger):
    """Is this number a trashed document's (that the caller is shown)?"""
    try:
        return _lib().trash_has(tid, stranger=stranger)
    except Exception:
        return False


def restore(tid=None, query=None, body=None, **_):
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        return {'error': 'Invalid id'}, 400
    kind = _kind(query, body)
    with pt._get_connection() as conn:
        row = None if kind == 'document' else _row(conn.cursor(), tid, pt.token_at_the_page())
    if kind == 'document' and not _document(tid, pt.token_at_the_page()):
        return {'error': 'Not in the trash'}, 404
    if not row and kind != 'memory' and _document(tid, pt.token_at_the_page()):
        lib = _lib()
        with lib.get_connection() as lconn:
            doc = lconn.execute('SELECT scope, title, private_key, wr_private FROM documents_trash WHERE id = ?',
                                (tid,)).fetchone()
        ok, err = lib.restore_document(tid)
        if not ok:
            return {'error': err}, 409
        pt._ledger(doc[0], 'user', 'restored', layer='knowledge', target=tid, private=doc[3],
                   summary=f"restored [doc {tid}] from the trash: "
                           f"{'[keyed]' if doc[2] else chr(34) + (doc[1] or '')[:60] + chr(34)}")
        _publish('knowledge', doc[0], 'update')
        return {'success': True, 'restored': [tid]}
    with pt._get_connection() as conn:
        cur = conn.cursor()
        row = _row(cur, tid, pt.token_at_the_page())
        if not row:
            return {'error': 'Not in the trash'}, 404
        kept = pt._chunk_is_private(cur, tid)       # in the trash: its own mark, or its card's when it went
        ids, err = _trash().restore(cur, tid)
        if err:
            return {'error': err}, 409
        layer, scope = row[0], row[1]
        more = f" (+{len(ids) - 1} with it)" if len(ids) > 1 else ''
        pt._ledger(scope, 'user', 'restored', layer=layer, target=tid, cursor=cur,
                   private=kept or pt._chunk_is_private(cur, tid),      # ...or the card it is back on
                   summary=f"restored [{tid}] from the trash{more}: {pt._ledger_preview(row[2], row[3])}")
        conn.commit()
    # the recall matrix is stamped by row count and highest id: one row out and an older one
    # back leaves both as they were. And a row that sat out an embedder change needs a new vector.
    pt.reset_backfill_latch()
    _publish(layer, scope, 'update')
    return {'success': True, 'restored': ids}


def delete_for_good(tid=None, query=None, body=None, **_):
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        return {'error': 'Invalid id'}, 400
    kind = _kind(query, body)
    with pt._get_connection() as conn:
        cur = conn.cursor()
        if kind == 'document' or not _row(cur, tid, pt.token_at_the_page()):
            if kind != 'memory' and _document(tid, pt.token_at_the_page()):
                return {'success': True, 'removed': _lib().purge_trashed(doc_id=tid, by='user')}
            return {'error': 'Not in the trash'}, 404
        n = _trash().purge(cur, tid=tid, by='user')
        conn.commit()
    return {'success': True, 'removed': n}


def empty(query=None, body=None, **_):
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    scope = ((body or {}).get('scope') or (query or {}).get('scope') or '').strip()
    if not scope:
        return {'error': 'scope required'}, 400
    with pt._get_connection() as conn:
        cur = conn.cursor()
        # an API key empties only what it is shown
        n = _trash().purge(cur, scope=scope, by='user', why='the trash was emptied', stranger=pt.token_at_the_page())
        conn.commit()
    try:
        n += _lib().purge_trashed(scope=scope, stranger=pt.token_at_the_page(), by='user', why='the trash was emptied')
    except Exception as e:
        logger.warning(f"[MINDPALACE] the library's trash was not emptied: {e}")
    return {'success': True, 'removed': n}
