"""One number, one thing (tools/ids.py, 2026-12-06).

A memory, a library document and a ledger entry each had a counter of their
own, and her tools take plain integers: `delete_memory(12)` after a save had
answered `[doc 12]` deleted memory 12 for good. Now every number she can type
back comes off the palace's one counter, and existing documents were moved
onto it once, with the number they had kept as `was` so an old note saying
`[doc 12]` still opens the same document. Memories are never renumbered.

Package-path imports on purpose (see test_mindpalace_metadata's docstring).
"""
import sqlite3
import threading

import pytest

import core.chat.function_manager as fm
from plugins.mindpalace.tools import goal_tools as gt
from plugins.mindpalace.tools import ids
from plugins.mindpalace.tools import library as lib
from plugins.mindpalace.tools import palace_tools as pt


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


def _memory(text, layer='events'):
    """A memory row, saved the way her tool saves one. Returns its id."""
    msg, ok = pt.execute('save_memory', {'content': text, 'layer': layer}, None)
    assert ok, msg
    with pt._get_connection() as conn:
        return conn.execute('SELECT MAX(id) FROM chunks').fetchone()[0]


def _reopen(monkeypatch):
    """The library as a fresh process finds it: its open block runs again."""
    monkeypatch.setattr(lib, '_states', {})


def _old_library(tmp_path, docs):
    """A library as the version before this left it: documents numbered from
    1 by their own table, no `numbered`, no `was`. docs = [(id, title, kind)]."""
    path = tmp_path / 'library.db'
    conn = sqlite3.connect(path)
    conn.executescript(lib._SCHEMA)
    for col in ('wr_model TEXT', 'wr_provider TEXT', 'wr_private INTEGER NOT NULL DEFAULT 0',
                'origin_name TEXT', 'origin TEXT'):
        conn.execute(f'ALTER TABLE documents ADD COLUMN {col}')
    root = tmp_path / 'library'
    for did, title, kind in docs:
        folder = root / str(did)
        folder.mkdir(parents=True)
        (folder / 'working.md').write_text(f'the text of {title}', encoding='utf-8')
        (folder / 'thumb.jpg').write_bytes(b'jpg')
        conn.execute("INSERT INTO documents (id, scope, title, kind, source_path, working_path, status, "
                     "created, updated) VALUES (?, 'default', ?, ?, ?, ?, 'ready', '2026-01-01', '2026-01-01')",
                     (did, title, kind, '/elsewhere/watched/' + title if kind == 'image' else None,
                      str(folder / 'working.md')))
        conn.execute("INSERT INTO doc_chunks (doc_id, seq, content, created) VALUES (?, 0, ?, '2026-01-01')",
                     (did, f'the text of {title}'))
        conn.execute("INSERT INTO jobs (doc_id, stage, state) VALUES (?, 'embed', 'pending')", (did,))
        if kind == 'image':
            conn.execute("INSERT INTO img_vectors (doc_id, provider, dim, scale, q) VALUES (?, 'p', 2, 1.0, x'0001')",
                         (did,))
    conn.commit()
    conn.close()
    return path


# ── the counter ──

def test_a_reserved_number_is_never_a_memorys(palace):
    first = _memory('the kettle is on the shelf')
    with pt._get_connection() as conn:
        base = ids.counter(conn.cursor())               # the save's own ledger entry took a number too
        taken = ids.reserve(conn.cursor())
        block = ids.reserve(conn.cursor(), n=5)
        conn.commit()
        assert base >= first and taken == base + 1 and block == taken + 1
        assert ids.counter(conn.cursor()) == block + 4
    nxt = _memory('the kettle is in the cupboard now')
    assert nxt == block + 5, "the next memory lands above everything reserved"


def test_the_counter_works_before_any_memory_exists_and_lands_above_what_it_is_told(palace):
    with pt._get_connection() as conn:
        cur = conn.cursor()
        assert ids.counter(cur) == 0
        assert ids.reserve(cur) == 1
        assert ids.reserve(cur, above=500) == 501, "a library that kept higher numbers than a new palace"
        assert ids.reserve(cur, above=3) == 502, "and never backwards"
        conn.commit()
    assert _memory('first') == 503


def test_two_writers_are_never_given_the_same_number(palace):
    _memory('seed')
    path, got, lock = pt._get_db_path(), [], threading.Lock()

    def work():
        conn = sqlite3.connect(path, timeout=10)
        for _ in range(40):
            n = ids.reserve(conn.cursor())
            conn.commit()
            with lock:
                got.append(n)
        conn.close()
    threads = [threading.Thread(target=work) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(got) == 200 and len(set(got)) == 200


# ── a new document ──

def test_a_new_documents_number_is_not_a_memorys_and_the_next_memory_is_not_its(palace):
    m1 = _memory('one')
    doc, err = lib.import_note('default', 'Tea notes', 'oolong at ninety degrees')
    assert not err and doc > m1
    m2 = _memory('two')
    assert m2 > doc
    with lib.get_connection() as conn:
        assert conn.execute('SELECT numbered, was FROM documents WHERE id = ?', (doc,)).fetchone() == (1, None)
    with pt._get_connection() as conn:
        assert conn.execute('SELECT 1 FROM chunks WHERE id = ?', (doc,)).fetchone() is None
        assert conn.execute('SELECT 1 FROM ledger WHERE id = ?', (doc,)).fetchone() is None


def test_saving_knowledge_then_deleting_that_number_as_a_memory_deletes_nothing(palace):
    """The report. A note saved, `[doc N]` answered, `delete_memory(N)` sent."""
    kept = [_memory(f'memory {i}') for i in range(3)]
    msg, ok = pt.execute('save_memory', {'content': 'the boat is a ketch', 'layer': 'knowledge',
                                         'label': 'Boat'}, None)
    assert ok and '[doc ' in msg
    doc = int(msg.split('[doc ')[1].split(']')[0])
    assert doc not in kept
    out, ok = pt.execute('delete_memory', {'memory_id': doc}, None)
    assert not ok and f'[doc {doc}]' in out, out
    with pt._get_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM chunks').fetchone()[0] == 3


def test_a_library_with_no_palace_beside_it_still_takes_documents(tmp_path, monkeypatch):
    """A test's library alone (nothing in production: the library's path is
    the palace's). The table numbers the document and leaves it unmarked."""
    monkeypatch.setattr(pt, "_db_path", None, raising=False)
    doc, err = lib.import_note('default', 'Alone', 'no palace here')
    assert not err and doc == 1
    with lib.get_connection() as conn:
        assert conn.execute('SELECT numbered FROM documents WHERE id = 1').fetchone() == (None,)


def test_a_palace_that_cannot_be_written_fails_the_save_out_loud(palace, monkeypatch):
    """Never a quiet fallback number: it could be the next memory's."""
    _memory('seed')
    lib.import_note('default', 'First', 'opens the library')

    def locked(cursor, n=1, above=0):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(ids, 'reserve', locked)
    with pytest.raises(sqlite3.OperationalError):
        lib.import_note('default', 'Second', 'while the palace is locked')
    with lib.get_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM documents').fetchone()[0] == 1


# ── the one-time renumber ──

def test_old_documents_move_onto_the_counter_whole_and_memories_keep_their_numbers(palace, tmp_path, monkeypatch):
    memories = [_memory(f'memory {i}') for i in range(4)]            # 1..4: the numbers the old documents also carry
    with pt._get_connection() as conn:
        for did in (1, 2, 3):
            conn.execute("INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                         "VALUES ('document', ?, 'entity', 77, 'mentions', 0.5, '2026-01-01')", (did,))
        conn.execute("INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                     "VALUES ('chunk', 2, 'entity', 77, 'mentions', 0.5, '2026-01-01')")      # memory 2's own link
        conn.commit()
    _old_library(tmp_path, [(1, 'Alpha', 'note'), (2, 'Beta', 'image'), (3, 'Gamma', 'note')])
    _reopen(monkeypatch)

    with lib.get_connection() as conn:
        rows = conn.execute('SELECT id, was, numbered, title, source_path, working_path FROM documents ORDER BY id').fetchall()
        new = [r[0] for r in rows]
        assert [r[1] for r in rows] == [1, 2, 3] and all(r[2] == 1 for r in rows)
        assert [r[3] for r in rows] == ['Alpha', 'Beta', 'Gamma'], "oldest still first"
        assert min(new) > max(memories) and new == list(range(new[0], new[0] + 3))
        for (did, was, _n, title, src, work) in rows:
            assert work == str(tmp_path / 'library' / str(did) / 'working.md')
            assert conn.execute('SELECT content FROM doc_chunks WHERE doc_id = ?', (did,)).fetchone() == (f'the text of {title}',)
            assert conn.execute('SELECT COUNT(*) FROM jobs WHERE doc_id = ?', (did,)).fetchone()[0] == 1
        assert rows[1][4] == '/elsewhere/watched/Beta', "a file outside the library keeps its own path"
        assert conn.execute('SELECT doc_id FROM img_vectors').fetchall() == [(new[1],)]
        assert conn.execute('SELECT COUNT(*) FROM doc_chunks WHERE doc_id IN (1, 2, 3)').fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM doc_renumber').fetchone()[0] == 0, "nothing left to do"
    for did, was in zip(new, (1, 2, 3)):
        assert (tmp_path / 'library' / str(did) / 'thumb.jpg').read_bytes() == b'jpg'
        assert not (tmp_path / 'library' / str(was)).exists()
    with pt._get_connection() as conn:
        assert [r[0] for r in conn.execute('SELECT id FROM chunks ORDER BY id')] == memories, "memories untouched"
        assert sorted(r[0] for r in conn.execute("SELECT src_id FROM edges WHERE src_type = 'document'")) == new
        assert conn.execute("SELECT src_id FROM edges WHERE src_type = 'chunk'").fetchall() == [(2,)]
    assert _memory('after') > max(new), "and the next memory is above them"

    # a second start finds nothing to do
    _reopen(monkeypatch)
    with lib.get_connection() as conn:
        assert [r[0] for r in conn.execute('SELECT id FROM documents ORDER BY id')] == new


def test_an_old_number_still_opens_its_document(palace, tmp_path, monkeypatch):
    """`[doc 2]` in an old chat, an old note, a picture tile kept in history."""
    memories = [_memory(f'memory {i}') for i in range(6)]
    assert memories[0] == 1, "a memory carries the number old document 1 also had"
    _old_library(tmp_path, [(1, 'Alpha', 'note'), (2, 'Beta', 'note')])
    _reopen(monkeypatch)
    with lib.get_connection() as conn:
        new = dict(conn.execute('SELECT was, id FROM documents'))
        assert lib.doc_number(conn, 2) == new[2] and lib.doc_number(conn, new[2]) == new[2]
        assert lib.doc_number(conn, 999) == 999, "a number that was never a document's comes back as it was"
    text, ok = lib.read_document_text('default', 2)
    assert ok and 'the text of Beta' in text and f'[doc {new[2]}]' in text
    text, ok = lib.read_document_text('default', new[1])
    assert ok and 'the text of Alpha' in text
    # memory 1 is still memory 1: the memory verbs never guess a document from an old number
    out, ok = pt.execute('delete_memory', {'memory_id': 1}, None)
    assert ok and 'memory 0' in out


def test_an_old_number_is_no_way_around_what_an_api_key_is_not_shown(palace, tmp_path, monkeypatch):
    """The picture routes open a document by its old number too (a tile kept
    in an old chat). The check that hides a private-model document from an
    API key has to resolve the number the same way, or the old number was a
    door the new one does not have."""
    from plugins.mindpalace.routes import library_routes as routes
    _memory('seed')
    _old_library(tmp_path, [(1, 'Open', 'image'), (2, 'Kept', 'image')])
    conn = sqlite3.connect(tmp_path / 'library.db')
    conn.execute('UPDATE documents SET wr_private = 1 WHERE id = 2')
    conn.commit()
    conn.close()
    _reopen(monkeypatch)
    with lib.get_connection() as conn:
        new = dict(conn.execute('SELECT was, id FROM documents'))
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)
    assert routes._kept(2) is True and routes._kept(new[2]) is True
    assert routes._kept(1) is False and routes._kept(new[1]) is False
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: False)
    assert routes._kept(2) is False, "the person sees their own"


def test_more_documents_than_memories_the_new_numbers_clear_the_old_ones(palace, tmp_path, monkeypatch):
    """A watched folder of thousands beside a handful of memories: a block
    that started at the memory counter would run into documents not moved yet."""
    _memory('only one')
    _old_library(tmp_path, [(n, f'doc{n}', 'note') for n in (1, 2, 3, 40, 41)])
    (tmp_path / 'library' / '90').mkdir()                                  # a deleted document's folder, left behind
    _reopen(monkeypatch)
    with lib.get_connection() as conn:
        rows = conn.execute('SELECT id, was FROM documents ORDER BY id').fetchall()
    assert [w for _i, w in rows] == [1, 2, 3, 40, 41]
    assert rows[0][0] == 91, "above the memory counter, every old number and every folder name"
    assert (tmp_path / 'library' / '90').is_dir() and not any(tmp_path.joinpath('library', str(i)).exists() for i in (1, 2, 3, 40, 41))


def test_a_start_after_a_crash_finishes_the_links_and_the_folders(palace, tmp_path, monkeypatch):
    """The library's rows moved and the process died before the palace's links
    and the folders followed: the to-do rows carry it over."""
    _memory('seed')
    with pt._get_connection() as conn:
        conn.execute("INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                     "VALUES ('document', 1, 'entity', 5, 'mentions', 0.5, '2026-01-01')")
        conn.commit()
    _old_library(tmp_path, [(1, 'Alpha', 'note')])
    finish = lib._finish_renumber
    monkeypatch.setattr(lib, '_finish_renumber', lambda conn: None)       # the crash: nothing after the rows
    _reopen(monkeypatch)
    with lib.get_connection() as conn:
        new = conn.execute('SELECT id FROM documents').fetchone()[0]
        assert conn.execute('SELECT old_id, edges, folder FROM doc_renumber').fetchall() == [(1, 0, 0)]
    assert (tmp_path / 'library' / '1').is_dir()
    text, ok = lib.read_document_text('default', new)
    assert ok, "its rows are whole meanwhile"

    monkeypatch.setattr(lib, '_finish_renumber', finish)                  # the next start
    _reopen(monkeypatch)
    with lib.get_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM doc_renumber').fetchone()[0] == 0
    assert (tmp_path / 'library' / str(new) / 'working.md').exists() and not (tmp_path / 'library' / '1').exists()
    with pt._get_connection() as conn:
        assert conn.execute("SELECT src_id FROM edges WHERE src_type = 'document'").fetchall() == [(new,)]


def test_a_document_an_older_version_made_after_a_rollback_is_moved_on_return(palace, tmp_path, monkeypatch):
    """The older version numbers a document max+1 by its own table, a number
    the counter may hand to the next memory. It carries no mark, so the next
    start with this version moves it."""
    _memory('seed')
    numbered, _ = lib.import_note('default', 'Ours', 'made by this version')
    with lib.get_connection() as conn:
        conn.execute("INSERT INTO documents (scope, title, kind, status, created, updated) "
                     "VALUES ('default', 'Theirs', 'note', 'ready', '2026-01-02', '2026-01-02')")
        theirs = conn.execute('SELECT MAX(id) FROM documents').fetchone()[0]
        conn.commit()
    assert theirs == numbered + 1
    clash = _memory('the next memory')                                    # the counter knows nothing of `theirs`
    assert clash == theirs, "this is the overlap the older version brings back"
    _reopen(monkeypatch)
    with lib.get_connection() as conn:
        rows = dict(conn.execute('SELECT title, id FROM documents'))
        assert rows['Ours'] == numbered, "what was numbered stays"
        assert rows['Theirs'] > clash and conn.execute(
            'SELECT was, numbered FROM documents WHERE title = ?', ('Theirs',)).fetchone() == (theirs, 1)


def test_a_renumber_that_cannot_run_leaves_the_library_open_and_whole(palace, tmp_path, monkeypatch):
    _memory('seed')
    _old_library(tmp_path, [(1, 'Alpha', 'note')])

    def locked(cursor, n=1, above=0):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(ids, 'reserve', locked)
    _reopen(monkeypatch)
    text, ok = lib.read_document_text('default', 1)
    assert ok and 'the text of Alpha' in text, "served under its old number this once"
    with lib.get_connection() as conn:
        assert conn.execute('SELECT id, numbered FROM documents').fetchall() == [(1, None)]


# ── every verb knows what the number is ──

def test_a_goals_number_given_to_the_memory_verbs_changes_nothing(palace):
    """A goal, its subtasks and its notes share the memory counter and the
    memory verbs took them: delete_memory removed the goal alone and left its
    subtasks shown by no list."""
    msg, ok = gt._create('default', 'Get the boat fund started')
    assert ok
    goal = int(msg.split('[')[1].split(']')[0])
    msg, ok = gt._create('default', 'Open the account', parent_id=goal)
    assert ok
    out, ok = pt.execute('delete_memory', {'memory_id': goal}, None)
    assert not ok and 'is a goal' in out and f'delete_goal(goal_id={goal})' in out
    out, ok = pt.execute('update_memory', {'memory_id': goal, 'content': 'Sink the boat'}, None)
    assert not ok and 'is a goal' in out and 'update_goal' in out
    listing, ok = gt._list('default')
    assert ok and 'Get the boat fund started' in listing and 'Open the account' in listing


# ── the ledger: shown as [N] like a memory, and on the same counter now ──

from plugins.mindpalace.tools import ledger as lg


def _old_ledger(conn, rows):
    """Entries as the version before this wrote them: numbered by the ledger's
    own counter, no mark. rows = [(id, action, target, parent_id, summary)]."""
    for rid, action, target, parent, summary in rows:
        conn.execute("INSERT INTO ledger (id, ts, scope, actor, action, layer, target, summary, parent_id, wr_private) "
                     "VALUES (?, ?, 'default', 'sapphire', ?, 'events', ?, ?, ?, 0)",
                     (rid, f'2026-01-01T00:00:{rid:02d}', action, target, summary, parent))


def _reopen_palace(monkeypatch):
    """The palace as a fresh process finds it: its open block runs again."""
    monkeypatch.setattr(pt, '_stores', {}, raising=False)


def test_a_new_ledger_entry_and_a_memory_never_share_a_number(palace):
    m1 = _memory('the kettle')                      # the save writes its own ledger entry too
    with pt._get_connection() as conn:
        entries = [r[0] for r in conn.execute('SELECT id FROM ledger ORDER BY id')]
        memories = {r[0] for r in conn.execute('SELECT id FROM chunks')}
        assert entries and not (set(entries) & memories)
        assert conn.execute('SELECT COUNT(*) FROM ledger WHERE numbered IS NULL').fetchone()[0] == 0
    rid = lg.record('default', 'user', 'noted', target=entries[0], parent_id=entries[0], summary='a reason')
    m2 = _memory('the cupboard')
    assert rid > max(entries) and m2 > rid and m1 not in entries


def test_record_answers_with_the_number_it_gave_not_the_cursors_last_row(palace):
    _memory('seed')
    with pt._get_connection() as conn:
        cur = conn.cursor()
        rid = lg.record('default', 'user', 'edited', target=1, summary='x', cursor=cur)
        cur.execute("INSERT INTO palace_kv (key, value) VALUES ('probe', '1')")      # another insert on the same cursor
        conn.commit()
        assert conn.execute('SELECT summary FROM ledger WHERE id = ?', (rid,)).fetchone() == ('x',)


def test_the_old_ledger_moves_onto_the_counter_in_order_with_what_points_at_it(palace, monkeypatch):
    memories = [_memory(f'memory {i}') for i in range(3)]
    with pt._get_connection() as conn:
        conn.execute('DELETE FROM ledger')                                 # only the old version's entries below
        _old_ledger(conn, [
            (1, 'saved', str(memories[0]), None, f'saved [{memories[0]}]'),        # target = a MEMORY's number: stays
            (2, 'pass', 'run', None, 'a librarian pass'),
            (3, 'merged', str(memories[1]), 2, 'a child of the pass'),
            (4, 'report', '2', 2, 'the after-action'),                             # target = an ENTRY: moves
            (5, 'noted', '1', 1, 'why I saved it'),
            (6, 'reverted', '2', None, 'reverted run [2]: 1 item'),
            (7, 'saved', 'Krem', None, 'an entity by name'),
        ])
        conn.commit()
    _reopen_palace(monkeypatch)
    with pt._get_connection() as conn:
        rows = conn.execute('SELECT id, was, numbered, action, target, parent_id FROM ledger ORDER BY id').fetchall()
        new = {r[1]: r[0] for r in rows}
        assert [r[1] for r in rows] == [1, 2, 3, 4, 5, 6, 7], "oldest first, as before"
        assert all(r[2] == 1 for r in rows) and min(new.values()) > max(memories)
        assert not (set(new.values()) & set(range(1, 8))), "no new number is an old one"
        by_old = {r[1]: r for r in rows}
        assert by_old[1][4] == str(memories[0]) and by_old[3][4] == str(memories[1]), "a memory's number is left alone"
        assert by_old[7][4] == 'Krem' and by_old[2][4] == 'run'
        assert by_old[3][5] == new[2] and by_old[4][5] == new[2] and by_old[5][5] == new[1]
        assert by_old[4][4] == str(new[2]) and by_old[5][4] == str(new[1]) and by_old[6][4] == str(new[2])
        assert [r[0] for r in conn.execute('SELECT id FROM chunks ORDER BY id')] == memories, "memories untouched"
        # an old number still opens its entry, and says so
        text, shown = lg.detail_block(conn.cursor(), 'default', [2])
        assert shown == 1 and f'[{new[2]}]' in text and '(was [2])' in text and 'the after-action' in text
    assert _memory('after') > max(new.values())
    _reopen_palace(monkeypatch)                                            # a second start finds nothing to do
    with pt._get_connection() as conn:
        assert {r[0]: r[1] for r in conn.execute('SELECT was, id FROM ledger WHERE was IS NOT NULL')} == new


def test_more_ledger_entries_than_memories_the_new_numbers_clear_the_old(palace, monkeypatch):
    """The usual case: every change is an entry, so the ledger's own numbers
    run far past the memory counter."""
    _memory('only one')
    with pt._get_connection() as conn:
        conn.execute('DELETE FROM ledger')
        _old_ledger(conn, [(n, 'saved', '1', None, f'entry {n}') for n in (10, 40, 90)])
        conn.commit()
    _reopen_palace(monkeypatch)
    with pt._get_connection() as conn:
        assert conn.execute('SELECT was, id FROM ledger ORDER BY id').fetchall() == [(10, 91), (40, 92), (90, 93)]


def test_a_ledger_number_given_to_delete_memory_deletes_nothing_and_says_what_it_is(palace):
    kept = _memory('the kettle')
    with pt._get_connection() as conn:
        entry = conn.execute('SELECT MAX(id) FROM ledger').fetchone()[0]
    out, ok = pt.execute('delete_memory', {'memory_id': entry}, None)
    assert not ok and 'ledger entry' in out and f'read_ledger(id={entry})' in out
    out, ok = pt.execute('update_memory', {'memory_id': entry, 'content': 'x'}, None)
    assert not ok and 'ledger entry' in out
    with pt._get_connection() as conn:
        assert conn.execute('SELECT id FROM chunks').fetchall() == [(kept,)]


def test_a_ledger_that_cannot_be_renumbered_is_left_whole_and_the_palace_still_opens(palace, monkeypatch):
    m = _memory('seed')
    with pt._get_connection() as conn:
        conn.execute('DELETE FROM ledger')
        _old_ledger(conn, [(1, 'saved', str(m), None, 'old entry')])
        conn.commit()
    real = ids.reserve

    def broken(cursor, n=1, above=0):
        if n > 1 or above == 1:                     # the renumber's own reservation
            raise sqlite3.OperationalError('disk I/O error')
        return real(cursor, n, above)
    monkeypatch.setattr(ids, 'reserve', broken)
    _reopen_palace(monkeypatch)
    with pt._get_connection() as conn:
        assert conn.execute('SELECT id, numbered FROM ledger').fetchall() == [(1, None)], "undone alone"
        assert conn.execute('SELECT id FROM chunks').fetchall() == [(m,)]
    monkeypatch.setattr(ids, 'reserve', real)
    nxt = _memory('her memory still opens and saves')
    with pt._get_connection() as conn:
        newest = conn.execute('SELECT MAX(id) FROM ledger').fetchone()[0]
        assert newest > 1 and newest != nxt, "a new entry still lands above the old ones and beside no memory"
