"""Her memory never starts empty by itself (2.18 stage B2; Krem's ruling "B then C").

Before: a failed integrity check at open moved mind.db aside and built an
EMPTY one in its place, on damage a rebuild of the indexes would have fixed
too. She went on writing into the empty file. Now:
 - damage that is ONLY in the indexes (an index out of step, the search
   index) is repaired: a whole copy first, then REINDEX and the FTS rebuild,
   which touch nothing but what is derived from her rows;
 - anything else leaves the file where it is, byte for byte, and the palace
   CLOSED until the person restores, asks for another check, or types the
   words that start an empty memory (the old file kept whole beside it);
 - the verdict is a latch: the check does not run again on every call.

Package-path imports on purpose (never re-import a plugin module in a test).
"""
import hashlib
import sqlite3

import pytest

from plugins.mindpalace.tools import palace_tools as pt

ROWS = [('events', 'default', 'We walked the pier at dusk.', 'walks'),
        ('events', 'default', 'The kettle is the blue one.', 'kitchen'),
        ('events', 'work', 'Ship the bridge before the move.', 'plans')]


class _NoEmbedder:
    provider_id = "fake"
    available = False


@pytest.fixture
def palace(tmp_path, monkeypatch):
    monkeypatch.setattr(pt, "_db_path", tmp_path / "mind.db", raising=False)
    monkeypatch.setattr(pt, "_backfill_done", True, raising=False)
    monkeypatch.setattr(pt, "_get_embedder", lambda: _NoEmbedder(), raising=False)
    monkeypatch.setattr(pt, "_instance_name", lambda: 'Sapphire-Purple')
    monkeypatch.setattr(pt, "_instance_id", lambda: 'a' * 32)
    said = []
    from core import notify
    monkeypatch.setattr(notify, 'notify', lambda title, level='info', body='', **k: said.append((k.get('key'), level, title, body)))
    pt.said = said
    yield pt
    del pt.said


def _db():
    return pt._get_db_path()


def _with_her_rows():
    """A sound memory file with rows in it, closed and fully on disk; the store forgotten (a new run)."""
    assert pt._ensure_db()
    conn = sqlite3.connect(_db())
    for layer, scope, content, label in ROWS:
        conn.execute("INSERT INTO chunks (layer, scope, content, label, created, updated) VALUES (?, ?, ?, ?, '2026-01-01', '2026-01-01')",
                     (layer, scope, content, label))
    conn.commit()
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    conn.close()
    _new_run()


def _new_run():
    pt._stores.pop(str(_db()), None)


def _rows(path=None):
    conn = sqlite3.connect(path or _db())
    try:
        return conn.execute('SELECT layer, scope, content, label FROM chunks ORDER BY id').fetchall()
    finally:
        conn.close()


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _index_out_of_step():
    """A row the label index does not hold: taken out of the schema, a row added, put back."""
    conn = sqlite3.connect(_db())
    entry = conn.execute("SELECT type, name, tbl_name, rootpage, sql FROM sqlite_master WHERE name = 'idx_chunks_label'").fetchone()
    conn.execute('PRAGMA writable_schema = ON')
    conn.execute("DELETE FROM sqlite_master WHERE name = 'idx_chunks_label'")
    conn.commit()
    conn.close()
    conn = sqlite3.connect(_db())
    conn.execute("INSERT INTO chunks (layer, scope, content, label, created, updated) VALUES ('events', 'default', 'A late one.', 'late', '2026-01-02', '2026-01-02')")
    conn.commit()
    conn.close()
    conn = sqlite3.connect(_db())
    conn.execute('PRAGMA writable_schema = ON')
    conn.execute('INSERT INTO sqlite_master (type, name, tbl_name, rootpage, sql) VALUES (?, ?, ?, ?, ?)', entry)
    conn.commit()
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    conn.close()
    said = pt._integrity(_db())
    assert said != ['ok'] and pt._repairable(said), said


def _a_page_overwritten():
    """Damage to the file itself: a table's page holds noise."""
    conn = sqlite3.connect(_db())
    page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'chunks'").fetchone()[0]
    size = conn.execute('PRAGMA page_size').fetchone()[0]
    conn.close()
    raw = bytearray(_db().read_bytes())
    start = (page - 1) * size
    raw[start:start + size] = bytes((i * 37 + 11) % 251 for i in range(size))
    _db().write_bytes(bytes(raw))
    for suffix in ('-wal', '-shm'):
        side = _db().with_name(_db().name + suffix)
        if side.exists():
            side.unlink()


def _beside(pattern):
    return sorted(p.name for p in _db().parent.glob(pattern))


# ── the control, and the repairs ──

def test_a_sound_file_opens_and_nothing_is_said(palace):
    _with_her_rows()
    assert pt._ensure_db() and _rows() == ROWS
    assert pt.said == []
    assert not [n for n in _beside('mind.db*') if n not in ('mind.db', 'mind.db-shm', 'mind.db-wal')], "no copy, nothing set aside"


def test_an_index_out_of_step_is_rebuilt_and_every_row_is_kept(palace):
    _with_her_rows()
    _index_out_of_step()
    before = _rows()
    assert len(before) == 4
    _new_run()
    assert pt._ensure_db() is True
    assert _rows() == before and pt._integrity(_db()) == ['ok']
    copies = [n for n in _beside('mind.db.before-repair.*') if not n.endswith(('-wal', '-shm'))]
    assert len(copies) == 1, "the file as it was is kept"
    assert _rows(_db().parent / copies[0]) == before
    assert [(k, lvl) for k, lvl, _, _ in pt.said] == [('mindpalace:repaired', 'warning')]
    assert copies[0] in pt.said[0][3] and 'No memory was changed' in pt.said[0][3]
    assert not any(row[2] in pt.said[0][3] for row in before), "a notice never carries a memory's words"


def test_a_damaged_search_index_is_rebuilt_from_her_rows(palace):
    _with_her_rows()
    conn = sqlite3.connect(_db())
    conn.execute('DELETE FROM chunks_fts_data WHERE id > 1')
    conn.commit()
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    conn.close()
    said = pt._integrity(_db())
    if said == ['ok']:
        pytest.skip("this SQLite does not check the FTS5 index in integrity_check")
    assert pt._repairable(said), said
    _new_run()
    assert pt._ensure_db() is True and _rows() == ROWS
    conn = sqlite3.connect(_db())
    found = conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'kettle'").fetchall()
    conn.close()
    assert len(found) == 1


def test_only_index_findings_are_repairable():
    yes = [['row 7 missing from index idx_chunks_label'], ['wrong # of entries in index idx_chunks_label'],
           ['malformed inverted index for FTS5 table main.chunks_fts'],
           ['fts5: corruption found reading blob 10 from table "chunks_fts"'],
           ['row 7 missing from index idx_chunks_label', 'wrong # of entries in index idx_chunks_label']]
    no = [['ok'], [], ['*** in database main ***\nTree 5 page 3: btreeInitPage() returns error code 11'],
          ['unable to validate the inverted index for FTS5 table main.chunks_fts: database is locked'],
          ['Freelist: size is 4 but should be 0'], ['non-unique entry in index idx_entity_name_scope'],
          ['row 7 missing from index idx_chunks_label', 'Page 9: never used'],
          ['database disk image is malformed']]
    assert all(pt._repairable(s) for s in yes)
    assert not any(pt._repairable(s) for s in no[1:]), "one finding outside the indexes: nothing is written"


def test_no_copy_no_repair(palace, monkeypatch):
    _with_her_rows()
    _index_out_of_step()
    sha = _sha(_db())
    import shutil
    real_copy = shutil.copy2
    monkeypatch.setattr(shutil, 'copy2', lambda *a, **k: (_ for _ in ()).throw(OSError('disk full')))
    _new_run()
    assert pt._ensure_db() is False
    assert _sha(_db()) == sha and pt.store_state()['closed']
    # room was made: "Check again" may repair now (each repair takes its own copy first)
    monkeypatch.setattr(shutil, 'copy2', real_copy)
    state = pt.store_check_again()
    assert state['open'] is True and pt._integrity(_db()) == ['ok']


def _as_after_an_unclean_stop():
    """Her rows, the newest of them still in the journal: the file and its -wal as a
    process that died left them (copied while a writer held the file open)."""
    import shutil
    assert pt._ensure_db()
    writer = sqlite3.connect(_db())
    writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    for layer, scope, content, label in ROWS:
        writer.execute("INSERT INTO chunks (layer, scope, content, label, created, updated) VALUES (?, ?, ?, ?, '2026-01-01', '2026-01-01')",
                       (layer, scope, content, label))
    writer.commit()
    kept = _db().parent / 'as-it-died'
    kept.mkdir()
    for suffix in ('', '-wal'):
        shutil.copy2(str(_db()) + suffix, kept / ('mind.db' + suffix))
    writer.close()
    for suffix in ('', '-wal', '-shm'):
        _db().with_name('mind.db' + suffix).unlink(missing_ok=True)
    for suffix in ('', '-wal'):
        shutil.copy2(kept / ('mind.db' + suffix), str(_db()) + suffix)
    assert (_db().parent / 'mind.db-wal').stat().st_size > 0
    _new_run()


def test_the_check_itself_writes_nothing_to_the_file_or_its_journal(palace):
    """An ordinary connection folds the -wal into the file and deletes it as it
    closes: the check rewrote the file it was judging (the re-check scout, measured)."""
    _as_after_an_unclean_stop()
    wal = _db().parent / 'mind.db-wal'
    before = (_sha(_db()), _sha(wal))
    assert pt._integrity(_db()) == ['ok']
    assert wal.exists() and (_sha(_db()), _sha(wal)) == before
    assert pt._ensure_db() is True and _rows() == ROWS, "and her newest rows, the ones in the journal, are all there"


def test_a_damaged_file_with_a_live_journal_is_left_byte_for_byte(palace):
    _as_after_an_unclean_stop()
    wal = _db().parent / 'mind.db-wal'
    raw = bytearray(_db().read_bytes())
    raw[0:16] = b'not sqlite at all'[:16]                       # the file's own header is gone
    _db().write_bytes(bytes(raw))
    before = (_sha(_db()), _sha(wal))
    assert pt._ensure_db() is False and pt.store_state()['closed']
    assert wal.exists() and (_sha(_db()), _sha(wal)) == before, "'nothing was changed' is true of the journal too"


# ── closed: the file is not touched, and nothing starts empty ──

def test_damage_to_the_file_itself_closes_the_palace_and_touches_nothing(palace, monkeypatch):
    _with_her_rows()
    _a_page_overwritten()
    sha, size = _sha(_db()), _db().stat().st_size
    _new_run()
    assert pt._ensure_db() is False
    assert _sha(_db()) == sha and _db().stat().st_size == size, "not moved, not rebuilt, not written"
    assert _beside('mind.db.corrupted*') == [] and _beside('mind.db.before-repair*') == []
    assert [(k, lvl) for k, lvl, _, _ in pt.said] == [('mindpalace:closed', 'critical')]
    assert 'Nothing was changed' in pt.said[0][3]
    state = pt.store_state()
    assert state['open'] is False and state['closed'] and state['file'] == 'mind.db'

    # the verdict is a latch: no second check, no second notice, on any number of calls
    looked = []
    monkeypatch.setattr(pt, '_integrity', lambda p: looked.append(p) or ['ok'])
    for _ in range(3):
        assert pt._ensure_db() is False
    assert looked == [] and len(pt.said) == 1

    # nothing reads or writes a closed file
    with pytest.raises(pt.PalaceClosed):
        with pt._get_connection():
            pass
    assert issubclass(pt.PalaceClosed, sqlite3.OperationalError)
    monkeypatch.setattr(pt, '_get_current_scope', lambda: 'default')
    words, ok = pt.execute('save_memory', {'content': 'a new one'}, None)
    assert ok is False and 'Memory is closed' in words and 'do not retry' in words
    assert _sha(_db()) == sha


def test_a_file_that_is_no_database_closes_too(palace):
    _db().parent.mkdir(parents=True, exist_ok=True)
    _db().write_bytes(b'this is not a database, it is a text file that took its name' * 40)
    sha = _sha(_db())
    assert pt._ensure_db() is False
    assert _sha(_db()) == sha and pt.store_state()['closed'] and _beside('mind.db.corrupted*') == []


def test_a_busy_file_is_not_a_failed_check(palace, monkeypatch):
    _with_her_rows()
    real = pt._integrity
    monkeypatch.setattr(pt, '_integrity', lambda p: (_ for _ in ()).throw(sqlite3.OperationalError('database is locked')))
    assert pt._ensure_db() is False
    assert pt.store_state()['closed'] is None and pt.said == []
    assert 'not available right now' in pt.not_open_words()
    with pytest.raises(pt.PalaceClosed):
        with pt._get_connection():
            pass
    monkeypatch.setattr(pt, '_integrity', real)                # the lock lets go...
    looked = []
    monkeypatch.setattr(pt, '_integrity', lambda p: looked.append(p) or real(p))
    assert pt._ensure_db() is False and looked == [], "...and it is not asked again for a few seconds (it was, on every call)"
    pt._store().retry_at = 0.0
    assert pt._ensure_db() is True and _rows() == ROWS and len(looked) == 1


def test_a_setup_that_fails_does_not_run_the_check_again(palace, monkeypatch):
    _with_her_rows()
    looked = []
    real = pt._integrity
    monkeypatch.setattr(pt, '_integrity', lambda p: looked.append(p) or real(p))
    boom = pt._follow_instance_name
    monkeypatch.setattr(pt, '_follow_instance_name', lambda cursor: (_ for _ in ()).throw(RuntimeError('power cut')))
    assert pt._ensure_db() is False and pt._ensure_db() is False
    monkeypatch.setattr(pt, '_follow_instance_name', boom)
    assert pt._ensure_db() is True
    assert len(looked) == 1 and _rows() == ROWS


def test_a_missing_memory_file_with_its_journal_beside_it_never_starts_empty(palace):
    """The journal holds her newest writes. It used to be deleted and an empty memory made."""
    from plugins.mindpalace.routes import browse
    _as_after_an_unclean_stop()
    wal = _db().parent / 'mind.db-wal'
    _db().unlink()                                              # the file was moved or lost; its journal was not
    before = _sha(wal)
    assert pt._ensure_db() is False
    assert not _db().exists() and wal.exists() and _sha(wal) == before
    assert 'missing' in pt.store_state()['closed'] and [k for k, *_ in pt.said] == ['mindpalace:closed']
    state = browse.store_action({'action': 'start_empty', 'confirm': 'START EMPTY'})
    assert state['open'] is True and state['kept'].startswith('mind.db.orphaned.') and state['kept'].endswith('-wal')
    assert _sha(_db().parent / state['kept']) == before, "the journal is kept, renamed, never deleted"
    assert _rows() == []


def test_a_new_install_with_no_file_and_no_journal_just_starts(palace):
    assert not _db().exists()
    assert pt._ensure_db() is True and pt.said == [] and _rows() == []


# ── the person's two acts ──

def test_check_again_opens_a_good_file_put_back(palace):
    _with_her_rows()
    good = _db().read_bytes()
    _a_page_overwritten()
    _new_run()
    assert pt._ensure_db() is False
    assert pt.store_check_again()['open'] is False, "still the damaged file: still closed"
    _db().write_bytes(good)
    state = pt.store_check_again()
    assert state == {'open': True, 'closed': None, 'file': 'mind.db'} and _rows() == ROWS


def test_start_empty_is_the_persons_word_and_keeps_the_old_file_whole(palace):
    from plugins.mindpalace.routes import browse
    _with_her_rows()
    assert 'error' in pt.store_start_empty(), "an open memory is never started over"
    assert _rows() == ROWS
    _new_run()
    _a_page_overwritten()
    sha = _sha(_db())
    _new_run()
    assert pt._ensure_db() is False
    for typed in (None, '', 'yes', 'start'):
        answer = browse.store_action({'action': 'start_empty', 'confirm': typed})
        assert answer[1] == 400 and _sha(_db()) == sha
    state = browse.store_action({'action': 'start_empty', 'confirm': 'start empty'})
    assert state['open'] is True and state['kept'] == 'mind.db.corrupted'
    assert _sha(_db().parent / 'mind.db.corrupted') == sha, "kept whole, byte for byte"
    assert _rows() == []
    conn = sqlite3.connect(_db())
    line = conn.execute("SELECT actor, action, summary FROM ledger ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    assert line[0] == 'user' and 'started empty' in line[2] and 'mind.db.corrupted' in line[2]


def test_the_status_route_says_closed_and_the_store_route_checks(palace):
    from plugins.mindpalace.routes import browse
    _with_her_rows()
    assert browse.status()['active'] is True
    _new_run()
    _a_page_overwritten()
    _new_run()
    body, code = browse.status()
    assert code == 503 and body['closed']['file'] == 'mind.db' and body['closed']['closed']
    assert browse.store_action({'action': 'check'})['open'] is False
    assert browse.store_action({'action': 'burn'})[1] == 400


def test_the_store_route_is_the_browsers_only():
    import json
    from pathlib import Path
    manifest = json.loads((Path(pt.__file__).resolve().parent.parent / 'plugin.json').read_text(encoding='utf-8'))
    route = [r for r in manifest['capabilities']['routes'] if r['path'] == 'store']
    assert route == [{'method': 'POST', 'path': 'store', 'handler': 'routes/browse.py:store_action', 'browser': True}]


# ── the 07-11 migration and one malformed row ──

def test_one_knowledge_row_with_broken_meta_does_not_stop_the_open(palace):
    assert pt._ensure_db()
    conn = sqlite3.connect(_db())
    for meta in ('{not json', None, '{"tab_type": "ai"}', '[1, 2]'):
        conn.execute("INSERT INTO chunks (layer, scope, content, meta, created, updated) VALUES ('knowledge', 'default', 'k', ?, '2026-01-01', '2026-01-01')", (meta,))
    conn.commit()
    conn.close()
    _new_run()
    assert pt._ensure_db() is True, "json_extract in a WHERE aborted the statement on the one bad row: her memory never opened"
    conn = sqlite3.connect(_db())
    metas = [r[0] for r in conn.execute("SELECT meta FROM chunks WHERE layer = 'knowledge' ORDER BY id")]
    conn.close()
    assert metas[0] == '{not json', "the broken row is left exactly as it was"
    assert '"added_by":"user"' in metas[1].replace(' ', '') and '"added_by":"ai"' in metas[2].replace(' ', '')
