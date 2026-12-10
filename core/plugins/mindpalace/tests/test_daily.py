"""The Daily layer (tools/daily.py): a day's summary from /compact-daily kept
in the chat's memory scope. Package-path imports on purpose (never re-import a
plugin module in a test)."""
import json
import sqlite3
from datetime import date
from types import SimpleNamespace

import pytest

import core.chat.function_manager as fm
from core.chat.llm_providers import resolve
from plugins.mindpalace.tools import palace_tools as pt
from plugins.mindpalace.tools import daily, ledger, librarian, metadata as md

LOCAL, CLOUD = 'qwen-box', 'claude'
REAL_CLOCK_GAP = daily.clock_gap        # the fixture stills it; one test wants the real one
S = 'sapph'
TURN = {'provider': CLOUD, 'model': 'opus', 'chat': 'c'}


class _NoEmbedder:
    provider_id = 'fake'
    available = False

    def embed(self, texts, prefix='search_document'):
        return None


@pytest.fixture(autouse=True)
def palace(tmp_path, monkeypatch):
    monkeypatch.setattr(pt, '_db_path', tmp_path / 'mind.db', raising=False)
    monkeypatch.setattr(pt, '_db_initialized', False, raising=False)
    monkeypatch.setattr(pt, '_backfill_done', True, raising=False)
    monkeypatch.setattr(pt, '_name_seen', None, raising=False)
    monkeypatch.setattr(pt, '_get_embedder', lambda: _NoEmbedder(), raising=False)
    monkeypatch.setattr(pt, '_backfill_embeddings', lambda background=False: None)
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Purple')
    monkeypatch.setattr(pt, '_private_filter_on', lambda: True)
    monkeypatch.setattr(resolve, 'is_local', lambda key, conf=None: key == LOCAL)
    # The resolver names the model a chat really uses (its own, else the provider's default).
    resolved = []
    monkeypatch.setattr(resolve, 'resolve', lambda key, model='', **k: resolved.append(key) or SimpleNamespace(
        key=key, effective_model=model or f'{key}-default'))
    monkeypatch.setitem(fm.SCOPE_REGISTRY, 'memory',
                        {'var': None, 'default': 'default', 'setting': 'memory_scope'})
    monkeypatch.setattr(daily, 'enabled', lambda: True)
    monkeypatch.setattr(daily, '_stopping', False)
    monkeypatch.setattr(daily, '_today', lambda: date(2026, 11, 20))       # a Friday
    monkeypatch.setattr(daily, 'clock_gap', lambda: None)                   # whatever this box's two clocks say
    from core.chat import compress                                         # never the install's own prompt files
    monkeypatch.setattr(compress, '_user_zone', lambda: None)              # days on this machine's clock
    monkeypatch.setattr(compress, 'INSTRUCTIONS_PATH', tmp_path / 'compress_instructions.txt')
    monkeypatch.setattr(compress, 'DAILY_INSTRUCTIONS_PATH', tmp_path / 'compact_daily_instructions.txt')
    fm.tool_context.set(None)
    assert pt._ensure_db()
    yield SimpleNamespace(resolved=resolved)
    fm.tool_context.set(None)


def _pair(day, text, at=None, messages=12, persona='sapphire'):
    stamp = {'timestamp': f'{day}T22:00:00', 'compressed': True, 'compressed_day': day,
             'compressed_at': at or f'{day}T23:30:00.000001'}
    return [{'role': 'user', 'content': f'[Day summary: {day} ({messages} messages)]', **stamp},
            {'role': 'assistant', 'content': text, 'persona': persona, **stamp}]


class SM:
    """A session manager: one chat's settings and rows."""

    def __init__(self, rows, **settings):
        self.rows = rows
        self.settings = {'memory_scope': S, 'llm_primary': CLOUD, 'llm_model': 'opus', **settings}
        self.exports = 0
        self.data = {}
        self.unreadable = False             # the chat's plugin notes cannot be read just now

    def read_chat_settings(self, chat):
        return self.settings

    def plugin_data_get(self, plugin, chat, key, default=None, strict=False):
        if self.unreadable and strict:
            raise RuntimeError('database is locked')
        return default if self.unreadable else self.data.get((plugin, chat, key), default)

    def plugin_data_put(self, plugin, chat, key, value):
        self.data[(plugin, chat, key)] = json.loads(json.dumps(value))

    def export_chat(self, chat):
        self.exports += 1
        return {'messages': [dict(m) for m in self.rows]}

    def list_chat_files(self):
        return [{'name': 'main'}]


def _rows(where='1=1', params=()):
    with pt._get_connection() as conn:
        return conn.execute(
            'SELECT id, content, source, chunk_index, label, created, importance, meta, wr_private, '
            f"wr_model, wr_provider, scope FROM chunks WHERE layer = 'daily' AND {where} "
            'ORDER BY source, chunk_index', params).fetchall()


def _text(rows):
    return daily.join([(r[1], daily._sep(json.loads(r[7]), r[3])) for r in rows])


def _person(name='Ada', scope=S):
    with pt._get_connection() as conn:
        eid = pt.upsert_entity(conn.cursor(), name, scope)
        conn.commit()
    return eid


def _ask(name, **args):
    """Her tool call: a model turn on the scope S."""
    real, tok = pt._get_current_scope, fm.tool_context.set(args.pop('_turn', TURN))
    pt._get_current_scope = lambda: S
    try:
        return pt.execute(name, args, None)
    finally:
        pt._get_current_scope = real
        fm.tool_context.reset(tok)


LONG = ("We spent the morning on the pendant wake bug and found the timer was armed after sleep. "
        "Ada flashed the board twice before it held.\n\n"
        "In the afternoon we walked the email plugin with Bo. " + ("The reply rules were checked one by one. " * 14).strip()
        + "\n\nBy evening Ada said tomorrow we start the daily layer.")


# ─── Pieces ──────────────────────────────────────────────────────────────────

def test_split_keeps_the_cap_and_join_gives_the_text_back():
    pieces = daily.split(LONG, 512)
    assert len(pieces) > 3 and all(len(p) <= 512 for p, _ in pieces)
    assert daily.join(pieces) == LONG
    assert pieces[0][1] == '' and [sep for _, sep in pieces].count('\n\n') == 2


@pytest.mark.parametrize('text', [
    "Tabs\tinside a line.  Two spaces after a stop.   Three here.",
    "A list:\r\n  - indented item\r\n    - nested deeper\r\n\r\n\r\nAfter three blank lines.",
    "First.\n\n\n\nFour newlines above.\n\tTab-indented line.",
    "x" * 1300,                                         # no space anywhere: cut mid-word, nothing added
    "Before " + "y" * 700 + " after the long token. " + "z" * 600,
    "One sentence. " * 120,
])
def test_the_pieces_give_any_text_back_to_the_character(text):
    """mind.db holds the only copy of a day once it rolls off the chat: the
    stored pieces must be the summary, not a re-spaced version of it."""
    pieces = daily.split(text, 512)
    assert daily.join(pieces) == text.strip()
    assert all(0 < len(p) <= 512 for p, _ in pieces)
    assert all('\n' not in p for p, _ in pieces)        # a piece never crosses a line


def test_stored_pieces_give_the_day_back_and_old_rows_still_read():
    odd = "Plan:\n  - one\n  - two\n\n\nDone.  Really done."
    daily.record_chat('main', SM(_pair('2026-11-02', odd)))
    assert _text(_rows()) == odd
    assert daily._sep({'br': 2}, 3) == '\n\n' and daily._sep({}, 3) == ' ' and daily._sep({'sep': '\t'}, 0) == ''


def test_day_pairs_are_the_stamped_pairs_only():
    rows = (_pair('2026-11-01', 'first day', messages=1)
            + [{'role': 'user', 'content': 'hi', 'timestamp': '2026-11-02T10:00:00'},
               {'role': 'assistant', 'content': 'hello'}]
            + [{'role': 'user', 'content': '[Compressed history: ...]', 'compressed': True},
               {'role': 'assistant', 'content': 'a whole summary', 'compressed': True}]
            + _pair('2026-11-02', 'second day'))
    got = daily.day_pairs(rows)
    assert [(p['day'], p['text'], p['messages'], p['persona']) for p in got] == \
        [('2026-11-01', 'first day', 1, 'sapphire'), ('2026-11-02', 'second day', 12, 'sapphire')]
    assert daily.source_of(got[0]) == 'day:2026-11-01:2026-11-01T23:30:00.000001'
    assert daily.day_pairs(None) == [] and daily.day_pairs(_pair('not-a-day', 'x')) == []


# ─── Recording ───────────────────────────────────────────────────────────────

def test_a_day_is_recorded_as_ordered_pieces_dated_on_its_day():
    out = daily.record_chat('main', SM(_pair('2026-11-02', LONG)))
    assert out == {'days': ['2026-11-02'], 'scope': S, 'skipped': ''}
    rows = _rows()
    assert _text(rows) == LONG
    assert [r[3] for r in rows] == list(range(len(rows)))
    assert {r[2] for r in rows} == {'day:2026-11-02:2026-11-02T23:30:00.000001'}
    assert {r[4] for r in rows} == {'2026-11-02'} and {r[11] for r in rows} == {S}
    assert {r[5][:10] for r in rows} == {'2026-11-02'}                  # created = the day, not tonight
    assert {r[6] for r in rows} == {None}                               # unrated: the nightly decay leaves it
    m = json.loads(rows[0][7])
    assert (m['day'], m['chat'], m['persona'], m['messages'], m['part'], m['parts'], m['added_by']) == \
        ('2026-11-02', 'main', 'sapphire', 12, 0, len(rows), 'ai')
    assert m['md_v'] == md.MD_VERSION and 'when' not in m and 'noun_candidates' not in m
    assert (rows[0][9], rows[0][10], rows[0][8]) == ('opus', CLOUD, 0)


def test_a_day_is_stamped_with_no_guessed_dates():
    """The palace's date rules read a note written in the moment. On a
    retelling they guessed, and the guesses were stored on the day."""
    daily.record_chat('main', SM(_pair('2026-11-02', 'Ada said tomorrow at 4am we start, a month ago, on Jan 21 2027.')))
    m = json.loads(_rows()[0][7])
    assert not {'event_dates', 'event_date_src', 'recurring_dates', 'refers_to_time', 'when'} & set(m)
    assert m['md_v'] == md.MD_VERSION and m['stats']['words'] == 14


def test_one_ledger_line_for_the_run_and_none_for_a_run_that_adds_nothing():
    sm = SM(_pair('2026-11-01', 'day one') + _pair('2026-11-02', LONG))
    daily.record_chat('main', sm)
    assert daily.record_chat('main', sm)['days'] == []
    with pt._get_connection() as conn:
        lines = conn.execute("SELECT actor, action, summary FROM ledger WHERE layer = 'daily'").fetchall()
    assert lines == [('system', 'recorded', '2 days kept in daily memory: 2026-11-01 to 2026-11-02')]
    assert len({r[2] for r in _rows()}) == 2


def test_a_night_does_not_take_a_line_of_her_wake_ledger():
    """One 'recorded' line a night filled the 4-line tail she wakes to and
    pushed the person's own edits off it. The full ledger still shows it."""
    daily.record_chat('main', SM(_pair('2026-11-01', 'day one')))
    pt._ledger(S, 'user', 'edited', summary='the person changed a memory')
    with pt._get_connection() as conn:
        cur = conn.cursor()
        tail, full = ledger.tail_block(cur, S, depth=1), ledger.read_block(cur, S)
    assert 'the person changed a memory' in tail and 'kept in daily memory' not in tail
    assert 'kept in daily memory' in str(full)


def test_a_day_on_a_private_model_is_a_private_model_row():
    daily.record_chat('main', SM(_pair('2026-11-02', 'told Qwen about the house'), llm_primary=LOCAL,
                                 llm_model='qwen3'))
    row = _rows()[0]
    assert (row[8], row[9], row[10]) == (1, 'qwen3', LOCAL)
    fm.tool_context.set({'provider': CLOUD, 'model': 'opus', 'chat': 'c'})      # a cloud reader
    assert 'No days' in daily.recent_text(S) and 'No days' in daily.search_text('house', S)
    fm.tool_context.set({'provider': LOCAL, 'model': 'qwen3', 'chat': 'c'})
    assert 'told Qwen about the house' in daily.search_text('house', S)


def test_a_cloud_models_day_does_not_link_to_a_private_model_person():
    eid = _person('Ada')
    with pt._get_connection() as conn:
        conn.execute('UPDATE entities SET wr_private = 1 WHERE id = ?', (eid,))
        conn.commit()
    daily.record_chat('main', SM(_pair('2026-11-02', 'Ada came by.')))                      # cloud writer
    daily.record_chat('den', SM(_pair('2026-11-03', 'Ada came by again.'), llm_primary=LOCAL))
    with pt._get_connection() as conn:
        linked = conn.execute("SELECT c.label FROM edges g JOIN chunks c ON c.id = g.src_id "
                              "WHERE g.dst_id = ? AND g.kind = 'retells'", (eid,)).fetchall()
    assert linked == [('2026-11-03',)]


@pytest.mark.parametrize('settings,why', [
    ({'private_chat': True}, 'private chat'),
    ({'private_chat': 'true'}, 'private chat'),
    ({'memory_scope': 'none'}, 'memory scope none'),
    ({'memory_scope': 'global'}, 'memory scope none'),
    ({'mode': 'room'}, 'a room chat'),
])
def test_chats_that_write_nothing_are_never_read(settings, why, palace):
    sm = SM(_pair('2026-11-02', 'secret'), **settings)
    assert daily.record_chat('main', sm) == {'days': [], 'scope': None, 'skipped': why}
    assert sm.exports == 0 and _rows() == [] and palace.resolved == []


def test_unreadable_settings_and_a_missing_scope_registry_fail_closed(monkeypatch):
    sm = SM(_pair('2026-11-02', 'x'))
    sm.read_chat_settings = lambda chat: None                   # sealed or gone
    assert daily.record_chat('main', sm)['scope'] is None

    def boom(chat):
        raise OSError('db locked')
    sm.read_chat_settings = boom
    assert daily.record_chat('main', sm)['scope'] is None and sm.exports == 0
    monkeypatch.delitem(fm.SCOPE_REGISTRY, 'memory')
    assert daily.record_chat('main', SM(_pair('2026-11-02', 'x')))['skipped'] == 'no memory scope registered'
    assert _rows() == []


def test_a_model_is_resolved_only_for_a_chat_with_new_days(palace):
    """The start-up pass walks every chat: a provider built (and logged by
    name) for each one, to learn it had nothing new, was the wrong order."""
    daily.record_chat('empty', SM([{'role': 'user', 'content': 'hi'}, {'role': 'assistant', 'content': 'yo'}]))
    assert palace.resolved == []
    sm = SM(_pair('2026-11-02', 'x'))
    daily.record_chat('main', sm)
    assert palace.resolved == [CLOUD]
    daily.record_chat('main', sm)                               # nothing new: not resolved again
    assert palace.resolved == [CLOUD]


def test_a_chat_whose_model_cannot_be_said_records_nothing(monkeypatch):
    out = daily.record_chat('main', SM(_pair('2026-11-02', 'x'), llm_primary='none'))
    assert out == {'days': [], 'scope': None, 'skipped': "the chat's model could not be resolved"}

    def refused(*a, **k):
        raise resolve.ProviderRefused('nothing answers')
    monkeypatch.setattr(resolve, 'resolve', refused)
    out = daily.record_chat('other', SM(_pair('2026-11-03', 'y'), llm_primary='auto'))
    assert out['scope'] is None and 'could not be resolved' in out['skipped'] and _rows() == []


def test_an_empty_scope_setting_is_the_default_scope_and_auto_is_resolved(monkeypatch):
    monkeypatch.setattr(resolve, 'resolve', lambda *a, **k: SimpleNamespace(key=LOCAL, effective_model='qwen3'))
    daily.record_chat('main', SM(_pair('2026-11-02', 'x'), memory_scope='', llm_primary='auto', llm_model=''))
    row = _rows()[0]
    assert (row[11], row[10], row[9], row[8]) == ('default', LOCAL, 'qwen3', 1)


def test_a_chat_on_its_providers_default_model_is_stamped_with_that_models_name():
    daily.record_chat('main', SM(_pair('2026-11-02', 'x'), llm_model=''))
    assert (_rows()[0][9], _rows()[0][10]) == (f'{CLOUD}-default', CLOUD)


def test_switched_off_records_nothing(monkeypatch):
    monkeypatch.setattr(daily, 'enabled', lambda: False)
    sm = SM(_pair('2026-11-02', 'x'))
    assert daily.record_chat('main', sm)['skipped'] == 'switched off' and sm.exports == 0


def test_two_chats_one_scope_same_date_are_two_days_and_a_copied_pair_is_one():
    a = SM(_pair('2026-11-02', 'from the main chat', at='2026-11-02T23:30:00.1'))
    b = SM(_pair('2026-11-02', 'from the desk chat', at='2026-11-02T23:45:00.2'))
    daily.record_chat('main', a)
    daily.record_chat('desk', b)
    daily.record_chat('main-copy', a)                       # the same pair in another chat
    assert sorted(r[1] for r in _rows()) == ['from the desk chat', 'from the main chat']
    assert {json.loads(r[7])['chat'] for r in _rows()} == {'main', 'desk'}


def test_a_chat_that_changes_scope_does_not_copy_its_days_into_the_new_one():
    """Scout hunt 2026-11-20: the chat keeps its pairs for days; switched to
    another persona, the next compact recorded the old persona's days again
    in the new persona's memory."""
    sm = SM(_pair('2026-11-01', 'a day as Sapphire') + _pair('2026-11-02', 'another'))
    daily.record_chat('main', sm)
    sm.settings['memory_scope'] = 'lookout'
    sm.rows = sm.rows + _pair('2026-11-03', 'the first day after the switch')
    assert daily.record_chat('main', sm) == {'days': ['2026-11-03'], 'scope': 'lookout', 'skipped': ''}
    assert sorted((r[11], r[4]) for r in _rows()) == \
        [('lookout', '2026-11-03'), (S, '2026-11-01'), (S, '2026-11-02')]


def test_a_chat_made_private_while_its_days_are_written_leaves_nothing():
    """The check that let the chat be read is made again at the moment of
    writing (race + privacy scouts): vaulted in between = not committed."""
    sm = SM(_pair('2026-11-02', 'a day that became private'))
    real = sm.export_chat

    def export_then_vault(chat):
        out = real(chat)
        sm.settings['private_chat'] = True
        return out
    sm.export_chat = export_then_vault
    out = daily.record_chat('main', sm)
    assert out['days'] == [] and 'changed while' in out['skipped']
    with pt._get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM ledger WHERE layer = 'daily'").fetchone()[0] == 0


def test_a_palace_that_is_unloading_writes_nothing(monkeypatch):
    sm = SM(_pair('2026-11-02', 'x'))
    daily.stop()
    assert daily._stopping and daily.record_chat('main', sm)['skipped'] == 'switched off' and sm.exports == 0
    assert daily.sweep(['main'], sm) == {'days': 0, 'failed': 0}
    daily.start(boot=False)
    try:
        assert not daily._stopping and daily.record_chat('main', sm)['days'] == ['2026-11-02']
    finally:
        daily.stop()


def test_one_row_per_piece_of_a_day_is_the_databases_rule():
    daily.record_chat('main', SM(_pair('2026-11-02', 'a day')))
    row = _rows()[0]
    with pt._get_connection() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO chunks (layer, scope, content, created, updated, chunk_index, source) "
                     "VALUES ('daily', ?, 'a second copy', 't', 't', 0, ?)", (S, row[2]))
    with pt._get_connection() as conn:          # ordinary memories are not under it
        for _ in range(2):
            conn.execute("INSERT INTO chunks (layer, scope, content, created, updated, chunk_index, source) "
                         "VALUES ('events', ?, 'same', 't', 't', 0, 'note.md')", (S,))


def test_a_full_layer_keeps_the_days_that_fit_and_says_so_honestly(monkeypatch):
    told = []
    from core import notify
    monkeypatch.setattr(notify, 'notify', lambda title, **k: told.append((k.get('key'), title, k.get('body', ''))))
    monkeypatch.setattr(daily, 'ROW_CAP', 3)
    sm = SM(_pair('2026-11-01', 'one') + _pair('2026-11-02', 'two\n\nthree\n\nfour') + _pair('2026-11-03', 'five'))
    assert daily.record_chat('main', sm)['days'] == ['2026-11-01']          # stops at the day that does not fit
    full = next(x for x in told if x[0] == 'daily-full')
    assert S in full[1] and 'not being saved' in full[2] and 'pieces' not in full[1] + full[2]
    out = daily.record_chat('main', sm)
    assert out['days'] == [] and out['skipped'] == 'the daily layer of this scope is full'
    monkeypatch.setattr(daily, 'ROW_CAP', 10)
    assert daily.record_chat('main', sm)['days'] == ['2026-11-02', '2026-11-03']   # room made: they come in


def test_the_person_is_told_once_when_days_start_being_kept(monkeypatch):
    """Update day: summaries of whole conversations appear in shared memory.
    The first one says what, where, who can read it and where the switch is."""
    told = []
    from core import notify
    monkeypatch.setattr(notify, 'notify', lambda title, **k: told.append((k.get('key'), k.get('once'), title, k.get('body', ''))))
    daily.record_chat('main', SM(_pair('2026-11-02', 'a day')))
    key, once, title, body = told[0]
    assert (key, once) == ('daily-intro', True) and 'kept in memory' in title
    assert 'every chat on the same scope' in body and 'Mind > Daily' in body and "Keep each day's summary" in body
    assert daily.record_chat('main', SM(_pair('2026-11-02', 'a day')))['days'] == [] and len(told) == 1


def test_a_days_piece_index_that_cannot_be_made_is_said_once_and_nothing_of_hers_is_removed(caplog):
    """A database that already holds a day twice: the index fails. It is tried
    once per run, said loudly, and the doubled rows are left for a person."""
    with pt._get_connection() as conn:
        for _ in range(2):
            conn.execute("INSERT INTO chunks (layer, scope, content, created, updated, chunk_index, source) "
                         "VALUES ('daily', ?, 'doubled', 't', 't', 0, 'day:2026-11-01:x')", (S,))
        conn.commit()
    daily._index_tried.clear()
    with caplog.at_level('ERROR'):
        daily.record_chat('main', SM(_pair('2026-11-02', 'a day')))
        daily.record_chat('main', SM(_pair('2026-11-03', 'another')))
    assert sum('one-row-per-piece index could not be made' in r.message for r in caplog.records) == 1
    assert len(_rows("source = 'day:2026-11-01:x'")) == 2 and {r[4] for r in _rows()} >= {'2026-11-02', '2026-11-03'}


# ─── People, and the spider ──────────────────────────────────────────────────

def test_one_edge_per_person_per_day_of_the_days_own_kind():
    eid = _person('Ada')
    daily.record_chat('main', SM(_pair('2026-11-02', LONG) + _pair('2026-11-03', 'Ada came back early.')))
    with pt._get_connection() as conn:
        edges = conn.execute("SELECT src_id, kind FROM edges WHERE dst_type = 'entity' AND dst_id = ?",
                             (eid,)).fetchall()
        mentions = conn.execute('SELECT mentions FROM entities WHERE id = ?', (eid,)).fetchone()[0]
    assert len(edges) == 2 and {k for _, k in edges} == {'retells'}         # LONG names Ada three times
    first = {r[2]: r[0] for r in reversed(_rows())}                         # each day's first piece
    assert {e[0] for e in edges} == set(first.values())
    assert mentions == 0                                                    # a day is not a memory of her


def test_days_never_price_a_persons_memories_out_of_a_walk_or_land_in_one():
    """Three scouts, 2026-11-20: day pieces sat in the spider's frontier (newest
    every night, so they won every tie) and their edges counted toward hub
    damping, so ~30 days of being named hid a person's real memories."""
    from plugins.mindpalace.tools import spider
    eid = _person('Ada')
    msg, ok = pt._save_memory('Ada keeps bees behind the workshop', S)
    assert ok, msg
    days = []
    for d in range(1, 29):
        days += _pair(f'2026-10-{d:02d}', f'Ada and I talked about the hives on day {d}.')
    daily.record_chat('main', SM(days))
    with pt._get_connection() as conn:
        cur = conn.cursor()
        assert cur.execute("SELECT COUNT(*) FROM edges WHERE dst_id = ? AND kind = 'retells'", (eid,)).fetchone()[0] == 28
        chunks, ents, _ = spider.traverse(pt, cur, set(), {eid}, 2.0, S, None)
        layers = {cur.execute('SELECT layer FROM chunks WHERE id = ?', (c,)).fetchone()[0] for c in chunks}
        assert layers == {'events'}                             # her memory is reached; no day piece is
        # ...and a walk that STARTS from a day reaches the person it names.
        seed = _rows("label = '2026-10-05'")[0][0]
        _, ents, _ = spider.traverse(pt, cur, {seed}, set(), 2.0, S, None)
        assert eid in ents
    text, ok = _ask('search_memory', query='Ada', depth=1)
    block = text.split('From your days')[0]
    assert ok and 'keeps bees' in block and '[daily]' not in block


def test_the_metadata_backfill_leaves_days_alone():
    _person('Ada')
    daily.record_chat('main', SM(_pair('2026-11-02', LONG)))
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks SET meta = json_remove(meta, '$.md_v') WHERE layer = 'daily'")
        conn.commit()
    md.backfill()
    with pt._get_connection() as conn:
        assert conn.execute("SELECT kind, COUNT(*) FROM edges GROUP BY kind").fetchall() == [('retells', 1)]


# ─── She reads it and cannot write it ────────────────────────────────────────

def test_she_cannot_save_edit_or_delete_a_day():
    daily.record_chat('main', SM(_pair('2026-11-02', 'the pendant held')))
    cid = _rows()[0][0]
    for name, args in (('save_memory', {'content': 'my own day', 'layer': 'daily'}),
                       ('update_memory', {'memory_id': cid, 'content': 'rewritten'}),
                       ('delete_memory', {'memory_id': cid})):
        msg, ok = _ask(name, **args)
        assert not ok and 'daily layer' in msg, (name, msg)
    assert [r[1] for r in _rows()] == ['the pendant held']
    tools = {t['function']['name']: t['function']['parameters']['properties'] for t in pt.get_tools()}
    assert 'daily' not in tools['save_memory']['layer']['enum']
    assert 'daily' in tools['search_memory']['layer']['enum'] and 'day' in tools['search_memory']
    assert 'daily' in tools['get_recent_memories']['layer']['enum'] and 'day' in tools['get_recent_memories']


def test_the_apps_per_memory_buttons_never_act_on_one_piece_of_a_day():
    from plugins.mindpalace.routes import browse
    daily.record_chat('main', SM(_pair('2026-11-02', LONG)))
    cid = _rows()[1][0]
    for out in (browse.delete_chunk(cid=cid), browse.toggle_favorite(cid=cid, body={'favorite': True}),
                browse.set_private(cid=cid, body={'private': True})):
        assert isinstance(out, tuple) and out[1] == 400 and 'Mind > Daily' in out[0]['error']
    assert _text(_rows()) == LONG and {(r[6], r[8]) for r in _rows()} == {(None, 0)}


def test_the_date_maintenance_buttons_leave_days_alone():
    from plugins.mindpalace.routes import browse
    daily.record_chat('main', SM(_pair('2026-11-02', 'Ada said tomorrow we start, on a plan for next Friday.')))
    with pt._get_connection() as conn:      # a day recorded before 2026-11-21 carries stamped dates
        conn.execute("UPDATE chunks SET meta = json_set(meta, '$.event_dates', json_array('2026-11-03'), "
                     "'$.event_date_src', 'regex', '$.refers_to_time', json_array('tomorrow')) WHERE layer = 'daily'")
        conn.commit()
    before = _rows()[0][7]
    for action in ('redate_regex', 'wipe_dates'):
        out = browse.maintenance(body={'action': action, 'scope': S, 'confirm': S})
        assert not isinstance(out, tuple), out
    assert _rows()[0][7] == before and json.loads(before)['event_dates']


def test_the_librarian_never_selects_a_day():
    daily.record_chat('main', SM(_pair('2026-11-02', LONG)))
    pt._save_memory('an ordinary memory about the pendant', S)
    with pt._get_connection() as conn:
        cur = conn.cursor()
        for batch in (librarian.build_batch(cur, S, 'all', 50), librarian.build_temporal_batch(cur, S, 50),
                      librarian.build_link_batch(cur, S, 50), librarian.build_dedup_batch(cur, S, 50)):
            layers = {conn.execute('SELECT layer FROM chunks WHERE id = ?', (r[0],)).fetchone()[0] for r in batch}
            assert 'daily' not in layers


def test_days_stay_out_of_the_recents_feed_and_come_as_their_own_block_in_a_search():
    daily.record_chat('main', SM(_pair('2026-11-02', 'We fixed the pendant wake bug before lunch.')))
    pt._save_memory('The pendant wakes on a double tap', S)
    text, ok = _ask('get_recent_memories')
    assert ok and 'double tap' in text and 'wake bug' not in text
    text, ok = _ask('search_memory', query='pendant')
    assert ok and text.index('double tap') < text.index('From your days')
    head, block = text.split('From your days')
    assert 'wake bug' in block and 'wake bug' not in head and '[daily] Mon 2026-11-02' in block
    assert "get_recent_memories(layer='daily', day='2026-11-02')" in block      # a date she can pass straight back
    text, ok = _ask('search_memory', query='lunch')                     # only a day holds the word
    assert ok and 'but your days have matches' in text and 'before lunch' in text


def test_the_door_line_is_shown_only_where_the_door_exists():
    """The persona MCP door searches memory with no layer or day argument: it
    gets the days, not a line naming arguments it cannot pass."""
    daily.record_chat('main', SM(_pair('2026-11-02', 'We fixed the pendant wake bug before lunch.')))
    text, ok = pt._search_memory('pendant', S)                          # no turn: the MCP door, the console
    assert ok and 'From your days' in text and 'get_recent_memories(' not in text


def test_the_days_block_needs_the_words_or_the_meaning_not_a_loose_prefix():
    """Under an all-layer search the loose pass (any word, any prefix) matched
    nearly every day ever kept, and the block rode on every search she made."""
    daily.record_chat('main', SM(_pair('2026-11-02', 'We fixed the pendant wake bug before lunch.')))
    assert daily.search('pendant bug', S)[0]                            # every word there
    assert daily.search('pendant dinner', S) == ([], [])                # one word of two: not enough here
    assert daily.search('pend', S) == ([], [])
    assert 'wake bug' in daily.search_text('pendant dinner', S)         # asked for the days: the loose pass runs


def test_one_day_matched_reads_long_and_many_days_read_one_piece_each():
    filler = ' '.join(f"Step {i} of the walk was checked and written down with care." for i in range(160))
    days = _pair('2026-11-01', f"The zebra plan began. {filler}")
    for d in range(2, 8):
        days += _pair(f'2026-11-0{d}', f"The quokka came by again on day {d}. {filler}")
    daily.record_chat('main', SM(days))
    text = daily.search_text('zebra', S)
    assert text.startswith('Found 1 day:') and '[excerpt] The zebra plan began.' in text and text.count('[...]') == 1
    assert 3000 < len(text) <= daily.LAYER_CHARS + 400                  # one day took the whole share
    lines, _ = daily.search('quokka', S)
    assert len(lines) == daily.MIXED_DAYS and all('[excerpt] The quokka' in ln for ln in lines)
    assert sum(len(ln) for ln in lines) <= daily.MIXED_CHARS + 3 * 120


def test_a_match_brings_the_piece_after_it_before_a_far_match_or_another_day():
    """Live find 2026-11-20: the paragraph that matched was shown and the
    decision in the very next piece was cut, while an unrelated day took half
    the budget. The outcome follows the setup: it comes first."""
    pad = ' '.join(f"Filler sentence number {i} about nothing in particular at all." for i in range(7))
    setup = f"You asked whether the wombat price was too low and I said it was. {pad}"
    outcome = f"You decided the new figure is forty-five from January. {pad}"
    far = f"Later the wombat price came up once more in passing. {pad}"
    other = f"Filler day. {pad}\n\nSomeone mentioned the wombat price at the window. {pad}"
    middle = '\n\n'.join(f"Middle paragraph {i}. {pad}" for i in range(4))
    daily.record_chat('main', SM(_pair('2026-11-01', f"{setup}\n\n{outcome}\n\n{middle}\n\n{far}")
                                 + _pair('2026-11-02', other)))
    lines, _ = daily.search('wombat price', S)
    busy = next(ln for ln in lines if '2026-11-01' in ln)
    assert 'forty-five from January' in busy                     # the piece after the best match
    assert len(lines) == 2 and len(busy) > len(next(ln for ln in lines if '2026-11-02' in ln))


def test_a_short_day_comes_back_whole_and_a_day_with_a_piece_missing_does_not_say_so():
    daily.record_chat('main', SM(_pair('2026-11-02', 'A quiet day. We read.')))
    lines, _ = daily.search('quiet', S)
    assert lines == ["[daily] Mon 2026-11-02 (12 messages, chat 'main') [whole day] A quiet day. We read."]
    daily.record_chat('main', SM(_pair('2026-11-03', 'First line of three.\n\nSecond line.\n\nThird line.')))
    with pt._get_connection() as conn:
        conn.execute("DELETE FROM chunks WHERE layer = 'daily' AND content = 'Second line.'")
        conn.commit()
    text = daily.recent_text(S, span=daily.span_bounds(daily.parse_span('2026-11-03')[0]))
    assert 'First line of three. [...] Third line.' in text
    lines, _ = daily.search('line', S)
    assert '[excerpt]' in lines[0] and '[whole day]' not in lines[0]


def test_recents_of_the_layer_is_an_index_and_a_day_reads_whole():
    daily.record_chat('main', SM(_pair('2026-11-01', 'First day text.') + _pair('2026-11-02', LONG)))
    text, ok = _ask('get_recent_memories', layer='daily')
    assert ok and text.startswith('Newest 2 days:')
    assert text.index('2026-11-02') < text.index('2026-11-01')
    assert '[beginning] We spent the morning' in text and '[whole day] First day text.' in text
    assert 'reply rules were checked' not in text                       # the index, not the day
    text, ok = _ask('get_recent_memories', layer='daily', day='2026-11-02')
    assert ok and LONG in text and 'First day' not in text
    text, ok = _ask('get_recent_memories', layer='daily', day='2026-11-01..2026-11-02')
    assert text.index('First day text.') < text.index('We spent the morning')          # in order
    text, ok = _ask('get_recent_memories', layer='daily', day='2025-01-01')
    assert ok and text == 'No days recorded in that range.'
    text, ok = _ask('get_recent_memories', layer='daily', day='the day of the storm')
    assert not ok and 'day takes' in text


def test_a_date_always_reads_whole_and_a_long_span_reads_as_far_as_it_fits(monkeypatch):
    """Her AIX scout, 2026-11-21: once the total was over the budget nothing
    was shown whole, and the hint said to make the same call again. One long
    day (a /compact-daily 4K day) could never be read."""
    monkeypatch.setattr(daily, 'READ_CHARS', 100)
    daily.record_chat('main', SM(_pair('2026-11-01', LONG) + _pair('2026-11-02', LONG.replace('pendant', 'lantern'))
                                 + _pair('2026-11-03', 'short third day')))
    one = daily.recent_text(S, span=daily.span_bounds(daily.parse_span('2026-11-01')[0]))
    assert LONG in one and 'did not fit' not in one                       # one date: whole, however long
    text = daily.recent_text(S, span=daily.span_bounds(daily.parse_span('2026-11')[0]))
    assert LONG in text and 'lantern wake bug' not in text.split('did not fit')[0]      # the first day whole
    rest = text.split('did not fit:')[1]
    assert '2 more days in that range' in text and '[beginning]' in rest and '[whole day] short third day' in rest
    assert "search_memory(layer='daily', query=..., day=...)" in rest and 'narrow the day' not in text


def test_a_day_is_found_by_the_day_it_is_of_whatever_the_clock_did(monkeypatch):
    """This layer filters on label (the day a summary is OF), not created: a
    move of 12 time zones put old days under the neighbouring date."""
    daily.record_chat('main', SM(_pair('2026-11-02', 'a day')))
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks SET created = '2026-11-03T09:00:00+00:00' WHERE layer = 'daily'")
        conn.commit()
    assert 'a day' in _ask('get_recent_memories', layer='daily', day='2026-11-02')[0]
    assert _ask('get_recent_memories', layer='daily', day='2026-11-03')[0] == 'No days recorded in that range.'


def test_day_narrows_every_layer_and_points_at_the_days_when_only_they_hold_it():
    pt._save_memory('an old memory about the garage', S)
    pt._save_memory('a new memory about the garage', S)
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks SET created = '2026-10-01T16:00:00+00:00' WHERE content LIKE 'an old%'")
        conn.commit()
    text, ok = _ask('search_memory', query='garage', day='2026-10-01')
    assert ok and 'an old memory' in text and 'a new memory' not in text
    text, ok = _ask('get_recent_memories', day='2026-10')
    assert ok and 'an old memory' in text and 'a new memory' not in text
    text, ok = _ask('search_memory', query='garage', day='2020-01-01')
    assert ok and "for day '2020-01-01'" in text
    text, ok = _ask('search_memory', query='garage', day='soonish')
    assert not ok
    daily.record_chat('main', SM(_pair('2026-11-02', 'a day')))
    # No memory that day, but the day is kept. It was a line pointing at a
    # second call; one date now brings the day itself (2026-11-25).
    text, ok = _ask('get_recent_memories', day='2026-11-02')
    assert ok and text.startswith('[daily] Mon 2026-11-02') and 'a day' in text
    assert text.endswith("No memories stored for day '2026-11-02'.")
    assert "layer='daily'" not in _ask('get_recent_memories', day='2026-11-09')[0]
    # One memory saved that day used to come back alone, as if it were the day.
    pt._save_memory('one small note', S)
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks SET created = '2026-11-02T16:00:00+00:00' WHERE content = 'one small note'")
        conn.commit()
    text, ok = _ask('get_recent_memories', day='2026-11-02')
    assert ok and text.index('[daily] Mon 2026-11-02') < text.index('one small note')
    text, ok = _ask('get_recent_memories', day='2026-11')               # a span: the door line, as before
    assert ok and 'one small note' in text and "Your days hold that date too" in text
    text, ok = _ask('search_memory', query='garage', layer='knowledge', day='yesterday')
    assert ok and 'day was not applied' in text


@pytest.mark.parametrize('text,first,last', [
    ('2026-11-02', '2026-11-02', '2026-11-02'),
    ('2026-11-09..2026-11-02', '2026-11-02', '2026-11-09'),
    ('2026-11-02 to 2026-11-09', '2026-11-02', '2026-11-09'),
    ('2026-02', '2026-02-01', '2026-02-28'),
    ('Yesterday', '2026-11-19', '2026-11-19'),
    ('day before yesterday', '2026-11-18', '2026-11-18'),
    ('3 days ago', '2026-11-17', '2026-11-17'),
    ('last week', '2026-11-09', '2026-11-15'),
    ('this week', '2026-11-16', '2026-11-20'),
    ('last month', '2026-10-01', '2026-10-31'),
    ('last 3 days', '2026-11-17', '2026-11-20'),
    ('Monday', '2026-11-16', '2026-11-16'),             # asked on Friday the 20th: this week's
    ('last monday', '2026-11-16', '2026-11-16'),
    ('friday', '2026-11-13', '2026-11-13'),             # never today: the Friday before
    ('sat', '2026-11-14', '2026-11-14'),
    ('Nov 2', '2026-11-02', '2026-11-02'),
    ('november 2nd, 2025', '2025-11-02', '2025-11-02'),
    ('2 nov', '2026-11-02', '2026-11-02'),
    ('dec 25', '2025-12-25', '2025-12-25'),             # not come yet this year: the last one
    ('feb 29', '2024-02-29', '2024-02-29'),             # the last real one, years back
    # What she is SHOWN must be what she can pass back (her AIX scout, 2026-11-21):
    ('Mon 2026-11-16', '2026-11-16', '2026-11-16'),
    ('Monday, November 16, 2026', '2026-11-16', '2026-11-16'),      # the chat's own day marker
    ('mon nov 16 2026', '2026-11-16', '2026-11-16'),
    # ...and the phrasings an LLM writes:
    ('November', '2026-11-01', '2026-11-30'),
    ('nov', '2026-11-01', '2026-11-30'),
    ('december', '2025-12-01', '2025-12-31'),           # the last such month
    ('Nov 2026', '2026-11-01', '2026-11-30'),
    ('march', '2026-03-01', '2026-03-31'),
    ('2025', '2025-01-01', '2025-12-31'),
    ('last year', '2025-01-01', '2025-12-31'),
    ('past week', '2026-11-13', '2026-11-20'),
    ('a week ago', '2026-11-13', '2026-11-13'),
    ('2026-11-10\u20132026-11-14', '2026-11-10', '2026-11-14'),     # an en dash
    ('from 2026-11-10 to 2026-11-14', '2026-11-10', '2026-11-14'),
    ('between 2026-11-10 and 2026-11-14', '2026-11-10', '2026-11-14'),
    ('Yesterday.', '2026-11-19', '2026-11-19'),
])
def test_the_day_argument(text, first, last):
    span, err = daily.parse_span(text)
    assert err is None and span == (date.fromisoformat(first), date.fromisoformat(last))


@pytest.mark.parametrize('bad', [
    '2026-13-40', 'whenever', 'tomorrow', 'in 2 weeks', 'since monday', 'before 2026-11-10', 'nov 2-9',
    'week of nov 2', 'thanksgiving', 'the 18th', 'this weekend', 'feb 30', 'next friday', '3 weeks ago',
    'a few months ago', 'recently', '2099',
])
def test_a_day_it_cannot_read_is_an_error_never_a_guess(bad):
    """The first version handed anything else to a plan parser and shifted a
    future answer back a year: "Monday" searched a Sunday 51 weeks ago and
    answered "nothing that day", with no error for her to correct from."""
    span, err = daily.parse_span(bad)
    assert span is None and 'day takes' in err and 'Leave day out to search all time' in err


def test_no_day_argument_is_no_filter():
    assert daily.parse_span('') == (None, None) and daily.parse_span(None) == (None, None)


# ─── A deleted day stays deleted ─────────────────────────────────────────────

def test_a_deleted_day_is_not_brought_back_by_the_next_compact():
    sm = SM(_pair('2026-11-01', 'kept') + _pair('2026-11-02', 'Ada asked me to forget this'))
    _person('Ada')
    daily.record_chat('main', sm)
    gone = next(r[2] for r in _rows() if r[1].startswith('Ada'))
    with pt._get_connection() as conn:
        assert daily.forget(conn.cursor(), S, [gone]) == 1
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE src_type = 'chunk'").fetchone()[0] == 0
    assert daily.record_chat('main', sm)['days'] == []
    assert [r[1] for r in _rows()] == ['kept']
    # The scope itself deleted: it stays empty. Its chats still hold these
    # summaries, and used to record every one again at the next start, the
    # hand-deleted one too ("a new scope starts clean" cleared the marks).
    pt.delete_scope(S)
    assert daily.record_chat('main', sm)['days'] == [] and _rows() == []
    sm.rows += _pair('2026-11-03', 'a day written after the scope was deleted')
    assert daily.record_chat('main', sm)['days'] == ['2026-11-03']     # only a NEW day goes in


# ─── The listeners ───────────────────────────────────────────────────────────

def test_only_a_daily_compact_wakes_the_recorder(monkeypatch):
    ran = []

    class Now:
        def __init__(self, target, args, **k):
            self.go = lambda: target(*args)

        def start(self):
            self.go()
    monkeypatch.setattr(daily.threading, 'Thread', Now)
    monkeypatch.setattr(daily, '_run', ran.append)
    daily._on_compressed({'data': {'chat_name': 'main', 'report': {'mode': 'whole'}}})
    daily._on_compressed({'data': {'chat_name': '', 'report': {'mode': 'daily'}}})
    daily._on_compressed(None)
    assert ran == []
    daily._on_compressed({'data': {'chat_name': 'main', 'report': {'mode': 'daily'}}})
    assert ran == ['main']


def test_a_compact_records_its_own_chat_and_every_start_walks_them_all(monkeypatch):
    """A compact with nothing new publishes nothing, so the event alone never
    repaired a night that failed: every start of the palace takes all chats."""
    seen = []
    monkeypatch.setattr(daily, 'sweep', lambda chats=None, sm=None: seen.append(chats) or {'days': 0, 'failed': 0})
    daily._run('main')
    assert seen == [['main']]
    import time
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    monkeypatch.setattr(daily, '_session_manager', lambda: 'the session manager')
    monkeypatch.setattr('core.api_fastapi.get_system', lambda: object())   # the app is up (it no longer asks a chat store to find out: that is a person's)
    daily._boot()
    assert seen == [['main'], None]
    monkeypatch.setattr(daily, '_stopping', True)               # unloading before the app is up: nothing
    daily._boot()
    assert len(seen) == 2


def test_one_chat_failing_does_not_stop_the_sweep_and_a_silent_skip_is_told_too(monkeypatch):
    sm = SM(_pair('2026-11-02', 'x'))
    sm.list_chat_files = lambda: [{'name': 'broken'}, {'name': 'main'}]
    exports = sm.export_chat

    def export(chat):
        if chat == 'broken':
            raise RuntimeError('unreadable rows')
        return exports(chat)
    sm.export_chat = export
    told = []
    from core import notify
    monkeypatch.setattr(notify, 'notify', lambda title, **k: told.append((title, k.get('key'), k.get('body'))))
    assert daily.sweep(sm=sm) == {'days': 1, 'failed': 1}
    note = next(x for x in told if x[1] == 'daily-record')
    assert note[0] == 'Some day summaries were not saved to memory'
    assert 'at the next start' in note[2] and '[DAILY]' in note[2] and 'was compacted' not in note[2]
    # A chat whose model cannot be said records nothing; that used to be a
    # quiet skip, every start, until the day rolled off the chat for good.
    told.clear()
    lost = SM(_pair('2026-11-05', 'y'), llm_primary='none')
    assert daily.sweep(['lost'], lost) == {'days': 0, 'failed': 1} and told[0][1] == 'daily-record'
    told.clear()
    assert daily.sweep(['private'], SM(_pair('2026-11-06', 'z'), private_chat=True)) == {'days': 0, 'failed': 0}
    assert told == []                                           # a chat that is not meant to be recorded is not a failure


def test_the_listeners_are_registered_once():
    from core.event_bus import Events, get_event_bus
    bus = get_event_bus()
    daily.start(boot=False)
    daily.start(boot=False)
    assert bus._hooks.get(Events.CHAT_COMPRESSED, ()).count(daily._on_compressed) == 1
    daily.stop()
    assert daily._on_compressed not in bus._hooks.get(Events.CHAT_COMPRESSED, ())


# ─── A chat's name ───────────────────────────────────────────────────────────

def test_a_vaulted_chats_name_is_nowhere_in_its_days():
    from plugins.mindpalace.hooks import chat_vaulted
    daily.record_chat('secret-diary', SM(_pair('2026-11-02', 'an ordinary day')))
    chat_vaulted.chat_vaulted(SimpleNamespace(metadata={'name': 'secret-diary'}))
    with pt._get_connection() as conn:
        dump = json.dumps([list(map(str, r)) for r in conn.execute("SELECT * FROM chunks").fetchall()]
                          + [list(map(str, r)) for r in conn.execute("SELECT * FROM ledger").fetchall()])
    assert 'secret-diary' not in dump


def test_a_memory_keeps_the_name_of_the_chat_it_was_made_in():
    """Krem, 2026-11-21: the name of the chat at the time, never renamed after
    the fact, even if that chat is gone. Nothing listens for a rename."""
    from core.event_bus import get_event_bus
    daily.record_chat('lawyer-notes', SM(_pair('2026-11-02', 'an ordinary day')))
    daily.start(boot=False)
    try:
        mine = [f for f in get_event_bus()._hooks.get('chat_renamed', ()) if getattr(f, '__module__', '') == daily.__name__]
        assert mine == []
    finally:
        daily.stop()
    with pt._get_connection() as conn:
        names = {r[0] for r in conn.execute("SELECT json_extract(meta, '$.chat') FROM chunks")}
    assert names == {'lawyer-notes'} and "chat 'lawyer-notes'" in daily.recent_text(S)
    assert not hasattr(daily, '_renamed') and not hasattr(daily, '_on_renamed')


# ─── The app's side: whole days ──────────────────────────────────────────────

def test_a_day_links_by_the_name_as_written_capitals_included():
    """On the lab bench (2026-11-21) a card called Will linked to half of all
    days through the word "will", "May 9" aside, and "a friend's dad" linked
    the Dad card. A day's link needs the name with its own capitals."""
    from plugins.mindpalace.routes import daily_routes
    for name in ('Will', 'Rob', 'Dad', 'Bo', 'the angry tomato'):
        _person(name)
    daily.record_chat('main', SM(_pair(
        '2026-11-18', "He will come back and nobody will rob us. Ada's dad lent a scope. The angry tomato lives. "
                      'Bo paid half.')))
    daily.record_chat('main', SM(_pair('2026-11-19', 'Will the plumber fixed the valve. Dad asked about the radio.')))
    days = {d['day']: sorted(e['name'] for e in d['entities']) for d in daily_routes.list_days(query={'scope': S})['days']}
    assert days == {'2026-11-18': ['Bo', 'the angry tomato'], '2026-11-19': ['Dad', 'Will']}
    assert daily.named('rob Rob ROB, robbed', ['Rob']) == ['Rob'] and daily.named('nothing here', ['Rob', '']) == []
    assert daily.named('Mira Okafor and Mira', ['Mira', 'Mira Okafor']) == ['Mira Okafor', 'Mira']


def test_a_first_name_links_when_only_one_person_has_it_and_a_month_is_a_month():
    """Krem, 2026-11-21: "Tomas" is Tomas Reyes when he is the only Tomas with
    a card; with two Miras, "Mira" alone is neither. A card called May is not
    linked by "May 9" or "in May"."""
    from plugins.mindpalace.routes import daily_routes
    with pt._get_connection() as conn:
        cur = conn.cursor()
        for name, kind in (('Tomas Reyes', 'person'), ('Mira Okafor', 'person'), ('Mira Castellanos', 'person'),
                           ('Harbor Street workshop', 'place'), ('Nell Quay', None), ('May', 'person'),
                           ('Rob', 'person'), ('Rob Hale', 'person')):
            pt.upsert_entity(cur, name, S, kind=kind)
        conn.commit()
    daily.record_chat('main', SM(
        _pair('2026-11-17', 'Tomas paid half. Mira laughed. Harbor was busy and Nell came by. Rob wants the app.')
        + _pair('2026-11-18', 'The trip is May 9 and flights are booked in May. We leave in early May 2027.')
        + _pair('2026-11-19', 'May brought soup. Mira Castellanos does the accounts. Watering the plants for May.')))
    days = {d['day']: sorted(e['name'] for e in d['entities']) for d in daily_routes.list_days(query={'scope': S})['days']}
    assert days == {'2026-11-17': ['Rob', 'Tomas Reyes'],          # "Rob" is the card Rob, not Rob Hale's first name
                    '2026-11-18': [],
                    '2026-11-19': ['May', 'Mira Castellanos']}
    assert daily.named('In May, May said the May 21st party is off; mid-May works', ['May']) == ['May']
    assert daily.named('May 9. By May we know. May, 2027.', ['May']) == []


# ─── The third hunt (2026-11-21, six scouts) ──────────────────────────────────

def _card(name, kind='person', private=False, nicknames=None, scope=S):
    with pt._get_connection() as conn:
        eid = pt.upsert_entity(conn.cursor(), name, scope, kind=kind)
        if private:
            conn.execute('UPDATE entities SET wr_private = 1 WHERE id = ?', (eid,))
        if nicknames:
            conn.execute('UPDATE entities SET meta = ? WHERE id = ?',
                         (json.dumps({'fields': {'nicknames': nicknames}}), eid))
        conn.commit()
    return eid


def _linked(scope=S):
    from plugins.mindpalace.routes import daily_routes
    return {d['day']: sorted(e['name'] for e in d['entities'])
            for d in daily_routes.list_days(query={'scope': scope})['days']}


def test_a_first_word_is_a_first_name_only_when_it_looks_like_one():
    """ "The Rock" gave the alias "The" and linked nearly every day; "Aunt Mary"
    linked on "Aunt Linda", "Dr Farrow" on "Dr Patel". And the count runs over
    every card: with two Miras, one of them a private-model card, a cloud
    day's "Mira" still links to neither."""
    for name in ('The Rock', 'Aunt Mary', 'Dr Farrow', 'Jean-Luc Picard', 'Mira Reyes', 'ada Lovelace', 'Ada Byron'):
        _card(name)
    _card('Mira Chen', private=True)
    _card('Person Kind', kind='Person')                      # a kind from an import file, not lowercased
    daily.record_chat('main', SM(_pair(
        '2026-11-18', 'The sun rose. Aunt Linda came over and Dr Patel called. Jean-Luc made tea. Mira laughed. '
                      'Ada wrote. Person said hello.')))
    assert _linked() == {'2026-11-18': ['Jean-Luc Picard', 'Person Kind']}


def test_a_lowercase_nickname_is_a_name_only_with_its_capital_and_short_months_are_months():
    _card('Robert Hale', nicknames='dad, will')
    _card('Jan Novak', nicknames='Jan')
    _card('Jun', kind=None)
    _card('iPad', kind='thing')
    daily.record_chat('main', SM(
        _pair('2026-11-18', "Ada's dad lent a scope and he will return it. We meet Jan 21 2027 and on Jun. 3. The iPad died.")
        + _pair('2026-11-19', 'Dad called. Jan brought tea, and Jun came too.')))
    assert _linked() == {'2026-11-18': ['iPad'], '2026-11-19': ['Jan Novak', 'Jun', 'Robert Hale']}


def test_an_export_carries_a_days_links_and_an_import_makes_exactly_those():
    """The export left a day's links out and the import matched the text again:
    a link the person had taken off came back, and one made by hand was lost."""
    from plugins.mindpalace.routes import daily_routes, transfer
    dad = _card('Dad')
    _card('Bo')
    _card('Workshop', kind='place')
    daily.record_chat('main', SM(_pair('2026-11-19', 'Dad called about the boat. Bo paid half.')))
    src = daily_routes.list_days(query={'scope': S})['days'][0]['source']
    send = lambda **b: daily_routes.tag_day(body={'scope': S, 'source': src, **b})
    assert send(action='unlink', entity=dad) == {'success': True}
    assert send(action='link', name='Workshop') == {'success': True}          # a name the text never says
    data = transfer.export_data(query={'scope': S, 'layer': 'daily'})
    assert sorted(n for c in data['chunks'] for n in c['retells']) == ['Bo', 'Workshop']
    for name in ('Dad', 'Bo', 'Workshop'):
        _card(name, scope='elsewhere')
    assert transfer.import_data(body={'scope': 'elsewhere', 'expect_layer': 'daily', 'data': data})['imported']
    assert _linked('elsewhere') == {'2026-11-19': ['Bo', 'Workshop']}

    old = {**data, 'chunks': [{k: v for k, v in c.items() if k != 'retells'} for c in data['chunks']]}
    for name in ('Dad', 'Bo'):
        _card(name, scope='older')
    assert transfer.import_data(body={'scope': 'older', 'expect_layer': 'daily', 'data': old})['imported']
    assert _linked('older') == {'2026-11-19': ['Bo', 'Dad']}                  # a file from before: by the text


def test_an_imported_cloud_day_does_not_link_a_private_model_card_and_a_partial_day_is_not_whole():
    from plugins.mindpalace.routes import transfer
    daily.record_chat('main', SM(_pair('2026-11-01', 'A quiet day.') + _pair('2026-11-02', LONG)))
    data = transfer.export_data(query={'scope': S, 'layer': 'daily'})
    _card('Ada', private=True, scope='elsewhere')
    _card('Bo', scope='elsewhere')
    long_day = [c for c in data['chunks'] if c['label'] == '2026-11-02']
    file = {**data, 'chunks': [{k: v for k, v in c.items() if k != 'retells'} for c in long_day[:-1]]
            + [{'content': 'a week date', 'source': 'day:2026-W47-1:x', 'label': {'not': 'text'}}]}
    out = transfer.import_data(body={'scope': 'elsewhere', 'expect_layer': 'daily', 'data': file})
    assert out['imported'] == len(long_day) - 1 and out['skipped'] == 1
    assert _linked('elsewhere') == {'2026-11-02': ['Bo']}
    metas = [json.loads(r[7]) for r in _rows("scope = 'elsewhere'")]
    assert {m['parts'] for m in metas} == {len(long_day)} and len(metas) == len(long_day) - 1


def test_a_hand_link_of_a_private_model_card_stays_out_of_what_a_cloud_model_reads():
    """The ledger line carried the day's mark only: linking or unlinking a
    private-model card on a public day put its name in every cloud wake."""
    from plugins.mindpalace.routes import daily_routes
    doc = _card('Anand', private=True)
    _card('Robert Hale', nicknames='Pops')
    daily.record_chat('main', SM(_pair('2026-11-19', 'A plain day with one date, Dec 3.')))
    src = daily_routes.list_days(query={'scope': S})['days'][0]['source']
    send = lambda **b: daily_routes.tag_day(body={'scope': S, 'source': src, **b})
    assert send(action='link', name='anand') == {'success': True}
    assert send(action='unlink', entity=doc) == {'success': True}
    assert send(action='link', name='Pops') == {'success': True}              # by a nickname
    assert send(action='link', name='Nobody')[1] == 404
    assert send(action='hide_date', date='2026-12-03') == {'success': True}
    assert send(action='show_dates') == {'success': True}
    with pt._get_connection() as conn:
        lines = conn.execute("SELECT summary, wr_private FROM ledger WHERE layer = 'daily' AND actor = 'user' "
                             "ORDER BY id").fetchall()
    assert [(('Anand' in s), p) for s, p in lines] == [(True, 1), (True, 1), (False, 0)]     # no line for the dates
    assert 'Robert Hale' in lines[2][0] and _linked() == {'2026-11-19': ['Robert Hale']}


def test_a_days_dates_are_whole_dates_and_only_shown_ones_can_be_taken_off():
    from plugins.mindpalace.routes import daily_routes
    many = ' '.join(f'On Jan {n} 2027 something.' for n in range(1, 16))
    daily.record_chat('main', SM(_pair('2026-11-19', f'Deployed 2026-11-19 14:30. Review on 2026-11-25T10:00. {many}')))
    day = lambda: daily_routes.list_days(query={'scope': S})['days'][0]
    d = day()
    assert d['dates'][0] == '2026-11-25' and len(d['dates']) == 12 and all(len(w) == 10 for w in d['dates'])
    send = lambda **b: daily_routes.tag_day(body={'scope': S, 'source': d['source'], **b})
    assert send(action='hide_date', date='2026-11-25') == {'success': True}
    for bad in ('2026-13-45', '2031-01-01', '2026-11-19', '2026-11-25T10:00', ''):
        assert send(action='hide_date', date=bad)[1] == 400
    for n in (1, 2, 3):
        assert send(action='hide_date', date=f'2027-01-0{n}') == {'success': True}
    d = day()
    assert len(d['dates']) == 12 and d['dates'][0] == '2027-01-04' and len(d['dates_off']) == 4   # hidden ones free their places
    before = json.loads(_rows()[0][7])
    assert before['dates_off'] == d['dates_off'] and before['chat'] == 'main'
    assert send(action='show_dates') == {'success': True} and 'dates_off' not in json.loads(_rows()[0][7])


def test_a_missing_day_in_a_recent_range_may_simply_not_be_summarized_yet():
    daily.record_chat('main', SM(_pair('2026-11-02', 'An ordinary day.')))
    recent = (date.today().replace(day=1)).isoformat() if date.today().day > 8 else None
    text, ok = _ask('get_recent_memories', layer='daily', day='3 days ago')
    assert ok and 'No days recorded in that range.' in text and 'not summarized yet is still in its chat' in text
    text, ok = _ask('get_recent_memories', layer='daily', day='2025-01-01')
    assert text == 'No days recorded in that range.'
    text, ok = _ask('get_recent_memories', layer='daily')
    assert '"I" is you and "you" is the person you were talking with' in text


def test_an_unset_time_zone_on_a_box_off_utc_is_said_and_her_date_words_follow_the_compacts_day(monkeypatch):
    """With a time zone set, days and her tasks both follow it. Left at the
    "UTC" default on a computer whose clock is elsewhere, tasks run on UTC and
    days are cut on the computer's clock: nobody could tell from the app
    (Krem, 2026-11-21). The Daily tab's route and one notice say it."""
    from datetime import datetime, timedelta, timezone
    from core import notify
    from core.chat import compress
    from plugins.mindpalace.routes import daily_routes
    monkeypatch.setattr(daily, 'clock_gap', REAL_CLOCK_GAP)
    monkeypatch.setattr(daily, '_system_clock', lambda: (timedelta(hours=-5), 'EST'))
    monkeypatch.setattr(compress, '_user_zone', lambda: timezone(timedelta(hours=9)))     # a zone is set: no gap
    assert daily.clock_gap() is None and daily_routes.list_days(query={'scope': S})['clock'] is None
    monkeypatch.setattr(compress, '_user_zone', lambda: None)                             # not set
    monkeypatch.setattr(daily, '_system_clock', lambda: (timedelta(0), 'UTC'))
    assert daily.clock_gap() is None                                                      # the box is on UTC too
    monkeypatch.setattr(daily, '_system_clock', lambda: (timedelta(hours=-5), 'EST'))
    gap = daily.clock_gap()
    assert gap == {'system': 'EST', 'system_clock': 'UTC-05:00', 'hours': 5}
    shown = daily_routes.list_days(query={'scope': S})['clock']
    assert 'not set' in shown['words'] and 'EST (UTC-05:00)' in shown['words'] and 'profile' in shown['words']
    told = []
    monkeypatch.setattr(notify, 'notify', lambda title, **k: told.append((title, k)))
    daily.record_chat('main', SM(_pair('2026-11-02', 'An ordinary day.')))
    clock = [k for title, k in told if 'time zone' in title]
    assert len(clock) == 1 and clock[0]['once'] and clock[0]['key'] == 'daily-clock:unset:UTC-05:00'

    monkeypatch.setattr('config.DAY_START_HOUR', 4, raising=False)
    assert daily.compact_today(datetime(2026, 11, 21, 1, 30)) == date(2026, 11, 20)       # 1 am is still yesterday's day
    assert daily.compact_today(datetime(2026, 11, 21, 4, 0)) == date(2026, 11, 21)
    monkeypatch.setattr(compress, '_user_zone', lambda: timezone(datetime.now().astimezone().utcoffset() + timedelta(hours=6)))
    assert daily.compact_today(datetime(2026, 11, 21, 23, 30)) == date(2026, 11, 22)      # and it follows a set zone


def test_the_person_corrects_a_days_links_and_dates_by_hand():
    """A real day (2026-11-21) linked "a friend's dad" to the Dad card and had no
    card yet for a man it named eight times. The person unlinks, links and
    takes a date off the card; the day's text is never touched, and an
    entity's card lists the days that retell it."""
    from plugins.mindpalace.routes import daily_routes, browse
    dad, bo = _person('Dad'), None
    text = "Dad called about the boat. Bo owes for the software since Aug 18. We meet Jan 21 2027."
    daily.record_chat('main', SM(_pair('2026-11-19', text)))
    day = lambda: daily_routes.list_days(query={'scope': S})['days'][0]
    d = day()
    src, before = d['source'], [r[1] for r in _rows()]
    assert [e['name'] for e in d['entities']] == ['Dad'] and d['dates'] == ['2026-08-18', '2027-01-21']
    send = lambda **b: daily_routes.tag_day(body={'scope': S, 'source': src, **b})

    assert send(action='unlink', entity=dad) == {'success': True}
    assert day()['entities'] == [] and send(action='unlink', entity=dad)[1] == 404
    assert send(action='link', name='Bo')[1] == 404                     # no card: nothing is created here
    bo = _person('Bo')
    assert send(action='link', name='bo') == {'success': True} and send(action='link', name='Bo')[1] == 400
    assert [e['name'] for e in day()['entities']] == ['Bo']
    with pt._get_connection() as conn:
        assert conn.execute("SELECT kind FROM edges WHERE dst_id = ?", (bo,)).fetchall() == [('retells',)]
    detail = browse.entity_detail(eid=bo)
    assert detail['days'] == [{'day': '2026-11-19', 'source': src, 'scope': S}] and detail['mentioned_in'] == []
    assert browse.entity_detail(eid=dad)['days'] == []

    assert send(action='hide_date', date='Aug 18')[1] == 400
    assert send(action='hide_date', date='2026-08-18') == {'success': True}
    d = day()
    assert d['dates'] == ['2027-01-21'] and d['dates_off'] == ['2026-08-18']
    assert send(action='show_dates') == {'success': True} and day()['dates'] == ['2026-08-18', '2027-01-21']
    assert [r[1] for r in _rows()] == before and day()['text'] == text      # the text is as she wrote it
    assert send(action='rewrite')[1] == 400
    assert daily_routes.tag_day(body={'scope': S, 'source': 'day:2020-01-01:x', 'action': 'show_dates'})[1] == 404
    with pt._get_connection() as conn:
        said = [r[0] for r in conn.execute("SELECT summary FROM ledger WHERE layer = 'daily' AND actor = 'user'")]
    assert any('unlinked "Dad" from the day 2026-11-19' in x for x in said) and any('linked "Bo"' in x for x in said)


def test_a_day_card_shows_only_the_dates_the_text_names_outright():
    """A real day (2026-11-21) showed 15 dates: three clock times, a weekday
    resolved forward, "over a month ago" as a day. Old rows keep their
    stamps; the card reads the text."""
    from plugins.mindpalace.routes import daily_routes
    daily.record_chat('main', SM(_pair(
        '2026-11-19', "At 4am the task ran. Wednesday's announcement ships Jan 21 2027. Ada decided over a month ago. "
                      'The sun set around 5:30 and it was not July. Bo was adopted Aug 18. Today, 2026-11-19, was quiet.')))
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks SET meta = json_set(meta, '$.event_dates', json_array('2026-11-25', "
                     "'2026-11-19T04:00')) WHERE layer = 'daily'")
        conn.commit()
    assert daily_routes.list_days(query={'scope': S})['days'][0]['dates'] == ['2026-08-18', '2027-01-21']


def test_the_app_lists_whole_days_with_what_is_known_about_them():
    from plugins.mindpalace.routes import daily_routes, browse
    _person('Ada')
    daily.record_chat('main', SM(_pair('2026-11-01', 'A quiet day.') + _pair('2026-11-02', LONG)))
    out = daily_routes.list_days(query={'scope': S})
    assert out['total'] == 2 and [d['day'] for d in out['days']] == ['2026-11-02', '2026-11-01']
    d = out['days'][0]
    assert d['text'] == LONG and d['parts'] > 3 and [e['name'] for e in d['entities']] == ['Ada'] and d['dates'] == []
    assert (d['chat'], d['persona'], d['messages'], d['private']) == ('main', 'sapphire', 12, False)
    assert d['writer'] == {'model': 'opus', 'provider': CLOUD, 'origin': 'Sapphire-Purple'}
    assert [x['day'] for x in daily_routes.list_days(query={'scope': S, 'q': 'quiet'})['days']] == ['2026-11-01']
    assert daily_routes.list_days(query={'scope': S, 'q': '2026-11-02'})['total'] == 1
    assert daily_routes.list_days(query={'scope': S, 'q': '100%'})['total'] == 0       # a typed % is a %
    assert daily_routes.list_days(query={'scope': 'other'}) == {'days': [], 'total': 0, 'limit': 20, 'offset': 0, 'clock': None}
    layers = browse.list_layers()['layers']
    assert layers[0]['key'] == 'daily' and layers[0]['view'] == 'daily'


def test_the_app_pages_through_every_day_however_many():
    """Scouts, 2026-11-20: the tab asked for a growing limit from offset 0 and
    the route capped it at 100, so day 101 could not be reached."""
    from plugins.mindpalace.routes import daily_routes
    days = []
    for n in range(130):
        d = date(2026, 1, 1).toordinal() + n
        days += _pair(date.fromordinal(d).isoformat(), f'day number {n}')
    daily.record_chat('main', SM(days))
    seen, offset = [], 0
    while True:
        page = daily_routes.list_days(query={'scope': S, 'limit': 20, 'offset': offset})
        assert page['total'] == 130
        if not page['days']:
            break
        seen += [d['day'] for d in page['days']]
        offset += 20
    assert len(seen) == len(set(seen)) == 130 and seen == sorted(seen, reverse=True)


def test_the_app_marks_and_deletes_a_whole_day():
    from plugins.mindpalace.routes import daily_routes
    sm = SM(_pair('2026-11-02', LONG))
    daily.record_chat('main', sm)
    src = _rows()[0][2]
    assert daily_routes.set_day_private(body={'scope': S, 'source': src, 'private': True})['private'] is True
    assert {r[8] for r in _rows()} == {1}
    fm.tool_context.set(TURN)
    assert daily.search('pendant', S) == ([], [])                           # a cloud reader is not given it
    fm.tool_context.set(None)
    assert daily_routes.list_days(query={'scope': S})['days'][0]['private'] is True      # the app shows it
    daily_routes.set_day_private(body={'scope': S, 'source': src, 'private': False})
    assert {r[8] for r in _rows()} == {0}
    assert daily_routes.set_day_private(body={'scope': S, 'source': src, 'private': 'yes'})[1] == 400
    assert daily_routes.delete_day(query={'scope': S, 'source': 'day:nope'})[1] == 404
    assert daily_routes.delete_day(query={'scope': S, 'source': 'chunk-7'})[1] == 400
    assert daily_routes.delete_day(query={'scope': S, 'source': src})['deleted'] == len(daily.split(LONG))
    assert _rows() == [] and daily.record_chat('main', sm)['days'] == []      # and it stays deleted
    with pt._get_connection() as conn:
        acts = [r[0] for r in conn.execute("SELECT action FROM ledger WHERE layer = 'daily' ORDER BY id")]
    assert acts == ['recorded', 'private-model', 'released', 'deleted']


def test_what_the_person_deletes_stays_deleted_by_any_button():
    """Two scouts, 2026-11-21: deleting one day was permanent, while "Clear ONE
    tab" and "Delete ALL memories in scope" reset the marks, so every day a
    chat still held came back at the next start, the hand-deleted ones too."""
    from plugins.mindpalace.routes import daily_routes, browse
    sm = SM(_pair('2026-11-01', 'deleted by hand') + _pair('2026-11-02', 'cleared with the tab'))
    daily.record_chat('main', sm)
    daily_routes.delete_day(query={'scope': S, 'source': next(r[2] for r in _rows() if r[4] == '2026-11-01')})
    out = browse.maintenance(body={'action': 'clear_layer', 'scope': S, 'layer': 'daily', 'confirm': S})
    assert not isinstance(out, tuple), out
    assert _rows() == [] and daily.record_chat('main', sm)['days'] == []
    sm.rows = sm.rows + _pair('2026-11-03', 'a new day after the clear')            # new days are still kept
    assert daily.record_chat('main', sm)['days'] == ['2026-11-03']
    out = browse.maintenance(body={'action': 'wipe_scope', 'scope': S, 'confirm': S})
    assert not isinstance(out, tuple) and _rows() == []
    assert daily.record_chat('main', sm)['days'] == []
    pt.delete_scope(S)                                          # the scope itself gone: still none of them comes back
    assert daily.record_chat('main', sm)['days'] == []


def test_days_travel_in_a_file_whole_or_not_at_all():
    """Scouts, 2026-11-20: row-by-row import dedupes on content+created, and a
    day's pieces share `created`: two identical lines lost one, a deleted day
    came back, and a day already here arrived a second time interleaved."""
    from plugins.mindpalace.routes import transfer, daily_routes
    _person('Ada')
    twice = "Ada called.\n\nNothing else.\n\nAda called.\n\nNothing else."        # identical pieces, one day
    daily.record_chat('main', SM(_pair('2026-11-01', twice) + _pair('2026-11-02', LONG)
                                 + _pair('2026-11-03', 'a day that gets deleted')))
    data = transfer.export_data(query={'scope': S, 'layer': 'daily'})
    assert data['counts']['chunks'] == len(_rows())
    gone = next(r[2] for r in _rows() if r[4] == '2026-11-03')
    daily_routes.delete_day(query={'scope': S, 'source': gone})

    again = transfer.import_data(body={'scope': S, 'expect_layer': 'daily', 'data': data})
    assert again['imported'] == 0                           # held days are skipped whole, the deleted one stays deleted
    assert {r[4] for r in _rows()} == {'2026-11-01', '2026-11-02'}

    _person('Ada', 'elsewhere')
    out = transfer.import_data(body={'scope': 'elsewhere', 'expect_layer': 'daily', 'data': data})
    assert out['success'] and out['imported'] == data['counts']['chunks']
    there = {d['day']: d for d in daily_routes.list_days(query={'scope': 'elsewhere'})['days']}
    assert there['2026-11-01']['text'] == twice and there['2026-11-02']['text'] == LONG
    assert [[e['name'] for e in there[k]['entities']] for k in ('2026-11-01', '2026-11-02')] == [['Ada'], ['Ada']]
    with pt._get_connection() as conn:
        kinds = conn.execute("SELECT g.kind, COUNT(*) FROM edges g JOIN chunks c ON c.id = g.src_id "
                             "WHERE c.scope = 'elsewhere' GROUP BY g.kind").fetchall()
    assert kinds == [('retells', 2)]                        # one per person per day that names her, as when recorded
    assert transfer.import_data(body={'scope': 'elsewhere', 'expect_layer': 'daily', 'data': data})['imported'] == 0
    loose = {**data, 'chunks': [{'content': 'a row with no day', 'created': '2026-11-09T12:00:00+00:00'}]}
    assert transfer.import_data(body={'scope': 'elsewhere', 'expect_layer': 'daily', 'data': loose})['imported'] == 0


# ─── The whole road: a real compact, the real bus, the real listener ─────────

def _real_chat(tmp_path, rows, **settings):
    from unittest.mock import patch
    defaults = {'prompt': 'default'}
    with patch('core.chat.history.get_system_defaults', side_effect=lambda: dict(defaults)), \
            patch('core.chat.history.get_user_defaults', side_effect=lambda: dict(defaults)):
        from core.chat.history import ChatSessionManager
        mgr = ChatSessionManager(history_dir=str(tmp_path / 'history'))
        mgr.create_chat('diary', {'memory_scope': S, 'llm_primary': CLOUD, 'llm_model': 'opus', **settings})
        mgr.append_messages_to_chat('diary', rows)
    return mgr


def test_a_real_daily_compact_lands_its_days_in_memory(tmp_path, monkeypatch):
    import time
    from datetime import datetime, timedelta
    from unittest.mock import patch
    from core.chat import compress

    prompts = []

    class Mock:
        def chat_completion(self, msgs, generation_params=None):
            prompts.append(msgs[0]['content'])
            return SimpleNamespace(content='We fixed the pendant. Ada was glad.')

    rows = []
    for back in (3, 2):
        ts = (datetime.now() - timedelta(days=back)).replace(hour=14).isoformat()
        rows += [{'role': 'user', 'content': 'check the mail', 'timestamp': ts, 'origin': 'task:Morning mail'},
                 {'role': 'assistant', 'content': 'nothing new', 'timestamp': ts},
                 {'role': 'user', 'content': 'the pendant still will not wake ' * 60, 'timestamp': ts},
                 {'role': 'assistant', 'content': 'found it: the timer ' * 60, 'timestamp': ts}]
    now = datetime.now().isoformat()
    rows += [{'role': 'user', 'content': 'good morning', 'timestamp': now},
             {'role': 'assistant', 'content': 'morning', 'timestamp': now}]
    mgr = _real_chat(tmp_path, rows, persona='sapphire')
    defaults = {'prompt': 'default'}
    with patch('core.chat.history.get_system_defaults', side_effect=lambda: dict(defaults)), \
            patch('core.chat.history.get_user_defaults', side_effect=lambda: dict(defaults)):
        monkeypatch.setattr(compress, 'make_provider', lambda k, m, **kw: Mock())
        monkeypatch.setattr(daily, '_session_manager', lambda: mgr)
        daily.start(boot=False)
        try:
            ok, err = compress.start_compress_job(mgr, 'diary', mode='daily', provider_key=CLOUD, model='opus',
                                                  target_tokens=2000, keep_last_turns=1, backup=False,
                                                  persona='sapphire')
            assert ok, err
            for _ in range(100):
                if len({r[2] for r in _rows()}) == 2:
                    break
                time.sleep(0.05)
        finally:
            daily.stop()
        monkeypatch.setattr(daily, '_stopping', False)
        status = compress.get_job_status()
        assert status.get('ok'), status
        got = _rows()
        days = sorted({r[4] for r in got})
        assert days == [(datetime.now() - timedelta(days=b)).date().isoformat() for b in (3, 2)]
        assert {r[1] for r in got} == {'We fixed the pendant. Ada was glad.'}
        m = json.loads(got[0][7])
        assert (m['chat'], m['persona'], m['messages'], m['added_by']) == ('diary', 'sapphire', 4, 'ai')
        assert {(r[9], r[10], r[8]) for r in got} == {('opus', CLOUD, 0)}
        assert 'SCHEDULED TASK (Morning mail): check the mail' in prompts[0] and 'ceiling, not a goal' in prompts[0]
        text, ok = _ask('search_memory', query='pendant', layer='daily')
        assert ok and text.startswith('Found 2 days:') and '[whole day]' in text
        # The same night again: nothing new to compact, nothing doubled.
        assert daily.record_chat('diary', mgr)['days'] == [] and len(_rows()) == 2


def test_a_compact_cancelled_for_growing_the_chat_records_nothing(tmp_path, monkeypatch):
    """The grow guard aborts before the chat is written: no day pairs, no
    CHAT_COMPRESSED, so nothing reaches the layer. The next run retries."""
    import time
    from datetime import datetime, timedelta
    from unittest.mock import patch
    from core.chat import compress

    class Chatty:
        def chat_completion(self, msgs, generation_params=None):
            # longer than the day, inside the size asked for: over the size is refused before the grow guard
            return SimpleNamespace(content='a summary far longer than the day it retells ' * 40)

    woke = []
    ts = (datetime.now() - timedelta(days=2)).replace(hour=14).isoformat()
    now = datetime.now().isoformat()
    rows = [{'role': 'user', 'content': 'a short day', 'timestamp': ts},
            {'role': 'assistant', 'content': 'yes', 'timestamp': ts},
            {'role': 'user', 'content': 'morning', 'timestamp': now},
            {'role': 'assistant', 'content': 'morning', 'timestamp': now}]
    mgr = _real_chat(tmp_path, rows)
    defaults = {'prompt': 'default'}
    with patch('core.chat.history.get_system_defaults', side_effect=lambda: dict(defaults)), \
            patch('core.chat.history.get_user_defaults', side_effect=lambda: dict(defaults)):
        monkeypatch.setattr(compress, 'make_provider', lambda k, m, **kw: Chatty())
        monkeypatch.setattr(daily, '_session_manager', lambda: mgr)
        monkeypatch.setattr(daily, '_run', woke.append)
        daily.start(boot=False)
        try:
            ok, err = compress.start_compress_job(mgr, 'diary', mode='daily', provider_key=CLOUD, model='opus',
                                                  target_tokens=2000, keep_last_turns=1, backup=False)
            assert ok, err
            for _ in range(100):
                if compress.get_job_status().get('done'):
                    break
                time.sleep(0.05)
            time.sleep(0.1)
        finally:
            daily.stop()
        monkeypatch.setattr(daily, '_stopping', False)
        status = compress.get_job_status()
        assert status.get('ok') is False and 'would grow the chat' in status.get('error', '')
        assert woke == [] and _rows() == []
        assert [m['content'] for m in mgr.export_chat('diary')['messages']] == [r['content'] for r in rows]
        assert daily.record_chat('diary', mgr)['days'] == []            # and nothing to pick up later


# ─── Second hunt, 2026-11-21 ─────────────────────────────────────────────────

def test_a_cloud_reader_is_told_days_are_kept_for_private_models_not_that_there_are_none():
    daily.record_chat('den', SM(_pair('2026-11-02', 'told Qwen about the house'), llm_primary=LOCAL))
    text, ok = _ask('get_recent_memories', layer='daily')
    assert ok and text == 'No days recorded yet. 1 day here is kept for private models.'
    text, ok = _ask('search_memory', query='house', layer='daily')
    assert ok and "No days found for 'house'. 1 day here is kept for private models." == text
    assert 'private models' not in _ask('search_memory', query='house')[0]      # never under an ordinary search
    text, ok = _ask('search_memory', query='house', layer='daily', _turn={'provider': LOCAL, 'model': 'q', 'chat': 'c'})
    assert 'told Qwen about the house' in text and 'kept for private' not in text


def test_no_days_kept_is_not_the_same_as_no_match_and_today_has_no_summary_yet():
    assert _ask('search_memory', query='anything', layer='daily')[0] == 'No days are kept in this memory yet.'
    daily.record_chat('main', SM(_pair('2026-11-02', 'a day')))
    assert _ask('search_memory', query='zebra', layer='daily')[0] == "No days found for 'zebra'."
    text, ok = _ask('get_recent_memories', layer='daily', day='today')
    assert ok and text == 'No days recorded in that range. A day is summarized after it ends: today is still in the chat.'


def test_a_search_of_the_days_never_shows_more_than_ten_however_many_are_asked_for():
    days = []
    for d in range(1, 21):
        days += _pair(f'2026-10-{d:02d}', f'The heron stood at the pond on day {d}.')
    daily.record_chat('main', SM(days))
    text, ok = _ask('search_memory', query='heron', layer='daily', limit=50)
    assert ok and text.startswith('Found 10 days:')


def test_a_day_that_names_someone_is_not_counted_as_a_memory_of_them_anywhere():
    """The spider was fixed in the first hunt; the wake sheet's "Most woven",
    the Self dashboard and the Entities tab still counted day edges."""
    from plugins.mindpalace.routes import browse
    from plugins.mindpalace.tools import self_tools
    eid = _person('Ada')
    fm.tool_context.set(TURN)
    pt._save_memory('Ada keeps bees behind the workshop', S)
    fm.tool_context.set(None)
    days = []
    for d in range(1, 8):
        days += _pair(f'2026-10-{d:02d}', f'Ada and I talked about the hives on day {d}.')
    daily.record_chat('main', SM(days))
    listed = next(e for e in browse.list_entities(query={'scope': S})['entities'] if e['id'] == eid)
    assert listed['edge_count'] == 1
    shown = browse.entity_detail(eid=eid)
    assert 'hives' not in json.dumps(shown) and 'keeps bees' in json.dumps(shown)
    with pt._get_connection() as conn:
        data = self_tools.dashboard_data(conn.cursor(), S)
    assert data['most_woven'] == [{'name': 'Ada', 'count': 1}]


def test_a_days_file_with_a_broken_identity_is_skipped_not_a_crash():
    from plugins.mindpalace.routes import transfer
    daily.record_chat('main', SM(_pair('2026-11-02', 'a day')))
    data = transfer.export_data(query={'scope': S, 'layer': 'daily'})
    bad = {**data, 'chunks': [{'content': 'no date in here', 'source': 'day:'},
                              {'content': 'hidden by its meta', 'source': 'day:2026-11-09:x', 'chunk_index': 0,
                               'meta': {'superseded_at': 'then', 'pruned_at': 'then', 'day': '2026-11-09'}}]}
    out = transfer.import_data(body={'scope': 'elsewhere', 'expect_layer': 'daily', 'data': bad})
    assert out['success'] and out['imported'] == 1 and out['skipped'] == 1
    assert 'hidden by its meta' in daily.recent_text('elsewhere', span=daily.span_bounds(daily.parse_span('2026-11-09')[0]))


# ─── /extract-daily: the keeper (core/chat/compress.py hands it each day) ────

def _day(day, text, at=None):
    return {'day': day, 'at': at or f'{day}T23:30:00.5', 'text': text, 'persona': 'sapphire', 'messages': 8}


def test_an_extracted_day_is_kept_under_its_own_date_once_per_chat():
    """A chat from February, extracted in November: the day is filed under
    February 10, says which chat it came from, and a second run of the same
    chat neither doubles it nor rewrites it."""
    sm = SM([])
    assert daily.extract_scope(sm, 'old') == (S, '')
    assert daily.keep_extracted(sm, 'old', _day('2026-02-10', 'We fixed the pendant.')) == ''
    (row,) = _rows()
    meta = json.loads(row[7])
    assert row[4] == '2026-02-10' and row[5].startswith('2026-02-1') and row[11] == S
    assert meta['extracted'] is True and meta['chat'] == 'old' and meta['messages'] == 8
    assert daily.extracted_days(sm, 'old') == {'2026-02-10'}
    assert daily.keep_extracted(sm, 'old', _day('2026-02-10', 'Another wording.', at='2026-11-25T10:00:00')) == ''
    assert [r[1] for r in _rows()] == ['We fixed the pendant.']


def test_two_chats_with_the_same_day_are_two_entries_side_by_side():
    """Never one overwriting the other, never merged into one text."""
    assert daily.keep_extracted(SM([]), 'old-a', _day('2026-02-10', 'In chat A we fixed the pendant.')) == ''
    assert daily.keep_extracted(SM([]), 'old-b', _day('2026-02-10', 'In chat B we planned the garden.',
                                                      at='2026-02-10T23:31:00')) == ''
    assert len({r[2] for r in _rows()}) == 2
    text, ok = _ask('get_recent_memories', layer='daily', day='february 10th 2026')
    assert ok and 'fixed the pendant' in text and 'planned the garden' in text
    assert "chat 'old-a'" in text and "chat 'old-b'" in text


def test_the_daily_compact_does_not_record_a_day_extract_already_took():
    sm = SM(_pair('2026-02-10', 'The compact wrote it again.') + _pair('2026-02-11', 'A new day.'))
    assert daily.keep_extracted(sm, 'main', _day('2026-02-10', 'Extracted first.')) == ''
    assert daily.record_chat('main', sm)['days'] == ['2026-02-11']
    assert sorted(r[1] for r in _rows()) == ['A new day.', 'Extracted first.']
    other = SM(_pair('2026-02-10', 'Another chat, the same date.', at='2026-02-10T23:45:00'))
    assert daily.record_chat('other', other)['days'] == ['2026-02-10']    # the note is this chat's own


def test_a_day_deleted_by_hand_can_be_extracted_again():
    sm = SM([])
    daily.keep_extracted(sm, 'old', _day('2026-02-10', 'A summary the person did not like.'))
    with pt._get_connection() as conn:
        assert daily.forget(conn.cursor(), S, [r[2] for r in _rows()]) == 1
        conn.commit()
    assert daily.extracted_days(sm, 'old') == set()
    assert daily.keep_extracted(sm, 'old', _day('2026-02-10', 'Written again.', at='2026-11-25T10:00:00')) == ''
    assert [r[1] for r in _rows()] == ['Written again.']


def test_a_private_chats_days_are_never_extracted():
    sm = SM([], private_chat=True)
    assert daily.extract_scope(sm, 'p') == (None, 'private chat')
    assert daily.keep_extracted(sm, 'p', _day('2026-02-10', 'x')) == 'private chat'
    assert not _rows() and not sm.data


def test_the_palace_registers_as_the_keeper_and_leaves_as_one():
    from core.chat import compress
    daily.start(boot=False)
    try:
        assert compress._day_keeper is daily
    finally:
        daily.stop()
    assert compress._day_keeper is None


# ─── A day asked for by its date, in her own words ───────────────────────────

@pytest.mark.parametrize('said', ['february 10th 2026', 'on february 10th 2026', 'the 10th of february 2026',
                                  'On Feb 10, 2026', 'on 2026-02-10', 'Tuesday, February 10, 2026'])
def test_a_date_reads_with_on_or_the_in_front(said):
    assert daily.parse_span(said)[0] == (date(2026, 2, 10), date(2026, 2, 10))


@pytest.mark.parametrize('text,day', [
    ('what happened february 10th 2026', date(2026, 2, 10)),
    ('2026-02-10 pendant', date(2026, 2, 10)),
    ('the pendant, on the 10th of Feb 2026?', date(2026, 2, 10)),
    ('What did we do on Feb. 10, 2026', date(2026, 2, 10)),
    ('pendant wake bug', None),
    ('what did we do yesterday', None),                 # prose, not a date written as a date
    ('between 2026-02-10 and 2026-02-12', None),        # two dates name no one day
    ('march of the penguins', None),
    ('we may 5x the speed', None),
    ('build 2026-02-100', None),
])
def test_the_one_date_a_search_names(text, day):
    assert daily.find_day(text) == day


def test_a_date_typed_into_a_search_picks_that_day():
    """She says "february 10th 2026" in the query and leaves `day` empty. No
    summary holds those words, so the search found nothing."""
    daily.keep_extracted(SM([]), 'old', _day('2026-02-10', LONG))
    text, ok = _ask('search_memory', query='february 10th 2026', layer='daily')
    assert ok and LONG in text and '[daily] Tue 2026-02-10' in text
    text, ok = _ask('search_memory', query='what happened on February 10th, 2026')
    assert ok and 'The day you named' in text and LONG in text
    text, ok = _ask('search_memory', query='what happened on March 3rd 2026')      # no such day kept
    assert ok and 'The day you named' not in text
    text, ok = _ask('search_memory', query='pendant', day='2026-02-10', layer='daily')
    assert ok and 'pendant wake bug' in text                                        # day= is as it was


def test_one_date_without_a_layer_reads_the_day_then_its_memories():
    """It was the memories saved that day plus a line telling her to call again."""
    daily.keep_extracted(SM([]), 'old', _day('2026-02-10', LONG))
    text, ok = _ask('get_recent_memories', day='February 10 2026')
    assert ok and LONG in text and 'Your days hold that date too' not in text
    text, ok = _ask('get_recent_memories', day='2026-02-09..2026-02-11')            # a range: the door line, as before
    assert ok and LONG not in text and 'Your days hold that date too' in text


def test_the_start_up_pass_goes_through_every_persons_chats_as_that_person(monkeypatch):
    """v3 rung 4-11a: it runs on the house's thread. Asked with nobody acting,
    the chat store and the palace answer the first person's."""
    from core import acting
    seen = []
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    monkeypatch.setattr(daily, '_session_manager', lambda: f"the chats of {acting.person()}")
    monkeypatch.setattr(daily, 'sweep', lambda chats, sm: seen.append((acting.who().person, acting.who().door, sm))
                        or {'days': 0, 'failed': 0})
    monkeypatch.setattr(daily, '_tell_clock', lambda: None)
    acting.nobody(daily._catch_up)()
    assert seen == [('alice', 'boot', 'the chats of alice'), ('bob', 'boot', 'the chats of bob')]


# ── a day is recorded with the writer its pair names (2.16.7 list 189; local memory) ──

def _by(provider, model='m', private=False):
    return {'provider': provider, 'model': model, 'private': private}


def _stamped(day, text, by, **kw):
    rows = _pair(day, text, **kw)
    for r in rows:
        r['compressed_by'] = dict(by)
    return rows


def test_a_private_models_day_stays_private_after_the_chat_moves_to_a_cloud_model():
    """The writer was guessed from the chat's model at the moment of
    recording. A day a private model wrote, recorded after the chat had moved
    to a cloud model (a late sweep, a model change), was handed to everyone."""
    rows = _stamped('2026-11-02', 'told GLM about the house', _by(LOCAL, 'glm-local', True))
    daily.record_chat('sunshine', SM(rows, llm_primary=CLOUD, llm_model='opus'))            # the chat is on cloud NOW
    row = _rows()[0]
    assert (row[8], row[9], row[10]) == (1, 'glm-local', LOCAL)
    fm.tool_context.set({'provider': CLOUD, 'model': 'opus', 'chat': 'c'})
    assert 'No days' in daily.recent_text(S) and 'No days' in daily.search_text('house', S)
    fm.tool_context.set({'provider': LOCAL, 'model': 'glm-local', 'chat': 'c'})
    assert 'told GLM about the house' in daily.search_text('house', S)


def test_a_cloud_models_day_stays_public_after_the_chat_moves_to_a_private_model():
    rows = _stamped('2026-11-02', 'talked about the weather', _by(CLOUD, 'opus'))
    daily.record_chat('main', SM(rows, llm_primary=LOCAL, llm_model='glm-local'))
    row = _rows()[0]
    assert (row[8], row[9], row[10]) == (0, 'opus', CLOUD)


def test_a_day_written_private_stays_private_when_the_provider_is_gone_or_unticked():
    """An unknown provider reads as cloud. The pair remembers that it was
    ticked private on the day it was written."""
    rows = _stamped('2026-11-02', 'a private day', _by('a-provider-since-deleted', 'old-model', True))
    daily.record_chat('sunshine', SM(rows))
    row = _rows()[0]
    assert (row[8], row[9], row[10]) == (1, 'old-model', 'a-provider-since-deleted')


def test_a_provider_ticked_private_since_makes_its_older_day_private_too():
    rows = _stamped('2026-11-02', 'written before the tick', _by(LOCAL, 'glm-local', False))
    daily.record_chat('sunshine', SM(rows))
    assert _rows()[0][8] == 1                                                                # the stricter of the two


def test_a_pair_with_no_writer_is_the_chats_model_as_before_and_the_stamped_days_do_not_wait_for_it(palace, monkeypatch):
    old = _pair('2026-11-01', 'an old day, no stamp')
    new = _stamped('2026-11-02', 'a stamped day', _by(CLOUD, 'opus'))
    daily.record_chat('main', SM(old + new, llm_primary=LOCAL, llm_model='glm-local'))
    by_day = {r[4]: (r[8], r[9], r[10]) for r in _rows()}
    assert by_day == {'2026-11-01': (1, 'glm-local', LOCAL), '2026-11-02': (0, 'opus', CLOUD)}
    # the chat's model cannot be said: the stamped day is kept, only the unstamped one waits
    with pt._get_connection() as conn:
        conn.execute("DELETE FROM chunks WHERE layer = 'daily'")
        conn.commit()
    out = daily.record_chat('other', SM(_pair('2026-11-03', 'no stamp') + _stamped('2026-11-04', 'stamped', _by(CLOUD)),
                                        llm_primary='none'))
    assert out['days'] == ['2026-11-04'] and [r[4] for r in _rows()] == ['2026-11-04']
    assert out['skipped'] == daily.WHY_MODEL and out['scope'] == S                           # kept one, and SAYS one waits
    palace.resolved.clear()
    daily.record_chat('third', SM(_stamped('2026-11-05', 'only stamped', _by(CLOUD)), llm_primary='auto'))
    assert palace.resolved == []                                                             # nothing to guess: no model resolved


def test_a_private_days_people_are_linked_as_its_writer_may_see_them():
    eid = _person('Ada')
    with pt._get_connection() as conn:
        conn.execute('UPDATE entities SET wr_private = 1 WHERE id = ?', (eid,))
        conn.commit()
    rows = (_stamped('2026-11-02', 'Ada came by.', _by(CLOUD, 'opus'))
            + _stamped('2026-11-03', 'Ada came by again.', _by(LOCAL, 'glm-local', True)))
    daily.record_chat('main', SM(rows, llm_primary=CLOUD))                                   # one chat, two writers
    with pt._get_connection() as conn:
        linked = conn.execute("SELECT c.label FROM edges g JOIN chunks c ON c.id = g.src_id "
                              "WHERE g.dst_id = ? AND g.kind = 'retells'", (eid,)).fetchall()
    assert linked == [('2026-11-03',)]


def test_a_stamp_that_is_not_one_is_no_stamp():
    for junk in (None, 'glm', {}, {'provider': ''}, {'provider': 7}, {'model': 'x'}, ['glm']):
        assert daily.said_writer({'by': junk}) is None
    assert daily.said_writer({'by': {'provider': ' glm ', 'model': '', 'private': 1}}) == (('glm', None), True)
    assert daily.day_pairs(_stamped('2026-11-02', 'x', _by(CLOUD)))[0]['by'] == _by(CLOUD)
    assert daily.day_pairs(_pair('2026-11-02', 'x'))[0]['by'] is None


def test_an_extracted_day_carries_the_writer_core_hands_over():
    sm = SM([], llm_primary=CLOUD)
    why = daily.keep_extracted(sm, 'sunshine', {'day': '2026-11-02', 'at': '2026-11-20T10:00:00', 'text': 'an extracted private day',
                                               'persona': 'sapphire', 'messages': 9, 'by': _by(LOCAL, 'glm-local', True)})
    assert why == '' and (_rows()[0][8], _rows()[0][10]) == (1, LOCAL)


def test_the_chats_model_is_looked_up_before_the_first_row_is_written(monkeypatch):
    """Looked up inside the loop, it ran while this run held the database's write lock."""
    order = []
    real_write = daily._write_day
    monkeypatch.setattr(daily, '_write_day', lambda *a, **k: (order.append('write'), real_write(*a, **k))[1])
    monkeypatch.setattr(daily, 'chat_writer', lambda chat, settings: (order.append('lookup'), (CLOUD, 'opus'))[1])
    daily.record_chat('main', SM(_stamped('2026-11-01', 'stamped first', _by(CLOUD)) + _pair('2026-11-02', 'no stamp')))
    assert order == ['lookup', 'write', 'write']


def test_a_real_compact_stamps_its_days_and_memory_records_that_writer(tmp_path, monkeypatch):
    """The whole chain, with the real make_provider: the chat is on a cloud
    model when its days are recorded, the days were written by a private one."""
    import time
    from datetime import datetime, timedelta
    from unittest.mock import patch
    from core.chat import compress

    class Local:
        def chat_completion(self, msgs, generation_params=None):
            return SimpleNamespace(content='A private day, told by the local model.')

    monkeypatch.setattr(resolve, 'resolve', lambda key, model='', **k: SimpleNamespace(
        key=key, effective_model=model or f'{key}-default', provider=Local()))
    rows = []
    for back in (3, 2):
        ts = (datetime.now() - timedelta(days=back)).replace(hour=14).isoformat()
        rows += [{'role': 'user', 'content': 'something only the local model should know ' * 40, 'timestamp': ts},
                 {'role': 'assistant', 'content': 'understood, kept here ' * 40, 'timestamp': ts}]
    now = datetime.now().isoformat()
    rows += [{'role': 'user', 'content': 'good morning', 'timestamp': now},
             {'role': 'assistant', 'content': 'morning', 'timestamp': now}]
    mgr = _real_chat(tmp_path, rows, persona='sapphire')
    defaults = {'prompt': 'default'}
    with patch('core.chat.history.get_system_defaults', side_effect=lambda: dict(defaults)), \
            patch('core.chat.history.get_user_defaults', side_effect=lambda: dict(defaults)):
        monkeypatch.setattr(daily, '_session_manager', lambda: mgr)
        monkeypatch.setattr(daily, '_on_compressed', lambda event: None)           # recorded by hand below, once the chat has moved
        ok, err = compress.start_compress_job(mgr, 'diary', mode='daily', provider_key=LOCAL, model='glm-local',
                                              target_tokens=2000, keep_last_turns=1, backup=False, persona='sapphire')
        assert ok, err
        for _ in range(200):
            if not compress.get_job_status().get('running'):
                break
            time.sleep(0.02)
        assert compress.get_job_status().get('ok'), compress.get_job_status()
        stored = mgr.export_chat('diary')['messages']
        stamps = [m.get('compressed_by') for m in stored if m.get('compressed_day')]
        assert stamps == [{'provider': LOCAL, 'model': 'glm-local', 'private': True}] * 4     # it survived the store
        assert mgr.set_named_chat_settings('diary', {'llm_primary': CLOUD, 'llm_model': 'opus'})
        out = daily.record_chat('diary', mgr)                                                 # the chat is on cloud NOW
        assert len(out['days']) == 2
        assert {(r[8], r[9], r[10]) for r in _rows()} == {(1, 'glm-local', LOCAL)}
        fm.tool_context.set({'provider': CLOUD, 'model': 'opus', 'chat': 'c'})
        assert 'No days' in daily.search_text('private day', S)


# ─── The daily compact's two questions: keeps, settled (2026-12-10) ──────────
#
# Nothing older than the compact's window leaves a chat unless this layer has
# it, the person deleted it here, or nothing keeps that chat's days at all.
# The compact's side of the rule is in tests/test_missed_nights.py.

class _Unreadable(SM):
    def read_chat_settings(self, chat):
        raise RuntimeError('database is locked')


@pytest.mark.parametrize('settings, answer', [
    ({}, (True, S)),
    ({'private_chat': True}, (False, 'private chat')),
    ({'mode': 'room'}, (False, 'a room chat')),
    ({'mode': 'game'}, (False, 'a game chat')),
    ({'memory_scope': 'none'}, (False, 'memory scope none')),
])
def test_keeps_answers_yes_or_a_settled_no(settings, answer):
    assert daily.keeps(SM([], **settings), 'main') == answer


def test_keeps_cannot_say_while_the_chat_or_the_palace_cannot_be_read(monkeypatch):
    """Read as "not kept", one bad moment (a locked database, the palace
    between unload and load) let the compact drop a chat's old days for good."""
    assert daily.keeps(_Unreadable([]), 'main')[0] is None
    nothing = SM([])
    nothing.settings = None
    assert daily.keeps(nothing, 'main') == (None, 'no readable settings')
    monkeypatch.delitem(fm.SCOPE_REGISTRY, 'memory')
    assert daily.keeps(SM([]), 'main') == (None, 'no memory scope registered')
    monkeypatch.setattr(daily, '_stopping', True)
    assert daily.keeps(SM([]), 'main')[0] is None                       # even for a chat that is plainly kept


def test_the_switch_off_is_a_settled_no(monkeypatch):
    monkeypatch.setattr(daily, 'enabled', lambda: False)
    keeps, why = daily.keeps(SM([]), 'main')
    assert keeps is False and 'switched off' in why


def _forget_day(day):
    with pt._get_connection() as conn:
        assert daily.forget(conn.cursor(), S, [r[2] for r in _rows('label = ?', (day,))])
        conn.commit()


def test_settled_is_what_the_chat_gave_that_memory_holds_or_the_person_deleted():
    """Two readings of one note. /extract-daily asks extracted_days, so a
    deleted day can be written again by typing the command. The compact runs
    by itself every night and asks settled: a deleted day is not its to rewrite."""
    sm = SM([])
    daily.keep_extracted(sm, 'main', _day('2026-02-10', 'Handed over and kept.'))
    daily.keep_extracted(sm, 'main', _day('2026-02-11', 'Handed over, then deleted by the person.'))
    _forget_day('2026-02-11')
    sm.data[('mindpalace', 'main', daily.EXTRACT_KEY)]['2026-02-12'] = 'day:2026-02-12:never-recorded'
    assert daily.settled(sm, 'main')['days'] == {'2026-02-10', '2026-02-11'}
    assert daily.extracted_days(sm, 'main') == {'2026-02-10'}
    assert daily.settled(SM([]), 'another chat')['days'] == set()       # the note is the chat's own


def test_settled_says_which_day_summaries_may_leave_the_chat():
    recorded, waiting = _pair('2026-11-01', 'Recorded.'), _pair('2026-11-02', 'Not recorded yet.')
    deleted, handed = _pair('2026-11-03', 'Recorded, then deleted.'), _pair('2026-02-10', 'The compact wrote it again.')
    sm = SM(recorded + deleted)
    daily.record_chat('main', sm)
    _forget_day('2026-11-03')
    daily.keep_extracted(sm, 'main', _day('2026-02-10', 'Handed over first.'))
    elsewhere = _pair('2026-11-04', 'Recorded from here while the chat was on another scope.')
    daily.record_chat('main', SM(elsewhere, memory_scope='other'))
    lone = [dict(waiting[0]), {'role': 'user', 'content': 'the summary row is gone'}]
    empty = [dict(waiting[0]), {**waiting[1], 'content': '  '}]
    out = daily.settled(sm, 'main', [recorded, waiting, deleted, handed, elsewhere, lone, empty])
    #                      kept   not yet  deleted  its day was given  kept in another scope  nothing this layer would record
    assert out['pairs'] == [True, False, True, True, True, True, True]


def test_settled_cannot_be_read_without_the_database(monkeypatch):
    monkeypatch.setattr(pt, '_ensure_db', lambda: False)
    assert daily.settled(SM([]), 'main', [_pair('2026-11-01', 'x')]) is None


def test_a_day_handed_over_then_deleted_is_not_brought_back_by_its_pair():
    """The other door for a deleted day: /extract-daily took it, the person
    deleted it in Mind > Daily, and the nightly compact then summarized that
    day in the chat. The recorder read "not given" and saved it again."""
    sm = SM(_pair('2026-02-10', 'The compact wrote it again.') + _pair('2026-02-11', 'A new day.'))
    daily.keep_extracted(sm, 'main', _day('2026-02-10', 'A summary the person did not like.'))
    _forget_day('2026-02-10')
    assert daily.record_chat('main', sm)['days'] == ['2026-02-11']
    assert [r[1] for r in _rows()] == ['A new day.']


def test_a_recorder_that_cannot_read_what_was_given_records_nothing_and_says_so(monkeypatch):
    sm = SM(_pair('2026-02-10', 'A day.'))
    monkeypatch.setattr(daily, 'settled', lambda *a, **k: None)
    with pytest.raises(RuntimeError):
        daily.record_chat('main', sm)
    monkeypatch.setattr(daily, '_session_manager', lambda: sm)
    assert daily.sweep(['main'], sm) == {'days': 0, 'failed': 1} and not _rows()


def test_a_day_from_the_compact_is_not_marked_extracted():
    """`extracted` says the turns stayed in the chat. A day the compact hands
    over itself leaves the chat."""
    sm = SM([])
    assert daily.keep_extracted(sm, 'main', {**_day('2026-02-10', 'From the compact.'), 'extracted': False}) == ''
    assert 'extracted' not in json.loads(_rows()[0][7])
    assert daily.settled(sm, 'main')['days'] == {'2026-02-10'}


def test_a_real_compact_after_missed_nights_keeps_the_old_days_and_never_a_deleted_one(tmp_path, monkeypatch):
    """The whole chain on a real chat store, the real compact and the real
    layer. The app was off: two days are older than the 5 kept. One of them
    the person had extracted and then deleted in Mind > Daily."""
    from datetime import datetime, timedelta
    from unittest.mock import patch
    from core.chat import compress

    class Local:
        def chat_completion(self, msgs, generation_params=None):
            return SimpleNamespace(content='A missed night, told by the local model.')

    monkeypatch.setattr(resolve, 'resolve', lambda key, model='', **k: SimpleNamespace(
        key=key, effective_model=model or f'{key}-default', provider=Local()))
    monkeypatch.setattr('config.COMPACT_DAILY_DAYS', 5, raising=False)
    monkeypatch.setattr('config.DAY_START_HOUR', 4, raising=False)
    monkeypatch.setattr(compress, '_day_keeper', daily)

    def day_of(back):
        return compress.day_of((datetime.now() - timedelta(days=back)).replace(hour=14).isoformat(), 4).isoformat()
    rows = []
    for back in (9, 8, 2):
        ts = (datetime.now() - timedelta(days=back)).replace(hour=14).isoformat()
        rows += [{'role': 'user', 'content': f'what we said {back} days ago ' * 40, 'timestamp': ts},
                 {'role': 'assistant', 'content': 'understood, kept here ' * 40, 'timestamp': ts}]
    now = datetime.now().isoformat()
    rows += [{'role': 'user', 'content': 'good morning', 'timestamp': now},
             {'role': 'assistant', 'content': 'morning', 'timestamp': now}]
    mgr = _real_chat(tmp_path, rows, persona='sapphire')
    defaults = {'prompt': 'default'}
    with patch('core.chat.history.get_system_defaults', side_effect=lambda: dict(defaults)), \
            patch('core.chat.history.get_user_defaults', side_effect=lambda: dict(defaults)):
        assert daily.keep_extracted(mgr, 'diary', _day(day_of(9), 'A summary the person did not like.')) == ''
        _forget_day(day_of(9))
        assert not _rows()

        report = compress._compress_chat(mgr, 'diary', 'daily', LOCAL, 'glm-local', 2000, 1, backup=False,
                                         persona='sapphire')
        assert report['older_saved'] == 1 and report['older_waiting'] == 0
        (row,) = _rows()                                                    # day 8, and not the deleted day 9
        meta = json.loads(row[7])
        assert row[4] == day_of(8) and row[1] == 'A missed night, told by the local model.'
        assert (row[8], row[9], row[10]) == (1, 'glm-local', LOCAL)         # its writer, and private
        assert meta['chat'] == 'diary' and meta['messages'] == 2 and 'extracted' not in meta
        stored = mgr.export_chat('diary')['messages']
        assert [m.get('compressed_day') for m in stored] == [day_of(2), day_of(2), None, None]
        assert not any('days ago' in str(m.get('content')) for m in stored)                 # every old turn has left

        monkeypatch.setattr(daily, '_session_manager', lambda: mgr)     # a store whose active chat is empty is falsy
        assert daily.record_chat('diary', mgr)['days'] == [day_of(2)]                       # the pair, as every night
        assert sorted(r[4] for r in _rows()) == [day_of(8), day_of(2)]
        with pytest.raises(compress.NothingToCompress):
            compress._compress_chat(mgr, 'diary', 'daily', LOCAL, 'glm-local', 2000, 1, backup=False)
        assert len(_rows()) == 2


def test_a_note_that_cannot_be_read_is_never_read_as_nothing_given():
    """The chat store answers its default when a read fails. Taken for "this
    chat has given no days": the compact wrote a deleted day again, and
    keep_extracted wrote the note back with one day in it, forgetting the rest."""
    sm = SM([])
    daily.keep_extracted(sm, 'main', _day('2026-02-10', 'Handed over.'))
    daily.keep_extracted(sm, 'main', _day('2026-02-11', 'Handed over too.'))
    note = dict(sm.data[('mindpalace', 'main', daily.EXTRACT_KEY)])
    sm.unreadable = True
    assert daily.settled(sm, 'main') is None                            # cannot say: the compact lets nothing old leave
    why = daily.keep_extracted(sm, 'main', _day('2026-02-12', 'On a bad moment.'))
    assert 'could not be read' in why
    assert sm.data[('mindpalace', 'main', daily.EXTRACT_KEY)] == note   # the note was not written back
    assert len(_rows()) == 2
    sm.unreadable = False
    assert daily.keep_extracted(sm, 'main', _day('2026-02-12', 'On a bad moment.')) == ''
    assert daily.settled(sm, 'main')['days'] == {'2026-02-10', '2026-02-11', '2026-02-12'}


def test_the_chat_stores_strict_read_raises_where_the_plain_one_answers_its_default(tmp_path):
    from unittest.mock import patch
    mgr = _real_chat(tmp_path, [])
    mgr.plugin_data_put('mindpalace', 'diary', 'k', {'a': 1})
    assert mgr.plugin_data_get('mindpalace', 'diary', 'k', None, strict=True) == {'a': 1}
    assert mgr.plugin_data_get('mindpalace', 'diary', 'absent', 'dflt', strict=True) == 'dflt'      # absent is an answer
    with patch.object(mgr, '_plugin_data_decode', return_value=None):
        assert mgr.plugin_data_get('mindpalace', 'diary', 'k', 'dflt') == 'dflt'
        with pytest.raises(ValueError):
            mgr.plugin_data_get('mindpalace', 'diary', 'k', 'dflt', strict=True)
    with patch.object(mgr, '_get_connection', side_effect=RuntimeError('database is locked')):
        assert mgr.plugin_data_get('mindpalace', 'diary', 'k', 'dflt') == 'dflt'
        with pytest.raises(RuntimeError):
            mgr.plugin_data_get('mindpalace', 'diary', 'k', 'dflt', strict=True)


def test_a_rewrite_that_fails_keeps_the_mark_of_the_deleted_day(monkeypatch):
    """/extract-daily on a day the person had deleted writes the chat's note
    first. When the day then is not kept, the note pointed at nothing: the
    day read as never given, and the nightly compact would write it itself."""
    sm = SM([])
    daily.keep_extracted(sm, 'main', _day('2026-02-10', 'A summary the person did not like.'))
    _forget_day('2026-02-10')
    marked = dict(sm.data[('mindpalace', 'main', daily.EXTRACT_KEY)])
    monkeypatch.setattr(daily, 'ROW_CAP', 0)                            # memory refuses: the layer is full
    assert daily.keep_extracted(sm, 'main', _day('2026-02-10', 'Written again.', at='2026-11-25T10:00:00')) == daily.WHY_FULL
    assert sm.data[('mindpalace', 'main', daily.EXTRACT_KEY)] == marked
    assert daily.settled(sm, 'main')['days'] == {'2026-02-10'} and not _rows()
    monkeypatch.setattr(daily, 'ROW_CAP', 500_000)
    assert daily.keep_extracted(sm, 'main', _day('2026-02-10', 'Written again.', at='2026-11-25T10:00:00')) == ''
    assert [r[1] for r in _rows()] == ['Written again.']                # the person's own command still rewrites it


def test_a_full_scope_leaves_a_missed_day_in_the_chat_until_there_is_room(tmp_path, monkeypatch):
    """The real compact against the real layer's refusal: the day memory
    cannot take stays raw in the chat, the window is still compacted, and the
    next run with room takes it."""
    from datetime import datetime, timedelta
    from unittest.mock import patch
    from core.chat import compress

    class Model:
        def chat_completion(self, msgs, generation_params=None):
            return SimpleNamespace(content='A day, told.')

    monkeypatch.setattr(resolve, 'resolve', lambda key, model='', **k: SimpleNamespace(
        key=key, effective_model=model or f'{key}-default', provider=Model()))
    monkeypatch.setattr('config.COMPACT_DAILY_DAYS', 5, raising=False)
    monkeypatch.setattr('config.DAY_START_HOUR', 4, raising=False)
    monkeypatch.setattr(compress, '_day_keeper', daily)
    rows = []
    for back in (9, 2):
        ts = (datetime.now() - timedelta(days=back)).replace(hour=14).isoformat()
        rows += [{'role': 'user', 'content': f'what we said {back} days ago ' * 40, 'timestamp': ts},
                 {'role': 'assistant', 'content': 'understood, kept here ' * 40, 'timestamp': ts}]
    now = datetime.now().isoformat()
    rows += [{'role': 'user', 'content': 'good morning', 'timestamp': now},
             {'role': 'assistant', 'content': 'morning', 'timestamp': now}]
    mgr = _real_chat(tmp_path, rows, persona='sapphire')
    defaults = {'prompt': 'default'}
    with patch('core.chat.history.get_system_defaults', side_effect=lambda: dict(defaults)), \
            patch('core.chat.history.get_user_defaults', side_effect=lambda: dict(defaults)):
        monkeypatch.setattr(daily, 'ROW_CAP', 0)
        report = compress._compress_chat(mgr, 'diary', 'daily', CLOUD, 'opus', 2000, 1, backup=False)
        assert report['older_saved'] == 0 and report['older_waiting'] == 1
        assert daily.WHY_FULL in report['older_why'] and not _rows()
        stored = mgr.export_chat('diary')['messages']
        assert 'what we said 9 days ago' in stored[0]['content'] and len(stored) == 6    # raw, where it was
        assert [bool(m.get('compressed_day')) for m in stored] == [False, False, True, True, False, False]

        monkeypatch.setattr(daily, 'ROW_CAP', 500_000)
        report = compress._compress_chat(mgr, 'diary', 'daily', CLOUD, 'opus', 2000, 1, backup=False)
        assert report['older_saved'] == 1 and report['older_waiting'] == 0
        assert len(mgr.export_chat('diary')['messages']) == 4 and len(_rows()) == 1


@pytest.mark.parametrize('stamp', ['glm-local', {'provider': '', 'private': True}, {'provider': 7}, ['x'], {}])
def test_a_writer_stamp_that_is_there_but_cannot_be_read_is_a_private_day(stamp):
    """A hand-edited or imported row. Taken for "no stamp", the chat's model
    of today was guessed: a private model's day in a chat now on a cloud
    model was recorded for every reader."""
    rows = _pair('2026-11-01', 'A day whose writer cannot be told.')
    for r in rows:
        r['compressed_by'] = stamp
    assert daily.record_chat('main', SM(rows))['days'] == ['2026-11-01']        # the chat is on a cloud model
    assert {r[8] for r in _rows()} == {1}
    fm.tool_context.set({'provider': CLOUD, 'model': 'opus', 'chat': 'c'})
    assert 'No days' in daily.search_text('writer cannot', S)


def test_a_pair_with_no_stamp_at_all_still_takes_the_chats_model():
    assert daily.record_chat('main', SM(_pair('2026-11-01', 'Written before 2.18.')))['days'] == ['2026-11-01']
    assert {(r[8], r[10]) for r in _rows()} == {(0, CLOUD)}
