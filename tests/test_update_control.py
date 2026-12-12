"""[REGRESSION_GUARD] The updater control (2.18, stops D1 and D2).

Until 2.18 an install obeyed the VERSION file at its branch head and whatever
commit that head was. These pin what it obeys now: the release pointer
(release.json: an exact commit, a version to come from, a major version only by
an explicit yes), "a pointer I cannot read = offer nothing and say so", a skip,
a hold, the stamp in the data folder (the version and the data generation that
last ran on it), and the runner saying which version it is.

What an install obeys can never be changed after it shipped, so every rule
here is one a later release depends on.
"""
import asyncio
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).parent.parent
import core.updater as upd
from core import datastamp, github_files

SHA_A, SHA_B = 'a' * 40, 'b' * 40


def _pointer(*releases, fmt=1):
    return json.dumps({'format': fmt, 'releases': list(releases)})


@pytest.fixture
def box(tmp_path, monkeypatch):
    """An Updater at 2.18.0 on main, with GitHub and git as stand-ins. `box.head`
    is the VERSION at the branch head, `box.pointer` the pointer's text and
    `box.state` how the fetch of it went."""
    u = upd.Updater.__new__(upd.Updater)
    u.current_version, u.latest_version, u.update_available = '2.18.0', None, False
    u.last_check, u.checking, u._check_thread, u._bg_thread = 0, False, None, None
    u._update_lock = threading.Lock()
    u.git_available, u.branch, u.is_fork, u._target_sha = True, 'main', False, None
    b = types.SimpleNamespace(u=u, head='2.18.0', pointer=_pointer(), state='ok', told=[], git=[], tmp=tmp_path)
    monkeypatch.setattr(upd, 'PENDING_UPDATE_FILE', tmp_path / 'pending_update.json')
    monkeypatch.setattr(upd, 'UPDATE_RESULT_FILE', tmp_path / 'last_update_result.json')
    monkeypatch.setattr(upd, 'HOLD_FILE', tmp_path / '.rollback' / 'hold.json')
    monkeypatch.setattr(upd, 'CHOICE_FILE', tmp_path / 'update_choice.json')
    monkeypatch.setattr(upd, 'fetch_github_file', lambda repo, br, path, **k: b.head)
    monkeypatch.setattr(upd, 'fetch_github_file_state',
                        lambda repo, br, path, **k: (b.pointer if b.state == 'ok' else None, b.state))
    monkeypatch.setattr(u, '_fetch_remote_sha', lambda br: SHA_B)
    monkeypatch.setattr(u, 'has_git', lambda: True)
    import core.notify
    monkeypatch.setattr(core.notify, 'notify', lambda title, level='info', body='', **k: b.told.append((title, level, body)))
    return b


def _check(b):
    return b.u.check_for_update(force=True)


# ── the pointer's own rules ──

@pytest.mark.parametrize('text, why', [
    ('{not json', 'not valid JSON'), ('[]', 'not an object'), ('{"releases": []}', 'no format'),
    (_pointer(fmt=2), 'newer form'), ('{"format": 1, "releases": {}}', 'not a list'),
    (_pointer('3.0.0'), 'not an object'), (_pointer({'commit': SHA_A}), 'no version'),
    (_pointer({'version': '3.0.0'}), 'names no commit'), (_pointer({'version': '3.0.0', 'commit': 'main'}), 'names no commit'),
    (_pointer({'version': '3.0.0', 'commit': 'abc12'}), 'names no commit'),
    (_pointer({'version': '3.0.0', 'commit': SHA_A, 'from': 'soon'}), "'from'"),
    (_pointer({'version': '2.18.4', 'commit': SHA_A}, {'version': '3.0.0'}), 'names no commit'),
    # read leniently, each of these let an install through a gate it was written to be
    (_pointer({'version': '3.0.0', 'commit': SHA_A, 'from': '>=2.18.4'}), "'from'"),
    (_pointer({'version': '3.0.0', 'commit': SHA_A, 'from': '2.18.x'}), "'from'"),
    (_pointer({'version': '^3.0.0', 'commit': SHA_A}), 'no version'),
    (_pointer({'version': '2.19.0', 'commit': SHA_A, 'major': 1}), "'major' that is not true or false"),
    (_pointer({'version': '2.19.0', 'commit': SHA_A, 'major': 'true'}), "'major' that is not true or false"),
    (_pointer({'version': '2.19.0', 'commit': SHA_A, 'data_change': None}), "'data_change' that is not true or false"),
])
def test_a_pointer_that_cannot_be_obeyed_whole_is_not_obeyed_in_part(text, why):
    with pytest.raises(ValueError, match=why):
        upd.parse_pointer(text)


def test_an_empty_pointer_and_unknown_keys_are_fine():
    assert upd.parse_pointer(_pointer()) == []
    got = upd.parse_pointer(json.dumps({'format': 1, '_readme': 'x', 'later': {'a': 1}, 'releases': [
        {'version': 'v3.0.0', 'commit': SHA_A.upper(), 'something_new': 5}]}))
    assert got == [{'version': 'v3.0.0', 'commit': SHA_A, 'from': '0', 'major': False, 'data_change': False, 'note': ''}]


def test_the_file_in_the_repo_is_a_pointer_that_offers_nothing():
    assert upd.parse_pointer((ROOT / upd.POINTER_FILE).read_text(encoding='utf-8')) == []


V3_DAY = [{'version': '3.0.0', 'commit': SHA_A, 'from': '2.18.4', 'major': True, 'data_change': True},
          {'version': '2.18.4', 'commit': SHA_B}]


@pytest.mark.parametrize('current, want', [
    ('2.18.0', '2.18.4'), ('2.18.3', '2.18.4'), ('2.18.4', '3.0.0'), ('2.18.9', '3.0.0'), ('3.0.0', None), ('3.1.0', None)])
def test_an_install_is_offered_the_newest_release_it_has_reached(current, want):
    for order in (V3_DAY, V3_DAY[::-1]):
        offer, too_old = upd.choose(upd.parse_pointer(_pointer(*order)), current)
        assert (offer or {}).get('version') == want and too_old == ''


def test_of_two_releases_it_may_take_an_install_is_offered_the_newer():
    two = [{'version': '2.18.4', 'commit': SHA_B}, {'version': '2.19.0', 'commit': SHA_A}]
    for order in (two, two[::-1]):
        assert upd.choose(upd.parse_pointer(_pointer(*order)), '2.18.0')[0]['version'] == '2.19.0'


def test_an_install_no_release_takes_is_told_and_offered_nothing():
    offer, too_old = upd.choose(upd.parse_pointer(_pointer(V3_DAY[0])), '2.18.0')
    assert offer is None and '2.18.4' in too_old and '3.0.0' in too_old and 'by hand' in too_old


# ── what a check offers ──

def test_an_ordinary_release_is_offered_as_before(box):
    box.head = '2.18.1'
    s = _check(box)
    assert s['available'] is True and s['latest'] == '2.18.1' and s['major_available'] is False and s['pinned'] is False
    assert box.u._target_sha == SHA_B, "the branch head, as always"
    assert [t[:2] for t in box.told] == [('Update available: v2.18.1', 'success')]
    _check(box)
    assert len(box.told) == 1, "said once per version"


def test_nothing_newer_is_nothing_offered(box):
    s = _check(box)
    assert s['available'] is False and s['major_available'] is False and box.u._target_sha is None and box.told == []


@pytest.mark.parametrize('state, pointer, words', [
    ('failed', None, 'could not be fetched'), ('absent', None, 'has no release pointer'),
    ('ok', '{torn', 'cannot be read: it is not valid JSON'), ('ok', _pointer(fmt=2), 'newer form'),
    ('ok', _pointer({'version': '2.18.1', 'commit': 'HEAD'}), 'names no commit'),
])
def test_a_pointer_that_cannot_be_read_offers_nothing_and_says_so(box, state, pointer, words):
    box.head, box.state, box.pointer = '2.18.1', state, pointer
    s = _check(box)
    assert s['available'] is False and s['major_available'] is False and words in s['pointer_problem']
    assert box.u._target_sha is None and box.told == [], "never a guess at the branch head"
    ok, msg = box.u.do_update()
    assert ok is False and 'Not updating' in msg and not upd.PENDING_UPDATE_FILE.exists()


def test_the_pointer_names_the_release_and_its_commit(box):
    box.head = '2.18.6'                                 # the head has moved on; this install is sent to 2.18.4 exactly
    box.pointer = _pointer({'version': '2.18.4', 'commit': SHA_A, 'note': 'Fixes the restore.'})
    s = _check(box)
    assert s['available'] is True and s['latest'] == '2.18.4' and s['pinned'] is True and s['note'] == 'Fixes the restore.'
    assert box.u._target_sha == SHA_A
    assert 'Fixes the restore.' in box.told[0][2]


def test_a_major_version_is_offered_and_never_pushed(box):
    box.u.current_version, box.head = '2.18.4', '3.0.0'
    box.pointer = _pointer(*V3_DAY)
    s = _check(box)
    assert s['available'] is False, "the badge and the dashboard's mood know only this word"
    assert s['major_available'] is True and s['latest'] == '3.0.0' and s['data_change'] is True
    title, level, body = box.told[0]
    assert level == 'info' and 'when you want it' in title and 'Nothing changes unless you choose it' in body
    ok, msg = box.u.do_update()
    assert ok is False and 'major version' in msg and not upd.PENDING_UPDATE_FILE.exists()


def test_a_major_version_is_never_offered_by_the_branch_head_alone(box):
    """VERSION pushed a moment before its pointer entry, an entry removed later, a pointer minutes stale:
    the head used to offer 3.0.0 to any 2.18 that typed its name, past the release it must come from."""
    box.u.current_version, box.head = '2.18.0', '3.0.0'
    s = _check(box)
    assert s['available'] is False and s['major_available'] is False
    assert 'has no entry for it' in s['pointer_problem'] and '3.0.0' in s['pointer_problem']
    ok, msg = box.u.do_update(accept_major='3.0.0')
    assert ok is False and not upd.PENDING_UPDATE_FILE.exists()
    box.head = '2.18.1'                                 # an ordinary release still needs no entry
    assert _check(box)['available'] is True


def test_an_ordinary_release_comes_before_a_major_one():
    """Both in reach: the newest alone was the major, which is only taken by name, so someone who did not
    take it was never offered the ordinary one."""
    both = upd.parse_pointer(_pointer({'version': '3.0.0', 'commit': SHA_A, 'from': '2.18.0', 'major': True},
                                      {'version': '2.18.5', 'commit': SHA_B},
                                      {'version': '4.0.0', 'commit': SHA_A, 'from': '2.18.0'}))
    assert upd.choose(both, '2.18.4')[0]['version'] == '2.18.5'
    assert upd.choose(both, '2.18.5')[0]['version'] == '4.0.0', "nothing ordinary is left: the newest major"


def test_the_commit_is_the_version_offered_however_the_pointer_writes_it(box, monkeypatch):
    box.head = '2.18.6'
    box.pointer = _pointer({'version': 'v2.18.4', 'commit': 'd' * 64})      # (and a SHA-256 name)
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box, version_at='2.18.4'))
    ok, msg = box.u.do_update()
    assert ok is True, msg
    assert json.loads(upd.PENDING_UPDATE_FILE.read_text())['target_sha'] == 'd' * 64


def test_the_check_that_was_switched_off_is_not_run_by_opening_a_page(box, monkeypatch):
    import core.api_fastapi  # noqa: F401  (before core.routes)
    from core.routes import system as sr
    from core.settings_manager import settings
    monkeypatch.setattr(upd, 'updater', box.u)
    ran = []
    monkeypatch.setattr(box.u, 'check_for_update_async', lambda: ran.append(1))
    real = settings.get
    monkeypatch.setattr(settings, 'get', lambda k, d=None: False if k == 'UPDATE_CHECK_ENABLED' else real(k, d))
    asyncio.run(sr.check_for_update(_req(), True))
    assert ran == [], "the only unprompted call out, and the switch for it did nothing here"
    monkeypatch.setattr(settings, 'get', lambda k, d=None: True if k == 'UPDATE_CHECK_ENABLED' else real(k, d))
    asyncio.run(sr.check_for_update(_req(), True))
    assert ran == [1]


def test_a_dependency_install_that_was_stopped_is_not_one_that_failed():
    """A launcher Stop reaches every process of the console, pip included. Read as a pip failure, the update
    was rolled back (a reset and a second pip run) minutes into the stop. The marker stays instead."""
    src = Path(upd.__file__).read_text()
    step = src[src.index('timeout=PIP_TIMEOUT'):]
    assert step.index('if pip.returncode in _STOPPED:') < step.index('if pip.returncode != 0:')
    stopped = step[step.index('if pip.returncode in _STOPPED:'):step.index('if pip.returncode != 0:')]
    assert '_rollback_after_pip' not in stopped and '_clear_pending' not in stopped and 'return' in stopped
    assert {-2, -15, 3221225786} <= set(upd._STOPPED)


def test_pip_is_given_time_for_a_heavier_list_on_a_slow_line():
    assert upd.PIP_TIMEOUT >= 1800 and 'timeout=PIP_TIMEOUT' in Path(upd.__file__).read_text()


def test_an_install_too_old_for_what_is_out_is_offered_nothing(box):
    box.head, box.pointer = '3.0.0', _pointer(V3_DAY[0])
    s = _check(box)
    assert s['available'] is False and s['major_available'] is False and '2.18.4' in s['too_old']
    ok, msg = box.u.do_update(accept_major='3.0.0')
    assert ok is False and 'by hand' in msg


# ── skip, hold ──

def test_a_skipped_version_is_quiet_until_a_newer_one(box):
    box.head = '2.18.1'
    _check(box)
    s = box.u.skip('2.18.1')
    assert s['available'] is False and s['skipped'] == '2.18.1'
    box.told.clear()
    box.u._told_version = None
    assert _check(box)['available'] is False and box.told == []
    box.head = '2.18.2'
    s = _check(box)
    assert s['available'] is True and s['skipped'] is None and len(box.told) == 1
    box.u.skip('2.18.2')
    assert box.u.skip(None)['available'] is True, "a skip can be taken back"


def test_a_hold_stops_the_offer_the_schedule_and_the_runner(box):
    box.head = '2.18.1'
    upd.set_hold('you went back to 2.18 from 3.0', by='rollback')
    s = _check(box)
    assert s['available'] is False and s['hold']['reason'] == 'you went back to 2.18 from 3.0' and box.told == []
    ok, msg = box.u.do_update()
    assert ok is False and 'on hold' in msg and not upd.PENDING_UPDATE_FILE.exists()
    # a marker scheduled before the hold was set: the runner does not apply it
    upd.PENDING_UPDATE_FILE.write_text(json.dumps({'branch': 'main', 'target_sha': SHA_A, 'requested_at': 0}))
    with patch.object(upd, '_run_git', side_effect=AssertionError('git was run under a hold')):
        upd.apply_pending_update()
    assert not upd.PENDING_UPDATE_FILE.exists()
    res = upd.read_last_update_result()
    assert res['success'] is False and 'on hold' in res['message']
    assert upd.lift_hold() is True and upd.read_hold() is None and upd.lift_hold() is False
    assert box.u.status()['available'] is True, "lifting it needs no new check"


def test_a_hold_file_that_cannot_be_read_still_holds(box):
    upd.HOLD_FILE.parent.mkdir(parents=True, exist_ok=True)
    upd.HOLD_FILE.write_text('{torn')
    assert 'cannot be read' in upd.read_hold()['reason']
    upd.HOLD_FILE.write_text('[]')
    assert upd.read_hold() is not None


# ── scheduling ──

def _git(box, on_branch=True, version_at=None, known=True):
    """A stand-in git: the pinned commit is (or is not) on the branch and holds this VERSION."""
    def run(args, timeout=60):
        box.git.append(list(args))
        ok = MagicMock(returncode=0, stdout='', stderr='')
        if args[0] == 'status':
            ok.stdout = '# branch.head main\n'
        elif args[0] == 'merge-base':
            ok.returncode = 0 if on_branch else 1
        elif args[0] == 'show':
            ok.stdout = (version_at or (box.u._offer or {}).get('version') or box.u.current_version) + '\n'
        elif args[0] == 'rev-parse':
            ok.stdout = {'origin/main': SHA_B, 'HEAD': 'c' * 40}.get(args[1], args[1].split('^')[0]) + '\n'
            if args[1].endswith('^{commit}') and not known:
                ok.returncode = 128
        return ok
    return run


def _backup_ok(monkeypatch):
    fake = MagicMock()
    fake.backup_manager.create_backup.return_value = True
    monkeypatch.setitem(sys.modules, 'core.backup', fake)


def test_a_pinned_release_is_scheduled_at_its_own_commit(box, monkeypatch):
    box.head = '2.18.6'
    box.pointer = _pointer({'version': '2.18.4', 'commit': SHA_A})
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box))
    ok, msg = box.u.do_update()
    assert ok is True, msg
    marker = json.loads(upd.PENDING_UPDATE_FILE.read_text())
    assert marker['target_sha'] == SHA_A and marker['to_version'] == '2.18.4', "never the branch head"
    assert ['merge-base', '--is-ancestor', SHA_A, 'origin/main'] in box.git


def test_a_pointer_that_names_a_commit_off_the_branch_schedules_nothing(box, monkeypatch):
    box.head, box.pointer = '2.18.4', _pointer({'version': '2.18.4', 'commit': SHA_A})
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box, on_branch=False))
    ok, msg = box.u.do_update()
    assert ok is False and "not on 'main'" in msg and not upd.PENDING_UPDATE_FILE.exists()


def test_a_pointer_whose_commit_is_another_version_schedules_nothing(box, monkeypatch):
    box.head, box.pointer = '2.18.4', _pointer({'version': '2.18.4', 'commit': SHA_A})
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box, version_at='3.0.0'))
    ok, msg = box.u.do_update()
    assert ok is False and 'is version 3.0.0' in msg and not upd.PENDING_UPDATE_FILE.exists()


def test_a_pinned_commit_that_cannot_be_found_is_never_the_head_instead(box, monkeypatch):
    box.head, box.pointer = '2.18.4', _pointer({'version': '2.18.4', 'commit': SHA_A})
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box, known=False))
    ok, msg = box.u.do_update()
    assert ok is False and "couldn't find the release's commit" in msg and not upd.PENDING_UPDATE_FILE.exists()


def test_a_major_version_is_scheduled_only_by_name(box, monkeypatch):
    box.u.current_version, box.head, box.pointer = '2.18.4', '3.0.0', _pointer(*V3_DAY)
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box))
    for no in (None, True, 'yes', '3.1.0', '3.0'):
        assert box.u.do_update(accept_major=no)[0] is False, no
    assert not upd.PENDING_UPDATE_FILE.exists()
    ok, msg = box.u.do_update(accept_major=' v3.0.0 ')
    assert ok is True, msg
    assert json.loads(upd.PENDING_UPDATE_FILE.read_text())['target_sha'] == SHA_A


def test_a_yes_to_one_major_version_is_not_a_yes_to_the_next(box, monkeypatch):
    """The card said 3.0.0 and the person typed it; by the time they did, the offer was 3.1.0."""
    box.u.current_version, box.head, box.pointer = '2.18.4', '3.0.0', _pointer(*V3_DAY)
    assert _check(box)['latest'] == '3.0.0'
    box.head = '3.1.0'
    box.pointer = _pointer({'version': '3.1.0', 'commit': SHA_B, 'from': '2.18.4', 'major': True, 'data_change': True})
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box))
    ok, msg = box.u.do_update(accept_major='3.0.0')
    assert ok is False and '3.1.0 is a major version' in msg and not upd.PENDING_UPDATE_FILE.exists()


def test_an_entry_for_a_higher_first_number_is_a_major_version_without_saying_so(box):
    box.u.current_version, box.head = '2.18.4', '3.0.0'
    box.pointer = _pointer({'version': '3.0.0', 'commit': SHA_A, 'from': '2.18.4'})        # no "major": true
    s = _check(box)
    assert s['available'] is False and s['major_available'] is True and s['pinned'] is True
    assert box.u.do_update()[0] is False


def test_the_commit_scheduled_is_the_version_that_was_offered(box, monkeypatch):
    """The card's version comes from a file fetched over the web and can be minutes behind the branch."""
    box.head = '2.18.1'
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box, version_at='3.0.0'))         # the branch has moved on to a major version
    ok, msg = box.u.do_update()
    assert ok is False and 'is version 3.0.0, not the 2.18.1 that was offered' in msg
    assert not upd.PENDING_UPDATE_FILE.exists()
    # and a pull with nothing on offer lands on the version already running, or on nothing
    box.head = '2.18.0'
    ok, msg = box.u.do_update()
    assert ok is False and 'not the 2.18.0 this already is' in msg
    monkeypatch.setattr(upd, '_run_git', _git(box, version_at='2.18.0'))
    ok, msg = box.u.do_update()
    assert ok is True, msg
    assert json.loads(upd.PENDING_UPDATE_FILE.read_text())['target_sha'] == SHA_B


def test_a_hold_does_not_stop_a_merge_that_already_landed(box, monkeypatch):
    """Killed during pip: the code is new, the packages are not. A hold set since must not leave it that way."""
    upd.set_hold('set after the merge')
    upd.PENDING_UPDATE_FILE.write_text(json.dumps({'branch': 'main', 'target_sha': SHA_A, 'from_sha': SHA_B,
                                                   'requested_at': 0, 'from_version': '2.18.0'}))
    ran = []
    def git(args, timeout=60):
        ran.append(args[0])
        return MagicMock(returncode=0, stdout=SHA_A + '\n', stderr='')        # HEAD is already the target
    monkeypatch.setattr(upd, '_run_git', git)
    monkeypatch.setattr(upd, 'REPO_DIR', box.tmp)                              # no requirements.txt there: nothing to install
    upd.apply_pending_update()
    res = upd.read_last_update_result()
    assert res['success'] is True and 'merge' not in ran and not upd.PENDING_UPDATE_FILE.exists()


def test_the_offer_is_asked_for_again_before_it_is_acted_on(box, monkeypatch):
    """The card can be a day old: a release that became a major one since is not installed by the old yes."""
    box.u.current_version, box.head = '2.18.4', '2.18.5'
    assert _check(box)['available'] is True
    box.head, box.pointer = '3.0.0', _pointer(*V3_DAY)
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box))
    ok, msg = box.u.do_update()
    assert ok is False and 'major version' in msg
    # and when GitHub cannot be asked at all, nothing is scheduled on the old offer
    monkeypatch.setattr(upd, 'fetch_github_file', lambda *a, **k: None)
    ok, msg = box.u.do_update(accept_major='3.0.0')
    assert ok is False and "Couldn't reach GitHub" in msg and not upd.PENDING_UPDATE_FILE.exists()


def test_updating_takes_a_skip_back(box, monkeypatch):
    box.head = '2.18.1'
    _check(box)
    box.u.skip('2.18.1')
    _backup_ok(monkeypatch)
    monkeypatch.setattr(upd, '_run_git', _git(box))
    assert box.u.do_update()[0] is True and upd.read_choice() == {}


# ── the routes ──

def _req(body=None):
    async def _json():
        if body is None:
            raise ValueError('no body')
        return body
    return types.SimpleNamespace(json=_json, query_params={}, headers={}, session={})


def test_the_skip_route_takes_only_the_version_on_offer(box, monkeypatch):
    import core.api_fastapi  # noqa: F401  (before core.routes)
    from fastapi import HTTPException
    from core.routes import system as sr
    monkeypatch.setattr(upd, 'updater', box.u)
    box.head = '2.18.1'
    _check(box)
    with pytest.raises(HTTPException) as e:
        asyncio.run(sr.skip_update(_req({'version': '9.9.9'}), True))
    assert e.value.status_code == 400
    assert asyncio.run(sr.skip_update(_req({'version': '2.18.1'}), True))['skipped'] == '2.18.1'
    assert asyncio.run(sr.unskip_update(_req(), True))['available'] is True


def test_the_hold_route_lifts_a_hold_and_says_when_there_is_none(box, monkeypatch):
    import core.api_fastapi  # noqa: F401
    from fastapi import HTTPException
    from core.routes import system as sr
    monkeypatch.setattr(upd, 'updater', box.u)
    with pytest.raises(HTTPException) as e:
        asyncio.run(sr.lift_update_hold(_req(), True))
    assert e.value.status_code == 404
    upd.set_hold('a test')
    assert asyncio.run(sr.lift_update_hold(_req(), True))['hold'] is None


# ── telling "no such file" from "could not ask" ──

@pytest.mark.parametrize('api, raw, want', [
    ((200, 'x'), None, ('x', 'ok')), ((404, ''), (404, ''), (None, 'absent')), ((404, ''), 'boom', (None, 'absent')),
    ((403, ''), (200, 'y'), ('y', 'ok')), ((403, ''), 'boom', (None, 'failed')), ('boom', 'boom', (None, 'failed')),
    ((500, ''), (404, ''), (None, 'absent')),
])
def test_a_file_github_does_not_have_is_told_from_one_it_could_not_be_asked_for(monkeypatch, api, raw, want):
    answers = {'api.github.com': api, 'raw.githubusercontent.com': raw}
    def get(url, **k):
        a = next(v for host, v in answers.items() if host in url)
        if a == 'boom' or a is None:
            raise OSError('no network')
        return types.SimpleNamespace(status_code=a[0], text=a[1])
    monkeypatch.setattr(github_files.net, 'get', get)
    assert github_files.fetch_github_file_state('o/r', 'main', 'release.json') == want
    assert github_files.fetch_github_file('o/r', 'main', 'release.json') == want[0]


# ── the stamp in the data folder ──

def test_the_stamp_says_which_version_ran_last_and_the_highest_that_ever_did(tmp_path):
    assert datastamp.read(tmp_path) is None and datastamp.newer_version(tmp_path, '2.18.0') == ''
    assert datastamp.write(tmp_path, '2.18.0') is True
    s = datastamp.read(tmp_path)
    assert (s['version'], s['generation'], s['highest']) == ('2.18.0', datastamp.GENERATION, '2.18.0') and s['at']
    datastamp.write(tmp_path, '2.19.2')
    assert datastamp.newer_version(tmp_path, '2.18.0') == '2.19.2'
    datastamp.write(tmp_path, '2.18.0')                       # went back
    s = datastamp.read(tmp_path)
    assert (s['version'], s['highest']) == ('2.18.0', '2.19.2')
    assert datastamp.newer_version(tmp_path, '2.18.0') == '2.19.2', "said until this version is the newest again"
    assert datastamp.newer_version(tmp_path, '2.19.2') == ''
    assert [p.name for p in tmp_path.iterdir() if '.tmp' in p.name] == []


def test_a_stamp_that_cannot_be_written_stops_nothing(tmp_path):
    assert datastamp.write(tmp_path / 'no-such-folder', '2.18.0') is False


@pytest.mark.parametrize('text, want', [
    (None, 0), ('{torn', 0), ('[]', 0), ('{"generation": 1}', 0), ('{"generation": 0}', 0), ('{"generation": true}', 0),
    ('{"generation": "2"}', 0), ('{"generation": 2, "version": "2.30.0"}', 2), ('{"generation": 7}', 7)])
def test_only_a_higher_generation_is_a_newer_form(tmp_path, text, want):
    if text is not None:
        (tmp_path / datastamp.FILE).write_text(text)
    assert datastamp.newer_generation(tmp_path) == want
    if want:
        words = datastamp.refusal(want, '2.30.0')
        assert f'generation {want}' in words and '2.30.0' in words and 'Nothing was touched' in words
        words.encode('cp1252')                                # a Windows console


def test_the_stamp_needs_only_the_standard_library():
    for name in ('datastamp.py', 'versions.py'):
        src = (ROOT / 'core' / name).read_text(encoding='utf-8')
        imports = {l.split()[1] for l in src.splitlines() if l.startswith(('import ', 'from '))}
        assert imports <= {'json', 'os', 'time', 'pathlib', 'core.versions'}, imports


def test_the_stamp_rides_in_backups_and_its_temp_does_not():
    from core.backup import _privacy_excluded
    assert _privacy_excluded(datastamp.FILE) is False
    assert _privacy_excluded(f'{datastamp.FILE}.tmp.48213') is True


def _stand_in_app(tmp_path):
    app = tmp_path / 'app'
    (app / 'core').mkdir(parents=True)
    for name in ('sapphire.py', 'main.py', 'VERSION'):
        (app / name).write_bytes((ROOT / name).read_bytes())
    for name in ('layout.py', 'paths.py', 'single_instance.py', 'setup.py', 'datastamp.py', 'versions.py', 'refusal_page.py', 'rollback.py', 'fs_utils.py', 'restore.py'):
        (app / 'core' / name).write_bytes((ROOT / 'core' / name).read_bytes())
    (app / 'user').mkdir()
    env = {**os.environ, 'SAPPHIRE_INSTANCE_LOCK': 'v2:1', 'PYTHONDONTWRITEBYTECODE': '1',
           'HOME': str(tmp_path), 'XDG_CONFIG_HOME': str(tmp_path / 'cfg'),
           'APPDATA': str(tmp_path / 'cfg'), 'LOCALAPPDATA': str(tmp_path / 'cfg')}
    for name in ('SAPPHIRE_TEST_BASE', 'SAPPHIRE_DOCKER', 'SAPPHIRE_MANAGED'):
        env.pop(name, None)
    return app, env


@pytest.mark.parametrize('entry', ['sapphire.py', 'main.py'])
def test_data_in_a_newer_form_is_refused_and_nothing_is_touched(tmp_path, entry):
    """The real entry files on a stand-in tree whose user/ holds only a stamp a newer Sapphire left."""
    app, env = _stand_in_app(tmp_path)
    stamp = app / 'user' / datastamp.FILE
    stamp.write_text(json.dumps({'version': '2.30.0', 'generation': datastamp.GENERATION + 1, 'highest': '2.30.0'}))
    before = stamp.read_bytes()
    r = subprocess.run([sys.executable, entry], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 44, (r.stdout + r.stderr)[-400:]
    assert 'data generation' in (r.stdout + r.stderr) and '2.30.0' in (r.stdout + r.stderr)
    if entry == 'main.py':
        # the runner keeps its own hands off the folder (its update and restore steps would fail loudly in
        # this stand-in tree, which has neither) and starts the app, which is what refuses
        said = r.stdout + r.stderr
        assert "the runner's own steps" in said and 'apply raised' not in said and 'Not restarting' in said
    assert sorted(p.name for p in (app / 'user').iterdir()) == [datastamp.FILE] and stamp.read_bytes() == before


def test_the_generation_is_asked_in_the_slot_and_the_stamp_written_after_the_migrations():
    runner = (ROOT / 'main.py').read_text(encoding='utf-8')
    assert runner.index("os.environ['SAPPHIRE_RUNNER_VERSION']") < runner.index('exit_code = run_sapphire()')
    child = (ROOT / 'sapphire.py').read_text(encoding='utf-8')
    assert child.index('_acquire_or_exit(Path') < child.index('_layout.moved_to(') < child.index('_datastamp.newer_generation(')
    assert child.index('run_migrations()') < child.index('_datastamp_w.write(') < child.index('from core.api_fastapi import')
    assert child.index('_datastamp_w.newer_version(') < child.index('_datastamp_w.write('), "read before it is overwritten"


# ── the runner says which version it is ──

def test_a_restore_waits_for_a_runner_of_this_version(monkeypatch, tmp_path):
    from core import restore as R
    monkeypatch.setattr(R, 'USER', tmp_path / 'user')
    mine = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
    for held, theirs, refused in ((None, None, False),            # no runner: the next start applies it with its own code
                                  ('v2:1', mine, False),
                                  ('v2:1', None, True),            # a runner from before 2.18 does not say
                                  ('v2:1', '2.17.0', True)):
        for name, val in (('SAPPHIRE_INSTANCE_LOCK', held), ('SAPPHIRE_RUNNER_VERSION', theirs)):
            monkeypatch.delenv(name, raising=False)
            if val is not None:
                monkeypatch.setenv(name, val)
        why = R.cannot_swap()
        assert bool(why) is refused, (held, theirs, why)
        if refused:
            assert 'start it again' in why and (theirs or 'older than 2.18') in why
            with pytest.raises(RuntimeError):
                R.request_restore(tmp_path / 'x.tar.gz')
    monkeypatch.setenv('SAPPHIRE_RUNNER_VERSION', mine)
    assert upd.runner_version() == mine and upd.Updater.status.__name__ == 'status'


def test_the_integrity_manifest_leaves_the_pointer_out():
    from core import integrity
    assert upd.POINTER_FILE in integrity.EXCLUDE_FILES
