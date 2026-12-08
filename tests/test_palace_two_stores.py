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


# ── what the rung-3 hunt found (2026-12-04): the tests above never met an
# existing file at open, never bound a thread, and never let a library thread
# run. These do.

def _counting_connect(monkeypatch):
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
    return checks


def test_a_file_that_is_already_there_is_checked_exactly_once(two, monkeypatch):
    """The test above passes with no check at all: its file is new, and a new
    file is not checked. A process that starts on an existing memory file must
    check it, once."""
    a, _b, use, _emb = two
    use(a)
    _say("the boat is red")
    del pt._stores[str(a)]                  # a new process: nothing known about this file
    checks = _counting_connect(monkeypatch)
    for _ in range(5):
        assert 'the boat is red' in _find('boat')
    _say("and the sail is white")
    assert len(checks) == 1, f"an existing file was checked {len(checks)} times at open"


def test_two_threads_each_bound_to_a_store_work_on_their_own_file_at_once(two):
    """`bound()` is what a store's own threads use (the embedding sweep, the
    library's drain). Nothing switches the module's path here: each thread
    reaches its file by its binding alone, at the same moment as the other."""
    import threading
    a, b, use, _emb = two
    use(a)
    _say("seed a")
    use(b)
    _say("seed b")
    monkeypatch_path = pt._db_path          # stays on b throughout
    go, wrong = threading.Barrier(2), []

    def work(path, word):
        with pt.store_for(path).bound():
            go.wait(5)
            for i in range(15):
                if str(pt._get_db_path()) != str(path):
                    wrong.append((word, 'path'))
                out, ok = pt._save_memory(f"{word} number {i}", 'default')
                if not ok:
                    wrong.append((word, out))
    threads = [threading.Thread(target=work, args=(a, 'apple')), threading.Thread(target=work, args=(b, 'birch'))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not wrong, wrong[:3]
    assert pt._db_path == monkeypatch_path
    for path, mine, theirs in ((a, 'apple', 'birch'), (b, 'birch', 'apple')):
        use(path)
        with pt._get_connection() as conn:
            rows = [r[0] for r in conn.execute("SELECT content FROM chunks")]
        assert sum(mine in r for r in rows) == 15 and not any(theirs in r for r in rows), (path.parent.parent.name, rows)


@pytest.mark.noting_only        # it also reads what a bare thread finds by itself: today's fallback
def test_a_library_thread_tends_the_library_and_palace_it_was_started_for(two):
    """`_tending()` is taken by whoever starts the drain or the scan. The
    thread then runs with no context of its own, while the process may have
    moved on to another person's files."""
    import threading
    a, b, use, _emb = two
    use(b)
    _say("seed b")
    here = library._tending()               # started while B's files are current
    use(a)
    _say("seed a")                          # ...and the process moves on to A
    seen = {}

    def tend():
        seen['bare'] = (str(library.get_db_path()), str(pt._get_db_path()))
        with here():
            seen['tending'] = (str(library.get_db_path()), str(pt._get_db_path()))
            with library.get_connection() as conn:
                seen['library file'] = conn.execute('PRAGMA database_list').fetchone()[2]
            with pt._get_connection() as conn:
                seen['palace rows'] = [r[0] for r in conn.execute("SELECT content FROM chunks")]
        seen['after'] = (str(library.get_db_path()), str(pt._get_db_path()))
    t = threading.Thread(target=tend)
    t.start()
    t.join(30)
    assert seen['tending'] == (str(b.parent / 'library.db'), str(b))
    assert seen['library file'] == str(b.parent / 'library.db')
    assert seen['palace rows'] == ['seed b']
    assert seen['bare'] == seen['after'] == (str(a.parent / 'library.db'), str(a)), "the binding outlived its block"


def test_a_drain_that_could_not_start_is_not_left_marked_as_running(two, monkeypatch):
    a, _b, use, _emb = two
    use(a)
    _say("seed a")
    monkeypatch.undo()                      # the real ensure_worker and ensure_scan_async
    monkeypatch.setattr(pt, '_db_path', a, raising=False)
    monkeypatch.setattr(library, '_db_path', None, raising=False)
    from core import acting

    def no_thread(*args, **kw):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(acting, 'house', no_thread)
    st = library._state()
    with pytest.raises(RuntimeError):
        library.ensure_worker()
    assert st.worker_running is False, "no drain would ever start again for this file"


# ── v3 rung 4 (R4-2): a thread started after an import works on the file imported into ──

def test_no_thread_is_aimed_at_a_palace_job_that_finds_its_file_by_itself():
    """`acting.house(target=pt._backfill_embeddings)` starts a thread with no
    context: the job asks "which file?" when it wakes, and with two files the
    answer is whichever the process names then. Three import kicks and the
    document-edge kick were started this way (rung 3 hunt, the unbound list).
    A job is started through a function that takes the file on the caller's
    thread: `kick_backfill()`, `kick_doc_edges()`."""
    import re
    from pathlib import Path
    root = Path(pt.__file__).resolve().parent.parent
    aimed = re.compile(r"target\s*=\s*[\w.]*\b(_backfill_embeddings|backfill_doc_edges)\b")
    found = [f"{p.relative_to(root)}:{n}" for p in sorted(root.rglob('*.py')) if 'tests' not in p.parts
             for n, line in enumerate(p.read_text(encoding='utf-8').splitlines(), 1) if aimed.search(line)]
    assert not found, found


def test_the_sweep_an_import_kicks_is_for_the_file_it_imported_into(two, monkeypatch):
    import threading
    a, b, use, emb = two
    use(b, fresh=True)
    emb.available = False
    _say("the hull needs paint")            # in B, saved with no vector: what an import leaves behind
    emb.available = True
    gate, swept = threading.Event(), []
    real_sweep = pt._sweep

    def held_sweep(*args, **kw):
        gate.wait(30)                       # the thread is up; the process moves on before it works
        swept.append(str(pt._get_db_path()))
        return real_sweep(*args, **kw)
    monkeypatch.setattr(pt, '_sweep', held_sweep)
    pt.kick_backfill()                      # the import into B has just ended
    use(a, fresh=True)                      # ...and the process names A now
    gate.set()
    deadline = threading.Event()
    for _ in range(300):
        if swept and not pt.store_for(b).backfill_running:
            break
        deadline.wait(0.05)
    assert swept == [str(b)]
    monkeypatch.setattr(pt, '_sweep', real_sweep)
    use(b)
    assert 'the hull needs paint' in _find('ship'), "B's imported row never got its vector"


def test_the_document_edges_an_import_kicks_are_for_the_library_it_imported_into(two, monkeypatch):
    import threading
    a, b, use, _emb = two
    use(b, fresh=True)
    _say("seed b")
    seen, done = [], threading.Event()
    monkeypatch.setattr(library, 'backfill_doc_edges',
                        lambda: (seen.append((str(library.get_db_path()), str(pt._get_db_path()))), done.set()))
    gate = threading.Event()
    from core import acting
    real_house = acting.house

    def late_house(target, **kw):           # the thread starts only once the process has moved on
        def waits():
            gate.wait(30)
            target()
        return real_house(target=waits, **kw)
    monkeypatch.setattr(acting, 'house', late_house)
    library.kick_doc_edges()                # the import into B has just ended
    use(a, fresh=True)
    _say("seed a")
    gate.set()
    assert done.wait(30)
    assert seen == [(str(b.parent / 'library.db'), str(b))]


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_reaching_the_palace_with_no_file_bound_and_nobody_acting_is_noted(two, monkeypatch):
    """A house thread that was not started for a file, with nobody acting,
    works on the process's own palace: the right one only while there is one.
    Noted, not refused. A thread bound to its store is not noted."""
    from core import acting
    a, _b, use, _emb = two
    use(a, fresh=True)
    monkeypatch.setattr(acting, '_missing', {})
    monkeypatch.setattr(acting, '_CHECKING', True)
    assert str(pt._get_db_path()) == str(a)
    assert [k.split(' <- ')[0] for k in acting.missing()] == ["the palace file (no store bound)"]
    monkeypatch.setattr(acting, '_missing', {})
    with pt.store_for(a).bound():
        assert str(pt._get_db_path()) == str(a)
    with acting.as_(acting.ONE, 'task'):
        assert str(pt._get_db_path()) == str(a)
    assert acting.missing() == {}
