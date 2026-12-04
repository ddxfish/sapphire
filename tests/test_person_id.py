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
