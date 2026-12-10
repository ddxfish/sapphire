# core/plugins/mindpalace/tools/import_tools.py
# v2 → v3 memory importer. Copies the classic memory system's three DBs
# (memory.db, knowledge.db) into the mind palace's single mind.db, mapping
# every old row onto the chunk/entity model.
#
# HARD contract:
#   - Source DBs are opened READ-ONLY (mode=ro URI). They are NEVER written:
#     the old data stays exactly as it was (the classic engine itself left core
#     in v3 rung 3I). This importer is additive-only on the destination side.
#   - Idempotent: every copied chunk records meta.import_key = "v2:<store>:<id>".
#     A single up-front query loads all existing keys into a set; rows whose key
#     is already present are skipped. Re-running copies zero duplicates.
#   - Scope-independent: copies ALL scopes verbatim, including 'global'. The
#     global write-block that gates the AI's own writes does NOT apply here —
#     import is a bulk copy, not an AI write.
#   - Provenance triple is all-or-nothing: (embedding, embedding_provider,
#     embedding_dim) travel together byte-for-byte, or all three land NULL and
#     the backfill re-embeds later with the correct 'search_document' prefix.
#   - Timestamps are normalized to one ISO-8601 UTC-with-offset format (the
#     format palace_tools._now() emits) so lexicographic ORDER BY stays
#     chronological across imported + native rows.

import json
import sqlite3
import logging
import threading
from pathlib import Path
from datetime import datetime, timezone
from core import paths
from core import acting

logger = logging.getLogger(__name__)

ENABLED = True
EMOJI = '📦'
TOOL_CATEGORY = 'memory'
GROUP = 'Mind Palace'   # Toolsets UI merges same-GROUP modules

AVAILABLE_FUNCTIONS = ['import_v2']

TOOLS = [
    {
        "type": "function",
        "class": "data",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "import_v2",
            "description": (
                "Copy the classic memory system's data (memories, people, knowledge, goals) into the mind palace, ALL"
                " scopes. The old DBs are read-only and untouched. Safe to re-run: imported rows are skipped."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "what": {
                        "type": "string",
                        "enum": ["memories", "people", "knowledge", "goals", "all"],
                        "description": "Default all",
                        "default": "all"
                    }
                }
            }
        }
    },
]

COMMIT_EVERY = 500


# ─── Source DB paths (anchored like palace_tools / classic memory plugin) ─────

def _source_path(config, filename: str) -> Path:
    # the config it was HANDED says which install's files to read (the app's
    # own config sits at the project root, which means the live data folder)
    return paths.user(filename, base=Path(config.__file__).parent)


def _connect_ro(path: Path):
    """Open a source DB strictly read-only. mode=ro forbids any write; if the
    file is missing sqlite raises OperationalError, which the caller treats as
    'store absent' (skip, not error). ro_uri keeps a UNC install readable."""
    from core.fs_utils import ro_uri
    return sqlite3.connect(ro_uri(path), uri=True)


def _columns(cursor, table: str) -> set:
    """Column-name set for a table via PRAGMA. Empty set = table absent."""
    try:
        cursor.execute(f"PRAGMA table_info({table})")
        return {row[1] for row in cursor.fetchall()}
    except sqlite3.DatabaseError:
        return set()


def _get(row: dict, *names):
    """First present, non-None value among candidate column names."""
    for n in names:
        if n in row and row[n] is not None:
            return row[n]
    return None


# ─── Timestamp normalization ──────────────────────────────────────────────────

def _normalize_ts(raw):
    """Return (iso_utc_str, original_or_None).

    Rules (the old system mixed formats; the palace requires uniform ISO-8601
    UTC with offset):
      - 'YYYY-MM-DD HH:MM:SS[.ffffff]' (SPACE separator) = SQLite
        CURRENT_TIMESTAMP = already UTC, naive → attach UTC → isoformat.
      - 'T'-separated naive = legacy Python local-time isoformat → interpret in
        the system local timezone → convert to UTC.
      - tz-aware anything → convert to UTC.
      - unparseable / NULL → palace _now(), and hand back the original string so
        the caller can record it in meta.original_timestamp.
    """
    from plugins.mindpalace.tools import palace_tools

    if raw is None:
        return palace_tools._now(), None

    s = str(raw).strip()
    if not s:
        return palace_tools._now(), str(raw)

    space_sep = ('T' not in s) and (' ' in s)
    try:
        # fromisoformat handles both ' ' and 'T' separators and optional offset.
        dt = datetime.fromisoformat(s)
    except ValueError:
        return palace_tools._now(), s

    try:
        if dt.tzinfo is not None:
            # Already tz-aware → normalize to UTC.
            dt = dt.astimezone(timezone.utc)
        elif space_sep:
            # SQLite CURRENT_TIMESTAMP: UTC wall-clock, just missing the tzinfo.
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            # 'T'-separated naive: legacy local-time isoformat. Interpret in the
            # system local zone, then convert to UTC.
            dt = dt.astimezone(timezone.utc)
    except (OSError, OverflowError, ValueError):
        # Windows' localtime() refuses pre-1970 and far-future stamps — a
        # bad row must not take the preview or the import thread down.
        dt = dt.replace(tzinfo=timezone.utc)

    return dt.isoformat(timespec='seconds'), None


# ─── Provenance triple (all-or-nothing) ──────────────────────────────────────

def _active_provenance():
    """(provider_id, dim) of the embedder the palace writes with, (None, None)
    when there is none. Tests patch this."""
    from plugins.mindpalace.tools import palace_tools
    return palace_tools._active_provenance()


def _provenance(row: dict):
    """Carry (embedding, embedding_provider, embedding_dim) byte-for-byte only
    if all three are present AND they are the active embedder's; otherwise
    all three NULL and the backfill embeds the row. A vector stamped by a
    provider the user has since left is one recall can never match, and the
    backfill only fills NULLs: copied verbatim, those rows were invisible to
    semantic search for good (migration hunt 2026-11-01, C3)."""
    emb = _get(row, 'embedding')
    prov = _get(row, 'embedding_provider')
    dim = _get(row, 'embedding_dim')
    from core.embeddings import KEPT_NEAR
    if emb is None and prov == KEPT_NEAR:
        # no vector ON PURPOSE (a private turn's words, held back from a far
        # embedder): the mark comes along, or the backfill sends them out
        return None, KEPT_NEAR, None
    if emb is None or prov is None or dim is None:
        return None, None, None
    pid, adim = _active_provenance()
    if (pid and prov != pid) or (adim and dim != adim):
        return None, None, None
    return emb, prov, dim


# ─── Insert helper ────────────────────────────────────────────────────────────

def _insert_chunk(cursor, *, layer, scope, content, created, updated,
                  entity_id=None, tier=None, chunk_index=None, source=None,
                  label=None, private_key=None, meta=None, importance=None,
                  embedding=None, embedding_provider=None, embedding_dim=None):
    cursor.execute(
        'INSERT INTO chunks (layer, scope, content, entity_id, tier, chunk_index, '
        'source, label, private_key, meta, importance, created, updated, '
        'embedding, embedding_provider, embedding_dim) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (layer, scope, content, entity_id, tier, chunk_index,
         source, label, private_key, meta, importance, created, updated,
         embedding, embedding_provider, embedding_dim)
    )
    # The classic stores recorded no writer: no model, this Sapphire. Public,
    # with one exception: the one mark classic kept of a private turn is
    # "these words were held back from a far embedder" (KEPT_NEAR). Here that
    # turn's rows are private-model rows, hidden from a cloud model; copied as
    # public they were shown to one. Closed side: the person can release them.
    from plugins.mindpalace.tools import palace_tools
    from core.embeddings import KEPT_NEAR
    palace_tools._stamp_writer(cursor, cursor.lastrowid, imported=True,
                               private=True if embedding_provider == KEPT_NEAR else None)


# ─── Per-store importers ──────────────────────────────────────────────────────
# redo: {a classic row's key: the key it is copied under THIS time}. A row that
# was copied before and has CHANGED in the old database since (see _classify)
# comes in again as a row of its own, beside the older copy: additive, never
# an overwrite of what the palace holds, and never a silent skip.


def _again_key(key, fp):
    return f"{key}~{fp}"


def _import_memories(config, dest_cursor, existing_keys, scopes_seen, skip_keys=frozenset(), redo=None):
    """memories → chunks(layer='events'). Returns (copied, skipped, failed)."""
    redo = redo or {}
    path = _source_path(config, "memory.db")
    if not path.exists():
        return None  # signals "source absent"

    copied = skipped = failed = 0
    with _connect_ro(path) as src:
        src.row_factory = sqlite3.Row
        scur = src.cursor()
        cols = _columns(scur, 'memories')
        if not cols:
            return (0, 0, 0)

        # Every column: what the palace has no place for (classic's
        # importance, keywords, context) rides in meta.classic. Nothing a row
        # held is dropped, and nothing is guessed onto the palace's own scale.
        handled = {'id', 'content', 'timestamp', 'scope', 'label', 'private_key',
                   'embedding', 'embedding_provider', 'embedding_dim'}
        scur.execute("SELECT * FROM memories")

        from plugins.mindpalace.tools import temporal
        from plugins.mindpalace.tools.palace_tools import _strip_stamps_enabled
        strip = _strip_stamps_enabled()
        pending = 0
        for r in scur.fetchall():
            row = {k: r[k] for k in r.keys()}
            old_id = row.get('id')
            key = f"v2:memories:{old_id}"
            if key in skip_keys:
                continue
            key = redo.get(key, key)
            if key in existing_keys:
                skipped += 1
                continue

            content = row.get('content')
            if content is None or not str(content).strip():
                failed += 1
                continue

            scope = row.get('scope') or 'default'
            scopes_seen.add(scope)
            label = row.get('label')
            private_key = row.get('private_key')
            created, original = _normalize_ts(row.get('timestamp'))
            emb, prov, dim = _provenance(row)
            if strip:
                content, stamp = temporal.strip_stamp(str(content), created)
                if stamp:
                    # the copied vector was for the stamped text; a kept-near
                    # mark is about whose words they are and stays with them
                    from core.embeddings import KEPT_NEAR
                    emb = dim = None
                    prov = prov if prov == KEPT_NEAR else None

            meta = {"import_key": key}
            if original is not None:
                meta["original_timestamp"] = original
            kept = {c: row[c] for c in sorted(cols - handled) if row.get(c) not in (None, '')}
            if kept:
                meta["classic"] = kept

            try:
                _insert_chunk(
                    dest_cursor, layer='events', scope=scope, content=content,
                    created=created, updated=created, label=label,
                    private_key=private_key, source='memory v2',
                    meta=json.dumps(meta),
                    embedding=emb, embedding_provider=prov, embedding_dim=dim,
                )
            except Exception as e:
                logger.error(f"[MINDPALACE] import memory {old_id} failed: {e}")
                failed += 1
                continue

            existing_keys.add(key)
            copied += 1
            pending += 1
            if pending >= COMMIT_EVERY:
                dest_cursor.connection.commit()
                pending = 0

    return (copied, skipped, failed)


def _import_people(config, dest_cursor, existing_keys, scopes_seen, skip_keys=frozenset(), redo=None):
    """people → entities row + one tier-1 entities-layer chunk each.
    Returns (copied, skipped, failed)."""
    from plugins.mindpalace.tools import palace_tools

    redo = redo or {}
    path = _source_path(config, "knowledge.db")
    if not path.exists():
        return None

    copied = skipped = failed = 0
    with _connect_ro(path) as src:
        src.row_factory = sqlite3.Row
        scur = src.cursor()
        cols = _columns(scur, 'people')
        if not cols:
            return (0, 0, 0)

        scur.execute("SELECT * FROM people")
        pending = 0
        for r in scur.fetchall():
            row = {k: r[k] for k in r.keys()}
            old_id = row.get('id')
            key = f"v2:people:{old_id}"
            if key in skip_keys:
                continue
            key = redo.get(key, key)
            if key in existing_keys:
                skipped += 1
                continue

            name = _get(row, 'name')
            if not name or not str(name).strip():
                failed += 1
                continue
            name = str(name).strip()
            scope = row.get('scope') or 'default'
            scopes_seen.add(scope)

            # The headline chunk is WHO they are: the description, else the
            # v1 free-text notes (its bio slot), else the bare name. Contact
            # fields live in entities.meta.fields only — printing them here
            # too put every field on the wake card twice and phone/email/
            # address into every wake (2026-10-31).
            content = next((str(_get(row, col)).strip() for col in ('description', 'notes')
                            if _get(row, col) is not None and str(_get(row, col)).strip()),
                           name)

            # meta bag: whitelist flags + any leftover columns we didn't map.
            meta = {"import_key": key}
            handled = {'id', 'name', 'scope', 'embedding', 'embedding_provider',
                       'embedding_dim', 'relationship', 'phone', 'email',
                       'address', 'notes', 'description', 'created_at', 'updated_at'}
            for col in cols:
                if col in handled:
                    continue
                val = row.get(col)
                if val is not None:
                    meta[col] = val

            created, original = _normalize_ts(_get(row, 'created_at', 'updated_at'))
            if original is not None:
                meta["original_timestamp"] = original
            emb, prov, dim = _provenance(row)

            try:
                entity_id = palace_tools.upsert_entity(
                    dest_cursor, name, scope, kind='person', imported=True)
                # Structured contact fields → entity meta.fields (template
                # system / contacts provider). Existing palace fields win —
                # the palace is the live system, the old store is history.
                efields = {}
                for col in ('relationship', 'phone', 'email', 'address', 'notes'):
                    val = _get(row, col)
                    if val is not None and str(val).strip():
                        efields[col] = str(val).strip()
                if row.get('email_whitelisted'):
                    efields['allow_email'] = True
                if row.get('call_whitelisted'):
                    efields['allow_call'] = True
                if efields:
                    erow = dest_cursor.execute(
                        'SELECT meta FROM entities WHERE id = ?', (entity_id,)).fetchone()
                    try:
                        emeta = json.loads(erow[0]) if erow and erow[0] else {}
                    except Exception:
                        emeta = {}
                    had = emeta.get('fields') or {}
                    merged = {**efields, **had}
                    # The old store's tick was for the old store's address:
                    # it stands only where that address is the one the card
                    # ends up with (the palace's own address wins above).
                    palace_tools.honest_ticks(had, merged, efields)
                    emeta['fields'] = merged
                    dest_cursor.execute('UPDATE entities SET meta = ? WHERE id = ?',
                                        (json.dumps(emeta), entity_id))
                _insert_chunk(
                    dest_cursor, layer='entities', scope=scope, content=content,
                    created=created, updated=created, entity_id=entity_id, tier=1,
                    source='people v2', meta=json.dumps(meta),
                    embedding=emb, embedding_provider=prov, embedding_dim=dim,
                )
            except Exception as e:
                logger.error(f"[MINDPALACE] import person {old_id} failed: {e}")
                failed += 1
                continue

            existing_keys.add(key)
            copied += 1
            pending += 1
            if pending >= COMMIT_EVERY:
                dest_cursor.connection.commit()
                pending = 0

    return (copied, skipped, failed)


def _import_knowledge(config, dest_cursor, existing_keys, scopes_seen, skip_keys=frozenset(), redo=None):
    """knowledge_entries → chunks(layer='knowledge'). Preserves the sub-chunk
    group identity (label, source, chunk_index) for future neighbor-stitching.
    Returns (copied, skipped, failed)."""
    redo = redo or {}
    path = _source_path(config, "knowledge.db")
    if not path.exists():
        return None

    # The Library's boot migration reads knowledge.db DIRECTLY (before this
    # import ever runs on a fresh cycle) and files each (scope, tab, source)
    # group as a document under a libmig:v1 key. The palace copy of exactly
    # those groups is flagged library_migrated so reads defer to the Library
    # instead of serving the same knowledge twice. One whole-run flag here
    # also hid knowledge added AFTER that migration: in mind.db, out of every
    # read, in no Library (migration hunt 2026-11-01, C1). When unsure,
    # a doubled surface beats dark content.
    try:
        from plugins.mindpalace.tools import library
        lib_keys = library._existing_import_keys()
    except Exception:
        lib_keys = set()

    copied = skipped = failed = 0
    with _connect_ro(path) as src:
        src.row_factory = sqlite3.Row
        scur = src.cursor()
        tab_cols = _columns(scur, 'knowledge_tabs')
        entry_cols = _columns(scur, 'knowledge_entries')
        if not entry_cols:
            return (0, 0, 0)

        # Tab lookup: id → (name, type, scope). Columns are defensive.
        tabs = {}
        if tab_cols:
            scur.execute("SELECT * FROM knowledge_tabs")
            for r in scur.fetchall():
                trow = {k: r[k] for k in r.keys()}
                tabs[trow.get('id')] = {
                    'name': _get(trow, 'name'),
                    'type': _get(trow, 'type'),
                    'scope': _get(trow, 'scope'),
                    'description': _get(trow, 'description'),
                }

        scur.execute("SELECT * FROM knowledge_entries")
        pending = rag = 0
        for r in scur.fetchall():
            row = {k: r[k] for k in r.keys()}
            old_id = row.get('id')
            key = f"v2:knowledge:{old_id}"
            if key in skip_keys:
                continue
            key = redo.get(key, key)
            if key in existing_keys:
                skipped += 1
                continue

            content = _get(row, 'content')
            if content is None or not str(content).strip():
                failed += 1
                continue

            tab = tabs.get(row.get('tab_id'), {})
            tab_name = tab.get('name')
            tab_type = tab.get('type')
            # scope: entry's own (if the column exists) → tab's → 'default'.
            scope = _get(row, 'scope') or tab.get('scope') or 'default'
            if str(scope).startswith('__rag__:'):
                # A chat's attached documents, scoped by CHAT NAME — core's
                # per-chat RAG under either engine, never memory. Importing
                # them minted a palace scope per chat (a private chat's name
                # in the scope list) and made attachments permanent knowledge
                # (scout find 2026-10-30; classic_memory_rows excludes them).
                rag += 1
                continue
            scopes_seen.add(scope)
            label = tab_name.lower() if tab_name else None
            chunk_index = _get(row, 'chunk_index')
            source = _get(row, 'source_filename')

            created, original = _normalize_ts(_get(row, 'created_at', 'updated_at'))
            meta = {"import_key": key, "tab": tab_name, "tab_type": tab_type}
            if tab.get('description'):
                meta["tab_description"] = tab['description']
            if f"libmig:v1:{scope}:{row.get('tab_id')}:{source or f'entry:{old_id}'}" in lib_keys:
                meta["library_migrated"] = "v1-boot"
            if original is not None:
                meta["original_timestamp"] = original
            emb, prov, dim = _provenance(row)

            try:
                _insert_chunk(
                    dest_cursor, layer='knowledge', scope=scope, content=content,
                    created=created, updated=created, chunk_index=chunk_index,
                    source=source, label=label, meta=json.dumps(meta),
                    embedding=emb, embedding_provider=prov, embedding_dim=dim,
                )
            except Exception as e:
                logger.error(f"[MINDPALACE] import knowledge {old_id} failed: {e}")
                failed += 1
                continue

            existing_keys.add(key)
            copied += 1
            pending += 1
            if pending >= COMMIT_EVERY:
                dest_cursor.connection.commit()
                pending = 0

    if rag:
        logger.info(f"[MINDPALACE] import: {rag} per-chat attachment rows left in place")
    return (copied, skipped, failed)


def _import_goals(config, dest_cursor, existing_keys, scopes_seen, skip_keys=frozenset(), redo=None):
    """goals.db → chunks(layer='goals') + subtask_of / progress_of edges.
    Two-pass so subtasks map to their parents' NEW ids. Permanent goals land
    in the never-fades band (importance 0.95). Returns (copied, skipped,
    failed)."""
    redo = redo or {}
    path = _source_path(config, "goals.db")
    if not path.exists():
        return None

    copied = skipped = failed = 0
    with _connect_ro(path) as src:
        src.row_factory = sqlite3.Row
        scur = src.cursor()
        if not _columns(scur, 'goals'):
            return (0, 0, 0)
        rows = [dict(r) for r in scur.execute(
            "SELECT * FROM goals ORDER BY parent_id IS NOT NULL, id").fetchall()]
        notes = [dict(r) for r in scur.execute(
            "SELECT * FROM goal_progress ORDER BY id").fetchall()] \
            if _columns(scur, 'goal_progress') else []

    id_map = {}   # old goal id → new chunk id
    now = None

    def _stamp_goal(row, parent_new=None):
        nonlocal copied, failed
        old_id = row.get('id')
        key = f"v2:goal:{old_id}"
        if key in skip_keys:
            return 'left'
        key = redo.get(key, key)
        if key in existing_keys:
            return 'skipped'
        title = (row.get('title') or '').strip()
        if not title:
            return 'failed'
        scope = row.get('scope') or 'default'
        scopes_seen.add(scope)
        created, original = _normalize_ts(row.get('created_at') or row.get('updated_at'))
        meta = {'import_key': key, 'added_by': 'ai',
                'goal_status': row.get('status') or 'active',
                'priority': row.get('priority') or 'medium'}
        if row.get('description'):
            meta['description'] = row['description']
        if row.get('completed_at'):
            meta['completed_at'] = row['completed_at']
        if row.get('permanent'):
            meta['permanent'] = True
        if original is not None:
            meta['original_timestamp'] = original
        if parent_new is not None:
            meta['parent_goal'] = parent_new
        try:
            _insert_chunk(dest_cursor, layer='goals', scope=scope, content=title,
                          created=created, updated=created,
                          meta=json.dumps(meta),
                          importance=0.95 if row.get('permanent') else None)
            new_id = dest_cursor.lastrowid
            id_map[old_id] = new_id
            if parent_new is not None:
                dest_cursor.execute(
                    "INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                    "VALUES ('chunk', ?, 'chunk', ?, 'subtask_of', 1.0, ?)",
                    (new_id, parent_new, created))
            return 'copied'
        except Exception as e:
            logger.error(f"[MINDPALACE] import goal {old_id} failed: {e}")
            return 'failed'

    # Pass 1: top-level; pass 2: subtasks (rows pre-sorted parents-first).
    for row in rows:
        parent_old = row.get('parent_id')
        if parent_old is not None and parent_old not in id_map:
            # Parent skipped (already imported earlier) — resolve its new id
            # by key so re-imports still attach subtasks correctly.
            prow = dest_cursor.execute(
                "SELECT id FROM chunks WHERE json_extract(meta, '$.import_key') = ?",
                (f"v2:goal:{parent_old}",)).fetchone()
            if prow:
                id_map[parent_old] = prow[0]
        result = _stamp_goal(row, id_map.get(row.get('parent_id')))
        if result == 'copied':
            copied += 1
        elif result == 'skipped':
            skipped += 1
        elif result != 'left':
            failed += 1

    for n in notes:
        key = f"v2:goalnote:{n.get('id')}"
        if key in skip_keys:
            continue
        key = redo.get(key, key)
        if key in existing_keys:
            skipped += 1
            continue
        goal_old = n.get('goal_id')
        goal_new = id_map.get(goal_old)
        if goal_new is None:
            prow = dest_cursor.execute(
                "SELECT id, scope FROM chunks WHERE json_extract(meta, '$.import_key') = ?",
                (f"v2:goal:{goal_old}",)).fetchone()
            if not prow:
                failed += 1
                continue
            goal_new = prow[0]
        grow = dest_cursor.execute('SELECT scope FROM chunks WHERE id = ?',
                                   (goal_new,)).fetchone()
        text = (n.get('note') or '').strip()
        if not text or not grow:
            failed += 1
            continue
        created, _orig = _normalize_ts(n.get('created_at'))
        meta = {'import_key': key, 'added_by': 'ai', 'progress_of': goal_new}
        try:
            _insert_chunk(dest_cursor, layer='goals', scope=grow[0], content=text,
                          created=created, updated=created, meta=json.dumps(meta))
            dest_cursor.execute(
                "INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                "VALUES ('chunk', ?, 'chunk', ?, 'progress_of', 1.0, ?)",
                (dest_cursor.lastrowid, goal_new, created))
            copied += 1
        except Exception as e:
            logger.error(f"[MINDPALACE] import goal note {n.get('id')} failed: {e}")
            failed += 1

    return (copied, skipped, failed)


# ─── Preview (read-only, both sides) ─────────────────────────────────────────
# The Import tab's numbers: per store × scope, what the classic databases
# hold, what the palace already carries (import_key), and the difference.
# classic_memory_rows (core/plugin_loader.py) answers the boot question with
# one number; this is the same count, unfolded.

STORES = ('memories', 'people', 'knowledge', 'goals')
_SOURCE_FILES = ('memory.db', 'knowledge.db', 'goals.db')
NUDGE_KEY = 'mindpalace-import-pending'


# ─── Tombstones (2026-10-30) ─────────────────────────────────────────────────
# A deleted palace row that came from the classic system never comes back
# through the Import tab: its key is kept (never its content). Before this
# the idempotency set was the palace's own keys, so every memory the user
# trimmed after the first import read as "pending" again — Prime showed
# 444 of them. Tester resets (wipe scope, clear a tab, delete scope) do NOT
# tombstone: their whole point is re-import.

_TOMB_SCHEMA = ('CREATE TABLE IF NOT EXISTS import_tombstones '
                '(key TEXT PRIMARY KEY, scope TEXT, created TEXT)')


def tombstone_keys(cursor, keys, scope):
    cursor.execute(_TOMB_SCHEMA)
    from plugins.mindpalace.tools import palace_tools
    now = palace_tools._now()
    for k in keys:
        if k:
            cursor.execute('INSERT OR IGNORE INTO import_tombstones (key, scope, created) '
                           'VALUES (?, ?, ?)', (str(k), scope, now))


def _tombstones(cursor):
    cursor.execute(_TOMB_SCHEMA)
    return {r[0] for r in cursor.execute('SELECT key FROM import_tombstones')}


# ─── Seen keys (2026-10-31): the one record of what this palace imported ─────
# "Removed before" needs positive evidence. The first cut inferred it from
# the ledger (not in the palace + saved before the scope's first import),
# which also caught rows that FAILED to copy, rows a tester wiped to
# re-import, and vanished entirely when the ledger was cleared — and the
# scrub fence over-counted by scope. Now every copied key lands here with
# a fingerprint of the classic row's text; removed = seen AND gone AND not
# tombstoned AND the classic row still reads the same. A palace that never
# imported a row cannot call it removed, whatever database it is pointed
# at (the 28-row incident, 2026-10-30). Tester resets forget a scope's
# rows (forget_seen) so they read new again; clearing the ledger touches
# nothing here. A legacy install seeds the table ONCE from the old rule.

_SEEN_SCHEMA = ('CREATE TABLE IF NOT EXISTS import_seen '
                '(key TEXT PRIMARY KEY, scope TEXT, store TEXT, fp TEXT, '
                'ts TEXT, src TEXT)')
_LAYER_STORES = {'events': ('memories',), 'entities': ('people',),
                 'knowledge': ('knowledge',), 'goals': ('goals',)}


def _fingerprint(text):
    import hashlib
    return hashlib.sha1(' '.join(str(text or '').split()).encode('utf-8')).hexdigest()[:16]


def _seen(cursor):
    cursor.execute(_SEEN_SCHEMA)
    return {r[0]: r[1] for r in cursor.execute('SELECT key, fp FROM import_seen')}


def record_seen(cursor, rows, src='run'):
    """rows: iterable of classic-row dicts (key/scope/store/fp)."""
    cursor.execute(_SEEN_SCHEMA)
    now = palace_now()
    cursor.executemany(
        'INSERT OR IGNORE INTO import_seen (key, scope, store, fp, ts, src) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        [(r['key'], r['scope'], r['store'], r['fp'], now, src) for r in rows])


def forget_seen(cursor, scope, layer=None):
    """A tester reset (wipe scope, clear a tab, delete scope): the rows it
    razed read NEW on the Import tab again, never 'removed before'.
    `layer` limits it to that tab's store; None forgets the whole scope."""
    cursor.execute(_SEEN_SCHEMA)
    stores = _LAYER_STORES.get(layer) if layer else None
    if layer and not stores:
        return 0
    if stores:
        ph = ','.join('?' * len(stores))
        cursor.execute(f'DELETE FROM import_seen WHERE scope = ? AND store IN ({ph})',
                       (scope, *stores))
    else:
        cursor.execute('DELETE FROM import_seen WHERE scope = ?', (scope,))
    return cursor.rowcount


def mute_scope(cursor, scope):
    """A scope the user deleted from the palace. Its classic rows read NEW on
    the Import tab again (forget_seen: a tester may bring them back), but
    the boot nudge stays quiet about them: deleting a palace scope used to
    re-arm "memories are waiting" every boot, forever, pushing the user to
    re-import what they had just deleted (migration hunt 2026-11-01, C2).
    Importing into the scope again lifts the mute."""
    cursor.execute(_SEEN_SCHEMA)
    cursor.execute('INSERT OR REPLACE INTO import_seen (key, scope, store, fp, ts, src) '
                   'VALUES (?, ?, ?, NULL, ?, ?)',
                   (f'muted:{scope}', scope, '__muted__', palace_now(), 'delete_scope'))


def unmute_scopes(cursor, scopes):
    if not scopes:
        return
    cursor.execute(_SEEN_SCHEMA)
    cursor.execute(f"DELETE FROM import_seen WHERE store = '__muted__' AND scope IN "
                   f"({','.join('?' * len(scopes))})", tuple(scopes))


def muted_scopes(cursor):
    cursor.execute(_SEEN_SCHEMA)
    return {r[0] for r in cursor.execute("SELECT scope FROM import_seen WHERE store = '__muted__'")}


def _seed_seen_once(cursor, rows, have, tomb):
    """First classification after the upgrade: the table does not exist
    yet, so build it from what can still be known — every classic row the
    palace holds now, plus the old rule's 'removed before' set (not in the
    palace, saved before the first import of that scope and store per the
    ledger). Runs once; the table's existence is the marker."""
    if cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                      "AND name = 'import_seen'").fetchone():
        return
    cursor.execute(_SEEN_SCHEMA)
    first = {}
    try:
        for scope, ts, detail in cursor.execute(
                "SELECT scope, ts, detail FROM ledger WHERE actor = 'import' ORDER BY ts"):
            try:
                stores = (json.loads(detail or '{}').get('stores') or {})
            except Exception:
                stores = {}
            for store, n in stores.items():
                if n:
                    first.setdefault((scope, store), ts)
    except sqlite3.Error:
        pass
    present = [r for r in rows if r['key'] in have]
    legacy = [r for r in rows if r['valid'] and r['key'] not in have
              and r['key'] not in tomb
              and first.get((r['scope'], r['store']))
              and r['created'] < first[(r['scope'], r['store'])]]
    record_seen(cursor, present, src='palace')
    record_seen(cursor, legacy, src='legacy')
    if present or legacy:
        logger.info(f"[MINDPALACE] import_seen seeded: {len(present)} present, "
                    f"{len(legacy)} removed-before by the ledger rule")


# ─── Classification: every classic row, against the palace ──────────────────

def _classic_rows(config):
    """Every classic row as (key, store, scope, created_iso, preview, old_id,
    valid), read-only. Per-chat attachment tabs are left aside (rag count)."""
    out, rag = [], 0

    def row(key, store, scope, created_raw, content, old_id, parent=None):
        created, _orig = _normalize_ts(created_raw)
        text = ' '.join(str(content or '').split())
        out.append({'key': key, 'store': store, 'scope': scope or 'default',
                    'created': created, 'preview': text[:80], 'id': old_id,
                    'valid': bool(text), 'fp': _fingerprint(text), 'parent': parent})

    mem = _source_path(config, 'memory.db')
    if mem.exists():
        try:
            with _connect_ro(mem) as src:
                src.row_factory = sqlite3.Row
                cur = src.cursor()
                if _columns(cur, 'memories'):
                    for r in cur.execute('SELECT * FROM memories'):
                        d = {k: r[k] for k in r.keys()}
                        row(f"v2:memories:{d.get('id')}", 'memories', d.get('scope'),
                            d.get('timestamp'), d.get('content'), d.get('id'))
        except sqlite3.Error as e:
            logger.warning(f"[MINDPALACE] import preview: memory.db unreadable: {e}")

    know = _source_path(config, 'knowledge.db')
    if know.exists():
        try:
            with _connect_ro(know) as src:
                src.row_factory = sqlite3.Row
                cur = src.cursor()
                if _columns(cur, 'people'):
                    for r in cur.execute('SELECT * FROM people'):
                        d = {k: r[k] for k in r.keys()}
                        row(f"v2:people:{d.get('id')}", 'people', d.get('scope'),
                            _get(d, 'created_at', 'updated_at'), d.get('name'), d.get('id'))
                if _columns(cur, 'knowledge_entries'):
                    tabs = {}
                    if _columns(cur, 'knowledge_tabs'):
                        for r in cur.execute('SELECT * FROM knowledge_tabs'):
                            t = {k: r[k] for k in r.keys()}
                            tabs[t.get('id')] = t
                    for r in cur.execute('SELECT * FROM knowledge_entries'):
                        d = {k: r[k] for k in r.keys()}
                        tab = tabs.get(d.get('tab_id'), {})
                        scope = _get(d, 'scope') or tab.get('scope') or 'default'
                        if str(scope).startswith('__rag__:'):
                            rag += 1
                            continue
                        row(f"v2:knowledge:{d.get('id')}", 'knowledge', scope,
                            _get(d, 'created_at', 'updated_at'), d.get('content'), d.get('id'))
        except sqlite3.Error as e:
            logger.warning(f"[MINDPALACE] import preview: knowledge.db unreadable: {e}")

    goals = _source_path(config, 'goals.db')
    if goals.exists():
        try:
            with _connect_ro(goals) as src:
                src.row_factory = sqlite3.Row
                cur = src.cursor()
                if _columns(cur, 'goals'):
                    for r in cur.execute('SELECT * FROM goals'):
                        d = {k: r[k] for k in r.keys()}
                        row(f"v2:goal:{d.get('id')}", 'goals', d.get('scope'),
                            _get(d, 'created_at', 'updated_at'), d.get('title'), d.get('id'),
                            parent=(f"v2:goal:{d['parent_id']}" if d.get('parent_id') else None))
                    if _columns(cur, 'goal_progress'):
                        for r in cur.execute('SELECT p.*, g.scope AS gscope FROM goal_progress p '
                                             'JOIN goals g ON g.id = p.goal_id'):
                            d = {k: r[k] for k in r.keys()}
                            row(f"v2:goalnote:{d.get('id')}", 'goals', d.get('gscope'),
                                d.get('created_at'), d.get('note'), d.get('id'),
                                parent=f"v2:goal:{d.get('goal_id')}")
        except sqlite3.Error as e:
            logger.warning(f"[MINDPALACE] import preview: goals.db unreadable: {e}")
    return out, rag


def _classify(config):
    """Every classic row with its class: imported (its key is in the palace),
    tombstoned (deleted here, never again), removed (this palace copied it
    once — import_seen — and it is gone now: deleted or merged away, no
    tombstone), new (never copied), invalid (empty). A goal's notes and
    subtasks follow a tombstoned or removed parent: a note whose goal is
    out can never import, so it must not read 'new' forever.
    Returns (rows, rag_count)."""
    from plugins.mindpalace.tools import palace_tools
    rows, rag = _classic_rows(config)
    with palace_tools._get_connection() as conn:
        cur = conn.cursor()
        have = {r[0] for r in cur.execute(
            "SELECT json_extract(meta, '$.import_key') FROM chunks "
            "WHERE json_extract(meta, '$.import_key') LIKE 'v2:%'")}
        tomb = _tombstones(cur)
        _seed_seen_once(cur, rows, have, tomb)
        seen = _seen(cur)
        # Self-healing: a key the palace holds is seen by definition (a run
        # that crashed between its copy and its record still counts).
        catch_up = [r for r in rows if r['key'] in have and r['key'] not in seen]
        if catch_up:
            record_seen(cur, catch_up, src='palace')
            seen.update((r['key'], r['fp']) for r in catch_up)
        muted = muted_scopes(cur)
        conn.commit()
    by_key = {}
    for r in rows:
        r['muted'] = r['scope'] in muted
        if not r['valid']:
            r['cls'] = 'invalid'
        elif r['key'] in have:
            # Copied before. "Imported" used to be the key alone: a row edited
            # in the old database after that copy (an install that tried the
            # palace, went back to classic and kept writing), or another
            # database whose ids repeat, read as imported and was skipped for
            # good. import_seen holds the text's fingerprint as it was copied.
            was = seen.get(r['key'])
            r['cls'] = ('changed' if was not in (None, r['fp']) and _again_key(r['key'], r['fp']) not in have
                        else 'imported')
        elif r['key'] in tomb:
            r['cls'] = 'tombstoned'
        elif r['key'] in seen and seen[r['key']] in (r['fp'], None):
            r['cls'] = 'removed'
        else:
            r['cls'] = 'new'
        by_key[r['key']] = r
    for r in rows:
        p = by_key.get(r['parent']) if r['parent'] else None
        if p and r['cls'] == 'new' and p['cls'] in ('tombstoned', 'removed'):
            r['cls'] = p['cls']
    return rows, rag


# ─── Two things an import leaves for the person to look at (v3 rung 3I) ──────
# Neither is fixed by running the import again, so both are said: on the
# Import tab (preview) and in a run's own summary.

def _memory_scopes_read():
    """The memory scopes somebody reads right now: every chat that can be read
    (a sealed private chat is not listed, so its scope is not known here) and
    every persona, whose scope a chat takes with it. None = nobody to ask (a
    script, the app still starting): then nothing is called unread."""
    try:
        from core.api_fastapi import get_system
        sm = get_system().llm_chat.session_manager
        read = set()
        for c in sm.list_chat_files():
            s = sm.read_chat_settings(c.get('name'))
            if isinstance(s, dict) and s.get('memory_scope'):
                read.add(str(s['memory_scope']))
    except Exception as e:
        logger.debug(f"[MINDPALACE] import: the chats' memory scopes could not be read: {e}")
        return None
    try:
        from core.personas.persona_manager import persona_manager
        for p in (persona_manager.get_all() or {}).values():
            scope = ((p or {}).get('settings') or {}).get('memory_scope')
            if scope:
                read.add(str(scope))
    except Exception as e:
        logger.debug(f"[MINDPALACE] import: the personas' memory scopes could not be read: {e}")
    return read


def _unread_scopes(rows):
    """Scopes whose classic goals or knowledge NO chat reads. Classic gave a
    chat one scope per store; the palace reads every layer from the chat's
    MEMORY scope. Goals or knowledge kept under a name that no chat has as its
    memory scope are in the palace (or on their way) where nobody sees them.
    'global' is every chat's overlay for goals; the Library has no overlay, so
    knowledge filed under 'global' is read only by a chat whose scope is 'global'.
    [{'scope', 'goals', 'knowledge'}], or None when the chats cannot be asked."""
    read = _memory_scopes_read()
    if read is None:
        return None
    out = {}
    for r in rows:
        if r['store'] not in ('goals', 'knowledge') or r['cls'] not in ('imported', 'new', 'changed') or r.get('muted'):
            continue
        if r['scope'] in read or (r['scope'] == 'global' and r['store'] == 'goals'):
            continue
        if r['store'] == 'goals' and not str(r['key']).startswith('v2:goal:'):
            continue                                    # a goal's progress notes are not goals
        out.setdefault(r['scope'], {'scope': r['scope'], 'goals': 0, 'knowledge': 0})[r['store']] += 1
    return [out[k] for k in sorted(out)]


_PERSON_FIELDS = ('relationship', 'phone', 'email', 'address', 'notes')


def _people_differ(config) -> dict:
    """People this palace imported whose old-book details are not what Mind
    Palace holds now. At import the palace's own fields win (a person it
    already knew keeps what it had, and two old rows with one name become one
    person), and either side may have been edited since. Nothing brings them
    in line later, so the person is told how many and who.
    {'count', 'fields': {field: how many}, 'names': the first 8}. Only what
    the OLD book says and the palace does not say the same way counts: a
    detail added in the palace alone is not a difference."""
    out = {'count': 0, 'fields': {}, 'names': []}
    path = _source_path(config, 'knowledge.db')
    if not path.exists():
        return out
    try:
        with _connect_ro(path) as src:
            src.row_factory = sqlite3.Row
            cur = src.cursor()
            if not _columns(cur, 'people'):
                return out
            old = {f"v2:people:{r['id']}": {k: r[k] for k in r.keys()} for r in cur.execute('SELECT * FROM people')}
    except sqlite3.Error as e:
        logger.warning(f"[MINDPALACE] import: the old people could not be compared: {e}")
        return out
    from plugins.mindpalace.tools import palace_tools
    with palace_tools._get_connection() as conn:
        held = conn.execute(
            "SELECT json_extract(c.meta, '$.import_key'), e.meta FROM chunks c "
            "JOIN entities e ON e.id = c.entity_id "
            "WHERE json_extract(c.meta, '$.import_key') LIKE 'v2:people:%'").fetchall()

    def said(v):
        return '' if v is None else str(v).strip()

    worst = {}                  # old key -> the fewest differing fields among the palace people it became
    for key, emeta in held:
        row = old.get(str(key).split('~')[0])
        if row is None:
            continue
        try:
            fields = (json.loads(emeta) if emeta else {}).get('fields') or {}
        except Exception:
            fields = {}
        diff = [col for col in _PERSON_FIELDS if said(row.get(col)) and said(row.get(col)) != said(fields.get(col))]
        if row.get('email_whitelisted') and not fields.get('allow_email'):
            diff.append('may email')
        if row.get('call_whitelisted') and not fields.get('allow_call'):
            diff.append('may call')
        base = str(key).split('~')[0]
        if base not in worst or len(diff) < len(worst[base]):
            worst[base] = diff
    for base in sorted(worst, key=lambda k: said(old[k].get('name')).lower()):
        diff = worst[base]
        if not diff:
            continue
        out['count'] += 1
        if len(out['names']) < 8:
            out['names'].append(said(old[base].get('name')))
        for col in diff:
            out['fields'][col] = out['fields'].get(col, 0) + 1
    return out


def _left_to_look_at(config, rows) -> dict:
    """Both, for preview(). Never raises: the counts above them must still show."""
    try:
        unread = _unread_scopes(rows)
    except Exception as e:
        logger.warning(f"[MINDPALACE] import: unread scopes not worked out: {e}")
        unread = None
    try:
        people = _people_differ(config)
    except Exception as e:
        logger.warning(f"[MINDPALACE] import: people not compared: {e}")
        people = {'count': 0, 'fields': {}, 'names': []}
    return {'unread_scopes': unread, 'people_differ': people}


def look_lines(p) -> list:
    """The two as plain lines for a run's summary. Counts and scope names only:
    a summary is kept in the notification center and may be logged, so the
    people's names stay on the Import tab."""
    lines = []
    unread = p.get('unread_scopes') or []
    if unread:
        names = ', '.join(f"'{u['scope']}'" for u in unread[:5]) + (f" and {len(unread) - 5} more" if len(unread) > 5 else '')
        lines.append(f"goals or knowledge in {'scope' if len(unread) == 1 else 'scopes'} {names} are read by no chat: "
                     f"no chat has {'it' if len(unread) == 1 else 'one of them'} as its memory scope. The Import tab says how many.")
    n = (p.get('people_differ') or {}).get('count') or 0
    if n:
        lines.append(f"{n} {'person has' if n == 1 else 'people have'} details in the old book that Mind Palace "
                     f"does not hold the same way; the palace's were kept. The Import tab names them.")
    return lines


def preview(config) -> dict:
    """What an import would do, without doing it. Read-only on both sides.
    'pending' = new rows only; removed-before rows are listed apart and
    come back only on an explicit ask (Krem 2026-10-30, C)."""
    rows, rag = _classify(config)
    stores = {}
    for s in STORES:
        scopes = {}
        for r in rows:
            if r['store'] != s or r['cls'] == 'invalid':
                continue
            v = scopes.setdefault(r['scope'], {'total': 0, 'imported': 0, 'pending': 0,
                                               'removed': 0, 'tombstoned': 0})
            v['total'] += 1
            v[{'imported': 'imported', 'new': 'pending', 'changed': 'pending', 'removed': 'removed',
               'tombstoned': 'tombstoned'}[r['cls']]] += 1
        stores[s] = {'absent': not _source_path(config, {'memories': 'memory.db',
                                                         'people': 'knowledge.db',
                                                         'knowledge': 'knowledge.db',
                                                         'goals': 'goals.db'}[s]).exists(),
                     'scopes': dict(sorted(scopes.items()))}
        muted = {r['scope'] for r in rows if r.get('muted')}
        for k in ('total', 'imported', 'pending', 'removed', 'tombstoned'):
            stores[s][k] = sum(v[k] for sc, v in scopes.items() if not (k == 'pending' and sc in muted))
        stores[s]['pending_muted'] = sum(v['pending'] for sc, v in scopes.items() if sc in muted)
    files = {}
    for name in _SOURCE_FILES:
        p = _source_path(config, name)
        files[name] = ({'present': True, 'bytes': p.stat().st_size}
                       if p.exists() else {'present': False})
    with _state_lock:
        st = dict(_run_state)
    pending = sum(stores[s]['pending'] for s in STORES)                      # scopes deleted from the palace excluded
    return {'stores': stores, 'files': files, 'rag_rows': rag,
            **_left_to_look_at(config, rows),
            'muted': sorted({r['scope'] for r in rows if r.get('muted')}),
            'pending': pending,
            # of the pending: copied once, and different in the old database now
            'changed': sum(1 for r in rows if r['cls'] == 'changed' and not r.get('muted')),
            # Everything the old databases hold is here (or was removed here on
            # purpose). Asked live, never remembered: a flag written at the end
            # of a run would still say yes after the old database grew.
            'verified': pending == 0 and not st['running'],
            'pending_muted': sum(stores[s]['pending_muted'] for s in STORES),
            'removed': sum(stores[s]['removed'] for s in STORES),
            'tombstoned': sum(stores[s]['tombstoned'] for s in STORES),
            'running': st['running'],
            'last': st.get('result'), 'finished': st.get('finished')}


def removed_list(config, scope=None, store=None):
    """The removed-before rows, previews included — the user's own data,
    shown on request so the decision (bring back / scrub) is an informed one."""
    rows, _rag = _classify(config)
    out = [{k: r[k] for k in ('store', 'scope', 'key', 'id', 'created', 'preview')}
           for r in rows if r['cls'] == 'removed'
           and (scope is None or r['scope'] == scope)
           and (store is None or r['store'] == store)]
    out.sort(key=lambda r: (r['scope'], r['store'], r['created']))
    return out


# A goal scrub takes the goal row only: its notes are rows of their own
# and go when THEY are removed-before (they follow the parent's class in
# _classify), never as a side effect of the parent.
_SCRUB_SQL = {
    'memories': ('memory.db', 'DELETE FROM memories WHERE id = ?'),
    'people': ('knowledge.db', 'DELETE FROM people WHERE id = ?'),
    'knowledge': ('knowledge.db', 'DELETE FROM knowledge_entries WHERE id = ?'),
    'goal': ('goals.db', 'DELETE FROM goals WHERE id = ?'),
    'goalnote': ('goals.db', 'DELETE FROM goal_progress WHERE id = ?'),
}


def scrub_removed(config, scope=None):
    """THE ONE WRITE TO A CLASSIC DATABASE IN THE PALACE (Krem's ruling
    2026-10-30): rows the user already removed from the palace, deleted from
    the old database on an explicit, typed-confirm ask — personal data from
    the old days must not linger. Never automatic, never the AI's, never
    the importer's. The classic memories FTS rides on triggers; the other
    stores are bare rows. Keys are tombstoned; a ledger line per scope
    carries counts, never content. Returns counts."""
    from plugins.mindpalace.tools import palace_tools
    # The fence is structural (2026-10-31): a row is removed-before only
    # when import_seen says THIS palace copied it and the classic text
    # still fingerprints the same — a different database, a swapped
    # directory or a test against the wrong config has nothing to scrub.
    rows = [r for r in removed_list(config, scope=scope)]
    counts = {s: 0 for s in STORES}
    by_file = {}
    for r in rows:
        kind = r['key'].split(':')[1]
        fname, sql = _SCRUB_SQL[kind]
        by_file.setdefault(fname, []).append((sql, r))
    scrubbed = []
    for fname, items in by_file.items():
        path = _source_path(config, fname)
        if not path.exists():
            continue
        conn = sqlite3.connect(str(path))
        try:
            for sql, r in items:
                if conn.execute(sql, (r['id'],)).rowcount > 0:
                    counts[r['store']] += 1
                    scrubbed.append(r)
            conn.commit()
        finally:
            conn.close()
    if scrubbed:
        with palace_tools._get_connection() as conn:
            cur = conn.cursor()
            per_scope = {}
            for r in scrubbed:
                per_scope.setdefault(r['scope'], []).append(r['key'])
            for sc, keys in per_scope.items():
                tombstone_keys(cur, keys, sc)
                palace_tools._ledger(sc, 'user', 'scrubbed', cursor=cur,
                                     summary=(f"scrubbed {len(keys)} removed-before row(s) "
                                              f"from the classic database for good"))
            conn.commit()
    return {'scrubbed': len(scrubbed), **counts}


def import_finished():
    """The human's "I'm done with Import" switch (plugin setting
    import_finished, 2026-11-02): the Import tab leaves the strip and the
    Mind menu and the boot reminder stays quiet, whatever is still pending.
    The page itself stays routable, so turning it back on is one click."""
    try:
        from core.plugin_loader import plugin_loader
        return bool(plugin_loader.get_plugin_settings('mindpalace').get('import_finished'))
    except Exception:
        return False


def reopen(config):
    """The classic engine has just given way to this palace (core's toggle
    calls this). The person's "done with Import" was said about the old
    databases as they were then; they may have grown since. The switch is
    put back, so the tab shows and the reminder runs, and the reminder is
    asked once now. Nothing pending = it stays quiet, and they hide the tab
    again with one click."""
    if import_finished():
        from core.routes.plugins import patch_plugin_settings
        patch_plugin_settings('mindpalace', {'import_finished': False})
        logger.info("[MINDPALACE] the Import tab is back: the engine changed since 'done with Import' was set")
    return nudge_if_pending(config)


@acting.each('boot')              # the loader's ready call is the house's: each person's palace, as them
def nudge_if_pending(config):
    """Boot (plugins_ready): classic rows not yet in the palace → a row in
    the notification center, re-fired every boot while any remain (Krem's
    ruling 2026-10-30: fire on each boot if they need to migrate). Nothing
    pending, or the human said done → the row goes away."""
    try:
        from core import notify
    except Exception:
        return None
    if import_finished():
        _dismiss_nudge(notify)
        return None
    try:
        p = preview(config)
    except Exception as e:
        logger.debug(f"[MINDPALACE] import nudge skipped: {e}")
        return None
    if p['pending'] <= 0:                      # scopes deleted from the palace are already left out
        _dismiss_nudge(notify)
        return None
    bits = [f"{p['stores'][s]['pending']} {s}" for s in STORES if p['stores'][s]['pending']]
    return notify.notify(
        "Classic memories are waiting to be imported", 'warning',
        f"{', '.join(bits)} from Memory (legacy) are not in the Mind Palace "
        f"yet. Mind › Import shows what will come across and brings it in; "
        f"the old databases are never changed.",
        source='mindpalace', key=NUDGE_KEY, go={'view': 'import'}, owner=acting.person())


def _dismiss_nudge(notify):
    try:
        for r in notify.rows(source='mindpalace'):
            if r.get('key') == NUDGE_KEY:
                notify.dismiss(r['id'])
    except Exception as e:
        logger.debug(f"[MINDPALACE] import nudge not dismissed: {e}")


# ─── Orchestrator ─────────────────────────────────────────────────────────────

_import_lock = threading.Lock()   # one import at a time, ever (born with the module)
_state_lock = threading.Lock()
_run_state = {'running': False, 'started': None, 'stage': None, 'done': 0,
              'total': 0, 'result': None, 'finished': None, 'error': None}


def status() -> dict:
    with _state_lock:
        return dict(_run_state)


def start(config, what='all', sync=False, scope=None, include_removed=False):
    """The Import tab's buttons: run in a background thread (the whole copy
    plus the metadata backfill used to block the request), progress on
    the bus via the notification row. `scope` imports one scope's rows;
    `include_removed` brings back rows the user removed before (never the
    default). Returns (message, ok). sync=True runs inline (tests, and her
    import_v2 — one door, so the tab's status and the scrub guard see
    every run)."""
    if not any(_source_path(config, f).exists() for f in _SOURCE_FILES):
        return ("No classic databases found (memory.db, knowledge.db, goals.db) — "
                "nothing to import."), False
    with _state_lock:
        if _run_state['running']:
            return "An import is already running.", False
        _run_state.update(running=True, started=palace_now(), stage='starting',
                          done=0, total=0, result=None, error=None)
    args = (what, config, scope, include_removed)
    if sync:
        _run_and_record(*args)
    else:
        acting.spawn(target=_run_and_record, args=args,
                         name='mindpalace-import', daemon=True).start()
    return (f"Import started for '{scope}'." if scope else "Import started."), True


def palace_now():
    from plugins.mindpalace.tools import palace_tools
    return palace_tools._now()


def _run_and_record(what, config, scope=None, include_removed=False):
    try:
        text = _run_import(what, config, scope=scope, include_removed=include_removed)
        with _state_lock:
            _run_state.update(result=text)
    except Exception as e:
        logger.error(f"[MINDPALACE] import thread failed: {e}", exc_info=True)
        with _state_lock:
            _run_state.update(error=str(e), result=f"Import failed: {e}")
    finally:
        with _state_lock:
            _run_state.update(running=False, stage=None, finished=palace_now())


def _run_import(what: str, config, scope=None, include_removed=False) -> str:
    # The idempotency set is a read-once snapshot — two CONCURRENT imports
    # (Admin button + AI tool run in parallel threads) each see an empty set
    # and duplicate every row (Lane-1 scout, reproduced 2026-07-27). One
    # writer at a time; the loser gets a clean refusal, and a RE-run after
    # the first finishes still correctly skips everything.
    if not _import_lock.acquire(blocking=False):
        return ("An import is already running — wait for it to finish, "
                "then re-run if needed (re-runs copy zero duplicates).")
    try:
        # One row in the notification center for the whole run (the tool
        # path and the tab share it); ticks ride the bus, the file sees
        # start and end. A refusal above makes no row.
        try:
            from core import notify as _notify
            with _notify.progress("Importing classic memories", source='mindpalace',
                                  go={'view': 'import'}, owner=acting.person(),
                                  done_title="Classic memories imported",
                                  failed_title="Import of classic memories failed") as h:
                text = _run_import_locked(what, config, progress=h, scope=scope,
                                          include_removed=include_removed)
                h.text(text.split('\n', 1)[-1][:300] if text else '')
            return text
        except ImportError:
            return _run_import_locked(what, config, scope=scope,
                                      include_removed=include_removed)
    finally:
        _import_lock.release()


def _run_import_locked(what: str, config, progress=None, scope=None,
                       include_removed=False) -> str:
    from plugins.mindpalace.tools import palace_tools

    order = list(STORES)
    targets = order if what == 'all' else [what]

    results = {}
    scopes_seen = set()
    any_copied = False

    # What stays out (2026-10-30): tombstoned keys always; rows the user
    # removed before unless asked; other scopes when one scope was asked.
    cls, _rag = _classify(config)
    left = {'removed': 0, 'tombstoned': 0, 'other scopes': 0, 'deleted scopes': 0}
    skip_keys = set()
    for r in cls:
        if r['cls'] == 'tombstoned':
            skip_keys.add(r['key']); left['tombstoned'] += 1
        elif r['cls'] == 'removed' and not include_removed:
            skip_keys.add(r['key']); left['removed'] += 1
        elif scope and r['scope'] != scope:
            skip_keys.add(r['key']); left['other scopes'] += 1
        elif r.get('muted') and not scope:
            # Deleted from the palace on purpose: "Import all" leaves it out;
            # that scope's own Import button brings it back (hunt H14).
            skip_keys.add(r['key']); left['deleted scopes'] += 1
    skip_keys = frozenset(skip_keys)
    again = [r for r in cls if r['cls'] == 'changed' and r['key'] not in skip_keys]
    redo = {r['key']: _again_key(r['key'], r['fp']) for r in again}

    # Totals first so the bar has a denominator.
    source = {s: {} for s in STORES}
    for r in cls:
        if r['cls'] != 'invalid' and r['key'] not in skip_keys:
            source[r['store']][r['scope']] = source[r['store']].get(r['scope'], 0) + 1
    total = sum(sum(source[s].values()) for s in targets)
    done_before = 0

    def tick(stage, n):
        d = done_before + n
        with _state_lock:
            _run_state.update(stage=stage, done=d, total=total)
        if progress is not None:
            progress.update(d, total or None, text=f"{stage}: {d}/{total}")

    with palace_tools._get_connection() as conn:
        cursor = conn.cursor()

        # One query loads every existing import_key → idempotency set. Never
        # per-row existence checks (that's the O(N²) trap).
        cursor.execute(
            "SELECT json_extract(meta, '$.import_key') FROM chunks WHERE meta IS NOT NULL"
        )
        existing_keys = {row[0] for row in cursor.fetchall() if row[0] is not None}

        importers = {
            'memories': _import_memories,
            'people': _import_people,
            'knowledge': _import_knowledge,
            'goals': _import_goals,
        }
        if 'knowledge' in targets:
            # The Library files classic knowledge as documents ONCE, 15 s after
            # the palace first loads. An import started sooner (the one-click
            # import turns the palace on and starts at once) copied the
            # knowledge unflagged, and the migration then filed it a second
            # time from the palace's copy. Run it first: a no-op when it has.
            try:
                from plugins.mindpalace.tools import library
                library.migrate_all()
            except Exception as e:
                logger.warning(f"[IMPORT] the Library's own migration did not run first ({e}); knowledge may show twice")
        for store in targets:
            tick(store, 0)
            res = importers[store](config, cursor, existing_keys, scopes_seen,
                                   skip_keys=skip_keys, redo=redo)
            results[store] = res
            if res is not None and res[0] > 0:
                any_copied = True
            done_before += sum(source[store].values())
            tick(store, 0)

        # What landed is now SEEN (the removed-before evidence): the
        # candidates whose key the palace holds after the copy.
        wanted = {'new', 'removed'} if include_removed else {'new'}
        cand = [r for r in cls if r['cls'] in wanted and r['key'] not in skip_keys
                and r['store'] in targets]
        if cand:
            now_have = {row[0] for row in cursor.execute(
                "SELECT json_extract(meta, '$.import_key') FROM chunks "
                "WHERE json_extract(meta, '$.import_key') LIKE 'v2:%'")}
            record_seen(cursor, [r for r in cand if r['key'] in now_have])
        if again:       # each under the key it came in as this time, with the text as it reads now
            now_have = {row[0] for row in cursor.execute(
                "SELECT json_extract(meta, '$.import_key') FROM chunks "
                "WHERE json_extract(meta, '$.import_key') LIKE 'v2:%'")}
            record_seen(cursor, [dict(r, key=redo[r['key']]) for r in again
                                 if r['store'] in targets and redo[r['key']] in now_have])
        unmute_scopes(cursor, sorted(scopes_seen))      # asked for again: the nudge may speak of it
        # Register every distinct scope so the UI dropdown lists it. create_scope
        # opens its own connection; call after our writes are in the cursor but
        # commit first so the scopes and chunks land together-ish.
        conn.commit()

    for s in sorted(scopes_seen):
        palace_tools.create_scope(s)
    # The chat sidebar's scope pickers listen for this. The palace's own scope
    # route publishes it; the import did not, so an imported scope stayed
    # off the dropdown until something else refreshed it (hunt B10).
    try:
        from core.event_bus import publish, Events
        for s in sorted(scopes_seen):
            publish(Events.SCOPE_CHANGED, {"kind": "memory", "action": "created", "name": s})
    except Exception as e:
        logger.debug(f"[IMPORT] scope change not published: {e}")

    # Ledger v1: one summary row per scope the run touched (ledger rows are
    # scope-keyed; the run's store totals ride on each).
    if any_copied:
        totals = {s: r[0] for s, r in results.items() if r and r[0]}
        summary = ("imported from the classic memory system: "
                   + ", ".join(f"{n} {s}" for s, n in totals.items()))
        for s in sorted(scopes_seen):
            palace_tools._ledger(s, 'import', 'imported', summary=summary,
                                 detail={'stores': totals})

    # Any copied rows may lack vectors → clear the backfill latch AND kick
    # the sweep now, not at the next search — a dedup pass fired right after
    # an import needs embeddings to see any batch at all (the wipe/import/
    # test cycle does exactly this).
    if any_copied:
        palace_tools.kick_backfill()
        # Doc→entity edges: boot seeded them BEFORE this import existed —
        # against an empty entities table on a fresh cycle — and never
        # re-runs. Kick it now so library docs join the graph this round.
        try:
            from plugins.mindpalace.tools import library
            library.kick_doc_edges()
        except Exception as e:
            logger.warning(f"[IMPORT] doc-edge backfill kick skipped: {e}")

    # Stamp derivable metadata (stats/temporal refs/noun candidates) + seed
    # entity-mention edges on everything just imported. Idempotent (md_v
    # marker); runs AFTER people-import so events link to person entities.
    md_result = None
    try:
        with _state_lock:
            _run_state.update(stage='metadata')
        if progress is not None:
            progress.text('stamping metadata and linking people…')
        from plugins.mindpalace.tools import metadata
        md_result = metadata.backfill()
    except Exception as e:
        md_result = {'error': str(e)}

    # Nothing left in the old stores → the boot nudge has done its job.
    after = {}
    try:
        after = preview(config)
        if after['pending'] <= 0:
            from core import notify as _notify
            _dismiss_nudge(_notify)
    except Exception as e:
        logger.debug(f"[MINDPALACE] post-import nudge check skipped: {e}")

    # ── Human-readable summary ──
    lines = ["Import from the classic memory system (v2 → mind palace):"]
    for store in targets:
        res = results.get(store)
        if res is None:
            lines.append(f"  • {store}: source DB not found — skipped.")
        else:
            copied, skipped, failed = res
            bit = f"  • {store}: {copied} copied, {skipped} already imported"
            if failed:
                bit += f", {failed} failed"
            lines.append(bit + ".")
    if md_result:
        if 'error' in md_result:
            lines.append(f"  • metadata: backfill failed ({md_result['error']}) — "
                         "memories are saved and searchable regardless.")
        else:
            lines.append(f"  • metadata: {md_result.get('stamped', 0)} chunks stamped, "
                         f"{md_result.get('edges', 0)} entity links seeded.")
    came_again = sum(1 for r in again if r['store'] in targets and redo[r['key']] in existing_keys)
    if came_again:
        lines.append(f"  • {came_again} had changed in the old database since they were first imported: "
                     f"brought in beside the older copy (nothing here was overwritten).")
    out = [f"{n} {k}" for k, n in left.items() if n]
    if out:
        lines.append("  • left out: " + ", ".join(out)
                     + (" — removed-before rows come back only from the Import tab"
                        if left['removed'] else "") + ".")
    # Toolsets still naming classic's tools follow the engine the user just
    # imported into: the Repair button's own work (core/toolsets/engine_drift).
    try:
        from core.toolsets import engine_drift
        tools = engine_drift.settle()
        if tools:
            lines.append(f"  • toolsets: {tools}")
    except Exception as e:
        logger.warning(f"[IMPORT] toolset repair skipped: {e}")
    lines += [f"  • {line}" for line in look_lines(after)]
    lines.append("The old databases were opened read-only and were NOT modified.")
    return "\n".join(lines)


# ─── Executor ─────────────────────────────────────────────────────────────────

def execute(function_name: str, arguments: dict, config) -> tuple:
    try:
        if function_name != "import_v2":
            return f"Unknown import function: {function_name}", False

        # Scope gating mirrors palace_tools: unresolved scope → disabled. But we
        # deliberately do NOT apply the global write-block — import copies ALL
        # scopes verbatim, global included.
        from plugins.mindpalace.tools import palace_tools
        scope = palace_tools._get_current_scope()
        if scope is None:
            return "Memory is disabled for this chat.", False

        what = arguments.get("what", "all")
        if what not in ("memories", "people", "knowledge", "goals", "all"):
            what = "all"

        # Through the same door as the tab (2026-10-31): the tab's status
        # poll and the scrub guard see her run; a refusal is a refusal.
        msg, ok = start(config, what=what, sync=True)
        if not ok:
            return msg, False
        st = status()
        return st.get('result') or msg, not st.get('error')

    except Exception as e:
        logger.error(f"[MINDPALACE] Import error: {e}")
        return f"Import failed: {e}", False
