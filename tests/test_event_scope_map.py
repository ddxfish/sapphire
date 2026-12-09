"""An event run gets the scope its event names (continuity/executor.py): the
account a mail or a Discord message came in on, and, for a calendar reminder,
the calendar the event is on, so the run's calendar tools read THAT calendar."""
import contextvars
import json

from core.continuity.executor import ContinuityExecutor


def _ran_with(task, event):
    seen = []
    ex = ContinuityExecutor.__new__(ContinuityExecutor)
    ex._resolve_persona = lambda t: t
    ex._run_background = lambda task, result, *a, **k: seen.append(dict(task)) or result
    ex._run_foreground_queued = ex._run_background
    contextvars.copy_context().run(lambda: ex.run(task, event_data=json.dumps(event)))
    return seen[0]


def _task(source, **more):
    config = {'source': source, **more.pop('config', {})}
    return {'id': 't', 'type': 'daemon', 'name': 'n', 'trigger_config': config, **more}


REMINDER = {'text': 'Calendar reminder: Dentist\nWhen: today at 09:00 (in 30 minutes)', 'calendar': 'work',
            'event_id': 'abc123', 'title': 'Dentist', 'start': '2026-11-18T09:00', 'all_day': False}
WATCHING_WORK = {'config': {'calendar': 'work', 'minutes_before': 30}}


def test_a_calendar_reminder_runs_on_the_calendar_its_task_watches():
    assert _ran_with(_task('calendar_reminder', **WATCHING_WORK), REMINDER)['gcal_scope'] == 'work'
    # the Triggers editor's scope box defaults to `default`: the task's Calendar field is the real choice
    assert _ran_with(_task('calendar_reminder', gcal_scope='default', **WATCHING_WORK), REMINDER)['gcal_scope'] == 'work'


def test_an_event_cannot_choose_the_calendar():
    """Anyone who can post an event to this source (POST /api/events/emit)
    chose the calendar the run's tools read, over the task's own (re-check, 2026-12)."""
    forged = {**REMINDER, 'calendar': 'someone-elses'}
    assert _ran_with(_task('calendar_reminder', **WATCHING_WORK), forged)['gcal_scope'] == 'work'
    bare = _task('calendar_reminder', gcal_scope='keep')                 # a task with no Calendar field set
    assert _ran_with(bare, forged)['gcal_scope'] == 'keep'
    assert 'gcal_scope' not in _ran_with(_task('calendar_reminder'), forged)
    # only this source: another one's `calendar` field is its own business
    assert 'gcal_scope' not in _ran_with(_task('my_calendar_feed', config={'calendar': 'work'}), REMINDER)


def test_the_messaging_sources_still_read_account():
    kept = _ran_with(_task('email_message', email_scope='chosen'), {'account': 'home', 'subject': 's', 'snippet': 'b'})
    assert kept['email_scope'] == 'chosen'                     # there, the task's own scope still wins
    assert _ran_with(_task('email_message'), {'account': 'home', 'subject': 's', 'snippet': 'b'})['email_scope'] == 'home'
    ran = _ran_with(_task('discord_message'), {'account': 'bot', 'channel_id': '42', 'text': 'hi'})
    assert ran['discord_scope'] == 'bot' and ran['_discord_reply_channel_id'] == '42'
    assert 'gcal_scope' not in ran and 'email_scope' not in ran
    assert 'telegram_scope' not in _ran_with(_task('telegram_message'), {'text': 'hi'})      # no account: nothing


def test_what_she_reads_for_a_reminder():
    text = ContinuityExecutor._format_event_data(json.dumps(REMINDER))
    assert text.endswith('>>> Calendar reminder: Dentist\nWhen: today at 09:00 (in 30 minutes)')
    assert text.startswith('Current time: ')
    assert 'account:' not in text and '{' not in text          # no routing lines, never the raw payload
