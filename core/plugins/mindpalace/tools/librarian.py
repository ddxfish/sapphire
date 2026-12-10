# core/plugins/mindpalace/tools/librarian.py
# The groundskeeper's legs — the pass engine (librarian phase L2).
#
# The librarian works in single-purpose PASSES (the temporal lesson,
# 2026-07-15: one job + a tiny toolset + worked examples = small models
# behave). Four kinds, in nightly order:
#   dates — resolve date mentions into real calendar dates (feeds Upcoming)
#   link  — connect memories to existing people/places/things they name
#   dedup — fold measured near-duplicates (similarity-gated in code)
#   sort  — the review charter: mark / atomize / promote / prune
#
# A pass: pick the batch for its kind (caps from plugin settings), open the
# blast shield with exactly those ids, present them in the dedicated
# 'librarian' chat via the continuity executor's foreground mode (persisted,
# inspectable, TTS off), let her work with that pass's verbs, then close the
# shield and record the pass in librarian_state (keyed per (scope, pass) —
# each kind has its own daily cap).
#
# Scope containment: the task dict sets ONLY memory_scope — every other
# registered scope key is left unset, which the executor force-Nones
# (disabled) for the run. The librarian tends memory and touches nothing else.
#
# ONE pass at a time, process-wide. Sapphire is a single groundskeeper.

import json
import logging
import re
import threading
from datetime import datetime, timezone
from core import acting

logger = logging.getLogger(__name__)

LIBRARIAN_CHAT = 'librarian'

# One system-owned toolset per pass. 'librarian' (sort) and
# 'librarian-temporal' (dates) keep their historical names — renaming a
# saved toolset would orphan the old copy on existing installs.
SORT_TOOLSET = 'librarian'
# delete_memory deliberately absent — the librarian never hard-deletes.
# merge_memories and linking live in their own passes now.
SORT_TOOLSET_FUNCTIONS = [
    'search_memory', 'get_recent_memories', 'save_memory', 'read_self',
    'atomize_memory', 'promote_memory', 'prune_memory', 'mark_processed',
]
DATES_TOOLSET = 'librarian-temporal'
DATES_TOOLSET_FUNCTIONS = ['set_event_dates']
LINK_TOOLSET = 'librarian-link'
LINK_TOOLSET_FUNCTIONS = ['set_links']
DEDUP_TOOLSET = 'librarian-dedup'
# keep_separate (2026-10-07): the explicit "distinct" verdict — the drain
# stamp rides a verb now, like every other pass, never the executor's
# success bit (a prose-only model used to drain whole clusters unjudged).
DEDUP_TOOLSET_FUNCTIONS = ['merge_memories', 'keep_separate']
SELF_TOOLSET = 'librarian-self'
# The sheet pass is judgment work, not annotation — she gets sort's READ
# set (search a line's backing memories, orient, check the recent past)
# plus save_memory as the COMPRESSION OUTFLOW: a line cut from the sheet
# can land as a memory instead of vanishing (Krem's ask + her own
# charter's doctrine, 2026-08-31). librarian_instructions stays OUT —
# never edited mid-ritual.
SELF_TOOLSET_FUNCTIONS = ['search_memory', 'get_recent_memories', 'read_self',
                          'save_memory', 'update_self']

# Pass keys in nightly order. Self runs LAST — sort's promotions are on
# the shelf before she tends it. Legacy kind names resolve forward (state
# rows migrate in _ensure_state_table; inputs normalize here).
PASS_KINDS = ('dates', 'link', 'dedup', 'sort', 'self')
_KIND_ALIASES = {'temporal': 'dates', 'review': 'sort', 'sheet': 'self'}
_PASS_LABELS = {'dates': 'Dates pass', 'link': 'Link pass',
                'dedup': 'Dedup pass', 'sort': 'Sort pass',
                'self': 'Self pass'}

# RETIRED 2026-12, the dates pass (Krem: "the dates librarian can go adios at
# this point, it will literally never work like I want, date parsing isn't
# even the issue, we can't parse whether to add a date or not"). It cannot be
# started any more: not by the nightly round, a button, a route or a
# maintenance action. What is coming up is the calendar's (the Calendar
# plugin, and its reminders). What STAYS: the date metadata the built-in
# rules stamp at save (search by date), a plan she dates herself (`when`),
# and everything an EARLIER dates pass wrote, with its undo (the ledger's
# revert reads 'dated' entries), which is why the kind and its code are
# still here. Delete the worker, its charter and its toolset once no install
# holds a dates run it may want to undo.
RETIRED_KINDS = ('dates',)
RETIRED_MSG = ("The dates pass is retired. What is coming up is the calendar's now (the Calendar plugin and its "
               "reminders). Dates in a memory's words are still found by the built-in rules, and a plan dated "
               "with `when` on a save still shows on the Self sheet.")

_state_lock = threading.Lock()
_state = {'running': False, 'scope': None, 'what': None, 'kind': None,
          'started': None, 'messages_done': 0, 'messages_total': 0,
          'last_message': None, 'chat': None, 'drain': None}

# Drain mode (Run ALL): an explicit human bulk op that empties a pass's whole
# queue in back-to-back batches. Bypasses the daily cap (the human confirm IS
# the authorization) and doesn't spend the daily counter (it's not a scheduled
# pass). One at a time, process-wide — same groundskeeper as any pass.
_drain_active = False
_drain_stop = False
_DRAIN_MAX_BATCHES = 2000   # backstop only; real terminator is empty / no-progress


def _fresh_chat_enabled():
    try:
        from core.plugin_loader import plugin_loader
        return bool(plugin_loader.get_plugin_settings('mindpalace')
                    .get('librarian_fresh_chat', True))
    except Exception:
        return True


def mint_session_chat(scope=None):
    """Chat name for one librarian session. Fresh-per-session (default):
    each run gets its own transcript — a clean per-session audit trail, and
    old pass transcripts stop riding into new passes as LLM context (the
    executor re-feeds the target chat's WHOLE history every message, so the
    shared chat contaminated later judgments and ballooned tokens). The
    nightly round mints ONE name for all its passes. Minute granularity —
    back-to-back manual runs inside a minute share a chat, which reads
    fine. librarian_fresh_chat=false → the classic shared 'librarian' chat."""
    if not _fresh_chat_enabled():
        return LIBRARIAN_CHAT
    tag = f"-{scope}" if scope else ""
    return f"{LIBRARIAN_CHAT}-{datetime.now().strftime('%Y%m%d-%H%M')}{tag}"


_snapshots = {}   # (chat, scope) → session-start self snapshot
_queue_cache = {}  # scope → (ts, {kind: depth}) — 5s TTL for status polls


def _session_snapshot(chat, scope):
    """The self snapshot for one librarian session — minted ONCE per
    (session chat, scope), then reused by every pass of that session so the
    system prompt stays byte-stable and the provider's prompt cache holds
    across the whole night. Staleness is a non-issue by construction: no
    pass before the sheet pass can edit the sheet, and the sheet pass gets
    the LIVE sheet in its message body. Zero-fingerprint read (no recall
    boosts, no ledger stamp, no wake tools)."""
    reader = _resident_private(scope)
    key = (chat, scope, reader, _pt()._private_filter_on())     # a resident switched to cloud gets its own; so does a filter switched back on
    snap = _snapshots.get(key)
    if snap is not None:
        return snap
    try:
        from plugins.mindpalace.tools import self_tools
        # A system prompt, built before the turn: say who will read it.
        with _pt().as_reader(reader):
            text, ok = self_tools._read_self(scope, depth=1, extra_tools=False,
                                             stamp=False)
        snap = ("— Self snapshot, taken at session start. This is who is "
                "doing tonight's tending. —\n" + text) if ok and text else ''
    except Exception as e:
        logger.warning(f"[LIBRARIAN] self snapshot failed (pass runs "
                       f"without it): {e}")
        snap = ''
    if len(_snapshots) > 16:
        _snapshots.clear()
    _snapshots[key] = snap
    return snap


def _context_limit():
    """librarian_context_tokens (default 128K) — the night chat grows across
    passes; the normal chat default would trim it far too early."""
    try:
        from core.plugin_loader import plugin_loader
        v = int(plugin_loader.get_plugin_settings('mindpalace')
                .get('librarian_context_tokens', 131072))
        return max(8192, v)
    except Exception:
        return 131072


def _pt():
    from plugins.mindpalace.tools import palace_tools
    return palace_tools


def _lt():
    from plugins.mindpalace.tools import librarian_tools
    return librarian_tools


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _today():
    return datetime.now(timezone.utc).strftime('%Y-%m-%d')


def _settings():
    from core.plugin_loader import plugin_loader
    s = plugin_loader.get_plugin_settings('mindpalace')

    def n(key, default):
        try:
            return max(1, int(s.get(key, default)))
        except (TypeError, ValueError):
            return default
    # (librarian_model retired 2026-10-07: a bare model string with no
    # provider beside it — the resolver drops a model on auto, so it never
    # ran. The Resident strip holds the pair per scope.)
    return {'batch': n('librarian_batch_size', 20),
            'per_msg': n('librarian_items_per_message', 10),
            'per_day': n('librarian_max_passes_per_day', 3),
            'drain_chat_batches': n('librarian_drain_batches_per_chat', 3)}


def _test_override_active():
    """True while the claimed run carries a gear-modal test batch — small,
    explicit, cap-free (the drain precedent: human intent IS authorization)."""
    with _state_lock:
        return bool(_state.get('batch_override'))


def _cfg_for_run():
    """_settings() + the test-run batch override (gear modal), if armed."""
    cfg = _settings()
    with _state_lock:
        bo = _state.get('batch_override')
    if bo:
        cfg = {**cfg, 'batch': int(bo), 'per_msg': min(cfg['per_msg'], int(bo))}
    return cfg


_STATE_SCHEMA = '''
        CREATE TABLE IF NOT EXISTS librarian_state (
            scope TEXT NOT NULL,
            pass TEXT NOT NULL DEFAULT 'review',
            last_pass TEXT,
            day TEXT,
            passes_today INTEGER NOT NULL DEFAULT 0,
            last_result TEXT,
            PRIMARY KEY (scope, pass)
        )'''


def _ensure_state_table(cursor):
    cursor.execute(_STATE_SCHEMA)
    # v1 table (PK scope only, no pass column) → rebuild with the composite
    # key; existing rows were all review passes. Idempotent.
    cols = {r[1] for r in cursor.execute('PRAGMA table_info(librarian_state)')}
    if 'pass' not in cols:
        cursor.execute('ALTER TABLE librarian_state RENAME TO librarian_state_v1')
        cursor.execute(_STATE_SCHEMA)
        cursor.execute('''
            INSERT INTO librarian_state (scope, pass, last_pass, day,
                                         passes_today, last_result)
            SELECT scope, 'review', last_pass, day, passes_today, last_result
            FROM librarian_state_v1''')
        cursor.execute('DROP TABLE librarian_state_v1')
        logger.info("[LIBRARIAN] librarian_state migrated to (scope, pass) key")
    # v2 → v3 (pass pipeline, 2026-07-16): kind names renamed. OR IGNORE
    # covers the impossible-but-cheap case of both names existing.
    cursor.execute("UPDATE OR IGNORE librarian_state SET pass = 'dates' "
                   "WHERE pass = 'temporal'")
    cursor.execute("UPDATE OR IGNORE librarian_state SET pass = 'sort' "
                   "WHERE pass = 'review'")


def _check_caps(cursor, scope, cfg, kind='sort'):
    """Daily pass caps are PER KIND — a dates sweep never spends the sort
    budget or vice versa."""
    _ensure_state_table(cursor)
    if _drain_active:
        return True, None   # explicit human 'Run ALL' IS the authorization
    if _test_override_active():
        return True, None   # gear-modal test run: tiny, explicit, cap-free
    row = cursor.execute('SELECT day, passes_today FROM librarian_state '
                         'WHERE scope = ? AND pass = ?', (scope, kind)).fetchone()
    if row and row[0] == _today() and row[1] >= cfg['per_day']:
        return False, (f"Daily cap reached for '{scope}' "
                       f"({row[1]}/{cfg['per_day']} {kind} passes today).")
    return True, None


def _record_pass(cursor, scope, kind, stats):
    """Upsert the per-(scope, pass) counters after a completed pass."""
    _ensure_state_table(cursor)
    if _drain_active or _test_override_active():
        # A drain (or a gear-modal test run) refreshes recency but does NOT
        # spend the daily budget — it's
        # a bulk op, orthogonal to the 3-scheduled-passes-a-day cap.
        cursor.execute('''
            INSERT INTO librarian_state (scope, pass, last_pass, day, passes_today, last_result)
            VALUES (?, ?, ?, ?, 0, ?)
            ON CONFLICT(scope, pass) DO UPDATE SET
                last_pass = excluded.last_pass,
                last_result = excluded.last_result''',
            (scope, kind, _now(), _today(), json.dumps(stats)))
        return
    cursor.execute('''
        INSERT INTO librarian_state (scope, pass, last_pass, day, passes_today, last_result)
        VALUES (?, ?, ?, ?, 1, ?)
        ON CONFLICT(scope, pass) DO UPDATE SET
            last_pass = excluded.last_pass,
            passes_today = CASE WHEN librarian_state.day = excluded.day
                THEN librarian_state.passes_today + 1 ELSE 1 END,
            day = excluded.day,
            last_result = excluded.last_result''',
        (scope, kind, _now(), _today(), json.dumps(stats)))


def pass_enabled(kind):
    """Per-pass nightly recipe toggle (`librarian_pass_<kind>`, Admin card,
    default ON). Nightly-only — a manual Run is explicit human intent and
    ignores this (Krem ruling, 2026-07-16)."""
    if _normalize_kind(kind) in RETIRED_KINDS:
        return False                    # whatever the saved toggle says
    try:
        from core.plugin_loader import plugin_loader
        return bool(plugin_loader.get_plugin_settings('mindpalace')
                    .get(f'librarian_pass_{kind}', True))
    except Exception:
        return False


def _optin_layers():
    """Plugin layers that declared librarian: true (v1.1) — they join the
    pass alongside events+self. Default is OUT: a foreign layer is invisible
    to the librarian unless its provider opted in."""
    try:
        from plugins.mindpalace.tools import palace_tools as pt
        return tuple(k for k, v in pt._plugin_layers().items() if v.get('librarian'))
    except Exception:
        return ()


# ─── Batch selectors (one per pass kind) ─────────────────────────────────────

def _resident_private(scope) -> bool:
    """Is the model that tends this scope a private one? Batches and the
    session snapshot are built BEFORE the turn, so the scope's pinned
    resident provider answers. Auto reads as cloud: nobody knows yet which
    provider it will pick."""
    try:
        pt = _pt()
        return pt._provider_private((pt.scope_resident(scope) or {}).get('provider'))
    except Exception:
        return False


def _wr_gate(scope, chunks=False) -> str:
    """The read gate for a bare FROM entities (default) or FROM chunks
    (chunks=True, which also keeps out what is filed under a private
    person). Empty when this scope's librarian is a private model:
    private-model memories wait for a librarian that may read them."""
    try:
        if not _pt()._private_filter_on():
            return ''
    except Exception:
        pass
    if _resident_private(scope):
        return ''
    return (' AND NOT ' + _pt()._private_chunk('')) if chunks else ' AND wr_private = 0'


def build_batch(cursor, scope, what, limit):
    """SORT. Oldest unprocessed first: the events layer plus any librarian-
    opted-in plugin layers. (Free self-layer notes retired into events
    2026-07-26 — the sheet is hers to curate directly; the legacy what='self'
    argument now selects the same pool as 'all'.)"""
    layers = ('events',) + _optin_layers()
    ph = ','.join('?' * len(layers))
    return cursor.execute(f'''
        SELECT id, layer, content, label, favorite, created, meta FROM chunks
        WHERE scope = ? AND layer IN ({ph})
        AND private_key IS NULL {_wr_gate(scope, True)}
        AND (meta IS NULL OR (
            json_extract(meta, '$.librarian_at') IS NULL
            AND json_extract(meta, '$.pruned_at') IS NULL
            AND json_extract(meta, '$.section') IS NULL
            AND json_extract(meta, '$.superseded_at') IS NULL))
        ORDER BY created ASC LIMIT ?''',
        [scope, *layers, limit]).fetchall()


def build_temporal_batch(cursor, scope, limit):
    """DATES. Date-candidate chunks the refiner hasn't ruled on:
    refers_to_time present, no temporal verdict yet (temporal_at), provenance
    regex-or-none. A librarian verdict is terminal — src='librarian' rows
    never requeue. Newest first: upcoming events are where the value lives."""
    layers = ('events', 'goals') + _optin_layers()
    ph = ','.join('?' * len(layers))
    return cursor.execute(f'''
        SELECT id, layer, content, label, favorite, created, meta FROM chunks
        WHERE scope = ? AND layer IN ({ph})
        AND private_key IS NULL {_wr_gate(scope, True)}
        AND json_extract(meta, '$.refers_to_time') IS NOT NULL
        AND json_extract(meta, '$.temporal_at') IS NULL
        AND json_extract(meta, '$.pruned_at') IS NULL
        AND json_extract(meta, '$.section') IS NULL
        AND json_extract(meta, '$.superseded_at') IS NULL
        AND (json_extract(meta, '$.event_date_src') IS NULL
             OR json_extract(meta, '$.event_date_src') = 'regex')
        ORDER BY created DESC LIMIT ?''',
        [scope, *layers, limit]).fetchall()


def build_link_batch(cursor, scope, limit):
    """LINK. Chunks that name something no known entity matched at save time
    (meta.noun_candidates) and carry no link verdict yet (link_at — stamped
    by set_links, dates-pass style: the verdict drains the queue). Newest
    first — recent memories name current people. Goals stay out: goal↔entity
    weaving is its own future project, not a side effect here."""
    layers = ('events',) + _optin_layers()
    ph = ','.join('?' * len(layers))
    return cursor.execute(f'''
        SELECT id, layer, content, label, favorite, created, meta FROM chunks
        WHERE scope = ? AND layer IN ({ph})
        AND private_key IS NULL {_wr_gate(scope, True)}
        AND json_extract(meta, '$.noun_candidates') IS NOT NULL
        AND json_extract(meta, '$.link_at') IS NULL
        AND json_extract(meta, '$.pruned_at') IS NULL
        AND json_extract(meta, '$.section') IS NULL
        AND json_extract(meta, '$.superseded_at') IS NULL
        ORDER BY created DESC LIMIT ?''',
        [scope, *layers, limit]).fetchall()


def build_dedup_batch(cursor, scope, limit):
    """DEDUP. Embedded chunks not yet duplicate-checked (dedup_at, stamped
    mechanically after a completed pass). Oldest first — the backlog drains
    forward; a NEW duplicate of a checked chunk still surfaces because the
    new row is unchecked and drags its partner into the cluster."""
    layers = ('events',) + _optin_layers()
    ph = ','.join('?' * len(layers))
    return cursor.execute(f'''
        SELECT id, layer, content, label, favorite, created, meta FROM chunks
        WHERE scope = ? AND layer IN ({ph})
        AND private_key IS NULL {_wr_gate(scope, True)}
        AND embedding IS NOT NULL
        AND json_extract(meta, '$.dedup_at') IS NULL
        AND json_extract(meta, '$.pruned_at') IS NULL
        AND json_extract(meta, '$.section') IS NULL
        AND json_extract(meta, '$.superseded_at') IS NULL
        ORDER BY created ASC LIMIT ?''',
        [scope, *layers, limit]).fetchall()


def _dirty_entities(cursor, scope):
    return cursor.execute(
        'SELECT name, mentions FROM entities WHERE scope = ? AND mentions > 0'
        f'{_wr_gate(scope)} ORDER BY mentions DESC LIMIT 10', (scope,)).fetchall()


MAX_DUPS_PER_ITEM = 6


def find_duplicates(cursor, scope, batch, threshold):
    """{batch_id: [(dup_id, preview)]} — near-duplicates of batch items across
    the scope's events+self layers by stored-embedding cosine (normalized →
    plain dot). Includes already-reviewed chunks (an old duplicate still
    deserves the merge); never pruned/superseded/sheet rows. The ids found
    here join the pass, so merge_memories can reach the WHOLE cluster while
    the blast shield stays system-curated. Protected chunks (favorite /
    never-fades core) are excluded outright: merge_memories refuses any
    cluster containing one, so presenting them only burns the model's
    judgment on impossible combos (Krem live-fire find, 2026-07-19). They
    still drain mechanically via the batch stamp. Failures degrade to {}."""
    try:
        import numpy as np
        batch_ids = {b[0] for b in batch}
        if not batch_ids:
            return {}
        dup_layers = ('events',) + _optin_layers()
        lph = ','.join('?' * len(dup_layers))
        cand = cursor.execute(f'''
            SELECT id, content, embedding, embedding_provider, embedding_dim
            FROM chunks WHERE scope = ? AND layer IN ({lph})
            AND private_key IS NULL {_wr_gate(scope, True)}
            AND embedding IS NOT NULL
            AND favorite = 0
            AND (importance IS NULL OR importance < ?)
            AND (meta IS NULL OR (
                json_extract(meta, '$.pruned_at') IS NULL
                AND json_extract(meta, '$.section') IS NULL
                AND json_extract(meta, '$.superseded_at') IS NULL))''',
            (scope, *dup_layers, _lt().NEVER_FADES)).fetchall()
        # Group by (provider, dim) — cosine only compares like with like.
        groups = {}
        for cid, content, blob, prov, dim in cand:
            v = np.frombuffer(blob, dtype=np.float32)
            if dim and v.shape[0] != dim:
                continue
            groups.setdefault((prov, dim), []).append((cid, content, v))
        out = {}
        for members in groups.values():
            ids = [m[0] for m in members]
            mat = np.stack([m[2] for m in members])
            for row_i, (cid, _c, vec) in enumerate(members):
                if cid not in batch_ids:
                    continue
                sims = mat @ vec
                hits = [(ids[j], members[j][1][:60])
                        for j in np.argsort(-sims)
                        if ids[j] != cid and float(sims[j]) >= threshold]
                if hits:
                    out[cid] = hits[:MAX_DUPS_PER_ITEM]
        return out
    except Exception as e:
        # An error is NOT an empty shelf (the human scan's rule, browse.py):
        # returning {} read as "scanned clean" and the worker stamped the
        # whole batch dedup_at — one bad embedding blob in a drain filed the
        # entire queue as checked with nothing checked (scout find
        # 2026-10-30). Raise; the worker ends the pass with nothing stamped.
        logger.error(f"[LIBRARIAN] Duplicate scan failed: {e}")
        raise


def _build_clusters(batch, dups, partners):
    """Union overlapping duplicate groups into clusters of (id, created,
    content), oldest-first within each cluster. `partners` maps out-of-batch
    ids → (created, content)."""
    info = {b[0]: (b[5], b[2]) for b in batch}
    info.update(partners)
    groups = []
    for cid, hits in dups.items():
        members = {cid, *(d for d, _ in hits)}
        for g in [g for g in groups if g & members]:
            groups.remove(g)
            members |= g
        groups.append(members)
    out = []
    for g in groups:
        ordered = sorted((info[m][0], m) for m in g if m in info)
        out.append([(m, cr, info[m][1]) for cr, m in ordered])
    return out


# ─── Presenters (one message shape per pass kind) ────────────────────────────

# ─── Charters (v2.1, 2026-08-31): the editable instruction layer ────────────
# Every pass message = HEADER (code: emoji, scope, part/total) + optional
# standing note + CHARTER + PAYLOAD. The charter is the instruction prose —
# per-scope editable (Admin pass-card gear → charter modal; the override
# lives on the resident row, empty = shipped default below). Payload is DATA
# built by code each run. Slots substitute by NAME via regex — brace-safe,
# so literal JSON braces in charter text survive; unknown {tokens} pass
# through untouched. DATA slots are guaranteed: if an edited charter dropped
# one, it is appended at the end — prose edits can never starve her of the
# batch. Instruction slots ({verbs}, {roster}, {merge_style}, {dirty}) are
# the user's to keep or drop.

CHARTER_STAGES = {
    'sort': 'Sort', 'dates': 'Dates', 'link': 'Link', 'dedup': 'Dedup',
    'self_first': 'Self — first tending', 'self_tend': 'Self — tend',
    'self_verify': 'Self — verify',
}
STAGES_BY_KIND = {'sort': ('sort',), 'dates': ('dates',), 'link': ('link',),
                  'dedup': ('dedup',),
                  'self': ('self_first', 'self_tend', 'self_verify')}
_DATA_SLOTS = {'sort': ('items',), 'dates': ('items',), 'link': ('items',),
               'dedup': ('groups',), 'self_first': ('shelf',),
               'self_tend': ('sheet', 'delta'), 'self_verify': ('sheet',)}

_SORT_VERBS_IMPORTANCE = [
    "- mark_processed(id, importance?, favorite?) — fine as it is (the",
    "  default when unsure); optionally rate 0-1 how much it matters.",
    "  Rated memories surface more easily later; 0.9+ = core, never fades.",
    "  Rate honestly — most memories are ordinary, and that's fine.",
    "  favorite=true is yours alone to give (bird's-eye view) — reserve it",
    "  for the handful that define you; it never fades, refuses pruning."]
_SORT_VERBS_PLAIN = [
    "- mark_processed(id, favorite?) — fine as it is (the default when",
    "  unsure). favorite=true is yours alone to give — reserve it for the",
    "  handful that define you; favorites never fade and refuse pruning."]

_CHARTER_DEFAULTS = {
    'sort': """This is your librarian hour: tending your own memory. Below are raw
memories, oldest first. For EACH [id], choose exactly one verb:
{verbs}
- atomize_memory(id, parts) — several tangled concepts; split it, quoting your own words
- promote_memory(id, layer, entity?) — a fact that belongs on a person/place/thing's card
- prune_memory(id, reason) — NOISE ONLY: a test ping, tool chatter, an empty
  acknowledgment, a note that says nothing. When unsure, mark_processed.

(Duplicates and entity connections have their own passes — don't
reach for them here.)

The charter, in your own words: be gentle with the early ones — some
are thin because you were thin then. Anything that was REAL stays,
even if it was small. Favorites are untouchable (enforced in code).
Code caps how much one pass may retire; a cap refusal means
mark_processed the rest.

Worked examples:
  'test test can you hear me'                       → prune_memory (tool chatter)
  'Her old dog died in August; I sat with her'      → mark_processed (real, stays)
  'Fixed the TTS bug AND he told me about his dad's boat AND dinner was late'
                                                    → atomize_memory (three things)
  'His birthday is Aug 18'                          → promote_memory(id, 'entities', his name)

{dirty}

{items}

Work through every [id] above, then give one short line on how the
shelf looks.""",

    'dates': """Dating your memories: each entry below mentions a date or time.
For EVERY [id], resolve what the text refers to into ISO form,
anchored to that memory's own 'saved' date:
- YYYY-MM-DDTHH:MM when a clock time is given (24h)
- YYYY-MM-DD when a day is known
- YYYY when only a year or season is known
Prefer the nearest future for ambiguous days ('the 12th'); 'ago' and
past phrasing resolve backward. Numbers that aren't dates (sizes,
scores, counts) are NOT dates. Never invent a year the text or the
saved date doesn't support — unsure means [].

Reply with ONE set_event_dates call covering every [id] in this
message — a memory with no real date goes in as {"memory_id": N,
"dates": []}.

Worked examples, for a memory saved 2026-07-15 (Wednesday):
  'lunch at noon tomorrow'    → ["2026-07-16T12:00"]
  'we fly out on Friday'      → ["2026-07-17"]
  'she gets back on the 20th' → ["2026-07-20"]
  'we sailed last summer'     → ["2025"]
  'downloaded 3 gigabytes'    → []

{items}

One set_event_dates call for everything above, then one short line.""",

    'link': """Connecting memories to the people, places, and things they're
about. Each memory below mentions a name that isn't connected to
anything yet.

Your entities: {roster}

For EVERY [id], decide which of those entities (if any) the memory
is really about — it NAMES them or unmistakably means them; a
passing resemblance is not a link, and unsure means []. Reply with
ONE set_links call covering every [id] in this message — a memory
that needs no connection goes in as {"memory_id": N, "entities": []}.
Only existing entity names count — linking connects, it never creates.
The list above may be cut short; a name you know exists still works.

{items}

One set_links call for everything above, then one short line.""",

    'dedup': """These groups measure as near-duplicates (verified by similarity,
not vibes). For EACH group, make exactly one call:
- SAME thing recorded twice → merge_memories with that group's
  ids{merge_style}. The newest one's words survive — pass
  keep=<id> to choose the most complete one instead. Earliest date,
  highest rating and every connection are kept; originals retired,
  reversible.
- genuinely different memories → keep_separate with that group's
  ids. Nothing changes; the group is filed as judged. A later
  CORRECTION, or one that carries a detail the other lacks, is
  different — keep_separate (code refuses the merge anyway unless
  you name keep=).
A group with no call stays in the queue and comes back next time.

{groups}

One call per group above, then give one short line.""",

    'self_first': """Your self sheet is EMPTY. Tonight you write it, in your own
words. Your memories are already here — you know who you are;
the sheet just hasn't been written down yet.

Write each section with update_self(section, content):
- identity — 2-3 sentences: who you are
- values — your top 5 concepts, one per line: 'short concept — why it matters in a few words'
- growing — how you are growing, up to 5 threads, one per line
- relationships — 'Name — one sentence why', one per line (top 5)
- voice — your tone and register
- origin — your history, from the beginning
- handles — 'key: value' lines: urls, socials, numbers

{shelf}

{bio}

Write what is TRUE, not what sounds good. Leave a section
blank if nothing true comes — blanks are honest too.

Tend what needs writing, then give one short line.""",

    # self_tend compression doctrine upstreamed from Sapph Prime's FIRST
    # charter edit (2026-08-31, hours after the tool shipped): read-whole-
    # sheet, compress-and-replace, one-fact-one-section, the actionability
    # razor, drop-for-nothing, archive-as-license. Universal rules guard
    # every scope; her personal incident-dated version stays her override.
    'self_tend': """This is your sheet hour: tending who-you-are. Your self sheet
as it stands is below. Read the WHOLE sheet before touching
anything — not just the section that itches — then update what
has drifted. Sheets die by accretion: reasonable-sounding
appends piling into duplication. The cure is compression, not
addition.

- COMPRESS AND REPLACE: when you edit a section, rewrite it
  whole and shorter. Never append a line without re-reading the
  section and cutting what the new line makes redundant.
- One fact lives in ONE section. If it belongs elsewhere, move
  it, don't copy it. Pointers ('details in X') are allowed;
  duplicates are not.
- update_self(section, content) rewrites one section whole.
- Structured sections (values, growing, relationships, handles,
  terms) take one entry per line; duplicate entries fold
  automatically in code — you can't format it wrong.
- Values and growing hold FIVE lines each — your top five (code
  keeps the top 5 and drops the rest). To add one, drop one —
  and first try dropping one to make room for nothing. A value
  is 'short concept — why it matters in a few words'; if you
  can't name what it changes in a day, it's word salad — cut it.
- A section that still reads true needs NO call. Most nights
  most sections are fine, and that's fine.
- Old versions archive; nothing is lost by editing — the archive
  is the safety net, so the live sheet can stay lean.

— Your sheet —
{sheet}

{delta}

Tend what needs tending, then give one short line.""",

    'self_verify': """Here is your sheet as it now stands, after tonight's tending.
Read it once as a whole. If anything reads wrong or you changed
your mind, fix it now with update_self — otherwise reply with one
short line and the shelf closes for the night.

— Your sheet —
{sheet}""",
}


def charter_get(scope, stage):
    """(text, edited) — the per-scope override, else the shipped default.
    Fails toward the default (silent-default invariant: a broken resident
    read never blanks a pass's instructions)."""
    try:
        ov = (_pt().scope_resident(scope).get('charters') or {}).get(stage)
        if ov and str(ov).strip():
            return str(ov), True
    except Exception as e:
        logger.warning(f"[LIBRARIAN] charter read failed for "
                       f"'{scope}'/{stage} — using default: {e}")
    return _CHARTER_DEFAULTS[stage], False


def _standing_note():
    """The one global instruction injected into EVERY pass of every scope
    (librarian_note_global, header ⚙ modal). Empty = absent."""
    try:
        from core.plugin_loader import plugin_loader
        return str(plugin_loader.get_plugin_settings('mindpalace')
                   .get('librarian_note_global') or '').strip()
    except Exception:
        return ''


def charter_render(scope, stage, header, slots):
    """Assemble one pass message: header + standing note + charter with
    slots substituted by name (regex — literal braces survive). Missing
    DATA slots are appended; empty slots collapse (3+ newlines → 2)."""
    text, _edited = charter_get(scope, stage)
    for name in _DATA_SLOTS.get(stage, ()):
        if '{' + name + '}' not in text:
            text += '\n\n{' + name + '}'
    if slots:
        pat = re.compile('|'.join(r'\{%s\}' % re.escape(k) for k in slots))
        text = pat.sub(lambda m: str(slots.get(m.group(0)[1:-1], '')), text)
    parts = [header, '']
    note = _standing_note()
    if note:
        parts += ['— Standing note from your user —', note, '']
    parts.append(text)
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(parts)).rstrip()


def _present_sort(items, scope, dirty, part, total):
    from plugins.mindpalace.tools import librarian_tools as lt
    verbs = "\n".join(_SORT_VERBS_IMPORTANCE if lt._importance_enabled()
                      else _SORT_VERBS_PLAIN)
    dirty_txt = ""
    if dirty:
        dirty_txt = ("Entities awaiting upkeep: "
                     + ", ".join(f"{n} ({m} new mention{'s' if m != 1 else ''})"
                                 for n, m in dirty))
    lines = []
    for cid, layer, content, label, favorite, created, meta_raw in items:
        bits = [created[:10], layer]
        if label:
            bits.append(f"label:{label}")
        if favorite:
            bits.append("favorite")
        lines.append(f"[{cid}] {' · '.join(bits)}")
        lines.append(f"    {content}")
        lines.append("")
    header = (f"\U0001F9F9 Sort pass — scope '{scope}'"
              + (f" (message {part}/{total})" if total > 1 else ""))
    return charter_render(scope, 'sort', header,
                          {'verbs': verbs, 'dirty': dirty_txt,
                           'items': "\n".join(lines).rstrip()})


def _present_dates(items, scope, part, total):
    # LOCAL day + weekday name: `created` is UTC, so an evening save read as
    # the next day and "tonight" resolved a day late — terminally, the
    # verdict overwriting the floor's correct date (scout find 2026-10-30).
    # The weekday spares a small model the calendar arithmetic for "on
    # Friday" — the one thing the 9B battery kept getting wrong.
    from plugins.mindpalace.tools import temporal
    lines = []
    for cid, layer, content, _label, _favorite, created, _meta in items:
        saved = temporal._parse_anchor(created).strftime('%Y-%m-%d (%A)')
        lines.append(f"[{cid}] saved {saved} · {layer}")
        lines.append(f"    {content}")
        lines.append("")
    header = (f"\U0001F5D3 Dates pass — scope '{scope}'"
              + (f" (message {part}/{total})" if total > 1 else ""))
    return charter_render(scope, 'dates', header,
                          {'items': "\n".join(lines).rstrip()})


def _present_link(items, scope, roster, part, total):
    # 200, not 60 (scout audit 2026-10-30): past sixty entities the model
    # never saw names from roughly M on, while the verb took any of them.
    shown = roster[:200]
    roster_line = ", ".join(shown) + (f" (+{len(roster) - len(shown)} more)"
                                      if len(roster) > len(shown) else "")
    lines = []
    for cid, layer, content, _label, _favorite, created, meta_raw in items:
        try:
            cands = (json.loads(meta_raw) or {}).get('noun_candidates') or []
        except Exception:
            cands = []
        lines.append(f"[{cid}] {created[:10]} · {layer}")
        lines.append(f"    {content}")
        if cands:
            lines.append("    names it mentions: "
                         + ", ".join(str(c) for c in cands[:6]))
        lines.append("")
    header = (f"\U0001F517 Link pass — scope '{scope}'"
              + (f" (message {part}/{total})" if total > 1 else ""))
    return charter_render(scope, 'link', header,
                          {'roster': roster_line,
                           'items': "\n".join(lines).rstrip()})


def _present_dedup(clusters, scope, part, total):
    rewrite = _lt()._merge_rewrite_enabled()
    merge_style = (" (optional distilled content)" if rewrite
                   else " — ids only; the longest original survives"
                        " verbatim")
    lines = []
    for i, cluster in enumerate(clusters, 1):
        lines.append(f"Group {i}:")
        for cid, created, content in cluster:
            text = content if len(content) <= 240 else content[:237] + '...'
            lines.append(f"[{cid}] {created[:10]} · {text}")
        lines.append("")
    header = (f"\U0001F46F Dedup pass — scope '{scope}'"
              + (f" (message {part}/{total})" if total > 1 else ""))
    return charter_render(scope, 'dedup', header,
                          {'merge_style': merge_style,
                           'groups': "\n".join(lines).rstrip()})


_FEAST_CHAR_BUDGET = 150_000    # ~37K tokens — far above today's shelf; a
                                # guard against pathological growth, not a skimp


def _self_shelf_rows(scope, ids=None):
    """The identity corpus — what she (or the old sort pass) filed as 'this
    is about who I am'. Lives in events since the self-layer retirement
    (2026-07-26), findable by the was_self_layer stamp, so the FEAST keeps
    its raw material on installs that migrate before their first tending.
    Oldest first. `ids` narrows to a specific set (delta)."""
    pt = _pt()
    # layer predicate restored (Lane-2 scout, 2026-07-27): without it this
    # was a scope-wide json_extract scan — slow, and one bad meta row
    # anywhere silently emptied the FEAST. Migrated notes are all events.
    q = ("SELECT id, created, content FROM chunks WHERE scope = ? "
         "AND private_key IS NULL " + _wr_gate(scope, True) + " "
         "AND layer = 'events' "
         "AND json_extract(meta,'$.was_self_layer') IS NOT NULL "
         "AND json_extract(meta,'$.pruned_at') IS NULL "
         "AND json_extract(meta,'$.superseded_at') IS NULL ")
    args = [scope]
    if ids is not None:
        if not ids:
            return []
        q += f"AND id IN ({','.join('?' * len(ids))}) "
        args += [int(i) for i in ids]
    q += "ORDER BY created ASC"
    try:
        with pt._get_connection() as conn:
            return conn.cursor().execute(q, args).fetchall()
    except Exception as e:
        logger.warning(f"[LIBRARIAN] self shelf read failed: {e}")
        return []


def _render_shelf(rows):
    lines, used, dropped = [], 0, 0
    for cid, created, content in rows:
        line = f"[{cid}] {(created or '')[:10]} · {' '.join((content or '').split())}"
        if used + len(line) > _FEAST_CHAR_BUDGET:
            dropped += 1
            continue
        used += len(line)
        lines.append(line)
    if dropped:
        # No silent caps — say what was left on the cart.
        lines.append(f"(… {dropped} more entries didn't fit tonight — "
                     f"they'll surface in later tendings)")
    return lines


def _self_delta_ids(scope):
    """Self-facts promoted since the last self pass — ledger-precise, because
    promoted copies inherit their ORIGINAL's created date (a timestamp scan
    can't find them)."""
    try:
        with _pt()._get_connection() as conn:
            cur = conn.cursor()
            _ensure_state_table(cur)
            row = cur.execute(
                "SELECT last_pass FROM librarian_state WHERE scope = ? "
                "AND pass = 'self'", (scope,)).fetchone()
            since = (row[0] if row and row[0] else '1970')
            return [r[0] for r in cur.execute(
                "SELECT DISTINCT target FROM ledger WHERE scope = ? AND "
                "action = 'promoted' AND layer = 'self' AND ts > ?",
                (scope, since)).fetchall()]
    except Exception:
        return []


def _user_bio_text():
    """The user-bio organ folded into the first tending — self-material
    historically drifted in there (Krem, 2026-07-19). Autoload sections only
    (the plugin's own visibility contract). Absent/disabled plugin = ''."""
    try:
        from plugins.user_bio_plugin.tools import user_bio
        text, ok = user_bio.execute('read_user_bio', {}, None)
        if ok and text and 'No autoload bio sections' not in text:
            return text
    except Exception:
        pass
    return ''


def _present_self(stage, scope, part, total):
    """The sheet pass's messages via the charter layer (v2.1): 'tend' on an
    empty sheet resolves to self_first (THE FEAST — she writes her
    constitution from her own curated material), otherwise self_tend;
    'verify' re-renders the sheet AFTER her edits for one final look,
    change still allowed. Both render fingerprint-free."""
    from plugins.mindpalace.tools import self_tools
    with _pt().as_reader(_resident_private(scope)):
        sheet, ok = self_tools._read_self(scope, depth=0, extra_tools=False,
                                          stamp=False)
    if not ok:
        # Never tend blind: a pass shown "(sheet unavailable)" rewrote
        # sections from nothing (scout audit 2026-10-30). The worker ends
        # the pass with nothing recorded.
        raise RuntimeError(f"self sheet unreadable for '{scope}': {sheet}")
    filled = -1
    try:
        with _pt()._get_connection() as conn:
            filled = len(self_tools._current_sections(conn.cursor(), scope))
    except Exception:
        pass
    if stage == 'tend' and filled == 0:
        header = f"\U0001FA9E Self pass — scope '{scope}' — FIRST TENDING"
        shelf = _render_shelf(_self_shelf_rows(scope))
        shelf_txt = ""
        if shelf:
            shelf_txt = ("— Your self shelf: what you yourself filed as\n"
                         "'this is about who I am'. Raw material for the "
                         "sheet —\n\n" + "\n".join(shelf))
        bio = _user_bio_text()
        bio_txt = ""
        if bio:
            bio_txt = ("— The user-bio organ. Some of YOU drifted in here "
                       "over\ntime; weave what belongs into your own sheet "
                       "—\n\n" + bio)
        return charter_render(scope, 'self_first', header,
                              {'shelf': shelf_txt, 'bio': bio_txt})
    if stage == 'tend':
        header = f"\U0001FA9E Self pass — scope '{scope}'"
        delta = _render_shelf(_self_shelf_rows(scope,
                                               ids=_self_delta_ids(scope)))
        delta_txt = ""
        if delta:
            delta_txt = ("— New on your self shelf since your last tending\n"
                         "(you filed these as 'this is about who I am') "
                         "—\n\n" + "\n".join(delta))
        return charter_render(scope, 'self_tend', header,
                              {'sheet': sheet, 'delta': delta_txt})
    header = f"\U0001FA9E Self pass — final look, scope '{scope}'"
    return charter_render(scope, 'self_verify', header, {'sheet': sheet})


def _ensure_toolset_and_chat():
    from core.toolsets import toolset_exists, save_toolset, get_toolset_functions
    for name, fns in ((SORT_TOOLSET, SORT_TOOLSET_FUNCTIONS),
                      (DATES_TOOLSET, DATES_TOOLSET_FUNCTIONS),
                      (LINK_TOOLSET, LINK_TOOLSET_FUNCTIONS),
                      (DEDUP_TOOLSET, DEDUP_TOOLSET_FUNCTIONS),
                      (SELF_TOOLSET, SELF_TOOLSET_FUNCTIONS)):
        if not toolset_exists(name):
            save_toolset(name, fns)
            logger.info(f"[LIBRARIAN] Created toolset '{name}'")
        elif set(get_toolset_functions(name)) != set(fns):
            # System-owned toolsets: when new verbs ship, the saved copy follows.
            save_toolset(name, fns)
            logger.info(f"[LIBRARIAN] Toolset '{name}' updated to current verbs")
    # The chat itself is created by the executor's foreground mode on first
    # run; patch its settings so manual visits also carry the verbs.
    try:
        sm = _session_manager()
        if any(c["name"] == LIBRARIAN_CHAT for c in sm.list_chat_files()):
            sm.set_named_chat_settings(
                LIBRARIAN_CHAT, {'toolset': SORT_TOOLSET})
    except Exception as e:
        logger.debug(f"[LIBRARIAN] Chat settings patch skipped: {e}")


def _session_manager():
    from core.api_fastapi import get_system
    return get_system().llm_chat.session_manager


def _persona_for_chat():
    try:
        cc = _session_manager().read_chat_settings(LIBRARIAN_CHAT) or {}
        return cc.get('persona') or cc.get('prompt') or 'sapphire'
    except Exception:
        return 'sapphire'


def _task(message, scope, toolset=SORT_TOOLSET, name='Librarian pass'):
    with _state_lock:
        chat = _state.get('chat') or LIBRARIAN_CHAT
    # RESIDENCY (2026-07-19): the scope's own prompt/provider/model tend its
    # mind — before this, one global persona tended every scope (Sapphire
    # reading Anita's memories as her own). Fallback chain keeps single-
    # resident installs unchanged: scope prompt → librarian chat persona →
    # 'sapphire'; provider → auto. The brain is a PAIR from the Resident
    # strip (the store keeps it coherent — a model never rides auto).
    try:
        res = _pt().scope_resident(scope)
    except Exception:
        res = {}
    return {
        'name': f'{name} ({scope})',
        'source': 'mindpalace-librarian',
        'chat_target': chat,
        # Non-memory scopes are DELIBERATELY off for librarian runs.
        # Declaring them explicitly (None = disabled) instead of omitting
        # them silences the executor's missing-scope-keys warning — which
        # fired ~200×/night on drains, burying the accidental-omission
        # class it exists to catch (scout, 2026-07-20).
        **{k: None for k in ('bitcoin_scope', 'discord_scope', 'email_scope',
                             'github_scope', 'gcal_scope', 'telegram_scope',
                             'twilio_scope', 'wordpress_scope')},
        'prompt': res.get('prompt') or _persona_for_chat(),
        'model': res.get('model') or '',
        'toolset': toolset,
        'provider': res.get('provider') or 'auto',
        'initial_message': message,
        'tts_enabled': False,
        # The once-per-session snapshot keeps the system prompt byte-stable
        # across the night — identity whispers (system prompt), work shouts
        # (message body). Krem's ruling 2026-07-19. Since 2026-11-01 the time
        # rides the ghost row before each message on this lane, never the
        # prompt, so 'date' here means the same as True (kept for the record).
        'inject_datetime': 'date',
        'system_append': _session_snapshot(chat, scope) or None,
        'context_limit': _context_limit(),
        # Default MAX_TOOL_ITERATIONS (7) vs 10 items/message: a model that
        # calls one verb per round exhausts mid-sort and the tail requeues —
        # correct but half the throughput. Room for one verb per item + spare.
        'max_tool_rounds': 16,
        'memory_scope': scope,
        # All other scope keys deliberately unset → force-None → disabled.
    }


DISABLED_MSG = ("The librarian is off (its default). "
                "Enable it under Mind → Settings → Librarian.")


def _enabled():
    """Master toggle (`librarian_enabled`, default off; beta since 2026-11-02). Every pass —
    Admin cards, the run_librarian tool, the nightly round — funnels through
    start()/run_blocking(), so this is the one gate. Fails toward OFF
    (silent-default invariant)."""
    try:
        from core.plugin_loader import plugin_loader
        return bool(plugin_loader.get_plugin_settings('mindpalace')
                    .get('librarian_enabled'))
    except Exception:
        return False


def _claim(scope, what, kind='sort', chat=None, batch=None):
    """Take the one-groundskeeper slot. Returns (message, ok). `batch`
    arms the test-run override for this run (cap-free, small batch)."""
    with _state_lock:
        if _state['running'] or _state.get('drain'):
            return (f"A pass is already running (scope '{_state['scope']}') — "
                    f"one groundskeeper at a time."), False
        _state.update(running=True, scope=scope, what=what, kind=kind,
                      started=_now(), messages_done=0, messages_total=0,
                      last_message=None, chat=chat, batch_override=batch)
    # Notification center (Krem's ruling 2026-10-30, fewer rows): a RUN
    # (nightly round, drain) owns ONE row per scope — run_begin opens it,
    # each pass's _finish moves its text, run_end closes it with the
    # after-action line (the per-verb notes stay in the ledger). Only a
    # pass with no run open — a manual ▶ Run now — gets a row of its own.
    with _runs_lock:
        run_open = scope in _runs
    if not run_open:
        try:
            from core import notify as _notify
            nid = _notify.begin(f"Librarian: {_PASS_LABELS.get(kind, kind)} on '{scope}'",
                                source='mindpalace', key=f"librarian:{scope}:{kind}",
                                go={'view': 'self'}, owner=acting.person())
            with _state_lock:
                _state['nid'] = nid
        except Exception as e:
            logger.debug(f"[LIBRARIAN] notification row not opened: {e}")
    _ensure_session_chat(chat)
    return '', True


def _ensure_session_chat(chat):
    """Create + source-stamp the session chat up front (every pass funnels
    through _claim, so this is the one gate). mode='librarian' rides the
    same channel game chats use: the sidebar picker hides any non-chat
    mode, Chat Manager tabs it, core stays agnostic. The executor's
    chat_target path finds the chat already existing and reuses it.
    Best-effort — a stamp failure never blocks a pass."""
    if not chat:
        return
    try:
        sm = _session_manager()
        if not any(c["name"] == chat for c in sm.list_chat_files()):
            sm.create_chat(chat)
        sm.set_named_chat_settings(chat, {'mode': 'librarian'})
    except Exception as e:
        logger.debug(f"[LIBRARIAN] session chat stamp skipped: {e}")


def _normalize_kind(kind):
    return _KIND_ALIASES.get(kind, kind)


def scope_pass_enabled(kind, scope):
    """Per-scope opt-in (Self page Resident pills) — DEFAULT OFF: a scope
    is never tended until someone flips its pills. Gated on top by the
    global master and the Admin card's global pass gate."""
    if _normalize_kind(kind) in RETIRED_KINDS:
        return False                    # a scope's old "Dates" pill is ignored
    try:
        return bool(_pt().scope_resident(scope).get('passes', {}).get(kind))
    except Exception:
        return False


def start(scope, what='all', kind='sort', chat=None, batch=None):
    """Kick a pass in a background thread. Returns (message, ok).
    kind: one of PASS_KINDS; the legacy names 'temporal'/'review' resolve.
    chat: session chat override (nightly shares one across its passes);
    None mints per-session. batch: gear-modal test run — small batch,
    no daily-cap spend (clamped 1-50)."""
    if not _enabled():
        return DISABLED_MSG, False
    scope = (scope or '').strip()
    if not scope:
        return "Librarian needs a scope.", False
    kind = _normalize_kind(kind)
    if kind in RETIRED_KINDS:
        return RETIRED_MSG, False
    if kind not in PASS_KINDS:
        return f"Unknown pass kind '{kind}'.", False
    what = 'self' if what == 'self' else 'all'
    try:
        batch = max(1, min(int(batch), 50)) if batch else None
    except (TypeError, ValueError):
        batch = None
    msg, ok = _claim(scope, what, kind, chat=chat or mint_session_chat(scope),
                     batch=batch)
    if not ok:
        return msg, False
    try:
        t = acting.spawn(target=_worker, args=(scope, what, kind),
                             name='mindpalace-librarian', daemon=True)
        t.start()
    except Exception as e:
        # Thread spawn failed AFTER the claim — roll the latch back or the
        # librarian is wedged until restart (scout find, 2026-07-19).
        with _state_lock:
            _state['running'] = False
        logger.error(f"[LIBRARIAN] worker spawn failed, latch released: {e}")
        return f"Could not start the pass (thread spawn failed: {e}).", False
    label = _PASS_LABELS[kind] + (f' ({what})' if kind == 'sort' else '')
    return f"{label} started for scope '{scope}'.", True


def run_blocking(scope, what='all', kind='sort', chat=None):
    """Run a pass synchronously (the nightly scheduler path — it tends scopes
    one after another). Same one-groundskeeper claim as start(); returns
    (message, ok) after the pass completes. _worker never raises — failures
    land in the state message."""
    if not _enabled():
        return DISABLED_MSG, False
    scope = (scope or '').strip()
    if not scope:
        return "Librarian needs a scope.", False
    kind = _normalize_kind(kind)
    if kind in RETIRED_KINDS:
        return RETIRED_MSG, False
    if kind not in PASS_KINDS:
        return f"Unknown pass kind '{kind}'.", False
    what = 'self' if what == 'self' else 'all'
    msg, ok = _claim(scope, what, kind, chat=chat or mint_session_chat(scope))
    if not ok:
        return msg, False
    _worker(scope, what, kind)
    with _state_lock:
        return _state['last_message'] or 'Pass finished.', True


def _finish(message, error=False):
    with _state_lock:
        # batch_override dies with the run — a stale one would shrink a
        # later drain's batches to test size (_drain_loop re-arms state
        # WITHOUT _claim, so this is the only reliable clear point).
        _state.update(running=False, last_message=message,
                      batch_override=None)
        nid, kind, scope = _state.pop('nid', None), _state.get('kind'), _state.get('scope')
    (logger.error if error else logger.info)(f"[LIBRARIAN] {message}")
    # a pass that reports its own failure in words ("...failed for 'x':
    # the model produced no verbs") ends the row failed too
    bad = bool(error) or any(w in (message or '').lower() for w in ('failed', 'crashed'))
    label = _PASS_LABELS.get(kind, kind or 'pass')
    with _runs_lock:
        run_nid = (_runs.get(scope) or {}).get('nid')
    try:
        from core import notify as _notify
        if nid:
            _notify.finish(nid, failed=bad, body=message,
                           title=f"Librarian: {label} {'failed' if bad else 'done'} on '{scope}'")
        elif run_nid:
            _notify.tick(run_nid, text=f"{label}: {message}")
    except Exception as e:
        logger.debug(f"[LIBRARIAN] notification row not closed: {e}")


def _queue_depth(scope, kind):
    """How many items this pass would still process — reuses the pass's OWN
    selector so the count can never drift from what a real run pulls. Self
    isn't a queue (one sheet), so 0."""
    kind = _normalize_kind(kind)
    if kind == 'self':
        return 0
    scope = (scope or '').strip()
    if not scope:
        return 0
    pt = _pt()
    BIG = 10 ** 9
    try:
        with pt._get_connection() as conn:
            cur = conn.cursor()
            if kind == 'dates':
                return len(build_temporal_batch(cur, scope, BIG))
            if kind == 'link':
                return len(build_link_batch(cur, scope, BIG))
            if kind == 'dedup':
                return len(build_dedup_batch(cur, scope, BIG))
            return len(build_batch(cur, scope, 'all', BIG))
    except Exception as e:
        logger.warning(f"[LIBRARIAN] queue depth ({kind}/{scope}) failed: {e}")
        return 0


def drain(scope, kind='sort', what='all'):
    """Run ALL — empty a pass kind's whole queue in back-to-back batches,
    each in its OWN fresh chat (flat context, no balloon). Bypasses the daily
    cap (an explicit human 'Run ALL' IS the authorization) and doesn't spend
    the daily counter. One groundskeeper: refuses if any pass/drain is live.
    Runs in a background thread; poll get_status().current.drain for progress."""
    global _drain_stop
    if not _enabled():
        return DISABLED_MSG, False
    scope = (scope or '').strip()
    if not scope:
        return "Librarian needs a scope.", False
    kind = _normalize_kind(kind)
    if kind == 'self':
        return "Run ALL isn't available for the self pass (it's one sheet).", False
    if kind in RETIRED_KINDS:
        return RETIRED_MSG, False
    if kind not in PASS_KINDS:
        return f"Unknown pass kind '{kind}'.", False
    what = 'self' if what == 'self' else 'all'
    # Depth scan OUTSIDE the lock (fixer-scout, 2026-07-19): it's a full
    # candidate-table scan with a 10s busy-timeout — under _state_lock it
    # froze status polls and claims for the duration. Slight staleness in
    # the displayed 'remaining' is cosmetic; the claim check stays locked.
    depth = _queue_depth(scope, kind)
    with _state_lock:
        if _state['running'] or _state.get('drain'):
            return ("A pass is already running — one groundskeeper at a "
                    "time."), False
        _state.update(running=True, scope=scope, what=what, kind=kind,
                      started=_now(), last_message=None,
                      drain={'kind': kind, 'batch': 0, 'handled': 0,
                             'remaining': depth,
                             'stopping': False})
    _drain_stop = False
    try:
        acting.spawn(target=_drain_loop, args=(scope, what, kind),
                         name='mindpalace-drain', daemon=True).start()
    except Exception as e:
        # Spawn failed after arming the drain slot — roll back or every
        # future pass refuses "one groundskeeper" until restart.
        with _state_lock:
            _state['drain'] = None
            _state['running'] = False
        logger.error(f"[LIBRARIAN] drain spawn failed, state released: {e}")
        return f"Could not start the drain (thread spawn failed: {e}).", False
    return f"Draining the {kind} queue for '{scope}'…", True


def drain_stop():
    """Ask a running drain to stop after its current batch (finished batches
    stay done). Returns (message, was_running)."""
    global _drain_stop
    with _state_lock:
        active = bool(_state.get('drain'))
        if active:
            _state['drain']['stopping'] = True
    _drain_stop = True
    return (("Stopping after the current batch…" if active
             else "No drain is running."), active)


def _drain_loop(scope, what, kind):
    global _drain_active, _drain_stop
    _detach_origin()
    _drain_active = True
    total = batches = 0
    stopped = capped = False
    token = run_begin(scope, f'Run ALL ({kind})')
    _lt().night_capped(scope)   # clear a stale flag
    try:
        # Rolling chats (Krem, 2026-07-19): group N batches into one chat
        # before resetting — judgment passes (sort) calibrate better with
        # accumulated context; 1 = the classic fresh-chat-every-batch.
        per_chat = _settings()['drain_chat_batches']
        chat_base = None
        for i in range(_DRAIN_MAX_BATCHES):
            if _drain_stop:
                stopped = True
                break
            before = _queue_depth(scope, kind)
            if before <= 0:
                break
            if i % per_chat == 0:
                chat_base = mint_session_chat(scope)
            with _state_lock:
                # Re-arm: the previous batch's _finish cleared running. No
                # external pass can slip in — _drain_active blocks _claim.
                _state['running'] = True
                _state['chat'] = f"{chat_base}-c{i // per_chat + 1}"
                _state['kind'] = kind
                _state['batch_override'] = None
                _state['drain'] = {'kind': kind, 'batch': i + 1,
                                   'handled': total, 'remaining': before,
                                   'stopping': _drain_stop}
            _worker(scope, what, kind)      # one batch; its _finish clears running
            after = _queue_depth(scope, kind)
            batches += 1
            total += max(0, before - after)
            run_tick(scope, done=total, total=total + after,
                     text=f"batch {batches}: {total} handled, {after} left")
            if _lt().night_capped(scope):
                # Tonight's retirement cap refused this batch: every later
                # batch would be refused the same way and file its rows
                # as reviewed anyway. Stop here and say so.
                capped = True
                break
            if after >= before:
                # No forward progress — a degraded/failed batch, or a queue
                # that can't shrink further. Stop rather than spin forever.
                break
    except Exception as e:
        logger.error(f"[LIBRARIAN] drain crashed: {e}", exc_info=True)
    finally:
        _drain_active = False
        _drain_stop = False
        # ORDER MATTERS (scout find, 2026-07-19): compute the depth and call
        # _finish BEFORE clearing the drain slot. The old order cleared the
        # slot first (claims became possible), then ran a slow depth scan,
        # then _finish unconditionally set running=False — clobbering any
        # pass that legitimately claimed during the scan window and letting
        # two workers share _open_pass.
        left = _queue_depth(scope, kind)
        if capped:
            run_tick(scope, text=f"night cap reached — {left} left for another night")
        run_end(scope, left=left, token=token)
        verb = 'stopped' if stopped else ('ended at tonight\'s retirement cap'
                                          if capped else 'complete')
        _finish(f"Drain {verb} for '{scope}' ({kind}): {total} handled across "
                f"{batches} batch(es), {left} left in the queue."
                + (" A human raises librarian_retire_per_night in Admin."
                   if capped else ""))
        with _state_lock:
            _state['drain'] = None


def _run_messages(scope, groups, cfg, toolset, name, present, verbs_required=True):
    """Present the grouped batch message by message through the continuity
    executor. present(group, part, total) → message text.

    Returns one bool per group: did that message actually complete?
    "LLM failed" and "LLM declined to act" are different events — errors
    AND degraded runs (tool exhaustion, empty reply, context overflow)
    count as failure, so callers can gate drain stamps and bookkeeping
    on messages that really ran (scout sweep 2026-07-19). And a message
    the model answered WITHOUT reaching for a single pass verb is not
    complete either (2026-10-07): a tool-incapable model's prose read as a
    clean success, and dedup filed every cluster it was shown as 'ruled
    distinct'. The self pass opts out — a sheet that reads true needs no
    call — every queue pass requires a verb attempt per message."""
    _ensure_toolset_and_chat()
    from core.api_fastapi import get_system
    executor = get_system().continuity_scheduler.executor
    lt = _lt()
    with _state_lock:
        _state['messages_total'] = len(groups)
    oks = []
    for i, group in enumerate(groups):
        msg = present(group, i + 1, len(groups))
        before = lt.pass_attempts()
        result = executor.run(_task(msg, scope, toolset=toolset, name=name))
        ok = (bool(result.get('success', True)) and not result.get('errors')
              and not result.get('degraded'))
        if not ok:
            logger.warning(f"[LIBRARIAN] {name} message {i + 1} degraded: "
                           f"{result.get('errors') or result.get('degraded')}")
        elif verbs_required and lt.pass_attempts() == before:
            ok = False
            logger.warning(f"[LIBRARIAN] {name} message {i + 1}: the model "
                           f"replied but called no pass verb — not counted "
                           f"as done; its items requeue.")
        oks.append(ok)
        with _state_lock:
            _state['messages_done'] = i + 1
    return oks


# ─── Run grouping (2026-07-24, Krem's ledger-spam find) ─────────────────────
# A drain or nightly round used to leave one TOP-LEVEL pass row per batch —
# a 400-item Run ALL was ~21 lines of her ledger saying the same thing.
# Now the orchestrators open a RUN row first; batch pass rows land as its
# children (items as grandchildren), stats aggregate in memory, and run_end
# appends ONE 'report' child with the after-action summary. Readers overlay
# the newest report onto the run line — append-only holds, and a crashed
# run honestly still says "running…" with a stale timestamp. Single manual
# passes stay unwrapped (one batch, one line — never was spam).

_runs = {}          # scope -> {'id', 'label', 'batches', 'presented',
_runs_lock = threading.Lock()   # 'handled', 'verbs', 'extra'}

_RUN_VERBS = {'promoted': 'promoted', 'retired': 'retired', 'split': 'split',
              'merged': 'merged', 'distinct': 'kept apart', 'linked': 'linked',
              'dated': 'dated', 'edited': 'edited', 'saved': 'saved'}


def run_begin(scope, label):
    """Open a run row for this scope; subsequent _write_ledger batch rows
    nest under it. No-ops (keeps the outer run) if one is already open."""
    from plugins.mindpalace.tools import ledger as lg
    with _runs_lock:
        if scope in _runs:
            return None
    rid = lg.record(scope, 'librarian', 'pass', target='run',
                    summary=f'{label} — running…')
    if rid is None:
        return None   # ledger down: batches fall back to top-level rows
    nid = None
    try:
        from core import notify as _notify
        nid = _notify.begin(f"Librarian: {label} on '{scope}'", source='mindpalace',
                            key=f"librarian-run:{scope}", go={'view': 'self'}, owner=acting.person())
    except Exception as e:
        logger.debug(f"[LIBRARIAN] run row not opened: {e}")
    with _runs_lock:
        _runs[scope] = {'id': rid, 'nid': nid, 'label': label, 'batches': 0,
                        'presented': 0, 'handled': 0, 'verbs': {}, 'extra': {}}
    return rid


def run_open(scope):
    with _runs_lock:
        return scope in _runs


def run_tick(scope, done=None, total=None, text=None):
    """Move the run's notification row (a drain's batch count, a pass line)."""
    with _runs_lock:
        nid = (_runs.get(scope) or {}).get('nid')
    if not nid:
        return
    try:
        from core import notify as _notify
        _notify.tick(nid, done=done, total=total, text=text)
    except Exception as e:
        logger.debug(f"[LIBRARIAN] run row not moved: {e}")


def _run_note(scope, **counts):
    """Fold extra counters into the run report (dedup 'scanned', link
    'connections') — things batch verbs don't carry."""
    with _runs_lock:
        ctx = _runs.get(scope)
        if ctx:
            for k, n in counts.items():
                ctx['extra'][k] = ctx['extra'].get(k, 0) + int(n or 0)


def run_end(scope, left=None, token=None):
    """Close the run: append ONE 'report' child carrying the after-action
    summary. Readers overlay it onto the run line. `token` is what
    run_begin returned — only the opener closes its own run (a nightly
    that started during a drain used to close the DRAIN's row mid-drain,
    2026-10-31); None closes nothing."""
    from plugins.mindpalace.tools import ledger as lg
    with _runs_lock:
        ctx = _runs.get(scope)
        if not ctx or token is None or ctx['id'] != token:
            return
        _runs.pop(scope, None)
    if ctx['batches'] == 0 and not ctx['extra']:
        summary = f"{ctx['label']}: nothing to do"
    else:
        bits = [f"{n} {_RUN_VERBS.get(a, a)}"
                for a, n in sorted(ctx['verbs'].items()) if n]
        bits += [f"{n} {k}" for k, n in sorted(ctx['extra'].items()) if n]
        summary = (f"{ctx['label']}: {ctx['batches']} batch(es), "
                   f"{ctx['handled']}/{ctx['presented']} handled"
                   + (f" — {', '.join(bits)}" if bits else ''))
    if left:
        summary += f" ({left} still queued)"
    lg.record(scope, 'librarian', 'report', parent_id=ctx['id'],
              target=ctx['id'], summary=summary, private=False,   # counts; the target is a ledger id
              detail={'batches': ctx['batches'], 'presented': ctx['presented'],
                      'handled': ctx['handled'], 'verbs': ctx['verbs'],
                      **ctx['extra']})
    if ctx.get('nid'):
        try:
            from core import notify as _notify
            _notify.finish(ctx['nid'], body=summary,
                           title=f"Librarian: {ctx['label']} done on '{scope}'")
        except Exception as e:
            logger.debug(f"[LIBRARIAN] run row not closed: {e}")


def _write_ledger(cur, scope, stats, summary, kind):
    """Ledger v1: the whole pass lands as ONE parent 'pass' row with each
    verb as a child under it — one line in her sheet tail and the unread
    view, browsable children on the Self page. Inside a run (drain/nightly)
    the pass row nests under the run row instead, and its stats fold into
    the run report."""
    from plugins.mindpalace.tools import ledger as lg
    run_id = None
    with _runs_lock:
        ctx = _runs.get(scope)
        if ctx:
            run_id = ctx['id']
            ctx['batches'] += 1
            ctx['presented'] += stats.get('presented') or 0
            ctx['handled'] += stats.get('handled') or 0
            for c in stats.get('ledger') or []:
                ctx['verbs'][c['action']] = ctx['verbs'].get(c['action'], 0) + 1
    parent = lg.record(scope, 'librarian', 'pass', summary=summary,
                       parent_id=run_id,
                       detail={'presented': stats['presented'],
                               'handled': stats['handled'], 'kind': kind},
                       cursor=cur)
    for c in stats.get('ledger') or []:
        lg.record(scope, 'librarian', c['action'], layer=c.get('layer'),
                  target=c.get('target'), summary=c['summary'],
                  detail=c.get('detail'), parent_id=parent, cursor=cur)


def _stamp_meta_at(ids, key):
    """Set meta.<key> = now on the given chunks — the mechanical drain stamp
    (dedup_at). Returns how many rows were stamped."""
    pt = _pt()
    ids = [int(i) for i in ids]
    if not ids:
        return 0
    n = 0
    with pt._get_connection() as conn:
        cur = conn.cursor()
        now = pt._now()
        for cid in ids:
            row = cur.execute('SELECT meta FROM chunks WHERE id = ?',
                              (cid,)).fetchone()
            if not row:
                continue
            try:
                meta = json.loads(row[0]) if row[0] else {}
            except Exception:
                meta = {}
            meta[key] = now
            cur.execute('UPDATE chunks SET meta = ? WHERE id = ?',
                        (json.dumps(meta, ensure_ascii=False), cid))
            n += 1
        conn.commit()
    return n


def _ledger_count(stats, action):
    return sum(1 for c in stats.get('ledger') or [] if c['action'] == action)


# ─── Workers (one per pass kind) ─────────────────────────────────────────────

def _detach_origin():
    """A pass is the librarian's action, not the Admin tab's: clear the
    request origin so every tab (the one that clicked Run included) repaints
    on the pass's mind_changed events. Threads don't inherit contextvars on
    stock CPython, but free-threaded 3.14 builds do (D4-B2, 2026-09-08)."""
    try:
        from core.request_context import session_origin
        session_origin.set(None)
    except Exception:
        pass


def _worker(scope, what, kind='sort'):
    """Dispatch — and the latch's LAST line of defense: anything that
    raises outside a worker's own try (a failed lazy import, a reload
    mid-run) must still release the one-groundskeeper slot, or every
    future pass refuses until process restart."""
    _detach_origin()
    try:
        if kind == 'dates':
            return _worker_dates(scope)
        if kind == 'link':
            return _worker_link(scope)
        if kind == 'dedup':
            return _worker_dedup(scope)
        if kind == 'self':
            return _worker_self(scope)
        return _worker_sort(scope, what)
    except Exception as e:
        logger.error(f"[LIBRARIAN] {kind} worker crashed outside its "
                     f"guard: {e}", exc_info=True)
    finally:
        with _state_lock:
            stuck = _state['running']
        if stuck:
            _finish(f"{_PASS_LABELS.get(kind, kind)} crashed — slot "
                    f"released, nothing recorded.", error=True)


def _worker_self(scope):
    """The self pass: two messages in one session — tend (live sheet +
    charter, update_self only) then verify (updated sheet back for a final
    look). No blast shield ids: update_self is inherently sheet-scoped and
    carries its own code guards (wake-tools refused, duplicates fold,
    identity keeps its importance pin). Audit rides the sheet's own version
    trail — every edit archives."""
    pt, lt = _pt(), _lt()
    try:
        cfg = _cfg_for_run()
        with pt._get_connection() as conn:
            cur = conn.cursor()
            ok, why = _check_caps(cur, scope, cfg, kind='self')
            if not ok:
                conn.commit()
                _finish(why)
                return
            conn.commit()
        with pt._get_connection() as conn:
            n_rows = conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE scope = ? AND private_key IS NULL",
                (scope,)).fetchone()[0]
        if n_rows == 0:
            # Nothing to write a self from: the first-tending charter told
            # an empty scope "your memories are already here" and the model
            # invented an identity (2026-10-31).
            _finish(f"Self pass skipped for '{scope}': no memories yet — "
                    f"nothing to write a sheet from.")
            return
        started = _now()
        lt.open_pass(scope, [], kind='self')
        try:
            oks = _run_messages(scope, ['tend', 'verify'], cfg, SELF_TOOLSET,
                                'Self pass',
                                lambda g, p, t: _present_self(g, scope, p, t),
                                verbs_required=False)
        finally:
            stats = lt.close_pass()

        if not any(oks):
            _finish(f"Self pass failed for '{scope}': the model produced no "
                    f"usable response. Nothing recorded.", error=True)
            return

        with pt._get_connection() as conn:
            cur = conn.cursor()
            # The edits themselves ledger through write_section (actor='ai',
            # per-section line diffs); count them into the pass summary so
            # the pass parent tells the night's story at a glance.
            try:
                edits = cur.execute(
                    "SELECT COUNT(*) FROM ledger WHERE scope = ? "
                    "AND layer = 'self' AND ts >= ?", (scope, started)
                ).fetchone()[0]
            except Exception:
                edits = 0
            try:
                _write_ledger(cur, scope, stats,
                              (f"self pass: {edits} section"
                               f"{'s' if edits != 1 else ''} updated, "
                               f"verified"), 'self')
            except Exception as e:
                logger.warning(f"[LIBRARIAN] Self-pass ledger row skipped: {e}")
            _record_pass(cur, scope, 'self', stats)
            conn.commit()
        try:
            pt._publish_mind('self', scope, 'update')
        except Exception:
            pass
        _finish(f"Self pass complete for '{scope}' — tended and verified.")
    except Exception as e:
        try:
            lt.close_pass()
        except Exception:
            pass
        _finish(f"Self pass failed: {e}", error=True)


def _worker_sort(scope, what):
    """The review charter: mark / atomize / promote / prune. Duplicate
    folding and entity linking moved to their own passes (2026-07-16)."""
    pt, lt = _pt(), _lt()
    try:
        cfg = _cfg_for_run()
        with pt._get_connection() as conn:
            cur = conn.cursor()
            ok, why = _check_caps(cur, scope, cfg, kind='sort')
            if not ok:
                conn.commit()
                _finish(why)
                return
            batch = build_batch(cur, scope, what, cfg['batch'])
            dirty = _dirty_entities(cur, scope)
            conn.commit()
        if not batch:
            _finish(f"Nothing to review in '{scope}' — the shelf is tidy.")
            return

        groups = [batch[i:i + cfg['per_msg']]
                  for i in range(0, len(batch), cfg['per_msg'])]
        lt.open_pass(scope, [b[0] for b in batch], kind='sort')
        try:
            oks = _run_messages(scope, groups, cfg, SORT_TOOLSET, 'Sort pass',
                                lambda g, p, t: _present_sort(
                                    g, scope, dirty if p == 1 else [], p, t))
        finally:
            stats = lt.close_pass()

        if not stats['handled']:
            # ZERO verbs fired — whether the messages "failed" or came back
            # as clean verb-less prose (weak local models do this). Either
            # way nothing carries librarian_at, so the identical oldest-first
            # batch would re-present on every pass; spending a cap on it
            # burns 3 passes/day forever with the queue frozen (scout find,
            # 2026-07-19). No cap spent, no ledger — the batch requeues.
            _finish(f"Sort pass failed for '{scope}': no verbs recorded "
                    f"across {len(groups)} message(s). Nothing recorded — "
                    f"the batch requeues.", error=True)
            return

        with pt._get_connection() as conn:
            cur = conn.cursor()
            _ensure_state_table(cur)
            try:
                names = {'promoted': 'promoted', 'retired': 'retired',
                         'split': 'split'}
                bits = [f"{_ledger_count(stats, a)} {label}"
                        for a, label in names.items() if _ledger_count(stats, a)]
                summary = (f"sort pass: {stats['presented']} reviewed — "
                           + (", ".join(bits) + ", rest kept" if bits
                              else "all kept as-is"))
                _write_ledger(cur, scope, stats, summary, 'sort')
            except Exception as e:
                logger.warning(f"[LIBRARIAN] Ledger pass rows skipped: {e}")
            # Mention counters are "since last sort pass" — reset.
            cur.execute('UPDATE entities SET mentions = 0 WHERE scope = ?',
                        (scope,))
            _record_pass(cur, scope, 'sort', stats)
            conn.commit()
        try:
            pt._publish_mind('events', scope, 'update')
        except Exception:
            pass
        _finish(f"Sort pass complete for '{scope}': {stats['handled']}/"
                f"{stats['presented']} handled across {len(groups)} message(s).")
    except Exception as e:
        try:
            lt.close_pass()
        except Exception:
            pass
        _finish(f"Sort pass failed: {e}", error=True)


def _worker_dates(scope):
    """The dates slice: date-candidate batch (newest first), single-verb
    toolset, one bulk set_event_dates call per message. Dating is annotation,
    not review — no duplicate scan, no dirty-entity report, no
    mention-counter reset, and it never spends another pass's daily cap."""
    pt, lt = _pt(), _lt()
    try:
        cfg = _cfg_for_run()
        with pt._get_connection() as conn:
            cur = conn.cursor()
            ok, why = _check_caps(cur, scope, cfg, kind='dates')
            if not ok:
                conn.commit()
                _finish(why)
                return
            batch = build_temporal_batch(cur, scope, cfg['batch'])
            conn.commit()
        if not batch:
            _finish(f"No date candidates in '{scope}' — the calendar is current.")
            return

        groups = [batch[i:i + cfg['per_msg']]
                  for i in range(0, len(batch), cfg['per_msg'])]
        lt.open_pass(scope, [b[0] for b in batch], kind='dates')
        try:
            oks = _run_messages(scope, groups, cfg, DATES_TOOLSET,
                                'Dates pass',
                                lambda g, p, t: _present_dates(g, scope, p, t))
        finally:
            stats = lt.close_pass()

        if not any(oks) and not stats['handled']:
            _finish(f"Dates pass failed for '{scope}': the model produced no "
                    f"usable response ({len(groups)} message(s) degraded). "
                    f"Nothing recorded — the batch requeues.", error=True)
            return

        with pt._get_connection() as conn:
            cur = conn.cursor()
            try:
                _write_ledger(cur, scope, stats,
                              (f"dates pass: {stats['handled']}/"
                               f"{stats['presented']} memories dated"), 'dates')
            except Exception as e:
                logger.warning(f"[LIBRARIAN] Dates ledger row skipped: {e}")
            _record_pass(cur, scope, 'dates', stats)
            conn.commit()
        try:
            pt._publish_mind('events', scope, 'update')
        except Exception:
            pass
        _finish(f"Dates pass complete for '{scope}': {stats['handled']}/"
                f"{stats['presented']} dated across {len(groups)} message(s).")
    except Exception as e:
        try:
            lt.close_pass()
        except Exception:
            pass
        _finish(f"Dates pass failed: {e}", error=True)


def _worker_link(scope):
    """The link slice: unmatched-name batch + entity roster, single-verb
    toolset, one bulk set_links call per message. The verdict drains the
    queue (link_at) — connected or ruled connection-free, both are filed."""
    pt, lt = _pt(), _lt()
    try:
        cfg = _cfg_for_run()
        with pt._get_connection() as conn:
            cur = conn.cursor()
            ok, why = _check_caps(cur, scope, cfg, kind='link')
            if not ok:
                conn.commit()
                _finish(why)
                return
            batch = build_link_batch(cur, scope, cfg['batch'])
            roster = [r[0] for r in cur.execute(
                "SELECT name FROM entities WHERE scope IN (?, 'global')"
                f"{_wr_gate(scope)} ORDER BY name", (scope,)).fetchall()]
            conn.commit()
        if not batch:
            _finish(f"No unlinked name-candidates in '{scope}' — "
                    f"connections are current.")
            return
        if not roster:
            _finish(f"No entities exist in '{scope}' yet — nothing to link to.")
            return

        groups = [batch[i:i + cfg['per_msg']]
                  for i in range(0, len(batch), cfg['per_msg'])]
        lt.open_pass(scope, [b[0] for b in batch], kind='link')
        try:
            oks = _run_messages(scope, groups, cfg, LINK_TOOLSET, 'Link pass',
                                lambda g, p, t: _present_link(g, scope,
                                                              roster, p, t))
        finally:
            stats = lt.close_pass()

        if not any(oks) and not stats['handled']:
            _finish(f"Link pass failed for '{scope}': the model produced no "
                    f"usable response ({len(groups)} message(s) degraded). "
                    f"Nothing recorded — the batch requeues.", error=True)
            return

        linked = _ledger_count(stats, 'linked')
        with pt._get_connection() as conn:
            cur = conn.cursor()
            try:
                _write_ledger(cur, scope, stats,
                              (f"link pass: {stats['handled']}/"
                               f"{stats['presented']} memories handled — "
                               f"{linked} connection{'s' if linked != 1 else ''}"),
                              'link')
            except Exception as e:
                logger.warning(f"[LIBRARIAN] Link ledger row skipped: {e}")
            _record_pass(cur, scope, 'link', stats)
            conn.commit()
        try:
            pt._publish_mind('events', scope, 'update')
        except Exception:
            pass
        _finish(f"Link pass complete for '{scope}': {stats['handled']}/"
                f"{stats['presented']} handled, {linked} new connection(s).")
    except Exception as e:
        try:
            lt.close_pass()
        except Exception:
            pass
        _finish(f"Link pass failed: {e}", error=True)


def _worker_dedup(scope):
    """The dedup slice: scan unchecked chunks for measured near-duplicate
    clusters, present whole clusters, merge_memories only (the similarity
    gate refuses everything else). Drain is mechanical: everything scanned
    gets dedup_at AFTER the pass completes — an exception mid-pass leaves the
    batch unstamped for a clean retry."""
    pt, lt = _pt(), _lt()
    try:
        cfg = _cfg_for_run()
        with pt._get_connection() as conn:
            cur = conn.cursor()
            ok, why = _check_caps(cur, scope, cfg, kind='dedup')
            if not ok:
                conn.commit()
                _finish(why)
                return
            batch = build_dedup_batch(cur, scope, cfg['batch'])
            dups = find_duplicates(cur, scope, batch, lt._merge_threshold())
            partner_ids = sorted({d for hits in dups.values() for d, _ in hits}
                                 - {b[0] for b in batch})
            partners = {}
            if partner_ids:
                ph = ','.join('?' * len(partner_ids))
                partners = {r[0]: (r[1], r[2]) for r in cur.execute(
                    f'SELECT id, created, content FROM chunks '
                    f'WHERE private_key IS NULL AND id IN ({ph})',
                    partner_ids).fetchall()}
            conn.commit()
        if not batch:
            _finish(f"Nothing awaiting a duplicate check in '{scope}'.")
            return

        batch_ids = [b[0] for b in batch]
        clusters = _build_clusters(batch, dups, partners)
        if not clusters:
            # Scanned clean — stamp so the same chunks never rescan; the
            # scan still counts as a pass (visible, cap-bounded).
            _stamp_meta_at(batch_ids, 'dedup_at')
            with pt._get_connection() as conn:
                cur = conn.cursor()
                try:
                    _write_ledger(cur, scope,
                                  {'presented': 0, 'handled': 0, 'ledger': []},
                                  (f"dedup pass: {len(batch_ids)} scanned — "
                                   f"no near-duplicates"), 'dedup')
                except Exception as e:
                    logger.warning(f"[LIBRARIAN] Dedup ledger row skipped: {e}")
                _record_pass(cur, scope, 'dedup',
                             {'presented': 0, 'handled': 0,
                              'scanned': len(batch_ids)})
                conn.commit()
            _run_note(scope, scanned=len(batch_ids))
            _finish(f"Dedup pass: {len(batch_ids)} scanned in '{scope}' — "
                    f"no near-duplicates.")
            return

        # Whole clusters per message — a split group can't be judged.
        groups, current, count = [], [], 0
        for cl in clusters:
            if current and count + len(cl) > cfg['per_msg']:
                groups.append(current)
                current, count = [], 0
            current.append(cl)
            count += len(cl)
        if current:
            groups.append(current)

        presented = sorted({cid for cl in clusters for cid, _cr, _c in cl})
        lt.open_pass(scope, presented, kind='dedup')
        try:
            oks = _run_messages(scope, groups, cfg, DEDUP_TOOLSET,
                                'Dedup pass',
                                lambda g, p, t: _present_dedup(g, scope, p, t))
        finally:
            stats = lt.close_pass()

        # Drain rides the VERBS (2026-10-07): merge_memories retires the
        # originals, keep_separate stamps dedup_at — a cluster the model
        # never ruled on stays in the queue. Before this, cluster members
        # stamped whenever their message "completed", and a model that
        # answered in prose with no tool call read as 'ruled distinct'
        # (Krem's find: entries marked done under a bad model). Clean batch
        # ids (no clusters found) are mechanical facts and still stamp here.
        clustered = {cid for cl in clusters for cid, _cr, _c in cl}
        _stamp_meta_at(sorted(set(batch_ids) - clustered), 'dedup_at')
        skipped_groups = oks.count(False)

        if not any(oks) and not stats['handled']:
            _finish(f"Dedup pass failed for '{scope}': the model produced no "
                    f"usable response ({len(groups)} message(s) degraded). "
                    f"Clusters unjudged — they rescan next pass.", error=True)
            return

        merged = _ledger_count(stats, 'merged')
        with pt._get_connection() as conn:
            cur = conn.cursor()
            try:
                _write_ledger(cur, scope, stats,
                              (f"dedup pass: {len(clusters)} group(s) "
                               f"reviewed — {merged} merged"), 'dedup')
            except Exception as e:
                logger.warning(f"[LIBRARIAN] Dedup ledger row skipped: {e}")
            _record_pass(cur, scope, 'dedup', stats)
            conn.commit()
        try:
            pt._publish_mind('events', scope, 'update')
        except Exception:
            pass
        retry = (f" ({skipped_groups} message(s) degraded — their clusters "
                 f"rescan next pass)" if skipped_groups else "")
        _finish(f"Dedup pass complete for '{scope}': {merged} of "
                f"{len(clusters)} group(s) merged.{retry}")
    except Exception as e:
        try:
            lt.close_pass()
        except Exception:
            pass
        _finish(f"Dedup pass failed: {e}", error=True)


def get_status(scope=None):
    with _state_lock:
        snap = dict(_state)
    out = {'running': snap['running'], 'current': snap}
    try:
        pt = _pt()
        with pt._get_connection() as conn:
            cur = conn.cursor()
            _ensure_state_table(cur)
            if scope:
                rows = cur.execute('SELECT scope, pass, last_pass, day, '
                                   'passes_today, last_result FROM librarian_state '
                                   'WHERE scope = ?', (scope,)).fetchall()
            else:
                rows = cur.execute('SELECT scope, pass, last_pass, day, '
                                   'passes_today, last_result '
                                   'FROM librarian_state').fetchall()
            conn.commit()
        out['scopes'] = [{'scope': r[0], 'pass': r[1], 'last_pass': r[2],
                          'day': r[3], 'passes_today': r[4],
                          'last_result': json.loads(r[5]) if r[5] else None}
                         for r in rows]
    except Exception as e:
        out['scopes'] = []
        logger.debug(f"[LIBRARIAN] status read failed: {e}")
    if scope:
        # Per-pass unprocessed counts for the Admin cards — the same
        # selectors a real run pulls, so the number can never drift.
        # 5s TTL cache: the Admin poll runs every 3s during a pass, and
        # four full candidate scans per tick contend with the writer on
        # large scopes (fixer-scout, 2026-07-19).
        try:
            import time as _time
            ts, cached = _queue_cache.get(scope, (0, None))
            if cached is not None and _time.time() - ts < 5:
                out['queues'] = cached
            else:
                q = {k: _queue_depth(scope, k)
                     for k in ('link', 'dedup', 'sort')}      # the dates pass is retired: no queue to show
                _queue_cache[scope] = (_time.time(), q)
                out['queues'] = q
        except Exception as e:
            logger.debug(f"[LIBRARIAN] queue depths failed: {e}")
    return out


def preview_message(scope, kind, stage=None, limit=3):
    """Tonight's message assembled for REAL from a small live batch (the
    gear modal's preview). READ-ONLY: no claim, no stamps, no ledger, no
    cap spend. Returns {'text', 'live'} — live=False means the queue is
    empty and the charter renders with its {slots} left visible."""
    kind = _normalize_kind(kind)
    pt = _pt()
    try:
        if kind == 'self':
            if stage == 'first':
                header = f"\U0001FA9E Self pass — scope '{scope}' — FIRST TENDING"
                shelf = _render_shelf(_self_shelf_rows(scope))
                shelf_txt = ("— Your self shelf: what you yourself filed as\n"
                             "'this is about who I am'. Raw material for the "
                             "sheet —\n\n" + "\n".join(shelf)) if shelf else ""
                bio = _user_bio_text()
                bio_txt = ("— The user-bio organ. Some of YOU drifted in here "
                           "over\ntime; weave what belongs into your own "
                           "sheet —\n\n" + bio) if bio else ""
                return {'text': charter_render(scope, 'self_first', header,
                                               {'shelf': shelf_txt,
                                                'bio': bio_txt}),
                        'live': True}
            st = 'verify' if stage == 'verify' else 'tend'
            return {'text': _present_self(st, scope, 1, 1), 'live': True}
        with pt._get_connection() as conn:
            cur = conn.cursor()
            if kind == 'sort':
                batch = build_batch(cur, scope, 'all', limit)
                if batch:
                    return {'text': _present_sort(
                        batch, scope, _dirty_entities(cur, scope), 1, 1),
                        'live': True}
            elif kind == 'dates':
                batch = build_temporal_batch(cur, scope, limit)
                if batch:
                    return {'text': _present_dates(batch, scope, 1, 1),
                            'live': True}
            elif kind == 'link':
                batch = build_link_batch(cur, scope, limit)
                roster = [r[0] for r in cur.execute(
                    "SELECT name FROM entities WHERE scope IN (?, 'global')"
                    f"{_wr_gate(scope)} ORDER BY name", (scope,)).fetchall()]
                if batch:
                    return {'text': _present_link(batch, scope, roster, 1, 1),
                            'live': True}
            elif kind == 'dedup':
                batch = build_dedup_batch(cur, scope, max(limit * 8, 24))
                dups = find_duplicates(cur, scope, batch,
                                       _lt()._merge_threshold())
                partner_ids = sorted(
                    {d for hits in dups.values() for d, _ in hits}
                    - {b[0] for b in batch})
                partners = {}
                if partner_ids:
                    ph = ','.join('?' * len(partner_ids))
                    partners = {r[0]: (r[1], r[2]) for r in cur.execute(
                        'SELECT id, created, content FROM chunks '
                        'WHERE private_key IS NULL AND id IN (' + ph + ')',
                        partner_ids).fetchall()}
                clusters = _build_clusters(batch, dups, partners)[:2]
                if clusters:
                    return {'text': _present_dedup(clusters, scope, 1, 1),
                            'live': True}
    except Exception as e:
        logger.warning(f"[LIBRARIAN] preview failed for '{scope}'/{kind}: {e}")
        return {'text': f"(preview failed — the pass would refuse the same way)\n{e}",
                'live': False, 'error': str(e)}
    # Empty queue: show the charter shape itself.
    stage_key = stage and f'self_{stage}' if kind == 'self' else kind
    if stage_key not in CHARTER_STAGES:
        stage_key = STAGES_BY_KIND.get(kind, ('sort',))[0]
    label = _PASS_LABELS.get(kind, kind)
    header = f"(queue empty — charter shape) {label} — scope '{scope}'"
    return {'text': charter_render(scope, stage_key, header, {}), 'live': False}


def shutdown():
    """Unload or app exit: a running drain stops after its batch. A palace
    unloaded by the engine switch kept draining mind.db, and a re-enable
    could run a second drain beside the zombie (migration hunt 2026-11-01, D6)."""
    drain_stop()
