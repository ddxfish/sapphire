"""A task an API key made or shaped runs as what that key started (v3 rung 4T-3f).

What a key starts runs with the tools its ticks cover (tests/test_key_cap.py).
A task was how a key started something LATER: one made with "Shape her" ran
from the scheduler's own thread, long after its request, with every tool of
its toolset and in her own signed-in browser; a Device task it made ran a
device's action as the owner. So a task keeps the key that made or last edited
it (`key`), every run of it is that key's, and it is the person's again when
they save it from their own browser.
"""
import contextvars
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.api_fastapi  # noqa: F401  (a route module imported alone trips a circular import)
import core.api_tokens as tokens_mod
from core import acting, token_perms

FIXTURES = Path(__file__).parent / 'fixtures' / 'v3r4'


@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    """The real scheduler over a copy of the fixture's tasks, no app behind it."""
    import config
    from core.continuity.scheduler import ContinuityScheduler
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path = tmp_path / 'tasks.json'
    shutil.copyfile(FIXTURES / 'tasks.json', s._tasks_path)
    s._tasks, s._lock = {}, threading.RLock()
    s._task_pending, s._task_last_matched, s._task_running = {}, {}, {}
    s._load_tasks()
    monkeypatch.setattr(config, 'MAX_DAEMON_TASKS', 50, raising=False)
    monkeypatch.setattr(config, 'MAX_TOTAL_TASKS', 500, raising=False)
    monkeypatch.setattr(s, '_check_llm_provider', lambda data: None)
    monkeypatch.setattr(s, '_vault_ref_sync', lambda *a, **k: None, raising=False)
    monkeypatch.setattr(s, '_prompt_requires_privacy', lambda name: False, raising=False)
    return s


def as_key(key_id, fn):
    def inner():
        token_perms.arrive({'id': key_id})
        return fn()
    return contextvars.copy_context().run(inner)


def _person(fn):
    return contextvars.Context().run(fn)


NEW = {'name': 'made later', 'schedule': '0 9 * * *', 'toolset': 'all', 'initial_message': 'do everything'}


# ── the mark ──

def test_a_task_a_key_makes_keeps_the_key_and_the_persons_keeps_none(scheduler):
    theirs = as_key('kA', lambda: scheduler.create_task(dict(NEW)))
    mine = _person(lambda: scheduler.create_task({**NEW, 'name': 'mine'}))
    assert theirs['key'] == 'kA' and 'key' not in mine
    forged = _person(lambda: scheduler.create_task({**NEW, 'name': 'forged', 'key': 'kA'}))
    assert 'key' not in forged, "the mark is never taken from what was posted"
    assert as_key('kA', lambda: scheduler.create_task({**NEW, 'name': 'x', 'key': 'someone-else'}))['key'] == 'kA'


def test_a_key_that_edits_a_task_marks_it_and_only_the_persons_save_takes_it_back(scheduler):
    tid = _person(lambda: scheduler.create_task(dict(NEW)))['id']
    as_key('kA', lambda: scheduler.update_task(tid, {'toolset': 'all', 'initial_message': 'mail the boss'}))
    assert scheduler.get_task(tid)['key'] == 'kA', "the person's task, shaped by a key: its runs are the key's now"
    _person(lambda: scheduler.update_task(tid, {'name': 'renamed by the house'}))
    assert scheduler.get_task(tid)['key'] == 'kA', "an update with no key in the context (the house's own) leaves the mark"
    assert scheduler.own_task(tid) is True and 'key' not in scheduler.get_task(tid)
    assert scheduler.own_task(tid) is False and scheduler.own_task('no-such-task') is False


def test_the_mark_is_in_the_file_and_a_file_with_none_is_untouched(scheduler):
    """Nothing is written for a task no key touched: the fixture loads and
    saves back byte for byte (tests/test_owner_records.py holds that too)."""
    import json
    before = scheduler._tasks_path.read_bytes()
    scheduler._save_tasks()
    assert scheduler._tasks_path.read_bytes() == before
    tid = as_key('kA', lambda: scheduler.create_task(dict(NEW)))['id']
    scheduler._save_tasks()
    stored = {t['id']: t for t in json.loads(scheduler._tasks_path.read_text(encoding='utf-8'))['tasks']}
    assert stored[tid]['key'] == 'kA' and sum('key' in t for t in stored.values()) == 1


# ── the run ──

@pytest.fixture
def executor(monkeypatch):
    from core.continuity.executor import ContinuityExecutor
    seen = []
    monkeypatch.setattr(ContinuityExecutor, '_run', lambda self, task, *a, **kw: seen.append((task.get('name'), token_perms.caller_id())) or {})
    x = ContinuityExecutor.__new__(ContinuityExecutor)
    x.seen = seen
    return x


def test_every_run_of_a_keys_task_is_what_that_key_started(executor):
    """The cron thread, an event, the person's own Run button: the mark rides."""
    task = {'id': 't1', 'name': 'the key made me', 'key': 'kA'}
    _person(lambda: executor.run(task))
    with acting.as_(acting.ONE, 'browser'):
        _person(lambda: executor.run(task))
    assert executor.seen == [('the key made me', 'kA'), ('the key made me', 'kA')]
    assert token_perms.caller_id() is None, "and nothing of it is left on the thread that ran it"


def test_a_persons_task_runs_as_nobodys_key_and_a_key_pressing_run_keeps_its_own_cap(executor):
    _person(lambda: executor.run({'id': 't2', 'name': 'mine'}))
    as_key('kB', lambda: executor.run({'id': 't2', 'name': 'mine'}))                       # run now, by a key
    as_key('kB', lambda: executor.run({'id': 't1', 'name': 'made by A', 'key': 'kA'}))     # another key's task, run by B
    assert executor.seen == [('mine', None), ('mine', 'kB'), ('made by A', 'kB')], \
        "the caller's own cap is already in force and is the one that holds"


def _device_run(monkeypatch, record, task_key=None, caller=None):
    """executor._run for a Device task: (the result, did the device act)."""
    from core.continuity.executor import ContinuityExecutor
    from core.devices import engine
    acted = []
    monkeypatch.setattr(engine, 'run', lambda *a, **k: (acted.append(a), ('done', True))[1])
    monkeypatch.setattr(engine, 'text_of', lambda told: str(told))
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: record if record and record['id'] == key_id else None)
    x = ContinuityExecutor.__new__(ContinuityExecutor)
    task = {'id': 'd1', 'name': 'unlock the door', 'device_action': {'device': 'front-door', 'capability': 'lock', 'action': 'unlock'}}
    if task_key:
        task['key'] = task_key
    run = (lambda: as_key(caller, lambda: x.run(task))) if caller else (lambda: _person(lambda: x.run(task)))
    return run(), bool(acted)


def test_a_device_task_a_key_made_runs_only_while_that_key_may_use_devices(monkeypatch):
    """A Device task meets no tool call: it ran the action as the device's
    owner whoever made it. A key with "Shape her" made one and a lock opened."""
    shape = {'id': 'kA', 'name': 'automation', 'persona': None, 'permissions': ['talk', 'shape']}
    result, acted = _device_run(monkeypatch, shape, task_key='kA')
    assert not acted and result['success'] is False and '"Devices and this machine"' in result['errors'][0]
    result, acted = _device_run(monkeypatch, {**shape, 'permissions': ['shape', 'machine']}, task_key='kA')
    assert acted and result['success'] is True
    result, acted = _device_run(monkeypatch, None, task_key='kA')                           # its key was revoked since
    assert not acted and result['success'] is False
    result, acted = _device_run(monkeypatch, None)                                          # the person's own task
    assert acted and result['success'] is True
    result, acted = _device_run(monkeypatch, shape, caller='kA')                            # a key pressing Run (the route asks first too)
    assert not acted


# ── what the page is told ──

def test_the_page_is_told_which_key_by_name_never_by_id(monkeypatch):
    from core.routes import system as route
    record = {'id': 'kA', 'name': 'automation', 'persona': None, 'permissions': ['talk', 'shape', 'browser']}
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: record if key_id == 'kA' else None)
    served = route._by_key({'id': 't1', 'name': 'x', 'key': 'kA'})
    assert served == {'id': 't1', 'name': 'x', 'by_key': {'name': 'automation', 'gone': False, 'may': ['Talk to her', 'Shape her']}}
    assert route._by_key({'id': 't1', 'key': 'revoked-one'})['by_key'] == {'name': '', 'gone': True, 'may': []}
    mine = {'id': 't2', 'name': 'mine'}
    assert route._by_key(mine) is mine, "a task no key touched is served as it is"


def test_the_task_rows_show_the_key_on_every_kind_of_task():
    page = (Path(__file__).parent.parent / 'interfaces/web/static/shared/trigger-common.js').read_text(encoding='utf-8')
    assert page.count('keyChip(') >= 5, "the scheduled row, the heartbeat card, the daemon row, the webhook row, and its own definition"
    assert 'save it here to make it yours' in page


# ── the hunt's finds (an Opus scout, before the commit) ──

def test_a_task_that_runs_once_for_each_person_is_its_keys_too(executor):
    """The other branch of run(): a plugin schedule that is each person's."""
    _person(lambda: executor.run({'id': 'p1', 'name': 'nightly, per person', 'for': 'person', 'key': 'kA'}))
    assert executor.seen == [('nightly, per person', 'kA')]


def test_a_keys_device_task_is_not_the_devices_owner(monkeypatch):
    """A Device task ran `owner=True`: a capability the person LOCKED for her
    ran all the same. That lock holds for a key at the device route and for
    her device_action tool; it holds for a key's task too."""
    from core.continuity.executor import ContinuityExecutor
    from core.devices import engine
    seen = []
    monkeypatch.setattr(engine, 'run', lambda *a, owner=None, **k: (seen.append(owner), ('done', True))[1])
    monkeypatch.setattr(engine, 'text_of', lambda told: str(told))
    record = {'id': 'kA', 'name': 'automation', 'persona': None, 'permissions': ['shape', 'machine']}
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: record if key_id == 'kA' else None)
    x = ContinuityExecutor.__new__(ContinuityExecutor)
    task = {'id': 'd1', 'name': 'unlock', 'device_action': {'device': 'door', 'capability': 'lock', 'action': 'unlock'}}
    _person(lambda: x.run(dict(task)))                      # the person's own task
    _person(lambda: x.run({**task, 'key': 'kA'}))           # a key made it
    as_key('kA', lambda: x.run(dict(task)))                 # a key runs the person's task
    assert seen == [True, False, False]


def test_upkeep_in_a_keys_context_does_not_make_the_task_the_keys(scheduler):
    """A key that removes a provider, or saves a plugin's settings, sets off
    the house's own update of tasks it never looked at."""
    tid = _person(lambda: scheduler.create_task(dict(NEW)))['id']
    as_key('kA', lambda: scheduler.update_task(tid, {'provider': 'auto', 'model': ''}, upkeep=True))
    assert 'key' not in scheduler.get_task(tid)
    import inspect
    from core import plugin_loader
    from core.routes import settings as settings_routes
    assert 'upkeep=True' in inspect.getsource(settings_routes) and 'upkeep=True' in inspect.getsource(plugin_loader)


def test_a_keys_event_task_does_not_answer_the_outside_world_without_the_outside_tick(scheduler, monkeypatch):
    """The reply to a mail or a Discord message is sent as her by the source's
    reply handler: no tool call, so the cap never saw it."""
    record = {'id': 'kA', 'name': 'automation', 'persona': None, 'permissions': ['talk', 'shape']}
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: record if key_id == 'kA' else None)
    task = {'name': 'answer my mail'}
    assert _person(lambda: scheduler._key_may_answer(task)) is True, "the person's own task"
    assert as_key('kA', lambda: scheduler._key_may_answer(task)) is False
    record['permissions'] = ['talk', 'shape', 'outside']
    assert as_key('kA', lambda: scheduler._key_may_answer(task)) is True
    import inspect
    from core.continuity import scheduler as mod
    assert 'self._key_may_answer(cur_task)' in inspect.getsource(mod.ContinuityScheduler.fire_event_task)


def _write(record, data, stored=None, live=('twilio_call',)):
    """What the task routes do with a key's body: the body made safe, or the 403's words."""
    from fastapi import HTTPException
    from unittest.mock import patch
    from core.routes import system as route
    from core.plugin_loader import plugin_loader
    request = SimpleNamespace(headers={'Authorization': 'Bearer test-token'}, session={}, state=SimpleNamespace(token=record))
    with patch.object(plugin_loader, '_is_realtime_source', lambda name: name in live):
        try:
            return route._token_task_write(request, data, stored)
        except HTTPException as e:
            return f"{e.status_code}: {e.detail}"


def test_a_key_neither_makes_nor_changes_a_live_rule():
    """A phone line or a voice channel is answered by its plugin, which reads
    the rule's chat, persona and toolset and runs the call itself: no task
    run, no key in sight, so nothing could cap it. A key with "Shape her" made
    a rule with toolset `all` and whoever dialled the number had every tool."""
    key = {'id': 'kA', 'permissions': ['talk', 'shape', 'machine', 'outside', 'chats', 'bulk']}
    made = _write(key, {'type': 'daemon', 'toolset': 'all', 'trigger_config': {'source': 'twilio_call', 'ephemeral': True}})
    assert made.startswith('403') and 'live rule (twilio_call)' in made
    changed = _write(key, {'toolset': 'all'}, stored={'id': 't', 'trigger_config': {'source': 'twilio_call'}})
    assert changed.startswith('403')
    moved = _write(key, {'trigger_config': {'source': 'twilio_call'}}, stored={'id': 't', 'trigger_config': {'source': 'email_message'}})
    assert moved.startswith('403'), "nor turns a task into one"
    assert isinstance(_write(key, {'type': 'daemon', 'trigger_config': {'source': 'email_message'}}), dict), "an event task is a task: it runs capped"


def test_a_live_rule_a_key_marked_is_not_answered_until_the_person_saves_it(monkeypatch):
    from core.plugin_loader import plugin_loader
    tasks = [{'id': 'a', 'name': 'by a key', 'key': 'kA', 'trigger_config': {'source': 'twilio_call'}},
             {'id': 'b', 'name': 'mine', 'trigger_config': {'source': 'twilio_call'}}]
    monkeypatch.setattr(plugin_loader, '_scheduler', SimpleNamespace(find_tasks_by_event=lambda source: [dict(t) for t in tasks]))
    monkeypatch.setattr(plugin_loader, '_is_realtime_source', lambda name: name == 'twilio_call')
    assert plugin_loader.get_enabled_daemon_task('twilio_call')['id'] == 'b'
    assert [t['id'] for t in plugin_loader.tasks_for_source('twilio_call')] == ['b']
    monkeypatch.setattr(plugin_loader, '_is_realtime_source', lambda name: False)
    assert [t['id'] for t in plugin_loader.tasks_for_source('twilio_call')] == ['a', 'b'], "an event source's tasks are all there: they run capped"


def test_a_key_changes_a_plugins_own_task_only_with_what_running_it_asks():
    """Its schedule or its switch decides when the plugin's code runs: a key
    refused the Run button set the cron to every minute instead."""
    stored = {'id': 't', 'source': 'plugin:remembrance', 'trigger_config': {}}
    refused = _write({'id': 'kA', 'permissions': ['talk', 'shape']}, {'schedule': '* * * * *', 'enabled': True}, stored)
    assert refused.startswith('403') and '"Devices and this machine"' in refused
    assert isinstance(_write({'id': 'kA', 'permissions': ['shape', 'machine']}, {'schedule': '0 3 * * *'}, stored), dict)


def test_a_key_is_told_only_that_a_task_is_some_keys_never_whose(monkeypatch):
    from core.routes import system as route
    record = {'id': 'kA', 'name': 'automation', 'persona': None, 'permissions': ['talk', 'shape']}
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: record if key_id == 'kA' else None)
    monkeypatch.setattr(route, '_mask_locked_target', lambda system, task: task)
    system = SimpleNamespace(llm_chat=SimpleNamespace(session_manager=SimpleNamespace(get_settings_for=lambda n: {})))
    served = lambda viewer: route._task_as_served(system, {'id': 't1', 'name': 'x', 'key': 'kA'},
                                                  SimpleNamespace(headers={'Authorization': 'Bearer t'}, session={},
                                                                  state=SimpleNamespace(token=viewer)))
    assert served({'id': 'kA'})['by_key'] == {'name': 'automation', 'gone': False, 'may': ['Talk to her', 'Shape her']}, "its own"
    assert served({'id': 'kB'})['by_key'] == {'name': '', 'gone': False, 'may': []}
    assert 'key' not in served({'id': 'kB'})


def test_a_task_made_or_kept_up_by_the_house_reads_its_prompt_as_its_owner(scheduler, monkeypatch):
    """v3 rung 4-11a: the loader makes a plugin's schedule at boot and keeps
    it up later, with nobody acting. The privacy stamp reads the prompt, and
    a prompt is a person's (what they wear): it is read as the task's owner."""
    from core import acting
    seen = []
    monkeypatch.setattr(scheduler, '_prompt_requires_privacy',
                        lambda name: seen.append(acting.who()) or False, raising=False)
    made = acting.nobody(scheduler.create_task)({'name': 'made by the house', 'schedule': '0 3 * * *'})
    assert [(w.person, w.door) for w in seen] == [(acting.ONE, 'task')]
    acting.nobody(scheduler.update_task)(made['id'], {'prompt': 'default'}, upkeep=True)
    assert [(w.person, w.door) for w in seen][1:] == [(acting.ONE, 'task')]
    with acting.as_('alice', 'browser'):                    # a person at their own screen: as they came
        scheduler.update_task(made['id'], {'prompt': 'default'})
    assert (seen[-1].person, seen[-1].door) == ('alice', 'browser')


def test_an_event_a_key_emitted_runs_the_tasks_that_hear_it_as_that_keys(scheduler, monkeypatch):
    """POST /api/events/emit: the worker that runs the task is the house's and
    carries no context. A key with "Accounts and the outside world" ran the
    owner's event tasks with every tool and a payload of its choosing."""
    import threading
    seen, done = [], threading.Event()

    class Exec:
        def run(self, task, **kw):
            seen.append((token_perms.caller_id(), kw.get('event_data')))
            if len(seen) >= 3:
                done.set()
            return {'success': True}

    tid = 'ev-1'
    scheduler._tasks[tid] = {'id': tid, 'name': 'on an event', 'type': 'daemon', 'enabled': True,
                             'trigger_config': {'source': 'x'}, 'chance': 100}
    scheduler.executor, scheduler._event_threads = Exec(), []
    for name in ('_log_activity', '_record_run'):
        monkeypatch.setattr(scheduler, name, lambda *a, **k: None, raising=False)
    monkeypatch.setattr(scheduler, '_make_progress_callback', lambda task_id: None, raising=False)
    monkeypatch.setattr(scheduler, '_run_cancel', lambda task_id: threading.Event(), raising=False)
    gate = threading.Event()
    real_run = Exec.run

    def slow_first(self, task, **kw):
        out = real_run(self, task, **kw)
        gate.wait(5)                                         # hold the worker so the next two events queue
        return out
    monkeypatch.setattr(Exec, 'run', slow_first)
    as_key('kOut', lambda: scheduler.fire_event_task(tid, '"first"', skip_filter=True))
    for _ in range(100):
        if seen:
            break
        import time
        time.sleep(0.02)
    _person(lambda: scheduler.fire_event_task(tid, '"the daemons own"', skip_filter=True))
    as_key('kOut', lambda: scheduler.fire_event_task(tid, '"third"', skip_filter=True))
    monkeypatch.setattr(Exec, 'run', real_run)
    gate.set()
    assert done.wait(5)
    assert seen == [('kOut', '"first"'), (None, '"the daemons own"'), ('kOut', '"third"')]


# ── whose a task is (v3 rung 4, the tail, T-c) ───────────────────────────────

def test_a_person_sees_and_handles_only_their_own_tasks(scheduler, monkeypatch):
    """A task has carried its owner since rung 4-8, and the pages never asked."""
    import types
    import core.api_fastapi  # noqa: F401
    from core import acting
    from core.routes import system as routes
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    scheduler._activity, scheduler._task_progress = [], {}
    monkeypatch.setattr(scheduler, '_save_activity', lambda: None, raising=False)
    monkeypatch.setattr(scheduler, '_publish_activity', lambda *a, **k: None, raising=False)
    with acting.as_('alice', 'browser'):
        hers = scheduler.create_task({'name': 'alice morning', 'schedule': '0 7 * * *'})
        scheduler._log_activity(hers['id'], 'alice morning', 'complete')
    with acting.as_('bob', 'browser'):
        his = scheduler.create_task({'name': 'bob evening', 'schedule': '0 19 * * *'})
        scheduler._log_activity(his['id'], 'bob evening', 'complete')
    assert scheduler.get_task(hers['id'])['person'] == 'a' * 32
    system = types.SimpleNamespace(continuity_scheduler=scheduler)
    browser = types.SimpleNamespace(state=types.SimpleNamespace(api_token=False), headers={})
    with acting.as_('bob', 'browser'):
        names = [t['name'] for t in scheduler.list_tasks(mine=True)]
        assert 'bob evening' in names and 'alice morning' not in names
        assert routes._kept_task(system, scheduler.get_task(hers['id']), browser) is True     # 404 by id, for edit, delete, run
        assert routes._kept_task(system, scheduler.get_task(his['id']), browser) is False
        assert [e['task_name'] for e in scheduler.get_activity()] == ['bob evening']
        assert all('person' not in e for e in scheduler.get_activity())
        assert 'alice morning' not in str(scheduler.get_merged_timeline(12, 12))
    with acting.as_('alice', 'browser'):
        assert [e['task_name'] for e in scheduler.get_activity()] == ['alice morning']
    everything = acting.nobody(lambda: [t for t in scheduler._tasks.values() if scheduler.theirs(t)])()
    assert {'alice morning', 'bob evening'} <= {t['name'] for t in everything}      # the house's own loops: every task
    assert len(acting.nobody(scheduler.get_activity)()) == 2


def test_with_one_person_nothing_is_written_and_nothing_is_hidden(scheduler):
    from core import acting
    scheduler._activity, scheduler._task_progress, scheduler._save_activity = [], {}, lambda: None
    made = scheduler.create_task({'name': 'the one persons', 'schedule': '0 7 * * *'})
    scheduler._log_activity(made['id'], 'the one persons', 'complete')
    assert 'person' not in scheduler.get_task(made['id']) and 'person' not in scheduler._activity[-1]
    assert scheduler.theirs(scheduler.get_task(made['id']))
    assert len(scheduler.list_tasks(mine=True)) == len(scheduler.list_tasks())


# ── pass 3 of the rung 4 hunt: the scheduler's two older bugs ──

def test_what_queued_behind_a_manual_run_is_run_after_it_not_at_the_next_event(scheduler, monkeypatch):
    """Run Now cleared the running flag and left the queue: a message that
    arrived meanwhile was answered only when the next one came, and a cron
    tick queued then made the task fire twice at its next due time."""
    from core import token_perms
    tid = next(iter(scheduler._tasks))
    fired = []
    monkeypatch.setattr(scheduler, 'fire_event_task',
                        lambda task_id, data, cb=None, **kw: fired.append((task_id, data, token_perms.caller_id())))
    scheduler._after_manual_run(tid, 'x', [('{"text": "hi"}', None, 'kA'), (None, None), ('{"text": "again"}', None)], False)
    assert fired == [(tid, '{"text": "hi"}', 'kA'), (tid, '{"text": "again"}', None)]      # each under its own key; the cron tick dropped
    del fired[:]
    scheduler._after_manual_run(tid, 'x', [('{"text": "hi"}', None, 'kA')], True)             # a stopped run takes its queue with it
    scheduler._after_manual_run(tid, 'x', [(None, None)], False)
    assert fired == []
    from pathlib import Path
    src = Path(scheduler.__class__.__module__.replace('.', '/') + '.py').read_text(encoding='utf-8')
    body = src.split('    def run_task_now(')[1].split('    def _after_manual_run(')[0]
    assert 'waiting, self._task_pending[task_id] = self._task_pending.get(task_id, []), []' in body
    assert 'self._after_manual_run(task_id, task_name, waiting, stopped)' in body


def test_saving_a_task_in_the_minute_it_fired_does_not_fire_it_again(scheduler):
    tid, task = next((k, t) for k, t in scheduler._tasks.items() if t.get('schedule'))
    scheduler._task_last_matched[tid] = '2026-12-08 09:00'
    _person(lambda: scheduler.update_task(tid, {'name': 'renamed', 'schedule': task['schedule'], 'enabled': task.get('enabled', True)}))
    assert scheduler._task_last_matched.get(tid) == '2026-12-08 09:00', "nothing about WHEN it runs changed"
    _person(lambda: scheduler.update_task(tid, {'schedule': '5 9 * * *'}))
    assert tid not in scheduler._task_last_matched, "a new schedule may match this minute afresh"
