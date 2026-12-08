# core/continuity/task_secrets.py - A task's secrets are not kept in tasks.json (v3 rung 4-9f-4).
#
# A webhook's secret and the phone rule's passphrase are part of the task, in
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
import logging
import re
import secrets as _random
import time

logger = logging.getLogger(__name__)

FIELDS = ('secret', 'elevate_key')      # of a task's trigger_config
MARK = 'kept:'
_MARK_RE = re.compile(r'kept:[A-Za-z0-9_-]{32}')     # exactly what _mark() makes: a typed secret is not taken for one
LOCKED = 'locked-set-a-new-one-'                     # how a stand-in begins: what the task's page shows says what to do
RETRY = 60.0                                         # seconds before a store that refused is asked again


def is_mark(value) -> bool:
    """Is this what tasks.json holds in a secret's place? It is in the file,
    and in every backup, in plain text: it must never BECOME a secret (a
    task copied out of the file and pasted into the import box carries one)."""
    return isinstance(value, str) and bool(_MARK_RE.fullmatch(value))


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


class Keeper:
    """What one scheduler knows about its tasks' secrets between a load and
    the saves that follow."""

    def __init__(self):
        self.kept = {}          # (task id, field) -> the value the store is known to hold (read back from disk)
        self.marks = {}         # (task id, field) -> the mark the file holds in its place
        self.locked = {}        # (task id, field) -> the stand-in put in memory for a secret that could not be read
        self.retry_at = 0.0     # the store refused: not asked again before this (a busy task saves several times a run)

    # ── load ──

    def fill(self, tasks: dict) -> dict:
        """After a load: every mark in `tasks` is replaced by the real value
        from the store. Returns {'plain': n, 'locked': [(task id, task name,
        field)]}: how many secrets are still in the file in plain text (the
        next save moves them), and which could not be read back."""
        self.kept, self.marks, self.locked, self.retry_at = {}, {}, {}, 0.0
        report = {'plain': 0, 'locked': []}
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
                    continue
                key = (task_id, field)
                self.marks[key] = value
                real = None
                try:
                    path = _at(task_id, field)
                    real = _store().get_kept(path) if path is not None else None
                except Exception as e:
                    logger.error(f"[Continuity] the {field} of task '{task.get('name', task_id)}' cannot be read "
                                 f"from the credential store ({type(e).__name__})")
                if real:
                    tc[field], self.kept[key] = real, real
                else:
                    # Closed, never open: a secret (a passphrase) nobody
                    # has, new at every start, and never empty: an empty
                    # webhook secret answers anyone.
                    stand_in = LOCKED + _random.token_urlsafe(32)
                    tc[field], self.locked[key] = stand_in, stand_in
                    report['locked'].append((task_id, str(task.get('name', task_id)), field))
        return report

    # ── save ──

    def for_file(self, tasks: dict) -> list:
        """The tasks as they are written to tasks.json: each secret that is in
        the store (it was there, or it is put there now and read back from
        the store's file) is written as its mark. One the store would not
        take is written as it is, as every version before this did: never
        lost. A secret still locked (see fill) is written as the mark the
        file already had: the stand-in is nobody's secret and is not kept."""
        out, live, to_keep = [], set(), {}
        plan = {}                                   # (task id, field) -> what to write
        for task_id, task in tasks.items():
            tc = task.get('trigger_config') if isinstance(task, dict) else None
            if not isinstance(tc, dict):
                continue
            for field in FIELDS:
                key, value = (task_id, field), tc.get(field)
                if key in self.locked:
                    if value == self.locked[key]:
                        live.add(key)
                        plan[key] = self.marks.get(key, value)
                        continue
                    # the person set a new one (or cleared it): a secret like
                    # any other from here, and the one that could not be read
                    # leaves the store
                    del self.locked[key]
                    self._forget(key, even_unknown=True)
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
            self._forget(key)
        for key in [k for k in self.locked if k[0] not in tasks]:
            del self.locked[key]                    # a locked task was deleted: what it could not read goes too
            self._forget(key, even_unknown=True)
        for task_id, task in tasks.items():
            tc = task.get('trigger_config') if isinstance(task, dict) else None
            mine = {f: plan[(task_id, f)] for f in FIELDS if (task_id, f) in plan}
            out.append({**task, 'trigger_config': {**tc, **mine}} if mine else task)
        return out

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
                raise RuntimeError(store.corrupt_error or "the store could not be written")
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
