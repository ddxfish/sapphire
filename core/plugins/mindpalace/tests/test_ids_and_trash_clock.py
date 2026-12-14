"""2.18 stage B1 and B3: one number names one thing after a bad day too, and the
trash does not trust the wall clock.

B1. (a) `delete_document(12)` where 12 is the number a document HAD and a
memory HAS trashed the document and said so. A current number beats an old
one: it refuses and names the document's number now. (b) The counter is the
memory file's own, so a memory file made new (or restored older) beside a
library that kept its documents numbered below them: as a store opens the
counter is raised above every number in use. (c) "Delete for good" on a
trashed document's card removed the trashed MEMORY of the same number when a
counter had once started over: the page now says which card was clicked.

B3. A backup older than 30 days, restored to get back what was deleted, had
its whole trash removed at the first open. A store not swept for more than 3
days removes nothing for 7; and nothing leaves a trash for good without a
ledger line (numbers, who, why: never words).

Package-path imports on purpose (never re-import a plugin module in a test).
"""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import core.chat.function_manager as fm
from plugins.mindpalace.routes import library_routes, trash_routes
from plugins.mindpalace.tools import ids
from plugins.mindpalace.tools import library as lib
from plugins.mindpalace.tools import library_tools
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
    monkeypatch.setattr(pt, "_backfill_done", True, raising=False)
    monkeypatch.setattr(pt, "_get_embedder", lambda: _NoEmbedder(), raising=False)
    monkeypatch.setattr(pt, "_get_current_scope", lambda: "default")
    return pt


def _memory(text):
    msg, ok = pt.execute('save_memory', {'content': text}, None)
    assert ok, msg
    with pt._get_connection() as conn:
        return conn.execute('SELECT MAX(id) FROM chunks').fetchone()[0]


def _note(title, text):
    doc, err = lib.import_note('default', title, text)
    assert doc and not err, err
    folder = lib.sources_dir() / str(doc)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'original.txt').write_text(text, encoding='utf-8')
    return doc


def _ids(table='chunks'):
    with pt._get_connection() as conn:
        return [r[0] for r in conn.execute(f'SELECT id FROM {table} ORDER BY id')]


def _doc_ids(table='documents'):
    with lib.get_connection() as conn:
        return [r[0] for r in conn.execute(f'SELECT id FROM {table} ORDER BY id')]


def _new_run(monkeypatch):
    monkeypatch.setattr(pt, '_stores', {}, raising=False)
    monkeypatch.setattr(lib, '_states', {})


def _ledger(action='deleted'):
    with pt._get_connection() as conn:
        return conn.execute('SELECT scope, actor, layer, summary, detail FROM ledger WHERE action = ? ORDER BY id',
                            (action,)).fetchall()


def _stamp(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec='seconds')


# ── B1 (a): a current number beats an old one ──

def test_delete_document_by_an_old_number_that_is_a_memory_now_refuses_and_names_both(palace):
    mem = _memory('the kettle lives on the shelf')
    doc = _note('Renumbered', 'it used to carry the memory\'s number')
    with lib.get_connection() as conn:
        conn.execute('UPDATE documents SET was = ? WHERE id = ?', (mem, doc))
        conn.commit()
    out, ok = library_tools.execute('delete_document', {'document_id': mem}, None)
    assert not ok and f"[{mem}] is a memory's number now" in out
    assert f'[doc {doc}]' in out and f'delete_document(document_id={doc})' in out and 'Nothing was changed' in out
    assert _doc_ids() == [doc] and _doc_ids('documents_trash') == [] and _ids() == [mem]
    # the number it has now is never refused, and the memory verb means the memory
    out, ok = library_tools.execute('delete_document', {'document_id': doc}, None)
    assert ok and _doc_ids('documents_trash') == [doc]
    out, ok = pt.execute('delete_memory', {'memory_id': mem}, None)
    assert ok and _ids('chunks_trash') == [mem]


def test_an_old_number_nobody_has_now_still_opens_and_trashes_its_document(palace):
    doc = _note('Renumbered', 'its old number is free')
    with lib.get_connection() as conn:
        conn.execute('UPDATE documents SET was = 4000 WHERE id = ?', (doc,))
        conn.commit()
    out, ok = library_tools.execute('delete_document', {'document_id': 4000}, None)
    assert ok and f'[doc {doc}]' in out and _doc_ids('documents_trash') == [doc]


def test_a_palace_that_cannot_be_asked_never_picks(palace, monkeypatch):
    doc = _note('Renumbered', 'cannot tell')
    with lib.get_connection() as conn:
        conn.execute('UPDATE documents SET was = 4000 WHERE id = ?', (doc,))
        conn.commit()
    real = pt._get_connection
    monkeypatch.setattr(pt, '_get_connection', lambda: (_ for _ in ()).throw(sqlite3.OperationalError('database is locked')))
    out, ok = lib.remove_document('default', 4000)
    monkeypatch.setattr(pt, '_get_connection', real)
    assert not ok and f'[doc {doc}]' in out and _doc_ids() == [doc]
    assert 'could not be checked' in out and "memory's number now." not in out, "it does not say what it does not know"


# ── B1 (b): the counter ──

def test_a_memory_file_made_new_beside_her_library_numbers_above_it(palace, tmp_path, monkeypatch):
    for i in range(3):
        _memory(f'memory {i}')
    live, trashed = _note('Kept', 'a document she kept'), _note('Trashed', 'one in the trash')
    library_routes.delete_document(did=trashed, query={'scope': 'default'})
    (lib.sources_dir() / '9000').mkdir()                      # a folder a document left behind long ago
    top = max(live, trashed, 9000)
    for suffix in ('', '-wal', '-shm'):                         # her memory file is gone ...
        (tmp_path / f'mind.db{suffix}').unlink(missing_ok=True)
    _new_run(monkeypatch)
    # ... and a new one is made on the person's word only (never by itself: test_open_path.py)
    assert not pt._ensure_db() and pt.store_state()['missing']
    assert pt.store_start_empty()['open'] is True
    first = _memory('the first memory of the new file')
    assert first > top, f"memory {first} took a number the library has ({top})"
    doc = _note('New', 'a new document')
    assert doc > first and doc not in (live, trashed, 9000)
    assert (lib.sources_dir() / str(trashed)).exists(), "the trashed document's folder was not written over"
    assert trash_routes.restore(tid=trashed)['restored'] == [trashed] and sorted(_doc_ids()) == sorted([live, trashed, doc])


def test_the_library_seeds_the_counter_when_it_is_the_one_that_opens_later(palace, monkeypatch):
    _memory('one')
    doc = _note('Kept', 'a document')
    with lib.get_connection() as conn:
        conn.execute('UPDATE documents SET id = 7000 WHERE id = ?', (doc,))       # a library put in place from elsewhere
        conn.commit()
    monkeypatch.setattr(lib, '_states', {})
    monkeypatch.setattr(pt, '_numbers_beside', lambda p: 0)    # the palace could not read it as it opened
    monkeypatch.setattr(pt, '_stores', {}, raising=False)
    with pt._get_connection() as conn:
        assert ids.counter(conn.cursor()) < 7000
    with lib.get_connection():
        pass
    with pt._get_connection() as conn:
        assert ids.counter(conn.cursor()) >= 7000
    assert _memory('two') > 7000


def test_the_seed_never_lowers_the_counter_and_a_sound_store_is_left_alone(palace, monkeypatch):
    a = _memory('one')
    with pt._get_connection() as conn:
        cur = conn.cursor()
        before = ids.counter(cur)
        assert ids.seed(cur, 0) == before and ids.seed(cur, before - 1) == before
        assert ids.seed(cur, before + 10) == before + 10
        conn.commit()
    _new_run(monkeypatch)
    assert _memory('two') == before + 11 and a < before + 11


def test_a_new_document_never_lands_on_a_trashed_ones_number(palace, monkeypatch):
    trashed = _note('Trashed', 'in the trash')
    library_routes.delete_document(did=trashed, query={'scope': 'default'})
    with pt._get_connection() as conn:                          # the counter fell behind (an older memory file restored)
        conn.execute("UPDATE sqlite_sequence SET seq = 0 WHERE name = 'chunks'")
        conn.commit()
    assert _note('New', 'a new one') > trashed


# ── B1 (c): the page says which card ──

def test_delete_for_good_on_a_documents_card_leaves_the_memory_of_the_same_number(palace):
    mem, doc = _memory('a memory in the trash'), _note('A document', 'in the trash too')
    pt.execute('delete_memory', {'memory_id': mem}, None)
    library_routes.delete_document(did=doc, query={'scope': 'default'})
    with lib.get_connection() as conn:                          # what a counter that started over once left behind
        conn.execute('UPDATE documents_trash SET id = ? WHERE id = ?', (mem, doc))
        conn.execute('UPDATE doc_chunks_trash SET doc_id = ? WHERE doc_id = ?', (mem, doc))
        conn.commit()
    assert trash_routes.delete_for_good(tid=mem, query={'kind': 'document'}) == {'success': True, 'removed': 1}
    assert _ids('chunks_trash') == [mem] and _doc_ids('documents_trash') == []
    assert trash_routes.restore(tid=mem, body={'kind': 'document'})[1] == 404
    assert trash_routes.restore(tid=mem, body={'kind': 'memory'})['restored'] == [mem]


def test_the_page_sends_the_kind_with_both_buttons():
    from pathlib import Path
    js = (Path(pt.__file__).resolve().parents[4] / 'interfaces/web/static/views/palace/memories.js').read_text(encoding='utf-8')
    assert js.count("data-kind=\"${r.layer === 'document' ? 'document' : 'memory'}\"") == 2
    assert "`trash/${btn.dataset.id}?kind=${btn.dataset.kind}`, 'DELETE'" in js
    assert "`trash/${btn.dataset.id}/restore`, 'POST', { kind: btn.dataset.kind }" in js


# ── B3: the clock ──

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
ISO = lambda t: t.isoformat(timespec='seconds')


def test_the_hold_rule():
    day = timedelta(days=1)
    cap = NOW + 7 * day
    assert trash.hold_until(None, None, False, NOW) is None, "a new, empty trash: nothing to hold"
    assert trash.hold_until(None, None, True, NOW) == cap, "rows from before the stamps: the update, or a backup of then"
    assert trash.hold_until(ISO(NOW - 2 * day), '', True, NOW) is None, "swept the day before yesterday: she was running"
    assert trash.hold_until(ISO(NOW - 4 * day), '', True, NOW) == cap, "away four days"
    assert trash.hold_until(ISO(NOW - 400 * day), '', False, NOW) == cap, "a backup from last year"
    assert trash.hold_until(ISO(NOW - day), ISO(NOW + 5 * day), True, NOW) == NOW + 5 * day, "a hold stands until it ends"
    assert trash.hold_until(ISO(NOW - day), ISO(NOW - day), True, NOW) is None, "and ends"
    assert trash.hold_until(ISO(NOW + 900 * day), ISO(NOW + 907 * day), True, NOW) == cap, \
        "the clock jumped ahead and came back: the hold is a week, not years"
    assert trash.hold_until(ISO(NOW + day), '', True, NOW) is None, "a clock that moved back holds nothing"
    assert trash.hold_until('not a date', 'nor this', True, NOW) == cap, "stamps that cannot be read = never swept"
    assert trash.hold_until(ISO(NOW - 9 * day), '', True, NOW, vouched=True) is None, \
        "nine days with nobody asking, and this process was running all the while: not away"
    assert trash.hold_until(None, None, True, NOW, vouched=True) == cap, "no stamp is no stamp, whoever vouches"


def test_a_process_vouches_only_for_time_its_two_clocks_agree_on(monkeypatch):
    import time as _time
    from types import SimpleNamespace
    st = SimpleNamespace(swept_at=None)
    assert trash.vouch(st) is False and st.swept_at is not None, "its first sweep: nothing to vouch with"
    assert trash.vouch(st) is True
    mono, wall = _time.monotonic(), _time.time()
    st.swept_at = (mono - 9 * 86400, wall - 9 * 86400, None)
    assert trash.vouch(st) is True, "nine idle days, stopwatch and clock agree"
    st.swept_at = (mono - 60, wall - 9 * 86400, None)
    assert trash.vouch(st) is False, "the clock says nine days, the stopwatch a minute: a clock that jumped, or a machine that slept"
    st.swept_at = (mono - 9 * 86400, wall - 60, None)
    assert trash.vouch(st) is False
    # and only for the FILE it swept: the stamp on the file must be the one this process wrote
    st.swept_at = None
    assert trash.vouch(st, on_file='2026-12-01T00:00:00+00:00', writing='A') is False
    assert trash.vouch(st, on_file='A', writing='B') is True, "the file holds what the last sweep wrote"
    assert trash.vouch(st, on_file='2026-11-01T00:00:00+00:00', writing='C') is False, "another file stands there now"
    assert trash.vouch(st, on_file='B', writing='D') is False, "and not the one before it either"


def test_an_install_used_once_a_week_still_empties_its_trash(palace):
    """The re-check scout: a sweep ran only at open, on her tool calls and on the trash
    page, so a week with no tool call read as a week away and re-armed the hold for ever."""
    import time as _time
    old = _memory('long gone')
    pt.execute('delete_memory', {'memory_id': old}, None)
    st = pt._store()
    with pt._get_connection() as conn:
        conn.execute('UPDATE chunks_trash SET trashed_at = ?', (_stamp(40),))
        conn.execute("UPDATE palace_kv SET value = ? WHERE key = 'trash_swept'", (_stamp(8),))
        conn.commit()
    st.swept_at = (_time.monotonic() - 8 * 86400, _time.time() - 8 * 86400, _stamp(8))     # this process swept it eight days ago
    st.next_sweep = 0.0
    pt.trash_tick()
    assert _ids('chunks_trash') == [], "eight quiet days are not eight days away"
    # the same eight days with NO word from this process (a new one): held
    pt.execute('delete_memory', {'memory_id': _memory('another')}, None)
    with pt._get_connection() as conn:
        conn.execute('UPDATE chunks_trash SET trashed_at = ?', (_stamp(40),))
        conn.execute("UPDATE palace_kv SET value = ? WHERE key = 'trash_swept'", (_stamp(8),))
        conn.commit()
    st.swept_at = None
    st.next_sweep = 0.0
    pt.trash_tick()
    assert len(_ids('chunks_trash')) == 1


def test_a_memory_file_put_back_by_hand_while_she_runs_keeps_its_trash(palace):
    """An older backup of mind.db copied into place while Sapphire runs (to get
    back what was deleted), then "check again". The process HAD swept before,
    so it vouched for the gap, and the restored file's trash was emptied at
    that first open (hunt 2026-12-13; the ruling of 2026-12-11 forbids it).
    It vouches only for the file whose stamp it wrote."""
    import time as _time
    pt.execute('delete_memory', {'memory_id': _memory('deleted long ago')}, None)
    st = pt._store()
    st.next_sweep = 0.0
    pt.trash_tick()                                                      # this process sweeps: it holds a mark now
    assert st.swept_at and len(_ids('chunks_trash')) == 1
    with pt._get_connection() as conn:                                   # the file a backup of eight days ago holds
        conn.execute('UPDATE chunks_trash SET trashed_at = ?', (_stamp(40),))
        conn.execute("UPDATE palace_kv SET value = ? WHERE key = 'trash_swept'", (_stamp(8),))
        conn.execute("UPDATE palace_kv SET value = '' WHERE key = 'trash_hold'")
        conn.commit()
    st.swept_at = (_time.monotonic() - 3600, _time.time() - 3600, st.swept_at[2])    # an hour ago, both clocks agreeing
    st.next_sweep = 0.0
    pt.trash_tick()
    assert len(_ids('chunks_trash')) == 1, "the restored file's trash was emptied past its hold"
    with pt._get_connection() as conn:
        assert conn.execute("SELECT value FROM palace_kv WHERE key = 'trash_hold'").fetchone()[0], "and it is held, in words on the page"


def test_a_library_file_put_back_by_hand_while_she_runs_keeps_its_trash(palace):
    """The same for library.db, which has no close and reopen at all: the next
    sweep met the swapped file vouched, removed its old rows and their folders."""
    import time as _time
    doc = _note('Old', 'deleted long before the backup')
    library_routes.delete_document(did=doc, query={'scope': 'default'})
    lib.trash_sweep_now()                                                # this process sweeps: it holds a mark now
    st = lib._state()
    assert st.swept_at and _doc_ids('documents_trash') == [doc]
    with lib.get_connection() as conn:                                   # the file a backup of eight days ago holds
        conn.execute('UPDATE documents_trash SET trashed_at = ?', (_stamp(40),))
        conn.execute("UPDATE lib_meta SET value = ? WHERE key = 'trash_swept'", (_stamp(8),))
        conn.execute("UPDATE lib_meta SET value = '' WHERE key = 'trash_hold'")
        conn.commit()
    st.swept_at = (_time.monotonic() - 3600, _time.time() - 3600, st.swept_at[2])
    lib.trash_sweep_now()
    assert _doc_ids('documents_trash') == [doc] and (lib.sources_dir() / str(doc)).exists(), \
        "the restored file's trash was emptied past its hold"
    # the file this process swept itself, eight quiet days ago: not held (an install used once a week)
    with lib.get_connection() as conn:
        conn.execute("UPDATE lib_meta SET value = ? WHERE key = 'trash_swept'", (_stamp(8),))
        conn.execute("UPDATE lib_meta SET value = '' WHERE key = 'trash_hold'")
        conn.commit()
    st.swept_at = (_time.monotonic() - 8 * 86400, _time.time() - 8 * 86400, _stamp(8))
    lib.trash_sweep_now()
    assert _doc_ids('documents_trash') == []


def test_the_sweeps_ledger_line_at_open_takes_a_number_above_the_library(palace, monkeypatch):
    """The open swept (and wrote its ledger line) BEFORE the counter was seeded."""
    old = _memory('long gone')
    doc = _note('Kept', 'a document')
    pt.execute('delete_memory', {'memory_id': old}, None)
    with lib.get_connection() as conn:
        conn.execute('UPDATE documents SET id = 7000 WHERE id = ?', (doc,))
        conn.commit()
    with pt._get_connection() as conn:                          # an older memory file, put back yesterday
        conn.execute('UPDATE chunks_trash SET trashed_at = ?', (_stamp(40),))
        conn.execute("UPDATE palace_kv SET value = ? WHERE key = 'trash_swept'", (_stamp(1),))
        conn.execute("UPDATE sqlite_sequence SET seq = (SELECT MAX(id) FROM ledger) WHERE name = 'chunks'")
        conn.commit()
    _new_run(monkeypatch)
    with pt._get_connection() as conn:
        line = conn.execute("SELECT id, summary FROM ledger WHERE summary LIKE 'removed for good%' ORDER BY id DESC").fetchone()
    assert line and line[0] > 7000, line


def test_a_documents_folder_goes_only_after_the_removal_is_committed(palace):
    doc = _note('Old', 'its file is the only copy')
    library_routes.delete_document(did=doc, query={'scope': 'default'})
    folder = lib.sources_dir() / str(doc)
    with lib.get_connection() as conn:
        dirs = lib._trash_purge(conn, [doc])
        assert folder.exists() and dirs == [folder], "inside the transaction nothing on disk is touched"
        conn.rollback()                                         # the commit failed
    assert _doc_ids('documents_trash') == [doc] and folder.exists(), "the row is back, and so is its file"
    assert lib.purge_trashed(doc_id=doc, by='user') == 1 and not folder.exists()


def test_a_restored_old_backup_keeps_its_trash_for_a_week(palace, monkeypatch):
    mem, doc = _memory('deleted long before the backup'), _note('Old', 'deleted long before the backup')
    pt.execute('delete_memory', {'memory_id': mem}, None)
    library_routes.delete_document(did=doc, query={'scope': 'default'})
    with pt._get_connection() as conn:                          # the files as a 40-day-old backup holds them
        conn.execute('UPDATE chunks_trash SET trashed_at = ?', (_stamp(70),))
        conn.execute("UPDATE palace_kv SET value = ? WHERE key = 'trash_swept'", (_stamp(40),))
        conn.commit()
    with lib.get_connection() as conn:
        conn.execute('UPDATE documents_trash SET trashed_at = ?', (_stamp(70),))
        conn.execute("UPDATE lib_meta SET value = ? WHERE key = 'trash_swept'", (_stamp(40),))
        conn.commit()
    _new_run(monkeypatch)
    assert _ids('chunks_trash') == [mem] and _doc_ids('documents_trash') == [doc], "the first open removed nothing"
    out = trash_routes.list_trash(query={'scope': 'default'})
    assert {r['id'] for r in out['trash']} == {mem, doc} and out['held_days'] == 7
    assert all(r['days_left'] == 7 for r in out['trash']), "never 'gone today' while it is held"
    assert (lib.sources_dir() / str(doc)).exists()
    assert trash_routes.restore(tid=mem, body={'kind': 'memory'})['restored'] == [mem], "and the person takes it back"

    # the week ends: what is past its days goes, with a ledger line
    past = ISO(datetime.now(timezone.utc) - timedelta(hours=1))
    with lib.get_connection() as conn:
        conn.execute("UPDATE lib_meta SET value = ? WHERE key = 'trash_hold'", (past,))
        conn.commit()
    assert trash_routes.list_trash(query={'scope': 'default'})['held_days'] == 7, "each store keeps its own hold"
    with pt._get_connection() as conn:
        conn.execute("UPDATE palace_kv SET value = ? WHERE key = 'trash_hold'", (past,))
        conn.commit()
    out = trash_routes.list_trash(query={'scope': 'default'})
    assert out['trash'] == [] and out['held_days'] == 0 and not (lib.sources_dir() / str(doc)).exists()
    line = _ledger()[-1]
    assert line[:3] == ('default', 'system', 'knowledge') and f'[{doc}]' in line[3] and '30 days in the trash' in line[3]
    assert 'deleted long before' not in line[3] and 'deleted long before' not in (line[4] or '')


def test_while_she_runs_the_trash_empties_on_its_days_as_before(palace):
    old, young = _memory('long gone'), _memory('recently gone')
    for mid in (old, young):
        pt.execute('delete_memory', {'memory_id': mid}, None)
    with pt._get_connection() as conn:
        conn.execute('UPDATE chunks_trash SET trashed_at = ? WHERE id = ?', (_stamp(31), old))
        conn.commit()
    assert [r['id'] for r in trash_routes.list_trash(query={'scope': 'default'})['trash']] == [young]
    gone = [row for row in _ledger() if 'removed for good from the trash' in row[3]]
    assert len(gone) == 1 and gone[0][1] == 'system' and f'[{old}]' in gone[0][3] and 'long gone' not in gone[0][3]


def test_the_tick_sweeps_both_stores_and_only_when_it_is_time(palace, monkeypatch):
    mem, doc = _memory('long gone'), _note('Old', 'long gone')
    pt.execute('delete_memory', {'memory_id': mem}, None)
    library_routes.delete_document(did=doc, query={'scope': 'default'})
    with pt._get_connection() as conn:
        conn.execute('UPDATE chunks_trash SET trashed_at = ?', (_stamp(31),))
        conn.commit()
    with lib.get_connection() as conn:
        conn.execute('UPDATE documents_trash SET trashed_at = ?', (_stamp(31),))
        conn.commit()
    st = pt._store()
    assert st.next_sweep > 0
    pt.trash_tick()
    assert _ids('chunks_trash') == [mem], "not time yet: her tool call pays two comparisons"
    st.next_sweep = 0.0
    pt.trash_tick()
    assert _ids('chunks_trash') == [] and _doc_ids('documents_trash') == []
    assert st.next_sweep > pt.SWEEP_EVERY_S / 2
    monkeypatch.setattr(trash, 'sweep', lambda cursor: 1 / 0)
    st.next_sweep = 0.0
    pt.trash_tick()                                             # a sweep that fails is never her tool's error


def test_her_tools_doors_call_the_tick():
    import inspect
    from plugins.mindpalace.tools import self_tools
    assert 'trash_tick()' in inspect.getsource(pt.execute) and 'pt.trash_tick()' in inspect.getsource(self_tools.execute)


# ── B3: every removal for good is a ledger line ──

def test_the_persons_delete_for_good_and_empty_are_ledger_lines(palace):
    a, b, c = _memory('first words'), _memory('second words'), _memory('third words')
    doc = _note('A document', 'document words')
    for mid in (a, b, c):
        pt.execute('delete_memory', {'memory_id': mid}, None)
    library_routes.delete_document(did=doc, query={'scope': 'default'})
    before = len(_ledger())
    assert trash_routes.delete_for_good(tid=a, query={'kind': 'memory'}) == {'success': True, 'removed': 1}
    assert trash_routes.empty(body={'scope': 'default'}) == {'success': True, 'removed': 3}
    lines = _ledger()[before:]
    assert [(row[1], row[2]) for row in lines] == [('user', 'events'), ('user', 'events'), ('user', 'knowledge')]
    assert f'[{a}]' in lines[0][3] and 'deleted for good' in lines[0][3]
    assert f'[{b}], [{c}]' in lines[1][3] and 'the trash was emptied' in lines[1][3] and '2 memory rows' in lines[1][3]
    assert f'[{doc}]' in lines[2][3] and '1 document ' in lines[2][3]
    assert not any('words' in (row[3] or '') + (row[4] or '') for row in lines), "numbers, who and why: never a row's words"


def test_a_purge_nobody_is_named_for_writes_no_line(palace):
    """`by` None: a caller whose own act ends the scope's ledger too (a line would be written and removed)."""
    mid = _memory('going with its scope')
    pt.execute('delete_memory', {'memory_id': mid}, None)
    with pt._get_connection() as conn:
        cur = conn.cursor()
        before = cur.execute('SELECT COUNT(*) FROM ledger').fetchone()[0]
        assert trash.purge(cur, scope='default') == 1
        assert cur.execute('SELECT COUNT(*) FROM ledger').fetchone()[0] == before
