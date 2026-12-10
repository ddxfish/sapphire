# core/plugins/mindpalace/tools/ledger.py
# The Ledger — append-only change stream over the mind (Ledger v1, 2026-07-12).
#
# Design contract (Krem's rulings, tmp/v3-memory-boost.md):
#   - APPEND-ONLY. This module has no UPDATE or DELETE path and none may be
#     added — rows are deterministic and hash-chain-ready for the future
#     tamper-proof memory (prev_hash/row_hash retrofit cleanly onto a table
#     nothing ever rewrites). The destructors live OUTSIDE this module, both
#     typed-confirm human-only: delete_scope razes a whole scope, ledger
#     included ("ALL of it goes"); the clear_ledger maintenance action razes
#     one scope's ledger history and records the clearing as the fresh
#     ledger's first row.
#   - FAILURE-ISOLATED. record() never raises — a ledger bug must never block
#     the memory operation it describes.
#   - Rows ride the CALLER'S transaction when a cursor is passed (the row
#     commits/rolls back atomically with the op); standalone mode opens its
#     own connection.
#
# actor:  user | ai | librarian | import | system
# action: saved|edited|removed|deleted|retired|restored|merged|promoted|
#         atomized|linked|imported|pass|favorite|unfavorite
# parent_id: librarian pass children point at their pass row.

import json
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


def _now():
    """Ledger timestamps carry microseconds (unlike pt._now's seconds): the
    unread window is `ts > last_read_ts`, and at seconds precision a change
    landing in the same second as her read would be swallowed. Same ISO-UTC
    format family — lexicographic order stays chronological."""
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')

SUMMARY_MAX = 300
TAIL_LINES = 8        # read_self tail: last N qualifying lines
TAIL_CHARS = 640      # ...hard-capped at this many chars
TAIL_LINE_CHARS = 80  # ...and each line capped too: the tail is an OVERVIEW
                      # (~all 10 lines visible) — read_ledger holds the detail

# The read_self tail and the "while you were away" unread count share one
# exclusion rule: her own routine 'ai' rows stay out (she was there when they
# happened) and librarian pass CHILDREN collapse into their parent line.
SHEET_WHERE = "actor != 'ai' AND parent_id IS NULL"


def _pt():
    from plugins.mindpalace.tools import palace_tools
    return palace_tools


def preview(text, n=60):
    text = ' '.join((text or '').split())
    return text[:n] + ('…' if len(text) > n else '')


def _row_private(cur, pt, layer, target, private):
    """Does this ledger row hold private-model words? A row copies memory
    text (previews, before/after), so it carries the same mark: the caller
    says so, or a private model wrote it, or its target chunk is private.
    The sheet is outside the filter. Unknown = public."""
    if private is not None:
        return int(bool(private))
    try:
        if layer == 'self':
            return 0
        if pt._provider_private(pt._turn_writer()[0], unsure=True):
            return 1
        if target is not None and str(target).isdigit() and layer != 'scopes':
            return int(pt._chunk_is_private(cur, int(target)))
    except Exception:
        pass
    return 0


def _number(cursor):
    """A new entry's number, off the palace's one counter (tools/ids.py): she
    is shown an entry as `[N]`, exactly like a memory, and the two must never
    be the same number. On the caller's cursor, inside its transaction (the
    store's open lock is not reentrant, and its migrations write entries).
    Above every entry there is, so newest is still the highest number even
    where old entries could not be moved onto the counter."""
    from plugins.mindpalace.tools import ids
    top = cursor.execute('SELECT COALESCE(MAX(id), 0) FROM ledger').fetchall()[0][0]
    return ids.reserve(cursor, above=top)


def entry_number(cursor, n):
    """The id of the entry a number from OUTSIDE names (read_ledger's id=):
    its own, else the one it carried before the ledger was renumbered, so
    "reverted run [812]" in an old line still opens that run. Unknown: as
    given, and the caller's own "no such entry" speaks."""
    if cursor.execute('SELECT 1 FROM ledger WHERE id = ?', (n,)).fetchone():
        return n
    row = cursor.execute('SELECT id FROM ledger WHERE was = ? ORDER BY id LIMIT 1', (n,)).fetchone()
    return row[0] if row else n


def record(scope, actor, action, layer=None, target=None, summary='',
           detail=None, parent_id=None, cursor=None, private=None):
    """Append one ledger row. Returns the row id (the number it was given,
    never `lastrowid`: another insert on the cursor would answer for it), or
    None on failure — logged, never raised. private: see _row_private (None =
    work it out)."""
    try:
        pt = _pt()
        row = (_now(), scope, actor, action, layer,
               str(target) if target is not None else None,
               (summary or '')[:SUMMARY_MAX],
               json.dumps(detail, ensure_ascii=False) if detail else None,
               parent_id)
        sql = ('INSERT INTO ledger (id, numbered, ts, scope, actor, action, layer, target, '
               'summary, detail, parent_id, wr_private) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')
        if cursor is not None:
            rid = _number(cursor)
            cursor.execute(sql, (rid,) + row + (_row_private(cursor, pt, layer, target, private),))
            return rid
        with pt._get_connection() as conn:
            cur = conn.cursor()
            rid = _number(cur)
            cur.execute(sql, (rid,) + row + (_row_private(cur, pt, layer, target, private),))
            conn.commit()
            return rid
    except Exception as e:
        logger.warning(f"[MINDPALACE] Ledger write skipped ({actor}/{action}): {e}")
        return None


def _gate(col='wr_private'):
    """' AND <col> = 0' for a reader not given private-model rows. A ledger
    row copies memory text, so her reads of it (the tail in read_self,
    read_ledger) carry the same gate as the memories. The app reads all."""
    try:
        return '' if _pt().reader_private() else f' AND {col} = 0'
    except Exception:
        return f' AND {col} = 0'


# A prompt row keeps the text a piece or prompt had BEFORE it was moved into
# the vault (rows written inside the vault are names only). The row itself is
# never changed: this module is append-only. What changes is what a reader is
# shown: the text is withheld unless that reader may read the vault now
# (isolation hunt F5, 2026-11-26).
VAULT_WITHHELD = ("[withheld: this is in the prompt vault now. A private chat can read it "
                  "while the vault is unlocked.]")


def vault_held(layer, target) -> bool:
    """Is this a prompt row about something the vault holds now, locked or
    not? Cannot tell = yes."""
    if layer != 'prompt' or not target:
        return False
    kind, _, rest = str(target).partition('/')
    try:
        from core import prompt_vault
        if kind == 'component':
            ctype, _, key = rest.partition('/')
            return prompt_vault.holds_piece(ctype, key)
        if kind == 'monolith':
            return prompt_vault.holds_prompt(rest)
    except Exception:
        return True
    return False


def shown_detail(layer, target, detail, person=False):
    """A row's detail as this reader may have it. `person` = the app's own
    page, which reads the vault whenever it is unlocked; her tools read it
    only inside a private chat's turn (the vault's reader rule)."""
    if not isinstance(detail, dict) or not ('before' in detail or 'after' in detail):
        return detail
    if not vault_held(layer, target):
        return detail
    try:
        from core import prompt_vault
        if prompt_vault.vault_unlocked() and (person or prompt_vault.reader_ok()):
            return detail
    except Exception:
        pass
    return {**detail, **{k: VAULT_WITHHELD for k in ('before', 'after') if k in detail}}


def mark_read(cursor, scope):
    """Stamp the watermark: she has read this scope's ledger. Powers the
    'while you were away' unread window. Never raises."""
    try:
        cursor.execute(
            'INSERT INTO ledger_reads (scope, last_read_ts) VALUES (?, ?) '
            'ON CONFLICT(scope) DO UPDATE SET last_read_ts = excluded.last_read_ts',
            (scope, _now()))
    except Exception as e:
        logger.warning(f"[MINDPALACE] Ledger watermark skipped: {e}")


def unread_count(cursor, scope):
    """Sheet-visible rows newer than the watermark (all of them before the
    first read). Never raises."""
    try:
        since = last_read_ts(cursor, scope)
        sql = f'SELECT COUNT(*) FROM ledger WHERE scope = ? AND {SHEET_WHERE}'
        params = [scope]
        if since:
            sql += ' AND ts > ?'
            params.append(since)
        return cursor.execute(sql, params).fetchone()[0]
    except Exception:
        return 0


def last_read_ts(cursor, scope):
    try:
        row = cursor.execute('SELECT last_read_ts FROM ledger_reads WHERE scope = ?',
                             (scope,)).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def tail_block(cursor, scope, depth=2):
    """The read_self tail: newest first, capped by depth — 4 lines at wake
    depth ≤1, TAIL_LINES/TAIL_CHARS at depth 2 (Krem's trim, 2026-07-27:
    the tail is a glance, read_ledger is the stream). Returns '' when
    nothing qualifies. Degrades to '' on any error — the ledger can never
    break a working read_self."""
    try:
        depth = depth or 0   # {"depth": null} must read like depth 0
        n_lines = TAIL_LINES if depth >= 2 else 4
        n_chars = TAIL_CHARS if depth >= 2 else 360
        total = cursor.execute(
            f'SELECT COUNT(*) FROM ledger WHERE scope = ? AND {SHEET_WHERE}',
            (scope,)).fetchone()[0]
        if not total:
            return ''
        # At wake depth the Recent block already shows what was saved, so
        # plain 'saved' rows stay out of the tail there; quiet librarian
        # nights ("nothing to do") fold into one line instead of pushing
        # the human's own edits off the end (2026-10-31).
        # 'recorded' (a day kept, one line a night) stays out with them:
        # read_ledger still shows it (scout hunt 2026-11-20).
        where = SHEET_WHERE + (" AND l.action NOT IN ('saved', 'recorded')" if depth else '') + _gate('l.wr_private')
        rows = cursor.execute(
            f"SELECT l.ts, l.actor, l.summary, "
            f"  (SELECT r.summary FROM ledger r WHERE r.parent_id = l.id "
            f"   AND r.action = 'report' ORDER BY r.id DESC LIMIT 1) "
            f"FROM ledger l WHERE l.scope = ? AND {where} "
            f"ORDER BY l.id DESC LIMIT ?", (scope, n_lines * 3)).fetchall()
        head = "◆ Ledger (newest first)"
        lines, used = [], len(head)
        shown, quiet, quiet_day = 0, 0, None
        for ts, actor, summary, report in rows:
            text = report or summary or ''
            if actor == 'librarian' and text.endswith(': nothing to do'):
                quiet += 1
                quiet_day = quiet_day or (ts or '')[:10]
                continue
            if quiet:
                line = f"- [{quiet_day}] librarian: {quiet} quiet night{'s' if quiet > 1 else ''}, nothing to do"
                quiet, quiet_day = 0, None
                if used + len(line) + 1 <= n_chars and shown < n_lines:
                    lines.append(line)
                    used += len(line) + 1
                    shown += 1
            if shown >= n_lines:
                break
            line = f"- [{(ts or '')[:10]}] {actor}: {text}"
            if len(line) > TAIL_LINE_CHARS:
                line = line[:TAIL_LINE_CHARS - 1] + '…'
            if used + len(line) + 1 > n_chars:
                break
            lines.append(line)
            used += len(line) + 1
            shown += 1
        if quiet and shown < n_lines:
            lines.append(f"- [{quiet_day}] librarian: {quiet} quiet night{'s' if quiet > 1 else ''}, nothing to do")
        if not lines:
            return ''
        unread = unread_count(cursor, scope)
        if unread > shown:
            lines.append(f"…{unread} unread since your last read — read_ledger(new_only=true)")
        return "\n".join([head] + lines)
    except Exception as e:
        logger.warning(f"[MINDPALACE] Ledger tail skipped (sheet unaffected): {e}")
        return ''


def read_block(cursor, scope, count=20, since_ts=None):
    """The read_ledger tool body: the full stream, newest first. Unlike the
    tail this shows EVERY actor (her own routine rows included — she may be
    checking her own trail) with uncapped summaries; librarian pass children
    still collapse into their parent pass line. Every line leads with its row
    [id] — the handle read_ledger(id=…) dives on. Returns (text, shown)."""
    where = 'l.scope = ? AND l.parent_id IS NULL' + _gate('l.wr_private')
    params = [scope]
    if since_ts:
        where += ' AND l.ts > ?'
        params.append(since_ts)
    total = cursor.execute(f'SELECT COUNT(*) FROM ledger l WHERE {where}',
                           params).fetchone()[0]
    if not total:
        return '', 0
    # Append-only overlays: the newest 'noted' child (post-hoc human
    # annotation) rides the line; the newest 'report' child (a librarian
    # run's after-action) REPLACES a run row's "running…" summary.
    rows = cursor.execute(
        f"SELECT l.id, l.ts, l.actor, l.action, l.layer, l.target, l.summary, "
        f"  (SELECT n.summary FROM ledger n WHERE n.parent_id = l.id "
        f"   AND n.action = 'noted' ORDER BY n.id DESC LIMIT 1), "
        f"  (SELECT r.summary FROM ledger r WHERE r.parent_id = l.id "
        f"   AND r.action = 'report' ORDER BY r.id DESC LIMIT 1) "
        f"FROM ledger l WHERE {where} ORDER BY l.id DESC LIMIT ?",
        params + [count]).fetchall()
    lines = []
    for rid, ts, actor, action, layer, target, summary, note, report in rows:
        when = (ts or '')[:16].replace('T', ' ')
        bits = f"{actor} {action}" + (f" ({layer})" if layer else '')
        line = f"- [{rid}] {when} · {bits}: {report or summary}"
        if note:
            line += f" ({note})"
        lines.append(line)
    if total > len(rows):
        lines.append(f"…and {total - len(rows)} more")
    return "\n".join(lines), len(rows)


DETAIL_VALUE_CHARS = 4000   # per rendered detail value in the id= deep view
DETAIL_CHILD_LINES = 15     # pass children shown before "…and K more"


def _clip(text, n=DETAIL_VALUE_CHARS):
    text = str(text)
    return text if len(text) <= n else text[:n] + '… [truncated]'


def detail_block(cursor, scope, ids):
    """read_ledger(id=…): the full rows behind the stream lines — every
    column plus the detail JSON rendered readable (field diffs as old → new,
    before/after/reason for prompt rows) and any librarian-pass children.
    Scope-guarded: another scope's ids read as not found. Returns
    (text, shown)."""
    out, shown = [], 0
    for asked in ids:
        rid = entry_number(cursor, asked)       # the number it had before the renumbering opens it too
        row = cursor.execute(
            'SELECT id, ts, actor, action, layer, target, summary, detail '
            'FROM ledger WHERE id = ? AND scope = ?' + _gate(), (rid, scope)).fetchone()
        if not row:
            out.append(f"[{asked}] — no such entry in this scope")
            out.append('')
            continue
        rid, ts, actor, action, layer, target, summary, detail = row
        when = (ts or '')[:16].replace('T', ' ')
        head = f"[{rid}] {when} · {actor} {action}" + (f" ({layer})" if layer else '')
        if rid != asked:
            head += f" (was [{asked}])"
        if target:
            head += f" → {target}"
        out.append(head)
        if summary:
            out.append(f"  {summary}")
        note = cursor.execute(
            "SELECT summary FROM ledger WHERE parent_id = ? AND scope = ? "
            "AND action = 'noted' ORDER BY id DESC LIMIT 1",
            (rid, scope)).fetchone()
        if note:
            out.append(f"  noted later — {note[0]}")
        report = cursor.execute(
            "SELECT summary FROM ledger WHERE parent_id = ? AND scope = ? "
            "AND action = 'report' ORDER BY id DESC LIMIT 1",
            (rid, scope)).fetchone()
        if report:
            out.append(f"  after-action — {report[0]}")
        if detail:
            try:
                d = json.loads(detail)
            except Exception:
                d = None
            if isinstance(d, dict):
                d = shown_detail(layer, target, d)
                fields = d.pop('fields', None)
                if isinstance(fields, dict):
                    for k in sorted(fields):
                        pair = fields[k]
                        old, new = (pair if isinstance(pair, (list, tuple))
                                    and len(pair) == 2 else ('', pair))
                        out.append(f'  {k}: "{_clip(old)}" → "{_clip(new)}"')
                for key in ('reason', 'before', 'after'):
                    if key in d:
                        out.append(f"  {key}: {_clip(d.pop(key))}")
                for k, v in d.items():
                    out.append(f"  {k}: {_clip(json.dumps(v, ensure_ascii=False))}")
            else:
                out.append(f"  detail: {_clip(detail)}")
        kid_total = cursor.execute(
            'SELECT COUNT(*) FROM ledger WHERE parent_id = ? AND scope = ?',
            (rid, scope)).fetchone()[0]
        if kid_total:
            kids = cursor.execute(
                'SELECT id, action, summary FROM ledger '
                'WHERE parent_id = ? AND scope = ?' + _gate() + ' ORDER BY id LIMIT ?',
                (rid, scope, DETAIL_CHILD_LINES)).fetchall()
            out.append(f"  children ({kid_total}):")
            for kid, kaction, ksummary in kids:
                out.append(f"    [{kid}] {kaction}: {preview(ksummary, 70)}")
            if kid_total > len(kids):
                out.append(f"    …and {kid_total - len(kids)} more")
        shown += 1
        out.append('')
    while out and not out[-1]:
        out.pop()
    return "\n".join(out), shown
