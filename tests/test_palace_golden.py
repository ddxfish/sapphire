"""What her memory answers, held word for word.

v3 rung 3, step 3E turns the Mind Palace and its library from module state
into store objects, so that two can exist in one process. Nothing she is shown
may change. This file builds one small lived-in palace through the palace's
own write functions and asks it about twenty things; the answers were captured
from the code as it stood BEFORE the conversion (tests/palace_golden.json,
2026-12-04) and must stay byte for byte.

To take a new picture on purpose (a deliberate change to recall):
    PALACE_GOLDEN_WRITE=1 pytest tests/test_palace_golden.py
and read the diff of the JSON like any other change to what she sees.
"""
import json
import os
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

import core.chat.function_manager as fm
from plugins.mindpalace.tools import goal_tools, library
from plugins.mindpalace.tools import palace_tools as pt

GOLDEN = Path(__file__).with_name('palace_golden.json')
T0 = datetime(2026, 11, 20, 15, 0, 0, tzinfo=timezone.utc)


class Embedder:
    """Same word, same direction, the same in every process (crc32, not
    hash(): Python salts that per run)."""
    available, provider_id, dimension = True, 'golden:crc', 48

    def embed(self, texts, prefix=None):
        out = []
        for t in texts:
            v = np.zeros(self.dimension, dtype=np.float32)
            for w in ''.join(c if c.isalnum() else ' ' for c in t.lower()).split():
                v[zlib.crc32(w.encode()) % self.dimension] += 1
            n = np.linalg.norm(v)
            out.append(v / n if n else v)
        return np.array(out)


class _NoVision:
    provider_id, available = 'golden:novision', False

    def embed_paths(self, paths):
        return [None] * len(paths)


class Clock:
    """The palace's and the library's `datetime`, standing still until told."""
    def __init__(self):
        self.t = T0

    def tick(self, **kw):
        self.t += timedelta(**kw)

    def cls(self):
        clock = self

        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.t.astimezone(tz) if tz else clock.t.replace(tzinfo=None)
        return Frozen


@pytest.fixture
def palace(tmp_path, monkeypatch):
    clock, emb = Clock(), Embedder()
    monkeypatch.setattr(pt, '_db_path', tmp_path / 'mind.db', raising=False)
    monkeypatch.setattr(pt, '_db_initialized', False, raising=False)
    monkeypatch.setattr(pt, '_backfill_done', False, raising=False)
    monkeypatch.setattr(pt, '_name_seen', None, raising=False)
    monkeypatch.setattr(pt, '_get_embedder', lambda: emb, raising=False)
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Golden')
    monkeypatch.setattr(pt, 'datetime', clock.cls())
    monkeypatch.setattr(library, 'datetime', clock.cls())
    monkeypatch.setattr(library, '_db_path', tmp_path / 'library.db', raising=False)
    monkeypatch.setattr(library, '_db_initialized', False, raising=False)
    monkeypatch.setattr(library, '_embedder', lambda: emb)
    monkeypatch.setattr(library, '_vision', lambda: _NoVision())
    monkeypatch.setattr(library, 'ensure_worker', lambda: None)
    monkeypatch.setattr(library, 'ensure_scan_async', lambda min_interval=0: False)
    library._matrix_cache.clear()
    pt._mem_matrix_cache.clear()
    tok = fm.tool_context.set({'provider': 'golden', 'model': 'm', 'chat': 'c'})
    yield clock
    fm.tool_context.reset(tok)
    library._matrix_cache.clear()
    pt._mem_matrix_cache.clear()


def _drain(cap=200):
    for _ in range(cap):
        if not library.work_once():
            return
    raise AssertionError("the library queue did not drain")


def _fill(clock):
    """A small life. Order and wording matter: this is the picture."""
    def say(text, scope='default', **kw):
        clock.tick(minutes=7)
        out, ok = pt._save_memory(text, scope, **kw)
        assert ok, out
    say("Krem prefers the blue kettle for morning tea.", label='preferences')
    say("The workshop garage smells of pine and motor oil.", label='stories')
    say("Sapphire's lip-sync runs best at twenty-five frames per second.", label='technical')
    say("The red kettle is cracked and lives on the shelf.", label='preferences')
    say("Ada visits on Sundays and brings sourdough bread.", entity='Ada')
    say("Ada's birthday is the ninth of March.", entity='Ada')
    say("The boat needs a new bilge pump before spring.", label='routines')
    say("The door code is four seven one nine.", private_key='hunter2')
    say("Morning tea happens on the porch when it is warm.", label='routines')
    clock.tick(days=3)
    say("The pendant firmware wakes on a double tap.", label='technical')
    say("House rule: shoes off at the door.", scope='global')
    say("The house kettle rule: descale it monthly.", scope='global')
    say("Workshop inventory: three torque wrenches, one bench vise.", scope='workshop')
    say("The lathe needs new belts.", scope='workshop', label='technical')
    clock.tick(days=20)
    say("The cabin trip is planned for late winter.", label='stories')
    say("Krem said the green lamp should stay in the reading corner.", label='preferences')
    with pt._get_connection() as conn:          # one retired row: she must not be shown it
        conn.execute("UPDATE chunks SET meta = json_set(COALESCE(meta, '{}'), '$.pruned_at', ?) "
                     "WHERE content LIKE 'The red kettle is cracked%'", (pt._now(),))
        conn.commit()
    clock.tick(hours=2)
    for title, kw in (("learn the rig", {}), ("fix the bilge pump", {'priority': 'high'})):
        out, ok = goal_tools._create('default', title, **kw)
        assert ok, out
    clock.tick(hours=1)
    did, err = library.import_note('default', "Tea notes", "Green tea steeps at eighty degrees.\n\nBlack tea wants a rolling boil and the blue kettle.")
    assert not err, err
    did, err = library.import_note('default', "Boat manual", "The bilge pump sits under the aft hatch.\n\nReplace its impeller every second season.")
    assert not err, err
    did, err = library.import_note('workshop', "Lathe manual", "Belts are changed with the motor mount loosened.")
    assert not err, err
    _drain()
    clock.tick(days=1, hours=4)


def _answers(clock):
    _fill(clock)
    out = {}

    def ask(name, fn, *a, **kw):
        text, ok = fn(*a, **kw)
        out[name] = {'ok': bool(ok), 'text': text}
    ask('search: kettle', pt._search_memory, 'kettle', 'default')
    ask('search: kettle, again (the matrix is built now)', pt._search_memory, 'kettle', 'default')
    ask('search: two words', pt._search_memory, 'morning tea', 'default')
    ask('search: by meaning only', pt._search_memory, 'boat pump repair springtime', 'default')
    ask('search: a global row from another scope', pt._search_memory, 'shoes', 'default')
    ask('search: nothing there', pt._search_memory, 'zeppelin', 'default')
    ask('search: label', pt._search_memory, 'kettle', 'default', label='preferences')
    ask('search: layer events', pt._search_memory, 'Ada', 'default', layer='events')
    ask('search: a person', pt._search_memory, 'Ada birthday', 'default')
    ask('search: keyed, no key', pt._search_memory, 'door code', 'default')
    ask('search: keyed, with key', pt._search_memory, 'door code', 'default', private_key='hunter2')
    ask('search: depth 1', pt._search_memory, 'pendant', 'default', depth=1)
    ask('search: limit 2', pt._search_memory, 'the', 'default', limit=2)
    ask('search: other scope', pt._search_memory, 'lathe belts', 'workshop')
    ask('search: the global scope itself', pt._search_memory, 'kettle', 'global')
    ask('search: knowledge layer', pt._search_memory, 'bilge pump', 'default', layer='knowledge')
    ask('recent: five', pt._get_recent_memories, 'default', count=5)
    ask('recent: label technical', pt._get_recent_memories, 'default', label='technical')
    ask('recent: workshop', pt._get_recent_memories, 'workshop')
    ask('library: tea', library.search_library, 'default', 'tea kettle')
    ask('library: other scope', library.search_library, 'workshop', 'belts')
    out['library: catalog'] = {'ok': True, 'text': library.catalog_text('default')[0] if isinstance(library.catalog_text('default'), tuple) else library.catalog_text('default')}
    ask('goals: list', goal_tools._list, 'default')
    ask('entities: list', pt._list_entities, 'default')
    return out


def test_what_she_is_told_is_what_she_was_told_before(palace):
    got = _answers(palace)
    if os.environ.get('PALACE_GOLDEN_WRITE'):
        GOLDEN.write_text(json.dumps(got, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
        pytest.skip(f"wrote {GOLDEN.name}: {len(got)} answers")
    want = json.loads(GOLDEN.read_text(encoding='utf-8'))
    assert list(got) == list(want), "the questions changed: take a new picture on purpose"
    for name in want:
        assert got[name] == want[name], f"her answer changed: {name}"


def test_the_picture_has_something_in_it():
    """An empty or error-only golden file would pass forever."""
    want = json.loads(GOLDEN.read_text(encoding='utf-8'))
    assert len(want) >= 20
    found = [n for n, a in want.items() if a['ok'] and '[' in a['text']]
    assert len(found) >= 14, found
    text = json.dumps(want)
    assert 'blue kettle' in text and 'shoes off' in text and 'bilge pump' in text and 'Ada' in text
    assert 'red kettle is cracked' not in text, "a retired memory is in what she is shown"
    assert 'four seven one nine' in want['search: keyed, with key']['text']
    assert 'four seven one nine' not in want['search: keyed, no key']['text']
