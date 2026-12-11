"""A locked or busy memory DB at boot is not a corrupt one.

Before 2026-10-16 both boot integrity checks caught sqlite3.DatabaseError,
whose subclass OperationalError is 'database is locked' (a twin instance, a
backup still reading). The live DB was renamed aside and her memory came up
empty. Now: locked means leave it alone and retry on the next call; real
corruption closes the palace until the person acts (2.18: it is never moved
aside by itself any more)."""
import sqlite3

import plugins.mindpalace.tools.palace_tools as pt


def _valid_db(tmp_path, name):
    p = tmp_path / name
    conn = sqlite3.connect(p)
    conn.execute('create table t(x)')
    conn.commit()
    conn.close()
    return p


def _raising(exc):
    def connect(*a, **k):
        raise exc
    return connect


def test_mindpalace_locked_is_left_alone(tmp_path, monkeypatch):
    db = _valid_db(tmp_path, 'mindpalace.db')
    touched = []
    monkeypatch.setattr(pt, '_db_path', db)
    monkeypatch.setattr(pt, '_set_aside', lambda p: touched.append(p))
    monkeypatch.setattr(pt, '_db_initialized', False)
    monkeypatch.setattr(sqlite3, 'connect', _raising(sqlite3.OperationalError('database is locked')))
    assert pt._ensure_db() is False
    assert touched == [] and db.exists()
    assert pt._db_initialized is False
    assert pt.store_state()['closed'] is None, "busy is tried again on the next call, never latched shut"


def test_mindpalace_corruption_closes_and_never_renames(tmp_path, monkeypatch):
    """2.18 (B2): real corruption used to move the file aside and start an EMPTY
    memory. It stays where it is and the palace is closed until the person acts
    (the whole rule: core/plugins/mindpalace/tests/test_open_path.py)."""
    from core import notify
    db = _valid_db(tmp_path, 'mindpalace.db')
    touched = []
    monkeypatch.setattr(pt, '_db_path', db)
    monkeypatch.setattr(pt, '_set_aside', lambda p: touched.append(p))
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: None)
    monkeypatch.setattr(pt, '_db_initialized', False)
    monkeypatch.setattr(sqlite3, 'connect', _raising(sqlite3.DatabaseError('database disk image is malformed')))
    assert pt._ensure_db() is False
    assert touched == [] and db.exists()
    assert 'malformed' in pt.store_state()['closed']


def test_locked_is_an_operational_error():
    """The hierarchy this fix rests on."""
    assert issubclass(sqlite3.OperationalError, sqlite3.DatabaseError)
