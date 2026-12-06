"""The trash (tools/trash.py, 2026-12-06).

Every delete used to be for good. Now her delete_memory and delete_goal, and
the person's delete on the Mind pages, move the row to the trash: out of
`chunks`, so nothing of hers reads it; back under its own number if the person
restores it; gone for good after 30 days, or at once when the person says so.

Package-path imports on purpose (see test_mindpalace_metadata's docstring).
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import core.chat.function_manager as fm
from plugins.mindpalace.routes import browse, trash_routes
from plugins.mindpalace.tools import goal_tools as gt
from plugins.mindpalace.tools import palace_tools as pt
from plugins.mindpalace.tools import trash


class _NoEmbedder:
    provider_id = 'test:none'
    available = False

    def embed(self, texts, prefix=''):
        return None


@pytest.fixture(autouse=True)
def _clean_tool_context():
    fm.tool_context.set(None)
    yield
    fm.tool_context.set(None)


@pytest.fixture
def palace(tmp_path, monkeypatch):
    monkeypatch.setattr(pt, "_db_path", tmp_path / "mind.db", raising=False)
    monkeypatch.setattr(pt, "_db_initialized", False, raising=False)
    monkeypatch.setattr(pt, "_backfill_done", True, raising=False)
    monkeypatch.setattr(pt, "_get_embedder", lambda: _NoEmbedder(), raising=False)
    monkeypatch.setattr(pt, "_get_current_scope", lambda: "default")
    return pt


def _memory(text):
    msg, ok = pt.execute('save_memory', {'content': text}, None)
    assert ok, msg
    with pt._get_connection() as conn:
        return conn.execute('SELECT MAX(id) FROM chunks').fetchone()[0]


def _ids(table='chunks'):
    with pt._get_connection() as conn:
        return [r[0] for r in conn.execute(f'SELECT id FROM {table} ORDER BY id')]


def _search(word):
    out, _ok = pt.execute('search_memory', {'query': word}, None)
    return out


# ── her delete ──

def test_a_deleted_memory_goes_to_the_trash_and_she_no_longer_finds_it(palace):
    keep, gone = _memory('the kettle lives on the shelf'), _memory('the teapot lives in the cupboard')
    out, ok = pt.execute('delete_memory', {'memory_id': gone}, None)
    assert ok and f'[{gone}]' in out and 'trash for 30 days' in out
    assert _ids() == [keep] and _ids('chunks_trash') == [gone]
    assert trash_routes.list_trash(query={'scope': 'default'})['trash'][0]['days_left'] == 30
    assert 'in the cupboard' not in _search('teapot') and 'on the shelf' in _search('kettle')
    recent, _ = pt.execute('get_recent_memories', {}, None)
    assert 'teapot' not in recent and 'kettle' in recent
    with pt._get_connection() as conn:
        by, summary = conn.execute("SELECT c.trashed_by, l.summary FROM chunks_trash c, ledger l "
                                   "WHERE l.action = 'deleted' AND l.target = CAST(c.id AS TEXT)").fetchone()
    assert by == 'user' and '(in the trash)' in summary      # 'user': no tool context in this test, as on the page


def test_permanent_skips_the_trash(palace):
    gone = _memory('a mistake')
    out, ok = pt.execute('delete_memory', {'memory_id': gone, 'permanent': True}, None)
    assert ok and 'for good' in out and 'trash' not in out
    assert _ids() == [] and _ids('chunks_trash') == []
    again = _memory('another')
    out, ok = pt.execute('delete_memory', {'memory_id': again, 'permanent': 'true'}, None)     # a model sends a string
    assert ok and _ids('chunks_trash') == []
    third = _memory('a third')
    out, ok = pt.execute('delete_memory', {'memory_id': third, 'permanent': 'no'}, None)       # anything else is the trash
    assert ok and _ids('chunks_trash') == [third]


def test_a_number_in_the_trash_is_never_given_to_another_memory(palace):
    gone = _memory('first')
    pt.execute('delete_memory', {'memory_id': gone}, None)
    nxt = _memory('second')
    assert nxt > gone
    with pt._get_connection() as conn:
        cur = conn.cursor()
        ids, err = trash.restore(cur, gone)
        conn.commit()
    assert err is None and ids == [gone] and _ids() == [gone, nxt]


# ── restore ──

def test_a_restored_memory_is_whole_under_its_own_number(palace):
    mid = _memory('Krem keeps bees')
    with pt._get_connection() as conn:
        conn.execute("INSERT INTO entities (id, name, scope, created, updated) VALUES (9, 'Krem', 'default', 'x', 'x')")
        conn.execute("UPDATE chunks SET entity_id = 9, favorite = 1, label = 'bees', recall_count = 4 WHERE id = ?", (mid,))
        conn.execute("INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                     "VALUES ('chunk', ?, 'entity', 9, 'mentions', 0.5, 'x')", (mid,))
        before = conn.execute('SELECT * FROM chunks WHERE id = ?', (mid,)).fetchone()
        conn.commit()
    pt.execute('delete_memory', {'memory_id': mid}, None)
    with pt._get_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM edges').fetchone()[0] == 0, "its links left the graph with it"
    out, code = trash_routes.restore(tid=mid), 200
    assert out == {'success': True, 'restored': [mid]}
    with pt._get_connection() as conn:
        assert conn.execute('SELECT * FROM chunks WHERE id = ?', (mid,)).fetchone() == before, "every column, as it was"
        assert conn.execute("SELECT src_id, dst_id, kind FROM edges").fetchall() == [(mid, 9, 'mentions')]
        assert conn.execute("SELECT COUNT(*) FROM ledger WHERE action = 'restored' AND target = ?", (str(mid),)).fetchone()[0] == 1
    assert _ids('chunks_trash') == [] and 'bees' in _search('bees')


def test_a_memory_restored_after_its_person_was_deleted_or_merged(palace):
    a, b = _memory('about someone who is gone'), _memory('about someone who was merged')
    with pt._get_connection() as conn:
        conn.execute("INSERT INTO entities (id, name, scope, created, updated) VALUES (5, 'Gone', 'default', 'x', 'x')")
        conn.execute("INSERT INTO entities (id, name, scope, created, updated) VALUES (6, 'Merged', 'default', 'x', 'x')")
        for mid, eid in ((a, 5), (b, 6)):
            conn.execute('UPDATE chunks SET entity_id = ? WHERE id = ?', (eid, mid))
            conn.execute("INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                         "VALUES ('chunk', ?, 'entity', ?, 'mentions', 0.5, 'x')", (mid, eid))
        conn.commit()
    for mid in (a, b):
        pt.execute('delete_memory', {'memory_id': mid}, None)
    with pt._get_connection() as conn:
        conn.execute('DELETE FROM entities WHERE id IN (5, 6)')
        conn.execute("INSERT INTO entities (id, name, scope, created, updated) VALUES (7, 'merged', 'default', 'x', 'x')")
        cur = conn.cursor()
        assert trash.restore(cur, a) == ([a], None) and trash.restore(cur, b) == ([b], None)
        conn.commit()
        assert conn.execute('SELECT entity_id FROM chunks WHERE id = ?', (a,)).fetchone() == (None,), "whole without them"
        assert conn.execute('SELECT entity_id FROM chunks WHERE id = ?', (b,)).fetchone() == (7,), "found again by name"
        assert conn.execute('SELECT src_id, dst_id FROM edges').fetchall() == [(b, 7)], "no link to nobody"


# ── a goal goes and comes back as one ──

def test_a_deleted_goal_is_one_thing_in_the_trash_with_its_subtasks(palace):
    msg, ok = gt._create('default', 'Get the boat fund started')
    goal = int(msg.split('[')[1].split(']')[0])
    gt._create('default', 'Open the account', parent_id=goal)
    out, ok = gt._delete('default', goal)
    assert ok and 'trash for 30 days' in out
    listing, _ = gt._list('default')
    assert 'boat fund' not in listing and 'Open the account' not in listing
    with pt._get_connection() as conn:
        rows = conn.execute('SELECT id, trash_group FROM chunks_trash ORDER BY id').fetchall()
    assert len(rows) == 2 and {g for _i, g in rows} == {goal}
    sub = rows[1][0]
    assert trash_routes.restore(tid=sub)['restored'] == [goal, sub], "asking for either brings back both"
    listing, _ = gt._list('default')
    assert 'Get the boat fund started' in listing and 'Open the account' in listing


# ── the thirty days ──

def test_what_has_been_in_the_trash_thirty_days_is_removed_for_good(palace):
    old, young = _memory('long gone'), _memory('recently gone')
    for mid in (old, young):
        pt.execute('delete_memory', {'memory_id': mid}, None)
    stamp = lambda days: (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec='seconds')
    with pt._get_connection() as conn:
        conn.execute('UPDATE chunks_trash SET trashed_at = ? WHERE id = ?', (stamp(31), old))
        conn.execute('UPDATE chunks_trash SET trashed_at = ? WHERE id = ?', (stamp(29), young))
        conn.commit()
    out = trash_routes.list_trash(query={'scope': 'default'})
    assert [r['id'] for r in out['trash']] == [young] and out['trash'][0]['days_left'] == 1 and out['keep_days'] == 30
    assert _ids('chunks_trash') == [young]
    assert trash_routes.restore(tid=old)[1] == 404


def test_the_store_opening_sweeps_the_trash_too(palace, monkeypatch):
    old = _memory('long gone')
    pt.execute('delete_memory', {'memory_id': old}, None)
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks_trash SET trashed_at = '2020-01-01T00:00:00+00:00'")
        conn.commit()
    monkeypatch.setattr(pt, '_stores', {}, raising=False)       # a fresh process
    assert _ids('chunks_trash') == []


# ── the person's hands ──

def test_the_pages_delete_goes_to_the_trash_and_the_page_can_delete_for_good_or_empty_it(palace):
    a, b, c = _memory('one'), _memory('two'), _memory('three')
    for mid in (a, b, c):
        out = browse.delete_chunk(cid=mid)
        assert out == {'success': True, 'trash': True, 'keep_days': 30}
    assert _ids() == [] and _ids('chunks_trash') == [a, b, c]
    assert trash_routes.delete_for_good(tid=a) == {'success': True, 'removed': 1}
    assert trash_routes.delete_for_good(tid=a)[1] == 404
    assert trash_routes.empty(body={'scope': 'default'}) == {'success': True, 'removed': 2}
    assert _ids('chunks_trash') == [] and trash_routes.empty(body={})[1] == 400


def test_an_api_key_is_not_shown_and_cannot_touch_what_it_is_not_shown(palace, monkeypatch):
    plain, private, keyed, by_person = (_memory(t) for t in ('plain', 'private model', 'keyed', 'of a private person'))
    with pt._get_connection() as conn:
        conn.execute('UPDATE chunks SET wr_private = 1 WHERE id = ?', (private,))
        conn.execute("UPDATE chunks SET private_key = 'word' WHERE id = ?", (keyed,))
        conn.execute("INSERT INTO entities (id, name, scope, wr_private, created, updated) VALUES (3, 'P', 'default', 1, 'x', 'x')")
        conn.execute('UPDATE chunks SET entity_id = 3 WHERE id = ?', (by_person,))
        conn.commit()
    for mid in (plain, private, keyed, by_person):
        browse.delete_chunk(cid=mid)
    with pt._get_connection() as conn:
        conn.execute('DELETE FROM entities WHERE id = 3')       # the person is gone; the row remembers they were private
        conn.commit()
    assert len(trash_routes.list_trash(query={'scope': 'default'})['trash']) == 4, "the person sees all four"
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)
    assert [r['id'] for r in trash_routes.list_trash(query={'scope': 'default'})['trash']] == [plain]
    for hidden in (private, keyed, by_person):
        assert trash_routes.restore(tid=hidden)[1] == 404 and trash_routes.delete_for_good(tid=hidden)[1] == 404
    assert trash_routes.empty(body={'scope': 'default'}) == {'success': True, 'removed': 1}
    assert _ids('chunks_trash') == [private, keyed, by_person]


# ── nothing forgets the trash ──

def test_a_scope_deleted_takes_its_trash_with_it(palace):
    pt.create_scope('side')
    out, ok = pt._save_memory('in the side scope', 'side')
    assert ok
    with pt._get_connection() as conn:
        mid = conn.execute("SELECT id FROM chunks WHERE scope = 'side'").fetchone()[0]
    assert pt._delete_memory(mid, 'side')[1] is True and _ids('chunks_trash') == [mid]
    pt.delete_scope('side')
    assert _ids('chunks_trash') == [], "a scope made again under this name inherits nothing"


def test_the_trash_keeps_in_step_with_the_memory_table_and_the_vault_scrub_reaches_it(palace):
    mid = _memory('said in a chat that is private now')
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks SET meta = json_set(COALESCE(meta, '{}'), '$.chat', 'diary') WHERE id = ?", (mid,))
        conn.execute('ALTER TABLE chunks ADD COLUMN a_later_column TEXT')
        conn.execute("UPDATE chunks SET a_later_column = 'kept' WHERE id = ?", (mid,))
        cur = conn.cursor()
        trash.ensure(cur)                                       # what the next start does
        trash.put(cur, [mid])
        conn.commit()
    from plugins.mindpalace.hooks.chat_vaulted import chat_vaulted
    from types import SimpleNamespace
    chat_vaulted(SimpleNamespace(metadata={'name': 'diary'}))
    with pt._get_connection() as conn:
        meta, later = conn.execute('SELECT meta, a_later_column FROM chunks_trash WHERE id = ?', (mid,)).fetchone()
        assert json.loads(meta)['chat'] == '__private__' and later == 'kept'
        cur = conn.cursor()
        assert trash.restore(cur, mid) == ([mid], None)
        assert conn.execute('SELECT a_later_column FROM chunks WHERE id = ?', (mid,)).fetchone() == ('kept',)
