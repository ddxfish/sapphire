"""Calendar reminders: what is due (remind.py), said once (the store's
`reminded` table), and the clock that fires a Triggers task (daemon.py).
The clock is whatever a test passes: nothing here reads the real time, the
real database or a network (the `cal` kit, conftest.py)."""
from datetime import datetime, timedelta

import pytest

NOW = datetime(2026, 11, 18, 8, 30)          # the kit's clock: a Wednesday
LONG_AGO = NOW - timedelta(days=30)


@pytest.fixture
def rem(cal):
    from plugins.calendar import daemon, remind
    cal.patch.setattr(daemon, '_told', set())
    cal.patch.setattr(daemon, '_gone', set())
    cal.patch.setattr(daemon, '_seen', None)
    cal.patch.setattr(daemon, '_refreshed', 0.0)
    cal.patch.setattr(daemon, '_pruned', 0.0)
    asked = []
    cal.patch.setattr(cal.sync, 'refresh', lambda calendar=None, need=None, force=False, wait=True:
                      asked.append((calendar, wait)) or [])
    cal.remind, cal.daemon, cal.asked = remind, daemon, asked
    return cal


def _add(cal, title, start, end=None, made=LONG_AGO, calendar='default', **more):
    """An event, with the moment its row was made (default: long before any reminder)."""
    ev = cal.api.create({'title': title, 'start': start, 'end': end or start, 'all_day': len(start) == 10, **more},
                        calendar=calendar)
    _made(cal, ev['id'], made)
    return ev


def _made(cal, event_id, when):
    with cal.db._lock:
        c = cal.db._c()
        c.execute("UPDATE events SET created_at = ? WHERE id = ?", (when.timestamp(), event_id))
        c.commit()


def _titles(hits):
    return [o['title'] for o in hits]


class Loader:
    """plugin_loader as the daemon sees it: the tasks on the source, and fire_task."""

    def __init__(self, *tasks):
        self.tasks, self.fired, self.answer = list(tasks), [], {'success': True}

    def tasks_for_source(self, source):
        assert source == 'calendar_reminder'
        return self.tasks

    def fire_task(self, task_id, payload, plugin=None):
        assert plugin == 'calendar'
        self.fired.append((task_id, payload))
        return dict(self.answer)


def _task(task_id='t1', calendar='default', minutes=30, hours=None, **more):
    task = {'id': task_id, 'name': f"remind {minutes}", 'enabled': True,
            'trigger_config': {'source': 'calendar_reminder', 'calendar': calendar, 'minutes_before': minutes}}
    if hours:
        task['active_hours_start'], task['active_hours_end'] = hours
    return {**task, **more}


def _watching(rem, *tasks, since=LONG_AGO):
    """These tasks have been watching for a long time (not first seen at this tick)."""
    for t in tasks:
        c = t['trigger_config']
        rem.remind.watching_since(t['id'], c['calendar'], rem.remind.minutes_of(c), since, fresh=True)
    return Loader(*tasks)


# -- what is due --------------------------------------------------------------

def test_a_timed_event_is_due_from_its_moment_until_just_after_it_starts(rem):
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    due = lambda minutes, at: _titles(rem.remind.due('default', minutes, at))
    assert due(30, NOW) == ['Dentist']                                   # 8:30: exactly thirty minutes ahead
    assert due(30, datetime(2026, 11, 18, 8, 29)) == []                  # a minute early
    assert due(30, datetime(2026, 11, 18, 8, 59)) == ['Dentist']
    assert due(30, datetime(2026, 11, 18, 9, 1, 59)) == ['Dentist']      # the grace: a look can come late
    assert due(30, datetime(2026, 11, 18, 9, 2)) == []                   # after it: never said late
    assert due(1440, datetime(2026, 11, 17, 9, 0)) == ['Dentist']
    assert due(1440, datetime(2026, 11, 17, 8, 59)) == []


def test_zero_minutes_means_at_the_start(rem):
    """`start <= now < start` is never true: "0 minutes before" never fired (re-check, 2026-12)."""
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    due = lambda at: _titles(rem.remind.due('default', 0, at))
    assert due(datetime(2026, 11, 18, 8, 59, 59)) == []
    assert due(datetime(2026, 11, 18, 9, 0)) == ['Dentist'] == due(datetime(2026, 11, 18, 9, 0, 45))
    [occ] = rem.remind.due('default', 0, datetime(2026, 11, 18, 9, 0, 45))
    assert rem.remind.when(occ, datetime(2026, 11, 18, 9, 0, 45)) == 'today at 09:00 to 10:00 (starting now)'


def test_an_event_just_before_midnight_keeps_its_grace_into_the_next_day(rem):
    _add(rem, 'Countdown', '2026-11-18T23:59', '2026-11-19T00:30')
    assert _titles(rem.remind.due('default', 0, datetime(2026, 11, 19, 0, 0, 30))) == ['Countdown']


def test_only_the_named_calendar_and_soonest_first(rem):
    rem.api.add_calendar('work')
    _add(rem, 'Later', '2026-11-18T08:50', '2026-11-18T09:50')
    _add(rem, 'Sooner', '2026-11-18T08:40', '2026-11-18T09:40')
    _add(rem, 'Work thing', '2026-11-18T08:45', '2026-11-18T09:00', calendar='work')
    assert _titles(rem.remind.due('default', 30, NOW)) == ['Sooner', 'Later']
    assert _titles(rem.remind.due('work', 30, NOW)) == ['Work thing']
    with pytest.raises(rem.api.CalError):
        rem.remind.due('no-such-calendar', 30, NOW)


def test_a_repeating_event_is_due_once_per_occurrence_and_skips_its_exceptions(rem):
    ev = _add(rem, 'Standup', '2026-11-16T09:00', '2026-11-16T09:15', repeat='daily')
    [occ] = rem.remind.due('default', 30, NOW)
    assert occ['start'] == '2026-11-18T09:00' and occ['id'] == ev['id']
    rem.db.update(ev['id'], {'exdates': ['2026-11-18']})                 # today's is cancelled
    assert rem.remind.due('default', 30, NOW) == []
    [tomorrow] = rem.remind.due('default', 30, datetime(2026, 11, 19, 8, 45))
    assert tomorrow['start'] == '2026-11-19T09:00'


def test_an_all_day_event_counts_from_the_first_active_hour(rem):
    _add(rem, 'Birthday', '2026-11-18')
    due = lambda minutes, at, hours=None: _titles(rem.remind.due('default', minutes, at, hours))
    # no Active Hours: 8:00 (DAY_HOUR)
    assert due(30, datetime(2026, 11, 18, 7, 29)) == []
    assert due(30, datetime(2026, 11, 18, 7, 30)) == ['Birthday']
    assert due(30, datetime(2026, 11, 18, 23, 59)) == ['Birthday']       # the day is not over
    assert due(30, datetime(2026, 11, 19, 0, 0)) == []
    # Active Hours 11 to 22: "If I set it to 11, it fires at 11"
    assert due(30, datetime(2026, 11, 18, 10, 59), (11, 22)) == []       # the hours are shut
    assert due(30, datetime(2026, 11, 18, 11, 0), (11, 22)) == ['Birthday']
    assert due(30, datetime(2026, 11, 18, 22, 0), (11, 22)) == []        # shut again
    # a day ahead: the same hour, the day before
    assert due(1440, datetime(2026, 11, 17, 10, 59), (11, 22)) == []
    assert due(1440, datetime(2026, 11, 17, 11, 0), (11, 22)) == ['Birthday']
    # hours that wrap the night count from their START (20:00), though 0 to 4 that day is open too
    assert due(0, datetime(2026, 11, 18, 2, 0), (20, 4)) == []
    assert due(0, datetime(2026, 11, 18, 20, 0), (20, 4)) == ['Birthday']


def test_a_trip_of_several_days_is_said_for_its_first_day_only(rem):
    _add(rem, 'Trip', '2026-11-17', '2026-11-20')
    assert rem.remind.due('default', 30, NOW) == []                      # it began yesterday
    assert _titles(rem.remind.due('default', 30, datetime(2026, 11, 17, 9, 0))) == ['Trip']


def test_a_reminder_due_before_the_hours_open_waits_for_them(rem):
    _add(rem, 'Late lunch', '2026-11-18T13:00', '2026-11-18T14:00')
    _add(rem, 'Early call', '2026-11-18T10:30', '2026-11-18T11:00')
    due = lambda at: _titles(rem.remind.due('default', 240, at, (11, 22)))
    assert due(datetime(2026, 11, 18, 9, 0)) == []                       # both came due, the hours are shut
    assert due(datetime(2026, 11, 18, 11, 0)) == ['Late lunch']          # said now; the early call already started
    assert rem.remind.is_open((20, 4), 23) and rem.remind.is_open((20, 4), 3) and not rem.remind.is_open((20, 4), 12)


def test_an_event_added_after_its_own_moment_is_not_said(rem):
    """Krem: a message "if we add stuff that day (only if before threshold time of course)"."""
    _add(rem, 'In time', '2026-11-18T09:30', '2026-11-18T10:00', made=datetime(2026, 11, 18, 8, 50))
    _add(rem, 'Too late', '2026-11-18T09:20', '2026-11-18T10:00', made=datetime(2026, 11, 18, 8, 55))
    at = datetime(2026, 11, 18, 9, 0)
    assert _titles(rem.remind.due('default', 30, at)) == ['In time']     # its moment (9:00) came after it was added
    _add(rem, 'Same minute', '2026-11-18T09:31', '2026-11-18T10:00', made=datetime(2026, 11, 18, 9, 1, 40))
    assert 'Same minute' in _titles(rem.remind.due('default', 30, datetime(2026, 11, 18, 9, 2)))   # added in its minute


def test_what_came_due_before_the_task_was_watching_is_not_said(rem):
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    due = lambda since: _titles(rem.remind.due('default', 30, datetime(2026, 11, 18, 8, 45), None, since))
    assert due(datetime(2026, 11, 18, 8, 29)) == ['Dentist']             # watching before 8:30
    assert due(datetime(2026, 11, 18, 8, 31)) == []                      # began after the moment
    assert due(None) == ['Dentist']


def test_since_is_kept_and_begins_again_when_the_task_changes(rem):
    w = rem.remind.watching_since
    first = w('t1', 'default', 30, NOW)
    assert first == NOW
    assert w('t1', 'default', 30, NOW + timedelta(hours=5)) == NOW       # the same task: the first look stands
    rem.db.close()
    assert w('t1', 'default', 30, NOW + timedelta(hours=6)) == NOW       # and survives a restart
    later = NOW + timedelta(days=1)
    assert w('t1', 'default', 60, later) == later                        # its minutes changed: it begins now
    assert w('t1', 'work', 60, later + timedelta(hours=1)) == later + timedelta(hours=1)   # its calendar changed
    again = later + timedelta(days=1)
    assert w('t1', 'work', 60, again, fresh=True) == again               # switched off and on
    assert w('t2', 'default', 30, again) == again                        # another task has its own


def test_task_fields_are_read_forgivingly(rem):
    m = rem.remind.minutes_of
    assert [m({'minutes_before': v}) for v in (30, '45', '15.0', -5, 999999, '', None, 'soon', 0, '0')] == \
        [30, 45, 15, 0, rem.remind.MAX_MINUTES, 30, 30, 30, 0, 0]
    assert m({}) == m(None) == 30
    h = rem.remind.hours_of
    assert h({'active_hours_start': 11, 'active_hours_end': 22}) == (11, 22)
    assert h({'active_hours_start': 11}) is None and h({}) is None and h(None) is None
    assert h({'active_hours_start': 'x', 'active_hours_end': 3}) is None


def test_the_words_she_reads(rem):
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00', location='12 Elm St', notes='bring   the\nform ' + 'x' * 400)
    [occ] = rem.remind.due('default', 30, NOW)
    lines = rem.remind.words(occ, NOW).split('\n')
    assert lines[:3] == ['Calendar reminder: Dentist', 'When: today at 09:00 to 10:00 (in 30 minutes)', 'Where: 12 Elm St']
    assert lines[3].startswith('Notes: bring the form xxx') and lines[3].endswith('...') and len(lines[3]) == 7 + 300 + 3
    assert lines[4] == f"Calendar: default (event id {occ['id']})"
    _add(rem, 'Birthday', '2026-11-19')
    [bday] = [o for o in rem.remind.due('default', 1440, NOW) if o['all_day']]
    assert rem.remind.when(bday, NOW) == 'tomorrow, all day'
    pay = rem.remind.payload(occ, NOW, 30)
    assert pay['calendar'] == 'default' and pay['event_id'] == occ['id'] and pay['all_day'] is False
    assert pay['text'].startswith('Calendar reminder: Dentist')
    assert 'account' not in pay                        # never the messaging shape (executor._format_event_data)
    a = rem.remind._away
    assert [a(timedelta(minutes=n)) for n in (-1, 0, 1, 89, 120, 1440, 4320)] == \
        ['starting now', 'starting now', 'in 1 minute', 'in 89 minutes', 'in 2 hours', 'in 24 hours', 'in 3 days']


# -- said once ----------------------------------------------------------------

def test_the_latch_survives_a_reopen_and_is_pruned_only_when_old_and_past(rem):
    db = rem.db
    assert not db.reminded('t1', 'abc', '2026-11-18T09:00')
    db.set_reminded('t1', 'abc', '2026-11-18T09:00')
    db.set_reminded('t1', 'abc', '2026-11-18T09:00')                     # twice is one row
    assert db.reminded('t1', 'abc', '2026-11-18T09:00')
    assert not db.reminded('t2', 'abc', '2026-11-18T09:00')              # another task's reminder is its own
    assert not db.reminded('t1', 'abc', '2026-11-18T10:00')              # a moved event is a new start
    db.close()
    assert db.reminded('t1', 'abc', '2026-11-18T09:00')                  # reopened from the file
    db.set_reminded('t1', 'far', '2026-12-25')                           # said a week ahead, not started yet
    import time
    assert db.prune_reminded(time.time() + 10, '2026-11-18') == 0        # old enough, but neither has passed
    assert db.prune_reminded(time.time() - 10, '2026-12-31') == 0        # passed, but said just now
    assert db.prune_reminded(time.time() + 10, '2026-11-19') == 1        # the dentist: old and past
    assert not db.reminded('t1', 'abc', '2026-11-18T09:00') and db.reminded('t1', 'far', '2026-12-25')


# -- the clock ----------------------------------------------------------------

def test_a_tick_fires_each_due_event_into_its_task_once(rem):
    ev = _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    loader = _watching(rem, _task('half', minutes=30), _task('four', minutes=240))
    fired = rem.daemon.tick(NOW, loader, clock=1000.0)
    assert fired == [{'task': 'half', 'event': ev['id'], 'start': '2026-11-18T09:00'},
                     {'task': 'four', 'event': ev['id'], 'start': '2026-11-18T09:00'}]   # two tasks, two reminders
    assert [t for t, _ in loader.fired] == ['half', 'four']
    assert loader.fired[0][1]['text'].startswith('Calendar reminder: Dentist')
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 31), loader, clock=1060.0) == []   # the next minute: said already
    assert len(loader.fired) == 2
    rem.db.close()                                                                   # a restart inside the window
    rem.patch.setattr(rem.daemon, '_seen', None)
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 32), loader, clock=1120.0) == []


def test_a_one_minute_reminder_cannot_fall_between_two_looks(rem):
    """The looks are 60 s apart PLUS however long a look took: 08:58:59.9 then
    09:00:00.3 stepped right over a one-minute window (re-check, 2026-12)."""
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    loader = _watching(rem, _task(minutes=1))
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 58, 59, 900000), loader, clock=1.0) == []
    assert len(rem.daemon.tick(datetime(2026, 11, 18, 9, 0, 0, 300000), loader, clock=61.5)) == 1
    assert loader.fired[0][1]['text'].split('\n')[1].endswith('(starting now)')


def test_a_new_task_does_not_announce_what_already_came_due(rem):
    """A new day-ahead task on a busy calendar fired every event of the next
    day at once, five a minute, each a model run (re-check, 2026-12)."""
    for hour in (9, 12, 15):
        _add(rem, f"At {hour}", f"2026-11-18T{hour:02d}:00", f"2026-11-18T{hour:02d}:30")
    _add(rem, 'Tomorrow 8', '2026-11-19T08:00', '2026-11-19T09:00')      # its moment was 8:00 today: before the task
    _add(rem, 'Tomorrow 9', '2026-11-19T09:00', '2026-11-19T10:00')      # its moment is 9:00 today: still ahead
    loader = Loader(_task('day', minutes=1440))                           # first seen at 8:30
    assert rem.daemon.tick(NOW, loader, clock=1.0) == []
    assert [f['start'] for f in rem.daemon.tick(datetime(2026, 11, 18, 9, 0), loader, clock=1800.0)] == ['2026-11-19T09:00']
    assert len(loader.fired) == 1


def test_a_task_switched_off_and_on_begins_watching_again(rem):
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    task = _task()
    on, off = _watching(rem, task), Loader()
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 0), on, clock=1.0) == []        # watching, nothing due yet
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 20), off, clock=2.0) == []      # switched off
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 40), on, clock=3.0) == []       # back on after the moment: not said
    assert on.fired == []
    _add(rem, 'Lunch', '2026-11-18T12:00', '2026-11-18T13:00')
    assert len(rem.daemon.tick(datetime(2026, 11, 18, 11, 30), on, clock=4.0)) == 1   # what comes due from now on is


def test_a_moved_event_is_said_again_and_a_deleted_one_never(rem):
    ev = _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    loader = _watching(rem, _task())
    assert len(rem.daemon.tick(NOW, loader, clock=1.0)) == 1
    rem.db.update(ev['id'], {'start': '2026-11-18T09:15', 'end': '2026-11-18T10:15'})
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 40), loader, clock=2.0) == []   # its new moment is 8:45
    [again] = rem.daemon.tick(datetime(2026, 11, 18, 8, 45), loader, clock=3.0)
    assert again['start'] == '2026-11-18T09:15'
    rem.db.delete(ev['id'])
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 50), loader, clock=4.0) == []


def test_changing_one_day_of_a_series_does_not_say_it_twice(rem):
    """The change makes a NEW event for that day (a new id): the latch did
    not know it, and the same reminder fired again (re-check, 2026-12)."""
    ev = _add(rem, 'Standup', '2026-11-16T09:00', '2026-11-16T09:15', repeat='daily')
    loader = _watching(rem, _task())
    assert len(rem.daemon.tick(NOW, loader, clock=1.0)) == 1                          # today's, at 8:30
    new = rem.api.update(ev['id'], {'notes': 'bring the chart'}, day='2026-11-18')
    assert new['id'] != ev['id']
    _made(rem, new['id'], datetime(2026, 11, 18, 8, 35))                              # the change was made at 8:35
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 36), loader, clock=2.0) == []    # not said a second time
    assert len(loader.fired) == 1
    assert len(rem.daemon.tick(datetime(2026, 11, 19, 8, 30), loader, clock=3.0)) == 1   # tomorrow's still is


def test_a_task_that_did_not_take_it_is_tried_again_and_the_bell_is_told_once(rem):
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    rows = []
    from core import notify
    rem.patch.setattr(notify, 'notify', lambda title, level='info', **kw: rows.append((title, level, kw)))
    loader = _watching(rem, _task())
    loader.answer = {'success': False, 'error': 'queue full'}
    assert rem.daemon.tick(NOW, loader, clock=1.0) == []
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 31), loader, clock=61.0) == []
    assert len(loader.fired) == 2                                        # tried at both ticks
    assert len(rows) == 1                                                # said once
    title, level, kw = rows[0]
    assert title == 'A calendar reminder was not delivered' and level == 'warning'
    assert kw['key'] == 'calendar-reminder:t1' and kw['kept'] is True and 'queue full' in kw['body']
    assert kw['go'] == {'view': 'scheduled'}
    assert 'Dentist' not in title + kw['body']                           # the bell names the task, never the event
    loader.answer = {'success': True}
    assert len(rem.daemon.tick(datetime(2026, 11, 18, 8, 32), loader, clock=121.0)) == 1   # taken at last
    assert rem.daemon.tick(datetime(2026, 11, 18, 8, 33), loader, clock=181.0) == []


def test_a_flood_is_handed_over_five_a_minute(rem):
    for n in range(12):
        _add(rem, f"E{n:02d}", f"2026-11-18T09:{n:02d}", '2026-11-18T10:00')
    loader = _watching(rem, _task(minutes=120), since=datetime(2026, 11, 18, 6, 0))   # e.g. Sapphire was down till 8:30
    counts = [len(rem.daemon.tick(datetime(2026, 11, 18, 8, 30 + i), loader, clock=60.0 * i)) for i in range(4)]
    assert counts == [5, 5, 2, 0]
    assert [p['title'] for _, p in loader.fired][:5] == ['E00', 'E01', 'E02', 'E03', 'E04']   # soonest first


def test_no_reminder_task_means_no_work_at_all(rem):
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    rem.patch.setattr(rem.remind, 'due', lambda *a, **k: pytest.fail('queried with no task'))
    assert rem.daemon.tick(NOW, Loader(), clock=1.0) == []
    assert rem.daemon.tick(NOW, Loader(_task(calendar='')), clock=1.0) == []     # a task with no calendar chosen
    assert rem.daemon.tick(NOW, object(), clock=1.0) == []                        # a loader without the doors
    assert rem.asked == []                                                        # and nothing was fetched


def test_watched_calendars_are_refreshed_in_the_background_on_their_own_clock(rem):
    rem.api.add_calendar('work')
    loader = Loader(_task('a'), _task('b', calendar='work'), _task('c'))
    rem.daemon.tick(NOW, loader, clock=5000.0)
    assert rem.asked == [('default', False), ('work', False)]            # each once, never waited on
    rem.daemon.tick(NOW, loader, clock=5000.0 + rem.daemon.REFRESH_EVERY - 1)
    assert len(rem.asked) == 2                                           # not every minute
    rem.daemon.tick(NOW, loader, clock=5000.0 + rem.daemon.REFRESH_EVERY)
    assert len(rem.asked) == 4
    assert rem.daemon.REFRESH_EVERY >= 1800                              # a Google link re-reads its whole window each time


def test_a_task_whose_calendar_is_gone_is_skipped_and_the_rest_still_fire(rem, caplog):
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    loader = _watching(rem, _task('lost', calendar='deleted-calendar'), _task('fine'))
    with caplog.at_level('WARNING', logger='plugins.calendar.daemon'):
        assert [f['task'] for f in rem.daemon.tick(NOW, loader, clock=1.0)] == ['fine']
        rem.daemon.tick(datetime(2026, 11, 18, 8, 31), loader, clock=61.0)
    assert len([r for r in caplog.records if 'lost' in r.getMessage()]) == 1     # logged once, not every minute


def test_one_tasks_bad_look_never_costs_the_others_theirs(rem, caplog):
    """Only CalError was caught: any other error ended the whole look, for
    every task after it, every minute (re-check, 2026-12)."""
    _add(rem, 'Dentist', '2026-11-18T09:00', '2026-11-18T10:00')
    real = rem.remind.due

    def due(calendar, minutes, now, hours=None, since=None):
        if minutes == 45:
            raise ValueError('an odd start string')
        return real(calendar, minutes, now, hours, since)
    rem.patch.setattr(rem.remind, 'due', due)
    loader = _watching(rem, _task('broken', minutes=45), _task('fine'))
    with caplog.at_level('ERROR', logger='plugins.calendar.daemon'):
        assert [f['task'] for f in rem.daemon.tick(NOW, loader, clock=1.0)] == ['fine']
        rem.daemon.tick(datetime(2026, 11, 18, 8, 31), loader, clock=61.0)
    said = [r.getMessage() for r in caplog.records if 'broken' in r.getMessage()]
    assert said == ['[calendar] reminder task broken: its look failed (ValueError)']   # once, and never the error's own words


def test_no_event_title_reaches_the_log(rem, caplog):
    _add(rem, 'Secret meeting', '2026-11-18T09:00', '2026-11-18T10:00')
    with caplog.at_level('DEBUG'):
        rem.daemon.tick(NOW, _watching(rem, _task()), clock=1.0)
        failing = _watching(rem, _task('t2'))
        failing.answer = {'success': False, 'error': 'busy'}
        rem.daemon.tick(NOW, failing, clock=2.0)
    assert len([r for r in caplog.records if r.name == 'plugins.calendar.daemon']) >= 2
    assert 'Secret meeting' not in caplog.text


def test_a_stopped_clock_can_never_run_beside_a_new_one(rem):
    """stop() gives up waiting after 5 s; a look still under way kept the ONE
    shared switch, which the next start() cleared: two clocks, a reminder
    said twice (re-check, 2026-12). Each start has its own switch now."""
    closed = []
    from plugins.calendar import store
    rem.patch.setattr(store, 'shutdown', lambda: closed.append(1))
    d = rem.daemon
    rem.patch.setattr(d, '_thread', None)
    rem.patch.setattr(d, '_stop', None)
    d.start(Loader(), {})
    first, first_thread = d._stop, d._thread
    d.start(Loader(), {})
    assert d._stop is first and d._thread is first_thread                # already running: not started twice
    d.stop()
    assert first.is_set() and closed == [1]                              # and the calendar file is let go of
    d.start(Loader(), {})
    try:
        assert d._stop is not first and first.is_set() and not d._stop.is_set()
    finally:
        d.stop()
    first_thread.join(2), d._thread.join(2)
    assert not first_thread.is_alive() and not d._thread.is_alive()


# -- the pieces around it ------------------------------------------------------

def test_the_calendars_route_feeds_a_task_field_dropdown(rem):
    """The Triggers editor reads `accounts`, `options`, or a bare list
    (shared/trigger-editor/trigger-event.js): `calendars` alone was none of them."""
    out = rem.routes.list_calendars()
    assert out['options'] == out['calendars'] and out['options'][0]['name'] == 'default'


def test_the_manifest_declares_the_source_the_daemon_fires(rem):
    import json
    from pathlib import Path
    manifest = json.loads((Path(rem.daemon.__file__).parent / 'plugin.json').read_text(encoding='utf-8'))
    daemon = manifest['capabilities']['daemon']
    assert daemon['entry'] == 'daemon.py'
    [source] = daemon['event_sources']
    assert source['name'] == rem.daemon.SOURCE
    fields = {f['key']: f for f in source['task_fields']}
    assert fields['calendar']['dynamic'] == '/api/plugin/calendar/calendars' and fields['calendar']['required']
    assert fields['minutes_before']['max'] == rem.remind.MAX_MINUTES and fields['minutes_before']['min'] == 0
    assert fields['minutes_before']['default'] == rem.remind.DEFAULT_MINUTES


def test_her_tool_text_is_static(rem):
    """A tool's text is the front of the prompt cache: nothing live in it."""
    assert not hasattr(rem.tools, 'get_tools')


def test_days_is_a_real_argument_of_calendar_range(rem):
    """It worked but was not in the schema, so she never knew it, and a wake
    tool's form (read_self) had no box for it."""
    spec = next(t['function'] for t in rem.tools.TOOLS if t['function']['name'] == 'calendar_range')
    assert spec['parameters']['properties']['days']['type'] == 'integer'
    _add(rem, 'Today', '2026-11-18T12:00', '2026-11-18T13:00')
    _add(rem, 'In three days', '2026-11-21T12:00', '2026-11-21T13:00')
    text, ok = rem.tools.execute('calendar_range', {'days': 1}, None)
    assert ok and 'Today' in text and 'In three days' not in text
    text, ok = rem.tools.execute('calendar_range', {}, None)
    assert ok and 'In three days' in text


def test_her_calendar_rides_the_main_backup():
    """Krem, 2026-12: what is coming up is the calendar's now, so "we check
    that backs up with her main backup". One file holds her events, the links
    and what was already reminded; the backup takes it by a snapshot."""
    from core import backup
    from plugins.calendar import store
    assert store.DB_PATH.name == 'calendar_events.db' and store.DB_PATH.parent.name == 'plugin_state'
    assert backup._excluded_why('plugin_state/calendar_events.db') is None
    assert not backup._is_excluded('plugin_state/calendar_events.db')
    assert 'reminded' in store._SCHEMA and 'events' in store._SCHEMA      # the same file, nothing beside it
