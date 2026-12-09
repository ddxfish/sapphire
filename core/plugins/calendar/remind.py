# core/plugins/calendar/remind.py - what a reminder task owes a word about, right now
"""
A reminder is a Triggers task on the `calendar_reminder` source: a calendar,
and how many minutes ahead. Two tasks are two reminders (a day ahead, and
thirty minutes ahead). The daemon (daemon.py) asks due() every minute.

  A reminder has a MOMENT: `minutes` before the event starts.
  A TIMED event is due from that moment until GRACE seconds after it starts
    (so "0 minutes before" and a one-minute reminder cannot fall between two
    looks of the clock; she is told "starting now").
  An ALL-DAY event has no hour, so its start is the first hour the task may
    speak that day (the START of the task's Active Hours; DAY_HOUR when it
    has none), and it stays due until that day is over. A 30-minute reminder
    says it when the hours open; a one-day reminder at that hour the day before.
  Nothing is said outside the task's Active Hours. A reminder whose moment
    came before they open waits for them, and is said then if the event has
    not started (an all-day event: if its day is not over). The same for a
    moment that passed while Sapphire was not running.
  A moment that passed before the event was ADDED here, or before the task
    began watching (`since`), is never said: an event typed in for twenty
    minutes from now does not ring a thirty-minute reminder, and a new task
    does not announce the whole week at once.

Each (task, event, occurrence start) is said once: the store's `reminded`
table, written when the task has taken it (daemon.py). An event that was
moved has a new start, so it is said again.

No clock is read here: `now` is api.now(), the calendar's own local time.
"""
from datetime import date, datetime, time, timedelta

from . import api, store

DAY_HOUR = 8                    # an all-day event's hour for a task with no Active Hours
GRACE = 120                     # seconds after a timed event starts that its reminder may still be said
MAX_MINUTES = 7 * 24 * 60       # a week ahead at most
DEFAULT_MINUTES = 30
NOTES_MAX = 300


def minutes_of(config):
    """The task's "minutes before", as a whole number in [0, MAX_MINUTES]."""
    try:
        n = int(float((config or {}).get('minutes_before')))
    except (TypeError, ValueError):
        return DEFAULT_MINUTES
    return max(0, min(MAX_MINUTES, n))


def hours_of(task):
    """(start, end) of the task's Active Hours, or None when it has none.
    The same two fields, read the same way, as scheduler.task_in_active_hours."""
    start, end = (task or {}).get('active_hours_start'), (task or {}).get('active_hours_end')
    try:
        return None if start is None or end is None else (int(start) % 24, int(end) % 24)
    except (TypeError, ValueError):
        return None


def is_open(hours, hour):
    """May the task speak at this hour? No hours = always. The end is not
    included; a start after the end wraps the night (20 to 4)."""
    if not hours:
        return True
    start, end = hours
    return start <= hour < end if start <= end else (hour >= start or hour < end)


def starts(occ, hours=None):
    """When the occurrence starts, for a reminder: its own time, or for an
    all-day one the first hour the task may speak on its first day."""
    if occ['all_day']:
        return datetime.combine(date.fromisoformat(occ['start'][:10]), time(hours[0] if hours else DAY_HOUR))
    return datetime.fromisoformat(occ['start'])


def _over(occ, start):
    """The moment a reminder is too late: GRACE after the start, or for an
    all-day event the end of its first day."""
    if occ['all_day']:
        return datetime.combine(start.date() + timedelta(days=1), time(0))
    return start + timedelta(seconds=GRACE)


def local(stamp):
    """A stored time.time() as the calendar's own wall time (api.now's clock)."""
    zone = api._zone()
    return (datetime.fromtimestamp(stamp, zone) if zone else datetime.fromtimestamp(stamp)).replace(tzinfo=None)


def _added(event_id):
    """When the event's row was made here (typed in, or first copied from its
    link), or None when that cannot be told."""
    try:
        row = store.get().get(event_id)
        return local(float(row['created_at'])) if row and row.get('created_at') else None
    except Exception:
        return None


def due(calendar, minutes, now, hours=None, since=None):
    """The occurrences on `calendar` a reminder `minutes` ahead owes a word
    about at `now`, soonest first. `since`: when the task began watching.
    Raises CalError for a calendar that is gone."""
    if not is_open(hours, now.hour):
        return []
    ahead = timedelta(minutes=minutes)
    out = []
    # a day back: an event that began a moment before midnight is still inside its grace
    first = (now - timedelta(seconds=GRACE)).date()
    for occ in api.list_range(first, (now + ahead).date() + timedelta(days=1), calendar):
        start = starts(occ, hours)
        moment = start - ahead
        if not (moment <= now < _over(occ, start)):
            continue
        if since is not None and moment < since:
            continue                                # the task was not watching yet
        added = _added(occ['id'])
        if added is not None and moment < added.replace(second=0, microsecond=0):
            continue                                # the event came after its own moment
        out.append(occ)
    out.sort(key=lambda o: (starts(o, hours), o['id']))
    return out


# -- what she is told ---------------------------------------------------------

def _day(day, today):
    if day == today:
        return 'today'
    if day == today + timedelta(days=1):
        return 'tomorrow'
    return day.strftime('%a %Y-%m-%d')


def _away(delta):
    minutes = int(delta.total_seconds() // 60)
    if minutes <= 0:
        return 'starting now'
    if minutes < 90:
        return f"in {minutes} minute{'s' if minutes != 1 else ''}"
    if minutes < 48 * 60:
        hours = round(minutes / 60)
        return f"in {hours} hours"
    return f"in {round(minutes / 1440)} days"


def when(occ, now):
    """'today at 15:00 to 16:00 (in 30 minutes)' / 'tomorrow, all day'."""
    today = now.date()
    if occ['all_day']:
        first, last = date.fromisoformat(occ['start'][:10]), date.fromisoformat(occ['end'][:10])
        return f"{_day(first, today)}, all day" + (f" (until {_day(last, today)})" if last > first else '')
    start, end = datetime.fromisoformat(occ['start']), datetime.fromisoformat(occ['end'])
    until = '' if end <= start else (f" to {end:%H:%M}" if end.date() == start.date()
                                     else f" to {_day(end.date(), today)} {end:%H:%M}")
    return f"{_day(start.date(), today)} at {start:%H:%M}{until} ({_away(start - now)})"


def words(occ, now):
    """The reminder as she reads it: what, when, where, and how to look closer."""
    lines = [f"Calendar reminder: {occ['title']}", f"When: {when(occ, now)}"]
    if occ.get('location'):
        lines.append(f"Where: {occ['location']}")
    notes = ' '.join(str(occ.get('notes') or '').split())
    if notes:
        lines.append(f"Notes: {notes[:NOTES_MAX]}{'...' if len(notes) > NOTES_MAX else ''}")
    lines.append(f"Calendar: {occ['calendar']} (event id {occ['id']})")
    return '\n'.join(lines)


def payload(occ, now, minutes):
    """The event a reminder task is fired with. `text` is what she reads
    (continuity/executor.py _format_event_data); `calendar` gives the run
    that calendar's tools (the executor's event scope map)."""
    return {'text': words(occ, now), 'calendar': occ['calendar'], 'event_id': occ['id'], 'title': occ['title'],
            'start': occ['start'], 'end': occ['end'], 'all_day': bool(occ['all_day']),
            'location': occ.get('location') or '', 'minutes_before': minutes}


# -- since when a task has been watching ----------------------------------------

def watching_since(task_id, calendar, minutes, now, fresh=False):
    """When this task began watching this calendar this far ahead, kept in
    the calendar's own file so a restart does not forget it. A task seen for
    the first time, one whose calendar or minutes changed, or (`fresh`) one
    that was switched off and on again, begins now."""
    key, sign = f"remind:since:{task_id}", f"{calendar}|{minutes}|"
    kept = store.get().meta(key)
    if kept.startswith(sign) and not fresh:
        try:
            return datetime.fromisoformat(kept[len(sign):])
        except ValueError:
            pass
    began = now.replace(microsecond=0)
    store.get().set_meta(key, sign + began.isoformat())
    return began
