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


def list_trash(query=None, **_):
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    scope = (query or {}).get('scope') or 'default'
    with pt._get_connection() as conn:
        cur = conn.cursor()
        rows = _trash().listing(cur, scope, stranger=pt.token_at_the_page())
        conn.commit()                       # the listing removes what is past its days
    return {'trash': rows, 'count': len(rows), 'keep_days': _trash().KEEP_DAYS}


def restore(tid=None, **_):
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        return {'error': 'Invalid id'}, 400
    with pt._get_connection() as conn:
        cur = conn.cursor()
        row = _row(cur, tid, pt.token_at_the_page())
        if not row:
            return {'error': 'Not in the trash'}, 404
        ids, err = _trash().restore(cur, tid)
        if err:
            return {'error': err}, 409
        layer, scope = row[0], row[1]
        more = f" (+{len(ids) - 1} with it)" if len(ids) > 1 else ''
        pt._ledger(scope, 'user', 'restored', layer=layer, target=tid, cursor=cur, private=row[4],
                   summary=f"restored [{tid}] from the trash{more}: {pt._ledger_preview(row[2], row[3])}")
        conn.commit()
    # the recall matrix is stamped by row count and highest id: one row out and an older one
    # back leaves both as they were. And a row that sat out an embedder change needs a new vector.
    pt.reset_backfill_latch()
    _publish(layer, scope, 'update')
    return {'success': True, 'restored': ids}


def delete_for_good(tid=None, **_):
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        return {'error': 'Invalid id'}, 400
    with pt._get_connection() as conn:
        cur = conn.cursor()
        if not _row(cur, tid, pt.token_at_the_page()):
            return {'error': 'Not in the trash'}, 404
        n = _trash().purge(cur, tid=tid)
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
        if pt.token_at_the_page():          # only what it is shown
            cur.execute('DELETE FROM chunks_trash WHERE scope = ?' + _trash().STRANGER, (scope,))
            n = cur.rowcount
        else:
            n = _trash().purge(cur, scope=scope)
        conn.commit()
    return {'success': True, 'removed': n}
