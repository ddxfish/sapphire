"""Records that will get an owner, in the shapes they have on disk TODAY.

A task, an API token and a device row written before rung 4 carry no owner.
The rule rung 4 builds on (tmp/v3/RUNG4-RECON.md, my call, Krem may veto):
nothing on disk is rewritten, and a record with no owner is this folder's
person's. So for every record of today, before and after each step:

  it loads; saved back untouched, the file is byte for byte what it was; and
  it acts as the one person, whoever pressed the button.

The byte check is the tripwire for two mistakes the recon names. A step that
adds a field to records nobody touched changes every install's files on the
first boot. And a step that puts something that cannot be saved into a record
(`task['owner'] = acting.person()` is the obvious line, and `acting.ONE`
refuses to be written on purpose) does not crash: `_save_tasks` logs the
failure and carries on, and every later change to any task is lost at the
next restart. tests/fixtures/v3r4/ holds the files; they were made by the
real `create_task` and the real token save on 2026-12-05, then given fixed
ids and times (devices.json: written by hand on 2026-12-07 in the shape
`engine.add` and the plugin-state saver write). No secret in them is real.

R4-8: the owner is ONE key, `person`, holding a plain person id, and NO KEY
MEANS THIS INSTALL'S ONE PERSON (core/acting.py: owner_of, stamp). A token, a
task and a device row are read by it; a one-person install writes none, so
every byte check here still holds after the step that reads owners.
"""
import json
import shutil
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

import core.api_fastapi  # noqa: F401  (import order)
from core import acting

FIXTURES = Path(__file__).parent / 'fixtures' / 'v3r4'


# ── tasks ──

@pytest.fixture
def scheduler(tmp_path):
    """The scheduler's own load and save over a copy of the fixture, with no app behind it."""
    from core.continuity.scheduler import ContinuityScheduler
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path = tmp_path / 'tasks.json'
    shutil.copyfile(FIXTURES / 'tasks.json', s._tasks_path)
    s._tasks, s._lock = {}, threading.Lock()
    s._load_tasks()
    return s


def test_todays_tasks_load_and_save_back_byte_for_byte(scheduler):
    before = (FIXTURES / 'tasks.json').read_bytes()
    assert len(scheduler._tasks) == 6, "every kind is kept: scheduled, heartbeat, idle heartbeat, daemon, webhook, a clock alarm"
    assert scheduler._tasks_path.read_bytes() == before, "loading rewrote the file"
    scheduler._save_tasks()
    assert scheduler._tasks_path.read_bytes() == before


def test_a_task_that_cannot_be_saved_is_seen_here(scheduler):
    """Why the byte check matters: the one person cannot be written, and the
    save does not raise. The file simply stops following the tasks."""
    before = scheduler._tasks_path.read_bytes()
    first = next(iter(scheduler._tasks.values()))
    first['owner'] = acting.ONE
    first['name'] = 'renamed after the bad field went in'
    scheduler._save_tasks()                              # logs, does not raise
    assert scheduler._tasks_path.read_bytes() == before, "the rename is not on disk: lost at the next restart"
    assert not list(scheduler._tasks_path.parent.glob('*.tmp')), "and the half-written temp file is gone"


def test_every_task_of_today_runs_as_the_one_person_whoever_starts_it(scheduler, monkeypatch, two_people):
    from core.continuity.executor import ContinuityExecutor
    ran = []
    monkeypatch.setattr(ContinuityExecutor, '_run', lambda self, task, *a, **kw: ran.append((task['name'], acting.who())) or {})
    executor = ContinuityExecutor.__new__(ContinuityExecutor)
    for task in scheduler._tasks.values():
        executor.run(task)                               # the cron thread: nobody acting
        with two_people.bob('browser'):
            executor.run(task)                           # the Run button, pressed by someone else
    assert len(ran) == 12
    assert all(who == acting.Who(acting.ONE, 'task') for _, who in ran), ran


# ── API tokens ──

@pytest.fixture
def tokens(tmp_path, monkeypatch):
    import core.api_tokens as mod
    path = tmp_path / 'api_tokens.json'
    shutil.copyfile(FIXTURES / 'api_tokens.json', path)
    monkeypatch.setattr(mod, 'API_TOKENS_FILE', path)
    return mod.ApiTokensManager(), path


def test_todays_tokens_load_and_save_back_byte_for_byte(tokens):
    manager, path = tokens
    before = (FIXTURES / 'api_tokens.json').read_bytes()
    assert manager.count() == 3
    assert manager._save() is True
    assert path.read_bytes() == before


def test_a_field_inside_a_token_that_this_version_does_not_know_survives_a_use(tokens):
    """The scoped-token shape (rung 4) adds fields to a token record. An older
    install sharing the config folder must carry them through its own saves:
    it does, and this is what the fail-closed shape leans on."""
    manager, path = tokens
    assert manager.verify('sk-fixture-not-a-real-token-0001')['name'] == 'home-script'     # writes last_used_at
    saved = {t['name']: t for t in json.loads(path.read_text(encoding='utf-8'))['tokens']}
    assert saved['from-a-newer-install']['a_field_this_version_does_not_know'] == {'kept': True}
    assert saved['home-script']['last_used_at'] != '2026-12-04T21:14:09+00:00'


def test_a_top_level_key_this_version_does_not_know_is_dropped_by_the_next_save(tokens):
    """Known and pinned, not wanted: `_save` writes `version` and `tokens` and
    nothing else. Whatever rung 4 adds goes INSIDE a token, never beside the list."""
    manager, path = tokens
    data = json.loads(path.read_text(encoding='utf-8'))
    data['owners'] = {'someone': 'else'}
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')
    manager.verify('sk-fixture-not-a-real-token-0001')
    assert set(json.loads(path.read_text(encoding='utf-8'))) == {'version', 'tokens'}


def test_every_token_of_today_is_the_one_persons(tokens):
    manager, _ = tokens
    assert all(acting.token_owner(record) is acting.ONE for record in manager._tokens)
    assert acting.token_owner() is acting.ONE, "the plugin's own key has no record behind it"


# ── device rows ──

@pytest.fixture
def devices(tmp_path, monkeypatch):
    """The device engine over a copy of the fixture, through the real plugin-state saver."""
    from core import plugin_loader as pl
    from core.devices import engine
    monkeypatch.setattr(pl, 'PLUGIN_STATE_DIR', tmp_path)
    path = tmp_path / 'devices.json'
    shutil.copyfile(FIXTURES / 'devices.json', path)
    store = pl.PluginState('devices')
    monkeypatch.setattr(engine, '_store', lambda: store)
    return engine, path


def test_todays_device_rows_load_and_save_back_byte_for_byte(devices):
    engine, path = devices
    before = (FIXTURES / 'devices.json').read_bytes()
    assert sorted(engine.rows()) == ['computer', 'from-a-newer-install', 'kitchen-pocket']
    assert path.read_bytes() == before, "loading rewrote the file"
    engine._write(lambda table: None)                    # a write that changes nothing
    assert path.read_bytes() == before


def test_a_field_on_a_device_row_that_this_version_does_not_know_survives_a_change(devices):
    """Every writer but `add()` keeps the whole row: an owner written by a
    later version (or a second person's install) rides through this one's saves."""
    engine, path = devices

    def learn(table):
        table['from-a-newer-install']['enabled'] = True
        table['kitchen-pocket'][acting.PERSON_KEY] = 'b' * 32
    engine._write(learn)
    saved = json.loads(path.read_text(encoding='utf-8'))['devices']
    assert saved['from-a-newer-install']['a_field_this_version_does_not_know'] == {'kept': True}
    assert saved['from-a-newer-install']['parts'][0]['a_part_field_this_version_does_not_know'] == 3
    assert saved['kitchen-pocket'][acting.PERSON_KEY] == 'b' * 32
    engine._write(lambda table: table['kitchen-pocket'].__setitem__('location', 'pantry'))
    assert json.loads(path.read_text(encoding='utf-8'))['devices']['kitchen-pocket'][acting.PERSON_KEY] == 'b' * 32


def test_a_device_row_that_cannot_be_saved_fails_loudly_and_is_why_the_owner_is_a_plain_id(devices):
    """The other saver's failure: it raises (the task file's only logs), and
    the bad value is already in memory, so every later save raises too."""
    engine, path = devices
    before = path.read_bytes()
    with pytest.raises(TypeError):
        engine._write(lambda table: table['computer'].__setitem__('person', acting.ONE))
    assert path.read_bytes() == before
    with pytest.raises(TypeError):
        engine._write(lambda table: None)


def test_every_device_row_of_today_is_the_one_persons_and_asking_writes_nothing(devices):
    engine, path = devices
    before = path.read_bytes()
    for row in engine.rows().values():
        assert acting.device_owner(row) is acting.ONE
        assert acting.device_owner(row['id']) is acting.ONE
        assert acting.device_owner({'id': row['id'], 'label': row['label'], 'location': row['location']}) is acting.ONE
    assert acting.device_owner() is acting.ONE and acting.device_owner('no-such-device') is acting.ONE
    assert acting.mic_owner() is acting.ONE, "this computer's mic has no row"
    assert path.read_bytes() == before


# ── the owner that is written down: `person` ──

@pytest.fixture
def people(monkeypatch):
    """An install with two people (rung 6 will fill this from the people it knows)."""
    known = {'a' * 32: 'alice', 'b' * 32: 'bob'}
    monkeypatch.setattr(acting, '_people', known)
    monkeypatch.setattr(acting, '_strangers', set())
    return known


def test_no_owner_written_is_the_one_person_and_so_is_anything_that_is_not_an_id():
    for stored in (None, '', 0, [], {}, 'a' * 32, 'global', 'some-other-installs-id'):
        assert acting.owner_of(stored) is acting.ONE, stored


def test_a_known_id_is_that_person_and_an_unknown_one_is_read_leniently_and_said_once(people, caplog):
    import logging
    assert acting.owner_of('a' * 32) == 'alice' and acting.owner_of('b' * 32) == 'bob'
    with caplog.at_level(logging.WARNING, logger='core.acting'):
        assert acting.owner_of('c' * 32) is acting.ONE
        assert acting.owner_of('c' * 32) is acting.ONE
    assert caplog.text.count('does not know') == 1


@pytest.mark.nobody_acting
def test_what_is_written_for_an_owner_is_a_plain_id_or_nothing_never_the_one_person(people):
    assert acting.stamp() is None, "nobody acting: no key"
    with acting.as_(acting.ONE, 'test'):
        assert acting.stamp() is None, "the one person: no key (an absent key reads back as them)"
        assert acting.stamped({'id': 'x'}) == {'id': 'x'}
    assert acting.stamp(acting.EVERYONE) is None
    with acting.as_('bob', 'test'):
        assert acting.stamp() == 'b' * 32
        record = acting.stamped({'id': 'x'})
        assert record == {'id': 'x', 'person': 'b' * 32} and json.dumps(record)
    with acting.as_('carol', 'test'):
        assert acting.stamp() is None, "a person this install has no id for: nothing rather than a guess"
    for value in (acting.stamp(), acting.stamp('alice'), acting.stamp(acting.ONE)):
        assert value is None or isinstance(value, str)


def test_a_token_a_task_and_a_device_row_are_read_by_their_person_key(people, devices):
    engine, _ = devices
    for helper in (acting.token_owner, acting.task_owner, acting.device_owner):
        assert helper({'person': 'b' * 32, 'parts': []}) == 'bob', helper.__name__
        assert helper({'name': 'old record', 'parts': []}) is acting.ONE, "no key: the first person's"
        assert helper({'person': 'c' * 32, 'parts': []}) is acting.ONE, "an id nobody here has: lenient"
        assert helper({'owner': 'b' * 32, 'parts': []}) is acting.ONE, "the key is `person`"
        assert helper() is acting.ONE


def test_a_device_known_only_by_its_id_or_its_short_form_is_answered_from_its_row(people, devices):
    """Two doors prove a device by its key and hold only its id; a driver is
    handed {id, label, location}. Neither can carry an owner, and neither may
    read as the first person by accident."""
    engine, _ = devices
    engine._write(lambda table: table['kitchen-pocket'].__setitem__('person', 'b' * 32))
    assert acting.device_owner('kitchen-pocket') == 'bob'
    assert acting.device_owner({'id': 'kitchen-pocket', 'label': 'Kitchen Pocket', 'location': 'kitchen'}) == 'bob'
    assert acting.device_owner(engine.rows()['kitchen-pocket']) == 'bob'
    assert acting.device_owner('computer') is acting.ONE and acting.device_owner('gone') is acting.ONE


def test_the_owners_that_are_not_written_down_still_answer_the_one_person(people):
    """A session, a room, a chat and an account: their owner is their FILE
    (a person's own folder), or comes later (accounts wait for credentials)."""
    for helper in (acting.session_owner, acting.room_owner, acting.chat_owner, acting.store_owner):
        assert helper() is acting.ONE, helper.__name__
        assert helper({'person': 'b' * 32}) is acting.ONE, helper.__name__
    assert acting.account_owner() is acting.ONE
    assert acting.account_owner('twilio-voice', 'default') is acting.ONE


# ── R4-8b: the owner is written where a record is BUILT, and only there ──

def test_a_token_minted_by_the_one_person_carries_no_owner_and_a_second_persons_carries_their_id(tokens, people):
    manager, path = tokens
    with acting.as_(acting.ONE, 'browser'):
        manager.create('mine', None, [])
    with acting.as_('bob', 'browser'):
        manager.create('bobs', None, [])
    saved = {t['name']: t for t in json.loads(path.read_text(encoding='utf-8'))['tokens']}
    assert 'person' not in saved['mine'], "nothing written for the one person: the file of a one-person install does not change shape"
    assert saved['bobs']['person'] == 'b' * 32
    fresh = type(manager)()
    by_name = {t['name']: t for t in fresh._tokens}
    assert acting.token_owner(by_name['bobs']) == 'bob' and acting.token_owner(by_name['mine']) is acting.ONE
    assert acting.token_owner(by_name['home-script']) is acting.ONE, "a token from before owners"


def test_the_source_stamps_an_owner_at_the_four_places_that_build_a_record_and_nowhere_else():
    """`api_tokens.create`, `create_task`, a device's `engine.add` and an
    agent's `spawn` (since the tail of rung 4) build a record from a list of
    keys. Every other writer keeps the whole record. A fifth stamping place
    would be a place that can put the wrong person on a record."""
    root = Path(__file__).resolve().parent.parent
    found = {}
    for path in [root / 'sapphire.py', *(root / 'core').rglob('*.py'), *(root / 'functions').rglob('*.py')]:
        rel = path.relative_to(root).as_posix()
        if '/tests/' in rel or rel == 'core/acting.py':
            continue
        n = path.read_text(encoding='utf-8', errors='replace').count('acting.stamped(')
        if n:
            found[rel] = n
    assert found == {'core/api_tokens.py': 1, 'core/continuity/scheduler.py': 1, 'core/devices/engine.py': 1,
                     'core/agents/engine.py': 1}


def test_a_request_cannot_say_whose_task_it_is():
    """`create_task` builds the task from named fields and stamps the creator;
    `person` is an internal field (dropped from a request body or an imported
    file) and is not among the fields an edit may change."""
    import inspect
    from core.continuity.scheduler import ContinuityScheduler
    assert 'person' in ContinuityScheduler.INTERNAL_FIELDS
    edit = inspect.getsource(ContinuityScheduler.update_task)
    allowed = edit.split('allowed = {')[1].split('}')[0]
    assert '"person"' not in allowed and "'person'" not in allowed
    create = inspect.getsource(ContinuityScheduler.create_task)
    assert create.count('acting.stamped(task)') == 1 and 'data.get("person")' not in create and "data.get('person')" not in create


@pytest.mark.nobody_acting
def test_a_phones_ping_reads_its_chat_as_the_devices_owner(monkeypatch, people):
    """KDE Connect hands her a text or a picture on the plugin's own reader
    thread: nobody is acting there. The device's chat was looked up, and made
    if missing, before the turn put the owner on."""
    from types import SimpleNamespace
    from core.devices import voice
    row = {'id': 'phone', 'enabled': True, 'person': 'b' * 32, 'parts': [{'driver': 'kdeconnect', 'config': {'chat': 'phone'}}]}
    monkeypatch.setattr(voice, '_engine', lambda: SimpleNamespace(refusal=lambda: '', rows=lambda: {'phone': row}))
    seen = []
    monkeypatch.setattr(voice, 'chat_for', lambda config, device_id: seen.append(('chat_for', acting.who())) or ('phone', {}, ''))
    monkeypatch.setattr(voice, '_take_slot', lambda device_id: True)
    monkeypatch.setattr(voice, '_spawn', lambda *a, **k: seen.append(('spawn', acting.who())))
    out = voice.said('phone', 'A text from the phone.', 'hello')
    assert out == {'ok': True, 'accepted': True, 'chat': 'phone'}
    assert seen == [('chat_for', acting.Who('bob', 'device')), ('spawn', acting.Who('bob', 'device'))]
    assert acting.person() is None, "put back once the ping is handed over"
    del row['person']
    del seen[:]
    voice.said('phone', 'A text from the phone.', 'hello')
    assert seen[0] == ('chat_for', acting.Who(acting.ONE, 'device')), "a device of today: the one person's"


def test_a_task_made_by_the_one_person_carries_no_owner_and_a_second_persons_carries_their_id(scheduler, people):
    """Through the real create_task and the real save. A posted `person` is
    not taken: the creator is whoever is acting."""
    scheduler._vault_ref_sync = lambda *a, **k: None
    for name in ('_task_pending', '_task_running', '_task_cancel', '_task_last_run', '_task_last_matched',
                 '_task_progress'):
        setattr(scheduler, name, {})
    with acting.as_(acting.ONE, 'browser'):
        mine = scheduler.create_task({'name': 'mine', 'schedule': '0 9 * * *', 'person': 'b' * 32})
    with acting.as_('bob', 'browser'):
        bobs = scheduler.create_task({'name': 'bobs', 'schedule': '0 9 * * *', 'person': 'a' * 32})
    saved = {t['name']: t for t in json.loads(scheduler._tasks_path.read_text(encoding='utf-8'))['tasks']}
    assert 'person' not in saved['mine'] and 'person' not in mine
    assert saved['bobs']['person'] == 'b' * 32 == bobs['person'], "the creator, not what the request said"
    assert acting.task_owner(saved['bobs']) == 'bob' and acting.task_owner(saved['mine']) is acting.ONE
    edited = scheduler.update_task(bobs['id'], {'name': 'bobs renamed', 'person': 'a' * 32})
    assert edited['person'] == 'b' * 32, "an edit cannot hand a task to someone else"


# ── R4-8c: this computer's own microphone ──

def test_this_computers_mic_is_the_first_persons_until_a_setting_names_someone(people, monkeypatch):
    """The wake word and hands-free at the desk have no login behind them.
    One setting names whose they are; empty (every install today) is the
    first person, and so is an id nobody here has, or settings that cannot be
    read: the mic must never go deaf over it."""
    from core.settings_manager import settings
    said = {'LOCAL_MIC_PERSON': ''}
    monkeypatch.setattr(settings, 'get', lambda key, default=None: said.get(key, default))
    assert acting.mic_owner() is acting.ONE
    said['LOCAL_MIC_PERSON'] = 'b' * 32
    assert acting.mic_owner() == 'bob'
    said['LOCAL_MIC_PERSON'] = 'c' * 32
    assert acting.mic_owner() is acting.ONE
    said['LOCAL_MIC_PERSON'] = None
    assert acting.mic_owner() is acting.ONE

    def broken(key, default=None):
        raise RuntimeError('settings unreadable')
    monkeypatch.setattr(settings, 'get', broken)
    assert acting.mic_owner() is acting.ONE


def test_whose_the_mic_is_can_be_set_from_a_browser_only_and_is_the_installs_own_setting():
    root = Path(__file__).resolve().parent.parent / 'core'
    homes = json.loads((root / 'settings_homes.json').read_text(encoding='utf-8'))
    assert homes['homes']['LOCAL_MIC_PERSON'] == 'system' and 'LOCAL_MIC_PERSON' in homes['browser_only'], \
        "an API token must not choose whose voice turns the house mic's are"
    defaults = json.loads((root / 'settings_defaults.json').read_text(encoding='utf-8-sig'))
    assert defaults['audio']['LOCAL_MIC_PERSON'] == ''


# ── R4-8d: a plugin's schedule says whose work it is ──

def _def(sched):
    from pathlib import Path as _P
    from core.plugin_loader import PluginLoader
    fake = PluginLoader.__new__(PluginLoader)
    fake.get_plugin_settings = lambda name: {}
    return PluginLoader._sched_task_def(fake, 'probe', sched, _P('/x'))


def test_a_manifest_schedule_says_person_or_house_and_one_that_does_not_is_a_persons(caplog):
    """Krem's ruling: each manifest entry says what it is. Unsaid = a
    person's: a house job run twice repeats itself, a person's job run once
    would silently skip everyone but the first."""
    import logging
    assert _def({'name': 'n', 'handler': 'h.py', 'for': 'house'})['for'] == 'house'
    assert _def({'name': 'n', 'handler': 'h.py', 'for': 'person'})['for'] == 'person'
    assert _def({'name': 'n', 'handler': 'h.py'})['for'] == 'person'
    with caplog.at_level(logging.WARNING):
        assert _def({'name': 'n', 'handler': 'h.py', 'for': 'everyone'})['for'] == 'person'
    assert "'person' or 'house'" in caplog.text


def test_every_schedule_shipped_with_a_core_plugin_says_whose_it_is():
    root = Path(__file__).resolve().parent.parent / 'core' / 'plugins'
    said = {}
    for manifest in sorted(root.glob('*/plugin.json')):
        for entry in (json.loads(manifest.read_text(encoding='utf-8')).get('capabilities') or {}).get('schedule') or []:
            said[f"{manifest.parent.name}: {entry.get('name')}"] = entry.get('for')
    assert said == {'mindpalace: Librarian nightly': 'person', 'remembrance: Remembrance offsite backup': 'house'}, \
        "a new shipped schedule: say `for` in its manifest and add it here"


def _bare_scheduler(scheduler):
    scheduler._vault_ref_sync = lambda *a, **k: None
    for name in ('_task_pending', '_task_running', '_task_cancel', '_task_last_run', '_task_last_matched',
                 '_task_progress'):
        setattr(scheduler, name, {})
    return scheduler


def test_a_manifest_schedule_is_nobodys_own_whoever_switches_the_plugin_on(scheduler, people):
    """It is re-made at every boot (nobody acting) and by whoever toggles the
    plugin: stamped, it would be one person's on one day and nobody's the next.
    Its `for` says whose work it is. A plugin's own runtime task (a clock
    alarm) is its creator's. And a request cannot claim `for`."""
    _bare_scheduler(scheduler)
    nightly = {'name': 'Librarian nightly', 'schedule': '30 3 * * *', 'source': 'plugin:mindpalace',
               'handler': 'schedule/nightly.py', 'plugin_dir': '/x', 'for': 'person'}
    with acting.as_('bob', 'browser'):
        task = scheduler.create_task(dict(nightly), trusted=True)
        alarm = scheduler.create_task({'name': '(alarm) wake', 'schedule': '0 7 * * *', 'source': 'plugin:clock',
                                       'handler': 'alarm.py', 'plugin_dir': '/x', 'runtime': True}, trusted=True)
        posted = scheduler.create_task({'name': 'posted', 'schedule': '0 9 * * *', 'for': 'house'})
    assert task['for'] == 'person' and 'person' not in task
    assert alarm['person'] == 'b' * 32 and 'for' not in alarm
    assert 'for' not in posted and posted['person'] == 'b' * 32
    backup = scheduler.create_task({'name': 'offsite', 'schedule': '0 4 * * *', 'source': 'plugin:remembrance',
                                    'handler': 'schedule.py', 'plugin_dir': '/x', 'for': 'house'}, trusted=True)
    assert backup['for'] == 'house' and 'person' not in backup
    json.dumps(scheduler._tasks)             # all of it can be written


@pytest.mark.nobody_acting
def test_a_persons_schedule_runs_once_for_each_person_and_a_house_one_once(monkeypatch, people):
    from core.continuity.executor import ContinuityExecutor
    ran = []

    def _run(self, task, *a, **kw):
        ran.append((task['name'], acting.who()))
        return {'success': acting.person() != 'bob', 'responses': [f"for {acting.person()}"],
                'errors': [] if acting.person() != 'bob' else ['bob failed']}
    monkeypatch.setattr(ContinuityExecutor, '_run', _run)
    executor = ContinuityExecutor.__new__(ContinuityExecutor)
    out = executor.run({'name': 'nightly', 'source': 'plugin:mindpalace', 'for': 'person'})
    assert ran == [('nightly', acting.Who('alice', 'task')), ('nightly', acting.Who('bob', 'task'))]
    assert out['success'] is False and out['responses'] == ['for alice', 'for bob'] and out['errors'] == ['bob failed']
    del ran[:]
    executor.run({'name': 'offsite', 'source': 'plugin:remembrance', 'for': 'house'})
    assert ran == [('offsite', acting.Who(acting.ONE, 'task'))], "once, as the first person, as it always has"
    assert acting.person() is None


@pytest.mark.nobody_acting
def test_with_one_person_a_persons_schedule_runs_once_as_them_and_returns_what_the_run_returned(monkeypatch):
    from core.continuity.executor import ContinuityExecutor
    result = {'success': True, 'responses': ['done'], 'errors': []}
    seen = []
    monkeypatch.setattr(ContinuityExecutor, '_run', lambda self, task, *a, **kw: seen.append(acting.who()) or result)
    executor = ContinuityExecutor.__new__(ContinuityExecutor)
    assert executor.run({'name': 'nightly', 'source': 'plugin:mindpalace', 'for': 'person'}) is result
    assert seen == [acting.Who(acting.ONE, 'task')]


# ── routing: whose event, whose address (v3 rung 4-9e) ──

def _daemon(scheduler, name, person=None, source='mail'):
    task = {'id': name, 'name': name, 'type': 'daemon', 'enabled': True, 'trigger_config': {'source': source}}
    if person:
        task['person'] = person
    scheduler._tasks[name] = task
    return task


def _emitter(scheduler, fired):
    """The plugin loader's real emit over this scheduler, with the run itself stood in for."""
    from core.plugin_loader import PluginLoader
    loader = PluginLoader.__new__(PluginLoader)
    loader._scheduler = scheduler
    loader._is_realtime_source = lambda name: False
    loader._get_reply_handler = lambda name: None
    scheduler.fire_event_task = lambda task_id, data, reply_callback=None, **kw: fired.append(task_id) or {'success': True}
    return loader


def test_an_event_with_no_owner_named_is_heard_by_every_task_on_the_source_as_before(scheduler, people):
    fired = []
    loader = _emitter(scheduler, fired)
    for name, person in (('mine', None), ('alices', 'a' * 32), ('bobs', 'b' * 32)):
        _daemon(scheduler, name, person)
    _daemon(scheduler, 'elsewhere', source='telegram')
    with patch('core.notify.notify'):
        assert loader.emit_daemon_event('mail', '{}') is True
    assert sorted(fired) == ['alices', 'bobs', 'mine']


def test_an_event_that_names_its_owner_is_heard_only_by_that_persons_tasks(scheduler, people):
    fired = []
    loader = _emitter(scheduler, fired)
    for name, person in (('mine', None), ('alices', 'a' * 32), ('bobs', 'b' * 32)):
        _daemon(scheduler, name, person)
    with patch('core.notify.notify'):
        loader.emit_daemon_event('mail', '{"account": "default"}', owner='bob')
        assert fired == ['bobs']
        loader.emit_daemon_event('mail', '{}', owner=acting.ONE)
        assert fired == ['bobs', 'mine'], "a task with no owner written is the first person's"
        loader.emit_daemon_event('mail', '{}', owner=acting.EVERYONE)
        assert sorted(fired[2:]) == ['alices', 'bobs', 'mine'], "the house's event is everyone's"
        assert loader.emit_daemon_event('mail', '{}', owner='carol') is None and len(fired) == 5


def test_with_one_person_naming_the_owner_changes_nothing(scheduler):
    fired = []
    loader = _emitter(scheduler, fired)
    _daemon(scheduler, 'one')
    _daemon(scheduler, 'two', person='an-id-from-another-install')
    with patch('core.notify.notify'):
        loader.emit_daemon_event('mail', '{}', owner=acting.ONE)
        loader.emit_daemon_event('mail', '{}')
    assert fired == ['one', 'two', 'one', 'two']


def test_the_emit_route_names_its_caller(client, mock_system):
    """Anyone signed in chooses the payload there, the account in it too: it
    is their event, so only their own tasks hear it."""
    from core.plugin_loader import plugin_loader
    c, csrf = client
    seen = []
    with patch.object(plugin_loader, 'emit_daemon_event', lambda source, data, owner=None: seen.append((source, data, owner))):
        r = c.post('/api/events/emit/mail', json={'account': 'default'}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200, r.text[:200]
    assert seen == [('mail', '{"account": "default"}', acting.person())] and seen[0][2] is not None


def _hook(path='orders', method='POST', **more):
    return {'name': 'hook', 'type': 'webhook', 'schedule': '0 9 * * *',
            'trigger_config': {'path': path, 'method': method}, **more}


@pytest.fixture
def hooks(scheduler, monkeypatch):
    monkeypatch.setattr(scheduler, '_check_llm_provider', lambda data: None, raising=False)
    monkeypatch.setattr(scheduler, '_check_device_action', lambda data: None, raising=False)
    monkeypatch.setattr(scheduler, '_prompt_requires_privacy', lambda prompt: False, raising=False)
    monkeypatch.setattr(scheduler, '_prompt_known_public', lambda prompt: True, raising=False)
    monkeypatch.setattr(scheduler, '_vault_ref_sync', lambda *a, **k: None, raising=False)
    scheduler._task_pending, scheduler._task_last_matched, scheduler._task_running, scheduler._cancel_events = {}, {}, {}, {}
    for tid in [tid for tid, t in scheduler._tasks.items() if t.get('type') == 'webhook']:
        del scheduler._tasks[tid]
    return scheduler


def test_a_second_webhook_on_a_taken_address_is_refused_at_save(hooks):
    """The first match answers, so the second never ran and its caller got a
    403 with the right secret. Refused where it is made, with words that name
    the address and not the other task (it may be someone else's)."""
    first = hooks.create_task(_hook())
    with pytest.raises(ValueError) as e:
        hooks.create_task(_hook(name='the-other-one'))
    assert 'POST /orders' in str(e.value) and first['name'] not in str(e.value).replace('webhook', '')
    assert [t['name'] for t in hooks._tasks.values() if t.get('type') == 'webhook'] == ['hook']
    # another method, another path, or switched off: each is an address of its own
    get = hooks.create_task(_hook(method='GET'))
    other = hooks.create_task(_hook(path='returns'))
    off = hooks.create_task(_hook(enabled=False))
    assert hooks.find_webhook_task('orders', 'POST')['id'] == first['id']

    # an edit that would make two answer one address
    for change in ({'enabled': True}, ):
        with pytest.raises(ValueError):
            hooks.update_task(off['id'], change)
    with pytest.raises(ValueError):
        hooks.update_task(other['id'], {'trigger_config': {'path': 'orders', 'method': 'POST'}})
    with pytest.raises(ValueError):
        hooks.update_task(get['id'], {'trigger_config': {'path': 'orders'}})
    assert hooks._tasks[other['id']]['trigger_config']['path'] == 'returns', "a refused edit changed the task"
    # edits that do not: its own fields, its own address said again, switching off
    assert hooks.update_task(first['id'], {'name': 'renamed', 'trigger_config': dict(hooks._tasks[first['id']]['trigger_config'])})
    assert hooks.update_task(first['id'], {'enabled': False}) and hooks.update_task(off['id'], {'enabled': True})
    # a path left blank is an address too (/api/events/webhook/); a task with no path at all answers nothing
    assert hooks.create_task(_hook(path=''))
    with pytest.raises(ValueError):
        hooks.create_task(_hook(path=''))
    for _ in range(2):
        assert hooks.create_task({'name': 'unfinished', 'type': 'webhook', 'schedule': '0 9 * * *', 'trigger_config': {}})


def test_two_webhooks_already_on_one_address_can_still_be_edited_apart(hooks):
    """A pair saved before the rule: neither is refused an edit that leaves
    its address alone, and either can be moved or switched off."""
    for tid in ('one', 'two'):
        hooks._tasks[tid] = {'id': tid, 'name': tid, 'type': 'webhook', 'enabled': True, 'schedule': '0 9 * * *',
                             'trigger_config': {'path': 'orders', 'method': 'POST', 'secret': 's'}}
    assert hooks.update_task('two', {'name': 'two, renamed'})
    assert hooks.update_task('two', {'trigger_config': {'path': 'orders-2', 'method': 'POST', 'secret': 's'}})
    with pytest.raises(ValueError):
        hooks.update_task('two', {'trigger_config': {'path': 'orders', 'method': 'POST', 'secret': 's'}})
