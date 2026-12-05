"""Two memory files in one process: what breaks today.

Each test below opens two palaces, A and B, by pointing the palace at one file
and then at the other, the way two people's stores will sit side by side. Each
was written as a strict expected failure against the code of 2026-12-04, when
the state it trips over lived in the module, and failed for the reason in its
name. The mark came off each the day that state moved onto the store (a strict
expected failure that starts passing fails the run, so none could be
forgotten). All four pass now.

v3 rung 3, step 3E. tests/test_palace_golden.py holds what one palace answers.
"""
import numpy as np
import pytest

import core.chat.function_manager as fm
from plugins.mindpalace.tools import library
from plugins.mindpalace.tools import palace_tools as pt

AXES = (('boat', 'ship', 'hull'), ('tea', 'brew', 'kettle'), ('lamp', 'light'))


class Embedder:
    """Meaning by a tiny table: 'ship' and 'boat' point the same way though
    they share no letters, so a search for one finds the other by vector only."""
    provider_id, dimension = 'two:axes', 4

    def __init__(self):
        self.available = True

    def embed(self, texts, prefix=None):
        out = np.zeros((len(texts), self.dimension), dtype=np.float32)
        for i, t in enumerate(texts):
            words = ''.join(c if c.isalnum() else ' ' for c in t.lower()).split()
            hit = [n for n, axis in enumerate(AXES) if any(w in axis for w in words)]
            out[i, hit[0] if hit else 3] = 1.0
        return out


@pytest.fixture
def two(tmp_path, monkeypatch):
    emb = Embedder()
    monkeypatch.setattr(pt, '_get_embedder', lambda: emb, raising=False)
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Two')
    monkeypatch.setattr(pt, '_backfill_done', False, raising=False)
    monkeypatch.setattr(pt, '_name_seen', None, raising=False)
    monkeypatch.setattr(library, '_db_path', None, raising=False)          # the library sits beside its palace
    monkeypatch.setattr(library, '_db_initialized', False, raising=False)
    monkeypatch.setattr(library, '_embedder', lambda: emb)
    monkeypatch.setattr(library, 'ensure_worker', lambda: None)
    monkeypatch.setattr(library, 'ensure_scan_async', lambda min_interval=0: False)
    library._matrix_cache.clear()
    pt._mem_matrix_cache.clear()
    tok = fm.tool_context.set({'provider': 'two', 'model': 'm', 'chat': 'c'})
    a, b = tmp_path / 'a' / 'memory' / 'mind.db', tmp_path / 'b' / 'memory' / 'mind.db'

    def use(path, fresh=False):
        """Point the palace at this file. `fresh`: also clear the module's
        'already opened' flag, which is what a test has to do today to get a
        second file its tables at all."""
        monkeypatch.setattr(pt, '_db_path', path, raising=False)
        if fresh:
            monkeypatch.setattr(pt, '_db_initialized', False, raising=False)
    yield a, b, use, emb
    fm.tool_context.reset(tok)
    library._matrix_cache.clear()
    pt._mem_matrix_cache.clear()


def _say(text, scope='default'):
    out, ok = pt._save_memory(text, scope)
    assert ok, out


def _find(query, scope='default'):
    return pt._search_memory(query, scope)[0]


def test_a_second_file_is_opened_like_the_first(two):
    a, b, use, _emb = two
    use(a)
    _say("the boat is red")
    use(b)                                  # nobody clears a flag: a store knows whether IT was opened
    _say("tea at dawn")
    use(a)
    assert 'the boat is red' in _find('boat') and 'tea at dawn' not in _find('tea')
    use(b)
    assert 'tea at dawn' in _find('tea') and 'the boat is red' not in _find('boat')


def test_each_file_is_searched_by_meaning_with_its_own_vectors(two):
    a, b, use, _emb = two
    use(a, fresh=True)
    _say("the boat is red")                 # A's row 1 means 'ship'
    use(b, fresh=True)
    _say("tea at dawn")                     # B's row 1 does not
    use(a, fresh=True)
    assert 'the boat is red' in _find('ship')            # by meaning only: no word in common. A's matrix is cached now.
    use(b, fresh=True)
    found = _find('ship')
    assert 'tea at dawn' not in found, "B's row 1 was ranked with the vector of A's row 1"


def test_each_file_gets_its_own_sweep_for_rows_without_vectors(two):
    a, b, use, emb = two
    use(b, fresh=True)
    emb.available = False
    _say("the hull needs paint")            # saved while the embedder was down: no vector yet
    emb.available = True
    use(a, fresh=True)
    _say("the boat is red")
    assert 'the boat is red' in _find('ship')            # A is swept and searched; the latch closes
    use(b, fresh=True)
    pt._backfill_embeddings()               # in the foreground: a search starts it on a thread and does not wait for it
    assert 'the hull needs paint' in _find('ship'), "B's row never got its vector"


def test_each_palace_has_its_own_library_beside_it(two):
    a, b, use, _emb = two
    use(a, fresh=True)
    _say("the boat is red")
    did, err = library.import_note('default', "Boat notes", "The hull was painted in spring.")
    assert not err, err
    use(b, fresh=True)
    _say("tea at dawn")
    assert library.get_db_path().parent == b.parent
    assert 'Boat notes' not in str(library.catalog_text('default'))
    did, err = library.import_note('default', "Tea notes", "Green tea steeps at eighty degrees.")
    assert not err, err
    assert (b.parent / 'library.db').exists() and 'Tea notes' in str(library.catalog_text('default'))
    use(a, fresh=True)
    assert 'Tea notes' not in str(library.catalog_text('default'))


def test_a_file_is_checked_once_however_often_it_is_asked(two, monkeypatch):
    """Holds today and must keep holding: the integrity check at open is the
    verdict that can move her memory file aside. One per file per process."""
    a, _b, use, _emb = two
    use(a, fresh=True)
    checks = []
    real = pt.sqlite3.connect

    class Seen:
        def __init__(self, conn):
            self._c = conn

        def execute(self, sql, *args):
            if 'integrity_check' in sql:
                checks.append(sql)
            return self._c.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._c, name)
    monkeypatch.setattr(pt.sqlite3, 'connect', lambda *args, **kw: Seen(real(*args, **kw)))
    _say("the boat is red")
    for _ in range(5):
        _find('boat')
    with pt._get_connection() as conn:
        conn.execute("SELECT 1").fetchone()
    assert len(checks) <= 1, f"the file was checked {len(checks)} times"
