"""Nothing older than the window leaves a chat unless memory has it (2026-12-10).

The 2.16.7 list, 267: /compact-daily keeps the last N days. A finished day
that was still raw turns and older than that (the app off for a week, a
compact that failed some nights) left the chat with no summary anywhere. A
day summary older than the window left whether or not memory had recorded it.

The rule now, held here from the compact's side with a stand-in keeper (the
Mind Palace's own answers are in its tests, core/plugins/mindpalace/tests):
  - memory keeps this chat's days: an old raw day is summarized straight into
    memory first, then leaves; an old summary leaves once memory has it;
  - nothing keeps this chat's days: the window is the whole rule, as before;
  - it cannot be said just now: everything older stays, for the next run.
Also 195: the compact's own backup files go after thirty days."""
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest

from core.chat import compress

START = 4


def today():
    return compress.day_of(datetime.now().isoformat(), START)


def at(days_ago, hour=12):
    return datetime.combine(today() - timedelta(days=days_ago), time(hour, 0)).isoformat()


def day(days_ago):
    return today() - timedelta(days=days_ago)


def iso(days_ago):
    return day(days_ago).isoformat()


def turn(ts, n, words=60):
    return [{'role': 'user', 'content': f'question {n}', 'timestamp': ts},
            {'role': 'assistant', 'content': f'answer {n} ' * words, 'timestamp': ts}]


def pair(days_ago, text='an earlier day, told'):
    d = day(days_ago)
    stamp = {'timestamp': f'{d.isoformat()}T20:00:00', 'compressed': True, 'compressed_day': d.isoformat(),
             'compressed_at': f'{d.isoformat()}T23:00:00'}
    return [{'role': 'user', 'content': f'[Day summary: {compress.day_label(d)} (8 messages)]', **stamp},
            {'role': 'assistant', 'content': text, **stamp}]


class Provider:
    writer = {'provider': 'glm-local', 'model': 'glm', 'private': True}

    def __init__(self):
        self.prompts, self.fail_on = [], None

    def chat_completion(self, msgs, generation_params=None):
        text = msgs[-1]['content'] if isinstance(msgs[-1].get('content'), str) else str(msgs)
        if self.fail_on and self.fail_on in text:
            raise RuntimeError('the model is down')
        self.prompts.append(text)
        return SimpleNamespace(content='sum')


class SM:
    def __init__(self, rows, settings=None, history_dir='/nonexistent'):
        self.rows, self.settings, self.written = rows, settings if settings is not None else {}, None
        self.history_dir = history_dir

    def export_chat(self, chat):
        return {'messages': [dict(m) for m in self.rows]}

    def read_chat_settings(self, chat):
        return self.settings

    def messages_digest(self, msgs):
        return 'd'

    def replace_messages(self, chat, msgs, **k):
        self.written = msgs
        return True, ''

    def _prune_orphaned_tool_images(self, chat):
        pass


class Keeper:
    """Memory, as the compact sees it. kept: {ISO day: the day handed over}."""

    def __init__(self, keeps=(True, 'default'), days=(), recorded=()):
        self.answer, self.days, self.recorded = keeps, set(days), set(recorded)
        self.kept, self.refuse, self.unreadable, self.asked = {}, None, False, 0

    def keeps(self, sm, chat):
        return self.answer

    def settled(self, sm, chat, pairs):
        self.asked += 1
        if self.unreadable:
            return None
        return {'days': set(self.days) | set(self.kept),
                'pairs': [rows[0]['compressed_day'] in self.recorded for rows in pairs]}

    def keep_extracted(self, sm, chat, d):
        if self.refuse and d['day'] == self.refuse:
            return 'the daily layer of this scope is full'
        self.kept[d['day']] = d
        return ''


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(compress, 'INSTRUCTIONS_PATH', tmp_path / 'compress_instructions.txt')
    monkeypatch.setattr(compress, 'DAILY_INSTRUCTIONS_PATH', tmp_path / 'compact_daily_instructions.txt')
    monkeypatch.setattr(compress, '_user_zone', lambda: None)
    monkeypatch.setattr(compress, '_day_keeper', None)
    monkeypatch.setattr('config.COMPACT_DAILY_DAYS', 5, raising=False)
    monkeypatch.setattr('config.DAY_START_HOUR', START, raising=False)
    p = Provider()
    monkeypatch.setattr(compress, 'make_provider', lambda *a, **k: p)
    return p


def keeper(monkeypatch, **k):
    kp = Keeper(**k)
    monkeypatch.setattr(compress, '_day_keeper', kp)
    return kp


def run(sm, backup=False):
    return compress._compress_chat(sm, 'c', 'daily', 'auto', '', 2000, 1, backup=backup, persona='sapphire')


def says(rows):
    return [m['content'][:12] for m in rows]


# ── the missed nights ──

def test_days_older_than_the_window_are_saved_to_memory_before_they_leave(world, monkeypatch):
    """The app was off for a week. Days 9 and 8 are older than the 5 days
    kept and were never summarized: they left the chat with no summary
    anywhere, and the backup file was the only place they still were."""
    kp = keeper(monkeypatch)
    sm = SM(turn(at(9), 1) + turn(at(9, 18), 2) + turn(at(8), 3) + turn(at(2), 4) + turn(at(0), 5))
    report = run(sm)
    assert list(kp.kept) == [iso(9), iso(8)]                                # oldest first
    first = kp.kept[iso(9)]
    assert first['text'] == 'sum' and first['messages'] == 4 and first['persona'] == 'sapphire'
    assert first['by'] == {'provider': 'glm-local', 'model': 'glm', 'private': True}    # its writer rides along
    assert first['extracted'] is False                                      # its turns do not stay in the chat
    assert 'question 1' in world.prompts[0] and 'question 2' in world.prompts[0]        # the whole day, one summary
    assert [m.get('compressed_day') for m in sm.written] == [iso(2), iso(2), None, None]
    assert not any('question 1' in str(m['content']) or 'question 3' in str(m['content']) for m in sm.written)
    assert report['older_saved'] == 2 and report['older_waiting'] == 0
    assert compress._done_title(report) == ('Chat compressed: 10 to 4 messages, 2 days older than the days kept '
                                            'saved to memory first')


def test_a_day_memory_already_has_or_the_person_deleted_is_not_written_again(world, monkeypatch):
    """`days` is what the chat handed over that memory still holds OR that the
    person deleted in Mind > Daily. Read as "still holds" only, a deleted day
    was summarized again by the next compact and came back."""
    kp = keeper(monkeypatch, days={iso(9)})
    sm = SM(turn(at(9), 1) + turn(at(8), 3) + turn(at(0), 5))
    run(sm)
    assert list(kp.kept) == [iso(8)] and len(world.prompts) == 1            # no model call for day 9
    assert says(sm.written) == ['question 5', 'answer 5 ans']               # and its turns leave all the same


def test_where_nothing_keeps_the_chats_days_the_window_is_the_whole_rule(world, monkeypatch):
    """A private chat, a room, memory scope none, the switch off: settled.
    Old days roll off unsummarized, as they always did, and no model is asked."""
    kp = keeper(monkeypatch, keeps=(False, 'memory scope none'))
    sm = SM(turn(at(9), 1) + pair(7) + turn(at(0), 5))
    report = run(sm)
    assert kp.kept == {} and kp.asked == 0 and world.prompts == []
    assert says(sm.written) == ['question 5', 'answer 5 ans']
    assert report['older_saved'] == 0 and report['older_waiting'] == 0


def test_with_the_palace_off_old_days_roll_off_and_with_it_reloading_they_stay(world, monkeypatch):
    """No keeper registered. The plugin's switch tells "off" from "between
    unload and load": read as off, a compact that ran in that moment dropped
    the old days for good."""
    rows = turn(at(9), 1) + pair(7) + turn(at(2), 4) + turn(at(0), 5)
    off = SM(rows)
    run(off)                                                                # the shared fixture says: switched off
    assert [m.get('compressed_day') for m in off.written] == [iso(2), iso(2), None, None]
    for answer in (True, None):                                             # on but not running, or it cannot be said
        monkeypatch.setattr(compress, '_keeper_switched_on', lambda: answer)
        sm = SM(rows)
        report = run(sm)
        assert says(sm.written)[:4] == ['question 1', 'answer 1 ans', '[Day summary', 'an earlier d']
        assert [m.get('compressed_day') for m in sm.written[4:]] == [iso(2), iso(2), None, None]    # the window is still compacted
        assert report['older_waiting'] == 2 and 'not running' in report['older_why']


@pytest.mark.parametrize('how', ['cannot say', 'unreadable', 'keeps raises', 'settled raises', 'half an answer'])
def test_when_memory_cannot_be_asked_everything_older_stays(world, monkeypatch, how):
    kp = keeper(monkeypatch)
    if how == 'cannot say':
        kp.answer = (None, 'the Mind Palace is restarting')
    elif how == 'unreadable':
        kp.unreadable = True
    elif how == 'keeps raises':
        monkeypatch.setattr(kp, 'keeps', lambda sm, chat: 1 / 0)
    elif how == 'settled raises':
        monkeypatch.setattr(kp, 'settled', lambda sm, chat, pairs: 1 / 0)
    else:
        monkeypatch.setattr(kp, 'settled', lambda sm, chat, pairs: {'days': set(), 'pairs': []})
    sm = SM(turn(at(9), 1) + pair(7) + pair(6) + turn(at(2), 4) + turn(at(0), 5))
    report = run(sm)
    assert kp.kept == {} and len(world.prompts) == 1                        # only the day inside the window
    assert says(sm.written)[:2] == ['question 1', 'answer 1 ans']
    assert [m.get('compressed_day') for m in sm.written[2:]] == [iso(7)] * 2 + [iso(6)] * 2 + [iso(2)] * 2 + [None] * 2
    assert report['older_waiting'] == 3 and report['older_why']
    assert 'stay in the chat until memory has them' in compress._done_title(report)


def test_an_old_summary_leaves_only_once_memory_has_it(world, monkeypatch):
    """A day summary lived its N days in the chat and left, recorded or not:
    with the palace blocked for a week, that week's summaries were nowhere."""
    kp = keeper(monkeypatch, recorded={iso(7)})
    sm = SM(pair(7) + pair(6, 'not recorded yet') + pair(3) + turn(at(0), 5))
    report = run(sm)
    assert [m.get('compressed_day') for m in sm.written] == [iso(6), iso(6), iso(3), iso(3), None, None]
    assert report['older_waiting'] == 1 and report['older_why'] == 'their summaries are not saved to memory yet'
    kp.recorded.add(iso(6))                                                 # the recorder caught up
    again = SM(sm.written)
    run(again)
    assert [m.get('compressed_day') for m in again.written] == [iso(3), iso(3), None, None]


def test_a_run_with_nothing_but_waiting_days_writes_nothing_and_says_why(world, monkeypatch, tmp_path):
    kp = keeper(monkeypatch)
    kp.unreadable = True
    sm = SM(turn(at(9), 1) + pair(7) + pair(3) + turn(at(0), 5), history_dir=str(tmp_path))
    with pytest.raises(compress.NothingToCompress) as e:
        run(sm, backup=True)
    assert '2 days older than the days kept stay in the chat until memory has them' in str(e.value)
    assert sm.written is None and not (tmp_path / 'exports').exists()       # no backup file every night either


def test_a_day_memory_refuses_stays_in_the_chat_and_the_run_goes_on(world, monkeypatch):
    """Failing the whole run for it left the days inside the window
    uncompacted too, every night, for as long as memory refused that one day."""
    kp = keeper(monkeypatch)
    kp.refuse = iso(8)
    sm = SM(turn(at(9), 1) + turn(at(8), 3) + turn(at(7), 6) + turn(at(2), 4) + turn(at(0), 5))
    report = run(sm)
    assert list(kp.kept) == [iso(9), iso(7)]                                # the others are not held up by it
    assert says(sm.written)[:2] == ['question 3', 'answer 3 ans']           # day 8 stays, raw, where it was
    assert [m.get('compressed_day') for m in sm.written[2:]] == [iso(2), iso(2), None, None]
    assert report['older_saved'] == 2 and report['older_waiting'] == 1
    assert report['older_why'] == f'{iso(8)}: the daily layer of this scope is full'
    note = compress._done_note(report)
    assert note['level'] == 'warning' and iso(8) in note['body'] and 'is full' in note['body']
    assert compress._done_note({'older_waiting': 0}) == {}
    kp.refuse = None
    calls = len(world.prompts)
    again = SM(sm.written)
    run(again)                                                              # the next night
    assert list(kp.kept) == [iso(9), iso(7), iso(8)] and len(world.prompts) - calls == 1
    assert [m.get('compressed_day') for m in again.written] == [iso(2), iso(2), None, None]


def test_a_summary_that_fails_on_an_old_day_leaves_that_day_in_the_chat(world, monkeypatch):
    kp = keeper(monkeypatch)
    world.fail_on = 'question 3'
    sm = SM(turn(at(9), 1) + turn(at(8), 3) + turn(at(2), 4) + turn(at(0), 5))
    report = run(sm)
    assert list(kp.kept) == [iso(9)]
    assert says(sm.written)[:2] == ['question 3', 'answer 3 ans']
    assert 'the model is down' in report['older_why'] and report['older_why'].startswith(iso(8))


def test_when_no_older_day_can_be_saved_and_nothing_else_changes_the_run_fails(world, monkeypatch):
    """Nothing summarized, nothing leaves: the chat would be written back as
    it is, with a green row. It fails, and says which days and why."""
    kp = keeper(monkeypatch)
    kp.refuse = iso(9)
    sm = SM(turn(at(9), 1) + turn(at(0), 5))
    with pytest.raises(RuntimeError) as e:
        run(sm)
    assert iso(9) in str(e.value) and 'is full' in str(e.value) and 'nothing was changed' in str(e.value)
    assert sm.written is None


def test_a_model_that_is_down_is_not_asked_once_per_missed_night(world, monkeypatch):
    kp = keeper(monkeypatch)
    world.fail_on = 'question'                                              # every summary fails
    asked = []
    real = compress.compress_messages
    monkeypatch.setattr(compress, 'compress_messages', lambda rows, *a, **k: (asked.append(k.get('day')), real(rows, *a, **k))[1])
    rows = []
    for back in range(15, 7, -1):                                           # eight missed nights
        rows += turn(at(back), back)
    saved, unsaved = compress._give_days(kp, SM(rows), 'c', [(day(b), turn(at(b), b)) for b in range(15, 7, -1)],
                                         world, 2000)
    assert saved == 0 and len(asked) == compress.GIVE_UP_AFTER == 3
    assert [d for d, _ in unsaved] == [day(b) for b in range(15, 7, -1)]    # every one of them stays
    assert [w for _, w in unsaved][3:] == ['not tried in this run'] * 5


def test_an_old_day_that_stays_is_not_doubled_by_the_last_turn_rule(world, monkeypatch):
    """The chat would be left empty, so its last turn stays. That turn is
    part of the day that could not be saved, which stays whole already."""
    kp = keeper(monkeypatch)
    kp.refuse = iso(8)
    sm = SM(turn(at(9), 1) + turn(at(8, 10), 3) + turn(at(8, 20), 4))
    run(sm)
    assert list(kp.kept) == [iso(9)]
    assert says(sm.written) == ['question 3', 'answer 3 ans', 'question 4', 'answer 4 ans']


def test_a_chat_that_changed_under_the_run_keeps_what_memory_took(world, monkeypatch):
    """The days are in memory before the chat is written. The write is
    refused (someone wrote to the chat meanwhile): the next run finds them
    held and only lets their turns go."""
    kp = keeper(monkeypatch)
    sm = SM(turn(at(9), 1) + turn(at(8), 3) + turn(at(0), 5))
    monkeypatch.setattr(sm, 'replace_messages', lambda chat, msgs, **k: (False, 'the chat changed'))
    with pytest.raises(RuntimeError, match='the chat changed'):
        run(sm)
    assert list(kp.kept) == [iso(9), iso(8)]
    calls = len(world.prompts)
    again = SM(sm.rows)
    run(again)
    assert len(world.prompts) == calls and len(kp.kept) == 2                # no second summary, no second entry
    assert says(again.written) == ['question 5', 'answer 5 ans']


def test_the_keeper_asked_at_the_start_is_the_one_handed_each_day(world, monkeypatch):
    kp = keeper(monkeypatch)
    real = compress.compress_messages

    def summarize(*a, **k):
        monkeypatch.setattr(compress, '_day_keeper', None)
        return real(*a, **k)
    monkeypatch.setattr(compress, 'compress_messages', summarize)
    sm = SM(turn(at(9), 1) + turn(at(8), 3) + turn(at(0), 5))
    run(sm)                                 # the keeper asked at the start is the one handed each day
    assert list(kp.kept) == [iso(9), iso(8)]


def test_a_plain_compress_summary_is_no_days_turn(world, monkeypatch):
    """One rule with /extract-daily (_days_to_give): a plain /compact summary
    covers weeks under one stamp, so it is nobody's day. Older than the
    window it leaves, as it always did."""
    kp = keeper(monkeypatch)
    blend = [{'role': 'user', 'content': '[Compressed history: 40 messages]', 'timestamp': at(9), 'compressed': True},
             {'role': 'assistant', 'content': 'weeks, told at once', 'timestamp': at(9), 'compressed': True}]
    sm = SM(blend + turn(at(7), 3) + turn(at(0), 5))
    run(sm)
    assert list(kp.kept) == [iso(7)]
    assert says(sm.written) == ['question 5', 'answer 5 ans']


@pytest.mark.parametrize('recorded', [True, False])
def test_turns_on_a_day_whose_summary_is_still_in_the_chat_stay_until_they_can_be_saved(world, monkeypatch, recorded):
    """The day's cut moved (a time zone was set, the day-start hour changed)
    and two turns now fall on a day that was summarized without them. Counted
    as "this chat already gave that day", they left with no copy anywhere:
    not in the summary, not in memory."""
    kp = keeper(monkeypatch, recorded={iso(8)} if recorded else ())
    sm = SM(pair(8) + turn(at(8, 23), 2) + turn(at(0), 5))
    if not recorded:                                                        # the summary waits, and the turns with it
        with pytest.raises(compress.NothingToCompress) as e:
            run(sm)
        assert 'turns of a day whose summary is still in the chat' in str(e.value)
        assert sm.written is None and kp.kept == {}                         # nothing left the chat
    else:
        report = run(sm)
        assert kp.kept == {}                                                # not written while the summary is here
        assert [m.get('compressed_day') for m in sm.written] == [None] * 4  # the recorded summary left
        assert 'question 2' in str(sm.written)                              # the turns are still in the chat
        assert 'turns of a day whose summary is still in the chat' in report['older_why']
        again = SM(sm.written)                                              # the summary has left: now they are that day's turns
        run(again)
        assert list(kp.kept) == [iso(8)] and kp.kept[iso(8)]['messages'] == 2
        assert says(again.written) == ['question 5', 'answer 5 ans']


def test_a_long_backlog_is_written_a_fortnight_a_run(world, monkeypatch):
    """A first /compact-daily on an old chat was every old day in one job
    that cannot be stopped, holding the one slot the other chats wait for."""
    kp = keeper(monkeypatch)
    rows = []
    for back in range(30, 10, -1):                                          # twenty missed nights
        rows += turn(at(back), back)
    sm = SM(rows + turn(at(0), 99))
    report = run(sm)
    assert len(kp.kept) == compress.OLDER_PER_RUN == 14 and list(kp.kept)[0] == iso(30)     # oldest first
    assert report['older_saved'] == 14 and report['older_waiting'] == 6
    assert '6 days more wait for the next run (14 older days a run)' in report['older_why']
    assert len(sm.written) == 6 * 2 + 2                                     # the rest are still there, raw
    again = SM(sm.written)
    run(again)
    assert len(kp.kept) == 20 and says(again.written) == ['question 99', 'answer 99 an']


def test_a_memory_that_refuses_every_day_is_not_asked_once_per_missed_night_either(world, monkeypatch):
    kp = keeper(monkeypatch)
    monkeypatch.setattr(kp, 'keep_extracted', lambda sm, chat, d: 'the daily layer of this scope is full')
    days = [(day(b), turn(at(b), b)) for b in range(15, 7, -1)]
    saved, unsaved = compress._give_days(kp, SM([]), 'c', days, world, 2000)
    assert saved == 0 and len(world.prompts) == 3                           # three summaries written for nothing, not eight
    assert [w for _, w in unsaved] == ['the daily layer of this scope is full'] * 3 + ['not tried in this run'] * 5
    monkeypatch.setattr(kp, 'keep_extracted', lambda sm, chat, d: 1 / 0)    # memory itself raising is told as that
    assert compress._give_days(kp, SM([]), 'c', days[:1], world, 2000)[1][0][1] == 'memory could not take it (ZeroDivisionError)'


def test_everything_old_and_saved_still_leaves_the_last_turn(world, monkeypatch):
    kp = keeper(monkeypatch)
    sm = SM(turn(at(9), 1) + turn(at(8), 3))
    run(sm)
    assert list(kp.kept) == [iso(9), iso(8)]
    assert says(sm.written) == ['question 3', 'answer 3 ans']               # she is never left with no chat


def test_the_plan_names_what_is_older_and_extract_reads_no_window(world):
    rows = turn(at(9), 1) + pair(7) + turn(at(2), 4) + turn(at(0), 5)
    plan = compress.daily_plan(rows, 5, START)
    assert list(plan['old']) == [day(9)] and [d for d, _, _ in plan['old_pairs']] == [day(7)]
    assert plan['dropped'] == 2 and list(plan['raw']) == [day(2)]
    whole = compress.daily_plan(rows, None, START)
    assert whole['old'] == {} and whole['old_pairs'] == [] and whole['dropped'] == 0


def test_keeps_days_three_answers(monkeypatch):
    sm = SM([])
    assert compress.keeps_days(sm, 'c') == (False, 'the Mind Palace is off')
    monkeypatch.setattr(compress, '_keeper_switched_on', lambda: True)
    assert compress.keeps_days(sm, 'c')[0] is None
    kp = keeper(monkeypatch, keeps=('yes', 'default'))
    assert compress.keeps_days(sm, 'c') == (True, 'default')
    kp.answer = (None, 'restarting')
    assert compress.keeps_days(sm, 'c') == (None, 'restarting')
    kp.answer = (0, 'a room chat')
    assert compress.keeps_days(sm, 'c') == (False, 'a room chat')


def test_the_switch_is_the_persons_not_whether_the_plugin_loaded(monkeypatch, tmp_path):
    """A palace blocked at boot (an edit not re-signed, a missing dependency)
    is `enabled: False` in the loader's memory while the person's switch on
    disk stays on. Read from memory, it was "off": every old day rolled off
    while memory was down."""
    monkeypatch.undo()                      # the real _keeper_switched_on, not the shared fixture's
    from core.plugin_loader import plugin_loader
    lists = {'enabled': ['mindpalace', 'email'], 'disabled': []}
    monkeypatch.setattr(plugin_loader, '_get_enabled_list', lambda: lists['enabled'])
    monkeypatch.setattr(plugin_loader, '_get_disabled_list', lambda: lists['disabled'])
    monkeypatch.setattr(plugin_loader, '_plugins', {})
    assert compress._keeper_switched_on() is None                           # nothing discovered yet: cannot say
    blocked = {'enabled': False, 'manifest': {}}
    monkeypatch.setattr(plugin_loader, '_plugins', {'mindpalace': blocked, 'email': {'enabled': True, 'manifest': {}}})
    assert compress._keeper_switched_on() is True                           # blocked at load, still wanted
    lists['enabled'] = ['email']
    assert compress._keeper_switched_on() is False                          # switched off by the person
    blocked['manifest'] = {'default_enabled': True}
    assert compress._keeper_switched_on() is True                           # on by default, never touched
    lists['disabled'] = ['mindpalace']
    assert compress._keeper_switched_on() is False
    monkeypatch.setattr(plugin_loader, '_plugins', {'email': {'enabled': True, 'manifest': {}}})
    lists['disabled'] = []
    monkeypatch.setattr('core.plugin_loader.SYSTEM_PLUGINS_DIR', tmp_path / 'system')
    monkeypatch.setattr('core.plugin_loader.USER_PLUGINS_DIR', tmp_path / 'user')
    assert compress._keeper_switched_on() is False                          # not installed
    (tmp_path / 'system' / 'mindpalace' / '__pycache__').mkdir(parents=True)
    assert compress._keeper_switched_on() is False                          # a removed plugin's leftovers are not a plugin
    (tmp_path / 'system' / 'mindpalace' / 'plugin.json').write_text('{ not json', encoding='utf-8')
    assert compress._keeper_switched_on() is None                           # its manifest is there and would not read: cannot say
    lists['enabled'] = ['mindpalace']
    assert compress._keeper_switched_on() is True
    lists['enabled'], lists['disabled'] = [], ['mindpalace']
    assert compress._keeper_switched_on() is False                          # the classic engine's pin, or the person's switch
    monkeypatch.setattr(plugin_loader, 'wanted_on', lambda name: 1 / 0)
    assert compress._keeper_switched_on() is None


# ── 195: the backup files ──

def _stamp(days_ago):
    return (datetime.now() - timedelta(days=days_ago)).strftime('%Y%m%d_%H%M%S')


def test_compact_backups_older_than_thirty_days_go_and_nothing_else(tmp_path):
    ex = tmp_path / 'exports'
    ex.mkdir()
    names = {'old': f'diary_{_stamp(31)}.json', 'older': f'a chat_with_underscores_{_stamp(400)}.json',
             'new': f'diary_{_stamp(29)}.json', 'today': f'diary_{_stamp(0)}.json',
             'mine': 'my notes.json', 'other': f'diary_{_stamp(90)}.txt', 'odd': 'diary_20261340_999999.json'}
    for n in names.values():
        (ex / n).write_text('{}', encoding='utf-8')
    (ex / f'folder_{_stamp(90)}.json').mkdir()
    assert compress.prune_backups(ex) == 2
    left = {f.name for f in ex.iterdir()}
    assert names['old'] not in left and names['older'] not in left
    assert {names[k] for k in ('new', 'today', 'mine', 'other', 'odd')} <= left and f'folder_{_stamp(90)}.json' in left
    assert compress.prune_backups(ex) == 0
    assert compress.prune_backups(tmp_path / 'not there') == 0              # never raises


def test_a_chat_named_like_a_stamp_keeps_its_young_backup(tmp_path):
    """The age is the LAST stamp in the name: the one _write_backup put there."""
    ex = tmp_path / 'exports'
    ex.mkdir()
    young, old = f'log_20200101_000000_{_stamp(2)}.json', f'log_20200101_000000_{_stamp(40)}.json'
    for n in (young, old):
        (ex / n).write_text('{}', encoding='utf-8')
    assert compress.prune_backups(ex) == 1 and [f.name for f in ex.iterdir()] == [young]


def test_a_backup_written_takes_the_old_ones_with_it_whatever_the_chat(tmp_path):
    ex = tmp_path / 'exports'
    ex.mkdir()
    (ex / f'a deleted chat_{_stamp(45)}.json').write_text('{}', encoding='utf-8')
    (ex / f'diary_{_stamp(5)}.json').write_text('{}', encoding='utf-8')
    path = compress._write_backup(SimpleNamespace(history_dir=str(tmp_path)), 'diary', {'messages': []})
    assert sorted(f.name for f in ex.iterdir()) == sorted([f'diary_{_stamp(5)}.json', __import__('pathlib').Path(path).name])


# ── a day on which nothing was said is not summarized (the list, "empty transcript") ──

def silent(ts):
    """What a day's summary is written from is what was SAID: a failed turn's
    error row and what a tool handed back are not in it."""
    return [{'role': 'assistant', 'content': 'The model could not be reached.', 'timestamp': ts, 'metadata': {'error': True}},
            {'role': 'tool', 'name': 'read_self', 'content': 'a whole sheet', 'timestamp': ts, 'tool_call_id': 't1'}]


def test_rows_with_nothing_said_left_after_a_summary_are_not_made_into_a_day(world, monkeypatch):
    """Rows with no turn of their own (a failed turn's error row, a tool
    result) sit after the last summary and take the day of their own stamp.
    The model was handed their empty transcript and wrote a day from it: a
    summary of nothing, recorded in Daily memory."""
    keeper(monkeypatch)
    sm = SM(pair(3) + silent(at(2)) + turn(at(1), 4) + turn(at(0), 5))
    run(sm)
    assert len(world.prompts) == 1 and 'question 4' in world.prompts[0]     # yesterday only: nothing is asked about day 2
    assert [m.get('compressed_day') for m in sm.written] == [iso(3), iso(3), None, None, iso(1), iso(1), None, None]
    assert [m['role'] for m in sm.written[2:4]] == ['assistant', 'tool']    # they stay where they were
    again = SM(sm.written)
    with pytest.raises(compress.NothingToCompress):
        run(again)                                                          # and are not "new work" the next night
    assert compress._says_nothing(silent(at(2))) and not compress._says_nothing(turn(at(2), 1))


def test_such_rows_older_than_the_window_are_not_handed_to_memory(world, monkeypatch):
    kp = keeper(monkeypatch, recorded={iso(9)})
    sm = SM(pair(9) + silent(at(8)) + turn(at(0), 5))
    run(sm)
    assert kp.kept == {} and world.prompts == []
    assert says(sm.written) == ['question 5', 'answer 5 ans']               # they leave, as rows with no words always did


# ── asked before a run: is there anything to do? ──

def test_nothing_to_compact_answers_without_a_model_or_a_write(world, monkeypatch):
    keeper(monkeypatch)
    quiet = SM(pair(2) + turn(at(0), 5))
    assert 'Nothing new to compact' in compress.nothing_to_compact(quiet, 'c')
    assert compress.nothing_to_compact(SM(turn(at(1), 1) + turn(at(0), 5)), 'c') == ''      # yesterday is still raw
    assert compress.nothing_to_compact(SM(turn(at(9), 1) + turn(at(0), 5)), 'c') == ''      # a missed night is work too
    assert world.prompts == [] and quiet.written is None

    class Gone(SM):
        def export_chat(self, chat):
            return None
    assert compress.nothing_to_compact(Gone([]), 'c') == ''                                 # cannot tell: the job will say


# ── the chat's privacy is asked again before every model call of a run ──

def test_a_chat_made_private_or_locked_mid_run_stops_the_job_before_the_next_summary(world, monkeypatch):
    """The provider is chosen once, at the start, and a run can take an hour:
    made private meanwhile, the rest of its days still went to the cloud
    model it started on. Locked in the vault, the job went on reading the
    copy of the chat it held."""
    for becomes in ({'private_chat': True}, None):               # made private / sealed or removed
        kp = keeper(monkeypatch)
        world.prompts.clear()
        sm = SM(turn(at(9), 1) + turn(at(8), 3) + turn(at(2), 4) + turn(at(0), 5))
        real = world.chat_completion

        def summarize(msgs, generation_params=None, sm=sm, becomes=becomes):
            out = real(msgs, generation_params)
            sm.settings = becomes                                # the person flips it while the first day is being written
            return out
        monkeypatch.setattr(world, 'chat_completion', summarize)
        with pytest.raises(RuntimeError, match='made private, locked or removed'):
            run(sm)
        assert len(world.prompts) == 1 and sm.written is None    # one summary, then nothing more is sent anywhere
        monkeypatch.setattr(world, 'chat_completion', real)


def test_a_private_chats_compact_names_no_chat_in_the_log_and_its_row_is_kept_from_keys(world, monkeypatch, caplog):
    import logging
    import time
    from core import notify
    rows = []
    monkeypatch.setattr(notify, 'begin', lambda title, **k: rows.append(k) or 'n1')
    monkeypatch.setattr(notify, 'finish', lambda *a, **k: None)
    monkeypatch.setattr(notify, 'tick', lambda *a, **k: None)
    monkeypatch.setattr(compress, 'publish', lambda *a, **k: None)
    sm = SM(turn(at(1), 1) + turn(at(0), 5), settings={'private_chat': True})
    with caplog.at_level(logging.INFO):
        ok, err = compress.start_compress_job(sm, 'diary-of-secrets', mode='daily', provider_key='auto', model='',
                                              target_tokens=2000, keep_last_turns=1, backup=True)
        assert ok, err
        for _ in range(200):
            if not compress.get_job_status().get('running'):
                break
            time.sleep(0.01)
    assert rows[0]['kept'] is True                               # an API key's list and event stream never carry it
    assert 'diary-of-secrets' not in caplog.text and '(a private chat)' in caplog.text
    assert sm.written is not None                                # the compact itself ran
