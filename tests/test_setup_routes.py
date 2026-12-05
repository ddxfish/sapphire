"""Setup wizard state (2026-10-22, tmp/setup-wizard-plan.md wave 3): the state
door validates, stamps consent server-side and lists the steps that apply; the
featured list follows the loader; the old int step migrates on load."""
import json
import threading
from types import SimpleNamespace

import pytest

import core.api_fastapi  # noqa: F401 — the app wires the routes; a route module imported first is a circular import
from core.routes import setup as setup_routes
from fastapi import HTTPException


@pytest.fixture
def mem_settings(monkeypatch):
    """settings.set/get on a dict, never the disk."""
    store = {}
    sm = setup_routes.settings
    monkeypatch.setattr(sm, 'set', lambda key, value, persist=False, _skip_callbacks=False: store.__setitem__(key, value))
    monkeypatch.setattr(sm, 'get', lambda key, default=None: store.get(key, default))
    monkeypatch.setattr(sm, 'is_managed', lambda: False)
    monkeypatch.setattr(sm, 'is_docker', lambda: False)
    monkeypatch.setattr(setup_routes, '_packages', lambda: {'tts': True, 'stt': False, 'wakeword': True})
    monkeypatch.setattr(setup_routes, '_check_brain_after_finish', lambda: None)   # it asks the real providers
    return store


def test_steps_follow_the_install(monkeypatch, mem_settings):
    sm = setup_routes.settings
    # the kind of setup decides the steps (2026-11-15): none picked = the welcome and the pick
    assert setup_routes.step_ids() == ['consent', 'mode']
    mem_settings['SETUP_MODE'] = 'easy'
    assert setup_routes.step_ids() == ['consent', 'mode', 'easy']
    mem_settings['SETUP_MODE'] = 'nope'                 # a kind that left: nothing picked
    assert setup_routes.step_ids() == ['consent', 'mode']
    mem_settings['SETUP_MODE'] = 'advanced'
    assert setup_routes.step_ids() == ['consent', 'mode'] + list(setup_routes.ADVANCED)
    assert set(setup_routes.step_ids('easy')) | set(setup_routes.step_ids('advanced')) == set(setup_routes.ALL_STEPS)
    monkeypatch.setattr(sm, 'is_docker', lambda: True)
    assert 'audio' not in setup_routes.step_ids() and 'voice' in setup_routes.step_ids()
    monkeypatch.setattr(sm, 'is_managed', lambda: True)
    ids = setup_routes.step_ids()
    assert 'voice' not in ids and 'audio' not in ids and ids[0] == 'consent' and ids[-1] == 'next'
    assert setup_routes.step_ids('easy') == ['consent', 'mode', 'easy']


def test_state_reads_the_keys_and_drops_an_unknown_step(mem_settings):
    mem_settings.update(SETUP_COMPLETE=True, SETUP_STEP='brain', SETUP_CONSENT='2026-10-22T18:00:00+00:00',
                        SETUP_MODE='advanced')
    s = setup_routes.state()
    assert s['complete'] is True and s['step'] == 'brain' and s['consent'] == '2026-10-22T18:00:00+00:00'
    assert s['mode'] == 'advanced' and s['modes'] == ['easy', 'advanced']
    mem_settings['SETUP_MODE'] = 'easy'               # a step of the other kind starts over
    assert setup_routes.state()['step'] == ''
    mem_settings['SETUP_MODE'] = 'advanced'
    assert s['packages'] == {'tts': True, 'stt': False, 'wakeword': True}
    assert s['managed'] is False and s['docker'] is False
    mem_settings['SETUP_STEP'] = 'identity'          # the old wizard's step name
    assert setup_routes.state()['step'] == ''


def test_apply_validates_and_stamps_consent(mem_settings):
    for bad in ({'complete': 'yes'}, {'step': 'identity'}, {'step': 3}, {'consent': False}, 'nope',
                {'mode': 'nope'}, {'mode': ''}, {'step': 'voice'}, {'mode': 'easy', 'step': 'voice'}):
        with pytest.raises(HTTPException) as e:
            setup_routes.apply(bad)
        assert e.value.status_code == 400
    assert mem_settings == {}                          # a refused change stores nothing
    out = setup_routes.apply({'mode': 'advanced', 'step': 'voice', 'consent': True, 'ignored': 1})
    assert mem_settings['SETUP_STEP'] == 'voice' and mem_settings['SETUP_MODE'] == 'advanced'
    assert out['mode'] == 'advanced' and 'voice' in out['steps']
    assert mem_settings['SETUP_CONSENT'].startswith('20') and '+00:00' in mem_settings['SETUP_CONSENT']
    assert out['step'] == 'voice' and out['consent'] == mem_settings['SETUP_CONSENT']
    setup_routes.apply({'complete': True, 'step': ''})
    assert mem_settings['SETUP_COMPLETE'] is True and mem_settings['SETUP_STEP'] == ''


def test_state_routes(client, mem_settings):
    c, csrf = client
    r = c.get('/api/setup/state')
    assert r.status_code == 200 and r.json()['complete'] is False and r.json()['steps'][0] == 'consent'
    r = c.put('/api/setup/state', json={'step': 'nope'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 400
    r = c.put('/api/setup/state', json={'step': 'plugins'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 400                        # no kind of setup picked: not one of its steps
    r = c.put('/api/setup/state', json={'mode': 'advanced', 'step': 'plugins'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200 and r.json()['step'] == 'plugins' and r.json()['mode'] == 'advanced'
    r = c.put('/api/setup/state', json={'mode': 'easy'}, headers={'X-CSRF-Token': csrf})
    assert r.json()['steps'] == ['consent', 'mode', 'easy'] and r.json()['step'] == ''


def test_featured_follows_the_loader(monkeypatch, tmp_path):
    (tmp_path / 'discord' / 'web').mkdir(parents=True)
    (tmp_path / 'discord' / 'web' / 'index.js').write_text('', encoding='utf-8')
    infos = {
        'mindpalace': {'name': 'mindpalace', 'enabled': False, 'loaded': False, 'path': str(tmp_path / 'mp'),
                       'manifest': {'icon': '🏛️', 'description': 'long words', 'settingsUI': 'none'}, 'missing_deps': []},
        'memory': {'name': 'memory', 'enabled': True, 'loaded': True, 'path': str(tmp_path / 'mem'),
                   'manifest': {'icon': '🧠', 'capabilities': {'settings': [{'key': 'x'}]}}, 'missing_deps': []},
        'discord': {'name': 'discord', 'enabled': False, 'loaded': False, 'path': str(tmp_path / 'discord'),
                    'manifest': {'icon': '🎮'}, 'missing_deps': ['py-cord']},
        # telegram, email, homeassistant, coding-harness, webcam, screenshot: not scanned here (managed_hide, or not shipped) -> dropped
        # memory: scanned (someone installed a copy of the classic engine) and still not offered: it is not featured
    }
    import core.plugin_loader as pl
    import core.routes.plugins as rp
    monkeypatch.setattr(pl, 'plugin_loader', SimpleNamespace(get_plugin_info=lambda n: infos.get(n)))
    monkeypatch.setattr(rp, '_plugin_display_title', lambda m, n: n.title())
    monkeypatch.setattr(rp, '_safe_emoji_icon', lambda i: i or '')
    out = setup_routes.featured()
    assert [p['name'] for p in out] == ['mindpalace', 'discord']
    mp, dc = out
    assert mp['group'] is None and dc['group'] is None               # the memory pair is gone: Mind Palace is a tick like the rest
    assert 'has_settings' not in dc and 'legacy' not in mp            # nothing on the step leaves the wizard
    assert mp['enabled'] is False and dc['missing_deps'] == ['py-cord']
    assert mp['title'] == 'Mindpalace' and mp['blurb'] and mp['description'] == 'long words'


def test_featured_ship_on_by_default():
    """2026-10-24: the ungrouped featured plugins arrive ticked on a fresh install
    (`default_enabled` in their manifests; the loader's disabled list still wins)."""
    import json as _json
    from pathlib import Path as _P
    root = _P(setup_routes.__file__).resolve().parents[2] / 'core' / 'plugins'
    names = [n for n, group, _ in setup_routes.FEATURED if group is None]
    assert names and 'mindpalace' in names, "the wizard offers something, her memory among it"
    for n in names:
        m = _json.loads((root / n / 'plugin.json').read_text(encoding='utf-8'))
        assert m.get('default_enabled') is True, f"{n} is featured but does not ship on"
    assert 'piper' not in names and 'remembrance' not in names     # voice providers wake from the Voice step's cards


def _manager(tmp_path, user, nested):
    """Just what _migrate_setup_state and the write need."""
    (tmp_path / 'user').mkdir()
    (tmp_path / 'user' / 'settings.json').write_text(json.dumps(nested), encoding='utf-8')
    from core.settings_manager import SettingsManager
    m = SettingsManager.__new__(SettingsManager)             # the real class, on this tree, without its load
    m._user, m.BASE_DIR, m._last_mtime, m._pending, m._lock = dict(user), tmp_path, None, [], threading.RLock()
    return m


@pytest.mark.parametrize('old,done', [(4, True), (3, True), ('3', True), ('complete', True),
                                      (2, False), (0, False), ('identity', False), (None, False)])
def test_old_step_migrates_on_load(tmp_path, old, done):
    from core.settings_manager import SettingsManager
    m = _manager(tmp_path, {'SETUP_WIZARD_STEP': old, '_wizard_steps': 'words', 'TTS_PROVIDER': 'kokoro'},
                 {'setup': {'SETUP_WIZARD_STEP': old, '_wizard_steps': 'words'}, 'tts': {'TTS_PROVIDER': 'kokoro'}})
    m._migrate_setup_state()
    m._flush_pending()          # the write a boot or a reload does
    assert 'SETUP_WIZARD_STEP' not in m._user and '_wizard_steps' not in m._user
    assert m._user.get('SETUP_COMPLETE', False) is done
    on_disk = json.loads((tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8'))
    assert 'SETUP_WIZARD_STEP' not in on_disk.get('setup', {}) and '_wizard_steps' not in on_disk.get('setup', {})
    assert on_disk.get('setup', {}).get('SETUP_COMPLETE', False) is done
    assert on_disk['tts'] == {'TTS_PROVIDER': 'kokoro'}            # the rest of the file is untouched
    assert m._last_mtime is not None                               # the watcher sees our own write


def test_migration_is_a_no_op_without_the_old_key(tmp_path):
    from core.settings_manager import SettingsManager
    m = _manager(tmp_path, {'SETUP_COMPLETE': False}, {'setup': {'SETUP_COMPLETE': False}})
    before = (tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8')
    m._migrate_setup_state()
    m._flush_pending()          # the write a boot or a reload does
    assert m._user == {'SETUP_COMPLETE': False}
    assert (tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8') == before


def test_a_finished_install_keeps_an_explicit_new_value(tmp_path):
    """SETUP_COMPLETE already written by the new wizard wins over the old int."""
    from core.settings_manager import SettingsManager
    m = _manager(tmp_path, {'SETUP_WIZARD_STEP': 4, 'SETUP_COMPLETE': False}, {'setup': {'SETUP_WIZARD_STEP': 4, 'SETUP_COMPLETE': False}})
    m._migrate_setup_state()
    m._flush_pending()          # the write a boot or a reload does
    assert m._user['SETUP_COMPLETE'] is False
