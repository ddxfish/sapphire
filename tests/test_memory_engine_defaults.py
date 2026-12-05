"""Mind Palace is the shipped default memory engine (2026-10); classic memory
is legacy. The loader pins an existing install to what it runs, so only a
fresh install takes the new default (core/plugin_loader.py
_pin_memory_engine_once)."""
import json
import sqlite3
from pathlib import Path

import pytest

import core.plugin_loader as pl
from core.toolsets import engine_drift as _drift

_REAL_DRIFT_ENGINE = _drift._engine       # taken at import: a conftest fixture replaces it for every test

ROOT = Path(__file__).resolve().parent.parent


def test_mind_palace_is_the_engine_a_fresh_install_gets():
    mp = json.loads((ROOT / 'core/plugins/mindpalace/plugin.json').read_text(encoding='utf-8'))
    assert mp['default_enabled'] is True and mp['essential'] == 'memory'


def _classic(user_dir, memories=0, people=0, goals=0, rag_docs=0):
    user_dir.mkdir(parents=True, exist_ok=True)
    if memories:
        c = sqlite3.connect(user_dir / 'memory.db')
        c.execute('CREATE TABLE memories (id INTEGER PRIMARY KEY, content TEXT)')
        c.executemany('INSERT INTO memories (content) VALUES (?)', [('m',)] * memories)
        c.commit(); c.close()
    if people or rag_docs:
        c = sqlite3.connect(user_dir / 'knowledge.db')
        c.execute('CREATE TABLE knowledge_tabs (id INTEGER PRIMARY KEY, name TEXT, scope TEXT)')
        c.execute('CREATE TABLE knowledge_entries (id INTEGER PRIMARY KEY, tab_id INTEGER, content TEXT)')
        c.execute('CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT)')
        c.execute("INSERT INTO knowledge_tabs (id, name, scope) VALUES (1, 'doc', '__rag__:chat')")
        c.executemany('INSERT INTO knowledge_entries (tab_id, content) VALUES (1, ?)', [('x',)] * rag_docs)
        c.executemany('INSERT INTO people (name) VALUES (?)', [('p',)] * people)
        c.commit(); c.close()
    if goals:
        c = sqlite3.connect(user_dir / 'goals.db')
        c.execute('CREATE TABLE goals (id INTEGER PRIMARY KEY, title TEXT)')
        c.executemany('INSERT INTO goals (title) VALUES (?)', [('g',)] * goals)
        c.commit(); c.close()


def _palace(user_dir, rows=0):
    (user_dir / 'memory').mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(user_dir / 'memory' / 'mind.db')
    c.execute('CREATE TABLE chunks (id INTEGER PRIMARY KEY, content TEXT)')
    c.execute('CREATE TABLE entities (id INTEGER PRIMARY KEY, name TEXT)')
    c.executemany('INSERT INTO chunks (content) VALUES (?)', [('m',)] * rows)
    c.commit(); c.close()


@pytest.fixture
def pin(tmp_path, monkeypatch):
    """(run, state_path, user_dir, notices): run() is the guard against a tmp user/.
    Both engines are installed here, the classic one too: it is not in core
    (v3 rung 3I) but a copy from the store counts the same. The `gone` fixture
    below is the install without it."""
    monkeypatch.setattr(pl.PluginLoader, '_engine_installed', lambda self, name: True)
    user_dir = tmp_path / 'user'
    state = user_dir / 'webui' / 'plugins.json'
    monkeypatch.setattr(pl, 'USER_PLUGINS_JSON', state)
    import core.notify as notify
    notices = []
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: notices.append(k))
    loader = pl.PluginLoader.__new__(pl.PluginLoader)      # only the list readers/writers are exercised
    return loader._pin_memory_engine_once, state, user_dir, notices, state.with_name('memory-engine.json')


def _engine(efile):
    return json.loads(efile.read_text(encoding='utf-8')).get('engine') if efile.exists() else None


def _set_engine(efile, engine):
    efile.parent.mkdir(parents=True, exist_ok=True)
    efile.write_text(json.dumps({'engine': engine}), encoding='utf-8')


def _lists(state):
    d = json.loads(state.read_text(encoding='utf-8')) if state.exists() else {}
    return d.get('enabled', []), d.get('disabled', [])


def _pinned(state):
    return 'memory-engine' in json.loads(state.read_text(encoding='utf-8')).get('pinned', [])


def _state(state, **lists):
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(lists), encoding='utf-8')


def test_counts_classic_rows_but_not_rag_documents(tmp_path):
    _classic(tmp_path / 'a', memories=2, people=1, goals=3, rag_docs=5)
    assert pl.classic_memory_rows(tmp_path / 'a') == 6
    _classic(tmp_path / 'b', rag_docs=5)
    assert pl.classic_memory_rows(tmp_path / 'b') == 0
    assert pl.classic_memory_rows(tmp_path / 'nothing-here') == 0


def test_a_store_that_will_not_open_is_not_an_empty_one(tmp_path):
    (tmp_path / 'memory.db').write_bytes(b'not a database at all' * 100)
    assert pl.classic_memory_rows(tmp_path) is None
    c = sqlite3.connect(tmp_path / 'knowledge.db')                  # an older schema: no people table
    c.execute('CREATE TABLE knowledge_tabs (id INTEGER PRIMARY KEY, name TEXT, scope TEXT)')
    c.execute('CREATE TABLE knowledge_entries (id INTEGER PRIMARY KEY, tab_id INTEGER, content TEXT)')
    c.commit(); c.close()
    (tmp_path / 'memory.db').unlink()
    assert pl.classic_memory_rows(tmp_path) == 0
    _palace(tmp_path, rows=3)
    assert pl.palace_memory_rows(tmp_path) == 3
    assert pl.palace_memory_rows(tmp_path / 'nothing-here') == 0


def test_a_fresh_install_takes_the_new_default_and_the_verdict_is_recorded(pin):
    run, state, user_dir, notices, efile = pin
    assert run() == ({'pinned': ['memory-engine'], 'disabled': ['memory']}, {})
    assert _lists(state) == ([], ['memory']) and _pinned(state) and notices == []
    assert _engine(efile) == 'mindpalace'                    # the verdict's durable home (H8)
    _classic(user_dir, memories=3)                           # a classic row appears later (a restore, a copied user/)
    assert run() == ({}, {})
    assert _lists(state) == ([], ['memory'])                 # decided: never re-judged


def test_rag_documents_alone_are_a_fresh_install(pin):
    run, state, user_dir, notices, efile = pin
    _classic(user_dir, rag_docs=4)
    run()
    assert _lists(state) == ([], ['memory']) and _pinned(state)


def test_classic_on_by_the_old_default_with_data_stays_on(pin):
    run, state, user_dir, notices, efile = pin
    _classic(user_dir, memories=1)
    run()
    assert _lists(state) == (['memory'], ['mindpalace']) and _pinned(state)
    assert [n['key'] for n in notices] == ['memory-engine-pin']
    assert notices[0]['level'] == 'warning' and notices[0]['go'] == {'view': 'settings', 'tab': 'plugins'}
    run()                                                   # idempotent: chosen now
    assert _lists(state) == (['memory'], ['mindpalace']) and len(notices) == 1


def test_classic_explicitly_on_keeps_the_palace_off(pin):
    run, state, user_dir, notices, efile = pin
    _state(state, enabled=['discord', 'memory'], disabled=['email'])
    run()
    assert _lists(state) == (['discord', 'memory'], ['email', 'mindpalace']) and len(notices) == 1


def test_classic_explicitly_off_means_no_engine_as_before(pin):
    run, state, user_dir, notices, efile = pin
    _state(state, enabled=[], disabled=['memory'])
    _classic(user_dir, memories=9)
    run()
    assert _lists(state) == ([], ['memory', 'mindpalace']) and notices == []


def test_palace_already_chosen_is_left_alone(pin):
    run, state, user_dir, notices, efile = pin
    _state(state, enabled=['mindpalace'], disabled=['memory'])
    _classic(user_dir, memories=9)
    run()
    assert _lists(state) == (['mindpalace'], ['memory']) and _pinned(state) and notices == []


def test_a_stale_palace_entry_from_the_old_toggle_bug_yields_to_classic_data(pin):
    run, state, user_dir, notices, efile = pin                     # A3: Mind pressed on a build that wrote enabled, then failed
    _state(state, enabled=['mindpalace'], disabled=[])
    _classic(user_dir, memories=40)
    assert run() == ({'pinned': ['memory-engine'], 'enabled': ['memory'], 'disabled': ['mindpalace']},
                     {'enabled': ['mindpalace']})
    assert _lists(state) == (['memory'], ['mindpalace']) and len(notices) == 1


def test_a_palace_install_with_stray_classic_rows_stays_on_the_palace(pin):
    run, state, user_dir, notices, efile = pin                     # A1 strays, a layer mirror, an old experiment
    _state(state, enabled=['mindpalace'], disabled=[])
    _classic(user_dir, memories=2)
    _palace(user_dir, rows=200)
    run()
    assert _lists(state) == (['mindpalace'], ['memory']) and _pinned(state) and notices == []


def test_both_engines_on_is_settled_by_who_holds_the_data(pin):
    run, state, user_dir, notices, efile = pin                     # A8: the collision toast every boot
    _state(state, enabled=['memory', 'mindpalace'], disabled=[])
    _classic(user_dir, memories=500)
    _palace(user_dir, rows=3)
    run()
    assert _lists(state) == (['memory'], ['mindpalace']) and 'holds your data' in notices[0]['body']
    efile.unlink()                                          # another install with the same shape
    _state(state, enabled=['memory', 'mindpalace'], disabled=[])
    c = sqlite3.connect(user_dir / 'memory' / 'mind.db')
    c.executemany('INSERT INTO chunks (content) VALUES (?)', [('m',)] * 600); c.commit(); c.close()
    run()
    assert _lists(state) == (['mindpalace'], ['memory']) and 'Both engines' in notices[1]['body']


def test_a_tie_goes_to_classic_and_nothing_to_the_palace(pin):
    run, state, user_dir, notices, efile = pin
    _classic(user_dir, memories=5)
    _palace(user_dir, rows=5)
    run()
    assert _lists(state) == (['memory'], ['mindpalace'])


def test_the_verdict_holds_for_the_boot_when_the_file_cannot_be_written(pin, monkeypatch):
    run, state, user_dir, notices, efile = pin                     # A4: AV, OneDrive, a read-only user/
    _classic(user_dir, memories=7)
    monkeypatch.setattr(pl.PluginLoader, '_append_plugins_json', lambda self, pins, drop=None: (_ for _ in ()).throw(PermissionError('held')))
    add, drop = run()
    assert add['enabled'] == ['memory'] and add['disabled'] == ['mindpalace'] and not state.exists()


def test_an_unreadable_store_is_classic_for_the_boot_and_never_recorded(pin):
    run, state, user_dir, notices, efile = pin                     # A5: a locked file, a UNC share
    user_dir.mkdir(parents=True)
    (user_dir / 'memory.db').write_bytes(b'garbage' * 100)
    add, drop = run()
    assert add == {'enabled': ['memory'], 'disabled': ['mindpalace']} and not state.exists() and notices == []
    _palace(user_dir, rows=50)                              # unless the palace is known to hold more
    assert run() == ({'disabled': ['memory']}, {}) and not state.exists() and not efile.exists()


def test_a_malformed_list_in_plugins_json_is_ignored_not_fatal(pin):
    run, state, user_dir, notices, efile = pin                     # A6
    _state(state, enabled=None, disabled='memory', pinned=[3, 'x'])
    loader = pl.PluginLoader.__new__(pl.PluginLoader)
    assert loader._get_enabled_list() == [] and loader._get_disabled_list() == []
    run()
    assert _lists(state) == ([], ['memory']) and _pinned(state)


def test_scan_applies_the_pins_it_could_not_write(monkeypatch, tmp_path):
    monkeypatch.setattr(pl, 'USER_PLUGINS_JSON', tmp_path / 'user' / 'webui' / 'plugins.json')
    loader = pl.PluginLoader.__new__(pl.PluginLoader)
    seen = {}
    monkeypatch.setattr(loader, '_pin_memory_engine_once',
                        lambda: ({'enabled': ['memory'], 'disabled': ['mindpalace']}, {'enabled': ['mindpalace']}))
    monkeypatch.setattr(loader, '_pin_featured_once', lambda: None)
    monkeypatch.setattr(loader, '_get_enabled_list', lambda: ['mindpalace', 'discord'])
    monkeypatch.setattr(loader, '_get_disabled_list', lambda: [])
    monkeypatch.setattr(loader, '_band_move_tripwires', lambda: None)
    monkeypatch.setattr(loader, '_scan_dir', lambda d, band, enabled_list, disabled_list: seen.update(enabled=list(enabled_list), disabled=list(disabled_list)))
    loader._plugins = {}
    try:
        loader.scan()
    except Exception:
        pass                                                # whatever follows the two scans is not under test
    assert seen == {'enabled': ['discord', 'memory'], 'disabled': ['mindpalace']}


def test_ro_uri_keeps_a_share_readable_and_encodes_the_odd_characters():
    from pathlib import PurePosixPath, PureWindowsPath
    from core.fs_utils import ro_uri
    assert ro_uri(PureWindowsPath(r'\\nas\share\sapphire\user\memory.db')) == 'file:////nas/share/sapphire/user/memory.db?mode=ro'
    assert ro_uri(PureWindowsPath(r'C:\Users\me\sapphire\user\memory.db')) == 'file:///C:/Users/me/sapphire/user/memory.db?mode=ro'
    assert ro_uri(PurePosixPath('/home/me/sapphire #1/user/50%.db')) == 'file:///home/me/sapphire%20%231/user/50%25.db?mode=ro'


def test_palace_off_with_classic_unplaced_runs_classic(pin):
    """The old toggle bug's other leftover: the palace switched on then off,
    classic never touched. Before the upgrade classic ran by the old default;
    recording that shape as "placed" left the install with no engine (hunt
    of the hunt H7)."""
    run, state, user_dir, notices, efile = pin
    _state(state, enabled=[], disabled=['mindpalace'])
    _classic(user_dir, memories=12)
    run()
    assert _lists(state) == (['memory'], ['mindpalace']) and _engine(efile) == 'memory'
    assert len(notices) == 1


def test_an_install_pinned_before_the_setting_existed_gets_one_from_its_lists(pin):
    run, state, user_dir, notices, efile = pin
    _state(state, enabled=['memory'], disabled=['mindpalace'], pinned=['memory-engine'])
    assert run() == ({}, {}) and _engine(efile) == 'memory'
    _state(state, enabled=[], disabled=[], pinned=['memory-engine'])
    efile.unlink(); run()
    assert _engine(efile) == 'mindpalace'
    _state(state, enabled=[], disabled=['memory', 'mindpalace'], pinned=['memory-engine'])
    efile.unlink(); run()
    assert _engine(efile) == 'none'


def test_the_setting_restores_the_lists_without_a_data_vote(pin, monkeypatch):
    """plugins.json quarantined or lost: the verdict lives in MEMORY_ENGINE and
    the lists are made to agree with it; the data never votes again (H8)."""
    run, state, user_dir, notices, efile = pin
    _set_engine(efile, 'mindpalace')
    _classic(user_dir, memories=5000)                        # would win any vote
    monkeypatch.setattr(pl, 'classic_memory_rows', lambda d: (_ for _ in ()).throw(AssertionError('voted')))
    assert run() == ({'disabled': ['memory'], 'pinned': ['memory-engine']}, {})
    assert _lists(state) == ([], ['memory']) and notices == []
    _state(state, enabled=['memory'], disabled=['mindpalace'])  # a stale file from before the choice
    assert run() == ({'disabled': ['memory'], 'pinned': ['memory-engine']}, {'enabled': ['memory'], 'disabled': ['mindpalace']})
    assert _lists(state) == ([], ['memory'])
    _set_engine(efile, 'memory')
    run()
    assert _lists(state) == (['memory'], ['mindpalace'])
    _set_engine(efile, 'none')
    run()
    assert _lists(state) == ([], ['mindpalace', 'memory'])


# --- hunt 20: the featured plugins (default_enabled since 2026-10-24) -------

@pytest.fixture
def featured(tmp_path, monkeypatch):
    state = tmp_path / 'user' / 'webui' / 'plugins.json'
    monkeypatch.setattr(pl, 'USER_PLUGINS_JSON', state)
    import core.notify as notify
    notices = []
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: notices.append(k.get('key')))
    from core.settings_manager import settings
    vals = {}
    monkeypatch.setattr(settings, 'get', lambda k, d=None: vals.get(k, d))
    loader = pl.PluginLoader.__new__(pl.PluginLoader)
    return loader._pin_featured_once, state, vals, notices


def test_an_upgrader_never_wakes_up_with_a_shell_and_a_camera(featured):
    run, state, vals, notices = featured
    vals['SETUP_COMPLETE'] = True                          # the old wizard, no SETUP_CONSENT
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({'enabled': ['telegram'], 'disabled': ['email']}))
    run()
    enabled, disabled = _lists(state)
    assert 'telegram' in enabled and 'telegram' not in disabled          # chosen: stays on
    for n in ('coding-harness', 'webcam', 'screenshot', 'discord', 'homeassistant', 'email'):
        assert n in disabled
    assert notices == ['featured-pin']
    before = state.read_text()
    run()                                                               # once per install
    assert state.read_text() == before and notices == ['featured-pin']


def test_a_fresh_install_or_the_new_wizard_keeps_the_defaults(featured):
    run, state, vals, notices = featured
    run()                                                               # fresh: setup not complete
    assert _lists(state) == ([], []) and notices == []
    vals.update(SETUP_COMPLETE=True)
    run()                                                               # marked done: never later
    assert _lists(state) == ([], [])
    state.unlink()
    vals.update(SETUP_CONSENT='2026-10-25T10:00:00+00:00')
    run()                                                               # walked the new wizard
    assert _lists(state) == ([], []) and notices == []


# ── v3 rung 3I: classic memory is no longer installed ──
# The verdict still says classic. Its rows are on disk. No engine runs and
# NOTHING is written until the person asks for the import.

@pytest.fixture
def gone(pin, monkeypatch):
    """The pin fixture, on an install where the classic plugin is not on disk."""
    run, state, user_dir, notices, efile = pin
    loader = run.__self__
    loader._plugins = {}
    monkeypatch.setattr(pl.PluginLoader, '_engine_installed', lambda self, name: name != 'memory')
    return loader, run, state, user_dir, notices, efile


def _bytes(*files):
    return [f.read_bytes() if f.exists() else None for f in files]


def test_a_classic_install_without_the_plugin_runs_no_engine_and_writes_nothing(gone):
    loader, run, state, user_dir, notices, efile = gone
    _classic(user_dir, memories=40, people=3, goals=2)
    _set_engine(efile, 'memory')
    _state(state, enabled=['memory', 'email'], disabled=['mindpalace'], pinned=['memory-engine'])
    before = _bytes(state, efile)
    add, drop = run()
    assert _bytes(state, efile) == before, "something was written at boot"
    assert (add, drop) == ({}, {})                                 # the lists already keep the palace off
    assert loader.engine_state() == 'classic-waiting' and loader.classic_waiting() == {'rows': 45}
    assert not (user_dir / 'memory').exists(), "a Mind Palace was made before anyone asked"
    assert notices == []


def test_the_palace_stays_off_this_boot_even_when_the_lists_were_lost(gone):
    """plugins.json quarantined: the defaults would switch Mind Palace on,
    over memories nobody imported. It is kept off for this boot, in memory."""
    loader, run, state, user_dir, notices, efile = gone
    _classic(user_dir, memories=5)
    _set_engine(efile, 'memory')
    before = _bytes(state, efile)
    add, drop = run()
    assert 'mindpalace' in add.get('disabled', []) and _bytes(state, efile) == before
    assert not state.exists() and loader.engine_state() == 'classic-waiting'


@pytest.mark.parametrize('lists', [
    dict(enabled=['memory'], disabled=['mindpalace'], pinned=['memory-engine']),       # pinned before the verdict file existed
    dict(enabled=['memory']),                                                           # never pinned: classic was simply on
    dict(disabled=['mindpalace']),                                                      # never pinned: the old default ran classic
    dict(),                                                                             # never pinned, nothing placed: the data vote
])
def test_no_verdict_on_file_is_settled_the_same_way_and_still_writes_nothing(gone, lists):
    loader, run, state, user_dir, notices, efile = gone
    _classic(user_dir, memories=9)
    _palace(user_dir, rows=2)
    if lists:
        _state(state, **lists)
    before = _bytes(state, efile)
    run()
    assert _bytes(state, efile) == before and not efile.exists(), "a verdict was written for an engine that is not there"
    assert loader.engine_state() == 'classic-waiting' and notices == []


def test_a_classic_store_that_cannot_be_read_is_not_an_empty_one(gone):
    loader, run, state, user_dir, notices, efile = gone
    user_dir.mkdir(parents=True)
    (user_dir / 'memory.db').write_bytes(b'not a database at all' * 100)
    _set_engine(efile, 'memory')
    before = _bytes(state, efile)
    run()
    assert _bytes(state, efile) == before
    assert loader.classic_waiting() == {'rows': None}


def test_with_nothing_to_bring_across_mind_palace_takes_over(gone):
    """No rows, nothing to protect and nothing to offer: as on a new install."""
    loader, run, state, user_dir, notices, efile = gone
    _classic(user_dir, rag_docs=4)                                  # chat documents only: core keeps those
    _set_engine(efile, 'memory')
    _state(state, enabled=['memory'], disabled=['mindpalace'], pinned=['memory-engine'])
    run()
    enabled, disabled = _lists(state)
    assert _engine(efile) == 'mindpalace' and 'mindpalace' not in disabled and 'memory' not in enabled
    assert loader.engine_state() == 'none' and loader.classic_waiting() is None       # nothing loaded in this fixture
    assert len(notices) == 1 and notices[0]['key'] == 'memory-engine-left' and notices[0]['once']     # its own key: the 2026-10 pin notice used up 'memory-engine-pin' on many installs


def test_an_engine_that_is_on_is_never_called_waiting(gone):
    loader, run, state, user_dir, notices, efile = gone
    _classic(user_dir, memories=3)
    _set_engine(efile, 'memory')
    run()
    assert loader.engine_state() == 'classic-waiting'
    loader._plugins = {'mindpalace': {'enabled': True, 'manifest': {'essential': 'memory'}}}      # the click
    assert loader.engine_state() == 'mindpalace' and loader.classic_waiting() is None
    loader._plugins = {'memory': {'enabled': True, 'manifest': {'essential': 'memory'}}}          # a store copy installed
    assert loader.engine_state() == 'memory'


def test_with_classic_installed_everything_is_as_it_was(pin):
    """Today, and any install that gets the plugin from the store."""
    run, state, user_dir, notices, efile = pin
    loader = run.__self__
    loader._plugins = {}
    _classic(user_dir, memories=9)
    _set_engine(efile, 'memory')
    _state(state, enabled=['memory'], pinned=['memory-engine'])
    run()
    assert 'mindpalace' in _lists(state)[1] and loader._classic_waiting is None


def test_toolsets_are_not_repaired_toward_an_engine_that_cannot_run(gone, monkeypatch):
    """The drift check read the verdict file: 'memory'. Its Repair would have
    written classic tool names, which no longer exist, into her toolsets."""
    loader, run, state, user_dir, notices, efile = gone
    _classic(user_dir, memories=3)
    _set_engine(efile, 'memory')
    run()
    from core.toolsets import engine_drift
    monkeypatch.setattr(pl, 'plugin_loader', loader)
    monkeypatch.setattr(engine_drift, '_engine', _REAL_DRIFT_ENGINE)      # the root conftest answers None for every test
    assert engine_drift._engine() is None
    with pytest.raises(RuntimeError):
        engine_drift.repair()
    loader._classic_waiting = None
    assert engine_drift._engine() == 'memory'


def test_a_leftover_folder_of_a_plugin_that_left_core_does_not_take_its_name(tmp_path, monkeypatch):
    """An update removes the plugin's files and leaves its __pycache__: the
    folder alone made every install door refuse the name."""
    system = tmp_path / 'core' / 'plugins'
    (system / 'memory' / 'tools' / '__pycache__').mkdir(parents=True)
    (system / 'mindpalace').mkdir()
    (system / 'mindpalace' / 'plugin.json').write_text('{}', encoding='utf-8')
    monkeypatch.setattr(pl, 'SYSTEM_PLUGINS_DIR', system)
    assert pl.core_name_collision('memory') is None
    assert 'shipped system plugin' in pl.core_name_collision('mindpalace')


# ── hunt on the 3I cut: an engine is known by its manifest, never by its name ──

_REAL_INSTALLED = pl.PluginLoader._engine_installed


def _plugin(band, name, manifest):
    (band / name).mkdir(parents=True, exist_ok=True)
    (band / name / 'plugin.json').write_text(manifest if isinstance(manifest, str) else json.dumps(manifest), encoding='utf-8')


@pytest.fixture
def bands(tmp_path, monkeypatch):
    """Two plugin folders of our own: Mind Palace shipped, the user band empty."""
    system, user = tmp_path / 'core-plugins', tmp_path / 'user-plugins'
    system.mkdir(); user.mkdir()
    _plugin(system, 'mindpalace', {'name': 'mindpalace', 'essential': 'memory'})
    monkeypatch.setattr(pl, 'SYSTEM_PLUGINS_DIR', system)
    monkeypatch.setattr(pl, 'USER_PLUGINS_DIR', user)
    return system, user


def test_a_memory_engine_is_what_its_manifest_says_not_what_its_folder_is_called(bands):
    system, user = bands
    loader = pl.PluginLoader.__new__(pl.PluginLoader)
    assert loader._engine_installed('mindpalace') and not loader._engine_installed('memory')
    _plugin(user, 'memory', {'name': 'memory', 'description': 'a card game'})            # the name is free now
    assert not loader._engine_installed('memory')
    _plugin(user, 'memory', '{ not json')                                                # a copy whose manifest is broken
    assert not loader._engine_installed('memory')
    _plugin(user, 'memory', {'name': 'memory', 'essential': 'memory'})                   # a copy of the classic engine
    assert loader._engine_installed('memory')
    (system / 'memory' / 'tools' / '__pycache__').mkdir(parents=True)                    # what an update leaves behind
    assert loader._engine_installed('memory'), "the leftover folder hid the person's own copy"


def test_another_plugin_that_is_called_memory_is_left_alone_and_the_import_is_still_offered(pin, bands, monkeypatch):
    """With the old engine identified by NAME, any plugin called `memory`
    read as "classic is installed": the waiting state never came, the offer
    was withdrawn, and the plugin was force-enabled; on a palace install it
    was switched off again at every boot."""
    system, user = bands
    run, state, user_dir, notices, efile = pin
    monkeypatch.setattr(pl.PluginLoader, '_engine_installed', _REAL_INSTALLED)
    loader = run.__self__
    loader._plugins = {}
    _plugin(user, 'memory', {'name': 'memory', 'description': 'a card game'})
    _classic(user_dir, memories=7)
    _set_engine(efile, 'memory')
    _state(state, enabled=['email'], disabled=['mindpalace'], pinned=['memory-engine'])
    before = _bytes(state, efile)
    add, drop = run()
    assert loader.engine_state() == 'classic-waiting' and loader.classic_waiting() == {'rows': 7}
    assert (add, drop) == ({}, {}) and _bytes(state, efile) == before          # not enabled for the boot, nothing written

    _set_engine(efile, 'mindpalace')                                           # the same plugin on a Mind Palace install
    _state(state, enabled=['memory', 'email'], pinned=['memory-engine'])
    add, drop = run()
    enabled, disabled = _lists(state)
    assert 'memory' in enabled and 'memory' not in disabled, "someone's own plugin was switched off by the engine pin"

    _plugin(user, 'memory', {'name': 'memory', 'essential': 'memory'})         # a real copy of the classic engine instead
    run()
    enabled, disabled = _lists(state)
    assert 'memory' not in enabled and 'memory' in disabled                    # the palace is the engine: its rival is off


def test_the_classic_rows_are_counted_in_files_built_as_the_classic_engine_built_them(tmp_path):
    """The other counting tests make three-column tables of their own. These
    are the real ones (tests/fixtures/classic_schema.json), and knowledge that
    is NOT a chat's document is counted: an install holding nothing but
    knowledge must not read as "held nothing" and lose its offer."""
    import _old_rows as old
    old.classic_dbs(tmp_path)
    assert pl.classic_memory_rows(tmp_path) == 0
    c = sqlite3.connect(tmp_path / 'knowledge.db')
    c.execute("INSERT INTO knowledge_tabs (id, name, scope) VALUES (1, 'Recipes', 'default')")
    c.execute("INSERT INTO knowledge_tabs (id, name, scope) VALUES (2, 'a.pdf', '__rag__:desk')")
    c.executemany("INSERT INTO knowledge_entries (tab_id, content) VALUES (?, ?)", [(1, 'soup'), (1, 'bread'), (2, 'a chat document')])
    c.commit(); c.close()
    assert pl.classic_memory_rows(tmp_path) == 2, "knowledge alone is something to bring across"
    for db, sql in (('memory.db', "INSERT INTO memories (content, scope) VALUES ('m', 'default')"),
                    ('knowledge.db', "INSERT INTO people (name, scope) VALUES ('Ada Example', 'default')"),
                    ('goals.db', "INSERT INTO goals (title, scope) VALUES ('g', 'default')")):
        c = sqlite3.connect(tmp_path / db)
        c.execute(sql)
        c.commit(); c.close()
    assert pl.classic_memory_rows(tmp_path) == 5
