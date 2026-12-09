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

