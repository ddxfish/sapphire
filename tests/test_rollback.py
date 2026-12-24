"""[REGRESSION_GUARD] The way back from a newer Sapphire (2.18, stops R3 and R4).

A newer Sapphire moves the data folder into a layout this version cannot
open, and keeps a copy of the folder as it was. On a person's go-ahead this
version takes the folder back: the copy in, the newer tree set aside whole.

What must hold: nothing of the person's is ever written over or deleted;
nothing moves before every check has passed; a kill at any step is finished
at the next start, to the same end; and without a go-ahead nothing happens.
"""
import errno
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from core import datastamp, layout
from core import rollback as R

ROOT = Path(__file__).parent.parent
STAMP = '20270301-141502'
VERSION = '2.18.0'
OLD = {                                     # the folder as it was, before the move
    'history/garden.db': b'old chats',
    'history/notes/a.txt': b'an old note',
    'settings.json': b'{"theme": "old"}',
    'plugins/x/state.json': b'{"n": 1}',
    'person-id.json': b'{"id": "abc"}',
    '.stamp.json': json.dumps({'version': '2.18.0', 'generation': datastamp.GENERATION}).encode(),
}
SINCE = {                                   # what the newer version's tree holds
    'people/one/history/garden.db': b'old chats and newer ones',
    'people/one/history/made-since.db': b'a chat made after the move',
    'system/plugins/x/state.json': b'{"n": 2}',
    'system/models/big.bin': b'a model the copy never held',
    'system/cache/tts.bin': b'a cache the copy never held',
    'settings.json': b'{"theme": "newer"}',
    '.stamp.json': b'{"version": "3.0.0", "generation": 1}',
}
CARRY = [{'from': 'system/models', 'to': 'models'}, {'from': 'system/cache/tts.bin', 'to': 'cache/tts.bin'}]


def _write(base, files):
    for rel, data in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def _tar(path, files, root='user'):
    with tarfile.open(path, 'w:gz') as t:
        for rel, data in files.items():
            info = tarfile.TarInfo(f'{root}/{rel}')
            info.size, info.mtime = len(data), 1
            t.addfile(info, io.BytesIO(data))


def _moved(tmp_path, old=OLD, since=SINCE, go=True, **manifest):
    """What a newer Sapphire leaves behind: its own tree, the copy, the manifest, and (go) a person's go-ahead."""
    user = tmp_path / 'user'
    _write(user, since)
    roll = user / R.DIR
    roll.mkdir()
    _tar(roll / f'before-{STAMP}.tar.gz', old)
    m = {'format': 1, 'stamp': STAMP, 'sha256': hashlib.sha256((roll / f'before-{STAMP}.tar.gz').read_bytes()).hexdigest(),
         'unpacked_bytes': sum(len(v) for v in old.values()), 'data_version': '2.18.0', 'moved_by': '3.0.0',
         'back_to': {'version': '2.18.0', 'commit': 'a' * 40}, 'stays': [], 'carry': CARRY}
    m.update(manifest)
    (roll / f'manifest-{STAMP}.json').write_text(json.dumps(m))
    (user / layout.MARKER).write_text(json.dumps({'layout': 3, 'move': STAMP, 'person_id': 'abc', 'last_opened': '3.0.0'}))
    if go:
        R.give(user, STAMP, 'a test')
    return user


_OURS = {'.status.json', f'{R.DIR}/{R.HOLD}', layout.MARKER}


def _tree(user):
    """Every file under the folder, by content; our own files without the times in them."""
    out = {}
    for p in sorted(Path(user).rglob('*')):
        if p.is_dir() and not any(p.iterdir()):
            out[p.relative_to(user).as_posix() + '/'] = b''
        if not p.is_file():
            continue
        rel, data = p.relative_to(user).as_posix(), p.read_bytes()
        if rel in _OURS:
            d = json.loads(data)
            d.pop('at', None)
            if isinstance(d.get('went_back'), dict):
                d['went_back'].pop('at', None)
            d['reason'] = d.get('reason', '')[:40] if rel.endswith(R.HOLD) else d.get('reason')
            data = json.dumps(d, sort_keys=True).encode()
        out[rel] = data
    return out


def _said():
    lines = []
    return lines, lambda m: lines.append(str(m))


# ── the whole way back ──

def test_the_folder_comes_back_as_it_was_and_the_newer_tree_is_kept_whole(tmp_path):
    user = _moved(tmp_path)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) is None, lines
    for rel, data in OLD.items():
        assert (user / rel).read_bytes() == data, rel
    kept = user / R.DIR / f'after-{STAMP}'
    for rel, data in SINCE.items():
        if not rel.startswith(('system/models', 'system/cache/tts.bin')):
            assert (kept / rel).read_bytes() == data, f"{rel} of the newer tree is not kept"
    # what the copy never held came back to its old place, as the newer version left it
    assert (user / 'models' / 'big.bin').read_bytes() == b'a model the copy never held'
    assert (user / 'cache' / 'tts.bin').read_bytes() == b'a cache the copy never held'
    assert not (kept / 'system' / 'models').exists()
    # nothing of the newer layout is left at the top
    assert sorted(p.name for p in user.iterdir()) == sorted(
        ['.layout.json', '.rollback', '.stamp.json', '.status.json', 'cache', 'history', 'models', 'person-id.json',
         'plugins', 'settings.json'])
    assert layout.moved_to(user) == 0 and datastamp.newer_generation(user) == 0
    mark = json.loads((user / layout.MARKER).read_text())
    assert mark['layout'] == 2 and mark['person_id'] == 'abc' and mark['went_back']['stamp'] == STAMP
    assert not (user / R.JOURNAL).exists() and not (user / R.DIR / R.GO_AHEAD).exists()
    assert not (user / R.DIR / 'unpack').exists()
    assert (user / R.DIR / f'before-{STAMP}.tar.gz').is_file(), "the copy itself is kept"
    assert json.loads((user / R.STATUS).read_text())['state'] == 'done'
    assert 'back as it was' in lines[-1]


def test_updates_are_put_on_hold_in_the_form_the_updater_reads(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    from core import updater
    monkeypatch.setattr(updater, 'HOLD_FILE', user / R.DIR / R.HOLD)
    hold = updater.read_hold()
    assert hold and hold['by'] == 'rollback' and '3.0.0' in hold['reason'] and VERSION in hold['reason']
    # the Updates card is the one place in the app that says where the newer tree is: all of it has to fit
    assert f'after-{STAMP}' in hold['reason'] and hold['reason'].endswith('until you lift this.')
    assert 'cannot be read' not in hold['reason']


def test_a_hold_that_is_there_is_left_as_it_is(tmp_path):
    user = _moved(tmp_path)
    (user / R.DIR / R.HOLD).write_text('{"reason": "mine", "by": "user", "at": 1}')
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert json.loads((user / R.DIR / R.HOLD).read_text())['reason'] == 'mine'


def test_without_a_go_ahead_nothing_is_looked_at_and_nothing_changes(tmp_path):
    user = _moved(tmp_path, go=False)
    before = _tree(user)
    assert R.in_the_slot(user, VERSION, lambda m: pytest.fail(f"it spoke: {m}")) is None
    assert _tree(user) == before and layout.moved_to(user) == 3


def test_a_go_ahead_on_a_folder_that_was_never_moved_does_nothing(tmp_path):
    user = tmp_path / 'user'
    _write(user, OLD)
    (user / R.DIR).mkdir()
    R.give(user, STAMP, 'a test')
    before = _tree(user)
    assert R.in_the_slot(user, VERSION, lambda m: pytest.fail(f"it spoke: {m}")) is None
    assert _tree(user) == before


# ── refused before anything moves ──

def _go_ahead(user, **change):
    data = {'format': 1, 'stamp': STAMP, 'by': 'a test', 'at': time.time(), **change}
    (user / R.DIR / R.GO_AHEAD).write_text(json.dumps(data) if change.get('raw') is None else change['raw'])


def _break_hash(user):
    arc = user / R.DIR / f'before-{STAMP}.tar.gz'
    data = bytearray(arc.read_bytes())
    data[len(data) // 2] ^= 0xFF
    arc.write_bytes(bytes(data))


def _newer_inside(user, files):
    arc = user / R.DIR / f'before-{STAMP}.tar.gz'
    _tar(arc, {**OLD, **files})
    m = json.loads((user / R.DIR / f'manifest-{STAMP}.json').read_text())
    m['sha256'] = hashlib.sha256(arc.read_bytes()).hexdigest()
    (user / R.DIR / f'manifest-{STAMP}.json').write_text(json.dumps(m))


def _manifest(user, **change):
    path = user / R.DIR / f'manifest-{STAMP}.json'
    m = json.loads(path.read_text())
    m.update(change)
    path.write_text(json.dumps(m))


REFUSALS = [
    ('ran out', lambda u: _go_ahead(u, at=time.time() - R.GO_AHEAD_LIFE - 5), 'it has run out'),
    ('from the future', lambda u: _go_ahead(u, at=time.time() + 4000), 'dated in the future'),
    ('torn go-ahead', lambda u: _go_ahead(u, raw='{"format": 1, "sta'), 'cannot be read'),
    ('a go-ahead with no time', lambda u: _go_ahead(u, at=None), 'does not say when'),
    ('a go-ahead with a true for a time', lambda u: _go_ahead(u, at=True), 'does not say when'),
    ('a go-ahead from minus infinity', lambda u: _go_ahead(u, at=float('-inf')), 'does not say when'),
    ('a go-ahead at not-a-number', lambda u: _go_ahead(u, at=float('nan')), 'does not say when'),
    ('a newer go-ahead', lambda u: _go_ahead(u, format=2), 'newer form (format 2)'),
    ('a go-ahead for a path', lambda u: _go_ahead(u, stamp='../../etc'), 'does not say which copy'),
    ('a go-ahead for no copy', lambda u: _go_ahead(u, stamp='20200101-000000'), 'no copy named 20200101-000000'),
    ('the copy changed', _break_hash, 'checksum differs'),
    ('the copy gone', lambda u: (u / R.DIR / f'before-{STAMP}.tar.gz').unlink(), 'copy itself is not there'),
    ('a newer manifest', lambda u: _manifest(u, format=2), 'Update this version'),
    ('no format', lambda u: _manifest(u, format=True), 'names no format'),
    ('another copy\'s manifest', lambda u: _manifest(u, stamp='20200101-000000'), 'about another copy'),
    ('no checksum', lambda u: _manifest(u, sha256='abc'), "does not hold the copy's checksum"),
    ('data from a newer version', lambda u: _manifest(u, data_version='2.19.0'), 'newer than this version (2.18.0)'),
    ('data from no version', lambda u: _manifest(u, data_version=''), 'does not say which Sapphire'),
    ('a size that is not one', lambda u: _manifest(u, unpacked_bytes='big'), 'not a number'),
    ('no room', lambda u: _manifest(u, unpacked_bytes=1 << 60), 'not enough room'),
    ('carry from outside', lambda u: _manifest(u, carry=[{'from': '../../../etc/passwd', 'to': 'x'}]), 'outside the data folder'),
    ('carry to outside', lambda u: _manifest(u, carry=[{'from': 'system/models', 'to': '/tmp/x'}]), 'outside the data folder'),
    ('carry into the way back', lambda u: _manifest(u, carry=[{'from': 'system/models', 'to': '.rollback/hold.json'}]), 'never swapped'),
    ('carry that is not a list', lambda u: _manifest(u, carry='all'), 'not a list'),
    ('stays with a path', lambda u: _manifest(u, stays=['a/b']), 'not a plain name'),
    ('a copy in a newer layout', lambda u: _newer_inside(u, {'.layout.json': b'{"layout": 4}'}), 'cannot be used'),
    ('a copy in a newer form', lambda u: _newer_inside(u, {'.stamp.json': json.dumps(
        {'version': '2.30.0', 'generation': datastamp.GENERATION + 1}).encode()}), 'cannot be used'),
    ('a kept tree already there', lambda u: _write(u / R.DIR / f'after-{STAMP}', {'x': b'1'}), 'gone back to'),
]


@pytest.mark.parametrize('name, wrench, words', REFUSALS, ids=[r[0] for r in REFUSALS])
def test_refused_in_words_before_anything_moves(tmp_path, name, wrench, words):
    user = _moved(tmp_path)
    wrench(user)
    before = _tree(user)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 44, lines
    said = '\n'.join(lines)
    assert words in said and 'Nothing was changed' in said, said
    after = _tree(user)
    assert not (user / R.DIR / R.GO_AHEAD).exists(), "a go-ahead that was refused stays armed"
    status = json.loads(after.pop('.status.json'))
    assert status['state'] == 'refused' and words in status['reason']
    before.pop(f'{R.DIR}/{R.GO_AHEAD}')
    assert after == before, "a refusal changed the folder"
    assert words in R.last_refusal(user)
    assert layout.moved_to(user) == 3 and not R.half_done(user)


def test_a_copy_that_cannot_be_unpacked_is_refused_and_its_pieces_removed(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    before = _tree(user)
    from core import restore

    def full(tar, dest, trusted):
        (Path(dest) / 'user').mkdir()
        (Path(dest) / 'user' / 'half').write_bytes(b'x')
        raise OSError(errno.ENOSPC, 'No space left on device')
    monkeypatch.setattr(restore, '_extract', full)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 44
    assert 'could not be unpacked' in '\n'.join(lines) and 'No space left' in '\n'.join(lines)
    after = _tree(user)
    after.pop('.status.json')
    before.pop(f'{R.DIR}/{R.GO_AHEAD}')
    assert after == before


def test_what_an_earlier_unpacking_left_is_not_mixed_into_this_one(tmp_path):
    user = _moved(tmp_path)
    _write(user / R.DIR / 'unpack' / 'user', {'intruder.txt': b'from a try that was killed'})
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert not (user / 'intruder.txt').exists()


# ── never written over, never deleted ──

def test_a_rename_never_lands_on_something_that_is_there(tmp_path):
    (tmp_path / 'a').write_text('a')
    (tmp_path / 'b').write_text('b')
    with pytest.raises(FileExistsError):
        R._move(tmp_path / 'a', tmp_path / 'b')
    assert (tmp_path / 'a').read_text() == 'a' and (tmp_path / 'b').read_text() == 'b'
    (tmp_path / 'dir').mkdir()
    (tmp_path / 'empty').mkdir()
    with pytest.raises(FileExistsError):                # a POSIX rename takes an empty folder's place without a word
        R._move(tmp_path / 'dir', tmp_path / 'empty')


def test_a_file_made_meanwhile_is_set_aside_not_written_over(tmp_path, monkeypatch):
    """An old runner still in memory writes a fresh settings file into the gap."""
    user = _moved(tmp_path)
    real = R._in

    def gap(u, j, log):
        (u / 'settings.json').write_bytes(b'{"made": "by an old runner"}')
        (u / 'logs').mkdir()
        (u / 'logs' / 'gpu.log').write_bytes(b'a line')
        return real(u, j, log)
    monkeypatch.setattr(R, '_in', gap)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) is None, lines
    assert (user / 'settings.json').read_bytes() == OLD['settings.json']
    strays = user / R.DIR / f'strays-{STAMP}'
    assert (strays / 'settings.json').read_bytes() == b'{"made": "by an old runner"}'
    assert (strays / 'logs' / 'gpu.log').read_bytes() == b'a line'
    assert not (user / 'logs').exists()
    assert (user / R.DIR / f'after-{STAMP}' / 'settings.json').read_bytes() == SINCE['settings.json']
    assert sorted(json.loads((user / R.STATUS).read_text())['strays']) == ['logs', 'settings.json']
    assert sum('appeared in the data folder' in l for l in lines) == 2


def test_a_second_stray_of_the_same_name_does_not_land_on_the_first(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    _write(user / R.DIR / f'strays-{STAMP}', {'settings.json': b'a stray from an earlier try'})
    real = R._in

    def gap(u, j, log):
        (u / 'settings.json').write_bytes(b'a second stray')
        return real(u, j, log)
    monkeypatch.setattr(R, '_in', gap)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    strays = user / R.DIR / f'strays-{STAMP}'
    assert (strays / 'settings.json').read_bytes() == b'a stray from an earlier try'
    assert (strays / 'settings.json.2').read_bytes() == b'a second stray'


def test_the_copy_gone_back_to_is_the_one_the_move_names(tmp_path):
    user = _moved(tmp_path, go=False)
    later = '20270401-090000'                           # a copy from another move: newer by name, not this move's
    roll = user / R.DIR
    shutil.copy(roll / f'before-{STAMP}.tar.gz', roll / f'before-{later}.tar.gz')
    m = json.loads((roll / f'manifest-{STAMP}.json').read_text())
    (roll / f'manifest-{later}.json').write_text(json.dumps({**m, 'stamp': later}))
    assert R.manifests(user) == [STAMP, later]
    assert R.check(user, VERSION, log=lambda m: None)['stamp'] == STAMP
    mark = json.loads((user / layout.MARKER).read_text())
    del mark['move']
    (user / layout.MARKER).write_text(json.dumps(mark))
    assert R.check(user, VERSION, log=lambda m: None)['stamp'] == later, "no move named: the newest copy"


def test_the_config_folder_stays_under_whatever_name_it_has(tmp_path, monkeypatch):
    since = {**SINCE, 'machine/sapphire/credentials.json': b'the live keys'}
    user = _moved(tmp_path, since=since)
    from core import setup
    monkeypatch.setattr(setup, 'get_config_dir', lambda: user / 'machine' / 'sapphire')
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert (user / 'machine' / 'sapphire' / 'credentials.json').read_bytes() == b'the live keys'
    assert not (user / R.DIR / f'after-{STAMP}' / 'machine').exists()


def test_a_stray_under_a_name_already_set_aside_does_not_wedge_a_later_start(tmp_path, monkeypatch):
    """Stopped while the newer files go out; something then writes a file under a name that is already out."""
    user = _moved(tmp_path)
    real, calls = R._move, []

    def held(src, dst):
        calls.append(Path(src).name)
        if len(calls) == 3:
            raise OSError('stopped here')
        return real(src, dst)
    monkeypatch.setattr(R, '_move', held)
    assert R.in_the_slot(user, VERSION, lambda m: None) == 1
    monkeypatch.setattr(R, '_move', real)
    first = calls[0]
    assert (user / R.DIR / f'after-{STAMP}' / first).exists() and not (user / first).exists()
    (user / first).write_bytes(b'made in the gap')
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert (user / R.DIR / f'strays-{STAMP}' / first).read_bytes() == b'made in the gap'
    assert (user / 'settings.json').read_bytes() == OLD['settings.json']


def test_a_stray_is_on_record_even_when_the_start_that_set_it_aside_was_stopped(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    real_in, real_move = R._in, R._move

    def gap(u, j, log):
        (u / 'history').write_bytes(b'a FILE where the chats folder goes')

        def stop_at_plugins(src, dst):
            if Path(src).name == 'plugins':
                raise OSError('stopped here')
            return real_move(src, dst)
        monkeypatch.setattr(R, '_move', stop_at_plugins)
        return real_in(u, j, log)
    monkeypatch.setattr(R, '_in', gap)
    assert R.in_the_slot(user, VERSION, lambda m: None) == 1
    assert json.loads((user / R.JOURNAL).read_text())['strays'] == ['history']
    monkeypatch.setattr(R, '_in', real_in)
    monkeypatch.setattr(R, '_move', real_move)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert json.loads((user / R.STATUS).read_text())['strays'] == ['history']
    assert (user / 'history' / 'garden.db').read_bytes() == b'old chats'


def test_what_is_carried_never_lands_on_what_the_copy_holds(tmp_path):
    old = {**OLD, 'models/own.bin': b'the copy has its own models folder'}
    user = _moved(tmp_path, old=old)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) is None
    assert sorted(p.name for p in (user / 'models').iterdir()) == ['own.bin']
    kept = user / R.DIR / f'after-{STAMP}' / 'system' / 'models' / 'big.bin'
    assert kept.read_bytes() == b'a model the copy never held', "what was not carried is still in the kept tree"
    left = json.loads((user / R.STATUS).read_text())['not_carried']
    assert left == [{'from': 'system/models', 'to': 'models', 'why': 'the copy holds its own'}]
    assert any('not carried back: models' in l for l in lines)
    assert (user / 'cache' / 'tts.bin').exists(), "the other one was carried"


def test_what_was_not_carried_is_still_said_when_the_last_step_is_done_by_a_later_start(tmp_path, monkeypatch):
    user = _moved(tmp_path, old={**OLD, 'models/own.bin': b'the copy has its own models folder'})
    real = R._seal
    monkeypatch.setattr(R, '_seal', lambda *a: (_ for _ in ()).throw(OSError('stopped before the last step')))
    assert R.in_the_slot(user, VERSION, lambda m: None) == 1
    monkeypatch.setattr(R, '_seal', real)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    left = json.loads((user / R.STATUS).read_text())['not_carried']
    assert [c['to'] for c in left] == ['models']


@pytest.mark.skipif(sys.platform == 'win32', reason='symlinks')
def test_nothing_is_carried_through_a_link(tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'secret').write_text('not the app\'s')
    user = _moved(tmp_path, carry=[{'from': 'system/link/secret', 'to': 'got'}, {'from': 'system/models', 'to': 'models'}])
    (user / 'system' / 'link').symlink_to(outside)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert not (user / 'got').exists() and (outside / 'secret').exists()
    assert json.loads((user / R.STATUS).read_text())['not_carried'][0]['why'] == 'a link is on the way to it'
    assert (user / 'models' / 'big.bin').exists()


@pytest.mark.skipif(sys.platform == 'win32', reason='symlinks')
def test_a_link_at_the_top_is_moved_as_the_link_it_is(tmp_path):
    big = tmp_path / 'bigdisk'
    big.mkdir()
    (big / 'm.bin').write_bytes(b'on another disk')
    since = {k: v for k, v in SINCE.items() if not k.startswith('system/models')}
    user = _moved(tmp_path, since=since)
    (user / 'system' / 'models').symlink_to(big)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert (user / 'models').is_symlink() and (user / 'models' / 'm.bin').read_bytes() == b'on another disk'
    assert (big / 'm.bin').exists()


def test_names_that_stay_are_not_swapped(tmp_path):
    """The machine's config folder on the managed image, what the manifest names, and a mount point."""
    since = {**SINCE, '.config/sapphire/credentials.json': b'the live keys', 'keepme/x': b'named by the manifest'}
    old = {**OLD, '.config/sapphire/credentials.json': b'OLD keys in the copy', 'keepme/x': b'the copy\'s'}
    user = _moved(tmp_path, old=old, since=since, stays=['keepme'])
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert (user / '.config' / 'sapphire' / 'credentials.json').read_bytes() == b'the live keys'
    assert (user / 'keepme' / 'x').read_bytes() == b'named by the manifest'
    kept = user / R.DIR / f'after-{STAMP}'
    assert not (kept / '.config').exists() and not (kept / 'keepme').exists()
    assert set(json.loads((user / R.STATUS).read_text())['stayed']) >= {'.config', 'keepme', '.rollback', '.layout.json'}


def test_a_mount_point_stays_where_it_is(tmp_path, monkeypatch):
    since = {**SINCE, 'bigdisk/m.bin': b'a volume mounted inside the folder'}
    old = {**OLD, 'bigdisk/old.bin': b'the copy has that name too'}
    user = _moved(tmp_path, old=old, since=since)
    real = os.path.ismount
    monkeypatch.setattr(os.path, 'ismount', lambda p: Path(p).name == 'bigdisk' or real(p))
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert sorted(p.name for p in (user / 'bigdisk').iterdir()) == ['m.bin']
    assert not (user / R.DIR / f'strays-{STAMP}').exists()


def test_what_the_copy_holds_under_a_name_that_stays_is_said_not_dropped_in_silence(tmp_path, monkeypatch):
    since = {**SINCE, 'bigdisk/m.bin': b'a volume mounted inside the folder'}
    old = {**OLD, 'bigdisk/old.bin': b'the copy has that name too', '.layout.json': b'{"layout": 2}',
           '.swap-journal.json': b'{"an old": "one"}', '.rollback/x': b'x', '.instance.lock': b''}
    user = _moved(tmp_path, old=old, since=since, carry=[{'from': 'system/models', 'to': 'bigdisk'}])
    real = os.path.ismount
    monkeypatch.setattr(os.path, 'ismount', lambda p: Path(p).name == 'bigdisk' or real(p))
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) is None, lines
    status = json.loads((user / R.STATUS).read_text())
    assert status['not_brought'] == ['bigdisk'], "the way back's own names are not news; the person's folder is"
    assert sum('bigdisk in the copy is NOT put back' in l for l in lines) == 1
    assert status['not_carried'][0]['why'] == 'a volume is mounted at its old place'
    assert json.loads((user / layout.MARKER).read_text())['person_id'] == 'abc', "the copy's own marker was laid over the live one"
    assert not (user / R.JOURNAL).exists() and not (user / R.DIR / 'x').exists()


@pytest.mark.skipif(sys.platform == 'win32' or os.geteuid() == 0, reason='permissions')
@pytest.mark.parametrize('where', ['live', 'copy'])
def test_a_folder_that_could_not_be_moved_is_found_before_anything_moves(tmp_path, where):
    user = _moved(tmp_path)
    if where == 'live':
        locked = user / 'people'
    else:                                               # the copy holds a folder that unpacks read-only
        arc = user / R.DIR / f'before-{STAMP}.tar.gz'
        with tarfile.open(arc, 'w:gz') as t:
            d = tarfile.TarInfo('user/sealed')
            d.type, d.mode = tarfile.DIRTYPE, 0o555
            t.addfile(d)
            for rel, data in OLD.items():
                info = tarfile.TarInfo(f'user/{rel}')
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        _manifest(user, sha256=hashlib.sha256(arc.read_bytes()).hexdigest())
        locked = None
    try:
        if locked:
            locked.chmod(0o555)
        lines, log = _said()
        assert R.in_the_slot(user, VERSION, log) == 44
        assert 'may not write in' in '\n'.join(lines) and ('the copy' if where == 'copy' else 'the data folder') in '\n'.join(lines)
        assert not (user / R.JOURNAL).exists() and (user / 'people' / 'one' / 'history' / 'made-since.db').exists()
        assert not (user / R.DIR / 'unpack').exists() and not (user / R.DIR / f'after-{STAMP}').exists()
    finally:
        if locked:
            locked.chmod(0o755)


# ── nothing is done through a link ──

@pytest.mark.skipif(sys.platform == 'win32', reason='symlinks')
def test_a_link_where_the_way_back_keeps_its_files_is_not_gone_through(tmp_path):
    """Whatever can write in the data folder can plant one. Removing "what an earlier try unpacked" through it
    deleted a folder somewhere else on the disk."""
    user = _moved(tmp_path)
    outside = tmp_path / 'elsewhere'
    shutil.move(str(user / R.DIR), str(outside))
    _write(outside / 'unpack', {'precious.txt': b'not the app\'s to delete'})
    (user / R.DIR).symlink_to(outside)
    for at in (time.time(), 0):                         # a good go-ahead, and one that is refused
        (outside / R.GO_AHEAD).write_text(json.dumps({'format': 1, 'stamp': STAMP, 'by': 'x', 'at': at}))
        lines, log = _said()
        assert R.in_the_slot(user, VERSION, log) == 44
        assert 'is a link or is not a folder' in lines[-1]
        assert (outside / 'unpack' / 'precious.txt').exists() and (outside / R.GO_AHEAD).exists()
        assert (user / 'people' / 'one' / 'history' / 'made-since.db').exists()
        assert sorted(p.name for p in outside.iterdir()) == sorted(
            ['unpack', R.GO_AHEAD, f'before-{STAMP}.tar.gz', f'manifest-{STAMP}.json'])


@pytest.mark.skipif(sys.platform == 'win32', reason='symlinks')
@pytest.mark.parametrize('name', [f'after-{STAMP}', f'strays-{STAMP}', 'unpack'])
def test_the_persons_files_are_never_set_aside_through_a_link(tmp_path, name):
    user = _moved(tmp_path)
    outside = tmp_path / 'elsewhere'
    outside.mkdir()
    (user / R.DIR / name).symlink_to(outside)
    before = _tree(user)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 44
    assert f'{R.DIR}/{name} in the data folder is a link' in '\n'.join(lines)
    assert list(outside.iterdir()) == [], "something went through the link"
    after = _tree(user)
    after.pop('.status.json')
    before.pop(f'{R.DIR}/{R.GO_AHEAD}')
    if name == 'unpack':                                # what an earlier try left is cleared away: here, the link itself
        before.pop(f'{R.DIR}/unpack/')
        assert not (user / R.DIR / name).is_symlink() and outside.is_dir()
    assert after == before


@pytest.mark.skipif(sys.platform == 'win32', reason='symlinks')
def test_a_link_planted_half_way_stops_it_there(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    real = R._in
    monkeypatch.setattr(R, '_in', lambda *a: (_ for _ in ()).throw(OSError('stopped here')))
    assert R.in_the_slot(user, VERSION, lambda m: None) == 1
    monkeypatch.setattr(R, '_in', real)
    outside = tmp_path / 'elsewhere'
    outside.mkdir()
    (user / R.DIR / f'strays-{STAMP}').symlink_to(outside)
    (user / 'settings.json').write_bytes(b'a stray that would be set aside')
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 44 and 'is a link' in lines[-1]
    assert list(outside.iterdir()) == [] and (user / R.JOURNAL).exists()


# ── nothing unexpected loops the start ──

def test_an_error_nobody_foresaw_before_anything_moved_is_a_refusal(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    before = _tree(user)
    monkeypatch.setattr(R, 'check', lambda *a, **k: (_ for _ in ()).throw(KeyError('odd')))
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 44
    assert 'did not expect (KeyError' in lines[-1] and 'Nothing was changed' in lines[-1]
    assert not (user / R.DIR / R.GO_AHEAD).exists(), "it would fail the same way at every start for an hour"
    after = _tree(user)
    after.pop('.status.json')
    before.pop(f'{R.DIR}/{R.GO_AHEAD}')
    assert after == before


def test_an_error_nobody_foresaw_half_way_stops_without_a_loop_and_says_nothing_is_lost(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    real = R._carry
    monkeypatch.setattr(R, '_carry', lambda *a: (_ for _ in ()).throw(TypeError('odd')))
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 44, "exit 1 is tried again, for ever in a container"
    assert 'TypeError' in lines[-1] and 'Nothing is lost' in lines[-1] and 'Nothing was changed' not in lines[-1]
    assert (user / R.JOURNAL).exists() and 'TypeError' in R.last_refusal(user)
    monkeypatch.setattr(R, '_carry', real)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None


def test_a_marker_that_cannot_be_read_at_the_last_step_is_tried_again_not_written_bare(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    real = R._json

    def hiccup(path):
        if Path(path).name == layout.MARKER and (user / R.DIR / R.HOLD).exists():
            raise PermissionError(13, 'locked by a scanner')
        return real(path)
    monkeypatch.setattr(R, '_json', hiccup)
    assert R.in_the_slot(user, VERSION, lambda m: None) == 1
    assert json.loads((user / layout.MARKER).read_text())['layout'] == 3
    monkeypatch.setattr(R, '_json', real)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    mark = json.loads((user / layout.MARKER).read_text())
    assert mark['layout'] == 2 and mark['person_id'] == 'abc' and mark['move'] == STAMP
    assert mark['went_back']['layout'] == 3 and mark['went_back']['last_opened'] == '3.0.0'


def test_half_a_copy_of_our_own_file_left_by_a_kill_is_removed_not_filed_as_the_persons(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    real = R._in
    monkeypatch.setattr(R, '_in', lambda *a: (_ for _ in ()).throw(OSError('stopped here')))
    assert R.in_the_slot(user, VERSION, lambda m: None) == 1
    monkeypatch.setattr(R, '_in', real)
    (user / f'{R.JOURNAL}.tmp.4242.abcdef').write_text('{"half')
    (user / 'settings.json.tmp.4242.abcdef').write_text('not ours: kept')
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert not (user / f'{R.JOURNAL}.tmp.4242.abcdef').exists()
    strays = user / R.DIR / f'strays-{STAMP}'
    assert [p.name for p in strays.iterdir()] == ['settings.json.tmp.4242.abcdef']


def test_a_console_that_cannot_show_a_name_does_not_end_the_start(monkeypatch):
    out = io.BytesIO()
    monkeypatch.setattr(sys, 'stderr', io.TextIOWrapper(out, encoding='cp1252', errors='strict'))
    R.to_console('could not move \u0444\u0430\u0439\u043b.db')
    sys.stderr.flush()
    assert b'could not move' in out.getvalue() and b'\\u0444' in out.getvalue()


def test_the_copy_is_flushed_file_by_file_where_there_is_no_sync(tmp_path, monkeypatch):
    _write(tmp_path / 'c', {'a/b.bin': b'x', 'ro.bin': b'y'})
    (tmp_path / 'c' / 'ro.bin').chmod(0o444)
    monkeypatch.delattr(os, 'sync', raising=False)
    seen = []
    real = os.fsync
    monkeypatch.setattr(os, 'fsync', lambda fd: (seen.append(fd), real(fd))[1])
    R._to_disk(tmp_path / 'c')
    assert len(seen) >= 1


# ── killed, at every step ──

DRIVER = r'''
import os, signal, sys
sys.path.insert(0, sys.argv[1])
from core import rollback as R
n, when, count = int(sys.argv[3]), sys.argv[4], [0]
def wrap(f):
    def g(*a, **k):
        count[0] += 1
        if count[0] == n and when == 'before':
            os.kill(os.getpid(), signal.SIGKILL)
        r = f(*a, **k)
        if count[0] == n and when == 'after':
            os.kill(os.getpid(), signal.SIGKILL)
        return r
    return g
R._move, R._put, R._gone = wrap(R._move), wrap(R._put), wrap(R._gone)
code = R.in_the_slot(sys.argv[2], '2.18.0', log=lambda m: None)
print('END', count[0], code)
'''


def _drive(user, n=0, when='never'):
    env = {k: v for k, v in os.environ.items() if k != 'SAPPHIRE_TEST_BASE'}
    return subprocess.run([sys.executable, '-c', DRIVER, str(ROOT), str(user), str(n), when],
                          capture_output=True, text=True, timeout=60, env=env)


@pytest.mark.skipif(sys.platform == 'win32', reason='kill -9')
def test_a_kill_at_any_step_is_finished_at_the_next_start_to_the_same_end(tmp_path):
    template = _moved(tmp_path / 'template')
    shutil.copytree(template, tmp_path / 'ref' / 'user', symlinks=True)
    r = _drive(tmp_path / 'ref' / 'user')
    assert r.returncode == 0 and r.stdout.split()[0] == 'END' and r.stdout.split()[2] == 'None', r.stdout + r.stderr
    steps = int(r.stdout.split()[1])
    assert steps >= 20, "the swap has fewer steps than it should: is every change still going through _move, _put, _gone?"
    want = _tree(tmp_path / 'ref' / 'user')
    assert want['settings.json'] == OLD['settings.json']
    for n in range(1, steps + 1):
        for when in ('before', 'after'):
            user = tmp_path / f'{n}-{when}' / 'user'
            shutil.copytree(template, user, symlinks=True)
            r = _drive(user, n, when)
            assert r.returncode == -signal.SIGKILL, f"step {n} {when}: it was not killed ({r.stdout}{r.stderr})"
            # whatever the kill left, every file of both trees is still somewhere
            have = {p.read_bytes() for p in user.rglob('*') if p.is_file()}
            for rel, data in SINCE.items():
                assert data in have, f"step {n} {when}: {rel} of the newer tree is gone"
            again = _drive(user)
            assert again.returncode == 0 and again.stdout.split()[2] == 'None', f"step {n} {when}: {again.stdout}{again.stderr}"
            got = _tree(user)
            assert got == want, f"step {n} {when}: a different end: {sorted(set(got) ^ set(want))[:6]}"
            shutil.rmtree(user.parent)


def test_a_stop_half_way_is_an_ordinary_failed_start_and_goes_on_at_the_next(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    real, calls = R._move, []

    def held(src, dst):
        calls.append(1)
        if len(calls) == 3:
            raise PermissionError(13, 'The process cannot access the file because it is being used by another process')
        return real(src, dst)
    monkeypatch.setattr(R, '_move', held)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 1, "a file held open is tried again, like any failed start"
    assert 'stopped half way' in lines[-1] and 'Nothing is lost' in lines[-1]
    assert R.half_done(user) and (user / R.JOURNAL).exists()
    monkeypatch.setattr(R, '_move', real)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert (user / 'settings.json').read_bytes() == OLD['settings.json'] and not R.half_done(user)
    assert (user / R.DIR / f'after-{STAMP}' / 'settings.json').read_bytes() == SINCE['settings.json']


def test_half_done_goes_on_without_a_go_ahead_and_after_the_hour(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    real = R._in
    monkeypatch.setattr(R, '_in', lambda *a: (_ for _ in ()).throw(OSError('stopped here')))
    assert R.in_the_slot(user, VERSION, lambda m: None) == 1
    # the phase is on the disk BEFORE its work begins: a start that goes on never takes a restored entry for
    # one still to be set aside
    assert json.loads((user / R.JOURNAL).read_text())['phase'] == 'in'
    monkeypatch.setattr(R, '_in', real)
    (user / R.DIR / R.GO_AHEAD).unlink()                # it ran out, or was taken back by hand: too late
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    assert (user / 'history' / 'garden.db').read_bytes() == b'old chats'


def test_restored_data_that_vanished_half_way_stops_it_in_words(tmp_path, monkeypatch):
    user = _moved(tmp_path)
    real = R._in

    def vanish(u, j, log):
        shutil.rmtree(u / R.DIR / 'unpack' / 'user' / 'history')
        return real(u, j, log)
    monkeypatch.setattr(R, '_in', vanish)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 44
    assert 'history is neither in the unpacked copy nor in the data folder' in lines[-1]
    assert (user / R.JOURNAL).exists() and 'neither' in R.last_refusal(user)
    assert (user / R.DIR / f'after-{STAMP}' / 'people' / 'one' / 'history' / 'made-since.db').exists()


_J = {'format': 1, 'what': 'rollback', 'phase': 'out', 'stamp': STAMP, 'out': ['settings.json'], 'in': [], 'carry': [],
      'stayed': [], 'strays': [], 'not_carried': []}


@pytest.mark.parametrize('journal', [json.dumps({**_J, 'format': 2}), '{"torn', json.dumps({**_J, 'phase': 'sideways'}),
                                     json.dumps({**_J, 'out': ['../x']}), json.dumps({**_J, 'in': ['a/b']}),
                                     json.dumps({**_J, 'carry': [['../../x', 'y']]}), json.dumps({**_J, 'stamp': '../x'}),
                                     json.dumps({**_J, 'stayed': [7]}), '[1, 2]',
                                     json.dumps({**_J, 'out': ['.rollback']}), json.dumps({**_J, 'in': ['.config']}),
                                     json.dumps({**_J, 'out': ['.Layout.json' if sys.platform == 'win32' else '.layout.json']})])
def test_a_journal_this_version_did_not_write_is_not_acted_on(tmp_path, journal):
    user = _moved(tmp_path)
    (user / R.JOURNAL).write_text(journal)
    before = _tree(user)
    lines, log = _said()
    assert R.in_the_slot(user, VERSION, log) == 44
    after = _tree(user)
    after.pop('.status.json')
    assert after == before, "it acted on a journal it cannot trust"
    assert (user / R.DIR / R.GO_AHEAD).exists(), "only a refusal BEFORE the swap withdraws the go-ahead"


# ── the words, the runner, the slot ──

def test_the_refusal_names_the_tool_that_exists():
    words = layout.refusal(3)
    assert '\n    python tools/rollback.py\n' in words and 'docker compose run --rm sapphire python tools/rollback.py' in words
    assert (ROOT / 'tools' / 'rollback.py').is_file()
    assert (ROOT / 'tools' / 'rollback.bat').is_file()
    assert 'Settings > Backup' not in words, "there is no such button in this version"


def test_only_the_standard_library_before_the_folder_is_opened():
    for rel, own in (('core/rollback.py', {'core'}), ('tools/rollback.py', {'core'})):
        src = (ROOT / rel).read_text(encoding='utf-8')
        names = {l.split()[1].split('.')[0] for l in src.splitlines() if l.lstrip().startswith(('import ', 'from '))}
        assert names <= {'argparse', 'hashlib', 'json', 'math', 'os', 're', 'shutil', 'subprocess', 'sys', 'tarfile',
                         'time', 'pathlib'} | own, (rel, names)
    src = (ROOT / 'core' / 'rollback.py').read_text(encoding='utf-8')
    core = {l.strip() for l in src.splitlines() if l.lstrip().startswith('from core')}
    assert core == {'from core import layout', 'from core.fs_utils import rmtree_robust, sync_dir, write_whole',
                    'from core.versions import is_newer, parse_version', 'from core import restore',
                    'from core.setup import get_config_dir'}, core


def _stand_in(tmp_path, **env_more):
    app = tmp_path / 'app'
    (app / 'core').mkdir(parents=True)
    (app / 'tools').mkdir()
    for name in ('sapphire.py', 'main.py'):
        (app / name).write_bytes((ROOT / name).read_bytes())
    (app / 'VERSION').write_text(VERSION)
    (app / 'tools' / 'rollback.py').write_bytes((ROOT / 'tools' / 'rollback.py').read_bytes())
    for name in ('layout.py', 'paths.py', 'single_instance.py', 'setup.py', 'datastamp.py', 'versions.py',
                 'refusal_page.py', 'rollback.py', 'fs_utils.py', 'restore.py'):
        (app / 'core' / name).write_bytes((ROOT / 'core' / name).read_bytes())
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'HOME': str(tmp_path),
           'XDG_CONFIG_HOME': str(tmp_path / 'cfg'), 'APPDATA': str(tmp_path / 'cfg'), 'LOCALAPPDATA': str(tmp_path / 'cfg')}
    for name in ('SAPPHIRE_TEST_BASE', 'SAPPHIRE_DOCKER', 'SAPPHIRE_MANAGED', 'SAPPHIRE_INSTANCE_LOCK', 'WEB_UI_SSL_ADHOC'):
        env.pop(name, None)
    env.update(env_more)
    return app, env


def test_the_real_entry_file_takes_the_folder_back_and_goes_on_starting(tmp_path):
    """The stand-in tree ends at the first import after the slot: that it got there is the point."""
    app, env = _stand_in(tmp_path)
    _moved(app)
    r = subprocess.run([sys.executable, 'main.py', '--once'], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    said = r.stdout + r.stderr
    assert "the runner's own steps" in said and 'apply raised' not in said
    assert 'A go-ahead is there' in said and 'back as it was' in said, said[-800:]
    assert 'core.sapphire_logging' in said, "it did not go on starting after the folder was taken back"
    assert (app / 'user' / 'settings.json').read_bytes() == OLD['settings.json']
    assert layout.moved_to(app / 'user') == 0
    assert sorted(p.name for p in (app / 'user').iterdir()) == sorted(
        ['.layout.json', '.rollback', '.stamp.json', '.status.json', 'cache', 'history', 'models', 'person-id.json',
         'plugins', 'settings.json']), "something made a folder before the swap was over"


def test_a_going_back_that_is_stuck_stops_the_start_even_when_the_marker_says_this_version(tmp_path):
    """The marker is this version's again a moment before the journal goes. A journal that cannot be gone on
    with must still stop the start: the layout check after it would let it through."""
    app, env = _stand_in(tmp_path, SAPPHIRE_INSTANCE_LOCK='v2:1')
    user = app / 'user'
    _write(user, OLD)
    (user / R.JOURNAL).write_text('{"torn')
    r = subprocess.run([sys.executable, 'sapphire.py'], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 44 and 'cannot be read' in r.stderr, r.stderr[-400:]
    assert 'core.sapphire_logging' not in r.stderr, "it went on starting"
    assert sorted(p.name for p in user.iterdir()) == sorted([*{k.split('/')[0] for k in OLD}, R.JOURNAL, R.STATUS])


def test_a_move_cut_short_is_not_opened_though_the_marker_still_says_this_layout(tmp_path):
    """The newer version turns the layout marker LAST. Killed mid-move, it leaves this version's layout
    number and its own journal: opened then, the folder is half in each layout."""
    app, env = _stand_in(tmp_path)
    user = app / 'user'
    _write(user, {**OLD, 'system/plugins/x/state.json': b'{}'})
    (user / layout.MARKER).write_text('{"layout": 2, "person_id": "abc"}')
    (user / layout.MOVE_JOURNAL).write_text('{"entries": []}')
    assert layout.moved_to(user) == layout.HALF and layout.stop_code(layout.HALF) == 44
    before = _tree(user)
    r = subprocess.run([sys.executable, 'main.py'], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    said = r.stdout + r.stderr
    assert r.returncode == 44 and 'did not finish' in said and "the runner's own steps" in said, said[-600:]
    assert _tree(user) == before
    # asked to go back from it: the tool says the same, and a go-ahead already there is not acted on
    with pytest.raises(R.Refused, match='is not finished'):
        R.check(user, VERSION, log=lambda m: None)
    (user / R.DIR).mkdir()
    R.give(user, STAMP, 'a test')
    assert R.in_the_slot(user, VERSION, lambda m: pytest.fail(m)) is None and _tree(user).keys() >= before.keys()
    (user / layout.MOVE_JOURNAL).unlink()
    assert layout.moved_to(user) == 0


def test_a_start_without_the_runner_does_not_make_an_empty_folder_under_a_restore_half_done(tmp_path):
    app, env = _stand_in(tmp_path, SAPPHIRE_INSTANCE_LOCK='v2:1')
    _write(app / 'user.old', OLD)                       # the live folder, set aside by a restore that was killed
    (app / 'user_restore').mkdir()
    (app / 'user_restore' / 'swap.json').write_text('{"ts": "t"}')
    r = subprocess.run([sys.executable, 'sapphire.py'], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and 'set aside as user.old' in r.stderr, r.stderr[-400:]
    assert not (app / 'user').exists(), "an empty data folder was made where the real one belongs"
    assert 'core.sapphire_logging' not in r.stderr


@pytest.mark.skipif(sys.platform == 'win32', reason='exec keeps the process only on POSIX')
def test_the_runner_replaces_itself_when_the_code_on_disk_is_a_newer_version(tmp_path):
    """A runner is the code it was started with, for as long as the service lives. After an update it
    applied the NEXT update, and judged the data folder, by the old version's rules."""
    app, env = _stand_in(tmp_path)
    (app / 'user').mkdir()
    (app / 'sapphire.py').write_text(
        'import os, sys\n'
        'print("CHILD under runner", os.environ.get("SAPPHIRE_RUNNER_VERSION"), "pid", os.getppid(), flush=True)\n'
        'if not os.path.exists("updated"):\n'
        '    open("updated", "w").close()\n'
        '    open("VERSION", "w").write("2.18.1")\n'      # what the runner's own update step does, in effect
        '    sys.exit(42)\n'
        'sys.exit(0)\n')
    r = subprocess.run([sys.executable, 'main.py'], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    said = r.stdout + r.stderr
    assert r.returncode == 0, said[-600:]
    kids = [l.split() for l in said.splitlines() if l.startswith('CHILD')]
    assert [k[3] for k in kids] == ['2.18.0', '2.18.1'], said[-600:]
    assert kids[0][5] == kids[1][5], "the runner became another process: a service manager would have lost it"
    assert said.count('Sapphire Runner starting') == 2 and 'starting the runner again on the new code' in said


def test_a_stop_during_the_runners_own_steps_begins_nothing_more(monkeypatch):
    """Ctrl+C during pip used to be followed by the restore and a GPU install (up to 45 minutes) before the stop."""
    sys.path.insert(0, str(ROOT))
    import main as runner
    from core import updater, restore, gpu_install
    monkeypatch.setattr(updater, 'apply_pending_update', lambda: setattr(runner, '_runner_stopping', True))
    monkeypatch.setattr(restore, 'apply_pending_restore', lambda **k: pytest.fail('the restore step was begun after a stop'))
    monkeypatch.setattr(gpu_install, 'apply_pending', lambda **k: pytest.fail('the GPU step was begun after a stop'))
    monkeypatch.setattr(runner, '_runner_stopping', False)
    try:
        assert runner._prestart() is None
    finally:
        runner._runner_stopping = False
    src = (ROOT / 'main.py').read_text()
    loop = src[src.index('    while True:'):]
    assert '_runner_stopping = False' not in loop, "a stop that arrives between two starts is lost to that reset"


def test_the_runners_own_downloads_go_through_the_proxy_the_app_uses():
    """Only the app applied the proxy setting. With "SOCKS for everything" on, the runner's git fetch, pip
    and the GPU wheels went out from the person's own address."""
    src = (ROOT / 'main.py').read_text()
    pre = src[src.index('def _prestart():'):src.index('def run_sapphire():')]
    assert pre.index('apply_proxy_env()') < pre.index('apply_pending_update()') < pre.index('apply_pending_gpu_install')


def test_the_runner_keeps_its_hands_off_a_folder_that_is_half_way_back(tmp_path):
    """The layout marker is this version's again a moment before the journal goes: the runner's own steps
    (a restore would swap the whole folder) must still wait."""
    app, env = _stand_in(tmp_path)
    user = _moved(app)
    assert R.in_the_slot(user, VERSION, lambda m: None) is None
    (user / R.JOURNAL).write_text(json.dumps({'format': 1, 'what': 'rollback', 'stamp': STAMP, 'phase': 'seal', 'out': [],
                                              'in': [], 'carry': [], 'stayed': [], 'strays': [], 'not_carried': []}))
    assert layout.moved_to(user) == 0
    r = subprocess.run([sys.executable, 'main.py', '--once'], cwd=app, env=env, capture_output=True, text=True, timeout=60)
    said = r.stdout + r.stderr
    assert "the runner's own steps" in said and 'apply raised' not in said, said[-600:]
    assert 'going on with it' in said and not (user / R.JOURNAL).exists()


def _free_port():
    import socket
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.mark.skipif(sys.platform == 'win32', reason='signals')
def test_a_refused_go_ahead_ends_the_start_and_the_page_says_what_it_said(tmp_path):
    import urllib.error
    import urllib.request
    port = _free_port()
    app, env = _stand_in(tmp_path, SAPPHIRE_DOCKER='true', WEB_UI_PORT=str(port), WEB_UI_HOST='127.0.0.1')
    user = _moved(app)
    _break_hash(user)
    proc = subprocess.Popen([sys.executable, 'main.py'], cwd=app, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        code = body = None
        for _ in range(150):
            if proc.poll() is not None:
                break
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=5)
            except urllib.error.HTTPError as e:
                code, body = e.code, e.read().decode()
                break
            except OSError:
                time.sleep(0.1)
        assert proc.poll() is None and code == 503, (proc.poll(), code, body)
        reason = json.loads(body)['reason']
        assert 'moved to a newer layout' in reason and 'The last attempt to go back' in reason and 'checksum differs' in reason
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(15) == 0
        assert layout.moved_to(user) == 3 and not (user / R.DIR / R.GO_AHEAD).exists()
    finally:
        if proc.poll() is None:
            proc.kill()


# ── the tool ──

def _tool(app, env, *args, typed=None):
    return subprocess.run([sys.executable, 'tools/rollback.py', *args], cwd=app, env=env, capture_output=True, text=True,
                          timeout=60, input=typed)


def test_the_tool_checks_then_asks_then_gives_the_go_ahead(tmp_path):
    app, env = _stand_in(tmp_path)
    user = _moved(app, go=False)
    before = _tree(user)
    r = _tool(app, env, typed='no thanks\n')
    assert r.returncode == 1 and 'Nothing was changed' in r.stdout and _tree(user) == before
    assert 'do not come back' in r.stdout and f'after-{STAMP}' in r.stdout and 'on hold' in r.stdout
    r = _tool(app, env, typed='')                       # no terminal at all: that is not a yes
    assert r.returncode == 1 and _tree(user) == before
    r = _tool(app, env, typed='go back\n')
    assert r.returncode == 0 and 'Start Sapphire now' in r.stdout, r.stdout + r.stderr
    ga = R.go_ahead(user)
    assert ga['stamp'] == STAMP and ga['by'] == 'tools/rollback.py'
    after = _tree(user)
    after.pop(f'{R.DIR}/{R.GO_AHEAD}')
    assert after == before, "the tool changed more than the go-ahead"


@pytest.mark.skipif(sys.platform == 'win32', reason='signals')
def test_a_go_ahead_is_given_only_with_sapphire_stopped(tmp_path):
    """The go-ahead makes the next start swap the whole data folder. Her own shell tool runs inside a
    running Sapphire and could run this tool with --yes: the go-ahead read exactly like the person's.
    Whatever runs inside a running Sapphire can never hold the instance lock: its runner does."""
    app, env = _stand_in(tmp_path)
    user = _moved(app, go=False)
    before = _tree(user)
    holder = subprocess.Popen([sys.executable, '-c',
                               'import sys, time\nsys.path.insert(0, ".")\n'
                               'from core.single_instance import InstanceLock\n'
                               'from pathlib import Path\n'
                               'l = InstanceLock(Path("."))\nassert l.acquire()\nprint("held", flush=True)\ntime.sleep(60)\n'],
                              cwd=app, env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == 'held'
        r = _tool(app, env, '--yes')
        assert r.returncode == 1 and 'Stop it first' in r.stdout, r.stdout + r.stderr
        assert _tree(user) == before and R.go_ahead(user) is None
        assert _tool(app, env, '--status').returncode == 0, "saying what is there needs no lock"
    finally:
        holder.kill()
        holder.wait()
    r = _tool(app, env, '--yes')
    assert r.returncode == 0 and R.go_ahead(user)['stamp'] == STAMP


def test_the_runners_own_lines_never_end_what_they_were_about(monkeypatch):
    """A file name the console cannot show (a cp1252 pipe under the launcher) raised inside the restore's
    keep step, which was then re-run, and raised again, at every start."""
    sys.path.insert(0, str(ROOT))
    import main as runner
    out = io.BytesIO()
    monkeypatch.setattr(sys, 'stdout', io.TextIOWrapper(out, encoding='cp1252', errors='strict'))
    runner.log("could not keep 'notes/\u0444\u0430\u0439\u043b.txt' in place")
    sys.stdout.flush()
    assert b'could not keep' in out.getvalue() and b'\\u0444' in out.getvalue()


def test_the_tool_refuses_a_bad_copy_and_gives_no_go_ahead(tmp_path):
    app, env = _stand_in(tmp_path)
    user = _moved(app, go=False)
    _break_hash(user)
    before = _tree(user)
    r = _tool(app, env, '--yes')
    assert r.returncode == 1 and 'checksum differs' in r.stdout and _tree(user) == before


def test_the_tool_says_what_is_there_and_changes_nothing(tmp_path):
    app, env = _stand_in(tmp_path)
    user = _moved(app)
    before = _tree(user)
    r = _tool(app, env, '--status')
    assert r.returncode == 0 and _tree(user) == before
    for words in ('moved to layout 3', f'a copy to go back to: {STAMP}', 'data from Sapphire 2.18.0', 'go-ahead: given',
                  'updates: not on hold'):
        assert words in r.stdout, (words, r.stdout)
    plain = tmp_path / 'plain'
    app2, env2 = _stand_in(plain)
    (app2 / 'user').mkdir()
    r = _tool(app2, env2)
    assert r.returncode == 1 and 'nothing to go back from' in r.stdout
    assert list((app2 / 'user').iterdir()) == []


def test_the_tool_takes_a_go_ahead_back_until_the_swap_has_begun(tmp_path):
    app, env = _stand_in(tmp_path)
    user = _moved(app)
    r = _tool(app, env, '--abort')
    assert r.returncode == 0 and 'taken back' in r.stdout and R.go_ahead(user) is None
    assert R.in_the_slot(user, VERSION, lambda m: pytest.fail(m)) is None and layout.moved_to(user) == 3
    R.give(user, STAMP, 'a test')
    (user / R.JOURNAL).write_text('{"format": 1}')
    r = _tool(app, env, '--abort')
    assert r.returncode == 1 and 'never undone' in r.stdout and (user / R.DIR / R.GO_AHEAD).exists()
    r = _tool(app, env, '--yes')
    assert r.returncode == 1 and 'Start Sapphire to finish it' in r.stdout


def _load_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location('rollback_tool', ROOT / 'tools' / 'rollback.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Git:
    """git, stood in: answers by the first words of the command."""
    def __init__(self, **answers):
        self.answers, self.ran = answers, []

    def __call__(self, *args, timeout=120):
        self.ran.append(args)
        for key, val in self.answers.items():
            if ' '.join(args).startswith(key):
                return val
        return (0, '', '')


def _switch(tmp_path, monkeypatch, git, commit='b' * 40, expect='2.18.0'):
    tool = _load_tool()
    (tmp_path / '.git').mkdir(exist_ok=True)
    monkeypatch.setattr(tool, 'ROOT', tmp_path)
    monkeypatch.setattr(tool, '_git', git)
    monkeypatch.setattr(tool.shutil, 'which', lambda name: '/usr/bin/git')
    tool.switch_code(commit, expect)
    return git.ran


GOOD = {'rev-parse HEAD': (0, 'c' * 40, ''), 'status': (0, '', ''), 'symbolic-ref': (0, 'main', ''),
        'rev-parse b': (0, 'b' * 40, ''), 'show': (0, '2.18.0\n', '')}


def test_the_code_is_switched_to_one_exact_commit_of_its_own_history(tmp_path, monkeypatch):
    ran = _switch(tmp_path, monkeypatch, _Git(**GOOD))
    assert ran[-1] == ('reset', '--hard', 'b' * 40)
    assert not any(a[0] in ('pull', 'checkout', 'clean', 'pip') for a in ran)


@pytest.mark.parametrize('answers, words', [
    ({'status': (0, ' M core/x.py\n M main.py', '')}, '2 of Sapphire\'s own files were changed by hand'),
    ({'symbolic-ref': (1, '', '')}, 'not on a branch'),
    ({'cat-file': (1, '', '')}, 'not in this folder\'s history'),
    ({'merge-base': (1, '', '')}, 'not on this install\'s own line of history'),
    ({'show': (0, '3.0.0\n', '')}, 'is Sapphire 3.0.0, not 2.18.0'),
    ({'rev-parse HEAD': (128, '', 'not a git repository')}, 'git could not read this folder'),
])
def test_the_code_is_not_switched_when(tmp_path, monkeypatch, answers, words):
    git = _Git(**{**GOOD, **answers})
    with pytest.raises(R.Refused, match=words):
        _switch(tmp_path, monkeypatch, git)
    assert not any(a[0] == 'reset' for a in git.ran)


def test_a_note_in_the_data_folder_cannot_send_the_code_backwards(tmp_path, monkeypatch):
    """--abort puts the NEWER code back from a note in the go-ahead. The note is a file anything in the data
    folder can write: it is believed only forward, to a named newer version, and asked."""
    git = _Git(**{**GOOD, 'merge-base --is-ancestor HEAD': (1, '', '')})     # the commit is BEHIND what is here
    with pytest.raises(R.Refused, match='not ahead of the code'):
        tool = _load_tool()
        (tmp_path / '.git').mkdir(exist_ok=True)
        monkeypatch.setattr(tool, 'ROOT', tmp_path)
        monkeypatch.setattr(tool, '_git', git)
        monkeypatch.setattr(tool.shutil, 'which', lambda name: '/usr/bin/git')
        tool.switch_code('b' * 40, '2.18.0', forward_only=True)
    assert not any(a[0] == 'reset' for a in git.ran)


@pytest.mark.parametrize('code_was, typed, words', [
    ({'commit': 'b' * 40}, None, 'did not name a newer version'),
    ({'commit': 'b' * 40, 'version': '2.0.0'}, None, 'did not name a newer version'),
    ({'commit': 'b' * 40, 'version': '9.0.0'}, 'no\n', 'The code was left as it is'),
    ({'commit': 'b' * 40, 'version': '9.0.0'}, 'yes\n', 'the code is still Sapphire 2.18.0'),
])
def test_abort_asks_before_it_touches_the_code_and_says_what_is_so_after(tmp_path, code_was, typed, words):
    app, env = _stand_in(tmp_path)
    user = _moved(app)
    ga = json.loads((user / R.DIR / R.GO_AHEAD).read_text())
    (user / R.DIR / R.GO_AHEAD).write_text(json.dumps({**ga, 'code_was': code_was}))
    r = _tool(app, env, '--abort', typed=typed)
    assert r.returncode == 1 and 'The go-ahead was taken back' in r.stdout and words in r.stdout, r.stdout + r.stderr
    assert 'Nothing was changed' not in r.stdout, "the go-ahead IS gone"
    assert not (user / R.DIR / R.GO_AHEAD).exists()


def test_a_file_git_does_not_know_is_not_written_over_by_the_switch(tmp_path, monkeypatch):
    git = _Git(**{**GOOD, 'ls-files': (0, 'notes.txt\ncore/mine.py', ''), 'ls-tree': (0, 'main.py\ncore/mine.py', '')})
    with pytest.raises(R.Refused, match='would be written over \\(core/mine.py\\)'):
        _switch(tmp_path, monkeypatch, git)
    assert not any(a[0] == 'reset' for a in git.ran)


def test_no_git_is_said_with_what_to_do_in_a_container(tmp_path, monkeypatch):
    tool = _load_tool()
    monkeypatch.setattr(tool, 'ROOT', tmp_path)
    with pytest.raises(R.Refused, match="image's tag"):
        tool.switch_code('b' * 40)
    with pytest.raises(R.Refused, match='not a commit'):
        tool.switch_code('main; rm -rf /')


def test_code_alone_is_not_switched_under_a_folder_that_is_moved(tmp_path):
    app, env = _stand_in(tmp_path)
    _moved(app, go=False)
    r = _tool(app, env, '--code-only')
    assert r.returncode == 1 and 'Go back whole' in r.stdout


def test_a_code_only_go_back_holds_updates_too(tmp_path, monkeypatch):
    """`--code-only` switched the code and set no hold: the version just left was offered again at the next
    start (checklist U12). A whole go-back has always set one."""
    tool = _load_tool()
    user = tmp_path / 'user'
    user.mkdir()
    monkeypatch.setattr(tool, 'USER', user)
    import types
    monkeypatch.setattr(tool, '_lock', lambda: types.SimpleNamespace(release=lambda: None))
    switched = []
    monkeypatch.setattr(tool, 'switch_code', lambda commit, expect=None: switched.append((commit, expect)))
    assert tool.code_only('b' * 40) == 0 and switched == [('b' * 40, None)]
    held = json.loads((user / R.DIR / R.HOLD).read_text(encoding='utf-8'))
    assert held['by'] == 'rollback' and 'bbbbbbbbbbbb' in held['reason'] and '--code-only' in held['reason']
    # one already there (a whole go-back's, or the person's own) is left as it is
    (user / R.DIR / R.HOLD).write_text(json.dumps({'reason': 'mine', 'by': 'user', 'at': 1}), encoding='utf-8')
    assert tool.code_only('b' * 40) == 0
    assert json.loads((user / R.DIR / R.HOLD).read_text(encoding='utf-8'))['reason'] == 'mine'
    # a refused switch holds nothing
    (user / R.DIR / R.HOLD).unlink()
    monkeypatch.setattr(tool, 'switch_code', lambda commit, expect=None: (_ for _ in ()).throw(R.Refused('no')))
    with pytest.raises(R.Refused):
        tool.code_only('b' * 40)
    assert not (user / R.DIR / R.HOLD).exists()
