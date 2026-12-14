"""The person's own copy of their keys and passwords (v3 rung 4-9i).

No backup holds the credential store and a raw copy opens on no other
computer, so the Backups page gives ONE readable file, made by hand:
POST /api/credentials/download (core/keys_export.py).

What is pinned here:
  - every secret the store holds is in the file, in the clear, and a value
    that will not unscramble is NAMED and marked, never left empty;
  - making the file changes nothing and writes nothing;
  - only this data folder's plugin and task secrets ride, another folder's
    are counted;
  - the door wants the login password again, is limited, and is closed to
    tokens (tests/test_require_browser.py lists it);
  - sealed with a passphrase, the file opens with that passphrase and with
    the standalone tools/decrypt_backup.py, and with nothing else;
  - no log line carries a value.
"""
import importlib.util
import inspect
import json
import logging
import re
from pathlib import Path
from unittest.mock import patch

import pytest

import core.auth as auth_mod
import core.credentials_manager as cm
from core import backup_crypto, keys_export, plugin_settings
from core.fs_utils import file_sig
from core.setup import save_password_hash
import test_credentials_parity as parity

LOGIN = 'the-login-password'
HERE, ELSEWHERE = 'f' * 32, 'e' * 32
FILLED = sorted(set(re.findall(r"'([^']*-not-real)'", inspect.getsource(parity._fill))))


def _listing(folder):
    return sorted((str(p.relative_to(folder)), file_sig(p)) for p in folder.rglob('*') if p.is_file())


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A filled credentials file, device secrets and a data folder id, all in tmp_path."""
    import core.devices.secret_store as sec
    with patch('core.credentials_manager.CREDENTIALS_FILE', tmp_path / 'credentials.json'), \
         patch('core.credentials_manager.SCRAMBLE_SALT_FILE', tmp_path / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', tmp_path), \
         patch.object(sec, 'SECRETS_FILE', tmp_path / 'device_secrets.json'), \
         patch.object(sec, 'CONFIG_DIR', tmp_path):
        monkeypatch.setattr(cm, '_others', {})
        monkeypatch.setattr(sec, '_data', None)
        monkeypatch.setattr(sec, '_seen', None)
        monkeypatch.setattr(sec, 'broken_error', None)
        m = cm.CredentialsManager()
        parity._fill(m)
        monkeypatch.setattr(cm, 'credentials', m)
        monkeypatch.setattr(plugin_settings, 'home', lambda: HERE)
        assert m.keep({(HERE, 'settings', 'discord', 'gif_key'): 'here-setting-not-real',
                       (HERE, 'accounts', 'wordpress', 'blog', 'app_password'): 'here-account-not-real',
                       (HERE, 'tasks', 'task-1', 'secret'): 'here-task-not-real',
                       (ELSEWHERE, 'settings', 'elevenlabs', 'api_key'): 'elsewhere-not-real'})
        assert sec.put('lamp', 'mqtt.password', 'device-not-real')
        yield m


def _text(doc):
    return json.dumps(doc, ensure_ascii=False)


# ── the document ──

def test_every_secret_the_store_holds_is_in_the_file_in_the_clear(store):
    assert len(FILLED) > 15, "the fill is the oracle here: it must reach every section"
    doc, summary = keys_export.build({'task-1': 'Door bell'})
    text = _text(doc)
    missing = [v for v in FILLED + ['here-setting-not-real', 'here-account-not-real', 'here-task-not-real',
                                    'device-not-real'] if v not in text]
    assert not missing, f"stored, and not in the download: {missing}"
    assert 'enc:' not in text, "a scrambled value in the file opens on no other computer"
    assert doc['not_readable'] == [] and doc['problems'] == []
    assert summary['unreadable'] == 0 and summary['problems'] == 0 and summary['values'] > 20
    assert doc['format'] == keys_export.FORMAT and doc['about'] and doc['not_in_this_file']


def test_only_this_data_folders_secrets_ride_and_the_others_are_counted(store):
    doc, _ = keys_export.build()
    assert 'elsewhere-not-real' not in _text(doc)
    assert ELSEWHERE not in _text(doc)
    assert 'data_folders' not in doc['credentials']
    assert doc['this_data_folder']['id'] == HERE
    assert doc['this_data_folder']['accounts']['wordpress']['blog']['app_password'] == 'here-account-not-real'
    assert any('1 other Sapphire data folder' in line for line in doc['not_in_this_file'])


def test_a_tasks_secret_is_listed_beside_the_tasks_name(store):
    doc, _ = keys_export.build({'task-1': 'Door bell'})
    assert doc['this_data_folder']['tasks']['task-1'] == {'task': 'Door bell', 'secret': 'here-task-not-real'}
    doc, _ = keys_export.build()
    assert doc['this_data_folder']['tasks']['task-1'] == {'secret': 'here-task-not-real'}


def test_making_the_file_changes_nothing_and_writes_nothing(store, tmp_path):
    held = json.dumps(store._held, sort_keys=True)
    before = _listing(tmp_path)
    for passphrase in ('', 'a passphrase'):
        doc, _ = keys_export.build()
        keys_export.as_file(doc, passphrase)
    assert _listing(tmp_path) == before
    assert json.dumps(store._held, sort_keys=True) == held, "the table held is still scrambled, as it was"


def test_a_value_that_will_not_unscramble_is_named_and_marked_never_empty(store):
    import core.devices.secret_store as sec
    store._held['email_accounts']['default']['app_password'] = 'enc:not-a-real-token'
    store._kept._held['folders'][HERE]['tasks']['task-1']['secret'] = 'enc:not-a-real-token'
    sec._data['devices']['lamp']['mqtt.password'] = 'enc:not-a-real-token'
    doc, summary = keys_export.build()
    assert doc['credentials']['email_accounts']['default']['app_password'] == cm.UNREADABLE
    assert doc['this_data_folder']['tasks']['task-1']['secret'] == cm.UNREADABLE
    assert doc['device_secrets']['lamp']['mqtt.password'] == cm.UNREADABLE
    assert doc['not_readable'] == ['credentials > email_accounts > default > app_password',
                                   'this_data_folder > tasks > task-1 > secret',
                                   'device_secrets > lamp > mqtt.password']
    assert summary['unreadable'] == 3
    # and everything else is still there
    assert doc['credentials']['bitcoin_wallets']['default']['wif'] == 'wif-not-real'
    assert 'enc:' not in _text(doc)


def test_an_unreadable_value_in_another_data_folder_is_not_this_files_business(store):
    store._kept._held['folders'][ELSEWHERE]['settings']['elevenlabs']['api_key'] = 'enc:not-a-real-token'
    doc, summary = keys_export.build()
    assert doc['not_readable'] == [] and summary['unreadable'] == 0


def test_a_store_that_cannot_be_read_is_said_at_the_top_of_the_file(store):
    store.corrupt_error = "Your saved keys and passwords can't be read (test)."
    doc, summary = keys_export.build()
    assert doc['problems'] == [store.corrupt_error] and summary['problems'] == 1
    store.corrupt_error = None
    store._kept.path.write_text('{ this is not json', encoding='utf-8')     # and the kept secrets' own file
    doc, summary = keys_export.build()
    assert len(doc['problems']) == 1 and 'plugins and tasks keep' in doc['problems'][0] and summary['problems'] == 1
    assert list(doc)[:6] == ['about', 'format', 'made', 'problems', 'not_readable', 'not_in_this_file']


def test_a_data_folder_with_no_id_says_what_is_missing(store, monkeypatch):
    monkeypatch.setattr(plugin_settings, 'home', lambda: None)
    doc, summary = keys_export.build()
    assert 'this_data_folder' not in doc
    assert 'here-setting-not-real' not in _text(doc)
    assert summary['problems'] == 1 and 'no id' in doc['problems'][0]


def test_no_key_at_all_marks_every_secret_loses_none_silently_and_makes_no_salt(store, tmp_path):
    """A start after the salt was lost, before anything was scrambled: no
    key held, none on disk. Reading must not MAKE a salt: the person may be
    about to put the old one back."""
    store._scramble_key = None
    (tmp_path / '.scramble_salt').unlink()
    doc, summary = keys_export.build()
    assert not (tmp_path / '.scramble_salt').exists(), "a download made a new salt"
    assert doc['credentials']['bitcoin_wallets']['default']['wif'] == cm.UNREADABLE
    assert 'credentials > bitcoin_wallets > default > wif' in doc['not_readable']
    assert doc['device_secrets']['lamp']['mqtt.password'] == cm.UNREADABLE
    assert doc['credentials']['llm']['claude']['api_key'] == 'llm-key-not-real', "a value stored plain reads as it is"
    assert summary['unreadable'] == len(doc['not_readable']) > 10


def test_a_salt_put_back_by_hand_opens_what_it_opens_without_a_restart(store, tmp_path):
    """The process started with the salt gone and made a new one (its key
    is the new one); the person then copies the old salt file back. The
    download reads with both: what was stored before, and what was stored
    since."""
    old_salt = (tmp_path / '.scramble_salt').read_bytes()
    new_key = cm.CredentialsManager._key_from(b'n' * 32)
    store._scramble_key = new_key
    assert store.set_github_account('since', 'octo', 'stored-since-not-real')      # scrambled with the new key
    assert (tmp_path / '.scramble_salt').read_bytes() == old_salt                   # and the old salt is on disk
    doc, summary = keys_export.build()
    assert doc['credentials']['github_accounts']['since']['pat'] == 'stored-since-not-real'
    assert doc['credentials']['github_accounts']['default']['pat'] == 'pat-not-real'
    assert doc['device_secrets']['lamp']['mqtt.password'] == 'device-not-real'
    assert summary['unreadable'] == 0


def test_the_device_stores_own_table_stays_scrambled(store):
    import core.devices.secret_store as sec
    keys_export.build()
    assert sec._data['devices']['lamp']['mqtt.password'].startswith('enc:'), \
        "unscrambled in place: the next device save would write it to disk in the clear"


def test_a_shape_nobody_knows_is_said_never_dropped(store):
    import core.devices.secret_store as sec
    store._kept._held['folders'][HERE] = 'not a table'
    sec._data['devices']['porch'] = 'not a row'
    doc, summary = keys_export.build()
    assert 'this_data_folder' not in doc
    assert any('shape Sapphire does not know' in p for p in doc['problems']) and summary['problems'] == 1
    assert doc['device_secrets']['porch'] == cm.UNREADABLE
    assert 'device_secrets > porch > (all of it)' in doc['not_readable']
    assert doc['device_secrets']['lamp']['mqtt.password'] == 'device-not-real'


def test_a_value_of_several_lines_and_half_a_character_pair_both_come_back_exact(store):
    import core.devices.secret_store as sec
    key = '-----BEGIN KEY-----\nline one\nline two\n-----END KEY-----\n'
    assert sec.put('desk', 'ssh.private_key', key)
    store._held['llm']['other']['api_key'] = 'half-\ud800-pair'           # as a hand-edited file can hold
    doc, _ = keys_export.build()
    for passphrase in ('', 'a long passphrase'):
        blob, _name = keys_export.as_file(doc, passphrase)
        text = backup_crypto.open_bytes(blob, passphrase) if passphrase else blob
        back = json.loads(text)
        assert back['device_secrets']['desk']['ssh.private_key'] == key
        assert back['credentials']['llm']['other']['api_key'] == 'half-\ud800-pair'
    assert 'backslash and the letter n' in doc['about']


def test_a_later_person_is_not_handed_what_the_house_keeps(store, monkeypatch):
    theirs = cm.CredentialsManager(store._path.with_name('credentials.' + 'a' * 32 + '.json'), migrate=False)
    assert theirs.set_github_account('default', 'octo', 'their-pat-not-real')
    monkeypatch.setattr(cm, 'of', lambda person=None: theirs)
    doc, _ = keys_export.build()
    text = _text(doc)
    assert 'their-pat-not-real' in text
    assert 'device-not-real' not in text and 'here-setting-not-real' not in text and 'wif-not-real' not in text
    assert 'device_secrets' not in doc and 'this_data_folder' not in doc
    assert any('the house keeps' in line for line in doc['not_in_this_file'])


# ── the sealed file ──

def test_a_sealed_file_opens_with_its_passphrase_and_nothing_else(store):
    doc, _ = keys_export.build()
    plain, plain_name = keys_export.as_file(doc)
    blob, name = keys_export.as_file(doc, 'correct horse')
    assert plain_name.endswith('.json') and name.endswith('.sapphirekeys')
    assert json.loads(plain) == doc
    assert blob.startswith(backup_crypto.MAGIC)
    assert not any(v.encode() in blob for v in FILLED), "a sealed file shows no value"
    assert backup_crypto.open_bytes(blob, 'correct horse') == plain
    with pytest.raises(ValueError):
        backup_crypto.open_bytes(blob, 'wrong horse')
    with pytest.raises(ValueError):
        backup_crypto.open_bytes(blob[:-7], 'correct horse')


def test_the_standalone_opener_opens_a_sealed_keys_file(store, tmp_path):
    spec = importlib.util.spec_from_file_location('decrypt_backup', Path(cm.__file__).parent.parent / 'tools' / 'decrypt_backup.py')
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    assert not hasattr(tool, 'core'), "the opener stands alone: it imports nothing of Sapphire's"
    doc, _ = keys_export.build()
    blob, name = keys_export.as_file(doc, 'correct horse')
    out = tmp_path / 'scratch'
    out.mkdir()
    (out / name).write_bytes(blob)
    tool.decrypt(str(out / name), str(out / 'opened.json'), 'correct horse')
    assert json.loads((out / 'opened.json').read_text(encoding='utf-8')) == doc
    with patch.object(tool.getpass, 'getpass', return_value='correct horse'), \
         patch.object(tool.sys, 'argv', ['decrypt_backup.py', str(out / name)]):
        tool.main()
    assert json.loads((out / name.replace('.sapphirekeys', '.json')).read_text(encoding='utf-8')) == doc


def test_seal_bytes_is_the_backup_format_and_refuses_an_empty_passphrase(tmp_path):
    data = b'x' * (backup_crypto.CHUNK + 17)             # more than one frame
    blob = backup_crypto.seal_bytes(data, 'pw')
    (tmp_path / 'a.sapphirebak').write_bytes(blob)
    backup_crypto.decrypt_file(tmp_path / 'a.sapphirebak', tmp_path / 'a.out', 'pw')
    assert (tmp_path / 'a.out').read_bytes() == data
    assert backup_crypto.verify_ciphertext(tmp_path / 'a.sapphirebak') is None
    with pytest.raises(ValueError):
        backup_crypto.seal_bytes(data, '')
    # and the other way: what the file door sealed, the bytes door opens
    (tmp_path / 'b.src').write_bytes(data)
    backup_crypto.encrypt_file(tmp_path / 'b.src', tmp_path / 'b.sapphirebak', 'pw')
    assert backup_crypto.open_bytes((tmp_path / 'b.sapphirebak').read_bytes(), 'pw') == data
    assert backup_crypto.open_bytes(backup_crypto.seal_bytes(b'', 'pw'), 'pw') == b''


def _tool():
    spec = importlib.util.spec_from_file_location('decrypt_backup', Path(cm.__file__).parent.parent / 'tools' / 'decrypt_backup.py')
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def test_the_opener_never_empties_a_file_that_was_there_on_a_wrong_passphrase(tmp_path):
    """A plain download and a sealed one of the same day have the same name
    but for the ending: opening the sealed one with a typo used to leave
    the plain one at 0 bytes."""
    tool = _tool()
    tmp_path = tmp_path / 'downloads'
    tmp_path.mkdir()
    (tmp_path / 'sapphire-keys-2026-12-08.sapphirekeys').write_bytes(backup_crypto.seal_bytes(b'{"sealed": 1}', 'correct horse'))
    plain = tmp_path / 'sapphire-keys-2026-12-08.json'
    plain.write_text('{"plain": 1}', encoding='utf-8')
    for typed in ('wrong horse', 'correct horse'):
        with patch.object(tool.getpass, 'getpass', return_value=typed), \
             patch.object(tool.sys, 'argv', ['decrypt_backup.py', str(tmp_path / 'sapphire-keys-2026-12-08.sapphirekeys')]):
            if typed == 'wrong horse':
                with pytest.raises(SystemExit):
                    tool.main()
                assert plain.read_text(encoding='utf-8') == '{"plain": 1}'
            else:
                tool.main()
                assert plain.read_text(encoding='utf-8') == '{"sealed": 1}'
        assert sorted(p.name for p in tmp_path.iterdir()) == ['sapphire-keys-2026-12-08.json', 'sapphire-keys-2026-12-08.sapphirekeys']


def test_the_opener_takes_a_passphrase_typed_as_two_halves_of_a_character(tmp_path):
    """Windows hands a character outside the basic plane (an emoji) to
    getpass as two halves; the browser sealed with the whole character."""
    tool = _tool()
    whole = 'passphrase \U0001F511 key'
    (tmp_path / 'k.sapphirekeys').write_bytes(backup_crypto.seal_bytes(b'{"ok": 1}', whole))
    units = whole.encode('utf-16-le')
    halves = ''.join(chr(int.from_bytes(units[i:i + 2], 'little')) for i in range(0, len(units), 2))
    assert halves != whole and len(halves) == len(whole) + 1
    with patch.object(tool.getpass, 'getpass', return_value=halves), \
         patch.object(tool.sys, 'argv', ['decrypt_backup.py', str(tmp_path / 'k.sapphirekeys')]):
        tool.main()
    assert (tmp_path / 'k.json').read_text(encoding='utf-8') == '{"ok": 1}'


def test_a_sealed_copy_that_does_not_open_to_the_same_bytes_is_never_handed_out():
    with patch.object(backup_crypto, 'open_bytes', return_value=b'something else'):
        with pytest.raises(ValueError):
            backup_crypto.seal_bytes(b'the keys', 'pw')


# ── the door ──

@pytest.fixture
def door(client, store, tmp_path):
    from core.backup import backup_manager
    auth_mod._endpoint_limits.clear()
    with patch('core.setup.SECRET_KEY_FILE', tmp_path / 'secret_key'), patch('core.setup.CONFIG_DIR', tmp_path), \
         patch.object(backup_manager, 'ensure_openers') as openers:
        assert save_password_hash(LOGIN)
        c, csrf = client
        ask = lambda body: c.post('/api/credentials/download', json=body, headers={'X-CSRF-Token': csrf})
        ask.openers, ask.client, ask.csrf = openers, c, csrf
        yield ask
    auth_mod._endpoint_limits.clear()


def test_the_door_hands_out_the_readable_file(door, caplog):
    with caplog.at_level(logging.DEBUG):
        r = door({'password': LOGIN})
    assert r.status_code == 200, r.text
    assert r.headers['cache-control'] == 'no-store'
    assert re.fullmatch(r'attachment; filename="sapphire-keys-\d{4}-\d\d-\d\d\.json"', r.headers['content-disposition'])
    assert r.headers['x-keys-unreadable'] == '0' and r.headers['x-keys-problems'] == '0'
    doc = json.loads(r.content)
    assert doc['credentials']['bitcoin_wallets']['default']['wif'] == 'wif-not-real'
    assert doc['device_secrets']['lamp']['mqtt.password'] == 'device-not-real'
    said = caplog.text
    leaked = [v for v in FILLED + ['device-not-real', 'here-task-not-real', LOGIN] if v in said]
    assert not leaked, f"a value in the log: {leaked}"
    assert 'were downloaded (NOT sealed' in said, "a download leaves a line in the log"


def test_the_door_seals_with_the_passphrase_given(door, caplog):
    with caplog.at_level(logging.DEBUG):
        r = door({'password': LOGIN, 'passphrase': 'correct horse'})
    assert r.status_code == 200, r.text
    assert r.headers['content-disposition'].endswith('.sapphirekeys"')
    doc = json.loads(backup_crypto.open_bytes(r.content, 'correct horse'))
    assert doc['credentials']['github_accounts']['default']['pat'] == 'pat-not-real'
    assert 'correct horse' not in caplog.text and 'were downloaded (sealed' in caplog.text
    assert door.openers.called, "the opener beside the backups is brought up to date: the page points at it"


@pytest.mark.parametrize('body', [{}, {'password': 'not-the-password'}, {'password': ''}, {'passphrase': 'x'}])
def test_without_the_login_password_nothing_is_handed_out(door, body):
    r = door(body)
    assert r.status_code in (400, 403)
    assert b'not-real' not in r.content


@pytest.mark.parametrize('body', [{'password': 7}, {'password': LOGIN, 'passphrase': ['x']}, {'password': None},
                                  {'password': LOGIN, 'passphrase': False}, {'password': LOGIN, 'passphrase': 0},
                                  {'password': LOGIN, 'passphrase': []}, {'password': LOGIN, 'passphrase': {}}])
def test_a_body_of_the_wrong_shape_is_refused_not_guessed_at(door, body):
    """A passphrase that is not text is never read as "none": the file
    would come back unsealed to a caller who asked for a sealed one."""
    r = door(body)
    assert r.status_code == 400
    assert b'not-real' not in r.content


def test_a_short_passphrase_seals_nothing(door):
    r = door({'password': LOGIN, 'passphrase': 'short one'})          # 9 characters
    assert r.status_code == 400 and '10 characters' in r.text
    assert b'not-real' not in r.content
    assert door({'password': LOGIN, 'passphrase': 'ten chars!'}).status_code == 200
    assert door({'password': LOGIN, 'passphrase': None}).headers['content-disposition'].endswith('.json"')


def test_every_guess_at_the_login_password_is_one_bucket_whatever_the_door_or_the_session(door):
    """The bucket used to be the session's own, and a new session was a new
    bucket: five tries, again and again. And the two doors that check the
    login password had a bucket each."""
    from fastapi.testclient import TestClient
    from core.api_fastapi import app
    change = lambda c: c.post('/api/system/password', json={'current': 'wrong-wrong', 'new': 'brandnewpassword'},
                              headers={'X-CSRF-Token': door.csrf})
    assert door({'password': 'wrong-wrong'}).status_code == 403
    assert change(door.client).status_code == 403
    another = TestClient(app, client=('203.0.113.9', 50000))           # another address: another session's bucket, before
    for _ in range(3):
        assert another.post('/api/credentials/download', json={'password': 'wrong-wrong'},
                            headers={'X-CSRF-Token': door.csrf}).status_code == 403
    assert door({'password': LOGIN}).status_code == 429
    assert change(another).status_code == 429


def test_the_door_is_limited_like_the_password_change(door):
    for _ in range(5):
        assert door({'password': 'wrong-wrong'}).status_code == 403
    r = door({'password': LOGIN})
    assert r.status_code == 429 and b'not-real' not in r.content


def test_a_failure_says_nothing_of_what_it_held(door, caplog):
    with patch.object(keys_export, 'build', side_effect=RuntimeError('wif-not-real was in my hands')):
        with caplog.at_level(logging.DEBUG):
            r = door({'password': LOGIN})
    assert r.status_code == 500
    assert 'not-real' not in r.text and 'not-real' not in caplog.text


def test_unreadable_values_are_counted_for_the_page(door, store):
    store._held['email_accounts']['default']['app_password'] = 'enc:not-a-real-token'
    r = door({'password': LOGIN})
    assert r.status_code == 200 and r.headers['x-keys-unreadable'] == '1'
    assert json.loads(r.content)['not_readable'] == ['credentials > email_accounts > default > app_password']


def test_the_page_asks_through_the_door_and_saves_through_the_shared_helper():
    page = (Path(cm.__file__).parent.parent / 'interfaces/web/static/views/settings-tabs/backup.js').read_text(encoding='utf-8')
    assert "fetch('/api/credentials/download'" in page and "method: 'POST'" in page
    assert "import { saveBlob } from '../../shared/download.js'" in page
    assert 'href="/api/credentials' not in page, "a bare link fails on a self-signed certificate, and puts nothing in a body"
    dialog = page[page.index('function keysPrompt'):]
    assert "e.target?.tagName !== 'BUTTON'" in dialog, "Enter on Cancel downloaded the file"
    assert 'new-password' not in dialog, "a password manager offered to save the passphrase over the login password"
    assert "e.target === overlay" not in dialog, "a drag that ended outside closed the dialog and lost what was typed"
