"""A later Sapphire moves user/ and leaves `.layout.json` saying so. This
version refuses a moved folder before it creates anything in it
(v3 rung 1, 2026-12-01).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core import layout

ROOT = Path(__file__).resolve().parent.parent


def _mark(tmp_path, content):
    (tmp_path / layout.MARKER).write_text(content, encoding='utf-8')
    return tmp_path


def test_no_marker_is_this_versions_own_layout(tmp_path):
    assert layout.moved_to(tmp_path) == 0
    assert layout.moved_to(tmp_path / 'not-there') == 0


@pytest.mark.parametrize('content', ['{"layout": 2}', '{"layout": 1}', '{"layout": 2, "note": "came back"}'])
def test_a_marker_for_a_layout_this_version_knows_boots(tmp_path, content):
    """What a newer version leaves after going back to this one."""
    assert layout.moved_to(_mark(tmp_path, content)) == 0


@pytest.mark.parametrize('content', [
    '{"layout": "3"}',               # not a number
    '{"layout": true}',              # bool is an int in Python: not a layout
    '{"layout": 3.0}',
    '{"layout": 0}', '{"layout": -3}',
    '{"other": 3}',
    '[3]',
    'not json',
    '{"layout": 3',                  # torn half way through the write
    '',
    '[' * 100000,                    # nested past what the parser will follow
])
def test_a_marker_that_cannot_be_read_is_refused(tmp_path, content):
    """This version never writes the file, so one being there means a newer
    version was here, and the likeliest time to find it torn is half way through
    a move. Booting the old layout on top of that is the scatter the check exists
    to stop. (It used to boot on every one of these.)"""
    assert layout.moved_to(_mark(tmp_path, content)) == layout.UNREADABLE
    assert 'cannot read' in layout.refusal(layout.UNREADABLE)


def test_a_marker_that_is_not_a_readable_file_is_refused(tmp_path):
    (tmp_path / layout.MARKER).mkdir()
    assert layout.moved_to(tmp_path) == layout.UNREADABLE
    other = tmp_path / 'b'
    other.mkdir()
    (other / layout.MARKER).write_bytes(b'\xff\xfe{"layout": 3}')         # not UTF-8
    assert layout.moved_to(other) == layout.UNREADABLE


def test_a_newer_layout_is_seen(tmp_path):
    assert layout.moved_to(_mark(tmp_path, json.dumps({'layout': 3, 'last_opened': '2.20.0'}))) == 3
    assert 'layout 3' in layout.refusal(3)
    bom = tmp_path / 'bom'
    bom.mkdir()
    (bom / layout.MARKER).write_text('{"layout": 3}', encoding='utf-8-sig')  # written by a Windows editor
    assert layout.moved_to(bom) == 3


def test_both_messages_are_safe_on_a_windows_console():
    for n in (3, layout.UNREADABLE):
        layout.refusal(n).encode('cp1252')


def test_the_check_needs_only_the_standard_library():
    """It runs before anything else is imported."""
    src = (ROOT / 'core' / 'layout.py').read_text(encoding='utf-8')
    imports = [l.split()[1].split('.')[0] for l in src.splitlines() if l.startswith(('import ', 'from '))]
    assert set(imports) <= {'json', 'os', 'pathlib'}


def test_sapphire_refuses_a_moved_folder_and_creates_nothing(tmp_path):
    """The real entry file, run on a copy of the code tree whose user/ holds
    only the marker: it exits 44 with the reason, and user/ still holds only
    the marker (the logging import alone would have made twelve folders)."""
    app = tmp_path / 'app'
    (app / 'core').mkdir(parents=True)
    (app / 'sapphire.py').write_bytes((ROOT / 'sapphire.py').read_bytes())
    for name in ('layout.py', 'paths.py', 'single_instance.py', 'setup.py', 'rollback.py', 'fs_utils.py', 'restore.py', 'versions.py'):
        (app / 'core' / name).write_bytes((ROOT / 'core' / name).read_bytes())
    user = app / 'user'
    user.mkdir()
    (user / layout.MARKER).write_text('{"layout": 3}', encoding='utf-8')

    # "the runner holds the lock": the child skips the lock and goes straight to the check
    # (and a home of its own: the child is outside the path guard's sight)
    env = {**os.environ, 'SAPPHIRE_INSTANCE_LOCK': 'v2:1', 'PYTHONDONTWRITEBYTECODE': '1',
           'HOME': str(tmp_path), 'XDG_CONFIG_HOME': str(tmp_path / 'cfg'),
           'APPDATA': str(tmp_path / 'cfg'), 'LOCALAPPDATA': str(tmp_path / 'cfg')}
    # this child is a stand-in app whose data is its OWN tree, as on a real
    # install: not the suite's temp install, which it would inherit
    env.pop('SAPPHIRE_TEST_BASE', None)
    r = subprocess.run([sys.executable, 'sapphire.py'], cwd=app, env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 44, r.stderr[-400:]
    assert 'moved to a newer layout (layout 3)' in r.stderr
    assert sorted(p.name for p in user.iterdir()) == [layout.MARKER]


def test_the_app_decides_in_its_slot_and_the_runner_only_keeps_its_hands_off():
    """Since 2.18 (the bridge): THE RUNNER DECIDES NOTHING about the folder.
    It is whatever code was on disk when it started; the app it starts is
    always the code on disk. So the app asks, in ONE slot: after the instance
    lock (what the slot does next must not be done by two processes at once)
    and before the first import that touches user/. The runner asks before
    every start only to skip its own window (the update's import builds the
    settings object, a pending restore would swap the folder), and starts the
    app either way. It used to refuse by itself, before its lock: a fresh
    runner then never started the app that could have taken the folder back,
    and in a container it is the only thing that ever starts."""
    child = (ROOT / 'sapphire.py').read_text(encoding='utf-8')
    assert child.index('_acquire_or_exit(Path') < child.index('_layout.moved_to(') \
        < child.index('_datastamp.newer_generation(') < child.index('import core.sapphire_logging')
    runner = (ROOT / 'main.py').read_text(encoding='utf-8')
    start = runner.index('def run_sapphire(')
    ask, window, spawn = (runner.index(x, start) for x in ('_refusal = _not_ours()', 'code = _prestart()', 'subprocess.Popen('))
    assert ask < window < spawn
    assert 'if _refusal:' in runner[ask:window] and 'else:' in runner[ask:window], "the window is the other branch"
    body = runner[runner.index('def main('):]
    assert 'sys.exit(_stop_code' not in runner and '_stamp.refusal(' not in body, "the runner refuses nothing by itself"
    window_body = runner[runner.index('def _prestart('):start]
    for step in ('apply_pending_update', 'apply_pending_restore', 'apply_pending_gpu_install', 'log_boot_status'):
        assert step in window_body and step not in runner[start:], step


def test_a_folder_that_cannot_be_looked_at_is_a_failed_start_not_a_newer_versions_folder(tmp_path, monkeypatch):
    """A mount that dropped, or no permission: reading the marker fails with
    an error that is not "no such file". That was answered as a marker this
    version cannot read: exit 44, which nothing restarts, and words that
    blamed a newer Sapphire that was never there. It still does not start
    (nothing says the folder was not moved), but as an ordinary failure that
    is tried again once the folder is back."""
    def dropped(self, *a, **k):
        raise OSError(107, 'Transport endpoint is not connected')
    monkeypatch.setattr(layout.Path, 'read_text', dropped)
    n = layout.moved_to(tmp_path)
    assert n == layout.UNSEEN and layout.stop_code(n) == 1
    words = layout.refusal(n)
    assert 'could not be read' in words and 'Transport endpoint' in words and 'newer Sapphire writes' not in words
    words.encode('cp1252')
    assert layout.stop_code(3) == 44 and layout.stop_code(layout.UNREADABLE) == 44


def test_the_app_takes_the_exit_code_from_the_check():
    """The app is the one caller now: the runner refuses nothing by itself (2.18)."""
    src = (ROOT / 'sapphire.py').read_text(encoding='utf-8')
    assert 'stop_code(_moved)' in src and 'sys.exit(44)' not in src.split('stop_code(_moved)')[0][-400:]
