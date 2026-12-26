"""Watchers: one of her tools on a loop, and one turn in its chat when the answer changes.

core/continuity/watchers.py is the clock and the eyes, a `watch` task in the
scheduler is the record, functions/watch_tool.py is her door. These tests run
the real scheduler and the real watcher organ over a stand-in tool manager and
chat store: what is under test is WHEN a watcher looks, what it calls a change,
what it keeps, and who it runs as. Nothing here starts a thread except the one
test of the tick.
"""
import contextvars
import json
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from core import acting, token_perms
from core.brain import Brain
from core.chat import inbox
from core.continuity import watchers
from core.continuity.scheduler import ContinuityScheduler, NO_CLOCK, task_type


def _tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}}


class FakeTools:
    """The tool manager as a look uses it. `answers`: what each call of the
    watched tool gives, in order (the last one repeats); an answer that is a
    tuple is (text, ok); an exception is raised."""

    def __init__(self):
        self.answers = ['one']
        self.calls = []
        self.meta = {'probe': {'category': 'system'}, 'device_status': {'category': 'devices'},
                     'prompt_switch': {'category': 'meta_danger'}, 'agent_spawn': {'category': 'agents'},
                     'send_email': {'category': 'comms', 'writes': True},
                     'device_action': {'category': 'devices', 'writes': True},
                     'run_command': {'category': 'system', 'writes': True, 'watchable': True}}
        self.applied = []
        self.all_possible_tools = []
        self.during = None              # called inside the tool, while the look is in flight

    def tool_meta(self, name):
        return self.meta.get(name)

    def cap_tools(self, tools):
        key = token_perms.turn_cap()
        return [] if (key is not None and key.get('id') == 'no-tools') else tools

    def apply_scopes(self, settings):
        self.applied.append(dict(settings))
        _scope.set(settings.get('memory_scope'))

    def set_rag_scope(self, s):
        pass

    def snapshot_scopes(self):
        return {'memory': _scope.get()}

    def tools_here(self):
        return ['probe', 'device_status']

    def execute_function(self, name, args, scopes=None, allowed_tools=None, with_success=False, **_):
        who = acting.person()
        self.calls.append({'name': name, 'args': args, 'allowed': set(allowed_tools or ()),
                           'scopes': scopes, 'key': token_perms.caller_id(), 'who': who})
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if self.during is not None:
            self.during()
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, tuple) else (answer, True)


_scope = contextvars.ContextVar('test_watch_scope', default='untouched')


class FakeChats:
    max_history = 30

    def __init__(self):
        self.chats = {'desk': {'toolset': 'all', 'memory_scope': 'desk-mem'}}
        self.key_cannot_see = set()

    def read_chat_settings(self, chat):
        s = self.chats.get(chat)
        return None if (s is None or s.get('_sealed') or self.kept_from_key(chat)) else dict(s)

    def chat_exists(self, chat):
        return chat in self.chats

    def kept_from_key(self, chat):
        """As the store: a private chat is not there for an API key, and for what runs AS one."""
        if chat in self.key_cannot_see:
            return True
        return bool(token_perms.caller_id() and (self.chats.get(chat) or {}).get('private_chat'))

    def make_ephemeral_override(self, settings=None, privacy_required=False):
        return {"chat": None, "ephemeral": True, "settings": dict(settings or {}), "system_prompt": "",
                "tools": None, "history": None}

    def _effective_chat_name(self):
        return 'desk'

    def get_chat_settings(self):
        return dict(self.chats.get('desk') or {})


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """The real scheduler and its watchers; stand-ins for the tools, the chats and the inbox."""
    import config
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path, s._activity_path = tmp_path / 'tasks.json', tmp_path / 'activity.json'
    s._tasks, s._activity, s._lock = {}, [], threading.Lock()
    s._task_pending, s._task_last_matched, s._task_running, s._task_progress = {}, {}, {}, {}
    s._task_cancel, s._running = {}, False
    s._load_tasks()
    fm, sm = FakeTools(), FakeChats()
    s.system = SimpleNamespace(llm_chat=SimpleNamespace(function_manager=fm, session_manager=sm),
                               continuity_scheduler=s)
    s.watchers = watchers.Watchers(s)
    monkeypatch.setattr(config, 'MAX_DAEMON_TASKS', 50, raising=False)
    monkeypatch.setattr(config, 'MAX_TOTAL_TASKS', 500, raising=False)
    monkeypatch.setattr(s, '_check_llm_provider', lambda data: None)
    monkeypatch.setattr(s, '_vault_ref_sync', lambda *a, **k: None, raising=False)
    monkeypatch.setattr(s, '_prompt_requires_privacy', lambda name: False, raising=False)
    monkeypatch.setattr('core.brain.build_brain', lambda fm_, settings, **k: Brain(
        'default', None, '', None, [_tool(n) for n in settings.get('_tools', ['probe', 'device_status'])], 'all'))
    monkeypatch.setattr('core.chat.llm_providers.resolve.read_by_cloud', lambda settings: False)
    monkeypatch.setattr('core.documents.fence_tools', lambda tools, chat, all_tools, level=None: list(tools))
    told = []

    def tell(chat, text, source, header_line='', coalesce=False, **kw):
        if rig_.refuse:
            raise inbox.InboxRefused(rig_.refuse)
        told.append({'chat': chat, 'text': text, 'source': source, 'header': header_line,
                     'key': token_perms.caller_id(), 'scope': _scope.get(), **kw})
        return 'ticket'
    monkeypatch.setattr(inbox, 'tell', tell)
    monkeypatch.setattr('core.api_fastapi.get_system', lambda: s.system, raising=False)
    rig_ = SimpleNamespace(s=s, w=s.watchers, fm=fm, sm=sm, told=told, refuse='', path=s._tasks_path)
    return rig_


def _make(rig, **config):
    data = {"name": "probe watch", "type": "watch", "chat_target": "desk",
            "trigger_config": {"tool": "probe", "params": {"q": 1}, **config}}
    data.update({k: config.pop(k) for k in list(config) if k in ('source', 'initial_message')})
    data["trigger_config"] = {k: v for k, v in data["trigger_config"].items() if k not in ('source', 'initial_message')}
    return rig.s.create_task(data, trusted=data.get('source') == watchers.HERS)     # as her tool makes hers


def _look(rig, task, *answers):
    """One look per answer given, each the tool's next answer."""
    for answer in answers:
        rig.fm.answers = [answer]
        rig.fm.calls.clear()
        out = rig.w.look_now(task['id'])
        assert out.get('success'), out
    return rig.s.get_task(task['id'])


# --- what a watcher is made of -------------------------------------------------------

@pytest.mark.parametrize('bad, says', [
    ({'tool': ''}, 'needs a tool'),
    ({'tool': 'nope'}, "no tool named 'nope'"),
    ({'tool': 'prompt_switch'}, 'cannot be watched'),
    ({'tool': 'agent_spawn'}, 'cannot be watched'),
    ({'tool': 'send_email'}, 'does something each time it runs'),
    ({'tool': 'device_action'}, 'does something each time it runs'),
    ({'params': '{not json'}, 'JSON object'),
    ({'params': [1, 2]}, 'JSON object'),
    ({'params': {'x': 'y' * 5000}}, 'too long'),
    ({'when': 'sometimes'}, 'changes / contains / gone'),
    ({'when': 'contains', 'text': '  '}, 'needs the text'),
    ({'until': 'tomorrow-ish'}, 'date and time'),
])
def test_a_watcher_that_cannot_work_is_refused_in_words(rig, bad, says):
    with pytest.raises(ValueError, match=says):
        _make(rig, **bad)
    assert not rig.s._tasks


def test_its_fields_are_read_and_made_clean(rig):
    task = _make(rig, params='{"command": "uptime"}', when='CONTAINS', text='load', every=2, speak='yes', reports='3')
    config = task['trigger_config']
    assert config['params'] == {'command': 'uptime'}            # a JSON string is its object
    assert config['when'] == 'contains' and config['text'] == 'load'
    assert config['every'] == watchers.EVERY_MIN                # never faster than the floor
    assert config['speak'] is False                             # only a real true speaks
    assert config['reports'] == 3
    assert task['initial_message'] == ''                        # not a task's "Hello."
    assert _make(rig, every=10 ** 9)['trigger_config']['every'] == watchers.EVERY_MAX


@pytest.mark.parametrize('chat, settings, says', [
    ('', None, 'needs a chat'),
    ('nowhere', None, "no chat named 'nowhere'"),
    ('diary', {'private_chat': True}, 'private chat'),
    ('vaulted', {'_sealed': True}, 'private chat'),
    ('table', {'mode': 'room'}, 'chat room'),
    ('seat', {'mode': 'seat', 'room': 'table'}, 'chat room'),
])
def test_only_an_ordinary_chat_that_is_there_can_have_one(rig, chat, settings, says):
    if settings is not None:
        rig.sm.chats[chat] = settings
    with pytest.raises(ValueError, match=says):
        rig.s.create_task({"name": "w", "type": "watch", "chat_target": chat, "trigger_config": {"tool": "probe"}})


def test_an_api_key_is_told_a_private_chat_is_not_there(rig):
    rig.sm.chats['diary'] = {'private_chat': True}
    rig.sm.key_cannot_see.add('diary')
    with pytest.raises(ValueError, match="no chat named 'diary'"):
        rig.s.create_task({"name": "w", "type": "watch", "chat_target": "diary", "trigger_config": {"tool": "probe"}})


def test_what_it_has_seen_is_never_taken_from_a_request(rig):
    task = rig.s.create_task({"name": "w", "type": "watch", "chat_target": "desk", "trigger_config": {"tool": "probe"},
                              "watch_state": {"seen": "forged", "fired": 99}})
    assert 'watch_state' not in task
    rig.s.update_task(task['id'], {"watch_state": {"seen": "forged"}, "name": "renamed"})
    assert 'watch_state' not in rig.s.get_task(task['id'])


def test_no_clock_and_no_event_ever_runs_a_watcher_as_a_task(rig):
    task = _make(rig)
    assert task_type(task) == 'watch' and 'watch' in NO_CLOCK
    assert rig.s.fire_event_task(task['id'], '{}')['success'] is False
    rig.s.executor = SimpleNamespace(run=lambda *a, **k: pytest.fail('a watcher was run as a task'))
    rig.s._check_and_run()
    assert rig.s.run_task_now(task['id'])['success'] is True        # Run is one look
    assert [c['name'] for c in rig.fm.calls] == ['probe']


def test_the_install_has_a_cap(rig, monkeypatch):
    monkeypatch.setattr(watchers, 'MAX_WATCHERS', 2)
    _make(rig), _make(rig)
    with pytest.raises(ValueError, match='Maximum watch tasks'):
        _make(rig)


# --- what a change is ---------------------------------------------------------------

def test_the_first_look_only_sets_what_later_looks_are_compared_with(rig):
    task = _make(rig)
    after = _look(rig, task, 'the build is running')
    assert rig.told == []
    assert after['watch_state'] == {'seen': watchers.mark('the build is running')}
    _look(rig, task, 'the build is running', 'the build is running')
    assert rig.told == []


def test_a_changed_answer_is_one_turn_in_its_chat(rig):
    task = _make(rig, initial_message='say how long it took')
    after = _look(rig, task, 'the build is running', 'the build is DONE')
    assert len(rig.told) == 1
    said = rig.told[0]
    assert said['chat'] == 'desk' and said['source'] == 'watcher'
    assert said['header'] == '[Watcher (probe watch) — changed; not typed by the user]'
    assert 'probe({"q": 1}) changed' in said['text']
    assert 'Now it answers:\nthe build is DONE' in said['text']
    assert 'Before:\nthe build is running' in said['text']
    assert 'The note left with this watcher: say how long it took' in said['text']
    assert said.get('speak') is None                            # silent unless asked
    assert after['watch_state'] == {'seen': watchers.mark('the build is DONE'), 'fired': 1}
    assert after['last_run']
    _look(rig, task, 'the build is DONE')                       # the new answer is the new "last"
    assert len(rig.told) == 1


def test_the_answer_itself_is_never_written_to_the_task_file(rig):
    task = _make(rig)
    _look(rig, task, 'SECRET-OUTPUT-ALPHA', 'SECRET-OUTPUT-BETA')
    on_disk = rig.path.read_text()
    assert 'SECRET-OUTPUT' not in on_disk
    assert watchers.mark('SECRET-OUTPUT-BETA') in on_disk


def test_a_device_answers_time_of_day_is_not_a_change(rig):
    task = rig.s.create_task({"name": "lamp", "type": "watch", "chat_target": "desk",
                              "trigger_config": {"tool": "device_status", "params": {"device": "lamp"}}})
    _look(rig, task, '[9:41 PM] lamp: on 40%.', '[9:42 PM] lamp: on 40%.', '[10:07 PM] lamp: on 40%.')
    assert rig.told == []
    _look(rig, task, '[10:08 PM] lamp: off.')
    assert len(rig.told) == 1 and 'lamp: off.' in rig.told[0]['text']


def test_a_look_that_fails_is_never_a_change(rig):
    task = _make(rig)
    _look(rig, task, 'steady')
    _look(rig, task, ('the device did not answer', False), RuntimeError('socket closed'))
    assert rig.told == []                                       # two failures: not said yet
    assert rig.s.get_task(task['id'])['watch_state'] == {'seen': watchers.mark('steady')}
    _look(rig, task, ('the device did not answer', False))
    assert len(rig.told) == 1 and 'has failed 3 looks in a row' in rig.told[0]['text']
    assert rig.told[0]['header'].startswith('[Watcher (probe watch) — its check is failing')
    _look(rig, task, ('the device did not answer', False), ('still nothing', False))
    assert len(rig.told) == 1                                   # once per run of failures
    _look(rig, task, 'steady')                                  # back, and as it was: nothing to say
    assert len(rig.told) == 1
    _look(rig, task, 'moved')
    assert len(rig.told) == 2 and 'changed' in rig.told[1]['header']


def test_contains_reports_when_the_text_arrives_and_again_only_after_it_left(rig):
    task = _make(rig, when='contains', text='DONE')
    _look(rig, task, 'step 1 of 3', 'step 2 of 3')
    assert rig.told == []
    _look(rig, task, 'step 3 of 3: done')                       # case does not matter
    assert len(rig.told) == 1 and 'now contains "DONE"' in rig.told[0]['text']
    assert 'Before:' not in rig.told[0]['text']
    _look(rig, task, 'step 3 of 3: done', 'done, cleaning up')
    assert len(rig.told) == 1                                   # still there: said once
    rig.w._live[task['id']].fired_at = 0.0
    _look(rig, task, 'step 1 of 3', 'DONE')
    assert len(rig.told) == 2


def test_gone_reports_when_the_text_leaves(rig):
    task = _make(rig, when='gone', text='ffmpeg')
    _look(rig, task, '1234 ffmpeg -i in.mov', '1234 ffmpeg -i in.mov')
    assert rig.told == []
    _look(rig, task, '')
    assert len(rig.told) == 1 and 'no longer contains "ffmpeg"' in rig.told[0]['text']


def test_a_standing_watcher_whose_text_is_already_there_says_so_at_its_first_look(rig):
    task = _make(rig, when='contains', text='up')
    _look(rig, task, 'the link is up')
    assert len(rig.told) == 1


def test_changes_inside_a_minute_are_one_report_and_the_next_look_after_it_says_the_rest(rig):
    task = _make(rig)
    _look(rig, task, 'a', 'b')
    assert len(rig.told) == 1
    _look(rig, task, 'c', 'd')                                  # within FIRE_GAP of the report
    assert len(rig.told) == 1
    assert rig.s.get_task(task['id'])['watch_state']['seen'] == watchers.mark('b')     # not moved: nothing is lost
    rig.w._live[task['id']].fired_at = time.monotonic() - watchers.FIRE_GAP - 1
    _look(rig, task, 'd')
    assert len(rig.told) == 2 and 'Now it answers:\nd' in rig.told[1]['text']


def test_a_report_the_chat_did_not_take_is_tried_again_at_the_next_look(rig):
    task = _make(rig)
    _look(rig, task, 'a')
    rig.refuse = "Her inbox for 'desk' is full (20 waiting)."
    after = _look(rig, task, 'b')
    assert rig.told == [] and after['watch_state'] == {'seen': watchers.mark('a')}
    assert 'not taken' in rig.w.status(task['id'])['words']
    rig.refuse = ''
    _look(rig, task, 'b')
    assert len(rig.told) == 1


def test_a_long_answer_is_shown_by_its_start_and_its_end(rig):
    task = _make(rig)
    _look(rig, task, 'x', 'START' + 'm' * 9000 + 'END')
    text = rig.told[0]['text']
    assert 'START' in text and 'END' in text and 'characters left out' in text
    assert len(text) < watchers.SHOWN + watchers.SHOWN_BEFORE + 600


# --- who a look runs as --------------------------------------------------------------

def test_a_look_runs_the_chats_own_tools_and_scopes_and_leaves_the_callers_alone(rig):
    task = _make(rig)
    _scope.set('untouched')
    _look(rig, task, 'a')
    call = rig.fm.calls[0]
    assert call['args'] == {'q': 1}
    assert call['allowed'] == {'probe', 'device_status'}        # the chat's tools as its turn builds them
    assert call['scopes']['memory'] == 'desk-mem'               # the chat's scopes
    assert call['scopes']['tool_context'] == {'channel': 'watcher', 'chat': 'desk', 'toolset': 'all'}
    assert _scope.get() == 'untouched'                          # set in a context of the look's own
    call['args']['q'] = 'changed by the tool'                   # a tool that edits its arguments
    assert rig.s.get_task(task['id'])['trigger_config']['params'] == {'q': 1}


def test_a_tool_the_chat_no_longer_has_is_not_run(rig):
    task = _make(rig)
    _look(rig, task, 'a')
    rig.sm.chats['desk']['_tools'] = ['device_status']
    rig.fm.calls.clear()
    rig.w.look_now(task['id'])
    assert rig.fm.calls == []
    assert "'probe' is not among the tools of its chat any more" in rig.w.status(task['id'])['words']


def test_a_watcher_an_api_key_made_looks_as_that_key_and_reports_as_it(rig):
    def make():
        token_perms.arrive({'id': 'key-7'})
        return _make(rig)
    task = contextvars.copy_context().run(make)
    assert task.get('key') == 'key-7'
    _look(rig, task, 'a')
    assert rig.fm.calls[0]['key'] == 'key-7'
    _look(rig, task, 'b')
    assert rig.told[0]['key'] == 'key-7'                        # the turn it starts is that key's too


def test_a_key_whose_ticks_cover_none_of_the_chats_tools_runs_nothing(rig):
    def make():
        token_perms.arrive({'id': 'no-tools'})
        return _make(rig)
    task = contextvars.copy_context().run(make)
    rig.fm.calls.clear()
    rig.w.look_now(task['id'])
    assert rig.fm.calls == []


def test_a_chat_that_became_private_is_not_looked_at_and_nothing_is_said(rig):
    task = _make(rig)
    _look(rig, task, 'a')
    rig.sm.chats['desk']['private_chat'] = True
    rig.fm.calls.clear()
    rig.w.look_now(task['id'])
    assert rig.fm.calls == [] and rig.told == []
    assert rig.w.status(task['id'])['words'].startswith('paused')
    assert rig.s.get_task(task['id'])['enabled'] is True        # ordinary again, it goes on
    rig.sm.chats['desk']['private_chat'] = False
    _look(rig, task, 'b')
    assert len(rig.told) == 1


def test_a_watcher_whose_chat_is_gone_is_switched_off(rig):
    task = _make(rig)
    del rig.sm.chats['desk']
    rig.w.look_now(task['id'])
    assert rig.fm.calls == [] and rig.s.get_task(task['id'])['enabled'] is False


# --- how one ends --------------------------------------------------------------------

def _hers(rig, minutes=15, **config):
    ends = watchers._now() + timedelta(minutes=minutes)
    return _make(rig, source=watchers.HERS, until=ends.isoformat(), **config)


def test_hers_ends_after_its_last_report_and_is_removed(rig):
    task = _hers(rig, reports=2)
    _look(rig, task, 'a', 'b')
    assert 'It goes on watching until' in rig.told[0]['text'] and '1 more report at most' in rig.told[0]['text']
    assert f'watcher_stop(id="{task["id"][:8]}")' in rig.told[0]['text']
    rig.w._live[task['id']].fired_at = 0.0
    rig.fm.answers = ['c']
    rig.w.look_now(task['id'])
    assert 'This watcher has ended: that was its last report.' in rig.told[1]['text']
    assert rig.s.get_task(task['id']) is None


def test_hers_says_so_when_its_time_is_up_with_nothing_to_report(rig):
    task = _hers(rig)
    _look(rig, task, 'quiet')
    rig.s._tasks[task['id']]['trigger_config']['until'] = (watchers._now() - timedelta(seconds=1)).isoformat()
    rig.fm.calls.clear()
    rig.w.look_now(task['id'])
    assert rig.fm.calls == []                                   # past its end: no more looks
    assert len(rig.told) == 1 and 'never met what it was waiting for' in rig.told[0]['text']
    assert 'The last answer it saw:\nquiet' in rig.told[0]['text']
    assert rig.s.get_task(task['id']) is None


def test_hers_that_did_report_ends_quietly_when_its_time_is_up(rig):
    task = _hers(rig, reports=5)
    _look(rig, task, 'a', 'b')
    rig.s._tasks[task['id']]['trigger_config']['until'] = (watchers._now() - timedelta(seconds=1)).isoformat()
    rig.w.look_now(task['id'])
    assert len(rig.told) == 1 and rig.s.get_task(task['id']) is None


def test_the_persons_own_with_a_cap_is_switched_off_not_removed_and_counts_again_when_on(rig):
    task = _make(rig, reports=1)
    _look(rig, task, 'a')
    rig.fm.answers = ['b']
    rig.w.look_now(task['id'])
    kept = rig.s.get_task(task['id'])
    assert kept is not None and kept['enabled'] is False and kept['watch_state']['fired'] == 1
    rig.s.update_task(task['id'], {'enabled': True})
    assert 'fired' not in rig.s.get_task(task['id'])['watch_state']


def test_changing_what_it_looks_at_forgets_what_it_saw(rig):
    task = _make(rig)
    _look(rig, task, 'a')
    rig.s.update_task(task['id'], {'name': 'renamed'})
    assert rig.s.get_task(task['id'])['watch_state']                    # a rename is not another watcher
    rig.s.update_task(task['id'], {'trigger_config': {'tool': 'probe', 'params': {'q': 1}, 'every': 90}})
    assert rig.s.get_task(task['id'])['watch_state']                    # nor is its pace
    rig.s.update_task(task['id'], {'trigger_config': {'tool': 'probe', 'params': {'q': 2}}})
    assert 'watch_state' not in rig.s.get_task(task['id'])
    with pytest.raises(ValueError, match='cannot be watched'):
        rig.s.update_task(task['id'], {'trigger_config': {'tool': 'prompt_switch'}})


def test_a_deleted_watcher_leaves_nothing_behind(rig):
    task = _make(rig)
    _look(rig, task, 'a')
    rig.s.delete_task(task['id'])
    assert rig.w.status(task['id']) == {}
    rig.fm.calls.clear()
    assert rig.w.look_now(task['id']) == {"success": False, "error": "Task not found"}
    rig.w._slots.acquire()
    rig.w._look(task['id'])                                     # a look that was on its way: it finds no task
    assert rig.fm.calls == [] and rig.told == [] and task['id'] not in rig.w._live


# --- the clock -----------------------------------------------------------------------

def test_the_tick_looks_when_a_watchers_time_has_come_and_not_before(rig):
    task = _make(rig, every=10)
    off = _make(rig)
    rig.s.update_task(off['id'], {'enabled': False})
    rig.fm.answers = ['a']
    rig.w.tick()                                                # made just now: its first look is a moment away
    assert rig.fm.calls == []
    rig.w._live[task['id']].next_at = 0
    rig.w.tick()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (not rig.fm.calls or rig.w.status(task['id'])['looking']):
        time.sleep(0.02)
    assert len(rig.fm.calls) == 1
    assert rig.w._live[task['id']].next_at > time.monotonic() + 5       # the next one is `every` away
    assert off['id'] not in rig.w._live
    rig.w.tick()
    time.sleep(0.1)
    assert len(rig.fm.calls) == 1


def test_a_look_still_running_is_never_started_twice(rig):
    task = _make(rig)
    rig.w.tick()
    live = rig.w._live[task['id']]
    live.looking, live.next_at = True, 0
    rig.w.tick()
    time.sleep(0.1)
    assert rig.fm.calls == []
    assert rig.w.look_now(task['id'])['success'] is False


# --- her door: functions/watch_tool.py ---------------------------------------------------

@pytest.fixture
def door(rig, monkeypatch):
    import functions.watch_tool as tool
    import functions.schedule_tool as schedule_tool
    private = {'now': False}
    monkeypatch.setattr(schedule_tool, '_private_chat', lambda: private['now'])
    rig.private = private
    rig.tool = tool
    return rig


def test_she_starts_one_and_is_told_what_it_sees_now(door):
    door.fm.answers = ['3 ffmpeg running']
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe', 'params': '{"q": 1}', 'every': 20, 'minutes': 5,
                                           'note': 'say it once', 'aloud': True})
    assert ok, said
    task = next(iter(door.s._tasks.values()))
    assert task['source'] == watchers.HERS and task['chat_target'] == 'desk' and task['type'] == 'watch'
    assert task['trigger_config']['every'] == 20 and task['trigger_config']['reports'] == 1
    assert task['trigger_config']['speak'] is True and task['initial_message'] == 'say it once'
    left = watchers.until(task) - watchers._now()
    assert timedelta(minutes=4) < left <= timedelta(minutes=5)
    assert task['watch_state'] == {'seen': watchers.mark('3 ffmpeg running')}
    assert f"(id {task['id'][:8]})" in said and 'Right now it answers:\n3 ffmpeg running' in said
    assert len(door.fm.calls) == 1                              # the one look, the way later ones run
    door.fm.answers = ['0 ffmpeg running']
    door.w.look_now(task['id'])
    assert len(door.told) == 1 and door.told[0]['speak'] == 'speakers'
    assert door.told[0]['header'] == '[Watcher — changed; not typed by the user]'
    assert 'Before:\n3 ffmpeg running' in door.told[0]['text']
    assert door.s.get_task(task['id']) is None                  # one report asked for: it has ended


def test_her_limits_are_hers(door):
    door.tool.execute('watcher_start', {'tool': 'probe', 'every': 1, 'minutes': 9999, 'reports': 9999})
    task = next(iter(door.s._tasks.values()))
    assert task['trigger_config']['every'] == watchers.EVERY_MIN
    assert task['trigger_config']['reports'] == watchers.HERS_REPORTS[1]
    assert watchers.until(task) - watchers._now() <= timedelta(minutes=watchers.HERS_MINUTES[1])


@pytest.mark.parametrize('setup, args, says', [
    ('private', {'tool': 'probe'}, 'this chat is private'),
    ('', {'tool': 'web_search'}, 'not one of your tools in this chat'),
    ('', {'tool': 'probe', 'params': '{oops'}, 'JSON object'),
    ('', {'tool': 'probe', 'when': 'contains'}, 'needs the text'),
    ('fails', {'tool': 'probe'}, 'the first look did not work'),
])
def test_what_cannot_be_watched_is_said_at_once_and_nothing_is_made(door, setup, args, says):
    door.private['now'] = setup == 'private'
    if setup == 'fails':
        door.fm.answers = [('no such file', False)]
    said, ok = door.tool.execute('watcher_start', args)
    assert not ok and says in said
    assert not door.s._tasks


def test_a_condition_already_met_is_answered_not_watched(door):
    door.fm.answers = ['build DONE']
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe', 'when': 'contains', 'text': 'done'})
    assert ok and 'already contains "done"' in said and not door.s._tasks


def test_she_has_a_cap_and_can_list_and_end_her_own(door, monkeypatch):
    monkeypatch.setattr(watchers, 'HERS_MAX', 2)
    door.tool.execute('watcher_start', {'tool': 'probe', 'params': '{"q": "first"}'})
    door.tool.execute('watcher_start', {'tool': 'probe', 'params': '{"q": "second"}'})
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe'})
    assert not ok and 'the most at once' in said
    _make(door)                                                 # the person's own: not hers to list or end
    listed, _ = door.tool.execute('watcher_list', {})
    assert listed.count('\n') == 2 and '"first"' in listed and '"second"' in listed
    first = next(t for t in door.s._tasks.values() if t['trigger_config']['params'] == {'q': 'first'})
    said, ok = door.tool.execute('watcher_stop', {'id': first['id'][:8]})
    assert ok and said.startswith('Ended:') and door.s.get_task(first['id']) is None
    assert '[' not in said                                      # its live words ("[watching]") are not said of one just ended
    said, ok = door.tool.execute('watcher_stop', {'id': 'zzzzzzzz'})
    assert not ok and 'No watcher of yours' in said
    assert len(door.s._tasks) == 2


def test_the_tools_own_text_holds_nothing_live(door):
    """Tool text is the front of every chat's prompt cache: no names, no counts, no clock in it."""
    text = json.dumps(door.tool.TOOLS)
    door.tool.execute('watcher_start', {'tool': 'probe'})
    assert json.dumps(door.tool.TOOLS) == text
    assert not hasattr(door.tool, 'get_tools')


# --- what two cold readings found (2026-12-24), each kept from coming back -------------------

def test_a_shell_tool_that_says_it_may_be_watched_can_be(rig):
    rig.sm.chats['desk']['_tools'] = ['run_command']
    task = rig.s.create_task({"name": "w", "type": "watch", "chat_target": "desk",
                              "trigger_config": {"tool": "run_command", "params": {"command": "tail -n 1 log"}}})
    _look(rig, task, 'line 1')
    assert rig.fm.calls and rig.fm.calls[0]['name'] == 'run_command'


def test_a_tool_that_began_to_write_is_not_run_by_a_watcher_made_before(rig):
    task = _make(rig)
    rig.fm.meta['probe'] = {'category': 'system', 'writes': True}
    rig.fm.calls.clear()
    rig.w.look_now(task['id'])
    assert rig.fm.calls == [] and 'does something each time it runs' in rig.w.status(task['id'])['words']


def test_the_text_to_look_for_is_kept_without_the_space_around_it(rig):
    task = _make(rig, when='contains', text='  DONE \n')
    assert task['trigger_config']['text'] == 'DONE'
    _look(rig, task, 'not yet', 'build DONE')
    assert len(rig.told) == 1


def test_a_watcher_an_api_key_made_is_paused_not_ended_when_its_chat_turns_private(rig):
    def make():
        token_perms.arrive({'id': 'key-7'})
        return _make(rig)
    task = contextvars.copy_context().run(make)
    _look(rig, task, 'a')
    rig.sm.chats['desk']['private_chat'] = True         # the store now says "no such chat" to what runs as the key
    rig.fm.calls.clear()
    rig.w.look_now(task['id'])
    assert rig.fm.calls == [] and rig.told == []
    assert rig.s.get_task(task['id'])['enabled'] is True
    assert rig.w.status(task['id'])['words'].startswith('paused')
    assert 'desk' not in json.dumps(rig.s._activity)
    rig.sm.chats['desk']['private_chat'] = False
    _look(rig, task, 'b')
    assert len(rig.told) == 1


def test_the_words_of_an_ended_watcher_never_name_its_chat(rig):
    task = _make(rig)
    rig.sm.chats['secret-diary'] = rig.sm.chats.pop('desk')
    rig.s._tasks[task['id']]['chat_target'] = 'gone-chat-name'
    rig.w.look_now(task['id'])
    assert rig.s.get_task(task['id'])['enabled'] is False
    assert 'gone-chat-name' not in json.dumps(rig.s._activity)


def test_hers_is_hers_only_when_her_tool_made_it(rig):
    task = rig.s.create_task({"name": "w", "type": "watch", "chat_target": "desk", "source": watchers.HERS,
                              "trigger_config": {"tool": "probe"}})
    assert task['source'] == ''


def test_a_look_takes_off_what_the_chats_own_turn_takes_off(rig, monkeypatch):
    task = _make(rig)
    seen = {}

    def fence(tools, chat, all_tools, level=None):
        seen['fence'] = chat
        return list(tools)

    def fire(name, event):
        seen['hook'] = (name, event.chat_name)
        event.tools = [t for t in event.tools if t['function']['name'] != 'probe']     # a story's scenario fence
    monkeypatch.setattr('core.documents.fence_tools', fence)
    monkeypatch.setattr('core.hooks.hook_runner.fire', fire)
    rig.fm.calls.clear()
    rig.w.look_now(task['id'])
    assert seen == {'fence': 'desk', 'hook': ('tools_filter', 'desk')}
    assert rig.fm.calls == [] and 'not among the tools' in rig.w.status(task['id'])['words']


def test_a_fence_that_cannot_be_asked_fails_the_look_closed(rig, monkeypatch):
    task = _make(rig)

    def fire(name, event):
        raise RuntimeError('the fence plugin broke')
    monkeypatch.setattr('core.hooks.hook_runner.fire', fire)
    rig.fm.calls.clear()
    rig.w.look_now(task['id'])
    assert rig.fm.calls == []
    assert rig.w.status(task['id'])['words'] == 'failing (1 in a row): the watcher itself failed (RuntimeError)'


def test_an_edit_while_a_look_is_in_flight_keeps_nothing_of_the_old_tool(rig):
    task = _make(rig)
    _look(rig, task, 'a')
    rig.fm.during = lambda: rig.s.update_task(task['id'], {'trigger_config': {'tool': 'probe', 'params': {'q': 2}}})
    rig.fm.answers = ['b']                              # a change, for the watcher it WAS
    rig.w.look_now(task['id'])
    rig.fm.during = None
    assert rig.told == []
    assert 'watch_state' not in rig.s.get_task(task['id'])
    assert rig.w.status(task['id'])['words'] == 'waiting for its first look'
    _look(rig, task, 'c')                               # the new watcher's first look: a baseline, not a report
    assert rig.told == []


def test_one_stopped_or_removed_while_it_looks_says_nothing_after(rig):
    task = _make(rig)
    _look(rig, task, 'a')
    rig.fm.during = lambda: rig.s.update_task(task['id'], {'enabled': False})
    rig.fm.answers = ['b']
    rig.w.look_now(task['id'])
    assert rig.told == []
    rig.s.update_task(task['id'], {'enabled': True})
    rig.fm.during = lambda: rig.s.delete_task(task['id'])
    rig.w.look_now(task['id'])
    assert rig.told == []


def test_moving_it_to_another_chat_forgets_what_it_saw(rig):
    task = _make(rig)
    _look(rig, task, 'a')
    rig.sm.chats['other'] = {'toolset': 'all'}
    rig.s.update_task(task['id'], {'chat_target': 'other'})
    assert 'watch_state' not in rig.s.get_task(task['id'])


def test_one_that_reports_all_hour_is_switched_off_and_says_so(rig, monkeypatch):
    monkeypatch.setattr(watchers, 'FLOOD_REPORTS', 3)
    task = _make(rig)
    _look(rig, task, 'start')
    for n in range(3):
        rig.w._live[task['id']].fired_at = 0.0
        rig.fm.answers = [f'uptime {n}']
        rig.w.look_now(task['id'])
    assert len(rig.told) == 3
    assert 'It goes on watching' in rig.told[1]['text']
    assert 'has been switched off: it has reported 3 times within an hour' in rig.told[2]['text']
    assert rig.s.get_task(task['id'])['enabled'] is False


def test_her_tools_first_look_is_not_followed_by_a_second_at_once(door):
    door.fm.answers = ['x']
    door.tool.execute('watcher_start', {'tool': 'probe', 'every': 40})
    task = next(iter(door.s._tasks.values()))
    assert door.w._live[task['id']].next_at > time.monotonic() + 30
    door.w.tick()
    time.sleep(0.05)
    assert len(door.fm.calls) == 1


def test_one_whose_end_has_come_is_ended_by_the_clock_even_when_every_look_hangs(rig):
    task = _hers(rig)
    _look(rig, task, 'quiet')
    for _ in range(watchers.LOOKS_AT_ONCE):
        rig.w._slots.acquire()                          # four tools that never came back
    live = rig.w._live[task['id']]
    live.looking, live.look_began = True, time.monotonic() - 900       # its own look among them
    assert rig.w.status(task['id'])['words'] == 'stuck: one look has been running for 15 min'
    rig.s._tasks[task['id']]['trigger_config']['until'] = (watchers._now() - timedelta(seconds=1)).isoformat()
    rig.w.tick()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and rig.s.get_task(task['id']) is not None:
        time.sleep(0.02)
    assert rig.s.get_task(task['id']) is None
    assert len(rig.told) == 1 and 'never met what it was waiting for' in rig.told[0]['text']


def test_when_looks_run_out_the_one_that_waited_longest_goes_first_and_the_rest_say_so(rig):
    first, second, third = _make(rig), _make(rig), _make(rig)
    rig.w.tick()
    now = time.monotonic()
    rig.w._live[first['id']].next_at = now - 1
    rig.w._live[second['id']].next_at = now - 30         # has waited longest
    rig.w._live[third['id']].next_at = now - 5
    for _ in range(watchers.LOOKS_AT_ONCE - 1):
        rig.w._slots.acquire()                          # one look left
    rig.fm.answers = ['a']
    rig.w.tick()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not rig.fm.calls:
        time.sleep(0.02)
    time.sleep(0.05)
    assert len(rig.fm.calls) == 1
    assert rig.w._live[second['id']].looks == 1
    assert rig.w.status(first['id'])['words'] == rig.w.status(third['id'])['words'] == 'waiting: every look is busy'


def test_a_fault_of_ours_in_a_look_shows_on_the_page(rig, monkeypatch):
    task = _make(rig)
    _look(rig, task, 'a')
    monkeypatch.setattr(watchers, 'mark', lambda text: (_ for _ in ()).throw(KeyError('boom')))
    rig.w.look_now(task['id'])
    assert rig.w.status(task['id'])['words'] == 'failing (1 in a row): the watcher itself failed (KeyError)'
    assert rig.w.status(task['id'])['looking'] is False


def test_look_now_says_no_for_one_that_is_off(rig):
    task = _make(rig)
    rig.s.update_task(task['id'], {'enabled': False})
    assert rig.s.run_task_now(task['id']) == {"success": False, "error": "It is switched off."}
    assert rig.fm.calls == []


def test_switched_on_again_after_its_end_it_stands_and_is_the_persons(rig):
    task = _hers(rig)
    past = (watchers._now() - timedelta(minutes=5)).isoformat()
    rig.s._tasks[task['id']]['trigger_config']['until'] = past
    rig.s._tasks[task['id']]['enabled'] = False
    rig.s.update_task(task['id'], {'enabled': True})
    kept = rig.s.get_task(task['id'])
    assert 'until' not in kept['trigger_config'] and kept['source'] == ''
    _look(rig, task, 'a')
    assert rig.told == [] and rig.s.get_task(task['id'])['enabled'] is True


def test_an_end_with_no_zone_is_on_the_persons_clock(rig):
    task = _make(rig, until='2031-01-01T10:00:00')
    assert watchers.until(task).tzinfo == watchers._now().tzinfo
    assert watchers.until(task).hour == 10


def test_a_huge_answer_is_compared_by_its_start_its_end_and_its_size(rig):
    big = 'A' * 900_000 + 'TAIL-1'
    said = watchers._said(big)
    assert len(said) < watchers.ANSWER_MAX + 200 and said.endswith('TAIL-1') and 'characters left out' in said
    assert watchers.mark(watchers._said(big)) != watchers.mark(watchers._said(big[:-1] + '2'))
    assert watchers.mark(watchers._said(big)) != watchers.mark(watchers._said('A' + big))      # longer in the middle
    task = _make(rig)
    _look(rig, task, big)
    assert len(rig.w._live[task['id']].before) < watchers.SHOWN_BEFORE + 100


def test_her_list_never_names_a_chat_that_is_private_now(door):
    door.sm.chats['diary'] = {'toolset': 'all'}
    door.tool.execute('watcher_start', {'tool': 'probe', 'params': '{"q": "desk one"}'})
    hidden = door.s.create_task({"name": "probe()", "type": "watch", "chat_target": "diary", "source": watchers.HERS,
                                 "trigger_config": {"tool": "probe", "params": {"q": "diary one"}}}, trusted=True)
    door.sm.chats['diary']['private_chat'] = True
    listed, ok = door.tool.execute('watcher_list', {})
    assert ok and 'desk one' in listed and 'diary' not in listed
    said, ok = door.tool.execute('watcher_stop', {'id': hidden['id'][:8]})
    assert not ok and 'No watcher of yours' in said and door.s.get_task(hidden['id']) is not None


def test_hers_whose_chat_is_private_at_its_end_goes_without_a_word(rig):
    task = _hers(rig)
    _look(rig, task, 'quiet')
    rig.sm.chats['desk']['private_chat'] = True
    rig.s._tasks[task['id']]['trigger_config']['until'] = (watchers._now() - timedelta(seconds=1)).isoformat()
    rig.w.look_now(task['id'])
    assert rig.told == [] and rig.s.get_task(task['id']) is None


# --- the watched tool's own arguments (2026-12-25: her first two watchers stood with none) ---------------

_STATUS = {'type': 'function', 'function': {'name': 'device_status', 'parameters': {
    'type': 'object', 'properties': {'device': {'type': 'string'}}, 'required': ['device']}}}
_INBOX = {'type': 'function', 'function': {'name': 'probe', 'parameters': {
    'type': 'object', 'properties': {'folder': {'type': 'string'}, 'count': {'type': 'integer'}}, 'required': []}}}


@pytest.mark.parametrize('params, says', [
    (None, "'device_status' needs device"),
    ({}, "'device_status' needs device"),
    ('', "'device_status' needs device"),
    ({'device': ''}, "'device_status' needs device"),
    ({'name': 'rover'}, "has no argument named name"),
])
def test_a_tool_is_not_watched_without_an_argument_it_needs(door, params, says):
    """device_status with no device answers with the whole device list and says it worked: a watcher
    on that waits for ever for a battery level that list never shows."""
    door.fm.all_possible_tools = [_STATUS]
    door.fm.answers = ['Devices (14): ...']
    args = {'tool': 'device_status'} if params is None else {'tool': 'device_status', 'params': params}
    said, ok = door.tool.execute('watcher_start', args)
    assert not ok and says in said and 'params={"device": "..."}' in said and 'device (needed)' in said
    assert not door.s._tasks and not door.fm.calls              # refused before the first look


def test_the_arguments_may_be_an_object_or_its_text_and_optional_ones_may_be_left_out(door):
    door.fm.all_possible_tools = [_STATUS, _INBOX]
    for params in ({'device': 'rover'}, '{"device": "rover"}'):
        said, ok = door.tool.execute('watcher_start', {'tool': 'device_status', 'params': params})
        assert ok, said
        assert door.fm.calls[-1]['args'] == {'device': 'rover'}
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe'})            # nothing needed: none is fine
    assert ok and 'probe({})' in said
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe', 'params': {'count': 5}})
    assert ok, said
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe', 'params': {'body': 'x'}})
    assert not ok and 'has no argument named body' in said and 'It takes: folder, count.' in said


def test_a_tool_that_declares_nothing_is_not_asked(door):
    """An MCP server's tool or an old plugin's may say nothing of what it takes: it is watched as given."""
    door.fm.all_possible_tools = [{'type': 'function', 'function': {'name': 'probe'}},
                                  {'type': 'function', 'function': {'name': 'device_status', 'parameters': {
                                      'type': 'object', 'additionalProperties': True, 'properties': {'a': {}}}}}]
    assert door.tool.execute('watcher_start', {'tool': 'probe', 'params': {'anything': 1}})[1]
    assert door.tool.execute('watcher_start', {'tool': 'device_status', 'params': {'anything': 1}})[1]


def test_the_page_is_refused_the_same_way_and_an_old_one_can_still_be_switched_off(rig):
    blank = _make(rig, tool='device_status')                    # made before the tool's arguments were asked
    rig.fm.all_possible_tools = [_STATUS]
    with pytest.raises(ValueError, match="needs device"):
        rig.s.create_task({"name": "w", "type": "watch", "chat_target": "desk",
                           "trigger_config": {"tool": "device_status", "params": {}}})
    with pytest.raises(ValueError, match="needs device"):
        rig.s.update_task(blank['id'], {"trigger_config": {**blank['trigger_config'], "every": 60}})
    assert rig.s.update_task(blank['id'], {"enabled": False})['enabled'] is False
    fixed = rig.s.update_task(blank['id'], {"trigger_config": {**blank['trigger_config'], "params": {"device": "rover"}}})
    assert fixed['trigger_config']['params'] == {'device': 'rover'}


def test_a_text_watch_says_where_the_text_is_looked_for(door):
    door.fm.answers = ['3 Ann  Lunch on Friday']
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe', 'when': 'contains', 'text': 'wasabitest'})
    assert ok and 'Only an answer like the one below is searched for "wasabitest"' in said
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe', 'params': {'q': 2}})
    assert ok and 'is searched for' not in said


# --- one reading of an answer (only), and a value to cross (above / below) --------------------------------

_READOUT = ("[{at} PM] rover - This rover - online (checked just now)\n  battery: {b}% (7.9 V)\n  volume: {v}%\n"
            "  storage: 12.1 GB free\nCan do: drive, speaker")


def _readout(b=82, v=36, at='7:24'):
    return _READOUT.format(b=b, v=v, at=at)


def test_only_one_reading_of_a_readout_is_watched(rig):
    """Asked about the battery, a watcher on the whole readout reports the volume."""
    task = _make(rig, only='Battery')
    assert task['trigger_config']['only'] == 'Battery'
    _look(rig, task, _readout(), _readout(v=50), _readout(v=50, at='7:31'))     # the volume and the clock moved
    assert rig.told == []
    _look(rig, task, _readout(b=81, v=50))
    said = rig.told[0]['text']
    assert 'probe({"q": 1}) [only "Battery"] changed' in said
    assert 'The part it watches says now:\nbattery: 81% (7.9 V)\nBefore:\nbattery: 82% (7.9 V)\nThe whole answer:' in said
    assert 'volume: 50%' in said                                # the whole answer is there too, below
    rig.w._live[task['id']].fired_at = 0.0
    _look(rig, task, 'rover - offline')                         # the line itself went: that is a change
    assert len(rig.told) == 2 and '(no line has it any more)' in rig.told[1]['text']


def test_only_narrows_contains_and_gone_too(rig):
    task = _make(rig, only='garage', when='contains', text='open')
    _look(rig, task, 'front-door: open\ngarage-door: closed')   # "open" is in the answer, not on its line
    assert rig.told == []
    _look(rig, task, 'front-door: closed\ngarage-door: OPEN')
    assert len(rig.told) == 1 and 'now contains "open"' in rig.told[0]['text']


def test_below_reports_when_the_reading_crosses_and_again_only_after_it_came_back(rig):
    task = _make(rig, only='battery', when='below', text='20%')
    assert task['trigger_config']['text'] == '20'               # kept as the number
    _look(rig, task, _readout(b=82), _readout(b=21), _readout(b=20))
    assert rig.told == []                                       # 20 is not below 20
    _look(rig, task, _readout(b=19))
    assert len(rig.told) == 1 and 'is below 20 (it reads 19)' in rig.told[0]['text']
    assert rig.told[0]['header'] == '[Watcher — is below 20 (it reads 19); not typed by the user]' \
        or 'below 20' in rig.told[0]['header']
    _look(rig, task, _readout(b=18), _readout(b=5))
    assert len(rig.told) == 1                                   # still below: said once
    rig.w._live[task['id']].fired_at = 0.0
    _look(rig, task, _readout(b=60), _readout(b=12))            # charged, and ran down again
    assert len(rig.told) == 2


def test_above_reads_the_number_after_the_word_and_a_decimal(rig):
    task = _make(rig, only='load', when='above', text='2.5')
    _look(rig, task, 'cpu 4 cores, load: 1.75 (5 min)', 'cpu 4 cores, load: 2.5 (5 min)')
    assert rig.told == []                                       # the 4 before the word is not the reading
    _look(rig, task, 'cpu 4 cores, load: 3.1 (5 min)')
    assert len(rig.told) == 1 and 'is above 2.5 (it reads 3.1)' in rig.told[0]['text']
    plain = _make(rig, when='below', text='3', params={'q': 2})                 # no `only`: the first number there is
    _look(rig, plain, '7 jobs waiting', '2 jobs waiting')
    assert len(rig.told) == 2


def test_no_number_to_read_is_a_failing_check_and_is_said(rig):
    task = _make(rig, only='battery', when='below', text='20')
    _look(rig, task, _readout(b=50))
    for _ in range(watchers.FAILS_TOLD):
        rig.fm.answers = ['rover - This rover - online\n  battery: unknown']
        rig.w.look_now(task['id'])
    assert len(rig.told) == 1 and 'its check is failing' in rig.told[0]['header']
    assert 'there is no number to read in the "battery" line' in rig.told[0]['text']


@pytest.mark.parametrize('config, says', [
    ({'when': 'below'}, "needs a number in text"),
    ({'when': 'above', 'text': 'low'}, "needs a number in text"),
    ({'when': 'sometimes'}, "changes / contains / gone / above / below"),
])
def test_a_value_to_cross_must_be_a_number(rig, config, says):
    with pytest.raises(ValueError, match=says):
        _make(rig, **config)


def test_changing_what_is_looked_at_starts_it_afresh(rig):
    task = _make(rig)
    _look(rig, task, _readout())
    assert rig.s.get_task(task['id']).get('watch_state')
    rig.s.update_task(task['id'], {"trigger_config": {**task['trigger_config'], "only": "battery"}})
    assert not rig.s.get_task(task['id']).get('watch_state')    # another watcher now: nothing seen yet


def test_she_is_told_what_part_it_looks_at_and_what_it_reads(door):
    door.fm.answers = [_readout()]
    said, ok = door.tool.execute('watcher_start', {'tool': 'probe', 'only': 'battery', 'when': 'below', 'text': '20'})
    assert ok, said
    assert 'when it reads below 20' in said and 'It reads 82 now.' in said
    assert 'The part it looks at:\nbattery: 82% (7.9 V)\nThe whole answer:\n' in said
    task = next(iter(door.s._tasks.values()))
    assert task['watch_state'] == {'seen': watchers.mark('battery: 82% (7.9 V)'), 'met': False}
    listed, _ = door.tool.execute('watcher_list', {})
    assert '[only "battery"]  below 20,' in listed


@pytest.mark.parametrize('answer, args, says, ok', [
    (_readout(), {'only': 'fuel'}, 'no line of the answer has "fuel" in it', False),
    ('rover - online\n  battery: unknown', {'only': 'battery', 'when': 'below', 'text': '20'},
     'there is no number to compare', False),
    (_readout(b=15), {'only': 'battery', 'when': 'below', 'text': '20'}, 'already reads 15, below 20,', True),
])
def test_a_watch_pointed_at_nothing_is_refused_in_words(door, answer, args, says, ok):
    door.fm.answers = [answer]
    said, was_ok = door.tool.execute('watcher_start', {'tool': 'probe', **args})
    assert says in said and was_ok is ok and said.startswith('Nothing is being watched')
    assert not door.s._tasks
