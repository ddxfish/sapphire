# core/continuity/task_secrets.py - A task's secrets are not kept in tasks.json (v3 rung 4-9f-4).
#
# A webhook's secret and the phone rule's keys (its passphrase, its
# authenticator secret, its mental key) are part of the task, in
# `trigger_config`. tasks.json is in user/, so both sat in every backup in
# plain text. They are kept in the credential store, under this data folder's
# id (core/plugin_settings.home), at ('tasks', task id, field).
#
# In memory nothing changes: the scheduler's tasks carry the real values, and
# every reader (the webhook door, the phone daemon, the task pages) reads them
# as before. The seam is the file:
#
#   save   for_file(): a secret that is in the store is written as a MARK
#   load   fill():     a mark is read back from the store
#
# THE MARK IS NOT EMPTY, AND THAT IS THE POINT. A webhook with no secret
# answers anyone. So the file never says "no secret" for a task that has one:
# it holds `kept:<random>`, different for every task. A version of the app
# from before this rule reads it as a secret nobody knows, and the webhook
# stays closed there. And when THIS version cannot get the real one back
# (another machine, a store it cannot read, a data folder with no id), the
# task is given a random stand-in for the run: closed to everyone, said in a
# notice, never opened. A stored secret that cannot be read is never written
# over by anything but the person setting a new one.
#
# "CANNOT BE READ" IS TWO THINGS (hunt 6, 2026-12-13). The store answers and
# the secret is not in it: LOCKED, and only a new secret opens the task. Or
# the store cannot be ASKED right now (its file held open by another program
# as she starts, this folder's id not readable yet): WAITING. The store looks
# at its file again by itself a few seconds later, and the load ran once: the
# task stayed closed for the whole run, and its notice told the person to set
# a new secret, which removed a good one from the store. A waiting secret is
# asked for again (refill, from the scheduler's own tick) and nothing tells
# anyone to replace it.
import logging
import re
import secrets as _random
import time

logger = logging.getLogger(__name__)

FIELDS = ('secret', 'elevate_key', 'elevate_totp', 'elevate_phrase')      # of a task's trigger_config
MARK = 'kept:'
_MARK_RE = re.compile(r'kept:[A-Za-z0-9_-]{32}')     # exactly what _mark() makes: a typed secret is not taken for one
LOCKED = 'locked-set-a-new-one-'                     # how a stand-in begins: what the task's page shows says what to do
WAITING = 'waiting-for-the-key-store-'               # ... and one whose store could not be asked yet: nothing to do
_STAND_IN_RE = re.compile(r'(?:locked-set-a-new-one-|waiting-for-the-key-store-)[A-Za-z0-9_-]{43}')    # as fill() makes one
RETRY = 60.0                                         # seconds before a store that refused is asked again


def is_mark(value) -> bool:
    """Is this what tasks.json holds in a secret's place? It is in the file,
    and in every backup, in plain text: it must never BECOME a secret (a
    task copied out of the file and pasted into the import box carries one)."""
    return isinstance(value, str) and bool(_MARK_RE.fullmatch(value))


def is_stand_in(value) -> bool:
    """Is this what a task wears in memory for a secret that could not be
    read (LOCKED) or could not be asked for yet (WAITING)? The task's page is
    shown it, so the page can send it back: an editor left open while the
    store answered saved the stand-in OVER the real secret, and every real
    caller got 403 with nothing said (hunt 7). Sent back, it means "as it
    is": never a new secret (scheduler.update_task, and for_file below)."""
    return isinstance(value, str) and bool(_STAND_IN_RE.fullmatch(value))


def _filled(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _store():
    import core.credentials_manager as cm
    return cm.credentials


def _at(task_id, field=None):
    """The store's path of one task's secrets (or of one), or None when this
    data folder has no id."""
    from core import plugin_settings
    here = plugin_settings.home()
    if not here or not isinstance(task_id, str) or not 0 < len(task_id) <= 200:
        return None                     # (the store's own limit: one odd id must not hold back every other task's)
    return (here, 'tasks', task_id) + ((field,) if field else ())


def _will_not_unscramble(e) -> bool:
    import core.credentials_manager as cm
    return isinstance(e, cm.DecryptionError)


def _store_answers() -> bool:
    """Can the store say what this data folder keeps, right now? Not while
    its file cannot be read, and not while the folder has no id that can be
    read: then "nothing there" is not an answer."""
    try:
        from core import plugin_settings
        return bool(plugin_settings.home()) and not _store().kept_error
    except Exception:
        return False


class Keeper:
    """What one scheduler knows about its tasks' secrets between a load and
    the saves that follow."""

    def __init__(self):
        self.kept = {}          # (task id, field) -> the value the store is known to hold (read back from disk)
        self.marks = {}         # (task id, field) -> the mark the file holds in its place
        self.locked = {}        # (task id, field) -> the stand-in put in memory for a secret that could not be read
        self.waiting = set()    # ... those of them the store could not be ASKED for: asked again (refill)
        self._leaving = []      # [(key, even_unknown)]: what leaves the store once the file is written (written())
        self.retry_at = 0.0     # the store refused: not asked again before this (a busy task saves several times a run)

    # ── load ──

    def fill(self, tasks: dict) -> dict:
        """After a load: every mark in `tasks` is replaced by the real value
        from the store. Returns {'plain': n, 'locked': [(task id, task name,
        field)]}: how many secrets are still in the file in plain text (the
        next save moves them), which the store does not hold, and
        'waiting': the same rows for those it could not be asked for."""
        self.kept, self.marks, self.locked, self.retry_at, self.waiting = {}, {}, {}, 0.0, set()
        report = {'plain': 0, 'plain_keys': [], 'locked': [], 'waiting': []}
        for task_id, task in tasks.items():
            tc = task.get('trigger_config') if isinstance(task, dict) else None
            if not isinstance(tc, dict):
                continue
            for field in FIELDS:
                value = tc.get(field)
                if not _filled(value):
                    continue
                if not is_mark(value):
                    report['plain'] += 1
                    report['plain_keys'].append((task_id, field))
                    continue
                key = (task_id, field)
                self.marks[key] = value
                real, asked = None, True
                try:
                    path = _at(task_id, field)
                    real = _store().get_kept(path) if path is not None else None
                except Exception as e:
                    asked = _will_not_unscramble(e)     # that IS an answer (another machine's salt); anything else is not
                    logger.error(f"[Continuity] the {field} of task '{task.get('name', task_id)}' cannot be read "
                                 f"from the credential store ({type(e).__name__})")
                if real:
                    tc[field], self.kept[key] = real, real
                else:
                    # Closed, never open: a secret (a passphrase) nobody
                    # has, new at every start, and never empty: an empty
                    # webhook secret answers anyone.
                    waits = not (asked and _store_answers())
                    stand_in = (WAITING if waits else LOCKED) + _random.token_urlsafe(32)
                    tc[field], self.locked[key] = stand_in, stand_in
                    if waits:
                        self.waiting.add(key)
                    report['waiting' if waits else 'locked'].append((task_id, str(task.get('name', task_id)), field))
        return report

    def refill(self, tasks: dict) -> dict:
        """A later look for the secrets the store could not be asked for at
        the load. One it now gives back takes its stand-in's place; one it
        now SAYS it does not hold is locked from here. Returns {'back':
        rows, 'locked': rows, 'waiting': how many still wait}."""
        report = {'back': [], 'locked': [], 'waiting': len(self.waiting)}
        if not self.waiting or not _store_answers():
            return report
        for key in sorted(self.waiting):
            task_id, field = key
            task = tasks.get(task_id)
            tc = task.get('trigger_config') if isinstance(task, dict) else None
            if not isinstance(tc, dict) or key not in self.locked or tc.get(field) != self.locked[key]:
                self.waiting.discard(key)           # gone, or the person set one meanwhile: for_file's from here
                continue
            try:
                path = _at(task_id, field)
                real = _store().get_kept(path) if path is not None else None
            except Exception as e:
                if not _will_not_unscramble(e):
                    continue                        # still not an answer: asked again
                real = None
            self.waiting.discard(key)
            row = (task_id, str(task.get('name', task_id)), field)
            if real:
                tc[field], self.kept[key] = real, real
                del self.locked[key]
                report['back'].append(row)
            else:
                tc[field] = self.locked[key] = LOCKED + _random.token_urlsafe(32)
                report['locked'].append(row)
        report['waiting'] = len(self.waiting)
        return report

    # ── save ──

    def for_file(self, tasks: dict) -> list:
        """The tasks as they are written to tasks.json: each secret that is in
        the store (it was there, or it is put there now and read back from
        the store's file) is written as its mark. One the store would not
        take is written as it is, as every version before this did: never
        lost. A secret still locked (see fill) is written as the mark the
        file already had: the stand-in is nobody's secret and is not kept.

        NOTHING LEAVES THE STORE HERE. A secret that was cleared, or whose
        task was deleted, is taken out by written(), after the file that no
        longer names it is on the disk. The other order (the kill-during-use
        sweep, hunt 6): the plug pulled between the two left a file that
        still held the mark and a store that held nothing, and the next start
        closed a task the person had just deleted, or one whose secret they
        had cleared, and told them to set a new secret."""
        out, live, to_keep = [], set(), {}
        self._leaving = []
        plan = {}                                   # (task id, field) -> what to write
        for task_id, task in tasks.items():
            tc = task.get('trigger_config') if isinstance(task, dict) else None
            if not isinstance(tc, dict):
                continue
            for field in FIELDS:
                key, value = (task_id, field), tc.get(field)
                if is_stand_in(value) and value != self.locked.get(key):
                    # The floor under update_task: a stand-in from an earlier
                    # look is nobody's secret. What the store holds stays
                    # held, and the file keeps saying so.
                    if key in self.locked:
                        live.add(key)
                        plan[key] = self.marks.get(key, self.locked[key])
                    elif key in self.kept:
                        live.add(key)
                        plan[key] = self._mark(key)
                    continue
                if key in self.locked:
                    if value == self.locked[key]:
                        live.add(key)
                        plan[key] = self.marks.get(key, value)
                        continue
                    # the person set a new one (or cleared it): a secret like
                    # any other from here. A new one is kept over the one that
                    # could not be read; a cleared one leaves the store
                    del self.locked[key]
                    self.waiting.discard(key)
                    if not _filled(value) or is_mark(value):
                        self._leaving.append((key, True))
                if not _filled(value):
                    continue
                if is_mark(value):
                    continue                        # never kept as a secret (create and update refuse it; this is the floor)
                live.add(key)
                if self.kept.get(key) == value:
                    plan[key] = self._mark(key)
                else:
                    path = _at(task_id, field)
                    if path is not None:
                        to_keep[key] = (path, value)
        if to_keep and time.monotonic() >= self.retry_at:
            self._keep(to_keep, plan)
        for key in [k for k in self.kept if k not in live]:
            self._leaving.append((key, False))
        for key in [k for k in self.locked if k[0] not in tasks]:
            del self.locked[key]                    # a locked task was deleted: what it could not read goes too
            self.waiting.discard(key)
            self._leaving.append((key, True))
        for task_id, task in tasks.items():
            tc = task.get('trigger_config') if isinstance(task, dict) else None
            mine = {f: plan[(task_id, f)] for f in FIELDS if (task_id, f) in plan}
            out.append({**task, 'trigger_config': {**tc, **mine}} if mine else task)
        return out

    def moved(self, keys) -> int:
        """How many of these secrets (fill's 'plain_keys') the store holds now:
        what a save really moved out of the file, not what it meant to."""
        return sum(1 for key in keys if key in self.kept)

    def written(self):
        """The file for_file() made is on the disk: what it no longer names
        leaves the store now. (Not called when the write failed: the file
        still names them, and the next save asks again.)"""
        leaving, self._leaving = self._leaving, []
        for key, even_unknown in leaving:
            self._forget(key, even_unknown=even_unknown)

    def _mark(self, key) -> str:
        if key not in self.marks:
            self.marks[key] = MARK + _random.token_urlsafe(24)
        return self.marks[key]

    def _keep(self, to_keep: dict, plan: dict):
        """Put the changed secrets in the store, all in one write, and plan a
        mark for each one that then READS BACK EQUAL from the store's file."""
        store, failed = _store(), False
        try:
            if not store.keep({path: value for path, value in to_keep.values()}):
                raise RuntimeError(store.kept_error or "the store could not be written")
            for key, (path, value) in to_keep.items():
                if store.kept_on_disk(path) == value:
                    self.kept[key] = value
                    plan[key] = self._mark(key)
                else:
                    failed = True
                    logger.error(f"[Continuity] a task's {key[1]} did not read back from the credential store: "
                                 f"it stays in tasks.json")
        except Exception as e:
            failed = True
            logger.error(f"[Continuity] {len(to_keep)} task secret(s) could not be kept in the credential store "
                         f"({e}): they stay in tasks.json")
        self.retry_at = time.monotonic() + RETRY if failed else 0.0

    def _forget(self, key, even_unknown=False):
        """The secret is gone from the task (cleared, or the task deleted):
        it leaves the store too. `even_unknown`: one the store holds but
        could not give back (the task was locked)."""
        if time.monotonic() < self.retry_at and not even_unknown:
            return
        try:
            path = _at(*key)
            if path is None or _store().forget_kept(path):
                self.kept.pop(key, None)
                self.marks.pop(key, None)
            else:
                self.retry_at = time.monotonic() + RETRY
        except Exception as e:
            logger.error(f"[Continuity] a removed task's {key[1]} could not be taken out of the credential store: {e}")
