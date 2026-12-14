"""A site's Application Password is in the encrypted credential store, never in
the plugin's state (v3 rung 4-9f-3).

The state file is user/plugin_state/wordpress.json: in user/, so in every
backup, in plain text. The password is kept with core.plugin_settings
(keep_account_secret / account_secret); a row written before this still
carries `app_password` until core moves it at a start, and is honoured until
then. Nothing here is a real password, and every file lives in a temp folder.
"""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import core.credentials_manager as cm
from core import plugin_settings as ps
import plugins.wordpress.routes.manage as mg
import plugins.wordpress.tools.wordpress as wp


class FakeState:
    def __init__(self, data=None):
        self.d = dict(data or {})

    def get(self, k, default=None):
        return self.d.get(k, default)

    def save(self, k, v):
        self.d[k] = v

    def update_with_lock(self, k, fn, default=None):
        self.d[k] = fn(self.d.get(k, default))


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A credential store and a plugin state of the test's own."""
    with patch('core.credentials_manager.CREDENTIALS_FILE', tmp_path / 'credentials.json'), \
         patch('core.credentials_manager.SCRAMBLE_SALT_FILE', tmp_path / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', tmp_path):
        store = cm.CredentialsManager()
        monkeypatch.setattr(cm, 'credentials', store)
        monkeypatch.setattr(ps, 'home', lambda: HOME)
        st = FakeState()
        monkeypatch.setattr(mg, '_state', lambda: st)
        monkeypatch.setattr(wp, '_state', lambda: st)
        yield st, store


BODY = {'base_url': 'https://blog.example', 'username': 'writer', 'label': 'Blog'}
HOME = 'f' * 32          # this data folder's id: what a kept secret is keyed by (core/plugin_settings.py)


def _at(site):
    return (HOME, 'accounts', 'wordpress', site, 'app_password')


def test_a_saved_password_goes_to_the_store_and_never_into_the_state(site):
    st, store = site
    assert mg.put_account('blog', body={**BODY, 'app_password': 'app-pass-not-real'}) == {'success': True, 'scope': 'blog'}
    assert st.d['accounts']['blog'] == {'base_url': 'https://blog.example', 'username': 'writer', 'label': 'Blog'}
    assert 'not-real' not in json.dumps(st.d)
    assert 'not-real' not in store._path.read_text(encoding='utf-8') + store._kept.path.read_text(encoding='utf-8')
    assert store.get_kept(_at('blog')) == 'app-pass-not-real'
    assert mg.list_accounts()['accounts'][0]['has_password'] is True
    assert 'not-real' not in json.dumps(mg.list_accounts())
    # a blank password on an edit keeps it; a typed one replaces it
    assert mg.put_account('blog', body={**BODY, 'username': 'editor'})['success']
    assert store.get_kept(_at('blog')) == 'app-pass-not-real'
    assert mg.put_account('blog', body={**BODY, 'app_password': 'new-pass-not-real'})['success']
    assert store.get_kept(_at('blog')) == 'new-pass-not-real'


def test_the_tool_signs_in_with_the_stored_password(site):
    st, _store = site
    assert mg.put_account('blog', body={**BODY, 'app_password': 'app-pass-not-real'})['success']
    seen = {}

    class _Resp:
        status_code = 200
        text = '{}'

        def json(self):
            return {'ok': True}
    with patch.object(wp.net, 'request', lambda method, url, **kw: seen.update(kw) or _Resp()):
        data, err = wp._wp_request('blog', 'GET', '/posts')
    assert err is None and seen['auth'] == ('writer', 'app-pass-not-real')


def test_a_row_from_before_still_works_until_core_moves_it(site):
    """An install that has not restarted since the upgrade, or a password the
    move had to leave (the store held another one): the row's own is used."""
    st, store = site
    st.d['accounts'] = {'old': {**BODY, 'app_password': 'old-plain-not-real'}}
    assert mg.list_accounts()['accounts'][0]['has_password'] is True
    seen = {}

    class _Resp:
        status_code = 200
        text = '{}'

        def json(self):
            return {}
    with patch.object(wp.net, 'request', lambda method, url, **kw: seen.update(kw) or _Resp()):
        wp._wp_request('old', 'GET', '/posts')
    assert seen['auth'] == ('writer', 'old-plain-not-real')
    # an edit that leaves the password alone leaves it where it is
    assert mg.put_account('old', body={**BODY, 'username': 'editor'})['success']
    assert st.d['accounts']['old']['app_password'] == 'old-plain-not-real'
    # core's move takes it out (the manifest names the field)
    manifest = json.loads((Path(mg.__file__).parent.parent / 'plugin.json').read_text(encoding='utf-8'))
    spec = manifest['capabilities']['state_secrets']
    assert ps.state_secrets(spec) == [('accounts', 'app_password')]
    assert ps.move_state_plaintext('wordpress', spec, st)['moved'] == ['old.app_password']
    assert 'app_password' not in st.d['accounts']['old'] and mg.list_accounts()['accounts'][0]['has_password'] is True
    # and a typed one replaces a plain copy that was still there
    st.d['accounts']['old']['app_password'] = 'a-stale-plain-copy-not-real'
    assert mg.put_account('old', body={**BODY, 'app_password': 'typed-not-real'})['success']
    assert 'app_password' not in st.d['accounts']['old']
    assert ps.account_secret('wordpress', 'old', 'app_password', st.d['accounts']['old']) == 'typed-not-real'


def test_a_password_the_store_refuses_changes_nothing(site):
    st, store = site
    assert mg.put_account('blog', body={**BODY, 'app_password': 'app-pass-not-real'})['success']
    before = json.dumps(st.d, sort_keys=True)
    with patch.object(store._kept, 'save', lambda: False):
        r = mg.put_account('blog', body={**BODY, 'username': 'someone', 'app_password': 'x-not-real'})
    assert r['success'] is False and 'encrypted store' in r['detail']
    assert json.dumps(st.d, sort_keys=True) == before, "the rest of the edit went in without the password"
    assert mg.put_account('_odd', body={**BODY, 'app_password': 'x-not-real'})['success'], "any site name the page allows"
    assert store.get_kept(_at('_odd')) == 'x-not-real'


def test_a_new_site_never_inherits_a_password_left_under_its_name(site):
    """A site removed while the store could not be changed leaves its
    password there. A new site of that name starts with the password typed
    now, or none: the old one is not sent to the URL typed for the new one."""
    st, store = site
    assert store.keep({_at('blog'): 'left-from-before-not-real'})
    assert mg.put_account('blog', body=BODY)['success']
    assert mg.list_accounts()['accounts'][0]['has_password'] is False and store.get_kept(_at('blog')) is None
    assert mg.put_account('blog', body={**BODY, 'app_password': 'mine-not-real'})['success']
    assert store.get_kept(_at('blog')) == 'mine-not-real'
    # the leftover could not be removed: no site is made that would use it
    assert store.keep({_at('shop'): 'left-from-before-not-real'})
    with patch.object(ps, 'drop_account', lambda plugin, account: False):
        r = mg.put_account('shop', body=BODY)
        assert r['success'] is False and 'old password' in r['detail'] and 'shop' not in st.d['accounts']
        assert mg.put_account('shop', body={**BODY, 'app_password': 'typed-not-real'})['success'], "a typed one replaces it"
    assert store.get_kept(_at('shop')) == 'typed-not-real'


def test_another_data_folders_site_of_the_same_name_is_never_touched(site, monkeypatch):
    """Two Sapphires under one OS user, each with a site called `blog`."""
    st, store = site
    assert mg.put_account('blog', body={**BODY, 'app_password': 'A-pass-not-real'})['success']
    monkeypatch.setattr(ps, 'home', lambda: 'e' * 32)
    st.d.clear()
    assert mg.put_account('blog', body={**BODY, 'base_url': 'https://b.example'})['success']
    assert mg.list_accounts()['accounts'][0]['has_password'] is False, "answered the other folder's password"
    assert mg.put_account('blog', body={**BODY, 'app_password': 'B-pass-not-real'})['success']
    assert mg.delete_account('blog') == {'success': True}
    monkeypatch.setattr(ps, 'home', lambda: HOME)
    assert store.get_kept(_at('blog')) == 'A-pass-not-real'


def test_removing_a_site_takes_its_password_out_of_the_store(site):
    st, store = site
    assert mg.put_account('blog', body={**BODY, 'app_password': 'app-pass-not-real'})['success']
    assert mg.delete_account('blog') == {'success': True}
    assert store.get_kept(_at('blog')) is None and 'blog' not in st.d['accounts']


def test_a_refused_save_leaves_the_stored_password_exactly_as_it_was(site):
    """The store used to keep the new one in memory after a save it refused:
    the page said "nothing was changed" and the tool signed in with it."""
    st, store = site
    assert mg.put_account('blog', body={**BODY, 'app_password': 'app-pass-not-real'})['success']
    with patch.object(store._kept, 'save', lambda: False):
        r = mg.put_account('blog', body={**BODY, 'app_password': 'never-saved-not-real'})
        assert r['success'] is False
        assert ps.account_secret('wordpress', 'blog', 'app_password', st.d['accounts']['blog']) == 'app-pass-not-real'
        r = mg.put_account('fresh', body={**BODY, 'app_password': 'never-saved-not-real'})
        assert r['success'] is False and 'could not be written' in r['detail']
    assert store.get_kept(_at('fresh')) is None
    assert mg.put_account('fresh', body={**BODY, 'app_password': 'second-try-not-real'})['success'], \
        "the refused try left an entry behind that blocked the name"
    kept = store._kept.path
    had = kept.read_bytes()
    kept.write_text('{ this is not json', encoding='utf-8')       # the kept secrets' own file, damaged
    try:
        r = mg.put_account('blog', body={**BODY, 'app_password': 'x-not-real'})
    finally:
        kept.write_bytes(had)
    assert r['success'] is False and "can't be read" in r['detail']


def test_a_site_whose_removal_could_not_be_saved_keeps_its_password(site):
    st, store = site
    assert mg.put_account('blog', body={**BODY, 'app_password': 'app-pass-not-real'})['success']
    with patch.object(st, 'save', side_effect=OSError('disk full')):
        with pytest.raises(OSError):
            mg.delete_account('blog')
    assert store.get_kept(_at('blog')) == 'app-pass-not-real'
    # a name that is no site here removes nothing from the store
    assert store.keep({_at('elsewhere'): 'someone-elses-not-real'})
    assert mg.delete_account('elsewhere') == {'success': True}
    assert store.get_kept(_at('elsewhere')) == 'someone-elses-not-real'
