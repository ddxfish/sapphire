"""Credentials, before rung 4-9 changes anything (written 2026-12-07, tests only).

tests/test_credentials_parity.py pins the manager's own readers. This file
pins what that one does not reach, so each leg of 4-9 has a tripwire:

  1. Asking for accounts through a ROUTE writes nothing: the file is the same
     file (not only the same bytes) after every GET.
  2. Four things that are wrong today with one person, each written as the
     RIGHT behaviour and marked as expected to fail. The leg that fixes one
     removes its mark; a mark left on a fixed thing fails loudly (strict).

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


# ── 2. wrong today, with one person ──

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


@pytest.mark.xfail(strict=True, reason="known 2026-12-07: the phone account's save page writes '' over a REST "
                                       "secret it could not read; rung 4-9c")
def test_saving_a_phone_account_never_blanks_a_secret_it_could_not_read(files):
    """The page sends an empty secret to mean "keep the one you have". The
    route reads the one it has with the lenient reader, which answers '' for
    a value that will not decrypt, and saves that."""
    m = _manager()
    assert m.set_twilio_account('default', 'sip.example.com', 'sipuser', 'sip-pass-not-real',
                                account_sid='AC-not-real', auth_token='rest-secret-not-real')
    path = files / 'credentials.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    data['twilio_accounts']['default']['auth_token'] = 'enc:this-will-not-decrypt'
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')

    routes = _by_path('core/plugins/twilio-voice/routes/accounts.py', '_seam_twilio_accounts')
    routes.save_account(body={'scope': 'default', 'sip_domain': 'sip.example.com', 'sip_user': 'sipuser',
                              'greeting': 'hello'}, credentials=m)
    after = json.loads(path.read_text(encoding='utf-8'))['twilio_accounts']['default']
    assert after['auth_token'] == 'enc:this-will-not-decrypt', "the stored secret was written over"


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


@pytest.mark.xfail(strict=True, reason="known 2026-12-07: after an unreadable load the device secret store "
                                       "saves over the file; rung 4-9c")
def test_a_device_secret_file_that_cannot_be_read_is_never_written_over(ds):
    mod, path, _mgr = ds
    broken = '{"devices": {"desk": {"ssh.password": "enc:keep-me",}}}'
    path.write_text(broken, encoding='utf-8')
    mod.reload()
    assert mod.put('desk', 'ssh.password', 'a-new-one-not-real') is False
    assert path.read_text(encoding='utf-8') == broken


@pytest.mark.xfail(strict=True, reason="known 2026-12-07: the device secret store reads its file once; another "
                                       "Sapphire's saved secret is wiped by the next save here; rung 4-9c")
def test_a_device_secret_saved_by_another_sapphire_survives_a_save_here(ds):
    mod, path, mgr = ds
    assert mod.put('desk', 'ssh.password', 'one-not-real')
    data = json.loads(path.read_text(encoding='utf-8'))
    data['devices']['porch'] = {'ipcam.password': mgr.scramble('two-not-real')}
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')       # the other install's save
    assert mod.put('desk', 'ssh.key', 'three-not-real')
    assert 'porch' in json.loads(path.read_text(encoding='utf-8'))['devices']
    assert mod.resolve('porch').get('ipcam.password') == 'two-not-real'


# Telegram: adding a bot under a name that is taken

class _State:
    def __init__(self, accounts):
        self.data = {'accounts': accounts}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def update_with_lock(self, key, fn, default=None):
        self.data[key] = fn(self.data.get(key, default))


def _telegram(tmp_path, monkeypatch, token_is_good):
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

        async def start(self, bot_token=None):
            started.append(bot_token)
            if not token_is_good:
                raise ValueError("the token was refused")
            self.path.write_bytes(b'the second bot')

        async def get_me(self):
            return types.SimpleNamespace(username='second_bot', first_name='Second', id=2)

        async def disconnect(self):
            pass

    monkeypatch.setattr(auth, 'SESSION_DIR', sessions)
    monkeypatch.setattr(auth, '_get_settings', lambda: {'api_id': '1', 'api_hash': 'hash-not-real'})
    monkeypatch.setattr(auth, '_get_state', lambda: state)
    monkeypatch.setattr('telethon.TelegramClient', _Client)
    monkeypatch.setitem(sys.modules, 'plugins.telegram.daemon',
                        types.SimpleNamespace(_loop=None, _connect_single=None, list_connected=lambda: []))
    result = asyncio.run(auth.start_bot_auth(body={'bot_token': 'second-token-not-real', 'account_name': 'Helper'}))
    return result, state, sessions / 'helper.session', started


@pytest.mark.xfail(strict=True, reason="known 2026-12-07: a second Telegram bot under a taken name replaces the "
                                       "first one's token and session; rung 4-9c")
def test_a_telegram_bot_under_a_taken_name_is_refused(tmp_path, monkeypatch):
    result, state, session, started = _telegram(tmp_path, monkeypatch, token_is_good=True)
    assert result.get('error') and not started, "the new token was tried against the first bot's session"
    assert state.data['accounts']['helper']['bot_token'] == 'first-token-not-real'
    assert session.read_bytes() == b'the first bot'


@pytest.mark.xfail(strict=True, reason="known 2026-12-07: a refused token under a taken name deletes the first "
                                       "bot's session file; rung 4-9c")
def test_a_refused_telegram_token_leaves_the_first_bots_session(tmp_path, monkeypatch):
    result, state, session, _started = _telegram(tmp_path, monkeypatch, token_is_good=False)
    assert result.get('error')
    assert session.exists() and session.read_bytes() == b'the first bot'
    assert state.data['accounts']['helper']['bot_token'] == 'first-token-not-real'
