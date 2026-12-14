"""Credentials, before rung 4-9 changes anything (written 2026-12-07, tests only).

tests/test_credentials_parity.py pins the manager's own readers. This file
pins what that one does not reach, so each leg of 4-9 has a tripwire:

  1. Asking for accounts through a ROUTE writes nothing: the file is the same
     file (not only the same bytes) after every GET.
  2. Four things that were wrong with one person on 2026-12-07, each written
     as the RIGHT behaviour. They were marked as expected to fail until the
     leg that fixed them (4-9b the ssh list, 4-9c the rest).

One GET is known to write and is not on the list as a clean one: the Google
Calendar account list copies old plugin settings into the file when the list
is empty. That is a one-time carry and must stay the first person's alone.

Nothing here is a real secret, and every file lives in a temp folder.
"""
import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

from core.fs_utils import file_sig

ROOT = Path(__file__).resolve().parent.parent
HOME = 'f' * 32          # the data folder's id that plugin secrets are kept under (core/plugin_settings.py)


def _token_at(account):
    return (HOME, 'accounts', 'telegram', account, 'bot_token')


@pytest.fixture
def files(tmp_path):
    with patch('core.credentials_manager.CREDENTIALS_FILE', tmp_path / 'credentials.json'), \
         patch('core.credentials_manager.SCRAMBLE_SALT_FILE', tmp_path / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', tmp_path):
        yield tmp_path


def _manager():
    from core.credentials_manager import CredentialsManager
    return CredentialsManager()


def _by_path(rel, name):
    """A plugin's module, loaded from its file under a name of this test's own
    (a plugin folder with a hyphen cannot be imported, and the real module
    name is never re-imported in a test)."""
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── 1. a GET writes nothing ──

CORE_GETS = (
    '/api/credentials',
    '/api/credentials/socks',
    '/api/webui/plugins/email/credentials',
    '/api/email/accounts',
    '/api/bitcoin/wallets',
    '/api/bitcoin/wallets/default/export',
    '/api/gcal/accounts',
    '/api/github/accounts',
    '/api/webui/plugins/ssh/servers',
)


@pytest.fixture
def filled(files, monkeypatch):
    from test_credentials_parity import _fill
    m = _manager()
    _fill(m)
    monkeypatch.setattr('core.credentials_manager.credentials', m)
    return m, files / 'credentials.json'


def test_asking_for_accounts_through_a_core_route_writes_nothing(filled, client):
    m, path = filled
    c, _csrf = client
    before, same_file = path.read_bytes(), file_sig(path)
    for url in CORE_GETS:
        r = c.get(url)
        assert r.status_code == 200, f"{url}: {r.status_code} {r.text[:200]}"
        assert file_sig(path) == same_file and path.read_bytes() == before, f"GET {url} wrote to the credentials file"
    assert not [p.name for p in path.parent.iterdir() if p.name.endswith('.tmp')], "a GET left a temp file"


def test_the_core_gets_answer_from_the_filled_file(filled, client):
    """So the test above means something: these are the routes that read it."""
    c, _csrf = client
    assert [a['scope'] for a in c.get('/api/email/accounts').json()['accounts']] == ['default', 'work']
    assert [a['scope'] for a in c.get('/api/gcal/accounts').json()['accounts']] == ['default', 'work']
    assert c.get('/api/github/accounts').json()['accounts'][0]['username'] == 'octo'
    assert c.get('/api/webui/plugins/ssh/servers').json()['servers'][0]['name'] == 'box'
    assert c.get('/api/bitcoin/wallets/default/export').json()['wif'] == 'wif-not-real'
    assert c.get('/api/credentials/socks').json() == {'has_credentials': True}


def test_the_phone_account_list_writes_nothing(filled):
    m, path = filled
    routes = _by_path('core/plugins/twilio-voice/routes/accounts.py', '_seam_twilio_accounts')
    before, same_file = path.read_bytes(), file_sig(path)
    got = routes.list_accounts(credentials=m)
    assert sorted(a['scope'] for a in got['accounts']) == ['default', 'work']
    assert file_sig(path) == same_file and path.read_bytes() == before


# ── 2. wrong on 2026-12-07 with one person, fixed in rung 4-9b and 4-9c ──

def test_the_ssh_server_list_handed_out_is_a_copy(files):
    """Fixed in rung 4-9b. It was the live list: a caller that changed what
    it was given changed what the manager held, and the next save of ANY
    section wrote that to the file. The list it is given is copied too."""
    given = [{'name': 'box', 'host': 'box.example', 'user': 'me', 'port': 22, 'key_path': ''}]
    m = _manager()
    assert m.set_ssh_servers(given)
    given[0]['host'] = 'changed-after-the-save.example'
    m.get_ssh_servers().append({'name': 'stray'})
    m.get_ssh_servers()[0]['host'] = 'elsewhere.example'
    m.get_ssh_server('box')['user'] = 'someone-else'
    assert m.get_ssh_servers() == [{'name': 'box', 'host': 'box.example', 'user': 'me', 'port': 22, 'key_path': ''}]


def test_saving_a_phone_account_never_blanks_a_secret_it_could_not_read(files):
    """The page sends an empty secret to mean "keep the one you have". The
    route used to read the one it had with the lenient reader, which answers
    '' for a value that will not decrypt, and saved that. Now the store keeps
    a secret it is not given, as it is stored."""
    m = _manager()
    assert m.set_twilio_account('default', 'sip.example.com', 'sipuser', 'sip-pass-not-real',
                                account_sid='AC-not-real', auth_token='rest-secret-not-real')
    path = files / 'credentials.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    data['twilio_accounts']['default']['auth_token'] = 'enc:this-will-not-decrypt'
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')

    routes = _by_path('core/plugins/twilio-voice/routes/accounts.py', '_seam_twilio_accounts')
    kept_pass = data['twilio_accounts']['default']['sip_pass']
    assert routes.save_account(body={'scope': 'default', 'sip_domain': 'sip.example.com', 'sip_user': 'sipuser',
                                     'greeting': 'hello'}, credentials=m) == {'ok': True}
    after = json.loads(path.read_text(encoding='utf-8'))['twilio_accounts']['default']
    assert after['auth_token'] == 'enc:this-will-not-decrypt', "the stored secret was written over"
    assert after['sip_pass'] == kept_pass and after['greeting'] == 'hello'
    assert m.get_twilio_account('default')['sip_pass'] == 'sip-pass-not-real'


def test_the_phone_account_page_keeps_replaces_and_asks_as_it_did(files):
    m = _manager()
    routes = _by_path('core/plugins/twilio-voice/routes/accounts.py', '_seam_twilio_accounts')
    base = {'scope': 'line', 'sip_domain': 'sip.example.com', 'sip_user': 'sipuser'}
    assert routes.save_account(body=base, credentials=m) == {'ok': False, 'error': 'sip_pass required for a new account'}
    assert m.list_twilio_accounts() == []
    assert routes.save_account(body={**base, 'sip_pass': 'pass-one-not-real', 'account_sid': 'AC-not-real',
                                     'auth_token': 'rest-one-not-real'}, credentials=m) == {'ok': True}
    # blank secrets: kept, and still readable
    assert routes.save_account(body={**base, 'account_sid': 'AC-not-real', 'number': '+15550100'}, credentials=m) == {'ok': True}
    got = m.get_twilio_account('line')
    assert (got['sip_pass'], got['auth_token'], got['number']) == ('pass-one-not-real', 'rest-one-not-real', '+15550100')
    # typed secrets: replaced
    assert routes.save_account(body={**base, 'sip_pass': 'pass-two-not-real', 'auth_token': 'rest-two-not-real'},
                               credentials=m) == {'ok': True}
    got = m.get_twilio_account('line')
    assert (got['sip_pass'], got['auth_token']) == ('pass-two-not-real', 'rest-two-not-real')
    # the store itself: '' clears, None keeps, a new account given None has none
    assert m.set_twilio_account('line', 'sip.example.com', 'sipuser', None, auth_token='')
    got = m.get_twilio_account('line')
    assert (got['sip_pass'], got['auth_token']) == ('pass-two-not-real', '')
    assert m.set_twilio_account('other', 'sip.example.com', 'sipuser', None, auth_token=None)
    assert (m.get_twilio_account('other')['sip_pass'], m.get_twilio_account('other')['auth_token']) == ('', '')


# the device secret store: core/devices/secret_store.py

@pytest.fixture
def ds(files):
    import core.devices.secret_store as mod
    mgr = _manager()
    with patch.object(mod, 'SECRETS_FILE', files / 'device_secrets.json'), \
         patch.object(mod, 'CONFIG_DIR', files), \
         patch.object(mod, '_crypto', lambda: mgr):
        mod.reload()
        yield mod, files / 'device_secrets.json', mgr
        mod.reload()


def test_a_device_secret_file_that_cannot_be_read_is_never_written_over(ds):
    mod, path, _mgr = ds
    broken = '{"devices": {"desk": {"ssh.password": "enc:keep-me",}}}'
    path.write_text(broken, encoding='utf-8')
    mod.reload()
    # Every change is refused, not only a save: what she holds (nothing) is
    # not what is stored, and a clear or a delete called "done" here would
    # come back when the file is fixed.
    assert mod.put('desk', 'ssh.password', 'a-new-one-not-real') is False
    assert mod.clear('desk', 'ssh.password') is False and mod.delete('desk') is False
    assert mod.rename('desk', 'tower') is False
    assert mod.status('desk') == {}, "a refused save left its value in memory"
    assert path.read_text(encoding='utf-8') == broken
    assert 'device_secrets.json' in mod.unreadable() and 'start fresh' in mod.unreadable()
    assert len(list(path.parent.glob('device_secrets.json.corrupt.*'))) == 1, "one copy per broken file, however often it is met"


def test_a_device_secret_file_that_breaks_later_keeps_what_was_loaded(ds):
    mod, path, _mgr = ds
    assert mod.put('desk', 'ssh.password', 'one-not-real')
    path.write_text('{"devices": ', encoding='utf-8')
    assert mod.resolve('desk').get('ssh.password') == 'one-not-real', "she keeps what she had"
    assert mod.put('desk', 'ssh.key', 'two-not-real') is False and mod.status('desk') == {'ssh.password': 'set'}
    assert path.read_text(encoding='utf-8') == '{"devices": '
    # fixed by hand: read again by herself, saves allowed again
    path.write_text(json.dumps({'devices': {'desk': {'ssh.password': _mgr.scramble('fixed-not-real')}}}), encoding='utf-8')
    assert mod.unreadable() is None and mod.resolve('desk').get('ssh.password') == 'fixed-not-real'
    assert mod.put('desk', 'ssh.key', 'two-not-real') is True


def test_start_fresh_on_a_device_secret_file_that_reads_again_changes_nothing(ds):
    """The button stays on its notification after the file was fixed by hand
    (the notice itself says to fix it). A late click emptied the fixed file,
    with only the BROKEN version kept aside (scout hunt 2026-12-07)."""
    mod, path, mgr = ds
    path.write_text('{"devices": ', encoding='utf-8')
    mod.reload()
    assert mod.unreadable()
    fixed = json.dumps({'devices': {'desk': {'ssh.password': mgr.scramble('fixed-not-real')}}})
    path.write_text(fixed, encoding='utf-8')
    assert 'Nothing was changed' in mod.start_fresh()
    assert path.read_text(encoding='utf-8') == fixed and mod.resolve('desk').get('ssh.password') == 'fixed-not-real'
    assert 'Nothing was changed' in mod.start_fresh(), "and on a file that never was unreadable"


def test_start_fresh_never_empties_a_device_secret_file_that_only_could_not_be_opened(ds):
    """A scanner or a backup tool holds the file for a moment at start
    (Windows: PermissionError). It is whole. It was marked unreadable, an
    unchanged file is not looked at twice, and the button on that notice
    wrote an empty store over every device's secret (hunt 2026-12-13)."""
    mod, path, mgr = ds
    assert mod.put('desk', 'ssh.password', 'keep-me-not-real')
    whole = path.read_bytes()

    def held(p, *a, **k):
        raise PermissionError(13, 'The process cannot access the file because it is being used by another process')
    with patch.object(mod, 'read_json_waiting', held):
        mod.reload()
        assert 'right now' in mod.unreadable() and mod.status('desk') == {}
        assert mod.put('desk', 'ssh.key', 'x-not-real') is False, "saved over a file that could not be read"
        with pytest.raises(RuntimeError, match='cannot be READ'):       # still held: not a damaged file, not replaced
            mod.start_fresh()
        assert path.read_bytes() == whole and mod.unreadable()
    assert not list(path.parent.glob('device_secrets.json.corrupt.*')), "a held file is not a damaged one"
    # let go of, and unchanged: the click reads it, and changes nothing
    assert 'Nothing was changed' in mod.start_fresh()
    assert path.read_bytes() == whole and mod.unreadable() is None
    assert mod.resolve('desk').get('ssh.password') == 'keep-me-not-real'


def test_a_device_secret_file_held_for_a_moment_is_read_again_by_itself(ds, monkeypatch):
    """Without the button: it was marked unreadable until the next restart,
    and every device that needs a password could not connect."""
    mod, path, mgr = ds
    assert mod.put('desk', 'ssh.password', 'keep-me-not-real')

    def held(p, *a, **k):
        raise PermissionError(13, 'being used by another process')
    with patch.object(mod, 'read_json_waiting', held):
        mod.reload()
        assert mod.unreadable()
    assert mod.unreadable(), "asked again at once, on every use"
    monkeypatch.setattr(mod, '_retry_at', 0.001)                        # the few seconds have passed
    assert mod.unreadable() is None and mod.resolve('desk').get('ssh.password') == 'keep-me-not-real'
    assert mod.put('desk', 'ssh.key', 'x-not-real') is True


def test_the_same_for_the_credentials_file(files):
    m = _manager()
    assert m.set_llm_api_key('claude', 'keep-me-not-real')
    path = files / 'credentials.json'
    good = path.read_text(encoding='utf-8')
    assert 'Nothing was changed' in m.start_fresh() and path.read_text(encoding='utf-8') == good
    path.write_text('{"llm": ', encoding='utf-8')
    assert m.get_llm_api_key('claude') == 'keep-me-not-real' and m.corrupt_error
    path.write_text(good + ' ', encoding='utf-8')                # fixed by hand
    assert 'Nothing was changed' in m.start_fresh()
    assert m.corrupt_error is None and m.get_llm_api_key('claude') == 'keep-me-not-real'
    assert json.loads(path.read_text(encoding='utf-8'))['llm']['claude']['api_key'] == 'keep-me-not-real'


def test_start_fresh_never_replaces_an_unreadable_file_it_could_not_copy(ds):
    mod, path, _mgr = ds
    path.write_text('not json at all', encoding='utf-8')
    mod.reload()
    assert mod.unreadable()
    with patch('shutil.copy2', side_effect=OSError('disk full')):
        with pytest.raises(RuntimeError):
            mod.start_fresh()
    assert path.read_text(encoding='utf-8') == 'not json at all' and mod.unreadable()


def test_taking_the_unreadable_file_away_ends_it_too(ds):
    mod, path, _mgr = ds
    path.write_text('not json at all', encoding='utf-8')
    mod.reload()
    assert mod.unreadable() and mod.put('desk', 'ssh.password', 'x-not-real') is False
    path.unlink()
    assert mod.unreadable() is None and mod.put('desk', 'ssh.password', 'x-not-real') is True


def test_no_device_is_added_while_its_name_could_inherit_an_old_secret(ds, tmp_path, monkeypatch):
    """The engine forgets a name's old secrets before it adds a device under
    it. With the file unreadable it cannot: the device is not added, or the
    file, fixed later, would hand it the last owner's password."""
    from core.devices import engine
    mod, path, _mgr = ds
    path.write_text('{"devices": {"nas": {"ssh.password": "enc:the-old-one",}}}', encoding='utf-8')
    mod.reload()
    monkeypatch.setattr(engine, '_secrets', lambda: mod)
    monkeypatch.setattr(engine, 'rows', lambda: {})
    monkeypatch.setattr(engine, '_build_part', lambda *a, **kw: ({'driver': 'ssh'}, {}, {}))
    monkeypatch.setattr(engine, 'locked', lambda row: False)
    wrote = []
    monkeypatch.setattr(engine, '_write', lambda step: wrote.append(step))
    with pytest.raises(engine.DeviceError) as e:
        engine.add('nas', 'NAS', 'ssh')
    assert "can't be added" in str(e.value) and wrote == []


def test_start_fresh_is_the_way_out_of_an_unreadable_device_secret_file(ds):
    mod, path, _mgr = ds
    path.write_text('not json at all', encoding='utf-8')
    mod.reload()
    assert mod.unreadable()
    assert 'Settings > Devices' in mod.start_fresh()
    assert mod.unreadable() is None and json.loads(path.read_text(encoding='utf-8')) == {'devices': {}}
    kept = list(path.parent.glob('device_secrets.json.corrupt.*'))
    assert len(kept) == 1 and kept[0].read_text(encoding='utf-8') == 'not json at all'
    assert mod.put('desk', 'ssh.password', 'new-not-real') is True
    assert 'Nothing was changed' in mod.start_fresh() and mod.status('desk') == {'ssh.password': 'set'}


def test_a_device_secret_save_is_private_and_leaves_no_temp(ds):
    """Its own temp name, 0600 from the first byte (it was one shared
    `device_secrets.tmp`, made at the umask and tightened afterwards)."""
    import os
    import stat
    mod, path, _mgr = ds
    made, real = [], mod.private_temp

    def watched(p):
        tmp, f = real(p)
        made.append((tmp.name, stat.S_IMODE(os.stat(tmp).st_mode)))
        return tmp, f
    with patch.object(mod, 'private_temp', watched):
        assert mod.put('desk', 'ssh.password', 'one-not-real') and mod.put('desk', 'ssh.key', 'two-not-real')
    assert len({name for name, _mode in made}) == 2 and all(name != 'device_secrets.tmp' for name, _mode in made)
    if sys.platform != 'win32':
        assert all(mode == 0o600 for _name, mode in made) and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(path.parent.glob('device_secrets.*.tmp'))


def test_a_device_secret_saved_by_another_sapphire_survives_a_save_here(ds):
    mod, path, mgr = ds
    assert mod.put('desk', 'ssh.password', 'one-not-real')
    data = json.loads(path.read_text(encoding='utf-8'))
    data['devices']['porch'] = {'ipcam.password': mgr.scramble('two-not-real')}
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')       # the other install's save
    assert mod.put('desk', 'ssh.key', 'three-not-real')
    assert 'porch' in json.loads(path.read_text(encoding='utf-8'))['devices']
    assert mod.resolve('porch').get('ipcam.password') == 'two-not-real'
    # and a delete the other one made is not undone by a save here
    data = json.loads(path.read_text(encoding='utf-8'))
    del data['devices']['porch']
    path.write_text(json.dumps(data), encoding='utf-8')
    assert mod.put('desk', 'ssh.port', 'four-not-real')
    assert 'porch' not in json.loads(path.read_text(encoding='utf-8'))['devices'] and mod.status('porch') == {}


# Telegram: adding a bot under a name that is taken

class _State:
    def __init__(self, accounts):
        self.data = {'accounts': accounts}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def update_with_lock(self, key, fn, default=None):
        self.data[key] = fn(self.data.get(key, default))


def _telegram(tmp_path, monkeypatch, token_is_good, name='Helper', phone=None):
    """The bot-token route with a stand-in for Telethon: start() writes the
    session file as Telethon does, or refuses the token."""
    auth = _by_path('core/plugins/telegram/routes/auth.py', '_seam_telegram_auth')
    sessions = tmp_path / 'telegram_sessions'
    sessions.mkdir()
    (sessions / 'helper.session').write_bytes(b'the first bot')
    state = _State({'helper': {'type': 'bot', 'bot_token': 'first-token-not-real', 'username': 'first_bot'}})
    started = []

    class _Client:
        def __init__(self, session_path, api_id, api_hash):
            self.path = Path(session_path + '.session')

        async def connect(self):
            started.append('connect')

        async def start(self, bot_token=None):
            started.append(bot_token)
            if not token_is_good:
                raise ValueError("the token was refused")
            self.path.write_bytes(b'the second bot')

        async def get_me(self):
            return types.SimpleNamespace(username='second_bot', first_name='Second', id=2)

        async def disconnect(self):
            started.append('disconnected')

    monkeypatch.setattr(auth, 'SESSION_DIR', sessions)
    monkeypatch.setattr(auth, '_get_settings', lambda: {'api_id': '1', 'api_hash': 'hash-not-real'})
    monkeypatch.setattr(auth, '_get_state', lambda: state)
    monkeypatch.setattr('core.credentials_manager.credentials', _manager())     # a bot's token goes to the store (4-9f)
    monkeypatch.setattr('core.plugin_settings.home', lambda: HOME)             # ... under this data folder's id
    monkeypatch.setattr('telethon.TelegramClient', _Client)
    monkeypatch.setitem(sys.modules, 'plugins.telegram.daemon',
                        types.SimpleNamespace(_loop=None, _connect_single=None, list_connected=lambda: [],
                                              get_client=lambda name: None, _clients={}))
    if phone:
        result = asyncio.run(auth.start_auth(body={'phone': phone, 'account_name': name}))
    else:
        result = asyncio.run(auth.start_bot_auth(body={'bot_token': 'second-token-not-real', 'account_name': name}))
    return result, state, sessions / 'helper.session', started


def test_a_telegram_bot_under_a_taken_name_is_refused(tmp_path, monkeypatch, files):
    result, state, session, started = _telegram(tmp_path, monkeypatch, token_is_good=True)
    assert result.get('error') and not started, "the new token was tried against the first bot's session"
    assert state.data['accounts']['helper']['bot_token'] == 'first-token-not-real'
    assert session.read_bytes() == b'the first bot'


def test_a_refused_telegram_token_leaves_the_first_bots_session(tmp_path, monkeypatch, files):
    result, state, session, _started = _telegram(tmp_path, monkeypatch, token_is_good=False)
    assert result.get('error')
    assert session.exists() and session.read_bytes() == b'the first bot'
    assert state.data['accounts']['helper']['bot_token'] == 'first-token-not-real'


def test_a_telegram_phone_account_under_a_taken_name_is_refused_before_a_code_is_sent(tmp_path, monkeypatch, files):
    """The same for the phone flow: its login would be moved over the first
    account's session when the code was confirmed. Replacing is Remove, then Add."""
    result, state, session, started = _telegram(tmp_path, monkeypatch, token_is_good=True, phone='+15550100')
    assert 'already exists' in result.get('error', '') and not started
    assert state.data['accounts']['helper']['bot_token'] == 'first-token-not-real'
    assert session.read_bytes() == b'the first bot'


def test_a_session_file_alone_takes_the_name(tmp_path, monkeypatch):
    """A client account can be a session file with no saved row (the list
    shows those too): its name is taken all the same."""
    auth = _by_path('core/plugins/telegram/routes/auth.py', '_seam_telegram_auth')
    sessions = tmp_path / 'telegram_sessions'
    sessions.mkdir()
    (sessions / 'phone.session').write_bytes(b'a client')
    monkeypatch.setattr(auth, 'SESSION_DIR', sessions)
    monkeypatch.setattr(auth, '_get_state', lambda: _State({}))
    assert 'already exists' in auth._taken('phone') and auth._taken('other') == ''


def test_a_telegram_bot_under_a_free_name_is_added_and_its_token_is_in_the_store_not_the_state(tmp_path, monkeypatch, files):
    import core.credentials_manager as cm
    from core import plugin_settings
    result, state, first_session, started = _telegram(tmp_path, monkeypatch, token_is_good=True, name='Second')
    assert result.get('status') == 'authenticated' and started == ['second-token-not-real', 'disconnected']
    assert 'bot_token' not in state.data['accounts']['second'] and state.data['accounts']['second']['type'] == 'bot'
    assert 'second-token-not-real' not in json.dumps(state.data)
    assert cm.credentials.get_kept(_token_at('second')) == 'second-token-not-real'
    assert plugin_settings.account_secret('telegram', 'second', 'bot_token', state.data['accounts']['second']) == 'second-token-not-real'
    assert state.data['accounts']['helper']['bot_token'] == 'first-token-not-real'
    assert first_session.read_bytes() == b'the first bot'
    assert (first_session.parent / 'second.session').read_bytes() == b'the second bot'


def test_a_refused_token_under_a_free_name_cleans_up_only_its_own_session(tmp_path, monkeypatch, files):
    import core.credentials_manager as cm
    result, state, first_session, started = _telegram(tmp_path, monkeypatch, token_is_good=False, name='Second')
    assert result.get('error') and 'second' not in state.data['accounts']
    assert first_session.read_bytes() == b'the first bot'
    assert started == ['second-token-not-real', 'disconnected'], \
        "the client of a failed login is closed before its session file is removed (Windows cannot remove an open one)"
    assert cm.credentials.get_kept(_token_at('second')) is None


def test_a_bot_whose_token_cannot_be_stored_is_not_added(tmp_path, monkeypatch, files):
    """Never the plugin's state as a fallback: the bot is not added, its
    session is cleaned up, and the person is told why."""
    import core.credentials_manager as cm
    with patch.object(cm._KeptFile, 'save', lambda self: False):         # the kept secrets' own file refuses
        result, state, first_session, started = _telegram(tmp_path, monkeypatch, token_is_good=True, name='Second')
    assert 'encrypted store' in result.get('error', '') and 'second' not in state.data['accounts']
    assert not (first_session.parent / 'second.session').exists() and first_session.read_bytes() == b'the first bot'
    assert 'not-real' not in json.dumps(state.data).replace('first-token-not-real', '')


def test_a_bot_can_have_any_name_the_page_allows(tmp_path, monkeypatch, files):
    """Its token is kept under this data folder's id, where a name is only a
    table key (the first cut refused a leading underscore or an accent)."""
    import core.credentials_manager as cm
    for i, name in enumerate(('_under', '-dash', 'caf\u00e9')):
        folder = tmp_path / f'try{i}'
        folder.mkdir()
        result, state, _session, _started = _telegram(folder, monkeypatch, token_is_good=True, name=name)
        assert result.get('status') == 'authenticated', (name, result)
        assert cm.credentials.get_kept(_token_at(result['account_name'])) == 'second-token-not-real'


def test_a_failed_add_never_removes_a_token_it_did_not_store(tmp_path, monkeypatch, files):
    """A token already kept under the name (a bot removed while the store
    could not be changed) is not this attempt's to delete when the new token
    is refused; and a good add simply replaces it."""
    import core.credentials_manager as cm
    for i, good in enumerate((False, True)):
        folder = tmp_path / f'try{i}'
        folder.mkdir()
        store = _manager()
        assert store.keep({_token_at('second'): 'left-from-before-not-real'})
        with patch('test_credentials_before_the_seam._manager', lambda: store):
            result, state, _session, started = _telegram(folder, monkeypatch, token_is_good=good, name='Second')
        if good:
            assert result.get('status') == 'authenticated' and store.get_kept(_token_at('second')) == 'second-token-not-real'
        else:
            assert result.get('error') and store.get_kept(_token_at('second')) == 'left-from-before-not-real'


def test_removing_a_telegram_bot_takes_its_token_out_of_the_store_and_a_client_takes_nothing(tmp_path, monkeypatch, files):
    auth = _by_path('core/plugins/telegram/routes/auth.py', '_seam_telegram_auth')
    sessions = tmp_path / 'telegram_sessions'
    sessions.mkdir()
    store = _manager()
    monkeypatch.setattr('core.credentials_manager.credentials', store)
    monkeypatch.setattr('core.plugin_settings.home', lambda: HOME)
    monkeypatch.setattr(auth, 'SESSION_DIR', sessions)
    monkeypatch.setitem(sys.modules, 'plugins.telegram.daemon',
                        types.SimpleNamespace(get_client=lambda name: None, _clients={}))
    state = _State({'mine': {'type': 'bot'}, 'phone': {'type': 'client'}})
    monkeypatch.setattr(auth, '_get_state', lambda: state)
    assert store.keep({_token_at('mine'): 'mine-not-real', _token_at('phone'): 'not-a-bots-not-real',
                       _token_at('never-here'): 'someone-elses-not-real'})
    assert asyncio.run(auth.delete_account(name='mine'))['status'] == 'deleted'
    assert store.get_kept(_token_at('mine')) is None and 'mine' not in state.data['accounts']
    for name in ('phone', 'never-here'):
        assert asyncio.run(auth.delete_account(name=name))['status'] == 'deleted'
    assert store.get_kept(_token_at('phone')) == 'not-a-bots-not-real'
    assert store.get_kept(_token_at('never-here')) == 'someone-elses-not-real'


def test_a_bot_whose_row_could_not_be_saved_leaves_no_token_and_no_row(tmp_path, monkeypatch, files):
    """After the token is stored, the plugin's state fails to write: the bot
    is not half-added (a listed bot with no token that can never connect)."""
    import core.credentials_manager as cm
    import core.plugin_loader as pl
    folder, sessions = tmp_path / 'plugin_state', tmp_path / 'telegram_sessions'
    folder.mkdir()
    sessions.mkdir()
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', folder)
    state = pl.PluginState('telegram')
    state.save('accounts', {'helper': {'type': 'bot', 'username': 'first_bot'}})

    class _Client:
        def __init__(self, session_path, api_id, api_hash):
            self.path = Path(session_path + '.session')

        async def start(self, bot_token=None):
            self.path.write_bytes(b'the third bot')

        async def get_me(self):
            return types.SimpleNamespace(username='third_bot', first_name='Third', id=3)

        async def disconnect(self):
            pass
    auth = _by_path('core/plugins/telegram/routes/auth.py', '_seam_telegram_auth')
    monkeypatch.setattr(auth, 'SESSION_DIR', sessions)
    monkeypatch.setattr(auth, '_get_settings', lambda: {'api_id': '1', 'api_hash': 'hash-not-real'})
    monkeypatch.setattr(auth, '_get_state', lambda: state)
    monkeypatch.setattr('core.credentials_manager.credentials', _manager())
    monkeypatch.setattr('core.plugin_settings.home', lambda: HOME)
    monkeypatch.setattr('telethon.TelegramClient', _Client)
    with patch.object(state, '_save', side_effect=OSError('disk full')):
        result = asyncio.run(auth.start_bot_auth(body={'bot_token': 'third-token-not-real', 'account_name': 'third'}))
    assert 'disk full' in result.get('error', '')
    assert sorted(state.get('accounts')) == ['helper'], "the row stayed in memory"
    assert cm.credentials.get_kept(_token_at('third')) is None, "the token stayed in the store"
    assert not (sessions / 'third.session').exists()
