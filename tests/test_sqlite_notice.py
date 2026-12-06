"""SQLite 3.51.0 and 3.51.1 can freeze the whole app (core/notify.py).

Their Linux/macOS file layer can deadlock when one thread closes a database
while another opens or closes one; 3.51.2 fixed it. Sapphire does exactly that
all day. It was met in use (a five-minute freeze, 2026-08) and in this suite
(a test with two threads reading her memory wedged about one run in ten) long
before it had a name: 2026-12-06. An install on one of those two versions is
told at every start, with the command that fixes it.
"""
import pytest

from core import notify


@pytest.mark.parametrize('version, posix, bad', [
    ((3, 51, 0), True, True),
    ((3, 51, 1), True, True),
    ((3, 51, 1, 0), True, True),            # sqlite_version_info may carry more parts
    ((3, 51, 2), True, False),              # the fix
    ((3, 51, 3), True, False),
    ((3, 54, 1), True, False),
    ((3, 50, 4), True, False),              # before the code that deadlocks existed
    ((3, 51, 1), False, False),             # Windows has its own file layer
])
def test_which_sqlite_versions_freeze(version, posix, bad):
    assert notify.sqlite_deadlock(version, posix) is bad


def test_an_install_on_a_freezing_sqlite_is_told_at_every_start_and_how_to_fix_it(monkeypatch, caplog):
    said, gone = [], []
    monkeypatch.setattr(notify, 'sqlite_deadlock', lambda *a, **k: True)
    monkeypatch.setattr(notify, 'notify', lambda title, *a, **kw: said.append((title, a, kw)))
    monkeypatch.setattr(notify, 'forget', gone.append)
    with caplog.at_level('WARNING'):
        notify._sqlite_notice()
        notify._sqlite_notice()
    assert len(said) == 2 and not gone, "every start while it is true: one row, by its key"
    title, (level, body), kw = said[0]
    assert level == 'warning' and kw['key'] == 'sqlite-deadlock' and 'once' not in kw
    assert '3.51.3' in body and 'Nothing is lost' in body
    assert any('can freeze Sapphire' in r.message for r in caplog.records), "and in the log, for an install nobody looks at"


def test_the_row_goes_away_once_sqlite_is_updated(monkeypatch):
    said, gone = [], []
    monkeypatch.setattr(notify, 'sqlite_deadlock', lambda *a, **k: False)
    monkeypatch.setattr(notify, 'notify', lambda title, *a, **kw: said.append(title))
    monkeypatch.setattr(notify, 'forget', gone.append)
    notify._sqlite_notice()
    assert gone == ['sqlite-deadlock'] and not said
