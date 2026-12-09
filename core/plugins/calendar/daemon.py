# core/plugins/calendar/daemon.py - the reminder clock
"""
Every minute: for each enabled Triggers task on `calendar_reminder`, the
events that task owes a word about (remind.due), each fired into THAT task
once (plugin_loader.fire_task). The task is the brain: its chat, persona,
voice, Active Hours and instructions decide what a reminder becomes.

With no reminder task nothing runs: no query, no fetch.

Linked calendars (Google, CalDAV, an ICS address) are otherwise fetched only
when someone looks (sync.py). A reminder has to know about an event nobody
looked at, so while a reminder task exists its calendar is refreshed every
REFRESH_EVERY seconds, in the background: the tick never waits on a network.

Said once: the latch (store.reminded) is written when the task TOOK the
event. A task that could not take it (its queue is full) is tried again at
the next tick, until the event starts; the person is told once, by a row in
the notification bell. No event title is ever logged.

"Took" is not "said": a run that fails afterwards (the model is down, its
chat is sealed in a locked vault, the task was stopped) is the task's own
failure and shows in the task's activity; the reminder is not fired again.

A task begins watching when it is first seen (remind.watching_since): what
came due before that is never said, so a new task, or one switched back on,
does not announce everything already inside its window.
"""
import logging
import threading
import time

from core import acting

from . import api, remind, store, sync
from .errors import CalError

logger = logging.getLogger(__name__)

SOURCE = 'calendar_reminder'
TICK = 60                   # seconds between looks
# Seconds between fetches of a watched calendar's links. A Google link has no
# cheap "anything new?": each fetch reads its whole window again. Half an
# hour is 48 a day; an event added at its source is seen within that.
REFRESH_EVERY = 1800
PER_TICK = 5                # reminders one task is handed per tick; the rest wait a minute
KEEP_DAYS = 2               # a latch outlives its event by this long

_thread = None
_stop = None                # the running thread's own stop switch (a new one per start)
_loader = None
_lifecycle = threading.Lock()
_refreshed = 0.0            # when the links were last asked for
_pruned = 0.0
_told = set()               # (task, event, start) the bell already has a row for
_gone = set()               # (task, why) already logged: a missing calendar, a task whose look failed
_seen = None                # the task ids of the last look (None: no look yet in this process)


def start(plugin_loader, settings):
    """Called by plugin_loader on load."""
    global _thread, _stop, _loader
    with _lifecycle:
        _loader = plugin_loader
        if _thread and _thread.is_alive() and not _stop.is_set():
            return
        # Its own switch: a thread still finishing a slow look after stop()
        # gave up waiting keeps the OLD switch, which stays set, so it can
        # never run beside this one.
        _stop = threading.Event()
        _thread = acting.house(target=_loop, args=(_stop,), daemon=True, name='calendar-reminders')
        _thread.start()
    logger.info("[calendar] reminder clock started")


def stop():
    """Called by plugin_loader on unload."""
    with _lifecycle:
        if _stop is not None:
            _stop.set()
        if _thread and _thread.is_alive():
            _thread.join(timeout=5)
        # The tools' shutdown closed the calendar file before this ran; a look
        # that was under way may have opened it again. Let go of it for good.
        try:
            store.shutdown()
        except Exception as e:
            logger.debug(f"[calendar] reminders: closing the file at stop: {e}")
    logger.info("[calendar] reminder clock stopped")


def _loop(stopped):
    if stopped.wait(15):                            # let the system boot
        return
    while not stopped.is_set():
        try:
            tick()
        except Exception as e:
            logger.error(f"[calendar] reminder tick failed: {type(e).__name__}", exc_info=True)
        if stopped.wait(TICK):
            return


def _refresh(calendars, clock):
    """Ask for the watched calendars' links, in the background, as the person
    whose calendars they are (one person today)."""
    global _refreshed
    if clock - _refreshed < REFRESH_EVERY:
        return
    _refreshed = clock
    for who in acting.people():
        with acting.as_(who, 'calendar reminders'):
            for name in sorted(calendars):
                try:
                    sync.refresh(name, wait=False)
                except Exception as e:
                    logger.debug(f"[calendar] reminders: '{name}' not refreshed: {e}")


def _undelivered(task, key, why):
    """The task did not take a reminder: say so once, in the bell."""
    if key in _told:
        return
    _told.add(key)
    logger.warning(f"[calendar] a reminder was not taken by task {task.get('id')}: {why}")
    try:
        from core import notify
        notify.notify("A calendar reminder was not delivered", 'warning',
                      body=f"The task '{task.get('name') or 'Calendar reminder'}' did not take it: {why}. "
                           "It is tried again each minute until the event starts.",
                      source='calendar', key=f"calendar-reminder:{task.get('id')}",
                      go={'view': 'scheduled'}, kept=True)
    except Exception as e:
        logger.debug(f"[calendar] reminders: bell row failed: {e}")


def tick(now=None, loader=None, clock=None):
    """One look. Returns what was fired: [{'task', 'event', 'start'}]."""
    global _pruned, _seen
    loader = loader or _loader
    tasks_for, fire = getattr(loader, 'tasks_for_source', None), getattr(loader, 'fire_task', None)
    if not callable(tasks_for) or not callable(fire):
        return []
    tasks = [t for t in (tasks_for(SOURCE) or [])
             if str((t.get('trigger_config') or {}).get('calendar') or '').strip()]
    was, _seen = _seen, {str(t.get('id') or '') for t in tasks}
    if not tasks:
        return []
    now = now or api.now()
    clock = time.time() if clock is None else clock
    _refresh({str(t['trigger_config']['calendar']).strip() for t in tasks}, clock)
    db = store.get()
    fired = []
    for task in tasks:
        config = task['trigger_config']
        calendar, task_id = str(config['calendar']).strip(), str(task.get('id') or '')
        minutes = remind.minutes_of(config)
        try:
            # switched off and on again while Sapphire ran: it begins watching now
            since = remind.watching_since(task_id, calendar, minutes, now,
                                          fresh=was is not None and task_id not in was)
            owed = remind.due(calendar, minutes, now, remind.hours_of(task), since)
        except CalError as e:
            if (task_id, calendar) not in _gone:
                _gone.add((task_id, calendar))
                logger.warning(f"[calendar] reminder task {task_id}: {e}")
            continue
        except Exception as e:                          # one task's bad row never costs the others their look
            if (task_id, type(e).__name__) not in _gone:
                _gone.add((task_id, type(e).__name__))
                logger.error(f"[calendar] reminder task {task_id}: its look failed ({type(e).__name__})",
                             exc_info=True)
            continue
        handed = 0
        for occ in owed:
            key = (task_id, occ['id'], occ['start'])
            if db.reminded(*key):
                continue
            if handed >= PER_TICK:
                break                                   # the rest at the next tick
            handed += 1
            result = fire(task['id'], remind.payload(occ, now, minutes), plugin='calendar') or {}
            if result.get('success'):
                db.set_reminded(*key)
                fired.append({'task': task_id, 'event': occ['id'], 'start': occ['start']})
                logger.info(f"[calendar] reminder fired into task {task_id}: event {occ['id']} at {occ['start']}")
            else:
                _undelivered(task, key, result.get('error') or 'no reason given')
    if clock - _pruned > 3600:
        _pruned = clock
        db.prune_reminded(clock - KEEP_DAYS * 86400, (now.date()).isoformat())
    return fired
