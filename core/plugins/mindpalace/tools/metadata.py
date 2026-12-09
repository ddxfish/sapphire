# core/plugins/mindpalace/tools/metadata.py
# Tier A write-time metadata: pure string-level extraction, zero models.
# Everything lands in the chunks.meta JSON column; entity-name matches also
# seed edges (kind='mentions', weight 0.3) and bump entity mention counters
# (the librarian dirty flag). Standing constraint (shortcoming #1): metadata
# is mechanical, never the main LLM — and a failure here must never block
# a save (callers wrap in try/except, meta degrades to thinner).

import re
import json
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

MD_VERSION = 3  # bump to selectively re-backfill rows stamped by older passes
                # v2 (2026-07-16): derivable set gained event_dates (temporal
                # floor) — v1 rows re-backfill so old memories get dated too
                # v3 (2026-10-30): meta.when — the ONE date a memory is a plan
                # for (src ai | librarian | regex); Upcoming reads it alone

# Boot-window id for librarian batch grouping. Module import ≈ plugin load ≈
# boot; a plugin reload starts a new window, which is fine — the semantic is
# "batch window", not strict process identity.
SESSION_ID = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')

MENTION_EDGE_WEIGHT = 0.3  # metadata-class: costs more than a structural hop

_MONTHS = (r'january|february|march|april|may|june|july|august|september|'
           r'october|november|december')
_WEEKDAYS = r'monday|tuesday|wednesday|thursday|friday|saturday|sunday'
_UNITS = (r'week|month|year|summer|winter|spring|fall|autumn|weekend|'
          r'morning|afternoon|evening|night')

# Explicit temporal references INSIDE content — a different axis from
# saved-at. Powers "what did we do last summer" as a walk over what memories
# are ABOUT, and feeds the temporal-pass CANDIDATE queue (tmp/librarian.md):
# any chunk with refers_to_time and no terminal temporal verdict is date-pass
# material. Bare month names are excluded ("may", "march" collide with common
# English); months only count with a day/year or a temporal lead-in.
_MONTHS_ABBR = r'jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec'
_NUM_WORDS = r'a|an|one|two|three|four|five|six|seven|eight|nine|ten'
_TEMPORAL_RE = re.compile(
    r'\b(?:'
    r'yesterday|today|tomorrow|tonight|last\s+night|'
    r'(?:last|this|next)\s+(?:' + _UNITS + r'|' + _WEEKDAYS + r'|' + _MONTHS + r')|'
    r'(?:\d+|' + _NUM_WORDS + r')\s+(?:day|week|month|year|hour|minute)s?\s+ago|'
    r'in\s+(?:\d+|' + _NUM_WORDS + r')\s+(?:day|week|month|year|hour|minute)s?\b|'
    r'(?:in|since|until|by)\s+(?:' + _MONTHS + r')|'
    r'(?:' + _MONTHS + r'|' + _MONTHS_ABBR + r')\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?|'
    r'\d{1,2}(?:st|nd|rd|th)?\s+of\s+(?:' + _MONTHS + r')|'
    r'the\s+\d{1,2}(?:st|nd|rd|th)|'
    r'end\s+of\s+(?:the\s+)?(?:month|year|week)|'
    r'at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2}|'
    r"christmas(?:\s+eve)?|thanksgiving|halloween|new\s+year's?|valentine'?s?(?:\s+day)?|"
    r'(?:' + _WEEKDAYS + r')|'
    r'(?:19|20)\d{2}'
    r')\b', re.IGNORECASE)

_URL_RE = re.compile(r'https?://')
_WORD_RE = re.compile(r"[^\W\d_][\w'’-]*")   # Unicode: Zoë, José
_SENT_SPLIT = re.compile(r'[.!?]\s+|\n+')

# Sentence-position filtering handles ordinary capitalization; this only
# needs words that stay capitalized mid-sentence without naming anything.
_NOUN_STOP = {
    'i', "i'm", "i'll", "i've", "i'd", 'ok', 'okay', 'god', 'oh', 'hey',
    'ai', 'llm', 'tts', 'stt', 'gpu', 'cpu', 'url', 'api', 'ui', 'db', 'id',
}


def _context_fields() -> dict:
    """Provenance from core's tool_context ContextVar (chat/persona/model/
    channel), set at chat setup and carried on the scope-snapshot rail.
    Fail-safe: unreadable context → fewer meta keys, never an error.

    Private chats stamp '__private__' as the chat provenance (vaulted chats
    ruling 8): mind.db is plaintext at rest and outlives the vault lock —
    the memory itself is the user's call to save, but the private chat's
    NAME must not ride along. Placeholder, not dropped: the added_by
    migration infers 'ai' from meta.chat being present."""
    try:
        from core.chat.function_manager import tool_context, scope_private
        ctx = tool_context.get()
        fields = {k: v for k, v in dict(ctx).items() if v} if ctx else {}
        # The mark follows the TURN being private, not the turn having a chat's
        # name: a private agent and a private task with no chat write with no
        # name, and their rows went unmarked (a goal's title then left for a
        # far embedder at the next sweep; the memory-safety hunt, 2026-12-09).
        if scope_private.get():
            fields['chat'] = '__private__'
        return fields
    except Exception:
        return {'chat': '__private__'}      # cannot tell: marked (a wrong mark keeps a row near, never sends it out)


def temporal_refs(content: str) -> list:
    """Lowercased explicit time expressions found in content, order kept."""
    seen, out = set(), []
    for m in _TEMPORAL_RE.finditer(content):
        ref = ' '.join(m.group(0).lower().split())
        if ref not in seen:
            seen.add(ref)
            out.append(ref)
        if len(out) >= 8:
            break
    return out


def content_stats(content: str) -> dict:
    return {
        'len': len(content),
        'words': len(content.split()),
        'question': '?' in content,
        'url': bool(_URL_RE.search(content)),
        'code': '```' in content or content.count('`') >= 2,
    }


def noun_candidates(content: str, exclude=()) -> list:
    """Mid-sentence capitalized runs ("New York") — candidate NEW entities,
    parked for the librarian to resolve. Sentence-initial words are skipped
    (the cost of a zero-model heuristic; Tier B NER replaces this).
    `exclude` is a set of lowercased names (already-matched entities)."""
    exclude = {e.lower() for e in exclude}
    seen, out = set(), []
    for sentence in _SENT_SPLIT.split(content):
        run = []
        for i, m in enumerate(_WORD_RE.finditer(sentence)):
            word = m.group(0)
            if i > 0 and word[0].isupper() and word.lower() not in _NOUN_STOP:
                run.append(word)
            else:
                if run:
                    _push_run(run, exclude, seen, out)
                run = []
        if run:
            _push_run(run, exclude, seen, out)
    return out[:10]


def _push_run(run, exclude, seen, out):
    cand = ' '.join(run)
    key = cand.lower()
    if key not in exclude and key not in seen:
        seen.add(key)
        out.append(cand)
    run.clear()


def match_entities(content: str, entity_names) -> list:
    """NOCASE word-boundary match of known entity names against content.
    Returns matched names in their stored casing, longest-name-first wins
    on overlapping spans ("Krem Senior" beats "Krem")."""
    names = [n for n in entity_names if n and n.strip()]
    if not names:
        return []
    pattern = r'\b(?:' + '|'.join(
        re.escape(n) for n in sorted(names, key=len, reverse=True)) + r')\b'
    try:
        hits = re.findall(pattern, content, re.IGNORECASE)
    except re.error as e:
        logger.warning(f"[MINDPALACE] Entity match pattern failed: {e}")
        return []
    by_lower = {n.lower(): n for n in names}
    seen, out = set(), []
    for h in hits:
        key = h.lower()
        if key in by_lower and key not in seen:
            seen.add(key)
            out.append(by_lower[key])
    return out


def entity_aliases(cursor, scope):
    """[(entity_id, canonical_name, alias)] for scope + global overlay.
    Canonical name first, then nicknames from meta.fields.nicknames (CSV,
    person template) — so 'the boss' matches Krem everywhere match_entities
    runs (save-time seeding, backfill, spider epicenter resolution)."""
    # Scope-local first, then global, then by id: alias_map keeps the FIRST
    # claim of a name, so a local person and a global one sharing a name
    # resolve the same way in the linker, the resolver and the spider
    # (the split-identity find, 2026-10-31).
    # A cloud model's turn neither links to nor is told about a private-model
    # entity (the save receipt and "did you mean" name what matched).
    try:
        from plugins.mindpalace.tools import palace_tools as _pt
        gate = " AND wr_private = 0" if _pt.cloud_turn() else ''
    except Exception:
        gate = ''
    rows = cursor.execute(
        "SELECT id, name, meta FROM entities WHERE scope IN (?, 'global')" + gate +
        " ORDER BY CASE WHEN scope = ? THEN 0 ELSE 1 END, id",
        (scope, scope)).fetchall()
    out = []
    for eid, name, meta_raw in rows:
        out.append((eid, name, name))
        if not meta_raw:
            continue
        try:
            nicks = (json.loads(meta_raw).get('fields') or {}).get('nicknames') or ''
        except Exception:
            continue
        for nick in str(nicks).split(','):
            nick = nick.strip()
            if nick and nick.lower() != name.lower():
                out.append((eid, name, nick))
    return out


def alias_map(alias_rows):
    """{alias_lower: (entity_id, canonical_name)}. Two passes: real names
    claim their slot first, so a nickname colliding with another entity's
    actual name never shadows it."""
    amap = {}
    for eid, canonical, alias in alias_rows:
        if alias == canonical:
            amap.setdefault(alias.lower(), (eid, canonical))
    for eid, canonical, alias in alias_rows:
        amap.setdefault(alias.lower(), (eid, canonical))
    return amap


def linkable_text(content, meta):
    """The text the GRAPH sees for a chunk. A structured self section may
    declare meta.link_fields (write_section stamps it from the section
    spec): only rows marked important contribute, and only their link
    fields — salience is opt-in per row (Sapph's flip, 2026-07-24: the why
    never spiders, and neither does an unmarked key). No marked rows → ''
    — an unmarked sheet seeds nothing. Every seeding surface (save,
    backfill) must route its match text through here so the containment
    survives re-stamping. Chunks with no link policy return full content —
    the norm."""
    try:
        lf = (meta or {}).get('link_fields')
        rows = (meta or {}).get('rows')
        if lf and isinstance(rows, list):
            vals = [str((r or {}).get(k) or '').strip()
                    for r in rows
                    if isinstance(r, dict) and r.get('important')
                    for k in lf]
            return "\n".join(v for v in vals if v)
    except Exception:
        pass
    return content


def derivable_meta(content: str, exclude_names=(), anchor=None,
                   link_text=None) -> dict:
    """The retro-safe subset: stats, temporal refs, resolved event dates,
    noun candidates. Used by both save-time stamping and backfill().
    `anchor` = the moment the content was written (save: now — the resolver's
    fallback; backfill: the chunk's own created) — relative dates resolve
    against it (temporal floor, tmp/librarian.md). `link_text` (spider
    containment): noun candidates harvest from it instead of full content —
    non-linkable text must not breed future entities via the link pass."""
    meta = {'md_v': MD_VERSION, 'stats': content_stats(content)}
    refs = temporal_refs(content)
    if refs:
        meta['refers_to_time'] = refs
    try:
        from plugins.mindpalace.tools import temporal
        dates = temporal.resolve(content, anchor)
        if dates:
            meta['event_dates'] = dates
            meta['event_date_src'] = 'regex'
        plan = temporal.plans(content, anchor)
        if plan:
            meta['when'] = plan[0]
            meta['when_src'] = 'regex'
        rec = temporal.recurring(content, anchor)
        if rec:
            meta['recurring_dates'] = rec
    except Exception as e:
        logger.debug(f"[MINDPALACE] Temporal floor skipped: {e}")
    nouns = noun_candidates(link_text if link_text is not None else content,
                            exclude=exclude_names)
    if nouns:
        meta['noun_candidates'] = nouns
    return meta


def save_meta(content: str, exclude_names=(), anchor=None,
              link_text=None) -> dict:
    """Full save-time meta: derivable subset + boot window + tool context.
    The context fields (model/chat/persona/channel) only exist forward —
    they are unknowable retroactively, so backfill() never writes them.
    `anchor`: pass the inherited created for chunks whose content predates
    this call (librarian-derived) — default None resolves relative dates
    against now, which is only right for genuinely-new content."""
    meta = derivable_meta(content, exclude_names=exclude_names, anchor=anchor,
                          link_text=link_text)
    meta['session_id'] = SESSION_ID
    meta.update(_context_fields())
    return meta


def seed_edges(cursor, chunk_id: int, entity_ids, now: str) -> int:
    """Insert chunk→entity 'mentions' edges + bump entity mention counters
    (librarian dirty flag). Skips edges that already exist (backfill safety /
    double-count guard). Returns edges created."""
    created = 0
    for eid in entity_ids:
        cursor.execute(
            "SELECT 1 FROM edges WHERE src_type = 'chunk' AND src_id = ? "
            "AND dst_type = 'entity' AND dst_id = ? AND kind = 'mentions'",
            (chunk_id, eid))
        if cursor.fetchone():
            continue
        cursor.execute(
            "INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
            "VALUES ('chunk', ?, 'entity', ?, 'mentions', ?, ?)",
            (chunk_id, eid, MENTION_EDGE_WEIGHT, now))
        cursor.execute(
            "UPDATE entities SET mentions = mentions + 1, updated = ? WHERE id = ?",
            (now, eid))
        created += 1
    return created


# The keys derivable_meta() owns. A restamp replaces them wholesale (a date
# the text no longer carries must not linger); everything ELSE in the bag —
# provenance, queue stamps, retirement marks, import keys, plugin fields —
# survives. One rule for backfill and update_memory alike.
DERIVED_KEYS = ('md_v', 'stats', 'refers_to_time', 'event_dates',
                'event_date_src', 'recurring_dates', 'noun_candidates',
                'when', 'when_src')
# What save_meta() takes from the turn (_context_fields) plus the boot window.
PROVENANCE_KEYS = ('model', 'chat', 'persona', 'provider', 'channel',
                   'toolset', 'session_id')


def merge_derived(old, fresh: dict, anchor=None) -> dict:
    """old meta bag + a fresh derivable/save stamp → the merged bag. A
    librarian temporal verdict (dates or ruled-dateless) is terminal: the
    regex floor never overwrites the refiner. `when` set by her or by the
    librarian outranks the regex plan; a pre-v3 librarian verdict without
    a `when` derives one from its dates (needs the chunk's `anchor`)."""
    old = dict(old) if isinstance(old, dict) else {}
    verdict = (old.get('temporal_at')
               or old.get('event_date_src') == 'librarian')
    keep = {k: old[k] for k in ('event_dates', 'event_date_src')
            if k in old} if verdict else {}
    when = ({k: old[k] for k in ('when', 'when_src') if k in old}
            if old.get('when_src') in ('ai', 'librarian') else {})
    for k in DERIVED_KEYS:
        old.pop(k, None)
    # Who WROTE a row is set once. A restamp used to carry the editing turn's
    # model, chat and persona over the writer's (and left continuity's
    # provider beside a chat's model). The editor is named on its own key.
    fresh = dict(fresh)
    editor = fresh.get('model')
    # ...but the PRIVATE mark is one-way: words rewritten in a private chat are
    # a private chat's words, whoever first wrote the row. Dropped with the
    # rest, the row kept its public mark and a later switch to a far embedder
    # sent the new words out (Blue hunt, 2026-12-08).
    private_edit = fresh.get('chat') == '__private__'
    for k in PROVENANCE_KEYS:
        fresh.pop(k, None)
    if editor:
        old['edited_by'] = editor
    if private_edit:
        old['chat'] = '__private__'
    old.update(fresh)
    if verdict:
        old.pop('event_dates', None)
        old.pop('event_date_src', None)
        old.update(keep)
        if not when and old.get('when_src') != 'ai':
            old.pop('when', None)
            old.pop('when_src', None)
            # Only dates the LIBRARIAN set make a librarian plan: a "ruled
            # dateless" verdict keeps the regex floor's dates as search
            # metadata, and those are exactly what plans() excludes (bare
            # weekdays) — minting them as plans put the junk back on
            # Upcoming at the v3 backfill (2026-10-31).
            if anchor is not None and keep.get('event_date_src') == 'librarian':
                from plugins.mindpalace.tools import temporal
                w = temporal.when_from(keep.get('event_dates'), anchor)
                if w:
                    when = {'when': w, 'when_src': 'librarian'}
    if when:
        old.pop('when', None)
        old.pop('when_src', None)
        old.update(when)
    return old


def backfill() -> dict:
    """One-shot idempotent pass: stamp rows missing md_v — or stamped by an
    OLDER md_v (the v1→v2 promise above: old memories get dated too) — with
    the derivable subset and seed entity edges. Runs after import_v2; safe
    to re-run any time (md_v marks done). Does NOT touch chunks.updated —
    content is unchanged, only mechanical annotation. Returns counts."""
    from plugins.mindpalace.tools import palace_tools as pt
    if not pt._ensure_db():
        return {'error': 'mind database unavailable'}
    stamped = edges = 0
    try:
        with pt._get_connection() as conn:
            cursor = conn.cursor()
            rows = cursor.execute(
                # The daily layer stamps itself (tools/daily.py): one edge per
                # person per DAY, which a per-row restamp here would undo.
                "SELECT id, scope, content, entity_id, meta, created FROM chunks "
                "WHERE layer != 'daily' AND (meta IS NULL "
                "OR COALESCE(json_extract(meta, '$.md_v'), 0) < ?)",
                (MD_VERSION,)).fetchall()
            ent_cache = {}
            for cid, scope, content, entity_id, meta_raw, created in rows:
                if scope not in ent_cache:
                    ent_cache[scope] = entity_aliases(cursor, scope)
                arows = ent_cache[scope]
                amap = alias_map(arows)
                meta = {}
                if meta_raw:
                    try:
                        meta = json.loads(meta_raw)
                    except Exception:
                        meta = {'meta_orig': meta_raw}
                lt = linkable_text(content, meta)
                matched = match_entities(lt, [a for _, _, a in arows])
                ent_ids = []
                for m in matched:
                    pair = amap.get(m.lower())
                    if pair and pair[0] != entity_id and pair[0] not in ent_ids:
                        ent_ids.append(pair[0])
                meta = merge_derived(meta, derivable_meta(
                    content, exclude_names=[m.lower() for m in matched],
                    anchor=created, link_text=lt), anchor=created)

                now = pt._now()
                cursor.execute("UPDATE chunks SET meta = ? WHERE id = ?",
                               (json.dumps(meta, ensure_ascii=False), cid))
                edges += seed_edges(cursor, cid, ent_ids, now)
                stamped += 1
                if stamped % 500 == 0:
                    conn.commit()
            conn.commit()
    except Exception as e:
        logger.error(f"[MINDPALACE] Metadata backfill failed: {e}")
        return {'error': str(e), 'stamped': stamped, 'edges': edges}
    logger.info(f"[MINDPALACE] Metadata backfill: {stamped} chunks stamped, "
                f"{edges} edges seeded")
    return {'stamped': stamped, 'edges': edges}
