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
import contextlib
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
HOME = 'f' * 32          # this data folder's id (core/person.py): what everything kept is keyed by
_REAL_HOME = ps.home     # the real function (the suite stands `home` in as "no id" for every test: root conftest.py)


def S(plugin, key=None):
    """The store's path of a plugin's secret setting (or of all of them)."""
    return (HOME, 'settings', plugin) + ((key,) if key else ())


def A(plugin, account=None, field=None):
    """The store's path of an account's secret field."""
    return (HOME, 'accounts', plugin) + tuple(x for x in (account, field) if x)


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
        monkeypatch.setattr(ps, 'home', lambda: HOME)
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


def _kept_file(store):
    """The kept secrets' own file, whole (core.credentials_manager._KeptFile)."""
    path = store._kept.path
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'v': 1, 'folders': {}, 'homes': {}}


def _kept(store):
    """{folder key: what it keeps}, as the file holds it."""
    return _kept_file(store)['folders']


@contextlib.contextmanager
def _unreadable_kept(store):
    """The kept secrets' file, damaged for the block (then as it was)."""
    path = store._kept.path
    had = path.read_bytes() if path.exists() else None
    path.write_text('{ this is not json', encoding='utf-8')
    try:
        yield
    finally:
        if had is None:
            path.unlink()
        else:
            path.write_bytes(had)


# ── the store ──

def test_a_kept_value_is_scrambled_and_the_section_exists_only_while_one_is_kept(store):
    assert not _kept(store), "a file with none has no such section"
    assert store.get_kept(S('secretplug', 'api_key')) is None and store.list_kept(S('secretplug')) == {}
    assert store.keep({S('secretplug', 'api_key'): 'key-one-not-real'})
    assert store.keep({S('secretplug', 'media.gif_api_key'): 'gif-key-not-real'})
    assert store.keep({S('other', 'api_key'): 'other-key-not-real'})
    raw = json.dumps(_on_disk(store))
    assert 'not-real' not in raw and _kept(store)[HOME]['settings']['secretplug']['api_key'].startswith('enc:')
    assert store.list_kept(S('secretplug')) == {'api_key': 'key-one-not-real', 'media.gif_api_key': 'gif-key-not-real'}
    assert store.get_kept(S('secretplug', 'api_key')) == store.kept_on_disk(S('secretplug', 'api_key')) == 'key-one-not-real'
    assert cm.CredentialsManager().list_kept(S('secretplug')) == store.list_kept(S('secretplug')), "a boot"

    assert store.keep({S('secretplug', 'api_key'): ''}) and store.get_kept(S('secretplug', 'api_key')) is None
    assert store.forget_kept(S('secretplug')) and store.forget_kept(S('never-had-any'))
    assert list(_kept(store)[HOME]['settings']) == ['other']
    assert store.keep({S('other', 'api_key'): ''})
    assert not _kept(store), "the last one gone: no empty tables left behind"


def test_only_text_paths_and_text_values_are_kept(store):
    for path in ((), ('only-one',), (HOME, '', 'x'), (HOME, 5, 'x'), 'a-string', None, (HOME, 'settings', 'p' * 201)):
        assert store.keep({path: 'v-not-real'}) is False if isinstance(path, tuple) else True
        assert store.get_kept(path) is None and store.list_kept(path) == {} and store.forget_kept(path) is False
    for value in (None, 0, False, [], {'a': 1}):
        assert store.keep({S('secretplug', 'api_key'): value}) is False
    assert store.keep({}) is False and store.keep(None) is False
    assert not _kept(store)
    # any plugin, account or setting name a manifest can carry is a table key
    # here, never part of a file's path
    for path in (S('_under', '_token'), S('my-plugin', 'API Key'), S('p', 'bot:token'), A('p', '../x', 'f'), A('p', 'Odd Name', 'f')):
        assert store.keep({path: 'v-not-real'}) and store.get_kept(path) == 'v-not-real'


def test_several_values_are_kept_in_one_write_or_not_at_all(store):
    assert store.keep({S('secretplug', 'api_key'): 'one-not-real'})
    before = store._kept.path.read_bytes()
    assert store.keep({S('secretplug', 'api_key'): 'two-not-real', S('secretplug', 'door_key'): 7}) is False
    with patch.object(store, '_scramble', side_effect=['enc:fine', RuntimeError('no cryptography')]):   # the second cannot be scrambled
        assert store.keep({S('secretplug', 'api_key'): 'two-not-real', S('secretplug', 'door_key'): 'd-not-real'}) is False
    assert store._kept.path.read_bytes() == before and store.list_kept(S('secretplug')) == {'api_key': 'one-not-real'}
    assert store.keep({S('secretplug', 'api_key'): '', S('secretplug', 'door_key'): 'd-not-real', A('p', 'a', 'f'): 'p-not-real'})
    assert store.list_kept(S('secretplug')) == {'door_key': 'd-not-real'} and store.get_kept(A('p', 'a', 'f')) == 'p-not-real'


def test_the_read_back_uses_the_salt_that_is_on_disk_now_not_the_key_in_memory(store):
    """What the next start will read. A salt replaced or removed while this
    process runs still unscrambles everything HERE (the key is cached) and
    nothing after a restart: the move must find that out before it removes
    the plain copy, and must never make a new salt to do it."""
    assert store.keep({S('secretplug', 'api_key'): 'key-not-real'})
    salt = cm.SCRAMBLE_SALT_FILE
    kept = salt.read_bytes()
    assert store.kept_on_disk(S('secretplug', 'api_key')) == 'key-not-real'
    salt.write_bytes(b'x' * 32)
    assert store.get_kept(S('secretplug', 'api_key')) == 'key-not-real', "memory still reads it"
    with pytest.raises(cm.DecryptionError):
        store.kept_on_disk(S('secretplug', 'api_key'))
    salt.unlink()
    with pytest.raises(cm.DecryptionError):
        store.kept_on_disk(S('secretplug', 'api_key'))
    assert not salt.exists(), "the check made a new salt"
    salt.write_bytes(kept)
    assert store.kept_on_disk(S('secretplug', 'api_key')) == 'key-not-real'


def test_a_save_that_fails_leaves_memory_as_the_file_is(store):
    assert store.keep({S('secretplug', 'api_key'): 'kept-not-real'})
    with patch.object(store._kept, 'save', lambda: False):
        assert store.keep({S('secretplug', 'api_key'): 'lost-not-real'}) is False
        assert store.keep({S('secretplug', 'door_key'): 'lost-too-not-real'}) is False
        assert store.forget_kept(S('secretplug')) is False
    assert store.list_kept(S('secretplug')) == {'api_key': 'kept-not-real'}
    assert store.kept_on_disk(S('secretplug', 'api_key')) == 'kept-not-real'


def test_a_secret_that_cannot_be_unscrambled_is_known_for_what_it_is(store, caplog):
    assert store.keep({S('secretplug', 'api_key'): 'good-not-real'})
    assert store.keep({S('secretplug', 'door_key'): 'door-not-real'})
    data = _kept_file(store)
    data['folders'][HOME]['settings']['secretplug']['api_key'] = 'enc:will-not-decrypt'
    store._kept.path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(cm.DecryptionError):
        store.get_kept(S('secretplug', 'api_key'))
    with pytest.raises(cm.DecryptionError):
        store.kept_on_disk(S('secretplug', 'api_key'))
    caplog.clear()
    for _ in range(3):
        assert store.list_kept(S('secretplug')) == {'door_key': 'door-not-real'}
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
    assert found == {'telegram': [('accounts', 'bot_token')], 'wordpress': [('accounts', 'app_password')]}


# ── reading: the plugin is answered as before ──

def test_a_plugin_reads_its_secret_from_the_store_as_if_it_were_in_the_file(plug, store):
    plug.write_text(json.dumps({'model': 'slow', 'api_key': ''}), encoding='utf-8')
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == ''
    assert store.keep({S('secretplug', 'api_key'): 'stored-key-not-real'})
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
    assert store.keep({S('secretplug', 'api_key'): 'stored-key-not-real'})
    plain = [{'key': 'api_key', 'type': 'string', 'default': ''}, {'key': 'model', 'type': 'select', 'default': 'fast'}]
    monkeypatch.setitem(plugin_loader._plugins['secretplug']['manifest']['capabilities'], 'settings', plain)
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'stored-key-not-real'
    c, csrf = client
    h = {'X-CSRF-Token': csrf}
    assert c.put('/api/webui/plugins/secretplug/settings', headers=h, json={'settings': {'api_key': 'new-not-real'}}).status_code == 200
    assert store.get_kept(S('secretplug', 'api_key')) == 'new-not-real' and 'not-real' not in plug.read_text(encoding='utf-8')
    assert c.put('/api/webui/plugins/secretplug/settings', headers=h, json={'settings': {'api_key': ''}}).status_code == 200
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == '', "a cleared key came back from the store"


def test_a_plain_copy_still_in_the_file_wins_until_it_is_moved(plug, store):
    """It is what this install was using. (Two Sapphires under one OS user
    share the store: the other one's key must not replace this one's unasked.)"""
    assert store.keep({S('secretplug', 'api_key'): 'the-other-installs-not-real'})
    plug.write_text(json.dumps({'api_key': 'this-installs-not-real'}), encoding='utf-8')
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'this-installs-not-real'


def test_a_store_that_cannot_be_read_leaves_the_file_values(plug, store, monkeypatch):
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    monkeypatch.setattr(store, 'list_kept', lambda path: (_ for _ in ()).throw(OSError('gone')))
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
    assert store.list_kept(S('secretplug')) == {'api_key': 'typed-key-not-real', 'pem': 'line one\nline two\n'}
    got = c.get('/api/webui/plugins/secretplug/settings').json()['settings']
    assert got['api_key'] == 'typed-key-not-real' and got['model'] == 'slow', "the page still learns it is set"

    # a save that does not mention it keeps it; the page's "clear" removes it
    assert c.put('/api/webui/plugins/secretplug/settings', headers=h, json={'settings': {'model': 'fast'}}).status_code == 200
    assert store.get_kept(S('secretplug', 'api_key')) == 'typed-key-not-real'
    assert c.put('/api/webui/plugins/secretplug/settings', headers=h, json={'settings': {'api_key': ''}}).status_code == 200
    assert store.get_kept(S('secretplug', 'api_key')) is None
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
    with _unreadable_kept(store):
        r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
                  json={'settings': {'api_key': 'typed-key-not-real', 'model': 'fast'}})
    assert r.status_code == 409 and "can't be read" in r.json()['detail']
    assert plug.read_bytes() == before, "the rest of the save went in without the key"
    assert store.list_kept(S('secretplug')) == {}


def test_a_secret_that_is_not_text_is_refused_and_a_token_is_never_answered_the_stored_one(plug, store, client):
    """An API token may save a plugin's settings and may not read them (the
    GET is a signed-in browser's). It is answered "what it sent, as stored":
    sent as null, a secret used to come back filled in from the store."""
    import core.routes.plugins as rp
    c, csrf = client
    assert store.keep({S('secretplug', 'api_key'): 'stored-key-not-real'})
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
    assert store.keep({S('secretplug', 'api_key'): 'old-not-real'})
    r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
              json={'settings': {'api_key': 'new-not-real', 'door_key': 5, 'model': 'slow'}})
    assert r.status_code == 409
    assert store.list_kept(S('secretplug')) == {'api_key': 'old-not-real'} and not plug.exists()
    r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf},
              json={'settings': {'api_key': 'new-not-real', 'door_key': 'door-not-real', 'pem': '   '}})
    assert r.status_code == 200
    assert store.list_kept(S('secretplug')) == {'api_key': 'new-not-real', 'door_key': 'door-not-real'}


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
    assert store.keep({S('secretplug', 'api_key'): 'typed-key-not-real'})
    assert store.keep({S('other', 'api_key'): 'stays-not-real'})
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    assert c.delete('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf}).status_code == 200
    assert not plug.exists() and store.list_kept(S('secretplug')) == {}
    assert store.list_kept(S('other')) == {'api_key': 'stays-not-real'}


def test_a_reset_that_cannot_remove_the_keys_resets_nothing(plug, store, client):
    """It used to remove the file, leave the key and say "reset": the plugin
    went on being answered the old key."""
    c, csrf = client
    assert store.keep({S('secretplug', 'api_key'): 'typed-key-not-real'})
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    with patch.object(store._kept, 'save', lambda: False):
        r = c.delete('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf})
    assert r.status_code == 409 and 'Nothing was reset' in r.json()['detail']
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'slow'}
    assert store.get_kept(S('secretplug', 'api_key')) == 'typed-key-not-real'


def test_an_uninstall_says_when_the_keys_could_not_be_removed(store, caplog):
    assert store.keep({S('secretplug', 'api_key'): 'typed-key-not-real'})
    with patch.object(store._kept, 'save', lambda: False):
        assert ps.forget('secretplug') is False
    assert ps.forget('secretplug') is True and store.list_kept(S('secretplug')) == {}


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
    assert store.list_kept(S('secretplug')) == {'api_key': 'plain-key-not-real', 'media.gif_api_key': 'plain-gif-not-real'}
    assert plugin_loader.get_plugin_settings('secretplug') == before, "the plugin is answered exactly as before the move"
    assert not [p.name for p in plug.parent.iterdir() if '.tmp' in p.name]

    # again: nothing to do, nothing written
    file_after, store_after = plug.read_bytes(), store._kept.path.read_bytes()
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {}}
    assert plug.read_bytes() == file_after and store._kept.path.read_bytes() == store_after


def test_nothing_is_moved_that_is_not_a_filled_secret(plug, store):
    _file(plug, api_key='', door_key='   ', pem=None, model='slow')
    before = plug.read_bytes()
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {}}
    assert plug.read_bytes() == before and not _kept(store)
    plug.unlink()
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {}}
    assert ps.move_plaintext('secretplug', [{'key': 'model', 'type': 'select'}], plug) == {'moved': [], 'kept': {}}


def test_a_settings_file_that_cannot_be_read_is_left_alone(plug, store):
    for text in ('{"api_key": "plain-key-not-real",}', '["api_key"]'):
        plug.write_text(text, encoding='utf-8')
        assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {}}
        assert plug.read_text(encoding='utf-8') == text and not _kept(store)


def test_a_move_stopped_between_its_two_steps_is_finished_by_the_next_one(plug, store):
    """Stored, then the process died before the file was rewritten: both
    copies exist. The store holding an EQUAL value means "done": the plain
    copy goes, and nothing is stored twice."""
    _file(plug, api_key='plain-key-not-real', model='slow')
    assert store.keep({S('secretplug', 'api_key'): 'plain-key-not-real'})
    held = _kept(store)[HOME]['settings']['secretplug']['api_key']
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': ['api_key'], 'kept': {}}
    assert json.loads(plug.read_text(encoding='utf-8')) == {'model': 'slow'}
    assert _kept(store)[HOME]['settings']['secretplug']['api_key'] == held, "an equal value was stored again"


def test_a_store_that_holds_a_different_value_is_never_written_over_and_the_plain_copy_stays(plug, store):
    """Two Sapphires under one OS user, each with its own key for the plugin:
    the first to boot moved its own. This one keeps using its own, in its
    file, and says so."""
    _file(plug, api_key='this-installs-not-real', model='slow')
    assert store.keep({S('secretplug', 'api_key'): 'the-other-installs-not-real'})
    before = plug.read_bytes()
    report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': [], 'kept': {'api_key': 'the store holds a different one'}}
    assert plug.read_bytes() == before
    assert store.get_kept(S('secretplug', 'api_key')) == 'the-other-installs-not-real'
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'this-installs-not-real'


def test_a_store_value_that_cannot_be_read_is_not_taken_for_absent(plug, store):
    _file(plug, api_key='plain-key-not-real')
    assert store.keep({S('secretplug', 'api_key'): 'something-not-real'})
    data = _kept_file(store)
    data['folders'][HOME]['settings']['secretplug']['api_key'] = 'enc:will-not-decrypt'
    store._kept.path.write_text(json.dumps(data), encoding='utf-8')
    before = plug.read_bytes()
    report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': [], 'kept': {'api_key': 'the store holds one it cannot read'}}
    assert plug.read_bytes() == before
    assert _kept(store)[HOME]['settings']['secretplug']['api_key'] == 'enc:will-not-decrypt', "it was written over"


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
        'save': patch.object(store._kept, 'save', lambda: False),
        'corrupt': _unreadable_kept(store),
        'readback-other': patch.object(store, 'kept_on_disk', lambda path: 'plain-key-not-real '),
        'readback-none': patch.object(store, 'kept_on_disk', lambda path: None),
        'readback-raises': patch.object(store, 'kept_on_disk', lambda path: (_ for _ in ()).throw(cm.DecryptionError('no'))),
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
    assert plug.read_bytes() == before and store.get_kept(S('secretplug', 'api_key')) == 'plain-key-not-real'
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': ['api_key'], 'kept': {}}


def test_one_secret_that_cannot_move_does_not_hold_the_others_back(plug, store):
    _file(plug, api_key='this-installs-not-real', door_key='door-not-real', model='slow')
    assert store.keep({S('secretplug', 'api_key'): 'the-other-installs-not-real'})
    report = ps.move_plaintext('secretplug', SCHEMA, plug)
    assert report == {'moved': ['door_key'], 'kept': {'api_key': 'the store holds a different one'}}
    assert json.loads(plug.read_text(encoding='utf-8')) == {'api_key': 'this-installs-not-real', 'model': 'slow'}


# ── the loader runs the move, and says when a secret had to stay ──

def test_the_loader_moves_a_plugins_secrets_and_tells_the_person_when_one_stays(plug, store):
    _file(plug, api_key='this-installs-not-real', door_key='door-not-real')
    assert store.keep({S('secretplug', 'api_key'): 'the-other-installs-not-real'})
    with patch('core.notify.notify') as said:
        plugin_loader._move_secret_settings('secretplug')
        plugin_loader._move_secret_settings('no-such-plugin')
    assert store.get_kept(S('secretplug', 'door_key')) == 'door-not-real'
    (title, level, body), kw = said.call_args
    assert said.call_count == 1 and level == 'warning' and 'secretplug' in title
    assert 'api_key' in body and 'not-real' not in body, "the notice names the setting, never its value"
    assert kw['key'] == 'plugin-secret-kept:secretplug'


def test_the_boot_scan_and_a_late_load_both_run_the_move():
    from core.paths import PROJECT_ROOT
    src = (PROJECT_ROOT / 'core' / 'plugin_loader.py').read_text(encoding='utf-8')
    scan = src.split('    def scan(self')[1].split('    def _move_secret_settings')[0]
    assert 'moved = [name for name in list(self._plugins) if self._move_secret_settings(name)]' in scan
    assert 'plugin_settings.say_moved(len(moved), names=moved)' in scan      # said once per install, only when something moved
    assert '        self._move_secret_settings(name)            # a plugin installed or switched on after boot' in src, \
        "at the plugin's load, and NOT inside `if settings_schema:` (a plugin may have state secrets and no settings)"


def test_uninstalling_a_plugin_forgets_its_secrets():
    from core.paths import PROJECT_ROOT
    src = (PROJECT_ROOT / 'core' / 'plugin_loader.py').read_text(encoding='utf-8')
    assert 'settings_file.unlink(missing_ok=True)\n        if not plugin_settings.forget(name, ' in src


def test_nothing_about_a_move_logs_a_value(plug, store, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    _file(plug, api_key='plain-key-not-real', door_key='this-installs-not-real')
    assert store.keep({S('secretplug', 'door_key'): 'the-other-installs-not-real'})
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
    assert 'not-real' not in store._path.read_text(encoding='utf-8') + store._kept.path.read_text(encoding='utf-8')
    assert ps.account_secret('botplug', 'helper', 'bot_token') == 'token-not-real'
    assert ps.account_secret('botplug', 'helper', 'bot_token', {'type': 'bot'}) == 'token-not-real'
    assert ps.account_secret('botplug', 'helper', 'bot_token', {'bot_token': 'still-in-state-not-real'}) == 'still-in-state-not-real', \
        "a copy still in the plugin's state is what the install was using"
    assert store.get_kept(A('botplug', 'helper', 'bot_token')) == 'token-not-real'
    assert store.get_kept(A('botplug', 'nobody', 'bot_token')) is None
    assert ps.drop_account('botplug', 'helper') and ps.drop_account('botplug', 'helper'), "gone, and gone is fine"
    assert ps.account_secret('botplug', 'helper', 'bot_token') == ''


def test_keeping_a_secret_is_true_only_when_it_is_on_disk(store):
    with patch.object(store._kept, 'save', lambda: False):
        assert ps.keep_account_secret('botplug', 'helper', 'bot_token', 'token-not-real') is False
    assert ps.account_secret('botplug', 'helper', 'bot_token') == '', "a refused save left it answering from memory"
    assert ps.keep_account_secret('botplug', 'helper', 'bot_token', None) is False
    assert ps.keep_account_secret('botplug', '', 'bot_token', 'token-not-real') is False
    with patch.object(store, 'kept_on_disk', lambda path: 'something-else'):
        assert ps.keep_account_secret('botplug', 'helper', 'bot_token', 'token-not-real') is False
    assert ps.keep_account_secret('botplug', 'Any Name At All', 'bot_token', 'token-not-real') is True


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
    file_after, store_after = state._path.read_bytes(), store._kept.path.read_bytes()
    assert ps.move_state_plaintext('botplug', SPEC, state) == {'moved': [], 'kept': {}}
    assert state._path.read_bytes() == file_after and store._kept.path.read_bytes() == store_after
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
    stand_in = patch.object(store._kept, 'save', lambda: False)
    if breakage == 'different':
        assert store.keep({A('botplug', 'helper', 'bot_token'): 'another-installs-not-real'})
        stand_in = patch.object(store, 'corrupt_error', None)
    elif breakage == 'unreadable':
        assert store.keep({A('botplug', 'helper', 'bot_token'): 'x-not-real'})
        data = _kept_file(store)
        data['folders'][HOME]['accounts']['botplug']['helper']['bot_token'] = 'enc:will-not-decrypt'
        store._kept.path.write_text(json.dumps(data), encoding='utf-8')
        stand_in = patch.object(store, 'corrupt_error', None)
    elif breakage == 'readback':
        stand_in = patch.object(store, 'kept_on_disk', lambda path: None)
    elif breakage == 'rewrite':
        stand_in = patch.object(state, '_save', side_effect=OSError('read-only folder'))
    with stand_in:
        report = ps.move_state_plaintext('botplug', SPEC, state)
    assert report == {'moved': [], 'kept': {'helper.bot_token': why}}
    assert state._path.read_bytes() == before
    row = state.get('accounts')['helper']
    assert row.get('bot_token') == 'helper-token-not-real', "memory lost the token the file still has"
    assert ps.account_secret('botplug', 'helper', 'bot_token', row) == 'helper-token-not-real'


def test_any_account_name_a_plugin_uses_can_be_kept(state, store):
    """The first cut kept these under the store's account-name rule, which
    refuses a leading underscore, a space, an accent: such an account's token
    could never move. Under a data folder's id a name is only a table key."""
    state.save('accounts', {'_odd name': {'type': 'bot', 'bot_token': 'odd-token-not-real'},
                            'caf\u00e9': {'type': 'bot', 'bot_token': 'cafe-token-not-real'}})
    report = ps.move_state_plaintext('botplug', SPEC, state)
    assert sorted(report['moved']) == ['_odd name.bot_token', 'caf\u00e9.bot_token'] and report['kept'] == {}
    assert _state_file(state)['accounts'] == {'_odd name': {'type': 'bot'}, 'caf\u00e9': {'type': 'bot'}}
    assert ps.account_secret('botplug', 'caf\u00e9', 'bot_token') == 'cafe-token-not-real'


def test_a_token_changed_between_the_read_and_the_rewrite_is_not_removed(state, store):
    """The plugin replaced the token while the move was at the store: what
    is in the state now is not what was stored, so it stays."""
    state.save('accounts', {'helper': {'type': 'bot', 'bot_token': 'old-token-not-real'}})
    real = store.kept_on_disk

    def meanwhile(*a):
        state.update_with_lock('accounts', lambda acc: {'helper': {'type': 'bot', 'bot_token': 'new-token-not-real'}})
        return real(*a)
    with patch.object(store, 'kept_on_disk', meanwhile):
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
                           'second': {'type': 'bot', 'bot_token': 'second-token-not-real'}})
    assert store.keep({A('secretplug', 'second', 'bot_token'): 'a-different-one-not-real'})
    with patch('core.notify.notify') as said:
        plugin_loader._move_secret_settings('secretplug')
    assert mine.get('accounts')['helper'] == {'type': 'bot'}, "the object the plugin holds has lost it too"
    assert store.get_kept(A('secretplug', 'helper', 'bot_token')) == 'helper-token-not-real'
    (title, level, body), kw = said.call_args
    assert 'second.bot_token' in body and 'not-real' not in body and kw['key'] == 'plugin-secret-kept:secretplug'
    assert 'settings page' not in body, "an account's token has no box on the settings page"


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
    assert store.keep({S('secretplug', 'api_key'): 'a-setting-not-real'})
    plugin_loader.purge_plugin_data('secretplug')
    assert ps.account_secret('secretplug', 'helper', 'bot_token') == 'helper-token-not-real', "no state_secrets in its manifest: not touched"
    monkeypatch.setitem(plugin_loader._plugins['secretplug']['manifest']['capabilities'], 'state_secrets', SPEC)
    plugin_loader.purge_plugin_data('secretplug')
    assert ps.account_secret('secretplug', 'helper', 'bot_token') == ''
    assert ps.account_secret('other', 'helper', 'bot_token') == 'other-token-not-real'
    assert store.get_kept(S('secretplug', 'api_key')) == 'a-setting-not-real', "a purge leaves the plugin configured"
    with patch.object(store._kept, 'save', lambda: False):
        assert store.keep({A('secretplug', 'again', 'bot_token'): 'x-not-real'}) is False
    assert ps.forget_accounts('never-had-any') is True


# ── whose: everything kept is the data folder's it came out of (Krem, 2026-12-08) ──
# The credential store is one file for every Sapphire under the OS user. What
# lived in user/ was each install's own, and stays so: it is kept under the id
# that lives INSIDE user/ and travels with it (core/person.py).

OTHER = 'e' * 32


def _folder(tmp_path, name, pid):
    """A data folder with an id file, as core/person.py leaves one."""
    d = tmp_path / name / 'user'
    d.mkdir(parents=True)
    (d / 'person-id.json').write_text(json.dumps({'v': 1, 'id': pid}), encoding='utf-8')
    return d


def test_the_key_is_made_from_the_folders_id_and_where_the_folder_is(store, tmp_path):
    from core import person, paths
    a, b = _folder(tmp_path, 'a', 'a' * 32), _folder(tmp_path, 'b', 'a' * 32)
    for answer, where, want in (('a' * 32, a, store.kept_home('a' * 32, a)), (None, a, None)):
        ps._no_home_at = 0.0
        with patch.object(person, 'person_id', lambda: answer), patch.object(paths, 'user', lambda *x, **k: where):
            assert _REAL_HOME() == want
    key = store.kept_home('a' * 32, a)
    assert len(key) == 32 and key != 'a' * 32 and key == store.kept_home('a' * 32, a) == cm.CredentialsManager().kept_home('a' * 32, a)
    assert store.kept_home('a' * 32, b) != key and store.kept_home('b' * 32, a) != key
    assert store.kept_home(None, a) is None and store.kept_home('', a) is None
    ps._no_home_at = 0.0
    with patch.object(person, 'person_id', side_effect=OSError('unreadable')):
        assert _REAL_HOME() is None
    ps._no_home_at = 0.0


# ── two Sapphires under one OS user (hunt 2026-12-13) ──

def test_an_older_sapphire_writing_its_old_copy_back_cannot_reach_what_is_kept(store):
    """2.16 and 2.17 read credentials.json once and write their whole copy
    back at every save. Kept inside that file, this install's plugin keys were
    gone the first time an older one beside it saved anything, and the plain
    copies had been removed from user/."""
    older = _on_disk(store)                                   # what the older one read at its start
    assert store.keep({S('secretplug', 'api_key'): 'key-not-real'}) and ps.keep_account_secret('botplug', 'h', 'bot_token', 'tok-not-real')
    older.setdefault('llm', {})['claude'] = {'api_key': 'enc:its-own-save'}
    store._path.write_text(json.dumps(older, indent=2), encoding='utf-8')       # its save, from its own copy
    assert store.get_kept(S('secretplug', 'api_key')) == 'key-not-real'
    assert ps.account_secret('botplug', 'h', 'bot_token') == 'tok-not-real'
    assert cm.CredentialsManager().list_kept(S('secretplug')) == {'api_key': 'key-not-real'}, "a start after it"
    assert 'key-not-real' not in store._path.read_text(encoding='utf-8') and 'data_folders' not in _on_disk(store)


def test_what_an_older_build_kept_inside_the_credentials_file_is_taken_once(store, tmp_path):
    here, pid = _folder(tmp_path, 'here', 'a' * 32), 'a' * 32
    raw = _on_disk(store)
    raw['data_folders'] = {pid: {'settings': {'secretplug': {'api_key': store.scramble('old-place-not-real')}},
                                 'tasks': {'hook-1': {'secret': store.scramble('hook-not-real')}}},
                           OTHER: {'settings': {'secretplug': {'api_key': store.scramble('theirs-not-real')}}}}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    key = store.kept_home(pid, here)
    assert store.get_kept((key, 'settings', 'secretplug', 'api_key')) == 'old-place-not-real'
    assert store.kept_on_disk((key, 'tasks', 'hook-1', 'secret')) == 'hook-not-real'
    assert list(_on_disk(store)['data_folders']) == [OTHER], "its own was removed after it read back; another folder's is not its to take"
    assert _kept_file(store)['homes'][key]['person'] == pid
    # the section comes back (an older Sapphire's stale copy of the file) after a reset here: never taken twice
    assert store.forget_kept((key, 'settings', 'secretplug'))
    raw = _on_disk(store)
    raw['data_folders'][pid] = {'settings': {'secretplug': {'api_key': store.scramble('old-place-not-real')}}}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    boot = cm.CredentialsManager()
    assert boot.kept_home(pid, here) == key and boot.get_kept((key, 'settings', 'secretplug', 'api_key')) is None, "a reset secret came back"
    assert list(_on_disk(store)['data_folders']) == [OTHER]
    assert boot.get_kept((key, 'tasks', 'hook-1', 'secret')) == 'hook-not-real'


def test_a_copy_of_a_data_folder_starts_with_a_copy_and_from_then_on_has_its_own(store, tmp_path):
    """`cp -r user` into a second install to try a new version: one id, two
    folders. They shared one set of secrets, and a plugin reset in the copy
    forgot the original's key."""
    pid = 'a' * 32
    main, trial = _folder(tmp_path, 'main', pid), _folder(tmp_path, 'trial', pid)
    k_main = store.kept_home(pid, main)
    assert store.keep({(k_main, 'settings', 'secretplug', 'api_key'): 'key-not-real', (k_main, 'tasks', 't', 'secret'): 'hook-not-real'})
    k_trial = cm.CredentialsManager().kept_home(pid, trial)
    assert k_trial != k_main
    assert store.list_kept((k_trial, 'settings', 'secretplug')) == {'api_key': 'key-not-real'}, "it starts with what the original keeps"
    assert store.forget_kept((k_trial, 'settings', 'secretplug')) and store.keep({(k_trial, 'tasks', 't', 'secret'): 'changed-not-real'})
    assert store.get_kept((k_main, 'settings', 'secretplug', 'api_key')) == 'key-not-real', "a reset in the copy reached the original"
    assert store.get_kept((k_main, 'tasks', 't', 'secret')) == 'hook-not-real'
    assert store.keep({(k_main, 'settings', 'secretplug', 'api_key'): 'newer-not-real'})
    assert cm.CredentialsManager().kept_home(pid, trial) == k_trial and store.get_kept((k_trial, 'settings', 'secretplug', 'api_key')) is None, \
        "decided once: a later start does not copy again"
    assert set(_kept_file(store)['homes']) == {k_main, k_trial}


def test_a_data_folder_that_moved_brings_what_it_kept(store, tmp_path):
    pid = 'a' * 32
    old = _folder(tmp_path, 'old', pid)
    k_old = store.kept_home(pid, old)
    assert store.keep({(k_old, 'accounts', 'botplug', 'h', 'bot_token'): 'tok-not-real'})
    new = tmp_path / 'new' / 'user'
    new.parent.mkdir()
    old.rename(new)
    k_new = cm.CredentialsManager().kept_home(pid, new)
    assert k_new != k_old and store.get_kept((k_new, 'accounts', 'botplug', 'h', 'bot_token')) == 'tok-not-real'
    assert set(_kept_file(store)['homes']) == {k_new} and set(_kept(store)) == {k_new}, "nothing is left under the place it is gone from"
    # another person's folder standing where it was is not "still there"
    third = tmp_path / 'third' / 'user'
    third.parent.mkdir()
    new.rename(third)
    _folder(tmp_path, 'new', 'b' * 32)
    k_third = cm.CredentialsManager().kept_home(pid, third)
    assert store.get_kept((k_third, 'accounts', 'botplug', 'h', 'bot_token')) == 'tok-not-real' and set(_kept(store)) == {k_third}


def test_the_same_folder_under_another_name_is_a_move_never_a_copy(store, tmp_path):
    pid = 'a' * 32
    real = _folder(tmp_path, 'real', pid)
    link = tmp_path / 'link'
    try:
        link.symlink_to(real.parent, target_is_directory=True)
    except OSError:
        pytest.skip('no symlinks here')
    k_real = store.kept_home(pid, real)
    assert store.keep({(k_real, 'settings', 'secretplug', 'api_key'): 'key-not-real'})
    k_link = cm.CredentialsManager().kept_home(pid, link / 'user')
    assert k_link != k_real and set(_kept(store)) == {k_link}
    assert store.get_kept((k_link, 'settings', 'secretplug', 'api_key')) == 'key-not-real'


def test_an_arrival_that_cannot_be_written_or_seen_decides_nothing(store, tmp_path):
    here, pid = _folder(tmp_path, 'here', 'a' * 32), 'a' * 32
    raw = _on_disk(store)
    raw['data_folders'] = {pid: {'settings': {'secretplug': {'api_key': store.scramble('old-place-not-real')}}}}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    with patch.object(store._kept, 'save', lambda: False):
        assert store.kept_home(pid, here) is None
    assert pid in _on_disk(store)['data_folders'] and not _kept_file(store)['homes'], "removed before it was read back from its new file"
    assert not store._kept.table()['homes'] and not store._kept.table()['folders'], "memory says arrived, and the file does not"
    with patch.object(store, 'corrupt_error', "the credentials file can't be read"):
        assert store.kept_home(pid, here) is None, "decided without seeing what the credentials file holds for it"
    with _unreadable_kept(store):
        assert store.kept_home(pid, here) is None
    assert pid in _on_disk(store)['data_folders']
    key = store.kept_home(pid, here)
    assert store.get_kept((key, 'settings', 'secretplug', 'api_key')) == 'old-place-not-real' and 'data_folders' not in _on_disk(store)
    # with nothing to carry, a store that cannot be written does not stop her; and an entry of a shape nobody
    # knows in the older place is not removed on the strength of an arrival that was never written
    fresh = _folder(tmp_path, 'fresh', 'c' * 32)
    raw = _on_disk(store)
    raw['data_folders'] = {'c' * 32: 'not a table'}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    with patch.object(store._kept, 'save', lambda: False):
        assert store.kept_home('c' * 32, fresh)
    assert _on_disk(store)['data_folders'] == {'c' * 32: 'not a table'}


def test_the_kept_file_is_never_written_over_while_it_cannot_be_read(store, caplog):
    assert store.keep({S('secretplug', 'api_key'): 'key-not-real'})
    path = store._kept.path
    good = path.read_bytes()
    path.write_text('{ this is not json', encoding='utf-8')
    assert store.keep({S('secretplug', 'door_key'): 'door-not-real'}) is False and store.forget_kept(S('secretplug')) is False
    assert path.read_text(encoding='utf-8') == '{ this is not json' and "can't be read" in store.kept_error
    assert store.get_kept(S('secretplug', 'api_key')) == 'key-not-real', "she keeps what she had read"
    assert list(path.parent.glob('credentials.kept.json.corrupt.*')), "a copy of the damaged file is kept"
    path.write_bytes(good)                                                    # fixed by hand: read again by itself
    assert store.kept_error is None and store.keep({S('secretplug', 'door_key'): 'door-not-real'})
    path.write_text('[]', encoding='utf-8')                                   # not the table it should be
    assert store.keep({S('secretplug', 'api_key'): 'x-not-real'}) is False
    path.unlink()                                                             # moved away: she begins again
    assert store.kept_error is None and store.list_kept(S('secretplug')) == {}
    assert store.keep({S('secretplug', 'api_key'): 'again-not-real'}) and store.kept_on_disk(S('secretplug', 'api_key')) == 'again-not-real'


def test_an_arrival_never_replaces_what_the_folder_already_keeps(store, tmp_path):
    """Its first arrival could not be written (nothing to carry, so she went
    on) and it kept secrets all the same, under a key with no arrival on
    disk. At the next start a sibling of its id, or the older place, was
    carried over them wholesale (hunt 2026-12-13)."""
    pid = 'a' * 32
    here, sibling = _folder(tmp_path, 'here', pid), _folder(tmp_path, 'sibling', pid)
    with patch.object(store._kept, 'save', lambda: False):
        key = store.kept_home(pid, here)
    assert key and key not in _kept_file(store)['homes']
    assert store.keep({(key, 'settings', 'secretplug', 'api_key'): 'my-own-not-real'})        # this session's saves
    k_sib = cm.CredentialsManager().kept_home(pid, sibling)                                   # a copy made since ...
    assert store.keep({(k_sib, 'settings', 'secretplug', 'api_key'): 'the-siblings-not-real'})
    raw = _on_disk(store)                                                                     # ... and the older place
    raw['data_folders'] = {pid: {'settings': {'secretplug': {'api_key': store.scramble('older-not-real')}}}}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    boot = cm.CredentialsManager()                                                            # the next start
    assert boot.kept_home(pid, here) == key and key in _kept_file(store)['homes']
    assert boot.get_kept((key, 'settings', 'secretplug', 'api_key')) == 'my-own-not-real'
    assert boot.get_kept((k_sib, 'settings', 'secretplug', 'api_key')) == 'the-siblings-not-real'


@pytest.mark.parametrize('text', ['{ half a file', '{"v": 1}', '[]'])
def test_a_sibling_whose_id_file_cannot_be_read_is_not_taken_for_gone(store, tmp_path, text):
    """A running Sapphire's folder whose id file is held open for a moment:
    what it keeps was MOVED from under it, and its next saves were lost."""
    pid = 'a' * 32
    main, trial = _folder(tmp_path, 'main', pid), _folder(tmp_path, 'trial', pid)
    k_main = store.kept_home(pid, main)
    assert store.keep({(k_main, 'settings', 'secretplug', 'api_key'): 'key-not-real'})
    (main / 'person-id.json').write_text(text, encoding='utf-8')
    k_trial = cm.CredentialsManager().kept_home(pid, trial)
    assert set(_kept_file(store)['homes']) == {k_main, k_trial}, "moved, not copied"
    assert store.get_kept((k_main, 'settings', 'secretplug', 'api_key')) == 'key-not-real' == store.get_kept((k_trial, 'settings', 'secretplug', 'api_key'))


def test_a_kept_file_held_open_for_a_moment_is_not_a_damaged_file(store, monkeypatch):
    """Windows: a scanner or an indexer holds the file as she starts. It was
    marked unreadable until the next restart: no plugin had its keys, every
    webhook got a locked stand-in, and the notice said to move the file away."""
    assert store.keep({S('secretplug', 'api_key'): 'key-not-real'})
    whole = store._kept.path.read_bytes()

    def held(path, *a, **k):
        raise PermissionError(13, 'The process cannot access the file because it is being used by another process')
    boot = cm.CredentialsManager()
    with patch.object(cm, 'read_json_waiting', held):
        assert 'right now' in boot.kept_error and "move it away" not in boot.kept_error
        assert boot.keep({S('secretplug', 'door_key'): 'd-not-real'}) is False, "saved over a file it could not read"
        assert boot.kept_home('a' * 32, store._path.parent) is None
    assert store._kept.path.read_bytes() == whole
    assert not list(store._kept.path.parent.glob('credentials.kept.json.corrupt.*')), "a held file is not copied aside as damaged"
    assert boot.kept_error, "asked again at once, on every read"
    monkeypatch.setattr(boot._kept, '_retry_at', 0.001)                  # the few seconds have passed
    assert boot.kept_error is None and boot.get_kept(S('secretplug', 'api_key')) == 'key-not-real'
    assert boot.keep({S('secretplug', 'door_key'): 'd-not-real'}) and store.list_kept(S('secretplug')) == {'api_key': 'key-not-real', 'door_key': 'd-not-real'}


def test_a_credentials_file_held_open_at_start_is_read_again_by_itself(store, monkeypatch):
    assert store.set_llm_api_key('claude', 'keep-me-not-real')
    whole = store._path.read_bytes()

    def held(path, *a, **k):
        raise PermissionError(13, 'being used by another process')
    with patch.object(cm, 'read_json_waiting', held):
        boot = cm.CredentialsManager()                                   # she starts while it is held
        # (the STORED key only, and as a yes or no: get_llm_api_key falls back to the environment's own key)
        assert boot.corrupt_error and boot.has_stored_api_key('claude') is False
        assert boot.set_llm_api_key('openai', 'x-not-real') is False, "saved an empty store over every key"
    assert store._path.read_bytes() == whole
    assert boot.corrupt_error, "asked again at once, on every read"
    monkeypatch.setattr(boot, '_retry_at', 0.001)
    assert boot.has_stored_api_key('claude') is True and boot.corrupt_error is None
    assert (boot._get_stored_api_key('claude') == 'keep-me-not-real') is True
    assert boot.set_llm_api_key('openai', 'x-not-real') and store._path.read_bytes() != whole


def test_asking_whether_the_credentials_file_reads_is_itself_a_look_at_it(store, monkeypatch):
    """The tick asks this to withdraw the red row of a file that was only
    held open at start; nothing else may have read the store since."""
    assert store.set_llm_api_key('claude', 'keep-me-not-real')

    def held(path, *a, **k):
        raise PermissionError(13, 'being used by another process')
    with patch.object(cm, 'read_json_waiting', held):
        boot = cm.CredentialsManager()
        assert boot.unreadable()
    monkeypatch.setattr(boot, '_retry_at', 0.001)                        # the few seconds have passed
    assert boot.unreadable() is None


def test_start_fresh_ends_the_wait_it_was_clicked_under(store):
    """Hunt 6: held at start, then the person clicks Start fresh a second
    later. The file read, saves were allowed again, and the five-second wait
    stayed on: until it ran out nothing another Sapphire wrote was seen, and
    a save here wrote this one's older table over it."""
    assert store.set_llm_api_key('claude', 'keep-me-not-real')

    def held(path, *a, **k):
        raise PermissionError(13, 'being used by another process')
    with patch.object(cm, 'read_json_waiting', held):
        boot = cm.CredentialsManager()
    assert boot.corrupt_error and boot._retry_at
    assert 'can be read again' in boot.start_fresh() and boot._retry_at == 0.0
    assert store.set_llm_api_key('openai', 'theirs-not-real')            # the other one saves
    assert boot.has_stored_api_key('openai') is True, "not looked at again: the next save here would undo theirs"


def test_reading_a_stores_json_file_waits_out_a_hold_and_nothing_else(tmp_path, monkeypatch):
    from core import fs_utils
    f = tmp_path / 'a.json'
    f.write_text('{"a": 1}', encoding='utf-8-sig')
    assert fs_utils.read_json_waiting(f) == {'a': 1}
    real, tries = fs_utils.read_json, []

    def flaky(path, *a, **k):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, 'being used by another process')
        return real(path, *a, **k)
    monkeypatch.setattr(fs_utils, 'read_json', flaky)
    assert fs_utils.read_json_waiting(f, wait=0) == {'a': 1} and len(tries) == 3

    def held(path, *a, **k):
        raise PermissionError(13, 'being used by another process')
    monkeypatch.setattr(fs_utils, 'read_json', held)
    with pytest.raises(PermissionError):
        fs_utils.read_json_waiting(f, tries=3, wait=0)
    monkeypatch.setattr(fs_utils, 'read_json', real)
    with pytest.raises(FileNotFoundError):
        fs_utils.read_json_waiting(tmp_path / 'none.json')
    f.write_text('{ not json', encoding='utf-8')
    with pytest.raises(ValueError):
        fs_utils.read_json_waiting(f)


def test_two_sapphires_follow_each_others_kept_secrets(store):
    """Two installs under one OS user share the file. Each change is made on
    what is on disk now, so neither writes its old copy over the other's."""
    other = cm.CredentialsManager()
    assert store.keep({S('secretplug', 'api_key'): 'mine-not-real'})
    assert other.keep({(OTHER, 'settings', 'secretplug', 'api_key'): 'theirs-not-real'})
    assert store.keep({S('secretplug', 'door_key'): 'door-not-real'})
    for m in (store, other, cm.CredentialsManager()):
        assert m.list_kept(S('secretplug')) == {'api_key': 'mine-not-real', 'door_key': 'door-not-real'}
        assert m.get_kept((OTHER, 'settings', 'secretplug', 'api_key')) == 'theirs-not-real'
    assert stat_mode(store._kept.path) == 0o600


def stat_mode(path):
    import os, stat, sys
    return 0o600 if sys.platform == 'win32' else stat.S_IMODE(os.stat(path).st_mode)


def test_two_data_folders_under_one_os_user_never_touch_each_others_secrets(plug, store, state, monkeypatch):
    """Stored under a bare plugin and account name, install B's edit of its
    site wrote over install A's password, A's tool then sent B's password to
    A's site, and a delete in one removed it for the other (scout hunt
    2026-12-08). One store, two folders, the same names in both."""
    import core.routes.plugins as rp
    monkeypatch.setattr(rp, '_propagate_settings_change', lambda name, effective: None)
    # folder A
    rp.patch_plugin_settings('secretplug', {'api_key': 'A-key-not-real'})
    assert ps.keep_account_secret('botplug', 'blog', 'app_password', 'A-pass-not-real')
    # folder B, with nothing of its own yet: answered nothing of A's
    monkeypatch.setattr(ps, 'home', lambda: OTHER)
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == ''
    assert ps.account_secret('botplug', 'blog', 'app_password') == ''
    assert ps.account_secret('botplug', 'blog', 'app_password', {'base_url': 'https://b.example'}) == ''
    # B saves its own under the same names, then removes them
    rp.patch_plugin_settings('secretplug', {'api_key': 'B-key-not-real'})
    assert ps.keep_account_secret('botplug', 'blog', 'app_password', 'B-pass-not-real')
    assert ps.drop_account('botplug', 'blog') and ps.forget('secretplug') and ps.forget_accounts('botplug')
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == ''
    # A's are exactly as A left them
    monkeypatch.setattr(ps, 'home', lambda: HOME)
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'A-key-not-real'
    assert ps.account_secret('botplug', 'blog', 'app_password') == 'A-pass-not-real'
    # and each folder's own plain copy moves to its own place, with no "the store holds a different one"
    monkeypatch.setattr(ps, 'home', lambda: OTHER)
    state.save('accounts', {'blog': {'app_password': 'B-plain-not-real'}})
    spec = [{'table': 'accounts', 'field': 'app_password'}]
    assert ps.move_state_plaintext('botplug', spec, state) == {'moved': ['blog.app_password'], 'kept': {}}
    assert ps.account_secret('botplug', 'blog', 'app_password') == 'B-plain-not-real'
    monkeypatch.setattr(ps, 'home', lambda: HOME)
    assert ps.account_secret('botplug', 'blog', 'app_password') == 'A-pass-not-real'


def test_a_data_folder_with_no_id_keeps_nothing_in_the_store_and_loses_nothing(plug, store, state, client, monkeypatch):
    """Never under a made-up key, and never a new id minted here: the secrets
    stay where they are, a save of one is refused, and both say why."""
    monkeypatch.setattr(ps, 'home', lambda: None)
    _file(plug, api_key='plain-key-not-real', model='slow')
    state.save('accounts', {'helper': {'type': 'bot', 'bot_token': 'helper-token-not-real'}})
    before, state_before = plug.read_bytes(), state._path.read_bytes()
    assert ps.move_plaintext('secretplug', SCHEMA, plug) == {'moved': [], 'kept': {'api_key': ps.NO_HOME}}
    assert ps.move_state_plaintext('botplug', SPEC, state) == {'moved': [], 'kept': {'helper.bot_token': ps.NO_HOME}}
    assert plug.read_bytes() == before and state._path.read_bytes() == state_before
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'plain-key-not-real'
    assert ps.account_secret('botplug', 'helper', 'bot_token', state.get('accounts')['helper']) == 'helper-token-not-real'
    assert ps.keep_account_secret('botplug', 'new', 'bot_token', 'x-not-real') is False
    c, csrf = client
    r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf}, json={'settings': {'api_key': 'typed-not-real'}})
    assert r.status_code == 409 and 'person-id.json' in r.json()['detail']
    assert plug.read_bytes() == before and not _kept(store)
    # and nothing is called "gone" that could not be looked at: a reset then
    # would come undone the moment the id reads again
    assert not ps.forget('secretplug', SCHEMA) and not ps.drop_account('botplug', 'helper') and not ps.forget_accounts('botplug')
    assert ps.forget('a-plugin-with-no-secret-settings', [{'key': 'model', 'type': 'select'}]) is True, \
        "nothing of its settings can be in the store: its reset is not held up"
    r = c.delete('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf})
    assert r.status_code == 409 and 'person-id.json' in r.json()['detail'] and plug.read_bytes() == before


def test_what_the_dev_branch_kept_under_bare_names_is_taken_under_the_folders_id_once(plug, store, state, monkeypatch):
    """For a few commits (4-9f-1, 4-9f-2) moved secrets were kept in
    `plugin_secrets[plugin][key]` and `plugin_accounts[plugin][account]`. An
    install that moved its secrets then has them nowhere else."""
    # as those commits left the file
    raw = _on_disk(store)
    raw['plugin_secrets'] = {'secretplug': {'api_key': store.scramble('legacy-key-not-real'), 'door_key': store.scramble('legacy-door-not-real')}}
    raw.setdefault('plugin_accounts', {})['botplug'] = {'helper': {'fields': {}, 'secrets': {'bot_token': store.scramble('legacy-token-not-real')}, 'created_at': 1.0}}
    raw['plugin_accounts']['calendar'] = {'work': {'fields': {'url': 'https://cal.example'}, 'secrets': {'bot_token': store.scramble('a-real-account-not-real')}, 'created_at': 1.0}}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    _file(plug, model='slow', door_key='still-in-the-file-not-real')
    state.save('accounts', {'helper': {'type': 'bot', 'username': 'h'}, 'phone': {'type': 'client'}})

    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == '', "not answered from the bare-name copy"
    ps.move_plaintext('secretplug', SCHEMA, plug)
    ps.move_state_plaintext('botplug', SPEC, state)
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == 'legacy-key-not-real'
    assert ps.account_secret('botplug', 'helper', 'bot_token', state.get('accounts')['helper']) == 'legacy-token-not-real'
    assert plugin_loader.get_plugin_settings('secretplug')['door_key'] == 'still-in-the-file-not-real', \
        "what the file held is what moved, not the older bare-name copy"
    after = _on_disk(store)
    assert after.get('plugin_secrets') == {'secretplug': {'door_key': raw['plugin_secrets']['secretplug']['door_key']}}, \
        "the adopted one is gone from the bare-name section; the one not adopted is left"
    assert 'botplug' not in after['plugin_accounts']
    assert after['plugin_accounts']['calendar'] == raw['plugin_accounts']['calendar'], "another plugin's real accounts are not touched"
    assert store.get_plugin_account('calendar', 'work')['secrets'] == {'bot_token': 'a-real-account-not-real'}

    # taken once: another data folder under this OS user finds nothing to take
    monkeypatch.setattr(ps, 'home', lambda: OTHER)
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    ps.move_plaintext('secretplug', SCHEMA, plug)
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == ''
    # and a cleared key does not come back from anywhere
    monkeypatch.setattr(ps, 'home', lambda: HOME)
    assert store.keep({S('secretplug', 'api_key'): ''})
    ps.move_plaintext('secretplug', SCHEMA, plug)
    assert plugin_loader.get_plugin_settings('secretplug')['api_key'] == ''


def test_a_real_plugin_account_with_other_things_in_it_keeps_them_when_one_field_is_adopted(store, state):
    raw = _on_disk(store)
    raw.setdefault('plugin_accounts', {})['botplug'] = {'helper': {'fields': {'page_id': '1'}, 'created_at': 1.0,
                                                               'secrets': {'bot_token': store.scramble('legacy-not-real'),
                                                                           'other': store.scramble('stays-not-real')}}}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    state.save('accounts', {'helper': {'type': 'bot'}})
    ps.move_state_plaintext('botplug', SPEC, state)
    assert ps.account_secret('botplug', 'helper', 'bot_token') == 'legacy-not-real'
    left = store.get_plugin_account('botplug', 'helper')
    assert left['fields'] == {'page_id': '1'} and left['secrets'] == {'other': 'stays-not-real'}


def test_an_unreadable_folder_id_is_not_asked_for_on_every_settings_read(monkeypatch):
    """core/person.py logs an unreadable id file at every ask, and a plugin's
    settings are read on every call it makes."""
    from core import person
    asked = []
    monkeypatch.setattr(person, 'person_id', lambda: asked.append(1) or None)
    monkeypatch.setattr(ps, '_no_home_at', 0.0)
    assert [_REAL_HOME() for _ in range(50)] == [None] * 50 and len(asked) == 1
    monkeypatch.setattr(ps, '_no_home_at', ps._no_home_at - 10)        # a few seconds later
    monkeypatch.setattr(person, 'person_id', lambda: 'a' * 32)
    assert _REAL_HOME() and _REAL_HOME() == _REAL_HOME() == cm.credentials.kept_home('a' * 32, __import__('core.paths', fromlist=['x']).user())


def test_an_adoption_that_could_not_remove_the_old_copy_finishes_at_the_next_start(plug, store):
    raw = _on_disk(store)
    raw['plugin_secrets'] = {'secretplug': {'api_key': store.scramble('legacy-key-not-real')}}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    plug.write_text(json.dumps({'model': 'slow'}), encoding='utf-8')
    with patch.object(store, 'drop_legacy', lambda *a, **kw: False):
        ps.move_plaintext('secretplug', SCHEMA, plug)
    assert store.get_kept(S('secretplug', 'api_key')) == 'legacy-key-not-real' and 'plugin_secrets' in _on_disk(store)
    ps.move_plaintext('secretplug', SCHEMA, plug)
    assert 'plugin_secrets' not in _on_disk(store), "the old copy was left for another install to take"
    # an old copy that is NOT what this folder keeps is not this folder's to remove
    raw = _on_disk(store)
    raw['plugin_secrets'] = {'secretplug': {'api_key': store.scramble('someone-elses-not-real')}}
    store._path.write_text(json.dumps(raw), encoding='utf-8')
    ps.move_plaintext('secretplug', SCHEMA, plug)
    assert 'plugin_secrets' in _on_disk(store) and store.get_kept(S('secretplug', 'api_key')) == 'legacy-key-not-real'


def test_uninstalling_a_plugin_reaches_its_accounts_secrets_though_it_is_gone_from_the_table(plug, store, tmp_path, monkeypatch):
    """The purge looked the plugin's manifest up AFTER the uninstall had taken
    it out of the table, found no `state_secrets`, and left every account's
    secret in the store for a later plugin of the same name."""
    folder = tmp_path / 'plugin_state'
    folder.mkdir()
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', folder)
    monkeypatch.setattr(plugin_loader, '_plugin_state_cache', {})
    assert ps.keep_account_secret('secretplug', 'helper', 'bot_token', 'helper-token-not-real')
    del plugin_loader._plugins['secretplug']                   # as uninstall_plugin leaves it before the purge
    plugin_loader.purge_plugin_data('secretplug', state_secrets=SPEC)
    assert ps.account_secret('secretplug', 'helper', 'bot_token') == ''
    from core.paths import PROJECT_ROOT
    src = (PROJECT_ROOT / 'core' / 'plugin_loader.py').read_text(encoding='utf-8')
    assert "self.purge_plugin_data(name, state_secrets=(info.get(\"manifest\") or {}).get(\"capabilities\", {}).get(\"state_secrets\") or [])" in src


def test_dropping_an_account_never_takes_the_whole_plugin(store):
    assert ps.keep_account_secret('botplug', 'helper', 'bot_token', 'helper-token-not-real')
    for nothing in (None, '', 0):
        assert ps.drop_account('botplug', nothing) is False
    assert ps.account_secret('botplug', 'helper', 'bot_token') == 'helper-token-not-real'


def test_the_folders_id_file_is_in_every_backup_whatever_pattern_the_person_typed():
    """Every secret kept in the store is kept under it. An archive without
    it restores into a folder that is given a NEW id, cut off from all of them."""
    from core.backup import _is_excluded
    from core import person
    assert person.FILE == 'person-id.json'
    for patterns in (['*.json'], ['person-id.json'], ['*'], ['person-id*']):
        assert _is_excluded('person-id.json', patterns) is False, patterns
    assert _is_excluded('settings.json', ['*.json']) is True, "the rule is for that one file"


# ── pass 3 of the rung 4 hunt: a settings file that cannot be read is never written over ──

def test_a_settings_file_that_cannot_be_read_is_refused_not_rewritten(plug, store, client, monkeypatch):
    """Every writer took an unreadable file for empty and wrote back only what
    it was changing: a typo from a hand edit, then any save on the plugin's
    page, and every key the page did not send was gone."""
    import core.routes.plugins as rp
    monkeypatch.setattr(rp, '_propagate_settings_change', lambda name, effective: None)
    broken = '{"model": "slow", "servers": {"mine": {}},'            # cut short
    plug.write_text(broken, encoding='utf-8')
    with pytest.raises(ps.Unreadable, match="can't be read"):
        rp.patch_plugin_settings('secretplug', {'voice_id': 'v1'})
    assert plug.read_text(encoding='utf-8') == broken, "not a byte of it is changed"
    assert plug.with_suffix('.json.corrupt').read_text(encoding='utf-8') == broken, "and a copy is kept beside it"
    c, csrf = client
    r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf}, json={'settings': {'voice_id': 'v1'}})
    assert r.status_code == 409 and "nothing was saved over it" in r.json()['detail']
    plug.write_text('["not", "an", "object"]', encoding='utf-8')
    with pytest.raises(ps.Unreadable):
        ps.read_for_write(plug, 'secretplug')
    plug.unlink()
    assert ps.read_for_write(plug, 'secretplug') == {}               # no file is no settings yet, as before


def test_a_settings_save_that_is_not_an_object_is_a_400(plug, store, client):
    c, csrf = client
    r = c.put('/api/webui/plugins/secretplug/settings', headers={'X-CSRF-Token': csrf}, json=['a', 'list'])
    assert r.status_code == 400


def test_the_other_writers_of_a_settings_file_hold_its_one_lock_and_use_its_one_reader():
    """The MCP client's server list and Remembrance's prefs move each had a
    lock of their own, so they could write over the page's save and the
    boot-time move of a secret, and each took an unreadable file for empty."""
    from core.paths import PROJECT_ROOT
    mcp = (PROJECT_ROOT / 'core/plugins/mcp_client/routes/servers.py').read_text(encoding='utf-8')
    rem = (PROJECT_ROOT / 'core/plugins/remembrance/ops.py').read_text(encoding='utf-8')
    assert "with plugin_settings.lock('mcp_client'):" in mcp and "plugin_settings.read_for_write(settings_path, 'mcp_client')" in mcp
    assert "with plugin_settings.lock(PLUGIN):" in rem and "plugin_settings.read_for_write(path, PLUGIN)" in rem
    assert 'existing = {}' not in mcp.split('def _update_servers')[1].split('def ')[0]


# ── a purge lets go of what the plugin holds open, and of its stored accounts (2026-12-10) ──

def test_purging_a_plugin_takes_the_accounts_it_keeps_in_the_credential_store(plug, store, tmp_path, monkeypatch):
    """A calendar's CalDAV logins and a social connection live in the store's
    own account table, not in the plugin's state: a purge (and an uninstall)
    left every password there for good."""
    folder = tmp_path / 'plugin_state'
    folder.mkdir()
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', folder)
    monkeypatch.setattr(plugin_loader, '_plugin_state_cache', {})
    assert store.set_plugin_account('secretplug', 'work', fields={'url': 'https://dav.example'}, secrets={'password': 'pw-not-real'})
    assert store.set_plugin_account('secretplug', 'home', fields={}, secrets={'password': 'pw2-not-real'})
    assert store.set_plugin_account('other', 'work', fields={}, secrets={'password': 'theirs-not-real'})
    out = plugin_loader.purge_plugin_data('secretplug')
    assert out['accounts'] == 2 and store.list_plugin_accounts('secretplug') == []
    assert 'secretplug' not in (_on_disk(store).get('plugin_accounts') or {})
    assert store.has_plugin_account('other', 'work')                        # another plugin's are not this purge's
    assert plugin_loader.purge_plugin_data('secretplug')['accounts'] == 0


def test_accounts_that_cannot_be_removed_stay_as_they_were(store):
    assert store.set_plugin_account('secretplug', 'work', fields={}, secrets={'password': 'pw-not-real'})
    with patch.object(store, '_save', lambda: False):
        assert store.forget_plugin_accounts('secretplug') == -1
    assert store.has_plugin_account('secretplug', 'work')                   # memory as the file is
    assert store.forget_plugin_accounts('never-had-any') == 0
    assert store.forget_plugin_accounts('../bad name') == 0


def test_a_running_plugin_lets_go_of_its_files_before_they_are_deleted_and_comes_back_after(plug, store, tmp_path, monkeypatch):
    """A calendar keeps its database open. Deleted under it, the "purged"
    calendar went on answering from the unlinked file until the next start."""
    folder = tmp_path / 'plugin_state'
    folder.mkdir()
    db = folder / 'secretplug_store.db'
    db.write_text('rows', encoding='utf-8')
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', folder)
    monkeypatch.setattr(plugin_loader, '_plugin_state_cache', {})
    order = []
    monkeypatch.setitem(plugin_loader._plugins['secretplug'], 'loaded', True)
    monkeypatch.setattr(plugin_loader, 'unload_plugin', lambda name, **k: order.append(('stopped', name, db.exists())))
    monkeypatch.setattr(plugin_loader, 'reload_plugin', lambda name: order.append(('started', name, db.exists())))
    plugin_loader.purge_plugin_data('secretplug')
    assert order == [('stopped', 'secretplug', True), ('started', 'secretplug', False)]

    order.clear()                                                           # one that is not running is not started
    monkeypatch.setitem(plugin_loader._plugins['secretplug'], 'loaded', False)
    plugin_loader.purge_plugin_data('secretplug')
    assert order == []


def test_a_purge_says_what_it_could_not_do(plug, store, tmp_path, monkeypatch):
    """It answered "done" in green while the plugin stayed off (reload_plugin
    reports its own failure in the log only) and while the accounts it could
    not remove were still in the store."""
    folder = tmp_path / 'plugin_state'
    folder.mkdir()
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', folder)
    monkeypatch.setattr(plugin_loader, '_plugin_state_cache', {})
    monkeypatch.setitem(plugin_loader._plugins['secretplug'], 'loaded', True)

    def stop(name, **k):
        plugin_loader._plugins[name]['loaded'] = False
    monkeypatch.setattr(plugin_loader, 'unload_plugin', stop)
    monkeypatch.setattr(plugin_loader, 'reload_plugin', lambda name: None)          # it does not come back
    assert plugin_loader.purge_plugin_data('secretplug')['back'] is False

    def start(name):
        plugin_loader._plugins[name]['loaded'] = True
    monkeypatch.setitem(plugin_loader._plugins['secretplug'], 'loaded', True)
    monkeypatch.setattr(plugin_loader, 'reload_plugin', start)
    out = plugin_loader.purge_plugin_data('secretplug')
    assert out['back'] is True and 'accounts_left' not in out

    monkeypatch.setitem(plugin_loader._plugins['secretplug'], 'loaded', False)    # one that was off says nothing of it
    assert 'back' not in plugin_loader.purge_plugin_data('secretplug')

    assert store.set_plugin_account('secretplug', 'work', fields={}, secrets={'password': 'pw-not-real'})
    with patch.object(store, '_save', lambda: False):
        out = plugin_loader.purge_plugin_data('secretplug')
    assert out.get('accounts_left') is True and out['accounts'] == 0
    assert store.has_plugin_account('secretplug', 'work')
