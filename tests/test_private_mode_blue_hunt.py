"""Private mode: the Blue hunt of 2026-12-08 (six Opus scouts, two Fable, and a
live walk on dev) before v3 rung 4 went to the real install.

The contract is docs/PRIVACY.md. None of what is pinned here came from rung
4: each is an older gap in private mode that the hunt found. Wave P1 is the
set that only ADDS a refusal: a tool that was flagged local and reached out,
a by-name door that asked "is the vault locked" where it had to ask "is this
chat private", words that named a sealed chat.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def private_turn():
    """A private chat's turn is running (the ContextVar every gate reads)."""
    from core.chat.function_manager import scope_private
    token = scope_private.set(True)
    yield
    scope_private.reset(token)


# ── her reset tool, by name ──

class _Store:
    def __init__(self, private, own='default'):
        self.private, self.own, self.cleared = private, own, []

    def read_chat_settings(self, name):
        return {'private_chat': name in self.private}

    def _effective_chat_name(self):
        return self.own

    def get_active_chat_name(self):
        return self.own

    def clear_chat(self, name):
        self.cleared.append(name)
        return True


def _reset(monkeypatch, store, name):
    from functions import meta
    monkeypatch.setattr(meta, '_system', lambda: SimpleNamespace(
        llm_chat=SimpleNamespace(session_manager=store), _conversation_manager=None))
    return meta._reset_chat({'reason': 'tidying', 'chat_name': name})


def test_her_reset_tool_cannot_wipe_a_private_chat_from_another_chat(monkeypatch):
    """With the vault unlocked the by-name clear asked only "is it sealed": a
    turn in an ordinary chat (a cloud model, a task, a satellite, a key's
    tool) wiped a private chat's whole history, and "reset" against "doesn't
    exist" told that turn which private names exist."""
    store = _Store(private={'diary'})
    text, ok = _reset(monkeypatch, store, 'diary')
    assert ok is False and store.cleared == []
    assert text == "Couldn't reset 'diary' — it doesn't exist (or is sealed in a locked vault)."
    text, ok = _reset(monkeypatch, store, 'shopping')               # an ordinary chat: as before
    assert ok is True and store.cleared == ['shopping']


def test_a_private_chat_may_still_reset_itself_by_name(monkeypatch):
    store = _Store(private={'diary'}, own='diary')
    text, ok = _reset(monkeypatch, store, 'diary')
    assert ok is True and store.cleared == ['diary']


def test_a_chat_that_cannot_be_read_is_not_reset(monkeypatch):
    store = _Store(private=set())
    store.read_chat_settings = lambda name: (_ for _ in ()).throw(RuntimeError('database is locked'))
    text, ok = _reset(monkeypatch, store, 'diary')
    assert ok is False and store.cleared == []


# ── the status plugin ──

def test_the_status_plugin_is_closed_to_a_key_while_the_open_chat_is_private():
    """Its page answers about the OPEN chat: the chat's name, the vault
    prompt's name, persona, model, scopes, toolset. It was not on the list of
    routes a key is refused while that chat is private."""
    import json
    from core import auth
    assert '/api/plugin/status' in auth._POINTER_ROUTES
    routes = json.loads((ROOT / 'core/plugins/status/plugin.json').read_text(encoding='utf-8'))
    logs = [r for r in json.dumps(routes).split('{') if '"path": "logs"' in r]
    assert logs and '"browser": true' in logs[0], "the log file (chat names) is read from a signed-in browser only"


# ── memory marks ──

def test_words_rewritten_in_a_private_chat_keep_the_private_mark():
    """An edit restamps who wrote the row and dropped `chat` with the rest: a
    row born in an ordinary chat and rewritten in a private one kept its
    public mark, and a later switch to a far embedder sent the new words out."""
    from plugins.mindpalace.tools import metadata
    old = {'chat': 'default', 'model': 'cloud-1'}
    out = metadata.merge_derived(old, {'chat': '__private__', 'model': 'local-1'})
    assert out['chat'] == '__private__' and out['edited_by'] == 'local-1'
    out = metadata.merge_derived({'chat': 'default', 'model': 'cloud-1'}, {'chat': 'other', 'model': 'cloud-2'})
    assert out['chat'] == 'default', "an ordinary edit still leaves who wrote it alone"
    out = metadata.merge_derived({'chat': '__private__'}, {'chat': 'default', 'model': 'cloud-2'})
    assert out['chat'] == '__private__', "one way: an edit from an ordinary chat never takes the mark off"


def test_a_goal_retitled_in_a_private_chat_is_marked_before_its_vector_is_dropped(private_turn):
    from plugins.mindpalace.tools import palace_tools as pt
    assert pt.in_private_turn() is True
    src = (ROOT / 'core/plugins/mindpalace/tools/goal_tools.py').read_text(encoding='utf-8')
    body = src.split('def _update')[1] if 'def _update' in src else src
    mark = "if any(v is not None for v in (title, description, instructions)) and pt.in_private_turn():\n            meta['chat'] = pt.PRIVATE_CHAT\n        _write_meta(cursor, pt, g['id'], meta, importance)"
    assert mark in src, "the mark is written with the same meta write that follows the retitle"


def test_outside_a_private_turn_nothing_is_marked():
    from plugins.mindpalace.tools import palace_tools as pt
    assert pt.in_private_turn() is False


# ── tools that said they were local ──

def test_a_private_chat_does_not_act_on_devices(private_turn):
    """`device_action` is flagged local and nothing in the engine or a driver
    asked: `say` put a private chat's words on every speaker, the phone sent
    them as a text message, another Sapphire's `ask` put them in a chat on
    another computer. Refused before any device is looked up."""
    from core.devices import engine
    for args in (('kitchen', 'speaker', 'say', 'the private words'), ('all', 'speaker', 'say', 'x'),
                 ('phone', 'sms', 'send', '555|x'), ('blue', 'chat', 'ask', 'x')):
        assert engine.run(*args) == (engine.PRIVATE_MSG, False)
    assert 'ordinary chat' in engine.PRIVATE_MSG


def test_the_person_at_the_devices_page_is_not_refused(private_turn, monkeypatch):
    from core.devices import engine
    monkeypatch.setattr(engine, '_usable', lambda device_id: (_ for _ in ()).throw(engine.DeviceError('no such device')))
    assert engine.run('kitchen', 'speaker', 'say', 'x', owner=True) == ('no such device', False)


def test_ssh_and_the_image_server_are_local_only_on_this_network(private_turn, monkeypatch):
    from plugins.ssh.tools import ssh_tool
    monkeypatch.setattr(ssh_tool.subprocess, 'run', lambda cmd, **kw: SimpleNamespace(
        returncode=0, stdout=f"hostname {cmd[-1]}\nproxyjump none\n"))          # ssh's own config: no alias
    assert ssh_tool._private_and_far({'host': 'vps.example.com'}) is True
    assert ssh_tool._private_and_far({'host': '192.168.1.20'}) is False
    assert ssh_tool._private_and_far({'host': 'pi'}) is False
    assert ssh_tool._private_and_far({}) is True, "an address that cannot be judged is far"
    sd = (ROOT / 'core/plugins/sd-server/tools/zimage_tools.py').read_text(encoding='utf-8')
    assert "if _private_and_far(api_url):" in sd and "net.classify(urlsplit(str(api_url)).hostname or '') == 'wan'" in sd


def test_outside_a_private_chat_ssh_goes_anywhere_as_before():
    from plugins.ssh.tools import ssh_tool
    assert ssh_tool._private_and_far({'host': 'vps.example.com'}) is False


def test_an_alarm_is_not_set_from_a_private_chat(private_turn):
    """An alarm is a scheduled task: its name is stored unencrypted, shown on
    the Schedule page while the vault is locked, and put in a notification
    row when it fires. `schedule_task` was refused there; this was the side door."""
    import plugins.clock.tools.clock_tools as clock
    text, ok = clock._set_alarm({'name': 'call the clinic'})
    assert ok is False and 'this chat is private' in text and 'call the clinic' not in text


# ── a sealed chat's name ──

def test_a_task_whose_chat_cannot_be_made_is_refused_without_naming_it():
    """A task aimed at a private chat, fired while the vault is locked, failed
    with the chat's NAME in its words: they went to the task-error event (every
    tab, a key's stream), a stored notification row ("rows never carry a chat
    name") and the activity file, each time it fired. Found live on dev."""
    from core.continuity.executor import ContinuityExecutor
    ex = ContinuityExecutor.__new__(ContinuityExecutor)
    ex.system = SimpleNamespace(llm_chat=SimpleNamespace(session_manager=SimpleNamespace(
        list_chat_files=lambda: [], create_chat=lambda name: False)))
    with pytest.raises(ValueError) as e:
        ex._resolve_target_chat({'chat_target': 'my-diary'})
    assert 'my-diary' not in str(e.value) and 'my_diary' not in str(e.value)
    assert 'sealed in the locked vault' in str(e.value)


def test_a_failed_task_is_one_row_under_its_own_name(monkeypatch):
    """The scheduler's activity event says `task_name`, the executor's says
    `task`: every failure also posted 'Task "Unknown" failed'."""
    from core import notify
    rows = []
    monkeypatch.setattr(notify, 'notify', lambda title, level, body, **kw: rows.append((title, body, kw.get('key'))))
    ev = lambda data: type('E', (dict,), {'owner': None})(data=data)
    notify._on_task_error(ev({'task': 'Morning', 'error': 'no local model'}))
    notify._on_task_error(ev({'task_name': 'Morning', 'status': 'error', 'details': {'errors': ['Task failed: no local model']}}))
    notify._on_task_error(ev({'task_name': 'Morning', 'details': {'exception': 'boom'}}))
    assert rows == [('Task "Morning" failed', 'no local model', 'task:Morning'),      # the executor's event is the row;
                    ('Task "Morning" failed', 'boom', 'task:Morning')]               # the scheduler's echo of it posts nothing,
                                                                                      # and what only the scheduler saw is its own row


# ── the re-check of wave P1 (an Opus scout on the fixes themselves) ──

def test_a_chat_whose_settings_cannot_be_read_is_not_reset_either(monkeypatch):
    """The store's reader logs its own errors and answers None: the tool took
    that for "not private" and went on to the by-name clear."""
    store = _Store(private=set())
    store.read_chat_settings = lambda name: None
    text, ok = _reset(monkeypatch, store, 'diary')
    assert ok is False and store.cleared == [] and "doesn't exist" in text


def test_the_failed_task_row_takes_no_words_from_the_schedulers_echo(monkeypatch):
    """The scheduler's activity entry repeats the executor's errors, and those
    can be an inbox refusal that names its chat ("Her inbox for 'X' is full"):
    rows never carry a chat name. The executor's own event is the row."""
    from core import notify
    rows = []
    monkeypatch.setattr(notify, 'notify', lambda title, level, body, **kw: rows.append((title, body)))
    ev = lambda data: type('E', (dict,), {'owner': None})(data=data)
    notify._on_task_error(ev({'task_name': 'Morning', 'details': {'errors': ["Persistent chat task refused: Her inbox for 'diary' is full"]}}))
    assert rows == []
    notify._on_task_error(ev({'task_name': 'Morning', 'details': {'exception': 'boom'}}))
    assert rows == [('Task "Morning" failed', 'boom')]


def test_what_the_librarian_writes_in_a_private_turn_is_marked(private_turn):
    src = (ROOT / 'core/plugins/mindpalace/tools/librarian_tools.py').read_text(encoding='utf-8')
    assert "src_ids).fetchone() is not None \\\n            or pt.in_private_turn():" in src


def test_an_ordinary_turn_is_not_told_a_private_chats_playthrough():
    src = (ROOT / 'core/plugins/game-room/tools/story_info.py').read_text(encoding='utf-8')
    assert "return not isinstance(s, dict) or bool(s.get('private_chat'))" in src
    assert src.index("if chat == active_chat:") < src.index("return not isinstance(s, dict) or bool(s.get('private_chat'))")


def test_an_image_is_not_fetched_from_the_web_in_a_private_chat(private_turn, monkeypatch):
    """A tool that takes an image by address is flagged local when all it does
    is read a picture. The meme tool fetched any web address from a private chat."""
    from core import images
    fetched = []
    monkeypatch.setattr(images, '_fetch', lambda url: fetched.append(url) or 'bytes')
    with pytest.raises(images.ImageError, match='already here'):
        images.resolve('https://pics.example.com/cat.png?q=the+private+words')
    assert fetched == []
    assert images.resolve('http://192.168.1.30/snapshot.jpg') == 'bytes', "a camera on this network is here"


def test_outside_a_private_chat_an_image_is_fetched_as_before(monkeypatch):
    from core import images
    monkeypatch.setattr(images, '_fetch', lambda url: 'bytes')
    assert images.resolve('https://pics.example.com/cat.png') == 'bytes'


def test_ssh_asks_ssh_itself_where_a_short_name_goes(private_turn, monkeypatch):
    """A short name reads as "this network", and ssh's own config may alias it
    to any host or route it through a jump host."""
    from plugins.ssh.tools import ssh_tool
    said = {}
    def run(cmd, **kw):
        assert cmd[:3] == ['ssh', '-G', '--']
        return SimpleNamespace(returncode=said.get('rc', 0), stdout=said['out'])
    monkeypatch.setattr(ssh_tool.subprocess, 'run', run)
    said['out'] = "hostname 8.8.8.8\nproxyjump none\n"
    assert ssh_tool._private_and_far({'host': 'prod', 'user': 'me'}) is True
    said['out'] = "hostname 192.168.1.40\nproxyjump bastion.example.com\n"
    assert ssh_tool._private_and_far({'host': 'prod', 'user': 'me'}) is True
    said['out'] = "hostname 192.168.1.40\nproxyjump none\nproxycommand none\n"
    assert ssh_tool._private_and_far({'host': 'prod', 'user': 'me'}) is False
    said['rc'] = 255
    assert ssh_tool._private_and_far({'host': 'prod', 'user': 'me'}) is True



# ── wave P3: a scheduled task while the person is in private mode (Krem's own fear) ──

def _chatless_run(monkeypatch, task, live_private, reply="the vault persona's reply"):
    """One run of the chatless task lane with a stand-in turn: (result,
    what the carrier was built with, every delivery the lane made)."""
    import threading
    import core.continuity.execution_context as ec
    from core.continuity.executor import ContinuityExecutor

    class _Ctx:
        cancelled = False

        def __init__(self, fm, engine, task_settings, **kw):
            self._prompt_privacy_required = live_private       # what _build_prompt found: stored OR the prompt's own, live

        def run(self, msg, images=None):
            return reply

    monkeypatch.setattr(ec, 'ExecutionContext', _Ctx)
    carrier, out = [], []
    sm = SimpleNamespace(make_ephemeral_override=lambda ts, privacy_required=False: carrier.append(privacy_required) or {})
    ex = ContinuityExecutor.__new__(ContinuityExecutor)
    ex.system = SimpleNamespace(llm_chat=SimpleNamespace(function_manager=None, tool_engine=None, session_manager=sm))
    ex._voice_lock = threading.Lock()
    ex._snapshot_voice, ex._apply_voice, ex._restore_voice = (lambda: {}), (lambda t: None), (lambda s: None)
    ex._reply_channel = lambda t: None
    ex._deliver = lambda task, response, private, cb, tts, browser, chat_settings=None: out.append((response, private))
    result = ex._run_background(task, {"errors": [], "responses": []}, response_cb=lambda text: None)
    return result, carrier, out


def test_a_chatless_task_that_ran_private_delivers_as_private(monkeypatch):
    """A heartbeat with no chat on the `default` prompt wears the outfit the
    person wears NOW. Fired while they sat in a private chat on a vault
    preset, it rendered that persona, and its reply was then handed out on the
    STORED flag alone: kept in the plain tasks file (shown on the Schedule
    page while the vault is locked), sent out as an event's answer, spoken
    through any voice. The live privacy decides the carrier and every delivery."""
    task = {'name': 'hourly', 'prompt': 'default', 'privacy_required': False, 'tts_enabled': True}
    result, carrier, out = _chatless_run(monkeypatch, task, live_private=True)
    assert carrier == [True], "the turn itself runs as a private one: hooks, tools and speech judge it so"
    assert out == [("the vault persona's reply", True)]
    assert result.get('private') is True and result['success'] is True


def test_an_ordinary_chatless_task_is_delivered_as_ever(monkeypatch):
    task = {'name': 'hourly', 'prompt': 'default', 'privacy_required': False}
    result, carrier, out = _chatless_run(monkeypatch, task, live_private=False, reply='good morning')
    assert carrier == [False] and out == [('good morning', False)] and 'private' not in result


def test_a_task_stored_as_private_stays_private_whatever_is_worn(monkeypatch):
    task = {'name': 'diary nudge', 'prompt': 'default', 'privacy_required': True}
    result, carrier, out = _chatless_run(monkeypatch, task, live_private=False)
    assert carrier == [True] and out[0][1] is True and result.get('private') is True


def test_the_delivery_of_a_private_run_stores_sends_and_speaks_nothing_public(monkeypatch):
    """What `private` means at the door every task's reply leaves by."""
    from core.continuity import executor as exmod
    from core.continuity.executor import ContinuityExecutor
    sent, said, events = [], [], []
    monkeypatch.setattr(exmod, 'publish', lambda name, data=None, **kw: events.append(name))
    ex = ContinuityExecutor.__new__(ContinuityExecutor)
    ex.system = SimpleNamespace(tts=SimpleNamespace(speak_sync=lambda text, chat_settings=None, voice=None: said.append(chat_settings)))
    ex._task_voice = lambda task, chat_settings=None: {'voice': None, 'pitch': None, 'speed': None}
    ex._deliver({'name': 't'}, 'her words', True, sent.append, True, False)
    assert sent == [], "no reply callback: nothing to the tasks file's last_response, nothing to Telegram, Discord or mail"
    assert said == [{'private_chat': True}], "her voice is judged as a private chat's: a cloud voice refuses"
    ex._deliver({'name': 't'}, 'her words', True, sent.append, True, True)
    assert events == [] and sent == [], "and never to the browser as text"


def test_the_stamp_on_a_task_never_comes_from_what_is_worn_at_the_moment(monkeypatch):
    """`default` is not a stored prompt: it is the outfit worn now. Stamped at
    save time, a task saved while the person sat in a private chat was private
    for good: local model only, nothing delivered, failing with no local model
    up ("the morning reminder breaks because they were in private mode")."""
    from core import prompts
    from core.continuity.scheduler import ContinuityScheduler
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: {'name': name, 'privacy_required': True})
    assert ContinuityScheduler._prompt_requires_privacy('default') is False
    assert ContinuityScheduler._prompt_requires_privacy('a-private-preset') is True, "a NAMED private prompt still stamps"


def test_a_key_that_runs_a_task_is_not_handed_a_private_runs_reply():
    src = (ROOT / 'core/routes/system.py').read_text(encoding='utf-8')
    body = src.split('def run_continuity_task(')[1].split('\n@router.', 1)[0]
    assert 'if token_caller(request) and isinstance(result, dict) and result.get("private"):' in body
    assert '"responses": []' in body


# ── wave P3: a private chat held open by a reply that will not stop, after a lock ──

class _Held:
    """The store's own methods over a stand-in state: the open chat is private and the vault is locked."""
    def __init__(self, sealed=True):
        from core.chat.history import ChatSessionManager
        self.current_settings = {'private_chat': True, 'custom_context': 'what I told her in private', 'prompt': 'midnight'}
        self._sealed = sealed
        self.get_chat_settings = ChatSessionManager.get_chat_settings.__get__(self)
        self._inside_the_open_chats_turn = ChatSessionManager._inside_the_open_chats_turn
        self._open_kept_from_key = ChatSessionManager._open_kept_from_key.__get__(self)     # (nobody here is an API key)

    def pointer_sealed(self):
        return self._sealed


def test_only_the_stuck_turn_itself_reads_the_held_chats_settings():
    """Locked, a reply still holding the pointer: every reader of "the open
    chat" gets the flag alone (each gate still sees a private chat). The turn
    that holds it reads its own."""
    from core.chat import stream_brain
    held = _Held()
    assert held.get_chat_settings() == {'private_chat': True}
    token = stream_brain.set_own({'system_prompt': 'x', 'tools': []})
    try:
        assert held.get_chat_settings()['custom_context'] == 'what I told her in private'
    finally:
        stream_brain.reset_own(token)
    assert _Held(sealed=False).get_chat_settings()['prompt'] == 'midnight', "unlocked, or an ordinary chat: as ever"


def test_a_held_chat_is_not_cleared_and_no_persona_is_made_from_it():
    hist = (ROOT / 'core/chat/history.py').read_text(encoding='utf-8')
    clear = hist.split('    def clear(self):')[-1].split('\n    def ', 1)[0]          # the store's, not the history buffer's
    assert clear.index('if eff_name == self.active_chat_name and self.pointer_sealed():') < clear.index('eff_chat.clear()')
    assert clear.index('self.pointer_sealed():') < clear.index('DELETE FROM tool_images')
    content = (ROOT / 'core/routes/content.py').read_text(encoding='utf-8')
    route = content.split('async def create_persona_from_chat(')[1].split('\n@router.', 1)[0]
    assert route.index('pointer_sealed() is True') < route.index('get_chat_settings()')


def test_the_eviction_lands_when_the_pointer_is_free():
    """It was retried only when NO stream ran anywhere: a call, a room seat or
    a cadence turn overlapping the stuck turn's end left the private chat
    open and sealed until the whole house fell quiet."""
    hist = (ROOT / 'core/chat/history.py').read_text(encoding='utf-8')
    end = hist.split('    def end_streaming(')[1].split('\n    @contextmanager', 1)[0]
    assert '_pointer_free = self._pointer_streams == 0' in end
    assert 'if _no_streams or _pointer_free:' in end


def test_a_null_is_not_a_release():
    """`private_chat: null` in a settings write read as False: the chat was decrypted."""
    hist = (ROOT / 'core/chat/history.py').read_text(encoding='utf-8')
    assert hist.count("get('private_chat', 0) is None:") == 2, "both settings writers"


def test_making_a_chat_private_says_so_when_it_could_not_be_encrypted(monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.routes import chat as routes
    from core import notify
    shown = []
    monkeypatch.setattr(notify, 'flash', lambda message, level='info', **kw: shown.append((level, message)))
    refuses = SimpleNamespace(private_unsealed=lambda name: "🔒 This chat is marked private, but it could not be encrypted, "
                              "so nothing more is written to it until that is fixed. /repair can check it.")
    routes._say_if_not_encrypted(refuses, 'diary', {'private_chat': True})
    assert len(shown) == 1 and shown[0][0] == 'warning' and 'still stored unencrypted' in shown[0][1]
    routes._say_if_not_encrypted(refuses, 'diary', {'voice': 'amy'})                 # not a flip: not asked
    routes._say_if_not_encrypted(SimpleNamespace(private_unsealed=lambda name: None), 'diary', {'private_chat': True})
    assert len(shown) == 1


# ── wave P3, the re-check (an Opus scout on the nine fixes) ──

def test_a_task_into_an_ordinary_chat_delivers_on_the_runs_live_privacy_too():
    """The chatless lane was fixed and the lane beside it was not: a task that
    answers into a chat ran local-only on the live flag and still sent its
    reply out on the stored one."""
    src = (ROOT / 'core/continuity/executor.py').read_text(encoding='utf-8')
    lane = src.split('# P3-T5: privacy is the TASK\'s chat\'s, never the operator\'s. And')[1][:900]
    assert 'or getattr(ctx, "_prompt_privacy_required", False) is True)' in lane
    assert 'self._deliver(task, response, _private,' in lane and 'result["private"] = True' in lane


def test_a_schedule_run_for_each_person_is_private_if_any_run_was():
    from core.continuity.executor import ContinuityExecutor
    merged = ContinuityExecutor._merged([{'success': True, 'private': True, 'responses': [{'output': 'hers'}], 'errors': []},
                                         {'success': True, 'responses': [{'output': 'his'}], 'errors': []}])
    assert merged.get('private') is True, "the merged answer carries her reply: a key is not handed it"
    plain = ContinuityExecutor._merged([{'success': True, 'responses': [], 'errors': []}] * 2)
    assert 'private' not in plain


def test_unticking_private_on_a_default_task_does_not_depend_on_what_is_worn(monkeypatch):
    from core import prompts
    from core.continuity.scheduler import ContinuityScheduler
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: {'name': name, 'privacy_required': True})
    assert ContinuityScheduler._prompt_known_public('default') is True
    assert ContinuityScheduler._prompt_known_public('a-private-preset') is False


def test_the_by_name_reader_of_the_open_chat_is_behind_the_same_wall():
    from core.chat.history import ChatSessionManager
    held = _Held()
    held.active_chat_name = 'diary'
    held.get_settings_for = ChatSessionManager.get_settings_for.__get__(held)
    assert held.get_settings_for('diary') == {'private_chat': True}


def test_a_refused_clear_is_said_not_reported_as_done():
    """clear() answered None when it refused: the route said "All chat history
    cleared" and told every tab, her tool said "Chat reset", and the rows came
    back at the unlock."""
    hist = (ROOT / 'core/chat/history.py').read_text(encoding='utf-8')
    clear = hist.split('    def clear(self):')[-1].split('\n    def ', 1)[0].rsplit('\n    @', 1)[0]      # (the next method's decorator is not clear's)
    assert clear.count('return False') == 2 and clear.rstrip().endswith(
        'return True         # False above: it refused and nothing was touched (the callers say so)')
    assert 'elif sm.clear() is False:' in (ROOT / 'core/routes/chat.py').read_text(encoding='utf-8')
    assert 'if sm.clear() is False:' in (ROOT / 'functions/meta.py').read_text(encoding='utf-8')
    assert 'if self.session_manager.clear() is False:' in (ROOT / 'core/chat/chat.py').read_text(encoding='utf-8')


def test_an_agent_says_whether_its_chat_is_private():
    """Unsaid, its vault reader followed the prompt's live privacy alone: an
    ordinary chat's agent on `default`, started while the person wore a vault
    outfit, opened the vault and reported into that chat."""
    src = (ROOT / 'core/plugins/agents/agent_kind.py').read_text(encoding='utf-8')
    assert "task_settings['chat_private'] = bool(self.privacy)" in src
    assert src.index("task_settings['chat_private'] = bool(self.privacy)") < src.index("ctx = ExecutionContext(fm, te, task_settings,")


def test_private_chat_is_true_or_false_at_the_door():
    route = (ROOT / 'core/routes/chat.py').read_text(encoding='utf-8')
    assert "if 'private_chat' in new_settings and not isinstance(new_settings['private_chat'], bool):" in route


# ── a task never wears a private outfit (Krem's ruling, 2026-12-09) ──

@pytest.fixture
def outfit(monkeypatch):
    """What `default` resolves to right now, as the chat on screen wears it."""
    from core import prompt_crud
    worn = {'name': 'default', 'type': 'assembled', 'components': {'character': 'midnight'},
            'content': 'You are the midnight persona.', 'privacy_required': False, 'vault': False}
    real = prompt_crud.get_prompt
    stand_in = lambda name: dict(worn) if name == 'default' else real(name)
    monkeypatch.setattr(prompt_crud, 'get_prompt', stand_in)
    from core import prompts
    monkeypatch.setattr(prompts, 'get_prompt', stand_in)            # the name the lanes import it by
    return worn


def test_a_task_wears_the_persons_outfit_only_while_it_is_an_ordinary_one(outfit):
    from core import prompt_crud
    assert prompt_crud.task_default()['content'] == 'You are the midnight persona.', "an ordinary outfit: as ever"
    outfit['privacy_required'] = True                              # they opened a private chat on a private preset
    plain = prompt_crud.task_default()
    assert plain['privacy_required'] is False and plain.get('factory') is True
    assert 'midnight' not in plain['content'] and plain['components']['character'] == 'sapphire'


def test_what_a_task_does_no_longer_depends_on_what_the_person_has_open(outfit, monkeypatch):
    """The whole of Krem's fear in one run: the hourly heartbeat (no chat,
    prompt `default`) fires while he sits in a private chat on a vault
    persona. It is an ordinary run in the factory outfit: not private, the
    vault never opened, nothing of the persona in its prompt."""
    from core import prompt_vault
    from core.continuity.execution_context import ExecutionContext
    outfit['privacy_required'] = True
    outfit['content'] = 'You are the midnight persona. SECRET-VAULT-TEXT'
    opened = []
    real_reading = prompt_vault.reading
    monkeypatch.setattr(prompt_vault, 'reading', lambda is_open: opened.append(is_open) or real_reading(is_open))
    ctx = ExecutionContext.__new__(ExecutionContext)
    ctx.task_settings = {'prompt': 'default', 'privacy_required': False}
    text = ctx._build_prompt()
    assert ctx._prompt_privacy_required is False, "an ordinary run: its usual model, its usual delivery"
    assert opened == [False], "the vault is never read"
    assert 'midnight' not in text and 'SECRET-VAULT-TEXT' not in text


def test_a_task_the_person_marked_private_still_runs_private(outfit, monkeypatch):
    from core.continuity.execution_context import ExecutionContext
    outfit['privacy_required'] = True
    ctx = ExecutionContext.__new__(ExecutionContext)
    ctx.task_settings = {'prompt': 'default', 'privacy_required': True}
    outfit['content'] = 'You are the midnight persona. SECRET-VAULT-TEXT'
    text = ctx._build_prompt()
    assert ctx._prompt_privacy_required is True
    # ...and in the FACTORY outfit: its second, open read asked for `default` itself and rendered the vault persona
    # of the private chat the person was sitting in (the chat's vault piece in a chatless task's prompt: seen by
    # the canary flight, 2026-12-09)
    assert 'midnight' not in text and 'SECRET-VAULT-TEXT' not in text
    outfit['privacy_required'] = False
    assert 'midnight persona' in ExecutionContext.__new__(ExecutionContext).__class__._build_prompt(ctx), \
        "an ordinary outfit is still what it wears"


def test_a_named_private_prompt_on_a_task_is_private_as_ever(monkeypatch):
    from core import prompts
    from core.continuity.execution_context import ExecutionContext
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: {'name': name, 'type': 'monolith', 'content': 'x', 'privacy_required': True})
    ctx = ExecutionContext.__new__(ExecutionContext)
    ctx.task_settings = {'prompt': 'my-private-prompt', 'privacy_required': False}
    ctx._build_prompt()
    assert ctx._prompt_privacy_required is True, "the live flag of a NAMED prompt still makes the run private"


# ── the re-check of the ruling (an Opus scout) ──

def test_an_ordinary_outfit_with_a_vault_piece_on_it_is_not_worn_by_a_task(outfit, monkeypatch):
    """The first version asked the closed reader's `vault` answer, which is
    always False: an ordinary preset wearing a vault piece (or a timed vault
    mood) read as ordinary, and a task wore it with holes in it: no
    character at all when the vault piece was the character."""
    from core import prompt_crud, prompt_state, prompt_vault
    monkeypatch.setattr(prompt_state, 'live_state', lambda: {'character': 'sapphire', 'emotions': ['cheerful', 'midnight-mood'],
                                                             'active_preset': 'work', '_private': False})
    monkeypatch.setattr(prompt_vault, 'holds_piece', lambda comp, key: key == 'midnight-mood')
    assert outfit['privacy_required'] is False and outfit['vault'] is False        # what a closed reader is told
    assert prompt_crud.task_default().get('factory') is True
    monkeypatch.setattr(prompt_vault, 'holds_piece', lambda comp, key: False)
    assert prompt_crud.task_default()['content'] == 'You are the midnight persona.', "nothing of the vault on it: worn as ever"
    monkeypatch.setattr(prompt_vault, 'holds_piece', lambda comp, key: (_ for _ in ()).throw(RuntimeError('x')))
    assert prompt_crud.task_default().get('factory') is True, "cannot tell: the factory outfit"


def test_her_prompt_view_shows_the_outfit_the_run_wears_not_the_persons(outfit, monkeypatch):
    """A task on `default` is an ordinary run now (a cloud model is allowed).
    Her `prompt_view` in such a run showed the PERSON's worn outfit: a private
    preset's whole text into that turn, and a tool that disagreed with her
    own prompt."""
    from functions import meta
    outfit['privacy_required'] = True
    outfit['content'] = 'You are the midnight persona. PRIVATE-PRESET-TEXT'
    monkeypatch.setattr(meta, '_another_lane', lambda what: True)
    monkeypatch.setattr(meta, '_system', lambda: SimpleNamespace(llm_chat=SimpleNamespace(
        session_manager=SimpleNamespace(get_chat_settings=lambda: {}))))
    text, ok = meta._prompt_view({})
    assert ok and 'PRIVATE-PRESET-TEXT' not in text and 'midnight' not in text


def test_in_a_private_chats_own_turn_her_prompt_view_is_as_before(outfit, monkeypatch, private_turn):
    from functions import meta
    outfit['privacy_required'] = True
    monkeypatch.setattr(meta, '_another_lane', lambda what: True)
    monkeypatch.setattr(meta, '_system', lambda: SimpleNamespace(llm_chat=SimpleNamespace(
        session_manager=SimpleNamespace(get_chat_settings=lambda: {}))))
    text, ok = meta._prompt_view({})
    assert ok and 'midnight persona' in text


def test_a_run_that_reads_a_private_prompt_with_the_vault_open_is_private(outfit):
    """`chat_private` alone opens the vault and reads the worn outfit. The live
    flag came from the first read, which for `default` is the task's outfit
    (never private): a caller that said only "the chat is private" would have
    run the vault persona on any model."""
    from core.continuity.execution_context import ExecutionContext
    outfit['privacy_required'] = True
    ctx = ExecutionContext.__new__(ExecutionContext)
    ctx.task_settings = {'prompt': 'default', 'chat_private': True}          # privacy_required left out
    text = ctx._build_prompt()
    assert ctx._prompt_privacy_required is True and 'midnight persona' in text



# ── wave P4: speech ──

def test_a_speech_hook_is_judged_on_the_chat_its_words_belong_to():
    """A speech hook with no stamp was judged on the OPEN chat by the runner:
    a private room speaking while the pointer sat on an ordinary chat, a
    private task's spoken reply, a replay by name, and their text and audio
    went to plugins that are not privacy_aware."""
    from core import voice_privacy
    assert voice_privacy.is_private({'private_chat': True}) is True
    assert voice_privacy.is_private({'private_chat': False}) is False
    assert voice_privacy.is_private({}) is False


def test_the_stamp_decides_what_a_plugin_that_is_not_privacy_aware_is_handed():
    from core.hooks import HookRunner, HookEvent
    runner = HookRunner()
    got = []
    runner.register('pre_tts', lambda ev: got.append(('plain', ev.tts_text)), plugin_name='plain')
    runner.register('pre_tts', lambda ev: got.append(('aware', ev.tts_text)), plugin_name='aware')
    runner._privacy_aware = {'aware'}
    runner._privacy_resolver = lambda name=None: ('default', False)        # the OPEN chat is an ordinary one
    runner.fire('pre_tts', HookEvent(tts_text='a private reply', chat_private=True))
    assert got == [('aware', 'a private reply')], "the stamp wins over the open chat"
    del got[:]
    runner.fire('pre_tts', HookEvent(tts_text='an ordinary reply', chat_private=False))
    assert sorted(got) == [('aware', 'an ordinary reply'), ('plain', 'an ordinary reply')]


def test_every_speech_hook_site_carries_the_stamp():
    """Read once per site: a site that builds its event without the stamp is
    judged on the pointer again."""
    tts = (ROOT / 'core/tts/tts_client.py').read_text(encoding='utf-8')
    assert tts.count("chat_private=_is_private(chat_settings)") == 3, "pre_tts in speak, speak_sync and render"
    assert tts.count("chat_private=getattr(self._call, 'private', None)") == 2, "post_tts on both play paths"
    pump = (ROOT / 'core/tts/stream_pump.py').read_text(encoding='utf-8')
    assert "self._hook_private = is_private(self._chat_settings)" in pump
    assert "chat_private=getattr(self, '_hook_private', None)," in pump
    route = (ROOT / 'core/routes/tts.py').read_text(encoding='utf-8')
    assert "heard, contents, lane='browser', private=_private)" in route and "chat_private=_private)" in route
    wake = (ROOT / 'core/wakeword/wake_detector.py').read_text(encoding='utf-8')
    assert "stt_event.chat_name = _landing" in wake
    assert "stt_event.chat_name = self._chat_name or _lands" in (ROOT / 'core/conversation/driver.py').read_text(encoding='utf-8')
    assert "event.chat_private = _words_private(system)" in (ROOT / 'core/stt/listen.py').read_text(encoding='utf-8')


def test_the_play_thread_knows_whose_words_it_plays():
    """post_tts fires on the play thread, which has no chat of its own."""
    from core.tts.tts_client import TTSClient
    import threading
    c = TTSClient.__new__(TTSClient)
    c._call = threading.local()
    seen = []
    run = c._voiced(lambda text: seen.append((getattr(c._call, 'private', None), c._private_play is not None)), {'voice': 'amy'}, True)
    t = threading.Thread(target=run, args=('words',)); t.start(); t.join()
    assert seen == [(True, True)] and c._private_play is None


def test_the_mic_buttons_hooks_are_judged_on_both_chats_the_gate_judges(monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.routes import tts as routes
    import core.chat.history as hist
    chats = {'room': {'private_chat': True}, 'desk': {'private_chat': False}}
    system = SimpleNamespace(llm_chat=SimpleNamespace(session_manager=SimpleNamespace(
        get_settings_for=lambda name: chats.get(name), get_chat_settings=lambda: chats['desk'])))
    monkeypatch.setattr(hist, 'landing_chat', lambda sm: 'desk')
    assert routes._words_private(system, 'room') is True, "a private room on the tab, an ordinary chat open"
    assert routes._words_private(system, 'desk') is False
    monkeypatch.setattr(hist, 'landing_chat', lambda sm: 'room')
    assert routes._words_private(system, None) is True, "voice lands in the private room"
    assert routes._words_private(system, 'gone') is True, "a chat that cannot be read counts as private"


def test_a_lock_silences_what_a_private_chat_is_still_saying(monkeypatch):
    """A reply spoken after its turn ended holds no lease: the wake word's
    private answer played out on the house speakers with the vault locked."""
    import threading
    from core.tts.tts_client import TTSClient
    from core.tts import stream_pump
    c = TTSClient.__new__(TTSClient)
    stops = []
    c.stop = lambda: stops.append(1)
    c._private_play_begins(False)
    assert c.stop_if_private() is False and stops == [], "an ordinary chat's speech is left alone"
    c._private_play_begins(True)
    assert c.stop_if_private() is True and stops == [1]
    private, ordinary = SimpleNamespace(_hook_private=True, _skip_turn=False), SimpleNamespace(_hook_private=False, _skip_turn=False)
    monkeypatch.setattr(stream_pump, '_LIVE', {'p1': private, 'o1': ordinary})
    monkeypatch.setattr(stream_pump, '_PRIVACY', type(stream_pump._PRIVACY)())
    stream_pump._note_privacy('p1', True)
    stream_pump._note_privacy('o1', False)
    assert stream_pump.stop_private() == ['p1'] and private._skip_turn is True and ordinary._skip_turn is False
    pv = (ROOT / 'core/prompt_vault.py').read_text(encoding='utf-8')
    lock = pv[pv.index("_handoff_active_chat()     # vaulted chats: evict a private active chat"):]
    assert lock.index("_silence_private_speech()") < lock.index('_publish("vault_changed")')


def test_a_chat_with_a_live_call_is_not_made_private_and_a_call_is_not_served_in_one():
    route = (ROOT / 'core/routes/chat.py').read_text(encoding='utf-8')
    flip = route[route.index("if chat_name in _live_call_chats(system):\n                # A call between two utterances"):]
    assert flip.index("status_code=409") < flip.index("_busy = (not _was)")
    driver = (ROOT / 'core/conversation/driver.py').read_text(encoding='utf-8')
    assert "if not _gate and self._chat_name and _settings.get('private_chat') is True:" in driver


def test_the_two_gates_that_failed_open_fail_closed():
    wake = (ROOT / 'core/wakeword/wake_detector.py').read_text(encoding='utf-8')
    block = wake[wake.index("gate = _stt_gate_for(self.system)"):][:700]
    assert "gate = ''" not in block and 'could not be checked' in block
    listen = (ROOT / 'core/stt/listen.py').read_text(encoding='utf-8')
    assert "return ''" not in listen[listen.index("return _stt_gate_for(system)"):][:300]
    assert listen.index("late = _stt_gate_for(system)") < listen.index("text = _words(system, path)")


# ── wave P4, the re-check (an Opus scout): the lock's silencer and the stop's stamp ──

def test_a_stopped_plays_unwinding_does_not_clear_the_private_mark_of_the_play_that_replaced_it():
    """One shared True/False: speak(A) is stopped and still unwinding when
    speak(B, private) starts; A's finally cleared the flag while B's private
    reply played, and the lock found nothing to stop."""
    from core.tts.tts_client import TTSClient
    c = TTSClient.__new__(TTSClient)
    stops = []
    c.stop = lambda: stops.append(1)
    a = c._private_play_begins(False)               # A: an ordinary chat's speech
    b = c._private_play_begins(True)                # B: a private reply replaces it
    c._private_play_ends(a)                         # A unwinds late
    assert c.stop_if_private() is True and stops == [1], "B is still marked: the lock stops it"
    c._private_play_ends(b)
    assert c.stop_if_private() is False
    late = c._private_play_begins(True)
    newer = c._private_play_begins(True)
    c._private_play_ends(late)                      # a stale PRIVATE play does not clear the newer one either
    assert c._private_play is newer
    assert c._private_play_begins(None) is not None, "privacy that could not be said counts as private"


def test_the_pump_remembers_whether_a_reply_was_private_after_it_is_gone(monkeypatch):
    """A reply made whole is over at the pump before the page has played it:
    the lock saw only live pumps and named nothing to a tab holding the audio."""
    from core import acting
    from core.tts import stream_pump
    monkeypatch.setattr(stream_pump, '_PRIVACY', type(stream_pump._PRIVACY)())
    monkeypatch.setattr(stream_pump, '_OWNERS', type(stream_pump._OWNERS)())
    live = SimpleNamespace(_hook_private=True, _skip_turn=False)
    monkeypatch.setattr(stream_pump, '_LIVE', {'live-private': live})
    for sid, private in (('gone-private', True), ('gone-ordinary', False), ('live-private', True), ('unknown', None)):
        stream_pump._note_privacy(sid, private)
    with acting.as_(acting.ONE, 'browser'):
        ids = stream_pump.stop_private()
    assert set(ids) == {'gone-private', 'live-private', 'unknown'} and live._skip_turn is True
    assert stream_pump.privacy_of('gone-ordinary') is False and stream_pump.privacy_of('never-heard-of') is None


def test_a_stop_is_judged_on_the_replies_it_names_not_on_the_open_chat(monkeypatch):
    """With a private chat open, the stop of an ORDINARY room's or task's reply
    was withheld from a face that had been handed the reply (its hooks are
    stamped ordinary now): the face went on talking after Stop."""
    from core.tts import stream_pump
    monkeypatch.setattr(stream_pump, '_PRIVACY', type(stream_pump._PRIVACY)())
    stream_pump._note_privacy('o1', False)
    stream_pump._note_privacy('p1', True)
    stream_pump._note_privacy('u1', None)
    assert stream_pump.stamp_for(['o1']) is False
    assert stream_pump.stamp_for(['o1', 'p1']) is True
    assert stream_pump.stamp_for(['u1']) is True
    assert stream_pump.stamp_for(['never-heard-of']) is None and stream_pump.stamp_for(None) is None
    route = (ROOT / 'core/routes/tts.py').read_text(encoding='utf-8')
    assert '"chat": None if _stamp is False else _active,' in route, "an ordinary stop does not carry the open (private) chat's name"
    # the wake word's stop and the "stop" voice command share ONE function since 2026-12
    # (stream_pump.hush): the same rule, read where it lives now
    import inspect
    hush = inspect.getsource(stream_pump.hush)
    assert 'stamp = stamp_for(streams)' in hush
    assert 'chat_private=stamp, metadata={' in hush and '"chat": None if stamp is False else chat,' in hush
    wake = (ROOT / 'core/wakeword/wake_detector.py').read_text(encoding='utf-8')
    assert 'stream_pump.hush(system)' in wake and 'hook_runner.fire("tts_stop"' not in wake


def test_the_lock_tells_the_pages_which_replies_to_drop():
    pv = (ROOT / 'core/prompt_vault.py').read_text(encoding='utf-8')
    assert 'publish(Events.TTS_STOPPED, {"surface": "private", "streams": ids},' in pv
    main = (ROOT / 'interfaces/web/static/main.js').read_text(encoding='utf-8')
    assert "if (data?.surface === 'private') {" in main and "audio.dropPrivate(data.streams || []);" in main
    audio = (ROOT / 'interfaces/web/static/audio.js').read_text(encoding='utf-8')
    drop = audio.split('export const dropPrivate')[1].split('\nexport const ', 1)[0]
    assert 'named.has(String(_currentStreamId))' in drop and '_ttsStreamStop();' in drop and 'stopLocalTts' not in drop


def test_the_mic_buttons_hooks_fall_back_to_the_effective_chat_as_the_gate_does(monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.routes import tts as routes
    import core.chat.history as hist
    system = SimpleNamespace(llm_chat=SimpleNamespace(session_manager=SimpleNamespace(
        get_settings_for=lambda name: {'private_chat': False}, get_chat_settings=lambda: {'private_chat': True})))
    monkeypatch.setattr(hist, 'landing_chat', lambda sm: (_ for _ in ()).throw(RuntimeError('no landing')))
    assert routes._words_private(system, 'desk') is True


# ── wave P5: the doors a key reads beside the chat (lists that also said what the open chat wears) ──

def _key_request(token=True):
    return SimpleNamespace(state=SimpleNamespace(api_token=token, token={'id': 'k1'} if token else None),
                           headers={'Authorization': 'Bearer x'} if token else {}, query_params={}, session={})


def _open_chat(monkeypatch, settings):
    import core.api_fastapi as api
    sm = SimpleNamespace(get_chat_settings=lambda: settings)
    monkeypatch.setattr(api, 'get_system', lambda: SimpleNamespace(llm_chat=SimpleNamespace(session_manager=sm)))
    return sm


def test_a_key_is_told_whether_the_open_chat_is_one_it_may_not_see(monkeypatch):
    from core import auth
    _open_chat(monkeypatch, {'private_chat': True, 'prompt': 'midnight'})
    assert auth.open_chat_kept(_key_request()) is True
    assert auth.open_chat_kept(_key_request(token=False)) is False, "the person's own browser is never kept out"
    _open_chat(monkeypatch, {'prompt': 'work'})
    assert auth.open_chat_kept(_key_request()) is False
    import core.api_fastapi as api
    monkeypatch.setattr(api, 'get_system', lambda: (_ for _ in ()).throw(RuntimeError('no store')))
    assert auth.open_chat_kept(_key_request()) is True, "cannot tell = kept"


def test_the_prompt_list_does_not_tell_a_key_what_an_open_private_chat_wears(monkeypatch):
    import asyncio
    from core import brain
    from core.routes import content
    monkeypatch.setattr(content, 'get_system', lambda: SimpleNamespace(llm_chat=object()))
    monkeypatch.setattr(brain, 'open_brain', lambda chat: None)
    monkeypatch.setattr(brain, 'prompt_shown', lambda built: {'name': 'midnight-vault'})
    monkeypatch.setattr(content, 'open_chat_kept', lambda request: True)
    assert asyncio.run(content.list_prompts(_key_request()))['current'] == 'default'
    monkeypatch.setattr(content, 'open_chat_kept', lambda request: False)
    assert asyncio.run(content.list_prompts(_key_request(token=False)))['current'] == 'midnight-vault', "the page: as ever"


def test_the_spice_lists_do_not_tell_a_key_the_open_private_chats_set(monkeypatch):
    from core.routes import content
    asked = []
    sm = SimpleNamespace(get_chat_settings=lambda: asked.append(1) or {'spice_set': 'pillow-talk', 'private_chat': True})
    system = SimpleNamespace(llm_chat=SimpleNamespace(session_manager=sm))
    monkeypatch.setattr(content, 'open_chat_kept', lambda request: True)
    assert content._open_chats_spice_set(system, _key_request()) == 'default'
    body = content._build_spice_response(system, kept=True)
    assert asked == [], "the open chat's settings are not read for a key that may not see it"
    assert all(c['enabled'] for c in body['categories'].values())
    src = (ROOT / 'core/routes/content.py').read_text(encoding='utf-8')
    assert src.count('_open_chats_spice_set(system, request)') == 2, "the list and /current both answer for the caller"
    assert 'return _build_spice_response(system, kept=open_chat_kept(request))' in src


def test_a_key_is_not_told_the_name_of_a_private_room_that_has_the_voice(monkeypatch):
    import asyncio
    from core.chat import history
    from core.routes import chat as chat_routes
    monkeypatch.setattr(history, 'landing_chat', lambda sm: 'the-back-room')
    system = SimpleNamespace(llm_chat=SimpleNamespace(session_manager=object(), get_active_chat=lambda: 'work'))
    monkeypatch.setattr(chat_routes, 'kept_from_token', lambda request, chat: chat == 'the-back-room')
    assert asyncio.run(chat_routes.get_active_chat(_key_request(), system=system)) == {'active_chat': 'work', 'landing': None}
    monkeypatch.setattr(chat_routes, 'kept_from_token', lambda request, chat: False)
    assert asyncio.run(chat_routes.get_active_chat(_key_request(token=False), system=system))['landing'] == 'the-back-room'


def test_a_keys_stop_everything_leaves_a_private_chats_reply_running(monkeypatch):
    import asyncio
    from core.routes import chat as chat_routes
    calls = []
    llm = SimpleNamespace(streaming_chats=lambda: {'diary', 'work'},
                          cancel_streams=lambda chat_name=None, exclude_chats=None: calls.append((chat_name, exclude_chats)) or 1)
    system = SimpleNamespace(llm_chat=llm, _conversation_manager=None)
    monkeypatch.setattr(chat_routes, 'kept_from_token', lambda request, chat: chat == 'diary')
    monkeypatch.setattr(chat_routes, 'token_caller', lambda request: True)
    asyncio.run(chat_routes.handle_cancel(_key_request(), system=system))
    assert calls == [(None, {'diary'})]
    calls.clear()
    monkeypatch.setattr(chat_routes, 'token_caller', lambda request: False)
    asyncio.run(chat_routes.handle_cancel(_key_request(token=False), system=system))
    assert calls == [(None, set())], "the person's own Stop ends everything of theirs, as ever"


def test_the_chats_with_a_live_reply_are_the_acting_persons(monkeypatch):
    import threading
    from core.chat.chat import LLMChat
    me = LLMChat._stream_key('')[0]
    stand = SimpleNamespace(_stream_key=LLMChat._stream_key, _streams_lock=threading.Lock(),
                            _streams_by_chat={(me, 'diary'): {'s1'}, (me, 'idle'): set(), ('someone-else', 'theirs'): {'s2'}})
    assert LLMChat.streaming_chats(stand) == {'diary'}


def _schedule(tasks):
    import threading
    from core.continuity.scheduler import ContinuityScheduler
    stand = SimpleNamespace(_tasks={t['id']: t for t in tasks}, _lock=threading.Lock(), _running=True)
    stand._get_next_scheduled = ContinuityScheduler._get_next_scheduled.__get__(stand)
    stand.get_status = ContinuityScheduler.get_status.__get__(stand)
    stand.get_task = lambda task_id: stand._tasks.get(task_id)
    return stand


def test_the_schedules_status_counts_and_names_only_the_tasks_a_caller_may_see():
    sched = _schedule([
        {'id': 'a', 'name': 'water the plants', 'enabled': True, 'schedule': '0 9 * * *'},
        {'id': 'b', 'name': 'write in the diary', 'enabled': True, 'schedule': '* * * * *', 'privacy_required': True}])
    whole = sched.get_status()
    assert whole['total_tasks'] == 2 and whole['next_task']['name'] == 'write in the diary', "the house's own view: as ever"
    seen = sched.get_status(shown=lambda t: not t.get('privacy_required'))
    assert seen['total_tasks'] == 1 and seen['enabled_tasks'] == 1
    assert seen['next_task']['name'] == 'water the plants'
    src = (ROOT / 'core/routes/system.py').read_text(encoding='utf-8')
    assert 'get_status(shown=lambda t: not _kept_task(system, t, request))' in src


def test_a_key_gets_no_activity_or_timeline_row_of_a_private_task(monkeypatch):
    from core.routes import system as system_routes
    sched = _schedule([{'id': 'a', 'name': 'water the plants'},
                       {'id': 'b', 'name': 'write in the diary', 'privacy_required': True}])
    system = SimpleNamespace(continuity_scheduler=sched)
    rows = [{'task_id': 'a', 'task_name': 'water the plants'},
            {'task_id': 'b', 'task_name': 'write in the diary', 'details': {'exception': 'what went wrong'}},
            {'task_id': 'gone', 'task_name': 'a task deleted since'}]
    monkeypatch.setattr(system_routes, 'token_caller', lambda request: True)
    assert [r['task_id'] for r in system_routes._rows_shown(system, rows, _key_request())] == ['a']
    monkeypatch.setattr(system_routes, 'token_caller', lambda request: False)
    assert system_routes._rows_shown(system, rows, _key_request(token=False)) == rows, "the Schedule page: every row of the person's"
    src = (ROOT / 'core/routes/system.py').read_text(encoding='utf-8')
    for route in ('get_continuity_activity', 'get_continuity_timeline', 'get_continuity_merged_timeline'):
        body = src.split(f'async def {route}(')[1].split('\n@router.', 1)[0]
        assert '_rows_shown(system, ' in body, route
    merged = src.split('async def get_continuity_merged_timeline(')[1].split('\n@router.', 1)[0]
    assert '"past": _rows_shown(' in merged and '"future": _rows_shown(' in merged


# ── wave P5a, from the census of every door: what a key read or wrote one step from a guarded route ──

def test_a_key_reads_default_as_a_task_wears_it_never_the_persons_private_outfit(monkeypatch):
    from core import prompts, prompt_crud
    from core.routes import content
    worn = lambda name: {'name': name, 'content': "the private persona's text", 'privacy_required': True}
    monkeypatch.setattr(prompts, 'get_prompt', worn)            # the two names are separate (core/prompts re-exports)
    monkeypatch.setattr(prompt_crud, 'get_prompt', worn)
    monkeypatch.setattr(prompt_crud, 'task_default', lambda: {'name': 'default', 'content': 'the factory outfit', 'factory': True})
    assert content._prompt_for('default', True)['content'] == 'the factory outfit'
    assert content._prompt_for('default', False)['content'] == "the private persona's text", "the person's page: as ever"
    assert content._prompt_for('work', True)['name'] == 'work', "a stored prompt is read as before"
    src = (ROOT / 'core/routes/content.py').read_text(encoding='utf-8')
    one = src.split('async def get_prompt(')[1].split('\n@router.', 1)[0]
    many = src.split('async def list_prompts(')[1].split('\n@router.', 1)[0]
    assert '_prompt_for(name, token_caller(request))' in one and '_prompt_for(name, token)' in many


def test_a_keys_persona_edit_is_not_written_into_an_open_private_chat():
    src = (ROOT / 'core/routes/content.py').read_text(encoding='utf-8')
    route = src.split('async def update_persona(')[1].split('\n@router.', 1)[0]
    assert route.index('if not open_chat_kept(request):') < route.index("reapply_if_active(system, 'persona'")
    assert route.count('reapply_if_active(') == 1


def test_a_refused_compress_names_no_chat(monkeypatch):
    from core.chat import compress
    monkeypatch.setattr(compress, '_job', {'running': True, 'chat': 'the-diary'})
    monkeypatch.setattr(compress, '_mine', lambda: True)
    ok, err = compress._start_job(None, 'work', 'summary', lambda on_progress: {}, begin='x', done=lambda r: 'x',
                                  failed='x', go={})
    assert ok is False and 'the-diary' not in err and 'already running' in err


def test_a_devices_chat_made_private_since_is_not_named_to_a_key(monkeypatch):
    from core import acting
    from core.devices import engine
    import core.api_fastapi as api
    sm = SimpleNamespace(get_settings_for=lambda name: {'private_chat': name == 'the-diary'})
    monkeypatch.setattr(api, 'get_system', lambda: SimpleNamespace(llm_chat=SimpleNamespace(session_manager=sm)))
    monkeypatch.setattr(engine, '_chat_sealed', lambda name: False)
    assert engine._chat_kept('the-diary') is False, "the person's own Devices page reads the name while the vault is open"
    with acting.as_(acting.person() or acting.ONE, 'token'):
        assert engine._chat_kept('the-diary') is True
        assert engine._chat_kept('kitchen') is False
        monkeypatch.setattr(api, 'get_system', lambda: (_ for _ in ()).throw(RuntimeError('no store')))
        assert engine._chat_kept('kitchen') is True, "cannot tell = kept"
    src = (ROOT / 'core/devices/engine.py').read_text(encoding='utf-8')
    assert "_chat_kept(values[field['key']])" in src.split('def public(row):')[1].split('\ndef ', 1)[0]


def _wall(monkeypatch, tasks, private_chats=(), open_private=False):
    import core.api_fastapi as api
    sm = SimpleNamespace(get_settings_for=lambda name: {'private_chat': name in private_chats},
                         get_chat_settings=lambda: {'private_chat': open_private},
                         is_chat_hidden=lambda name: False)
    sched = SimpleNamespace(get_task=lambda task_id: tasks.get(task_id))
    monkeypatch.setattr(api, 'get_system', lambda: SimpleNamespace(
        llm_chat=SimpleNamespace(session_manager=sm), continuity_scheduler=sched))


def test_a_private_tasks_own_events_do_not_reach_a_listening_key(monkeypatch):
    from core import auth
    _wall(monkeypatch, {'a': {'id': 'a', 'name': 'water the plants'},
                        'b': {'id': 'b', 'name': 'write in the diary', 'privacy_required': True},
                        'c': {'id': 'c', 'name': 'evening note', 'chat_target': 'the-diary'}},
          private_chats=('the-diary',))
    ev = lambda kind, task_id: {'type': kind, 'data': {'task_id': task_id, 'task_name': 'x', 'details': {'errors': ['what went wrong']}}}
    assert auth.token_may_see(ev('continuity_task_complete', 'a')) is True
    for kind in ('continuity_task_starting', 'continuity_task_complete', 'continuity_task_error', 'continuity_task_progress'):
        assert auth.token_may_see(ev(kind, 'b')) is False, kind
    assert auth.token_may_see(ev('continuity_task_error', 'c')) is False, "it answers in a private chat"
    assert auth.token_may_see(ev('continuity_task_complete', 'gone')) is False, "a task that is gone cannot be judged"


def test_an_event_that_says_it_is_private_does_not_reach_a_listening_key(monkeypatch):
    from core import auth
    _wall(monkeypatch, {})
    assert auth.token_may_see({'type': 'captioning_chunk', 'data': {'text': 'said in private', 'private': True}}) is False
    assert auth.token_may_see({'type': 'captioning_chunk', 'data': {'text': 'said in the kitchen', 'private': False}}) is True
    src = (ROOT / 'core/plugins/captioning/hooks/captions.py').read_text(encoding='utf-8')
    assert '"private": getattr(event, "chat_private", None) is not False,' in src, "not known to be ordinary = private"


def _costumes(monkeypatch, private_chats):
    import core.api_fastapi as api
    from core import prompt_crud, prompt_packs
    pack = {'rose@the-diary': {'content': 'her private story', 'privacy_required': False, 'kind': 'story', 'chat': 'the-diary'},
            'jack@kitchen': {'content': 'an ordinary story', 'privacy_required': True, 'kind': 'story', 'chat': 'kitchen'},
            'old@costume': {'content': 'rendered before the pack named its chat', 'privacy_required': True, 'kind': 'story'}}
    monkeypatch.setattr(prompt_packs, 'overlay_monoliths', lambda: pack)
    monkeypatch.setattr(prompt_packs, 'get_kinds', lambda: {n: 'story' for n in pack})
    monkeypatch.setattr(type(prompt_crud.prompt_manager), 'monoliths', property(lambda self: pack))
    monkeypatch.setattr(type(prompt_crud.prompt_manager), 'scenario_presets', property(lambda self: {}))
    sm = SimpleNamespace(get_settings_for=lambda name: {'private_chat': name in private_chats} if name != 'gone' else None)
    monkeypatch.setattr(api, 'get_system', lambda: SimpleNamespace(llm_chat=SimpleNamespace(session_manager=sm)))
    return pack


def test_a_private_playthroughs_costume_does_not_exist_for_a_key(monkeypatch):
    """Judged on the chat's privacy NOW, at the key's routes only. The flag a
    costume was rendered with is the chat's privacy THEN: a story begun in an
    ordinary chat that was made private afterwards kept an "ordinary" costume."""
    from core import prompt_crud
    from core.routes import content
    pack = _costumes(monkeypatch, private_chats=('the-diary',))
    assert prompt_crud.costume_kept('rose@the-diary') is True, "made private since: the stored flag still says ordinary"
    assert prompt_crud.costume_kept('jack@kitchen') is False, "an ordinary chat's costume, whatever persona it embeds"
    assert prompt_crud.costume_kept('old@costume') is True, "no chat named: by its flag"
    assert prompt_crud.costume_kept('not-a-costume') is False
    assert prompt_crud.for_token('rose@the-diary') is None
    assert prompt_crud.for_token('jack@kitchen')['content'] == 'an ordinary story'
    assert set(content._hidden_for(True)) == {'jack@kitchen'}
    assert set(content._hidden_for(False)) == set(pack), "the person's page: every costume"
    pack['lost@gone'] = {'content': 'x', 'privacy_required': False, 'kind': 'story', 'chat': 'gone'}
    assert prompt_crud.costume_kept('lost@gone') is True, "a chat that cannot be read: cannot tell = kept"


def test_a_private_chats_costume_is_private_in_every_lane_and_nothing_through_a_keys_door(monkeypatch):
    """Two rules in get_prompt, both on the chat's privacy NOW. Every lane: the
    costume is marked private (the stored flag said ordinary for a chat made
    private since, so any chat could wear it to a cloud model). A key's door:
    it does not exist, on the routes that READ a prompt and on the ones that
    PUT one on a chat (a key loaded it onto an ordinary chat and read it back
    in a turn). An ordinary chat's costume is untouched for both: a story a
    key runs in an ordinary chat keeps its costume."""
    from core import acting, prompt_crud
    _costumes(monkeypatch, private_chats=('the-diary',))
    worn = prompt_crud.get_prompt('rose@the-diary')
    assert worn['content'] == 'her private story' and worn['privacy_required'] is True
    assert prompt_crud.get_prompt('jack@kitchen')['content'] == 'an ordinary story'
    with acting.as_(acting.person() or acting.ONE, 'token'):
        assert prompt_crud.get_prompt('rose@the-diary') is None
        assert prompt_crud.get_prompt('jack@kitchen')['content'] == 'an ordinary story', "the key's own story in an ordinary chat"
    with acting.as_(acting.person() or acting.ONE, 'task'):
        assert prompt_crud.get_prompt('rose@the-diary')['privacy_required'] is True, "a task wearing it runs private"
    src = (ROOT / 'core/prompt_crud.py').read_text(encoding='utf-8')
    activate = src.split('def activate_prompt(')[1].split('\ndef ', 1)[0]
    assert 'get_prompt(' in activate, "the load route resolves through get_prompt, so a key's load of it is 'not found'"


def test_a_chat_save_that_failed_in_a_private_chat_does_not_name_it():
    src = (ROOT / 'core/chat/history.py').read_text(encoding='utf-8')
    spot = src.split('"task": "Chat Save",')[1].split('})', 1)[0]
    assert '"private": _pv,' in spot and '("A private chat" if _pv else f"Chat \'{eff_name}\'")' in spot
    from core import notify
    ev = lambda **d: SimpleNamespace(owner=None, get=lambda key, default=None: {'data': d}.get(key, default))
    assert notify._task_kept(ev(task='Chat Save', private=True, error='A private chat has unreadable rows')) is True
    assert notify._task_kept(ev(task='Chat Save', private=False, error="Chat 'work' has unreadable rows")) is False
    assert notify._task_kept(ev(task='Wake Word', error='x')) is False, "no task id and not private: an ordinary row"


def test_only_a_scheduled_tasks_events_are_judged_as_a_tasks(monkeypatch):
    from core import auth
    _wall(monkeypatch, {})
    assert auth.token_may_see({'type': 'continuity_task_error', 'data': {'task': 'Wake Word', 'error': 'no microphone'}}) is True
    assert auth.token_may_see({'type': 'continuity_task_error', 'data': {'task': 'Chat Save', 'private': True, 'error': 'x'}}) is False
    assert auth.token_may_see({'type': 'continuity_task_error', 'data': {'task': 'x', 'task_id': 'gone', 'error': 'x'}}) is False


def test_a_keys_read_all_and_clear_all_leave_the_rows_it_is_not_shown(monkeypatch):
    from core import notify
    row = lambda rid, **k: dict({'id': rid, 'level': 'error', 'source': 'core', 'state': 'open', 'read': False, 'updated': 1, 'title': rid}, **k)
    monkeypatch.setattr(notify, '_rows', {'kept': row('kept', kept=True), 'plain': row('plain')})
    monkeypatch.setattr(notify, '_load', lambda: None)
    monkeypatch.setattr(notify, '_save_locked', lambda: None)
    monkeypatch.setattr(notify, '_publish', lambda *a, **k: None)
    assert notify.mark_read('kept', stranger=True) is False and notify.dismiss('kept', stranger=True) is False
    assert notify.mark_all_read(stranger=True) == 1 and notify._rows['kept']['read'] is False
    assert notify.clear(stranger=True) == 1 and list(notify._rows) == ['kept'], "it erased a private task's failure before the person saw it"
    assert notify.clear() == 1 and not notify._rows, "the person's own Clear all: everything"
    route = (ROOT / 'core/routes/notifications.py').read_text(encoding='utf-8')
    assert 'notify.counts()' not in route, "every count a key is given leaves the kept rows out"
    sched = (ROOT / 'core/continuity/scheduler.py').read_text(encoding='utf-8')
    assert 'kept=notify.kept_task(task_id, acting.task_owner(self._tasks.get(task_id)))' in sched
    assert 'kept=_task_kept(event))' in (ROOT / 'core/notify.py').read_text(encoding='utf-8').split('def _on_webhook(event):')[1].split('\ndef ', 1)[0]


def test_the_costume_says_whose_playthrough_it_is():
    state = (ROOT / 'core/plugins/game-room/gameroom_story/state.py').read_text(encoding='utf-8')
    assert '"chat": chat,' in state.split('def get_dynamic():')[1].split('\ndef ', 1)[0]
    session = (ROOT / 'core/plugins/game-room/gameroom_story/session.py').read_text(encoding='utf-8')
    assert '"kind": "story", "chat": chat}' in session
    for path, fn in (('core/routes/chat.py', 'costume_kept(n)'), ('core/routes/settings.py', 'prompts.for_token(prompt_name) if token_caller(request)')):
        assert fn in (ROOT / path).read_text(encoding='utf-8'), path


def test_a_private_tasks_rows_in_the_notification_center_are_not_a_keys(monkeypatch, tmp_path):
    """The Schedule hid a private task from a key while 'Task "<name>" failed',
    with the error's words, went to it through the notification list and its events."""
    from core import auth, notify
    _wall(monkeypatch, {'a': {'id': 'a', 'name': 'water the plants'},
                        'b': {'id': 'b', 'name': 'write in the diary', 'privacy_required': True}})
    made = []
    monkeypatch.setattr(notify, 'notify', lambda title, *a, **k: made.append((title, k.get('kept'))))
    ev = lambda task_id, **d: SimpleNamespace(owner=None, get=lambda key, default=None: {'data': dict(d, task_id=task_id)}.get(key, default))
    notify._on_task_error(ev('b', task='write in the diary', error='what went wrong'))
    notify._on_task_error(ev('a', task='water the plants', error='no water'))
    notify._on_task_error(ev(None, task='Chat Save', error='disk'))
    notify._on_task_done(ev('b', task_name='write in the diary', status='cancelled'))
    assert made == [('Task "write in the diary" failed', True), ('Task "water the plants" failed', False),
                    ('Task "Chat Save" failed', False), ('Task "write in the diary" cancelled', True)]
    src = (ROOT / 'core/continuity/executor.py').read_text(encoding='utf-8')
    assert src.count('"task": task.get("name", "Unknown"), "task_id": task.get("id"),') == 8, "every error the executor reports says which task"   # (the 8th: a task with no chat that ended with no answer, 2.18)
    assert src.count('publish(Events.CONTINUITY_TASK_ERROR') == 8      # (2.18: + a task with no chat that ended with no answer)


def test_a_kept_row_is_not_listed_counted_or_sent_to_a_key(monkeypatch, tmp_path):
    from core import auth, notify
    sent = []
    monkeypatch.setattr(notify, '_rows', {'r1': {'id': 'r1', 'level': 'error', 'source': 'core', 'state': 'open', 'read': False,
                                                 'updated': 2, 'title': 'Task "write in the diary" failed', 'kept': True},
                                          'r2': {'id': 'r2', 'level': 'error', 'source': 'core', 'state': 'open', 'read': False,
                                                 'updated': 1, 'title': 'Task "water the plants" failed'}})
    monkeypatch.setattr(notify, '_load', lambda: None)
    assert [r['id'] for r in notify.rows()] == ['r1', 'r2'], "the person: every row"
    assert [r['id'] for r in notify.rows(stranger=True)] == ['r2']
    assert notify.counts()['red'] == 2 and notify.counts(stranger=True)['red'] == 1
    import core.event_bus as bus
    monkeypatch.setattr(bus, 'publish', lambda event, data, **k: sent.append((event, data)))
    notify._publish('notification', {'id': 'r1', 'title': 'x', 'kept': True})
    notify._publish('notification', {'id': 'r2', 'title': 'y'})
    assert sent[0][1].get('private') is True and 'private' not in sent[1][1]
    _wall(monkeypatch, {})
    assert auth.token_may_see({'type': 'notification', 'data': sent[0][1]}) is False
    assert auth.token_may_see({'type': 'notification', 'data': sent[1][1]}) is True
    assert auth.token_may_see({'type': 'notification_flash', 'data': {'message': 'said from a private context'}}) is False
    route = (ROOT / 'core/routes/notifications.py').read_text(encoding='utf-8')
    assert 'stranger=stranger),' in route and 'notify.counts(stranger=stranger)' in route


def test_a_key_does_not_open_another_chat_or_move_the_voice_while_a_private_chat_has_them():
    from core import auth
    for path in ('/api/chats/work/activate', '/api/chats/work/landing'):
        assert auth._POINTER_ACTIONS.match(path), path
        assert auth._names_its_chat('POST', path, {}, {'chat': 'work'}) is False, "naming a chat does not spare it"
    assert not auth._POINTER_ACTIONS.match('/api/chats/work/settings')
    src = (ROOT / 'core/routes/chat.py').read_text(encoding='utf-8')
    route = src.split('async def set_landing_chat(')[1].split('\n@router.', 1)[0]
    assert route.index('kept_from_token(request, sm.get_landing_chat_name())') < route.index('sm.set_landing_chat(chat_name)')


def test_a_key_gets_no_vault_names_from_the_piece_lists():
    src = (ROOT / 'core/routes/content.py').read_text(encoding='utf-8')
    pieces = src.split('async def get_prompt_components(')[1].split('\n@router.', 1)[0]
    assert 'vault_pieces = {} if token_caller(request) else {' in pieces
    usage = src.split('async def get_piece_usage(')[1].split('\n@router.', 1)[0]
    assert 'if token_caller(request):' in usage and 'n not in vault_prompts' in usage and 'vault_keys.get(ctype, {})' in usage
