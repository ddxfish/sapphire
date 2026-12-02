"""Per-tab per-scope import/export (2026-07-11). One layer × one scope per
file; entity refs by name; additive + idempotent import; self-sheet imports
never clobber a living sheet.

Package-path imports on purpose (see test_mindpalace_metadata's docstring).
"""
import json

import pytest

import core.chat.function_manager as fm
from plugins.mindpalace.tools import palace_tools as pt
from plugins.mindpalace.tools import self_tools as st
from plugins.mindpalace.routes import browse, transfer


class _FakeEmbedder:
    provider_id = "fake"

    @property
    def available(self):
        return False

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
    monkeypatch.setattr(pt, "_get_embedder", lambda: _FakeEmbedder(), raising=False)
    return pt


def _export(scope, layer):
    out = transfer.export_data(query={'scope': scope, 'layer': layer})
    assert isinstance(out, dict) and out.get('format'), out
    return out


def _import(scope, data, expect=None):
    return transfer.import_data(body={'scope': scope, 'data': data,
                                      'expect_layer': expect})


def test_events_roundtrip_with_edges_and_idempotence(palace):
    with pt._get_connection() as conn:
        ts = pt._now()
        conn.execute("INSERT INTO entities (name, scope, created, updated) "
                     "VALUES ('Krem', 'src', ?, ?)", (ts, ts))
        conn.commit()
    pt._save_memory("talked with Krem about the boat", 'src', label='harbor')
    pt._save_memory("quiet day at the bench", 'src', favorite=True)
    data = _export('src', 'events')
    assert data['counts']['chunks'] == 2
    krem_chunk = next(c for c in data['chunks'] if 'Krem' in c['content'])
    assert krem_chunk['mentions'] == ['Krem']       # edge travels as a NAME

    # Target scope has its own Krem — edges re-seed against it.
    with pt._get_connection() as conn:
        ts = pt._now()
        conn.execute("INSERT INTO entities (name, scope, created, updated) "
                     "VALUES ('Krem', 'dst', ?, ?)", (ts, ts))
        conn.commit()
    r = _import('dst', data, expect='events')
    assert r['imported'] == 2 and r['edges_seeded'] == 1
    out, ok = pt._search_memory("boat", 'dst')
    assert ok and 'talked with Krem' in out
    with pt._get_connection() as conn:
        label, meta = conn.execute(
            "SELECT label, meta FROM chunks WHERE scope = 'dst' "
            "AND content = 'talked with Krem about the boat'").fetchone()
        fav = conn.execute(
            "SELECT favorite FROM chunks WHERE scope = 'dst' "
            "AND content = 'quiet day at the bench'").fetchone()[0]
    assert label == 'harbor' and fav == 1
    assert json.loads(meta)['import_src'] == 'src'   # provenance
    # Idempotent: same file again → everything skips.
    r2 = _import('dst', data, expect='events')
    assert r2['imported'] == 0 and r2['skipped'] == 2


def test_entities_roundtrip_fields_kind_headline(palace):
    eid = browse.create_entity(body={'name': 'Jane', 'kind': 'thing',
                                     'scope': 'src'})['id']
    browse.update_entity(eid=eid, body={'headline': 'her home server',
                                        'fields': {'location': 'the rack',
                                                   'nicknames': 'the rack'}})
    pt._save_memory("Jane runs the nightly backups", 'src',
                    layer='entities', entity='Jane')
    data = _export('src', 'entities')
    assert data['counts']['entities'] == 1
    r = _import('dst', data, expect='entities')
    assert r['entities_upserted'] == 1 and r['imported'] == 2   # headline + fact
    ents = browse.list_entities(query={'scope': 'dst'})['entities']
    jane = next(e for e in ents if e['name'] == 'Jane')
    assert jane['kind'] == 'thing'
    assert jane['headline'] == 'her home server'
    assert jane['meta']['fields']['location'] == 'the rack'
    assert jane['chunk_count'] == 2


def test_self_import_never_clobbers_living_sheet(palace):
    st.write_section('src', 'identity', "I am the source sheet")
    # Free self saves land in events since the retirement — a modern 'self'
    # export carries the sheet only.
    pt._save_memory("a free self note from src", 'src', layer='self')
    data = _export('src', 'self')
    st.write_section('dst', 'identity', "I am the target sheet")
    r = _import('dst', data, expect='self')
    assert r['imported'] == 1 and r['arrived_as_history'] == 1
    with pt._get_connection() as conn:
        cur = conn.cursor()
        current = st._current_sections(cur, 'dst')
    assert current['identity']['content'] == "I am the target sheet"   # untouched
    # The incoming identity is queryable as history.
    with pt._get_connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE scope = 'dst' AND layer = 'self' "
            "AND json_extract(meta, '$.section') = 'identity' "
            "AND json_extract(meta, '$.superseded_at') IS NOT NULL").fetchone()[0]
    assert n == 1
    # Into an EMPTY scope the same file's identity becomes current.
    r2 = _import('fresh', data, expect='self')
    assert r2['arrived_as_history'] == 0
    with pt._get_connection() as conn:
        current = st._current_sections(conn.cursor(), 'fresh')
    assert current['identity']['content'] == "I am the source sheet"


def test_legacy_self_file_free_notes_arrive_as_events(palace):
    """Pre-retirement export files carry free self notes — they arrive as
    events wearing the was_self_layer stamp (the migration's contract
    applied at the door), never invisible in the retired layer. Re-import
    stays a no-op even though the rows changed layers in flight."""
    data = {'format': 'mindpalace-export', 'version': 1, 'layer': 'self',
            'scope': 'old-install',
            'chunks': [
                {'content': 'I chose my own birthday', 'label': 'self',
                 'created': '2026-02-01T00:00:00+00:00', 'meta': {}},
                {'content': 'quiet identity thought',
                 'created': '2026-03-01T00:00:00+00:00', 'meta': {}},
            ]}
    r = _import('dst', data, expect='self')
    assert r['imported'] == 2
    with pt._get_connection() as conn:
        rows = conn.execute(
            "SELECT layer, json_extract(meta, '$.was_self_layer') "
            "FROM chunks WHERE scope = 'dst'").fetchall()
    assert rows and all(r == ('events', 1) for r in rows)
    r2 = _import('dst', data, expect='self')
    assert r2['imported'] == 0 and r2['skipped'] == 2


def test_derived_from_provenance_travels_intra_file(palace):
    with pt._get_connection() as conn:
        ts = pt._now()
        cur = conn.cursor()
        cur.execute("INSERT INTO chunks (layer, scope, content, created, updated) "
                    "VALUES ('events', 'src', 'the original tangle', ?, ?)", (ts, ts))
        orig = cur.lastrowid
        cur.execute("INSERT INTO chunks (layer, scope, content, created, updated) "
                    "VALUES ('events', 'src', 'the distilled part', ?, ?)", (ts, ts))
        part = cur.lastrowid
        cur.execute("INSERT INTO edges (src_type, src_id, dst_type, dst_id, kind, weight, created) "
                    "VALUES ('chunk', ?, 'chunk', ?, 'derived_from', 1.0, ?)",
                    (part, orig, ts))
        conn.commit()
    data = _export('src', 'events')
    r = _import('dst', data, expect='events')
    assert r['imported'] == 2
    with pt._get_connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM edges d "
            "JOIN chunks a ON a.id = d.src_id JOIN chunks b ON b.id = d.dst_id "
            "WHERE d.kind = 'derived_from' AND a.scope = 'dst' AND b.scope = 'dst' "
            "AND a.content = 'the distilled part' "
            "AND b.content = 'the original tangle'").fetchone()[0]
    assert n == 1


def test_refusals_wrong_layer_bad_format_bad_version(palace):
    pt._save_memory("an event", 'src')
    data = _export('src', 'events')
    out = _import('dst', data, expect='self')
    assert out[1] == 400 and 'Events tab' in out[0]['error']
    assert _import('dst', {'format': 'nope'})[1] == 400
    assert _import('dst', {**data, 'version': 99})[1] == 400
    assert transfer.export_data(query={'scope': 'src'})[1] == 400   # layer required


def test_import_strips_foreign_lineage_ids(palace):
    """Lane-2 scout (2026-07-27, reproduced): derived_from/promoted_to are
    per-install ids — carried across, they resolve to unrelated local chunks
    and fold_promotion_clones deletes the import as a false 'clone'. The
    door strips them; intra-file provenance travels as derived_from_idx."""
    pt._save_memory("an innocent local memory", 'dst')
    data = {'format': 'mindpalace-export', 'version': 1, 'layer': 'self',
            'scope': 'other-box',
            'chunks': [{'content': 'imported note with foreign lineage',
                        'created': '2026-03-01T00:00:00+00:00',
                        'meta': {'derived_from': 1, 'promoted_to': [2, 3]}}]}
    r = _import('dst', data, expect='self')
    assert r['imported'] == 1
    with pt._get_connection() as conn:
        meta = json.loads(conn.execute(
            "SELECT meta FROM chunks WHERE scope = 'dst' AND content LIKE "
            "'imported note%'").fetchone()[0])
    assert 'derived_from' not in meta and 'promoted_to' not in meta
    assert meta['was_self_layer'] is True
    out = browse.maintenance(body={'action': 'fold_promotion_clones',
                                   'scope': 'dst', 'confirm': 'dst'})
    assert out['retired_reworded'] == 0 and out['folded_identical'] == 0


def test_import_strips_foreign_import_keys(palace):
    """Release hunt 2026-11-06 (reproduced): import_key names the SOURCE
    install's classic rows (ids dense from 1 everywhere). Carried across, it
    shadows this install's own classic rows as 'already imported' and Scrub
    could then delete them. library_migrated points at a doc the file lacks."""
    data = {'format': 'mindpalace-export', 'version': 1, 'layer': 'self',
            'scope': 'other-box',
            'chunks': [{'content': 'imported note with a foreign import key',
                        'created': '2026-03-01T00:00:00+00:00',
                        'meta': {'import_key': 'v2:memories:1',
                                 'library_migrated': 'v1-boot'}}]}
    assert _import('dst', data, expect='self')['imported'] == 1
    with pt._get_connection() as conn:
        meta = json.loads(conn.execute(
            "SELECT meta FROM chunks WHERE scope = 'dst' AND content LIKE "
            "'imported note%'").fetchone()[0])
    assert 'import_key' not in meta and 'library_migrated' not in meta


def test_import_sanitizes_legacy_section_names(palace):
    """Lane-2 scout (2026-07-27, reproduced): a pre-rename export carries
    section='projects' — raw, it resurrects a live projects box beside
    growing. The door routes it through the sanitizer alias, so it arrives
    as growing HISTORY."""
    st.write_section('dst2', 'growing', 'boat build (important)')
    data = {'format': 'mindpalace-export', 'version': 1, 'layer': 'self',
            'scope': 'old-box',
            'chunks': [{'content': 'old projects list',
                        'created': '2026-02-01T00:00:00+00:00',
                        'meta': {'section': 'projects'}}]}
    r = _import('dst2', data, expect='self')
    assert r['imported'] == 1 and r['arrived_as_history'] == 1
    with pt._get_connection() as conn:
        cur = conn.cursor()
        current = st._current_sections(cur, 'dst2')
        assert 'projects' not in current                 # never resurrected
        assert current['growing']['content'] == 'boat build (important)'
        sec, sup = cur.execute(
            "SELECT json_extract(meta,'$.section'), "
            "json_extract(meta,'$.superseded_at') FROM chunks WHERE "
            "scope='dst2' AND content='old projects list'").fetchone()
    assert sec == 'growing' and sup is not None          # aliased, history


# ─── goals: a subtask and a note stay on their own goal (hunt, 2026-12-01) ───

def _goal_rows(scope):
    with pt._get_connection() as conn:
        return {r[1]: (r[0], json.loads(r[2] or '{}')) for r in conn.execute(
            "SELECT id, content, meta FROM chunks WHERE layer = 'goals' AND scope = ?", (scope,))}


def test_goals_roundtrip_ties_subtasks_and_notes_to_the_new_rows(palace):
    """They name their goal by row id, which is this install's alone. The file
    carries each one's goal as a place in the file; the import re-makes the
    link with the ids it just minted."""
    from plugins.mindpalace.tools import goal_tools as gt
    gt._create('home', "a goal that is only in the way")            # so ids differ between the two scopes
    msg, ok = gt._create('home', "Plant the garden", subtasks=["buy seeds"])
    assert ok, msg
    gid = int(msg.split('[')[1].split(']')[0])
    out, ok = gt._update('home', gid, progress_note="beds are dug", ai=False)
    assert ok, out

    data = json.loads(json.dumps(_export('home', 'goals')))          # as it would travel in a file
    res = _import('away', data, expect='goals')
    assert res.get('success') and res['imported'] == 4, res

    home, away = _goal_rows('home'), _goal_rows('away')
    new_goal = away["Plant the garden"][0]
    assert new_goal != gid
    assert away["buy seeds"][1]['parent_goal'] == new_goal
    assert away["beds are dug"][1]['progress_of'] == new_goal
    assert home["buy seeds"][1]['parent_goal'] == gid, "the source rows are untouched"
    with pt._get_connection() as conn:
        cur = conn.cursor()
        assert [s['title'] for s in gt._subtasks_of(cur, gid, 'home')] == ["buy seeds"], "and nothing new hangs on the old goal"
        assert [s['title'] for s in gt._subtasks_of(cur, new_goal, 'away')] == ["buy seeds"]
        kinds = {r[0] for r in cur.execute(
            "SELECT kind FROM edges WHERE dst_type = 'chunk' AND dst_id = ?", (new_goal,))}
    assert {'subtask_of', 'progress_of'} <= kinds

    again = _import('away', data, expect='goals')
    assert again['imported'] == 0, "and a second import of the same file adds nothing"


def test_a_goals_file_carrying_another_installs_ids_attaches_to_nothing(palace):
    """A file from before the link travelled by place (or from another install)
    has only the foreign row id. It used to be kept: the subtask attached itself
    to whichever local goal held that number, in any scope, and went when that
    goal was deleted."""
    from plugins.mindpalace.tools import goal_tools as gt
    msg, ok = gt._create('home', "My own goal, nothing to do with the file")
    local = int(msg.split('[')[1].split(']')[0])
    data = {'format': transfer.FORMAT, 'version': transfer.VERSION, 'layer': 'goals', 'scope': 'elsewhere',
            'entities': [], 'chunks': [
                {'content': "a goal from elsewhere", 'created': '2026-01-01T00:00:00', 'meta': {'goal_status': 'active'}},
                {'content': "its subtask", 'created': '2026-01-01T00:00:01',
                 'meta': {'goal_status': 'active', 'parent_goal': local}},
                {'content': "its note", 'created': '2026-01-01T00:00:02', 'meta': {'progress_of': local}}]}
    res = _import('global', data, expect='goals')
    assert res.get('success') and res['imported'] == 3, res
    rows = _goal_rows('global')
    assert 'parent_goal' not in rows["its subtask"][1] and 'progress_of' not in rows["its note"][1]
    with pt._get_connection() as conn:
        assert gt._subtasks_of(conn.cursor(), local, 'home') == []
    out, ok = gt._delete('home', local)
    assert ok and len(_goal_rows('global')) == 3, "deleting the local goal takes none of the imported rows"
