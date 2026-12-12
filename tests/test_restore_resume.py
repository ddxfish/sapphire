"""[REGRESSION_GUARD] A restore that is stopped part way is FINISHED at the next
start, never applied again from the top (2.18, stop C1).

The swap is four renames. A kill between two of them left the request's marker,
and the next start ran the whole request again: the folder that had been live
went to user.old.prev (the rollback point before it deleted) and the models and
media a backup never holds were looked for in the wrong folder.

Here the runner is "killed" (an exception nothing catches) before and after
every step that touches the disk, then started again, and the folders must end
exactly where an undisturbed restore leaves them.
"""
import json
import os
import shutil
import tarfile
import time
from pathlib import Path

import pytest

from core import restore as R


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Point restore's module-level paths at an isolated temp tree."""
    ur = tmp_path / "user_restore"
    monkeypatch.setattr(R, "RESTORE_DIR", ur)
    monkeypatch.setattr(R, "MARKER", ur / "pending_restore.json")
    monkeypatch.setattr(R, "STAGED", ur / "pending.tar.gz")
    monkeypatch.setattr(R, "RESULT", ur / "last_restore_result.json")
    monkeypatch.setattr(R, "USER", tmp_path / "user")
    monkeypatch.setattr(R, "USER_NEW", tmp_path / "user.new")
    monkeypatch.setattr(R, "USER_OLD", tmp_path / "user.old")
    monkeypatch.setattr(R, "USER_OLD_PREV", tmp_path / "user.old.prev")
    return tmp_path


def _backup(d, name, content):
    su = d / ("src_" + name) / "user"
    su.mkdir(parents=True)
    (su / "f.txt").write_text(content)
    p = d / (name + ".tar.gz")
    with tarfile.open(p, "w:gz") as t:
        t.add(su, arcname="user")
    return p


def _rules(monkeypatch):
    """The backup's own rule for what it leaves out (models/ is on its cache floor), with no plugins and no patterns."""
    from core import backup
    from core.plugin_loader import plugin_loader
    monkeypatch.setattr(backup, '_RULES', [0.0, ()])
    monkeypatch.setattr(plugin_loader, 'get_all_plugin_info', lambda: [])
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: {})
    monkeypatch.setattr(backup, '_exclude_patterns_setting', lambda: [])


def _tree(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

STEPS = ('rmtree_robust', '_extract', '_keep_this_machines_config', 'write_whole', 'replace_with_retry',
         '_drop', '_keep_in_place', '_write_result')


class Kill(BaseException):
    """The runner was killed: nothing in the restore may catch this."""


def _start(base, monkeypatch):
    """A live folder, the rollback points of two earlier restores, and a request."""
    for d in (R.USER, R.USER_OLD, R.USER_OLD_PREV, R.USER_NEW, R.RESTORE_DIR):
        shutil.rmtree(d, ignore_errors=True)
    _tree(R.USER, {'f.txt': 'LIVE', 'models/a.bin': 'model'})
    _tree(R.USER_OLD, {'f.txt': 'ROLLBACK-1'})
    _tree(R.USER_OLD_PREV, {'f.txt': 'ROLLBACK-0'})
    arc = base / 'arc.tar.gz'
    arc.unlink(missing_ok=True)
    shutil.rmtree(base / 'src_arc', ignore_errors=True)
    R.request_restore(_backup(base, 'arc', 'RESTORED'), source='backup:test', trusted=True)


def _as_it_should_be():
    wrong = []
    def read(p):
        try:
            return p.read_text()
        except OSError as e:
            return f'<{type(e).__name__}>'
    for path, want in ((R.USER / 'f.txt', 'RESTORED'), (R.USER / 'models/a.bin', 'model'),
                       (R.USER_OLD / 'f.txt', 'LIVE'), (R.USER_OLD_PREV / 'f.txt', 'ROLLBACK-1')):
        if read(path) != want:
            wrong.append(f'{path.parent.name}/{path.name} = {read(path)!r}, want {want!r}')
    for gone in (R._journal(), R.MARKER, R.STAGED, R._keep_marker(), R.USER_NEW, R._gone()):
        if gone.exists():
            wrong.append(f'{gone.name} is still there')
    res = R.read_restore_result() or {}
    if res.get('ok') is not True:
        wrong.append(f'the result says {res}')
    return wrong


def _killing(monkeypatch, at, when):
    """Every disk step of the restore counts; the `at`-th one kills, before or after it ran."""
    seen = [0]
    for name in STEPS:
        real = getattr(R, name)
        def step(*a, _real=real, **k):
            seen[0] += 1
            mine = seen[0]
            if mine == at and when == 'before':
                raise Kill()
            out = _real(*a, **k)
            if mine == at and when == 'after':
                raise Kill()
            return out
        monkeypatch.setattr(R, name, step)
    return seen


def _inodes(monkeypatch, kind):
    """What the filesystem says a folder IS: 'kept' (ext4, NTFS: a rename keeps it), 'none' (no inode numbers),
    'new each time' (FAT, exFAT, some network mounts after a restart: nothing recorded matches anything)."""
    if kind == 'none':
        monkeypatch.setattr(R, '_ident', lambda path: None)
    elif kind == 'new each time':
        n = [0]
        def ident(path):
            n[0] += 1
            return [1, n[0]] if os.path.lexists(path) else None
        monkeypatch.setattr(R, '_ident', ident)


@pytest.mark.parametrize('inodes', ['kept', 'none', 'new each time'])
def test_a_restore_killed_at_any_step_is_finished_by_the_next_start(env, monkeypatch, inodes):
    _inodes(monkeypatch, inodes)
    _rules(monkeypatch)
    _start(env, monkeypatch)
    with monkeypatch.context() as m:
        seen = _killing(m, at=-1, when='before')
        assert R.apply_pending_restore(lambda s: None) is True
    steps = seen[0]
    assert steps >= 9 and _as_it_should_be() == [], "the undisturbed restore is the yardstick"

    bad = []
    for at in range(1, steps + 1):
        for when in ('before', 'after'):
            _start(env, monkeypatch)
            with monkeypatch.context() as m:
                _killing(m, at, when)
                with pytest.raises(Kill):
                    R.apply_pending_restore(lambda s: None)
            for _ in range(2):                      # the next start, and one more that must change nothing
                R.apply_pending_restore(lambda s: None)
            wrong = _as_it_should_be()
            if wrong:
                bad.append(f'killed {when} step {at}: ' + '; '.join(wrong))
    assert not bad, '\n'.join(bad)


def test_two_kills_in_one_restore_are_finished_too(env, monkeypatch):
    _rules(monkeypatch)
    _start(env, monkeypatch)
    with monkeypatch.context() as m:
        seen = _killing(m, at=-1, when='before')
        R.apply_pending_restore(lambda s: None)
    bad = []
    for first in range(1, seen[0] + 1):
        _start(env, monkeypatch)
        with monkeypatch.context() as m:
            _killing(m, first, 'after')
            with pytest.raises(Kill):
                R.apply_pending_restore(lambda s: None)
        with monkeypatch.context() as m:            # the start after it is killed at its second step
            _killing(m, 2, 'after')
            try:
                R.apply_pending_restore(lambda s: None)
            except Kill:
                pass
        R.apply_pending_restore(lambda s: None)
        wrong = _as_it_should_be()
        if wrong:
            bad.append(f'killed after step {first}, then again: ' + '; '.join(wrong))
    assert not bad, '\n'.join(bad)


def _half_swapped(env, monkeypatch, after_renames):
    """Stop the restore after `after_renames` of its renames."""
    _start(env, monkeypatch)
    done = [0]
    real = R.replace_with_retry
    def rename(src, dst, **k):
        if done[0] == after_renames:
            raise Kill()
        done[0] += 1
        return real(src, dst, **k)
    with monkeypatch.context() as m:
        m.setattr(R, 'replace_with_retry', rename)
        with pytest.raises(Kill):
            R.apply_pending_restore(lambda s: None)


@pytest.mark.parametrize('after_renames', [0, 1, 2])
def test_a_journal_that_cannot_be_read_still_finishes_the_swap(env, monkeypatch, after_renames):
    _rules(monkeypatch)
    _half_swapped(env, monkeypatch, after_renames)
    R._journal().write_text('{ torn')
    R.apply_pending_restore(lambda s: None)
    assert _as_it_should_be() == [], "the request's marker still knows the source and what stays in place"


def test_a_rollback_point_that_cannot_wait_aside_goes_as_it_always_did(env, monkeypatch):
    """user_restore/ on another disk: the oldest rollback point cannot be parked there. The restore still happens."""
    _rules(monkeypatch)
    _start(env, monkeypatch)
    real = R.replace_with_retry
    def rename(src, dst, **k):
        if Path(dst) == R._gone():
            raise OSError(18, 'Invalid cross-device link')
        return real(src, dst, **k)
    monkeypatch.setattr(R, 'replace_with_retry', rename)
    assert R.apply_pending_restore(lambda s: None) is True
    assert _as_it_should_be() == []


def test_a_restored_copy_that_is_gone_swaps_nothing(env, monkeypatch):
    _rules(monkeypatch)
    _half_swapped(env, monkeypatch, 0)
    shutil.rmtree(R.USER_NEW)                        # removed by hand between the two starts
    renames = []
    real = R.replace_with_retry
    monkeypatch.setattr(R, 'replace_with_retry', lambda src, dst, **k: (renames.append(str(src)), real(src, dst, **k))[1])
    assert R.apply_pending_restore(lambda s: None) is False
    assert renames == [], "nothing is set aside for a copy that is not there"
    assert (R.USER / 'f.txt').read_text() == 'LIVE'
    assert (R.USER_OLD / 'f.txt').read_text() == 'ROLLBACK-1' and (R.USER_OLD_PREV / 'f.txt').read_text() == 'ROLLBACK-0'
    assert not R._journal().exists() and not R.MARKER.exists() and not R.STAGED.exists()
    assert R.read_restore_result()['ok'] is False


def test_a_swap_that_fails_after_the_live_folder_was_set_aside_puts_everything_back(env, monkeypatch):
    _rules(monkeypatch)
    _start(env, monkeypatch)
    real = R.replace_with_retry
    def rename(src, dst, **k):
        if str(src).endswith(os.path.join('user.new', 'user')):
            raise PermissionError('held open')
        return real(src, dst, **k)
    monkeypatch.setattr(R, 'replace_with_retry', rename)
    assert R.apply_pending_restore(lambda s: None) is False
    assert (R.USER / 'f.txt').read_text() == 'LIVE' and (R.USER / 'models/a.bin').read_text() == 'model'
    assert (R.USER_OLD / 'f.txt').read_text() == 'ROLLBACK-1', "the rollback point keeps its name"
    assert (R.USER_OLD_PREV / 'f.txt').read_text() == 'ROLLBACK-0', "and a restore that did not happen cost no rollback point"
    assert not R._journal().exists() and not R.MARKER.exists() and not R.STAGED.exists()


def test_an_older_runners_finished_swap_is_not_applied_again(env, monkeypatch):
    """A runner from before the journal: the swap done, the keep list written, killed before the request was removed."""
    _rules(monkeypatch)
    _start(env, monkeypatch)
    shutil.rmtree(R.USER_OLD_PREV)
    R.USER_OLD.rename(R.USER_OLD_PREV)
    R.USER.rename(R.USER_OLD)
    _tree(R.USER, {'f.txt': 'RESTORED'})
    R._keep_marker().write_text(json.dumps({'keep': ['models'], 'source': 'backup:test'}))
    assert R.apply_pending_restore(lambda s: None) is True
    assert _as_it_should_be() == []


def test_an_old_keep_list_does_not_swallow_a_new_request(env, monkeypatch):
    _rules(monkeypatch)
    R.RESTORE_DIR.mkdir(parents=True, exist_ok=True)
    R._keep_marker().write_text(json.dumps({'keep': [], 'source': 'older'}))
    past = time.time() - 3600
    os.utime(R._keep_marker(), (past, past))
    keep = R._keep_marker().read_bytes()
    _start(env, monkeypatch)
    R._keep_marker().write_bytes(keep)
    os.utime(R._keep_marker(), (past, past))
    assert R.apply_pending_restore(lambda s: None) is True
    assert _as_it_should_be() == []


def test_a_finished_restores_journal_does_not_swallow_a_new_request(env, monkeypatch):
    _rules(monkeypatch)
    _start(env, monkeypatch)
    R.write_whole(R._journal(), json.dumps({'ts': 'an-earlier-restore', 'new': R._ident(R.USER), 'staged': str(R.STAGED)}))
    assert R.apply_pending_restore(lambda s: None) is True
    assert _as_it_should_be() == []


def test_the_request_is_written_whole(env, monkeypatch):
    _rules(monkeypatch)
    calls = []
    real = R.write_whole
    monkeypatch.setattr(R, 'write_whole', lambda path, text, **k: (calls.append(path), real(path, text, **k))[1])
    _start(env, monkeypatch)
    assert calls == [R.MARKER] and json.loads(R.MARKER.read_text())['source'] == 'backup:test'
    assert [p.name for p in R.RESTORE_DIR.iterdir() if '.tmp' in p.name] == []


def test_a_stop_while_a_failed_restore_is_being_cleared_swaps_nothing_in(env, monkeypatch):
    """The copy is deleted bottom-up and that takes a while. A journal still there beside a half-deleted copy
    was resumed at the next start: the half-deleted copy became the data folder, and the result said applied."""
    _rules(monkeypatch)
    _start(env, monkeypatch)
    real = R.replace_with_retry
    def rename(src, dst, **k):
        if str(src).endswith(os.path.join('user.new', 'user')):
            raise PermissionError('held open')
        return real(src, dst, **k)
    def half_then_killed(path, **k):
        if Path(path) == R.USER_NEW:
            (R.USER_NEW / 'user' / 'f.txt').unlink()                 # part of the copy is gone, the folder is not
            raise Kill()
        return shutil.rmtree(path, **k)
    with monkeypatch.context() as m:
        m.setattr(R, 'replace_with_retry', rename)
        m.setattr(R, 'shutil', type('S', (), {'rmtree': staticmethod(half_then_killed), 'move': shutil.move,
                                              'copytree': shutil.copytree}))
        with pytest.raises(Kill):
            R.apply_pending_restore(lambda s: None)
    assert (R.USER_NEW / 'user').is_dir(), "the setup: a half-deleted copy is still there"
    R.apply_pending_restore(lambda s: None)
    assert (R.USER / 'f.txt').read_text() == 'LIVE' and (R.USER / 'models/a.bin').read_text() == 'model'
    assert (R.USER_OLD / 'f.txt').read_text() == 'ROLLBACK-1' and (R.USER_OLD_PREV / 'f.txt').read_text() == 'ROLLBACK-0'
    assert not R._journal().exists() and not R.MARKER.exists() and not R.STAGED.exists()


def test_a_rollback_point_held_open_stops_the_restore_and_is_not_deleted(env, monkeypatch):
    """Only "another disk" lets the oldest rollback point go early. A file held open under it (Windows) is
    the case it waits aside FOR: the restore stops, and nothing is lost."""
    _rules(monkeypatch)
    _start(env, monkeypatch)
    real = R.replace_with_retry
    def rename(src, dst, **k):
        if Path(dst) == R._gone():
            raise PermissionError(13, 'held open')
        return real(src, dst, **k)
    monkeypatch.setattr(R, 'replace_with_retry', rename)
    assert R.apply_pending_restore(lambda s: None) is False
    assert (R.USER / 'f.txt').read_text() == 'LIVE'
    assert (R.USER_OLD / 'f.txt').read_text() == 'ROLLBACK-1' and (R.USER_OLD_PREV / 'f.txt').read_text() == 'ROLLBACK-0'


def test_a_data_folder_that_cannot_be_put_back_is_not_started_on_and_the_next_start_goes_on(env, monkeypatch):
    """The swap fails after the live folder was set aside, and putting it back fails too. It used to be
    reported as "kept existing user/" with the journal gone: the app then started on an empty data folder,
    and the real one sat in user.old where two more restores would have deleted it."""
    _rules(monkeypatch)
    _start(env, monkeypatch)
    real = R.replace_with_retry
    def rename(src, dst, **k):
        if Path(dst) == R.USER:                                  # nothing can take the live name: not the copy, not the old folder
            raise PermissionError(13, 'held open')
        return real(src, dst, **k)
    said = []
    with monkeypatch.context() as m:
        m.setattr(R, 'replace_with_retry', rename)
        m.setattr(R.time, 'sleep', lambda s: None, raising=False)
        assert R.apply_pending_restore(said.append) is False
    assert not R.USER.exists() and (R.USER_OLD / 'f.txt').read_text() == 'LIVE'
    assert R._journal().exists(), "the journal stays: the next start goes on from here"
    assert 'not starting' in R.stranded().lower() and 'user.old' in R.stranded()
    assert any('could not be put back' in line for line in said)
    assert R.read_restore_result()['ok'] is False
    # the next start, with the lock gone: the restore goes on and finishes
    assert R.apply_pending_restore(lambda s: None) is True
    assert _as_it_should_be() == [] and R.stranded() == ''


def test_the_runner_does_not_start_the_app_on_a_data_folder_that_is_set_aside():
    runner = (Path(__file__).parent.parent / 'main.py').read_text(encoding='utf-8')
    apply, ask, stop, spawn = (runner.index(x) for x in (
        'apply_pending_restore(log=', '_stranded = stranded()', 'if _stranded:', '_child_process = subprocess.Popen('))
    assert apply < ask < stop < spawn
    assert 'return 1' in runner[stop:spawn], "a failed start: tried again, then given up"


# ── found by the pre-release walk of the start (2.18): a start WITHOUT the runner in the middle of a restore ──

@pytest.mark.skipif(os.name != 'posix', reason='inode identity')
def test_a_folder_made_while_the_real_one_was_set_aside_is_not_taken_for_it(env, monkeypatch):
    """Killed between "live folder set aside" and "restored folder in". A bare `python sapphire.py` then
    opened the missing folder as a new install. The next runner start took that empty folder for the live
    one: the REAL data went on to user.old.prev, one restore from deletion."""
    _rules(monkeypatch)
    _tree(R.USER, {'f.txt': 'LIVE', 'models/big.bin': 'a model no backup holds'})
    _tree(R.USER_OLD_PREV, {'f.txt': 'TWO RESTORES AGO'})
    live = R._ident(R.USER)
    R.USER.rename(R.USER_OLD)                           # the first half of the swap was done ...
    _tree(R.USER_NEW / 'user', {'f.txt': 'RESTORED'})   # ... the restored copy still waits
    R.RESTORE_DIR.mkdir()
    R._journal().write_text(json.dumps({'source': 'b.tar.gz', 'keep': ['models'], 'ts': 't', 'live': live,
                                        'had_old': False, 'had_prev': True, 'staged': ''}))
    assert R.stranded()
    _tree(R.USER, {'logs/sapphire.log': 'a start without the runner made this'})
    assert R.apply_pending_restore(lambda m: None) is True
    assert (R.USER / 'f.txt').read_text() == 'RESTORED'
    assert (R.USER / 'models' / 'big.bin').read_text() == 'a model no backup holds', "the keep step read the empty folder"
    assert (R.USER_OLD / 'f.txt').read_text() == 'LIVE', "the real data is not the rollback point any more"
    assert (R.USER_OLD_PREV / 'f.txt').read_text() == 'TWO RESTORES AGO', "an older rollback point was pushed out"
    strays = list(env.glob('user.stray.*'))
    assert len(strays) == 1 and (strays[0] / 'logs' / 'sapphire.log').exists(), "the folder made meanwhile is kept, beside"


def test_a_restore_asked_for_days_ago_and_never_applied_is_not_applied_now(env, monkeypatch):
    """Started without its runner for a week, then with it: an old backup used to be swapped over
    everything made since."""
    _rules(monkeypatch)
    _tree(R.USER, {'f.txt': 'A WEEK OF NEW CHATS'})
    R.request_restore(_backup(env, 'old', 'OLD'), source='old.tar.gz', trusted=True)
    stale = time.time() - R.REQUEST_LIFE - 60
    os.utime(R.MARKER, (stale, stale))
    said = []
    assert R.apply_pending_restore(said.append) is False
    assert (R.USER / 'f.txt').read_text() == 'A WEEK OF NEW CHATS' and not R.USER_OLD.exists()
    assert not R.MARKER.exists() and not R.STAGED.exists(), "the whole backup in the clear was left on disk"
    assert 'more than a day ago' in (R.read_restore_result() or {}).get('error', '')
    # and one asked for an hour ago is applied as ever
    R.request_restore(_backup(env, 'new', 'FRESH'), source='new.tar.gz', trusted=True)
    assert R.apply_pending_restore(lambda m: None) is True and (R.USER / 'f.txt').read_text() == 'FRESH'
