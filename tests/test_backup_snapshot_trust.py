"""Backup trust suite (negspace hunt 2026-08-31 — N10/F7/F8/N11).

N10: never tar a live SQLite file — snapshots via sqlite3's backup API must
capture un-checkpointed WAL content and the archive must hold NO -wal/-shm.
F7: a bad BACKUPS_HOUR must not kill the scheduler thread.
F8: run_scheduled must report failure, not print success over it.
N11: health_summary surfaces sentinel halt + newest-age honestly.
"""
import sqlite3
import sys
import tarfile
import threading
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    import core.backup as B
    from core.backup import Backup
    with patch.object(Backup, '__init__', lambda self: None):
        b = Backup()
    b.base_dir = tmp_path
    b.user_dir = tmp_path / "user"
    b.backup_dir = tmp_path / "user_backups"
    b.user_dir.mkdir(parents=True)
    b.backup_dir.mkdir(parents=True)
    b._stop_event = None
    b._backup_op_lock = threading.Lock()

    class Cfg:
        BASE_DIR = tmp_path
        BACKUPS_ENABLED = True
        BACKUPS_EXCLUDE_PATTERNS = []
        BACKUPS_KEEP_DAILY = 7
        BACKUPS_KEEP_WEEKLY = 0
        BACKUPS_KEEP_MONTHLY = 0
        BACKUPS_HOUR = 3
    monkeypatch.setattr(B, "config", Cfg)
    return b


def _extract(tar, dest):
    try:
        tar.extractall(dest, filter="data")
    except TypeError:          # < py3.11.4: no filter kwarg
        tar.extractall(dest)


def test_snapshot_captures_live_wal_content(mgr):
    """Rows living ONLY in an un-checkpointed WAL (writer still holds the db
    open) must land in the archive; the live -wal/-shm files must not."""
    db = mgr.user_dir / "main.db"
    con = sqlite3.connect(str(db))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE t (v TEXT)")
    con.execute("INSERT INTO t VALUES ('in-wal-only')")
    con.commit()               # committed to WAL; NOT checkpointed; con stays open
    (mgr.user_dir / "plain.txt").write_text("hello")
    assert (mgr.user_dir / "main.db-wal").exists(), "test setup: WAL missing"

    filename = mgr.create_backup("manual")
    con.close()
    assert filename, "backup failed"

    out = mgr.backup_dir / "extract"
    with tarfile.open(mgr.backup_dir / filename) as tar:
        names = tar.getnames()
        assert "user/main.db" in names
        assert "user/plain.txt" in names
        assert not any(n.endswith("-wal") or n.endswith("-shm") for n in names), names
        _extract(tar, out)

    rcon = sqlite3.connect(str(out / "user" / "main.db"))
    assert rcon.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    rows = [r[0] for r in rcon.execute("SELECT v FROM t")]
    rcon.close()
    assert rows == ["in-wal-only"], "WAL content missing from snapshot"


def test_no_staging_dir_left_behind(mgr):
    c = sqlite3.connect(str(mgr.user_dir / "a.db"))
    c.execute("CREATE TABLE t(x)"); c.commit(); c.close()
    assert mgr.create_backup("manual")
    leftovers = [p.name for p in mgr.backup_dir.iterdir() if p.name.startswith(".dbsnap-")]
    assert leftovers == [], leftovers


def test_next_run_seconds_survives_bad_hour(mgr, monkeypatch):
    import core.backup as B
    for bad in ("junk", None, 99, -1):
        monkeypatch.setattr(B.config, "BACKUPS_HOUR", bad, raising=False)
        secs, target = mgr._next_run_seconds()
        assert 0 < secs <= 24 * 3600
        assert target.hour == 3 and target.minute == 0
    monkeypatch.setattr(B.config, "BACKUPS_HOUR", "7", raising=False)
    _, target = mgr._next_run_seconds()
    assert target.hour == 7    # string "7" coerces instead of crashing


def test_run_scheduled_reports_failure(mgr, monkeypatch):
    monkeypatch.setattr(mgr, "create_backup", MagicMock(return_value=None))
    monkeypatch.setattr(mgr, "rotate_backups", MagicMock())
    result = mgr.run_scheduled()
    assert "FAILED" in result
    assert "complete" not in result
    mgr.rotate_backups.assert_called_once()


def test_run_scheduled_reports_success(mgr, monkeypatch):
    monkeypatch.setattr(mgr, "create_backup",
                        MagicMock(return_value="sapphire_x_daily.tar.gz"))
    monkeypatch.setattr(mgr, "rotate_backups", MagicMock())
    result = mgr.run_scheduled()
    assert "complete" in result and "daily" in result


def test_health_summary_flags_halt(mgr):
    d = mgr.base_dir / "user" / "health"
    d.mkdir(parents=True, exist_ok=True)
    (d / "CORRUPT_main.flag").write_text("x")
    h = mgr.health_summary()
    assert h["halted"] is True
    assert "CORRUPT_main.flag" in h["sentinels"]


def test_health_summary_clean_with_fresh_backup(mgr):
    c = sqlite3.connect(str(mgr.user_dir / "a.db"))
    c.execute("CREATE TABLE t(x)"); c.commit(); c.close()
    assert mgr.create_backup("manual")
    h = mgr.health_summary()
    assert h["halted"] is False
    assert h["newest"] is not None
    assert h["newest"]["age_hours"] is not None and h["newest"]["age_hours"] < 1.0


# ── 2.18, stop C1: a journal caught mid-write stays out; a set-aside store rides in ──

def test_a_journal_caught_mid_write_is_not_archived_beside_the_snapshot(mgr):
    """The calendar and mail stores are not WAL: a writer mid-transaction has a
    -journal beside the file. Restored beside a snapshot it is a hot journal,
    and SQLite rolls its old pages into the snapshot."""
    db = mgr.user_dir / "events.db"
    con = sqlite3.connect(str(db), isolation_level=None)
    con.execute("PRAGMA journal_mode=DELETE")
    con.execute("CREATE TABLE t (v TEXT)")
    con.execute("INSERT INTO t VALUES ('saved')")
    con.execute("BEGIN")
    con.execute("INSERT INTO t VALUES ('mid-write')")
    assert (mgr.user_dir / "events.db-journal").exists(), "test setup: no journal"
    filename = mgr.create_backup("manual")
    con.execute("ROLLBACK")
    con.close()
    assert filename, "backup failed"
    out = mgr.backup_dir / "extract"
    with tarfile.open(mgr.backup_dir / filename) as tar:
        names = tar.getnames()
        assert "user/events.db" in names and not any(n.endswith("-journal") for n in names), names
        _extract(tar, out)
    rcon = sqlite3.connect(str(out / "user" / "events.db"))
    assert rcon.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert [r[0] for r in rcon.execute("SELECT v FROM t")] == ["saved"]
    rcon.close()


def test_a_store_set_aside_as_damaged_rides_in_the_backup(mgr, monkeypatch):
    """It is the only whole copy of that store; it used to be left out of every archive."""
    import core.backup as B
    monkeypatch.setattr(B, '_secrets_left', '20261101000000')
    (mgr.user_dir / "continuity").mkdir()
    (mgr.user_dir / "continuity" / "tasks.json.bad-20260704-101500").write_text("from before: a webhook secret in plain text")
    (mgr.user_dir / "plugin_state").mkdir()
    (mgr.user_dir / "plugin_state" / "devices.json.bad-20261201T101500").write_text("the only copy")
    (mgr.user_dir / "plugin_state" / "devices.json.tmp.4821.7f3a2c").write_text("half written")
    (mgr.user_dir / "sapphire-health.token.bad-20261201-101500").write_text("a working token")
    filename = mgr.create_backup("manual")
    with tarfile.open(mgr.backup_dir / filename) as tar:
        names = set(tar.getnames())
    assert "user/plugin_state/devices.json.bad-20261201T101500" in names
    assert not any('.tmp.' in n or '.token' in n or 'tasks.json.bad' in n for n in names), names


# ── a store that closed its database after a failed check: the backup reads it, never writes it ──

def test_a_database_its_store_closed_is_read_by_the_backup_and_never_written(mgr, tmp_path, monkeypatch):
    """The Mind Palace tells the person "nothing was changed" when her memory file fails its check. An
    ordinary connection folds the journal into the file as it closes: the nightly backup's checkpoint and
    health check did exactly that at 3 am."""
    import hashlib
    import core.backup as B
    monkeypatch.setattr(B, '_left_alone', set())
    db = mgr.user_dir / 'memory' / 'mind.db'
    db.parent.mkdir()
    keep = sqlite3.connect(db)
    keep.execute('PRAGMA journal_mode=WAL')
    keep.execute('CREATE TABLE t (x)')
    keep.execute("INSERT INTO t VALUES ('in the journal, not yet in the file')")
    keep.commit()
    # an unclean stop: the file and its journal as they are while a connection still holds them
    for suffix in ('', '-wal'):
        (tmp_path / f'left{suffix}').write_bytes(db.with_name(db.name + suffix).read_bytes())
    keep.close()
    for suffix in ('', '-wal'):
        db.with_name(db.name + suffix).write_bytes((tmp_path / f'left{suffix}').read_bytes())
    db.with_name(db.name + '-shm').unlink(missing_ok=True)
    sha = lambda: [hashlib.sha256(db.with_name(db.name + s).read_bytes()).hexdigest() for s in ('', '-wal')]
    before = sha()
    assert len((db.with_name(db.name + '-wal')).read_bytes()) > 0

    B.leave_alone(db)
    assert mgr._checkpoint_databases() == set()
    assert sha() == before, "the checkpoint step wrote to it"
    mgr._db_housekeeping(is_weekly=True)
    assert sha() == before, "the health check wrote to it"
    staging = tmp_path / 'staging'
    staging.mkdir()
    snaps, failed = mgr._snapshot_databases(staging)
    assert sha() == before, "the backup wrote to a database its store had closed"
    assert not failed and len(snaps) == 1
    got = sqlite3.connect(list(snaps.values())[0])
    assert got.execute('SELECT x FROM t').fetchall() == [('in the journal, not yet in the file',)], "the copy holds what the journal held"
    got.close()

    B.touch_again(db)
    mgr._checkpoint_databases()
    wal = db.with_name(db.name + '-wal')
    assert not wal.exists() or sha() != before, "the control: an ordinary database is checkpointed as before"


@pytest.mark.skipif(sys.platform == 'win32', reason='symlinks')
def test_a_data_folder_that_is_a_link_is_backed_up_whole(mgr, tmp_path):
    """user/ moved to a bigger disk and linked back: the walk added the LINK, the filter dropped it, and the
    backup held the databases and not one ordinary file, with "Backup created"."""
    import shutil
    real = tmp_path / 'bigdisk' / 'sapphire-data'
    real.parent.mkdir()
    shutil.rmtree(mgr.user_dir)
    real.mkdir()
    mgr.user_dir.symlink_to(real)
    (real / 'personas').mkdir()
    (real / 'personas' / 'me.json').write_text('{"name": "me"}')
    (real / 'settings.json').write_text('{}')
    filename = mgr.create_backup("manual")
    assert filename
    with tarfile.open(mgr.backup_dir / filename) as t:
        names = t.getnames()
    assert 'user/personas/me.json' in names and 'user/settings.json' in names, names


def test_the_backups_wait_on_the_disk_while_her_memory_is_closed_or_missing(mgr, tmp_path, monkeypatch):
    """A missing memory file fails no copy: the nightly backup looks complete and, rotated, ages out the last
    ones that hold her memory. Holding only the rotation filled the disk (a full archive a night), ended at
    a restart (it lived in memory) and was passed by "Back up now". So it is a flag on the disk that stops
    the scheduled run, as a failed health check does, and holds every rotation."""
    import core.backup as B
    from core import paths
    monkeypatch.setattr(B, '_left_alone', set())
    monkeypatch.setattr(paths, 'user', lambda *parts, base=None: mgr.user_dir.joinpath(*parts))
    gone = mgr.user_dir / 'memory' / 'mind.db'                  # not there: the "missing" case
    B.leave_alone(gone)
    flag = mgr.user_dir / 'health' / 'CLOSED_mind.db.flag'
    assert flag.is_file()
    assert 'CLOSED_mind.db.flag' in mgr._active_corruption_sentinels()
    assert str(mgr.run_scheduled()).startswith('HALTED'), "a backup without her memory was made and rotated"
    assert not list(mgr.backup_dir.glob('sapphire_*')), "an archive was made"
    # a restart: the process forgets, the disk does not
    monkeypatch.setattr(B, '_left_alone', set())
    assert str(mgr.run_scheduled()).startswith('HALTED')
    src = Path(B.__file__).read_text()
    rot = src[src.index('    def rotate_backups'):]
    assert rot.index('hold = hold or bool(_left_alone) or bool(self._active_corruption_sentinels())') < rot.index('if hold:')
    # her memory opens again: the backups go on
    B.touch_again(gone)
    assert not flag.exists() and mgr._active_corruption_sentinels() == []
    # a database outside this install's data folder (a test's file) never writes a flag here
    B.leave_alone(tmp_path / 'elsewhere' / 'mind.db')
    assert not flag.exists()
