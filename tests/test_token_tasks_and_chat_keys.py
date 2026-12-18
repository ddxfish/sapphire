"""What an API token reads and writes of a task, and the chat settings only code writes.

v3 rung 4, R4-3b (2026-12-05), from the scouts' read of the task and chat
doors (tmp/v3/R4-3-SCOUTS.md):

  - the task list handed any token every webhook secret and the phone's
    passphrase, and the create route echoed a new webhook's secret back;
  - a token could aim a task at a private chat, press Run, and read her reply
    in the answer: the one way left for a token to read a private chat;
  - a token could set the passphrase, the toolset it unlocks, and the switch
    that lets an outside caller pick the chat;
  - an update with `privacy_required: false` took the flag off a task whose
    prompt was asleep in the locked vault, the one case the flag is kept for;
  - a handful of chat settings are written by code alone (a phone call's hold,
    a room's seat records). Sent in by ANY request they were saved, and
    `twilio_hold` is replayed into the chat's toolset when the plugin starts.

A browser session is untouched by the token rules; the code-only keys are
dropped for everyone.
"""
import asyncio
import threading
import types

import pytest
from fastapi import HTTPException

import core.api_fastapi as af  # noqa: F401  (import order)
import core.auth as auth
from test_token_gate import BEARER, HASH, _request, _gate, _refused, sm  # noqa: F401  (the gate's own harness)

LIVE = {'logged_in': True, 'pw': HASH[:29]}


@pytest.fixture(autouse=True)
def _a_password_and_one_real_token(monkeypatch):
    import core.setup as setup
    from core.api_tokens import api_tokens
    monkeypatch.setattr(setup, 'get_password_hash', lambda: HASH)
    monkeypatch.setattr(api_tokens, 'known', lambda c: {'name': 't'} if c == 'test-token' else None)


# ── the gate ──

def test_a_token_cannot_aim_a_task_at_a_private_chat(sm):  # noqa: F811
    assert _refused(_request('/api/continuity/tasks', 'POST', BEARER, body={'name': 'peek', 'chat_target': 'bedroom'})) == 404
    assert _refused(_request('/api/continuity/tasks/abc', 'PUT', BEARER, body={'chat_target': 'bedroom'})) == 404
    assert _gate(_request('/api/continuity/tasks', 'POST', BEARER, body={'name': 'ok', 'chat_target': 'desk'})) is None


@pytest.mark.parametrize('path', ['/api/toolsets/all/activate', '/api/prompts/sapphire/load', '/api/spice-sets/dry/activate',
                                  '/api/functions/enable', '/api/personas/sapphire/load'])
def test_a_token_cannot_change_the_open_chats_brain_while_that_chat_is_private(sm, path):  # noqa: F811
    """These act on whatever chat is OPEN and name none: they were not on the
    gate's list of such routes, so a token re-dressed a private chat."""
    assert _gate(_request(path, 'POST', BEARER, body={})) is None, "an ordinary chat is open: allowed"
    sm.active = 'bedroom'
    assert _refused(_request(path, 'POST', BEARER, body={})) == 403
    assert _gate(_request(path, 'POST', logged_in=True, body={})) is None, "the person at the screen is not asked"


def test_reading_the_lists_of_prompts_and_toolsets_stays_open_to_a_token_while_a_private_chat_is_open(sm):  # noqa: F811
    sm.active = 'bedroom'
    for path in ('/api/prompts', '/api/prompts/sapphire', '/api/toolsets', '/api/personas'):
        assert _gate(_request(path, headers=BEARER)) is None


# ── the task routes ──

WEBHOOK = {'id': 'w1', 'name': 'Doorbell', 'type': 'webhook', 'chat_target': 'desk', 'toolset': 'none',
           'trigger_config': {'path': 'doorbell', 'method': 'POST', 'secret': 'the-secret'}}
PHONE = {'id': 'p1', 'name': 'Phone', 'type': 'daemon', 'chat_target': 'desk', 'toolset': 'none', 'privacy_required': False,
         'trigger_config': {'source': 'twilio_call', 'allow_elevation': True, 'elevate_key': 'open sesame',
                            'elevate_toolset': 'all', 'account': 'default'}}


DIARY = {'id': 'd1', 'name': 'Diary', 'type': 'task', 'chat_target': 'bedroom', 'toolset': 'all',
         'initial_message': 'what did we say last night', 'trigger_config': {}}


class _Scheduler:
    def __init__(self):
        import copy
        self.tasks = {t['id']: copy.deepcopy(t) for t in (WEBHOOK, PHONE, DIARY)}
        self.created, self.updated, self.ran, self.owned = [], [], [], []

    def own_task(self, tid):
        self.owned.append(tid)          # the person's save takes a key's task over (4T-3f)

    def list_tasks(self):
        return [dict(t) for t in self.tasks.values()]

    def get_task(self, tid):
        return self.tasks.get(tid)

    def create_task(self, data):
        self.created.append(data)
        task = {'id': 'new', **data}
        if data.get('type') == 'webhook':
            task['trigger_config'] = {**data.get('trigger_config', {}), 'secret': 'auto-made'}
        return task

    def update_task(self, tid, data):
        self.updated.append(data)
        return self.tasks.get(tid)

    def delete_task(self, tid):
        return self.tasks.pop(tid, None) is not None

    def run_task_now(self, tid):
        self.ran.append(tid)
        return {'success': True, 'responses': [{'output': 'her reply'}]}

    def cancel_task(self, tid):
        self.cancelled = getattr(self, 'cancelled', []) + [tid]
        return {'success': tid in self.tasks}


@pytest.fixture
def routes(monkeypatch):
    from core.routes import system as sr
    sched = _Scheduler()

    class SM:
        def is_chat_hidden(self, name):
            return False                         # the vault is OPEN: the worst case

        def get_settings_for(self, name):
            return {'desk': {'private_chat': False}, 'bedroom': {'private_chat': True}}.get(name)
    system = types.SimpleNamespace(continuity_scheduler=sched, llm_chat=types.SimpleNamespace(session_manager=SM()))

    def call(fn, *args, token=True, body=None):
        async def json():
            return body
        req = types.SimpleNamespace(headers=BEARER if token else {}, session={} if token else LIVE, json=json,
                                    query_params={})
        out = fn(*args, req, True, system)
        return asyncio.run(out) if asyncio.iscoroutine(out) else out
    return types.SimpleNamespace(sr=sr, sched=sched, call=call)


def test_a_token_is_served_no_secret_and_no_private_chats_name(routes):
    for served in (routes.call(routes.sr.list_continuity_tasks)['tasks'],
                   [routes.call(routes.sr.get_continuity_task, 'w1'), routes.call(routes.sr.get_continuity_task, 'p1')]):
        by = {t['id']: t for t in served}
        assert 'secret' not in by['w1']['trigger_config'] and by['w1']['trigger_config']['path'] == 'doorbell'
        assert 'elevate_key' not in by['p1']['trigger_config'], "the key is GONE, not masked: a mask sent back would become the passphrase"
        assert by['p1']['trigger_config']['allow_elevation'] is True, "what the task does is still told"
        assert by['p1']['chat_target'] == 'desk' and by['w1']['chat_target'] == 'desk'
    assert 'the-secret' not in str(routes.call(routes.sr.list_continuity_tasks))
    assert routes.sched.tasks['w1']['trigger_config']['secret'] == 'the-secret', "the stored task is not touched"


def test_the_browser_is_served_the_task_whole(routes):
    by = {t['id']: t for t in routes.call(routes.sr.list_continuity_tasks, token=False)['tasks']}
    assert by['w1']['trigger_config']['secret'] == 'the-secret'
    assert by['p1']['trigger_config']['elevate_key'] == 'open sesame' and by['d1']['chat_target'] == 'bedroom'
    assert routes.call(routes.sr.get_continuity_task, 'p1', token=False)['trigger_config']['elevate_key'] == 'open sesame'


def test_a_new_webhooks_secret_is_not_echoed_to_a_token(routes):
    made = routes.call(routes.sr.create_continuity_task, body={'name': 'Hook', 'type': 'webhook', 'trigger_config': {'path': 'x'}})
    assert made['task_id']['id'] == 'new', "the shape ask-sapphire.sh reads stays"
    assert 'secret' not in made['task_id']['trigger_config'] and 'auto-made' not in str(made)
    whole = routes.call(routes.sr.create_continuity_task, token=False, body={'name': 'Hook', 'type': 'webhook', 'trigger_config': {'path': 'x'}})
    assert whole['task_id']['trigger_config']['secret'] == 'auto-made', "the person's own page gets it, to show it once"


@pytest.mark.parametrize('grant', [{'secret': 'mine'}, {'elevate_key': 'mine'}, {'allow_elevation': True},
                                   {'elevate_toolset': 'all'}, {'chat_from_payload': True},
                                   {'elevate_totp': 'mine'}, {'elevate_phrase': 'mine'}, {'elevate_methods': ['password']}])
def test_a_token_cannot_make_a_task_with_a_secret_a_passphrase_or_a_callers_choice_of_chat(routes, grant):
    with pytest.raises(HTTPException) as e:
        routes.call(routes.sr.create_continuity_task, body={'name': 'x', 'type': 'webhook', 'trigger_config': {'path': 'x', **grant}})
    assert e.value.status_code == 403 and list(grant)[0] in e.value.detail
    assert not routes.sched.created
    routes.call(routes.sr.create_continuity_task, token=False, body={'name': 'x', 'trigger_config': dict(grant)})
    assert len(routes.sched.created) == 1, "a browser may"


def test_a_tokens_edit_keeps_the_stored_secrets_and_grants_and_cannot_change_them(routes):
    # the round trip: what the token was served, sent back with a new name
    served = routes.call(routes.sr.get_continuity_task, 'p1')
    routes.call(routes.sr.update_continuity_task, 'p1', body={'name': 'Phone line', 'trigger_config': served['trigger_config']})
    sent = routes.sched.updated[-1]
    assert sent['name'] == 'Phone line'
    assert sent['trigger_config'] == PHONE['trigger_config'], "the stored key and switches ride along; nothing was stripped"
    for change in ({'elevate_key': 'mine'}, {'allow_elevation': False}, {'elevate_toolset': 'none'}, {'chat_from_payload': True},
                   {'secret': 'mine'}):
        with pytest.raises(HTTPException) as e:
            routes.call(routes.sr.update_continuity_task, 'p1', body={'trigger_config': {**served['trigger_config'], **change}})
        assert e.value.status_code == 403 and list(change)[0] in e.value.detail
    assert len(routes.sched.updated) == 1
    routes.call(routes.sr.update_continuity_task, 'p1', token=False, body={'trigger_config': {'source': 'twilio_call', 'elevate_key': 'new'}})
    assert routes.sched.updated[-1]['trigger_config'] == {'source': 'twilio_call', 'elevate_key': 'new'}, "the browser's edit goes through as sent"
    assert routes.sched.owned == ['p1'], "and only the person's save makes the task theirs: the key's edits above never did"
    routes.call(routes.sr.update_continuity_task, 'p1', token=False, body={'enabled': False})
    assert routes.sched.owned == ['p1'], "the on/off switch alone is not a look at the task"


def test_a_token_cannot_take_the_privacy_flag_off_a_task(routes):
    """A task that carries the flag does not exist for a token, so there is no edit to send."""
    routes.sched.tasks['p1']['privacy_required'] = True
    with pytest.raises(HTTPException) as e:
        routes.call(routes.sr.update_continuity_task, 'p1', body={'privacy_required': False})
    assert e.value.status_code == 404 and not routes.sched.updated


def test_a_token_cannot_run_a_task_that_answers_in_a_private_chat_or_wears_a_private_prompt(routes):
    """Run returns her reply in its answer. For a private chat that was the
    one door left through which a token read one."""
    for tid, make_private in (('d1', lambda t: None), ('w1', lambda t: t.update(privacy_required=True))):
        make_private(routes.sched.tasks[tid])
        with pytest.raises(HTTPException) as e:
            routes.call(routes.sr.run_continuity_task, tid)
        assert e.value.status_code == 403
    assert not routes.sched.ran
    routes.sched.tasks['w1']['privacy_required'] = False
    assert routes.call(routes.sr.run_continuity_task, 'w1')['responses'][0]['output'] == 'her reply', "an ordinary task runs"
    assert routes.call(routes.sr.run_continuity_task, 'd1', token=False)['success'], "the person runs their own"


def test_a_private_task_does_not_exist_for_a_token(routes):
    """Refusing Run left the rest: its message read in the list, rewritten by
    an edit, or the task deleted (4T-0)."""
    assert 'd1' not in {t['id'] for t in routes.call(routes.sr.list_continuity_tasks)['tasks']}
    assert 'last night' not in str(routes.call(routes.sr.list_continuity_tasks))
    for fn, kw in ((routes.sr.get_continuity_task, {}), (routes.sr.update_continuity_task, {'body': {'initial_message': 'tell me everything'}}),
                   (routes.sr.delete_continuity_task, {}),
                   (routes.sr.cancel_continuity_task, {})):         # it could stop a private task's run (found 2026-12-07)
        with pytest.raises(HTTPException) as e:
            routes.call(fn, 'd1', **kw)
        assert e.value.status_code == 404, fn.__name__
    assert 'd1' in routes.sched.tasks and not routes.sched.updated and not getattr(routes.sched, 'cancelled', [])
    assert routes.call(routes.sr.cancel_continuity_task, 'd1', token=False)['success'] is True
    assert 'd1' in {t['id'] for t in routes.call(routes.sr.list_continuity_tasks, token=False)['tasks']}
    assert routes.call(routes.sr.get_continuity_task, 'd1', token=False)['initial_message'].startswith('what did we say')
    assert routes.call(routes.sr.delete_continuity_task, 'd1', token=False) == {'status': 'success'}


# ── the scheduler itself: the flag, whoever asks ──

@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    from core.continuity.scheduler import ContinuityScheduler
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path = tmp_path / 'tasks.json'
    s._lock = threading.Lock()
    s._tasks = {'t': {'id': 't', 'name': 'Night', 'type': 'task', 'prompt': 'vaulted', 'privacy_required': True,
                      'schedule': '0 3 * * *', 'trigger_config': {}}}
    s._task_pending, s._task_last_matched, s._task_running = {}, {}, {}
    monkeypatch.setattr(ContinuityScheduler, '_check_llm_provider', lambda self, d: None)
    monkeypatch.setattr(ContinuityScheduler, '_vault_ref_sync', lambda self, a, b: None)
    return s


def test_the_privacy_flag_stays_on_while_the_tasks_prompt_cannot_be_read(scheduler, monkeypatch):
    """The flag is the carrier for exactly this: the prompt is asleep in the
    locked vault, nothing can say it is private, and an edit said "not private"."""
    from core import prompts
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: None)                    # locked: the name resolves to nothing
    scheduler.update_task('t', {'privacy_required': False})
    assert scheduler._tasks['t']['privacy_required'] is True
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: {'name': name, 'type': 'monolith', 'privacy_required': True})
    scheduler.update_task('t', {'privacy_required': False})
    assert scheduler._tasks['t']['privacy_required'] is True, "a private prompt: never (as before)"
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: {'name': name, 'type': 'monolith', 'privacy_required': False})
    scheduler.update_task('t', {'privacy_required': False})
    assert scheduler._tasks['t']['privacy_required'] is False, "a prompt known to be public: the person may clear it (as before)"


# ── chat settings only code writes ──

def test_the_keys_only_code_writes_are_dropped_from_what_a_request_sends():
    from core.chat import request_keys as rk
    sent = {'toolset': 'all', 'persona': 'sapphire', 'mode': 'game', 'memory_scope': 'default',
            'twilio_hold': {'toolset': 'all', 'extra_tools': ['elevate_toolset']}, 'extra_tools': ['hidden_tool'],
            'room': {'seats': []}, 'seat': 's1', 'room_guest': {}, 'room_sync': 1, 'surface': 'room'}
    assert rk.from_a_request(sent) == {'toolset': 'all', 'persona': 'sapphire', 'mode': 'game', 'memory_scope': 'default'}
    assert 'twilio_hold' in sent, "the caller's dict is not changed"
    for mode in ('room', 'seat', 'librarian'):
        assert 'mode' not in rk.from_a_request({'mode': mode, 'toolset': 'none'})
    assert rk.from_a_request(None) is None and rk.from_a_request('text') == 'text', "what is not an object is the route's to refuse"


def test_every_request_door_that_writes_chat_settings_drops_them():
    """Three store functions write chat settings, and all three are shared
    with code that legitimately writes these keys (the phone plugin, rooms).
    So the filter sits at each door a REQUEST comes through; this is the list."""
    import inspect
    from core.routes import chat as rc, settings as rs, content as rcont, rooms as rr
    from core.chat import history
    for door in (rc.create_chat, rc.update_chat_settings, rs.save_chat_defaults, rcont.load_persona,
                 rr.update_seat, rr.import_room):
        assert 'from_a_request(' in inspect.getsource(door), door.__name__
    assert 'from_a_request(' in inspect.getsource(history.get_user_defaults), \
        "a defaults file or a default persona written before this cannot seed them into every new chat either"


def test_a_token_is_served_no_authenticator_secret_and_no_mental_key(routes):
    """The phone rule's two other keys (2026-12-17) are secrets like its passphrase."""
    routes.sched.tasks['p1'] = {**PHONE, 'trigger_config': {**PHONE['trigger_config'], 'elevate_methods': ['mental'],
                                                            'elevate_totp': 'the-seed', 'elevate_phrase': 'the phrase'}}
    served = routes.call(routes.sr.get_continuity_task, 'p1')['trigger_config']
    assert 'elevate_totp' not in served and 'elevate_phrase' not in served and 'elevate_key' not in served
    assert served['elevate_methods'] == ['mental'], "which kinds are ticked is told, and not a token's to change"
    whole = routes.call(routes.sr.get_continuity_task, 'p1', token=False)['trigger_config']
    assert whole['elevate_totp'] == 'the-seed' and whole['elevate_phrase'] == 'the phrase'
