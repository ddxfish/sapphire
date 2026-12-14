"""The person id (core/person.py): minted once, inside user/, never replaced.
v3 part 2, step P2 (Krem 2026-12-04: its own small file)."""
import json
import threading
from pathlib import Path

import pytest

from core import paths, person

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def tree(tmp_path, monkeypatch):
    monkeypatch.setattr(person, '_cache', {})
    (tmp_path / 'user').mkdir()
    return tmp_path


def _file(tree):
    return tree / 'user' / person.FILE


def test_the_first_ask_writes_an_id_and_every_later_one_reads_it(tree, monkeypatch):
    first = person.ensure(base=tree)
    assert isinstance(first, str) and len(first) == 32 and int(first, 16) >= 0
    body = json.loads(_file(tree).read_text(encoding='utf-8'))
    assert body['id'] == first and body['v'] == 1 and body['created']
    before = _file(tree).read_bytes()
    monkeypatch.setattr(person, '_cache', {})          # another process, another day
    assert person.ensure(base=tree) == first == person.person_id(base=tree)
    assert _file(tree).read_bytes() == before
    assert [p.name for p in (tree / 'user').iterdir()] == [person.FILE]      # no temp file left behind


def test_reading_never_mints(tree):
    assert person.person_id(base=tree) is None
    assert not _file(tree).exists()


def test_many_minting_at_once_end_with_one_id(tree):
    path = _file(tree)
    go = threading.Barrier(8)

    def mint():
        go.wait()
        person._mint(path)
    threads = [threading.Thread(target=mint) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(person._read(path)) == 32
    assert [p.name for p in (tree / 'user').iterdir()] == [person.FILE]
    one = person._read(path)
    person._mint(path)                                  # a late one changes nothing
    assert person._read(path) == one


@pytest.mark.parametrize('text', ['', '{"id": "short"}', 'not json', '{"v": 1}', '[]'])
def test_a_file_that_cannot_be_read_is_left_exactly_as_it_is(tree, text, caplog):
    _file(tree).write_text(text, encoding='utf-8')
    assert person.ensure(base=tree) is None
    assert person.person_id(base=tree) is None
    assert _file(tree).read_text(encoding='utf-8') == text
    assert 'cannot be read' in caplog.text


def test_an_id_file_saved_with_a_byte_order_mark_still_reads(tree, monkeypatch):
    """Opened and saved in Notepad. The id is never minted twice, so a file
    that stopped reading left the folder with no id for good: every key its
    plugins and tasks keep is stored under it (hunt 2026-12-13)."""
    first = person.ensure(base=tree)
    body = _file(tree).read_text(encoding='utf-8')
    _file(tree).write_text(body, encoding='utf-8-sig')
    monkeypatch.setattr(person, '_cache', {})
    assert person.person_id(base=tree) == first == person.ensure(base=tree)


def test_no_data_folder_answers_none_and_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(person, '_cache', {})
    assert person.ensure(base=tmp_path) is None
    assert not (tmp_path / 'user').exists()


def test_the_id_belongs_to_the_person_and_moves_with_their_folder():
    assert paths.home(person.FILE) == paths.PERSON
    assert paths.moved(person.FILE, person='ada')[0] == 'ada'


def test_a_backup_carries_the_id_and_not_a_half_written_one():
    from core.backup import _privacy_excluded
    assert not _privacy_excluded(person.FILE)
    assert _privacy_excluded('person-id.4242.a1b2c3.tmp')


def test_the_app_writes_it_before_plugins_load():
    src = (ROOT / 'sapphire.py').read_text(encoding='utf-8')
    assert '_person.ensure()' in src
    assert src.index('_person.ensure()') < src.index('plugin_loader.scan(')


def test_the_runner_never_touches_it():
    """Only the child, started fresh on the code on disk, may mint (the runner
    holds whatever version was on disk when it started)."""
    assert 'person' not in {line.split()[-1] for line in (ROOT / 'main.py').read_text(encoding='utf-8').splitlines()
                            if line.strip().startswith(('from core import', 'import core.'))}
    assert 'core.person' not in (ROOT / 'main.py').read_text(encoding='utf-8')


# ── what the rung-3 hunt found (2026-12-04)

def _archive(folder, out, no_links):
    import tarfile
    from core import backup

    def keep(ti):       # what the backup's filter does: no links, no temp files
        return None if (ti.issym() or ti.islnk() or backup._privacy_excluded(ti.name.rpartition('/')[2])) else ti
    with tarfile.open(out, 'w:gz') as tar:
        if no_links:
            tar.inodes = backup._NoLinks()
        tar.add(folder, arcname='user', filter=keep)
    with tarfile.open(out) as tar:
        return {m.name: m for m in tar.getmembers()}


def test_a_leftover_temp_name_does_not_take_the_id_out_of_a_backup(tmp_path):
    """A mint that died after its link left the temp file: a second name for
    the id file, sorted before it. tarfile stores the second name it meets as
    a link to the first, the first was left out as a temp file, and links are
    dropped: the id was in no backup."""
    import os
    user = tmp_path / 'user'
    user.mkdir()
    pid = person.ensure(base=tmp_path)
    os.link(user / person.FILE, user / 'person-id.4242.a1b2c3.tmp')
    plain = _archive(user, tmp_path / 'plain.tar.gz', no_links=False)
    assert f'user/{person.FILE}' not in plain, "tarfile changed: the backup's _NoLinks may no longer be needed"
    kept = _archive(user, tmp_path / 'kept.tar.gz', no_links=True)
    assert kept[f'user/{person.FILE}'].isreg() and kept[f'user/{person.FILE}'].size > 0
    assert 'user/person-id.4242.a1b2c3.tmp' not in kept
    src = (ROOT / 'core' / 'backup.py').read_text(encoding='utf-8')
    assert src.index('tar.inodes = _NoLinks()') < src.index('tar.add(user_root')
    assert pid


def test_the_next_start_clears_an_old_leftover_temp_name_and_no_fresh_one(tmp_path):
    import os
    import time
    (tmp_path / 'user').mkdir()
    pid = person.ensure(base=tmp_path)
    old, fresh = tmp_path / 'user' / 'person-id.1.aaaaaa.tmp', tmp_path / 'user' / 'person-id.2.bbbbbb.tmp'
    os.link(tmp_path / 'user' / person.FILE, old)
    fresh.write_text('{}', encoding='utf-8')            # another process, minting right now
    os.utime(old, (time.time() - 600, time.time() - 600))
    os.utime(fresh, None)       # a link shares its file's times: only the name written just now is fresh
    person._cache.clear()
    assert person.ensure(base=tmp_path) == pid
    assert not old.exists() and (tmp_path / 'user' / person.FILE).exists()
    assert fresh.exists()


def test_where_there_are_no_hard_links_the_id_is_still_written_once_and_said_once(tmp_path, monkeypatch, caplog):
    import os
    (tmp_path / 'user').mkdir()

    def no_links(*a, **kw):
        raise OSError("no hard links here")
    monkeypatch.setattr(os, 'link', no_links)
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, 'fsync', lambda fd: (synced.append(fd), real(fd))[1])
    with caplog.at_level('INFO'):
        pid = person.ensure(base=tmp_path)
        person._cache.clear()
        assert person.ensure(base=tmp_path) == pid
    assert pid and len(synced) == 2, "the fallback write was not forced to disk"
    assert sum('one was written' in r.getMessage() for r in caplog.records) == 1
    assert not list((tmp_path / 'user').glob('*.tmp'))
