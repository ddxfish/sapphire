"""A plugin setting that is a secret is kept in the credential store (v3 rung 4-9f).

A plugin's settings are one JSON file under user/, and user/ is what every
backup carries: the ElevenLabs key and the Discord GIF key sat there in plain
text. The rule (core/plugin_settings.py): a setting the manifest marks as a
secret lives in the credential store, scrambled. The plugin is answered as
before, the page saves as before, and a plain copy still in a settings file
is moved at boot.

The move is the dangerous half: it removes the plain copy. So most of this
file is the move, and every way it must NOT remove it.

Nothing here is a real secret, and every file lives in a temp folder.
"""
import json
from unittest.mock import patch

import pytest

import core.api_fastapi  # noqa: F401  (import order)
import core.credentials_manager as cm
import core.plugin_loader as pl
from core import plugin_settings as ps
from core.plugin_loader import plugin_loader

SCHEMA = [
    {'key': 'api_key', 'type': 'password', 'default': ''},
    {'key': 'media.gif_api_key', 'type': 'password', 'default': ''},
    {'key': 'door_key', 'type': 'string', 'widget': 'password', 'default': ''},
    {'key': 'pem', 'type': 'textarea', 'secret': True, 'default': ''},
    {'key': 'model', 'type': 'select', 'default': 'fast'},
    {'key': 'voice_id', 'type': 'string', 'default': ''},
]
SECRET_KEYS = ['api_key', 'media.gif_api_key', 'door_key', 'pem']


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A credentials manager of the test's own, standing in for the house's."""
    cfg = tmp_path / 'config'
    cfg.mkdir()
    with patch('core.credentials_manager.CREDENTIALS_FILE', cfg / 'credentials.json'), \
         patch('core.credentials_manager.SCRAMBLE_SALT_FILE', cfg / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', cfg):
        m = cm.CredentialsManager()
        monkeypatch.setattr(cm, 'credentials', m)
        yield m


@pytest.fixture
def plug(store, temp_user_dir, tmp_path, monkeypatch):
    """A plugin called `secretplug` the loader and the routes both know, with
    its settings file in the temp user folder."""
    monkeypatch.setattr(pl, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setitem(plugin_loader._plugins, 'secretplug',
                        {'manifest': {'name': 'secretplug', 'capabilities': {'settings': SCHEMA}},
                         'enabled': False, 'loaded': False, 'path': tmp_path / 'secretplug', 'band': 'user'})
    return temp_user_dir / 'webui' / 'plugins' / 'secretplug.json'


def _on_disk(store):
    path = store._path
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


# ── the store ──

def test_a_plugin_secret_is_scrambled_and_the_section_exists_only_while_one_is_stored(store):
    assert 'plugin_secrets' not in _on_disk(store), "a file with none has no such section"
    assert store.get_plugin_secret('secretplug', 'api_key') is None and store.get_plugin_secrets('secretplug') == {}
    assert store.set_plugin_secret('secretplug', 'api_key', 'key-one-not-real')
    assert store.set_plugin_secret('secretplug', 'media.gif_api_key', 'gif-key-not-real')
    assert store.set_plugin_secret('other', 'api_key', 'other-key-not-real')
    raw = json.dumps(_on_disk(store))
    assert 'not-real' not in raw and _on_disk(store)['plugin_secrets']['secretplug']['api_key'].startswith('enc:')
    assert store.get_plugin_secrets('secretplug') == {'api_key': 'key-one-not-real', 'media.gif_api_key': 'gif-key-not-real'}
    assert store.get_plugin_secret('secretplug', 'api_key') == store.plugin_secret_on_disk('secretplug', 'api_key') == 'key-one-not-real'
    assert cm.CredentialsManager().get_plugin_secrets('secretplug') == store.get_plugin_secrets('secretplug'), "a boot"

    assert store.set_plugin_secret('secretplug', 'api_key', '') and store.get_plugin_secret('secretplug', 'api_key') is None
    assert store.forget_plugin_secrets('secretplug') and store.forget_plugin_secrets('never-had-any')
    assert _on_disk(store)['plugin_secrets'] == {'other': _on_disk(store)['plugin_secrets']['other']}
    assert store.set_plugin_secret('other', 'api_key', '')
    assert 'plugin_secrets' not in _on_disk(store)


def test_only_text_names_and_text_values_are_stored(store):
    for plugin, key in (('', 'api_key'), ('secretplug', ''), (None, 'k'), ('p', 5), ('p' * 201, 'k')):
        assert store.set_plugin_secret(plugin, key, 'v-not-real') is False
        assert store.get_plugin_secret(plugin, key) is None
    for value in (None, 0, False, [], {'a': 1}):
        assert store.set_plugin_secret('secretplug', 'api_key', value) is False
    assert store.set_plugin_secrets('secretplug', {}) is False and store.set_plugin_secrets('secretplug', None) is False
    assert 'plugin_secrets' not in _on_disk(store)
    # any name a manifest can carry is a table key here, never part of a path
    # (a stricter rule refused a third-party plugin's `API Key` on every save)
    for plugin, key in (('_under', '_token'), ('my-plugin', 'API Key'), ('p', 'bot:token'), ('p', '../x')):
        assert store.set_plugin_secret(plugin, key, 'v-not-real') and store.get_plugin_secret(plugin, key) == 'v-not-real'


def test_several_secrets_are_stored_in_one_write_or_not_at_all(store):
    assert store.set_plugin_secret('secretplug', 'api_key', 'one-not-real')
    before = store._path.read_bytes()
    assert store.set_plugin_secrets('secretplug', {'api_key': 'two-not-real', 'door_key': 7}) is False
    with patch.object(store, '_scramble', side_effect=[  # the second one cannot be scrambled
            'enc:fine', RuntimeError('no cryptography')]):
        assert store.set_plugin_secrets('secretplug', {'api_key': 'two-not-real', 'door_key': 'd-not-real'}) is False
    assert store._path.read_bytes() == before and store.get_plugin_secrets('secretplug') == {'api_key': 'one-not-real'}
    assert store.set_plugin_secrets('secretplug', {'api_key': '', 'door_key': 'd-not-real', 'pem': 'p-not-real'})
    assert store.get_plugin_secrets('secretplug') == {'door_key': 'd-not-real', 'pem': 'p-not-real'}


def test_the_read_back_uses_the_salt_that_is_on_disk_now_not_the_key_in_memory(store):
    """What the next start will read. A salt replaced or removed while this
    process runs still unscrambles everything HERE (the key is cached) and
    nothing after a restart: the move must find that out before it removes
    the plain copy, and must never make a new salt to do it."""
    assert store.set_plugin_secret('secretplug', 'api_key', 'key-not-real')
    salt = cm.SCRAMBLE_SALT_FILE
    kept = salt.read_bytes()
    assert store.plugin_secret_on_disk('secretplug', 'api_key') == 'key-not-real'
    salt.write_bytes(b'x' * 32)
    assert store.get_plugin_secret('secretplug', 'api_key') == 'key-not-real', "memory still reads it"
    with pytest.raises(cm.DecryptionError):
        store.plugin_secret_on_disk('secretplug', 'api_key')
    salt.unlink()
    with pytest.raises(cm.DecryptionError):
        store.plugin_secret_on_disk('secretplug', 'api_key')
    assert not salt.exists(), "the check made a new salt"
    salt.write_bytes(kept)
    assert store.plugin_secret_on_disk('secretplug', 'api_key') == 'key-not-real'


def test_a_save_that_fails_leaves_memory_as_the_file_is(store):
    assert store.set_plugin_secret('secretplug', 'api_key', 'kept-not-real')
    with patch.object(store, '_save', lambda: False):
        assert store.set_plugin_secret('secretplug', 'api_key', 'lost-not-real') is False
        assert store.set_plugin_secret('secretplug', 'door_key', 'lost-too-not-real') is False
        assert store.forget_plugin_secrets('secretplug') is False
    assert store.get_plugin_secrets('secretplug') == {'api_key': 'kept-not-real'}
    assert store.plugin_secret_on_disk('secretplug', 'api_key') == 'kept-not-real'


def test_a_secret_that_cannot_be_unscrambled_is_known_for_what_it_is(store, caplog):
    assert store.set_plugin_secret('secretplug', 'api_key', 'good-not-real')
    assert store.set_plugin_secret('secretplug', 'door_key', 'door-not-real')
    data = _on_disk(store)
    data['plugin_secrets']['secretplug']['api_key'] = 'enc:will-not-decrypt'
    store._path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(cm.DecryptionError):
        store.get_plugin_secret('secretplug', 'api_key')
    with pytest.raises(cm.DecryptionError):
        store.plugin_secret_on_disk('secretplug', 'api_key')
    caplog.clear()
    for _ in range(3):
        assert store.get_plugin_secrets('secretplug') == {'door_key': 'door-not-real'}
    said = [r for r in caplog.records if 'secretplug.api_key' in r.getMessage()]
    assert len(said) == 1, "a plugin's settings are read on every call: said once, not every time"


# ── which settings are secrets ──

def test_the_secret_settings_are_the_ones_the_page_draws_as_a_password_box():
    assert ps.secret_keys(SCHEMA) == SECRET_KEYS
    assert ps.secret_keys(None) == [] and ps.secret_keys([{'type': 'password'}, 'junk', {'key': 5, 'type': 'password'}]) == []
    assert ps.secret_keys([{'key': 'x', 'secret': 'yes'}, {'key': 'y', 'secret': False}]) == []


def test_every_shipped_plugins_password_settings_are_known():
    """What the rule takes out of the settings files of the plugins that ship
    today. A new one joins by being typed `password`; this list is so that it
    is seen when it does."""
    import glob
    from core.paths import PROJECT_ROOT
    found = {}
    for f in sorted(glob.glob(str(PROJECT_ROOT / 'core' / 'plugins' / '*' / 'plugin.json'))):
        m = json.loads(open(f, encoding='utf-8').read())
        keys = ps.secret_keys((m.get('capabilities') or {}).get('settings'))
        if keys:
            found[m['name']] = keys
    assert found == {'discord': ['media.gif_api_key'], 'elevenlabs': ['api_key'], 'telegram': ['api_hash']}


def test_every_shipped_plugins_state_secrets_are_known():
    import glob
    from core.paths import PROJECT_ROOT
    found = {}
    for f in sorted(glob.glob(str(PROJECT_ROOT / 'core' / 'plugins' / '*' / 'plugin.json'))):
        m = json.loads(open(f, encoding='utf-8').read())
        spec = ps.state_secrets((m.get('capabilities') or {}).get('state_secrets'))
        if spec:
            found[m['name']] = spec
    assert found == {'telegram': [('accounts', 'bot_token')]}


# ── reading: the plugin is answered as before ──

def test_a_plugin_reads_its_secret_from_the_store_as_if_it_were_in_the_file(plug, store):
    plug.write_text(json.dumps({'model': 'slow', 'api_key': ''}), encoding='utf-8')
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == ''
    assert store.set_plugin_secret('secretplug', 'api_key', 'stored-key-not-real')
    got = plugin_loader.get_plugin_settings('secretplug')
    assert got['api_key'] == 'stored-key-not-real' and got['model'] == 'slow' and got['voice_id'] == ''
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'slow', 'api_key': ''}, "a read wrote the file"


def test_a_manifest_default_never_wins_over_a_stored_secret(plug, store, client, monkeypatch):
    """A secret field whose manifest carries a default (a demo key, a
    placeholder): the default is not "what the file holds". Before this was
    told apart, a saved or moved key was answered as the DEFAULT from then on
    (scout hunt 2026-12-07)."""
    schema = [{'key': 'api_key', 'type': 'password', 'default': 'demo-key'}, {'key': 'model', 'type': 'select', 'default': 'fast'}]
    monkeypatch.setitem(plugin_loader._plugins['secretplug']['manifest']['capabilities'], 'settings', schema)
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'demo-key', "nothing stored: the default, as before"
    # moved from the file
    plug.write_text(json.dumps({'api_key': 'real-key-not-real'}), encoding='utf-8')
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'real-key-not-real'
    assert ps.move_plaintext('secretplug', schema, plug)['moved'] == ['api_key']
    assert plugin_loader.get_plugin_settings('secretplug') == {'api_key': 'real-key-not-real', 'model': 'fast'}
    # saved from the page
    c, csrf = client
    assert c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
                 json={'settings': {'api_key': 'typed-key-not-real'}}).status_code == 200
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'typed-key-not-real'
    # the file as the loader's seed step leaves it: the default written into it
    plug.write_text(json.dumps({'api_key': 'demo-key', 'model': 'fast'}), encoding='utf-8')
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'demo-key', \
        "a filled value in the FILE is still what the install was using"


def test_a_key_the_manifest_no_longer_marks_secret_is_still_answered_and_still_kept_out_of_the_file(plug, store, client, monkeypatch):
    """An update or a revert that changes a field's type. The store's copy is
    the only one: the plugin must go on being answered it, a save of it must
    go on landing in the store, and clearing it must clear it."""
    assert store.set_plugin_secret('secretplug', 'api_key', 'stored-key-not-real')
    plain = [{'key': 'api_key', 'type': 'string', 'default': ''}, {'key': 'model', 'type': 'select', 'default': 'fast'}]
    monkeypatch.setitem(plugin_loader._plugins['secretplug']['manifest']['capabilities'], 'settings', plain)
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'stored-key-not-real'
    c, csrf = client
    h = {'X-CSRF-Token': csrf}
    assert c.put('/api/webui/plugins/secretplug/settings', headers=h, json={'settings': {'api_key': 'new-not-real'}}).status_code == 200
    assert store.get_plugin_secret('secretplug', 'api_key') == 'new-not-real' and 'not-real' not in plug.read_text(encoding='utf-8')
    assert c.put('/api/webui/plugins/secretplug/settings', headers=h, json={'settings': {'api_key': ''}}).status_code == 200
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == '', "a cleared key came back from the store"


def test_a_plain_copy_still_in_the_file_wins_until_it_is_moved(plug, store):
    """It is what this install was using. (Two Sapphires under one OS user
    share the store: the other one's key must not replace this one's unasked.)"""
    assert store.set_plugin_secret('secretplug', 'api_key', 'the-other-installs-not-real')
    plug.write_text(json.dumps({'api_key': 'this-installs-not-real'}), encoding='utf-8')
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'this-installs-not-real'


def test_a_store_that_cannot_be_read_leaves_the_file_values(plug, store, monkeypatch):
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    monkeypatch.setattr(store, 'get_plugin_secrets', lambda name: (_ for _ in ()).throw(OSError('gone')))
    assert plugin_loader.get_plugin_settings('secretplug')['model'] == 'slow'


# ── saving ──

def test_a_saved_secret_goes_to_the_store_and_never_into_the_file(plug, store, client):
    c, csrf = client
    h = {'X-CSRF-Token': csrf}
    r = c.put('/api/webui/plugins/secretplug/settings', headers=h,
              json={'settings': {'api_key': 'typed-key-not-real', 'model': 'slow', 'pem': 'line one\nline two\n'}})
    assert r.status_code == 200, r.text[:300]
    assert r.json()['settings'] == {'api_key': 'typed-key-not-real', 'model': 'slow', 'pem': 'line one\nline two\n'}
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'slow'}
    assert 'not-real' not in plug.read_text(encoding='utf-8')
    assert store.get_plugin_secrets('secretplug') == {'api_key': 'typed-key-not-real', 'pem': 'line one\nline two\n'}
    got = c.get('/api/webui/plugins/secretplug/settings').json()['settings']
    assert got['api_key'] == 'typed-key-not-real' and got['model'] == 'slow', "the page still learns it is set"

    # a save that does not mention it keeps it; the page's "clear" removes it
    assert c.put('/api/webui/plugins/secretplug/settings', headers=h, json={'settings': {'model': 'fast'}}).status_code == 200
    assert store.get_plugin_secret('secretplug', 'api_key') == 'typed-key-not-real'
    assert c.put('/api/webui/plugins/secretplug/settings', headers=h, json={'settings': {'api_key': ''}}).status_code == 200
    assert store.get_plugin_secret('secretplug', 'api_key') is None
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == ''
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'fast'}


def test_a_save_takes_an_old_plain_copy_out_of_the_file_with_it(plug, store, client):
    c, csrf = client
    plug.write_text(json.dumps({'api_key': 'old-plain-not-real', 'model': 'slow'}), encoding='utf-8')
    assert c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
                 json={'settings': {'api_key': 'new-key-not-real'}}).status_code == 200
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'slow'}
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'new-key-not-real'


def test_a_secret_the_store_refuses_is_not_saved_anywhere(plug, store, client):
    """Never "saved" into the plain file instead: the save fails, with the
    store's own words when its file is the trouble."""
    c, csrf = client
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    before = plug.read_bytes()
    with patch.object(store, 'corrupt_error', "Your saved keys can't be read"):
        r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
                  json={'settings': {'api_key': 'typed-key-not-real', 'model': 'fast'}})
    assert r.status_code == 409 and "can't be read" in r.json()['detail']
    assert plug.read_bytes() == before, "the rest of the save went in without the key"
    assert store.get_plugin_secrets('secretplug') == {}


def test_a_secret_that_is_not_text_is_refused_and_a_token_is_never_answered_the_stored_one(plug, store, client):
    """An API token may save a plugin's settings and may not read them (the
    GET is a signed-in browser's). It is answered "what it sent, as stored":
    sent as null, a secret used to come back filled in from the store."""
    import core.routes.plugins as rp
    c, csrf = client
    assert store.set_plugin_secret('secretplug', 'api_key', 'stored-key-not-real')
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    before = plug.read_bytes()
    with patch.object(rp, 'token_caller', lambda request: True):
        for value in (None, 0, False, [], {'a': 1}):
            r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
                      json={'settings': {'api_key': value, 'model': 'fast'}})
            assert r.status_code == 409 and 'has to be text' in r.json()['detail'], (value, r.status_code)
            assert 'not-real' not in r.text
        for sent in ({}, {'model': 'fast'}, {'voice_id': 'v'}):
            r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf}, json={'settings': sent})
            assert r.status_code == 200 and 'not-real' not in r.text, sent
        r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf}, json={'settings': {'api_key': 'its-own-not-real'}})
        assert r.json()['settings'] == {'api_key': 'its-own-not-real'}, "what it sent, and nothing more"
    assert before != plug.read_bytes() and 'not-real' not in plug.read_text(encoding='utf-8')


def test_a_save_with_several_secrets_stores_all_of_them_or_none(plug, store, client):
    c, csrf = client
    assert store.set_plugin_secret('secretplug', 'api_key', 'old-not-real')
    r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
              json={'settings': {'api_key': 'new-not-real', 'door_key': 5, 'model': 'slow'}})
    assert r.status_code == 409
    assert store.get_plugin_secrets('secretplug') == {'api_key': 'old-not-real'} and not plug.exists()
    r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
              json={'settings': {'api_key': 'new-not-real', 'door_key': 'door-not-real', 'pem': '   '}})
    assert r.status_code == 200
    assert store.get_plugin_secrets('secretplug') == {'api_key': 'new-not-real', 'door_key': 'door-not-real'}


def test_what_the_plugin_is_told_after_a_save_has_the_secret(plug, store, monkeypatch):
    """Providers and daemons are handed the settings as they now are
    (on_settings_saved): a key missing there would read as "no key"."""
    import core.routes.plugins as rp
    told = []
    monkeypatch.setattr(rp, '_propagate_settings_change', lambda name, effective: told.append(dict(effective)))
    rp.patch_plugin_settings('secretplug', {'api_key': 'typed-key-not-real'})
    rp.patch_plugin_settings('secretplug', {'voice_id': 'v1'})
    assert told == [{'api_key': 'typed-key-not-real'}, {'api_key': 'typed-key-not-real', 'voice_id': 'v1'}]


def test_resetting_a_plugins_settings_forgets_its_secrets(plug, store, client):
    c, csrf = client
    assert store.set_plugin_secret('secretplug', 'api_key', 'typed-key-not-real')
    assert store.set_plugin_secret('other', 'api_key', 'stays-not-real')
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    assert c.delete('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf}).status_code == 200
    assert not plug.exists() and store.get_plugin_secrets('secretplug') == {}
    assert store.get_plugin_secrets('other') == {'api_key': 'stays-not-real'}


def test_a_reset_that_cannot_remove_the_keys_resets_nothing(plug, store, client):
    """It used to remove the file, leave the key and say "reset": the plugin
    went on being answered the old key."""
    c, csrf = client
    assert store.set_plugin_secret('secretplug', 'api_key', 'typed-key-not-real')
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    with patch.object(store, '_save', lambda: False):
        r = c.delete('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf})
    assert r.status_code == 409 and 'Nothing was reset' in r.json()['detail']
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'slow'}
    assert store.get_plugin_secret('secretplug', 'api_key') == 'typed-key-not-real'


def test_an_uninstall_says_when_the_keys_could_not_be_removed(store, caplog):
    assert store.set_plugin_secret('secretplug', 'api_key', 'typed-key-not-real')
    with patch.object(store, '_save', lambda: False):
        assert ps.forget('secretplug') is False
    assert ps.forget('secretplug') is True and store.get_plugin_secrets('secretplug') == {}


# ── the move ──

def _file(plug, **values):
    plug.write_text(json.dumps(values, indent=2), encoding='utf-8')


def test_a_plain_secret_in_the_file_is_moved_and_the_rest_of_the_file_is_as_it_was(plug, store):
    _file(plug, **{'api_key': 'plain-key-not-real', 'media.gif_api_key': 'plain-gif-not-real', 'model': 'slow',
                   'voice_id': 'v1', 'something_the_schema_does_not_know': [1, 2]})
    before = plugin_loader.get_plugin_settings('secretplug')
    report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert sorted(report['moved']) == ['api_key', 'media.gif_api_key'] and report['kept'] == {}
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'slow', 'voice_id': 'v1',
                                                            'something_the_schema_does_not_know': [1, 2]}
    assert 'not-real' not in plug.read_text(encoding='utf-8')
    assert store.get_plugin_secrets('secretplug') == {'api_key': 'plain-key-not-real', 'media.gif_api_key': 'plain-gif-not-real'}
    assert plugin_loader.get_plugin_settings('secretplug') == before, "the plugin is answered exactly as before the move"
    assert not [p.name for p in plug.parent.iterdir() if '.tmp' in p.name]

    # again: nothing to do, nothing written
    file_after, store_after = plug.read_bytes(), store._path.read_bytes()
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {}}
    assert plug.read_bytes() == file_after and store._path.read_bytes() == store_after


def test_nothing_is_moved_that_is_not_a_filled_secret(plug, store):
    _file(plug, api_key='', door_key='   ', pem=None, model='slow')
    before = plug.read_bytes()
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {}}
    assert plug.read_bytes() == before and 'plugin_secrets' not in _on_disk(store)
    plug.unlink()
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {}}
    assert ps.move_plaintext('secretplug', [{'key': 'model', 'type': 'select'}], plug) == {'moved': [], 'kept': {}}


def test_a_settings_file_that_cannot_be_read_is_left_alone(plug, store):
    for text in ('{"api_key": "plain-key-not-real",}', '["api_key"]'):
        plug.write_text(text, encoding='utf-8')
        assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {}}
        assert plug.read_text(encoding='utf-8') == text and 'plugin_secrets' not in _on_disk(store)


def test_a_move_stopped_between_its_two_steps_is_finished_by_the_next_one(plug, store):
    """Stored, then the process died before the file was rewritten: both
    copies exist. The store holding an EQUAL value means "done": the plain
    copy goes, and nothing is stored twice."""
    _file(plug, api_key='plain-key-not-real', model='slow')
    assert store.set_plugin_secret('secretplug', 'api_key', 'plain-key-not-real')
    held = _on_disk(store)['plugin_secrets']['secretplug']['api_key']
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': ['api_key'], 'kept': {}}
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'slow'}
    assert _on_disk(store)['plugin_secrets']['secretplug']['api_key'] == held, "an equal value was stored again"


def test_a_store_that_holds_a_different_value_is_never_written_over_and_the_plain_copy_stays(plug, store):
    """Two Sapphires under one OS user, each with its own key for the plugin:
    the first to boot moved its own. This one keeps using its own, in its
    file, and says so."""
    _file(plug, api_key='this-installs-not-real', model='slow')
    assert store.set_plugin_secret('secretplug', 'api_key', 'the-other-installs-not-real')
    before = plug.read_bytes()
    report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': [], 'kept': {'api_key': 'the store holds a different one'}}
    assert plug.read_bytes() == before
    assert store.get_plugin_secret('secretplug', 'api_key') == 'the-other-installs-not-real'
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'this-installs-not-real'


def test_a_store_value_that_cannot_be_read_is_not_taken_for_absent(plug, store):
    _file(plug, api_key='plain-key-not-real')
    assert store.set_plugin_secret('secretplug', 'api_key', 'something-not-real')
    data = _on_disk(store)
    data['plugin_secrets']['secretplug']['api_key'] = 'enc:will-not-decrypt'
    store._path.write_text(json.dumps(data), encoding='utf-8')
    before = plug.read_bytes()
    report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': [], 'kept': {'api_key': 'the store holds one it cannot read'}}
    assert plug.read_bytes() == before
    assert _on_disk(store)['plugin_secrets']['secretplug']['api_key'] == 'enc:will-not-decrypt', "it was written over"


@pytest.mark.parametrize('breakage, why', [
    ('save', 'the store could not be written'),
    ('corrupt', 'the store could not be written'),
    ('readback-other', 'it did not read back from the store'),
    ('readback-none', 'it did not read back from the store'),
    ('readback-raises', 'it did not read back from the store'),
])
def test_the_plain_copy_is_removed_only_after_the_store_read_it_back_equal(plug, store, breakage, why):
    """Every way the store can fail to hold it: the plain copy, which may be
    the only one, stays exactly where it is."""
    _file(plug, api_key='plain-key-not-real', model='slow')
    before = plug.read_bytes()
    stand_ins = {
        'save': patch.object(store, '_save', lambda: False),
        'corrupt': patch.object(store, 'corrupt_error', 'unreadable'),
        'readback-other': patch.object(store, 'plugin_secret_on_disk', lambda p, k: 'plain-key-not-real '),
        'readback-none': patch.object(store, 'plugin_secret_on_disk', lambda p, k: None),
        'readback-raises': patch.object(store, 'plugin_secret_on_disk', lambda p, k: (_ for _ in ()).throw(cm.DecryptionError('no'))),
    }
    with stand_ins[breakage]:
        report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': [], 'kept': {'api_key': why}}
    assert plug.read_bytes() == before
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'plain-key-not-real'
    # and with the trouble gone, the next run moves it
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': ['api_key'], 'kept': {}}
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'plain-key-not-real'


def test_a_salt_replaced_while_she_runs_stops_the_move(plug, store):
    """The key in memory still scrambles and unscrambles; the next start
    would read nothing. The plain copy stays."""
    store.scramble('warm: the key is in memory now')
    salt = cm.SCRAMBLE_SALT_FILE
    good = salt.read_bytes()
    salt.write_bytes(b'y' * 32)
    _file(plug, api_key='plain-key-not-real', model='slow')
    before = plug.read_bytes()
    report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': [], 'kept': {'api_key': 'it did not read back from the store'}}
    assert plug.read_bytes() == before
    salt.write_bytes(good)
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': ['api_key'], 'kept': {}}


def test_a_settings_file_that_cannot_be_rewritten_keeps_both_copies(plug, store):
    _file(plug, api_key='plain-key-not-real', model='slow')
    before = plug.read_bytes()
    with patch.object(ps, '_write', side_effect=OSError('read-only folder')):
        report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': [], 'kept': {'api_key': 'the settings file could not be rewritten'}}
    assert plug.read_bytes() == before and store.get_plugin_secret('secretplug', 'api_key') == 'plain-key-not-real'
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': ['api_key'], 'kept': {}}


def test_one_secret_that_cannot_move_does_not_hold_the_others_back(plug, store):
    _file(plug, api_key='this-installs-not-real', door_key='door-not-real', model='slow')
    assert store.set_plugin_secret('secretplug', 'api_key', 'the-other-installs-not-real')
    report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': ['door_key'], 'kept': {'api_key': 'the store holds a different one'}}
    assert json.loads(plug.read_text(encoding='utf-8')) == {'api_key': 'this-installs-not-real', 'model': 'slow'}


# ── the loader runs the move, and says when a secret had to stay ──

def test_the_loader_moves_a_plugins_secrets_and_tells_the_person_when_one_stays(plug, store):
    _file(plug, api_key='this-installs-not-real', door_key='door-not-real')
    assert store.set_plugin_secret('secretplug', 'api_key', 'the-other-installs-not-real')
    with patch('core.notify.notify') as said:
        plugin_loader._move_secret_settings('secretplug')
        plugin_loader._move_secret_settings('no-such-plugin')
    assert store.get_plugin_secret('secretplug', 'door_key') == 'door-not-real'
    (title, level, body), kw = said.call_args
    assert said.call_count == 1 and level == 'warning' and 'secretplug' in title
    assert 'api_key' in body and 'not-real' not in body, "the notice names the setting, never its value"
    assert kw['key'] == 'plugin-secret-kept:secretplug'


def test_the_boot_scan_and_a_late_load_both_run_the_move():
    from core.paths import PROJECT_ROOT
    src = (PROJECT_ROOT / 'core' / 'plugin_loader.py').read_text(encoding='utf-8')
    scan = src.split('    def scan(self')[1].split('    def _move_secret_settings')[0]
    assert 'for name in list(self._plugins):\n            self._move_secret_settings(name)' in scan
    assert '        self._move_secret_settings(name)            # a plugin installed or switched on after boot' in src, \
        "at the plugin's load, and NOT inside `if settings_schema:` (a plugin may have state secrets and no settings)"


def test_uninstalling_a_plugin_forgets_its_secrets():
    from core.paths import PROJECT_ROOT
    src = (PROJECT_ROOT / 'core' / 'plugin_loader.py').read_text(encoding='utf-8')
    assert 'settings_file.unlink(missing_ok=True)\n        if not plugin_settings.forget(name):' in src


def test_nothing_about_a_move_logs_a_value(plug, store, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    _file(plug, api_key='plain-key-not-real', door_key='this-installs-not-real')
    assert store.set_plugin_secret('secretplug', 'door_key', 'the-other-installs-not-real')
    with patch('core.notify.notify'):
        plugin_loader._move_secret_settings('secretplug')
    assert 'not-real' not in caplog.text


# ── the secret fields of a plugin's STATE (an account's token) ──

SPEC = [{'table': 'accounts', 'field': 'bot_token'}]


@pytest.fixture
def state(store, tmp_path, monkeypatch):
    """A plugin's own state object on a temp folder, as the loader hands it out."""
    folder = tmp_path / 'plugin_state'
    folder.mkdir()
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', folder)
    return pl.PluginState('botplug')


def _state_file(state):
    return json.loads(state._path.read_text(encoding='utf-8'))


def test_the_manifest_names_the_secret_fields_of_a_plugins_state():
    assert ps.state_secrets(SPEC) == [('accounts', 'bot_token')]
    assert ps.state_secrets(None) == [] and ps.state_secrets([{'table': 'accounts'}, 'junk', {'table': '', 'field': 'x'}]) == []


def test_an_accounts_secret_is_kept_in_the_store_and_read_back_by_the_plugin(store):
    assert ps.account_secret('botplug', 'helper', 'bot_token') == ''
    assert ps.keep_account_secret('botplug', 'helper', 'bot_token', 'token-not-real')
    assert 'not-real' not in store._path.read_text(encoding='utf-8')
    assert ps.account_secret('botplug', 'helper', 'bot_token') == 'token-not-real'
    assert ps.account_secret('botplug', 'helper', 'bot_token', {'type': 'bot'}) == 'token-not-real'
    assert ps.account_secret('botplug', 'helper', 'bot_token', {'bot_token': 'still-in-state-not-real'}) == 'still-in-state-not-real', \
        "a copy still in the plugin's state is what the install was using"
    assert store.get_plugin_account_secret('botplug', 'helper', 'bot_token') == 'token-not-real'
    assert store.get_plugin_account_secret('botplug', 'nobody', 'bot_token') is None
    assert ps.drop_account('botplug', 'helper') and ps.drop_account('botplug', 'helper'), "gone, and gone is fine"
    assert ps.account_secret('botplug', 'helper', 'bot_token') == ''


def test_keeping_a_secret_is_true_only_when_it_is_on_disk(store):
    with patch.object(store, '_save', lambda: False):
        assert ps.keep_account_secret('botplug', 'helper', 'bot_token', 'token-not-real') is False
    assert ps.keep_account_secret('botplug', 'Not A Store Name', 'bot_token', 'token-not-real') is False
    assert ps.keep_account_secret('botplug', 'helper', 'bot_token', None) is False
    with patch.object(store, 'plugin_account_secret_on_disk', lambda *a: 'something-else'):
        assert ps.keep_account_secret('botplug', 'helper', 'bot_token', 'token-not-real') is False


def test_a_token_in_a_plugins_state_is_moved_and_the_rest_of_the_state_is_as_it_was(state, store):
    state.save('accounts', {'helper': {'type': 'bot', 'bot_token': 'helper-token-not-real', 'username': 'h_bot'},
                            'phone': {'type': 'client', 'phone': '+15550100'},
                            'second': {'type': 'bot', 'bot_token': 'second-token-not-real'}})
    state.save('something_else', {'bot_token': 'not-in-the-table-not-real'})
    report = ps.move_state_plaintext('botplug', SPEC, state)
    assert sorted(report['moved']) == ['helper.bot_token', 'second.bot_token'] and report['kept'] == {}
    assert _state_file(state) == {'accounts': {'helper': {'type': 'bot', 'username': 'h_bot'},
                                               'phone': {'type': 'client', 'phone': '+15550100'},
                                               'second': {'type': 'bot'}},
                                  'something_else': {'bot_token': 'not-in-the-table-not-real'}}
    assert state.get('accounts') == _state_file(state)['accounts'], "the plugin's own object and its file agree"
    for name in ('helper', 'second'):
        assert ps.account_secret('botplug', name, 'bot_token', state.get('accounts')[name]) == f'{name}-token-not-real'
    # again: nothing to do, nothing written
    file_after, store_after = state._path.read_bytes(), store._path.read_bytes()
    assert ps.move_state_plaintext('botplug', SPEC, state) == {'moved': [], 'kept': {}}
    assert state._path.read_bytes() == file_after and store._path.read_bytes() == store_after
    # the plugin's NEXT save does not write the token back
    state.update_with_lock('accounts', lambda a: {**a, 'third': {'type': 'client'}}, default={})
    assert 'token-not-real' not in state._path.read_text(encoding='utf-8').replace('not-in-the-table-not-real', '')


@pytest.mark.parametrize('breakage, why', [
    ('save', 'the store could not be written'),
    ('different', 'the store holds a different one'),
    ('unreadable', 'the store holds one it cannot read'),
    ('readback', 'it did not read back from the store'),
    ('rewrite', 'the state file could not be rewritten'),
])
def test_a_state_token_is_removed_only_after_the_store_read_it_back_equal(state, store, breakage, why):
    state.save('accounts', {'helper': {'type': 'bot', 'bot_token': 'helper-token-not-real'}})
    before = state._path.read_bytes()
    stand_in = patch.object(store, '_save', lambda: False)
    if breakage == 'different':
        assert store.set_plugin_account('botplug', 'helper', secrets={'bot_token': 'another-installs-not-real'})
        stand_in = patch.object(store, 'corrupt_error', None)
    elif breakage == 'unreadable':
        assert store.set_plugin_account('botplug', 'helper', secrets={'bot_token': 'x-not-real'})
        data = json.loads(store._path.read_text(encoding='utf-8'))
        data['plugin_accounts']['botplug']['helper']['secrets']['bot_token'] = 'enc:will-not-decrypt'
        store._path.write_text(json.dumps(data), encoding='utf-8')
        stand_in = patch.object(store, 'corrupt_error', None)
    elif breakage == 'readback':
        stand_in = patch.object(store, 'plugin_account_secret_on_disk', lambda *a: None)
    elif breakage == 'rewrite':
        stand_in = patch.object(state, '_save', side_effect=OSError('read-only folder'))
    with stand_in:
        report = ps.move_state_plaintext('botplug', SPEC, state)
    assert report == {'moved': [], 'kept': {'helper.bot_token': why}}
    assert state._path.read_bytes() == before
    row = state.get('accounts')['helper']
    assert row.get('bot_token') == 'helper-token-not-real', "memory lost the token the file still has"
    assert ps.account_secret('botplug', 'helper', 'bot_token', row) == 'helper-token-not-real'


def test_an_account_name_the_store_does_not_take_keeps_its_token_where_it_is(state, store):
    state.save('accounts', {'_odd name': {'type': 'bot', 'bot_token': 'odd-token-not-real'},
                            'fine': {'type': 'bot', 'bot_token': 'fine-token-not-real'}})
    report = ps.move_state_plaintext('botplug', SPEC, state)
    assert report == {'moved': ['fine.bot_token'],
                      'kept': {'_odd name.bot_token': "the account's name is not one the encrypted store takes"}}
    assert _state_file(state)['accounts'] == {'_odd name': {'type': 'bot', 'bot_token': 'odd-token-not-real'}, 'fine': {'type': 'bot'}}


def test_a_token_changed_between_the_read_and_the_rewrite_is_not_removed(state, store):
    """The plugin replaced the token while the move was at the store: what
    is in the state now is not what was stored, so it stays."""
    state.save('accounts', {'helper': {'type': 'bot', 'bot_token': 'old-token-not-real'}})
    real = store.plugin_account_secret_on_disk

    def meanwhile(*a):
        state.update_with_lock('accounts', lambda acc: {'helper': {'type': 'bot', 'bot_token': 'new-token-not-real'}})
        return real(*a)
    with patch.object(store, 'plugin_account_secret_on_disk', meanwhile):
        ps.move_state_plaintext('botplug', SPEC, state)
    assert state.get('accounts')['helper']['bot_token'] == 'new-token-not-real'


def test_the_loader_moves_state_secrets_through_the_plugins_own_state_object(plug, store, tmp_path, monkeypatch):
    folder = tmp_path / 'plugin_state'
    folder.mkdir()
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', folder)
    monkeypatch.setattr(plugin_loader, '_plugin_state_cache', {})
    monkeypatch.setitem(plugin_loader._plugins['secretplug']['manifest']['capabilities'], 'state_secrets', SPEC)
    mine = plugin_loader.get_plugin_state('secretplug')
    mine.save('accounts', {'helper': {'type': 'bot', 'bot_token': 'helper-token-not-real'},
                           'Odd Name': {'type': 'bot', 'bot_token': 'odd-token-not-real'}})
    with patch('core.notify.notify') as said:
        plugin_loader._move_secret_settings('secretplug')
    assert mine.get('accounts')['helper'] == {'type': 'bot'}, "the object the plugin holds has lost it too"
    assert store.get_plugin_account_secret('secretplug', 'helper', 'bot_token') == 'helper-token-not-real'
    (title, level, body), kw = said.call_args
    assert 'Odd Name.bot_token' in body and 'not-real' not in body and kw['key'] == 'plugin-secret-kept:secretplug'


def test_a_plugins_state_in_memory_is_never_ahead_of_its_file(state):
    """A write that failed used to leave the change in memory: served to the
    plugin as saved, and on disk with whatever was saved next, or never."""
    state.save('accounts', {'helper': {'type': 'bot'}})
    before = state._path.read_bytes()
    with patch.object(state, '_save', side_effect=OSError('disk full')):
        for change in (lambda: state.save('accounts', {}), lambda: state.save('new', 1), lambda: state.delete('accounts'),
                       lambda: state.clear(), lambda: state.update_with_lock('accounts', lambda a: {**a, 'second': {}})):
            with pytest.raises(OSError):
                change()
            assert state.all() == {'accounts': {'helper': {'type': 'bot'}}}
    assert state._path.read_bytes() == before
    state.update_with_lock('accounts', lambda a: {**a, 'second': {}})
    assert sorted(_state_file(state)['accounts']) == ['helper', 'second']


def test_purging_a_plugins_data_takes_its_accounts_secrets_out_of_the_store(plug, store, tmp_path, monkeypatch):
    """The accounts are gone from its state; a token left in the store would
    sit there for good, and a plugin of the same name installed later would
    be answered it. Only for a plugin that says its state has secrets."""
    folder = tmp_path / 'plugin_state'
    folder.mkdir()
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', folder)
    monkeypatch.setattr(plugin_loader, '_plugin_state_cache', {})
    assert ps.keep_account_secret('secretplug', 'helper', 'bot_token', 'helper-token-not-real')
    assert ps.keep_account_secret('other', 'helper', 'bot_token', 'other-token-not-real')
    assert store.set_plugin_secret('secretplug', 'api_key', 'a-setting-not-real')
    plugin_loader.purge_plugin_data('secretplug')
    assert ps.account_secret('secretplug', 'helper', 'bot_token') == 'helper-token-not-real', "no state_secrets in its manifest: not touched"
    monkeypatch.setitem(plugin_loader._plugins['secretplug']['manifest']['capabilities'], 'state_secrets', SPEC)
    plugin_loader.purge_plugin_data('secretplug')
    assert ps.account_secret('secretplug', 'helper', 'bot_token') == ''
    assert ps.account_secret('other', 'helper', 'bot_token') == 'other-token-not-real'
    assert store.get_plugin_secret('secretplug', 'api_key') == 'a-setting-not-real', "a purge leaves the plugin configured"
    with patch.object(store, '_save', lambda: False):
        assert store.set_plugin_account('secretplug', 'again', secrets={'bot_token': 'x-not-real'}) is False
    assert ps.forget_accounts('never-had-any') is True
