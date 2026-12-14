"""A task's secrets are kept in the credential store, not in tasks.json (v3 rung 4-9f-4).

A webhook's secret and the phone rule's passphrase live in a task's
`trigger_config`, and tasks.json is in user/: both were in every backup in
plain text. core/continuity/task_secrets.py keeps them in the store, under
this data folder's id; the file holds a mark in their place.

The danger here is not losing a secret. It is OPENING a door: a webhook with
no secret answers anyone. So most of this file is about what happens when
the real secret cannot be had, and each such test ends by checking that the
task still has a secret nobody knows.

Nothing here is a real secret, and every file lives in a temp folder.
"""
import contextlib
import json
import re
import threading
from unittest.mock import patch

import pytest

import core.api_fastapi  # noqa: F401  (import order)
import core.credentials_manager as cm
from core import plugin_settings as ps
from core.continuity import task_secrets as ts

HOME, OTHER = 'f' * 32, 'e' * 32
MARK = re.compile(r'kept:[A-Za-z0-9_-]{32}')


def _tasks():
    return {'tasks': [
        {'id': 'hook-1', 'name': 'Orders', 'type': 'webhook', 'enabled': True, 'schedule': '0 9 * * *',
         'trigger_config': {'path': 'orders', 'method': 'POST', 'secret': 'hook-secret-not-real'}, 'prompt': 'default'},
        {'id': 'phone-1', 'name': 'Front line', 'type': 'daemon', 'enabled': True, 'schedule': '0 9 * * *',
         'trigger_config': {'source': 'twilio_call', 'allow_elevation': True, 'elevate_key': 'alligator3-not-real',
                            'elevate_toolset': 'work'}},
        {'id': 'open-1', 'name': 'Open hook', 'type': 'webhook', 'enabled': True, 'schedule': '0 9 * * *',
         'trigger_config': {'path': 'open', 'method': 'POST', 'secret': ''}},
        {'id': 'plain-1', 'name': 'Morning', 'type': 'task', 'enabled': True, 'schedule': '0 9 * * *', 'trigger_config': {}},
    ]}


@pytest.fixture
def store(tmp_path, monkeypatch):
    cfg = tmp_path / 'config'
    cfg.mkdir()
    with patch('core.credentials_manager.CREDENTIALS_FILE', cfg / 'credentials.json'), \
         patch('core.credentials_manager.SCRAMBLE_SALT_FILE', cfg / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', cfg):
        m = cm.CredentialsManager()
        monkeypatch.setattr(cm, 'credentials', m)
        monkeypatch.setattr(ps, 'home', lambda: HOME)
        yield m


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


@pytest.fixture
def path(tmp_path):
    f = tmp_path / 'tasks.json'
    f.write_text(json.dumps(_tasks(), indent=2), encoding='utf-8')
    return f


def _boot(path):
    """A scheduler's own load over the file, with no app behind it (as tests/test_owner_records.py does)."""
    from core.continuity.scheduler import ContinuityScheduler
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path = path
    s._tasks, s._lock = {}, threading.Lock()
    with patch('core.notify.notify') as said, patch('core.plugin_settings.say_moved') as moved:     # the once-per-install "keys moved" row has its own stand-in
        s._load_tasks()
    s.said, s.moved = said, moved
    return s


def _file(path):
    return {t['id']: t for t in json.loads(path.read_text(encoding='utf-8'))['tasks']}


def _at(task, field):
    return (HOME, 'tasks', task, field)


def _secret(s, task='hook-1', field='secret'):
    return s._tasks[task]['trigger_config'].get(field)


# ── the move ──

def test_a_boot_moves_the_secrets_out_of_the_file_and_every_reader_still_has_them(store, path):
    before = _tasks()['tasks']
    s = _boot(path)
    assert _secret(s) == 'hook-secret-not-real' and _secret(s, 'phone-1', 'elevate_key') == 'alligator3-not-real'
    assert s.find_webhook_task('orders', 'POST')['trigger_config']['secret'] == 'hook-secret-not-real'
    on_disk = _file(path)
    assert 'not-real' not in path.read_text(encoding='utf-8')
    assert MARK.fullmatch(on_disk['hook-1']['trigger_config']['secret'])
    assert MARK.fullmatch(on_disk['phone-1']['trigger_config']['elevate_key'])
    assert on_disk['hook-1']['trigger_config']['secret'] != on_disk['phone-1']['trigger_config']['elevate_key'], "a mark of its own each"
    assert store.get_kept(_at('hook-1', 'secret')) == 'hook-secret-not-real'
    assert store.get_kept(_at('phone-1', 'elevate_key')) == 'alligator3-not-real'
    assert 'not-real' not in store._path.read_text(encoding='utf-8') + store._kept.path.read_text(encoding='utf-8')
    # nothing else in the file moved
    for was in before:
        now = dict(on_disk[was['id']])
        now['trigger_config'] = {k: v for k, v in now['trigger_config'].items() if k not in ts.FIELDS}
        was = {**was, 'trigger_config': {k: v for k, v in was['trigger_config'].items() if k not in ts.FIELDS}}
        assert now == was
    assert on_disk['open-1']['trigger_config']['secret'] == '', "a webhook the person left open is left as it is"
    s.said.assert_not_called()
    s.moved.assert_called_once()            # ... and the owner is told once what the move means (going back, backups)


def test_the_next_boot_reads_them_back_and_writes_nothing(store, path):
    _boot(path)
    file_after, store_after = path.read_bytes(), store._kept.path.read_bytes()
    s = _boot(path)
    assert _secret(s) == 'hook-secret-not-real' and _secret(s, 'phone-1', 'elevate_key') == 'alligator3-not-real'
    s._save_tasks()
    s._save_tasks()
    assert path.read_bytes() == file_after and store._kept.path.read_bytes() == store_after, "a save with nothing changed wrote"
    s.said.assert_not_called()


def test_a_changed_secret_goes_to_the_store_a_cleared_one_leaves_it_and_so_does_a_deleted_task(store, path):
    s = _boot(path)
    mark = _file(path)['hook-1']['trigger_config']['secret']
    s._tasks['hook-1']['trigger_config']['secret'] = 'a-new-one-not-real'
    s._save_tasks()
    assert store.get_kept(_at('hook-1', 'secret')) == 'a-new-one-not-real'
    assert _file(path)['hook-1']['trigger_config']['secret'] == mark, "the mark is the task's own: it does not change"
    assert _secret(_boot(path)) == 'a-new-one-not-real'
    # cleared on purpose by the person: gone from the store, and the file says so
    s._tasks['hook-1']['trigger_config']['secret'] = ''
    s._save_tasks()
    assert store.get_kept(_at('hook-1', 'secret')) is None and _file(path)['hook-1']['trigger_config']['secret'] == ''
    # a deleted task takes its secret with it
    del s._tasks['phone-1']
    s._save_tasks()
    assert store.get_kept(_at('phone-1', 'elevate_key')) is None
    assert not json.loads(store._kept.path.read_text(encoding='utf-8'))['folders'], "nothing of the tasks is left in the store"


@pytest.mark.parametrize('breakage', ['save', 'corrupt', 'readback', 'no-id'])
def test_a_secret_the_store_will_not_take_stays_in_the_file_as_it_always_was(store, path, breakage, monkeypatch):
    stand_in = {'save': patch.object(store._kept, 'save', lambda: False),
                'corrupt': _unreadable_kept(store),
                'readback': patch.object(store, 'kept_on_disk', lambda p: None),
                'no-id': patch.object(ps, 'home', lambda: None)}[breakage]
    original = path.read_bytes()
    with stand_in:
        s = _boot(path)
        assert _secret(s) == 'hook-secret-not-real'
        s._save_tasks()
        assert json.loads(path.read_text(encoding='utf-8')) == json.loads(original), "the file is as every version before wrote it"
        s.said.assert_not_called()
    # with the trouble gone, the next save after the wait moves them
    s._keeper().retry_at = 0.0
    s._save_tasks()
    assert MARK.fullmatch(_file(path)['hook-1']['trigger_config']['secret'])
    assert store.kept_on_disk(_at('hook-1', 'secret')) == 'hook-secret-not-real'


def test_a_typed_secret_that_begins_like_a_mark_is_a_secret(store, path):
    data = _tasks()
    data['tasks'][0]['trigger_config']['secret'] = 'kept:my-own-not-real'
    path.write_text(json.dumps(data), encoding='utf-8')
    s = _boot(path)
    assert _secret(s) == 'kept:my-own-not-real' and store.get_kept(_at('hook-1', 'secret')) == 'kept:my-own-not-real'
    assert MARK.fullmatch(_file(path)['hook-1']['trigger_config']['secret'])
    s.said.assert_not_called()


# ── a door is never opened ──

def _moved(store, path):
    """The file and the store after a move, and the marks the file holds."""
    _boot(path)
    f = _file(path)
    return f['hook-1']['trigger_config']['secret'], f['phone-1']['trigger_config']['elevate_key']


def _closed(s, mark, task='hook-1', field='secret'):
    """The task has a secret, and it is none that anyone could know: not
    empty, not the mark that is in the file, not the real one, and it says
    on the task's own page that it is a stand-in."""
    secret = _secret(s, task, field)
    return (bool(secret) and secret != mark and 'not-real' not in secret
            and secret.startswith(ts.LOCKED) and len(secret) >= len(ts.LOCKED) + 32)


def test_an_older_version_reading_the_file_finds_a_secret_nobody_knows(store, path):
    """It knows nothing of marks: whatever is in `secret` IS the secret
    there. Never empty (an empty one answers anyone), and never the same
    for two tasks (a constant would be in the source for anyone to send)."""
    mark, _ = _moved(store, path)
    assert mark and MARK.fullmatch(mark)
    path2 = path.with_name('second.json')
    path2.write_text(json.dumps(_tasks(), indent=2), encoding='utf-8')
    _boot(path2)
    assert _file(path2)['hook-1']['trigger_config']['secret'] != mark


@pytest.mark.parametrize('why', ['another-folder', 'store-empty', 'no-id', 'undecryptable', 'store-raises'])
def test_a_secret_that_cannot_be_read_back_closes_the_task_and_never_opens_it(store, path, why, monkeypatch):
    mark, phone_mark = _moved(store, path)
    kept_bytes = store._kept.path.read_bytes()
    stand_in = patch.object(store, 'corrupt_error', None)
    if why == 'another-folder':
        stand_in = patch.object(ps, 'home', lambda: OTHER)         # this file under a different data folder's id
    elif why == 'store-empty':
        store._kept.path.write_text('{}', encoding='utf-8')             # a restore onto another machine
        kept_bytes = None
    elif why == 'no-id':
        stand_in = patch.object(ps, 'home', lambda: None)
    elif why == 'undecryptable':
        data = json.loads(store._kept.path.read_text(encoding='utf-8'))
        for f in data['folders'][HOME]['tasks'].values():
            for k in f:
                f[k] = 'enc:will-not-decrypt'
        store._kept.path.write_text(json.dumps(data), encoding='utf-8')
        kept_bytes = store._kept.path.read_bytes()
    elif why == 'store-raises':
        stand_in = patch.object(store, 'get_kept', side_effect=OSError('gone'))
    with stand_in:
        s = _boot(path)
        assert _closed(s, mark), "the webhook has no secret, or one somebody could know"
        assert _closed(s, phone_mark, 'phone-1', 'elevate_key'), "a passphrase nobody can speak: nobody is elevated"
        titles = [c.args[0] for c in s.said.call_args_list]
        assert len(titles) == 2 and any('Orders' in t for t in titles) and any('Front line' in t for t in titles)
        assert 'not-real' not in str(s.said.call_args_list)
        # saves in this state change nothing: the stand-in is nobody's secret
        file_before = path.read_bytes()
        s._save_tasks()
        s._tasks['plain-1']['name'] = 'renamed'
        s._save_tasks()
        f = _file(path)
        assert f['hook-1']['trigger_config']['secret'] == mark and f['phone-1']['trigger_config']['elevate_key'] == phone_mark
        assert f['plain-1']['name'] == 'renamed' and path.read_bytes() != file_before
        if kept_bytes is not None and why != 'another-folder':
            assert store._kept.path.read_bytes() == kept_bytes, "a stored secret that could not be read was written over"
    if why in ('another-folder', 'no-id', 'store-raises'):
        # the trouble was for a moment: the real ones are back, untouched
        s = _boot(path)
        assert _secret(s) == 'hook-secret-not-real' and _secret(s, 'phone-1', 'elevate_key') == 'alligator3-not-real'
        s.said.assert_not_called()


def test_a_stand_in_is_new_at_every_start(store, path):
    mark, _ = _moved(store, path)
    store._kept.path.write_text('{}', encoding='utf-8')
    assert _secret(_boot(path)) != _secret(_boot(path))


def test_setting_a_new_secret_is_the_way_out_of_a_closed_task(store, path):
    mark, phone_mark = _moved(store, path)
    store._kept.path.write_text('{}', encoding='utf-8')
    s = _boot(path)
    assert _closed(s, mark)
    s._tasks['hook-1']['trigger_config']['secret'] = 'typed-again-not-real'
    s._tasks['phone-1']['trigger_config']['elevate_key'] = 'crocodile7-not-real'
    s._save_tasks()
    assert store.get_kept(_at('hook-1', 'secret')) == 'typed-again-not-real'
    assert store.get_kept(_at('phone-1', 'elevate_key')) == 'crocodile7-not-real'
    again = _boot(path)
    assert _secret(again) == 'typed-again-not-real' and _secret(again, 'phone-1', 'elevate_key') == 'crocodile7-not-real'
    again.said.assert_not_called()


def test_another_data_folder_is_never_answered_this_ones_secret(store, path, monkeypatch):
    _moved(store, path)
    monkeypatch.setattr(ps, 'home', lambda: OTHER)
    other = path.with_name('other.json')
    other.write_text(json.dumps(_tasks(), indent=2), encoding='utf-8')       # the same task ids, its own secrets
    data = json.loads(other.read_text(encoding='utf-8'))
    data['tasks'][0]['trigger_config']['secret'] = 'the-other-folders-not-real'
    other.write_text(json.dumps(data), encoding='utf-8')
    s = _boot(other)
    assert _secret(s) == 'the-other-folders-not-real'
    del s._tasks['hook-1']
    s._save_tasks()
    monkeypatch.setattr(ps, 'home', lambda: HOME)
    assert _secret(_boot(path)) == 'hook-secret-not-real', "the other folder's delete took this one's"


def test_nothing_about_a_tasks_secret_is_logged(store, path, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    s = _boot(path)
    s._tasks['hook-1']['trigger_config']['secret'] = 'changed-not-real'
    with patch.object(store._kept, 'save', lambda: False):
        s._save_tasks()
    s._save_tasks()
    store._kept.path.write_text('{}', encoding='utf-8')
    _boot(path)
    assert 'not-real' not in caplog.text


def test_the_phone_tool_matches_nothing_against_a_stand_in(store, path):
    """What the stand-in is for: the elevate tool compares what a caller says
    with it, and no spoken word can be it."""
    import importlib.util
    from pathlib import Path
    root = Path(ts.__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location('_ts_elevate_tool', root / 'plugins' / 'twilio-voice' / 'tools' / 'elevate_tool.py')
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    _moved(store, path)
    store._kept.path.write_text('{}', encoding='utf-8')
    stand_in = _secret(_boot(path), 'phone-1', 'elevate_key')
    for spoken in ('alligator3', 'alligator 3', 'locked', 'locked set a new one', '', 'kept', stand_in[:30]):
        assert tool._key_matches(spoken, stand_in) is False, spoken


def test_what_the_file_holds_in_a_secrets_place_never_becomes_a_secret(store, path):
    """A task copied out of tasks.json (or a backup) and pasted into the
    import box carries the old task's mark. Taken as the new task's secret,
    it would be a secret that sits in the file and in every backup in plain
    text (scout hunt 2026-12-08)."""
    s = _boot(path)
    mark = _file(path)['hook-1']['trigger_config']['secret']
    for name in ('_check_llm_provider', '_check_device_action'):
        setattr(s, name, lambda data: None)
    s._prompt_requires_privacy = lambda prompt: False
    s._prompt_known_public = lambda prompt: True
    s._vault_ref_sync = lambda *a, **k: None
    s._task_pending, s._task_last_matched, s._task_running, s._cancel_events = {}, {}, {}, {}
    made = s.create_task({'name': 'Pasted', 'type': 'webhook', 'schedule': '0 9 * * *',
                          'trigger_config': {'path': 'pasted', 'method': 'POST', 'secret': mark}})
    fresh = made['trigger_config']['secret']
    assert fresh and fresh != mark and not ts.is_mark(fresh), "a new webhook is given a secret of its own"
    assert store.get_kept(_at(made['id'], 'secret')) == fresh
    # an edit that carries one is refused whole: cleaning it out would leave the webhook with no secret
    with pytest.raises(ValueError):
        s.update_task('hook-1', {'trigger_config': {'path': 'orders', 'method': 'POST', 'secret': mark}})
    assert _secret(s) == 'hook-secret-not-real'
    # and the floor: one that reached memory anyway is never kept
    s._tasks['hook-1']['trigger_config']['secret'] = mark
    s._save_tasks()
    assert store.get_kept(_at('hook-1', 'secret')) is None


def test_a_store_that_refuses_is_not_asked_again_at_every_save(store, path):
    """A busy task saves the file several times a run."""
    with patch.object(store._kept, 'save', lambda: False):
        s = _boot(path)
        with patch.object(store, 'keep', wraps=store.keep) as asked:
            for _ in range(20):
                s._save_tasks()
            assert asked.call_count == 0, "asked again within the wait"
            s._keeper().retry_at = 0.0                         # the wait is over
            s._save_tasks()
            assert asked.call_count == 1
    assert 'hook-secret-not-real' in path.read_text(encoding='utf-8'), "and nothing was lost meanwhile"
    s._keeper().retry_at = 0.0
    s._save_tasks()
    assert MARK.fullmatch(_file(path)['hook-1']['trigger_config']['secret'])


def test_one_task_with_an_id_the_store_will_not_take_does_not_hold_back_the_others(store, path):
    data = _tasks()
    data['tasks'].append({'id': 'x' * 300, 'name': 'Long', 'type': 'webhook', 'enabled': True, 'schedule': '0 9 * * *',
                          'trigger_config': {'path': 'long', 'method': 'POST', 'secret': 'long-secret-not-real'}})
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')
    s = _boot(path)
    f = _file(path)
    assert MARK.fullmatch(f['hook-1']['trigger_config']['secret'])
    assert f['x' * 300]['trigger_config']['secret'] == 'long-secret-not-real' and _secret(s, 'x' * 300) == 'long-secret-not-real'


def test_a_locked_secret_can_be_cleared_and_a_locked_task_can_be_deleted_for_good(store, path):
    mark, phone_mark = _moved(store, path)
    data = json.loads(store._kept.path.read_text(encoding='utf-8'))
    for f in data['folders'][HOME]['tasks'].values():
        for k in f:
            f[k] = 'enc:will-not-decrypt'
    store._kept.path.write_text(json.dumps(data), encoding='utf-8')
    s = _boot(path)
    assert len(s.said.call_args_list) == 2
    keys = [c.kwargs['key'] for c in s.said.call_args_list]
    assert sorted(keys) == ['task-secret-locked:hook-1:secret', 'task-secret-locked:phone-1:elevate_key'], \
        "by task id: two tasks of one name are two notices"
    s._tasks['phone-1']['trigger_config']['elevate_key'] = ''          # the person clears the passphrase
    del s._tasks['hook-1']                                             # and deletes the webhook
    s._save_tasks()
    assert _file(path)['phone-1']['trigger_config']['elevate_key'] == ''
    assert not json.loads(store._kept.path.read_text(encoding='utf-8'))['folders'], "what could not be read is gone too"
    again = _boot(path)
    again.said.assert_not_called()
