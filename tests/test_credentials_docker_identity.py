"""The scramble key is made from the salt plus "hostname:user". A container's
hostname is its id and is new on every recreate, so in Docker every stored
secret went unreadable at each update. There the first identity seen is
pinned beside the salt (v3 rung 1, 2026-12-01).
"""
import pytest
from unittest.mock import patch

import core.credentials_manager as cm


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A config dir of our own, and a hostname we can change."""
    host = {'name': 'container-aaa'}
    monkeypatch.setattr(cm.socket, 'gethostname', lambda: host['name'])
    monkeypatch.setattr(cm.getpass, 'getuser', lambda: 'sapphire')
    with patch.object(cm, 'CREDENTIALS_FILE', tmp_path / 'credentials.json'), \
         patch.object(cm, 'SCRAMBLE_SALT_FILE', tmp_path / '.scramble_salt'), \
         patch.object(cm, 'SCRAMBLE_IDENTITY_FILE', tmp_path / '.scramble_identity'), \
         patch.object(cm, 'CONFIG_DIR', tmp_path):
        yield host, tmp_path


def test_docker_a_recreated_container_still_reads_its_secrets(box, monkeypatch):
    host, cfg = box
    monkeypatch.setenv('SAPPHIRE_DOCKER', 'true')
    sealed = cm.CredentialsManager()._scramble('app-password')
    assert (cfg / '.scramble_identity').read_text(encoding='utf-8') == 'container-aaa:sapphire'

    host['name'] = 'container-bbb'                      # pull && up -d
    again = cm.CredentialsManager()
    assert again._unscramble_strict(sealed) == 'app-password'
    assert (cfg / '.scramble_identity').read_text(encoding='utf-8') == 'container-aaa:sapphire'


def test_docker_an_empty_identity_file_is_filled_not_trusted(box, monkeypatch):
    host, cfg = box
    monkeypatch.setenv('SAPPHIRE_DOCKER', 'true')
    (cfg / '.scramble_identity').write_text('', encoding='utf-8')
    sealed = cm.CredentialsManager()._scramble('x')
    assert (cfg / '.scramble_identity').read_text(encoding='utf-8') == 'container-aaa:sapphire'
    host['name'] = 'container-bbb'
    assert cm.CredentialsManager()._unscramble_strict(sealed) == 'x'


def test_outside_docker_nothing_changes(box, monkeypatch):
    """The machine's own hostname stays the identity, and no file is written."""
    host, cfg = box
    monkeypatch.delenv('SAPPHIRE_DOCKER', raising=False)
    monkeypatch.delenv('SAPPHIRE_MANAGED', raising=False)
    sealed = cm.CredentialsManager()._scramble('app-password')
    assert not (cfg / '.scramble_identity').exists()

    host['name'] = 'renamed-machine'
    with pytest.raises(cm.DecryptionError):
        cm.CredentialsManager()._unscramble_strict(sealed)


def test_docker_an_unreadable_identity_falls_back_to_the_live_hostname(box, monkeypatch):
    """Never a crash, never a guess: it behaves as it did before the pin."""
    host, cfg = box
    monkeypatch.setenv('SAPPHIRE_DOCKER', 'true')
    (cfg / '.scramble_identity').mkdir()                # a read raises OSError
    sealed = cm.CredentialsManager()._scramble('x')
    assert cm.CredentialsManager()._unscramble_strict(sealed) == 'x'


def test_docker_an_identity_file_that_is_not_text_does_not_break_every_secret(box, monkeypatch):
    """A damaged pin raised a decode error the reader did not catch, so every
    scramble raised and every stored secret read as empty."""
    host, cfg = box
    monkeypatch.setenv('SAPPHIRE_DOCKER', 'true')
    (cfg / '.scramble_identity').write_bytes(b'\xff\xfe\x00garbage')
    sealed = cm.CredentialsManager()._scramble('x')
    assert cm.CredentialsManager()._unscramble_strict(sealed) == 'x'


def test_the_managed_image_is_a_container_too(box, monkeypatch):
    """It sets SAPPHIRE_MANAGED and not SAPPHIRE_DOCKER, and its hostname is a
    container id all the same."""
    host, cfg = box
    monkeypatch.delenv('SAPPHIRE_DOCKER', raising=False)
    monkeypatch.setenv('SAPPHIRE_MANAGED', 'true')
    sealed = cm.CredentialsManager()._scramble('app-password')
    host['name'] = 'container-bbb'
    assert cm.CredentialsManager()._unscramble_strict(sealed) == 'app-password'
