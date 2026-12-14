# core/plugins/mindpalace/routes/transfer.py
# Per-tab, per-scope import/export (Krem's ask, 2026-07-11: "If I export
# sapphire self, it's only self for her").
#
# Format: portable JSON, ONE layer × ONE scope per file.
#   - entity references travel by NAME (ids never survive machines)
#   - mention edges export as entity names, re-seeded against whatever
#     exists in the target scope at import (missing names skip cleanly)
#   - derived_from chunk→chunk provenance survives when both ends are in
#     the same file (intra-file index pairs)
#   - embeddings are EXCLUDED — the backfill sweep regenerates them
# Import is additive + idempotent: exact (content, created) matches in the
# target scope+layer skip, so re-importing a file is a no-op. A self-sheet
# section arriving where a current one lives becomes HISTORY (superseded),
# never clobbers the living sheet.

import json
import logging

logger = logging.getLogger(__name__)

FORMAT = 'mindpalace-export'
VERSION = 1


def _pt():
    from plugins.mindpalace.tools import palace_tools
    return palace_tools


def _parse_meta(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def export_data(query=None, **_):
    """GET transfer/export?scope=&layer= → the export object (the UI saves
    it as a file client-side)."""
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    q = query or {}
    scope = q.get('scope') or 'default'
    layer, err = pt._validate_layer(q.get('layer'))
    if err or not layer:
        return {'error': err or 'layer is required'}, 400

    with pt._get_connection() as conn:
        cur = conn.cursor()
        rows = cur.execute(
            'SELECT c.id, c.content, c.tier, c.label, c.favorite, c.importance, '
            'c.private_key, c.meta, c.created, c.updated, c.source, c.chunk_index, '
            'e.name, c.wr_model, c.wr_provider, c.wr_private, c.origin_name, c.origin '
            'FROM chunks c LEFT JOIN entities e ON e.id = c.entity_id '
            'WHERE c.scope = ? AND c.layer = ? ORDER BY c.created, c.id',
            (scope, layer)).fetchall()
        ids = [r[0] for r in rows]
        index_of = {cid: i for i, cid in enumerate(ids)}
        mentions, derived, retells = {}, {}, {}
        if ids:
            ph = ','.join('?' * len(ids))
            if layer == 'daily':
                # A day's own links (kind 'retells'), by name. Without them an
                # import matched the text again: a link the person had taken
                # off came back and one made by hand was lost.
                for src, name in cur.execute(
                        f"SELECT d.src_id, e.name FROM edges d JOIN entities e ON e.id = d.dst_id "
                        f"WHERE d.src_type = 'chunk' AND d.dst_type = 'entity' AND d.src_id IN ({ph}) "
                        f"ORDER BY d.id", ids).fetchall():
                    if name not in retells.setdefault(src, []):
                        retells[src].append(name)
            for src, name in cur.execute(
                    f"SELECT d.src_id, e.name FROM edges d "
                    f"JOIN entities e ON e.id = d.dst_id "
                    f"WHERE d.src_type = 'chunk' AND d.dst_type = 'entity' "
                    f"AND d.kind = 'mentions' AND d.src_id IN ({ph})", ids).fetchall():
                mentions.setdefault(src, []).append(name)
            for src, dst in cur.execute(
                    f"SELECT src_id, dst_id FROM edges "
                    f"WHERE src_type = 'chunk' AND dst_type = 'chunk' "
                    f"AND kind = 'derived_from' AND src_id IN ({ph})", ids).fetchall():
                if dst in index_of:
                    derived.setdefault(src, []).append(index_of[dst])
        entities = []
        if layer == 'entities':
            entities = [
                {'name': r[0], 'kind': r[1], 'meta': _parse_meta(r[2]),
                 'created': r[3], 'updated': r[4],
                 'writer': pt.writer_dict(r[5], r[6], r[7], r[8], r[9])}
                for r in cur.execute(
                    'SELECT name, kind, meta, created, updated, wr_model, wr_provider, '
                    'wr_private, origin_name, origin FROM entities '
                    'WHERE scope = ? ORDER BY name COLLATE NOCASE', (scope,)).fetchall()]

    idx_of = {r[0]: i for i, r in enumerate(rows)}       # row id -> its place in this file
    chunks = []
    for r in rows:
        (cid, content, tier, label, favorite, importance,
         private_key, meta, created, updated, source, chunk_index, ename,
         wr_model, wr_provider, wr_private, origin_name, origin) = r
        c = {'content': content, 'created': created, 'updated': updated}
        # Who wrote it travels with the row: a private-model memory stays
        # one on the Sapphire that imports it.
        c['writer'] = pt.writer_dict(wr_model, wr_provider, wr_private, origin_name, origin)
        if tier is not None:
            c['tier'] = tier
        if label:
            c['label'] = label
        if favorite:
            c['favorite'] = True
        if importance is not None:
            c['importance'] = importance
        if private_key:
            c['private_key'] = private_key
        if source:
            c['source'] = source
        if chunk_index is not None:
            c['chunk_index'] = chunk_index
        if ename:
            c['entity'] = ename
        m = _parse_meta(meta)
        if m:
            c['meta'] = m
        if cid in mentions:
            c['mentions'] = mentions[cid]
        if layer == 'daily':
            c['retells'] = retells.get(cid, [])     # present even when empty: "linked to nothing" is an answer
        if cid in derived:
            c['derived_from_idx'] = derived[cid]
        if layer == 'goals' and m:
            # A subtask or a note names its goal by THIS install's row id,
            # which means nothing anywhere else. Its goal's place in this file
            # travels beside it, and the import re-makes the link from that.
            for key in ('parent_goal', 'progress_of'):
                if m.get(key) in idx_of:
                    c[key + '_idx'] = idx_of[m[key]]
        chunks.append(c)

    return {'format': FORMAT, 'version': VERSION, 'layer': layer,
            'scope': scope, 'exported': pt._now(),
            'counts': {'chunks': len(chunks), 'entities': len(entities)},
            'entities': entities, 'chunks': chunks}


def import_data(body=None, **_):
    """POST transfer/import {scope, expect_layer, data} → summary (below).
    Rows that arrive marked for private models into an install whose memory
    split is off switch it on, and the summary says so (`split_switched_on`)."""
    pt = _pt()
    with pt.arrivals() as came:
        out = _import_data(body=body)
    if isinstance(out, dict) and out.get('success') and pt.split_on_for(came):
        out['split_switched_on'] = True
    return out


def _import_data(body=None, **_):
    """Additive, idempotent; imports INTO `scope` regardless of the file's
    origin scope."""
    pt = _pt()
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}, 500
    b = body or {}
    # Import writes require an explicit target scope (scout class, 2026-07-19).
    scope = (b.get('scope') or '').strip()
    if not scope:
        return {'error': 'scope required'}, 400
    data = b.get('data')
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        return {'error': 'Not a Mind Palace export file'}, 400
    if data.get('version') != VERSION:
        return {'error': f"Unsupported export version {data.get('version')}"}, 400
    layer, err = pt._validate_layer(data.get('layer'))
    if err or not layer:
        return {'error': 'Export file has no valid layer'}, 400
    expect = b.get('expect_layer')
    if expect and layer != expect:
        return {'error': f"This is a '{layer}' export — import it from the "
                         f"{layer.capitalize()} tab"}, 400
    chunks = data.get('chunks') or []
    now = pt._now()
    keep_stamps = bool(b.get('keep_librarian_stamps'))

    if layer == 'daily':
        # Days arrive whole or not at all (tools/daily.py import_days): the
        # row-by-row path below dedupes on content+created, and every piece
        # of a day shares `created`.
        from plugins.mindpalace.tools import daily
        with pt._get_connection() as conn:
            cur = conn.cursor()
            out = daily.import_days(pt, cur, scope, chunks, data.get('scope'), now)
            if out['imported']:
                pt._ledger(scope, 'import', 'imported', layer=layer, cursor=cur,
                           summary=(f"imported {out['days']} days ({out['imported']} pieces) from a file"
                                    + (f" ({out['skipped']} pieces skipped)" if out['skipped'] else '')),
                           detail={'src_scope': data.get('scope')})
            conn.commit()
        if out['imported']:
            pt.kick_backfill()
        try:
            pt._publish_mind(layer, scope, 'save')
        except Exception:
            pass
        logger.info(f"[MINDPALACE] Import into '{scope}'/daily: {out['days']} days, "
                    f"{out['imported']} pieces, {out['skipped']} skipped")
        return {'success': True, 'imported': out['imported'], 'skipped': out['skipped'],
                'entities_upserted': 0, 'edges_seeded': 0, 'arrived_as_history': 0}

    imported = skipped = edges_seeded = ents_upserted = as_history = ticks_cleared = 0
    with pt._get_connection() as conn:
        cur = conn.cursor()
        from plugins.mindpalace.tools import metadata as md

        # Entities first (entities-layer files carry the full records).
        for e in data.get('entities') or []:
            name = (e.get('name') or '').strip()
            if not name:
                continue
            known = cur.execute('SELECT 1 FROM entities WHERE name = ? COLLATE NOCASE '
                                'AND scope = ?', (name, scope)).fetchone()
            eid = pt.upsert_entity(cur, name, scope, kind=e.get('kind'))
            if not known:
                pt._apply_writer(cur, eid, e.get('writer'), table='entities')
            fields = ((e.get('meta') or {}).get('fields') or {})
            if fields:
                if known and isinstance(e.get('writer'), dict) and e['writer'].get('private'):
                    # The same person, already here and public: the fields
                    # arriving are a private model's, so the card they land
                    # on becomes private (only the person's switch releases).
                    cur.execute('UPDATE entities SET wr_private = 1 WHERE id = ?', (eid,))
                    pt.arrived(eid)     # a private mark that came in beside _apply_writer: counted too
                row = cur.execute('SELECT meta FROM entities WHERE id = ?',
                                  (eid,)).fetchone()
                meta = _parse_meta(row[0]) or {}
                had = dict(meta.get('fields') or {})
                merged = dict(had)
                merged.update(fields)          # incoming wins per key
                # ...but a tick is for ONE address. On a card already here,
                # only the person's own tick over the same address stands; on
                # a new card the file's own pair arrives whole, when it is
                # the person importing (a file is not an API key's way to
                # give her leave to mail or call someone).
                trusted = fields if (not known and not pt.token_at_the_page()) else None
                if pt.honest_ticks(had, merged, trusted):
                    ticks_cleared += 1
                meta['fields'] = merged
                cur.execute('UPDATE entities SET meta = ?, updated = ? WHERE id = ?',
                            (json.dumps(meta, ensure_ascii=False), now, eid))
            ents_upserted += 1

        def entity_id_of(name):
            row = cur.execute(
                "SELECT id FROM entities WHERE name = ? COLLATE NOCASE "
                "AND scope IN (?, 'global')", (name, scope)).fetchone()
            return row[0] if row else None

        # Legacy 'self' files may carry free notes (the layer retired
        # 2026-07-26) — those arrive as events, so the idempotency set must
        # look in both layers or a re-import would duplicate them.
        lay_set = ('self', 'events') if layer == 'self' else (layer,)
        lph = ','.join('?' * len(lay_set))
        existing = {(r[0], r[1]): r[2] for r in cur.execute(
            f'SELECT content, created, id FROM chunks WHERE scope = ? '
            f'AND layer IN ({lph})', (scope, *lay_set)).fetchall()}
        local_of = {}       # place in the file -> this install's row, rows already here included
        sections_taken = set()
        if layer == 'self':
            from plugins.mindpalace.tools import self_tools as st
            sections_taken = set(st._current_sections(cur, scope).keys())

        id_by_index = {}
        for i, c in enumerate(chunks):
            content = (c.get('content') or '').strip()
            created = c.get('created') or now
            if not content or (content, created) in existing:
                if content:
                    local_of[i] = existing[(content, created)]
                skipped += 1
                continue
            existing[(content, created)] = None          # a second copy later in this file is a duplicate too
            raw_meta = c.get('meta') or {}
            meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
            # Librarian verdict stamps are per-install: carried in, they
            # arrive PRE-DRAINED and this install's passes silently skip
            # every imported row (no requeue exists for link/dedup/sort).
            # The verdicts' DATA (event_date, links as mention edges) still
            # travels; only the "already reviewed" markers reset. Escape
            # hatch: keep_librarian_stamps=true in the request body.
            if not keep_stamps:
                for k in ('librarian_at', 'temporal_at', 'link_at', 'dedup_at'):
                    meta.pop(k, None)
            # Lineage ids are per-install too — a foreign derived_from is a
            # dense small integer that WILL resolve to an unrelated local
            # chunk, and fold_promotion_clones would then delete this row as
            # a "clone" of it (Lane-2 scout, reproduced 2026-07-27). Intra-
            # file provenance travels as derived_from_idx and is re-minted
            # below with LOCAL ids; the foreign numbers are meaningless by
            # construction and dangerous by coincidence.
            meta.pop('derived_from', None)
            meta.pop('promoted_to', None)
            # Import keys name the SOURCE install's classic rows (dense ids from
            # 1 everywhere): carried in, they shadow this install's own classic
            # rows as "already imported", and Scrub can then delete them.
            # library_migrated points at a Library doc this file doesn't carry.
            meta.pop('import_key', None)
            meta.pop('library_migrated', None)
            # A goal's subtasks and notes name it by the source install's row
            # id, the same class as derived_from above: carried in, a subtask
            # attached itself to whichever local goal held that number (in any
            # scope), and deleting that goal deleted it. The link travels as
            # parent_goal_idx / progress_of_idx and is re-made below with LOCAL
            # ids. A file from before those existed brings its rows in unlinked.
            meta.pop('parent_goal', None)
            meta.pop('progress_of', None)
            meta['import_src'] = data.get('scope')
            # Section names pass through the sanitizer so a pre-rename
            # export ('projects') lands under its living alias ('growing')
            # as HISTORY — not as a resurrected sibling section beside it.
            sec = None
            if layer == 'self' and meta.get('section'):
                from plugins.mindpalace.tools import self_tools as _st
                sec = _st._sanitize_section(meta.get('section'))
                if sec:
                    meta['section'] = sec
            row_layer = layer
            if layer == 'self':
                if sec and not meta.get('superseded_at'):
                    if sec in sections_taken:
                        meta['superseded_at'] = now   # arrives as history
                        as_history += 1
                    else:
                        sections_taken.add(sec)
                elif not sec:
                    # Legacy free note: the migration's contract applied at
                    # the door — lands in events wearing the stamp, instead
                    # of sitting invisible until the next boot retag.
                    meta['was_self_layer'] = True
                    row_layer = 'events'
            entity_id = None
            if c.get('entity'):
                entity_id = entity_id_of(c['entity']) or \
                    pt.upsert_entity(cur, c['entity'], scope)
            cur.execute(
                'INSERT INTO chunks (layer, scope, content, entity_id, tier, label, '
                'favorite, importance, private_key, meta, created, updated, '
                'source, chunk_index) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (row_layer, scope, content, entity_id, c.get('tier'), c.get('label'),
                 1 if c.get('favorite') else 0, c.get('importance'),
                 c.get('private_key'), json.dumps(meta, ensure_ascii=False),
                 created, c.get('updated') or created,
                 c.get('source'), c.get('chunk_index')))
            new_id = cur.lastrowid
            pt._stamp_writer(cur, new_id, imported=True)
            pt._apply_writer(cur, new_id, c.get('writer'), public=(row_layer == 'self'))
            id_by_index[i] = new_id
            local_of[i] = existing[(content, created)] = new_id
            imported += 1
            names = [n for n in (c.get('mentions') or []) if isinstance(n, str)]
            eids = [eid for eid in (entity_id_of(n) for n in names) if eid]
            if eids:
                edges_seeded += md.seed_edges(cur, new_id, eids, now)

        # Second pass: intra-file derived_from provenance.
        for i, c in enumerate(chunks):
            if i not in id_by_index:
                continue
            for j in c.get('derived_from_idx') or []:
                if isinstance(j, int) and j in id_by_index:
                    cur.execute(
                        "INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                        "VALUES ('chunk', ?, 'chunk', ?, 'derived_from', 1.0, ?)",
                        (id_by_index[i], id_by_index[j], now))
        # Goals: a subtask or note is tied to its goal's row in THIS install.
        if layer == 'goals':
            from plugins.mindpalace.tools import goal_tools as gt
            for i, c in enumerate(chunks):
                if i not in id_by_index:
                    continue
                for key, kind in (('parent_goal', 'subtask_of'), ('progress_of', 'progress_of')):
                    j = c.get(key + '_idx')
                    goal = local_of.get(j) if isinstance(j, int) and not isinstance(j, bool) else None
                    if goal and goal != id_by_index[i]:
                        cur.execute("UPDATE chunks SET meta = json_set(COALESCE(meta, '{}'), ?, ?) "
                                    "WHERE id = ?", ('$.' + key, goal, id_by_index[i]))
                        gt._link(cur, id_by_index[i], goal, kind, now)
        if imported or ents_upserted:
            pt._ledger(scope, 'import', 'imported', layer=layer, cursor=cur,
                       summary=(f"imported {imported} {layer} chunks from a file"
                                + (f", {ents_upserted} entities" if ents_upserted else '')
                                + (f" ({skipped} skipped)" if skipped else '')),
                       detail={'src_scope': data.get('scope'),
                               'as_history': as_history})
        conn.commit()

    if imported:
        # Kick the embedding sweep NOW instead of waiting for the next
        # search — exports exclude embeddings, and a dedup pass fired right
        # after an import would otherwise see an empty batch.
        pt.kick_backfill()
    try:
        pt._publish_mind(layer, scope, 'save')
    except Exception:
        pass
    logger.info(f"[MINDPALACE] Import into '{scope}'/{layer}: {imported} new, "
                f"{skipped} skipped, {ents_upserted} entities, {edges_seeded} edges")
    return {'success': True, 'imported': imported, 'skipped': skipped,
            'entities_upserted': ents_upserted, 'edges_seeded': edges_seeded,
            # cards whose email or phone changed under an Allow tick: the tick is off, the person sets it again
            'ticks_cleared': ticks_cleared,
            'arrived_as_history': as_history}
