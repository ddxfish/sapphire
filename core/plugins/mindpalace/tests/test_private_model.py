"""Private-model memory (2026-11-17). A row records who wrote it (wr_model,
wr_provider, wr_private, origin_name); a reader whose provider is not ticked
private is not given wr_private rows, and is told how many it was not given.
A metadata filter, not a vault. Plan: tmp/private-memory-plan.md.

Package-path imports on purpose (never re-import a plugin module in a test).
"""
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.chat.function_manager as fm
from core.chat.llm_providers import resolve
from plugins.mindpalace.tools import palace_tools as pt
from plugins.mindpalace.tools import metadata as md
from plugins.mindpalace.tools import ledger, goal_tools, librarian, librarian_tools, library
from plugins.mindpalace.tools import self_tools
from plugins.mindpalace.routes import transfer, browse, self_routes

_REAL_FILTER_ON = pt._private_filter_on      # the palace fixture replaces it

LOCAL, CLOUD = 'qwen-box', 'claude'
PLUGIN = Path(__file__).absolute().parent.parent


class _FakeEmbedder:
    provider_id = "fake"
    available = False

    def embed(self, texts, prefix="search_document"):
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
    monkeypatch.setattr(pt, "_name_seen", None, raising=False)
    monkeypatch.setattr(pt, "_get_embedder", lambda: _FakeEmbedder(), raising=False)
    monkeypatch.setattr(pt, "_instance_name", lambda: 'Sapphire-Purple')
    monkeypatch.setattr(pt, "_private_filter_on", lambda: True)
    # THE rule lives in core; one fake provider is ticked private.
    monkeypatch.setattr(resolve, "is_local", lambda key, conf=None: key == LOCAL)
    return pt


def turn(provider, model='m'):
    """A model turn on this provider (None = no turn: the app, MCP, a thread)."""
    fm.tool_context.set({'provider': provider, 'model': model, 'chat': 'c'} if provider else None)


def _row(cid):
    with pt._get_connection() as conn:
        return conn.execute('SELECT wr_model, wr_provider, wr_private, origin_name, meta '
                            'FROM chunks WHERE id = ?', (cid,)).fetchone()


def _save(text, **kw):
    msg, ok = pt._save_memory(text, 's', **kw)
    assert ok, msg
    return int(msg.split('ID: ')[1].split(',')[0])


# ─── The stamp ────────────────────────────────────────────────────────────────

def test_save_records_the_writer(palace):
    turn(LOCAL, 'qwen3')
    a = _save('the doctor moved the appointment')
    turn(CLOUD, 'opus')
    b = _save('the weather was grey')
    turn(None)
    c = _save('typed in the app')
    assert _row(a)[:4] == ('qwen3', LOCAL, 1, 'Sapphire-Purple')
    assert _row(b)[:4] == ('opus', CLOUD, 0, 'Sapphire-Purple')
    assert _row(c)[:4] == (None, None, 0, 'Sapphire-Purple')


def test_every_chunk_insert_is_stamped():
    """The choke point the palace does not have: an INSERT INTO chunks with no
    writer stamp after it leaves a row with no origin and a public default."""
    bare = []
    for f in list((PLUGIN / 'tools').glob('*.py')) + list((PLUGIN / 'routes').glob('*.py')):
        src = f.read_text(encoding='utf-8')
        at = src.find('INSERT INTO chunks (')
        while at != -1:
            # A row coming BACK from the trash (tools/trash.py) is copied column for column, its
            # writer and origin with it: stamping it again would name whoever restored it.
            # tests/test_trash.py holds that a restored row equals the row that left.
            back_from_trash = 'FROM chunks_trash' in src[at:at + 120]
            if '_stamp_writer(' not in src[at:at + 1500] and not back_from_trash:
                bare.append(f"{f.name}@{src.count(chr(10), 0, at) + 1}")
            at = src.find('INSERT INTO chunks (', at + 1)
    assert not bare, f"INSERT INTO chunks without _stamp_writer: {bare}"


def test_migration_carries_a_recorded_model_and_marks_old_rows_public(palace):
    pt._ensure_db()
    conn = sqlite3.connect(pt._get_db_path())
    conn.execute('DROP INDEX idx_chunks_wr_private')
    for col in ('wr_model', 'wr_provider', 'wr_private', 'origin_name'):
        conn.execute(f'ALTER TABLE chunks DROP COLUMN {col}')
    conn.execute('DELETE FROM palace_kv')
    for content, meta in (('had a model', {'model': 'glm-5', 'provider': 'fw'}),
                          ('had none', {}), ('bad meta', None)):
        conn.execute("INSERT INTO chunks (layer, scope, content, meta, created, updated) "
                     "VALUES ('events', 's', ?, ?, 't', 't')",
                     (content, json.dumps(meta) if meta is not None else '{not json'))
    conn.commit()
    conn.close()
    pt._db_initialized = False
    assert pt._ensure_db()
    conn = sqlite3.connect(pt._get_db_path())
    got = {r[0]: r[1:] for r in conn.execute(
        'SELECT content, wr_model, wr_provider, wr_private, origin_name FROM chunks')}
    conn.close()
    assert got['had a model'] == ('glm-5', 'fw', 0, 'Sapphire-Purple')
    assert got['had none'] == (None, None, 0, 'Sapphire-Purple')
    assert got['bad meta'] == (None, None, 0, 'Sapphire-Purple')   # one bad row aborts nothing


def test_her_rows_follow_a_rename_and_another_sapphires_do_not(palace, monkeypatch):
    a = _save('written as purple')
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks SET origin_name = 'Sapphire-Blue' WHERE id = ?", (a,))
        conn.commit()
    b = _save('also purple')
    monkeypatch.setattr(pt, "_instance_name", lambda: 'Sapphire-Violet')
    c = _save('after the rename')
    assert [_row(i)[3] for i in (a, b, c)] == ['Sapphire-Blue', 'Sapphire-Violet', 'Sapphire-Violet']


# ─── The read gate ────────────────────────────────────────────────────────────

def test_cloud_reader_is_not_given_private_rows_and_is_told_how_many(palace):
    turn(LOCAL, 'qwen3')
    _save('the quokka needs a dentist')
    turn(CLOUD)
    _save('the quokka likes breakfast')
    text, ok = pt._search_memory('quokka', 's')
    assert ok and 'breakfast' in text and 'dentist' not in text
    assert '1 more matching memory is only available on private models' in text
    assert 'written by qwen3 on Sapphire-Purple' in text
    turn(LOCAL)
    text, _ = pt._search_memory('quokka', 's')
    assert 'dentist' in text and 'breakfast' in text and 'private models' not in text


def test_only_private_matches_says_so_without_content(palace):
    turn(LOCAL, 'qwen3')
    _save('the wombat owes rent')
    turn(CLOUD)
    text, ok = pt._search_memory('wombat', 's')
    assert ok and 'rent' not in text and 'No memories found' in text
    assert '1 more matching memory is only available on private models' in text


def test_a_stranger_reads_as_cloud_and_the_person_reads_everything(palace):
    turn(LOCAL)
    _save('the ibis sleeps late')
    turn(None)                                   # MCP client, bare thread
    assert 'sleeps' not in pt._search_memory('ibis', 's')[0]
    assert 'sleeps' not in pt._get_recent_memories('s')[0]
    with pt.as_user():                           # the app's console
        assert 'sleeps' in pt._search_memory('ibis', 's')[0]
        assert 'sleeps' in pt._get_recent_memories('s')[0]


def test_recents_names_what_was_left_out(palace):
    turn(LOCAL, 'qwen3')
    _save('a private morning')
    turn(CLOUD)
    _save('a public evening')
    text, _ = pt._get_recent_memories('s')
    assert 'public evening' in text and 'private morning' not in text
    assert '1 more matching memory is only available on private models' in text


def test_filter_off_shows_everything_and_still_stamps(palace, monkeypatch):
    monkeypatch.setattr(pt, "_private_filter_on", lambda: False)
    turn(LOCAL)
    a = _save('the emu keeps a diary')
    turn(CLOUD)
    assert 'diary' in pt._search_memory('emu', 's')[0]
    assert _row(a)[2] == 1


def test_cloud_cannot_edit_or_delete_a_private_row(palace):
    turn(LOCAL)
    a = _save('the heron hides money')
    turn(CLOUD)
    msg, ok = pt._update_memory(a, 's', content='rewritten')
    assert not ok and 'private models' in msg
    msg, ok = pt._delete_memory(a, 's')
    assert not ok and 'private models' in msg
    with pt._get_connection() as conn:
        assert conn.execute('SELECT content FROM chunks WHERE id = ?', (a,)).fetchone()[0] \
            == 'the heron hides money'


# ─── Edits ────────────────────────────────────────────────────────────────────

def test_a_private_models_edit_makes_the_row_private_and_names_the_rewriter(palace):
    turn(CLOUD, 'opus')
    a = _save('the gull flew north')
    turn(LOCAL, 'qwen3')
    msg, ok = pt._update_memory(a, 's', content='the gull flew north to see the doctor')
    assert ok, msg
    model, provider, private, _origin, meta = _row(a)
    assert (model, provider, private) == ('qwen3', LOCAL, 1)   # whose words they are now
    meta = json.loads(meta)                                    # where it began stays in meta
    assert meta['model'] == 'opus' and meta['edited_by'] == 'qwen3'


def test_a_cloud_edit_leaves_a_public_row_public(palace):
    turn(CLOUD, 'opus')
    a = _save('the tern is small')
    turn(CLOUD, 'gpt')
    pt._update_memory(a, 's', content='the tern is very small')
    assert _row(a)[:3] == ('opus', CLOUD, 0)


def test_merge_derived_never_takes_provenance_from_the_restamp():
    old = {'model': 'opus', 'chat': 'a', 'persona': 'p', 'provider': 'claude', 'added_by': 'ai'}
    fresh = {'md_v': 3, 'model': 'qwen3', 'chat': 'b', 'provider': 'qwen-box', 'session_id': 'x'}
    out = md.merge_derived(old, fresh)
    assert (out['model'], out['chat'], out['provider']) == ('opus', 'a', 'claude')
    assert out['edited_by'] == 'qwen3' and out['md_v'] == 3 and 'session_id' not in out


# ─── The other read surfaces ──────────────────────────────────────────────────

def test_private_entity_and_its_card_stay_out_of_a_cloud_turn(palace):
    turn(LOCAL)
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(CLOUD)
    _save('Pat runs the bakery', layer='entities', entity='Pat')
    text, _ = pt._list_entities('s')
    assert 'Pat' in text and 'Dr Lee' not in text and '1 more is only available' in text
    assert pt._query_card('dr lee', 's') is None
    with pt._get_connection() as conn:
        assert [n for _i, n, _a in md.entity_aliases(conn.cursor(), 's')] == ['Pat']
    turn(None)                                   # the app shares the matcher: every name
    with pt._get_connection() as conn:
        assert {n for _i, n, _a in md.entity_aliases(conn.cursor(), 's')} == {'Pat', 'Dr Lee'}
    turn(LOCAL)
    assert 'Dr Lee' in pt._list_entities('s')[0]


def test_goals_gate_in_a_cloud_turn_only(palace):
    turn(LOCAL)
    msg, ok = goal_tools._create('s', 'find a new cardiologist')
    assert ok, msg
    turn(CLOUD)
    assert 'cardiologist' not in goal_tools._list('s')[0]
    turn(None)                                   # the Goals page
    with pt._get_connection() as conn:
        assert [g['title'] for g in goal_tools._top_level(conn.cursor(), 's')] \
            == ['find a new cardiologist']
    turn(LOCAL)
    assert 'cardiologist' in goal_tools._list('s')[0]


def test_ledger_rows_about_private_memories_are_not_read_by_cloud(palace):
    turn(LOCAL)
    a = _save('the stork has a secret')
    turn(None)
    with pt.as_user():                           # the person, in the app
        msg, ok = pt._delete_memory(a, 's')
    assert ok, msg
    with pt._get_connection() as conn:
        marks = conn.execute("SELECT action, wr_private FROM ledger WHERE target = ?",
                             (str(a),)).fetchall()
    assert len(marks) == 2 and all(m[1] == 1 for m in marks), marks   # saved + deleted
    turn(CLOUD)
    with pt._get_connection() as conn:
        text, _n = ledger.read_block(conn.cursor(), 's')
    assert 'stork' not in text
    turn(LOCAL)
    with pt._get_connection() as conn:
        text, _n = ledger.read_block(conn.cursor(), 's')
    assert 'stork' in text


def test_librarian_batch_waits_for_a_private_librarian(palace, monkeypatch):
    monkeypatch.setattr(librarian, '_optin_layers', lambda: ())
    turn(LOCAL)
    _save('the crane is private')
    turn(CLOUD)
    _save('the crane is public')
    turn(None)
    with pt._get_connection() as conn:
        cur = conn.cursor()
        monkeypatch.setattr(librarian, '_resident_private', lambda scope: False)
        assert [r[2] for r in librarian.build_batch(cur, 's', 'all', 10)] == ['the crane is public']
        monkeypatch.setattr(librarian, '_resident_private', lambda scope: True)
        assert len(librarian.build_batch(cur, 's', 'all', 10)) == 2


def test_a_derived_row_is_private_exactly_when_a_source_was(palace):
    turn(LOCAL)
    priv = _save('private source words')
    turn(CLOUD)
    pub = _save('public source words')
    turn(LOCAL)                                  # a private librarian tends both
    cols = ('id, layer, scope, content, entity_id, tier, label, favorite, importance, '
            'private_key, meta, created')
    with pt._get_connection() as conn:
        cur = conn.cursor()
        new = {}
        for name, sid in (('priv', priv), ('pub', pub)):
            src = cur.execute(f'SELECT {cols} FROM chunks WHERE id = ?', (sid,)).fetchone()
            new[name] = librarian_tools._insert_derived(cur, pt, md, src, 'tidied ' + name,
                                                        'events', 's')
        new['mixed'] = librarian_tools._insert_derived(
            cur, pt, md, cur.execute(f'SELECT {cols} FROM chunks WHERE id = ?', (pub,)).fetchone(),
            'merged', 'events', 's', sources=[pub, priv])
        conn.commit()
    assert [_row(new[k])[2] for k in ('priv', 'pub', 'mixed')] == [1, 0, 1]


def test_the_writer_travels_through_an_export_file(palace):
    turn(LOCAL, 'qwen3')
    _save('a private row leaves home')
    turn(None)
    data = transfer.export_data(query={'scope': 's', 'layer': 'events'})
    assert data['chunks'][0]['writer'] == {'model': 'qwen3', 'provider': LOCAL,
                                           'origin': 'Sapphire-Purple', 'private': True}
    data['chunks'][0]['writer']['origin'] = 'Sapphire-Blue'
    out = transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'events'})
    assert isinstance(out, dict) and not out.get('error'), out
    with pt._get_connection() as conn:
        got = conn.execute("SELECT wr_model, wr_provider, wr_private, origin_name FROM chunks "
                           "WHERE scope = 'dst'").fetchone()
    assert got == ('qwen3', LOCAL, 1, 'Sapphire-Blue')
    turn(CLOUD)
    assert 'leaves home' not in pt._search_memory('private row', 'dst')[0]


def test_a_private_models_note_is_a_private_document(palace):
    turn(LOCAL, 'qwen3')
    msg, ok = pt._save_memory('the lab results came back fine', 's', layer='knowledge',
                              label='lab results')
    assert ok, msg
    doc_id = int(msg.split('[doc ')[1].split(']')[0])
    turn(CLOUD)
    assert 'lab results' not in library.catalog_text('s')[0]
    text, ok = library.read_document_text('s', doc_id)
    assert not ok and 'private models' in text
    turn(LOCAL)
    assert 'lab results' in library.catalog_text('s')[0]
    assert library.read_document_text('s', doc_id)[1]


# ─── The bug hunt of 2026-11-17: the side doors ──────────────────────────────

def _ent(name, scope='s'):
    with pt._get_connection() as conn:
        return conn.execute('SELECT id, wr_model, wr_provider, wr_private FROM entities '
                            'WHERE name = ? AND scope = ?', (name, scope)).fetchone()


def _cloud_ledger():
    turn(CLOUD)
    with pt._get_connection() as conn:
        return ledger.read_block(conn.cursor(), 's')[0]


def test_the_switch_needs_a_real_answer(palace):
    """The one release door: a request that says nothing must not open it."""
    turn(LOCAL)
    a = _save('the heron keeps a diary')
    turn(None)
    for body in (None, {}, {'private': 'false'}, {'private': 0}):
        assert browse.set_private(cid=a, body=body)[1] == 400, body
        assert browse.set_entity_private(eid=1, body=body)[1] == 400, body
    assert _row(a)[2] == 1
    assert browse.set_private(cid=a, body={'private': False}) == {'success': True, 'private': False, 'split': True}
    assert _row(a)[2] == 0


def test_marking_a_row_marks_the_ledger_lines_that_quote_it(palace):
    turn(CLOUD)
    a = _save('the heron keeps a diary')
    assert 'heron' in _cloud_ledger()            # its save line, written public
    turn(None)
    assert browse.set_private(cid=a, body={'private': True})['success']
    assert 'heron' not in _cloud_ledger()


def test_merging_a_private_person_into_a_public_one_keeps_them_private(palace):
    turn(LOCAL)
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(CLOUD)
    _save('Doctor Lee has an office downtown', layer='entities', entity='Doctor Lee')
    turn(None)
    out = browse.merge_entities(body={'keeper': _ent('Doctor Lee')[0], 'loser': _ent('Dr Lee')[0]})
    assert isinstance(out, dict) and not out.get('error'), out
    assert _ent('Doctor Lee')[3] == 1
    assert 'merged duplicate entity' not in _cloud_ledger()


def test_cloud_cannot_delete_a_goal_holding_private_notes(palace):
    turn(CLOUD)
    msg, ok = goal_tools._create('s', 'plan the garden')
    assert ok, msg
    with pt._get_connection() as conn:
        gid = conn.execute("SELECT id FROM chunks WHERE layer = 'goals'").fetchone()[0]
    turn(LOCAL)
    msg, ok = goal_tools._update('s', gid, progress_note='the doctor said to rest first')
    assert ok, msg
    turn(CLOUD)
    msg, ok = goal_tools._delete('s', gid)
    assert not ok and 'private models' in msg and 'doctor' not in msg
    turn(None)                                   # the Goals page
    assert goal_tools._delete('s', gid)[1]


def test_dashboard_names_no_private_person_and_the_self_page_shows_everything(palace):
    from datetime import datetime, timedelta
    soon = (datetime.now() + timedelta(days=2)).strftime('%Y-%m-%d')
    turn(LOCAL)
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    _save('checkup with Dr Lee', when=soon)

    def dash():
        with pt._get_connection() as conn:
            return json.dumps(self_tools.dashboard_data(conn.cursor(), 's'), default=str)
    assert 'Dr Lee' in dash()                    # the private model's own wake read
    turn(CLOUD)
    assert 'Dr Lee' not in dash()
    turn(None)                                   # no turn: a stranger...
    assert 'Dr Lee' not in dash()
    sheet = self_routes.get_sheet(query={'scope': 's'})      # ...but the Self page is the person
    assert 'checkup with Dr Lee' in json.dumps(sheet, default=str)


def test_librarian_name_lists_wait_for_a_private_librarian(palace, monkeypatch):
    turn(LOCAL)
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(CLOUD)
    _save('Pat runs the bakery', layer='entities', entity='Pat')
    turn(None)
    with pt._get_connection() as conn:
        conn.execute('UPDATE entities SET mentions = 3')
        conn.commit()
        monkeypatch.setattr(librarian, '_resident_private', lambda scope: False)
        assert [r[0] for r in librarian._dirty_entities(conn.cursor(), 's')] == ['Pat']
        monkeypatch.setattr(librarian, '_resident_private', lambda scope: True)
        assert {r[0] for r in librarian._dirty_entities(conn.cursor(), 's')} == {'Pat', 'Dr Lee'}
    src = (PLUGIN / 'tools' / 'librarian.py').read_text(encoding='utf-8')
    assert src.count("SELECT name FROM entities WHERE scope IN (?, 'global')\"\n") == 2 \
        and src.count('f"{_wr_gate(scope)} ORDER BY name"') == 2, "link roster lost its gate"
    assert "{ent_gate}" in (PLUGIN / 'tools' / 'librarian_tools.py').read_text(encoding='utf-8')


def test_the_librarian_snapshot_is_not_shared_between_readers(palace, monkeypatch):
    seen = []
    monkeypatch.setattr(self_tools, '_read_self',
                        lambda scope, **kw: (seen.append(pt.reader_private()) or f'snap {len(seen)}', True))
    monkeypatch.setattr(librarian, '_snapshots', {})
    monkeypatch.setattr(librarian, '_resident_private', lambda scope: True)
    a = librarian._session_snapshot('librarian', 's')
    monkeypatch.setattr(librarian, '_resident_private', lambda scope: False)
    b = librarian._session_snapshot('librarian', 's')
    assert a != b and seen == [True, False]


def test_a_wrong_id_does_not_name_a_private_document(palace):
    turn(LOCAL, 'qwen3')
    msg, ok = pt._save_memory('the lab results came back fine', 's', layer='knowledge',
                              label='lab results')
    assert ok, msg
    doc_id = int(msg.split('[doc ')[1].split(']')[0])
    assert 'lab results' in pt._doc_id_hint(doc_id, 's')
    turn(CLOUD)
    assert pt._doc_id_hint(doc_id, 's') == ''


def test_picture_search_and_the_old_migration_keep_the_gate():
    """Inline SQL sites, pinned as source (a picture search needs a vision
    model to run): the query path of memory_view_image and the knowledge
    chunk migration read wr_private."""
    assert 'or lib._withheld(r[6])' in (PLUGIN / 'tools' / 'library_tools.py').read_text(encoding='utf-8')
    src = (PLUGIN / 'tools' / 'library.py').read_text(encoding='utf-8')
    i = src.index('def _migrate_v2_chunks')
    assert 'wr_private = 0' in src[i:i + 1200]


def test_imported_people_are_not_the_importing_models(palace):
    turn(LOCAL, 'qwen3')
    with pt._get_connection() as conn:
        pt.upsert_entity(conn.cursor(), 'Ann', 's', kind='person', imported=True)
        conn.commit()
    assert _ent('Ann')[1:] == (None, None, 0)


def test_a_private_document_stays_private_through_the_library_zip(palace, tmp_path):
    turn(LOCAL, 'qwen3')
    msg, ok = pt._save_memory('the lab results came back fine', 's', layer='knowledge',
                              label='lab results')
    assert ok, msg
    turn(None)
    report, err = library.export_scope_zip('s', tmp_path / 'lib.zip')
    assert not err, err
    report, err = library.import_scope_zip('dst', tmp_path / 'lib.zip')
    assert not err and report['imported'] == 1, (report, err)
    with library.get_connection() as conn:
        got = conn.execute("SELECT wr_model, wr_provider, wr_private, origin_name "
                           "FROM documents WHERE scope = 'dst'").fetchone()
    assert got == ('qwen3', LOCAL, 1, 'Sapphire-Purple')
    turn(CLOUD)
    assert 'lab results' not in library.catalog_text('dst')[0]


def test_a_files_writer_is_untrusted(palace):
    turn(CLOUD, 'opus')
    a = _save('the plover nests on shingle')
    with pt._get_connection() as conn:
        pt._apply_writer(conn.cursor(), a, {'model': ['x'], 'provider': {'k': 1},
                                            'origin': 7, 'private': True})
        conn.commit()
    assert _row(a)[:4] == (None, None, 1, 'Sapphire-Purple')


def test_private_fields_arriving_on_a_public_person_make_them_private(palace):
    turn(LOCAL)
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(None)
    with pt._get_connection() as conn:
        conn.execute("UPDATE entities SET meta = ? WHERE name = 'Dr Lee'",
                     (json.dumps({'fields': {'phone': '555-0100'}}),))
        conn.commit()
    data = transfer.export_data(query={'scope': 's', 'layer': 'entities'})
    turn(CLOUD)
    msg, ok = pt._save_memory('Dr Lee was on the radio', 'dst', layer='entities', entity='Dr Lee')
    assert ok, msg
    assert _ent('Dr Lee', 'dst')[3] == 0
    turn(None)
    out = transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'entities'})
    assert isinstance(out, dict) and not out.get('error'), out
    assert _ent('Dr Lee', 'dst')[3] == 1


def test_the_notice_names_a_model_not_a_path(palace):
    note = pt._hidden_note([('/home/someone/models/qwen3-32b.gguf', 'Sapphire-Purple')])
    assert 'qwen3-32b.gguf' in note and 'someone' not in note


# ─── A private person: their description and facts are private with them ─────

def test_a_private_persons_facts_are_private_with_them(palace, monkeypatch):
    turn(CLOUD, 'opus')
    a = _save('Dr Lee is my cardiologist', layer='entities', entity='Dr Lee')
    b = _save('Pat runs the bakery', layer='entities', entity='Pat')
    assert 'is my cardiologist' in pt._search_memory('cardiologist', 's')[0]
    turn(None)                                   # the person marks Dr Lee, not the fact
    assert browse.set_entity_private(eid=_ent('Dr Lee')[0], body={'private': True})['success']
    assert _row(a)[2] == 0                       # the fact keeps its own mark...

    turn(CLOUD, 'opus')                          # ...and is not read by a cloud model
    text = pt._search_memory('cardiologist', 's')[0]
    assert 'Dr Lee' not in text and 'is my cardiologist' not in text   # the query word is echoed
    assert '1 more matching memory is only available on private models (marked private' in text
    assert 'opus' not in text.split('only available')[1]     # not "written by" a cloud model
    recents = pt._get_recent_memories('s', count=10)[0]
    assert 'Pat' in recents and 'Dr Lee' not in recents
    assert 'cardiologist' not in _cloud_ledger()             # its save line went with it
    turn(CLOUD)
    for verb, call in (('updated', lambda: pt._update_memory(a, 's', content='changed')),
                       ('deleted', lambda: pt._delete_memory(a, 's'))):
        msg, ok = call()
        assert not ok and 'private models' in msg and verb in msg, msg
    assert pt._update_memory(b, 's', content='Pat runs the bakery on Elm')[1]

    monkeypatch.setattr(librarian, '_optin_layers', lambda: ('entities',))
    monkeypatch.setattr(librarian, '_resident_private', lambda scope: False)
    with pt._get_connection() as conn:           # a cloud librarian is not handed them
        got = [r[2] for r in librarian.build_batch(conn.cursor(), 's', 'all', 10)]
    assert not any('cardiologist' in g for g in got)

    turn(LOCAL)                                  # a private model reads all of it
    assert 'is my cardiologist' in pt._search_memory('cardiologist', 's')[0]

    turn(None)                                   # released: each fact is back on its own mark
    assert browse.set_entity_private(eid=_ent('Dr Lee')[0], body={'private': False})['success']
    turn(CLOUD)
    assert 'is my cardiologist' in pt._search_memory('cardiologist', 's')[0]


# ─── Library documents and pictures: the same mark, the same switch ──────────

def test_the_house_switch_on_a_library_document(palace):
    from plugins.mindpalace.routes import library_routes
    turn(CLOUD, 'opus')
    msg, ok = pt._save_memory('the lab results came back fine', 's', layer='knowledge',
                              label='lab results')
    assert ok, msg
    doc_id = int(msg.split('[doc ')[1].split(']')[0])
    assert 'lab results' in library.catalog_text('s')[0]
    turn(None)
    for body in (None, {}, {'private': 'true'}):
        assert library_routes.set_document_private(did=doc_id, body=body)[1] == 400
    assert library_routes.set_document_private(did=99999, body={'private': True})[1] == 404
    assert library_routes.set_document_private(did=doc_id, body={'private': True}) \
        == {'success': True, 'private': True, 'split': True}
    assert 'lab results' in json.dumps(library.catalog_data('s'))        # the app shows every document
    assert '"private": true' in json.dumps(library.catalog_data('s'))    # and says which are marked
    turn(CLOUD)
    assert 'lab results' not in library.catalog_text('s')[0]
    assert not library.read_document_text('s', doc_id)[1]
    turn(None)
    assert library_routes.set_document_private(did=doc_id, body={'private': False})['success']
    turn(CLOUD)
    assert 'lab results' in library.catalog_text('s')[0]


# ─── The instance id: `origin` beside `origin_name` ──────────────────────────

MINE, THEIRS = 'a' * 32, 'b' * 32


def _origins(table='chunks', scope=None):
    with pt._get_connection() as conn:
        return conn.execute(f'SELECT origin, origin_name FROM {table}'
                            + (' WHERE scope = ?' if scope else '') + ' ORDER BY id',
                            (scope,) if scope else ()).fetchall()


def _restart(monkeypatch):
    monkeypatch.setattr(pt, '_db_initialized', False, raising=False)
    monkeypatch.setattr(pt, '_name_seen', None, raising=False)
    assert pt._ensure_db()


def test_rows_carry_her_id_and_older_rows_take_it(palace, monkeypatch):
    turn(CLOUD)
    _save('written before she had an id')        # under pytest core mints nothing: no id yet
    assert _origins() == [(None, 'Sapphire-Purple')]
    monkeypatch.setattr(pt, '_instance_id', lambda: MINE)
    _restart(monkeypatch)                        # the next start claims her older rows
    _save('written with an id', layer='entities', entity='Pat')
    assert _origins() == [(MINE, 'Sapphire-Purple')] * 2
    assert _origins('entities') == [(MINE, 'Sapphire-Purple')]


def test_a_rename_follows_her_id_and_leaves_another_sapphires_rows(palace, monkeypatch):
    monkeypatch.setattr(pt, '_instance_id', lambda: MINE)
    turn(CLOUD)
    a = _save('hers')
    b = _save('arrived from Blue')
    with pt._get_connection() as conn:
        pt._apply_writer(conn.cursor(), b, {'origin': 'Sapphire-Blue', 'origin_id': THEIRS})
        conn.commit()
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Violet')
    _restart(monkeypatch)
    assert _origins() == [(MINE, 'Sapphire-Violet'), (THEIRS, 'Sapphire-Blue')]


def test_a_memory_restored_from_another_sapphire_keeps_its_origin(palace, monkeypatch):
    """Blue's backup restored on Purple's machine: the database remembers
    Blue's id, this machine has Purple's. Nothing is claimed or renamed;
    what Purple writes from now on is Purple's."""
    monkeypatch.setattr(pt, '_instance_id', lambda: THEIRS)
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Blue')
    turn(CLOUD)
    _save('Blue wrote this')
    with pt._get_connection() as conn:           # and one from before Blue had an id
        conn.execute("INSERT INTO chunks (layer, scope, content, created, updated, origin_name) "
                     "VALUES ('events', 's', 'old Blue row', '2026-01-01', '2026-01-01', 'Sapphire-Blue')")
        conn.commit()
    monkeypatch.setattr(pt, '_instance_id', lambda: MINE)
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Purple')
    _restart(monkeypatch)
    assert _origins() == [(THEIRS, 'Sapphire-Blue'), (None, 'Sapphire-Blue')]
    _save('Purple wrote this')
    assert _origins()[-1] == (MINE, 'Sapphire-Purple')
    _restart(monkeypatch)                        # and a later start changes nothing
    assert _origins()[:2] == [(THEIRS, 'Sapphire-Blue'), (None, 'Sapphire-Blue')]


def test_the_id_travels_in_an_export_and_is_never_swapped_for_ours(palace, monkeypatch):
    monkeypatch.setattr(pt, '_instance_id', lambda: THEIRS)
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Blue')
    turn(CLOUD, 'opus')
    _save('Blue wrote this')
    turn(None)
    data = transfer.export_data(query={'scope': 's', 'layer': 'events'})
    assert data['chunks'][0]['writer']['origin_id'] == THEIRS
    monkeypatch.setattr(pt, '_instance_id', lambda: MINE)
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Purple')
    _restart(monkeypatch)
    out = transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'events'})
    assert isinstance(out, dict) and not out.get('error'), out
    assert _origins(scope='dst') == [(THEIRS, 'Sapphire-Blue')]
    del data['chunks'][0]['writer']['origin_id']         # a file from before ids
    data['chunks'][0]['content'] = 'Blue wrote this too'
    transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'events'})
    assert _origins(scope='dst')[-1] == (None, 'Sapphire-Blue')
    data['chunks'][0].pop('writer')                      # a file that names nobody: written here
    data['chunks'][0]['content'] = 'nobody is named'
    transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'events'})
    assert _origins(scope='dst')[-1] == (MINE, 'Sapphire-Purple')


def test_a_document_carries_her_id(palace, monkeypatch):
    monkeypatch.setattr(pt, '_instance_id', lambda: MINE)
    turn(CLOUD)
    msg, ok = pt._save_memory('a note', 's', layer='knowledge', label='note one')
    assert ok, msg
    assert _docs_origin() == [(MINE, 'Sapphire-Purple')]


def _docs_origin():
    with library.get_connection() as conn:
        return conn.execute('SELECT origin, origin_name FROM documents ORDER BY id').fetchall()


# ─── An API token at the app's own pages (v3 rung 4T, 2026-12-06) ─────────────
# The pages show the person every row. An API token comes through the same
# routes, every key can read, and a key is an integration, not the person.

def _as_token(fn, *args, **kw):
    from core import acting
    with acting.as_(acting.ONE, 'token'):
        return fn(*args, **kw)


def test_an_api_token_reads_the_memories_page_as_a_stranger(palace):
    turn(LOCAL)
    _save('the private thought about the clinic')
    turn(CLOUD)
    _save('the public thought about the bakery')
    _save('the keyed thought about the safe', private_key='swordfish')
    turn(None)
    page = browse.list_chunks(query={'scope': 's'})
    assert len(page['chunks']) == 3 and page['counts']['private_model'] == 1 and page['counts']['keyed'] == 1
    for query in ({'scope': 's'}, {'scope': 's', 'q': 'thought'}):
        got = _as_token(browse.list_chunks, query=query)
        assert [c['content'] for c in got['chunks']] == ['the public thought about the bakery'], query
        assert got['total'] == 1
        assert 'clinic' not in json.dumps(got) and 'swordfish' not in json.dumps(got) and 'safe' not in json.dumps(got)
    counts = _as_token(browse.list_chunks, query={'scope': 's'})['counts']
    assert counts == {'memories': 1, 'keyed': 0, 'retired': 0, 'private_model': 0, 'trash': 0}, "the counts do not say what was left out"
    assert _as_token(browse.list_chunks, query={'scope': 's', 'private_model': '1'})['chunks'] == []
    assert len(browse.list_chunks(query={'scope': 's'})['chunks']) == 3, "and the person's page is as it was"


def test_an_api_token_is_shown_no_private_person_and_no_private_fact(palace):
    turn(LOCAL)
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(CLOUD)
    _save('Pat runs the bakery', layer='entities', entity='Pat')
    turn(LOCAL)
    _save('Pat owes the clinic money', layer='entities', entity='Pat')        # a private fact about a public person
    turn(None)
    assert {e['name'] for e in browse.list_entities(query={'scope': 's'})['entities']} == {'Dr Lee', 'Pat'}
    seen = _as_token(browse.list_entities, query={'scope': 's'})['entities']
    assert [e['name'] for e in seen] == ['Pat'] and seen[0]['chunk_count'] == 1
    assert 'owes' not in json.dumps(seen) and 'cardiologist' not in json.dumps(seen)
    with pt._get_connection() as conn:
        ids = dict(conn.execute('SELECT name, id FROM entities WHERE scope = ?', ('s',)).fetchall())
    assert _as_token(browse.entity_detail, eid=ids['Dr Lee']) == ({'error': 'Not found'}, 404)
    pat = _as_token(browse.entity_detail, eid=ids['Pat'])
    assert [c['content'] for c in pat['chunks']] == ['Pat runs the bakery']
    assert len(browse.entity_detail(eid=ids['Pat'])['chunks']) == 2 and browse.entity_detail(eid=ids['Dr Lee'])['entity']['name'] == 'Dr Lee'


def test_an_api_token_is_shown_no_private_goal_document_or_day(palace):
    from plugins.mindpalace.routes import goals_routes, library_routes, daily_routes
    turn(LOCAL, 'qwen3')
    assert goal_tools._create('s', 'find a new cardiologist')[1]
    msg, ok = pt._save_memory('the lab results came back fine', 's', layer='knowledge', label='lab results')
    assert ok, msg
    private_doc = int(msg.split('[doc ')[1].split(']')[0])
    turn(CLOUD)
    assert goal_tools._create('s', 'bake more bread')[1]
    msg, ok = pt._save_memory('flour, water, salt', 's', layer='knowledge', label='bread recipe')
    assert ok, msg
    public_doc = int(msg.split('[doc ')[1].split(']')[0])
    turn(None)
    # goals
    assert {g['title'] for g in goals_routes.list_goals(query={'scope': 's'})['goals']} == {'find a new cardiologist', 'bake more bread'}
    assert [g['title'] for g in _as_token(goals_routes.list_goals, query={'scope': 's'})['goals']] == ['bake more bread']
    # the library
    titles = lambda cat: {d['title'] for d in cat['unfiled']} | {d['title'] for c in cat['categories'] for d in c['documents']} \
        | {d['title'] for c in cat['categories'] for t in c['topics'] for d in t['documents']}
    assert titles(library_routes.catalog(query={'scope': 's'})) == {'lab results', 'bread recipe'}
    seen = _as_token(library_routes.catalog, query={'scope': 's'})
    assert titles(seen) == {'bread recipe'} and seen['total'] == 1
    assert _as_token(library_routes.get_document, did=private_doc, query={'scope': 's'}) == ({'error': 'Not found'}, 404)
    assert _as_token(library_routes.download, did=private_doc, query={'scope': 's'}) == ({'error': 'Not found'}, 404)
    assert _as_token(library_routes.image_thumb, did=private_doc, query={'scope': 's'}) == ({'error': 'Not found'}, 404)
    assert _as_token(library_routes.image_file, did=private_doc, query={'scope': 's'}) == ({'error': 'Not found'}, 404)
    assert 'flour' in _as_token(library_routes.get_document, did=public_doc, query={'scope': 's'})['text']
    assert 'lab results came back' in library_routes.get_document(did=private_doc, query={'scope': 's'})['text'], "the person reads it"
    # a day marked for private models
    with pt._get_connection() as conn:
        for day, private in (('2026-11-01', 1), ('2026-11-02', 0)):
            conn.execute("INSERT INTO chunks (layer, scope, content, label, source, chunk_index, meta, created, updated, wr_private) "
                         "VALUES ('daily', 's', ?, ?, ?, 0, ?, ?, ?, ?)",
                         (f'what happened on {day}', day, f'day:{day}:c', json.dumps({'day': day, 'chat': 'c'}),
                          f'{day}T10:00:00+00:00', f'{day}T10:00:00+00:00', private))
        conn.commit()
    assert [d['day'] for d in daily_routes.list_days(query={'scope': 's'})['days']] == ['2026-11-02', '2026-11-01']
    got = _as_token(daily_routes.list_days, query={'scope': 's'})
    assert [d['day'] for d in got['days']] == ['2026-11-02'] and got['total'] == 1 and '2026-11-01' not in json.dumps(got['days'])


def test_the_persons_workbench_reads_are_not_what_every_key_reads():
    """The duplicate finder, the librarian's previews and last report, the
    removed rows of an import and the console's peek show memory text with no
    gate of their own (the peek reads as the person, private-model rows
    included): they are the person's tools. They asked for the "shape" tick,
    and a key holding it read private-model rows through them. They are the
    person's own browser's now, and so are the switches that release a row
    from its private mark (a key could release a row it is never shown)."""
    routes = {(r['method'], r['path']): r for r in
              json.loads((PLUGIN / 'plugin.json').read_text(encoding='utf-8'))['capabilities']['routes']}
    for key in (('GET', 'dedup/candidates'), ('GET', 'librarian/dedup-preview'), ('GET', 'librarian/preview'),
                ('GET', 'librarian/report'), ('GET', 'import/removed'), ('POST', 'console/peek'),
                ('POST', 'chunks/{cid}/private'), ('POST', 'entities/{eid}/private'),
                ('POST', 'library/documents/{did}/private'), ('POST', 'days/private')):
        assert routes[key].get('browser') is True and 'class' not in routes[key], key
    for key in (('GET', 'chunks'), ('GET', 'entities'), ('GET', 'entities/{eid}'), ('GET', 'days'), ('GET', 'goals'),
                ('GET', 'library/catalog'), ('GET', 'library/documents/{did}')):
        assert routes[key].get('class') == 'read', key


def test_a_key_is_not_shown_a_keyed_document_or_a_private_ledger_row(palace, monkeypatch):
    """The library's check for a key asked only the private-model mark: a KEYED document was listed, read and
    downloaded. And the ledger page had no filter at all: a ledger row copies memory text, so a memory saved in a
    private chat was read back by a key from there (seen on the wire by the canary flight, 2026-12-09)."""
    from plugins.mindpalace.routes import library_routes, self_routes
    from plugins.mindpalace.tools import library, ledger
    doc_plain, _ = library.import_note('s', 'An ordinary note', 'ordinary words')
    doc_keyed, _ = library.import_note('s', 'A keyed note', 'words behind a key', private_key='rose')
    assert library_routes._kept(doc_keyed) is False and library_routes._kept(doc_plain) is False, "the person: every document"
    assert _as_token(library_routes._kept, doc_keyed) is True
    assert _as_token(library_routes._kept, doc_plain) is False
    listed = json.dumps(_as_token(library_routes.catalog, query={'scope': 's'}))
    assert 'An ordinary note' in listed and 'A keyed note' not in listed
    assert 'A keyed note' in json.dumps(library_routes.catalog(query={'scope': 's'}))
    with palace._get_connection() as conn:
        ledger.record('s', 'user', 'saved', 'episodic', '1', 'an ordinary row', cursor=conn.cursor())
        ledger.record('s', 'ai', 'saved', 'episodic', '2', 'said in a private chat', cursor=conn.cursor(), private=True)
        conn.commit()
    mine = self_routes.get_ledger(query={'scope': 's'})
    theirs = _as_token(self_routes.get_ledger, query={'scope': 's'})
    assert 'said in a private chat' in json.dumps(mine) and mine['total'] == 2
    assert 'said in a private chat' not in json.dumps(theirs) and 'an ordinary row' in json.dumps(theirs)
    assert theirs['total'] == 1 and theirs['week'] == 1


def test_a_private_turn_with_no_chat_still_marks_what_it_writes(palace):
    """The private-chat mark was stamped only when the turn had a chat's NAME. A private agent and a private task
    with no chat write with none: their rows went unmarked, and a goal's title then left for an embedder off the
    machine at the next sweep (the memory-safety hunt, 2026-12-09)."""
    from plugins.mindpalace.tools import metadata as md
    fm.tool_context.set({'provider': LOCAL, 'model': 'm'})          # a turn with no chat
    tok = fm.scope_private.set(True)
    try:
        assert md._context_fields().get('chat') == '__private__'
    finally:
        fm.scope_private.reset(tok)
    assert 'chat' not in md._context_fields(), "an ordinary turn with no chat: no mark"
    fm.tool_context.set({'provider': LOCAL, 'model': 'm', 'chat': 'kitchen'})
    assert md._context_fields().get('chat') == 'kitchen'
    src = (PLUGIN / 'tools' / 'goal_tools.py').read_text(encoding='utf-8')
    assert "base = {'chat': pt.PRIVATE_CHAT} if pt.in_private_turn() else {}" in src, "the mark survives a failed stamping"
    assert "meta['chat'] = PRIVATE_CHAT      # the mark survives a failed stamping" in (PLUGIN / 'tools' / 'palace_tools.py').read_text(encoding='utf-8')


def test_the_sheets_dashboard_is_read_as_a_stranger_by_a_key():
    src = (PLUGIN / 'routes' / 'self_routes.py').read_text(encoding='utf-8')
    sheet = src.split('def get_sheet(')[1].split('\ndef ', 1)[0]
    assert '(pt.as_reader(False) if pt.token_at_the_page() else pt.as_user())' in sheet
    assert sheet.count('pt.as_user()') == 1


def test_a_key_cannot_write_by_number_what_it_is_not_shown(palace):
    """The read routes left private-model and keyed rows out for a key; the write routes took any number. One id
    counter makes numbers guessable: a key trashed, re-titled and annotated rows it could never read, and the
    trash page hid them from it too (the re-check of 2026-12-09)."""
    from plugins.mindpalace.routes import browse, goals_routes, library_routes
    from plugins.mindpalace.tools import library
    turn(LOCAL)
    _save('the private thought about the clinic')
    turn(CLOUD)
    _save('an ordinary thought about the garden')
    with palace._get_connection() as conn:
        rows = dict(conn.execute("SELECT wr_private, id FROM chunks WHERE layer != 'self'").fetchall())
    private, plain = rows[1], rows[0]
    fm.tool_context.set(None)
    assert palace.kept_row(private) is False, "the person: every row"
    assert _as_token(palace.kept_row, private) is True and _as_token(palace.kept_row, plain) is False
    assert _as_token(palace.kept_row, 999999) is False, "no such row: the route says so itself"
    assert _as_token(browse.delete_chunk, cid=private) == ({'error': 'Not found'}, 404)
    assert _as_token(browse.toggle_favorite, cid=private, body={'favorite': True}) == ({'error': 'Not found'}, 404)
    assert _as_token(goals_routes.delete_goal, gid=private, query={'scope': 'default'}) == ({'error': 'Goal not found'}, 404)
    with palace._get_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM chunks WHERE id = ?', (private,)).fetchone()[0] == 1, "still there"
    keyed, _ = library.import_note('s', 'A keyed note', 'words behind a key', private_key='rose')
    assert _as_token(library_routes.update_document, did=keyed, body={'scope': 's', 'title': 'renamed by a key'}) == ({'error': 'Not found'}, 404)
    assert _as_token(library_routes.delete_document, did=keyed, query={'scope': 's'}) == ({'error': 'Not found'}, 404)
    assert _as_token(library_routes.image_meta, did=keyed, body={'scope': 's', 'notes': 'x'}) == ({'error': 'Not found'}, 404)
    with library.get_connection() as conn:
        assert conn.execute('SELECT title FROM documents WHERE id = ?', (keyed,)).fetchone()[0] == 'A keyed note'
    src = (PLUGIN / 'routes' / 'browse.py').read_text(encoding='utf-8')
    assert src.count('pt.kept_row(cid)') == 3 and src.count('pt.kept_entity(') == 4
    assert (PLUGIN / 'routes' / 'daily_routes.py').read_text(encoding='utf-8').count('pt.kept_day(scope, source)') == 2
    assert 'row[2] and pt.token_at_the_page()' in (PLUGIN / 'routes' / 'self_routes.py').read_text(encoding='utf-8')


# ─── A private card and a cloud model's fact (2026-12-10) ────────────────────
#
# A card a private model made is private, and with it every fact filed there.
# A cloud model that was told of the same person filed its fact on that card:
# private with the card, and gone from the sight of the model that saved it.

def _cloud_reads(word):
    turn(CLOUD)
    return pt._search_memory(word, 's')[0]


def test_a_cloud_models_fact_about_a_private_card_is_kept_where_it_can_read_it(palace):
    turn(LOCAL, 'glm')
    mine = _save('Tom told me about the surgery', layer='entities', entity='Tom')
    turn(CLOUD, 'opus')
    msg, ok = pt._save_memory('Tom is my brother and lives in Oslo', 's', layer='entities', entity='tom')
    assert ok and "not filed on 'tom'" in msg and 'kept for private models' in msg and 'layer: events' in msg
    assert 'entity:' not in msg
    cid = int(msg.split('ID: ')[1].split(',')[0])
    with pt._get_connection() as conn:
        assert conn.execute('SELECT layer, entity_id, wr_private FROM chunks WHERE id = ?', (cid,)).fetchone() == ('events', None, 0)
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE src_type = 'chunk' AND src_id = ?", (cid,)).fetchone()[0] == 0
    text = _cloud_reads('Oslo')
    assert 'lives in Oslo' in text and 'surgery' not in text     # nothing it saved is lost to it
    assert _ent('Tom')[3] == 1 and _row(mine)[2] == 1            # and nothing private became public by itself
    assert 'Tom' not in pt._list_entities('s')[0].split('\n')[0]
    assert 'Tom' not in _cloud_ledger().replace('Tom is my brother', '')     # the line of its own save aside


def test_only_the_persons_switch_releases_a_card_and_then_each_fact_is_on_its_own_mark(palace):
    turn(LOCAL, 'glm')
    _save('Tom told me about the surgery', layer='entities', entity='Tom')
    turn(None)
    assert browse.set_entity_private(eid=_ent('Tom')[0], body={'private': False})['success']
    turn(CLOUD, 'opus')
    msg, ok = pt._save_memory('Tom is my brother and lives in Oslo', 's', layer='entities', entity='Tom')
    assert ok and 'entity: Tom' in msg and 'not filed' not in msg
    text = _cloud_reads('Tom')
    assert 'lives in Oslo' in text and 'surgery' not in text and 'only available on private models' in text
    assert '1 fact, 1 more only on private models' in pt._list_entities('s')[0]
    turn(LOCAL)
    both = pt._search_memory('Tom', 's')[0]
    assert 'lives in Oslo' in both and 'surgery' in both


def test_the_roster_counts_only_live_unkeyed_private_facts(palace):
    turn(CLOUD, 'opus')
    _save('Ana keeps the spare key', layer='entities', entity='Ana')
    turn(LOCAL, 'glm')
    _save('Ana is in hospital', layer='entities', entity='Ana')
    _save('Ana has a locker code', layer='entities', entity='Ana', private_key='k1')
    gone = _save('Ana used to live in Bergen', layer='entities', entity='Ana')
    with pt._get_connection() as conn:
        conn.execute("UPDATE chunks SET meta = json_set(COALESCE(meta, '{}'), '$.superseded_at', 'x') WHERE id = ?", (gone,))
        conn.commit()
    turn(CLOUD, 'opus')
    assert '1 fact, 1 more only on private models' in pt._list_entities('s')[0]


def test_the_person_and_a_private_model_still_file_on_a_private_card(palace):
    turn(LOCAL, 'glm')
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    msg, ok = pt._save_memory('Dr Lee works Tuesdays', 's', layer='entities', entity='Dr Lee')
    assert ok and 'entity: Dr Lee' in msg and 'not filed' not in msg
    turn(None)                                                   # the app has no turn, and sees every card
    msg, ok = pt._save_memory('Dr Lee has a new office', 's', layer='entities', entity='Dr Lee')
    assert ok and 'entity: Dr Lee' in msg and _ent('Dr Lee')[3] == 1


def test_a_cloud_librarian_does_not_promote_onto_a_private_card(palace, monkeypatch):
    turn(LOCAL, 'glm')
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(CLOUD, 'opus')
    cid = _save('the cardiologist appointment is on Friday')
    monkeypatch.setattr(librarian_tools, '_open_pass', {'kind': 'sort', 'ids': {cid}, 'scope': 's'})
    msg, ok = librarian_tools._promote(cid, 'entities', entity='Dr Lee')
    assert not ok and 'kept for private models' in msg and 'another layer' not in msg and _ent('Dr Lee')[3] == 1
    with pt._get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks WHERE layer = 'entities'").fetchone()[0] == 1


# ─── An API key with no turn is a stranger to the app's write routes too ─────

def test_an_api_keys_save_is_not_swallowed_by_a_private_card_or_told_its_name(palace, monkeypatch):
    """The read routes run a key as a stranger. The add-a-memory route shared
    her tools' code as "the app": a fact a key filed on a private card was
    lost to it, and the receipt's name matching knew every private card
    ("linked: Samantha", "'sam' is a nickname of Samantha")."""
    turn(LOCAL, 'glm')
    _save('Samantha told me about the surgery', layer='entities', entity='Samantha')
    with pt._get_connection() as conn:
        conn.execute("UPDATE entities SET meta = ? WHERE name = 'Samantha'", (json.dumps({'fields': {'nicknames': 'Sam'}}),))
        conn.commit()
    turn(None)
    said = []
    real = pt._save_memory
    monkeypatch.setattr(pt, '_save_memory', lambda *a, **k: (said.append(real(*a, **k)), said[-1])[1])
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)
    browse.create_chunk(body={'content': 'note for Samantha', 'scope': 's', 'layer': 'entities', 'entity': 'Samantha'})
    assert 'kept for private models' in said[-1][0] and 'layer: events' in said[-1][0]
    browse.create_chunk(body={'content': 'lunch with Sam on Friday', 'scope': 's'})
    assert 'Samantha' not in said[-1][0] and 'linked' not in said[-1][0]     # the nickname in the text names nobody to it
    browse.create_chunk(body={'content': 'about the trip', 'scope': 's', 'entity': 'Sam'})
    assert 'Samantha' not in said[-1][0] and 'no card by that name' in said[-1][0]
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: False)             # the person, in the app: every card
    browse.create_chunk(body={'content': 'lunch with Sam on Monday', 'scope': 's'})
    assert 'linked: Samantha' in said[-1][0]


def test_a_job_an_api_key_started_still_links_to_every_card(palace, monkeypatch):
    """A key's strangeness is said at the route, never inside cloud_turn():
    decided there, the metadata backfill, an import or a library scan that a
    key's request started stopped linking to private cards, and marked those
    rows done for good."""
    turn(LOCAL, 'glm')
    _save('Samantha told me about the surgery', layer='entities', entity='Samantha')
    turn(None)
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)              # the thread carries the key's door
    assert not pt.cloud_turn()
    with pt._get_connection() as conn:
        assert [n for _i, n, _a in md.entity_aliases(conn.cursor(), 's')] == ['Samantha']


def test_an_api_key_cannot_learn_a_private_cards_name_from_a_days_tags(palace, monkeypatch):
    from plugins.mindpalace.routes import daily_routes
    from plugins.mindpalace.tools import daily
    turn(LOCAL, 'glm')
    _save('Samantha told me about the surgery', layer='entities', entity='Samantha')
    eid = _ent('Samantha')[0]
    turn(None)
    src, now = 'day:2026-11-02:2026-11-02T23:00:00', pt._now()
    with pt._get_connection() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO chunks (layer, scope, content, label, meta, created, updated, chunk_index, source) "
                    "VALUES ('daily', 's', 'A public day.', '2026-11-02', '{}', ?, ?, 0, ?)", (now, now, src))
        cid = cur.lastrowid
        pt._stamp_writer(cur, cid, writer=(CLOUD, 'opus'))
        cur.execute("INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                    "VALUES ('chunk', ?, 'entity', ?, ?, 1.0, ?)", (cid, eid, daily.EDGE_KIND, now))   # linked by the person
        conn.commit()
    body = {'scope': 's', 'source': src}
    assert 'Samantha' in str(daily_routes.list_days(query={'scope': 's'}))               # the person sees the link
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)
    assert 'Samantha' not in str(daily_routes.list_days(query={'scope': 's'}))
    out = daily_routes.tag_day(body={**body, 'action': 'unlink', 'entity': eid})         # by id: its name was the answer
    assert out[1] == 404 and 'Samantha' not in str(out)
    out = daily_routes.tag_day(body={**body, 'action': 'link', 'name': 'samantha'})      # by name: yes or no was the answer
    assert out[1] == 404 and 'No entity is called' in out[0]['error']
    with pt._get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE dst_type = 'entity' AND dst_id = ?", (eid,)).fetchone()[0] == 1


def test_an_api_key_cannot_delete_a_card_that_holds_facts_it_is_not_shown(palace, monkeypatch):
    """A visible card can hold a private model's facts. Deleting the card
    deleted them too, for good: there is no trash on that road."""
    turn(CLOUD, 'opus')
    _save('Ana keeps the spare key', layer='entities', entity='Ana')
    _save('Bo waters the plants', layer='entities', entity='Bo')
    turn(LOCAL, 'glm')
    _save('Ana is in hospital', layer='entities', entity='Ana')
    turn(None)
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)
    out = browse.delete_entity(eid=_ent('Ana')[0])
    assert out[1] == 403 and _ent('Ana') is not None
    with pt._get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks WHERE content LIKE 'Ana%'").fetchone()[0] == 2
    assert not isinstance(browse.delete_entity(eid=_ent('Bo')[0]), tuple) and _ent('Bo') is None    # one it sees whole
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: False)
    assert not isinstance(browse.delete_entity(eid=_ent('Ana')[0]), tuple) and _ent('Ana') is None  # the person may


# ─── The self sheet's block for a private model: its newest private memories ─

def _sheet(depth=1):
    text, ok = self_tools._read_self('s', depth=depth, extra_tools=False, stamp=False)
    assert ok, text
    return text


def test_a_private_model_reads_its_newest_private_memories_on_the_sheet_and_none_twice(palace):
    """In the shared recent feed they are crowded out by the busier cloud
    chats; they are the ones only this reader can bring up."""
    turn(LOCAL, 'glm')
    private = [_save(f'a private matter number {i}') for i in range(14)]
    turn(CLOUD, 'opus')
    for i in range(12):                                          # the cloud chat is the busier one
        _save(f'cloud chatter number {i}')
    turn(LOCAL, 'glm')
    sheet = _sheet()
    assert '◆ Recent private memories (cloud models are not shown these)' in sheet
    block = sheet.split('◆ Recent private memories')[1].split('\n◆')[0]
    shown = [int(x) for x in __import__('re').findall(r'^\[(\d+)\]', block, __import__('re').MULTILINE)]
    assert shown == sorted(private, reverse=True)[:10]           # the newest ten, newest first
    every = [int(x) for x in __import__('re').findall(r'^\[(\d+)\]', sheet, __import__('re').MULTILINE)]
    assert len(every) == len(set(every))                         # no memory is printed twice on one sheet


def test_private_memories_the_recent_feed_already_shows_are_not_repeated(palace):
    turn(LOCAL, 'glm')
    for i in range(3):
        _save(f'a private matter number {i}')
    sheet = _sheet()
    assert 'a private matter number 2' in sheet and '◆ Recent private memories' not in sheet


def test_a_cloud_model_gets_no_private_block_and_neither_does_anyone_with_the_filter_off(palace, monkeypatch):
    turn(LOCAL, 'glm')
    for i in range(14):
        _save(f'a private matter number {i}')
    turn(CLOUD, 'opus')
    for i in range(12):
        _save(f'cloud chatter number {i}')
    sheet = _sheet()
    assert 'Recent private memories' not in sheet and 'a private matter' not in sheet
    monkeypatch.setattr(pt, '_private_filter_on', lambda: False)
    turn(LOCAL, 'glm')
    assert 'Recent private memories' not in _sheet()             # every reader is "private" then: it would repeat the feed


def test_the_private_block_holds_a_private_persons_facts_too(palace):
    """A fact is a private-model row by its own mark or by its card's."""
    turn(LOCAL, 'glm')
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(CLOUD, 'opus')
    for i in range(20):
        _save(f'cloud chatter number {i}')
    turn(LOCAL, 'glm')
    block = _sheet().split('◆ Recent private memories')[1]
    assert 'Dr Lee is the cardiologist' in block


def test_the_private_block_is_memories_not_goal_rows(palace):
    """Goal rows are memory rows too (layer goals). The goals block shows the
    goals; a private goal's subtasks and notes came up here as "[goals] ..."."""
    turn(LOCAL, 'glm')
    msg, ok = goal_tools._create('s', 'find a new cardiologist', subtasks=['ask Dr Lee for a referral'])
    assert ok, msg                               # the goals block claims the goal; its subtask is a row of its own
    _save('a private matter')
    turn(CLOUD, 'opus')
    for i in range(20):
        _save(f'cloud chatter number {i}')
    turn(LOCAL, 'glm')
    block = _sheet().split('◆ Recent private memories')[1].split('\n◆')[0]
    assert 'a private matter' in block and 'referral' not in block and '[goals]' not in block


# ─── Who reads the answer (the hunt before Blue, 2026-12-10) ─────────────────

def test_a_turn_an_api_key_started_reads_as_cloud_on_a_private_model(palace):
    """A key is a stranger on every Mind page, and asked her instead: a REST
    chat call or an MCP ask into the chat on the private model read every
    private row, and the answer went to whoever held the key."""
    from core import token_perms
    turn(LOCAL, 'glm')
    _save('the stork keeps a hidden ledger')
    assert 'hidden ledger' in pt._search_memory('stork', 's')[0]
    with token_perms.as_caller('k1'):
        assert not pt.reader_private() and pt.cloud_turn()
        text = pt._search_memory('stork', 's')[0]
        assert 'hidden ledger' not in text and 'only available on private models' in text
        assert 'hidden ledger' not in _sheet()
        b = _save('said in a turn a key started')
    assert _row(b)[2] == 1                       # the words are still a private model's
    assert pt.reader_private()                   # her own turn, after: everything
    turn(None)
    with token_perms.as_caller('k1'):
        assert not pt.cloud_turn()               # no turn: a job a key started is still the app's


def test_a_run_whose_words_land_in_a_cloud_chat_reads_as_cloud(palace):
    """A task or an agent on a private model, written into a chat set to a
    cloud provider: core says reader='cloud' and private rows stay out of the
    results that chat's next turn sends on."""
    turn(LOCAL, 'glm')
    _save('the stork keeps a hidden ledger')
    fm.tool_context.set({'provider': LOCAL, 'model': 'glm', 'chat': 'c', 'reader': 'cloud'})
    assert not pt.reader_private() and pt.cloud_turn()
    assert 'hidden ledger' not in pt._search_memory('stork', 's')[0]
    assert 'hidden ledger' not in pt._get_recent_memories('s', count=10)[0]
    assert 'hidden ledger' not in _sheet()
    b = _save('written by the task')
    assert _row(b)[2] == 1


def test_a_deleted_fact_of_a_private_card_is_not_quoted_to_a_cloud_model(palace):
    """The fact has no mark of its own (the card is what is private), and the
    ledger's "deleted" line quotes it: both delete paths passed the row's own
    mark, so the line was public."""
    from plugins.mindpalace.routes import trash_routes
    turn(CLOUD, 'opus')
    a = _save('Dr Lee is my cardiologist', layer='entities', entity='Dr Lee')
    b = _save('Dr Lee plays the cello', layer='entities', entity='Dr Lee')
    turn(None)
    assert browse.set_entity_private(eid=_ent('Dr Lee')[0], body={'private': True})['success']
    assert _row(a)[2] == 0 and _row(b)[2] == 0
    with pt.as_user():
        msg, ok = pt._delete_memory(a, 's')                 # her tool, or the person through it
    assert ok, msg
    assert browse.delete_chunk(cid=b)['success']            # the Mind page
    text = _cloud_ledger()
    assert 'cardiologist' not in text and 'cello' not in text
    turn(None)
    assert trash_routes.restore(tid=b)['success']
    text = _cloud_ledger()
    assert 'cello' not in text
    with pt._get_connection() as conn:
        marks = conn.execute("SELECT action, wr_private FROM ledger WHERE action IN ('deleted', 'restored')").fetchall()
    assert len(marks) == 3 and all(m[1] == 1 for m in marks), marks
    turn(LOCAL)
    with pt._get_connection() as conn:
        assert 'cello' in ledger.read_block(conn.cursor(), 's')[0]


def test_the_dashboards_counts_are_of_what_the_reader_is_shown(palace):
    turn(CLOUD, 'opus')
    _save('the weather was grey')
    turn(LOCAL, 'glm')
    _save('the doctor moved the appointment')
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')

    def dash():
        with pt._get_connection() as conn:
            d = self_tools.dashboard_data(conn.cursor(), 's')
        return d['events'], d['events_7d'], d['entities']
    assert dash() == (2, 2, 1)
    turn(CLOUD)
    assert dash() == (1, 1, 0)                   # 2 minus what it can list was the private count
    turn(None)
    with pt.as_user():
        assert dash() == (2, 2, 1)               # the Self page is the person


def test_a_stamp_that_cannot_ask_keeps_the_row_and_a_reader_that_cannot_ask_is_shown_less(palace, monkeypatch):
    def boom(key, conf=None):
        raise RuntimeError('metadata')
    monkeypatch.setattr(resolve, 'is_local', boom)
    turn(LOCAL, 'glm')
    a = _save('nobody could say who wrote this')
    assert _row(a)[2] == 1
    assert not pt.reader_private()


def test_the_contact_book_answers_for_the_model_that_will_read_the_name(palace):
    """The phone daemon has no turn, and with none the book answered as the
    app: a caller matched to a private person was named to the call's cloud
    model. It asks as the call chat's model now."""
    turn(LOCAL, 'glm')
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(CLOUD)
    _save('Pat runs the bakery', layer='entities', entity='Pat')
    with pt._get_connection() as conn:
        conn.execute("UPDATE entities SET kind = 'person'")
        conn.commit()
    names = lambda: sorted(p['name'] for p in pt._get_people_provider('s'))
    turn(None)
    assert names() == ['Dr Lee', 'Pat']          # the app
    fm.tool_context.set({'chat': 'call', 'channel': 'phone', 'provider': CLOUD})
    assert names() == ['Pat']
    fm.tool_context.set({'chat': 'call', 'channel': 'phone', 'provider': 'auto'})
    assert names() == ['Pat']                    # Auto may land anywhere
    fm.tool_context.set({'chat': 'call', 'channel': 'phone', 'provider': LOCAL})
    assert names() == ['Dr Lee', 'Pat']


# ─── The memory split starts OFF (2.18), and nothing that was kept is shown for it ────────────────
# Before, it was on unless switched off, and an install that never touched the switch has no value
# in its settings file. Read as "off by default", every such install would have shown its
# private-model rows to cloud models the day it updated.

@pytest.fixture
def split(palace, tmp_path, monkeypatch):
    """The real reader and the real settle, on a settings file of this test's own."""
    f = tmp_path / 'webui' / 'plugins' / 'mindpalace.json'
    monkeypatch.setattr(pt, '_settings_file', lambda: f)
    monkeypatch.setattr(pt, '_private_filter_on', _REAL_FILTER_ON)
    import core.api_fastapi  # noqa: F401  (the routes import through it)
    from core.routes import plugins as routes

    def patch_settings(name, patch):
        assert name == 'mindpalace'
        held = json.loads(f.read_text(encoding='utf-8')) if f.exists() else {}
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({**held, **patch}), encoding='utf-8')
        return {**held, **patch}
    monkeypatch.setattr(routes, 'patch_plugin_settings', patch_settings)
    from core import notify
    notices = []
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: notices.append((a, k)))

    def write(text):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding='utf-8')
    return SimpleNamespace(file=f, write=write, read=lambda: json.loads(f.read_text(encoding='utf-8')),
                           notices=notices)


@pytest.mark.parametrize('held, on', [
    (None, True),                                           # no file at all
    ('{}', True), ('{"daily_enabled": true}', True),        # a file from before the switch existed
    ('{"private_model_filter": true}', True),
    ('{"private_model_filter": false}', False),             # the ONE way it is off
    ('{"private_model_filter": 0}', True), ('{"private_model_filter": ""}', True),
    ('{"private_model_filter": null}', True), ('{"private_model_filter": "false"}', True),
    ('{"private_model_filter": fal', True),                 # cut short
    ('[false]', True),                                      # not a settings object
])
def test_only_a_written_false_turns_the_split_off(split, held, on):
    if held is not None:
        split.write(held)
    assert pt._private_filter_on() is on, held


def test_the_setting_has_no_default_so_a_missing_file_is_never_seeded_off():
    """The loader writes manifest defaults into a settings file that is not there (a reset, a restore
    without it). With `default: false` that seed switched the split off over rows that are kept."""
    manifest = json.loads((PLUGIN / 'plugin.json').read_text(encoding='utf-8'))
    field = next(f for f in manifest['capabilities']['settings'] if f.get('key') == 'private_model_filter')
    assert 'default' not in field
    seeded = {f['key']: f['default'] for f in manifest['capabilities']['settings'] if 'key' in f and 'default' in f}
    assert 'private_model_filter' not in seeded


def test_a_memory_with_nothing_kept_starts_with_the_split_off(split):
    turn(CLOUD, 'opus')
    _save('the weather was grey')
    turn(None)
    assert pt._private_filter_on() is True                  # not written yet: on
    assert pt.settle_split() is False
    assert split.read() == {'private_model_filter': False} and pt._private_filter_on() is False
    assert pt.settle_split() is None                        # once


def _private_memory():
    turn(LOCAL, 'qwen3')
    _save('the doctor moved the appointment')


def _private_card():
    turn(CLOUD, 'opus')
    msg, ok = pt._save_memory('Ada keeps bees', 's', layer='entities', entity='Ada')
    assert ok, msg
    with pt._get_connection() as conn:
        conn.execute("UPDATE entities SET wr_private = 1 WHERE name = 'Ada'")
        conn.commit()


def _private_row_in_the_trash():
    _private_memory()
    with pt._get_connection() as conn:
        cid = conn.execute('SELECT id FROM chunks WHERE wr_private = 1').fetchone()[0]
    turn(None)
    assert browse.delete_chunk(cid=cid).get('success')
    with pt._get_connection() as conn:
        assert not conn.execute('SELECT 1 FROM chunks WHERE wr_private = 1').fetchone()


def _private_document():
    turn(LOCAL, 'qwen3')
    msg, ok = pt._save_memory('A long note about the house on the hill. ' * 4, 's', layer='knowledge')
    assert ok, msg
    with pt._get_connection() as conn:
        assert not conn.execute('SELECT 1 FROM chunks WHERE wr_private = 1').fetchone()


def _only_a_ledger_line_is_left():
    """A private memory deleted for good: no row anywhere, and the ledger still quotes it."""
    _private_memory()
    with pt._get_connection() as conn:
        conn.execute('DELETE FROM chunks')
        conn.commit()
        assert conn.execute('SELECT 1 FROM ledger WHERE wr_private = 1').fetchone()


@pytest.mark.parametrize('plant', [_private_memory, _private_card, _private_row_in_the_trash, _private_document,
                                   _only_a_ledger_line_is_left])
def test_an_install_that_keeps_anything_for_private_models_keeps_the_split_on(split, plant):
    split.write('{"daily_enabled": true}')                  # a file from before the switch existed
    plant()
    turn(None)
    assert pt.settle_split() is True
    assert split.read() == {'daily_enabled': True, 'private_model_filter': True}
    assert pt._private_filter_on() is True


@pytest.mark.parametrize('said', [True, False])
def test_a_switch_that_was_written_is_never_settled_again(split, said):
    split.write(json.dumps({'private_model_filter': said}))
    _private_memory()
    turn(None)
    assert pt.settle_split() is None
    assert split.read() == {'private_model_filter': said}


def test_a_memory_that_cannot_be_asked_is_kept_on_and_written_down(split, monkeypatch):
    monkeypatch.setattr(pt, '_ensure_db', lambda: False)
    assert pt.settle_split() is True
    assert split.read() == {'private_model_filter': True}


def test_a_settings_file_that_cannot_be_read_is_left_alone_and_the_split_stays_on(split):
    split.write('{"private_model_filter": fal')
    assert pt.settle_split() is None
    assert split.file.read_text(encoding='utf-8') == '{"private_model_filter": fal'
    assert pt._private_filter_on() is True


def test_a_write_that_fails_leaves_the_split_on(split, monkeypatch):
    from core.routes import plugins as routes
    monkeypatch.setattr(routes, 'patch_plugin_settings', lambda *a: (_ for _ in ()).throw(OSError('disk full')))
    assert pt.settle_split() is None and pt._private_filter_on() is True


def test_the_ready_hook_settles_the_split_at_boot_and_not_on_every_reload(split, monkeypatch):
    from plugins.mindpalace.hooks import ready
    from plugins.mindpalace.tools import import_tools
    monkeypatch.setattr(import_tools, 'nudge_if_pending', lambda config: None)
    ready.plugins_ready(SimpleNamespace(metadata={'reason': 'reload', 'plugin': 'email'}))
    assert not split.file.exists()
    ready.plugins_ready(SimpleNamespace(metadata={}))
    assert split.read() == {'private_model_filter': False}


# ─── "Local models only" on a card: a fact that is private from its first moment ────────────────

def _fact(**body):
    turn(None)
    return browse.create_chunk(body={'content': 'Tom listens to pop in the car', 'scope': 's', 'layer': 'entities',
                                     'entity': 'Tom', **body})


def test_a_fact_ticked_local_only_is_private_from_the_insert(palace):
    turn(CLOUD, 'opus')
    msg, ok = pt._save_memory('Tom listens to Sinatra', 's', layer='entities', entity='Tom')
    assert ok, msg
    out = _fact(private=True)
    assert out['success'] and out['private'] is True and out['split'] is True
    with pt._get_connection() as conn:
        row = conn.execute("SELECT id, wr_private, wr_provider FROM chunks WHERE content LIKE '%pop in the car%'").fetchone()
        assert row[1:] == (1, None)                                     # marked, and nobody's model wrote it
        assert conn.execute('SELECT wr_private FROM entities WHERE name = ?', ('Tom',)).fetchone()[0] == 0
        lines = conn.execute('SELECT wr_private, summary FROM ledger WHERE target = ?', (str(row[0]),)).fetchall()
    assert lines and all(l[0] == 1 for l in lines), lines               # its ledger line quotes it: private too
    turn(CLOUD, 'opus')
    seen, _ = pt._search_memory('Tom listens', 's')
    assert 'Sinatra' in seen and 'pop in the car' not in seen and '1 more' in seen
    turn(LOCAL, 'qwen3')
    assert 'pop in the car' in pt._search_memory('Tom listens', 's')[0]


def test_a_fact_added_plain_is_as_before_and_the_tick_must_be_a_yes_or_no(palace):
    out = _fact()
    assert out['success'] and out['private'] is False
    with pt._get_connection() as conn:
        assert conn.execute("SELECT wr_private FROM chunks WHERE content LIKE '%pop in the car%'").fetchone()[0] == 0
    assert _fact(private='yes')[1] == 400 and _fact(private=1)[1] == 400
    turn(None)
    out = browse.create_chunk(body={'content': 'a long note', 'scope': 's', 'layer': 'knowledge', 'private': True})
    assert out[1] == 400 and 'Library' in out[0]['error']


def test_a_mark_made_while_the_split_is_off_says_so(palace, monkeypatch):
    out = _fact()
    with pt._get_connection() as conn:
        cid = conn.execute("SELECT id FROM chunks WHERE content LIKE '%pop in the car%'").fetchone()[0]
    monkeypatch.setattr(pt, '_private_filter_on', lambda: False)
    assert browse.set_private(cid=cid, body={'private': True}) == {'success': True, 'private': True, 'split': False}
    assert _fact(private=True)['split'] is False


# ─── Private rows that ARRIVE where the split is off switch it on (Krem 2026-12-12) ─────────────
# A new install starts with the split off. Rows brought in from an install where they were hidden
# would be read by every model here, with nothing said.

def _export_of(text, provider, layer='events'):
    turn(provider, 'qwen3' if provider == LOCAL else 'opus')
    _save(text)
    turn(None)
    return transfer.export_data(query={'scope': 's', 'layer': layer})


def test_private_rows_arriving_where_the_split_is_off_switch_it_on(split):
    data = _export_of('a private row leaves home', LOCAL)
    split.write('{"private_model_filter": false}')
    out = transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'events'})
    assert out.get('success') and out['imported'] == 1 and out['split_switched_on'] is True, out
    assert split.read() == {'private_model_filter': True}
    turn(CLOUD)
    assert 'leaves home' not in pt._search_memory('private row', 'dst')[0]


def test_public_rows_arriving_leave_the_split_as_it_is(split):
    data = _export_of('the weather was grey', CLOUD)
    split.write('{"private_model_filter": false}')
    out = transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'events'})
    assert out.get('success') and out['imported'] == 1 and 'split_switched_on' not in out, out
    assert split.read() == {'private_model_filter': False}


def test_private_rows_arriving_where_the_split_is_on_say_nothing(split):
    data = _export_of('a private row leaves home', LOCAL)
    split.write('{"private_model_filter": true}')
    out = transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'events'})
    assert out.get('success') and 'split_switched_on' not in out, out


def test_an_import_that_is_refused_switches_nothing(split):
    data = _export_of('a private row leaves home', LOCAL)
    split.write('{"private_model_filter": false}')
    out = transfer.import_data(body={'scope': '', 'data': data})
    assert out[1] == 400 and split.read() == {'private_model_filter': False}


def test_a_private_document_arriving_in_a_library_zip_switches_the_split_on(split, tmp_path):
    turn(LOCAL, 'qwen3')
    msg, ok = pt._save_memory('the lab results came back fine', 's', layer='knowledge', label='lab results')
    assert ok, msg
    turn(None)
    report, err = library.export_scope_zip('s', tmp_path / 'lib.zip')
    assert not err, err
    split.write('{"private_model_filter": false}')
    report, err = library.import_scope_zip('dst', tmp_path / 'lib.zip')
    assert not err and report['imported'] == 1 and report['split_switched_on'] is True, (report, err)
    assert split.read() == {'private_model_filter': True}
    turn(CLOUD)
    assert 'lab results' not in library.catalog_text('dst')[0]


def test_a_private_day_arriving_switches_the_split_on(split, monkeypatch):
    """The daily layer has its own import (tools/daily.py import_days): the same seam counts it."""
    with pt._get_connection() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO chunks (layer, scope, content, created, updated) VALUES ('events', 's', 'x', ?, ?)",
                    (pt._now(), pt._now()))
        cid = cur.lastrowid
        with pt.arrivals() as came:
            pt._apply_writer(cur, cid, {'model': 'qwen3', 'provider': LOCAL, 'private': True})
            pt._apply_writer(cur, cid, {'model': 'opus', 'provider': CLOUD})
        conn.commit()
    assert came == [cid]
    with pt._get_connection() as conn:                      # outside an import nothing is counted
        pt._apply_writer(conn.cursor(), cid, {'model': 'qwen3', 'provider': LOCAL, 'private': True})
    assert came == [cid]
    src = (PLUGIN / 'tools' / 'daily.py').read_text(encoding='utf-8')
    assert 'pt._apply_writer(cur, cid, c.get(\'writer\'))' in src, "the daily import no longer goes through the seam"


def test_a_switch_that_cannot_be_written_is_said_loudly_and_the_import_stands(split, monkeypatch, caplog):
    data = _export_of('a private row leaves home', LOCAL)
    split.write('{"private_model_filter": false}')
    from core.routes import plugins as routes
    monkeypatch.setattr(routes, 'patch_plugin_settings', lambda *a: (_ for _ in ()).throw(OSError('disk full')))
    with caplog.at_level('ERROR'):
        out = transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'events'})
    assert out.get('success') and 'split_switched_on' not in out
    assert any('could not be switched on' in r.message for r in caplog.records)


# ─── The hunt before dev (2026-12-13) ────────────────────────────────────────

def test_a_private_card_landing_on_a_card_already_here_switches_the_split_on(split):
    """The card's fields arrive as a private model's and the card here becomes private, by a mark
    made beside _apply_writer: it was not counted, and the split stayed off over it."""
    turn(LOCAL)
    _save('Dr Lee is the cardiologist', layer='entities', entity='Dr Lee')
    turn(None)
    with pt._get_connection() as conn:
        conn.execute("UPDATE entities SET meta = ? WHERE name = 'Dr Lee'",
                     (json.dumps({'fields': {'phone': '555-0100'}}),))
        conn.commit()
    data = transfer.export_data(query={'scope': 's', 'layer': 'entities'})
    data['chunks'] = []                                     # the card alone: no fact of its own is marked
    assert data['entities'][0]['writer'].get('private')
    turn(CLOUD)
    msg, ok = pt._save_memory('Dr Lee was on the radio', 'dst', layer='entities', entity='Dr Lee')
    assert ok, msg
    turn(None)
    split.write('{"private_model_filter": false}')
    out = transfer.import_data(body={'scope': 'dst', 'data': data, 'expect_layer': 'entities'})
    assert isinstance(out, dict) and not out.get('error'), out
    assert _ent('Dr Lee', 'dst')[3] == 1
    assert out.get('split_switched_on') is True, out
    assert split.read() == {'private_model_filter': True}


def test_a_split_that_is_off_over_private_rows_is_said_once_and_not_switched(split):
    """A mind.db put back by hand after this install was settled off: nobody can tell that from a
    person who switched it off, so it is said (a once-ever row) and left."""
    split.write('{"private_model_filter": false}')
    _private_memory()
    turn(None)
    assert pt.settle_split() is None
    assert split.read() == {'private_model_filter': False}
    (args, kw), = split.notices
    assert kw.get('once') is True and kw.get('key') == 'mindpalace:split-off-over-private'
    assert 'cloud models' in args[2] and 'Settings > Behavior' in args[2]


def test_a_split_that_is_off_with_nothing_private_or_on_says_nothing(split):
    split.write('{"private_model_filter": false}')
    turn(CLOUD, 'opus')
    _save('the weather was grey')
    turn(None)
    assert pt.settle_split() is None and split.notices == []
    split.write('{"private_model_filter": true}')
    _private_memory()
    turn(None)
    assert pt.settle_split() is None and split.notices == []


def test_a_memory_that_cannot_be_asked_says_nothing_about_an_off_split(split, monkeypatch):
    split.write('{"private_model_filter": false}')
    monkeypatch.setattr(pt, '_ensure_db', lambda: False)
    assert pt.settle_split() is None and split.notices == []
    assert split.read() == {'private_model_filter': False}
