"""[REGRESSION_GUARD] A file that cannot be READ is not a damaged file (2.18, stop C2).

A mount that dropped, a lock, a disk error: the plugin state store, the plugin
list, the personas and the tasks each treated that as corruption. The file was
renamed aside (or could not be), the store started empty, and the next save
wrote the empty store in the file's place. Now only a file that was read whole
and does not parse is set aside; one that could not be read is left alone, and
nothing is written over it until it reads.

Also here: the whole-file writers flush to the disk before the rename.
"""
import json
import os
import stat
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from core import fs_utils


def _unreadable(monkeypatch, path, on=True):
    """The disk refuses to give this one file's bytes (and only this file's)."""
    real = Path.read_bytes
    def read_bytes(self):
        if on and Path(self) == Path(path):
            raise OSError(5, 'Input/output error')
        return real(self)
    monkeypatch.setattr(Path, 'read_bytes', read_bytes)


def _bytes(path):
    with open(path, 'rb') as f:         # the test's own look, past the stand-in above
        return f.read()


def _temps(folder):
    return [p.name for p in Path(folder).iterdir() if '.tmp' in p.name]


# ── the two helpers ──

def test_read_json_tells_a_read_error_from_a_file_that_does_not_parse(tmp_path, monkeypatch):
    f = tmp_path / 'x.json'
    f.write_text('{"a": 1}', encoding='utf-8')
    assert fs_utils.read_json(f) == {'a': 1}
    f.write_bytes(b'\xef\xbb\xbf{"a": 2}')                       # a byte-order mark, as Notepad leaves
    assert fs_utils.read_json(f) == {'a': 2}
    f.write_text('{"a": ')
    with pytest.raises(ValueError):
        fs_utils.read_json(f)
    f.write_bytes(b'\xff\xfe\x00not text')
    with pytest.raises(ValueError):
        fs_utils.read_json(f)
    _unreadable(monkeypatch, f)
    with pytest.raises(OSError):
        fs_utils.read_json(f)


def test_a_short_first_read_is_read_again_before_the_file_is_called_damaged(tmp_path, monkeypatch):
    f = tmp_path / 'x.json'
    f.write_text('{"whole": true}')
    real, reads = Path.read_bytes, []
    def read_bytes(self):
        reads.append(1)
        return real(self)[:7] if len(reads) == 1 else real(self)     # a writer caught mid-replace, a network share
    monkeypatch.setattr(Path, 'read_bytes', read_bytes)
    assert fs_utils.read_json(f) == {'whole': True} and len(reads) == 2


def test_write_whole_leaves_the_old_file_or_the_new_one(tmp_path, monkeypatch):
    f = tmp_path / 'store.json'
    fs_utils.write_whole(f, '{"v": 1}')
    assert f.read_text() == '{"v": 1}' and _temps(tmp_path) == []
    did = []
    rename = fs_utils.replace_with_retry
    monkeypatch.setattr(fs_utils.os, 'fsync', lambda fd: did.append('flush'))
    monkeypatch.setattr(fs_utils, 'replace_with_retry', lambda src, dst, **k: (did.append('rename'), rename(src, dst, **k))[1])
    fs_utils.write_whole(f, '{"v": 2}')
    assert f.read_text() == '{"v": 2}' and did[:2] == ['flush', 'rename'], "the bytes are on the disk BEFORE the rename"
    def no_rename(src, dst, **k):
        raise PermissionError('held open')
    monkeypatch.setattr(fs_utils, 'replace_with_retry', no_rename)
    with pytest.raises(PermissionError):
        fs_utils.write_whole(f, '{"v": 3}')
    assert f.read_text() == '{"v": 2}' and _temps(tmp_path) == [], "no temp left behind"


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX permissions')
def test_write_whole_keeps_a_files_permissions_and_takes_a_mode(tmp_path):
    f = tmp_path / 'private.json'
    f.write_text('{}')
    os.chmod(f, 0o600)
    fs_utils.write_whole(f, '{"v": 1}')
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    g = tmp_path / 'new.json'
    old = os.umask(0o022)
    try:
        fs_utils.write_whole(g, '{}', mode=0o600)
    finally:
        os.umask(old)
    assert stat.S_IMODE(g.stat().st_mode) == 0o600


# ── a plugin's state ──

def test_a_state_file_that_cannot_be_read_is_left_alone_and_never_written_over(tmp_path, monkeypatch):
    import core.plugin_loader as pl
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', tmp_path)
    f = tmp_path / 'devices.json'
    f.write_text(json.dumps({'registry': ['pendant', 'kitchen']}))
    before = f.read_bytes()
    _unreadable(monkeypatch, f)
    state = pl.PluginState('devices')
    assert state.all() == {} and state.get('registry') is None
    assert _bytes(f) == before and list(tmp_path.glob('*.bad-*')) == [], "not renamed aside: nothing is wrong with it"
    for write in (lambda: state.save('registry', []), lambda: state.delete('registry'), state.clear,
                  lambda: state.update_with_lock('registry', lambda cur: (cur or []) + ['new'])):
        with pytest.raises(OSError, match='could not be read'):
            write()
    assert _bytes(f) == before, "the emptied state was written over the real one"


def test_a_state_that_was_not_read_stays_closed_for_the_run_and_a_restart_reads_it(tmp_path, monkeypatch):
    """Not read again mid-run: a plugin that kept what it read at start (an empty list of reminders, an
    empty device registry) would save that over the file the moment the file could be written."""
    import core.plugin_loader as pl
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', tmp_path)
    f = tmp_path / 'reminders.json'
    f.write_text(json.dumps({'rows': ['water the garden']}))
    with monkeypatch.context() as m:
        _unreadable(m, f)
        state = pl.PluginState('reminders')
        rows = list(state.get('rows') or [])                   # what the plugin keeps in memory from here on: nothing
    assert rows == []
    with pytest.raises(OSError, match='could not be read'):    # the disk is back; this state still does not write
        state.save('rows', rows + ['a new one'])
    assert state.get('rows') is None and json.loads(f.read_text()) == {'rows': ['water the garden']}
    again = pl.PluginState('reminders')                         # the next start
    assert again.update_with_lock('rows', lambda cur: cur + ['a new one']) == ['water the garden', 'a new one']


def test_a_state_file_that_does_not_parse_is_still_set_aside(tmp_path, monkeypatch):
    import core.plugin_loader as pl
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', tmp_path)
    (tmp_path / 'mcp.json').write_text('{"servers": {broken')
    (tmp_path / 'list.json').write_text('[1, 2]')                # read whole, and not a state
    for name in ('mcp', 'list'):
        state = pl.PluginState(name)
        assert state.all() == {} and len(list(tmp_path.glob(f'{name}.json.bad-*'))) == 1
        state.save('k', 'v')
        assert json.loads((tmp_path / f'{name}.json').read_text()) == {'k': 'v'}


def test_a_state_save_is_flushed_and_leaves_no_temp(tmp_path, monkeypatch):
    import core.plugin_loader as pl
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', tmp_path)
    synced = []
    real = os.fsync
    monkeypatch.setattr(fs_utils.os, 'fsync', lambda fd: (synced.append(fd), real(fd))[1])
    state = pl.PluginState('x')
    state.save('k', 'v')
    assert synced and (tmp_path / 'x.json').exists() and _temps(tmp_path) == []


# ── the plugin list ──

def test_a_plugin_list_that_cannot_be_read_is_not_renamed_aside(tmp_path, monkeypatch):
    import core.plugin_loader as pl
    f = tmp_path / 'plugins.json'
    f.write_text(json.dumps({'enabled': ['email', 'calendar'], 'disabled': []}))
    monkeypatch.setattr(pl, 'USER_PLUGINS_JSON', f)
    loader = pl.PluginLoader.__new__(pl.PluginLoader)
    assert loader._read_plugins_json('enabled') == ['email', 'calendar']
    _unreadable(monkeypatch, f)
    assert loader._read_plugins_json('enabled') == []
    assert f.exists() and list(tmp_path.glob('plugins.json.bad-*')) == []


def test_a_plugin_list_that_does_not_parse_is_still_set_aside(tmp_path, monkeypatch):
    import core.plugin_loader as pl
    f = tmp_path / 'plugins.json'
    f.write_text('{"enabled": [')
    monkeypatch.setattr(pl, 'USER_PLUGINS_JSON', f)
    with patch('core.event_bus.publish'):
        assert pl.PluginLoader.__new__(pl.PluginLoader)._read_plugins_json('enabled') == []
    assert not f.exists() and len(list(tmp_path.glob('plugins.json.bad-*'))) == 1


# ── personas ──

@pytest.fixture
def personas(tmp_path):
    from core import layers
    from core.personas.persona_manager import PersonaManager
    (tmp_path / 'personas' / 'avatars').mkdir(parents=True)
    (tmp_path / 'personas.json').write_text(json.dumps({
        'default': {'prompt': 'default', 'toolset': 'default', 'settings': {}}}))
    mgr = PersonaManager.__new__(PersonaManager)
    mgr._lock = threading.RLock()
    mgr.BASE_DIR = tmp_path
    mgr.USER_DIR = tmp_path / 'personas'
    mgr.USER_AVATARS = mgr.USER_DIR / 'avatars'
    mgr.BUILTIN_AVATARS = tmp_path / 'none'
    mgr._personas = {}
    mgr._scopes_stated = False
    mgr._beneath = layers.Beneath('personas', tmp_path / 'personas.json')
    own = mgr.USER_DIR / 'personas.json'
    own.write_text(json.dumps({'_comment': 'mine', 'helper': {'prompt': 'helper', 'toolset': 'all', 'settings': {}}}))
    return mgr, own


def test_personas_that_cannot_be_read_are_left_alone_and_nothing_is_saved_over_them(personas, monkeypatch):
    mgr, own = personas
    before = own.read_bytes()
    with monkeypatch.context() as m:
        _unreadable(m, own)
        with patch('core.event_bus.publish') as said:
            mgr._load()
        assert 'default' in mgr._personas and 'helper' not in mgr._personas, "the shipped ones are shown for this run"
        assert said.called, "and the person is told"
        mgr._personas['made-meanwhile'] = {'prompt': 'x'}
        assert mgr._save_to_user() is False
    assert own.read_bytes() == before and list(own.parent.glob('personas.json.corrupt-*')) == []


def test_a_refused_persona_save_leaves_memory_to_the_caller_and_a_restart_reads_the_file(personas, monkeypatch):
    """Every caller undoes its own change after a refused save. A reload under it put the shipped record
    over the person's own of that name, or raised."""
    mgr, own = personas
    before = own.read_bytes()
    with monkeypatch.context() as m:
        _unreadable(m, own)
        with patch('core.event_bus.publish'):
            mgr._load()
    shipped = dict(mgr._personas)
    mgr._personas['made-meanwhile'] = {'prompt': 'x'}
    assert mgr._save_to_user() is False, "refused even now that the disk is back: memory is not the person's file"
    assert set(mgr._personas) == set(shipped) | {'made-meanwhile'}, "memory was not swapped under the caller"
    del mgr._personas['made-meanwhile']                         # the caller's own undo
    with patch('core.referrers.persona_deleted'):
        assert mgr.delete('default') is False and 'default' in mgr._personas     # a real caller: its undo works
    assert own.read_bytes() == before
    with patch('core.event_bus.publish'):
        mgr._load()                                             # the next start
    assert 'helper' in mgr._personas
    mgr._personas['kept'] = {'prompt': 'k', 'toolset': 'all', 'settings': {}}
    assert mgr._save_to_user() is True
    assert {'helper', 'kept'} <= set(json.loads(own.read_text()))


def test_personas_that_do_not_parse_are_still_set_aside(personas):
    mgr, own = personas
    own.write_text('{not json')
    with patch('core.event_bus.publish'):
        mgr._load()
    assert len(list(own.parent.glob('personas.json.corrupt-*'))) == 1 and 'default' in mgr._personas


# ── tasks ──

def _scheduler(tmp_path):
    from core.continuity.scheduler import ContinuityScheduler
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path, s._tasks, s._lock = tmp_path / 'tasks.json', {}, threading.Lock()
    return s


def test_a_tasks_file_that_cannot_be_read_is_never_written_over(tmp_path, monkeypatch):
    s = _scheduler(tmp_path)
    s._tasks_path.write_text(json.dumps({'tasks': [{'id': 't1', 'name': 'morning', 'type': 'task', 'schedule': '0 7 * * *'}]}))
    before = s._tasks_path.read_bytes()
    _unreadable(monkeypatch, s._tasks_path)
    with patch('core.notify.notify') as said:
        s._load_tasks()
    assert s._tasks == {} and said.called and 'not touched' in said.call_args.args[2]
    s._tasks['plugin-task'] = {'id': 'plugin-task', 'name': 'registered at boot'}
    s._save_tasks()
    assert _bytes(s._tasks_path) == before and list(tmp_path.glob('tasks.json.bad-*')) == []


def test_a_tasks_file_that_reads_is_saved_as_before_and_privately(tmp_path):
    s = _scheduler(tmp_path)
    s._tasks_path.write_text(json.dumps({'tasks': [{'id': 't1', 'name': 'morning', 'type': 'task', 'schedule': '0 7 * * *'}]}))
    with patch('core.notify.notify'):
        s._load_tasks()
    assert 't1' in s._tasks
    s._tasks['t1']['name'] = 'evening'
    s._save_tasks()
    assert json.loads(s._tasks_path.read_text())['tasks'][0]['name'] == 'evening'
    assert _temps(tmp_path) == []
    if sys.platform != 'win32':
        assert stat.S_IMODE(s._tasks_path.stat().st_mode) == 0o600


def test_a_tasks_file_that_does_not_parse_is_still_copied_aside(tmp_path):
    s = _scheduler(tmp_path)
    s._tasks_path.write_text('{"tasks": [')
    with patch('core.notify.notify'):
        s._load_tasks()
    assert len(list(tmp_path.glob('tasks.json.bad-*'))) == 1 and s._tasks == {}


# ── the other whole-file writers flush too ──

@pytest.mark.parametrize('rel', ['core/plugin_settings.py', 'core/toolsets/toolset_manager.py',
                                 'core/spice_sets/spice_set_manager.py'])
def test_the_whole_file_writers_flush_before_the_rename(rel):
    src = (Path(__file__).parent.parent / rel).read_text(encoding='utf-8')
    at = src.index('flush_to_disk(f)')
    assert 0 < src.index('replace_with_retry(', at) - at < 200, "the flush comes right before the rename"


# ── found by the pre-release hunt (2.18): three more stores with the same old pattern ──

def test_start_fresh_never_empties_a_key_file_that_was_only_unreadable_for_a_moment(tmp_path):
    """A scanner's lock or a disk that was away at start: the file is whole. The notice's "Start fresh"
    button wrote an empty store over every API key in it, and said a copy was kept (the copy had failed
    for the same reason the read did)."""
    import builtins
    from unittest.mock import patch
    good = '{"llm": {"claude": {"api_key": "sk-keep-me"}}}'
    f = tmp_path / 'credentials.json'
    f.write_text(good, encoding='utf-8')
    real_open = builtins.open
    held = {'on': True}

    def locked(path, *a, **k):
        if held['on'] and str(path) == str(f):
            raise PermissionError(13, 'The process cannot access the file because another process has locked it')
        return real_open(path, *a, **k)
    with patch('core.credentials_manager.CREDENTIALS_FILE', f), patch('core.credentials_manager.CONFIG_DIR', tmp_path), \
            patch('shutil.copy2', side_effect=PermissionError(13, 'locked')):
        from core.credentials_manager import CredentialsManager
        import pathlib
        real_bytes = pathlib.Path.read_bytes

        def locked_bytes(self):                         # the store's own reader goes through Path.read_bytes
            if held['on'] and str(self) == str(f):
                raise PermissionError(13, 'The process cannot access the file because another process has locked it')
            return real_bytes(self)
        with patch('builtins.open', locked), patch.object(pathlib.Path, 'read_bytes', locked_bytes):
            cm = CredentialsManager()
            assert cm.corrupt_error and not list(tmp_path.glob('credentials.json.corrupt.*'))
            with pytest.raises(RuntimeError, match='still cannot be READ'):
                cm.start_fresh()                        # still locked: not replaced
            assert f.read_text(encoding='utf-8') == good
        held['on'] = False                              # the lock passed; the file never changed
        said = cm.start_fresh()
        # (every look at the manager stays INSIDE the patch: outside it, its path is the real key file)
        assert 'read again' in said
        assert json.loads(f.read_text(encoding='utf-8'))['llm']['claude']['api_key'] == 'sk-keep-me', "every key was written over"
        assert cm.corrupt_error is None and cm._held['llm']['claude']['api_key'] == 'sk-keep-me'


def test_a_damaged_key_file_is_not_replaced_without_a_copy_of_it(tmp_path):
    from unittest.mock import patch
    bad = '{"llm": {"claude": {"api_key": "sk-half",'
    f = tmp_path / 'credentials.json'
    f.write_text(bad, encoding='utf-8')
    with patch('core.credentials_manager.CREDENTIALS_FILE', f), patch('core.credentials_manager.CONFIG_DIR', tmp_path):
        from core.credentials_manager import CredentialsManager
        cm = CredentialsManager()
        with patch('shutil.copy2', side_effect=OSError(28, 'No space left on device')):
            with pytest.raises(RuntimeError, match='No copy of the damaged file could be kept'):
                cm.start_fresh()
        assert f.read_text(encoding='utf-8') == bad


def test_a_token_file_that_could_not_be_read_is_not_written_over_by_the_next_token(tmp_path, monkeypatch):
    """Unreadable at start = no tokens loaded, and the next token made was saved as the ONLY one in the file."""
    import builtins
    import core.api_tokens as mod
    f = tmp_path / 'api_tokens.json'
    monkeypatch.setattr(mod, 'API_TOKENS_FILE', f)
    first = mod.ApiTokensManager()
    kept = first.create('the-bridge')
    whole = f.read_bytes()
    real_open, held = builtins.open, {'on': True}

    def locked(path, *a, **k):
        if held['on'] and str(path) == str(f):
            raise PermissionError(13, 'locked by another process')
        return real_open(path, *a, **k)
    monkeypatch.setattr(builtins, 'open', locked)
    m = mod.ApiTokensManager()
    assert m._unread and m._tokens == []
    with pytest.raises(RuntimeError, match='persist'):
        m.create('a-new-one')
    assert f.read_bytes() == whole, "the file was written over with one token"
    held['on'] = False                                  # readable again, unchanged: it is asked again by itself
    m._retry_at = 0.0
    assert m.verify(mod.secret_of(kept)) is not None
    assert not m._unread and m.create('a-new-one') and len(json.loads(f.read_text())['tokens']) == 2


def test_switches_that_could_not_be_read_do_not_bring_back_what_the_person_switched_off():
    """plugins.json unreadable used to read as "nothing switched off": every default-on plugin loaded,
    the bots and camera tools the person had turned off among them."""
    from core.plugin_loader import PluginLoader
    pl_ = PluginLoader.__new__(PluginLoader)
    bot = {'default_enabled': True}
    mind = {'default_enabled': True, 'essential': 'memory'}
    pl_._switches_unread = False
    assert pl_._on_by_default('telegram', bot, []) is True and pl_._on_by_default('telegram', bot, ['telegram']) is False
    pl_._switches_unread = True
    assert pl_._on_by_default('telegram', bot, []) is False, "what was switched off is not known: not on a guess"
    assert pl_._on_by_default('mindpalace', mind, []) is True, "she is not left without what she cannot run without"
    assert pl_._on_by_default('opt-in', {}, []) is False


def test_a_plugins_saved_state_that_could_not_be_read_is_said_where_the_person_looks(tmp_path, monkeypatch):
    """Paired devices, a bot's account, a trust list: read as EMPTY for the whole run, with one log line.
    The Devices page then offered "Add device" for devices that were all still in the file."""
    from core import fs_utils, notify
    import core.plugin_loader as pl
    f = tmp_path / 'devices.json'
    f.write_text('{"rows": {"kitchen": {}}}')
    said, tries = [], []
    monkeypatch.setattr(notify, 'notify', lambda title, level='info', body='', **k: said.append((k.get('key'), title, body)))
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', tmp_path, raising=False)

    def locked(path, *a, **k):
        tries.append(1)
        raise PermissionError(13, 'locked by a scanner')
    monkeypatch.setattr(fs_utils, 'read_json', locked)
    import time
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    st = pl.PluginState.__new__(pl.PluginState)
    st._name, st._path = 'devices', f
    assert st._load() == {} and st._unread
    assert len(tries) == 5, "asked once and given up on: a scanner's lock passes in a moment"
    assert [k for k, *_ in said] == ['plugin-state-unread:devices'] and 'not lost' in said[0][2]
    assert f.read_text() == '{"rows": {"kitchen": {}}}'
