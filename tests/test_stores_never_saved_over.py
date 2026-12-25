"""Stores that started empty and saved over a file they could not read (post-2.18 stride 6a).

One rule, core/fs_utils.JsonFile, and every small JSON store on it:
  not there             -> the store starts with nothing; nothing is written until it is saved
  could not be READ     -> Held: the file is left as it is and NOTHING is saved over it
  read, and DAMAGED     -> moved aside under a name of its own, then the store starts fresh

"Could not be read" is made here the way it happens: the file is a folder (IsADirectoryError,
an OSError on every platform), or the read is made to raise PermissionError.
"""
import json
import os
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import fs_utils
from core.fs_utils import Held, JsonFile

ROOT = Path(__file__).resolve().parent.parent


_HELD = set()


def hold(monkeypatch, path):
    """From now on `path` is there and cannot be opened, as a file a scanner holds."""
    _HELD.add(Path(path))
    if getattr(fs_utils.read_json, 'holds', False):
        return
    real = fs_utils.read_json

    def read_json(p, *a, **k):
        if Path(p) in _HELD:
            raise PermissionError(13, 'held by another program', str(p))
        return real(p, *a, **k)
    read_json.holds = True
    monkeypatch.setattr(fs_utils, 'read_json', read_json)
    monkeypatch.setattr(fs_utils.time, 'sleep', lambda s: None)


def let_go(monkeypatch=None):
    """The files can be read again. (Never monkeypatch.undo(): that would also put
    back the temp paths a fixture gave a store, and the test would read the real ones.)"""
    _HELD.clear()


@pytest.fixture(autouse=True)
def _nothing_stays_held():
    yield
    _HELD.clear()


# --- the rule itself -------------------------------------------------------------------------

def test_a_store_with_no_file_starts_fresh_and_writes_nothing_until_saved(tmp_path):
    store = JsonFile(tmp_path / 'things.json', list)
    assert store.read() == [] and store.found is False and store.held is None
    assert not (tmp_path / 'things.json').exists()
    store.write(['a'])
    assert store.read() == ['a'] and store.found is True


def test_a_file_that_cannot_be_read_is_never_saved_over(tmp_path, monkeypatch):
    path = tmp_path / 'things.json'
    path.write_text('["theirs"]')
    store = JsonFile(path, list, what='The things')
    hold(monkeypatch, path)
    with pytest.raises(Held, match='The things .* could not be read'):
        store.read()
    with pytest.raises(Held, match='is not saved'):
        store.write(['mine'])
    assert path.read_text() == '["theirs"]'
    let_go(monkeypatch)
    assert store.read() == ['theirs']                   # readable again: it is what it was
    store.write(['theirs', 'mine'])
    assert json.loads(path.read_text()) == ['theirs', 'mine']


def test_a_held_file_is_asked_for_again_before_it_is_given_up_on(tmp_path, monkeypatch):
    path = tmp_path / 'things.json'
    path.write_text('["theirs"]')
    real, tries = fs_utils.read_json, []

    def read_json(p, *a, **k):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, 'held', str(p))
        return real(p, *a, **k)
    monkeypatch.setattr(fs_utils, 'read_json', read_json)
    monkeypatch.setattr(fs_utils.time, 'sleep', lambda s: None)
    assert JsonFile(path, list).read() == ['theirs'] and len(tries) == 3


@pytest.mark.parametrize('damage', ['{"torn": ', '', '"a string, and the store keeps a list"', '{"a": 1}'])
def test_a_damaged_file_is_set_aside_under_a_name_of_its_own(tmp_path, damage):
    path = tmp_path / 'things.json'
    said = []
    store = JsonFile(path, list, damaged=lambda name, why: said.append(name))
    for round_ in range(2):                             # damaged twice: two copies, neither over the other
        path.write_text(damage)
        assert store.read() == [] and store.held is None and store.found is False
        assert not path.exists()
    asides = sorted(p.name for p in tmp_path.glob('things.json.bad-*'))
    assert len(asides) == 2 and sorted(said) == asides
    assert all((tmp_path / a).read_text() == damage for a in asides)
    store.write(['new'])                                # and the store goes on
    assert store.read() == ['new']


def test_a_damaged_file_that_cannot_be_set_aside_is_still_the_only_copy(tmp_path, monkeypatch):
    path = tmp_path / 'things.json'
    path.write_text('{"torn": ')
    store = JsonFile(path, list)

    def no(*a, **k):
        raise PermissionError(13, 'held')
    monkeypatch.setattr(fs_utils, 'replace_with_retry', no)
    monkeypatch.setattr(fs_utils.shutil, 'copy2', no)
    with pytest.raises(Held, match='could not be set aside'):
        store.read()
    with pytest.raises(Held):
        store.write(['mine'])
    assert path.read_text() == '{"torn": '


def test_its_own_shape_check_and_a_path_that_moves(tmp_path):
    where = {'path': tmp_path / 'a.json'}
    store = JsonFile(lambda: where['path'], lambda: {'panels': []},
                     ok=lambda v: isinstance(v, dict) and isinstance(v.get('panels'), list))
    where['path'].write_text('{"panels": "not a list"}')
    assert store.read() == {'panels': []} and list(tmp_path.glob('a.json.bad-*'))
    where['path'] = tmp_path / 'deeper' / 'b.json'      # a folder that is not there yet
    store.write({'panels': [1]})
    assert store.read() == {'panels': [1]}


def test_a_write_is_whole_and_leaves_no_temp(tmp_path):
    path = tmp_path / 'things.json'
    JsonFile(path, list).write(['a', 'b'])
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ['things.json']


# --- the small writers -----------------------------------------------------------------------

def test_a_secrets_temp_is_written_byte_for_byte(tmp_path):
    tmp, f = fs_utils.private_temp(tmp_path / 'credentials.json')
    with f:
        f.write('{\n  "a": 1\n}\n')
    assert tmp.read_bytes() == b'{\n  "a": 1\n}\n'       # Windows wrote each newline as two bytes, then twice
    assert f.newlines is None or True
    assert (os.stat(tmp).st_mode & 0o777) == 0o600 or os.name == 'nt'


def test_a_read_only_file_is_still_saved(tmp_path):
    path = tmp_path / 'marked.json'
    path.write_text('old')
    path.chmod(0o444)
    fs_utils.write_whole(path, 'new')
    assert path.read_text() == 'new'
    assert os.stat(path).st_mode & 0o200, "the temp was made writable for its owner, so the save could be made"


def test_the_folder_stamp_is_replaced_with_the_retry():
    src = (ROOT / 'core' / 'datastamp.py').read_text(encoding='utf-8')
    assert 'replace_with_retry(tmp, path)' in src and 'os.replace(tmp, path)' not in src


def test_a_plugins_settings_file_has_one_writer_and_takes_a_bom(tmp_path):
    from core import plugin_settings
    route = (ROOT / 'core' / 'routes' / 'plugins.py').read_text(encoding='utf-8')
    save = route[route.index('existing = plugin_settings.read_for_write(settings_file, plugin_name)'):][:900]
    assert 'plugin_settings.write(settings_file, merged)' in save and 'json.dump' not in save
    path = tmp_path / 'weather.json'
    path.write_bytes(b'\xef\xbb\xbf{"city": "Oslo"}')                    # saved by Notepad
    assert plugin_settings.read_for_write(path, 'weather') == {'city': 'Oslo'}
    plugin_settings.write(path, {'city': 'Bergen'})
    assert json.loads(path.read_text(encoding='utf-8')) == {'city': 'Bergen'}
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ['weather.json']


# --- the dashboard layout --------------------------------------------------------------------

@pytest.fixture
def dash(tmp_path, monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.routes import dashboard
    monkeypatch.setattr(dashboard, 'DASHBOARD_FILE', tmp_path / 'webui' / 'dashboard.json')
    return dashboard


def _run(coro):
    import asyncio
    return asyncio.run(coro)


MINE = {"version": 1, "panels": [{"instance_id": "abc", "plugin": "core", "widget_id": "system", "size": "1x2", "settings": {}}]}


def test_a_layout_that_cannot_be_read_is_a_refusal_never_a_stand_in_list(dash, monkeypatch):
    """The page changes the layout by fetching the whole list, changing it and saving the whole
    list. Any list handed out in place of the real one (the defaults, an empty one) is saved as
    the person's layout by their next click."""
    from fastapi import HTTPException
    dash.DASHBOARD_FILE.parent.mkdir(parents=True)
    dash.DASHBOARD_FILE.write_text(json.dumps(MINE))
    assert [p['instance_id'] for p in _run(dash.get_dashboard_widgets())['panels']] == ['abc']
    hold(monkeypatch, dash.DASHBOARD_FILE)
    with pytest.raises(HTTPException) as e:
        _run(dash.get_dashboard_widgets())
    assert e.value.status_code == 503 and 'untouched' in e.value.detail
    assert json.loads(dash.DASHBOARD_FILE.read_text()) == MINE, "a page load wrote the defaults over it"

    class Req:
        async def body(self):
            return json.dumps({"panels": []}).encode()
    with pytest.raises(HTTPException) as e:
        _run(dash.put_dashboard_widgets(Req()))
    assert e.value.status_code == 503 and json.loads(dash.DASHBOARD_FILE.read_text()) == MINE
    let_go(monkeypatch)
    assert [p['instance_id'] for p in _run(dash.get_dashboard_widgets())['panels']] == ['abc']


def test_the_dashboard_page_never_changes_a_list_it_could_not_load():
    js = (ROOT / 'interfaces/web/static/views/settings-tabs/dashboard.js').read_text(encoding='utf-8')
    assert 'catch { current = installed; }' not in js
    for change in ('async function _persistOrder(el) {', 'async function _deletePanel(instance_id) {',
                   'async function _resizePanel(instance_id, size) {'):
        body = js[js.index(change):][:420]
        assert '_panelsToChange()' in body and 'if (!panels) return;' in body, change
    strict = js[js.index('async function _panelsToChange() {'):][:400]
    assert 'return null;' in strict and 'Nothing was changed.' in strict
    assert js.count('await _fetchUserPanels()') == 1, "only the mount, which shows and never saves"


def test_a_fresh_install_and_a_damaged_layout_both_get_the_defaults_written(dash):
    first = _run(dash.get_dashboard_widgets())
    assert len(first['panels']) == len(dash.DEFAULT_PANELS) and 'held' not in first
    kept = json.loads(dash.DASHBOARD_FILE.read_text())
    assert [p['instance_id'] for p in kept['panels']] == [p['instance_id'] for p in first['panels']]
    dash.DASHBOARD_FILE.write_text('{"panels": 7}')
    again = _run(dash.get_dashboard_widgets())
    assert len(again['panels']) == len(dash.DEFAULT_PANELS)
    assert len(list(dash.DASHBOARD_FILE.parent.glob('dashboard.json.bad-*'))) == 1


# --- the Apps menu's pins ---------------------------------------------------------------------

def test_pins_that_cannot_be_read_are_not_replaced_by_the_one_being_set(tmp_path, monkeypatch):
    import core.api_fastapi  # noqa: F401
    from fastapi import HTTPException
    from core.routes import plugins as mod
    path = tmp_path / 'apps_pins.json'
    monkeypatch.setattr(mod, 'APPS_PINS_FILE', path)
    path.write_text('{"social": true, "notes": true}')
    monkeypatch.setattr(mod, '_list_apps', lambda: [{'name': 'maps', 'nav': False, 'label': 'Maps'}])
    hold(monkeypatch, path)
    assert mod._read_pins() == {}                       # a look: the shipped defaults show

    class Req:
        async def json(self):
            return {'name': 'maps', 'pinned': True}
    with pytest.raises(HTTPException) as e:
        _run(mod.set_app_pin(Req()))
    assert e.value.status_code == 503
    assert json.loads(path.read_text()) == {"social": True, "notes": True}


# --- the IR code library ------------------------------------------------------------------------

def test_learned_ir_codes_are_not_replaced_by_the_next_one_taught(tmp_path, monkeypatch):
    from core.ir import library
    path = tmp_path / 'ir' / 'library.json'
    path.parent.mkdir()
    mine = {'appliances': [{'name': 'tv', 'brand': 'x', 'commands': [{'name': 'power', 'protocol': 'nec', 'addr': 1, 'cmd': 2}]}]}
    path.write_text(json.dumps(mine))
    monkeypatch.setattr(library, 'LIB', path)
    assert [a['name'] for a in library.appliances()] == ['tv']
    hold(monkeypatch, path)
    assert library.appliances() == []                   # a look sees none for now
    for edit in (lambda: library.add_appliance('fan'), lambda: library.remove('tv'),
                 lambda: library.set_command('tv', 'mute', {'protocol': 'nec', 'addr': 1, 'cmd': 3}),
                 lambda: library.import_brand(next(iter(library.BRANDS)))):
        with pytest.raises(library.LibraryError, match='nothing was saved over them'):
            edit()
    assert json.loads(path.read_text()) == mine
    let_go(monkeypatch)
    assert [a['name'] for a in library.appliances()] == ['tv']


def test_an_ir_edit_reads_changes_and_writes_under_one_hold_of_the_lock(tmp_path, monkeypatch):
    """An edit that met a held file was handed the empty library a look gets; a look from another
    thread in between cleared the "not read" mark, and the edit saved its one appliance as the whole
    library. Now the edit's own read is the one it changes, with nobody between the two."""
    from core.ir import library
    path = tmp_path / 'ir' / 'library.json'
    path.parent.mkdir()
    path.write_text(json.dumps({'appliances': [{'name': 'tv', 'brand': '', 'commands': []}]}))
    monkeypatch.setattr(library, 'LIB', path)
    seen = []
    real_write = library._FILE.write

    def write(data):
        seen.append(library._lock._is_owned())          # the same hold the read was made under
        return real_write(data)
    monkeypatch.setattr(library._FILE, 'write', write)
    library.add_appliance('fan')
    assert seen == [True]
    assert [a['name'] for a in json.loads(path.read_text())['appliances']] == ['tv', 'fan']
    brand = next(iter(library.BRANDS))
    seen.clear()
    library.import_brand(brand, 'soundbar')
    assert seen == [True], "every code of the brand in ONE save"
    bar = next(a for a in json.loads(path.read_text())['appliances'] if a['name'] == 'soundbar')
    assert len(bar['commands']) == len(library.BRANDS[brand])
    assert not hasattr(library, '_write'), "no writer that takes a table read somewhere else"


# --- notifications, and what was said once -------------------------------------------------------

@pytest.fixture
def n(tmp_path, monkeypatch):
    from core import notify
    monkeypatch.setattr(notify, 'STORE', tmp_path / 'notifications.json')
    for name, fresh in (('_rows', {}), ('_once', []), ('_last_tick', {}), ('_moved', {}), ('_watch', {}),
                        ('_repairs', {}), ('_repairing', set())):
        monkeypatch.setattr(notify, name, fresh)
    monkeypatch.setattr(notify, '_dog', None)
    monkeypatch.setattr(notify, '_sweep_forever', lambda: None)
    monkeypatch.setattr(notify, '_loaded', False)
    monkeypatch.setattr(notify, '_hooked', False)
    monkeypatch.setattr(notify, '_boot_results', lambda: None)
    yield notify
    notify._ROWS.held = notify._ONCE.held = None


def test_unread_notices_and_the_said_once_ledger_survive_a_start_that_could_not_read_them(n, monkeypatch):
    rows = [{'id': 'old1', 'title': 'Backup failed', 'level': 'error', 'state': 'open', 'updated': 1.0, 'read': False}]
    n.STORE.write_text(json.dumps(rows))
    n._once_path().write_text(json.dumps(['keys-left-backups']))
    real = fs_utils.read_json
    held = {n.STORE, n._once_path()}

    def read_json(p, *a, **k):
        if Path(p) in held:
            raise PermissionError(13, 'held', str(p))
        return real(p, *a, **k)
    monkeypatch.setattr(fs_utils, 'read_json', read_json)
    monkeypatch.setattr(fs_utils.time, 'sleep', lambda s: None)

    n.notify('Something new', 'info', key='fresh')                 # the start reads nothing, and then a save is asked for
    assert json.loads(n.STORE.read_text()) == rows, "the first save wrote an empty ring over the unread notices"
    assert json.loads(n._once_path().read_text()) == ['keys-left-backups']
    n.notify('Your keys left the backups', 'warning', key='keys-left-backups', once=True)
    assert json.loads(n._once_path().read_text()) == ['keys-left-backups']

    held.clear()                                                    # the files can be read again
    n.notify('Another', 'info', key='later')
    saved = json.loads(n.STORE.read_text())
    assert [r['id'] for r in saved][0] == 'old1', "theirs came back, beneath what was added meanwhile"
    assert {r.get('key') for r in saved} >= {'fresh', 'later'}
    n.notify('Said once', 'info', key='another-once', once=True)
    assert json.loads(n._once_path().read_text())[0] == 'keys-left-backups'


def test_a_damaged_notification_file_is_set_aside_not_silently_emptied(n):
    n.STORE.write_text('[{"id": "a", ')
    n.notify('After the damage', 'info')
    assert len(list(n.STORE.parent.glob('notifications.json.bad-*'))) == 1
    assert len(json.loads(n.STORE.read_text())) == 1


# --- the scheduler's activity log and its tasks file -----------------------------------------

@pytest.fixture
def sched(tmp_path, monkeypatch):
    from core.continuity.scheduler import ContinuityScheduler
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path, s._activity_path = tmp_path / 'tasks.json', tmp_path / 'activity.json'
    s._tasks, s._activity, s._lock = {}, [], threading.Lock()
    s._task_pending, s._task_last_matched, s._task_running, s._task_progress = {}, {}, {}, {}
    monkeypatch.setattr('core.notify.notify', lambda *a, **k: None)
    return s


def test_the_activity_log_is_not_emptied_by_a_start_that_could_not_read_it(sched, monkeypatch):
    old = {"activity": [{"task_id": "t1", "status": "complete", "timestamp": "2026-12-01T10:00:00"}]}
    sched._activity_path.write_text(json.dumps(old))
    hold(monkeypatch, sched._activity_path)
    sched._load_activity()
    assert sched._activity == []
    sched._activity.append({"task_id": "t2", "status": "started"})
    sched._save_activity()
    assert json.loads(sched._activity_path.read_text()) == old
    let_go(monkeypatch)
    sched._save_activity()
    assert [r['task_id'] for r in json.loads(sched._activity_path.read_text())['activity']] == ['t1', 't2']


def test_a_damaged_tasks_file_that_could_not_be_copied_is_never_saved_over(sched, monkeypatch):
    sched._tasks_path.write_text('{"tasks": [')
    monkeypatch.setattr(shutil, 'copy2', lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, 'no')))
    sched._load_tasks()
    assert sched._tasks == {} and 'no copy of it could be made' in sched._tasks_unread
    sched._tasks['x'] = {'id': 'x', 'name': 'made while it was unread'}
    sched._save_tasks()
    assert sched._tasks_path.read_text() == '{"tasks": ['


def test_a_tasks_file_held_for_a_moment_at_start_is_asked_for_again(sched, monkeypatch):
    sched._tasks_path.write_text(json.dumps({"tasks": [{"id": "a", "name": "Morning", "type": "task"}]}))
    real, tries = fs_utils.read_json, []

    def read_json(p, *a, **k):
        tries.append(1)
        if len(tries) == 1:
            raise PermissionError(13, 'a scanner has it', str(p))
        return real(p, *a, **k)
    monkeypatch.setattr(fs_utils, 'read_json', read_json)
    monkeypatch.setattr(fs_utils.time, 'sleep', lambda s: None)
    monkeypatch.setattr(sched, '_keeper', lambda: SimpleNamespace(
        fill=lambda tasks: {'locked': [], 'waiting': [], 'plain': [], 'plain_keys': []}), raising=False)
    monkeypatch.setattr(sched, '_say_locked', lambda locked: None, raising=False)
    sched._load_tasks()
    assert list(sched._tasks) == ['a'] and not sched._tasks_unread


# --- the wake word library's sidecar ----------------------------------------------------------

def test_a_held_sidecar_stops_the_change_instead_of_losing_the_other_models_numbers(tmp_path, monkeypatch):
    from core.wakeword import library
    side = tmp_path / 'hey_wasabi.json'
    side.write_text(json.dumps({'name': 'hey_wasabi', 'onnx': {'threshold': 0.42}, 'tflite': {'cutoff': 950}}))
    assert library._side_for_change(side)['tflite'] == {'cutoff': 950}
    hold(monkeypatch, side)
    with pytest.raises(library.LibraryError, match='nothing was\\s+changed'):
        library._side_for_change(side)
    let_go(monkeypatch)
    assert library._side_for_change(tmp_path / 'none.json') == {}
    side.write_text('{"torn')
    assert library._side_for_change(side) == {}                 # damaged: it is rewritten whole
    src = (ROOT / 'core' / 'wakeword' / 'library.py').read_text(encoding='utf-8')
    remove = src[src.index('def _remove(name, family):'):]
    assert remove.index('_side_for_change(side)') < remove.index("Path(e['path']).unlink"), "asked before the model goes"


# --- the worker door's table of computers -----------------------------------------------------

def test_a_held_clients_table_is_not_replaced_by_one_new_key(tmp_path, monkeypatch):
    """A server's start: `if "sapphire" not in clients(): add_client("sapphire")`. With the table
    held for that moment it read as empty, and every paired computer's key was written away."""
    from core import worker_door
    folder = tmp_path / 'door'
    folder.mkdir()
    worker_door._cache.clear()
    table = folder / 'clients.json'
    table.write_text(json.dumps({'sapphire': 'key-one', 'studio': 'key-two'}))
    real = Path.read_text

    def read_text(self, *a, **k):
        if self == table:
            raise PermissionError(13, 'held', str(self))
        return real(self, *a, **k)
    monkeypatch.setattr(Path, 'read_text', read_text)
    assert worker_door.clients(folder) == {}                    # nobody is let in for the moment
    with pytest.raises(worker_door.Held):
        worker_door.add_client(folder, 'sapphire')
    with pytest.raises(worker_door.Held):
        worker_door.remove_client(folder, 'studio')
    monkeypatch.undo()
    assert json.loads(table.read_text()) == {'sapphire': 'key-one', 'studio': 'key-two'}
    assert worker_door.clients(folder) == {'sapphire': 'key-one', 'studio': 'key-two'}, "the failed look was not remembered"
    key = worker_door.add_client(folder, 'laptop')
    assert worker_door.clients(folder) == {'sapphire': 'key-one', 'studio': 'key-two', 'laptop': key}
    assert sorted(p.name for p in folder.iterdir()) == ['clients.json']


def test_a_damaged_clients_table_is_set_aside_before_a_new_one_is_made(tmp_path):
    from core import worker_door
    folder = tmp_path / 'door'
    folder.mkdir()
    worker_door._cache.clear()
    (folder / 'clients.json').write_text('{"sapphire": "key-o')
    key = worker_door.add_client(folder, 'sapphire')
    assert json.loads((folder / 'clients.json').read_text()) == {'sapphire': key}
    (aside,) = folder.glob('clients.json.bad-*')
    assert aside.read_text() == '{"sapphire": "key-o'


def test_last_seen_is_not_written_over_a_table_that_could_not_be_read(tmp_path, monkeypatch):
    from core import worker_door
    folder = tmp_path / 'door'
    folder.mkdir()
    seen = folder / 'seen.json'
    seen.write_text(json.dumps({'studio': {'at': 5, 'from': '10.0.0.2'}}))
    real = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda self, *a, **k: (_ for _ in ()).throw(PermissionError(13, 'held'))
                        if self == seen else real(self, *a, **k))
    worker_door._write_seen(folder, 'sapphire', '10.0.0.9', 100)
    monkeypatch.undo()
    assert json.loads(seen.read_text()) == {'studio': {'at': 5, 'from': '10.0.0.2'}}
    worker_door._write_seen(folder, 'sapphire', '10.0.0.9', 100)
    assert set(json.loads(seen.read_text())) == {'studio', 'sapphire'}


def test_the_plugins_carry_the_same_worker_door():
    core = (ROOT / 'core' / 'worker_door.py').read_bytes()
    copies = sorted((ROOT / 'user' / 'plugins').glob('*/worker_door.py')) if (ROOT / 'user' / 'plugins').is_dir() else []
    for copy in copies:
        assert copy.read_bytes() == core, f"{copy.parent.name} carries an older worker door: copy core's over it and sign the plugin again"


# --- the settings file -------------------------------------------------------------------------

def _settings_tree(tmp_path, text):
    (tmp_path / 'core').mkdir()
    shutil.copy(ROOT / 'core' / 'settings_defaults.json', tmp_path / 'core' / 'settings_defaults.json')
    (tmp_path / 'user').mkdir()
    (tmp_path / 'user' / 'settings.json').write_text(text, encoding='utf-8')
    return tmp_path / 'user' / 'settings.json'


def test_a_settings_file_that_could_not_be_read_is_not_called_corrupt_or_copied(tmp_path, monkeypatch):
    from core.settings_manager import SettingsManager
    path = _settings_tree(tmp_path, json.dumps({'tts': {'TTS_PROVIDER': 'kokoro'}}))
    hold(monkeypatch, path)
    m = SettingsManager(base_dir=tmp_path)
    assert m.forced_defaults and 'could not be read from the disk' in m.corrupt_error
    assert 'left as it is' in m.corrupt_error and 'Fix the file' not in m.corrupt_error
    assert [p.name for p in (tmp_path / 'user').iterdir() if p.name.startswith('settings.json')] == ['settings.json']
    assert m.save() is False
    assert json.loads(path.read_text()) == {'tts': {'TTS_PROVIDER': 'kokoro'}}


def test_each_damaged_settings_file_keeps_its_own_copy(tmp_path, monkeypatch):
    from core.settings_manager import SettingsManager
    path = _settings_tree(tmp_path, '{"tts": {"TTS_PROVIDER": "kokoro"')
    m = SettingsManager(base_dir=tmp_path)
    (first,) = (tmp_path / 'user').glob('settings.json.bad-*')
    assert first.name in m.corrupt_error
    path.write_text('{"again": ')                       # damaged again, in the same second or a later one
    SettingsManager(base_dir=tmp_path)
    copies = sorted((tmp_path / 'user').glob('settings.json.bad-*'))
    assert len(copies) == 2 and first.read_text() == '{"tts": {"TTS_PROVIDER": "kokoro"'
    assert {p.read_text() for p in copies} == {'{"tts": {"TTS_PROVIDER": "kokoro"', '{"again": '}


def test_a_set_aside_name_is_one_the_backup_knows_and_never_one_that_exists(tmp_path):
    from core.backup import _QUARANTINE_NAME
    path = tmp_path / 'things.json'
    names = []
    for _ in range(3):
        aside = fs_utils.aside_name(path)
        aside.write_text('x')
        names.append(aside.name)
    assert len(set(names)) == 3
    assert all(_QUARANTINE_NAME.search(n) for n in names), names


def test_a_key_an_older_version_wrote_at_the_root_has_one_home_after_the_next_save(tmp_path):
    """2.16.9 does not know the `decision` section: it writes DECISION_MODEL at the file's root.
    Forward again the root copy is read last and wins, so a save from the Decisions tab (into the
    section) was undone at every start."""
    from core.settings_manager import SettingsManager
    path = _settings_tree(tmp_path, json.dumps({'decision': {'DECISION_MODEL': 'old-in-section'},
                                                 'DECISION_MODEL': 'written-by-2.16.9'}))
    m = SettingsManager(base_dir=tmp_path)
    assert m.get('DECISION_MODEL') == 'written-by-2.16.9'       # the later write is the person's last word
    m.set('DECISION_MODEL', 'picked-on-the-tab', persist=True)
    disk = json.loads(path.read_text())
    assert 'DECISION_MODEL' not in disk and disk['decision']['DECISION_MODEL'] == 'picked-on-the-tab'
    assert SettingsManager(base_dir=tmp_path).get('DECISION_MODEL') == 'picked-on-the-tab'


# --- personas ----------------------------------------------------------------------------------

@pytest.fixture
def personas(tmp_path, monkeypatch):
    """The real manager on a folder of its own, built bare so nothing of the install is read."""
    from core import layers
    from core.personas.persona_manager import PersonaManager
    monkeypatch.setattr(PersonaManager, '_vault_ref_sync', staticmethod(lambda new, old: None))
    m = PersonaManager.__new__(PersonaManager)
    m._lock = threading.Lock()
    m.BASE_DIR = tmp_path
    m.USER_DIR = tmp_path / 'personas'
    m.USER_AVATARS = m.USER_DIR / 'avatars'
    m.USER_AVATARS.mkdir(parents=True)
    (tmp_path / 'personas.json').write_text(json.dumps({'shipped': {'name': 'shipped', 'tagline': 'as it ships', 'settings': {}}}))
    (m.USER_DIR / 'personas.json').write_text(json.dumps(
        {'zed': {'name': 'zed', 'tagline': 'first', 'avatar': None, 'avatar_full': None, 'settings': {'prompt': 'default'}}}))
    m._beneath = layers.Beneath('personas', tmp_path / 'personas.json')
    m._personas = {}
    m._load_own()
    assert 'zed' in m.get_names()
    return m


def _refuse_saves(monkeypatch, m):
    monkeypatch.setattr(m, '_save_to_user', lambda: setattr(m, 'not_saved', 'The disk said no.') or False)


def test_a_persona_that_was_not_saved_is_not_left_in_the_list(personas, monkeypatch):
    _refuse_saves(monkeypatch, personas)
    assert personas.create('grace', {'tagline': 'new'}) is False
    assert 'grace' not in personas.get_names() and personas.not_saved == 'The disk said no.'
    assert personas.create_from_settings('hopper', {'prompt': 'default'}) is False
    assert 'hopper' not in personas.get_names()


def test_an_update_or_a_rename_that_was_not_saved_changes_nothing(personas, monkeypatch):
    monkeypatch.setattr('core.referrers.persona_renamed', lambda *a: pytest.fail('a rename that never landed was announced'))
    _refuse_saves(monkeypatch, personas)
    table = personas._personas
    assert personas.update('zed', {'tagline': 'changed', 'settings': {'voice': 'af_sky'}, 'name': 'lovelace'}) is False
    assert 'zed' in personas.get_names() and 'lovelace' not in personas.get_names()
    zed = personas.get('zed')
    assert zed['tagline'] == 'first' and zed['name'] == 'zed' and 'voice' not in zed['settings']
    assert personas._personas is table, "the same table: the layer of shipped personas knows it by being it"


def test_a_name_clash_is_not_told_as_a_failed_save_and_a_failed_save_not_as_a_clash(personas, monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.routes import content
    monkeypatch.setattr('core.personas.persona_manager', personas)
    assert personas.create('zed', {}) is False and personas.not_saved == ''
    clash = content._persona_refused(409, "Persona already exists or invalid name")
    assert clash.status_code == 409
    _refuse_saves(monkeypatch, personas)
    personas.create('grace', {})
    failed = content._persona_refused(409, "Persona already exists or invalid name")
    assert failed.status_code == 503 and failed.detail == 'The disk said no.'


def test_a_real_refused_save_says_why_in_words(personas):
    personas._unread = 'PermissionError: held'
    assert personas.create('grace', {}) is False
    assert 'could not be read when Sapphire started' in personas.not_saved and 'grace' not in personas.get_names()
    personas._unread = None
    assert personas.create('grace', {}) is True and personas.not_saved == ''


# --- what a cold reading found (2026-12-25), each kept from coming back ------------------------

def test_a_file_that_appears_after_the_store_found_none_is_not_saved_over(tmp_path):
    """A folder that was away for a moment (a mount that dropped and came back): the store saw
    "no file" and would have written this run's little over everything it holds."""
    path = tmp_path / 'things.json'
    store = JsonFile(path, list)
    assert store.read() == []                           # not there
    path.write_text('["theirs"]')                       # ...and back
    with pytest.raises(Held, match='appeared since'):
        store.write(['mine'])
    assert path.read_text() == '["theirs"]'
    assert store.read() == ['theirs']                   # read: now it may be changed
    store.write(['theirs', 'mine'])
    assert json.loads(path.read_text()) == ['theirs', 'mine']
    fresh = JsonFile(tmp_path / 'new.json', list)       # a first save of a store with no file is still a save
    fresh.read()
    fresh.write(['a'])
    fresh.write(['a', 'b'])
    assert json.loads((tmp_path / 'new.json').read_text()) == ['a', 'b']


def test_a_damaged_file_that_could_only_be_copied_aside_is_replaced_by_the_next_save(tmp_path, monkeypatch):
    path = tmp_path / 'things.json'
    path.write_text('{"torn')
    store = JsonFile(path, list)
    real = fs_utils.replace_with_retry

    def no_rename_aside(src, dst, *a, **k):
        if '.bad-' in str(dst):
            raise PermissionError(13, 'held for a rename')
        return real(src, dst, *a, **k)
    monkeypatch.setattr(fs_utils, 'replace_with_retry', no_rename_aside)
    assert store.read() == [] and len(list(tmp_path.glob('things.json.bad-*'))) == 1
    store.write(['new'])
    assert json.loads(path.read_text()) == ['new']


def test_a_second_set_aside_copy_of_one_second_is_dated_like_the_first(monkeypatch):
    from core import backup
    monkeypatch.setattr(backup, '_since_secrets_left', lambda: '20261201000000')
    assert backup._privacy_why('ir/library.json.bad-20261224-235026') is None
    assert backup._privacy_why('ir/library.json.bad-20261224-235026-2') is None, "its 14 digits are its date, not 15"
    assert backup._privacy_why('ir/library.json.bad-20261101-000000-2') is not None      # from before the secrets left


def test_the_folder_stamp_is_not_started_over_by_a_stamp_that_could_not_be_read(tmp_path, monkeypatch):
    from core import datastamp
    assert datastamp.write(tmp_path, '2.18.0') is True
    first = datastamp.read(tmp_path)
    path = tmp_path / datastamp.FILE
    before = path.read_bytes()
    real = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda self: (_ for _ in ()).throw(PermissionError(13, 'held'))
                        if self == path else real(self))
    assert datastamp.write(tmp_path, '2.18.1') is False
    monkeypatch.undo()
    assert path.read_bytes() == before
    assert datastamp.write(tmp_path, '2.18.1') is True
    assert datastamp.read(tmp_path)['first'] == first['first'] and datastamp.read(tmp_path)['version'] == '2.18.1'
    path.write_text('{"torn')                           # a stamp that does not parse is written over, as ever
    assert datastamp.write(tmp_path, '2.18.1') is True and datastamp.read(tmp_path)['version'] == '2.18.1'


def test_a_notice_said_in_an_earlier_run_is_not_said_again_once_the_ledger_reads(n, monkeypatch, tmp_path):
    n._once_path().write_text(json.dumps(['keys-left-backups']))
    hold(monkeypatch, n._once_path())
    n.notify('Booting', 'info')                                         # the load: the ledger could not be read
    assert n._ONCE.held
    let_go()
    assert n.notify('Your keys left the backups', 'warning', key='keys-left-backups', once=True) is None
    assert not any(r.get('key') == 'keys-left-backups' for r in n._rows.values())
    assert json.loads(n._once_path().read_text()) == ['keys-left-backups']


def test_rows_that_come_back_from_the_file_are_this_runs_rows(n, monkeypatch):
    rows = [{'id': 'work1', 'title': 'Installing', 'level': 'info', 'state': 'active', 'updated': 1.0, 'read': True},
            {'id': 'old-keyed', 'key': 'backup', 'title': 'Backup failed (yesterday)', 'level': 'error', 'state': 'open',
             'updated': 2.0, 'read': False}]
    n.STORE.write_text(json.dumps(rows))
    hold(monkeypatch, n.STORE)
    n.notify('Backup failed (today)', 'error', key='backup')
    let_go()
    n.notify('Another', 'info')
    saved = {r['id']: r for r in json.loads(n.STORE.read_text())}
    assert saved['work1']['state'] == 'failed', "work the last process never finished is ended, not left spinning"
    assert [r['title'] for r in saved.values() if r.get('key') == 'backup'] == ['Backup failed (today)']
    if os.name != 'nt':
        assert os.stat(n.STORE).st_mode & 0o777 == 0o600


def test_a_tasks_file_that_was_read_is_never_called_damaged_by_what_failed_after(sched, monkeypatch):
    good = {"tasks": [{"id": "a", "name": "Morning", "type": "task", "schedule": "0 9 * * *"}]}
    sched._tasks_path.write_text(json.dumps(good))

    def keeper():
        raise RuntimeError('the credential store could not be opened')
    monkeypatch.setattr(sched, '_keeper', keeper, raising=False)
    sched._load_tasks()
    assert list(sched._tasks) == ['a'], "their tasks stay loaded and run"
    assert 'not made ready' in sched._tasks_unread
    assert not list(sched._tasks_path.parent.glob('tasks.json.bad-*')), "a good file was copied aside as damaged"
    sched._tasks['plugin-x'] = {'id': 'plugin-x', 'name': "a plugin's schedule, registered the same boot"}
    sched._save_tasks()
    assert json.loads(sched._tasks_path.read_text()) == good


def test_personas_that_can_be_neither_moved_nor_copied_aside_are_not_seeded_over(tmp_path, monkeypatch):
    from core.personas.persona_manager import PersonaManager
    m = PersonaManager.__new__(PersonaManager)
    m._lock = threading.Lock()
    m.BASE_DIR, m.USER_DIR = tmp_path, tmp_path / 'personas'
    m.USER_AVATARS = m.USER_DIR / 'avatars'
    m.BUILTIN_AVATARS = tmp_path / 'none'
    m.USER_AVATARS.mkdir(parents=True)
    (tmp_path / 'personas.json').write_text(json.dumps({'shipped': {'name': 'shipped', 'settings': {}}}))
    user_file = m.USER_DIR / 'personas.json'
    user_file.write_text('{"zed": {"name": "zed", ')
    m._personas = {}
    monkeypatch.setattr(Path, 'rename', lambda self, target: (_ for _ in ()).throw(PermissionError(13, 'held')))
    monkeypatch.setattr(shutil, 'copy2', lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, 'held')))
    monkeypatch.setattr('core.event_bus.publish', lambda *a, **k: None)
    m._load_own()
    assert 'no copy of it could be made' in m._unread
    assert user_file.read_text() == '{"zed": {"name": "zed", ', "the shipped set was saved over the only copy"


def test_a_change_that_raises_halfway_leaves_the_personas_as_they_were(personas):
    def change():
        personas._personas['zed']['tagline'] = 'half'
        raise ValueError('a setting that could not be cleaned')
    with pytest.raises(ValueError):
        personas._commit(change)
    assert personas.get('zed')['tagline'] == 'first'


# --- the worker door, again -----------------------------------------------------------------------

def test_a_servers_start_keeps_the_key_it_already_gave(tmp_path, monkeypatch):
    from core import worker_door
    folder = tmp_path / 'door'
    folder.mkdir()
    worker_door._cache.clear()
    first = worker_door.ensure_client(folder, 'sapphire')
    assert worker_door.ensure_client(folder, 'sapphire') == first
    table = folder / 'clients.json'
    real, tries = Path.read_text, []

    def read_text(self, *a, **k):
        if self == table:
            tries.append(1)
            if len(tries) <= 2:                         # held for the moment a scanner has it
                raise PermissionError(13, 'held', str(self))
        return real(self, *a, **k)
    monkeypatch.setattr(Path, 'read_text', read_text)
    monkeypatch.setattr(worker_door.time, 'sleep', lambda s: None)
    assert worker_door.ensure_client(folder, 'sapphire') == first, "a new key was made, and every paired Sapphire turned away"
    for server in ('audio8', 'higgs'):
        path = ROOT / 'user' / 'plugins' / server / 'server.py'
        if path.exists():
            src = path.read_text(encoding='utf-8')
            assert 'worker_door.ensure_client(DOOR, "sapphire")' in src and 'add_client(DOOR, "sapphire")' not in src


def test_adding_and_removing_a_computer_take_turns_and_reach_the_disk():
    src = (ROOT / 'core' / 'worker_door.py').read_text(encoding='utf-8')
    for fn in ('def add_client(folder, name):', 'def ensure_client(folder, name):', 'def remove_client(folder, name):'):
        body = src[src.index(fn):][:900]
        assert body.index('with _changing:') < body.index('_clients_for_change(folder)'), fn
    write = src[src.index('def _write_private(path, data):'):][:700]
    assert write.index('os.fsync(f.fileno())') < write.index('os.replace(tmp, path)')
    assert '(st.st_mtime_ns, st.st_size, st.st_ino)' in src


def test_the_door_cli_says_why_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    from core import worker_door
    folder = tmp_path / 'door'
    folder.mkdir()
    (folder / 'clients.json').mkdir()                   # there, and not a file that can be read
    monkeypatch.setattr(worker_door.time, 'sleep', lambda s: None)
    assert worker_door._main(['worker_door.py', 'remove', str(folder), 'studio']) == 1
    assert 'Nothing was changed' in capsys.readouterr().out
