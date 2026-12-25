# core/notify.py - the notification center's engine (tmp/notification-center-plan.md)
#
# A toast is what you did; a notification is what happened to you. Rows live
# here, in user/notifications.json (a ring of RING rows; active rows are never
# pruned), and reach every tab over the bus as `notification`. Beside it,
# user/notifications-once.json is the ledger of keys posted with once=True: a
# boot result says itself one time ever, however the ring, a dismiss or Clear
# all treat its row. The browser
# half, shared/notify.js, paints toasts FROM rows; flash() is the passthrough,
# a toast with no row. Levels: info is the log (never toasts, never counts),
# success toasts, warning counts yellow, error and critical count red,
# critical sticks until clicked. A progress row starts 'active', sorts first
# everywhere and cannot be cleared until it ends; its ticks ride the bus only
# (`notification_progress`), the file sees state changes.
#
# Never a private chat name in a row: there is no chat field, and a caller in
# a private context passes private=True, which turns the row into a flash.
#
# Publishers of the old events keep publishing them: the routing table in
# init() turns plugin_notice, plugin_load_error, plugin_reloaded,
# continuity_task_error, sapphire_health_alert and stt_error into rows or
# flashes here, so every plugin written against those lands in the center
# unchanged. A row born on the server carries no origin (every tab paints
# it); a row posted by a tab carries that tab's origin and the bus client
# skips its own echo (it painted the toast before the POST).
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from core import paths
from core import acting
from core.fs_utils import Held, JsonFile

logger = logging.getLogger(__name__)

LEVELS = ('info', 'success', 'warning', 'error', 'critical')
STATES = ('open', 'active', 'done', 'failed')
RING = 500
TITLE_MAX, BODY_MAX, KEY_MAX = 200, 1000, 128
TICK_S = 0.1                      # progress ticks on the bus: at most this often per row
PHASES = (None, 'waiting', 'stalled')   # what an active row is doing besides moving: in line, or not moving
SWEEP_S = 2.0                     # how often watched rows are checked for a stall
PROJECT_ROOT = Path(__file__).absolute().parent.parent
STORE = paths.user('notifications.json')

_lock = threading.RLock()
_rows: dict = {}                  # id -> row; insertion order = creation, or the last re-fire
_once: list = []                  # keys ever posted with once=True, oldest first (the ledger file)
_last_tick: dict = {}             # id -> time of the last tick that went out
_moved: dict = {}                 # id -> time its producer last ticked it (a throttled tick counts)
_watch: dict = {}                 # id -> {'after', 'hosts', 'why'}: rows the stall watch looks at
_dog = None                       # the stall watch thread, started by the first watch()
_KEEP = object()
_loaded = False
_hooked = False


# ── Whose a row is (v3 rung 4-10b) ──
# A row was nobody's: every person saw every row, a key like `task:Morning`
# was one row for everyone (one person's failure wrote over another's), and
# Clear all emptied everyone's list. A row is the HOUSE'S unless its caller
# says whose it is (`owner=`): a toast a person's own tab posted, the fate of
# a person's own task. Stored as every other owner is (core/acting.py): the
# key `person` holding a plain id, and NO KEY = the house's, which is every
# row written before this and every row a one-person install writes.
#   - a person sees and handles their own rows and the house's; never another's
#   - the house's own code (nobody acting) sees them all
#   - a row's events go to its owner's tabs (the house's: to everyone's)
# The id never leaves: what a caller, a tab or the bus is given has no `person`.

def _stored(owner):
    """The id to write for `owner` (a person), or None: the house's row."""
    return None if owner is None else acting.stamp(owner)


def _mine(row, me):
    """May `me` see and handle this row? `me` None: the house's own code."""
    if me is None or acting.PERSON_KEY not in row:
        return True
    return acting.owner_of(row.get(acting.PERSON_KEY)) == me


def _whose(row):
    """Whose tabs hear about this row: its person's, or everyone's."""
    return acting.owner_of(row[acting.PERSON_KEY]) if acting.PERSON_KEY in row else acting.EVERYONE


def _out(row):
    """The row as it is handed out: a copy, without the owner's id."""
    out = dict(row)
    out.pop(acting.PERSON_KEY, None)
    return out


def _publish(event, data, owner=None):
    """`owner`: whose tabs this goes to (a person, acting.EVERYONE). None: everyone's."""
    try:
        from core.event_bus import publish
        if isinstance(data, dict) and data.get('kept') is True:
            data = dict(data, private=True)      # a kept row's events say so: an API token's stream leaves them out (auth.token_may_see)
        publish(event, data, ephemeral=True,     # tabs fetch the list on connect; no replay
                owner=acting.EVERYONE if owner is None else owner)
    except Exception as e:
        logger.debug(f"[NOTIFY] publish {event} failed: {e}")


def _text(s, cap):
    return str(s if s is not None else '')[:cap]


def _clean_go(go):
    """A click target: {view, tab?, key?} or {hash}. Anything else is None."""
    if not isinstance(go, dict):
        return None
    if isinstance(go.get('hash'), str) and go['hash'].startswith('#'):
        return {'hash': go['hash'][:200]}
    if isinstance(go.get('view'), str) and go['view']:
        out = {'view': go['view'][:64]}
        for k in ('tab', 'key'):
            if isinstance(go.get(k), str) and go[k]:
                out[k] = go[k][:64]
        return out
    return None


def _clean_action(action):
    """A row's button: {repair, label} naming a registered repair. A bare
    name is fine. Anything else is None. The name is checked when the button
    is pressed, not here: rows outlive the process that registered it."""
    if isinstance(action, str):
        action = {'repair': action}
    if not isinstance(action, dict) or not isinstance(action.get('repair'), str) or not action['repair']:
        return None
    label = action.get('label') if isinstance(action.get('label'), str) else ''
    return {'repair': action['repair'][:64], 'label': (label.strip() or 'Repair')[:32]}


def _load():
    global _loaded
    with _lock:
        if _loaded:
            return
        _loaded = True
        _sweep_strays()
        try:
            data = _ROWS.read()
        except Held as e:
            # Starts empty for now, and saves nothing over the file until it has been read (_save_locked)
            logger.warning(f"[NOTIFY] {e}")
            data = []
        rows, swept = _from_file(data)
        _rows.update(rows)
        if swept:
            _save_locked()
            logger.info(f"[NOTIFY] {swept} active row(s) from the last run marked interrupted")
        try:
            _once[:] = [k for k in _ONCE.read() if isinstance(k, str)]
        except Held as e:
            logger.warning(f"[NOTIFY] {e}")


def _from_file(data):
    """({id: row}, how many were swept) of the rows a file holds, as THIS run
    holds them: work the last process never finished is ended."""
    rows, swept = {}, 0
    for r in data:
        if not isinstance(r, dict) or not r.get('id'):
            continue
        if r.get('state') == 'active' and r.get('key') == 'restart':
            # the restart row (restarting()): this boot IS its ending
            r.update(state='done', level='success', body=r.get('title') or '', title='Restarted',
                     updated=time.time(), read=False)
        elif r.get('state') == 'active':         # work the last process never finished
            r.update(state='failed', level='warning', body='Interrupted by a restart.',
                     updated=time.time(), read=False, phase=None)
            swept += 1
        rows[r['id']] = r
    return rows, swept


def _once_path():
    return STORE.with_name('notifications-once.json')      # beside the ring, wherever the ring is (tests move it)


# The two files (core/fs_utils.JsonFile): the ring of rows, and the ledger of
# what was said ONCE, ever. A file that could not be READ at start used to be
# "no rows yet", and the first save put that over it: every notice the person
# had not read gone, and every said-once notice said again. Now nothing is
# saved over a file that was not read; once it can be read, what it holds comes
# back beneath what was added meanwhile.
_ROWS = JsonFile(lambda: STORE, list, what='The notification list', indent=None, mode=0o600)       # as they always were (mkstemp)
_ONCE = JsonFile(_once_path, list, what='The list of notices already said once', indent=None, mode=0o600)


def _once_back_locked():
    """The ledger could not be read when it was last asked for: asked again,
    and what it holds joins what this run added. Before a "was this said
    already?" is answered, not after it: answered from an empty memory, a
    notice said in an earlier run was said again."""
    if not _ONCE.held:
        return
    try:
        _once[:0] = [k for k in _ONCE.read() if isinstance(k, str) and k not in _once]
    except Held:
        pass


def _save_once_locked():
    try:
        _once_back_locked()
        _ONCE.write(list(_once))
    except Held:
        pass                                # still not readable: said at the load, nothing is written
    except Exception as e:
        logger.warning(f"[NOTIFY] could not write {_once_path().name}: {e}")


def _sweep_strays():
    """What a write that died left beside the store (the plug pulled between
    the temp file and the swap, hunt 6): `.notifications-xxxx.json`, a copy of
    the rows that then sat in user/ and rode in every backup. Old ones only."""
    try:
        for stem in (STORE.stem, _once_path().stem):
            for old in STORE.parent.glob(f'.{stem}-*.json'):
                try:
                    if time.time() - old.stat().st_mtime > 60:
                        old.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def _save_locked():
    try:
        if _ROWS.held:
            theirs, _swept = _from_file(_ROWS.read())
            # a keyed row raised again this run IS the file's row of that key: one of them, this run's
            keyed = {(r.get('key'), r.get(acting.PERSON_KEY)) for r in _rows.values() if r.get('key')}
            back = {rid: r for rid, r in theirs.items()
                    if rid not in _rows and not (r.get('key') and (r.get('key'), r.get(acting.PERSON_KEY)) in keyed)}
            if back:                        # theirs first: they are the older rows
                mine = dict(_rows)
                _rows.clear()
                _rows.update(back)
                _rows.update(mine)
                _prune_locked()
        _ROWS.write(list(_rows.values()))
    except Held:
        pass                                # still not readable: said at the load, nothing is written
    except Exception as e:
        logger.warning(f"[NOTIFY] could not write {STORE.name}: {e}")


def _prune_locked():
    """Over the ring: the log (info, success) goes first, oldest first, then
    the rest, oldest first. Active rows never."""
    extra = len(_rows) - RING
    if extra <= 0:
        return
    quiet = [r['id'] for r in _rows.values() if r['state'] != 'active' and r['level'] in ('info', 'success')]
    loud = [r['id'] for r in _rows.values() if r['state'] != 'active' and r['level'] not in ('info', 'success')]
    for rid in (quiet + loud)[:extra]:
        _rows.pop(rid, None)


def notify(title, level='info', body='', source='core', go=None, key=None,
           private=False, origin=None, state='open', progress=None, once=False, action=None,
           phase=None, owner=None, kept=False):
    """A row, and the toast its level earns. Returns the row id, or None for a
    flash (private=True). A key makes the row re-fire instead of piling up:
    the row with that key is updated, marked unread and moved to the front.
    once=True with a key: posted one time ever. The key goes on the ledger
    (user/notifications-once.json) and a key already there posts nothing, even
    after the ring, a dismiss or Clear all took the row (a boot result that
    must say itself once, not once per boot its row is missing).
    action: a one-click fix the row wears as a button - a name given to
    register_repair(), or {repair, label}. See repair().
    phase: 'waiting' for an active row whose work has not started (it is in
    line behind another); the stall watch sets 'stalled' (watch()).
    owner: whose row it is (a person): theirs alone to see and handle, and a
    key is theirs too (two people's `task:Morning` are two rows). None: the
    house's, which everyone sees.
    kept: the row is about something an API token is never shown (a private
    task): the person sees it as any row; a token's list and its event stream
    do not carry it."""
    level = level if level in LEVELS else 'info'
    phase = phase if phase in PHASES and state == 'active' else None
    title = _text(title, TITLE_MAX).strip() or 'Notification'
    body = _text(body, BODY_MAX)
    if private:
        flash(f"{title}: {body}" if body else title, level, origin=origin)
        return None
    _load()
    now = time.time()
    pid = _stored(owner)
    with _lock:
        row = None
        if key:
            key = _text(key, KEY_MAX)
            row = next((r for r in _rows.values() if r.get('key') == key and r.get(acting.PERSON_KEY) == pid), None)
            if once:
                said = key if pid is None else f"{key}|{pid}"     # one time ever, for each owner
                _once_back_locked()
                if said in _once:
                    return row['id'] if row else None
                _once.append(said)
                del _once[:-RING]
                _save_once_locked()
                if row is not None:                   # said before the ledger existed: on the ledger now, not said again
                    return row['id']
        if row is not None:
            _rows.pop(row['id'], None)
            row.update(title=title, body=body, level=level, updated=now, read=False,
                       state=state if state in STATES else 'open', progress=progress, phase=phase,
                       source=_text(source or row.get('source') or 'core', 64))
            if go is not None:
                row['go'] = _clean_go(go)
            if action is not None:
                row['action'] = _clean_action(action)
            row.pop('kept', None)
        else:
            row = {'id': uuid.uuid4().hex[:12], 'ts': now, 'updated': now, 'level': level,
                   'title': title, 'body': body, 'source': _text(source or 'core', 64),
                   'state': state if state in STATES else 'open', 'progress': progress,
                   'go': _clean_go(go), 'key': key or None, 'read': False,
                   'action': _clean_action(action), 'phase': phase}
            if pid is not None:
                row[acting.PERSON_KEY] = pid
        if kept:
            row['kept'] = True
        _rows[row['id']] = row
        _prune_locked()
        _save_locked()
        out, whose = _out(row), _whose(row)
    _publish('notification', dict(out, origin=origin), whose)
    return out['id']


def flash(message, level='info', seconds=None, origin=None):
    """A toast with no row: the passthrough for click feedback and for words
    not worth the log. It is what YOU did: it goes to the tabs of whoever is
    acting (a private context's words, which notify() turns into a flash,
    never reach another person's screen), and to everyone's when nobody is."""
    _publish('notification_flash', {'message': _text(message, 500),
                                    'level': level if level in LEVELS else 'info',
                                    'seconds': seconds, 'origin': origin}, acting.person())


# ── progress rows ──────────────────────────────────────────────────────────

def begin(title, source='core', go=None, key=None, body='', phase=None, owner=None, kept=False):
    """Start an active row. Returns its id; move it with tick(), end it with finish().
    kept: about something an API token is never shown (see notify())."""
    return notify(title, 'info', body, source, go, key, state='active', phase=phase, owner=owner, kept=kept,
                  progress={'done': 0, 'total': 0, 'percent': None, 'indeterminate': True})


def tick(rid, done=None, total=None, percent=None, text=None, phase=_KEEP):
    """Move an active row along. Bus only, never the file; at most one tick per
    TICK_S per row (finish() always lands, and so does a change of phase).
    A tick is movement: one that names no phase takes a stalled row out of it,
    so a producer that means to keep saying 'stalled' passes it each time."""
    with _lock:
        row = _rows.get(rid)
        if not row or row['state'] != 'active':
            return
        turned = False
        if phase is _KEEP and row.get('phase') == 'stalled':
            phase = None
            if text is None:
                row['body'] = ''                # the watch's words, not the producer's
            if rid in _watch:
                _watch[rid]['why'] = ''
        if phase is not _KEEP and phase in PHASES and phase != row.get('phase'):
            row['phase'], turned = phase, True
        p = dict(row.get('progress') or {})
        if done is not None:
            p['done'] = int(done)
        if total is not None:
            p['total'] = int(total)
        if percent is None and p.get('total'):
            percent = 100.0 * p.get('done', 0) / p['total']
        if percent is not None:
            p['percent'] = max(0, min(100, int(percent)))
            p['indeterminate'] = False
        row['progress'] = p
        if text is not None:
            row['body'] = _text(text, BODY_MAX)
        now = time.time()
        _moved[rid] = now
        if not turned and now - _last_tick.get(rid, 0) < TICK_S:
            return
        _last_tick[rid] = now
        row['updated'] = now
        out = {'id': rid, 'progress': dict(p), 'body': row['body'], 'updated': now, 'phase': row.get('phase')}
        whose = _whose(row)
    _publish('notification_progress', out, whose)


def finish(rid, failed=False, body=None, title=None, origin=None, action=None, level=None):
    """End an active row: done (success) or failed (error). Unread again, so
    the end toasts and a failure counts red. origin: the tab whose click did
    the work skips the echo (it flashed its own words). action: the button a
    failed row wears (a retry, see repair()); a row that ended well wears none.
    level: for work that ended well but has something to say ('info', or
    'warning', which counts yellow): a backup that was made and is very large."""
    with _lock:
        row = _rows.get(rid)
        if not row or row['state'] != 'active':
            return
        _rows.pop(rid, None)
        p = dict(row.get('progress') or {})
        if not failed:
            p.update(percent=100, indeterminate=False)
        done_level = level if (not failed and level in ('info', 'warning')) else 'success'
        row.update(state='failed' if failed else 'done', level='error' if failed else done_level,
                   updated=time.time(), read=False, progress=p, phase=None,
                   action=_clean_action(action) if failed else None)
        if body is not None:
            row['body'] = _text(body, BODY_MAX)
        if title is not None:
            row['title'] = _text(title, TITLE_MAX)
        _rows[rid] = row
        for d in (_last_tick, _moved, _watch):
            d.pop(rid, None)
        _save_locked()
        out, whose = _out(row), _whose(row)
    _publish('notification', dict(out, origin=origin), whose)


# ── the stall watch ────────────────────────────────────────────────────────
# A download that stops moving used to sit at its last percent saying "in
# progress" (a first Whisper fetch: 19 minutes, 2026-11-24). A producer that
# knows its row should keep moving says so with watch(); a row quiet for that
# long turns 'stalled', says for how long, and, given the hosts it pulls from,
# says what core/net_check.py makes of them. Its next tick ends the stall.

def watch(rid, after=30, hosts=()):
    """Call this active row stalled once it has not ticked for `after` seconds.
    hosts: the servers it downloads from, checked when it stalls so the row
    can say why."""
    global _dog
    with _lock:
        if rid not in _rows:
            return
        _watch[rid] = {'after': float(after), 'hosts': tuple(hosts or ()), 'why': ''}
        _moved[rid] = time.time()
        if _dog is None or not _dog.is_alive():
            _dog = acting.house(target=_sweep_forever, name='notify-stall-watch', daemon=True)
            _dog.start()


def _sweep_forever():
    while True:
        time.sleep(SWEEP_S)
        try:
            _sweep()
        except Exception as e:
            logger.warning(f"[NOTIFY] stall watch: {e}")


def span_words(seconds):
    s = int(seconds)
    return f"{s} s" if s < 120 else f"{s // 60} min"


def _sweep(now=None):
    """One look at the watched rows. Returns the ids that turned stalled just now."""
    now = time.time() if now is None else now
    out, fresh = [], []
    with _lock:
        for rid, w in list(_watch.items()):
            row = _rows.get(rid)
            if not row or row['state'] != 'active':
                _watch.pop(rid, None)
                continue
            idle = now - _moved.get(rid, now)
            if idle < w['after']:
                continue
            if row.get('phase') != 'stalled':
                row['phase'], w['why'] = 'stalled', ''
                fresh.append((rid, w['hosts']))
            why = w['why'] or ('Checking the connection.' if w['hosts'] else '')
            row['body'] = _text(f"No movement for {span_words(idle)}. {why}".strip(), BODY_MAX)
            row['updated'] = now
            out.append({'id': rid, 'progress': dict(row.get('progress') or {}), 'body': row['body'],
                        'updated': now, 'phase': 'stalled'})
    for o in out:
        _publish('notification_progress', o)
    for rid, hosts in fresh:
        if hosts:
            acting.house(target=_say_why, args=(rid, hosts), name='notify-stall-why', daemon=True).start()
    return [rid for rid, _ in fresh]


def _say_why(rid, hosts):
    try:
        from core import net_check
        why = net_check.why(hosts)
    except Exception as e:
        logger.debug(f"[NOTIFY] stall check failed: {e}")
        return
    with _lock:
        if rid in _watch and (_rows.get(rid) or {}).get('phase') == 'stalled':
            _watch[rid]['why'] = why            # the next sweep puts it in the row


def size_words(n):
    n = max(0, int(n or 0))
    if n < 1000 * 1000:
        return f"{max(1, n // 1000)} KB" if n else "0 KB"
    mb = n / 1e6
    if mb < 10:
        return f"{mb:.1f} MB"
    return f"{mb:.0f} MB" if mb < 1000 else f"{mb / 1000:.1f} GB"


def bytes_words(done, total=None, rate=None):
    """'44 MB of 141 MB, 6.0 MB/s, about 16 s left'. rate in bytes a second."""
    out = [f"{size_words(done)} of {size_words(total)}" if total else f"{size_words(done)} so far"]
    if rate and rate > 0:
        out.append(f"{size_words(rate)}/s")
        if total and total > done:
            left = (total - done) / rate
            out.append(f"about {span_words(left) if left >= 1 else '1 s'} left")
    return ', '.join(out)


class _Handle:
    """What a producer holds while its row is active. lazy: the row is born on
    the first tick, so a library that finds everything cached makes no row."""

    def __init__(self, rid=None, born=None):
        self.id = rid
        self._born = born            # () -> rid, when lazy
        self._name = ''
        self._marks = []             # (monotonic time, bytes) over the last few seconds: the speed

    def _ensure(self):
        if self.id is None and self._born is not None:
            self.id = self._born()
        return self.id

    def update(self, done, total=None, text=None):
        if self._ensure():
            tick(self.id, done=done, total=total, text=text)

    def set(self, percent, text=None):
        if self._ensure():
            tick(self.id, percent=percent, text=text)

    def text(self, body):
        if self._ensure():
            tick(self.id, text=body)

    def name(self, what):
        """What is coming down now (a file): bytes() leads its words with it."""
        self._name = str(what or '')
        self._marks = []
        self.text(self._name)

    def bytes(self, done, total=None):
        """Bytes so far, said as size, speed and time left."""
        now = time.monotonic()
        self._marks = [m for m in self._marks if now - m[0] <= 5 and m[1] <= done] + [(now, done)]
        t0, d0 = self._marks[0]
        rate = (done - d0) / (now - t0) if now - t0 >= 1 else None
        words = bytes_words(done, total, rate)
        self.update(done, total, text=f"{self._name}: {words}" if self._name else words)


@contextmanager
def progress(title, source='core', go=None, key=None, body='', done_title=None, failed_title=None, lazy=False,
             words=str, stall=None, hosts=(), retry=None, owner=None):
    """with progress("Downloading voice Amy", source="piper") as p: p.update(done, total)
    Leaves done (done_title names the finished thing); an exception leaves
    failed with its words (failed_title names that) and is re-raised. words:
    the exception to those words, when a library's own mislead (core/hf_words.py
    for the Hugging Face hub). lazy: no row until the first tick, for work
    that is often already done. stall: seconds without a tick before the row
    says it is not moving (watch()); hosts: where it downloads from, so it can
    say why. retry: the repair a failed row offers as "Try again" (a name
    given to register_repair(), with its argument: 'switch:STT_PROVIDER=x').
    owner: whose row it is (see notify())."""
    def born():
        rid = begin(title, source, go, key, body, owner=owner)
        if stall:
            watch(rid, stall, hosts)
        return rid
    h = _Handle(None if lazy else born(), born if lazy else None)
    try:
        yield h
    except BaseException as e:
        if h.id is not None:
            finish(h.id, failed=True, body=words(e) or e.__class__.__name__, title=failed_title,
                   action={'repair': retry, 'label': 'Try again'} if retry else None)
        raise
    else:
        if h.id is not None:
            finish(h.id, title=done_title)


def tqdm_for(handle):
    """A tqdm class bound to a progress handle, for libraries that take
    tqdm_class= (huggingface_hub.hf_hub_download / snapshot_download) or read
    a module-level `tqdm` (openwakeword.utils). Born disabled: it never writes
    to stderr (the Windows [WinError 1] crash core/setup.py works around),
    tolerates the hub's extra kwargs (name=...), and counts bytes itself since
    a disabled tqdm stops counting. Only byte bars (unit B or iB) report;
    snapshot_download's file-count bar passes through silently. That one's
    total grows as files begin, so an early percent can step back. Returns
    None when tqdm cannot be imported: pass nothing then."""
    try:
        from tqdm.auto import tqdm as _base
    except Exception:
        return None

    class _Reporter(_base):
        def __init__(self, *a, **kw):
            self._unit = kw.get('unit')
            self._lk = threading.Lock()
            kw.pop('name', None)
            kw['disable'] = True
            super().__init__(*a, **kw)

        def update(self, n=1):
            with self._lk:
                self.n = (self.n or 0) + (n or 0)
                done, total = self.n, self.total
            if self._unit in ('B', 'iB') and total:
                handle.bytes(int(done), int(total))

        def close(self):
            pass

    return _Reporter


def restarting(why):
    """Say a deliberate restart is coming. The boot sweep turns this row into
    'Restarted' instead of 'interrupted'; a download still in flight is
    interrupted honestly. The runner's result (an update, a GPU install, a
    restore) follows as its own row at boot (_boot_results)."""
    return begin(f"Restarting: {why}", key='restart', go={'view': 'settings', 'tab': 'dashboard'})


# ── reading and tending ────────────────────────────────────────────────────

def get(rid):
    _load()
    me = acting.person()
    with _lock:
        r = _rows.get(rid)
        return _out(r) if r and _mine(r, me) else None


def rows(level=None, source=None, unread=None, limit=RING, stranger=False):
    """Active first, then newest first. level: one name, or several comma-joined.
    The rows of whoever is asking and the house's (see _mine). stranger: an
    API token is asking, which gets no kept row."""
    _load()
    me = acting.person()
    with _lock:
        out = [r for r in _rows.values() if _mine(r, me) and not (stranger and r.get('kept'))]
    if level:
        want = {l.strip() for l in str(level).split(',') if l.strip()}
        out = [r for r in out if r['level'] in want]
    if source:
        out = [r for r in out if r['source'] == source]
    if unread is not None:
        out = [r for r in out if (not r['read']) == bool(unread)]
    out.sort(key=lambda r: (r['state'] != 'active', -r['updated']))
    return [_out(r) for r in out[:max(1, int(limit))]]


def counts(stranger=False):
    """What the sidebar wears: red = unread error + critical, yellow = unread
    warning, active = rows in flight. Info and success never count.
    stranger: an API token is asking; kept rows are not counted for it."""
    _load()
    me = acting.person()
    with _lock:
        red = yellow = active = 0
        for r in _rows.values():
            if not _mine(r, me) or (stranger and r.get('kept')):
                continue
            if r['state'] == 'active':
                active += 1
            elif not r['read']:
                if r['level'] in ('error', 'critical'):
                    red += 1
                elif r['level'] == 'warning':
                    yellow += 1
    return {'red': red, 'yellow': yellow, 'active': active}


def mark_read(rid, origin=None, stranger=False):
    _load()
    me = acting.person()
    with _lock:
        r = _rows.get(rid)
        if not r or not _mine(r, me) or (stranger and r.get('kept')):
            return False
        if not r['read']:
            r['read'] = True
            _save_locked()
        whose = _whose(r)
    _publish('notification_read', {'id': rid, 'origin': origin}, whose)
    return True


def _tell_the_others(event, house_rows, me, origin):
    """A person read or cleared everything: their own tabs get the one event
    for "all of it". The HOUSE'S rows among them are on other people's screens
    too, and "all of it" would be wrong there (their own rows stand): each
    such row is said by itself, to everyone. With one person (or the house's
    own code) there is nobody else, and the one event goes to everyone."""
    if me is None or acting.stamp(me) is None:
        return acting.EVERYONE
    for rid in house_rows:
        _publish(event, {'id': rid, 'origin': origin}, acting.EVERYONE)
    return me


def mark_all_read(origin=None, stranger=False):
    """Opening the Notifications page: everything read, the counts go to zero.
    Everything of whoever is asking, and the house's. stranger: an API token,
    which leaves the kept rows it is not shown as they are."""
    _load()
    me = acting.person()
    with _lock:
        changed = [r for r in _rows.values() if not r['read'] and _mine(r, me) and not (stranger and r.get('kept'))]
        for r in changed:
            r['read'] = True
        if changed:
            _save_locked()
        house = [r['id'] for r in changed if acting.PERSON_KEY not in r]
    _publish('notifications_read', {'origin': origin}, _tell_the_others('notification_read', house, me, origin))
    return len(changed)


def dismiss(rid, origin=None, stranger=False):
    """Remove one row. An active row refuses (ValueError): it goes when its work ends."""
    _load()
    me = acting.person()
    with _lock:
        r = _rows.get(rid)
        if not r or not _mine(r, me) or (stranger and r.get('kept')):
            return False
        if r['state'] == 'active':
            raise ValueError('still active')
        whose = _whose(r)
        del _rows[rid]
        _save_locked()
    _publish('notification_gone', {'id': rid, 'origin': origin}, whose)
    return True


def forget(key):
    """Remove the row with this key, if there is one: what it said stopped being true."""
    for r in rows():
        if r.get('key') == key and r['state'] != 'active':
            dismiss(r['id'])


def clear(origin=None, stranger=False):
    """Remove every row that is not active: of whoever is asking, and the
    house's. Another person's rows are theirs to clear. stranger: an API
    token, whose Clear all leaves the kept rows it is not shown (it erased a
    private task's failure before the person had seen it)."""
    _load()
    me = acting.person()
    with _lock:
        gone = [k for k, r in _rows.items() if r['state'] != 'active' and _mine(r, me)
                and not (stranger and r.get('kept'))]
        house = [k for k in gone if acting.PERSON_KEY not in _rows[k]]
        for k in gone:
            del _rows[k]
        if gone:
            _save_locked()
    _publish('notifications_cleared', {'origin': origin}, _tell_the_others('notification_gone', house, me, origin))
    return len(gone)


# ── repairs: a row's one-click fix ─────────────────────────────────────────
# A part of the app that can see something wrong AND fix it registers the fix
# once, by name, then posts a row wearing it: notify(..., action='name'). The
# button runs it (POST /api/notifications/{id}/repair). A fix returns its
# words (what it did) or raises with the reason; the row then says so - done
# and quiet, or failed with the button still there to try again.

_repairs: dict = {}               # name -> fn() -> str
_repairing: set = set()           # names running now: a double click runs once


class Began(str):
    """What a fix returns when it only STARTED work whose own row will tell
    how it ends (Try again on a failed download starts the switch again):
    the row that was clicked ends as a plain note, never a green 'Repaired'
    for work that has not run yet."""


def register_repair(name, fn):
    """fn() -> words for what it did (Began(words) when it only started work);
    raise to fail with the reason. A row may name a fix with an argument after
    a colon ('switch:STT_PROVIDER=kokoro'): the fix registered as 'switch' is
    then called with that argument."""
    _repairs[str(name)] = fn


def retire(prefix, keep=None):
    """Take the button off every ended row whose fix starts with `prefix`,
    except the fix named `keep`: what it would do is no longer what the person
    wants (they picked another provider since, and an old row's Try again
    switched them back). The row stays, as the record of what failed."""
    _load()
    out = []
    with _lock:
        for r in _rows.values():
            name = (r.get('action') or {}).get('repair') or ''
            if r['state'] != 'active' and name.startswith(prefix) and name != keep:
                r.update(action=None, updated=time.time())
                out.append((_out(r), _whose(r)))
        if out:
            _save_locked()
    for row, whose in out:
        _publish('notification', row, whose)
    return len(out)


def repair(rid, origin=None):
    """Run the fix a row wears. (ok, words). LookupError: no such row, no
    button, or nobody registered that name. RuntimeError: already running."""
    row = get(rid)
    action = (row or {}).get('action')
    if not action:
        raise LookupError('no such notification, or it has nothing to repair')
    name = action['repair']
    fn, arg = _repairs.get(name), None
    if fn is None and ':' in name:
        base, arg = name.split(':', 1)
        fn = _repairs.get(base)
    if fn is None:
        raise LookupError(f"nothing can run the '{name}' repair right now")
    with _lock:
        if name in _repairing:
            raise RuntimeError('already repairing')
        _repairing.add(name)
    began = False
    try:
        said = (fn() if arg is None else fn(arg)) or 'Repaired.'
        words, ok, began = str(said), True, isinstance(said, Began)
    except Exception as e:
        logger.warning(f"[NOTIFY] repair '{name}' failed: {e}")
        words, ok = (str(e) or type(e).__name__), False
    finally:
        with _lock:
            _repairing.discard(name)
    with _lock:
        r = _rows.get(rid)
        if r is not None and r['state'] == 'active':
            out = None                  # the fix put this row back to work (a retry): it is that work's row now
        elif r is not None:
            if ok and began:            # the work it started has a row of its own, and its own ending
                r.update(level='info', state='done', body=_text(words, BODY_MAX), action=None,
                         title='Trying again')
            elif ok:
                r.update(level='success', state='done', body=_text(words, BODY_MAX), action=None,
                         title='Repaired')
            else:
                r.update(level='error', body=_text(f"The repair failed: {words}", BODY_MAX))
            r.update(updated=time.time(), read=False)
            _save_locked()
            out, whose = _out(r), _whose(r)
        else:
            out = None
    if out:
        _publish('notification', dict(out, origin=origin), whose)
    logger.info(f"[NOTIFY] repair '{name}': {'ok' if ok else 'failed'} - {words}")
    return ok, words


# ── routing: the old events become rows here ───────────────────────────────

_PLUGINS = {'view': 'settings', 'tab': 'plugins'}


def retired_call(what, instead):
    """A call kept so an old plugin still loads, which does NOTHING now (v3:
    no process-wide voice, tool list or prompt is left to set). The log said
    so and nobody reads the log: the plugin spoke in the house voice, or left
    the tools and prompt as they were, with nothing in the notification center
    (hunt, v3 rung 4 pass 3). One row per call and plugin, once. The plugin is
    read off the stack (a file under .../plugins/<name>/). Never raises."""
    try:
        import sys
        plugin, f = '', sys._getframe(2)
        while f is not None and not plugin:
            parts = f.f_code.co_filename.replace('\\', '/').split('/plugins/')
            plugin = parts[-1].split('/')[0] if len(parts) > 1 else ''
            f = f.f_back
        who = f"The plugin '{plugin}' uses" if plugin else "Something uses"
        notify(f"{who} {what}(), which does nothing now", 'warning',
               f"The call is kept so old plugins still load, but there is nothing left for it to change: {instead} "
               f"What the plugin meant to change stays as it was. Its author needs to update it.",
               source=plugin or 'core', key=f"retired-call:{what}:{plugin}", once=True, go=_PLUGINS)
    except Exception as e:
        logger.debug(f"[NOTIFY] retired-call notice not posted: {e}")


def _on_plugin_notice(event):
    d = event.get('data') or {}
    msg, sev, plugin = d.get('message'), d.get('severity'), d.get('plugin') or 'plugin'
    if not msg:
        return
    if sev in ('warning', 'error', 'critical'):
        notify(msg, sev, source=plugin, go=_PLUGINS, owner=_theirs(event))
    else:
        flash(msg, 'success' if sev == 'success' else 'info')


def _on_plugin_load_error(event):
    d = event.get('data') or {}
    plugin = d.get('plugin') or 'plugin'
    deps = d.get('missing_deps') or []
    body = str(d.get('error') or 'failed to load')
    if d.get('hint'):
        body += f" — {d['hint']}"
    notify(d.get('title') or f"Plugin '{plugin}' did not load", 'warning' if deps else 'error', body,
           source=plugin, key=f"plugin-load:{plugin}", go=_PLUGINS)


def _on_plugin_reloaded(event):
    plugin = (event.get('data') or {}).get('plugin') or 'plugin'
    notify(f"Plugin '{plugin}' reloaded", 'success', source=plugin,
           key=f"plugin-reload:{plugin}", go=_PLUGINS)


def _theirs(event):
    """The person an event is about (its owner on the bus), or None: the house's."""
    who = getattr(event, 'owner', None)
    return None if who is None or who is acting.EVERYONE else who


def kept_task(task_id, owner=None) -> bool:
    """Is this a task an API token is never shown (a private one)? A row about
    it is then `kept`. The Schedule's list, activity and events hid such a task
    from a token while the rows made here ('Task "<name>" failed', with the
    error's words) went to it through the notification list and its events
    (Blue hunt, the re-check of wave P5a). `owner`: the task's person, whose
    chat store is asked. Cannot tell = kept."""
    try:
        from core.auth import task_kept
        from core.api_fastapi import get_system
        chat = get_system().llm_chat
        of = getattr(chat, 'manager_for', None)
        return task_kept(task_id, of(owner) if owner is not None and callable(of) else chat.session_manager) is not False
    except Exception:
        return True


def _task_kept(event) -> bool:
    """kept_task for a bus event. One that says `private` itself is kept (a
    chat save that failed in a private chat). One that names no task id is not
    a scheduled task's (a telegram session, the wake word): an ordinary row."""
    d = event.get('data') or {}
    if d.get('private') is True:
        return True
    return bool(d.get('task_id')) and kept_task(d.get('task_id'), _theirs(event))


def _on_task_error(event):
    d = event.get('data') or {}
    # Two publishers: the executor says `task` and `error`; the scheduler's
    # activity entry says `task_name` and keeps the words under `details`. Read
    # as one shape, every failure also posted 'Task "Unknown" failed'.
    task = d.get('task') or d.get('task_name') or 'Unknown'
    details = d.get('details') if isinstance(d.get('details'), dict) else {}
    if 'error' not in d and details.get('errors'):
        return          # the scheduler's echo of errors the executor already reported, each in its own event
    why = d.get('error') or details.get('exception') or 'failed'
    notify(f'Task "{task}" failed', 'error', str(why),
           key=f"task:{task}", go={'view': 'scheduled'}, owner=_theirs(event), kept=_task_kept(event))


def _on_health_alert(event):
    d = event.get('data') or {}
    kind = d.get('type') or 'db_integrity'
    if kind == 'backup_ship_failed':
        return                              # the ship's own row ends failed with the same words
    dbs = ', '.join(d.get('dbs') or [])
    title, body, level = {
        'backup_password_missing': ('Backup NOT made', 'Encryption is on but no backup password is set.', 'error'),
        'backup_ship_refused': ('Backup not sent to devices', d.get('reason') or 'refused', 'error'),
        'backup_ship_failed': (f"Backup to {d.get('target') or 'a device'} FAILED",
                               d.get('reason') or 'see the log', 'error'),
    }.get(kind) or ('Database integrity check FAILED' + (f" ({dbs})" if dbs else ''),
                    'Backups are halted until the sentinel is cleared.', 'critical')
    notify(title, level, body, key=f"health:{kind}", go={'view': 'settings', 'tab': 'backup'})


def _on_webhook(event):
    """The log: a webhook hit, by path and task. Never the payload."""
    d = event.get('data') or {}
    notify(f"Webhook fired: /{d.get('path') or '?'}", 'info',
           f"{d.get('method') or ''} task {d.get('task_id') or '?'}".strip(), owner=_theirs(event),
           kept=_task_kept(event))


def _on_task_done(event):
    """The log: a scheduled task ended (complete, cancelled, skipped). Never
    its words: `details` may carry what it said. A run that said and did
    nothing (a plugin handler returning None: a tick, not an event) makes no
    row: 23 'Remembrance offsite backup complete' a day read as 23 backups
    (2026-10-22)."""
    d = event.get('data') or {}
    status = d.get('status') or 'complete'
    if status == 'complete' and not (d.get('details') or {}).get('responses'):
        return
    notify(f'Task "{d.get("task_name") or "Unknown"}" {status}', 'info', go={'view': 'scheduled'}, owner=_theirs(event),
           kept=_task_kept(event))


def _on_stt_error(event):
    msg = (event.get('data') or {}).get('message')
    if msg:
        notify(msg, 'error', key='stt', go={'view': 'settings', 'tab': 'stt'}, owner=_theirs(event))


def _api_keys_notice():
    """Keys made before a key had permissions (v3 rung 4T) were all-or-nothing.
    They read now, and nothing else until the person ticks it: said once, with
    how many."""
    try:
        from core.api_tokens import api_tokens
        old = api_tokens.unset_count()
        if old:
            notify("Your API keys only read now",
                   'warning',
                   f"API keys have permissions as of this version. {old} key{'s' if old != 1 else ''} made before it "
                   f"can still read, and nothing more until you tick what {'each needs' if old != 1 else 'it needs'}: "
                   "Settings > System > API Keys.",
                   key='api-keys-permissions', once=True, go={'view': 'settings', 'tab': 'system'})
    except Exception as e:
        logger.debug(f"[NOTIFY] API key notice not posted: {e}")


def _persona_keys_notice():
    """Persona keys were asked nothing at the MCP door. They carry permissions
    now (v3 rung 4T-3d): each one from before keeps "Talk to her", and the
    tools ticked for the door that need more wait for a tick on the key. Said
    once, with how many."""
    try:
        from core.api_tokens import api_tokens
        old = api_tokens.unasked_persona_count()
        if old:
            notify("Your persona keys carry permissions now",
                   'warning',
                   f"{old} persona key{'s' if old != 1 else ''} at the MCP door {'keep' if old != 1 else 'keeps'} "
                   "\"Talk to her\": ask, tell, the persona's voice and memory, a seat in a room. A tool you ticked for "
                   "the door that does more (a device, her browser, mail) now needs its permission ticked on the key "
                   "too, and so do her own tools in a turn the key starts: Settings > System > API Keys.",
                   key='persona-keys-permissions', once=True, go={'view': 'settings', 'tab': 'system'})
    except Exception as e:
        logger.debug(f"[NOTIFY] persona key notice not posted: {e}")


SQLITE_DEADLOCKS = ((3, 51, 0), (3, 51, 1))


def sqlite_deadlock(version=None, posix=None):
    """Is this Python's SQLite one of the two that can freeze the whole app?
    3.51.0 added a check to its Linux and macOS file layer that can deadlock
    when one thread closes a database while another opens or closes one;
    3.51.2 fixed it (sqlite.org release notes). Sapphire opens and closes her
    memory and her chats from many threads, and when it happens nothing
    answers until a restart: found 2026-12-06, after it had been met in use
    and in the test suite without a name. Windows has its own file layer and
    is not affected."""
    import os
    import sqlite3
    version = tuple(version or sqlite3.sqlite_version_info)[:3]
    posix = (os.name == 'posix') if posix is None else posix
    return posix and version in SQLITE_DEADLOCKS


def _sqlite_notice():
    """Said at every start while it is true, and taken away once it is not."""
    try:
        import sqlite3
        import sys
        if not sqlite_deadlock():
            forget('sqlite-deadlock')
            return
        conda = bool(os.environ.get('CONDA_PREFIX')) or os.path.exists(os.path.join(sys.prefix, 'conda-meta'))
        fix = ('In a terminal, with Sapphire stopped: conda install "sqlite>=3.51.3"   (in the environment Sapphire runs in), '
               'then start her again.' if conda else
               "Update the SQLite this Python uses to 3.51.3 or newer (your system's package, or a newer Python build), "
               "then start her again.")
        logger.warning(f"[BOOT] SQLite {sqlite3.sqlite_version} can freeze Sapphire (a deadlock fixed in 3.51.2). {fix}")
        notify("This SQLite version can freeze Sapphire", 'warning',
               f"This Python comes with SQLite {sqlite3.sqlite_version}, which has a known deadlock: now and then "
               f"everything stops answering until a restart. Nothing is lost when it happens. {fix}",
               key='sqlite-deadlock', source='core')
    except Exception as e:
        logger.debug(f"[NOTIFY] SQLite notice not posted: {e}")


def _boot_results():
    """What the runner did between the last run and this one, as rows, once
    each: a deferred update, a GPU torch install, a restore. An error or a
    warning passes through at its level; the files stay for the pages that
    read and clear them."""
    try:
        from core.updater import read_last_update_result
        r = read_last_update_result(clear=False)
        if r:
            key = f"update-result:{int(r.get('timestamp') or 0)}"
            go = {'view': 'settings', 'tab': 'dashboard'}
            if r.get('success'):
                notify(f"Updated to v{r.get('to_version') or '?'}", 'success', str(r.get('message') or ''),
                       key=key, once=True, go=go)
            else:
                notify('Update failed', 'error', str(r.get('message') or ''), key=key, once=True, go=go)
    except Exception as e:
        logger.debug(f"[NOTIFY] update result not read: {e}")
    try:
        from core import gpu_install
        r = gpu_install.last_result()
        if r:
            key = f"gpu-install:{r.get('at') or ''}"
            go = {'view': 'settings', 'tab': 'tts'}
            if r.get('ok'):
                notify(f"GPU torch installed ({r.get('index') or ''})", 'success', str(r.get('message') or ''),
                       key=key, once=True, go=go)
            else:
                notify('GPU torch install failed', 'error', str(r.get('message') or ''), key=key, once=True, go=go)
    except Exception as e:
        logger.debug(f"[NOTIFY] GPU install result not read: {e}")
    try:
        from core.restore import read_restore_result
        r = read_restore_result(clear=False)
        if r:
            key = f"restore-result:{r.get('ts') or ''}"
            go = {'view': 'settings', 'tab': 'backup'}
            src = str(r.get('source') or '')          # backup:<file> / upload:<file>, never a chat
            if r.get('ok'):
                notify(f"Restored from {src or 'a backup'}", 'success', key=key, once=True, go=go)
            else:
                notify('Restore failed', 'error', str(r.get('error') or ''), key=key, once=True, go=go)
    except Exception as e:
        logger.debug(f"[NOTIFY] restore result not read: {e}")
    _api_keys_notice()
    _persona_keys_notice()
    _sqlite_notice()


def init():
    """Load the store, hook the bus, post the runner's results, pick up load
    errors already on the loader's list. Idempotent; api_fastapi calls it at
    import."""
    global _hooked
    _load()
    with _lock:
        if _hooked:
            return
        _hooked = True
    _boot_results()
    try:
        from core.event_bus import get_event_bus, Events
        bus = get_event_bus()
        bus.on([Events.PLUGIN_NOTICE], _on_plugin_notice)
        bus.on([Events.PLUGIN_LOAD_ERROR], _on_plugin_load_error)
        bus.on([Events.PLUGIN_RELOADED], _on_plugin_reloaded)
        bus.on([Events.CONTINUITY_TASK_ERROR], _on_task_error)
        bus.on(['sapphire_health_alert'], _on_health_alert)
        bus.on([Events.STT_ERROR], _on_stt_error)
        bus.on([Events.WEBHOOK_FIRED], _on_webhook)
        bus.on([Events.CONTINUITY_TASK_COMPLETE, Events.CONTINUITY_TASK_SKIPPED], _on_task_done)
    except Exception as e:
        logger.error(f"[NOTIFY] bus hooks not installed: {e}")
    try:
        from core.plugin_loader import plugin_loader
        for err in list(plugin_loader.get_load_errors() or []):
            _on_plugin_load_error({'data': err})
    except Exception:
        pass
