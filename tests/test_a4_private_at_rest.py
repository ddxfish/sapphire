"""2.18 stage A4: a private chat's words do not end up where every model, a plain
file or another site can read them.

Krem's two votes:
 1. `update_self` is refused in a private chat: her sheet is read by every
    model, cloud ones included (and the librarian's instructions likewise).
 2. a line the person sent into a private chat that is still WAITING when the
    vault locks is kept in the chat, as their row, unanswered. Written before
    the seal or not at all.
And what the Blue hunt found at rest or on a wire:
 3. a private run's failure text (a model server's error body echoes the
    request) reached the log, activity.json and a notification row;
 4. `memory_save_image` from a private chat (refused already: pinned here);
 5. a remote picture in her reply is fetched by the browser the moment it is
    drawn: the page draws one only where the server says the chat is not
    private (the renderer's own corpus: tests/js/inline-md.test.mjs);
 6. plain copies in this process's memory after the lock.
"""
import json
import threading
import time
from pathlib import Path

import pytest

import core.api_fastapi as api
import core.chat.history as hist
import core.prompt_vault as pv
import turn_rig
from turn_rig import PROVIDER_KEY
from core import log_safe
from core.chat import inbox
from core.chat.function_manager import scope_private

ROOT = Path(__file__).resolve().parent.parent
CANARY = 'zq-heron-41c7'
DIARY = 'diary'


@pytest.fixture
def private_turn():
    token = scope_private.set(True)
    yield
    scope_private.reset(token)


@pytest.fixture
def vaulted(tmp_path, monkeypatch):
    """The rig's app with an OPEN vault and a private chat DIARY; the pointer on the ordinary chat 'open'."""
    rig = turn_rig.Rig(tmp_path, monkeypatch)
    monkeypatch.setattr(pv, 'VAULT_PATH', tmp_path / 'prompt_vault.enc')
    monkeypatch.setattr(pv, 'REFS_PATH', tmp_path / 'vault_refs.json')
    monkeypatch.setattr(pv, '_N', 2 ** 10)
    monkeypatch.setattr(pv, '_publish', lambda action: None)
    monkeypatch.setattr(pv, '_audit_row', lambda event: None)
    pv.stop()
    pv._key = pv._salt = pv._data = None
    pv._refs, pv._refs_loaded = {}, False
    monkeypatch.setattr(hist, '_vault_sealed', lambda: pv.vault_exists() and not pv.vault_unlocked())
    monkeypatch.setattr(api, '_system', rig.system, raising=False)
    assert pv.setup("changeme")[0]
    assert rig.sm.create_chat(DIARY, {'llm_primary': PROVIDER_KEY})
    assert rig.sm.set_active_chat(DIARY)
    assert rig.sm.update_chat_settings({'private_chat': True}, expected_active=DIARY)
    rig.sm.add_user_message('the first line')
    rig.sm.add_assistant_final('the first answer')
    assert rig.sm.set_active_chat('open')
    yield rig
    pv.stop()
    pv._key = pv._salt = pv._data = None
    rig.close()


# ── 1. her sheet ──

def test_update_self_is_refused_in_a_private_chat_and_she_is_told_what_to_do(palace_store, private_turn, monkeypatch):
    from plugins.mindpalace.tools import self_tools
    pt, _goals, _db = palace_store
    monkeypatch.setattr(pt, '_get_current_scope', lambda: 'default')
    wrote = []
    monkeypatch.setattr(self_tools, 'write_section', lambda *a, **k: wrote.append(a) or ('written', True))
    out, ok = self_tools.execute('update_self', {'section': 'identity', 'content': f'my secret is {CANARY}'}, None)
    assert ok is False and wrote == []
    assert out == self_tools.PRIVATE_SHEET_MSG
    assert 'this chat is private' in out and 'every model' in out and 'Mind > Self' in out and 'ordinary chat' in out
    # the librarian's instructions are read by whatever model tends her memory at night: a rewrite is refused, a read is not
    out, ok = self_tools.execute('librarian_instructions', {'stage': 'dates', 'instructions': CANARY}, None)
    assert ok is False and out == self_tools.PRIVATE_CHARTER_MSG
    out, ok = self_tools.execute('librarian_instructions', {}, None)
    assert out != self_tools.PRIVATE_CHARTER_MSG


def test_an_ordinary_chat_and_the_persons_own_editor_still_write_the_sheet(palace_store, monkeypatch):
    from plugins.mindpalace.tools import self_tools
    pt, _goals, _db = palace_store
    monkeypatch.setattr(pt, '_get_current_scope', lambda: 'default')
    out, ok = self_tools.execute('update_self', {'section': 'identity', 'content': 'I like the sea.'}, None)
    assert ok, out
    token = scope_private.set(True)                 # the editor's route is the person, whatever chat is on screen
    try:
        out, ok = self_tools.write_section('default', 'identity', 'I like the sea and the pines.')
    finally:
        scope_private.reset(token)
    assert ok, out


# ── 2. a line waiting at the lock ──

def _waiting(chat, text, said, **kw):
    """A person's typed line as the web route queues it, in the lane, with no drainer running."""
    item = inbox.Item(run=lambda *a, **k: None, run_folded=lambda *a, **k: None, fold_key=kw.pop('fold_key', 'web'),
                      source=kw.pop('source', 'web'), lane=kw.pop('lane', 'now'), payload={'text': text}, **kw)
    item.on_drop = lambda why: said.append((item.drop_kind, why))
    item.private_at_put = True
    return item


def _lane(monkeypatch, chat, items):
    c = inbox._Chat(chat)
    c.alive = True                                  # no drainer is started for it
    for it in items:
        (c.now_q if it.lane == 'now' else c.later_q).append(it)
    monkeypatch.setitem(inbox._chats, (c.person, chat), c)
    return c


def test_a_line_waiting_in_a_private_chat_when_the_vault_locks_is_kept_in_it(vaulted, monkeypatch, tmp_path):
    rig, said = vaulted, []
    c = _lane(monkeypatch, DIARY, [_waiting(DIARY, f'and do not forget {CANARY}', said)])
    assert pv.lock() is True
    assert said == [('kept', 'The vault locked: your message was kept in the private chat, unanswered.')]
    assert not c.now_q
    # at rest it is the chat's own ciphertext: the words are in no file
    assert all(CANARY.encode() not in f.read_bytes() for f in tmp_path.rglob('*') if f.is_file())
    assert rig.sm.get_display_messages_for(DIARY) is None, "sealed"
    assert pv.unlock("changeme")[0]
    rows = [(m.get('role'), m.get('content')) for m in rig.sm.get_display_messages_for(DIARY)]
    assert rows[-1] == ('user', f'and do not forget {CANARY}') and rows[-2][0] == 'assistant', rows


def test_the_lock_writes_it_before_the_key_is_gone(monkeypatch):
    import inspect
    src = inspect.getsource(pv.lock)
    assert src.index('_stop_turns(held)') < src.index('_keep_queued_lines()') < src.index('_flush_active_chat()') \
        < src.index('_v().key = _v().salt = _v().data = None')


def test_only_a_persons_line_in_a_chat_that_is_private_now(monkeypatch):
    said, wrote = [], []
    private = {'diary': True, 'kitchen': False, 'gone': None}
    monkeypatch.setattr(inbox, '_chat_private', lambda chat: private[chat])
    monkeypatch.setattr(inbox, '_changed', lambda c: None)
    line = _waiting('diary', 'a typed line', said)
    spoken = inbox.Item(run=lambda *a, **k: None, text='a spoken line', source='satellite:den', lane='now')
    spoken.on_drop = lambda why: said.append((spoken.drop_kind, why))
    again = _waiting('diary', 'the line being regenerated', said, fold_key='')      # a regenerate: no NEW line of theirs
    report = inbox.Item(text='an agent reports', source='agent', lane='later')
    diary = _lane(monkeypatch, 'diary', [line, spoken, again, report])
    kitchen = _lane(monkeypatch, 'kitchen', [_waiting('kitchen', 'queued while it was private', said)])
    gone = _lane(monkeypatch, 'gone', [_waiting('gone', 'cannot be read', said)])
    n = inbox.keep_private_lines(lambda chat, text: wrote.append((chat, text)) or True, wait_s=0)
    assert n == 2 and wrote == [('diary', 'a typed line'), ('diary', 'a spoken line')]
    assert [k for k, _ in said] == ['kept', 'kept']
    assert list(diary.now_q) == [again] and list(diary.later_q) == [report], "a machine's item waits for the unlock, as ever"
    assert len(kitchen.now_q) == 1, "public now: what was queued while private is never written into a public chat"
    assert len(gone.now_q) == 1, "cannot tell = not written"


def test_a_line_that_could_not_be_written_is_left_to_be_refused_as_before(monkeypatch):
    said = []
    monkeypatch.setattr(inbox, '_chat_private', lambda chat: True)
    monkeypatch.setattr(inbox, '_changed', lambda c: None)
    item = _waiting('diary', 'a line', said)
    c = _lane(monkeypatch, 'diary', [item])
    assert inbox.keep_private_lines(lambda chat, text: False, wait_s=0) == 0
    assert inbox.keep_private_lines(lambda chat, text: 1 / 0, wait_s=0) == 0
    assert list(c.now_q) == [item] and said == []


def test_a_line_the_drainer_has_in_its_hand_is_waited_for(monkeypatch):
    said, wrote = [], []
    monkeypatch.setattr(inbox, '_chat_private', lambda chat: True)
    monkeypatch.setattr(inbox, '_changed', lambda c: None)
    item = _waiting('diary', 'bounced off the seal', said)
    c = _lane(monkeypatch, 'diary', [])
    c.in_hand = True                                # the drainer picked it and is meeting "sealing" right now
    threading.Timer(0.2, lambda: inbox._push_back(c, item)).start()
    began = time.monotonic()
    assert inbox.keep_private_lines(lambda chat, text: wrote.append(text) or True) == 1
    assert wrote == ['bounced off the seal'] and time.monotonic() - began < inbox.KEEP_WAIT_S
    assert c.in_hand is False
    # nothing in anybody's hand: the lock does not wait at all
    began = time.monotonic()
    assert inbox.keep_private_lines(lambda chat, text: True) == 0 and time.monotonic() - began < 0.2


def test_the_page_is_told_kept_and_does_not_put_the_words_back():
    route = (ROOT / 'core/routes/chat.py').read_text(encoding='utf-8')
    assert "_ticket_event(ticket, 'kept' if kept else 'dropped', why)" in route
    assert "kept=item.drop_kind == 'kept'" in route and "'kept': item.drop_kind == 'kept'" in route
    js = (ROOT / 'interfaces/web/static/handlers/send-handlers.js').read_text(encoding='utf-8')
    assert "else if (d.state === 'kept') ctl.kept();" in js
    assert "onQueuedDropped: (reason, kept) => kept ? ctl.kept() : ctl.dropped(reason)," in js
    kept = js[js.index('ctl.kept = () => {'):js.index('ctl.checkIn = () => {')]
    assert 'restoreDraft' not in kept and 'kept in the private chat' in kept
    # the phone's line: a kept line is not one of the drops it speaks about
    twilio = (ROOT / 'core/plugins/twilio-voice/daemon.py').read_text(encoding='utf-8')
    assert "if item.drop_kind in ('privacy', 'sealed', 'gone'):" in twilio


# ── 3. a private run's failure text ──

class _Sm:
    def __init__(self, private=(), hidden=()):
        self.private, self.hidden = set(private), set(hidden)

    def is_chat_hidden(self, chat):
        return chat in self.hidden

    def get_settings_for(self, chat):
        return {'private_chat': chat in self.private}


def _executor(monkeypatch, sm):
    from types import SimpleNamespace
    from core.continuity import executor as ex
    seen = []
    monkeypatch.setattr(ex, 'publish', lambda event, data=None, **k: seen.append(data))
    e = ex.ContinuityExecutor.__new__(ex.ContinuityExecutor)
    e.system = SimpleNamespace(llm_chat=SimpleNamespace(session_manager=sm))
    return e, seen


BODY = f'HTTP 400 from the model server: {{"error": "prompt too long", "prompt": "my secret is {CANARY}"}}'


@pytest.mark.parametrize('task', [
    {'id': 't1', 'name': 'Nightly', 'chat_target': DIARY},                      # answers in a private chat
    {'id': 't2', 'name': 'Sealed', 'chat_target': 'sealed-one'},                # ...or a sealed one
    {'id': 't3', 'name': 'Marked', 'privacy_required': True},                   # marked private, no chat
])
def test_a_private_tasks_failure_is_its_kind_only_in_all_three_plain_stores(monkeypatch, caplog, task):
    e, seen = _executor(monkeypatch, _Sm(private=[DIARY], hidden=['sealed-one']))
    result = {'errors': []}
    try:
        raise RuntimeError(BODY)
    except RuntimeError as err:
        with caplog.at_level('ERROR'):
            e._fail(result, task, 'Background task failed', err)
    everything = json.dumps(result) + json.dumps(seen) + caplog.text + ''.join(
        str(r.exc_info[1]) for r in caplog.records if r.exc_info)
    assert CANARY not in everything and 'prompt too long' not in everything
    assert result['errors'] == ['Background task failed: RuntimeError <words withheld: private chat>']
    assert seen == [{'task': task['name'], 'task_id': task['id'], 'error': 'RuntimeError <words withheld: private chat>'}]
    assert caplog.records[-1].exc_info[2] is not None, "the stack is still logged: where it failed, never what it said"


def test_an_ordinary_tasks_failure_says_what_it_always_said(monkeypatch, caplog):
    e, seen = _executor(monkeypatch, _Sm(private=[DIARY]))
    result = {'errors': []}
    try:
        raise RuntimeError(BODY)
    except RuntimeError as err:
        with caplog.at_level('ERROR'):
            e._fail(result, {'id': 't', 'name': 'Day', 'chat_target': 'kitchen'}, 'Background task failed', err)
    assert result['errors'] == [f'Background task failed: {BODY}'] and seen[0]['error'] == BODY and CANARY in caplog.text


def test_the_tasks_own_refusal_words_are_shown_whole(monkeypatch):
    """Why its chat cannot be reached, and what to do: our own sentences, never a model's text."""
    from core.continuity.executor import TaskRefused
    e, seen = _executor(monkeypatch, _Sm(hidden=['sealed-one']))
    result = {'errors': []}
    e._fail(result, {'id': 't2', 'name': 'Sealed', 'chat_target': 'sealed-one'}, 'Persistent chat task failed',
            TaskRefused('its chat is sealed: unlock the vault. Task refused.'))
    assert result['errors'] == ['Persistent chat task failed: its chat is sealed: unlock the vault. Task refused.']
    assert issubclass(TaskRefused, ValueError)


def test_the_other_failure_writers_of_a_task_ask_too():
    src = (ROOT / 'core/continuity/executor.py').read_text(encoding='utf-8')
    assert "private = not isinstance(e, TaskRefused) and self._private_run(task, result)" in src      # its chat could not be resolved
    plugin = src[src.index("Plugin task '{task.get('name')}' failed"):][:400]
    assert 'exc_info=log_safe.exc(e, private=private)' in plugin and 'result["errors"].append(shown)' in plugin
    # (the 8th, 2.18: a task with no chat that ended with no answer says so; its words are the engine's own
    #  reason, as on the lane with a chat, never her text)
    assert src.count('publish(Events.CONTINUITY_TASK_ERROR') == 8


def test_the_drainers_hand_is_empty_the_moment_a_run_is_over():
    """It stayed 'in hand' until the next sweep: every lock after a private turn waited a second and a half."""
    import inspect
    loop = inspect.getsource(inbox._drain_loop)
    assert loop.count('c.in_hand = False') == 4 and loop.index('_run(c, picked)') < loop.rindex('c.in_hand = False')


def test_a_task_whose_privacy_cannot_be_read_is_private(monkeypatch):
    class Broken:
        def is_chat_hidden(self, chat):
            raise OSError('database is locked')
    e, _ = _executor(monkeypatch, Broken())
    assert e._private_run({'chat_target': 'anything'}) is True
    assert e._private_run({}, {'private': True}) is True and e._private_run({}) is False


def test_the_schedulers_own_catch_alls_ask_the_task(monkeypatch):
    from core import notify
    from core.continuity.scheduler import ContinuityScheduler as S
    monkeypatch.setattr(notify, 'kept_task', lambda task_id, owner=None: task_id == 'private-one')
    err = RuntimeError(BODY)
    words, trace = S._failure('private-one', err)
    assert CANARY not in words and words.startswith('RuntimeError') and trace is not True and CANARY not in str(trace[1])
    assert S._failure('ordinary', err) == (BODY, True)
    monkeypatch.setattr(notify, 'kept_task', lambda *a, **k: 1 / 0)
    assert CANARY not in S._failure('anything', err)[0], "cannot tell = private"
    src = (ROOT / 'core/continuity/scheduler.py').read_text(encoding='utf-8')
    assert src.count('"exception": words}') == 3 and '"exception": str(e)' not in src


def test_log_safe_takes_the_callers_word_outside_a_turn():
    err = RuntimeError(BODY)
    assert log_safe.err(err, private=False) == BODY and log_safe.exc(err, private=False) is True
    assert CANARY not in log_safe.err(err, private=True) and log_safe.exc(err, private=True)[0] is Exception
    assert log_safe.err(err) == BODY, "nobody said, and this is no private turn"
    token = scope_private.set(True)
    try:
        assert CANARY not in log_safe.err(err) and log_safe.err(err, private=False) == BODY
    finally:
        scope_private.reset(token)


def test_a_private_agents_failure_row_is_its_kind_only(monkeypatch):
    from types import SimpleNamespace
    from core.agents import engine
    m = engine.AgentManager.__new__(engine.AgentManager)
    monkeypatch.setattr(engine.AgentManager, '_chat_private', staticmethod(lambda chat: chat == DIARY))
    agent = lambda **kw: SimpleNamespace(error=BODY, error_kind='RuntimeError', privacy=False, chat='kitchen', **kw)
    assert m._failure_words(agent(), 'failed', 300) == engine._short(BODY, 300)
    for private in (SimpleNamespace(error=BODY, error_kind='RuntimeError', privacy=True, chat='kitchen'),
                    SimpleNamespace(error=BODY, error_kind='RuntimeError', privacy=False, chat=DIARY)):
        words = m._failure_words(private, 'failed', 300)
        assert CANARY not in words and words == 'RuntimeError (the details are in its private chat)'
    chatless = SimpleNamespace(error=BODY, error_kind='RuntimeError', privacy=False, chat=None)
    assert CANARY in m._failure_words(chatless, 'failed', 300), "an ordinary agent with no chat is no private one"
    src = (ROOT / 'core/agents/engine.py').read_text(encoding='utf-8')
    assert src.count('self._failure_words(agent, status,') == 2, "the notification row and the bus event"
    base = (ROOT / 'core/agents/base.py').read_text(encoding='utf-8')
    assert "exc_info=log_safe.exc(e, private=private)" in base and "self.error_kind = type(e).__name__" in base
    assert "private = private or bool(self.chat and AgentManager._chat_private(self.chat))" in base, \
        "its log line asks the chat as it is NOW, as its row does"


# ── 4. a picture saved to memory from a private chat ──

def test_memory_save_image_is_refused_in_a_private_chat(private_turn):
    from core.chat.function_manager import FunctionManager
    from plugins.mindpalace.tools import library_tools
    tool = next(t for t in library_tools.TOOLS if t['function']['name'] == 'memory_save_image')
    assert tool['is_local'] is False, "it can fetch a URL, and it writes a plain copy into the library"
    fm = FunctionManager.__new__(FunctionManager)
    fm._is_local_map = {'memory_save_image': tool['is_local'], 'memory_view_image': True}
    allowed, why = fm._check_privacy_allowed('memory_save_image')
    assert allowed is False and 'private chat' in why
    assert fm._check_privacy_allowed('memory_view_image') == (True, None)


# ── 5. a remote picture ──

def test_the_history_answer_says_whether_the_chat_is_private_and_the_page_obeys():
    route = (ROOT / 'core/routes/chat.py').read_text(encoding='utf-8')
    body = route[route.index('async def get_history('):route.index('    # F2 latch')]
    assert body.count('chat_private = True') == 2, "cannot tell = private, on both branches"
    assert '_private = chat_private = bool(_cs.get("private_chat"))' in body and '"private": chat_private,' in body
    # ANY history answer may close remote pictures; only the painter, after its own
    # "is this the chat on screen" guard, may open them (a late answer of another chat
    # used to switch them back on over a private chat: the re-check scout)
    apijs = (ROOT / 'interfaces/web/static/api.js').read_text(encoding='utf-8')
    assert "const isPrivate = response?.private !== false;" in apijs and "if (isPrivate) remoteImages(false);" in apijs
    # (the second: a chat being made private closes them at once, api.updateChatSettings)
    assert apijs.count('remoteImages(') == 2 == apijs.count('remoteImages(false)'), "the shared fetch never opens them"
    chatjs = (ROOT / 'interfaces/web/static/chat.js').read_text(encoding='utf-8')
    paint = chatjs[chatjs.index('await api.fetchHistoryFull();'):]
    assert paint.index('if (seq !== _histPaintSeq)') < paint.index('returnedChat !== expectedChat') \
        < paint.index('remoteImages(chatPrivate === false);')
    assert chatjs.count('remoteImages(') == 1
    gallery = (ROOT / 'interfaces/web/static/shared/gallery-marker.js').read_text(encoding='utf-8')
    assert '(u.startsWith(PROXY) && remoteAllowed())' in gallery, "a proxied tile is a remote picture too"
    md = (ROOT / 'interfaces/web/static/shared/inline-md.js').read_text(encoding='utf-8')
    assert 'let remoteOk = false;' in md and 'remoteOk = ok === true;' in md
    csp = (ROOT / 'core/api_fastapi.py').read_text(encoding='utf-8')
    assert "img-src 'self' data: blob: https:;" in csp, "the header cannot tell chats apart: the renderer is the gate"


def test_the_history_route_answers_private_for_real(vaulted):
    from fastapi.testclient import TestClient
    from core import setup as core_setup
    client = TestClient(api.app)
    api.app.dependency_overrides[api.require_login] = lambda: 'tester'
    try:
        assert client.get('/api/history').json()['private'] is False
        assert client.get(f'/api/history?chat={DIARY}').json()['private'] is True
        assert vaulted.sm.set_active_chat(DIARY)
        assert client.get('/api/history').json()['private'] is True
    finally:
        api.app.dependency_overrides.pop(api.require_login, None)


# ── 6. after the lock ──

def test_the_token_counters_cache_is_emptied_at_the_lock(vaulted):
    hist._count_tokens_cached(f'my secret is {CANARY}')
    assert hist._count_tokens_cached.cache_info().currsize >= 1
    assert pv.lock() is True
    assert hist._count_tokens_cached.cache_info().currsize == 0


def test_a_private_chats_finished_ticket_and_what_she_was_shown_are_let_go(vaulted, monkeypatch):
    from core import perception
    from core.routes import chat as routes
    ring = object()
    monkeypatch.setitem(routes._TICKETS, 'aaaa1111', {'person': None, 'chat': DIARY, 'item': None, 'started': None,
                                                     'turn': ring, 'ended': time.monotonic()})
    monkeypatch.setitem(routes._TICKETS, 'bbbb2222', {'person': None, 'chat': 'open', 'item': None, 'started': None,
                                                     'turn': ring, 'ended': time.monotonic()})
    monkeypatch.setitem(perception._inbox, ('p', DIARY), {'frames': [], 'text': CANARY, 'source': 'cam', 'at': time.time()})
    monkeypatch.setitem(perception._inbox, ('p', 'open'), {'frames': [], 'text': 'a cat', 'source': 'cam', 'at': time.time()})
    assert pv.lock() is True
    assert routes._TICKETS['aaaa1111']['turn'] is None and routes._TICKETS['bbbb2222']['turn'] is ring
    assert ('p', DIARY) not in perception._inbox and ('p', 'open') in perception._inbox


def test_a_private_chats_compact_job_says_nothing_while_the_vault_is_locked(monkeypatch):
    from core.chat import compress
    job = {'running': False, 'done': True, 'ok': False, 'chat': DIARY, 'progress': 'day 3 of 9',
           'error': 'RuntimeError <words withheld: private chat>', 'result': {'chat': DIARY}, 'mode': 'daily'}
    monkeypatch.setattr(compress, '_job', dict(job))
    monkeypatch.setattr(compress, '_job_owner', None)
    monkeypatch.setattr(compress, '_job_private', True)
    monkeypatch.setattr(compress, '_sealed', lambda: False)
    assert compress.get_job_status() == job, "unlocked: the person's own job, whole"
    monkeypatch.setattr(compress, '_sealed', lambda: True)
    assert compress.get_job_status() == {'running': False, 'done': True, 'ok': False, 'mode': 'daily'}
    monkeypatch.setattr(compress, '_job_private', False)
    assert compress.get_job_status() == job, "an ordinary chat's job is not the vault's business"
