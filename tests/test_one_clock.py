"""ONE rule for the person's clock (core/clock.py, 2026-12-10).

USER_TIMEZONE ships as "UTC": the untouched default, not a choice. The daily
compact and the calendar read it as "not set" and used the computer's clock;
the scheduler, the time line she reads each turn, a task's "Current time" and
her schedule tool took it literally. On a computer off UTC that never chose a
zone, a task set for 04:05 fired at 04:05 UTC, hours from the day her compact
was cutting, and she was told a time hours from the person's wall clock."""
from datetime import datetime, timedelta, timezone

import pytest

from core import clock

EAST = timezone(timedelta(hours=-5), 'EST')


@pytest.fixture
def unset(monkeypatch):
    monkeypatch.setattr('config.USER_TIMEZONE', 'UTC', raising=False)


@pytest.mark.parametrize('setting, name', [('UTC', ''), ('utc', ''), ('', ''), (None, ''), ('  ', ''),
                                           ('America/New_York', 'America/New_York'), ('Etc/UTC', 'Etc/UTC')])
def test_utc_left_at_its_default_is_no_choice_and_a_chosen_zone_is(monkeypatch, setting, name):
    monkeypatch.setattr('config.USER_TIMEZONE', setting, raising=False)
    assert clock.zone_name() == name and clock.unset() is (name == '')
    now = clock.now()
    assert now.tzinfo is not None
    if name:
        assert str(now.tzinfo) == name and clock.label() == name
    else:
        assert now.utcoffset() == datetime.now().astimezone().utcoffset()      # this computer's own clock


def test_a_zone_name_the_database_does_not_know_is_this_computers_clock(monkeypatch):
    monkeypatch.setattr('config.USER_TIMEZONE', 'Mars/Olympus', raising=False)
    assert clock.zone() is None and clock.unset() and clock.now().tzinfo is not None
    assert clock.label() != 'Mars/Olympus'


def test_every_reader_asks_the_one_clock(unset, monkeypatch):
    """The scheduler, the compact, her time line and her schedule tool: one
    answer (a task's "Current time" is held by test_event_format_no_raw_json)."""
    at = datetime(2026, 12, 10, 4, 5, tzinfo=EAST)
    monkeypatch.setattr(clock, 'now', lambda: at)
    monkeypatch.setattr(clock, 'zone', lambda: None)
    from core.continuity import scheduler
    from core.chat import compress
    from core import ghost_messages
    import functions.schedule_tool as schedule_tool
    assert scheduler._user_now() == at and schedule_tool._get_user_now() == at
    assert compress._user_zone() is None
    line = ghost_messages._datetime_contribution()
    assert '04:05 AM' in line and line.endswith('(EST)') and 'UTC' not in line


def test_the_calendar_and_the_compact_take_the_same_zone(monkeypatch):
    monkeypatch.setattr('config.USER_TIMEZONE', 'Europe/Berlin', raising=False)
    from core.chat import compress
    assert str(compress._user_zone()) == 'Europe/Berlin'
    monkeypatch.setattr('config.USER_TIMEZONE', 'UTC', raising=False)
    assert compress._user_zone() is None


# ── the tasks whose time moved, said once ──

def _task(name, schedule, created, **kw):
    return {'id': name, 'name': name, 'schedule': schedule, 'created': created, 'enabled': True, **kw}


def test_only_tasks_made_under_the_old_clock_on_a_computer_off_utc_are_named(unset, monkeypatch):
    from core.continuity import scheduler
    here = datetime(2026, 12, 10, 12, 0, tzinfo=EAST)
    tasks = [_task('Nightly compact', '5 4 * * *', '2026-11-01T09:00:00+00:00'),
             _task('Made after the update', '5 4 * * *', '2026-12-10T09:00:00-05:00'),
             _task('Off', '5 4 * * *', '2026-11-01T09:00:00+00:00', enabled=False),
             _task('Every minute', '* * * * *', '2026-11-01T09:00:00+00:00'),
             _task('A webhook', '', '2026-11-01T09:00:00+00:00', type='webhook')]
    moved = scheduler.clock_moved(tasks, now=here)
    # 04:05 UTC was 23:05 the evening before on this computer; it is 04:05 here now
    assert moved == [('Nightly compact', 'Thu 23:05', 'Fri 04:05')]
    assert scheduler.clock_moved(tasks, now=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)) == []   # a computer on UTC: nothing moved


def test_nothing_is_said_where_a_zone_was_chosen(monkeypatch):
    from core.continuity import scheduler
    monkeypatch.setattr('config.USER_TIMEZONE', 'America/New_York', raising=False)
    assert scheduler.clock_moved([_task('Nightly compact', '5 4 * * *', '2026-11-01T09:00:00+00:00')]) == []


def test_the_notice_is_posted_once_with_each_tasks_old_and_new_time(unset, monkeypatch):
    from core import notify
    from core.continuity import scheduler
    said = []
    monkeypatch.setattr(notify, 'notify', lambda title, **k: said.append((title, k)))
    monkeypatch.setattr(scheduler, 'clock_moved', lambda tasks, now=None: [('Nightly compact', 'Thu 23:05', 'Fri 04:05')])
    assert scheduler.tell_clock_moved([]) is True
    title, k = said[0]
    assert title == "Scheduled tasks now run on this computer's clock"
    assert k['once'] is True and k['key'] == 'clock-utc-moved' and k['level'] == 'warning'
    assert 'Nightly compact: was Thu 23:05, now Fri 04:05' in k['body'] and 'the entry named UTC' in k['body']
    monkeypatch.setattr(scheduler, 'clock_moved', lambda tasks, now=None: [])
    assert scheduler.tell_clock_moved([]) is False and len(said) == 1


def test_a_private_tasks_name_is_on_no_row_and_the_row_is_not_for_api_keys(unset, monkeypatch):
    """The notice listed every task's name, private ones included, on a row
    API keys could read (the tasks list hides those tasks from a key)."""
    from core import notify
    from core.continuity import scheduler
    here = datetime(2026, 12, 10, 12, 0, tzinfo=EAST)
    real = scheduler._in_a_private_chat
    monkeypatch.setattr(scheduler, '_in_a_private_chat', lambda t: t.get('chat_target') == 'diary')
    tasks = [_task('Morning brief', '5 4 * * *', '2026-11-01T09:00:00+00:00'),
             _task('Marked private', '5 4 * * *', '2026-11-01T09:00:00+00:00', privacy_required=True),
             _task('Answers in a private chat', '5 4 * * *', '2026-11-01T09:00:00+00:00', chat_target='diary')]
    assert [n for n, _, _ in scheduler.clock_moved(tasks, now=here)] == ['Morning brief']
    said = []
    monkeypatch.setattr(notify, 'notify', lambda title, **k: said.append(k))
    monkeypatch.setattr(scheduler, 'clock_moved', lambda tasks, now=None: [('Morning brief', 'Thu 23:05', 'Fri 04:05')])
    scheduler.tell_clock_moved(tasks)
    assert said[0]['kept'] is True
    monkeypatch.setattr('core.api_fastapi.get_system', lambda: 1 / 0)
    assert real({'chat_target': 'anything'}) is True             # the chat store cannot be asked: private
    assert real({}) is False
