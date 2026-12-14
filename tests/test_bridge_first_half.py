"""[REGRESSION_GUARD] The bridge's first half (2.18, stops R1 and R2).

R1: a backup leaves the way back's own folder out (the copy a move makes, the
hold on updates, the journals) and a restore keeps it in place; an archive a
newer Sapphire made in a form this version does not open is refused before
anything is staged.

R2: the runner decides nothing about a data folder this version does not
open. It keeps its own hands off it and starts the app, which refuses; in a
container the runner then stays up and serves one page that says why, instead
of being restarted for ever.
"""
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from core import backup, datastamp, layout, refusal_page
from core import restore as R

ROOT = Path(__file__).parent.parent
WAY_BACK = "the way back's own files (.rollback/, .restore/)"


# ── R1: backups ──

@pytest.mark.parametrize('rel', [
    '.rollback', '.rollback/hold.json', '.rollback/before-20270301-101500.tar.gz', '.rollback/after-20270301-101500/history/x.db',
    '.restore', '.restore/1/settings.json', '.swap-journal.json', '.move-journal.json', '.status.json', '.move-refused.json'])
def test_the_way_backs_own_files_are_never_in_a_backup(rel):
    assert backup._excluded_why(rel, []) == {'kind': 'always', 'name': WAY_BACK}


@pytest.mark.parametrize('rel', ['.stamp.json', 'rollback/notes.md', 'notes/.rollback-plan.md', 'history/.restore'])
def test_only_those_names_at_the_top(rel):
    assert backup._excluded_why(rel, []) is None


def test_a_restore_keeps_the_way_backs_folder_in_place(tmp_path, monkeypatch):
    """The hold is about this INSTALL (it was taken back on purpose): a restore neither brings one nor takes one away."""
    assert WAY_BACK not in R._NOT_KEPT
    for name, val in (('USER', tmp_path / 'user'), ('USER_OLD', tmp_path / 'user.old'), ('USER_OLD_PREV', tmp_path / 'user.old.prev'),
                      ('USER_NEW', tmp_path / 'user.new'), ('RESTORE_DIR', tmp_path / 'user_restore'),
                      ('MARKER', tmp_path / 'user_restore' / 'pending_restore.json'),
                      ('STAGED', tmp_path / 'user_restore' / 'pending.tar.gz'),
                      ('RESULT', tmp_path / 'user_restore' / 'last_restore_result.json')):
        monkeypatch.setattr(R, name, val)
    from core.plugin_loader import plugin_loader
    monkeypatch.setattr(backup, '_RULES', [0.0, ()])
    monkeypatch.setattr(plugin_loader, 'get_all_plugin_info', lambda: [])
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: {})
    monkeypatch.setattr(backup, '_exclude_patterns_setting', lambda: [])
    (R.USER / '.rollback').mkdir(parents=True)
    (R.USER / '.rollback' / 'hold.json').write_text('{"reason": "went back to 2.18"}')
    (R.USER / 'f.txt').write_text('LIVE')
    src = tmp_path / 'src' / 'user'
    src.mkdir(parents=True)
    (src / 'f.txt').write_text('RESTORED')
    arc = tmp_path / 'a.tar.gz'
    with tarfile.open(arc, 'w:gz') as t:
        t.add(src, arcname='user')
    assert '.rollback' in R.left_out_now()
    R.request_restore(arc, trusted=True)
    assert R.apply_pending_restore(lambda m: None) is True
    assert (R.USER / 'f.txt').read_text() == 'RESTORED'
    assert json.loads((R.USER / '.rollback' / 'hold.json').read_text())['reason'] == 'went back to 2.18'


def test_a_restore_a_newer_sapphire_staged_is_not_applied_by_this_one(tmp_path, monkeypatch):
    """The newer version takes its own archives. Staged there, then the code went back: applied, it would
    leave a folder this version cannot open, with the good one set aside."""
    for name, val in (('USER', tmp_path / 'user'), ('USER_OLD', tmp_path / 'user.old'), ('USER_OLD_PREV', tmp_path / 'user.old.prev'),
                      ('USER_NEW', tmp_path / 'user.new'), ('RESTORE_DIR', tmp_path / 'user_restore'),
                      ('MARKER', tmp_path / 'user_restore' / 'pending_restore.json'),
                      ('STAGED', tmp_path / 'user_restore' / 'pending.tar.gz'),
                      ('RESULT', tmp_path / 'user_restore' / 'last_restore_result.json')):
        monkeypatch.setattr(R, name, val)
    R.USER.mkdir()
    (R.USER / 'f.txt').write_text('LIVE')
    src = tmp_path / 'src' / 'user'
    src.mkdir(parents=True)
    (src / 'f.txt').write_text('FROM A NEWER LAYOUT')
    (src / layout.MARKER).write_text('{"layout": 3}')
    R.RESTORE_DIR.mkdir()
    with tarfile.open(R.STAGED, 'w:gz') as t:
        t.add(src, arcname='user')
    R.MARKER.write_text(json.dumps({'staged': str(R.STAGED), 'source': 'newer.tar.gz', 'trusted': True, 'ts': 'x'}))
    lines = []
    assert R.apply_pending_restore(lines.append) is False
    assert (R.USER / 'f.txt').read_text() == 'LIVE' and not R.USER_OLD.exists() and not R.MARKER.exists()
    assert 'newer Sapphire' in (R.read_restore_result() or {}).get('error', ''), lines


# ── R1: an archive from a newer Sapphire ──

def _archive(tmp_path, **files):
    src = tmp_path / 'made' / 'user'
    src.mkdir(parents=True, exist_ok=True)
    (src / 'f.txt').write_text('data')
    for name, text in files.items():
        if text is None:
            (src / name).mkdir()
        else:
            (src / name).write_text(text)
    out = tmp_path / 'archive.tar.gz'
    with tarfile.open(out, 'w:gz') as t:
        t.add(src, arcname='user')
    return out


@pytest.mark.parametrize('files, words', [
    ({'.layout.json': '{"layout": 3, "last_opened": "3.0.0"}'}, 'layout 3'),
    ({'.layout.json': '{"layout": '}, 'layout marker this version cannot read'),
    ({'.stamp.json': json.dumps({'version': '2.30.0', 'generation': datastamp.GENERATION + 1})}, 'data generation 2'),
    ({'.stamp.json': json.dumps({'generation': 9})}, 'data generation 9'),
])
def test_a_backup_a_newer_sapphire_made_in_a_newer_form_is_refused(tmp_path, files, words):
    with pytest.raises(R.NewerBackup, match=words) as e:
        R.validate_tar(_archive(tmp_path, **files))
    assert 'Restore it with that version' in str(e.value)
    if '2.30.0' in json.dumps(files):
        assert '2.30.0' in str(e.value)


def test_a_marker_under_a_name_that_comes_to_the_same_file_is_read_too(tmp_path):
    src = tmp_path / 'made' / 'user'
    src.mkdir(parents=True)
    (src / 'f.txt').write_text('data')
    stamp = tmp_path / 'stamp.json'
    stamp.write_text(json.dumps({'version': '2.30.0', 'generation': 2}))
    for odd in ('user//.stamp.json', 'user/./.stamp.json', 'user/sub/../.stamp.json'):
        out = tmp_path / 'odd.tar.gz'
        with tarfile.open(out, 'w:gz') as t:
            t.add(src, arcname='user')
            t.add(stamp, arcname=odd)
        try:
            R.validate_tar(out)
        except R.NewerBackup:
            continue                                    # read and refused
        except ValueError as e:
            assert 'unsafe path' in str(e), odd         # or refused as a name no backup has
            continue
        raise AssertionError(f'{odd} slipped past the check')


def test_a_marker_too_large_to_be_one_is_not_passed_over(tmp_path):
    """It would be unpacked unread, and the folder would then refuse to start."""
    with pytest.raises(R.NewerBackup, match='far larger'):
        R.validate_tar(_archive(tmp_path, **{'.stamp.json': json.dumps({'generation': 2, 'pad': 'x' * 70000})}))


@pytest.mark.parametrize('files', [
    {}, {'.layout.json': '{"layout": 2}'},
    {'.stamp.json': json.dumps({'version': '2.30.0', 'generation': datastamp.GENERATION, 'highest': '2.30.0'})},   # newer version, same form
    {'.stamp.json': '{torn'}, {'.stamp.json': '[]'}, {'.stamp.json': None},        # not a stamp: this version writes its own
])
def test_every_other_backup_restores_as_before(tmp_path, files):
    assert 'user' in R.validate_tar(_archive(tmp_path, **files))


def test_the_restore_route_says_it_in_the_backups_own_words_and_stages_nothing(tmp_path, monkeypatch):
    import core.api_fastapi  # noqa: F401
    from fastapi import HTTPException
    from core.routes import system
    monkeypatch.setattr(R, 'RESTORE_DIR', tmp_path / 'user_restore')
    monkeypatch.setattr(R, 'MARKER', tmp_path / 'user_restore' / 'pending_restore.json')
    monkeypatch.setattr(R, 'STAGED', tmp_path / 'user_restore' / 'pending.tar.gz')
    monkeypatch.setattr(system, '_restore_staged', False)
    arc = _archive(tmp_path, **{'.stamp.json': json.dumps({'version': '2.30.0', 'generation': 2})})
    with pytest.raises(HTTPException) as e:
        system._stage_restore_from(arc, '', 'a test', trusted=True)
    assert e.value.status_code == 409 and e.value.detail.startswith('This backup was made by a newer Sapphire (2.30.0)')
    assert "isn't a Sapphire backup" not in e.value.detail
    assert not R.MARKER.exists() and list((tmp_path / 'user_restore').glob('*.tar.gz')) == []


# ── R2: the page ──

def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _ask(url, method='GET', ctx=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=5, context=ctx) as r:
            return r.status, r.read().decode(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), dict(e.headers)


class _Page:
    def __init__(self, tmp_path, words):
        self.port, self.stop, self.said = _free_port(), False, []
        self.t = threading.Thread(target=refusal_page.serve, daemon=True, kwargs=dict(
            words=words, user_dir=tmp_path, stop=lambda: self.stop, log=self.said.append, port=self.port, host='127.0.0.1'))

    def __enter__(self):
        self.t.start()
        for _ in range(100):
            if any('Refusal page: answering' in line for line in self.said):
                return self
            time.sleep(0.05)
        raise AssertionError(f'the page never started: {self.said}')

    def __exit__(self, *a):
        self.stop = True
        self.t.join(5)
        assert not self.t.is_alive(), "it ends when it is told to"


WORDS = 'This data folder was moved to a newer layout (layout 3) by a newer Sapphire.\n<b>Nothing</b> was touched & "it" stays.'


def test_the_page_says_why_on_every_path_as_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv('WEB_UI_SSL_ADHOC', raising=False)
    with _Page(tmp_path, WORDS) as page:
        base = f'http://127.0.0.1:{page.port}'
        assert 'http://127.0.0.1' in page.said[-1]
        for path in ('/', '/login', '/static/app.js', '/anything?x=1'):
            code, body, headers = _ask(base + path)
            assert code == 503 and 'Sapphire is not starting' in body and 'layout 3' in body, path
            assert '&lt;b&gt;Nothing&lt;/b&gt; was touched &amp; &quot;it&quot; stays.' in body and '<b>Nothing' not in body
            assert headers['Cache-Control'] == 'no-store'
        code, body, headers = _ask(base + '/api/health')             # the image's health check: unhealthy, with the reason
        assert code == 503 and json.loads(body) == {'status': 'refused', 'reason': WORDS}
        assert _ask(base + '/api/chat', 'POST')[0] == 503 and _ask(base + '/', 'HEAD')[:2] == (503, '')
        # a caller that connects and says nothing holds one thread, never the page
        idle = socket.create_connection(('127.0.0.1', page.port))
        assert _ask(base + '/')[0] == 503
        idle.close()


def _certificate(folder):
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    (folder / 'ssl').mkdir()
    (folder / 'ssl' / 'cert.pem').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / 'ssl' / 'key.pem').write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))


def test_the_page_is_served_over_the_installs_own_certificate_when_it_is_there(tmp_path, monkeypatch):
    monkeypatch.delenv('WEB_UI_SSL_ADHOC', raising=False)
    _certificate(tmp_path)
    ctx = ssl._create_unverified_context()
    with _Page(tmp_path, WORDS) as page:
        assert 'https://' in page.said[-1]
        assert _ask(f'https://127.0.0.1:{page.port}/', ctx=ctx)[0] == 503
        with pytest.raises(Exception):                               # plain HTTP to the TLS port: refused, and nothing breaks
            _ask(f'http://127.0.0.1:{page.port}/')
        assert _ask(f'https://127.0.0.1:{page.port}/api/health', ctx=ctx)[0] == 503
        # a caller that connects and never starts the handshake holds its own thread, never the page
        idle = socket.create_connection(('127.0.0.1', page.port))
        assert _ask(f'https://127.0.0.1:{page.port}/', ctx=ctx)[0] == 503
        idle.close()
    monkeypatch.setenv('WEB_UI_SSL_ADHOC', 'false')                  # the managed image: plain HTTP, certificate or not
    with _Page(tmp_path, WORDS) as page:
        assert _ask(f'http://127.0.0.1:{page.port}/')[0] == 503


def test_the_certificate_is_found_where_a_moved_folder_keeps_it_and_a_broken_one_is_said(tmp_path, monkeypatch):
    """A moved folder is the first thing the page is for, and there the certificate is under system/."""
    monkeypatch.delenv('WEB_UI_SSL_ADHOC', raising=False)
    _certificate(tmp_path)
    (tmp_path / 'system').mkdir()
    (tmp_path / 'ssl').rename(tmp_path / 'system' / 'ssl')
    with _Page(tmp_path, WORDS) as page:
        assert 'https://' in page.said[-1]
        assert _ask(f'https://127.0.0.1:{page.port}/', ctx=ssl._create_unverified_context())[0] == 503
    (tmp_path / 'system' / 'ssl' / 'key.pem').write_text('not a key')
    with _Page(tmp_path, WORDS) as page:
        assert any('could not be used' in line for line in page.said) and any('plain http' in line for line in page.said)
        assert _ask(f'http://127.0.0.1:{page.port}/')[0] == 503


def test_a_port_that_is_taken_is_said_and_nothing_hangs(tmp_path):
    with socket.socket() as taken:
        taken.bind(('127.0.0.1', 0))
        taken.listen()
        said = []
        assert refusal_page.serve('x', tmp_path, log=said.append, port=taken.getsockname()[1], host='127.0.0.1') is False
        assert 'could not take port' in said[0]


def test_the_page_needs_only_the_standard_library():
    src = (ROOT / 'core' / 'refusal_page.py').read_text(encoding='utf-8')
    imports = {l.split()[1].split('.')[0] for l in src.splitlines() if l.startswith(('import ', 'from '))}
    assert imports <= {'html', 'json', 'os', 'ssl', 'time', 'http', 'pathlib'}, imports


# ── R2: the real runner, on a stand-in tree ──

def _stand_in(tmp_path, port=None, **marks):
    app = tmp_path / 'app'
    (app / 'core').mkdir(parents=True)
    for name in ('sapphire.py', 'main.py', 'VERSION'):
        (app / name).write_bytes((ROOT / name).read_bytes())
    for name in ('layout.py', 'paths.py', 'single_instance.py', 'setup.py', 'datastamp.py', 'versions.py', 'refusal_page.py',
                 'rollback.py', 'fs_utils.py', 'restore.py'):
        (app / 'core' / name).write_bytes((ROOT / 'core' / name).read_bytes())
    (app / 'user').mkdir()
    for name, text in marks.items():
        (app / 'user' / name).write_text(text)
    # no PYTHONUNBUFFERED: with no terminal the runner's lines must still reach the log while it stays up
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'HOME': str(tmp_path),
           'XDG_CONFIG_HOME': str(tmp_path / 'cfg'), 'APPDATA': str(tmp_path / 'cfg'), 'LOCALAPPDATA': str(tmp_path / 'cfg')}
    for name in ('SAPPHIRE_TEST_BASE', 'SAPPHIRE_DOCKER', 'SAPPHIRE_MANAGED', 'SAPPHIRE_INSTANCE_LOCK', 'WEB_UI_SSL_ADHOC'):
        env.pop(name, None)
    # a port that is free either way: a page served where none should be then hangs the run (and fails it)
    # instead of failing to take a port this machine happens to have in use
    env.update(WEB_UI_PORT=str(port or _free_port()), WEB_UI_HOST='127.0.0.1')
    if port:
        env['SAPPHIRE_DOCKER'] = 'true'
    return app, env


MOVED = {'.layout.json': '{"layout": 3}'}
NEWER = {'.stamp.json': json.dumps({'version': '2.30.0', 'generation': datastamp.GENERATION + 1})}


@pytest.mark.parametrize('marks, words', [(MOVED, 'moved to a newer layout (layout 3)'), (NEWER, 'data generation')])
def test_the_runner_starts_the_app_which_refuses_and_touches_nothing(tmp_path, marks, words):
    """A bare install: the runner skips its own steps, the app says why, exit 44, nothing restarted."""
    app, env = _stand_in(tmp_path, **marks)
    before = {p.name: p.read_bytes() for p in (app / 'user').iterdir()}
    r = subprocess.run([sys.executable, 'main.py'], cwd=app, env=env, capture_output=True, text=True, timeout=30)
    said = r.stdout + r.stderr
    assert r.returncode == 44, said[-600:]
    assert words in said and "the runner's own steps" in said and 'Not restarting' in said
    assert 'apply raised' not in said, "its update and restore steps ran on a folder that is not this version's"
    assert {p.name: p.read_bytes() for p in (app / 'user').iterdir()} == before
    assert 'Refusal page' not in said, "that is for a container"


def test_in_a_container_a_start_that_failed_for_another_reason_still_ends(tmp_path):
    """Exit 44 is also a web server that did not come up: the restart policy heals that, a page would only hide it."""
    app, env = _stand_in(tmp_path, port=_free_port())
    (app / 'sapphire.py').write_text('import sys\nprint("the web server did not start", flush=True)\nsys.exit(44)\n')
    r = subprocess.run([sys.executable, 'main.py'], cwd=app, env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 44 and 'Refusal page' not in r.stdout + r.stderr, (r.stdout + r.stderr)[-400:]


@pytest.mark.skipif(sys.platform == 'win32', reason='signals')
def test_the_reason_is_asked_again_after_the_app_refused(tmp_path):
    """The folder was this version's when the runner looked, and is not by the time the app refuses (the
    runner's own restore step put newer data there): the page has the reason, not nothing."""
    port = _free_port()
    app, env = _stand_in(tmp_path, port=port)
    (app / 'sapphire.py').write_text(
        'import json, sys\n'
        f'open("user/.stamp.json", "w").write(json.dumps({{"version": "2.30.0", "generation": {datastamp.GENERATION + 1}}}))\n'
        'sys.exit(44)\n')
    proc = subprocess.Popen([sys.executable, 'main.py'], cwd=app, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        code = body = None
        for _ in range(100):
            if proc.poll() is not None:
                break
            try:
                code, body, _h = _ask(f'http://127.0.0.1:{port}/api/health')
                break
            except OSError:
                time.sleep(0.1)
        assert proc.poll() is None and code == 503 and 'data generation' in body, (proc.poll(), code, body)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


@pytest.mark.skipif(sys.platform == 'win32', reason='signals')
def test_in_a_container_the_runner_stays_up_and_serves_the_reason(tmp_path):
    """It used to exit 44 and be started again at once by the restart policy, for ever."""
    port = _free_port()
    app, env = _stand_in(tmp_path, port=port, **NEWER)
    proc = subprocess.Popen([sys.executable, 'main.py'], cwd=app, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        code = body = None
        for _ in range(100):
            if proc.poll() is not None:
                break
            try:
                code, body, _h = _ask(f'http://127.0.0.1:{port}/api/health')
                break
            except OSError:
                time.sleep(0.1)
        assert proc.poll() is None, proc.stdout.read()[-600:]
        assert code == 503 and 'data generation' in json.loads(body)['reason'] and '2.30.0' in body
        assert 'Sapphire is not starting' in _ask(f'http://127.0.0.1:{port}/')[1]
        # the reason is on the console WHILE the runner stays up (it used to sit in a buffer until the runner
        # ended, which now is never): read what is there without waiting for the end
        os.set_blocking(proc.stdout.fileno(), False)
        time.sleep(0.5)
        live = proc.stdout.read() or ''
        assert 'Refusal page: answering' in live and 'Sapphire Runner starting' in live, live[-300:]
        os.set_blocking(proc.stdout.fileno(), True)
        proc.send_signal(signal.SIGTERM)                             # docker stop
        assert proc.wait(15) == 0
        said = live + proc.stdout.read()
        assert 'Refusal page: answering on http://127.0.0.1' in said and said.count('Sapphire Runner starting') == 1
        assert sorted(p.name for p in (app / 'user').iterdir()) == ['.stamp.json']
    finally:
        if proc.poll() is None:
            proc.kill()


# ── found by the pre-release hunt (2.18): what a restore leaves, links, journals ──

def _restore_paths(tmp_path, monkeypatch):
    for name, val in (('USER', tmp_path / 'user'), ('USER_OLD', tmp_path / 'user.old'), ('USER_OLD_PREV', tmp_path / 'user.old.prev'),
                      ('USER_NEW', tmp_path / 'user.new'), ('RESTORE_DIR', tmp_path / 'user_restore'),
                      ('MARKER', tmp_path / 'user_restore' / 'pending_restore.json'),
                      ('STAGED', tmp_path / 'user_restore' / 'pending.tar.gz'),
                      ('RESULT', tmp_path / 'user_restore' / 'last_restore_result.json')):
        monkeypatch.setattr(R, name, val)


def test_a_whole_backup_left_in_the_clear_by_a_killed_request_is_removed_at_the_next_start(tmp_path, monkeypatch):
    """A sealed backup is decrypted into user_restore/ before it is checked. Killed there, the plain copy
    stayed for good: nothing ever looked in that folder."""
    _restore_paths(tmp_path, monkeypatch)
    R.USER.mkdir()
    R.RESTORE_DIR.mkdir()
    for name in ('staging.3f9a.tar.gz', 'upload.77c1.tmp', 'pending.tar.gz'):
        (R.RESTORE_DIR / name).write_bytes(b'every chat, in the clear')
    (R.RESTORE_DIR / 'last_restore_result.json').write_text('{"ok": true}')
    assert R.apply_pending_restore(lambda m: None) is None
    assert sorted(p.name for p in R.RESTORE_DIR.iterdir()) == ['last_restore_result.json']


def test_a_data_folder_that_is_a_link_is_not_swapped(tmp_path, monkeypatch):
    _restore_paths(tmp_path, monkeypatch)
    (tmp_path / 'bigdisk').mkdir()
    R.USER.symlink_to(tmp_path / 'bigdisk')
    assert 'is a link' in R.cannot_swap()


def test_a_journal_is_not_moved_in_beside_another_database(tmp_path):
    """The keep step merges a folder both sides hold. The live -wal landed beside the ARCHIVE's database,
    and SQLite replays a journal into whatever file has the name."""
    old, new = tmp_path / 'old', tmp_path / 'new'
    for rel, text in (('history/chats.db', 'LIVE'), ('history/chats.db-wal', 'the live journal'),
                      ('history/chats.db-shm', 'x'), ('history/made-since.txt', 'kept'),
                      ('history/lonely.db-wal', 'no database of this name in the archive')):
        (old / rel).parent.mkdir(parents=True, exist_ok=True)
        (old / rel).write_text(text)
    (new / 'history').mkdir(parents=True)
    (new / 'history' / 'chats.db').write_text('FROM THE ARCHIVE')
    out = R._keep_in_place(['history'], old, new, log=lambda m: None)
    assert sorted(p.name for p in (new / 'history').iterdir()) == ['chats.db', 'lonely.db-wal', 'made-since.txt']
    assert (old / 'history' / 'chats.db-wal').read_text() == 'the live journal' and out['failed'] == []


def test_paired_worker_keys_stay_out_of_backups():
    assert backup._privacy_why('worker_door/flashhead/clients.json') == 'keys and tokens'
    # (.socks_config still rides: nothing moves the proxy's login into the credential store yet, and left
    #  out it was lost on a restore to another machine)
    for rel in ('worker_door/flashhead/seen.json', 'notes/clients.json', '.socks_config'):
        assert backup._privacy_why(rel) is None, rel


def test_a_backup_from_before_folders_had_an_id_does_not_cost_the_folder_its_id(tmp_path, monkeypatch):
    """The credential store keeps plugin keys and tokens under the data folder's id. An archive made on
    2.16.9 holds no id file: restored, the folder got a NEW id at the next start and every key entered
    since the upgrade read as unset."""
    from core import person
    _restore_paths(tmp_path, monkeypatch)
    from core.plugin_loader import plugin_loader
    monkeypatch.setattr(backup, '_RULES', [0.0, ()])
    monkeypatch.setattr(plugin_loader, 'get_all_plugin_info', lambda: [])
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: {})
    monkeypatch.setattr(backup, '_exclude_patterns_setting', lambda: [])
    R.USER.mkdir()
    (R.USER / person.FILE).write_text('{"id": "the-live-one"}')
    src = tmp_path / 'src' / 'user'
    src.mkdir(parents=True)
    (src / 'f.txt').write_text('FROM 2.16.9')
    arc = tmp_path / 'old.tar.gz'
    with tarfile.open(arc, 'w:gz') as t:
        t.add(src, arcname='user')
    R.request_restore(arc, trusted=True)
    assert R.apply_pending_restore(lambda m: None) is True
    assert (R.USER / 'f.txt').read_text() == 'FROM 2.16.9'
    assert (R.USER / person.FILE).read_text() == '{"id": "the-live-one"}', "the folder would be given a new id"
    assert (R.USER_OLD / person.FILE).read_text() == '{"id": "the-live-one"}', "copied, not taken from the folder set aside"
    # an archive that HAS an id keeps its own (a backup of another install, or of this one)
    (src / person.FILE).write_text('{"id": "the-archives"}')
    with tarfile.open(arc, 'w:gz') as t:
        t.add(src, arcname='user')
    R.request_restore(arc, trusted=True)
    assert R.apply_pending_restore(lambda m: None) is True
    assert (R.USER / person.FILE).read_text() == '{"id": "the-archives"}'


def test_backups_are_not_rotated_out_while_her_memory_is_closed_or_missing(monkeypatch):
    """A missing memory file fails no copy: the nightly backup looks complete, and rotated as usual it ages
    out the last backups that still hold her memory (and the copies on devices and offsite with them)."""
    src = Path(backup.__file__).read_text()
    run = src[src.index('    def run_scheduled'):src.index('    def create_backup')]
    assert run.index('closed = sorted(Path(p).name for p in _left_alone)') < run.index('self.rotate_backups(hold=bool(incomplete))')
    assert "incomplete.append('a store is closed or missing')" in run
    assert run.index("incomplete.append('a store is closed or missing')") < run.index('self.last_scheduled_incomplete = bool(incomplete)'), \
        "the copies on devices and offsite rotate by the same word"


def test_a_sealed_backup_has_its_name_only_when_it_is_whole(tmp_path, monkeypatch):
    from core import backup_crypto as C
    plain = tmp_path / 'b.tar.gz'
    plain.write_bytes(b'x' * 5000)
    sealed = tmp_path / 'b.sapphirebak'

    def cut_off(src, dst, password):
        Path(dst).write_bytes(b'half a seal')
        raise OSError('killed here, in effect')
    monkeypatch.setattr(C, 'encrypt_file', cut_off)
    with pytest.raises(ValueError):
        C.seal(plain, sealed, 'a password')
    assert not sealed.exists() and [q.name for q in tmp_path.iterdir() if q.is_file()] == ['b.tar.gz'], \
        "a cut-off file under the backup's own name"
    monkeypatch.undo()
    assert C.seal(plain, sealed, 'a password') == sealed
    assert C.verify_ciphertext(sealed) in (None, '') and not (tmp_path / 'b.sapphirebak.partial').exists()


def test_boards_are_not_sent_the_key_in_the_clear_when_the_list_of_those_that_sign_cannot_be_read(tmp_path, monkeypatch):
    from core.devices.drivers import satellite as S
    f = tmp_path / 'device_signed.json'
    f.write_text('["aaaa", "bbbb"')                     # damaged
    monkeypatch.setattr(S, 'SIGNED_FILE', f)
    monkeypatch.setattr(S, '_signed', None)
    monkeypatch.setattr(S, '_signed_unread', False)
    assert S._signs('never-seen') is True, "an unreadable list read as: no board signs"
    S._mark_signed('cccc')
    assert f.read_text() == '["aaaa", "bbbb"', "one mark was saved as the only one"
    f.unlink()
    monkeypatch.setattr(S, '_signed', None)
    monkeypatch.setattr(S, '_signed_unread', False)
    assert S._signs('never-seen') is False              # no file at all: a new install, nothing signs yet


# ── A data folder that cannot be written (the Docker session, 2026-12-12) ──
# `docker compose up` with the three folders not made first: Docker makes them as root, the app runs as
# user id 1000, and the start died five times on "No such file: user/logs/sapphire.log", then for ever.

def _cannot_write_here(folder):
    """A folder this test's own user cannot write (never true for root, or on Windows)."""
    folder.chmod(0o555)
    return not os.access(folder, os.W_OK)


def _logging_stand_in(tmp_path, port=None):
    app, env = _stand_in(tmp_path, port=port)
    for name in ('sapphire_logging.py', 'redact.py'):
        (app / 'core' / name).write_bytes((ROOT / 'core' / name).read_bytes())
    env.pop('PYTEST_CURRENT_TEST', None)        # the child is an app, not a test: it opens its log file
    return app, env


def test_unwritable_says_nothing_about_a_folder_it_can_write_or_one_that_is_not_there(tmp_path):
    from core import paths
    folder = tmp_path / 'data'           # (tmp_path itself is not empty: a suite fixture keeps a folder in it)
    folder.mkdir()
    assert paths.unwritable(folder) == ''
    assert list(folder.iterdir()) == [], "the attempt left a file behind"
    assert paths.unwritable(tmp_path / 'not-made-yet') == ''
    assert not (tmp_path / 'not-made-yet').exists(), "asking made the folder (a stranded restore has none on purpose)"


@pytest.mark.skipif(sys.platform == 'win32', reason='permission bits')
def test_unwritable_gives_the_os_reason_and_the_two_ids(tmp_path, monkeypatch):
    from core import paths
    folder = tmp_path / 'user'
    folder.mkdir()
    if not _cannot_write_here(folder):
        pytest.skip('this account writes everywhere')
    try:
        monkeypatch.setattr(paths, 'in_container', lambda: False)
        monkeypatch.setattr(paths.os, 'getuid', lambda: folder.stat().st_uid + 1)
        bare = paths.unwritable(folder)
        assert bare.startswith(f'Sapphire cannot make files in its data folder ({folder}): Permission denied.')
        assert f'belongs to user id {folder.stat().st_uid}' in bare and 'docker' not in bare.lower()
        assert bare.endswith('Nothing was changed.')
        monkeypatch.setattr(paths, 'in_container', lambda: True)
        boxed = paths.unwritable(folder)
        me = folder.stat().st_uid + 1
        assert f'sudo chown -R {me}:{me} sapphire-data sapphire-backups sapphire-config' in boxed
        assert 'docker compose restart' in boxed
        boxed.encode('cp1252')
        # Windows has other reasons than a root-made folder, and its own words for them
        monkeypatch.setattr(paths, 'in_container', lambda: False)
        monkeypatch.setattr(paths, '_on_windows', lambda: True)
        win = paths.unwritable(folder)
        assert 'Controlled Folder Access' in win and 'OneDrive' in win and 'root' not in win
        assert win.endswith('Nothing was changed.')
        win.encode('cp1252')
    finally:
        folder.chmod(0o755)


@pytest.mark.skipif(sys.platform == 'win32', reason='permission bits')
def test_a_data_folder_that_cannot_be_written_is_one_refusal_in_words(tmp_path):
    """A bare install: no traceback, no five restarts, exit 44."""
    app, env = _logging_stand_in(tmp_path)
    if not _cannot_write_here(app / 'user'):
        pytest.skip('this account writes everywhere')
    try:
        r = subprocess.run([sys.executable, 'main.py'], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    finally:
        (app / 'user').chmod(0o755)
    said = r.stdout + r.stderr
    assert r.returncode == 44, said[-800:]
    assert 'Sapphire cannot make files in its data folder' in said and 'Permission denied' in said
    assert 'Traceback' not in said and 'Crashed' not in said and 'Restarting in' not in said, said[-800:]
    assert 'Not restarting' in said and 'Refusal page' not in said
    assert list((app / 'user').iterdir()) == []


def test_a_start_that_fails_on_its_log_for_another_reason_is_still_a_crash(tmp_path):
    """The folder CAN be written, so nothing is refused in its name: an OSError at the logging import that
    the question cannot explain is raised as before."""
    app, env = _logging_stand_in(tmp_path)
    (app / 'core' / 'sapphire_logging.py').write_text('raise OSError(5, "the disk said no")\n')
    env['SAPPHIRE_INSTANCE_LOCK'] = 'v2:1'      # the app alone, as the runner's child
    r = subprocess.run([sys.executable, 'sapphire.py'], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and 'the disk said no' in r.stderr and 'cannot make files' not in r.stderr, r.stderr[-600:]


@pytest.mark.skipif(sys.platform == 'win32', reason='signals, permission bits')
def test_in_a_container_a_folder_that_cannot_be_written_is_a_page_not_a_restart_loop(tmp_path):
    port = _free_port()
    app, env = _logging_stand_in(tmp_path, port=port)
    if not _cannot_write_here(app / 'user'):
        pytest.skip('this account writes everywhere')
    proc = subprocess.Popen([sys.executable, 'main.py'], cwd=app, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        code = body = None
        for _ in range(150):
            if proc.poll() is not None:
                break
            try:
                code, body, _h = _ask(f'http://127.0.0.1:{port}/api/health')
                break
            except OSError:
                time.sleep(0.1)
        assert proc.poll() is None, proc.stdout.read()[-800:]
        reason = json.loads(body)['reason']
        assert code == 503 and 'cannot make files in its data folder' in reason and 'sudo chown -R' in reason, body
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
        (app / 'user').chmod(0o755)
