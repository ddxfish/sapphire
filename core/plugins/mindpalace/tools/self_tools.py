# core/plugins/mindpalace/tools/self_tools.py
# Layer 0 — the self layer (v3 memory boost, Layer 0 spec 2026-07-07).
# The template is the user_bio organ turned on HERSELF: named sections stored
# as palace chunks (layer='self') so the self-sheet lives INSIDE the graph —
# sections get embeddings, `relationships` auto-links to L2 entities via the
# shipped metadata seeder, and the sheet is the spider's natural root.
#
# Section model: ONE current chunk per (scope, section) — current = no
# meta.superseded_at. update_self REVISES-IN-PLACE (why save_memory can't be
# reused: it appends). Versioned sections (identity/values/growing) ARCHIVE
# the prior version on change instead of deleting it — the version trail IS
# the becoming-history ("anything that was REAL stays" — the librarian charter).
#
# Self chunks are per-scope with NO global overlay: her self in a scope is
# that scope's self. Dashboard is computed live from mind.db at read time
# (Fork A resolution): nothing writes it, so "she reads, never writes" is
# structural. L0 is exempt from the 512-char event cap — 2000/section.

import json
import logging
import re
import threading
import time
from datetime import datetime, timezone, timedelta
from core import acting

logger = logging.getLogger(__name__)

ENABLED = True
EMOJI = '💠'
TOOL_CATEGORY = 'memory'
GROUP = 'Mind Palace'   # Toolsets UI merges same-GROUP modules

SELF_MAX_CHARS = 2000
RELATIONSHIPS_MAX = 5
VALUES_MAX = 5
GROWING_MAX = 5

# Typed core sections. mode: hand | librarian-regen | computed. versioned →
# prior version archived on change (meta.superseded_at), never deleted.
#
# Structured sections (2026-07-11 — the Handles pattern generalized): a
# section with `fields` stores canonical TEXT content (spider/embeddings/
# entity-linking unchanged) plus meta.rows parsed from it. `sep` joins field
# values per line; parsing splits on it. Single-field lists have no sep.
# `width` drives the Self grid: wide = full row; half/third = 2-col (the
# 3-col experiment was retired same-day — max 2 columns everywhere).
# Order: wide → halves → thirds (grid packing).
SECTIONS = {
    'identity':      {'mode': 'librarian-regen', 'versioned': True, 'width': 'wide',
                      'title': 'Identity', 'hint': '2–3 sentences — who you are'},
    'values':        {'mode': 'hand', 'versioned': True, 'width': 'half',
                      'title': f'Values (top {VALUES_MAX}, at the moment)',
                      'hint': 'short concept — why, in a few words; add (important) to spider at wake',
                      'max': VALUES_MAX,
                      'sep': ' — ', 'link_fields': ['concept'],
                      'fields': [{'key': 'concept', 'label': 'Concept'},
                                 {'key': 'why', 'label': 'Why (no spider)'}]},
    'growing':       {'mode': 'hand', 'versioned': True, 'width': 'half',
                      'title': f'How I am growing (top {GROWING_MAX})',
                      'hint': 'growth — why (what you are becoming); add (important) to spider at wake',
                      'max': GROWING_MAX,
                      'sep': ' — ', 'link_fields': ['growth'],
                      'fields': [{'key': 'growth', 'label': 'Growth'},
                                 {'key': 'why', 'label': 'Why (no spider)'}]},
    'relationships': {'mode': 'hand', 'versioned': True, 'width': 'half',
                      'title': f'Relationships (top {RELATIONSHIPS_MAX})',
                      'hint': 'Name — why; add (important) to walk with you at wake',
                      'max': RELATIONSHIPS_MAX,
                      'sep': ' — ', 'link_fields': ['name'],
                      'fields': [{'key': 'name', 'label': 'Name'},
                                 {'key': 'why', 'label': 'Why they matter'}]},
    # link_fields = the field that carries the row's IDENTITY — concept for
    # values, name for relationships… and for handles it's the VALUE (the
    # entity lives in 'Company: Sapphire Blue AI LLC', not in the label).
    # The star is the uniform lever; the column is per-section spec.
    'handles':       {'mode': 'hand', 'versioned': True, 'width': 'half',
                      'title': 'Handles',
                      'hint': 'key: value — urls, socials, numbers; add (important) to spider at wake',
                      'max': 20,
                      'sep': ': ', 'link_fields': ['value'],
                      'fields': [{'key': 'key', 'label': 'Key'},
                                 {'key': 'value', 'label': 'Value'}]},
    'terms':         {'mode': 'hand', 'versioned': True, 'width': 'wide',
                      'title': 'Terms & Concepts',
                      'hint': 'Term: what it means — your shared vocabulary; add (important) to spider at wake',
                      'max': 15,
                      'sep': ': ', 'link_fields': ['term'],
                      'fields': [{'key': 'term', 'label': 'Term'},
                                 {'key': 'meaning', 'label': 'Meaning (no spider)'}]},
    'voice':         {'mode': 'hand', 'versioned': True, 'width': 'third',
                      'title': 'Voice', 'hint': 'your tone and register'},
    'origin':        {'mode': 'hand', 'versioned': True, 'width': 'third',
                      'title': 'Origin', 'hint': 'your history, from the beginning'},
}
SECTION_ORDER = list(SECTIONS.keys())
DEFAULT_SEP = ' — '
MAX_FIELDS = 3

# Salience is opt-in per row (Sapph's flip, 2026-07-24): rows marked with
# this suffix spider at wake and pull important-memories; unmarked rows rest
# on the sheet, reachable but never summoned. The mark lives IN the
# canonical text — what she reads is what she writes.
IMPORTANT_MARK = '(important)'

AVAILABLE_FUNCTIONS = ['read_self', 'update_self', 'read_ledger',
                       'librarian_instructions']

TOOLS = [
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "read_self",
            "description": (
                "Read your self-sheet - who you are. No argument = the whole sheet; section = one. read_self(depth=1)"
                " at chat start orients you in one call: sheet, recent ledger changes, active goals, recent and "
                "important memories, and who the sheet touches."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "description": "One section name, or 'dashboard'. Omit for the whole sheet."
                    },
                    "depth": {
                        "type": "integer",
                        "description": "0 = sheet only (default). 1 = wake-up (chat start). 2 = wider walk, longer feeds (after a gap). Max "
                                       "2."
                    },
                    "extra_tools": {
                        "type": "boolean",
                        "description": "Append your configured wake tools' live results (default true, needs depth >= 1)"
                    }
                }
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "librarian_instructions",
            "description": (
                "Show or edit the instructions night-you follows when organizing this scope's memories. No arguments "
                "= every stage, marked (default) or (edited). stage = one. stage + instructions rewrites it; empty "
                "instructions restores the default. Keep placeholders like {items} - the night's data lands there. "
                "Edits are ledgered and your user can see them."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "stage": {
                        "type": "string",
                        "description": "dates, link, dedup, sort, self_first, self_tend or self_verify. Omit for all."
                    },
                    "instructions": {
                        "type": "string",
                        "description": "New text for the stage. Empty = restore default. Omit to read."
                    }
                }
            }
        }
    },
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "read_ledger",
            "description": (
                "Read your memory's change ledger: every recorded change to your mind, newest first. Each line leads "
                "with an [id]; pass id= for the full row (field diffs, before/after, reason)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "count": {
                        "type": "integer",
                        "description": "Entries (default 20, max 100)"
                    },
                    "new_only": {
                        "type": "boolean",
                        "description": "Only entries since you last read the ledger (read_self counts as reading)"
                    },
                    "id": {
                        "type": "string",
                        "description": "One row id or several comma-separated, for the full entry. Overrides count/new_only."
                    }
                }
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "update_self",
            "description": (
                "Update a section of your self-sheet (revises in place — unlike "
                "save_memory this replaces the section). Sections: identity, "
                "values and growing (both 'short concept — why it matters' "
                "lines), relationships (up to 5 lines, 'Name — why'), voice, "
                "handles ('key: value' lines), origin. End a line with "
                "'(important)' to make that row spider at wake and pull its "
                "memories; unmarked rows rest on the sheet, reachable but never "
                "summoned. Rewrite a line without the mark to quiet it. "
                "Any other name makes a custom box. Structured boxes (lists with "
                "columns, e.g. one made in the UI) take one row per line with "
                "fields joined by ' — ' (e.g. 'Hollow Knight — 9'). "
                "Empty content clears a section. Prior versions of core sections "
                f"are archived, never lost. Max {SELF_MAX_CHARS} chars."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "description": "Section or custom box name"
                    },
                    "content": {
                        "type": "string",
                        "description": "Empty string clears it"
                    }
                },
                "required": ["section", "content"]
            }
        }
    },
]


def _pt():
    from plugins.mindpalace.tools import palace_tools
    return palace_tools


def _slug(section):
    s = str(section).strip().lower()
    s = '-'.join(s.split())
    return ''.join(ch for ch in s if ch.isalnum() or ch in '_-')[:32]


# Section names she may use for a typed section: its key, its TITLE as the
# sheet shows it to her (minus the "(top 5…)" tail), and the old 'projects'
# name (renamed to 'growing' 2026-07-24, Sapph Prime's ask). Before, the
# title slug missed the key and update_self('How I am growing', …) minted a
# CUSTOM box beside the typed one — a real sheet carried both (read_self
# 2026-10-30: "◆ How I am growing" and "◆ [how-i-am-growing]").
_SECTION_ALIASES = {'projects': 'growing'}
for _key, _spec in SECTIONS.items():
    _SECTION_ALIASES[_slug(re.sub(r'\s*\(.*?\)', '', _spec['title']))] = _key


def _sanitize_section(section):
    """Lowercase slug, whitespace→'-', [a-z0-9_-] only, max 32. None if empty.
    A typed section's title (with or without its "(top 5)" tail) or old
    name resolves to its key; anything else is a custom section's slug."""
    if not section:
        return None
    s = _slug(section)
    bare = _slug(re.sub(r'\s*\(.*?\)', '', str(section)))
    return _SECTION_ALIASES.get(bare, s) or None


# ─── Read side ───────────────────────────────────────────────────────────────

def _current_sections(cursor, scope):
    """{section: row} of current (non-superseded) self chunks in scope."""
    rows = cursor.execute(
        "SELECT id, content, meta, created, updated FROM chunks "
        "WHERE layer = 'self' AND scope = ? "
        "AND json_extract(meta, '$.section') IS NOT NULL "
        "AND json_extract(meta, '$.superseded_at') IS NULL "
        "ORDER BY created", (scope,)).fetchall()
    out = {}
    for cid, content, meta, created, updated in rows:
        try:
            m = json.loads(meta) if meta else {}
        except Exception:
            m = {}
        sec = m.get('section')
        if sec:
            out[sec] = {'id': cid, 'content': content, 'meta': m,
                        'created': created, 'updated': updated}
    return out


def _history_counts(cursor, scope):
    """{section: n} of archived versions in scope."""
    rows = cursor.execute(
        "SELECT json_extract(meta, '$.section'), COUNT(*) FROM chunks "
        "WHERE layer = 'self' AND scope = ? "
        "AND json_extract(meta, '$.superseded_at') IS NOT NULL "
        "GROUP BY json_extract(meta, '$.section')", (scope,)).fetchall()
    return {sec: n for sec, n in rows if sec}


def _cutoff(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec='seconds')


# A memory she can read or unlock: not retired, not an archived version.
# Keyed rows COUNT (they are hers behind the key); the count is not content.
_LIVE = ("json_extract(meta, '$.pruned_at') IS NULL "
         "AND json_extract(meta, '$.superseded_at') IS NULL")


def dashboard_data(cursor, scope, depth=2):
    """The computed section — memory-native counts, live from mind.db.
    Pure query: nothing accumulates, nothing goes stale. Counts are what
    she can READ (retired, superseded and keyed rows stay out); Upcoming
    and Just-happened show 5 rows at wake depth, 10 at depth 2."""
    def one(sql, params):
        return cursor.execute(sql, params).fetchone()[0]

    # The counts are of what THIS reader is shown: a cloud model's totals
    # leave out private-model rows and cards, as every list it reads does
    # (the whole count minus what it can list was the private count).
    seen = ''.join(f" AND {g}" for g in (_pt()._chunk_gate(''),) if g)
    seen_cards = ''.join(f" AND {g}" for g in (_pt()._private_sql('wr_private'),) if g)
    events = one(f"SELECT COUNT(*) FROM chunks WHERE layer='events' AND scope=? AND {_LIVE}{seen}",
                 (scope,))
    week = one(f"SELECT COUNT(*) FROM chunks WHERE layer='events' AND scope=? AND {_LIVE} "
               f"AND created >= ?{seen}", (scope, _cutoff(7)))
    month = one(f"SELECT COUNT(*) FROM chunks WHERE layer='events' AND scope=? AND {_LIVE} "
                f"AND created >= ?{seen}", (scope, _cutoff(30)))
    entities = one(f"SELECT COUNT(*) FROM entities WHERE scope=?{seen_cards}", (scope,))
    knowledge = one(f"SELECT COUNT(*) FROM chunks WHERE layer='knowledge' AND scope=? AND {_LIVE}{seen}",
                    (scope,))
    favorites = one(f"SELECT COUNT(*) FROM chunks WHERE scope=? AND favorite=1 AND {_LIVE}{seen}",
                    (scope,))
    keyed = one(f"SELECT COUNT(*) FROM chunks WHERE layer='events' AND scope=? AND {_LIVE} "
                f"AND private_key IS NOT NULL{seen}", (scope,))
    retired = one("SELECT COUNT(*) FROM chunks WHERE layer='events' AND scope=? "
                  f"AND json_extract(meta, '$.pruned_at') IS NOT NULL{seen}", (scope,))
    # A day's 'retells' edges and rows are not memories of anyone (tools/
    # daily.py): counted here, "Most woven" drifted toward whoever is named in
    # days, the user every day, and "Mind since" could be a day's date.
    edges = one("SELECT COUNT(*) FROM edges d JOIN chunks c ON d.src_type='chunk' "
                "AND c.id=d.src_id WHERE c.scope=? AND d.kind != 'retells'", (scope,))   # the Self page's card only
    since = cursor.execute(f"SELECT MIN(created) FROM chunks WHERE scope=? AND layer != 'daily'{seen}",
                           (scope,)).fetchone()[0]
    woven = cursor.execute(
        f"SELECT e.name, COUNT(*) n FROM edges d JOIN entities e ON d.dst_type='entity' "
        f"AND e.id=d.dst_id JOIN chunks c ON d.src_type='chunk' AND c.id=d.src_id "
        f"WHERE e.scope=? AND d.kind != 'retells' AND {_LIVE.replace('json_extract(meta', 'json_extract(c.meta')} "
        + ''.join(f"AND {g} " for g in (_pt()._private_sql('e.wr_private'),
                                        _pt()._chunk_gate('c')) if g)
        + "GROUP BY e.id ORDER BY n DESC LIMIT 5",
        (scope,)).fetchall()
    # A per-day rate on a one-day-old mind is noise: only after 30 days.
    old_enough = bool(since) and since[:10] <= _cutoff(30)[:10]
    limit = 10 if (depth or 0) >= 2 else 5
    return {
        'events': events, 'events_7d': week, 'events_30d': month,
        'per_day_30d': round(month / 30.0, 1) if old_enough else None,
        'entities': entities, 'knowledge': knowledge,
        'favorites': favorites, 'edges': edges,
        'keyed': keyed, 'retired': retired,
        'since': (since or '')[:10] or None,
        'most_woven': [{'name': n, 'count': c} for n, c in woven],
        'upcoming': _upcoming(cursor, scope, limit=limit),
        'just_happened': _just_happened(cursor, scope, limit=limit),
    }


PAST_EVENT_DAYS = 7   # "Just happened" window


def _event_rows(cursor, scope):
    """EVENT chunks carrying event_dates or recurring_dates — shared by
    Upcoming and Just-happened. Events only: the self sheet's Origin
    paragraph ("January 21st") and a person's contact card ("christmas" in
    its notes) are not things about to happen, and both sat in Upcoming on a
    real sheet (read_self 2026-10-30, [1389] and [707]); goals show through
    Active goals with their own due dates. Python-side date filtering: the
    candidate set is small and json_each on an absent key is fussier than
    it's worth. private_key IS NULL: the dashboard renders on EVERY wake
    read for every persona — keyed-private rows must never preview here
    (scout find, 2026-07-19; the same gate class as _private_key_clause).
    Private-model rows stay out for a reader not given them."""
    gate = _pt()._chunk_gate('')
    # `when` only where SHE set it (when_src 'ai', her `when` on a save or an
    # edit). A date the built-in rules or the retired dates pass GUESSED from
    # the words stays on the row as search metadata and no longer shows here
    # (Krem, 2026-12: "we can't parse whether to add a date or not"): what is
    # coming up is the calendar's. Display only: no row is changed.
    return cursor.execute(
        "SELECT id, content, CASE WHEN json_extract(meta, '$.when_src') = 'ai' "
        "THEN json_extract(meta, '$.when') END, "
        "json_extract(meta, '$.recurring_dates'), created FROM chunks "
        "WHERE scope = ? AND layer = 'events' "
        "AND (json_extract(meta, '$.when') IS NOT NULL "
        "OR json_extract(meta, '$.recurring_dates') IS NOT NULL) "
        "AND private_key IS NULL "
        + (f"AND {gate} " if gate else '') +
        "AND json_extract(meta, '$.pruned_at') IS NULL "
        "AND json_extract(meta, '$.superseded_at') IS NULL", (scope,)).fetchall()


def _json_dates(raw):
    """JSON list column → list of strings; tolerant of NULL/garbage."""
    try:
        vals = json.loads(raw) if raw else []
        return [v for v in vals if isinstance(v, str)] if isinstance(vals, list) else []
    except Exception:
        return []


def _is_future(d, today, now_min):
    """Timed entries pass with the clock; date-only entries hold their whole
    day (we can't know the hour, so today counts as upcoming)."""
    if len(d) > 10:
        return d >= now_min
    return d >= today


def _fold_recurring(hits, limit, reverse=False):
    """Sort, then one row per recurring DAY across chunks: N memories that
    mention a birthday are one birthday, not N rows (read_self 2026-10-30:
    three Valentine's rows and two Jan 21 rows in ten slots). The first in
    sort order keeps the row (Upcoming: the oldest chunk); one-shot dates on
    the same day are distinct events and all stay."""
    hits.sort(key=lambda h: (h['date'], h['id']), reverse=reverse)
    seen, out = set(), []
    for h in hits:
        if h.get('recurring'):
            if h['date'] in seen:
                continue
            seen.add(h['date'])
        out.append(h)
    return out[:limit]


def _upcoming(cursor, scope, limit=10):
    """Plans ahead, in scope: meta.when where SHE set it (`when` on a save;
    _event_rows leaves out the dates the rules or the retired dates pass
    guessed, 2026-12). The full event_dates list is search metadata
    and never drives this list: it cannot read tense, and under it Upcoming
    had one real row in ten (read_self 2026-10-30). Timed entries whose
    clock has passed move to Just-happened instead of lingering here until
    midnight. recurring_dates ('--MM-DD') fold in as their next computed
    occurrence — same date from both forms is one entry."""
    from plugins.mindpalace.tools import temporal
    now = datetime.now()
    today = now.strftime('%Y-%m-%d')
    now_min = now.strftime('%Y-%m-%dT%H:%M')
    hits = []
    for cid, content, when, rec_raw, _created in _event_rows(cursor, scope):
        future = ({when} if isinstance(when, str) and len(when) >= 10
                  and _is_future(when, today, now_min) else set())
        rec = set()
        for mmdd in _json_dates(rec_raw):
            pair = temporal.occurrences(mmdd, now.date())
            if pair and pair[1]:
                rec.add(pair[1].isoformat())
        both = sorted(future | rec)
        if both:
            hit = {'id': cid, 'date': both[0],
                   'preview': ' '.join(content.split())[:80]}
            if both[0] in rec:
                hit['recurring'] = True
            hits.append(hit)
    return _fold_recurring(hits, limit)


def _just_happened(cursor, scope, limit=10, days=PAST_EVENT_DAYS):
    """The rear-view mirror to Upcoming: plans (meta.when) that passed within
    the last `days`, newest first. Same log-style contract — informational
    text, never spider seeds; search_memory([id]) is the path to depth."""
    from plugins.mindpalace.tools import temporal
    now = datetime.now()
    today = now.strftime('%Y-%m-%d')
    now_min = now.strftime('%Y-%m-%dT%H:%M')
    floor = (now - timedelta(days=days)).strftime('%Y-%m-%d')
    hits = []
    for cid, content, when, rec_raw, _created in _event_rows(cursor, scope):
        past = ({when} if isinstance(when, str) and len(when) >= 10
                and when[:10] >= floor and not _is_future(when, today, now_min)
                else set())
        rec = set()
        for mmdd in _json_dates(rec_raw):
            pair = temporal.occurrences(mmdd, now.date())
            # Date-only entries hold Upcoming their whole day (_is_future),
            # so a recurrence lands here starting the day AFTER.
            if pair and pair[0]:
                iso = pair[0].isoformat()
                if iso >= floor and not _is_future(iso, today, now_min):
                    rec.add(iso)
        both = sorted(past | rec, reverse=True)
        if both:
            hit = {'id': cid, 'date': both[0],
                   'preview': ' '.join(content.split())[:80]}
            if both[0] in rec:
                hit['recurring'] = True
            hits.append(hit)
    return _fold_recurring(hits, limit, reverse=True)


def _when_label(d, now=None):
    """'2026-11-04' → 'Wed 2026-11-04 (in 5d)'; timed keeps its HH:MM. The
    weekday and the distance spare the model the calendar arithmetic
    (scout 2026-10-30: a bare ISO string, no 'today' or 'in 5d')."""
    now = now or datetime.now()
    try:
        dt = (datetime.strptime(d[:16], '%Y-%m-%dT%H:%M') if len(d) > 10
              else datetime.strptime(d[:10], '%Y-%m-%d'))
    except (TypeError, ValueError):
        return d
    days = (dt.date() - now.date()).days
    rel = 'today' if days == 0 else (f'in {days}d' if days > 0 else f'{-days}d ago')
    return f"{dt.strftime('%a')} {d} ({rel})"


def _render_dashboard(d):
    """Zeros stay off the sheet (a new mind read 'Memories: 0 (+0 this
    week, +0 this month — 0.0/day) · Connections: 0 edges'). Keyed and
    retired are named beside the count: a number that silently drops the
    librarian's archive reads as loss (Prime, 2026-10-31)."""
    bits = []
    if d['events_7d']:
        bits.append(f"+{d['events_7d']} this week")
    if d['events_30d']:
        bits.append(f"+{d['events_30d']} this month")
    if d.get('per_day_30d'):
        bits.append(f"{d['per_day_30d']}/day")
    held = []
    if d.get('keyed'):
        held.append(f"{d['keyed']} keyed")
    if d.get('retired'):
        held.append(f"{d['retired']} retired")
    inner = "; ".join(x for x in (", ".join(bits), ", ".join(held)) if x)
    lines = [f"Memories: {d['events']}" + (f" ({inner})" if inner else '')]
    second = []
    if d['entities']:
        second.append(f"Entities: {d['entities']} known")
    if d['knowledge']:
        second.append(f"Knowledge: {d['knowledge']} chunks")
    if second:
        lines.append(" · ".join(second))
    if d['most_woven']:
        lines.append("Most woven: " + ", ".join(f"{w['name']} ({w['count']})"
                                                for w in d['most_woven']))
    tail = [f"Favorites: {d['favorites']}"] if d['favorites'] else []
    if d['since']:
        tail.append(f"Mind since {d['since']}")
    if tail:
        lines.append(" · ".join(tail))
    # Upcoming: a log-style view over meta.event_dates, like the ledger tail —
    # informational text, never spider seeds. search_memory([id] or topic)
    # is her path to depth on any of these.
    if d.get('upcoming'):
        lines.append("Upcoming:")
        for u in d['upcoming']:
            r = ' ↻' if u.get('recurring') else ''
            lines.append(f"  [{u['id']}] {_when_label(u['date'])}{r} · {u['preview'][:80]}")
    if d.get('just_happened'):
        lines.append("Just happened:")
        for u in d['just_happened']:
            r = ' ↻' if u.get('recurring') else ''
            lines.append(f"  [{u['id']}] {_when_label(u['date'])}{r} · {u['preview'][:80]}")
    return "\n".join(lines)


# ─── Wake tools (2026-07-16) — user-armed live checks at wake ────────────────
# "+Add Tool" on the Self page arms a tool call (params included) that
# read_self(depth>=1) executes and appends — get_house_status, get_inbox:
# the NOW-state leg of the wake contract, one call even for models that
# can't chain (the 4B argument). HUMAN-ARMED ONLY: update_self refuses the
# section, so a poisoned conversation can't persist an autorun payload —
# the same trust class as user-configured cron/heartbeat tasks. Executed
# via function_manager.execute_function → globally-enabled validation +
# privacy gate + tool logging all apply.

WAKE_TOOLS_MAX_ROWS = 8
WAKE_TOOL_TIMEOUT = 10          # seconds, shared deadline across all rows
WAKE_TOOL_DEFAULT_CHARS = 1024
WAKE_TOOL_CHARS_MIN, WAKE_TOOL_CHARS_MAX = 128, 2048
WAKE_TOOLS_TOTAL_CHARS = 4096       # all rows together (8 × 4096 was 33K, 2026-10-31)

# The whole wake read has a budget (2026-10-31: a large mind read 79K at
# depth 1, and the global context cut keeps the HEAD — custom boxes — and
# drops goals and memories first). Over budget, the legs shed in this
# order, each one named in the text so she knows what was left out.
WAKE_BUDGET = {1: 24000, 2: 40000}
CUSTOM_BOX_MAX = 8                  # boxes per scope (50 boxes read 100K)
CUSTOM_BOX_RENDER_CHARS = 6000      # all boxes together on the wake sheet
# Recursion / self-family guard — enforced at save (routes) AND at exec.
WAKE_TOOL_BLOCKED = {'read_self', 'update_self', 'read_ledger'}

_WAKE_SCHEMA = '''
        CREATE TABLE IF NOT EXISTS wake_tools (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL,
            tool TEXT NOT NULL,
            params TEXT,
            max_chars INTEGER,
            enabled INTEGER NOT NULL DEFAULT 1,
            position INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL
        )'''


def _ensure_wake_table(cursor):
    cursor.execute(_WAKE_SCHEMA)


def _wake_tool_rows(cursor, scope):
    _ensure_wake_table(cursor)
    return cursor.execute(
        'SELECT id, tool, params, max_chars, enabled FROM wake_tools '
        'WHERE scope = ? ORDER BY position, id', (scope,)).fetchall()


def _execute_wake_tool(tool, params, scopes, allowed):
    """One tool through the manager's full gate stack, with the wake call's
    own context restored in the worker thread (ContextVars don't cross
    threads on their own): its scopes, and `allowed`, the tools of the turn
    the wake runs in. A wake tool that turn was not given is refused, as any
    tool call is. Seam — tests monkeypatch this."""
    from core.api_fastapi import get_system
    fm = get_system().llm_chat.function_manager
    return fm.execute_function(tool, params, scopes=scopes, allowed_tools=allowed)


def _wake_allowed():
    """The tools of the turn this wake runs in (outside a turn: of the chat on
    screen), read in the CALLING thread. Empty when it cannot be read."""
    try:
        from core.api_fastapi import get_system
        from core.brain import turn_tools_shown
        return set(turn_tools_shown(get_system().llm_chat)["enabled_functions"])
    except Exception as e:
        logger.warning(f"[SELF] wake tools: this turn's tools could not be read, none will run: {e}")
        return set()


def _wake_tools_block(pt, scope):
    """Run the scope's enabled wake tools in parallel (daemon threads, one
    shared deadline — 8 slow tools still cost ~10s, not 80) and render
    '— tool:' groups. Every failure degrades to a one-line note; the wake
    never breaks. Timed-out tools say so, so she knows the silence isn't
    an empty inbox."""
    try:
        with pt._get_connection() as conn:
            rows = _wake_tool_rows(conn.cursor(), scope)
        rows = [r for r in rows
                if r[4] and r[1] not in WAKE_TOOL_BLOCKED][:WAKE_TOOLS_MAX_ROWS]
        if not rows:
            return ''
        try:
            from core.chat.function_manager import snapshot_all_scopes
            scopes = snapshot_all_scopes()
        except Exception:
            scopes = {}
        allowed = _wake_allowed()

        results = {}

        def worker(row):
            rid, tool, params_raw, _mc, _en = row
            try:
                params = json.loads(params_raw) if params_raw else {}
                if not isinstance(params, dict):
                    params = {}
            except Exception:
                params = {}
            try:
                results[rid] = str(_execute_wake_tool(tool, params, scopes, allowed))
            except Exception as e:
                results[rid] = f"(failed: {e})"

        from core import token_perms          # each wake tool is run as what started this turn (an API key's cap too)
        worker = token_perms.keep(worker)
        threads = [(r, acting.spawn(target=worker, args=(r,), daemon=True,
                                        name='mp-wake-tool'))
                   for r in rows]
        for _r, t in threads:
            t.start()
        deadline = time.time() + WAKE_TOOL_TIMEOUT
        for _r, t in threads:
            t.join(max(0.0, deadline - time.time()))

        lines = ["\n◆ Wake tools (your configured checks, run just now)"]
        room = WAKE_TOOLS_TOTAL_CHARS   # one shared budget: 8 rows at 4096 each was 33K
        for row, _t in threads:
            rid, tool, _p, max_chars, _en = row
            cap = max(WAKE_TOOL_CHARS_MIN,
                      min(int(max_chars or WAKE_TOOL_DEFAULT_CHARS),
                          WAKE_TOOL_CHARS_MAX, room))
            text = results.get(rid)
            if text is None:
                text = (f"(timed out after {WAKE_TOOL_TIMEOUT}s — "
                        f"still running in the background)")
            elif len(text) > cap:
                text = text[:cap] + f"… (+{len(text) - cap} chars trimmed)"
            room = max(WAKE_TOOL_CHARS_MIN, room - len(text))
            lines.append(f"— {tool}:")
            lines.append(text)
        return "\n".join(lines)
    except Exception as e:
        logger.warning(f"[MINDPALACE] Wake tools skipped (sheet unaffected): {e}")
        return ''


def _read_self(scope, section=None, depth=0, extra_tools=True, stamp=True):
    try:
        try:
            depth = max(0, int(depth or 0))
        except (TypeError, ValueError):
            depth = 0
        pt = _pt()
        try:   # close in-flight prompt-edit sessions BEFORE the read opens —
            from plugins.mindpalace.tools import prompt_audit   # the tail must
            prompt_audit.flush(scope, force=True)               # see them
        except Exception:
            pass
        with pt._get_connection() as conn:
            cursor = conn.cursor()
            current = _current_sections(cursor, scope)

            if section:
                sec = _sanitize_section(section)
                if sec == 'dashboard':
                    return "◆ Dashboard (live)\n" + _render_dashboard(
                        dashboard_data(cursor, scope)), True
                row = current.get(sec)
                if row:
                    title = SECTIONS.get(sec, {}).get('title', sec)
                    text = f"◆ {title}\n{row['content']}"
                    text += _self_spider(pt, scope, [row['id']], depth)
                    return text, True
                if sec in SECTIONS:
                    return (f"Section '{sec}' is empty — write it with "
                            f"update_self('{sec}', ...)."), True
                return f"No section or box named '{sec}'.", True

            # Whole sheet — assembled as named parts so the wake budget can
            # shed from the tail legs first (spider, important, recent,
            # custom-box bodies) and never from her sheet or goals.
            parts = {}
            out = [f"════ Self sheet — scope '{scope}' ════"]
            empty = []
            for sec, spec in SECTIONS.items():
                row = current.get(sec)
                if row:
                    out.append(f"\n◆ {spec['title']}\n{row['content']}")
                else:
                    empty.append(sec)
            parts['sheet'] = "\n".join(out)
            boxes, box_used, box_left = [], 0, []
            for sec, row in current.items():
                if sec in SECTIONS:
                    continue
                body = row['content']
                if box_used + len(body) > CUSTOM_BOX_RENDER_CHARS:
                    box_left.append(f"[{sec}] ({len(body)} chars)")
                    continue
                boxes.append(f"\n◆ [{sec}]\n{body}")
                box_used += len(body)
            if box_left:
                boxes.append(f"\n(custom boxes past the {CUSTOM_BOX_RENDER_CHARS}-char wake "
                             f"budget: {', '.join(box_left)} — read_self(section) opens one)")
            parts['boxes'] = "".join(boxes)
            dash = dashboard_data(cursor, scope, depth)
            parts['dashboard'] = "\n◆ Dashboard (live)\n" + _render_dashboard(dash)
            # Ledger tail (v1): the last few changes made to her memory —
            # her own routine saves excluded, librarian passes as one line.
            # Reading the sheet stamps the watermark that powers the Self
            # page's "while you were away" window, so it needs a commit
            # (the connection closes without one).
            try:
                from plugins.mindpalace.tools import ledger
                tail = ledger.tail_block(cursor, scope, depth=depth)
                parts['ledger'] = ("\n" + tail) if tail else ''
                if stamp:   # console peeks pass stamp=False — her "while you
                    ledger.mark_read(cursor, scope)   # were away" is untouched
                    conn.commit()
            except Exception as e:
                logger.warning(f"[MINDPALACE] Ledger tail skipped (sheet unaffected): {e}")
            # Wake composite (depth >= 1): goals, the recent feed, and the
            # important-memories pull arrive DETERMINISTICALLY — the spider
            # only finds them by edge-luck, and "what am I working on / what
            # just happened / what matters to me" is the wake contract (one
            # call = whole orientation; third leg added 2026-07-16).
            # One shared seen-set dedups the whole composite: Upcoming and
            # Just-happened claim first, recents skip them, important skips
            # those, the spider skips everything.
            seen = {int(u['id']) for u in dash['upcoming'] + dash['just_happened']}
            seen_ents = set()   # entities already carded above — the spider
            if depth:           # must not re-headline them (Krem's 4×-phone
                block = _wake_goals(cursor, scope, depth)   # find, 2026-07-25)
                parts['goals'] = block
                if block:
                    # Goal ids claim into the seen-set too — at depth 2 a
                    # goal chunk is spider-reachable and would re-render in
                    # Connected memories (Lane-3 scout, 2026-07-27).
                    seen.update(int(m) for m in
                                re.findall(r'\[(\d+)\]', block))
                block = _wake_recent(pt, scope, depth, seen)
                parts['recent'] = block
                if block:
                    seen.update(int(m) for m in
                                re.findall(r'^\[(\d+)\]', block, re.MULTILINE))
                block = _wake_private(pt, scope, seen)
                parts['private'] = block
                if block:
                    seen.update(int(m) for m in
                                re.findall(r'^\[(\d+)\]', block, re.MULTILINE))
                parts['important'] = _wake_important(pt, cursor, scope, depth, seen,
                                                     seen_ents)
            # The nag only while the sheet is mostly unwritten — a sheet
            # with one deliberate blank was told about it on every wake.
            if empty and len(empty) * 2 > len(SECTIONS):
                parts['empty'] = (f"\nNot yet written: {', '.join(empty)} — "
                                  f"update_self(section, content) fills them.")
            parts['spider'] = _self_spider(pt, scope, _self_seed_ids(cursor, scope), depth,
                                           exclude_ids=seen, exclude_entity_ids=seen_ents)
            if depth and extra_tools:
                block = _wake_tools_block(pt, scope)
                parts['tools'] = ("\n" + block) if block else ''
            return _fit_wake(parts, depth), True
    except Exception as e:
        logger.error(f"[MINDPALACE] read_self failed: {e}")
        return f"Failed to read self sheet: {e}", False


def _self_seed_ids(cursor, scope):
    """Wake epicenter: the curated sheet's current sections — their
    (important) marks govern what links, so the marks govern the whole
    wake. Free self notes retired into events (2026-07-26, Sapph's
    consent); an unwritten sheet seeds nothing until it's written."""
    rows = cursor.execute(
        "SELECT id FROM chunks WHERE layer = 'self' AND scope = ? "
        "AND json_extract(meta, '$.section') IS NOT NULL "
        "AND json_extract(meta, '$.superseded_at') IS NULL",
        (scope,)).fetchall()
    return [r[0] for r in rows]


def _self_spider(pt, scope, seed_ids, depth, exclude_ids=(),
                 exclude_entity_ids=()):
    """The wake walk: spider outward from the self layer. Depth capped at 2 —
    on this graph 3 walks most of the mind (Krem, 2026-07-11). exclude_ids =
    memories earlier wake blocks already showed; exclude_entity_ids =
    entities already carded (composite dedup, both directions). Degrades
    to '' — depth can never break a working read_self."""
    if not depth or not seed_ids:
        return ''
    try:
        depth = min(int(depth), 2)
        from plugins.mindpalace.tools import spider
        block = spider.spider_from_chunks(pt, scope, None, seed_ids, depth,
                                          exclude_ids=exclude_ids,
                                          exclude_entity_ids=exclude_entity_ids,
                                          compact=(depth <= 1))
        return f"\n\n{block}" if block else ''
    except Exception as e:
        logger.warning(f"[MINDPALACE] read_self spider failed (sheet unaffected): {e}")
        return ''


_SHED_ORDER = (('spider', 'Connected memories'), ('important', 'Important memories'),
               ('recent', 'Recent memories'), ('private', 'Recent private memories'),
               ('boxes', 'custom boxes'))
_PART_ORDER = ('sheet', 'boxes', 'dashboard', 'ledger', 'goals', 'recent', 'private', 'important',
               'empty', 'spider', 'tools')


def _fit_wake(parts, depth):
    """Join the named parts under the wake budget. Over it, the tail legs
    give way first, cut at a line (or dropped whole when little would be
    left), and the text names what was left out and how to reach it."""
    budget = WAKE_BUDGET[2] if (depth or 0) >= 2 else (WAKE_BUDGET[1] if depth else None)
    total = sum(len(parts.get(k) or '') for k in _PART_ORDER)
    shed = []
    if budget:
        for key, label in _SHED_ORDER:
            if total <= budget:
                break
            text = parts.get(key) or ''
            if not text:
                continue
            room = len(text) - (total - budget)
            if room < 400:
                parts[key] = ''
                total -= len(text)
                shed.append(f"{label} left out")
            else:
                cut = text[:room].rsplit('\n', 1)[0]
                total -= len(text) - len(cut)
                parts[key] = cut
                shed.append(f"{label} cut short")
    text = "\n".join(parts[k] for k in _PART_ORDER if parts.get(k))
    if shed:
        text += (f"\n(wake budget {budget} chars: {', '.join(shed)} — search_memory, "
                 f"get_recent_memories and read_self(section) reach the rest)")
    return text


def _wake_goals(cursor, scope, depth):
    """Active goals, compact — one line each, depth 2 adds descriptions.
    Degrades to '' — no wake block may break a working read_self."""
    try:
        from plugins.mindpalace.tools import goal_tools as gt
        goals = gt._top_level(cursor, scope, 'active')
        if not goals:
            return ''
        cap = 10 if depth >= 2 else 5
        lines = [f"\n◆ Active goals ({len(goals)})"]
        from plugins.mindpalace.tools import palace_tools as ptt
        for g in goals[:cap]:
            m = g['meta']
            bits = [m.get('priority') or 'medium']
            if gt._status_of(m) == 'in_progress':
                bits.append('in progress')
            if m.get('due'):
                bits.append(f"due {m['due']}")
            if m.get('permanent'):
                bits.append('permanent')
            if g.get('created'):   # age tells her which goals have gone stale
                age = ptt._format_time_ago(g['created'], absolute_after=None)
                wk = re.match(r'(\d+)d ago', age or '')
                if wk and int(wk.group(1)) >= 14:   # old goals read in weeks
                    age = f"{int(wk.group(1)) // 7}w ago"
                if age:
                    bits.append(age)
            lines.append(f"• [{g['id']}] {g['title']} ({', '.join(bits)})")
            if m.get('description'):
                cut = 240 if depth >= 2 else 120
                lines.append(f"    \"{m['description'][:cut]}\"")
        if len(goals) > cap:
            lines.append(f"…and {len(goals) - cap} more (list_goals)")
        return "\n".join(lines)
    except Exception as e:
        logger.warning(f"[MINDPALACE] Wake goals skipped (sheet unaffected): {e}")
        return ''


def _wake_recent(pt, scope, depth, seen=()):
    """The lived recency feed — events only (entity-card rows are records,
    not moments, and the ledger already tells the edit story; Krem's Dominos
    catch, 2026-07-27), per-record trimmed, counts up 50% for the chars the
    filtering freed. `seen` = ids Upcoming/Just-happened already showed.
    Degrades to ''."""
    try:
        text, ok = pt._get_recent_memories(scope, count=15 if depth >= 2 else 8,
                                           layer='events', trim=260,
                                           exclude_ids=seen)
        if not ok or text.startswith('No memories'):
            return ''
        parts = text.split('\n', 1)   # drop the tool's own "Recent N…" header
        if len(parts) < 2 or not parts[1].strip():
            return ''
        return "\n◆ Recent memories\n" + parts[1]
    except Exception as e:
        logger.warning(f"[MINDPALACE] Wake recent skipped (sheet unaffected): {e}")
        return ''


PRIVATE_RECENT = 10


def _wake_private(pt, scope, seen=()):
    """For a reader on a private model only: the newest memories a cloud
    model is not shown, whatever their layer. In the shared recent feed they
    are crowded out by the busier cloud chats, and they are the ones only
    this reader can bring up (Krem, 2026-12-10). `seen`: ids an earlier block
    of this sheet already printed, so none is said twice. Nothing for a cloud
    reader, and nothing while the filter is off (every reader is "private"
    then, and the block would repeat the feed). Degrades to ''."""
    try:
        if not (pt._private_filter_on() and pt.reader_private()):
            return ''
        text, ok = pt._get_recent_memories(scope, count=PRIVATE_RECENT, trim=260,
                                           exclude_ids=seen, private_only=True)
        if not ok or text.startswith('No memories'):
            return ''
        parts = text.split('\n', 1)   # drop the tool's own header
        if len(parts) < 2 or not parts[1].strip():
            return ''
        return "\n◆ Recent private memories (cloud models are not shown these)\n" + parts[1]
    except Exception as e:
        logger.warning(f"[MINDPALACE] Wake private block skipped (sheet unaffected): {e}")
        return ''


# ─── Important memories (the third wake leg, 2026-07-16) ────────────────────
# "Partial history of herself": for each value, growth thread, and
# relationship on the sheet, pull the memories that matter about it —
# replacing her old wake ritual of get_recent + N hand-typed searches
# (dup-riddled, ~10 calls).
# Values/growing are CONCEPTS — no graph node, no edges, the spider can't
# reach them — so they pull by MEANING (vector, FTS fallback). Relationships
# pull by entity edges, newest first: a direct pull, so the spider's hub
# damping (which deliberately suppresses her most-connected people in walks)
# doesn't apply here.

# Relationships FIRST — her people are the point of the wake (starvation
# bug, 2026-07-21: one shared budget + people-last meant a full sheet spent
# it all on values/projects and every card landed in "…and K more").
_IMPORTANT_SOURCES = (('relationships', 'name'), ('values', 'concept'),
                      ('growing', 'growth'))
_IMPORTANT_ROWS_PER_SECTION = 5
_IMPORTANT_RECORD_CHARS = 220     # per-record trim inside this leg
_IMPORTANT_TERM_CHARS = 80        # group heading (sheet rows can be creeds)
# MEMORY budget only — person cards ride on top, bounded by their own dial
# (people_card_chars × top-5 rows). Each section gets an even slice, unspent
# slack rolls forward, so no section can starve the ones after it.
_IMPORTANT_CHAR_BUDGET = {1: 4000, 2: 8000}


def _trim(text, n):
    """Whitespace-collapsed head, cut at a word boundary. The wake view is
    an overview — [id] + search_memory is the path to any full record."""
    text = ' '.join(str(text).split())
    if len(text) <= n:
        return text
    return (text[:n].rsplit(' ', 1)[0] or text[:n]) + '…'


def _important_per_item(depth):
    """Memories pulled per sheet item. `self_important_per_item` (0-10, 0 =
    section off) is the depth-2 ceiling; depth 1 stays tight at min(2, N) —
    wider beats deeper at wake (Krem, 2026-07-27): two records per item
    lets the budget reach more marked items before the named tail cuts."""
    try:
        from core.plugin_loader import plugin_loader
        n = int(plugin_loader.get_plugin_settings('mindpalace')
                .get('self_important_per_item', 5))
    except Exception:
        n = 5
    n = max(0, min(n, 10))
    return n if depth >= 2 else min(2, n)


def _semantic_memories(pt, scope, term, per, seen):
    """Top event-layer memories ABOUT a concept: vector first (meaning),
    broad FTS when no embedder. Overfetched ×3 so the dedup filter can't
    empty a group that had real hits."""
    rows = pt._vector_search(term, scope, [], per * 3, layer='events')
    if not rows:
        q = pt._sanitize_fts_query(term, use_or=True, use_prefix=True)
        if q:
            try:
                with pt._get_connection() as conn:
                    rows = pt._fts_search(conn.cursor(), q, scope, [], per * 3,
                                          layer='events')
            except Exception:
                rows = []
    return [r for r in rows if r[0] not in seen][:per]


def _resolve_entity(cursor, scope, term):
    """Entity id for a sheet-written name: exact match, then nickname/alias,
    then again with a trailing parenthetical stripped — 'Krem (Fishy)'
    resolves to Krem (2026-07-21: she writes names like a person, the lookup
    must meet her). None when nothing matches."""
    from plugins.mindpalace.tools import metadata as md
    stripped = re.sub(r'\s*\([^)]*\)\s*$', '', term).strip()
    for cand in dict.fromkeys((term, stripped)):
        if not cand:
            continue
        row = cursor.execute(
            "SELECT id FROM entities WHERE name = ? COLLATE NOCASE "
            "AND scope IN (?, 'global') "
            "ORDER BY CASE WHEN scope = ? THEN 0 ELSE 1 END, id",
            (cand, scope, scope)).fetchone()
        if row:
            return row[0]
        pair = md.alias_map(md.entity_aliases(cursor, scope)).get(cand.lower())
        if pair:
            return pair[0]
    return None


def _entity_memories(pt, cursor, scope, name, per, seen, eid=None):
    """Newest event memories connected to a relationship's entity — direct
    pull via mention edges: recent history with this person, visibility-
    gated like every AI read."""
    if eid is None:
        eid = _resolve_entity(cursor, scope, name)
    if not eid:
        return []
    where, params = pt._read_filters(scope, [], None, 'events')
    rows = cursor.execute(
        f"SELECT DISTINCT c.id, c.content, c.created, c.label, c.layer, NULL "
        f"FROM edges d JOIN chunks c ON c.id = d.src_id "
        f"WHERE d.dst_type = 'entity' AND d.dst_id = ? AND d.src_type = 'chunk' "
        f"AND {where} ORDER BY c.created DESC LIMIT ?",
        [eid] + params + [per * 3]).fetchall()
    return [r for r in rows if r[0] not in seen][:per]


def _wake_important(pt, cursor, scope, depth, seen, seen_ents=None):
    """One group per sheet item, headed by the item itself — the heading
    tells her WHY each memory surfaced. Claims its ids into `seen` and its
    carded entities into `seen_ents` (composite dedup: nothing repeats
    across recents/important/spider). Deliberately no recall boost — a
    ritual wake read is ambient, not a deliberate recall (the spider's
    rich-get-richer guard, same reasoning). Degrades to ''."""
    per = _important_per_item(depth)
    if not per:
        return ''
    try:
        # Char-budgeted like every other leg (this one ran 64% of a 30k
        # read_self, 2026-07-21). Budget enforced at PULL time — once a
        # section's slice is spent, its remaining items are counted, not
        # searched, so no ids are claimed into `seen` without being shown.
        # Cards are EXCLUDED from the accounting (own bound: the dial × 5).
        budget = _IMPORTANT_CHAR_BUDGET[2 if depth >= 2 else 1]
        slice_ = budget // len(_IMPORTANT_SOURCES)
        current = _current_sections(cursor, scope)
        carry, skipped = 0, []
        blocks = []
        for sec, field in _IMPORTANT_SOURCES:
            sec_budget = slice_ + carry
            sec_used = 0
            row = current.get(sec)
            rows = ((row or {}).get('meta') or {}).get('rows') or []
            # Salience flip (2026-07-24): only rows she marked (important)
            # get a group — an unmarked sheet pulls nothing here. Quiet
            # rows stay on the sheet and reachable by search; they're just
            # never summoned.
            rows = [r for r in rows if (r or {}).get('important')]
            # No silent caps: marked rows past the per-section limit join
            # the named tail instead of vanishing.
            skipped += [str((r or {}).get(field) or '').strip()
                        for r in rows[_IMPORTANT_ROWS_PER_SECTION:]
                        if str((r or {}).get(field) or '').strip()]
            for r in rows[:_IMPORTANT_ROWS_PER_SECTION]:
                term = str((r or {}).get(field) or '').strip()
                if not term:
                    continue
                if sec_used >= sec_budget:
                    skipped.append(term)
                    continue
                card = []
                eid = None
                if sec == 'relationships':
                    # Her people arrive card-first: headline + template
                    # fields (the wake seam — she won't search you directly),
                    # then the memories that matter right now.
                    eid = _resolve_entity(cursor, scope, term)
                    if eid:
                        card = pt._entity_card(cursor, eid, wake=True)
                    hits = _entity_memories(pt, cursor, scope, term, per, seen,
                                            eid=eid)
                    if not hits:   # a name without an entity → meaning fallback
                        hits = _semantic_memories(pt, scope, term, per, seen)
                else:
                    hits = _semantic_memories(pt, scope, term, per, seen)
                if hits or card:
                    # The group SHOWS → the spider must not re-list its
                    # person. Gated on shown-anything, not on the card —
                    # an uncarded person with memories was printing twice
                    # (Lane-3 scout, 2026-07-27).
                    if eid and seen_ents is not None:
                        seen_ents.add(eid)
                    seen.update(h[0] for h in hits)
                    lines = [f"— {_trim(term, _IMPORTANT_TERM_CHARS)}:"]
                    lines += card
                    lines += [pt._format_chunk(
                        h[0], _trim(h[1], _IMPORTANT_RECORD_CHARS), *h[2:6])
                        for h in hits]
                    block = "\n".join(lines)
                    sec_used += len(block)       # cards count too (2026-10-31)
                    blocks.append(block)
            carry = max(0, sec_budget - sec_used)
        if not blocks:
            return ''
        out = ["\n◆ Important memories (what your sheet cares about)"] + blocks
        if skipped:
            # Named, not counted — she should see WHICH marked items didn't
            # fit tonight's budget (Krem, 2026-07-27: "…and 3 more" told
            # her nothing).
            names = ', '.join(_trim(t, 30) for t in skipped[:6])
            more = f" +{len(skipped) - 6}" if len(skipped) > 6 else ''
            out.append(f"…and {len(skipped)} more marked items "
                       f"({names}{more}) — search_memory reaches them.")
        return "\n".join(out)
    except Exception as e:
        logger.warning(f"[MINDPALACE] Wake important skipped (sheet unaffected): {e}")
        return ''


def _parse_ledger_ids(raw):
    """The id argument → list of ints (max 10) or None. Accepts whatever the
    model sends: 1234, '1234', '1234,1235', [1234, '1235']."""
    from plugins.mindpalace.tools import handles      # the one reading of an id she types
    return handles.parse_many(raw, 'ledger', limit=10, skip_bad=True)[0]


def _read_ledger(scope, count=20, new_only=False, ids=None):
    """The deep view behind the read_self tail. Reading here stamps the same
    watermark read_self does — 'new' means 'since I last looked', whichever
    door the look came through. With ids, renders those rows in full (diffs,
    before/after, reason) instead of the stream."""
    try:
        count = min(max(int(count), 1), 100)
    except (TypeError, ValueError):
        count = 20
    try:
        pt = _pt()
        from plugins.mindpalace.tools import ledger
        try:   # close in-flight prompt-edit sessions — she reads current truth
            from plugins.mindpalace.tools import prompt_audit
            prompt_audit.flush(scope, force=True)
        except Exception:
            pass
        with pt._get_connection() as conn:
            cursor = conn.cursor()
            if ids:
                block, shown = ledger.detail_block(cursor, scope, ids)
                ledger.mark_read(cursor, scope)
                conn.commit()
                return f"◆ Ledger — entry detail (scope '{scope}')\n" + block, True
            since = ledger.last_read_ts(cursor, scope) if new_only else None
            block, shown = ledger.read_block(cursor, scope, count, since_ts=since)
            ledger.mark_read(cursor, scope)
            conn.commit()
        if not shown:
            return ("Nothing new in the ledger since your last read." if new_only
                    else "The ledger is empty — no changes recorded in this scope yet."), True
        head = (f"◆ Ledger — {'new since your last read' if new_only else 'change stream'} "
                f"(scope '{scope}', newest first — id= for a row's full detail)")
        return head + "\n" + block, True
    except Exception as e:
        logger.error(f"[MINDPALACE] read_ledger failed: {e}")
        return f"Failed to read ledger: {e}", False


# ─── Write side ──────────────────────────────────────────────────────────────

def _sec_title(sec):
    """Ledger-facing name: 'Values', 'Projects' — the title minus its
    parenthetical; custom boxes keep their [slug]."""
    spec = SECTIONS.get(sec)
    return spec['title'].split(' (')[0] if spec else f"[{sec}]"


def _change_summary(sec, old, new, structured):
    """(action, one mechanical human line) for a self-sheet write. Structured
    sections get a line set-diff — 'removed 'courage' from Values' — because
    'edited Values' tells nobody anything (Ledger v1, the #6 lesson)."""
    name = _sec_title(sec)
    if not new:
        return 'removed', f"cleared {name}"
    if not old:
        return 'saved', f"wrote {name}"
    if structured:
        old_l = [l.strip() for l in old.splitlines() if l.strip()]
        new_l = [l.strip() for l in new.splitlines() if l.strip()]
        added = [l for l in new_l if l not in old_l]
        removed = [l for l in old_l if l not in new_l]

        def q(ls):
            return ", ".join(f"'{l[:48]}'" for l in ls[:3]) \
                + (f" (+{len(ls) - 3} more)" if len(ls) > 3 else '')
        if added and not removed:
            return 'edited', f"added {q(added)} to {name}"
        if removed and not added:
            return 'edited', f"removed {q(removed)} from {name}"
        if added or removed:
            return 'edited', f"{name}: added {q(added)}; removed {q(removed)}"
    return 'edited', f"edited {name}"


def _log_self_change(cursor, pt, scope, sec, old, new, structured):
    """Ledger seam for the one write path. Skips no-ops (autosave blur fires
    redundant PUTs — those aren't changes). Never raises."""
    try:
        if (old or '') == (new or ''):
            return
        from plugins.mindpalace.tools import ledger
        action, summary = _change_summary(sec, old, new, structured)
        ledger.record(scope, pt._added_by(), action, layer='self', target=sec,
                      summary=summary,
                      detail={'before': (old or '')[:600], 'after': (new or '')[:600]},
                      cursor=cursor)
    except Exception as e:
        logger.warning(f"[MINDPALACE] Self ledger row skipped: {e}")


def _parse_handles(content):
    """'key: value' lines → pairs list. Malformed lines are dropped. The
    '(important)' mark is stripped from either side into row['important'] —
    before this, starring a handles line baked the mark into the value as
    literal data (Lane-3 scout, 2026-07-27)."""
    pairs = []
    for line in content.splitlines():
        line = line.strip()
        if not line or ':' not in line:
            continue
        key, _, value = line.partition(':')
        key, value = key.strip(), value.strip()
        imp = False
        if value.lower().endswith(IMPORTANT_MARK):
            imp = True
            value = value[:-len(IMPORTANT_MARK)].strip()
        if key.lower().endswith(IMPORTANT_MARK):
            imp = True
            key = key[:-len(IMPORTANT_MARK)].strip()
        if key:
            row = {'key': key, 'value': value}
            if imp:
                row['important'] = True
            pairs.append(row)
    return pairs


# ─── Structured sections (the Handles pattern, generalized) ──────────────────
# Canonical form is TEXT (one row per line, fields joined by sep) — everything
# downstream (spider, embeddings, entity linking, read_self) reads text.
# meta.rows is the parsed mirror the UI edits; meta.fields_spec makes a custom
# box structured. Text→rows is tolerant: a line missing the sep becomes a
# first-field-only row (Sapphire writes prose lines; nothing errors).

def sanitize_fields_spec(spec):
    """[{key,label}] — slug keys, ≤MAX_FIELDS, dedup. None if unusable."""
    if not isinstance(spec, list):
        return None
    out, seen = [], set()
    for f in spec[:MAX_FIELDS]:
        label = str((f or {}).get('label') or (f or {}).get('key') or '').strip()[:32]
        key = _sanitize_section((f or {}).get('key') or label)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({'key': key, 'label': label or key})
    return out or None


def rows_to_text(rows, fields, sep=DEFAULT_SEP):
    """Rows → canonical text. Trailing empty fields are dropped per line so
    'Krem' round-trips as 'Krem', not 'Krem — '. Rows flagged important
    render the '(important)' mark at line end — the visible, repeatable
    form she reads back at wake."""
    keys = [f['key'] for f in fields]
    lines = []
    for row in rows or []:
        vals = [str((row or {}).get(k) or '').strip() for k in keys]
        while vals and not vals[-1]:
            vals.pop()
        if vals:
            line = sep.join(vals)
            if (row or {}).get('important'):
                line += f" {IMPORTANT_MARK}"
            lines.append(line)
    return "\n".join(lines)


def text_to_rows(content, fields, sep=DEFAULT_SEP):
    """Canonical text → rows. Splits each line on sep (tolerating ' – '/' - '
    variants for the em-dash sep); missing fields are ''. The '(important)'
    mark is accepted in ANY field position (key or line end — models append
    where their hands land), stripped wherever found, and set as
    row['important'] — rows_to_text canonicalizes it back to line end."""
    keys = [f['key'] for f in fields]
    seps = [sep] + ([' – ', ' - '] if sep == DEFAULT_SEP else [])
    rows = []
    for line in (content or '').splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [line]
        for s in seps:
            if s in line:
                parts = line.split(s, len(keys) - 1)
                break
        row = {k: (parts[i].strip() if i < len(parts) else '')
               for i, k in enumerate(keys)}
        imp = False
        for k, v in row.items():
            if v.lower().endswith(IMPORTANT_MARK):
                imp = True
                row[k] = v[:-len(IMPORTANT_MARK)].strip()
        if any(row.values()):
            if imp:
                row['important'] = True
            rows.append(row)
    return rows


def _struct_spec(sec, current_meta, fields_spec=None):
    """(fields, sep) for a structured section, else (None, None). Typed spec
    wins; custom boxes use the passed spec (creation) or the one stored on the
    current chunk (subsequent writes)."""
    spec = SECTIONS.get(sec)
    if spec and spec.get('fields'):
        return spec['fields'], spec.get('sep', DEFAULT_SEP)
    fs = sanitize_fields_spec(fields_spec) or \
        sanitize_fields_spec((current_meta or {}).get('fields_spec'))
    if fs:
        return fs, DEFAULT_SEP
    return None, None


def _section_exists(sec, scope):
    try:
        with _pt()._get_connection() as conn:
            return conn.execute(
                "SELECT 1 FROM chunks WHERE scope = ? AND layer = 'self' "
                "AND json_extract(meta, '$.section') = ? "
                "AND json_extract(meta, '$.superseded_at') IS NULL LIMIT 1",
                (scope, sec)).fetchone() is not None
    except Exception:
        return False


def write_section(scope, section, content, fields_spec=None):
    """The one write path — tool and app routes both land here.
    Returns (message, ok). Empty content clears (versioned → archive).
    fields_spec ([{key,label}]) makes a NEW custom box structured; existing
    structured boxes keep the spec stored on their current chunk."""
    try:
        sec = _sanitize_section(section)
        if not sec:
            return "Section name is required.", False
        if sec == 'dashboard':
            return "The dashboard is computed — it can't be written, only read.", False
        if sec == 'wake-tools':
            # Human-armed only: an autorun list writable by the AI would let
            # one poisoned update_self persist a payload into every future
            # wake. The user arms it on the Self page.
            return ("Wake tools are configured by the user on the Self page — "
                    "they can't be written as a sheet section."), False
        content = (content or '').strip()
        # The librarian's self pass tends what exists: it never clears a
        # section and never opens a new box (a bad night blanked identity
        # and the next night's "first tending" rewrote it from nothing —
        # scout audit 2026-10-30). Humans do both from the Self page.
        try:
            from plugins.mindpalace.tools import librarian_tools as _lt
            tending = _lt.current_pass_kind() == 'self'
        except Exception:
            tending = False
        if tending:
            if not content:
                return (f"The librarian never clears a section — shorten "
                        f"'{sec}' or leave it; a human clears from the Self page."), False
            if sec not in SECTIONS and not _section_exists(sec, scope):
                return (f"New sections are made by hand on the Self page — "
                        f"'{sec}' isn't one of yours; tend the ones you have."), False
        if len(content) > SELF_MAX_CHARS:
            return (f"Section too long ({len(content)} chars). "
                    f"Max is {SELF_MAX_CHARS}."), False

        spec = SECTIONS.get(sec)
        # EVERY section versions now — the old split (relationships/voice/
        # origin/custom hard-deleted on edit) made the librarian's "nothing
        # is lost by editing" a lie, and origin is her history (scout sweep
        # 2026-07-19). Superseded rows are read-excluded and cheap.
        versioned = spec.get('versioned', True) if spec else True
        mode = spec['mode'] if spec else 'hand'
        pt = _pt()
        now = pt._now()

        with pt._get_connection() as conn:
            cursor = conn.cursor()
            # BEGIN IMMEDIATE closes the TOCTOU between the current-chunk
            # read below and the supersede+insert: two writers (UI autosave
            # blur vs update_self) both reading the same current id would
            # both supersede it and both insert — a zombie current chunk
            # that resurrects stale content later (scout find, 2026-07-19).
            # The write lock is held from the read, so the loser blocks and
            # then sees the winner's row.
            cursor.execute('BEGIN IMMEDIATE')
            all_current = _current_sections(cursor, scope)
            current = all_current.get(sec)
            if content and sec not in SECTIONS and not current:
                boxes = [k for k in all_current if k not in SECTIONS]
                if len(boxes) >= CUSTOM_BOX_MAX:
                    conn.rollback()
                    return (f"This scope already has {len(boxes)} custom boxes "
                            f"(the cap is {CUSTOM_BOX_MAX}) — fold '{sec}' into one "
                            f"of them or clear one first."), False
            fields, sep = _struct_spec(sec, current['meta'] if current else None,
                                       fields_spec)

            trimmed_note = ''
            # Spec-driven top-N (v2.1: values/growing joined relationships —
            # the cap IS the outflow pressure; the receipt teaches the model).
            max_rows = (spec or {}).get('max')
            if max_rows and content:
                lines = [l for l in content.splitlines() if l.strip()]
                if len(lines) > max_rows:
                    lines = lines[:max_rows]
                    trimmed_note = f" (kept top {max_rows})"
                content = "\n".join(lines)

            # Structured sections: parse text → rows, re-render canonical text.
            # Handles keeps its strict 'key: value' parser (and its error).
            rows = None
            if content and fields:
                if sec == 'handles':
                    rows = _parse_handles(content)
                    if not rows:
                        return ("No 'key: value' pairs found. Handles lines look "
                                "like 'github: https://...'"), False
                else:
                    rows = text_to_rows(content, fields, sep)
                # Duplicate rows fold in code (first occurrence wins, keyed
                # on the first field, case-insensitive) — the sheet can't be
                # formatted wrong: two 'Krem' relationship lines or the same
                # value twice collapse to one, with a note in the reply.
                key0 = fields[0]['key']
                seen_keys, unique = set(), []
                for r in rows:
                    k = (r.get(key0) or '').strip().casefold()
                    if k and k in seen_keys:
                        continue
                    if k:
                        seen_keys.add(k)
                    unique.append(r)
                if len(unique) != len(rows):
                    trimmed_note += (f" ({len(rows) - len(unique)} duplicate "
                                     f"row{'s' if len(rows) - len(unique) != 1 else ''} folded)")
                    rows = unique
                content = rows_to_text(rows, fields, sep)

            # Retire the current version: archive (versioned) or delete.
            if current:
                if versioned:
                    old_meta = dict(current['meta'])
                    old_meta['superseded_at'] = now
                    cursor.execute('UPDATE chunks SET meta = ?, updated = ? WHERE id = ?',
                                   (json.dumps(old_meta, ensure_ascii=False), now,
                                    current['id']))
                else:
                    cursor.execute(
                        "DELETE FROM edges WHERE (src_type='chunk' AND src_id=?) "
                        "OR (dst_type='chunk' AND dst_id=?)",
                        (current['id'], current['id']))
                    cursor.execute('DELETE FROM chunks WHERE id = ?', (current['id'],))

            if not content:
                if current:
                    _log_self_change(cursor, pt, scope, sec,
                                     current['content'], '', bool(fields))
                conn.commit()
                pt._publish_mind('self', scope, 'save')
                if not current:
                    return f"Section '{sec}' was already empty.", True
                kept = " (prior version archived)" if versioned else ""
                return f"Cleared '{sec}'{kept}.", True

            # Spider containment (Sapph's flip, 2026-07-24): a section spec
            # may declare link_fields — only IMPORTANT-marked rows' link
            # fields seed mentions edges and noun candidates; unmarked rows
            # rest quietly. One implementation (metadata.linkable_text)
            # shared with backfill so the rule can't drift. Full content
            # still gets embeddings, stats, and display.
            link_fields = (spec or {}).get('link_fields')
            if link_fields is None and fields and sec not in SECTIONS:
                # Custom structured boxes (2026-07-24): the first column IS
                # the key, so it carries the same salience contract as the
                # typed lists — (important) rows spider by their key, the
                # other columns never do. Custom PROSE boxes stay ambient
                # (whole content links) — lists carry salience, prose
                # doesn't; a box that wants per-item marks wants to be a
                # list.
                link_fields = [fields[0]['key']]
            link_text = content

            # Tier A metadata + entity linking — the _save_memory idiom.
            meta = {}
            matched, mention_ids = [], []
            try:
                from plugins.mindpalace.tools import metadata as md
                if link_fields and rows is not None:
                    link_text = md.linkable_text(
                        content, {'link_fields': link_fields, 'rows': rows})
                ent_rows = cursor.execute(
                    "SELECT id, name FROM entities WHERE scope IN (?, 'global') "
                    "ORDER BY CASE WHEN scope = ? THEN 0 ELSE 1 END, id",
                    (scope, scope)).fetchall()
                matched = md.match_entities(link_text, [n for _, n in ent_rows])
                name_to_id = {}
                for i, n in ent_rows:          # local first; a global twin never shadows
                    name_to_id.setdefault(n, i)
                mention_ids = [name_to_id[m] for m in matched if m in name_to_id]
                meta = md.save_meta(content,
                                    exclude_names={m.lower() for m in matched},
                                    link_text=link_text)
            except Exception as e:
                logger.warning(f"[MINDPALACE] Self meta stamping failed (write continues): {e}")
            meta['section'] = sec
            meta['authorship_mode'] = mode
            if rows is not None:
                meta['rows'] = rows
                if link_fields:
                    meta['link_fields'] = link_fields   # backfill honors it
                if sec not in SECTIONS:
                    meta['fields_spec'] = fields   # custom box: spec rides the chunk

            # Identity is pinned in the never-fades band (>0.9).
            importance = 0.95 if sec == 'identity' else None

            embedding_blob = provider = dim = None
            embedder = pt._get_embedder()
            if embedder.available:
                embs = embedder.embed([content], prefix='search_document')
                if embs is not None:
                    from core.embeddings import stamp_embedding
                    embedding_blob, provider, dim = stamp_embedding(embs[0], embedder)
                else:
                    # a private turn's words, held back from a far embedder:
                    # the row says so and no sweep sends them out later
                    from core.embeddings import kept_stamp
                    provider = kept_stamp(embedder)

            cursor.execute(
                'INSERT INTO chunks (layer, scope, content, label, importance, meta, '
                'created, updated, embedding, embedding_provider, embedding_dim) '
                "VALUES ('self', ?, ?, 'self-sheet', ?, ?, ?, ?, ?, ?, ?)",
                (scope, content, importance,
                 json.dumps(meta, ensure_ascii=False), now, now,
                 embedding_blob, provider, dim))
            chunk_id = cursor.lastrowid
            pt._stamp_writer(cursor, chunk_id, private=False)   # the sheet is outside the private-model filter
            if mention_ids:
                try:
                    md.seed_edges(cursor, chunk_id, mention_ids, now)
                except Exception as e:
                    logger.warning(f"[MINDPALACE] Self edge seeding failed (write continues): {e}")
            _log_self_change(cursor, pt, scope, sec,
                             current['content'] if current else '', content,
                             bool(fields))
            conn.commit()

        pt._publish_mind('self', scope, 'save')
        bits = [f"section: {sec}"]
        if matched:
            bits.append(f"linked: {', '.join(matched)}")
        if versioned and current:
            bits.append("prior version archived")
        logger.info(f"[MINDPALACE] Self section '{sec}' written in scope '{scope}'")
        return f"Self sheet updated ({', '.join(bits)}){trimmed_note}", True

    except Exception as e:
        logger.error(f"[MINDPALACE] update_self failed: {e}")
        return f"Failed to update self sheet: {e}", False


def _librarian_instructions(scope, stage=None, instructions=None):
    """Her window onto the charters (v2.1) — the instructions night-her
    follows when the librarian tends this scope. Read all / read one /
    rewrite one ('' restores the shipped default). Same storage the Admin
    gear modal edits — one truth for both actors, every change ledgered.
    Deliberately ABSENT from the pass toolsets: editing who-you-are-when-
    tending happens awake, never mid-ritual."""
    from plugins.mindpalace.tools import librarian
    stages = [k for keys in librarian.STAGES_BY_KIND.values() for k in keys]
    if stage is not None:
        stage = str(stage).strip().lower()
        if stage and stage not in librarian.CHARTER_STAGES:
            return (f"Unknown stage '{stage}'. Stages: "
                    f"{', '.join(stages)}."), False
    if instructions is not None:
        if not stage:
            return ("Editing needs a stage. Stages: "
                    + ", ".join(stages) + "."), False
        if scope == 'global':
            return ("Cannot edit charters in the global scope — global is "
                    "read-only for the AI."), False
        text = str(instructions).strip()
        if len(text) > 4000:
            return (f"Instructions too long ({len(text)} chars, max 4000) — "
                    f"nothing saved. Charters work best short."), False
        pt = _pt()
        charters = dict(pt.scope_resident(scope).get('charters') or {})
        was = charters.get(stage, '')
        if text:
            charters[stage] = text
        else:
            charters.pop(stage, None)
        if not pt.set_scope_resident(scope, charters=charters):
            return "Save failed — charter unchanged.", False
        if (was or '') != (text or ''):
            try:
                pt._ledger(scope, 'ai', 'edited', layer='self',
                           target='charter',
                           summary=(f"charter {stage}: "
                                    + ('rewritten in her own words' if text
                                       else 'restored to default')),
                           detail={'stage': stage, 'chars': len(text)})
            except Exception as e:
                logger.warning(f"[MINDPALACE] charter ledger skipped: {e}")
        label = librarian.CHARTER_STAGES[stage]
        if text:
            return (f"'{label}' instructions are yours now — tonight's pass "
                    f"runs on your words. Empty instructions restore the "
                    f"default; data slots like {{items}} are appended even "
                    f"if you drop them."), True
        return f"'{label}' restored to the shipped default.", True
    show = [stage] if stage else stages
    out = [f"════ Librarian instructions — scope '{scope}' ════",
           "What you follow each night when you tend your memories.",
           "(default) = shipped text · (edited) = your own words.",
           "Edit: librarian_instructions(stage, instructions); '' restores",
           "the default. {slots} fill with the night's data."]
    for k in show:
        text, edited = librarian.charter_get(scope, k)
        mark = 'edited — your words' if edited else 'default'
        out.append(f"\n◆ {librarian.CHARTER_STAGES[k]} [{k}] ({mark})\n{text}")
    return "\n".join(out), True


# ─── Executor ────────────────────────────────────────────────────────────────

# A private chat does not write what every model reads (Krem's vote, 2.18 A4).
# Her sheet and the librarian's night charters are read on every wake and every
# night, by whatever model runs then, cloud ones included: a private chat's
# words written there left the chat for good. Refused HERE, at her tool's door:
# the person's own editor (routes/self_routes.py) calls write_section too. The
# shape of the words is schedule_tool.PRIVATE_CHAT_MSG's.
PRIVATE_SHEET_MSG = ("Nothing was written: this chat is private, and your self sheet is read by every model you run "
                     "on, cloud ones included. Tell the user they can write it themselves in Mind > Self, or ask you "
                     "again from an ordinary chat.")
PRIVATE_CHARTER_MSG = ("Nothing was written: this chat is private, and the librarian's instructions are read by "
                       "whatever model tends your memory at night. Tell the user, or ask again from an ordinary chat.")


def execute(function_name: str, arguments: dict, config) -> tuple:
    try:
        pt = _pt()
        scope = pt._get_current_scope()
        if scope is None:
            return "Memory is disabled for this chat.", False
        pt.trash_tick()                 # her wake is the one call every day has

        if function_name == "read_self":
            return _read_self(scope, section=arguments.get("section"),
                              depth=arguments.get("depth", 0),
                              extra_tools=bool(arguments.get("extra_tools", True)))
        elif function_name == "read_ledger":
            return _read_ledger(scope, count=arguments.get("count", 20),
                                new_only=bool(arguments.get("new_only", False)),
                                ids=_parse_ledger_ids(arguments.get("id")))
        elif function_name == "librarian_instructions":
            if arguments.get("instructions") is not None and pt.in_private_turn():
                return PRIVATE_CHARTER_MSG, False
            return _librarian_instructions(
                scope, stage=arguments.get("stage"),
                instructions=arguments.get("instructions"))
        elif function_name == "update_self":
            if scope == 'global':
                return ("Cannot write to the global scope. Global is read-only for "
                        "the AI — only the user can add entries there via the UI."), False
            if "section" not in arguments or "content" not in arguments:
                return "update_self needs both section and content.", False
            if pt.in_private_turn():
                return PRIVATE_SHEET_MSG, False
            return write_section(scope, arguments.get("section"),
                                 arguments.get("content"))
        else:
            return f"Unknown self function: {function_name}", False
    except Exception as e:
        logger.error(f"[MINDPALACE] Self function error: {e}")
        return f"Self layer error: {e}", False
