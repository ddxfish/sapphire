"""The daily compact's write path, three faults from the 2.16.7 list (2026-12-10).

Each of these lost or doubled a day of her chat:
  252  /compact-daily typed first thing in the morning split yesterday in two
  298  a finished day of a few words aborted the whole run, every night
  235  a plain compact folded her day summaries into one block
The tests named for a fault fail on the tree before the fix; the rest hold
what must NOT have changed (the guard still refuses a real blow-up, a chat
with no day pairs compacts as it did, a chat is never left empty).

267 (raw days older than the window roll off unsummarized) is NOT here: it
was built, and the re-check showed it needs the memory side to answer more
than it can today (a day deleted in Mind > Daily came back). Its own stop."""
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest

from core.chat import compress

START = 4


def today():
    """The day that is running now, as the compact counts it (a day begins at START)."""
    return compress.day_of(datetime.now().isoformat(), START)


def at(days_ago, hour=12, minute=0):
    """A stamp inside the day `days_ago` days back (hour >= START, so it is that day
    whatever the wall clock says: at 2 am "yesterday noon" is still TODAY)."""
    return datetime.combine(today() - timedelta(days=days_ago), time(hour, minute)).isoformat()


def day(days_ago):
    return compress.day_of(at(days_ago), START)


def turn(ts, n, words=60):
    return [{'role': 'user', 'content': f'question {n}', 'timestamp': ts},
            {'role': 'assistant', 'content': f'answer {n} ' * words, 'timestamp': ts}]


def pair(d, text='an earlier day, told'):
    stamp = {'timestamp': f'{d.isoformat()}T20:00:00', 'compressed': True, 'compressed_day': d.isoformat(),
             'compressed_at': f'{d.isoformat()}T23:00:00'}
    return [{'role': 'user', 'content': f'[Day summary: {compress.day_label(d)} (8 messages)]', **stamp},
            {'role': 'assistant', 'content': text, **stamp}]


class Provider:
    def __init__(self, reply='sum'):
        self.prompts, self.reply = [], reply

    def chat_completion(self, msgs, generation_params=None):
        self.prompts.append(msgs[-1]['content'] if isinstance(msgs[-1].get('content'), str) else str(msgs))
        return SimpleNamespace(content=self.reply)


class SM:
    """A chat store that keeps what the job writes."""
    history_dir = '/nonexistent'

    def __init__(self, rows, settings=None):
        self.rows, self.settings, self.written = rows, settings if settings is not None else {}, None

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


def run(sm, mode='daily', target=2000, keep=1):
    return compress._compress_chat(sm, 'c', mode, 'auto', '', target, keep, backup=False)


def days_of(rows):
    return [m.get('compressed_day') for m in rows if m['role'] == 'user']


# ── 252: yesterday is one day ──

def test_a_compact_typed_before_todays_first_turn_takes_all_of_yesterday(world):
    """The kept tail was the chat's last turn by COUNT. With nothing said yet
    today that turn was yesterday's: yesterday was summarized without it, and
    the next run wrote a second pair for yesterday out of that one turn."""
    sm = SM(turn(at(1, 10), 1) + turn(at(1, 15), 2) + turn(at(1, 22), 3))
    report = run(sm)
    assert days_of(sm.written) == [day(1).isoformat()] and len(sm.written) == 2      # one pair, nothing left raw
    assert sm.written[0]['content'] == f'[Day summary: {compress.day_label(day(1))} (6 messages)]'
    assert 'question 3' in world.prompts[0]                                          # the last turn is IN the day
    assert report['messages_before'] == 6 and report['messages_after'] == 2
    again = SM(sm.written)
    with pytest.raises(compress.NothingToCompress):
        run(again)                                                                   # and no second pair the next time
    assert again.written is None


def test_todays_turns_stay_raw_however_many_and_need_no_tail(world):
    today = turn(at(0), 9)
    sm = SM(turn(at(1, 10), 1) + today + today)
    run(sm, keep=1)
    assert days_of(sm.written) == [day(1).isoformat(), None, None]
    assert [m['content'] for m in sm.written[2:]] == [m['content'] for m in today + today]


# ── a chat is never left empty (the tail this mode used to keep) ──

def test_a_run_that_would_roll_everything_off_keeps_the_last_turn(world):
    """With no tail, a chat holding only day pairs older than the window (a
    quiet week, a window of 1) would have been written back EMPTY."""
    old = pair(day(9), 'nine days ago') + pair(day(8), 'eight days ago') + pair(day(7), 'a week ago')
    sm = SM(old)
    run(sm)
    assert sm.written == old[4:] and world.prompts == []                             # the newest pair stays, as the tail did
    raw = SM(turn(at(9), 1) + turn(at(8), 2))
    run(raw)
    assert [m['content'] for m in raw.written] == ['question 2', 'answer 2 ' * 60]
    one = SM(pair(day(9)))
    with pytest.raises(compress.NothingToCompress):
        run(one)
    assert one.written is None


def test_a_window_of_one_keeps_today_and_lets_the_rest_go(monkeypatch, world):
    monkeypatch.setattr('config.COMPACT_DAILY_DAYS', 1, raising=False)
    sm = SM(pair(day(2)) + turn(at(0), 1))
    run(sm)
    assert days_of(sm.written) == [None] and sm.written[0]['content'] == 'question 1'


# ── 298: a quiet day ──

def test_a_finished_day_of_a_few_words_is_summarized_not_refused(monkeypatch):
    """Its marker row alone outweighed the day: "would grow the chat", the run
    aborted, and did so again every night until the day left the window."""
    p = Provider('It was a quiet day.')
    monkeypatch.setattr(compress, 'make_provider', lambda *a, **k: p)
    quiet = [{'role': 'user', 'content': 'hi', 'timestamp': at(1)}, {'role': 'assistant', 'content': 'hey', 'timestamp': at(1)}]
    sm = SM(quiet + turn(at(0), 2))
    run(sm)
    assert days_of(sm.written) == [day(1).isoformat(), None] and sm.written[1]['content'] == 'It was a quiet day.'


def test_two_quiet_days_after_a_missed_night_are_summarized_too(monkeypatch):
    """The slack is per day. Summed once, two quiet days outgrew it together,
    the run aborted, and each night after added another day to the pile."""
    monkeypatch.setattr(compress, '_summarize', lambda provider, frame, text, budget, guide: 'a calm, ordinary day ' * 55)
    quiet = lambda n: [{'role': 'user', 'content': 'good morning', 'timestamp': at(n)},
                       {'role': 'assistant', 'content': 'good morning to you', 'timestamp': at(n)}]
    one = compress.count_tokens('a calm, ordinary day ' * 55)
    assert compress.GROWTH_SLACK_TOKENS * 0.6 < one < compress.GROWTH_SLACK_TOKENS   # one day fits the slack, two together do not
    sm = SM(quiet(3) + quiet(2) + quiet(1) + turn(at(0), 9))
    run(sm)
    assert days_of(sm.written) == [day(3).isoformat(), day(2).isoformat(), day(1).isoformat(), None]


def test_a_summary_that_really_outgrows_its_days_is_still_refused(monkeypatch):
    p = Provider('far too many words ' * 400)
    monkeypatch.setattr(compress, 'make_provider', lambda *a, **k: p)
    monkeypatch.setattr(compress, '_summarize', lambda provider, frame, text, budget, guide: p.reply)
    sm = SM(turn(at(1), 1, words=20) + turn(at(0), 2))
    with pytest.raises(RuntimeError, match='would grow the chat'):
        run(sm)
    assert sm.written is None


def test_kept_pairs_and_todays_turns_do_not_hide_a_summary_that_grew(monkeypatch):
    """A long day pair from an earlier run and a long today sit on both sides
    of the count and must never make a new summary that grew look small."""
    p = Provider()
    monkeypatch.setattr(compress, 'make_provider', lambda *a, **k: p)
    monkeypatch.setattr(compress, '_summarize', lambda provider, frame, text, budget, guide: 'padding ' * 900)
    big = pair(day(2), 'a long day told at length ' * 2000) + turn(at(1), 1, words=20) \
        + turn(at(0), 2, words=3000)
    sm = SM(big)
    with pytest.raises(RuntimeError, match='would grow the chat'):
        run(sm)
    assert sm.written is None


# ── 235: a plain compact leaves her day summaries alone ──

def test_runs_split_at_day_pairs_and_keep_what_is_glued_after_one():
    glued = [{'role': 'assistant', 'content': 'a stray row', 'timestamp': at(3)}]
    head = turn(at(6), 1) + pair(day(5)) + pair(day(4)) + glued + turn(at(3), 2) + turn(at(3, 18), 3) + pair(day(2))
    runs = compress.plain_runs(head)
    assert [is_day for is_day, _ in runs] == [False, True, True, False, True]
    assert [m['content'] for m in runs[3][1]][:2] == ['a stray row', 'question 2'] and len(runs[3][1]) == 5
    assert [r for _, rows in runs for r in rows] == head                             # every row, once, in order
    assert compress.plain_runs(turn(at(3), 1) + turn(at(2), 2)) == [(False, turn(at(3), 1) + turn(at(2), 2))]


def test_a_plain_compact_passes_day_pairs_through_untouched(world):
    """Three day pairs and two turns went in, ONE "[Compressed history ...]"
    pair came out; the next daily compact took it for one day's raw turns and
    recorded three days under the wrong date."""
    pairs = pair(day(3), 'day three') + pair(day(2), 'day two') + pair(day(1), 'day one')
    sm = SM(pairs + turn(at(0, 9), 1, words=300) + turn(at(0, 10), 2, words=300) + turn(at(0, 11), 3))
    run(sm, mode='whole', keep=1)
    assert sm.written[:6] == pairs                                                   # the very rows, in place
    assert sm.written[6]['content'].startswith('[Compressed history: 4 messages')
    assert sm.written[7]['content'] == 'sum' and 'compressed_day' not in sm.written[7]
    assert [m['content'] for m in sm.written[8:]] == ['question 3', 'answer 3 ' * 60]  # the kept tail
    assert len(world.prompts) == 1 and 'day two' not in world.prompts[0]             # a day summary never reaches the summarizer
    # ... and the next daily compact still sees three days, not a blend
    plan = compress.daily_plan(sm.written, days=5, start_hour=START)
    assert [d for d, _, _ in plan['kept']] == [day(3), day(2), day(1)]


def test_turns_on_both_sides_of_the_day_pairs_are_summarized_apart(world):
    sm = SM(turn(at(9), 1, words=400) + pair(day(3), 'day three') + turn(at(0, 9), 2, words=400)
            + turn(at(0, 10), 3))
    run(sm, mode='whole', target=4000, keep=1)
    kinds = [(m.get('compressed_day') or ('blend' if m.get('compressed') else 'raw')) for m in sm.written if m['role'] == 'user']
    assert kinds == ['blend', day(3).isoformat(), 'blend', 'raw']
    assert len(world.prompts) == 2 and 'question 1' in world.prompts[0] and 'question 2' in world.prompts[1]
    assert 'question 2' not in world.prompts[0]


def test_a_chat_with_no_day_pairs_compacts_exactly_as_it_did(monkeypatch, world):
    seen = []
    real = compress.compress_messages
    monkeypatch.setattr(compress, 'compress_messages', lambda head, mode, provider, target, **k:
                        (seen.append((len(head), mode, target)), real(head, mode, provider, target, **k))[1])
    sm = SM(turn(at(3), 1, words=300) + turn(at(2), 2, words=300) + turn(at(0, 9), 3))
    run(sm, mode='whole', target=5000, keep=1)
    assert seen == [(4, 'whole', 5000)]                                              # one call, the whole head, the size asked
    assert len(sm.written) == 4 and sm.written[0]['content'].startswith('[Compressed history: 4 messages')


def test_only_day_pairs_before_the_tail_is_nothing_to_do_and_says_so(world):
    sm = SM(pair(day(2), 'day two') + pair(day(1), 'day one') + turn(at(0, 9), 1))
    with pytest.raises(compress.NothingToCompress, match='already a day summary'):   # a done row, not a red failure
        run(sm, mode='whole', keep=1)
    assert sm.written is None and world.prompts == []


def test_the_report_counts_the_summaries_this_run_wrote(world):
    plain = SM(pair(day(3)) + pair(day(2)) + turn(at(0, 9), 1, words=300) + turn(at(0, 10), 2, words=300) + turn(at(0, 11), 3))
    assert run(plain, mode='whole', keep=1)['summary_pairs'] == 1                    # not 3: two were her day pairs, untouched
    daily = SM(pair(day(2)) + turn(at(1), 1) + turn(at(0), 2))
    assert run(daily)['summary_pairs'] == 2                                          # a daily run counts the days the chat now holds


# ── the size is aimed at, with half again to land in (Krem, 2026-12-10) ──

class Says:
    def __init__(self, *texts):
        self.texts, self.asked = list(texts), 0

    def chat_completion(self, msgs, generation_params=None):
        self.asked += 1
        return SimpleNamespace(content=self.texts.pop(0), finish_reason='stop')


def _words(tokens):
    text = 'word ' * tokens
    while compress.count_tokens(text) > tokens:
        text = text[:-5]
    return text.strip()


def test_a_summary_up_to_half_again_over_its_size_is_kept():
    """"If we say 2K and it does 2999 it passes and we keep": a summary a
    little over was the common reason a night's run was thrown away."""
    guide = compress._guide()
    just_under = _words(2990)
    assert 2900 < compress.count_tokens(just_under) <= 3000
    p = Says(just_under)
    assert compress._summarize(p, compress._CHUNK_FRAME, 'a transcript', 2000, guide) == just_under and p.asked == 1
    over = _words(3100)
    assert compress.count_tokens(over) > 3000
    p = Says(over, 'the day')
    assert compress._summarize(p, compress._CHUNK_FRAME, 'a transcript', 2000, guide) == 'the day' and p.asked == 2
    with pytest.raises(RuntimeError, match='over the 2000 asked for'):
        compress._summarize(Says(over, over), compress._CHUNK_FRAME, 'a transcript', 2000, guide)
    small = _words(580)                                                              # a small size keeps the room it had (x 1.3 + 200)
    assert compress._summarize(Says(small), compress._CHUNK_FRAME, 'a transcript', 300, guide) == small


# ── she is told when her own compact failed ──

@pytest.fixture
def notes(monkeypatch):
    from core import ghost_messages as gm
    monkeypatch.setattr(gm, '_notes', {})
    monkeypatch.setattr(gm, '_k', lambda chat: (None, chat))
    return gm


def test_a_note_is_said_once_in_that_chats_next_turn_and_a_preview_does_not_use_it_up(notes):
    gm = notes
    gm.leave_note('nightly', 'Your   compact failed:\nno model answered.')
    off = {'spice_enabled': False}
    assert gm.build_ghost_message(None, off, '', chat_name='other', turn=True) is None       # another chat hears nothing
    preview = gm.build_ghost_message(None, off, '', chat_name='nightly')                      # the prompt preview
    assert '- Your compact failed: no model answered.' in preview
    said = gm.build_ghost_message(None, off, '', chat_name='nightly', turn=True)
    assert said == preview and said.startswith(gm._ENVELOPE_HEADER)
    assert gm.build_ghost_message(None, off, '', chat_name='nightly', turn=True) is None      # once
    for n in range(9):
        gm.leave_note('nightly', f'line {n} ' + 'x' * 900)
    gm.leave_note('nightly', 'line 8 ' + 'x' * 900)                                           # the same line twice is one line
    held = gm.notes('nightly')
    assert len(held) == gm.NOTES_MAX and held[-1].startswith('line 8') and all(len(h) <= gm.NOTE_CHARS for h in held)
    gm.forget('nightly', new_name='renamed')
    assert gm.notes('nightly') == [] and len(gm.notes('renamed')) == gm.NOTES_MAX
    gm.forget('renamed')
    assert gm.notes('renamed') == []
    gm.leave_note('', 'nowhere'); gm.leave_note('nightly', '')
    assert gm._notes == {}


def test_both_lanes_take_the_notes_and_the_preview_route_does_not():
    import inspect
    from core.chat import chat
    from core.continuity import execution_context
    from core.routes import chat as chat_routes
    assert 'turn=True' in inspect.getsource(chat.LLMChat.turn_ghost)
    assert 'turn=True' in inspect.getsource(execution_context.ExecutionContext._ghost_row)
    preview = inspect.getsource(chat_routes)
    at_call = preview.index('ghost_messages.build_ghost_message(system, settings, ""')
    assert 'turn=True' not in preview[at_call:at_call + 200]


def _job(monkeypatch, work, tell_her):
    """Run the real job runner on a stand-in for the work, in this thread."""
    from core import notify
    monkeypatch.setattr(compress, '_job', {})
    monkeypatch.setattr(compress, '_compress_chat', work)
    monkeypatch.setattr(notify, 'begin', lambda *a, **k: 'row')
    monkeypatch.setattr(notify, 'finish', lambda *a, **k: None)
    monkeypatch.setattr(notify, 'tick', lambda *a, **k: None)
    monkeypatch.setattr(compress, 'publish', lambda *a, **k: None)
    monkeypatch.setattr(compress.acting, 'spawn', lambda target, **k: SimpleNamespace(start=target))
    return compress.start_compress_job(SM([]), 'nightly', mode='daily', provider_key='auto', model='',
                                       target_tokens=2000, keep_last_turns=1, backup=False, tell_her=tell_her)


def test_her_own_compact_that_fails_leaves_her_a_line_and_the_persons_does_not(monkeypatch, notes):
    """It ran after her turn ended and only the person's bell knew: she went
    on believing the chat had been compacted."""
    def fails(*a, **k):
        raise RuntimeError('A summary was cut off: the model ran out of room. It was not kept.')
    assert _job(monkeypatch, fails, tell_her=True) == (True, '')
    line = notes.notes('nightly')
    assert len(line) == 1 and 'FAILED' in line[0] and '/compact-daily you started here' in line[0]
    assert 'left exactly as it was' in line[0] and 'the model ran out of room' in line[0]
    assert compress.get_job_status()['ok'] is False
    notes._notes.clear()
    _job(monkeypatch, fails, tell_her=False)                                                  # typed by the person: their bell says it
    assert notes.notes('nightly') == []


def test_nothing_new_and_a_good_run_leave_no_line(monkeypatch, notes):
    def nothing(*a, **k):
        raise compress.NothingToCompress('Nothing new to compact since the last run')
    _job(monkeypatch, nothing, tell_her=True)
    _job(monkeypatch, lambda *a, **k: {'messages_before': 9, 'messages_after': 4}, tell_her=True)
    assert notes.notes('nightly') == []


def test_only_her_own_command_asks_to_be_told():
    import inspect
    from core import commands
    assert "tell_her=by != 'user'" in inspect.getsource(commands._compact_daily)
