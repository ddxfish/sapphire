# core/plugins/mindpalace/tools/palace_tools.py
# Mind Palace v1 — layered memory framework (v3 memory boost, step 1).
#
# Uniform unit everywhere: chunks + metadata. Layers on the rail:
#   0 self       — who she is, decisions, history (per-scope)
#   1 events     — things that happened; default write target; librarian raw material
#   2 entities   — people/places/things; tiered chunks (1=headline 2=facts 3=trivia)
#   3 knowledge  — big reference data (sub-chunked groups)
#
# Deliberately shares tool NAMES with the classic memory plugin (out of core
# since v3 rung 3I; a copy may be installed) — the two are mutually exclusive
# (function_manager refuses the second by design). This module NEVER touches
# memory.db/knowledge.db/goals.db; import_tools.py reads them and copies. The
# old DBs stay untouched.
#
# Invariants carried from v2 (load-bearing — do not "simplify" away):
#   - prefix asymmetry: embed with 'search_document' at write, 'search_query' at read
#   - provenance triple: (embedding, embedding_provider, embedding_dim) travel
#     together or the row is invisible to vector search
#   - scope fail-disabled: ContextVar resolution failure → None → tools disabled,
#     never a silent fall-through to 'default'
#   - 'global' scope: read-only overlay, AI writes blocked
#   - private_key: plaintext gate, cross-persona behavioral separation
#
# Corruption policy v2 (2026-12-11, Krem's ruling "B then C"): the palace NEVER
# starts empty by itself. A failed integrity check that names only index
# damage is repaired (a copy first; REINDEX and the search index's rebuild
# touch nothing but what is derived from her rows). Anything else, or a
# repair that does not pass the check, leaves the file where it is and the
# palace CLOSED and loud until the person restores a backup, asks for
# another check, or says "start empty" (store_start_empty: the old file is
# kept whole beside the new one). v1 moved the file aside and went on with
# an empty one, on repairable damage too.

import json
import sqlite3
import sys
import logging
import re
import threading
import time
import numpy as np
from pathlib import Path
from datetime import datetime, timezone
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from core import paths
from core import acting

logger = logging.getLogger(__name__)

ENABLED = True
EMOJI = '🏛️'
TOOL_CATEGORY = 'memory'
GROUP = 'Mind Palace'   # Toolsets UI merges same-GROUP modules

_db_path = None             # a test points this at its own file. Production never writes it.


class PalaceStore:
    """One memory file, as this process knows it: whether it has been opened
    and checked, its recall matrix, its sweep for rows without vectors, the
    instance name its rows were last matched to.

    This state was the module's until v3 rung 3, which was the same thing
    while there was one file. With two (one per person) the second file was
    never checked, was searched by meaning with the first one's vectors, and
    was never swept (tests/test_palace_two_stores.py).

    A store lives as long as the process and is never forgotten: its `ready`
    is the verdict of the integrity check at open, the check that can move her
    memory file aside. It runs once per file."""

    def __init__(self, path, seed=None):
        self.path = Path(path)
        self.lock = threading.Lock()            # the open check
        self.ready = False                      # opened, checked, tables in place
        self.checked = False                    # the integrity check passed this run: a failed SETUP does not run it again
        self.closed = None                      # what a failed check said: closed until the person acts (never tried again by itself)
        self.missing = False                    # closed because the file is NOT THERE (and this install has had one)
        self.orphaned = False                   # ... and its journal was: that journal is no other file's
        self.may_create = False                 # the person said START EMPTY: the one time a missing file may be made anew
        self.repair_tried = False               # one repair, one copy, per look
        self.retry_at = 0.0                     # a busy file is not asked again before this (time.monotonic())
        self.swept_at = None                    # (stopwatch, clock) of this process's last trash sweep (trash.vouch)
        self.next_sweep = 0.0                   # time.monotonic() of the next trash sweep (trash_tick)
        self.backfill_done = False              # False, True (any provider), or the (provider, dim) it completed under
        self.backfill_running = False
        self.backfill_guard = threading.Lock()
        self.latch_resets = 0                   # bumped by every reset: a sweep latches only if none came while it looked
        self.name_seen = None                   # the instance name origin_name rows were last matched to
        self.dark_cache = None                  # (registry_generation, frozenset_of_dark_keys)
        self.mem_matrix = {}                    # (scope, provider, dim) -> (stamp, ids, scales, int8 matrix)
        self.mem_matrix_lock = threading.Lock()
        for field, value in (seed or {}).items():
            setattr(self, field, dict(value) if isinstance(value, dict) else value)

    @contextmanager
    def bound(self):
        """Work on THIS file for the block, whatever file the caller's context
        would name. For a thread started to tend one store (the sweep): a new
        thread has no context of its own, and "whoever is acting" is nobody."""
        token = _bound.set(self)
        try:
            yield self
        finally:
            _bound.reset(token)


_stores = {}                # the file's path -> PalaceStore
_stores_lock = threading.Lock()
_bound = ContextVar('palace_store', default=None)
# What a NEW store starts with when a test set one of the old module names
# (below) before it said which file. Empty outside tests.
_seed = {}


def store_for(path) -> PalaceStore:
    key = str(path)
    st = _stores.get(key)
    if st is None:
        with _stores_lock:
            st = _stores.get(key)
            if st is None:
                st = _stores[key] = PalaceStore(path, _seed)
    return st


def _store() -> PalaceStore:
    """The store this call works on: the one a thread was bound to, else the
    file this process's memory lives in."""
    st = _bound.get()
    return st if st is not None else store_for(_get_db_path())

from core.embeddings import get_embedder as _get_embedder

SUGGESTED_LABELS = "family, preferences, technical, stories, routines, opinions"

# Layer registry, v1: internal seed. The `layers` table is the durable registry;
# plugin-registered layers (v1.1) will insert rows + register handlers here.
LAYERS = {
    'self':      {'num': 0, 'label': 'Self'},
    'events':    {'num': 1, 'label': 'Events'},
    'entities':  {'num': 2, 'label': 'Entities'},
    'knowledge': {'num': 3, 'label': 'Knowledge'},
    'goals':     {'num': 4, 'label': 'Goals'},   # 2026-07-11: goals joined the palace
    'daily':     {'num': 5, 'label': 'Daily'},   # 2026-11-20: one summary per finished day (tools/daily.py)
}
LAYER_KEYS = list(LAYERS.keys())
# Layers that write themselves: she reads them, and save/update/delete refuse.
READ_ONLY_LAYERS = frozenset({'daily'})
WRITE_KEYS = [k for k in LAYER_KEYS if k not in READ_ONLY_LAYERS]
DAILY_READ_ONLY = ("{} The daily layer is written by the day compact, not by tools "
                   "(you read it with layer='daily').")


# ─── Plugin layers (v1.1, 2026-07-12) ────────────────────────────────────────
# Other plugins declare layers via manifest capabilities.memory_layers; the
# core registry (core/memory_layers.py) holds them, we consume. Mirror-only:
# their content lives as normal chunks rows (layer = their key), written
# through layer_api. A disabled provider's layer goes DARK — rows survive,
# every read path excludes them (Krem: "no memory when off").

def _plugin_layers():
    """Registered plugin layers: {key: spec}. {} when none or registry absent."""
    try:
        from core import memory_layers
        return memory_layers.get_layers()
    except Exception:
        return {}


def _all_layer_keys():
    return LAYER_KEYS + [k for k in _plugin_layers() if k not in LAYERS]


try:  # tool schemas rebuild live when the layer registry changes
    from core import memory_layers as _ml_registry
    _ml_registry.add_consumer('mindpalace')
except Exception:
    pass

AVAILABLE_FUNCTIONS = [
    'save_memory',
    'search_memory',
    'get_recent_memories',
    'update_memory',
    'delete_memory',
    'list_entities',
]

TOOLS = [
    {
        "type": "function",
        "class": "memory",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "save_memory",
            # Krem's wording, 2026-09-08. The 450 is deliberate: the real cap is
            # 512 (MAX_CHUNK_LENGTH); telling her 450 keeps her under it.
            # "Never add today's date": every memory is timestamped, recall
            # shows the day, and a date written INTO the text is read by the
            # temporal extractor as the event's date — she was stamping every
            # note and the librarian saw a calendar full of "today".
            "description": (
                "Save to your long-term memory layers. 450 chars max or it gets "
                "trimmed. Layers: events - default memory snippets, entities - "
                "facts on people place thing, knowledge - long form knowledge "
                "less visible, self - your wake-up sheet (edit it with "
                "update_self; saves here land in events). "
                f"Suggested labels for memory: {SUGGESTED_LABELS}. Never add "
                "today's date; add anniversary dates or other important events. "
                "Use first person wording when memories talk about yourself."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "No date stamp; it is timestamped"
                    },
                    "layer": {
                        "type": "string",
                        "enum": WRITE_KEYS,
                        "description": "Default events"
                    },
                    "entity": {
                        "type": "string",
                        "description": "Required when layer=entities"
                    },
                    "label": {
                        "type": "string"
                    },
                    "private_key": {
                        "type": "string",
                        "description": "Only if the user asks"
                    },
                    "when": {
                        "type": "string",
                        "description": ("The date this is a PLAN for — an appointment, deadline, "
                                        "trip, release: YYYY-MM-DD or YYYY-MM-DDTHH:MM, or 'tomorrow "
                                        "at 3pm' / 'in 2 weeks'. It lands under Upcoming on your "
                                        "sheet. Leave out for things that already happened.")
                    }
                },
                "required": ["content"]
            }
        }
    },
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "search_memory",
            "description": "Semantic + full-text search across all memory layers. layer='knowledge' searches the library; "
                           "results show [doc N] ids that read_document opens. layer='daily' searches the "
                           "summaries of past days. A date in the query (February 10 2026) brings that day's summary.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string"
                    },
                    "layer": {
                        "type": "string",
                        "enum": LAYER_KEYS,
                        "description": "Omit for all; 'knowledge' = the library"
                    },
                    "document_id": {
                        "type": "integer",
                        "description": "Search inside one library document ([doc N])"
                    },
                    "label": {
                        "type": "string",
                        "description": "Comma-separated"
                    },
                    "limit": {
                        "type": "integer",
                        "default": 10
                    },
                    "day": {
                        "type": "string",
                        "description": "Only memories from then: 2026-11-02, February 10 2026, "
                                       "2026-11-02..2026-11-09, yesterday, last week, last month"
                    },
                    "depth": {
                        "type": "integer",
                        "description": "Follow connections from the results: 0 = matches only (default), 1 = plus linked "
                                       "people/places/things and key facts, 2 = a wider walk (long output). Max 2.",
                        "default": 0
                    },
                    "private_key": {
                        "type": "string",
                        "description": "Includes private rows saved with it"
                    }
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "get_recent_memories",
            "description": "Most recent memories. With day set to one date: that day's summary, then the memories "
                           "saved on it. layer='daily': an index of past days; add day to read those days whole.",
            "parameters": {
                "type": "object",
                "properties": {
                    "count": {
                        "type": "integer",
                        "default": 10
                    },
                    "layer": {
                        "type": "string",
                        "enum": LAYER_KEYS,
                        "description": "Omit for all"
                    },
                    "day": {
                        "type": "string",
                        "description": "Only memories from then: 2026-11-02, February 10 2026, "
                                       "2026-11-02..2026-11-09, yesterday, last week, last month"
                    },
                    "label": {
                        "type": "string",
                        "description": "Comma-separated"
                    },
                    "private_key": {
                        "type": "string",
                        "description": "Includes private rows saved with it"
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
            "name": "list_entities",
            # Read-only roster (2026-09-08). She had no way to see everyone
            # at once, so near-duplicates ('<nickname> username' beside the
            # card that already carried that nickname) got minted.
            # Merge/delete stay UI-only.
            "description": (
                "Your roster of entities (people, places, things, events) in this scope, one line each - check it "
                "before saving a fact to one. kind= gives that kind's fuller cards."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "description": "person, place, thing, event or other. Omit for all, brief."
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max entities (default 50)"
                    }
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "class": "memory",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "update_memory",
            "description": ("Edit a memory in place by id; it keeps its id, age and history. Content max 450 chars. Memories only"
                            " ([N]), not library documents ([doc N])."),
            "parameters": {
                "type": "object",
                "properties": {
                    "memory_id": {
                        "type": "integer",
                        "description": ("Shown as [42]")
                    },
                    "content": {
                        "type": "string",
                        "description": "Omit to keep"
                    },
                    "label": {
                        "type": "string",
                        "description": "Omit to keep"
                    },
                    "private_key": {
                        "type": "string",
                        "description": "Required for a private row"
                    },
                    "when": {
                        "type": "string",
                        "description": ("Set or move the date this is a plan for (YYYY-MM-DD, "
                                        "YYYY-MM-DDTHH:MM, 'tomorrow at 3pm'); 'none' takes it "
                                        "off Upcoming. Omit to keep")
                    }
                },
                "required": ["memory_id"]
            }
        }
    },
    {
        "type": "function",
        "class": "memory",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "delete_memory",
            "description": ("Delete a memory by id. Memories only ([N]), not library documents ([doc N]). It goes to "
                            "the trash, where the user can restore it for 30 days."),
            "parameters": {
                "type": "object",
                "properties": {
                    "memory_id": {
                        "type": "integer"
                    },
                    "private_key": {
                        "type": "string",
                        "description": "Required for a private row"
                    },
                    "permanent": {
                        "type": "boolean",
                        "description": "true = skip the trash: gone at once, cannot be restored. Default false."
                    }
                },
                "required": ["memory_id"]
            }
        }
    },
]


def get_tools():
    """Registry-aware schema (function_manager calls this instead of TOOLS and
    re-calls it via refresh_plugin_tools on layer-registry changes): layer
    enums include registered plugin layers. save_memory only offers plugin
    layers marked writable — mirror layers are usually sync-owned, and her
    rows there would be clobbered by the next reconciliation."""
    plugin = _plugin_layers()
    if not plugin:
        return TOOLS
    import copy
    read_keys = LAYER_KEYS + list(plugin)
    write_keys = WRITE_KEYS + [k for k, v in plugin.items() if v.get('writable')]
    tools = copy.deepcopy(TOOLS)
    for t in tools:
        fn = t['function']
        layer_prop = fn['parameters'].get('properties', {}).get('layer')
        if layer_prop and 'enum' in layer_prop:
            layer_prop['enum'] = write_keys if fn['name'] == 'save_memory' else read_keys
        if fn['name'] == 'search_memory':
            extras = '; '.join(
                f"'{k}' — {v['label']}" + (f" ({v['description']})" if v['description'] else '')
                for k, v in plugin.items())
            fn['description'] += f" Plugin layers also searchable: {extras}."
    return tools


SIMILARITY_THRESHOLD = 0.40
HIDDEN_CAP = 50               # most private-model rows one search will count for a cloud reader
MAX_CHUNK_LENGTH = 512


def _trim_to_cap(content: str, cap: int = MAX_CHUNK_LENGTH) -> tuple:
    """Over-cap content → (kept, dropped), cut at the last whitespace at or
    before the cap so no word splits (hard cut only if there is none).
    Refusing over-cap saves sent her into a rewrite loop — 5 tool calls for
    one memory. Now it saves and the receipt carries what was cut."""
    content = content.strip()
    if len(content) <= cap:
        return content, ''
    head = content[:cap + 1]
    idx = max(head.rfind(ch) for ch in (' ', '\n', '\t'))
    if idx < cap // 2:
        # Whitespace missing or only near the start (label + unbroken CJK/
        # base64/URL run): a break there would save a tiny stub as the whole
        # memory. Hard-cut at the cap instead.
        idx = cap
    return content[:idx].rstrip(), content[idx:].strip()


def _trim_note(dropped: str, memory_id, cap: int = MAX_CHUNK_LENGTH) -> str:
    # Saved-first, and NO pre-filled tool call. The old note ("Keep it:
    # update_memory(42) with tighter wording, or save_memory …") read as an
    # instruction with the arguments filled in — she re-ran the save every
    # time and the trim bought nothing. The cut text stays so she knows what
    # was lost; the verdict tells her not to act on it (Krem, 2026-09-08).
    return (f" {len(dropped)} chars TRIMMED at the {cap} cap: \"{dropped}\". "
            f"Skip update_memory unless it's critical.")
# Per (scope, layer) — the old system capped memories and knowledge separately
# at 50k each; layers restore that separation inside the single table.
MAX_CHUNKS_PER_SCOPE_LAYER = 50_000


def _now() -> str:
    """One timestamp format everywhere: ISO-8601 UTC with offset. Uniform format
    means lexicographic ORDER BY == chronological — that property is load-bearing."""
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


# ─── Database ────────────────────────────────────────────────────────────────

def _get_db_path():
    st = _bound.get()
    if st is not None:
        return st.path
    # No store bound: this process's own file, the right one only while there
    # is one. With nobody acting either (a house thread not started for a
    # file) the place is noted; it refuses nothing yet (v3 rung 4).
    acting.expect('the palace file (no store bound)')
    if _db_path is not None:
        return _db_path                 # a test's own file. READ here, never written: whoever resolved first used to pin everyone
    if 'pytest' in sys.modules:
        # Fail loud, never write: a test that reaches the palace without
        # redirecting _db_path (a second module copy, a sink or thread that
        # outlives its fixture) wrote fixture rows into the real mind.db on
        # 2026-11-01. The real store is never a test's default.
        raise RuntimeError("palace tests must redirect palace_tools._db_path; the real user/memory/mind.db is off limits")
    return paths.user("memory", "mind.db")


BUSY_RETRY_S = 5.0


class PalaceClosed(sqlite3.OperationalError):
    """Her memory is not open: the file failed its check and waits for the
    person, or it is busy or could not be set up this time. An
    OperationalError, so a caller that already treats 'locked' as 'not now'
    treats this the same. The words are for her and for the page."""


def not_open_words() -> str:
    st = _store()
    why = st.closed
    if why and st.missing:
        return ("Memory is closed: the memory file is not where it is kept (it was moved, lost, or its disk is not "
                "there), and it is waiting for the user to put it back or restore a backup (the Mind page says "
                "how). Your memories are NOT gone and you do not have an empty memory: nothing can be read or "
                "saved until then. Not your error: tell the user, and do not retry.")
    if why:
        return ("Memory is closed: the memory file failed its integrity check when it was opened, and it is "
                "waiting for the user to restore a backup or repair it (the Mind page says how). Nothing can be "
                "read or saved until then. Not your error: tell the user, and do not retry.")
    return "Memory is not available right now (the memory file is busy or could not be opened). Try again in a moment."


@contextmanager
def _get_connection():
    # A file that is not open is never connected to: the old `_ensure_db()`
    # with its answer ignored went on to query (and write) a file that had
    # just failed its check, or one whose tables were never brought in step.
    if not _ensure_db():
        raise PalaceClosed(not_open_words())
    # Never MAKES the file: a plain connect to a file that went missing while
    # the app ran (a hand at work, a dropped mount) left an empty one under its
    # name, which passed the check at the next start as an empty memory.
    from core.fs_utils import rw_uri
    path = _get_db_path()
    try:
        conn = sqlite3.connect(rw_uri(path), uri=True, timeout=10)
    except sqlite3.OperationalError:
        if Path(path).exists():
            raise
        st = _store()
        with st.lock:
            if st.ready:
                st.ready = st.checked = False
                _close(st, ["the memory file disappeared while Sapphire was running"], missing=True)
        raise PalaceClosed(not_open_words())
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        yield conn
    finally:
        conn.close()


def _set_aside(db_path):
    """Rename db_path to .db.corrupted (timestamped when one is there already),
    sidecars with it. Returns the new path, or None when it could not be moved.
    Only ever on the person's word (store_start_empty)."""
    base_backup = db_path.with_suffix('.db.corrupted')
    if not base_backup.exists():
        target = base_backup
    else:
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        target = db_path.with_name(db_path.name + f'.corrupted.{ts}')
    # Sidecars travel with their DB (core.fs_utils.move_db_aside): the -wal
    # holds its newest writes, and must never sit beside the fresh DB.
    from core.fs_utils import move_db_aside
    if move_db_aside(db_path, target):
        logger.error(f"[MINDPALACE] the memory file was set aside as {target} on the person's word")
        return target
    logger.error(f"[MINDPALACE] could not set the memory file aside as {target}")
    return None


def _set_journal_aside(db_path):
    """The memory file is missing and its journal is not: the journal is kept
    (renamed, never deleted) so an empty memory can be started beside it.
    Returns the first new path, or None when one could not be moved."""
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    first = None
    for suffix in ('-wal', '-journal', '-shm'):
        src = db_path.with_name(db_path.name + suffix)
        if not src.exists():
            continue
        dst = db_path.with_name(f'{db_path.name}.orphaned.{stamp}{suffix}')
        try:
            src.rename(dst)
        except OSError as e:
            logger.error(f"[MINDPALACE] could not set the journal {src.name} aside: {e}")
            return None
        first = first or dst
    return first


def _integrity(db_path) -> list:
    """What `PRAGMA integrity_check` says, every line (['ok'] = sound). Raises
    sqlite3.OperationalError for a file that is busy or cannot be opened, and
    sqlite3.DatabaseError for one SQLite cannot read as a database.

    Opened READ-ONLY. The file is in WAL mode, and an ordinary connection
    folds the -wal into the file and deletes it as it closes: the check
    itself rewrote the file it had just failed (measured: after an unclean
    stop the file's bytes changed and its journal was gone), and "nothing was
    changed" was not true. Read-only reads the journal and leaves both alone.
    Only where a read-only open is refused outright is the old way used."""
    from core.fs_utils import ro_uri
    try:
        conn = sqlite3.connect(ro_uri(db_path), uri=True, timeout=10)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(db_path, timeout=10)
    try:
        return [str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()]
    finally:
        conn.close()


# The damage a repair may touch: an index out of step with its table, and the
# search index (FTS5 shadow tables). Both are DERIVED from her rows. Anything
# else the check says (a page, the freelist, a tree) is damage to the file
# itself: a rebuild allocates pages, and on a file like that it could write
# over a table. Then nothing is written at all.
_INDEX_DAMAGE = re.compile(r'^(row \d+ missing from index \S+'
                           r'|wrong # of entries in index \S+'
                           r'|malformed inverted index for FTS5 table \S+'
                           r'|fts5: corruption found reading blob \d+ from table "\w+")$')


def _repairable(said) -> bool:
    return bool(said) and all(_INDEX_DAMAGE.match(line) for line in said)


MAY_HAVE_LOST_ROWS = 'an index holds more entries than her memories: rows may be missing, so nothing was rebuilt'


def _index_holds_more(db_path, said) -> bool:
    """Whether an index the check named holds MORE entries than the table it
    is derived from (or that cannot be told). An index out of step is ours to
    rebuild only when the rows are all there. When the TABLE lost rows (an
    older page came back after a lost write) the check says the very same
    "wrong # of entries", the index is then the only trace of what is
    missing, and a rebuild would erase it. Read-only."""
    from core.fs_utils import ro_uri
    try:
        conn = sqlite3.connect(ro_uri(db_path), uri=True, timeout=10)
        try:
            for line in said:
                m = re.match(r'^(?:row \d+ missing from|wrong # of entries in) index (\S+)$', line)
                if m:
                    row = conn.execute("SELECT tbl_name FROM sqlite_master WHERE type = 'index' AND name = ?",
                                       (m.group(1),)).fetchone()
                    if not row:
                        return True
                    # (the filter is what makes SQLite walk THIS index: a bare COUNT(*) is answered from
                    #  whichever index is smallest, named or not)
                    through = conn.execute(f'SELECT COUNT(*) FROM "{row[0]}" INDEXED BY "{m.group(1)}" '
                                           f'WHERE +rowid IS NOT NULL').fetchone()[0]
                    rows = conn.execute(f'SELECT COUNT(*) FROM "{row[0]}" NOT INDEXED').fetchone()[0]
                else:                       # the search index: one docsize row per memory it holds
                    through = conn.execute('SELECT COUNT(*) FROM chunks_fts_docsize').fetchone()[0]
                    rows = conn.execute('SELECT COUNT(*) FROM chunks NOT INDEXED').fetchone()[0]
                if through > rows:
                    return True
        finally:
            conn.close()
    except sqlite3.Error:
        return True
    return False


def _repair(db_path, said) -> list:
    """Rebuild the indexes of a file whose check named index damage only.
    A whole copy is taken first (no copy, no repair). Returns what the check
    says afterwards; on any error, what it said before (SQLite rolled back)."""
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    copy = db_path.with_name(db_path.name + f'.before-repair.{stamp}')
    try:
        import shutil
        for suffix in ('', '-wal', '-shm'):
            src = db_path.with_name(db_path.name + suffix)
            if src.exists():
                shutil.copy2(src, copy.with_name(copy.name + suffix))
    except Exception as e:
        logger.error(f"[MINDPALACE] no copy could be made before the repair, so none was tried: {e}")
        return said
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            conn.execute('REINDEX')
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'chunks_fts'").fetchone():
                conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
            conn.commit()
        finally:
            conn.close()
        after = _integrity(db_path)
    except sqlite3.DatabaseError as e:
        logger.error(f"[MINDPALACE] the index repair failed, the file is as it was: {e}")
        return said
    if after == ['ok']:
        logger.warning(f"[MINDPALACE] the memory file's indexes were rebuilt ({len(said)} finding(s)); "
                       f"the file as it was is kept as {copy.name}")
        _say('mindpalace:repaired', "Her memory's indexes were rebuilt", 'warning',
             f"The Mind Palace database did not pass its integrity check when it was opened: {len(said)} finding(s), "
             f"all in its indexes. The indexes were rebuilt from her memories and the file passes the check now. "
             f"No memory was changed. The file as it was is kept beside it as '{copy.name}': delete it when you are "
             f"satisfied. An index that goes out of step can be a sign of a failing disk.")
    return after


def _say(key, title, level, body):
    """A notice about her memory file. Never a memory's words. A failure to
    say it is only logged: it must not stop the open."""
    try:
        from core import notify
        notify.notify(title, level, body, source='mindpalace', key=key)
    except Exception as e:
        logger.error(f"[MINDPALACE] could not post the notice '{title}': {e}")


def _born(db_path) -> Path:
    """A small file beside the memory file, made when a palace is first made
    (or first opened by a version that knows the rule): THIS INSTALL HAS HAD A
    MEMORY. With it there, a memory file that is missing is never made anew
    by itself. It rides in every backup beside the file."""
    return db_path.with_name(db_path.name + '.born')


def _close(st, said, missing=False):
    """The check failed and nothing more may be tried without the person.
    The file is NOT moved and NOT written. Said once: `closed` is a latch,
    the check does not run again by itself (it used to run on every call)."""
    st.closed = '; '.join(said[:5]) or 'unreadable'
    st.missing = missing
    try:                                    # the nightly backup folds a journal into a file it opens: not this one
        from core import backup
        backup.leave_alone(st.path)
    except Exception:
        pass
    if missing:
        logger.error(f"[MINDPALACE] the memory file is MISSING and nothing is made in its place: {st.closed}")
        _say('mindpalace:closed', "Her memory is closed: its file is missing", 'critical',
             f"The Mind Palace database '{st.path.name}' is not where it is kept, and this install has had one. "
             f"Nothing was made in its place: an empty memory is never started by itself. She has no memory until "
             f"you choose. Put the file back or restore a backup (Settings > Backup), then press Check again on the "
             f"Mind page; or start an empty memory there.")
        return
    logger.error(f"[MINDPALACE] the memory file failed its check and is CLOSED until the person acts: {st.closed}")
    _say('mindpalace:closed', "Her memory is closed: its file failed its check", 'critical',
         f"The Mind Palace database '{st.path.name}' did not pass its integrity check when it was opened, and it "
         f"could not be repaired safely. Nothing was changed, moved or deleted: the file is where it was. She has "
         f"no memory until you choose. Restore a backup (Settings > Backup), or open the Mind page: it can check "
         f"the file again, or start an empty memory and keep this file beside it.")


def store_state() -> dict:
    """For the Mind page: is her memory open, and if not, why."""
    st = _store()
    return {'open': bool(st.ready), 'closed': st.closed, 'file': st.path.name, 'missing': bool(st.missing)}


def store_check_again() -> dict:
    """The person asked for another look (after putting a good file back, or
    when the damage was a bad read). The latch is lifted; one repair per run."""
    st = _store()
    with st.lock:
        if not st.ready:
            if st.orphaned and st.path.exists():
                # A file was put back beside the journal of the one that went missing. SQLite would
                # replay that journal into whatever file has the name now: a backup's file would come
                # out a mix of two. The journal is kept, under another name.
                left = [s for s in ('-wal', '-journal') if st.path.with_name(st.path.name + s).exists()]
                if left:
                    kept = _set_journal_aside(st.path)
                    if kept is None:
                        return {**store_state(), 'error': 'The journal left beside the file could not be moved out of '
                                                          'the way (it may be held open). Stop Sapphire and move it by hand.'}
                    _say('mindpalace:journal', "A journal was set aside", 'warning',
                         f"A memory file was put back where one had gone missing. The journal that was left there "
                         f"({', '.join(st.path.name + s for s in left)}) belonged to the file that went missing, so it "
                         f"was not applied to this one. It is kept as '{kept.name}'.")
            st.closed = None
            st.missing = st.orphaned = False
            st.repair_tried = False             # (a repair that had no room for its copy may have it now)
            st.retry_at = 0.0
            try:
                from core import backup
                backup.touch_again(st.path)
            except Exception:
                pass
    _ensure_db()
    return store_state()


def store_start_empty() -> dict:
    """The person's word, and nothing else, starts an empty memory: the file
    that failed its check is set aside WHOLE and a new one is made. Only while
    closed. Returns the state plus `kept` (the old file's new name)."""
    st = _store()
    with st.lock:
        if st.ready or not st.closed:
            return {**store_state(), 'error': 'Her memory is not closed: there is nothing to start over.'}
        if st.path.exists():
            target = _set_aside(st.path)
            moved = target is not None
        else:                                   # the file is missing: its journal, when one is there, is kept
            journal = any(st.path.with_name(st.path.name + s).exists() for s in ('-wal', '-journal', '-shm'))
            target = _set_journal_aside(st.path) if journal else None
            moved = target is not None or not journal
        if not moved:
            return {**store_state(), 'error': 'The file could not be moved (it may be held open). Stop Sapphire and move it by hand.'}
        kept = target.name if target is not None else ''
        was, st.closed, st.checked = st.closed, None, False
        st.missing = st.orphaned = False
        st.may_create = True                    # the person's word: the one time a missing file is made anew
        try:
            from core import backup
            backup.touch_again(st.path)
        except Exception:
            pass
    if _ensure_db():
        with suppress(Exception):
            from plugins.mindpalace.tools import ledger as _lg
            with _get_connection() as conn:
                _lg.record('default', 'user', 'maintenance', cursor=conn.cursor(),
                           summary=(f"memory started empty: the file that failed its check is kept as '{kept}'" if kept
                                    else "memory started empty: the file that was here before is missing"))
                conn.commit()
    logger.error(f"[MINDPALACE] an EMPTY memory was started on the person's word; the old file is {kept or 'missing'} ({was})")
    return {**store_state(), 'kept': kept}


def _setup_fts(cursor):
    """FTS5 external-content table over chunks + sync triggers."""
    cursor.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            content, label,
            content=chunks, content_rowid=id
        )
    """)
    cursor.execute("DROP TRIGGER IF EXISTS chunks_fts_insert")
    cursor.execute("DROP TRIGGER IF EXISTS chunks_fts_delete")
    cursor.execute("DROP TRIGGER IF EXISTS chunks_fts_update")
    cursor.execute("""
        CREATE TRIGGER chunks_fts_insert
        AFTER INSERT ON chunks BEGIN
            INSERT INTO chunks_fts(rowid, content, label)
            VALUES (new.id, new.content, new.label);
        END
    """)
    cursor.execute("""
        CREATE TRIGGER chunks_fts_delete
        AFTER DELETE ON chunks BEGIN
            INSERT INTO chunks_fts(chunks_fts, rowid, content, label)
            VALUES ('delete', old.id, old.content, old.label);
        END
    """)
    # Only content/label changes touch the index — embedding updates must not.
    cursor.execute("""
        CREATE TRIGGER chunks_fts_update
        AFTER UPDATE OF content, label ON chunks BEGIN
            INSERT INTO chunks_fts(chunks_fts, rowid, content, label)
            VALUES ('delete', old.id, old.content, old.label);
            INSERT INTO chunks_fts(rowid, content, label)
            VALUES (new.id, new.content, new.label);
        END
    """)
    cursor.execute("SELECT COUNT(*) FROM chunks")
    n_chunks = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM chunks_fts")
    n_fts = cursor.fetchone()[0]
    if n_chunks > 0 and n_fts == 0:
        logger.info(f"[MINDPALACE] Populating FTS index from {n_chunks} existing chunks...")
        cursor.execute("""
            INSERT INTO chunks_fts(rowid, content, label)
            SELECT id, content, label FROM chunks
        """)


def _ensure_db():
    st = _store()
    if st.ready:
        return True
    if st.closed or time.monotonic() < st.retry_at:
        return False                    # closed: only the person lifts it (store_check_again, store_start_empty). Busy: not yet
    with st.lock:
        if st.ready:
            return True
        if st.closed or time.monotonic() < st.retry_at:
            return False
        try:
            db_path = st.path
            db_path.parent.mkdir(parents=True, exist_ok=True)

            if not db_path.exists():
                # The memory file is not there and its journal IS: the file was moved
                # or lost (a restore half done, a hand at work), and the journal holds
                # her newest writes. It used to be deleted and an empty memory made in
                # its place, with nobody told.
                orphans = [s for s in ('-wal', '-journal') if db_path.with_name(db_path.name + s).exists()]
                if orphans:
                    st.orphaned = True
                    _close(st, [f"the memory file is missing, but its journal ({', '.join(db_path.name + s for s in orphans)}) is there"],
                           missing=True)
                    return False
                # ... and with no journal either, when this install HAS HAD a memory (a file moved or
                # lost by hand, a restore half done, a disk that is not there): it used to be made anew,
                # empty, with nobody told, and she then wrote into it.
                if _born(db_path).exists() and not st.may_create:
                    _close(st, ["the memory file is missing, and this install has had one"], missing=True)
                    return False

            if db_path.exists() and not st.checked:
                try:
                    said = _integrity(db_path)
                    if said != ['ok']:
                        logger.error(f"[MINDPALACE] Integrity check failed: {'; '.join(said[:5])}")
                        if _repairable(said) and not st.repair_tried:
                            if _index_holds_more(db_path, said):
                                said = said + [MAY_HAVE_LOST_ROWS]
                            else:
                                st.repair_tried = True
                                said = _repair(db_path, said)
                except sqlite3.OperationalError as e:
                    # Locked, busy, unreadable is not corruption (another process still
                    # holds it): the file is left alone and asked again in a few seconds
                    # (every call used to run the whole check again, each waiting ten
                    # seconds on the lock with her memory queued behind it).
                    st.retry_at = time.monotonic() + BUSY_RETRY_S
                    logger.error(f"[MINDPALACE] DB not available at boot, leaving it untouched: {e}")
                    return False
                except sqlite3.DatabaseError as e:
                    said = [str(e)]
                if said != ['ok']:
                    _close(st, said)
                    return False
                st.checked = True

            stale = db_path.with_name(db_path.name + '-shm')    # an index of a journal that is not there: no data
            if stale.exists() and not db_path.exists():
                stale.unlink()

            conn = sqlite3.connect(db_path, timeout=10)
            cursor = conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")

            # Layer registry — durable half of the registry; LAYERS dict is the
            # runtime half. Plugin-added layers (v1.1) insert here with their
            # own owner.
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS layers (
                    key TEXT PRIMARY KEY,
                    num INTEGER NOT NULL,
                    label TEXT NOT NULL,
                    owner TEXT NOT NULL DEFAULT 'mindpalace',
                    created TEXT NOT NULL
                )
            ''')
            for key, spec in LAYERS.items():
                cursor.execute(
                    "INSERT OR IGNORE INTO layers (key, num, label, owner, created) "
                    "VALUES (?, ?, ?, 'mindpalace', ?)",
                    (key, spec['num'], spec['label'], _now())
                )

            # Entities — Layer 2's spine. UNIQUE NOCASE per scope (old people-store
            # upsert contract). `mentions` = count since last librarian pass.
            # `meta` = JSON bag for layer-specific extras (spiderable later).
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS entities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'default',
                    kind TEXT,
                    mentions INTEGER NOT NULL DEFAULT 0,
                    meta TEXT,
                    created TEXT NOT NULL,
                    updated TEXT NOT NULL
                )
            ''')
            cursor.execute('''
                CREATE UNIQUE INDEX IF NOT EXISTS idx_entity_name_scope
                ON entities(name COLLATE NOCASE, scope)
            ''')

            # Chunks — THE uniform unit. Every layer stores these.
            #   tier: L2 detail level (1=headline/epicenter, 2=facts, 3=trivia)
            #   chunk_index + source: L3 sub-chunk group identity (neighbor
            #     stitching later needs (label, source, chunk_index))
            #   importance: system-facing salience; the AI NEVER sees the number.
            #     favorite=true maps to 0.95 (>0.9 = never fades). NULL = unset.
            #   meta: JSON bag — write-time mechanical metadata + librarian's
            #     rich metadata later; plugin layers bring custom fields here.
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    layer TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'default',
                    content TEXT NOT NULL,
                    entity_id INTEGER,
                    tier INTEGER,
                    chunk_index INTEGER,
                    source TEXT,
                    label TEXT,
                    favorite INTEGER NOT NULL DEFAULT 0,
                    importance REAL,
                    mentions INTEGER NOT NULL DEFAULT 0,
                    private_key TEXT,
                    meta TEXT,
                    created TEXT NOT NULL,
                    updated TEXT NOT NULL,
                    embedding BLOB,
                    embedding_provider TEXT,
                    embedding_dim INTEGER,
                    recall_count INTEGER NOT NULL DEFAULT 0,
                    last_recalled TEXT
                )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_layer_scope ON chunks(layer, scope)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_created ON chunks(created)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_entity ON chunks(entity_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_label ON chunks(label)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_private_key ON chunks(private_key)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source)')

            # Edges — typed graph, schema NOW / spider LATER. weight: structural
            # rail edges 1.0, metadata edges < 1.0 (cost > 1 hop of budget).
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    src_type TEXT NOT NULL DEFAULT 'chunk',
                    src_id INTEGER NOT NULL,
                    dst_type TEXT NOT NULL DEFAULT 'chunk',
                    dst_id INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    weight REAL NOT NULL DEFAULT 1.0,
                    created TEXT NOT NULL
                )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_type, src_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_type, dst_id)')

            try:
                _setup_fts(cursor)
            except sqlite3.DatabaseError as e:
                logger.warning(f"[MINDPALACE] FTS5 corrupted, rebuilding: {e}")
                cursor.execute("DROP TABLE IF EXISTS chunks_fts")
                cursor.execute("DROP TRIGGER IF EXISTS chunks_fts_insert")
                cursor.execute("DROP TRIGGER IF EXISTS chunks_fts_delete")
                cursor.execute("DROP TRIGGER IF EXISTS chunks_fts_update")
                conn.commit()
                _setup_fts(cursor)

            cursor.execute('''
                CREATE TABLE IF NOT EXISTS mind_scopes (
                    name TEXT PRIMARY KEY,
                    created TEXT NOT NULL
                )
            ''')
            cursor.execute("INSERT OR IGNORE INTO mind_scopes (name, created) VALUES ('default', ?)",
                           (_now(),))

            # Ledger (v1, 2026-07-12) — append-only change stream over the
            # mind. NOTHING updates or deletes rows (hash-chain-ready for the
            # future tamper-proof memory); delete_scope is the one destructor.
            # ledger_reads: per-scope watermark of when SHE last read it —
            # powers the Self page's "while you were away" unread window.
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    layer TEXT,
                    target TEXT,
                    summary TEXT NOT NULL,
                    detail TEXT,
                    parent_id INTEGER
                )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_ledger_scope_ts ON ledger(scope, ts)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_ledger_parent ON ledger(parent_id)')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS ledger_reads (
                    scope TEXT PRIMARY KEY,
                    last_read_ts TEXT NOT NULL
                )
            ''')
            # One number, one thing (2026-12-06, tools/ids.py): a ledger entry is
            # shown to her as `[N]`, exactly like a memory, and had a counter of
            # its own. numbered = 1: this id came off the palace's counter; was =
            # the number the entry had before. Here, BEFORE the migrations below
            # write their own entries: those are numbered off the counter, and an
            # old entry still carrying that number would refuse them.
            lcols = {r[1] for r in cursor.execute('PRAGMA table_info(ledger)').fetchall()}
            for col in ('numbered', 'was'):
                if col not in lcols:
                    cursor.execute(f'ALTER TABLE ledger ADD COLUMN {col} INTEGER')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_ledger_was ON ledger(was)')
            _seed_counter(cursor, db_path)      # before anything below takes a number: the renumber, a migration's ledger line, the trash sweep's
            _renumber_ledger(cursor)

            # Migration (2026-07-11, idempotent): knowledge chunks gain
            # meta.added_by — human and AI knowledge are ONE layer, the author
            # is metadata (Krem's ruling). Inference for pre-existing rows:
            # classic AI-tab imports (tab_type) or save-time chat provenance
            # → 'ai'; everything else (human KB imports, UI adds) → 'user'.
            cursor.execute('''
                UPDATE chunks SET meta = json_set(COALESCE(meta, '{}'), '$.added_by',
                    CASE WHEN json_extract(meta, '$.tab_type') = 'ai'
                              OR json_extract(meta, '$.persona') IS NOT NULL
                              OR json_extract(meta, '$.chat') IS NOT NULL
                         THEN 'ai' ELSE 'user' END)
                WHERE layer = 'knowledge'
                AND CASE WHEN meta IS NULL THEN 1
                         WHEN json_valid(meta) THEN json_extract(meta, '$.added_by') IS NULL
                         ELSE 0 END
            ''')

            # Migration (2026-07-12, idempotent): recall instrumentation for
            # importance dynamics (tools/dynamics.py) — raw observation columns,
            # deliberately NOT part of the meta bag so the nightly decay and
            # per-day boost gate can run as single UPDATE statements.
            cols = {r[1] for r in cursor.execute('PRAGMA table_info(chunks)').fetchall()}
            if 'recall_count' not in cols:
                cursor.execute('ALTER TABLE chunks ADD COLUMN recall_count INTEGER NOT NULL DEFAULT 0')
            if 'last_recalled' not in cols:
                cursor.execute('ALTER TABLE chunks ADD COLUMN last_recalled TEXT')

            # Migration (2026-07-19, idempotent): per-scope RESIDENCY — which
            # prompt/model tends this mind, and which librarian passes it
            # opted into (Self page Resident strip). Multi-resident fix: the
            # librarian used one global persona for every scope.
            scols = {r[1] for r in cursor.execute('PRAGMA table_info(mind_scopes)').fetchall()}
            # watched_prompt (2026-07-22, prompt ledger): the persona whose
            # prompt this scope's ledger tracks; NULL falls back to the
            # resident prompt. Distinct column — don't overload residency.
            # prompt_ledger (2026-07-23): the opt-out — '0' disables prompt
            # recording for this scope; NULL/anything else = on (default).
            for col in ('prompt', 'provider', 'model', 'lib_passes',
                        'watched_prompt', 'prompt_ledger', 'charters'):
                if col not in scols:
                    cursor.execute(f'ALTER TABLE mind_scopes ADD COLUMN {col} TEXT')

            # Migration (2026-07-24, idempotent): the self section 'projects'
            # became 'growing' ("How I am growing" — Sapph Prime's ask).
            # Restamp meta.section on existing chunks (archived history too,
            # so the version trail stays one thread) and rename the rows key;
            # scopes with a LIVING projects chunk get a ledger row explaining
            # the rename — her section didn't vanish, it moved.
            # (Filtered in Python, like the retirement below: json_extract
            # in a WHERE aborts the whole SELECT on one malformed meta row.)
            renamed = cursor.execute(
                "SELECT id, scope, meta FROM chunks WHERE layer = 'self'"
            ).fetchall()
            touched = set()
            for cid, cscope, meta_raw in renamed:
                try:
                    cmeta = json.loads(meta_raw) or {}
                except Exception:
                    continue
                if not isinstance(cmeta, dict):
                    continue   # valid-JSON-non-object ('null', '[1,2]') —
                #              the retirement block below recovery-wraps it
                if cmeta.get('section') != 'projects':
                    continue
                cmeta['section'] = 'growing'
                if isinstance(cmeta.get('rows'), list):
                    cmeta['rows'] = [
                        {('growth' if k == 'project' else k): v
                         for k, v in r.items()} if isinstance(r, dict) else r
                        for r in cmeta['rows']]
                cursor.execute('UPDATE chunks SET meta = ? WHERE id = ?',
                               (json.dumps(cmeta, ensure_ascii=False), cid))
                if cmeta.get('superseded_at') is None:
                    touched.add(cscope)
            if touched:
                from plugins.mindpalace.tools import ledger as _lg
                for sc in sorted(touched):
                    _lg.record(sc, 'system', 'edited', layer='self',
                               target='growing', cursor=cursor,
                               summary='section renamed: projects → "How I am '
                                       'growing" (app update; content kept)')

            # Migration (2026-07-26, idempotent): the self layer retired as a
            # free-note bucket — identity lives on the SHEET (sections keep
            # layer='self'); free notes and librarian promotion clones move
            # to events. RETAG ONLY: same row, same id, so every edge, date,
            # embedding, and meta key survives (Sapph's consent conditions —
            # "I don't want to trade 'confusing' for 'amnesiac'"). Reversible
            # via the was_self_layer stamp.
            # Section filtering happens in Python, not SQL: json_extract in a
            # WHERE aborts the whole SELECT on one malformed meta row, and
            # this must run clean on any install's db, sight unseen.
            freed = cursor.execute(
                "SELECT id, scope, meta FROM chunks WHERE layer = 'self'"
            ).fetchall()
            retagged = {}
            for cid, cscope, meta_raw in freed:
                try:
                    cmeta = json.loads(meta_raw) if meta_raw else {}
                except Exception:
                    cmeta = None
                if not isinstance(cmeta, dict):
                    # Corrupt or valid-JSON-non-object meta. Parking it in
                    # layer='self' is a landmine — every sheet query uses
                    # json_extract in its WHERE, and SQLite aborts the WHOLE
                    # SELECT on one malformed row (read_self dies at every
                    # wake; Lane-2/Lane-5 scouts, 2026-07-27). Defuse, don't
                    # skip: preserve the original bytes verbatim under a
                    # recovery key (nothing lost — consent holds) and retag
                    # to events with the rest of the free notes.
                    cmeta = {'meta_recovery': meta_raw}
                    logger.warning(f"[MINDPALACE] self-retire recovered "
                                   f"[{cid}]: non-object meta preserved "
                                   f"under meta_recovery")
                elif cmeta.get('section'):
                    continue   # sheet sections (and their archive) stay home
                cmeta['was_self_layer'] = True
                cursor.execute(
                    "UPDATE chunks SET layer = 'events', meta = ? WHERE id = ?",
                    (json.dumps(cmeta, ensure_ascii=False), cid))
                retagged[cscope] = retagged.get(cscope, 0) + 1
            if retagged:
                from plugins.mindpalace.tools import ledger as _lg
                for sc, n in sorted(retagged.items()):
                    _lg.record(sc, 'system', 'edited', layer='events',
                               cursor=cursor,
                               summary=(f'self layer retired: {n} identity '
                                        f'note(s) moved into memories — same '
                                        f'ids, links and history intact; the '
                                        f'sheet is the self layer now'))

            # Migration (2026-11-17, idempotent): private-model memory. Who
            # wrote a row is COLUMNS, not meta: an edit rewrites the bag, and
            # the read gate needs a WHERE. wr_private = the writer's provider
            # was ticked private at save time, or the person marked the row.
            # Rows already here are public, written by this Sapphire; a model
            # the row itself recorded is carried over, none is guessed
            # (Krem 2026-11-17). CASE, not WHERE: json_extract in a WHERE
            # aborts the statement on one malformed meta row.
            cols = {r[1] for r in cursor.execute('PRAGMA table_info(chunks)').fetchall()}
            fresh_cols = 'wr_private' not in cols
            for col, kind in (('wr_model', 'TEXT'), ('wr_provider', 'TEXT'),
                              ('wr_private', 'INTEGER NOT NULL DEFAULT 0'),
                              ('origin_name', 'TEXT'), ('origin', 'TEXT')):
                if col not in cols:
                    cursor.execute(f'ALTER TABLE chunks ADD COLUMN {col} {kind}')
            ecols = {r[1] for r in cursor.execute('PRAGMA table_info(entities)').fetchall()}
            for col, kind in (('wr_model', 'TEXT'), ('wr_provider', 'TEXT'),
                              ('wr_private', 'INTEGER NOT NULL DEFAULT 0'),
                              ('origin_name', 'TEXT'), ('origin', 'TEXT')):
                if col not in ecols:
                    cursor.execute(f'ALTER TABLE entities ADD COLUMN {col} {kind}')
            lcols = {r[1] for r in cursor.execute('PRAGMA table_info(ledger)').fetchall()}
            if 'wr_private' not in lcols:
                cursor.execute('ALTER TABLE ledger ADD COLUMN wr_private INTEGER NOT NULL DEFAULT 0')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_chunks_wr_private ON chunks(wr_private)')
            cursor.execute('CREATE TABLE IF NOT EXISTS palace_kv (key TEXT PRIMARY KEY, value TEXT)')
            if fresh_cols:
                for col in ('model', 'provider'):
                    cursor.execute(
                        f"UPDATE chunks SET wr_{col} = CASE WHEN json_valid(meta) "
                        f"THEN json_extract(meta, '$.{col}') END WHERE wr_{col} IS NULL")
            # The trash (tools/trash.py): its table mirrors chunks, so it is made
            # and brought in step here, after every chunks column is in place.
            from plugins.mindpalace.tools import trash as _trash
            _trash.ensure(cursor)
            _trash.sweep(cursor, state=st)
            _follow_instance_name(cursor)

            conn.commit()
            conn.close()

            st.ready = True
            st.may_create = False
            with suppress(Exception):           # her memory is open: a hold on the backups from a time it was not, ends
                from core import backup
                backup.touch_again(db_path)
            with suppress(Exception):           # this install has a memory: a missing file is never made anew from here on
                if not _born(db_path).exists():
                    _born(db_path).write_text(json.dumps({'at': _now()}), encoding='utf-8')
            st.next_sweep = time.monotonic() + 600      # the open swept this file; the library's soon after
            logger.info(f"[MINDPALACE] Mind database ready at {db_path} "
                        f"({len(LAYERS)} layers, FTS5 + embeddings)")
            return True

        except Exception as e:
            logger.error(f"[MINDPALACE] Failed to initialize mind database: {e}")
            with suppress(Exception):       # undo the half-done open and let go of her memory's write lock
                conn.rollback()
                conn.close()
            return False


def _numbers_beside(db_path) -> int:
    """The highest number the LIBRARY beside this memory file holds: a
    document, a trashed one, a folder one left behind. Read raw and read-only
    in effect (SELECTs on a file that is there), never through
    library.get_connection(): the library's open takes its own lock and then
    this store's, and the other order here would be a deadlock. Anything that
    cannot be read counts as 0: the library seeds the counter itself when it
    opens (library._seed_palace), and mints above its own numbers."""
    top = 0
    lib = db_path.parent / 'library.db'
    if lib.exists():
        try:
            conn = sqlite3.connect(lib, timeout=2)
            try:
                for sql in ('SELECT MAX(id) FROM documents', 'SELECT MAX(id) FROM documents_trash'):
                    with suppress(sqlite3.Error):
                        top = max(top, int(conn.execute(sql).fetchone()[0] or 0))
            finally:
                conn.close()
        except sqlite3.Error as e:
            logger.warning(f"[MINDPALACE] the library's numbers could not be read as her memory opened: {e}")
    with suppress(OSError):
        folders = db_path.parent / 'library'
        if folders.is_dir():
            top = max([top] + [int(d.name) for d in folders.iterdir() if d.name.isdigit()])
    return top


def _seed_counter(cursor, db_path):
    """One number, one thing, after a bad day too. The counter is this file's
    own (tools/ids.py), so a memory file made new, or restored from an older
    backup, beside a library that kept its documents started numbering below
    them: a new memory took a document's number, "delete for good" on one
    could reach the other, and a new document wrote into a trashed one's
    folder. As the store opens the counter is raised above every number in
    use: her memories, the trash, the ledger, and the library beside it."""
    from plugins.mindpalace.tools import ids
    top = _numbers_beside(db_path)
    for sql in ('SELECT MAX(id) FROM chunks', 'SELECT MAX(id) FROM chunks_trash', 'SELECT MAX(id) FROM ledger'):
        with suppress(sqlite3.OperationalError):        # (a table the open has not made yet)
            top = max(top, int(cursor.execute(sql).fetchone()[0] or 0))
    if top > ids.counter(cursor):
        was = ids.counter(cursor)
        ids.seed(cursor, top)
        logger.warning(f"[MINDPALACE] the number counter was at {was}, below a number in use ({top}): "
                       f"raised, so no new memory or document takes a number something has")


SWEEP_EVERY_S = 12 * 3600


def trash_tick():
    """Sweep both trashes twice a day while she is in use (her tools' doors
    call this; it is two comparisons when it is not time). The trash's clock
    rule holds everything back when a store has not been swept for days
    (tools/trash.py): this is what makes "not swept" mean the app was stopped,
    restored or its clock moved, and not only that nobody opened the trash
    page or restarted. Never raises: a sweep is no part of what she asked."""
    st = _store()
    if not st.ready or time.monotonic() < st.next_sweep:
        return
    st.next_sweep = time.monotonic() + SWEEP_EVERY_S
    try:
        from plugins.mindpalace.tools import library, trash
        with _get_connection() as conn:
            trash.sweep(conn.cursor(), state=st)
            conn.commit()
        library.trash_sweep_now()
    except Exception as e:
        logger.warning(f"[MINDPALACE] the trash was not swept this time: {e}")


def _renumber_ledger(cursor):
    """Every ledger entry whose number did not come off the palace's counter
    gets one that did (tools/ids.py). On the first start with this code that
    is the whole ledger; after it, only what an OLDER version wrote while it
    ran here, and usually nothing. Memories are never renumbered.

    One block above the counter AND above every number an entry has now, so
    an old number and a new one never meet: `was` answers for the old one
    (ledger.entry_number) and nothing is in the way while they move. Oldest
    first: the ledger is read newest-first BY its number everywhere.

    What points at an entry moves with it: parent_id, and `target` on the
    three kinds of row whose target is an entry (a note on one, a pass's
    report, a revert). Every other target is a memory's number, or a name,
    and is left alone. "reverted run [N]" inside a summary stays as written
    and still opens through `was`.

    Under the store's open lock, on its cursor, inside its transaction, and
    behind a savepoint: if this cannot be done, it is undone alone, said in
    the log, and her memory still opens."""
    from plugins.mindpalace.tools import ids
    rows = [r[0] for r in cursor.execute('SELECT id FROM ledger WHERE numbered IS NULL ORDER BY id')]
    if not rows:
        return
    cursor.execute('SAVEPOINT ledger_renumber')
    try:
        top = cursor.execute('SELECT COALESCE(MAX(id), 0) FROM ledger').fetchall()[0][0]
        first = ids.reserve(cursor, n=len(rows), above=top)
        cursor.execute('CREATE TEMP TABLE IF NOT EXISTS ledger_moved (old INTEGER PRIMARY KEY, new INTEGER NOT NULL)')
        cursor.execute('DELETE FROM ledger_moved')
        cursor.executemany('INSERT INTO ledger_moved (old, new) VALUES (?, ?)',
                           [(old, first + i) for i, old in enumerate(rows)])
        # the pointers first, while the rows they name still carry their old numbers
        cursor.execute(
            "UPDATE ledger SET target = (SELECT CAST(m.new AS TEXT) FROM ledger_moved m WHERE m.old = CAST(ledger.target AS INTEGER)) "
            "WHERE action IN ('report', 'noted', 'reverted') AND target IS NOT NULL AND target != '' "
            "AND target NOT GLOB '*[^0-9]*' AND CAST(target AS INTEGER) IN (SELECT old FROM ledger_moved)")
        cursor.execute(
            "UPDATE ledger SET parent_id = (SELECT m.new FROM ledger_moved m WHERE m.old = ledger.parent_id) "
            "WHERE parent_id IN (SELECT old FROM ledger_moved)")
        cursor.execute(
            "UPDATE ledger SET was = COALESCE(was, id), numbered = 1, "
            "id = (SELECT m.new FROM ledger_moved m WHERE m.old = ledger.id) WHERE numbered IS NULL")
        cursor.execute('DROP TABLE ledger_moved')
        cursor.execute('RELEASE ledger_renumber')
        logger.info(f"[MINDPALACE] {len(rows)} ledger entr{'y' if len(rows) == 1 else 'ies'} renumbered onto the palace's "
                    f"counter: [{rows[0]}]..[{rows[-1]}] are now [{first}]..[{first + len(rows) - 1}]")
    except Exception as e:
        cursor.execute('ROLLBACK TO ledger_renumber')
        cursor.execute('RELEASE ledger_renumber')
        logger.error(f"[MINDPALACE] the ledger was not renumbered onto the palace's counter this start "
                     f"({type(e).__name__}: {e}); it is tried again at the next")


# ── kept near: text that is not a far embedder's to have ──
#
# A private turn's words are held back from an embedder off this machine at
# save (core/embeddings). The jobs that embed OUTSIDE a turn had no such
# gate: the sweep sent every row with no vector to whatever embedder was
# active, a private chat's memories included (isolation hunt E1, 2026-11-23).
# Outside a turn two marks on the row decide, and both travel with it:
#   - its own stamp, embedding_provider = KEPT_NEAR (a save or edit whose
#     embed was held back);
#   - the private-model mark (wr_private, or filed under a private entity),
#     which already rides into day rows, merges and promotes: rows born with
#     no vector, that only the sweep ever embeds. Honoured while the
#     private-model filter is on.
# While the embedder is far those rows are left exactly as they are (found
# by keywords, as today). A local or LAN embedder embeds them. Nothing here
# ever writes to an existing row except to embed it.

PRIVATE_CHAT = '__private__'    # meta.chat of a row written in a private chat (metadata._context_fields)


def in_private_turn() -> bool:
    """Is a private chat's turn writing? Any doubt reads as yes: the cost of
    a wrong yes is a row found by keywords until a near embedder has it."""
    try:
        from core.chat.function_manager import scope_private
        return bool(scope_private.get())
    except Exception:
        return True


def _from_private_chat(alias='') -> str:
    """SQL test: was this row written in a private chat? Its durable mark is
    `meta.chat` (it rides every save, whatever embedder was active, and an
    edit keeps it); `embedding_provider = KEPT_NEAR` is the same fact for a
    row whose embed was held back. NOT the private-model mark: a local model
    in an ordinary chat is embedded at save, so holding its rows back later
    protected nothing and cost them their vectors (bug hunt 2026-11-26)."""
    from core.embeddings import KEPT_NEAR
    p = f'{alias}.' if alias else 'chunks.'
    return (f"({p}embedding_provider IS '{KEPT_NEAR}' "
            f"OR COALESCE(json_extract({p}meta, '$.chat'), '') = '{PRIVATE_CHAT}')")


def _not_for_embedder_sql(embedder, alias='') -> str:
    """SQL the sweep ANDs onto its pick: '' while the embedder is near."""
    from core.embeddings import far
    return f' AND NOT {_from_private_chat(alias)}' if far(embedder) else ''


def _ordinary_turn() -> bool:
    """Is an ordinary chat's own turn doing this write? A turn, not a private
    one, and not while a librarian pass is open: her passes run as turns too,
    and what they reword is the row's old text, not new words of theirs.
    Cannot tell = no."""
    try:
        from core.chat.function_manager import tool_context, scope_private
        if not tool_context.get() or scope_private.get():
            return False
        from plugins.mindpalace.tools import librarian_tools
        return librarian_tools.current_pass_kind() is None
    except Exception:
        return False


def _row_held_back(cursor, chunk_id, embedder) -> bool:
    """One existing row, about to be re-embedded by a rewrite: is its text
    not this embedder's to have? The sweep's test, with one difference: an
    ordinary chat's turn that gives the row new words embeds them (they are
    that turn's own; the stamp used to be sticky)."""
    from core.embeddings import far
    if not far(embedder) or _ordinary_turn():
        return False
    return cursor.execute(f"SELECT 1 FROM chunks WHERE id = ? AND {_from_private_chat('')}",
                          (chunk_id,)).fetchone() is not None


_backfill_stop = False          # shutdown(): finish the batch, then stop. The process's, not a store's.


def _active_provenance():
    """(provider_id, dim) of the embedder the palace writes with; (None, None)
    when there is none or it is down."""
    try:
        e = _get_embedder()
        if not e or not e.available:
            return None, None
        return getattr(e, 'provider_id', None), getattr(e, 'dimension', None)
    except Exception:
        return None, None


def _backfill_embeddings(background=False):
    """Embed + stamp provenance for chunks lacking either, or stamped by a
    provider that is not the active one: recall filters by the active
    provider, so a vector from a provider the user left is one it can never
    match (classic re-embeds on request; here the sweep does it). The latch
    holds the provenance it completed under, so a provider swap re-opens it.
    One sweep at a time, whoever asks (the import kick used to start a
    second beside the search's, H5). background=True (the search path) runs
    it on a thread: a swap's re-embed of every row must not block the first
    search, FTS answers in the meantime. Latches only on clean completion
    (transient-failure retry, v2 lesson)."""
    st = _store()
    if st.backfill_done is True or st.backfill_done == _active_provenance():
        return
    with st.backfill_guard:
        if st.backfill_running:
            return
        st.backfill_running = True

    def _done():
        with st.backfill_guard:
            st.backfill_running = False

    if background:
        def _run():
            try:
                with st.bound():        # the file this sweep was started for, whatever the thread would find by itself
                    _sweep()
            finally:
                _done()
        acting.house(target=_run, name='mindpalace-backfill', daemon=True).start()   # every scope's rows, one sweep for the install: the house's
        return
    try:
        _sweep()
    finally:
        _done()


def _sweep():
    """Passes until one finds nothing left under the then-active provider.
    Each pass re-reads the embedder and re-queries, so rows that arrived or
    were reset during a pass are caught by the next (a reset mid-sweep used
    to be wiped by the latch, H6) and a provider switch mid-sweep finishes
    under the new provider (H5). A row is written only if its words are
    still the ones embedded: an edit during the sweep keeps its own vector
    and the next pass sees the new text (H4). Bounded, so a flapping
    embedder cannot spin."""
    st = _store()
    from core.embeddings import stamp_embedding
    for n_pass in range(8):
        current = _active_provenance()
        embedder = _get_embedder()
        if not embedder.available:
            # Do NOT latch: rows stay unembedded, dedup would report a false
            # "nothing to check". Warn loudly, retry next search.
            logger.warning("[MINDPALACE] Embedding backfill skipped: embedder "
                           "unavailable — unembedded rows wait (semantic search "
                           "and dedup see them only after it returns).")
            return
        pid, dim = current
        where, params = ['embedding IS NULL', 'embedding_provider IS NULL', 'embedding_dim IS NULL'], []
        if pid:
            where.append('embedding_provider != ?'); params.append(pid)
        if dim:
            where.append('embedding_dim != ?'); params.append(dim)
        resets = st.latch_resets
        with _get_connection() as conn:
            rows = conn.execute(f"SELECT id, content FROM chunks WHERE ({' OR '.join(where)})"
                                + _not_for_embedder_sql(embedder), params).fetchall()
        if not rows:
            # Rows committed after that look (a night's days, an import) reset
            # the latch; closing it now would leave them without vectors
            # until something else reset it (race scout, 2026-11-20).
            if resets == st.latch_resets:
                st.backfill_done = current
            return
        logger.info(f"[MINDPALACE] Backfilling embeddings for {len(rows)} chunks (pass {n_pass + 1})...")
        filled = 0
        for i in range(0, len(rows), 32):
            if _backfill_stop:
                logger.warning(f"[MINDPALACE] Backfill stopped: {filled}/{len(rows)} — resumes on the next search")
                return
            batch = rows[i:i + 32]
            embs = embedder.embed([r[1] for r in batch], prefix='search_document')
            if embs is None:
                logger.warning(f"[MINDPALACE] Backfill incomplete: {filled}/{len(rows)} — retry next search")
                return
            try:
                with _get_connection() as conn:
                    cursor = conn.cursor()
                    for (row_id, text), emb in zip(batch, embs):
                        blob, provider_id, d = stamp_embedding(emb, embedder)
                        cursor.execute(
                            'UPDATE chunks SET embedding = ?, embedding_provider = ?, embedding_dim = ? '
                            'WHERE id = ? AND content = ?',
                            (blob, provider_id, d, row_id, text))
                        filled += cursor.rowcount
                    conn.commit()
                # Rows gained a vector: the row count and newest id are unchanged,
                # so the recall matrix's stamp can't see it and would keep
                # serving the matrix built without them.
                bump_matrix_gen()
            except Exception as e:
                logger.error(f"[MINDPALACE] Backfill batch failed: {e} — retry next search")
                return
        logger.info(f"[MINDPALACE] Backfill pass {n_pass + 1}: {filled}/{len(rows)} chunks embedded")
    logger.warning("[MINDPALACE] Backfill: rows kept arriving for 8 passes; the latch stays open")


def kick_backfill():
    """Rows just landed without vectors (an import): open the latch and start
    the sweep now, for THIS file. The file is taken here, on the caller's
    thread; the sweep's own thread is bound to it. (The import kicks used to
    start a thread on `_backfill_embeddings` itself, which then asked "which
    file?" with no context of its own.)"""
    reset_backfill_latch()
    _backfill_embeddings(background=True)


def reset_backfill_latch():
    """Clear the backfill latch so the next search sweeps for unembedded rows.
    Called by import_tools after bulk-copying rows that may lack vectors."""
    st = _store()
    st.latch_resets += 1
    st.backfill_done = False
    bump_matrix_gen()   # bulk writes → recall matrix rebuilds on next search


def _get_current_scope():
    try:
        from core.chat.function_manager import scope_memory
        return scope_memory.get()
    except Exception as e:
        # None (not 'default') → executor disables cleanly. Silent-default was
        # a real bug class (2026-04-20 witch hunt) — never fall back to a real
        # scope name on error.
        logger.warning(f"[MINDPALACE] Could not get memory scope: {e}, returning None (disabled)")
        return None


def _scope_condition(scope, col='scope'):
    """(sql_fragment, params) including the read-only 'global' overlay."""
    if scope == 'global':
        return f"{col} = ?", [scope]
    return f"{col} IN (?, 'global')", [scope]


def _private_key_clause(private_key, col='private_key'):
    """AI read-visibility gate. Two rules in one clause:
    - private_key: no key → public rows only; key → public + that word's rows.
      Plaintext compare on purpose — cross-persona behavioral gate, not crypto.
    - librarian-pruned rows (meta.pruned_at) are hidden from ALL AI reads
      (search/recent/spider ride this clause). The UI browse routes do NOT
      use it — pruned rows stay visible there, reversibility guaranteed."""
    meta_col = col.replace('private_key', 'meta')
    pruned = f"json_extract({meta_col}, '$.pruned_at') IS NULL"
    if private_key:
        return f"(({col} IS NULL OR {col} = ?) AND {pruned})", [private_key]
    return f"({col} IS NULL AND {pruned})", []


# Palace layers → classic Mind UI domains, so the existing MIND_CHANGED SSE
# rail refreshes whichever view shows this data (palace or classic alike).
_MIND_DOMAIN = {'events': 'memory', 'self': 'memory',
                'entities': 'people', 'knowledge': 'knowledge',
                'goals': 'goal'}   # mind_events domain is singular 'goal'


def _publish_mind(layer, scope, action):
    try:
        from core.mind_events import publish_mind_changed
        publish_mind_changed(_MIND_DOMAIN.get(layer, 'memory'), scope, action)
    except Exception:
        pass  # UI freshness is best-effort; never fails a tool call


def _added_by():
    """'ai' when saving from a tool call (tool_context set), 'user' from the
    app routes (UI thread has no context). Who wrote a memory is first-class
    metadata (Krem's ruling, 2026-07-11)."""
    try:
        from core.chat.function_manager import tool_context
        return 'ai' if tool_context.get() else 'user'
    except Exception:
        return 'ai'


# ─── Private-model memory (2026-11-17) ───────────────────────────────────────
# A row records who wrote it: wr_model, wr_provider, wr_private (the writer's
# provider was ticked "Local / private server" when it saved, or the person
# marked the row by hand) and origin_name (which Sapphire). A reader whose
# provider is not private does not get wr_private rows. This is a filter over
# metadata, NOT a vault: mind.db is plaintext, the app shows every row, and
# what she SAID about a private memory is ordinary chat history. The self
# sheet is outside it (its rows are always public). tmp/private-memory-plan.md

_reader = ContextVar('palace_reader', default=None)   # None = work it out; True/False = said


@contextmanager
def as_reader(private: bool):
    """Say who is reading when the turn cannot: text built for a model
    BEFORE its turn starts (the librarian's system prompt) passes whether
    that model is private."""
    tok = _reader.set(bool(private))
    try:
        yield
    finally:
        _reader.reset(tok)


def as_user():
    """The person reading through the app (console, previews) sees every row.
    No turn context is otherwise a stranger: an MCP client, a bare thread."""
    return as_reader(True)


# ── An API token at the app's own pages (v3 rung 4T) ──
# The pages show the person every row: that is what "the app is the person"
# means, and why their routes carry no read gate. An API token comes through
# the same routes and is NOT the person: every key can read, and a key is an
# integration, as an MCP client is. So a page's read route is wrapped in
# page_read(): for a token it runs as a reader who is not private, which every
# gated helper already honours (goals, the library), and the routes' own SQL
# adds page_cond(). For the person nothing changes: no reader is set.

def token_at_the_page() -> bool:
    """Is an API token (not the person, not her own turn) the one reading?"""
    try:
        return acting.by_token()
    except Exception:
        return False


def page_read(fn):
    """A page's READ route: run as the stranger it is when an API token calls it."""
    import functools

    @functools.wraps(fn)
    def run(*args, **kwargs):
        if token_at_the_page():
            with as_reader(False):
                return fn(*args, **kwargs)
        return fn(*args, **kwargs)
    return run


def page_stranger() -> bool:
    """Inside a page_read route: is the reader an API token?"""
    return _reader.get() is False


def page_cond(alias='c') -> str:
    """For a page route's own SQL over memory rows: '' for the person; for an
    API token, the condition that leaves out private-model rows (and rows
    filed under a private person) and keyed rows, whose page view shows the
    text AND the key word. Holds whatever private_model_filter is set to: that
    switch is about models."""
    if not page_stranger():
        return ''
    p = f'{alias}.' if alias else ''
    return f'(NOT {_private_chunk(alias)} AND {p}private_key IS NULL)'


# A WRITE by number. The pages' read routes leave out what a key is not shown;
# their write routes took any number. The palace has one counter, so numbers
# are guessable: a key trashed, re-titled and annotated rows it could never
# read, and the trash page hid them from it too (the re-check of 2026-12-09).
# For a key, a row it is not shown does not exist: the route answers as for a
# number that names nothing.

def kept_row(cid) -> bool:
    """For an API token: is memory row `cid` (a memory, a goal, a day's piece)
    one it is not shown? Always False for the person. Cannot tell = kept."""
    if not token_at_the_page():
        return False
    try:
        cid = int(cid)
        with as_reader(False), _get_connection() as conn:
            if not conn.execute('SELECT 1 FROM chunks WHERE id = ?', (cid,)).fetchone():
                return False                    # no such row: the route says so itself
            return not conn.execute(f'SELECT 1 FROM chunks c WHERE c.id = ? AND {page_cond("c")}', (cid,)).fetchone()
    except Exception:
        return True


def kept_entity(eid) -> bool:
    """For an API token: is this a person, place or thing marked private (it
    does not exist for a token on the read routes)? Cannot tell = kept."""
    if not token_at_the_page():
        return False
    try:
        with _get_connection() as conn:
            row = conn.execute('SELECT wr_private FROM entities WHERE id = ?', (int(eid),)).fetchone()
        return bool(row and row[0])
    except Exception:
        return True


def kept_day(scope, source) -> bool:
    """For an API token: is any piece of this day one it is not shown?"""
    if not token_at_the_page():
        return False
    try:
        with _get_connection() as conn:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM chunks WHERE layer = 'daily' AND scope = ? AND source = ?", (scope, source)).fetchall()]
        return any(kept_row(i) for i in ids)
    except Exception:
        return True


def _turn_writer():
    """(provider_key, model) driving this turn, from core's tool_context;
    (None, None) outside a turn (the app's routes, importers, the MCP door)."""
    try:
        from core.chat.function_manager import tool_context
        ctx = tool_context.get() or {}
        return (ctx.get('provider') or None), (ctx.get('model') or None)
    except Exception:
        return None, None


def _provider_private(key, unsure=False) -> bool:
    """Is this provider ticked private (core's ONE rule, resolve.is_local)?
    No key or an unknown key = no. A check that raises = `unsure`: no for a
    reader (it is shown less), yes for a stamp (the row is kept), so a
    failure never puts a private model's words in front of a cloud one."""
    if not key:
        return False
    try:
        from core.chat.llm_providers.resolve import is_local
        return bool(is_local(key))
    except Exception as e:
        logger.warning(f"[MINDPALACE] private check failed for '{key}', "
                       f"treating as {'private' if unsure else 'cloud'}: {e}")
        return bool(unsure)


def _read_by_others() -> bool:
    """Does what this turn reads leave the private model that reads it?
    - An API key started the turn (a REST chat call, an MCP ask, another
      Sapphire's line in a room): the answer goes to whoever holds the key.
      A key is a stranger on every Mind page; asking her in a chat on a
      private model was the one way round that.
    - Core said so (tool_context reader='cloud'): a task or an agent on a
      private model whose results are written into a chat set to a cloud
      provider, which is sent them on its next turn.
    Cannot tell = yes."""
    try:
        from core.chat.function_manager import tool_context
        if (tool_context.get() or {}).get('reader') == 'cloud':
            return True
        from core import token_perms
        return token_perms.caller_id() is not None
    except Exception:
        return True


SPLIT_SETTING = 'private_model_filter'


def _settings_file():
    """Where the loader keeps this plugin's settings (core/plugin_loader.py get_plugin_settings)."""
    return paths.user('webui', 'plugins', 'mindpalace.json')


def _split_stored():
    """The memory split's switch as the settings FILE holds it: True, False,
    or None when no yes or no was ever written there. Raises when the file is
    there and cannot be read. Read from the file, not through the loader's
    merged view: that view cannot tell "never written" from the manifest
    default, and answers a file it cannot read with the defaults."""
    path = _settings_file()
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('not a settings object')
    said = data.get(SPLIT_SETTING)
    return said if isinstance(said, bool) else None


def _private_filter_on() -> bool:
    """The memory split (private_model_filter). Off = every model reads every
    row on THIS Sapphire; rows are still stamped, so switching it on later
    also covers what was written before.

    ONLY AN EXPLICIT `false` IN THE FILE TURNS IT OFF. Never written, a file
    that cannot be read, anything that is not a yes or a no: ON. Since 2.18
    the switch STARTS off, and that is done by WRITING the `false`, never by
    reading an absence as one. Two hands write it: the person's (Settings >
    Behavior, Mind > Settings) and settle_split() at start, which writes
    `false` only for a memory that holds nothing kept for private models.
    The setting has NO default in the manifest on purpose: a default is
    seeded into a settings file that is missing (a reset, a restore) and
    would have switched the split off over rows that are kept."""
    try:
        return _split_stored() is not False
    except Exception:
        return True


def _holds_private_rows() -> bool:
    """Is anything here kept for private models: a memory, a person, a day, a
    goal, something in the trash, a library document, or a ledger line about
    one (the ledger quotes what it records and is never pruned: a private
    memory deleted for good months ago is still quoted there, and the ledger's
    tail is in her wake sheet)? Raises when it cannot be asked (her memory is
    closed)."""
    if not _ensure_db():
        raise RuntimeError('her memory is not open')
    with _get_connection() as conn:
        cur = conn.cursor()
        if cur.execute('SELECT 1 FROM chunks WHERE wr_private = 1 LIMIT 1').fetchone():
            return True
        if cur.execute('SELECT 1 FROM entities WHERE wr_private = 1 LIMIT 1').fetchone():
            return True
        if cur.execute('SELECT 1 FROM ledger WHERE wr_private = 1 LIMIT 1').fetchone():
            return True
        if cur.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chunks_trash'").fetchone():
            have = {r[1] for r in cur.execute('PRAGMA table_info(chunks_trash)').fetchall()}
            marks = [f'COALESCE({c}, 0) = 1' for c in ('wr_private', 'entity_private') if c in have]
            if marks and cur.execute(f"SELECT 1 FROM chunks_trash WHERE {' OR '.join(marks)} LIMIT 1").fetchone():
                return True
    from plugins.mindpalace.tools import library
    if library.get_db_path().exists():          # never made here: a library that is not there holds nothing
        with library.get_connection() as conn:
            for table in ('documents', 'documents_trash'):
                have = {r[1] for r in conn.execute(f'PRAGMA table_info({table})').fetchall()}
                if 'wr_private' in have and conn.execute(
                        f'SELECT 1 FROM {table} WHERE wr_private = 1 LIMIT 1').fetchone():
                    return True
    return False


def settle_split():
    """Write the memory split's switch down for an install that never had a
    yes or a no in its file, once, at start (hooks/ready.py).

    Before 2.18 the split was on unless switched off, so such an install has
    it ON today. It keeps it (`true`) when its memory holds anything kept for
    private models; an install that holds nothing of the kind (a new one,
    too) gets the starting point (`false`): nothing is there to show. A
    memory that cannot be asked (closed, damaged) is kept ON, written down,
    so the switch on the page never shows off over a split that is on. A
    settings file that cannot be read or written = nothing is written, the
    split stays on, and the next start asks again.
    Returns True / False for what it wrote, None when it wrote nothing."""
    try:
        stored = _split_stored()
        if stored is False:
            _say_off_over_private()
        if stored is not None:
            return None
        found = []

        @acting.each('boot')                    # each person's own memory is asked, as them
        def look():
            found.append(_holds_private_rows())
        try:
            look()
            keep = any(found)
        except Exception as e:
            logger.warning(f"[MINDPALACE] memory split: her memory could not be asked ({e}); kept on")
            keep = True
        from core.routes.plugins import patch_plugin_settings
        patch_plugin_settings('mindpalace', {SPLIT_SETTING: keep})
        logger.info("[MINDPALACE] memory split: " + (
            "kept ON (this memory already holds private-model rows; the switch is in Settings > Behavior)" if keep
            else "starts OFF (nothing here is kept for private models; the switch is in Settings > Behavior)"))
        return keep
    except Exception as e:
        logger.warning(f"[MINDPALACE] memory split: its switch could not be written down ({e}); it stays ON")
        return None


def _say_off_over_private():
    """The split is off and this memory holds rows kept for private models: a
    memory put back by hand (a copied mind.db, one file out of a backup)
    after this install was settled off, or a person who switched it off.
    Nobody can tell which, so nothing is switched: it is said, one time ever.
    Never raises; a memory that cannot be asked says nothing."""
    try:
        found = []

        @acting.each('boot')
        def look():
            found.append(_holds_private_rows())
        look()
        if not any(found):
            return
        from core import notify
        notify.notify(
            "Local-only memories are read by every model", 'warning',
            "This memory holds facts kept for local models, and the memory split is off, so cloud models are "
            "shown them too. If that is not what you want, switch it on in Settings > Behavior.",
            source='mindpalace', key='mindpalace:split-off-over-private', once=True,
            go={'view': 'settings', 'tab': 'behavior'})
    except Exception as e:
        logger.debug(f"[MINDPALACE] memory split: the off-over-private look was skipped ({e})")


def reader_private() -> bool:
    """May whoever is reading right now see private-model rows?"""
    if not _private_filter_on():
        return True
    said = _reader.get()
    if said is not None:
        return said
    key = _turn_writer()[0]
    return _provider_private(key) and not _read_by_others()


def cloud_turn() -> bool:
    """A model turn whose provider is not private. For code the app's own
    routes share with her tools (the contact book, name matching): the app
    has no turn and must keep seeing every row.
    An API key is not the app, but it is not decided here: a route a key may
    call runs it as the stranger it is (page_read, as_reader). Decided here,
    every background job a key's request started (the metadata backfill, an
    import, a library scan) lost its links to private cards for good."""
    try:
        if _reader.get() is not None:
            return not reader_private()
        from core.chat.function_manager import tool_context
        return tool_context.get() is not None and not reader_private()
    except Exception:
        return False


def _private_sql(col='c.wr_private') -> str:
    """The read gate as a WHERE fragment ('' = this reader sees everything)."""
    return '' if reader_private() else f'{col} = 0'


def _private_chunk(alias='c') -> str:
    """SQL test: is this memory row a private-model row? Its own mark, or it
    is filed under a person, place or thing that is marked private (one rule:
    a private person's description and facts are private with them; release
    the person and each fact is back to its own mark). alias '' = a bare
    FROM chunks."""
    p = f'{alias}.' if alias else 'chunks.'
    return (f"({p}wr_private = 1 OR EXISTS (SELECT 1 FROM entities pe "
            f"WHERE pe.id = {p}entity_id AND pe.wr_private = 1))")


def _chunk_gate(alias='c') -> str:
    """The read gate for memory rows as a WHERE fragment ('' = this reader
    sees everything). Every read of chunks for a model uses this one."""
    return '' if reader_private() else f'NOT {_private_chunk(alias)}'


GLOBAL_ROW_MSG = ("Memory [{}] is a global memory: read-only for the AI. "
                  "Only the user can change it, in the Mind tab.")


def _global_row(cursor, chunk_id) -> bool:
    """Is this id a global memory she can see? Recall shows her global rows
    beside her own, and an edit or delete of one used to answer "not found in
    current memory slot" for a row she had just been shown."""
    r = cursor.execute(f"SELECT {_private_chunk('')} FROM chunks WHERE id = ? AND scope = 'global'",
                       (chunk_id,)).fetchone()
    return bool(r) and (reader_private() or not r[0])


def _chunk_is_private(cursor, chunk_id) -> bool:
    """One row, by id: the same test (for refusals and ledger marks). A row
    in the trash answers with what it went with: its own mark, or its card's
    on that day (a ledger line about it quotes its words)."""
    r = cursor.execute(f"SELECT {_private_chunk('')} FROM chunks WHERE id = ?",
                       (chunk_id,)).fetchone()
    if r is None:
        try:
            r = cursor.execute("SELECT COALESCE(wr_private, 0) OR COALESCE(entity_private, 0) "
                               "FROM chunks_trash WHERE id = ?", (chunk_id,)).fetchone()
        except sqlite3.OperationalError:
            r = None                        # no trash yet
    return bool(r and r[0])


def _instance_name() -> str:
    """This Sapphire's name: a label that may change (core/instance.py)."""
    from core import instance
    return instance.instance_name()


def _instance_id():
    """This Sapphire's id: minted once, never changes, never travels in a
    backup (core/instance.py). None when it cannot be had yet: rows then
    stay without one and are claimed on a later start."""
    try:
        from core import instance
        return instance.instance_id()
    except Exception as e:
        logger.warning(f"[MINDPALACE] instance id unavailable: {e}")
        return None


def _follow_instance_name(cursor):
    """Rows this Sapphire wrote carry her id (`origin`) and her current name
    (`origin_name`). The id is the identity; the name is a label that follows
    a rename. Rows from another Sapphire keep both of theirs.

    The database remembers which Sapphire last tended it. One that arrives
    from another Sapphire (a backup restored on a different machine) is
    recognised by that id: its rows are not claimed and not renamed."""
    name, iid = _instance_name(), _instance_id()
    kv = dict(cursor.execute("SELECT key, value FROM palace_kv WHERE key IN "
                             "('instance_name', 'instance_id')").fetchall())
    old, old_id = kv.get('instance_name'), kv.get('instance_id')
    foreign = bool(iid and old_id and old_id != iid)
    if foreign:
        logger.warning(f"[MINDPALACE] this memory was last tended by another Sapphire "
                       f"('{old}', id {old_id[:8]}): its rows keep their origin")
    for table in ('chunks', 'entities', 'chunks_trash'):       # a row in the trash comes back hers too
        if not foreign:
            # First run: every unnamed row is hers. Then: rows of hers written
            # before she had an id (or while it could not be read) take it.
            cursor.execute(f'UPDATE {table} SET origin_name = ? WHERE origin_name IS NULL', (name,))
            if iid:
                cursor.execute(f'UPDATE {table} SET origin = ? WHERE origin IS NULL '
                               f'AND origin_name IN (?, ?)', (iid, name, old or name))
        if iid:
            cursor.execute(f'UPDATE {table} SET origin_name = ? WHERE origin = ? '
                           f'AND origin_name IS NOT ?', (name, iid, name))
        elif old and old != name:        # no id to go by: the old name is the only handle
            cursor.execute(f'UPDATE {table} SET origin_name = ? WHERE origin_name = ?', (name, old))
    if old != name:
        cursor.execute("INSERT OR REPLACE INTO palace_kv (key, value) VALUES ('instance_name', ?)", (name,))
        if old and not foreign:
            logger.info(f"[MINDPALACE] instance renamed '{old}' -> '{name}': her rows follow")
    if iid and old_id != iid:
        cursor.execute("INSERT OR REPLACE INTO palace_kv (key, value) VALUES ('instance_id', ?)", (iid,))
    _store().name_seen = name


def _stamp_writer(cursor, row_id, table='chunks', private=None, imported=False, writer=None):
    """Stamp who wrote the row just inserted. private: None = the writer's
    provider decides; said outright for rows whose words are not the
    writer's own (a merge, split or promote is private exactly when a source
    was) and for the self sheet (never). imported: the words were written
    elsewhere, by a writer nobody recorded (the model running the import
    did not write them). writer: (provider key, model) said by a writer that
    has no turn (a day's summary, recorded after its compact). One call after
    every INSERT: tests/test_private_model.py fails on an INSERT INTO chunks
    without it."""
    key, model = (None, None) if imported else (writer or _turn_writer())
    if imported and private is None:
        private = False     # no writer was recorded: public, unless the importer says the row was a private turn's
    private = int(bool(_provider_private(key, unsure=True) if private is None else private))
    st = _store()
    if _instance_name() != st.name_seen:
        _follow_instance_name(cursor)
    cursor.execute(
        f'UPDATE {table} SET wr_model = ?, wr_provider = ?, wr_private = ?, '
        f'origin_name = ?, origin = ? WHERE id = ?',
        (model, key, private, st.name_seen, _instance_id(), row_id))
    return private


def writer_dict(model, provider, private, origin, origin_id=None) -> dict:
    """A row's writer columns as the object an export file carries (origin:
    the Sapphire's name; origin_id: her id, what a sync goes by)."""
    w = {'model': model, 'provider': provider, 'origin': origin, 'origin_id': origin_id}
    w = {k: v for k, v in w.items() if v}
    if private:
        w['private'] = True
    return w


def _apply_writer(cursor, row_id, writer, table='chunks', public=False):
    """A row that arrived from a file keeps the writer the file names (who
    wrote it does not change by travelling). No writer in the file = an old
    export: it reads as written here, public."""
    if not isinstance(writer, dict) or not writer:
        return

    def word(key, cap):     # a file is untrusted: a name is a short string or nothing
        v = writer.get(key)
        return (v.strip()[:cap] or None) if isinstance(v, str) else None
    private = 0 if public else int(bool(writer.get('private')))
    cursor.execute(
        f'UPDATE {table} SET wr_model = ?, wr_provider = ?, wr_private = ?, '
        f'origin_name = COALESCE(?, origin_name) WHERE id = ?',
        (word('model', 200), word('provider', 200), private, word('origin', 40), row_id))
    if private:
        box = _arrived.get()
        if box is not None:
            box.append(row_id)          # an import is counting (arrivals(), below)
    # A file that says which Sapphire wrote the row: her id, or none (a file
    # from before ids). Never this Sapphire's own on another's row.
    oid = word('origin_id', 32)
    if oid or word('origin', 40):
        cursor.execute(f'UPDATE {table} SET origin = ? WHERE id = ?', (oid, row_id))


_arrived = ContextVar('mindpalace_private_arrivals', default=None)


def arrived(row_id):
    """A private mark an import made beside _apply_writer (a private card's
    fields landing on a card already here): counted like the rest."""
    box = _arrived.get()
    if box is not None:
        box.append(row_id)


@contextmanager
def arrivals():
    """Around anything that brings rows in from a file (a Mind export, a
    library zip): yields a list that gets an entry for every row that arrived
    marked for private models. _apply_writer is the one place such a mark
    arrives, so it is the one place that counts."""
    box = []
    tok = _arrived.set(box)
    try:
        yield box
    finally:
        _arrived.reset(tok)


def split_on_for(box) -> bool:
    """Rows kept for private models arrived in an install whose memory split
    is off (how a new install starts). They were hidden where they came from;
    here every model would read them, with nothing said. So the split is
    switched ON, and the caller says so: it only ever moves toward private,
    and one click in Settings > Behavior undoes it. True when it switched.
    Cannot switch = False and a loud line; the rows are in either way."""
    if not box or _private_filter_on():
        return False
    try:
        from core.routes.plugins import patch_plugin_settings
        patch_plugin_settings('mindpalace', {SPLIT_SETTING: True})
        logger.warning(f"[MINDPALACE] memory split switched ON: {len(box)} imported row(s) are kept for private "
                       f"models. The switch is in Settings > Behavior.")
        return True
    except Exception as e:
        logger.error(f"[MINDPALACE] {len(box)} imported row(s) are marked for private models and the memory "
                     f"split is OFF and could not be switched on ({e}): every model reads them")
        return False


def _writers_text(rows) -> str:
    """'qwen3 on Sapphire-Purple, 2 more on Sapphire-Blue' from (wr_model,
    origin_name) pairs: who wrote the rows a cloud reader was not given."""
    seen = {}
    for model, origin in rows:
        model = str(model or '').replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]
        who = (f"written by {model}" if model else "marked private") + (f" on {origin}" if origin else '')
        seen[who] = seen.get(who, 0) + 1
    return '; '.join(w + (f" ({n})" if len(seen) > 1 else '') for w, n in seen.items())


def _hidden_note(rows) -> str:
    """The line a cloud reader gets in place of private-model rows: a count
    and who wrote them, never content, ids or labels."""
    if not rows:
        return ''
    n = len(rows)
    return (f"\n\n{n} more matching memor{'y is' if n == 1 else 'ies are'} only available "
            f"on private models ({_writers_text(rows)}). Nothing to fetch from here.")


def _ledger(scope, actor, action, **kw):
    """One-line ledger seam for any write site (routes call pt._ledger too).
    Failure-isolated at both layers — the op never blocks on its own record."""
    try:
        from plugins.mindpalace.tools import ledger
        ledger.record(scope, actor, action, **kw)
    except Exception:
        pass


def _validate_layer(layer):
    """Return (layer_or_None, error_or_None). None layer = all layers (reads).
    Plugin layers validate only while registered — a dark layer's key is
    rejected here, which is exactly the 'no memory when off' contract."""
    if layer is None or layer == '':
        return None, None
    layer = str(layer).strip().lower()
    if layer not in LAYERS and layer not in _plugin_layers():
        return None, f"Unknown layer '{layer}'. Valid layers: {', '.join(_all_layer_keys())}."
    return layer, None


# ─── Dark layers (v1.1) ──────────────────────────────────────────────────────
# The durable `layers` table remembers every plugin layer that EVER existed
# (owner = plugin name). DARK = ever-existed minus currently-registered: the
# provider is disabled, its rows survive in mind.db, and every read path
# excludes them until re-enable. Cached per registry generation — zero cost
# when no plugin layers exist (the common case).



def _sync_layer_rows(cursor):
    """Upsert registered plugin layers into the durable table. num is
    cosmetic ordering (core layers own 0-4; plugins start at 100)."""
    from core import memory_layers
    n = 100
    for key, spec in memory_layers.get_layers().items():
        cursor.execute(
            "INSERT OR IGNORE INTO layers (key, num, label, owner, created) "
            "VALUES (?, ?, ?, ?, ?)",
            (key, n, spec['label'], spec['plugin_name'], _now()))
        n += 1


def _dark_layers():
    try:
        st = _store()
        from core import memory_layers
        gen = memory_layers.generation()
        if st.dark_cache is not None and st.dark_cache[0] == gen:
            return st.dark_cache[1]
        registered = set(memory_layers.get_layers())
        with _get_connection() as conn:
            cursor = conn.cursor()
            _sync_layer_rows(cursor)
            rows = cursor.execute(
                "SELECT key FROM layers WHERE owner != 'mindpalace'").fetchall()
            conn.commit()
        dark = frozenset(r[0] for r in rows) - registered
        st.dark_cache = (gen, dark)
        return dark
    except Exception as e:
        logger.warning(f"[MINDPALACE] Dark-layer check failed (treating as none): {e}")
        return frozenset()


def _dark_clause(alias='c'):
    """SQL fragment excluding dark plugin layers; ('', []) when none."""
    dark = _dark_layers()
    if not dark:
        return '', []
    ph = ','.join('?' * len(dark))
    return f"{alias}.layer NOT IN ({ph})", sorted(dark)


# ─── Public API (routes + import_tools) ──────────────────────────────────────

def get_scopes():
    try:
        with _get_connection() as conn:
            cursor = conn.cursor()
            # The pill says MEMORIES (the Memories tab's first number): rows
            # on the events layer she can read or unlock. Every row on every
            # layer — entity headlines, archived sheet versions, retired —
            # read as 1189 against a sheet that said 741 (2026-10-31).
            cursor.execute("SELECT scope, COUNT(*) FROM chunks WHERE layer = 'events' "
                           "AND json_extract(meta, '$.pruned_at') IS NULL "
                           "AND json_extract(meta, '$.superseded_at') IS NULL GROUP BY scope")
            counts = {row[0]: row[1] for row in cursor.fetchall()}
            cursor.execute('SELECT name FROM mind_scopes ORDER BY name')
            registered = [row[0] for row in cursor.fetchall()]
        all_scopes = set(registered) | set(counts.keys()) | {'default'}
        return [{"name": name, "count": counts.get(name, 0)} for name in sorted(all_scopes)]
    except Exception as e:
        logger.error(f"[MINDPALACE] Error getting scopes: {e}")
        return [{"name": "default", "count": 0}]


def status_summary(scope=None):
    """Mind-at-a-glance for the status plugin (get_self_info + the Status app),
    answered HERE because mind.db is ours: status used to run raw SQL against
    the classic v1 files (user/memory.db, user/knowledge.db), which import
    copies and never deletes, so a palace box reported ghost v1 counts as
    current (2026-09-11). Counts only — no content, and NO ledger watermark
    stamp: a status glance must never eat her "new since last read" window.
    Cheap by design (the Status app polls every 10s): every query rides an
    index; the dashboard/librarian helpers that scan rows are not used.
    scope=None → totals only (memory is off for this chat)."""
    out = {'scopes': {}, 'layers': {}, 'entities': 0, 'library_docs': 0,
           'current': None}
    try:
        if not _ensure_db():
            # CLOSED is not EMPTY: counts of zero read to her as "I have no memories".
            out['closed'] = not_open_words()
            return out
        dark_sql, dark_params = _dark_clause('c')
        with _get_connection() as conn:
            cur = conn.cursor()
            rows = cur.execute(
                'SELECT c.scope, c.layer, COUNT(*) FROM chunks c'
                + (f' WHERE {dark_sql}' if dark_sql else '')
                + ' GROUP BY c.scope, c.layer', dark_params).fetchall()
            for s, layer, n in rows:
                out['scopes'][s] = out['scopes'].get(s, 0) + n
                out['layers'][layer] = out['layers'].get(layer, 0) + n
            for (name,) in cur.execute('SELECT name FROM mind_scopes').fetchall():
                out['scopes'].setdefault(name, 0)
            out['scopes'].setdefault('default', 0)
            out['entities'] = cur.execute('SELECT COUNT(*) FROM entities').fetchone()[0]
            if scope:
                out['current'] = _scope_status(cur, scope, dark_sql, dark_params)
    except Exception as e:
        logger.warning(f"[MINDPALACE] status_summary failed: {e}")
        return out
    # Library (knowledge's v3 home) lives in its own DB; get_connection only
    # runs the idempotent schema script — no worker, no folder scan.
    try:
        from plugins.mindpalace.tools import library
        with library.get_connection() as conn:
            out['library_docs'] = conn.execute(
                'SELECT COUNT(*) FROM documents').fetchone()[0]
            if out['current'] is not None:
                out['current']['library_docs'] = conn.execute(
                    'SELECT COUNT(*) FROM documents WHERE scope = ?',
                    (scope,)).fetchone()[0]
    except Exception as e:
        logger.debug(f"[MINDPALACE] status_summary library count skipped: {e}")
    return out


def _scope_status(cur, scope, dark_sql, dark_params):
    """The current scope's block for status_summary. Counts only."""
    from datetime import timedelta

    def one(sql, params=()):
        return cur.execute(sql, params).fetchone()[0]

    week = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec='seconds')
    d = {
        'scope': scope,
        'events': one("SELECT COUNT(*) FROM chunks WHERE layer='events' AND scope=?", (scope,)),
        'events_7d': one("SELECT COUNT(*) FROM chunks WHERE layer='events' AND scope=? "
                         "AND created >= ?", (scope, week)),
        'entities': one("SELECT COUNT(*) FROM entities WHERE scope=?", (scope,)),
        'knowledge': one("SELECT COUNT(*) FROM chunks WHERE layer='knowledge' AND scope=?", (scope,)),
        'favorites': one("SELECT COUNT(*) FROM chunks WHERE scope=? AND favorite=1", (scope,)),
        'goals_active': 0, 'self_sections': 0, 'ledger_unread': 0,
        'global_overlay': 0, 'librarian': None,
    }
    # Goals + self-sheet: filtered in Python like goal_tools._top_level and
    # self_tools._current_sections (json_extract in a WHERE aborts the whole
    # SELECT on one malformed meta row). Both sets are small.
    for (meta,) in cur.execute("SELECT meta FROM chunks WHERE layer='goals' AND scope=?",
                               (scope,)).fetchall():
        try:
            m = json.loads(meta) if meta else {}
        except Exception:
            m = {}
        if (not m.get('progress_of') and not m.get('parent_goal')
                and (m.get('goal_status') or 'active') in ('active', 'in_progress')):
            d['goals_active'] += 1
    for (meta,) in cur.execute("SELECT meta FROM chunks WHERE layer='self' AND scope=? "
                               "AND label='self-sheet'", (scope,)).fetchall():
        try:
            m = json.loads(meta) if meta else {}
        except Exception:
            m = {}
        if m.get('section') and not m.get('superseded_at'):
            d['self_sections'] += 1
    # Unread ledger rows = the same window read_self shows, WITHOUT stamping it.
    row = cur.execute('SELECT last_read_ts FROM ledger_reads WHERE scope=?', (scope,)).fetchone()
    if row and row[0]:
        d['ledger_unread'] = one('SELECT COUNT(*) FROM ledger WHERE scope=? AND parent_id IS NULL '
                                 'AND ts > ?', (scope, row[0]))
    else:
        d['ledger_unread'] = one('SELECT COUNT(*) FROM ledger WHERE scope=? AND parent_id IS NULL',
                                 (scope,))
    if scope != 'global':   # what her reads overlay on top of this scope
        d['global_overlay'] = one("SELECT COUNT(*) FROM chunks c WHERE c.scope='global'"
                                  + (f' AND {dark_sql}' if dark_sql else ''), dark_params)
    # Librarian: master toggle mirrors librarian._enabled (fails toward off);
    # librarian_state is the librarian's table — absent until its first pass.
    enabled = False
    try:
        from core.plugin_loader import plugin_loader
        enabled = bool(plugin_loader.get_plugin_settings('mindpalace').get('librarian_enabled'))
    except Exception:
        pass
    last = None
    try:
        last = cur.execute('SELECT pass, last_pass FROM librarian_state WHERE scope=? '
                           'AND last_pass IS NOT NULL ORDER BY last_pass DESC LIMIT 1',
                           (scope,)).fetchone()
    except sqlite3.OperationalError:
        pass
    d['librarian'] = {'enabled': enabled,
                      'last_pass': last[0] if last else None,
                      'last_pass_at': last[1] if last else None}
    return d


def create_scope(name: str) -> bool:
    try:
        with _get_connection() as conn:
            cur = conn.execute("INSERT OR IGNORE INTO mind_scopes (name, created) VALUES (?, ?)",
                               (name, _now()))
            if cur.rowcount:
                # Birth line — the first entry of every scope's ledger.
                # rowcount gates it: ensure-exists re-creates stay silent.
                _ledger(name, _added_by(), 'saved', layer='scopes', target=name,
                        summary=f'scope "{name}" created', cursor=cur)
            conn.commit()
        return True
    except Exception as e:
        logger.error(f"[MINDPALACE] Failed to create scope '{name}': {e}")
        return False


def delete_scope(name: str) -> dict:
    """Delete a mind scope and ALL its chunks/entities. Old-system data unaffected."""
    if name == 'default':
        return {"error": "Cannot delete the default scope"}
    try:
        with _get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT COUNT(*) FROM chunks WHERE scope = ?', (name,))
            count = cursor.fetchone()[0]
            # Edges referencing this scope's chunks/entities go too.
            cursor.execute('''
                DELETE FROM edges WHERE
                    (src_type = 'chunk'  AND src_id IN (SELECT id FROM chunks   WHERE scope = ?)) OR
                    (dst_type = 'chunk'  AND dst_id IN (SELECT id FROM chunks   WHERE scope = ?)) OR
                    (src_type = 'entity' AND src_id IN (SELECT id FROM entities WHERE scope = ?)) OR
                    (dst_type = 'entity' AND dst_id IN (SELECT id FROM entities WHERE scope = ?))
            ''', (name, name, name, name))
            try:
                # The days it holds are remembered as deleted (a date and a
                # stamp each, no words), and the ones deleted by hand stay
                # remembered. The marks used to be cleared here, "a new scope
                # starts clean": but the chats still set to this scope kept
                # their day summaries, and recorded every one of them again at
                # the next start, the hand-deleted ones too. A deleted scope
                # stays empty until a chat writes a NEW day (Krem, 2026-12-10).
                from plugins.mindpalace.tools import daily
                daily.mark_gone(cursor, name)
            except Exception as e:
                logger.warning(f"[MINDPALACE] delete_scope: its days were not marked deleted: {e}")
            cursor.execute('DELETE FROM chunks WHERE scope = ?', (name,))
            cursor.execute('DELETE FROM chunks_trash WHERE scope = ?', (name,))      # "ALL of it goes": its trash too
            cursor.execute('DELETE FROM entities WHERE scope = ?', (name,))
            cursor.execute('DELETE FROM mind_scopes WHERE name = ?', (name,))
            registered = cursor.rowcount
            # The scope-delete contract is "ALL of it goes" — ledger summaries
            # carry content previews, so they go too. This is the ONE place
            # ledger rows die; the ledger module itself stays append-only.
            cursor.execute('DELETE FROM ledger WHERE scope = ?', (name,))
            cursor.execute('DELETE FROM ledger_reads WHERE scope = ?', (name,))
            try:   # its classic rows read NEW on the Import tab again, quietly
                from plugins.mindpalace.tools import import_tools
                import_tools.forget_seen(cursor, name)
                import_tools.mute_scope(cursor, name)
            except Exception as e:
                logger.warning(f"[MINDPALACE] delete_scope: import_seen reset skipped: {e}")
            # Death row lands in 'default' — the razed scope's ledger just
            # went with it, and whole-scope deletion is exactly the change
            # tamper evidence must survive. Same transaction as the raze
            # (scout find 2026-07-22): a crash can't separate the deletion
            # from its record. Phantom deletes (nothing existed) stay silent.
            if count or registered:
                _ledger('default', _added_by(), 'deleted', layer='scopes',
                        target=name, cursor=cursor,
                        summary=f'scope "{name}" deleted — {count} memories razed')
            conn.commit()
        logger.info(f"[MINDPALACE] Deleted scope '{name}' with {count} chunks")
        # The library side goes WITH the mind side — documents, vectors,
        # jobs, and source files would otherwise orphan forever (delete_scope
        # only razed mind.db before 2026-07-18).
        lib_docs = 0
        try:
            from plugins.mindpalace.tools import library
            lib_docs = library.delete_scope_library(name)
        except Exception as e:
            logger.warning(f"[MINDPALACE] library teardown for scope "
                           f"'{name}' failed: {e}")
        # Sweep chats whose settings still point at the deleted scope — the
        # memory_scope settings key is shared with the classic plugin (only one
        # is ever active), so the sweep is correct for whichever owns it now.
        # ...and whoever held it as their PEOPLE scope: the palace's people
        # picker lists these same names, and its people are gone with the
        # scope too. A holder that kept the dead name answered nobody to the
        # email and phone whitelists, and got the old name's people back if
        # the scope was ever made again (hunt on the 3I cut).
        for key in ('memory_scope', 'people_scope'):
            try:
                from core.chat.scope_cleanup import sweep_orphaned_scope_ref
                sweep_orphaned_scope_ref(key, name)
            except Exception as e:
                logger.warning(f"[MINDPALACE] {key} sweep after delete failed: {e}")
        return {"deleted_count": count, "library_docs_deleted": lib_docs}
    except Exception as e:
        logger.error(f"[MINDPALACE] Failed to delete scope '{name}': {e}")
        return {"error": str(e)}


def scope_resident(scope: str) -> dict:
    """Per-scope residency (Self page Resident strip): which prompt speaks
    as this scope's resident, an optional model override, and the librarian
    passes this scope opted into. DEFAULT: nothing — a new scope is never
    tended until someone flips its pills. Fails toward empty (silent-default
    invariant: no scope inherits another resident's voice on error)."""
    empty = {'prompt': None, 'provider': None, 'model': None, 'passes': {},
             'watched_prompt': None, 'prompt_ledger': True, 'charters': {}}
    try:
        if not _ensure_db():
            return empty
        with _get_connection() as conn:
            row = conn.execute('SELECT prompt, provider, model, lib_passes, '
                               'watched_prompt, prompt_ledger, charters '
                               'FROM mind_scopes WHERE name = ?',
                               (scope,)).fetchone()
        if not row:
            return empty
        passes = {}
        if row[3]:
            try:
                passes = {k: bool(v) for k, v in (json.loads(row[3]) or {}).items()}
            except Exception:
                passes = {}
        charters = {}
        if row[6]:
            try:
                charters = {str(k): str(v) for k, v
                            in (json.loads(row[6]) or {}).items()}
            except Exception:
                charters = {}
        return {'prompt': row[0] or None, 'provider': row[1] or None,
                'model': row[2] or None, 'passes': passes,
                'watched_prompt': row[4] or None,
                'prompt_ledger': row[5] != '0', 'charters': charters}
    except Exception as e:
        logger.warning(f"[MINDPALACE] scope_resident('{scope}') failed: {e}")
        return empty


def set_scope_resident(scope: str, prompt=None, provider=None, model=None,
                       passes=None, watched_prompt=None,
                       prompt_ledger=None, charters=None) -> bool:
    """Upsert residency fields. None leaves a field untouched; '' clears
    prompt/model/watched_prompt. `passes` replaces the whole opt-in dict.
    `prompt_ledger` takes a bool: False stores '0' (recording off).
    `charters` replaces the whole per-scope charter-override dict (v2.1);
    empty-string values drop out — an empty dict clears the column."""
    try:
        if not _ensure_db():
            return False
        with _get_connection() as conn:
            cur = conn.cursor()
            cur.execute("INSERT OR IGNORE INTO mind_scopes (name, created) "
                        "VALUES (?, ?)", (scope, _now()))
            if provider is not None or model is not None:
                # The pair rule (2026-10-07): provider and model are ONE value
                # — a provider change drops the model, and a model never lands
                # beside a blank (auto) provider. Same rule as chat pins and
                # tasks (core.chat.llm_providers.resolve); before this only
                # the browser's change handler kept the row coherent.
                from core.chat.llm_providers.resolve import normalize_pair_patch
                row = cur.execute("SELECT provider, model FROM mind_scopes "
                                  "WHERE name = ?", (scope,)).fetchone()
                patch = {}
                if provider is not None:
                    patch['provider'] = str(provider).strip()
                if model is not None:
                    patch['model'] = str(model).strip()
                patch = normalize_pair_patch(
                    {'provider': row[0] if row else None,
                     'model': row[1] if row else None},
                    patch, key='provider', model_key='model')
                provider = patch.get('provider', provider)
                model = patch.get('model', model)
            sets, vals = [], []
            if prompt is not None:
                sets.append('prompt = ?')
                vals.append(str(prompt).strip() or None)
            if provider is not None:
                sets.append('provider = ?')
                vals.append(str(provider).strip() or None)
            if model is not None:
                sets.append('model = ?')
                vals.append(str(model).strip() or None)
            if passes is not None:
                clean = {str(k): bool(v) for k, v in (passes or {}).items()}
                sets.append('lib_passes = ?')
                vals.append(json.dumps(clean))
            if watched_prompt is not None:
                sets.append('watched_prompt = ?')
                vals.append(str(watched_prompt).strip() or None)
            if prompt_ledger is not None:
                sets.append('prompt_ledger = ?')
                vals.append('1' if prompt_ledger else '0')
            if charters is not None:
                clean_ch = {str(k): str(v) for k, v in (charters or {}).items()
                            if str(v).strip()}
                sets.append('charters = ?')
                vals.append(json.dumps(clean_ch, ensure_ascii=False)
                            if clean_ch else None)
            if sets:
                cur.execute(f"UPDATE mind_scopes SET {', '.join(sets)} "
                            f"WHERE name = ?", vals + [scope])
            conn.commit()
        return True
    except Exception as e:
        logger.error(f"[MINDPALACE] set_scope_resident('{scope}') failed: {e}")
        return False


def _resolve_entity_name(name: str, scope: str) -> tuple:
    """(canonical_name, receipt_note) for a save's entity= parameter.

    Exact name OR nickname → that entity's canonical name: a nickname on the
    card is the user saying "same person", so entity='sam' lands on Samantha
    instead of minting a twin. A NEW name that merely contains a known
    name/nickname ('sam username') stays new — the note asks "did you
    mean …?" with that entity's nicknames so she can re-save under the right
    name, and the People tab can merge. Never blocks the save (2026-09-08)."""
    try:
        from plugins.mindpalace.tools import metadata as md
        with _get_connection() as conn:
            arows = md.entity_aliases(conn.cursor(), scope)
        amap = md.alias_map(arows)
        pair = amap.get(name.lower())
        if pair:
            canon = pair[1]
            if canon.lower() != name.lower():
                return canon, f" '{name}' is a nickname of {canon} — saved under {canon}."
            return canon, ''
        hits = md.match_entities(name, [a for _, _, a in arows])
        seen, cands = set(), []
        for h in hits:
            p = amap.get(h.lower())
            if not p or p[0] in seen:
                continue
            seen.add(p[0])
            nicks = [a for eid, c, a in arows if eid == p[0] and a != c]
            cands.append(p[1] + (f" (nicknames {', '.join(nicks)})" if nicks else ''))
        if cands:
            return name, (f" New entity '{name}' created. Did you mean "
                          f"{' or '.join(cands[:3])}? If so, save under that "
                          f"name; the People tab can merge the two.")
        return name, ''
    except Exception as e:
        logger.warning(f"[MINDPALACE] entity name resolution skipped: {e}")
        return name, ''


def _list_entities(scope: str, kind: str = None, limit: int = 50) -> tuple:
    """Roster for the AI. Brief line per entity across all kinds; with a
    kind, that kind's filled-in template fields too. Read-only — merge and
    delete stay UI verbs."""
    try:
        from plugins.mindpalace.tools import templates as tpl
        kind = (kind or '').strip().lower() or None
        kinds = tpl.valid_kinds()
        if kind and kind not in kinds:
            return f"Unknown kind '{kind}'. Kinds: {', '.join(sorted(kinds))}.", False
        try:
            limit = max(1, min(int(limit or 50), 200))
        except (TypeError, ValueError):
            limit = 50
        with _get_connection() as conn:
            gate = _private_sql('e.wr_private')
            q = ("SELECT e.id, e.name, e.kind, e.meta, e.mentions, "
                 "(SELECT COUNT(*) FROM chunks c WHERE c.entity_id = e.id"
                 + (" AND c.wr_private = 0" if gate else '') + "), "
                 # a visible card whose facts a private model wrote: she is told they are there
                 + ("(SELECT COUNT(*) FROM chunks c WHERE c.entity_id = e.id AND c.wr_private = 1 "
                    "AND c.private_key IS NULL AND json_extract(c.meta, '$.pruned_at') IS NULL "
                    "AND json_extract(c.meta, '$.superseded_at') IS NULL) "
                    if gate else "0 ") +
                 "FROM entities e WHERE e.scope IN (?, 'global')"
                 + (f" AND {gate}" if gate else ''))
            params = [scope]
            if kind:
                q += " AND LOWER(COALESCE(e.kind, '')) = ?"
                params.append(kind)
            q += " ORDER BY e.mentions DESC, e.name COLLATE NOCASE LIMIT ?"
            params.append(limit + 1)
            rows = conn.execute(q, params).fetchall()
            kept = 0
            if gate:
                kq = "SELECT COUNT(*) FROM entities e WHERE e.scope IN (?, 'global') AND e.wr_private = 1"
                kept = conn.execute(kq + (" AND LOWER(COALESCE(e.kind, '')) = ?" if kind else ''),
                                    [scope] + ([kind] if kind else [])).fetchone()[0]
        kept_note = (f"\n{kept} more {'is' if kept == 1 else 'are'} only available on "
                     f"private models.") if kept else ''
        more = len(rows) > limit
        rows = rows[:limit]
        if not rows:
            return (f"No {kind + ' ' if kind else ''}entities in this scope yet." + kept_note), True
        fields = []
        if kind:
            t = tpl.get_templates().get(kind) or {}
            fields = [(f['key'], f['label']) for f in t.get('fields', [])
                      if f.get('type') != 'bool' and f.get('key') != 'nicknames']
        lines = [f"{len(rows)}{'+' if more else ''} {kind + ' ' if kind else ''}"
                 f"entit{'y' if len(rows) == 1 and not more else 'ies'} in this scope:"]
        for eid, name, ekind, meta_raw, mentions, nfacts, nkept in rows:
            try:
                f = (json.loads(meta_raw or '{}') or {}).get('fields') or {}
            except Exception:
                f = {}
            nicks = ' '.join(str(f.get('nicknames') or '').split())
            head = name + (f" ({ekind})" if ekind and not kind else '')
            bits = ([f"aka {nicks}"] if nicks else []) + [f"{nfacts} fact{'s' if nfacts != 1 else ''}"]
            if nkept:
                bits.append(f"{nkept} more only on private models")
            lines.append(f"• {head} — {', '.join(bits)}")
            for key, label in fields:
                val = ' '.join(str(f.get(key) or '').split())
                if val and val.lower() not in ('false', 'none'):
                    lines.append(f"    {label}: {val[:160]}{'…' if len(val) > 160 else ''}")
        if more:
            lines.append(f"…more not shown — raise limit (max 200).")
        return "\n".join(lines) + kept_note, True
    except Exception as e:
        logger.error(f"[MINDPALACE] list_entities failed: {e}")
        return f"Failed to list entities: {e}", False


def upsert_entity(cursor, name: str, scope: str, kind: str = None, imported: bool = False) -> int:
    """Find-or-create an entity by (name NOCASE, scope) on an open cursor.
    Returns entity id. Shared with import_tools (imported: a new entity is
    stamped as arriving from elsewhere, public, not as the turn's own)."""
    cursor.execute(
        'SELECT id FROM entities WHERE name = ? COLLATE NOCASE AND scope = ?',
        (name, scope)
    )
    row = cursor.fetchone()
    if row:
        if kind:
            cursor.execute('UPDATE entities SET kind = COALESCE(kind, ?), updated = ? WHERE id = ?',
                           (kind, _now(), row[0]))
        return row[0]
    now = _now()
    cursor.execute(
        'INSERT INTO entities (name, scope, kind, created, updated) VALUES (?, ?, ?, ?, ?)',
        (name.strip(), scope, kind, now, now)
    )
    eid = cursor.lastrowid
    _stamp_writer(cursor, eid, table='entities', imported=imported)
    return eid


# ─── A private card and a cloud model's fact (2026-12-10) ────────────────────
# A card a private model makes is private, and with it (the person rule)
# every fact filed there. So a cloud model that was later told of the same
# person filed its fact on a card it is not shown: private with the card,
# and never seen again by the model that saved it. Now that fact is kept as
# an ordinary memory and the receipt says why.
# The card itself is released by ONE door only, the person's switch in the
# app (routes/browse.py, set_entity_private): each fact is then back on its
# own writer's mark. A version of this that shared the card by itself, once
# a cloud model named it, was built and taken out the same day: it made a
# private thing public with nobody asking (a fact restored from the trash
# came back public, an import lost the person's pin, and a cloud model could
# share a card by guessing a name).

def _card_kept(cursor, name, scope) -> bool:
    """Is the card a fact under this name would be filed on (upsert_entity's
    own lookup: this name, this scope) one kept for private models?"""
    r = cursor.execute('SELECT wr_private FROM entities WHERE name = ? COLLATE NOCASE AND scope = ?',
                       (name, scope)).fetchone()
    return bool(r and r[0])


# ─── Formatting ──────────────────────────────────────────────────────────────

def _to_user_tz(timestamp_str: str):
    """(timestamp in the user's zone, now in the user's zone)."""
    # The person's clock (core/clock.py): a zone they chose, or this
    # computer's own when none was ever chosen (the default "UTC" was taken
    # literally: an evening memory showed the next day's date).
    try:
        from core import clock
        user_tz = clock.zone()
    except Exception:
        user_tz = None
    ts = datetime.fromisoformat(timestamp_str)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if user_tz is None:
        return ts.astimezone(), datetime.now().astimezone()
    return ts.astimezone(user_tz), datetime.now(user_tz)


def _fmt_day(timestamp_str: str, with_year: bool = True) -> str:
    """'Sep 8 2026'. Built by hand: no %-d (Windows strftime), ASCII month
    (cp1252 consoles)."""
    try:
        ts, _ = _to_user_tz(timestamp_str)
        return f"{ts.strftime('%b')} {ts.day}" + (f" {ts.year}" if with_year else "")
    except Exception:
        return ""


def _format_time_ago(timestamp_str: str, absolute_after: int = 14) -> str:
    """Relative while fresh ('3d ago'); the calendar day once older than
    `absolute_after` days ('Jan 9'), with the year past 365 ('Jan 9 2025').
    A bare '128d ago' hid that every memory is already dated, so she wrote
    today's date into the text (Krem, 2026-09-08). None = relative forever
    (the goals list converts to weeks itself)."""
    try:
        ts, now = _to_user_tz(timestamp_str)
        diff = now.astimezone(timezone.utc) - ts     # same zone on both would subtract wall clocks, an hour off across DST
        days, hours, minutes = diff.days, diff.seconds // 3600, (diff.seconds % 3600) // 60
        if absolute_after is not None and days >= absolute_after:
            return _fmt_day(timestamp_str, with_year=days > 365)
        if days > 0:
            return f"{days}d ago"
        elif hours > 0:
            return f"{hours}h ago"
        elif minutes > 0:
            return f"{minutes}m ago"
        return "just now"
    except Exception:
        return ""


def _format_chunk(row_id, content, created, label, layer, entity_name=None):
    """[42] (2d ago) content  /  [7] (1d ago) [entities:Krem] content
    The [id] marker is part of the conversational contract (delete_memory).
    Events is THE layer since the self retirement — the tag marks the
    exception, not the norm (it was 4 tokens on every wake line; Krem's
    trim, 2026-07-27)."""
    time_ago = _format_time_ago(created)
    time_str = f" ({time_ago})" if time_ago else ""
    if entity_name:
        layer_tag = f" [{layer}:{entity_name}]"
    elif layer and layer != 'events':
        layer_tag = f" [{layer}]"
    else:
        layer_tag = ""
    label_str = f" [{label}]" if label else ""
    return f"[{row_id}]{time_str}{layer_tag}{label_str} {content}"


def _parse_labels(label) -> list:
    if not label:
        return []
    return [l.strip().lower() for l in label.split(',') if l.strip()]


def _label_clause(labels, col='c.label'):
    """(sql, params): rows whose label is one of `labels`, or holds one as a
    PART. A save keeps "work, urgent" as ONE label while a filter splits on
    commas, so such a memory was found by neither `work` nor `urgent` nor the
    pair (2026-12). Read side only: no stored label is touched. The stored
    text is compared with the spaces around its commas taken out, wrapped in
    commas, so `work` never matches `homework`."""
    like = lambda l: '%,' + l.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + ',%'
    packed = f"(',' || replace(replace(lower({col}), ', ', ','), ' ,', ',') || ',')"
    return ('(' + ' OR '.join([f"{packed} LIKE ? ESCAPE '\\'"] * len(labels)) + ')',
            [like(l) for l in labels])


def _knowledge_search_cap() -> int:
    """Chunks-per-document cap for MIXED searches (plugin setting, clamp 1-10)."""
    try:
        from core.plugin_loader import plugin_loader
        v = int(plugin_loader.get_plugin_settings('mindpalace')
                .get('knowledge_search_chunks', 2))
        return min(max(v, 1), 10)
    except Exception:
        return 2


def _cap_knowledge_rows(rows, cap):
    """A whole book in L3 is hundreds of sub-chunks sharing one source group —
    without this, one document floods every mixed search. Keeps the best `cap`
    rows per knowledge document (group = source, else label); other layers
    pass through untouched. Explicit layer='knowledge' searches skip this —
    that's the dig-deeper path."""
    kn_ids = [r[0] for r in rows if r[4] == 'knowledge']
    if not kn_ids:
        return rows
    marks = ','.join('?' * len(kn_ids))
    with _get_connection() as conn:
        meta_rows = conn.cursor().execute(
            f"SELECT id, source, label, chunk_index FROM chunks "
            f"WHERE id IN ({marks})", kn_ids).fetchall()
    # Group = source (imports), else label (UI/tool saves). Standalone chunks
    # with neither are their own group — small one-off notes never cap each other.
    groups = {cid: (src or lab or ('' if cidx is not None else f'#{cid}'))
              for cid, src, lab, cidx in meta_rows}
    seen, out = {}, []
    for r in rows:
        if r[4] == 'knowledge':
            g = groups.get(r[0], '')
            seen[g] = seen.get(g, 0) + 1
            if seen[g] > cap:
                continue
        out.append(r)
    return out


def _sanitize_fts_query(query: str, use_or=False, use_prefix=False) -> str:
    sanitized = re.sub(r'[^\w\s"*]', ' ', query)
    sanitized = re.sub(r'\s+', ' ', sanitized).strip()
    if not sanitized or '"' in sanitized:
        return sanitized
    terms = sanitized.split()
    if use_prefix:
        terms = [t + '*' if not t.endswith('*') else t for t in terms]
    if use_or and len(terms) > 1:
        return ' OR '.join(terms)
    return ' '.join(terms)


def _read_filters(scope, labels, private_key, layer, hidden=False, span=None):
    """Shared WHERE fragments for the AI read paths (search cascade, recents,
    the wake pulls): scope overlay + private gate + optional layer + optional
    labels. Returns (sql, params) to AND together. The private-model gate
    rides here (reader_private); hidden=True flips it to select exactly the
    rows this reader is NOT given, for the count in _hidden_note. Archived self-sheet
    versions (meta.superseded_at) are excluded HERE — the becoming-history
    lives in the section 📜 trail, not in reads (Krem's ruling 2026-07-16);
    current sheet sections remain searchable. span = (from, before) on
    `created` (the `day` argument). An all-layer read leaves the daily layer
    out: a day's summary retells memories that are already here, so search
    shows days in a block of their own and the recents feed never holds them."""
    scope_sql, scope_params = _scope_condition(scope, 'c.scope')
    pk_sql, pk_params = _private_key_clause(private_key, 'c.private_key')
    sql = [scope_sql, pk_sql,
           "json_extract(c.meta, '$.superseded_at') IS NULL",
           # Legacy knowledge chunks copied into the Library are excluded
           # from palace reads (the Library block serves them) — rows stay,
           # nothing deleted, v1 unaffected (it never reads mind.db).
           "json_extract(c.meta, '$.library_migrated') IS NULL"]
    params = scope_params + pk_params
    if hidden:
        sql.append(_private_chunk('c'))
    elif not reader_private():
        sql.append('NOT ' + _private_chunk('c'))
    if layer:
        sql.append('c.layer = ?')
        params.append(layer)
    else:
        sql.append("c.layer != 'daily'")
        # All-layer reads exclude dark plugin layers (named layers already
        # died at _validate_layer if dark).
        dark_sql, dark_params = _dark_clause('c')
        if dark_sql:
            sql.append(dark_sql)
            params.extend(dark_params)
    if span and layer == 'daily':
        # A day's rows carry the day they are OF in `label`: exact whatever
        # the time zone was or becomes, and an index serves it.
        sql.append('c.label >= ? AND c.label <= ?')
        params.extend(span[2:4])
    elif span:
        sql.append('c.created >= ? AND c.created < ?')
        params.extend(span[:2])
    if labels:
        clause, more = _label_clause(labels)
        sql.append(clause)
        params.extend(more)
    return ' AND '.join(sql), params


PRIVATE_MODEL_ROW = ("Memory [{}] is kept for private models and was not {}: "
                     "this model is not marked private.")

SELECT_CHUNK = ('SELECT c.id, c.content, c.created, c.label, c.layer, e.name '
                'FROM chunks c LEFT JOIN entities e ON c.entity_id = e.id ')


# ─── Core operations ─────────────────────────────────────────────────────────

def _save_memory(content: str, scope: str, layer: str = None, entity: str = None,
                 label: str = None, favorite: bool = False, private_key: str = None,
                 chunk_index: int = None, added_by: str = None, meta_extra: dict = None,
                 source: str = None, when: str = None, private: bool = False) -> tuple:
    # private: the person, in the app, keeps this row for private models from
    # its first moment (the "local models only" tick on a card). It can only
    # mark: False leaves the stamp to the writer's provider, as ever.
    # added_by/meta_extra/source are the layer_api seam (plugin-authored
    # writes): provenance marker, custom meta fields, and the sync
    # reconciliation key (chunks.source = e.g. a vault note path).
    try:
        if not content or not content.strip():
            return "Cannot save empty memory.", False
        # `when` (2026-10-30): the one date this memory is a PLAN for — her
        # explicit intent, which the regex floor cannot read from words.
        # Validated before any write so a refusal leaves nothing behind.
        when_iso, when_note = None, ''
        if when is not None and str(when).strip():
            from plugins.mindpalace.tools import temporal
            when_iso, err = temporal.parse_when(when, _now())
            if err:
                # The memory is worth more than its date: save it and say
                # what to do (a refusal lost whole saves under small
                # models that reported "saved" anyway, 2026-10-31).
                when_iso = None
                when_note = (f" when {err} — the memory is saved without a plan "
                             f"date; update_memory(id, when='YYYY-MM-DD') sets one.")
        # Over-cap content is trimmed at a word boundary and saved anyway;
        # the receipt says what was cut. Knowledge is exempt — the Library
        # chunks for itself.
        dropped = ''
        if (layer or '').strip().lower() != 'knowledge':
            content, dropped = _trim_to_cap(content)

        layer, err = _validate_layer(layer)
        if err:
            return err, False
        if layer in READ_ONLY_LAYERS:
            return DAILY_READ_ONLY.format("Save this to events (the default) instead."), False
        layer = layer or 'events'
        self_note = ''
        if layer == 'self':
            # The self layer retired as a free-note bucket (2026-07-26):
            # identity lives on the sheet. Her save contract keeps working —
            # the note lands in memories with its label, and the response
            # points her at update_self for actual identity edits.
            layer = 'events'
            self_note = (" Note: the self layer retired — this landed in "
                         "memories. Identity edits go through update_self.")
        entity = entity.strip() if (entity and entity.strip()) else None
        if layer == 'entities' and not entity:
            return "Saving to the entities layer requires an entity name (person/place/thing).", False
        entity_note = ''
        if layer == 'entities':
            entity, entity_note = _resolve_entity_name(entity, scope)
        # A private card does not exist for this turn's model (or for an API
        # key or MCP client, which the door runs as a stranger), and its fact
        # was filed there all the same (_card_kept, above). It is kept as an
        # ordinary memory and the receipt says why.
        kept_card = None
        if layer == 'entities' and cloud_turn():
            with _get_connection() as conn:
                if _card_kept(conn.cursor(), entity, scope):
                    layer, kept_card = 'events', entity
        if layer == 'knowledge':
            # v3: knowledge lives in the Library. Her save contract keeps
            # working — label (or the first words) titles the note. No 512
            # split, no chunk row; the library chunks for itself.
            from plugins.mindpalace.tools import library
            content = content.strip()
            title = (label or '').strip() or (
                content if len(content) <= 60
                else content[:60].rsplit(' ', 1)[0])
            doc_id, lib_err = library.import_note(
                scope, title, content, added_by=added_by or _added_by(),
                importance='med', private_key=private_key)
            if lib_err:
                return lib_err, False
            _publish_mind('knowledge', scope, 'save')   # Library tab freshness
            return (f"Saved to the library: [doc {doc_id}] {title} "
                    f"(search finds it; read_document({doc_id}) opens it)"
                    + (" Note: library notes carry no plan date — `when` was "
                       "ignored; a plan belongs in memories." if when else "")), True

        with _get_connection() as conn:
            count = conn.execute(
                'SELECT COUNT(*) FROM chunks WHERE scope = ? AND layer = ?', (scope, layer)
            ).fetchone()[0]
        if count >= MAX_CHUNKS_PER_SCOPE_LAYER:
            return (f"Layer '{layer}' in scope '{scope}' is at the row limit "
                    f"({MAX_CHUNKS_PER_SCOPE_LAYER:,}). Delete some memories first."), False

        content = content.strip()
        stamp_note = ''
        if layer == 'events' and _strip_stamps_enabled():
            from plugins.mindpalace.tools import temporal
            content, stamp = temporal.strip_stamp(content, _now())
            if stamp:
                stamp_note = (f" Dropped the leading date ({stamp}) — the save "
                              f"time carries the day; write the text only.")
        label = label.strip().lower() if label else None
        private_key = private_key.strip() if (private_key and private_key.strip()) else None
        favorite = bool(favorite)
        # Favorite is the qualitative lever she controls; the number stays
        # behind the curtain. >0.9 = the never-fades band.
        importance = 0.95 if favorite else None

        embedding_blob = None
        embedding_provider = None
        embedding_dim = None
        embed_failed_mid_session = False
        embedder = _get_embedder()
        if embedder.available:
            embs = embedder.embed([content], prefix='search_document')
            if embs is not None:
                from core.embeddings import stamp_embedding
                embedding_blob, embedding_provider, embedding_dim = stamp_embedding(embs[0], embedder)
            else:
                # this turn's privacy held the text back: the row says so and
                # no sweep sends it to a far embedder (see "kept near" above)
                from core.embeddings import kept_stamp
                embedding_provider = kept_stamp(embedder)
                embed_failed_mid_session = embedding_provider is None
                if embed_failed_mid_session:
                    logger.warning("[MINDPALACE] Embed returned None during save — "
                                   "row stored with NULL vector, re-embedded on next search.")

        now = _now()
        with _get_connection() as conn:
            cursor = conn.cursor()
            # Plugin layer: stamp its durable row in the same txn. The durable
            # table must know every layer that ever held content — that memory
            # is what makes dark-layer exclusion work after the provider is
            # disabled, even if no read ever ran while it was registered.
            if layer in _plugin_layers():
                try:
                    _sync_layer_rows(cursor)
                except Exception:
                    pass
            entity_id = None
            tier = None
            if layer == 'entities':
                entity_id = upsert_entity(cursor, entity, scope)
                tier = 2  # facts; headlines (tier 1) are librarian/import territory

            # Tier A metadata + entity-match edge seeding — mechanical, never
            # blocks the save (failure degrades to a thinner meta row).
            meta = {}
            matched, mention_ids = [], []
            # `entity=` on a memory that is NOT a fact row (any layer but
            # entities): she is saying who it is about. Until 2026-12 that
            # name was only kept OUT of the links (the rule below, made for
            # fact rows), so the memory was tied to nobody while its receipt
            # and the ledger said "entity: NAME". Now it is linked to that
            # card when there is one, and the receipt says so when there is
            # not. No card is made here: layer=entities does that.
            about = None            # (id, canonical name) of the card it is about
            looked = False          # the cards were read: "no card by that name" may be said
            try:
                from plugins.mindpalace.tools import metadata as md
                arows = md.entity_aliases(cursor, scope)
                amap = md.alias_map(arows)
                looked = True
                hits = md.match_entities(content, [a for _, _, a in arows])
                exclude = {h.lower() for h in hits}
                own = entity if layer == 'entities' else None     # the card this row is a fact OF
                if entity and layer != 'entities':
                    about = amap.get(entity.lower())
                if own or about:
                    exclude.add(entity.lower())
                # Resolve aliases → (id, canonical), dedup per entity, drop the
                # own entity (covered by the entity_id column — no self-edge,
                # no "linked:" echo of the entity just named).
                seen_ids, mention_ids, matched = set(), [], []
                if about:                                       # first: the one she named, in the text or not
                    seen_ids.add(about[0])
                    mention_ids.append(about[0])
                    matched.append(about[1])
                for h in hits:
                    pair = amap.get(h.lower())
                    if not pair or pair[0] in seen_ids:
                        continue
                    if own and pair[1].lower() == own.lower():
                        continue
                    seen_ids.add(pair[0])
                    mention_ids.append(pair[0])
                    matched.append(pair[1])
                meta = md.save_meta(content, exclude_names=exclude)
            except Exception as e:
                logger.warning(f"[MINDPALACE] Metadata stamping failed (save continues): {e}")
                if in_private_turn():
                    meta['chat'] = PRIVATE_CHAT      # the mark survives a failed stamping
            meta['added_by'] = added_by or _added_by()   # always lands, even on meta failure
            if when_iso:
                meta['when'], meta['when_src'] = when_iso, 'ai'
                if when_iso not in (meta.get('event_dates') or []):
                    meta['event_dates'] = (meta.get('event_dates') or []) + [when_iso]
                    meta.setdefault('event_date_src', 'ai')
            if meta_extra:
                try:
                    meta['fields'] = {**meta.get('fields', {}), **meta_extra}
                except Exception:
                    pass
            meta_json = json.dumps(meta, ensure_ascii=False)

            cursor.execute(
                'INSERT INTO chunks (layer, scope, content, entity_id, tier, label, '
                'favorite, importance, private_key, meta, created, updated, '
                'embedding, embedding_provider, embedding_dim, chunk_index, source) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (layer, scope, content, entity_id, tier, label,
                 1 if favorite else 0, importance, private_key, meta_json, now, now,
                 embedding_blob, embedding_provider, embedding_dim, chunk_index, source)
            )
            chunk_id = cursor.lastrowid
            _stamp_writer(cursor, chunk_id, private=True if private is True else None)
            if mention_ids:
                try:
                    md.seed_edges(cursor, chunk_id, mention_ids, now)
                except Exception as e:
                    logger.warning(f"[MINDPALACE] Edge seeding failed (save continues): {e}")
            _ledger(scope, 'system' if added_by else meta.get('added_by', 'ai'),
                    'saved', layer=layer,
                    target=chunk_id, cursor=cursor,
                    summary=(f"saved to {layer}"
                             # the name only where the row is really tied to it
                             + (f" ({about[1] if about else entity})" if entity and (layer == 'entities' or about) else '')
                             # keyed rows: no content preview — the ledger
                             # tail rides read_self into system prompts
                             # (negspace K3, 2026-08-31)
                             + (": [keyed]" if private_key else
                                f": \"{content[:60]}{'…' if len(content) > 60 else ''}\"")))
            conn.commit()

        if embedding_blob is None and embedding_provider is None:
            # No vector and not kept near: the sweep must look again. That was
            # done only when an embed FAILED; with the embedder DOWN at the
            # save (still loading, or its server away) nothing reopened the
            # latch, so the memory had no vector until a restart (2026-12).
            # The edit path has done this since 2026-11-26 (_reembed_row). A
            # row a private turn wrote keeps its mark: the sweep holds it back
            # from a far embedder ("kept near", above).
            reset_backfill_latch()

        _publish_mind(layer, scope, 'save')

        # The day rides the receipt so she sees the system dated it — the
        # cue that stops her stamping today's date into the text.
        bits = [f"ID: {chunk_id}", _fmt_day(now), f"layer: {layer}"]
        if entity and layer == 'entities':
            bits.append(f"entity: {entity}")
        elif kept_card:
            bits.append(f"not filed on '{kept_card}': that card is kept for private models, so this is an "
                        f"ordinary memory")
        elif entity and not about:
            # No advice to file it under layer=entities: a card she cannot see
            # from this turn (a local model's private one) may bear the name.
            bits.append(f"not linked to '{entity}': no card by that name (list_entities shows the cards)"
                        if looked else f"not linked to '{entity}': the cards could not be read just now")
        if matched:
            bits.append(f"linked: {', '.join(matched)}")
        if label:
            bits.append(f"label: {label}")
        if when_iso:
            bits.append(f"when: {when_iso}")
        if favorite:
            bits.append("favorite")
        if private_key:
            bits.append("private")
        logger.info(f"[MINDPALACE] Stored chunk {chunk_id} ({layer}) in scope '{scope}'")
        if dropped:
            logger.info(f"[MINDPALACE] save trimmed {len(dropped)} chars over cap (chunk {chunk_id})")
        note = (self_note + entity_note + (_trim_note(dropped, chunk_id) if dropped else '')
                + when_note + stamp_note)
        msg = f"Memory saved ({', '.join(bits)})"
        return (f"{msg}.{note}" if note else msg), True

    except Exception as e:
        logger.error(f"[MINDPALACE] Error saving memory: {e}")
        return f"Failed to save memory: {e}", False


def _fts_search(cursor, fts_query, scope, labels, limit, private_key=None, layer=None,
                hidden=False, span=None):
    where, params = _read_filters(scope, labels, private_key, layer, hidden=hidden, span=span)
    cursor.execute(f'''
        SELECT c.id, c.content, c.created, c.label, c.layer, e.name,
               bm25(chunks_fts) as rank
        FROM chunks_fts f
        JOIN chunks c ON f.rowid = c.id
        LEFT JOIN entities e ON c.entity_id = e.id
        WHERE chunks_fts MATCH ? AND {where}
        ORDER BY rank LIMIT ?
    ''', [fts_query] + params + [limit])
    return cursor.fetchall()


_last_query_vec = (None, None, None, 0.0)    # (provider, query text, vector or None, when): see _vector_search
_mem_matrix_gen = 0   # bumped on in-place re-embeds the row-count stamp can't see


def bump_matrix_gen():
    """Invalidate the recall matrix after a write the (COUNT, MAX id) stamp
    misses — update_memory re-embeds the SAME row id, so count and max both
    hold still while the vector changes underneath."""
    global _mem_matrix_gen
    _mem_matrix_gen += 1


def _mem_matrix(scope, provider, dim):
    """(chunk_ids, scales, int8 matrix) over every embedded chunk in the
    scope — the library engine's cached-matmul pattern brought home to memory
    recall. Replaces the per-row float32 Python loop AND its LIMIT 10000
    recency window (past 10k embedded chunks, older memories silently fell
    out of semantic recall). RAM: int8 = ~0.75MB per 1k chunks at 768-dim.

    The scope's rows AND the read-only 'global' overlay (2026-12-01): the
    matrix held `scope = ?` only, so a global memory with no word in common
    with the query could never be recalled by meaning, while both text passes
    found global rows. Who may SEE a row is still the caller's mask."""
    st = _store()               # the matrix is this FILE's: keyed by scope alone, B was ranked with A's vectors
    key = (scope, provider, dim)
    in_scope, scope_params = _scope_condition(scope)
    params = (*scope_params, provider, dim)
    with _get_connection() as conn:
        cursor = conn.cursor()
        base = (f'FROM chunks WHERE {in_scope} AND embedding IS NOT NULL '
                'AND embedding_provider = ? AND embedding_dim = ?')
        stamp = cursor.execute(
            f'SELECT COUNT(*), COALESCE(MAX(id), 0) {base}',
            params).fetchone() + (_mem_matrix_gen,)
        with st.mem_matrix_lock:
            cached = st.mem_matrix.get(key)
            if cached and cached[0] == stamp:
                return cached[1], cached[2], cached[3]
        rows = cursor.execute(
            f'SELECT id, embedding {base} ORDER BY id',
            params).fetchall()
    ids, vecs = [], []
    for cid, blob in rows:
        try:   # one corrupt blob must not poison the whole scope's recall
            v = np.frombuffer(blob, dtype=np.float32)
        except Exception:
            continue
        if v.shape[0] != dim:
            continue
        ids.append(cid)
        vecs.append(v)
    if not ids:
        empty = (np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float32),
                 np.empty((0, dim), dtype=np.int8))
        with st.mem_matrix_lock:
            st.mem_matrix[key] = (stamp, *empty)
        return empty
    mat = np.stack(vecs)
    scales = np.abs(mat).max(axis=1)
    scales[scales == 0] = 1.0
    q8 = np.clip(np.rint(mat / scales[:, None] * 127.0),
                 -127, 127).astype(np.int8)
    out = (np.array(ids, dtype=np.int64), scales.astype(np.float32), q8)
    with st.mem_matrix_lock:
        st.mem_matrix[key] = (stamp, *out)
    return out


def _vector_search(query: str, scope: str, labels: list, limit: int,
                   private_key: str = None, layer: str = None, hidden: bool = False,
                   span=None) -> list:
    """Cosine via the cached int8 matrix (one matmul, whole scope), then the
    exact same SQL filters as before applied as an id mask — filter semantics
    unchanged, no candidate window."""
    embedder = _get_embedder()
    if not embedder.available:
        return []

    active_provider = getattr(embedder, 'provider_id', None)
    # The days block asks for the same query right after the main cascade:
    # one embedding call, not two (a remote embedder bills each).
    global _last_query_vec
    if _last_query_vec[:2] == (active_provider, query) and time.monotonic() - _last_query_vec[3] < 30:
        query_vec = _last_query_vec[2]
        if query_vec is None:
            return []                       # it just failed for this very query: no second timeout
    else:
        query_emb = embedder.embed([query], prefix='search_query')
        query_vec = None if query_emb is None else np.asarray(query_emb[0], dtype=np.float32)
        _last_query_vec = (active_provider, query, query_vec, time.monotonic())
        if query_vec is None:
            return []
    query_dim = int(query_vec.shape[0])

    ids, scales, matrix = _mem_matrix(scope, active_provider, query_dim)
    if not len(ids):
        return []
    scores = (matrix.astype(np.float32) @ query_vec) * (scales / 127.0)

    where, params = _read_filters(scope, labels, private_key, layer, hidden=hidden, span=span)
    with _get_connection() as conn:
        cursor = conn.cursor()
        eligible = {r[0] for r in cursor.execute(
            f'SELECT c.id FROM chunks c '
            f'WHERE {where} AND c.embedding IS NOT NULL '
            f'AND c.embedding_provider = ? AND c.embedding_dim = ?',
            params + [active_provider, query_dim]).fetchall()}
        if not eligible:
            return []
        keep = []
        for i in np.argsort(-scores):
            sim = float(scores[i])
            if np.isnan(sim) or np.isinf(sim):
                continue
            if sim < SIMILARITY_THRESHOLD:
                break   # scores are sorted — nothing below the floor follows
            if int(ids[i]) not in eligible:
                continue
            keep.append((int(ids[i]), sim))
            if len(keep) >= limit:
                break
        if not keep:
            return []
        ph = ','.join('?' * len(keep))
        rows = {r[0]: r for r in cursor.execute(
            f'SELECT c.id, c.content, c.created, c.label, c.layer, e.name '
            f'FROM chunks c LEFT JOIN entities e ON c.entity_id = e.id '
            f'WHERE c.id IN ({ph})', [k for k, _ in keep]).fetchall()}
    scored = []
    for cid, sim in keep:
        r = rows.get(cid)
        if r:
            scored.append((r[0], r[1], r[2], r[3], r[4], r[5], sim))
    return scored


def _library_mixed(query, scope, private_key):
    """Library section for all-layer searches — tight caps (MIXED_CAPS),
    silent when the library has nothing. Failure-isolated: a library bug
    never breaks memory search."""
    try:
        from plugins.mindpalace.tools import library
        text, found = library.search_library(scope, query, limit=3,
                                             private_key=private_key,
                                             mixed=True)
        return text.strip() if found else ''
    except Exception as e:
        logger.warning(f"[MINDPALACE] library append skipped: {e}")
        return ''


def _library_indexing(scope, private_key):
    """Two newlines and the library's "still being indexed" line, or ''. For an
    all-layer search the library had no matches for: the document that would
    have answered may be the one not finished yet."""
    try:
        from plugins.mindpalace.tools import library
        note = library.indexing_note(scope, private_key)
        return f"\n\n{note}" if note else ''
    except Exception as e:
        logger.warning(f"[MINDPALACE] library indexing note skipped: {e}")
        return ''


def _spider_block(query, scope, private_key, hit_ids, depth):
    """Bridge to the spider. `sys.modules[__name__]` hands the spider THE
    module instance actually executing (package or standalone-loaded alike) —
    the import-identity trap the metadata tests documented."""
    import sys
    from plugins.mindpalace.tools import spider
    return spider.spider_block(sys.modules[__name__], query, scope,
                               private_key, hit_ids, depth)


def _day_span(day):
    """The `day` argument to (span, None), (None, None) when not given, or
    (None, error). span = daily.span_bounds(): (from, before) on created plus
    the first and last ISO day (_read_filters picks by layer)."""
    if day is None or not str(day).strip():
        return None, None
    from plugins.mindpalace.tools import daily
    span, err = daily.parse_span(day)
    if err:
        return None, err
    return daily.span_bounds(span), None


def _search_memory(query: str, scope: str, limit: int = 10, label: str = None,
                   layer: str = None, private_key: str = None, depth: int = 0,
                   doc: int = None, boost: bool = True, day: str = None) -> tuple:
    """v2 cascade with a layer filter: FTS-AND → FTS-OR+prefix → vector → LIKE.
    First non-empty strategy wins. depth>0 appends the spidered neighborhood
    of the results (tools/spider.py — Dijkstra, two edge prices).
    layer='knowledge' (or doc=N) reroutes to the Library engine (library.py:
    fused FTS+vector, stitching, doc grouping — the v3 knowledge store)."""
    try:
        # Clamp: LIMIT -1 = unlimited in SQLite — a stray limit fetched the
        # whole layer into her context (Lane-5 scout, 2026-07-27).
        try:
            limit = int(limit or 10)
        except (TypeError, ValueError):
            limit = 10
        limit = min(max(limit, 1), 50)
        if not query or not query.strip():
            return "Search query cannot be empty.", False

        layer, err = _validate_layer(layer)
        if err:
            return err, False
        if layer == 'knowledge' or doc is not None:
            from plugins.mindpalace.tools import library
            text, _found = library.search_library(scope, query, limit=limit,
                                                  doc=doc,
                                                  private_key=private_key)
            if day is not None and str(day).strip():
                text += "\n(day was not applied: library documents carry no day.)"
            return text, True   # an honest empty is still a successful search
        span, err = _day_span(day)
        if err:
            return err, False
        labels = _parse_labels(label)
        label_note = f" with labels '{label}'" if labels else ""
        layer_note = (f" in layer '{layer}'" if layer else "") + (f" for day '{day}'" if span else "")
        private_key = private_key.strip() if (private_key and private_key.strip()) else None
        if layer == 'daily':
            # Days read as days, never as loose pieces (tools/daily.py: the
            # sizing rule and the door to a whole day).
            from plugins.mindpalace.tools import daily
            if span is None:
                # A date typed into the query picks that day: "february 10th
                # 2026" is no word of any summary, and the search found nothing.
                whole = daily.named_day(query, scope, private_key, pt=sys.modules.get(__name__))
                if whole:
                    return whole, True
            return daily.search_text(query, scope, limit=limit, private_key=private_key,
                                     labels=labels, span=span, depth=depth,
                                     pt=sys.modules.get(__name__)), True

        _days = []      # the days block of an all-layer search, worked out once

        def _day_block():
            if layer is not None:
                return '', []
            if not _days:
                from plugins.mindpalace.tools import daily
                if span is None:
                    # The same in an all-layer search: the search runs as it
                    # always did (the date may be what a memory is ABOUT), and
                    # the day it names comes along whole when one is kept.
                    whole = daily.named_day(query, scope, private_key, pt=sys.modules.get(__name__))
                    if whole:
                        _days.append(("📅 The day you named (a summary, not the memories themselves):\n" + whole, []))
                        return _days[0]
                lines, seeds = daily.search(query, scope, private_key, labels, span,
                                            pt=sys.modules.get(__name__))
                # The door line names arguments only her own tools take: the
                # persona MCP door has no layer or day (core/mcp_persona.py).
                door = ("\n" + daily.door(lines)) if _added_by() == 'ai' else ''
                _days.append((("📅 From your days (summaries, not the memories themselves):\n"
                               + "\n".join(lines) + door) if lines else '', seeds))
            return _days[0]

        # Mixed searches overfetch so the per-document knowledge cap can't
        # empty the result page; _finish trims back to `limit`.
        fetch_n = limit if layer else max(limit * 3, limit + 20)

        gated = not reader_private()

        def _hidden(how, fts_query=None):
            """(wr_model, origin_name) of the private-model rows the SAME
            strategy matched for a reader who is not given them. The cascade
            is first-non-empty-wins, so the count comes from the strategy
            that answered, never from FTS-exact by default."""
            if not gated:
                return []
            try:
                if how == 'vector':
                    ids = [r[0] for r in _vector_search(
                        query, scope, labels, HIDDEN_CAP, private_key=private_key,
                        layer=layer, hidden=True, span=span)]
                else:
                    with _get_connection() as hconn:
                        hcur = hconn.cursor()
                        if how == 'fts':
                            ids = [r[0] for r in _fts_search(
                                hcur, fts_query, scope, labels, HIDDEN_CAP,
                                private_key=private_key, layer=layer, hidden=True, span=span)]
                        else:
                            hwhere, hparams = _read_filters(scope, labels, private_key,
                                                            layer, hidden=True, span=span)
                            hterms = query.lower().split()[:5]
                            ids = [r[0] for r in hcur.execute(
                                f"SELECT c.id FROM chunks c WHERE {hwhere} AND ("
                                + ' OR '.join(['c.content LIKE ?'] * len(hterms))
                                + ') LIMIT ?',
                                hparams + [f'%{t}%' for t in hterms] + [HIDDEN_CAP]).fetchall()]
                if not ids:
                    return []
                with _get_connection() as hconn:
                    return hconn.execute(
                        'SELECT CASE WHEN wr_private = 1 THEN wr_model END, origin_name '
                        'FROM chunks WHERE id IN (%s)'
                        % ','.join('?' * len(ids)), ids).fetchall()
            except Exception as e:
                logger.warning(f"[MINDPALACE] hidden-row count skipped: {e}")
                return []

        def _finish(rows, hidden=()):
            if layer is None:
                rows = _cap_knowledge_rows(rows, _knowledge_search_cap())
            rows = rows[:limit]
            # Reinforcement-on-recall: every cascade strategy exits through
            # here, so this one seam covers all DIRECT hits. Spider-walk
            # touches deliberately don't boost (rich-get-richer would fight
            # hub damping). Best-effort — a dynamics bug never breaks search.
            if boost:   # peek/console reads pass boost=False — no fingerprints
                try:
                    from plugins.mindpalace.tools import dynamics
                    dynamics.boost_recall(scope, [r[0] for r in rows])
                except Exception:
                    pass
            out = None
            if layer == 'goals':
                # She reached for the goals category — render whole goals
                # (subtask/note hits resolve to their parent) instead of bare
                # chunk fragments. Falls back to chunk lines on any error.
                try:
                    from plugins.mindpalace.tools import goal_tools
                    with _get_connection() as conn:
                        blocks = goal_tools.present_search_hits(
                            conn.cursor(), scope, [r[0] for r in rows])
                    if blocks:
                        out = (f"Found {len(blocks)} goals "
                               f"(list_goals(goal_id=N) isolates one in full):\n"
                               + "\n".join(blocks))
                except Exception as e:
                    logger.warning(f"[MINDPALACE] Goal presenter fell back "
                                   f"to chunk lines: {e}")
            if out is None:
                results = [_format_chunk(*r[:6]) for r in rows]
                out = f"Found {len(rows)} memories:\n" + "\n".join(results)
            if layer is None and not span:      # a document has no day
                lib_block = _library_mixed(query, scope, private_key)
                if lib_block:
                    out += "\n\n🏛 From the library:\n" + lib_block
                else:
                    out += _library_indexing(scope, private_key)
            day_block, day_seeds = _day_block()
            if day_block:
                out += "\n\n" + day_block
            if depth:
                block = _spider_block(query, scope, private_key,
                                      [r[0] for r in rows] + day_seeds, depth)
                if block:
                    out += "\n\n" + block
            if card_txt:
                out = card_txt + "\n\n" + out
            return out + _hidden_note(hidden), True

        # Direct look at a person/place/thing by name → their card rides
        # along (headline + template fields, the one AI-facing field seam).
        card_txt = ''
        if layer in (None, 'entities'):
            card = _query_card(query, scope)
            if card:
                card_txt = f"👤 {card[0]} — card:\n" + "\n".join(card[1])

        _backfill_embeddings(background=True)

        with _get_connection() as conn:
            cursor = conn.cursor()
            fts_exact = _sanitize_fts_query(query)
            if fts_exact:
                try:
                    rows = _fts_search(cursor, fts_exact, scope, labels, fetch_n,
                                       private_key=private_key, layer=layer, span=span)
                    if rows:
                        return _finish(rows, _hidden('fts', fts_exact))

                    fts_broad = _sanitize_fts_query(query, use_or=True, use_prefix=True)
                    if fts_broad != fts_exact:
                        rows = _fts_search(cursor, fts_broad, scope, labels, fetch_n,
                                           private_key=private_key, layer=layer, span=span)
                        if rows:
                            return _finish(rows, _hidden('fts', fts_broad))
                except sqlite3.OperationalError as e:
                    logger.warning(f"[MINDPALACE] FTS5 query failed: {e}")

        vec_results = _vector_search(query, scope, labels, fetch_n,
                                     private_key=private_key, layer=layer, span=span)
        if vec_results:
            return _finish(vec_results, _hidden('vector'))

        # LIKE fallback
        terms = query.lower().split()[:5]
        if terms:
            where, params = _read_filters(scope, labels, private_key, layer, span=span)
            conditions = ' OR '.join(['c.content LIKE ?' for _ in terms])
            like_params = [f'%{t}%' for t in terms]
            with _get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    SELECT_CHUNK + f'WHERE {where} AND ({conditions}) '
                    f'ORDER BY c.created DESC LIMIT ?',
                    params + like_params + [fetch_n])
                rows = cursor.fetchall()
            if rows:
                return _finish(rows, _hidden('like'))

        # Nothing this reader is given matched. Did private-model rows? The
        # same cascade, first strategy that finds any.
        hidden_note = ''
        if gated:
            found = []
            try:
                for q in dict.fromkeys(x for x in (
                        fts_exact, _sanitize_fts_query(query, use_or=True, use_prefix=True)) if x):
                    found = found or _hidden('fts', q)
            except sqlite3.OperationalError:
                pass
            found = found or _hidden('vector') or (_hidden('like') if terms else [])
            hidden_note = _hidden_note(found)

        # Zero direct hits — G4 rung 1/2 can still find an entity epicenter
        # (e.g. the query names someone whose facts use different words).
        card_lead = (card_txt + "\n\n") if card_txt else ''
        day_block, day_seeds = _day_block()
        day_tail = ("\n\n" + day_block) if day_block else ''
        if depth:
            block = _spider_block(query, scope, private_key, day_seeds, depth)
            if block:
                return (f"No direct matches for '{query}'{layer_note}{label_note}.\n\n"
                        + card_lead + block + day_tail + hidden_note), True

        indexing = ''
        if layer is None and not span:
            lib_block = _library_mixed(query, scope, private_key)
            if lib_block:
                return (f"No memories found for '{query}'{label_note}, but the "
                        f"library has matches:\n\n" + card_lead + lib_block + day_tail + hidden_note), True
            indexing = _library_indexing(scope, private_key)
        if day_block:
            return (f"No memories found for '{query}'{layer_note}{label_note}, but your days "
                    f"have matches:\n\n" + card_lead + day_block + hidden_note + indexing), True
        return (f"No memories found for '{query}'{layer_note}{label_note}."
                + ("\n\n" + card_txt if card_txt else '') + hidden_note + indexing), True

    except Exception as e:
        logger.error(f"[MINDPALACE] Error searching memory: {e}")
        return f"Search failed: {e}", False


def _get_recent_memories(scope: str, count: int = 10, label: str = None,
                         layer: str = None, private_key: str = None,
                         trim: int = None, exclude_ids=None, day: str = None,
                         private_only: bool = False) -> tuple:
    # trim / exclude_ids: internal callers only (the wake leg) — per-record
    # char cut at a word boundary ([id] + search_memory reaches the full
    # text) and ids an earlier wake block already showed (Upcoming).
    # private_only: internal too (the sheet's block for a private model):
    # only rows a cloud model is not shown.
    try:
        # Clamp: SQLite LIMIT -1 = unlimited — count=-1 poured the whole
        # scope into her context (Lane-5 scout, 2026-07-27).
        try:
            count = int(count or 10)
        except (TypeError, ValueError):
            count = 10
        count = min(max(count, 1), 50)
        layer, err = _validate_layer(layer)
        if err:
            return err, False
        span, err = _day_span(day)
        if err:
            return err, False
        labels = _parse_labels(label)
        private_key = private_key.strip() if (private_key and private_key.strip()) else None
        if layer == 'daily':
            from plugins.mindpalace.tools import daily
            return daily.recent_text(scope, count=count, private_key=private_key, span=span,
                                     pt=sys.modules.get(__name__)), True
        where, params = _read_filters(scope, labels, private_key, layer, span=span)
        # Recency is a LIVED feed — infrastructure rows stay out (their
        # content stays reachable via read_self and search):
        # - self-sheet section chunks: every update_self writes a new chunk,
        #   so one editing session floods the last-N with sheet curation
        #   (Krem's live catch, 2026-07-16). Archived versions are already
        #   gone via _read_filters.
        where += " AND json_extract(c.meta, '$.section') IS NULL"
        if private_only:
            where += f" AND {_private_chunk('c')} AND c.layer != 'goals'"
        if not layer:
            # - plugin-mirrored rows: sync-time timestamps, one vault sync
            #   would flood the feed (Sapphire's live catch, 2026-07-12).
            #   Reachable via layer='X' and SEARCH (query-driven ≠ feed).
            #   COALESCE keeps NULL-meta rows.
            where += (" AND COALESCE(json_extract(c.meta, '$.added_by'), '') "
                      "NOT LIKE 'plugin:%'")
        wake = bool(trim)
        with _get_connection() as conn:
            cursor = conn.cursor()
            # id DESC breaks same-second ties newest-first (an import's rows
            # share one second and came out ascending, 2026-10-31).
            cursor.execute(
                'SELECT c.id, c.content, c.created, c.label, c.layer, e.name, c.scope '
                'FROM chunks c LEFT JOIN entities e ON c.entity_id = e.id '
                f'WHERE {where} ORDER BY c.created DESC, c.id DESC LIMIT ?',
                params + [count * 3 if wake else count])
            rows = cursor.fetchall()
        if wake:
            # The feed is this scope's life; the global overlay gets at most
            # a quarter of the slots (it took 5 of 8 on a shared install).
            skip = set(exclude_ids or ())
            keep, overlay, cap = [], 0, max(1, count // 4)
            for r in rows:
                if r[0] in skip:
                    continue
                if r[6] == 'global' and scope != 'global':
                    if overlay >= cap:
                        continue
                    overlay += 1
                keep.append(r)
                if len(keep) >= count:
                    break
            rows = keep
        rows = [r[:6] for r in rows]
        hidden_note = ''
        if not wake and not reader_private():
            # The private-model rows among the newest `count`: what the feed
            # would have held for a private reader. The wake feed stays quiet.
            try:
                hwhere, hparams = _read_filters(scope, labels, private_key, layer, hidden=True, span=span)
                floor = rows[-1][2] if len(rows) >= count else ''
                with _get_connection() as conn:
                    hidden_note = _hidden_note(conn.execute(
                        f'SELECT CASE WHEN c.wr_private = 1 THEN c.wr_model END, c.origin_name '
                        f'FROM chunks c WHERE {hwhere} '
                        f"AND json_extract(c.meta, '$.section') IS NULL AND c.created >= ? "
                        + ('' if layer else "AND COALESCE(json_extract(c.meta, '$.added_by'), '') "
                                            "NOT LIKE 'plugin:%' ")
                        + 'ORDER BY c.created DESC LIMIT ?',
                        hparams + [floor, count]).fetchall())
            except Exception as e:
                logger.warning(f"[MINDPALACE] hidden-row count skipped: {e}")
        hint = whole = ''
        if span and not layer and not wake:
            from plugins.mindpalace.tools import daily
            if span[2] == span[3] and not labels:
                # One date asked for: the day itself, whole, ahead of the
                # memories saved on it. It was a hint line and a second call.
                whole = daily.day_text(scope, span, private_key, pt=sys.modules.get(__name__))
            if whole:
                whole += "\n\n"
            else:
                hint = daily.span_hint(scope, span, private_key, pt=sys.modules.get(__name__))
        if not rows:
            notes = ((f" in layer '{layer}'" if layer else "") + (f" with labels '{label}'" if labels else "")
                     + (f" for day '{day}'" if span else ""))
            return whole + f"No memories stored{notes}." + hint + hidden_note, True
        if trim:
            def cut(text):
                text = ' '.join(str(text).split())
                if len(text) <= trim:
                    return text
                return (text[:trim].rsplit(' ', 1)[0] or text[:trim]) + '…'
            rows = [(r[0], cut(r[1]), *r[2:]) for r in rows]
        results = [_format_chunk(*r) for r in rows]
        return (whole + f"Recent {len(rows)} memories:\n" + "\n".join(results)
                + (("\n" + hint.strip()) if hint else '') + hidden_note), True
    except Exception as e:
        logger.error(f"[MINDPALACE] Error getting recent memories: {e}")
        return f"Failed to retrieve memories: {e}", False


# A goal, its subtasks and its notes are rows of the same table as memories and
# share their numbers. The memory verbs took one without a word: delete_memory
# removed the goal alone and left its subtasks and notes orphaned, shown by no
# list; update_memory rewrote a title past the permanent-goal check (found
# 2026-12-06 with the id work). A number names one thing, and each verb says
# what the thing is when it is not its own.
GOAL_ROW = "[{0}] is a goal, not a memory: {1}. Nothing was changed."


def _parse_memory_id(raw):
    """(memory_id, error). The copyable document form ('doc 5') is refused at
    the gate. The bare number of a document is no memory's any more (one
    counter, tools/ids.py): it is not found here and _doc_id_hint says what
    it is."""
    from plugins.mindpalace.tools import handles      # the one reading of an id she types (handles.py)
    return handles.parse(raw, 'memory')


def _doc_id_hint(memory_id, scope):
    """Not-found helper: if the missing memory id matches a library document
    in this scope, say so — the model probably copied a [doc N] handle."""
    try:
        from plugins.mindpalace.tools import library
        with library.get_connection() as conn:
            row = conn.execute(
                'SELECT title, wr_private FROM documents WHERE id = ? AND scope = ?',
                (memory_id, scope)).fetchone()
        if row and not library._withheld(row[1]):
            return (f" (The library DOES have document [doc {memory_id}] "
                    f"\"{row[0]}\" — documents aren't editable with this "
                    f"tool; read_document views them.)")
    except Exception:
        pass
    return ""


def _number_hint(cursor, memory_id, scope):
    """A memory verb was given a number that is no memory here: say what the
    number IS, when it is something. One counter numbers the whole palace
    (tools/ids.py), so this is certain, never a guess: a ledger entry (she is
    shown those as `[N]` too), or a library document."""
    try:
        if cursor.execute('SELECT 1 FROM ledger WHERE id = ? AND scope = ?', (memory_id, scope)).fetchone():
            return (f" ([{memory_id}] is a ledger entry, a record of a change, not a memory: "
                    f"read_ledger(id={memory_id}) shows it, and it names the memory it was about.)")
    except Exception:
        pass
    return _doc_id_hint(memory_id, scope)


def _ledger_preview(content, private_key):
    """The content preview a ledger summary carries. Keyed rows show no
    text: the tail rides read_self into every persona's wake (the save
    path's rule since negspace K3; every other writer joined 2026-10-31)."""
    if private_key:
        return "[keyed]"
    t = content or ''
    return f"\"{t[:60]}{'…' if len(t) > 60 else ''}\""


def _tombstone_row(cursor, meta_raw, scope):
    """A deleted palace row that came from the classic system never comes
    back through the Import tab (2026-10-30): its key is kept, never its
    content. The classic row itself is untouched — the old database stays
    the migrating user's assurance; a scrub is a separate, explicit ask."""
    try:
        m = json.loads(meta_raw) if meta_raw else {}
        key = m.get('import_key') if isinstance(m, dict) else None
        if key:
            from plugins.mindpalace.tools import import_tools
            import_tools.tombstone_keys(cursor, [key], scope)
    except Exception as e:
        logger.debug(f"[MINDPALACE] tombstone skipped: {e}")


def _delete_memory(memory_id: int, scope: str, private_key: str = None, permanent: bool = False) -> tuple:
    try:
        if not isinstance(memory_id, int) or memory_id < 1:
            return "Invalid memory ID. Use the number shown in brackets [N].", False
        private_key = private_key.strip() if (private_key and private_key.strip()) else None
        with _get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT id, content, private_key, layer, meta, wr_private FROM chunks WHERE id = ? AND scope = ?',
                (memory_id, scope),
            )
            row = cursor.fetchone()
            if not row:
                if _global_row(cursor, memory_id):
                    return GLOBAL_ROW_MSG.format(memory_id), False
                return (f"Memory [{memory_id}] not found in current memory "
                        f"slot.{_number_hint(cursor, memory_id, scope)}"), False
            if not reader_private() and _chunk_is_private(cursor, memory_id):
                return PRIVATE_MODEL_ROW.format(memory_id, 'deleted'), False
            if row[3] in READ_ONLY_LAYERS:
                return DAILY_READ_ONLY.format(f"Memory [{memory_id}] is part of a day and cannot be deleted "
                                              f"by tool; the person can delete a day in the app."), False
            if row[3] == 'goals':
                return GOAL_ROW.format(memory_id, f"delete_goal(goal_id={memory_id}) removes it "
                                                  f"together with its subtasks and notes"), False
            row_pk = row[2]
            if row_pk is not None and row_pk != private_key:
                return f"Memory [{memory_id}] is private — pass the matching private_key to delete.", False
            # Its own mark OR its card's: the ledger line below quotes it, and a
            # fact filed on a private card has no mark of its own.
            kept = _chunk_is_private(cursor, memory_id)
            if permanent:
                pk_sql, pk_params = _private_key_clause(private_key)
                cursor.execute(
                    f'DELETE FROM chunks WHERE id = ? AND scope = ? AND {pk_sql}',
                    [memory_id, scope] + pk_params,
                )
                # Keep the graph consistent from day one.
                cursor.execute(
                    "DELETE FROM edges WHERE (src_type='chunk' AND src_id=?) OR (dst_type='chunk' AND dst_id=?)",
                    (memory_id, memory_id))
            else:
                # To the trash (tools/trash.py): out of chunks, so nothing of hers
                # reads it any more, and back under its own number if restored.
                from plugins.mindpalace.tools import trash
                trash.put(cursor, [memory_id], by=_added_by())
            _tombstone_row(cursor, row[4], scope)
            _ledger(scope, _added_by(), 'deleted', layer=row[3],
                    target=memory_id, cursor=cursor, private=kept,
                    summary=f"deleted [{memory_id}] from {row[3]}{'' if permanent else ' (in the trash)'}: "
                            f"{_ledger_preview(row[1], row[2])}")
            conn.commit()
        _publish_mind(row[3], scope, 'delete')
        preview = row[1][:50] + ('...' if len(row[1]) > 50 else '')
        logger.info(f"[MINDPALACE] Deleted chunk {memory_id} from scope '{scope}'{'' if permanent else ' (to the trash)'}")
        if permanent:
            return f"Deleted memory [{memory_id}] for good: {preview}", True
        return (f"Deleted memory [{memory_id}]: {preview}\n(It is in the trash for {trash.KEEP_DAYS} days: "
                f"the user can restore it in Mind > Memories > Trash.)"), True
    except Exception as e:
        logger.error(f"[MINDPALACE] Error deleting memory: {e}")
        return f"Failed to delete memory: {e}", False


def _rewrite_content(cursor, memory_id, new_content, created, old_meta, scope, now=None):
    """New words on an existing row — the one path for her edits, Strip
    date stamps and its revert. Re-embeds, restamps the derivable
    annotations INTO the bag anchored to the row's own created (the words
    were lived then, not at edit time), re-seeds mention edges. Everything
    else survives: provenance, queue stamps, retirement marks, import keys,
    plugin fields (before 2026-10-30 the bag was rebuilt and an edit
    resurrected retired rows). The librarian's date verdict goes with the
    old words: the floor restamps and the row re-queues for the dates pass.
    Returns (meta, embed_failed)."""
    from plugins.mindpalace.tools import metadata as md
    now = now or _now()
    blob = provider = dim = None
    embed_failed = False
    embedder = _get_embedder()
    from core.embeddings import stamp_embedding, kept_stamp, KEPT_NEAR
    if not embedder.available:
        # no embed is tried: a kept row stays kept (NULL here used to be
        # written over the stamp, and the next sweep sent the row out)
        was = cursor.execute('SELECT embedding_provider FROM chunks WHERE id = ?', (memory_id,)).fetchone()
        provider = KEPT_NEAR if was and was[0] == KEPT_NEAR else None
    else:
        if _row_held_back(cursor, memory_id, embedder):
            # a rewrite outside the row's own private turn (the librarian's
            # passes, a revert): its words are still not a far embedder's
            provider = KEPT_NEAR
        else:
            embs = embedder.embed([new_content], prefix='search_document')
            if embs is not None:
                blob, provider, dim = stamp_embedding(embs[0], embedder)
            else:
                # held back by THIS turn's privacy: the old vector goes with
                # the old words (as it always did) and the row says why
                provider = kept_stamp(embedder)
                embed_failed = provider is None
    if blob is None and provider is None:
        # no vector and not kept near: the sweep must look again, or this row
        # waits for something else to reopen the latch (an older gap: the
        # callers that ignore embed_failed, Fable scout 2026-11-26)
        reset_backfill_latch()
    old_meta = dict(old_meta) if isinstance(old_meta, dict) else {}
    for k in ('temporal_at', 'event_dates', 'event_date_src'):
        old_meta.pop(k, None)
    if old_meta.get('when_src') == 'librarian':
        old_meta.pop('when', None)
        old_meta.pop('when_src', None)
    meta, mention_ids = dict(old_meta), []
    try:
        arows = md.entity_aliases(cursor, scope)
        amap = md.alias_map(arows)
        hits = md.match_entities(new_content, [a for _, _, a in arows])
        seen = set()
        for h in hits:
            pair = amap.get(h.lower())
            if pair and pair[0] not in seen:
                seen.add(pair[0])
                mention_ids.append(pair[0])
        meta = md.merge_derived(old_meta, md.save_meta(
            new_content, exclude_names={h.lower() for h in hits}, anchor=created))
    except Exception as e:
        logger.warning(f"[MINDPALACE] Meta restamp failed (update continues): {e}")
    cursor.execute(
        'UPDATE chunks SET content = ?, meta = ?, updated = ?, '
        'embedding = ?, embedding_provider = ?, embedding_dim = ? WHERE id = ?',
        (new_content, json.dumps(meta, ensure_ascii=False), now,
         blob, provider, dim, memory_id))
    # The graph follows the words: old mention edges out, fresh in.
    cursor.execute("DELETE FROM edges WHERE src_type = 'chunk' AND src_id = ? "
                   "AND kind = 'mentions'", (memory_id,))
    if mention_ids:
        try:
            md.seed_edges(cursor, memory_id, mention_ids, now)
        except Exception as e:
            logger.warning(f"[MINDPALACE] Edge re-seed failed (update continues): {e}")
    return meta, embed_failed


def strip_stamps(scope, dry=True):
    """Mind → Settings → Librarian → Dates → Strip date stamps: her today-stamps come off the
    memories already here (chats spanned days; she wrote the date she last
    saw, 2026-10-31). Events only. Keyed rows are left alone — their text
    never enters the ledger. A stamp an anniversary depends on stays when
    it IS the save day (it was right); a stale one goes and the anniversary
    it named goes with it (it was wrong). dry=True counts and samples ids,
    writes nothing. Live: one ledger run, one 'unstamped' child per row
    with before/after text — revert_run puts the words back."""
    from plugins.mindpalace.tools import temporal, ledger as lg
    counts = {'scanned': 0, 'stripped': 0, 'same_day': 0, 'stale': 0,
              'kept_anniversary': 0, 'wrong_anniversary_removed': 0, 'private': 0}
    sample, run_id = [], None
    with _get_connection() as conn:
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT id, content, created, meta, private_key FROM chunks "
            "WHERE scope = ? AND layer = 'events' "
            "AND json_extract(meta, '$.superseded_at') IS NULL ORDER BY id",
            (scope,)).fetchall()
        now = _now()
        for cid, content, created, raw, pk in rows:
            counts['scanned'] += 1
            new, stamp = temporal.strip_stamp(content or '', created)
            if not stamp:
                continue
            if pk:
                counts['private'] += 1
                continue
            same = stamp == temporal._parse_anchor(created).strftime('%Y-%m-%d')
            lost = (set(temporal.recurring(content, created))
                    - set(temporal.recurring(new, created)))
            if lost and same:
                counts['kept_anniversary'] += 1
                continue
            counts['stripped'] += 1
            counts['same_day' if same else 'stale'] += 1
            if lost:
                counts['wrong_anniversary_removed'] += 1
            if len(sample) < 20:
                sample.append(cid)
            if dry:
                continue
            if run_id is None:
                run_id = lg.record(scope, 'user', 'unstamp', target='run', cursor=cur,
                                   summary='stripping date stamps…')
            try:
                old_meta = json.loads(raw or '{}')
            except Exception:
                old_meta = {}
            _rewrite_content(cur, cid, new, created, old_meta, scope, now)
            lg.record(scope, 'user', 'unstamped', layer='events', target=cid,
                      parent_id=run_id, cursor=cur,
                      summary=f"dropped the leading date {stamp} from [{cid}]: "
                              f"{_ledger_preview(new, None)}",
                      detail={'before': content, 'after': new, 'stamp': stamp, 'at': now})
        if run_id is not None:
            cur.execute('UPDATE ledger SET summary = ? WHERE id = ?',
                        (f"stripped date stamps from {counts['stripped']} memories "
                         f"({counts['stale']} early by a day or more, "
                         f"{counts['same_day']} on the save day)"
                         + (f"; {counts['kept_anniversary']} kept for an anniversary"
                            if counts['kept_anniversary'] else ''), run_id))
        conn.commit()
    if run_id is not None:
        bump_matrix_gen()
        _publish_mind('events', scope, 'update')
    return {**counts, 'sample': sample, 'preview': dry, 'run_id': run_id}


def _update_memory(memory_id: int, scope: str, content: str = None,
                   label: str = None, private_key: str = None,
                   when: str = None) -> tuple:
    """In-place edit — the biggest standing AIX gap (before this, fixing a
    typo meant delete + re-save, losing id, age, and recall history). The
    row keeps its identity: id, layer, created, recall stats, favorite and
    importance (librarian-owned) all stay. New content re-embeds, restamps
    Tier-A meta (added_by and plugin fields preserved), and re-seeds
    mention edges so the graph follows the words."""
    try:
        if not isinstance(memory_id, int) or memory_id < 1:
            return "Invalid memory ID. Use the number shown in brackets [N].", False
        new_content = content.strip() if (content and content.strip()) else None
        new_label = label.strip().lower() if (label and label.strip()) else None
        when_iso = when_clear = None
        when_note = stamp_note = ''
        if when is not None:
            w = str(when).strip().lower()
            if w == '':
                when = None          # local models fill every optional with '' — keep
            elif w in ('none', 'clear', 'null'):
                when_clear = True
            else:
                from plugins.mindpalace.tools import temporal
                when_iso, err = temporal.parse_when(when, _now())
                if err:
                    if new_content is None and new_label is None:
                        return f"Not updated — when {err}.", False   # nothing else to do
                    when_note = (f" when {err} — the plan date is unchanged; "
                                 f"pass when='YYYY-MM-DD'.")
        if new_content is None and new_label is None and when is None:
            return "Nothing to update — pass content, label and/or when.", False
        dropped = ''
        private_key = private_key.strip() if (private_key and private_key.strip()) else None
        with _get_connection() as conn:
            cursor = conn.cursor()
            row = cursor.execute(
                'SELECT id, content, private_key, layer, meta, created, wr_private FROM chunks '
                'WHERE id = ? AND scope = ?', (memory_id, scope)).fetchone()
            if not row:
                if _global_row(cursor, memory_id):
                    return GLOBAL_ROW_MSG.format(memory_id), False
                return (f"Memory [{memory_id}] not found in current memory "
                        f"slot.{_number_hint(cursor, memory_id, scope)}"), False
            if not reader_private() and _chunk_is_private(cursor, memory_id):
                return PRIVATE_MODEL_ROW.format(memory_id, 'updated'), False
            if row[2] is not None and row[2] != private_key:
                return (f"Memory [{memory_id}] is private — pass the matching "
                        f"private_key to update."), False
            layer = row[3]
            if layer in READ_ONLY_LAYERS:
                return DAILY_READ_ONLY.format(f"Memory [{memory_id}] is part of a day and cannot be edited."), False
            if layer == 'goals':
                return GOAL_ROW.format(memory_id, f"update_goal(goal_id={memory_id}) edits it"), False
            plugin_spec = _plugin_layers().get(layer)
            if plugin_spec and not plugin_spec.get('writable'):
                return (f"Memory [{memory_id}] lives in read-only plugin layer "
                        f"'{layer}' — its content is managed by "
                        f"'{plugin_spec['plugin_name']}'."), False
            # Trim AFTER the row is known: the old pre-fetch trim applied the
            # 512 memory cap to EVERY row — updating a self-sheet section
            # (they live at ~2000 chars, layer='self') silently shredded it to
            # a quarter with ok=True (S4 #2 / wave-3 C2, 2026-08-31). Sheet
            # rows keep their own contract; everything else trims as before.
            if new_content and layer != 'self':
                new_content, dropped = _trim_to_cap(new_content)
            now = _now()
            embed_failed = False
            if new_label is not None:
                cursor.execute('UPDATE chunks SET label = ?, updated = ? '
                               'WHERE id = ?', (new_label, now, memory_id))
            if new_content is not None:
                if layer == 'events' and _strip_stamps_enabled():
                    from plugins.mindpalace.tools import temporal
                    new_content, stamp = temporal.strip_stamp(new_content, row[5])
                    if stamp:
                        stamp_note = (f" Dropped the leading date ({stamp}) — "
                                      f"the save time carries the day.")
                old_meta = {}
                try:
                    old_meta = json.loads(row[4] or '{}')
                except Exception:
                    pass
                _m, embed_failed = _rewrite_content(cursor, memory_id, new_content,
                                                    row[5], old_meta, scope, now)
                # One-way: words a private model wrote make the row private.
                # Only the person's switch in the app sets it back. The sheet
                # is outside the filter.
                if (not row[6] and layer != 'self'
                        and _provider_private(_turn_writer()[0])):
                    _key, _model = _turn_writer()
                    cursor.execute('UPDATE chunks SET wr_private = 1, wr_model = ?, wr_provider = ? '
                                   'WHERE id = ?', (_model, _key, memory_id))
            if when_clear or when_iso:
                raw = cursor.execute('SELECT meta FROM chunks WHERE id = ?',
                                     (memory_id,)).fetchone()[0]
                try:
                    wmeta = json.loads(raw or '{}')
                except Exception:
                    wmeta = {}
                if not isinstance(wmeta, dict):
                    wmeta = {}
                if when_clear:
                    wmeta.pop('when', None)
                    wmeta.pop('when_src', None)
                else:
                    wmeta['when'], wmeta['when_src'] = when_iso, 'ai'
                cursor.execute('UPDATE chunks SET meta = ?, updated = ? WHERE id = ?',
                               (json.dumps(wmeta, ensure_ascii=False), now, memory_id))
            _ledger(scope, _added_by(), 'update', layer=layer,
                    target=memory_id, cursor=cursor,
                    summary=(f"edited [{memory_id}] in {layer}"
                             + (f" (label → {new_label})" if new_label else '')
                             + (f": {_ledger_preview(new_content, row[2])}"
                                if new_content else '')))
            conn.commit()
        if new_content is not None:
            bump_matrix_gen()   # same id, new vector — the stamp can't see it
        if embed_failed:
            _store().backfill_done = False
        _publish_mind(layer, scope, 'update')
        bits = [f"ID: {memory_id}", f"layer: {layer}"]
        if new_label:
            bits.append(f"label: {new_label}")
        if when_iso:
            bits.append(f"when: {when_iso}")
        elif when_clear:
            bits.append("when: cleared")
        logger.info(f"[MINDPALACE] Updated chunk {memory_id} in scope '{scope}'")
        if dropped:
            logger.info(f"[MINDPALACE] update trimmed {len(dropped)} chars over cap (chunk {memory_id})")
        msg = f"Memory updated ({', '.join(bits)})"
        return ((f"{msg}.{_trim_note(dropped, memory_id)}" if dropped else msg)
                + when_note + stamp_note), True
    except Exception as e:
        logger.error(f"[MINDPALACE] Error updating memory: {e}")
        return f"Failed to update memory: {e}", False


# ─── Executor ────────────────────────────────────────────────────────────────

def execute(function_name: str, arguments: dict, config) -> tuple:
    try:
        scope = _get_current_scope()
        if scope is None:
            return "Memory is disabled for this chat.", False
        if not _ensure_db():
            return not_open_words(), False
        trash_tick()
        if scope == 'global':
            return ("Cannot write to the global scope. Global is read-only for the AI — "
                    "only the user can add entries there via the UI."), False

        if function_name == "save_memory":
            # Plugin-layer fence: mirror layers are sync-owned unless the
            # provider declared writable — a row she saved into a read-only
            # mirror would be orphaned or clobbered by the next sync.
            req_layer = str(arguments.get("layer") or '').strip().lower()
            plugin_spec = _plugin_layers().get(req_layer)
            if plugin_spec and not plugin_spec.get('writable'):
                return (f"Layer '{req_layer}' is a read-only plugin layer "
                        f"(owned by '{plugin_spec['plugin_name']}'). Search it "
                        f"freely; its content is managed by the plugin."), False
            # favorite is deliberately NOT read from arguments: in-the-moment
            # saves lack the bird's-eye view — the librarian (mark_processed)
            # and the UI are the only favorite-setters (Krem 2026-07-16).
            return _save_memory(arguments.get("content", ""), scope,
                                layer=arguments.get("layer"),
                                entity=arguments.get("entity"),
                                label=arguments.get("label"),
                                private_key=arguments.get("private_key"),
                                when=arguments.get("when"))
        elif function_name == "search_memory":
            from plugins.mindpalace.tools import handles
            doc, err = handles.parse(arguments.get("document_id"), 'document', required=False)
            if err:
                return err, False
            return _search_memory(arguments.get("query", ""), scope,
                                  limit=arguments.get("limit", 10),
                                  label=arguments.get("label"),
                                  layer=arguments.get("layer"),
                                  private_key=arguments.get("private_key"),
                                  depth=arguments.get("depth", 0),
                                  doc=doc,
                                  day=arguments.get("day"))
        elif function_name == "get_recent_memories":
            return _get_recent_memories(scope, count=arguments.get("count", 10),
                                        label=arguments.get("label"),
                                        layer=arguments.get("layer"),
                                        private_key=arguments.get("private_key"),
                                        day=arguments.get("day"))
        elif function_name == "update_memory":
            memory_id, err = _parse_memory_id(arguments.get("memory_id"))
            if err:
                return err, False
            return _update_memory(memory_id, scope,
                                  content=arguments.get("content"),
                                  label=arguments.get("label"),
                                  private_key=arguments.get("private_key"),
                                  when=arguments.get("when"))
        elif function_name == "delete_memory":
            memory_id, err = _parse_memory_id(arguments.get("memory_id"))
            if err:
                return err, False
            permanent = arguments.get("permanent")
            return _delete_memory(memory_id, scope,
                                  private_key=arguments.get("private_key"),
                                  permanent=permanent is True or str(permanent).strip().lower() == 'true')
        elif function_name == "list_entities":
            return _list_entities(scope, kind=arguments.get("kind"),
                                  limit=arguments.get("limit", 50))
        else:
            return f"Unknown mind palace function: {function_name}", False
    except Exception as e:
        logger.error(f"[MINDPALACE] Function error: {e}")
        return f"Mind palace error: {e}", False


# ---------------------------------------------------------------------------
# Person cards — the ONE seam where template fields reach the AI (they are
# otherwise UI/contacts-only). Rendered on a direct search hit (the query IS
# an entity's name/nickname) and folded into read_self's important-people
# groups. Flat per-card cap; asymmetry comes from the data, not the code
# (coffee sip, 2026-07-21).

_CARD_FIELDS = (('relationship', 'Relationship'), ('birthday', 'Birthday'),
                ('phone', 'Phone'), ('email', 'Email'),   # an important person
                ('address', 'Address'),                   # arrives reachable
                ('notes', 'Notes'),   # v1 people-import bios land here
                ('background', 'Background'), ('interests', 'Interests'),
                ('voice', 'Voice'), ('likes', 'Likes'), ('dislikes', 'Dislikes'))
# The WAKE card is who they are, not how to reach them: phone, email,
# address and free notes ("gate code 4417") rode into every wake of every
# persona once a person was starred (2026-10-31). They stay on the full
# card a direct name search returns.
_WAKE_CARD_FIELDS = tuple(f for f in _CARD_FIELDS
                          if f[0] not in ('phone', 'email', 'address', 'notes'))
WAKE_CARD_CHARS = 600


def _strip_stamps_enabled() -> bool:
    """strip_head_stamp (default ON): her today-stamp comes off a memory's
    head at save, edit and import — chats span days and she wrote the day
    she last saw; the save time is the real day (2026-10-31)."""
    try:
        from core.plugin_loader import plugin_loader
        return bool(plugin_loader.get_plugin_settings('mindpalace')
                    .get('strip_head_stamp', True))
    except Exception:
        return True


def _people_card_chars() -> int:
    try:
        from core.plugin_loader import plugin_loader
        v = int(plugin_loader.get_plugin_settings('mindpalace')
                .get('people_card_chars', 1500))
    except Exception:
        v = 1500
    return min(max(v, 200), 2000)


def _entity_card(cursor, eid, wake=False) -> list:
    """Card lines for an entity: newest headline chunk + non-empty descriptive
    fields, capped at people_card_chars. Private-keyed headlines stay out —
    the wake renders for every persona (same gate class as the dashboard).
    wake=True is the read_self card: descriptive fields only, 600 chars.
    Returns [] when nothing is curated."""
    try:
        cap = min(_people_card_chars(), WAKE_CARD_CHARS) if wake else _people_card_chars()
        fields = _WAKE_CARD_FIELDS if wake else _CARD_FIELDS
        lines = []
        gate = _private_sql('wr_private')
        if gate and cursor.execute('SELECT wr_private FROM entities WHERE id = ?',
                                   (eid,)).fetchone()[0]:
            return []   # a private-model entity: no card for this reader
        # Curated description first (meta.headline — the human-edited slot),
        # else the newest promoted fact. Without the preference, every
        # librarian tier-1 promotion displaced what she wrote (Krem's jank
        # find, 2026-07-24).
        row = cursor.execute(
            "SELECT content FROM chunks WHERE entity_id = ? AND tier = 1 "
            "AND private_key IS NULL "
            + (f"AND {gate} " if gate else '') +
            "AND json_extract(meta, '$.pruned_at') IS NULL "
            "AND json_extract(meta, '$.superseded_at') IS NULL "
            "ORDER BY COALESCE(json_extract(meta, '$.headline'), 0) DESC, "
            "created DESC, id DESC LIMIT 1", (eid,)).fetchone()
        if row and row[0]:
            lines.append(' '.join(row[0].split()))
        raw = cursor.execute('SELECT meta FROM entities WHERE id = ?',
                             (eid,)).fetchone()
        try:
            f = (json.loads(raw[0]) or {}).get('fields') or {}
        except Exception:
            f = {}
        for key, label in fields:
            val = ' '.join(str(f.get(key) or '').split())
            if val and val.lower() not in ('false', 'none'):
                lines.append(f"{label}: {val}")
        out, used = [], 0
        for ln in lines:
            if used + len(ln) > cap:
                room = cap - used
                if room > 40:
                    out.append(ln[:room].rsplit(' ', 1)[0] + '…')
                break
            out.append(ln)
            used += len(ln) + 1
        return out
    except Exception as e:
        logger.warning(f"[MINDPALACE] entity card skipped: {e}")
        return []


def _query_card(query, scope):
    """(name, card_lines) when the whole query IS an entity name or nickname
    in scope — she looked THEM up, so the card comes too. None otherwise."""
    q = (query or '').strip().lower()
    if not q or len(q) > 64:
        return None
    try:
        from plugins.mindpalace.tools import metadata as md
        with _get_connection() as conn:
            cursor = conn.cursor()
            amap = md.alias_map(md.entity_aliases(cursor, scope))
            pair = amap.get(q)
            if not pair:
                return None
            lines = _entity_card(cursor, pair[0])
            return (pair[1], lines) if lines else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# A tick is for ONE address (2026-12-10). "Allow email" and "Allow call" on a
# person's card are the person's permission for THAT address and THAT number:
# her mail tools, the unattended auto-reply and calendar invites go by them.
# An import, a merge or a transfer could put another address under a tick
# nobody gave it (a file's fields win per key; a merge fills an empty
# address; the classic store's tick landed over the palace's address). The
# address and its tick are one unit: where something that is not the
# person's own save changes the address, the tick does not stand.

TICKED = (('email', 'allow_email'), ('phone', 'allow_call'))


def ticked(value) -> bool:
    """Is this stored tick ON? A real true, or what a file may carry in its
    place ("true", 1, "yes", "on"). Anything else is off, the text "false"
    included: the contact book read ticks with bool(), so "false" granted,
    and "true" walked past a rule that looked for a real true."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return isinstance(value, str) and value.strip().lower() in ('true', '1', 'yes', 'on')


def _same_contact(field, a, b) -> bool:
    a, b = str(a or '').strip(), str(b or '').strip()
    if field == 'phone':
        # the same digits, or the same number with and without its country
        # code: "+1 555 010 0100" and "555 010 0100" (a shared tail of ten
        # digits or more). Seven let a tick given for "010 0100" stand over
        # that tail in any other area code.
        a, b = re.sub(r'\D', '', a), re.sub(r'\D', '', b)
        short, long_ = sorted((a, b), key=len)
        return bool(short) and (a == b or (len(short) >= 10 and long_.endswith(short)))
    return bool(a) and a.lower() == b.lower()


def honest_ticks(before: dict, after: dict, source: dict = None) -> list:
    """`after`: a card's fields about to be stored by something that is not
    the person's own save. A true tick stays only over the address it was
    given for: the one `before` held under a true tick, or the one a trusted
    `source` (the person's own older store) held under ITS true tick, landing
    on a card that had no address. Anything else is cleared in `after`.
    Returns the ticks cleared."""
    before, source, cleared = before or {}, source or {}, []
    for field, tick in TICKED:
        if tick not in after:
            continue
        if not ticked(after[tick]):
            after[tick] = False             # whatever stood there, it is stored as a plain "off"
            continue
        addr = after.get(field)
        if ticked(before.get(tick)) and _same_contact(field, before.get(field), addr):
            after[tick] = True
            continue
        if (ticked(source.get(tick)) and _same_contact(field, source.get(field), addr)
                and not str(before.get(field) or '').strip()):
            after[tick] = True
            continue
        after[tick] = False
        cleared.append(tick)
    return cleared


# ---------------------------------------------------------------------------
# Contacts provider — while the palace is active, person entities ARE the
# contact book. email/twilio resolve people through core.contacts; fields
# live in entities.meta.fields (template system). Registered at module load,
# unregistered by plugin_loader.unload_plugin.

def _get_people_provider(scope='default'):
    if not _ensure_db():
        return []
    cond, params = _scope_condition(scope)
    with _get_connection() as conn:
        cur = conn.cursor()
        rows = cur.execute(
            f"SELECT id, name, meta, created, updated FROM entities "
            f"WHERE kind = 'person' AND {cond} "
            # her email/phone tools on a cloud model do not get private-model people
            + ("AND wr_private = 0 " if cloud_turn() else '') +
            f"ORDER BY name COLLATE NOCASE",
            params).fetchall()
    out = []
    for eid, name, meta_raw, created, updated in rows:
        try:
            meta = json.loads(meta_raw) if meta_raw else {}
        except Exception:
            meta = {}
        f = meta.get('fields') or {}
        out.append({
            'id': eid, 'name': name,
            'relationship': f.get('relationship'), 'phone': f.get('phone'),
            'email': f.get('email'), 'address': f.get('address'),
            'notes': f.get('notes'), 'created_at': created, 'updated_at': updated,
            'email_whitelisted': ticked(f.get('allow_email')),
            'call_whitelisted': ticked(f.get('allow_call')),
        })
    return out


def on_load():
    """The loader calls this every time it registers this module, fresh or
    reused from sys.modules: the palace's registrations with core live here
    and nowhere else. At import time they landed from any stray import (a
    leftover drain thread, a layer plugin) while the switch was off, and a
    copy imported that way was then reused silent for the whole session
    (migration hunt 2026-11-01, D1; hunt of the hunt H2). plugin_loader
    unwinds both on unload/refusal."""
    global _backfill_stop
    _backfill_stop = False                  # loaded again: sweeps may run (a reused module keeps its globals)
    try:
        from core.contacts import register_provider as _register_contacts_provider
        _register_contacts_provider('mindpalace', _get_people_provider)
    except Exception as e:
        logger.warning(f"[MINDPALACE] contacts provider registration failed: {e}")
    try:
        from plugins.mindpalace.tools import prompt_audit
        prompt_audit.register()
    except Exception as e:
        logger.warning(f"[MINDPALACE] prompt audit sink registration failed: {e}")
    try:
        from plugins.mindpalace.tools import daily
        daily.start()                       # days are recorded after each daily compact
    except Exception as e:
        logger.warning(f"[MINDPALACE] daily layer listener not started: {e}")


def shutdown():
    """Unload or app exit: the backfill sweep stops after its batch and the
    prompt ledger flushes. A palace unloaded by the engine switch kept its
    threads writing mind.db (migration hunt 2026-11-01, D6)."""
    global _backfill_stop
    _backfill_stop = True
    dl = sys.modules.get('plugins.mindpalace.tools.daily')
    if dl is not None:
        dl.stop()
    pa = sys.modules.get('plugins.mindpalace.tools.prompt_audit')
    if pa is not None:
        try:
            pa.flush(force=True)
        except Exception as e:
            logger.debug(f"[MINDPALACE] shutdown flush skipped: {e}")



# ── The old module names ──
# `_db_initialized`, `_backfill_done`, `_name_seen` and the rest were module
# globals. Tests set them from outside (about a hundred places), and so does a
# layer plugin. They still can: on THIS module they are now the current
# store's fields, so a test that sets one acts on the store its file belongs
# to, and nothing it sets is quietly ignored. Inside this file nothing uses
# them. A name set before the test has said which file (no store to give it
# to yet) is kept as the starting value of the store that file gets.
# (A second copy of this file loaded by path has no module object to hang
# them on; there they are plain attributes nobody reads.)

_OLD_NAMES = {'_db_initialized': ('ready', False), '_backfill_done': ('backfill_done', False),
              '_backfill_running': ('backfill_running', False), '_latch_resets': ('latch_resets', 0),
              '_name_seen': ('name_seen', None), '_dark_cache': ('dark_cache', None),
              '_mem_matrix_cache': ('mem_matrix', None)}


def _store_or_none():
    try:
        return _store()
    except RuntimeError:        # a test that has not said which file yet
        return None


def _old_name(field, default):
    def get(self):
        st = _store_or_none()
        if st is not None:
            return getattr(st, field)
        return _seed.setdefault(field, {}) if field == 'mem_matrix' else _seed.get(field, default)

    def put(self, value):
        st = _store_or_none()
        if st is not None:
            setattr(st, field, value)
        else:
            _seed[field] = value
    return property(get, put)


class _PalaceModule(type(sys)):
    pass


for _name, (_field, _default) in _OLD_NAMES.items():
    setattr(_PalaceModule, _name, _old_name(_field, _default))
del _name, _field, _default
if sys.modules.get(__name__) is not None and sys.modules[__name__].__dict__ is globals():
    sys.modules[__name__].__class__ = _PalaceModule
