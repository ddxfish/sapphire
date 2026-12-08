"""Old plain copies of secrets that earlier versions left in user/ are taken out (v3 rung 4-9g).

Two were known: the phone plugin's single-account SIP password, left in its
settings file when the accounts moved to the credential store (2026); and the
bot tokens inside the Discord plugin's old database, kept aside after its
import (core/plugins/discord/tests/test_bot_accounts.py holds that one).
Both are in user/, so in every backup.

Nothing here is a real secret, and every file lives in a temp folder.
"""
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import core.api_fastapi  # noqa: F401  (import order)
import core.credentials_manager as cm
from core import plugin_settings as ps

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def store(tmp_path, monkeypatch):
    cfg = tmp_path / 'config'
    cfg.mkdir()
    with patch('core.credentials_manager.CREDENTIALS_FILE', cfg / 'credentials.json'), \
         patch('core.credentials_manager.SCRAMBLE_SALT_FILE', cfg / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', cfg):
        m = cm.CredentialsManager()
        monkeypatch.setattr(cm, 'credentials', m)
        yield m


@pytest.fixture
def phone(store, tmp_path, monkeypatch):
    """The phone plugin's daemon module and its settings file."""
    spec = importlib.util.spec_from_file_location('_leftover_twilio_daemon', ROOT / 'core/plugins/twilio-voice/daemon.py')
    daemon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(daemon)
    path = tmp_path / 'twilio-voice.json'
    real = ps.drop_from_file
    monkeypatch.setattr(ps, 'drop_from_file', lambda name, keys, path=path: real(name, keys, path=path))
    return daemon, path


OLD = {'sip_domain': 'sip.example.com', 'sip_user': 'sipuser', 'sip_pass': 'old-sip-pass-not-real', 'call_chat': 'calls', 'greeting': 'hi'}


def test_the_old_sip_password_leaves_the_settings_file_once_an_account_holds_it(phone, store):
    daemon, path = phone
    path.write_text(json.dumps(OLD, indent=2), encoding='utf-8')
    daemon._migrate_legacy_settings(dict(OLD))
    assert store.get_twilio_account('default')['sip_pass'] == 'old-sip-pass-not-real'
    left = json.loads(path.read_text(encoding='utf-8'))
    assert 'sip_pass' not in left and left == {k: v for k, v in OLD.items() if k != 'sip_pass'}, "only the password left the file"
    assert 'not-real' not in path.read_text(encoding='utf-8')


def test_an_install_that_moved_long_ago_is_cleaned_at_the_next_start(phone, store):
    """Accounts exist, so the old password is never read again: dead, and
    still in every backup."""
    daemon, path = phone
    assert store.set_twilio_account('work', 'sip2.example.com', 'u2', 'another-pass-not-real')
    path.write_text(json.dumps(OLD), encoding='utf-8')
    daemon._migrate_legacy_settings(dict(OLD))
    assert 'sip_pass' not in json.loads(path.read_text(encoding='utf-8'))
    assert [a['scope'] for a in store.list_twilio_accounts()] == ['work'], "nothing was made from the dead copy"


@pytest.mark.parametrize('breakage', ['save', 'readback'])
def test_the_old_sip_password_stays_when_no_account_safely_holds_it(phone, store, breakage):
    daemon, path = phone
    path.write_text(json.dumps(OLD), encoding='utf-8')
    before = path.read_bytes()
    stand_in = (patch.object(store, '_save', lambda: False) if breakage == 'save'
                else patch.object(store, 'on_disk', lambda *keys: 'something-else'))
    with stand_in:
        daemon._migrate_legacy_settings(dict(OLD))
    assert path.read_bytes() == before, "the plain copy was removed with nothing proven to hold it"


def test_a_settings_file_with_no_old_password_is_not_rewritten(phone, store):
    daemon, path = phone
    path.write_text(json.dumps({'sip_domain': 'sip.example.com'}), encoding='utf-8')
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    daemon._migrate_legacy_settings({'sip_domain': 'sip.example.com'})
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert ps.drop_from_file('twilio-voice', ['sip_pass']) == []


def test_an_account_only_memory_holds_proves_nothing_however_often_the_plugin_starts(phone, store):
    """A save that failed leaves the new account in the store's memory. The
    first cut asked "are there accounts?" of that memory: the first start
    kept the plain copy, and the plugin's next start in the same process
    removed it, with the password on no disk anywhere (scout hunt 2026-12-08)."""
    daemon, path = phone
    path.write_text(json.dumps(OLD), encoding='utf-8')
    before = path.read_bytes()
    with patch.object(store, '_save', lambda: False):
        for _ in range(3):
            daemon._migrate_legacy_settings(dict(OLD))
            assert path.read_bytes() == before
    assert store.list_twilio_accounts(), "the state the test is about: memory says there is an account"
    assert store.on_disk('twilio_accounts', 'default', 'sip_pass') is None


def test_an_account_the_next_start_could_not_read_proves_nothing_either(phone, store):
    """The salt was replaced after this process started: memory unscrambles
    the account, the next start will not."""
    daemon, path = phone
    path.write_text(json.dumps(OLD), encoding='utf-8')
    before = path.read_bytes()
    store.scramble('warm: the key is in memory now')
    salt = cm.SCRAMBLE_SALT_FILE
    good = salt.read_bytes()
    salt.write_bytes(b'z' * 32)
    for _ in range(2):
        daemon._migrate_legacy_settings(dict(OLD))
        assert path.read_bytes() == before
    assert store.get_twilio_account('default')['sip_pass'] == 'old-sip-pass-not-real', "memory reads it"
    salt.write_bytes(good)
    daemon._migrate_legacy_settings(dict(OLD))
    assert 'sip_pass' not in json.loads(path.read_text(encoding='utf-8'))
