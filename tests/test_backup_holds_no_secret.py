"""No backup holds a credential, or a secret that was moved to the credential store (v3 rung 4-9g).

Krem's vote 9 (2026-12-06): credentials and plugin secrets OUT of backups.
Rung 4-9f moved what plugins and tasks kept in plain text under user/ into
the store. This file is the proof at the far end: a real archive, made by the
real backup, searched byte by byte.

It also pins what the Backups page may say. "Your keys are not in a backup"
is true where the config folder is outside user/. Where it is inside (the
managed image), the page is told so and says the opposite.

Nothing here is a real secret, and every file lives in a temp folder.
"""
import io
import json
import tarfile
import threading
from unittest.mock import patch

import pytest

import core.api_fastapi  # noqa: F401  (import order)
import core.backup as B
import core.credentials_manager as cm
import core.plugin_loader as pl
from core import plugin_settings as ps

HOME = 'f' * 32
SECRETS = {
    'plugin setting': 'eleven-key-not-real',
    'bot token': 'bot-token-not-real',
    'app password': 'wp-pass-not-real',
    'webhook secret': 'hook-secret-not-real',
    'phone passphrase': 'alligator3-not-real',
    'old sip password': 'old-sip-not-real',
    'llm key': 'llm-key-not-real',
    'mail password': 'mail-pass-not-real',
    'old discord token': 'discord-token-not-real',
    'a secret inside a setting': 'gateway-header-not-real',
}
# What a backup still holds after every move, and is SAID to hold (the Backups
# page, docs/BACKUPS.md "What a backup can still let someone do"): a secret the
# person wrote into an ordinary setting. Whoever moves those takes it off this list.
STILL_IN = ['a secret inside a setting']
SCHEMA = [{'key': 'api_key', 'type': 'password', 'default': ''}, {'key': 'model', 'type': 'select', 'default': 'fast'}]


def _lived_in(user):
    """A data folder as a version before 4-9f left it: every one of those
    secrets in plain text, in the files that kept them."""
    (user / 'webui' / 'plugins').mkdir(parents=True)
    (user / 'continuity').mkdir()
    (user / 'person-id.json').write_text(json.dumps({'v': 1, 'id': HOME}), encoding='utf-8')
    (user / 'settings.json').write_text(json.dumps({'llm': {'LLM_CUSTOM_PROVIDERS': {'gateway': {
        'base_url': 'https://gw.example/v1', 'extra_headers': json.dumps({'X-Gateway-Key': SECRETS['a secret inside a setting']})}}}}),
        encoding='utf-8')
    # the Discord plugin's old database, kept aside after its import with the bot's token still in it
    import sqlite3
    (user / 'plugin_state' / 'discord').mkdir(parents=True)
    conn = sqlite3.connect(user / 'plugin_state' / 'discord' / 'discord.sqlite3.imported')
    conn.execute('CREATE TABLE accounts (name TEXT PRIMARY KEY, token TEXT NOT NULL, bot_name TEXT, bot_id TEXT, created_at REAL)')
    conn.execute('INSERT INTO accounts VALUES (?, ?, ?, ?, ?)', ('helper', SECRETS['old discord token'], 'Helper', '42', 1.0))
    conn.commit()
    conn.close()
    (user / 'webui' / 'plugins' / 'elevenlabs.json').write_text(
        json.dumps({'api_key': SECRETS['plugin setting'], 'model': 'slow'}), encoding='utf-8')
    (user / 'webui' / 'plugins' / 'twilio-voice.json').write_text(
        json.dumps({'sip_domain': 'sip.example.com', 'sip_user': 'u', 'sip_pass': SECRETS['old sip password']}), encoding='utf-8')
    (user / 'plugin_state' / 'telegram.json').write_text(
        json.dumps({'accounts': {'helper': {'type': 'bot', 'bot_token': SECRETS['bot token']}}}), encoding='utf-8')
    (user / 'plugin_state' / 'wordpress.json').write_text(
        json.dumps({'accounts': {'blog': {'base_url': 'https://blog.example', 'username': 'w', 'app_password': SECRETS['app password']}}}),
        encoding='utf-8')
    (user / 'continuity' / 'tasks.json').write_text(json.dumps({'tasks': [
        {'id': 'hook-1', 'name': 'Orders', 'type': 'webhook', 'enabled': True, 'schedule': '0 9 * * *',
         'trigger_config': {'path': 'orders', 'method': 'POST', 'secret': SECRETS['webhook secret']}},
        {'id': 'phone-1', 'name': 'Line', 'type': 'daemon', 'enabled': True, 'schedule': '0 9 * * *',
         'trigger_config': {'source': 'twilio_call', 'allow_elevation': True, 'elevate_key': SECRETS['phone passphrase']}}]}),
        encoding='utf-8')


def _what_a_start_does(user, store, monkeypatch):
    """The moves a start of this version makes, each through its real code."""
    monkeypatch.setattr(ps, 'home', lambda: HOME)
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', user / 'plugin_state')
    assert ps.move_plaintext('elevenlabs', SCHEMA, user / 'webui' / 'plugins' / 'elevenlabs.json')['moved'] == ['api_key']
    for name, field in (('telegram', 'bot_token'), ('wordpress', 'app_password')):
        report = ps.move_state_plaintext(name, [{'table': 'accounts', 'field': field}], pl.PluginState(name))
        assert report['kept'] == {} and len(report['moved']) == 1
    # the phone plugin's own start (its legacy move and the cleanup after it)
    import importlib.util
    from core.paths import PROJECT_ROOT
    spec = importlib.util.spec_from_file_location('_archive_twilio_daemon', PROJECT_ROOT / 'core/plugins/twilio-voice/daemon.py')
    daemon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(daemon)
    phone_file = user / 'webui' / 'plugins' / 'twilio-voice.json'
    real_drop = ps.drop_from_file
    monkeypatch.setattr(ps, 'drop_from_file', lambda name, keys, path=phone_file: real_drop(name, keys, path=path))
    daemon._migrate_legacy_settings(json.loads(phone_file.read_text(encoding='utf-8')))
    assert store.get_twilio_account('default')['sip_pass'] == SECRETS['old sip password']
    # the Discord plugin's own start (its import long done: the store holds the token, the old file is cleaned)
    spec = importlib.util.spec_from_file_location('_archive_discord_accounts', PROJECT_ROOT / 'core/plugins/discord/accounts.py')
    discord_accounts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(discord_accounts)
    assert store.set_discord_account('helper', token=SECRETS['old discord token'], bot_name='Helper', bot_id='42', created_at=1.0)
    assert discord_accounts.DiscordAccounts(store=store, legacy_dir=user / 'plugin_state').scrub_imported() == 1
    from core.continuity.scheduler import ContinuityScheduler
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path, s._tasks, s._lock = user / 'continuity' / 'tasks.json', {}, threading.Lock()
    with patch('core.notify.notify'):
        s._load_tasks()
    assert store.set_llm_api_key('claude', SECRETS['llm key'])
    assert store.set_email_account('default', 'one@example.com', SECRETS['mail password'])
    return s


def _archive(user, tmp_path, monkeypatch):
    """A manual backup of `user`, as {member name: bytes}."""
    dest = tmp_path / 'backups'
    dest.mkdir(exist_ok=True)
    monkeypatch.setattr(B.backup_manager, 'user_dir', user)
    monkeypatch.setattr(B.backup_manager, 'backup_dir', dest)

    class Cfg:
        BACKUPS_EXCLUDE_PATTERNS = []
    monkeypatch.setattr(B, 'config', Cfg)
    name = B.backup_manager.create_backup('manual')
    assert name, "no backup was made"
    out = {}
    with tarfile.open(dest / name) as t:
        for m in t.getmembers():
            if m.isfile():
                out[m.name] = t.extractfile(m).read()
    (dest / name).unlink()
    return out


def _found(members):
    blob = b'\x00'.join(members.values())
    return sorted(what for what, value in SECRETS.items() if value.encode() in blob)


@pytest.fixture
def store(tmp_path, monkeypatch):
    def at(cfg):
        cfg.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(cm, 'CREDENTIALS_FILE', cfg / 'credentials.json')
        monkeypatch.setattr(cm, 'SCRAMBLE_SALT_FILE', cfg / '.scramble_salt')
        monkeypatch.setattr(cm, 'CONFIG_DIR', cfg)
        monkeypatch.setattr('core.setup.CONFIG_DIR', cfg)
        m = cm.CredentialsManager()
        monkeypatch.setattr(cm, 'credentials', m)
        return m
    return at


def test_a_backup_of_an_ordinary_install_holds_none_of_them(tmp_path, monkeypatch, store):
    user = tmp_path / 'user'
    user.mkdir()
    _lived_in(user)
    creds = store(tmp_path / 'config' / 'sapphire')            # outside user/, as on every desktop install
    before = _archive(user, tmp_path, monkeypatch)
    assert _found(before) == sorted(['app password', 'bot token', 'old sip password', 'phone passphrase', 'plugin setting',
                                     'webhook secret', 'old discord token'] + STILL_IN), \
        "the search itself: before the moves every one of them is in the archive"
    _what_a_start_does(user, creds, monkeypatch)
    after = _archive(user, tmp_path, monkeypatch)
    assert _found(after) == STILL_IN, "a secret is in the backup that the page does not say is there"
    assert 'user/plugin_state/discord/discord.sqlite3.imported' in after, "the old database itself is kept, without its token"
    names = set(after)
    assert 'user/person-id.json' in names, "the data folder's id is what the store's entries are filed under"
    assert not [n for n in names if n.endswith(('credentials.json', '.scramble_salt', '.scramble_identity',
                                                'device_secrets.json', 'api_tokens.json', 'secret_key', 'session_secret'))]
    assert {'user/webui/plugins/elevenlabs.json', 'user/plugin_state/telegram.json', 'user/plugin_state/wordpress.json',
            'user/continuity/tasks.json', 'user/webui/plugins/twilio-voice.json'} <= names, "the files themselves are still backed up"
    assert B.backup_manager.keys_are_archived() is False
    assert B.backup_manager.health_summary()['keys_in_backups'] is False


def test_a_backup_of_the_managed_image_holds_none_of_them_either(tmp_path, monkeypatch, store):
    """The managed image: XDG_CONFIG_HOME=/app/user/.config, so the config
    folder is INSIDE the data folder. Until rung 4-9h every archive there
    held the credential store and the salt that unscrambles it: every key
    in plain text for whoever held the file. The folder is on the privacy
    floor now (and a restore keeps the live one: tests/test_restore.py)."""
    user = tmp_path / 'user'
    user.mkdir()
    _lived_in(user)
    creds = store(user / '.config' / 'sapphire')
    _what_a_start_does(user, creds, monkeypatch)
    after = _archive(user, tmp_path, monkeypatch)
    assert not [n for n in after if '/.config/' in n or n.endswith('/.config')], "the config folder is in the archive"
    assert _found(after) == STILL_IN
    assert B.backup_manager.keys_are_archived() is False
    assert B.backup_manager.health_summary()['keys_in_backups'] is False


def test_the_page_would_be_told_if_a_config_folder_were_ever_archived_again(tmp_path, monkeypatch, store):
    """The flag is the page's own check, not a copy of the rule: with the
    floor taken away it says yes."""
    user = tmp_path / 'user'
    user.mkdir()
    store(user / '.config' / 'sapphire')
    monkeypatch.setattr(B.backup_manager, 'user_dir', user)
    monkeypatch.setattr(B, 'config', type('Cfg', (), {'BACKUPS_EXCLUDE_PATTERNS': []}))
    assert B.backup_manager.keys_are_archived() is False
    monkeypatch.setattr(B, '_privacy_excluded', lambda rel: False)
    assert B.backup_manager.keys_are_archived() is True


def test_the_page_says_what_is_and_is_not_in_a_backup():
    from core.paths import PROJECT_ROOT
    js = (PROJECT_ROOT / 'interfaces/web/static/views/settings-tabs/backup.js').read_text(encoding='utf-8')
    assert 'never backed up' not in js, "a promise the managed image and old archives do not keep"
    for said in ('Still inside a backup', 'Telegram sign-in sessions', 'plugin signing key', 'keys_in_backups',
                 'ARE inside every backup'):
        assert said in js, said
    doc = (PROJECT_ROOT / 'docs' / 'BACKUPS.md').read_text(encoding='utf-8')
    assert 'What a backup can still let someone do' in doc and 'STILL IN ONE' in doc
    assert 'never in a backup' not in doc and 'never ride the backup' not in doc


def test_the_flag_the_page_reads_is_right_whatever_shape_the_exclude_setting_has(tmp_path, monkeypatch, store):
    """It asked the exclude rule with the raw setting. As one text ("*.log",
    which is the page's own example) that is a string, the rule walked it
    letter by letter, the "*" matched everything, and the page said "not
    included" on an install where every archive holds the keys."""
    user = tmp_path / 'user'
    user.mkdir()
    store(user / '.config' / 'sapphire')
    monkeypatch.setattr(B.backup_manager, 'user_dir', user)
    monkeypatch.setattr(B, '_privacy_excluded', lambda rel: False)      # as before 4-9h put the folder on the floor
    for patterns, archived in (([], True), ('*.log', True), ('*.log\nrag/*', True), (['*.log'], True),
                               (['*credentials.json'], True),           # the salt, the tokens and the login still ride
                               (['.config'], False), ('.config', False), (['.config/*'], False)):
        monkeypatch.setattr(B, 'config', type('Cfg', (), {'BACKUPS_EXCLUDE_PATTERNS': patterns}))
        assert B.backup_manager.keys_are_archived() is archived, patterns
