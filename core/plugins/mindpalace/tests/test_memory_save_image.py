"""memory_save_image (2026-09-09): any core.images handle → a library image
under a topic. Dedup by content hash, topic match either level (case-
insensitive) else a new Category, private_key gate, receipt carries the id,
and the doc: round-trip back through core.images / memory_view_image.
"""
import io

import pytest
from PIL import Image

import core.images as ci
from plugins.mindpalace.tools import library as lib
from plugins.mindpalace.tools import library_tools as lt


def _png(color=(200, 30, 60), w=48, h=32):
    buf = io.BytesIO()
    Image.new('RGB', (w, h), color).save(buf, 'PNG')
    return buf.getvalue()


def _docs(scope='default'):
    with lib.get_connection() as conn:
        return conn.execute('SELECT id, title, collection_id, private_key, meta FROM documents '
                            "WHERE scope = ? AND kind = 'image'", (scope,)).fetchall()


def test_save_from_path_creates_the_topic(tmp_path):
    p = tmp_path / 'cat photo.png'
    p.write_bytes(_png())
    text, ok = lib.save_image('default', str(p), 'Pets', caption='Marlow on the porch')
    assert ok and 'Saved [doc ' in text and '▸ Pets' in text and 'memory_view_image(document_id=' in text
    (did, title, cid, pk, meta), = _docs()
    assert title == 'Marlow on the porch' and pk is None
    with lib.get_connection() as conn:
        name, parent = conn.execute('SELECT name, parent_id FROM collections WHERE id = ?', (cid,)).fetchone()
    assert name == 'Pets' and parent is None
    assert '"import_key": "img:' in meta and 'cat photo.png' in meta      # provenance
    src, thumb, _r, ext = lib.image_paths('default', did)
    assert src.name == 'cat photo.png' and thumb and ext == '.png'


def test_dedup_by_content_per_scope(tmp_path):
    p = tmp_path / 'a.png'
    p.write_bytes(_png())
    text1, ok1 = lib.save_image('default', str(p), 'Pets')
    text2, ok2 = lib.save_image('default', str(p), 'Other topic')
    assert ok1 and ok2 and text2.startswith('Already in the library as [doc ')
    assert len(_docs()) == 1
    text3, ok3 = lib.save_image('work', str(p), 'Pets')     # another scope: its own copy
    assert ok3 and 'Saved' in text3 and len(_docs('work')) == 1


def test_topic_matches_existing_category_or_topic_case_insensitive(tmp_path):
    cat, _ = lib.create_collection('default', 'Family')
    top, _ = lib.create_collection('default', 'Holidays', parent_id=cat)
    p = tmp_path / 'x.png'
    p.write_bytes(_png((1, 2, 3)))
    text, ok = lib.save_image('default', str(p), 'holidays')
    assert ok and '▸ Holidays' in text
    assert _docs()[0][2] == top
    with lib.get_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM collections WHERE scope = ?', ('default',)).fetchone()[0] == 2


def test_private_key_gates_the_saved_image(tmp_path):
    p = tmp_path / 'k.png'
    p.write_bytes(_png((9, 9, 9)))
    text, ok = lib.save_image('default', str(p), 'Secrets', caption='keyed', private_key='word')
    assert ok and '(private)' in text
    did = _docs()[0][0]
    with pytest.raises(LookupError):
        lib.image_source('default', did)
    assert lib.image_source('default', did, private_key='word')[1].startswith(f'[doc {did}] keyed')


def test_bad_inputs_are_honest(tmp_path):
    assert lib.save_image('default', 'relative/x.png', 'Pets')[1] is False
    assert lib.save_image('default', str(tmp_path / 'none.png'), 'Pets')[1] is False
    p = tmp_path / 'y.png'
    p.write_bytes(_png())
    text, ok = lib.save_image('default', str(p), '   ')
    assert not ok and 'topic' in text.lower()
    assert len(_docs()) == 0


def test_doc_round_trip_through_core_images_and_memory_view_image(tmp_path, monkeypatch):
    p = tmp_path / 'trip.png'
    p.write_bytes(_png((0, 200, 0), 300, 100))
    text, ok = lib.save_image('default', str(p), 'Trips', caption='lake at dusk')
    did = _docs()[0][0]
    from plugins.mindpalace.tools import palace_tools as pt
    monkeypatch.setattr(ci, '_scope', lambda: 'default')
    monkeypatch.setattr(pt, '_get_current_scope', lambda: 'default')
    r = ci.resolve(f'doc:{did}')
    assert r.origin == 'library' and r.media_type == 'image/png' and 'lake at dusk' in r.label
    out, ok = lt.execute('memory_view_image', {'document_id': did}, {})
    assert ok and out['images'][0]['media_type'] == 'image/jpeg'
    assert f'[doc {did}] lake at dusk' in out['text'] and '300x100' in out['text'] and 'library' in out['text']
    monkeypatch.setattr(ci, '_scope', lambda: 'other')
    out, ok = lt.execute('memory_view_image', {'document_id': did}, {})
    assert not ok and 'No image' in out
    # img:/path lanes need no memory scope — the palace gate must not block them
    monkeypatch.setattr(pt, '_get_current_scope', lambda: None)
    out, ok = lt.execute('local_view_images', {'paths': [str(p)]}, {})
    assert ok and out['images'][0]['media_type'] == 'image/jpeg' and 'from disk' in out['text']
    monkeypatch.setattr(ci, 'resolve', lambda src, **kw: ci.Resolved(_png(), 'image/png', 'img:x.png', 'chat'))
    out, ok = lt.execute('memory_view_image', {'image_id': 'img:x.png'}, {})
    assert ok and 'from this chat' in out['text']                 # the retired image_view's img: lane lives here
    assert lt.execute('memory_view_image', {'image_id': 'doc:3'}, {})[1] is False


def test_tool_execute_routes_to_save_image(monkeypatch, tmp_path):
    from plugins.mindpalace.tools import palace_tools as pt
    monkeypatch.setattr(pt, '_get_current_scope', lambda: 'default')
    p = tmp_path / 'z.png'
    p.write_bytes(_png((5, 6, 7)))
    text, ok = lt.execute('memory_save_image', {'source': str(p), 'topic': 'Zed', 'caption': 'zee'}, {})
    assert ok and 'Saved [doc' in text and '▸ Zed' in text
    monkeypatch.setattr(pt, '_get_current_scope', lambda: None)
    text, ok = lt.execute('memory_save_image', {'source': str(p), 'topic': 'Zed'}, {})
    assert not ok and 'unavailable' in text



def test_she_cannot_save_an_image_into_the_global_scope(tmp_path, monkeypatch):
    """Her one library write. Global is read-only for her, as it is for
    save_memory and the goal tools (v3 rung 1, 2026-12-01)."""
    from plugins.mindpalace.tools import palace_tools as pt
    monkeypatch.setattr(pt, '_get_current_scope', lambda: 'global')
    called = []
    monkeypatch.setattr(lib, 'save_image', lambda *a, **k: called.append(a) or ("saved", True))
    out, ok = lt.execute('memory_save_image', {'source': 'x.png', 'topic': 'boats'}, None)
    assert not ok and 'read-only' in out and called == []
    monkeypatch.setattr(pt, '_get_current_scope', lambda: 'default')
    out, ok = lt.execute('memory_save_image', {'source': 'x.png', 'topic': 'boats'}, None)
    assert ok and len(called) == 1


def test_the_librarys_start_up_work_is_done_for_every_person_as_them(monkeypatch):
    """v3 rung 4-11a: the boot timer is the house's. Its steps resume imports,
    migrate, merge duplicates (which deletes) and backfill: each on ONE
    person's library, so each runs per person and never on whichever library
    answers nobody."""
    from core import acting
    seen = []

    class Lib:
        def __getattr__(self, step):
            return lambda *a, **k: seen.append((acting.person(), acting.who().door, step))

    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    monkeypatch.setattr(lt, '_lib', lambda: Lib())
    acting.nobody(lt._boot_resume)()
    steps = [s for who, door, s in seen if who == 'alice']
    assert 'tidy_migrated_titles' in steps and 'resume_pending' in steps and 'scan_all' in steps
    assert 'merge_migrated_duplicates' not in steps, "nothing at boot deletes a document: the fold is the person's re-migrate"
    assert [s for who, door, s in seen if who == 'bob'] == steps        # the same work, again, as Bob
    assert {door for _, door, _ in seen} == {'boot'} and seen[0][0] == 'alice' and len(seen) == 2 * len(steps)
