"""credentials.json before the seam: what every reader answers, and that reading writes nothing.

Rung 4 puts one seam under the credentials manager (a section is asked for
THROUGH a person: `of(person)`), then gives the shared sections an owner
(tmp/v3/RUNG4-RECON.md, 4C). For the one person nothing may change: every
getter answers what it answers today, a boot does not rewrite the file, and a
read never writes.

This file fills a manager through its own setters (every section, two accounts
where a section has scopes), then:

  1. lists every public reader of the class. A new `get_`/`list_`/`has_` fails
     here until it is on the list: the list is what the seam must cover.
  2. checks a second manager on the same files (a boot) answers every reader
     exactly as the first did, and that the file is byte for byte the same
     after the boot and after all of those reads.

Nothing here is a real secret, and the manager lives in a temp folder.
"""
from unittest.mock import patch

import pytest

SCOPED = ('default', 'work')


@pytest.fixture
def files(tmp_path):
    with patch('core.credentials_manager.CREDENTIALS_FILE', tmp_path / 'credentials.json'), \
         patch('core.credentials_manager.SCRAMBLE_SALT_FILE', tmp_path / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', tmp_path):
        yield tmp_path


def _manager():
    from core.credentials_manager import CredentialsManager
    return CredentialsManager()


def _fill(m):
    assert m.set_llm_api_key('claude', 'llm-key-not-real')
    assert m.set_service_api_key('elevenlabs', 'service-key-not-real')
    assert m.set_socks_credentials('proxyuser', 'proxy-pass-not-real')
    assert m.set_ha_token('ha-token-not-real')
    assert m.set_backup_password('backup-pass-not-real')
    assert m.set_offsite_account('https://vault.example', 'tenant-1', 'offsite-key-not-real')
    assert m.set_email_account('default', 'one@example.com', 'app-pass-not-real')
    assert m.set_email_oauth_account('work', 'two@example.com', 'imap.example.com', 'smtp.example.com', 993, 587,
                                     'client-id', 'client-secret-not-real', 'tenant', 'refresh-not-real')
    assert m.set_twilio_account('default', 'sip.example.com', 'sipuser', 'sip-pass-not-real', number='+15550100')
    assert m.set_twilio_account('work', 'sip2.example.com', 'sipuser2', 'sip-pass-2-not-real', chat='calls')
    assert m.set_discord_account('helper', token='discord-token-not-real', bot_name='Helper', bot_id='42', created_at=1.0)
    assert m.set_plugin_account('social', 'page/one', fields={'page_id': '1'}, secrets={'token': 'social-token-not-real'})
    assert m.set_plugin_account('telegram', 'default', fields={'phone': '+15550101'}, secrets={'session': 'session-not-real'})
    assert m.set_bitcoin_wallet('default', 'wif-not-real', label='Pocket')
    assert m.set_gcal_account('default', 'gcal-client', 'gcal-secret-not-real', refresh_token='gcal-refresh-not-real')
    assert m.set_gcal_account('work', 'gcal-client-2', 'gcal-secret-2-not-real', refresh_token='gcal-refresh-2-not-real', label='Work')
    assert m.set_github_account('default', 'octo', 'pat-not-real', label='Mine')
    assert m.set_plugin_secret('elevenlabs', 'api_key', 'plugin-setting-not-real')
    assert m.set_ssh_servers([{'name': 'box', 'host': 'box.example', 'user': 'me', 'port': 22, 'key_path': ''}])


# every public reader -> the argument lists it is asked with here
READERS = {
    'backup_password_status': [()], 'get_backup_password': [()], 'has_backup_password': [()],
    'get_offsite_account': [()], 'has_offsite_account': [()],
    'get_llm_api_key': [('claude',), ('nobody',)], 'has_llm_api_key': [('claude',), ('nobody',)],
    'has_stored_api_key': [('claude',), ('nobody',)], 'get_api_key_source': [('claude',), ('nobody',)],
    'get_env_var_name': [('claude',)], 'has_env_api_key': [('nobody',)],
    'get_service_api_key': [('elevenlabs',), ('nothing',)],
    'get_socks_credentials': [()], 'has_socks_credentials': [()],
    'get_ha_token': [()], 'has_ha_token': [()],
    'get_email_account': [(s,) for s in SCOPED + ('nobody',)], 'has_email_account': [(s,) for s in SCOPED + ('nobody',)],
    'list_email_accounts': [()], 'get_email_credentials': [()], 'has_email_credentials': [()],
    'get_twilio_account': [(s,) for s in SCOPED + ('nobody',)], 'list_twilio_accounts': [()],
    'get_discord_account': [('helper',), ('nobody',)], 'list_discord_accounts': [()],
    'get_plugin_account': [('social', 'page/one'), ('telegram', 'default'), ('social', 'nobody')],
    'has_plugin_account': [('social', 'page/one'), ('social', 'nobody')],
    'list_plugin_accounts': [('social',), ('telegram',), ('nothing',)],
    'get_plugin_account_secret': [('social', 'page/one', 'token'), ('social', 'page/one', 'nothing'), ('social', 'nobody', 'token')],
    'get_plugin_secret': [('elevenlabs', 'api_key'), ('elevenlabs', 'nothing'), ('nobody', 'api_key')],
    'get_plugin_secrets': [('elevenlabs',), ('nobody',)],
    'get_bitcoin_wallet': [('default',), ('nobody',)], 'has_bitcoin_wallet': [('default',), ('nobody',)],
    'list_bitcoin_wallets': [()],
    'get_gcal_account': [(s,) for s in SCOPED + ('nobody',)], 'has_gcal_account': [(s,) for s in SCOPED + ('nobody',)],
    'get_gcal_tokens_snapshot': [('default',), ('nobody',)], 'list_gcal_accounts': [()],
    'get_github_account': [('default',), ('nobody',)], 'has_github_account': [('default',), ('nobody',)],
    'list_github_accounts': [()],
    'get_ssh_servers': [()], 'get_ssh_server': [('box',), ('nobody',)],
    'get_masked_summary': [()],
}


def _answers(m):
    return {f"{name}{args}": getattr(m, name)(*args) for name, calls in sorted(READERS.items()) for args in calls}


def test_every_public_reader_is_on_the_list():
    from core.credentials_manager import CredentialsManager
    have = {n for n in dir(CredentialsManager) if n.startswith(('get_', 'list_', 'has_'))} | {'backup_password_status'}
    assert have == set(READERS), (f"a new reader the seam must cover (add it here with its arguments): "
                                  f"{sorted(have - set(READERS))}; gone: {sorted(set(READERS) - have)}")


def test_the_fill_reaches_every_section_so_the_answers_mean_something(files):
    m = _manager()
    _fill(m)
    answers = _answers(m)
    empty = sorted(k for k, v in answers.items()
                   if not v and 'nobody' not in k and 'nothing' not in k and not k.startswith('has_env_api_key'))
    assert not empty, f"these readers answered nothing: the fill above no longer reaches them: {empty}"
    assert answers["get_twilio_account('work',)"]['chat'] == 'calls'
    assert answers["get_plugin_account('social', 'page/one')"]['secrets'] == {'token': 'social-token-not-real'}


def test_a_boot_answers_every_reader_the_same_and_writes_nothing(files):
    first = _manager()
    _fill(first)
    path = files / 'credentials.json'
    written = path.read_bytes()
    before = _answers(first)
    assert path.read_bytes() == written, "a read wrote to the file"

    second = _manager()                                  # a boot: the same files, a new manager
    assert path.read_bytes() == written, "a boot rewrote the file"
    after = _answers(second)
    assert after == before
    assert path.read_bytes() == written, "a read after the boot wrote to the file"


# Every value typed into _fill ends in 'not-real', so a secret that sits in the
# file as it was typed can be found by that.
PLAIN_TODAY = {'llm.claude.api_key', 'services.elevenlabs.api_key', 'socks.password', 'homeassistant.token'}


def _typed_as_is(node, path=''):
    if isinstance(node, dict):
        return {p for k, v in node.items() for p in _typed_as_is(v, f'{path}.{k}' if path else k)}
    if isinstance(node, list):
        return {p for i, v in enumerate(node) for p in _typed_as_is(v, f'{path}[{i}]')}
    return {path} if isinstance(node, str) and 'not-real' in node else set()


def test_which_secrets_sit_in_the_file_as_they_were_typed(files):
    """Pinned as it is, not as it should be. The four oldest sections (LLM
    keys, service keys, the SOCKS password, the Home Assistant token) are
    written PLAIN; everything newer is scrambled with the machine's key. The
    file is 0600 in the OS user's config folder and is in no backup on a
    normal install, so this is a known weakness and not a leak. What this test
    is for: a section added later must not join the plain ones by accident,
    and whoever scrambles these four removes them from the set."""
    import json
    m = _manager()
    _fill(m)
    data = json.loads((files / 'credentials.json').read_text(encoding='utf-8'))
    assert _typed_as_is(data) == PLAIN_TODAY
