"""[REGRESSION_GUARD] The gates on what comes from OUTSIDE the data folder (2.18, stop D3).

The data folder says which Sapphire last used it (core/datastamp.py). Three
things do not come from there, and each could be newer than this version with
nothing saying so: a plugin (a store zip written for a newer plugin API), the
vault file (copied in by hand), and a device's firmware. Each has a field that
says "I need at least this", and until 2.18 nothing obeyed it: the plugin
loaded and broke, the vault was renamed aside as corrupt, the firmware was
flashed.

The field names and the vault header's "v" are frozen: every Sapphire from
2.18 on reads them with the code it has.
"""
import asyncio
import io
import json
import struct
import threading
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import core.plugin_loader as pl
import core.prompt_vault as pv
from core.devices import firmware
from core.hooks import HookEvent, HookRunner

ROOT = Path(__file__).parent.parent
HAVE = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
NEWER = '99.0.0'


# ── plugins ──

@pytest.mark.parametrize('manifest, want', [
    ({'min_core_version': NEWER}, NEWER), ({'min_sapphire_version': NEWER}, NEWER),      # the store's name for it
    ({'min_core_version': HAVE}, ''), ({'min_core_version': '2.13.0'}, ''), ({}, ''),
    ({'min_core_version': 'soon'}, ''), ({'min_core_version': None}, ''), ('not a manifest', ''),
    ({'min_core_version': True}, ''), ({'min_core_version': 99}, '99'),
])
def test_one_rule_says_whether_this_sapphire_is_too_old_for_a_plugin(manifest, want):
    assert pl.core_too_old(manifest) == want
    if want:
        words = pl.core_too_old_words('demo', want)
        assert want in words and HAVE in words and 'Update Sapphire' in words


def _loader(tmp_path, manifest):
    plugins = tmp_path / 'plugins'
    d = plugins / manifest['name']
    (d / 'hooks').mkdir(parents=True)
    (d / 'plugin.json').write_text(json.dumps(manifest), encoding='utf-8')
    (d / 'hooks' / 'h.py').write_text("def pre_chat(event): event.metadata['ran'] = True", encoding='utf-8')
    pj = tmp_path / 'plugins.json'
    pj.write_text(json.dumps({'enabled': [manifest['name']]}), encoding='utf-8')
    return plugins, pj


@pytest.mark.parametrize('needs, loads', [(NEWER, False), (HAVE, True), (None, True)])
def test_a_plugin_written_for_a_newer_sapphire_is_not_loaded_and_says_why(tmp_path, needs, loads):
    manifest = {'name': 'from-the-future', 'version': '1.0.0', 'capabilities': {'hooks': {'pre_chat': 'hooks/h.py'}}}
    if needs:
        manifest['min_core_version'] = needs
    plugins, pj = _loader(tmp_path, manifest)
    runner, said = HookRunner(), []
    loader = pl.PluginLoader()
    with patch('core.plugin_loader.SYSTEM_PLUGINS_DIR', plugins), patch('core.plugin_loader.USER_PLUGINS_DIR', tmp_path / 'none'), \
         patch('core.plugin_loader.USER_PLUGINS_JSON', pj), patch('core.plugin_loader.hook_runner', runner), \
         patch('config.ALLOW_UNSIGNED_PLUGINS', True), \
         patch('core.event_bus.publish', lambda *a, **k: said.append(a)):
        loader.scan()
        event = HookEvent()
        runner.fire('pre_chat', event)
    assert bool(event.metadata.get('ran')) is loads, "its code ran" if not loads else "it did not load"
    info = loader.get_plugin_info('from-the-future')
    errors = [e for e in loader._load_errors if e.get('plugin') == 'from-the-future']
    if loads:
        assert not errors and not info.get('needs_core')
    else:
        assert info.get('needs_core') == NEWER and info.get('enabled'), "still switched on: it loads once Sapphire is updated"
        assert errors and NEWER in errors[0]['error'] and HAVE in errors[0]['hint']


def test_a_plugin_written_for_a_newer_sapphire_is_not_installed(client, temp_user_dir, monkeypatch):
    import core.routes.plugins as rp
    monkeypatch.setattr(rp, 'USER_PLUGINS_DIR', temp_user_dir / 'plugins', raising=False)
    monkeypatch.setattr(pl, 'USER_PLUGINS_DIR', temp_user_dir / 'plugins')
    mock_pl = MagicMock()
    mock_pl.get_plugin_info.return_value = None
    mock_pl._lock, mock_pl._plugins = threading.RLock(), {}
    monkeypatch.setattr(pl, 'plugin_loader', mock_pl)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('future_plugin/plugin.json', json.dumps({
            'name': 'future_plugin', 'version': '1.0.0', 'author': 'a', 'description': 'd', 'min_core_version': NEWER}))
    c, csrf = client
    r = c.post('/api/plugins/install', headers={'X-CSRF-Token': csrf},
               files={'file': ('future_plugin.zip', buf.getvalue(), 'application/zip')})
    assert r.status_code == 400, r.text
    assert NEWER in r.json()['detail'] and 'Update Sapphire' in r.json()['detail']
    assert not (temp_user_dir / 'plugins' / 'future_plugin').exists(), "nothing was copied"


def test_an_update_the_installer_would_refuse_is_not_offered_as_one():
    src = (ROOT / 'core' / 'routes' / 'plugins.py').read_text(encoding='utf-8')
    at = src.index('needs = core_too_old(remote_manifest)')
    assert '"update_available": is_newer(remote_version, current_version) and not needs' in src[at:at + 300]
    assert '"reason": "needs_sapphire"' in src[at:at + 400]
    page = (ROOT / 'interfaces/web/static/views/settings-tabs/plugins.js').read_text(encoding='utf-8')
    assert "result.reason === 'needs_sapphire'" in page and 'p.needs_core' in page
    assert 'item.needs_sapphire' in (ROOT / 'interfaces/web/static/views/store.js').read_text(encoding='utf-8')
    assert '"needs_core": info.get("needs_core")' in src, "the Plugins page is told"


def test_every_install_door_keeps_the_rule():
    """The zip installer and her own store tool: each already asks the name rule, and each asks this one."""
    doors = [p for p in (ROOT / 'core').rglob('*.py')
             if '/tests/' not in p.as_posix() and 'claude-code' not in p.as_posix() and p.name != 'plugin_loader.py'
             and 'core_name_collision(' in p.read_text(encoding='utf-8')]
    assert sorted(p.name for p in doors) == ['plugins.py', 'store_tools.py']
    for p in doors:
        src = p.read_text(encoding='utf-8')
        assert 'core_too_old(manifest)' in src, p.name


def test_the_store_never_shows_as_an_update_what_this_sapphire_cannot_install():
    import core.api_fastapi  # noqa: F401
    from core.routes import store
    index = {store._normalize_url('https://github.com/a/b'): {'name': 'b', 'version': '1.0.0'}}
    plain = store._annotate_item({'github_url': 'https://github.com/a/b', 'version': '2.0.0'}, index)
    assert plain['installed_state'] == 'update_available' and 'needs_sapphire' not in plain
    ahead = store._annotate_item({'github_url': 'https://github.com/a/b', 'version': '2.0.0',
                                  'min_sapphire_version': NEWER}, index)
    assert ahead['installed_state'] == 'current' and ahead['needs_sapphire'] == NEWER
    new = store._annotate_item({'github_url': 'https://github.com/x/y', 'version': '1.0.0', 'min_sapphire_version': NEWER}, index)
    assert new['installed_state'] == 'none' and new['needs_sapphire'] == NEWER


# ── the vault ──

@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(pv, 'VAULT_PATH', tmp_path / 'prompt_vault.enc')
    monkeypatch.setattr(pv, 'REFS_PATH', tmp_path / 'vault_refs.json')
    monkeypatch.setattr(pv, '_N', 2 ** 10)
    monkeypatch.setattr(pv, '_idle_seconds', lambda: 1800.0)
    monkeypatch.setattr(pv, '_publish', lambda action: None)
    monkeypatch.setattr(pv, '_handoff_active', lambda gone: None)
    pv.stop()
    pv._key = pv._salt = pv._data = None
    pv._refs, pv._refs_loaded = {}, False
    yield pv
    pv.stop()
    pv._key = pv._salt = pv._data = None
    pv._refs, pv._refs_loaded = {}, False


def _as_form(blob, form, drop=()):
    """The same vault file with its header saying another form (as a newer Sapphire would write it)."""
    hlen = struct.unpack('>I', blob[12:16])[0]
    hdr = json.loads(blob[16:16 + hlen])
    hdr['v'] = form
    for k in drop:
        hdr.pop(k, None)
    header = json.dumps(hdr).encode()
    return blob[:12] + struct.pack('>I', len(header)) + header + blob[16 + hlen:]


@pytest.mark.parametrize('drop', [(), ('n', 'r', 'p'), ('salt',)])        # a newer form may keep its keys elsewhere
def test_a_vault_of_a_newer_form_is_refused_and_left_exactly_where_it_is(vault, tmp_path, drop):
    assert pv.setup('the passphrase')[0]
    pv.lock()
    newer = _as_form(pv.VAULT_PATH.read_bytes(), pv.VAULT_FORM + 1, drop)
    pv.VAULT_PATH.write_bytes(newer)
    assert pv.unlock('the passphrase') == (False, 'newer')
    assert pv.rekey('the passphrase', 'another') == (False, 'newer')
    assert pv.VAULT_PATH.read_bytes() == newer and list(tmp_path.glob('*.bad-*')) == [], "not renamed aside as corrupt"
    with pytest.raises(pv.VaultNewer):
        pv.decrypt_bytes(newer, 'the passphrase')


def test_this_versions_own_vault_and_a_damaged_one_are_as_before(vault, tmp_path):
    assert pv.setup('the passphrase')[0]
    pv.lock()
    assert json.loads(pv.VAULT_PATH.read_bytes()[16:16 + struct.unpack('>I', pv.VAULT_PATH.read_bytes()[12:16])[0]])['v'] == pv.VAULT_FORM
    assert pv.unlock('the passphrase') == (True, '')
    pv.lock()
    pv.VAULT_PATH.write_bytes(_as_form(pv.VAULT_PATH.read_bytes(), pv.VAULT_FORM, drop=('salt',)))   # this form, and broken
    assert pv.unlock('the passphrase') == (False, 'corrupt')
    assert len(list(tmp_path.glob('prompt_vault.enc.bad-*'))) == 1


def test_the_vault_routes_say_it_in_words_and_never_as_corrupt(monkeypatch):
    import core.api_fastapi  # noqa: F401
    from fastapi import HTTPException
    from core.routes import vault as vr
    monkeypatch.setattr(vr, '_managed_guard', lambda: None)
    monkeypatch.setattr(vr, '_FAIL_DELAY_S', 0)
    monkeypatch.setattr(vr.prompt_vault, 'unlock', lambda key: (False, 'newer'))
    monkeypatch.setattr(vr.prompt_vault, 'rekey', lambda cur, new: (False, 'newer'))

    class Req:
        async def json(self):
            return {'key': 'k', 'current': 'k', 'new': 'n'}
    for door in (vr.vault_unlock, vr.vault_rekey):
        with pytest.raises(HTTPException) as e:
            asyncio.run(door(Req(), True))
        assert e.value.status_code == 409 and 'newer Sapphire' in e.value.detail and 'not touched' in e.value.detail


# ── firmware ──

BOARD = {'id': 'cyd28', 'name': 'CYD', 'version': '0.9.0', 'chipFamily': 'ESP32', 'file': 'cyd28-0.9.0.bin',
         'size': 100, 'sha256': 'a' * 64, 'parts': [{'name': 'app', 'offset': 0, 'size': 100, 'sha256': 'b' * 64, 'app': True}]}


def _index(*boards):
    index = json.dumps({'boards': list(boards)}).encode()
    with patch.object(firmware, 'sources', return_value=['https://example.test/']), \
         patch.object(firmware, 'listed', return_value=['https://example.test/']), \
         patch.object(firmware, '_read', return_value=index), patch.object(firmware, '_recent', (0, None, ())), \
         patch.object(firmware, '_cached_boards', return_value={}):
        return firmware.index()


def test_firmware_that_needs_a_newer_sapphire_is_not_offered_and_the_page_says_why():
    out = _index(dict(BOARD, min_sapphire=NEWER), dict(BOARD, id='pendant', min_sapphire=HAVE), dict(BOARD, id='plain'))
    assert sorted(b['id'] for b in out['boards']) == ['pendant', 'plain']
    note = out['sources'][0]['note']
    assert 'cyd28' in note and NEWER in note and HAVE in note and out['sources'][0]['error'] == ''


def test_asking_for_a_board_that_is_not_offered_says_why():
    index = json.dumps({'boards': [dict(BOARD, min_sapphire=NEWER), dict(BOARD, id='plain')]}).encode()
    with patch.object(firmware, 'sources', return_value=['https://example.test/']), \
         patch.object(firmware, '_read', return_value=index), patch.object(firmware, '_recent', (0, None, ())), \
         patch.object(firmware, '_cached_boards', return_value={}):
        with pytest.raises(firmware.FirmwareError, match=f'needs Sapphire {NEWER}'):
            firmware.board('cyd28', fresh=True)                # an update over the air asks this way
        with pytest.raises(firmware.FirmwareError, match="No firmware for a 'nosuch'"):
            firmware.board('nosuch', fresh=True)
        assert firmware.board('plain')['id'] == 'plain'


def test_a_source_whose_every_board_needs_a_newer_sapphire_says_so():
    out = _index(dict(BOARD, min_sapphire=NEWER))
    assert out['boards'] == [] and NEWER in out['sources'][0]['error']


def test_a_minimum_that_is_not_a_version_stops_nothing():
    for odd in ('', None, 'soon', True):
        assert [b['id'] for b in _index(dict(BOARD, min_sapphire=odd))['boards']] == ['cyd28'], odd


def test_firmware_cached_by_a_newer_sapphire_is_not_offered_from_the_cache(tmp_path, monkeypatch):
    home = tmp_path / 'cyd28' / '0.9.0'
    home.mkdir(parents=True)
    (home / 'app.bin').write_bytes(b'x' * 100)
    (home / firmware.MARK).write_text(json.dumps(dict(BOARD, min_sapphire=NEWER)))
    monkeypatch.setattr(firmware, 'CACHE', tmp_path)
    assert firmware._cached_boards() == {}
    (home / firmware.MARK).write_text(json.dumps(BOARD))
    assert list(firmware._cached_boards()) == ['cyd28']


# ── found by the pre-release hunt: a minimum that is not a version let everything through ──

@pytest.mark.parametrize('written, means', [('>=99.0.0', '99.0.0'), ('^99.0', '99.0'), ('99.x', '99'), ('~ 99.1', '99.1'),
                                             ('>=2.13.0', ''), ('the next one', ''), ('>=', '')])
def test_a_minimum_written_the_way_people_write_one_is_held_to(written, means):
    """The lenient parser read '>=99.0.0' as 0.0.0: the plugin loaded, the firmware was offered."""
    assert pl.core_too_old({'min_core_version': written}) == means
    from core.devices import firmware
    assert firmware._needs_newer(written) == means


def test_packages_are_not_installed_for_a_plugin_the_loader_holds_back(monkeypatch):
    """Two doors install a plugin's packages; one of them checked nothing."""
    from core import extras
    monkeypatch.setattr(pl.plugin_loader, 'get_plugin_info', lambda name: {'verified': True, 'needs_core': '99.0.0'})
    with pytest.raises(extras.ExtraError, match='needs Sapphire 99.0.0'):
        extras._plugin_may({'plugin': 'held-back'})
    monkeypatch.setattr(pl.plugin_loader, 'get_plugin_info', lambda name: {'verified': False, 'verify_tier': 'tampered', 'verify_msg': 'hash mismatch'})
    with pytest.raises(extras.ExtraError, match='not verified'):
        extras._plugin_may({'plugin': 'tampered'})
    monkeypatch.setattr(pl.plugin_loader, 'get_plugin_info', lambda name: {'verified': True})
    extras._plugin_may({'plugin': 'fine'})
    extras._plugin_may({'label': 'a core set'})
    # and through the door itself: nothing is begun for one that is held back
    import types
    info = {'name': 'held', 'path': '/x', 'verified': True, 'needs_core': '99.0.0',
            'manifest': {'pip_dependencies': ['a-package-nobody-has>=1']}}
    monkeypatch.setattr(pl, 'plugin_loader', types.SimpleNamespace(get_plugin_info=lambda n: info if n == 'held' else None,
                                                                   reload_plugin=lambda n: None))
    monkeypatch.setattr(extras, '_job', None)
    with pytest.raises(extras.ExtraError, match='needs Sapphire 99.0.0'):
        extras.start('plugin:held')
    assert extras._job is None, "a job was begun"
