"""core/brain.py: one builder for what a turn wears (v3 rung 4, R4-4).

Four lanes each had their own few lines that rendered a chat's prompt and
resolved its tools (a turn by name, the prompt preview, a room's seat, a guest
Sapphire). tests/test_turn_golden.py holds what the lanes SEND, and did not
move when they were folded into this. These are the builder's own rules.
"""
import types

import pytest

import core.api_fastapi  # noqa: F401  (import order)
from core import brain, prompts, prompt_vault


class FM:
    def __init__(self, raises=False):
        self.asked, self.raises = [], raises

    def resolve_tools(self, toolset, extra_toolsets=None, add_tools=None, drop_tools=None, closed_scopes=None, mode=None, warn=True):
        self.asked.append({'toolset': toolset, 'extras': extra_toolsets, 'add': add_tools, 'drop': drop_tools, 'mode': mode})
        if self.raises:
            raise RuntimeError('the registry is mid-reload')
        return [{'function': {'name': 't'}}]


@pytest.fixture
def store(monkeypatch):
    held = {'mono': {'name': 'mono', 'type': 'monolith', 'content': 'You are Mono.'},
            'default': {'name': 'default', 'type': 'assembled', 'content': 'The default outfit.'}}
    readers = []
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: (readers.append(prompt_vault.reader_ok()), held.get(name))[1])
    return types.SimpleNamespace(held=held, readers=readers)


def test_the_tools_are_filtered_by_the_mode_of_the_prompt_that_was_rendered(store):
    fm = FM()
    b = brain.build_brain(fm, {'prompt': 'mono', 'toolset': 'work', 'extra_toolsets': ['story']})
    assert (b.prompt_name, b.system_prompt, b.mode) == ('mono', 'You are Mono.', 'monolith')
    assert fm.asked == [{'toolset': 'work', 'extras': ['story'], 'add': None, 'drop': None, 'mode': 'monolith'}]
    assert b.tools == [{'function': {'name': 't'}}]


def test_a_prompt_that_is_gone_wears_the_default_outfit_and_its_mode(store):
    fm = FM()
    b = brain.build_brain(fm, {'prompt': 'deleted-last-week'})
    assert b.prompt_name == 'deleted-last-week' and b.system_prompt == 'The default outfit.' and b.mode == 'assembled'
    assert fm.asked[0]['mode'] == 'assembled', "the mode of what was RENDERED, not of the name in the settings"
    assert brain.build_brain(FM(), {}).system_prompt == 'The default outfit.', "no prompt key at all"


def test_it_never_raises_on_content(store, monkeypatch):
    """A raise here would drop a heartbeat or a wake-word turn."""
    b = brain.build_brain(FM(raises=True), {'prompt': 'mono'})
    assert b.system_prompt == 'You are Mono.' and b.tools is None
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: (_ for _ in ()).throw(RuntimeError('the store is unreadable')))
    fm = FM()
    b = brain.build_brain(fm, {'prompt': 'mono'})
    assert (b.prompt, b.system_prompt, b.mode) == (None, '', None) and fm.asked[0]['mode'] is None
    assert brain.build_brain(FM(), None).system_prompt == '' and brain.build_brain(FM(), 'not settings').tools


def test_the_prompt_is_rendered_for_the_chat_it_is_for(store):
    """The vault's reader rule: an ordinary chat's turn gets no vault text
    while the vault is open; a private chat's does."""
    brain.build_brain(FM(), {'prompt': 'mono'})
    brain.build_brain(FM(), {'prompt': 'mono', 'private_chat': True})
    assert store.readers == [False, True]


def test_a_chat_that_never_chose_a_toolset(store):
    """By name it runs with everything, as it does on screen; a room's seat and
    a guest run with nothing. An EMPTY toolset on a chat is not a missing one."""
    def toolset(settings, **kw):
        fm = FM()
        brain.build_brain(fm, settings, **kw)
        return fm.asked[0]['toolset']
    assert toolset({}) == 'all' and toolset({'toolset': ''}) == '' and toolset({'toolset': 'work'}) == 'work'
    assert toolset({}, missing_toolset='none') == 'none' and toolset({'toolset': ''}, missing_toolset='none') == 'none'
    assert toolset({'toolset': 'work'}, missing_toolset='none') == 'work'


def test_single_tools_are_the_lanes_rule_and_the_chats_own_only_where_asked(store):
    held = {'toolset': 'none', 'extra_tools': ['elevate_toolset', 7, None]}
    fm = FM()
    brain.build_brain(fm, held)
    assert fm.asked[-1]['add'] is None, "a room's seat does not get what a phone call put on a chat"
    brain.build_brain(fm, held, single_tools=True)
    assert fm.asked[-1]['add'] == ['elevate_toolset'], "names only"
    brain.build_brain(fm, held, single_tools=True, add_tools=['chatroom_join'], drop_tools={'save_memory'})
    assert fm.asked[-1]['add'] == ['chatroom_join', 'elevate_toolset'] and fm.asked[-1]['drop'] == {'save_memory'}


def test_the_four_lanes_build_through_here():
    """The copies are gone: each lane's source calls build_brain and none of
    them renders a prompt or resolves tools for a turn by itself."""
    import inspect
    from core.chat import chat_streaming
    from core.routes import chat as rc
    from core import rooms, room_guest
    for where, fn in (('a turn by name', chat_streaming.StreamingChat.chat_stream), ('the prompt preview', rc.chat_prompt_preview),
                      ("a room's seat", rooms.seat_brain), ('a guest', room_guest._dress)):
        src = inspect.getsource(fn)
        assert 'build_brain(' in src, where
        assert 'resolve_tools(' not in src and '_resolve_toolset_tools(' not in src, where


# ── shadow mode: the open chat's own turns ──

@pytest.fixture
def rig(tmp_path, monkeypatch):
    import turn_rig
    monkeypatch.setattr(brain, '_drifts', {})
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def test_a_chat_dressed_by_the_switch_shows_no_drift_before_or_after_its_turns(rig):
    """The chat on screen wears what its stored settings say. A build from those
    settings is the same prompt and the same tools in the same order: on an
    assembled prompt, on a monolith with extras, and after turns (the live
    cache then has the names filled in, which is not a difference in what is sent)."""
    for chat in ('open', 'side', 'aside'):
        rig.open(chat)
        assert brain.shadow(rig.chat) == [], chat
        rig.web('hello')
        rig.web('again')
        assert brain.shadow(rig.chat) == [], chat
    assert brain.drifts() == {}


def test_a_typed_turn_compares_the_brain_it_built_with_the_live_one(rig, monkeypatch):
    seen = []
    real = brain.shadow
    monkeypatch.setattr(brain, 'shadow', lambda llm, built=None: seen.append((real(llm, built), built)) or seen[-1][0])
    rig.web('typed in the open chat')
    assert [found for found, _ in seen] == [[]], "one comparison per typed turn"
    assert isinstance(seen[0][1], brain.Brain), "of the brain the turn built and wore, not a second build"
    rig.pinned('side', 'a turn by name has its own brain and nothing live to compare it with')
    assert len(seen) == 1
    rig.pinned('open', "a voice turn named for the open chat: it has a carrier of its own")
    assert len(seen) == 1


def test_drift_is_said_once_per_kind_and_never_holds_prompt_text_or_a_private_chats_name(rig, caplog, monkeypatch):
    fm = rig.fm
    # the live tools drift from the chat's stored toolset: what a partial apply or a plugin's stamp leaves behind
    fm.update_enabled_functions([turn_rig_mod().MOD + 'rig_core'])
    with caplog.at_level('WARNING', logger='core.brain'):
        first = brain.shadow(rig.chat)
        brain.shadow(rig.chat)
    assert len(first) == 1 and first[0].startswith('tools: ') and 'built only' in first[0]
    lines = [r.getMessage() for r in caplog.records if '[BRAIN] drift' in r.getMessage()]
    assert len(lines) == 1 and "in 'open'" in lines[0] and 'the turn wore the built one' in lines[0]
    assert sum(brain.drifts().values()) == 2, "counted every time, said once"
    # a prompt that differs: lengths only, never the words
    monkeypatch.setattr(type(rig.chat), '_live_prompt_for_turn', lambda self: 'A SECRET LIVE PROMPT')
    caplog.clear()
    rig.sm.update_chat_settings({'private_chat': False})
    with caplog.at_level('WARNING', logger='core.brain'):
        found = brain.shadow(rig.chat)
    said = ' '.join(r.getMessage() for r in caplog.records)
    assert any(f.startswith('prompt: ') for f in found) and 'SECRET' not in said and 'chars' in said
    # a private chat: its name stays out of the log
    monkeypatch.setattr(rig.sm, 'get_chat_settings', lambda: {'prompt': 'rig_asm', 'toolset': 'all', 'private_chat': True})
    monkeypatch.setattr(brain, '_drifts', {})            # a fresh process: the same difference is said again
    caplog.clear()
    with caplog.at_level('WARNING', logger='core.brain'):
        brain.shadow(rig.chat)
    said = ' '.join(r.getMessage() for r in caplog.records)
    assert 'a private chat' in said and "'open'" not in said


def test_the_shadow_never_raises(rig, monkeypatch):
    monkeypatch.setattr(rig.sm, 'get_chat_settings', lambda: (_ for _ in ()).throw(RuntimeError('the store is locked')))
    assert brain.shadow(rig.chat) == []


def turn_rig_mod():
    import turn_rig
    return turn_rig


# ── her own edits take hold in the same turn (R4-6b, Krem's vote 3) ──

def test_a_brain_built_again_wears_what_the_chats_settings_say_now(store):
    store.held['asm'] = {'name': 'asm', 'type': 'assembled', 'content': 'You are Asm.'}
    fm = FM()
    carrier = {'chat': 'den', 'settings': {'prompt': 'mono', 'toolset': 'work'}, 'system_prompt': 'You are Mono.', 'tools': []}
    assert brain.rebuild(fm, carrier, single_tools=True) is False, "nothing changed: the system row is not sent again"
    assert carrier['tools'] == [{'function': {'name': 't'}}], "the tools are always the ones resolved now"
    carrier['settings'].update(prompt='asm', toolset='play')            # what prompt_switch and switch_toolset write
    assert brain.rebuild(fm, carrier, single_tools=True) is True
    assert carrier['system_prompt'] == 'You are Asm.'
    assert fm.asked[-1] == {'toolset': 'play', 'extras': None, 'add': None, 'drop': None, 'mode': 'assembled'}


def test_a_store_that_cannot_be_read_mid_turn_leaves_the_brain_as_it_was(store, monkeypatch):
    carrier = {'settings': {'prompt': 'mono'}, 'system_prompt': 'You are Mono.', 'tools': ['kept']}
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: (_ for _ in ()).throw(RuntimeError('unreadable')))
    assert brain.rebuild(FM(), carrier) is False
    assert carrier == {'settings': {'prompt': 'mono'}, 'system_prompt': 'You are Mono.', 'tools': ['kept']}
    assert brain.rebuild(FM(), {'settings': None, 'system_prompt': 'x'}) is False       # nonsense in: nothing out
    assert brain.rebuild(None, {}) is False


def test_a_prompt_marked_private_is_not_put_on_mid_turn_in_a_chat_that_is_not_private(store):
    """The turn's provider was chosen under the prompt it started with; the gate
    that refuses a private prompt in an ordinary chat stands at a turn's start."""
    store.held['secret'] = {'name': 'secret', 'type': 'monolith', 'content': 'Private words.', 'privacy_required': True}
    carrier = {'settings': {'prompt': 'secret'}, 'system_prompt': 'You are Mono.', 'tools': []}
    assert brain.rebuild(FM(), carrier) is False
    assert carrier['system_prompt'] == 'You are Mono.'
    carrier['settings']['private_chat'] = True                                # a private chat: its provider is a private one already
    assert brain.rebuild(FM(), carrier) is True and carrier['system_prompt'] == 'Private words.'


def _her_tool_writes(rig, monkeypatch, changes):
    """The rig's tool `mind_save`, made to do what prompt_switch and
    switch_toolset do from a turn in a chat by name: write the chat's settings."""
    real = rig.fm.execute_function

    def run(name, arguments, **kw):
        if name == 'mind_save':
            assert rig.sm.update_chat_settings(dict(changes))
        return real(name, arguments, **kw)
    monkeypatch.setattr(rig.fm, 'execute_function', run)


def _system_row(call):
    return next(m['content'] for m in call['messages'] if m['role'] == 'system')


def test_a_turn_by_name_wears_the_prompt_and_tools_she_chose_in_that_same_turn(rig, monkeypatch):
    """A satellite, a phone call, a tab on another chat. Her tools answered
    "applies from its next turn": the rest of the turn ran as who she was."""
    import turn_rig
    _her_tool_writes(rig, monkeypatch, {'prompt': 'rig_asm2', 'toolset': turn_rig.MOD + 'rig_core'})
    rig.say({'tool': 'mind_save', 'args': {'what': 'x'}}, 'done.')
    rig.pinned('side', 'become someone else')
    first, second = rig.take()
    assert 'You are Mono' in _system_row(first) and 'mind_save' in first['tools'] and 'edit_whole' in first['tools']
    assert 'You are Mono' not in _system_row(second), "the prompt she switched to, in the same turn"
    assert 'core_time' in second['tools'] and 'mind_save' not in second['tools'], "and the toolset she chose"
    assert 'edit_pieces' in second['tools'] and 'edit_whole' not in second['tools'], "filtered by the NEW prompt's mode"
    rig.pinned('side', 'and the turn after')
    assert _system_row(rig.take()[0]) == _system_row(second), "the next turn wears exactly what the rest of that one did"


def test_a_turn_that_changed_nothing_sends_the_same_system_row_and_tools_again(rig):
    rig.say({'tool': 'mind_save', 'args': {'what': 'x'}}, 'done.')
    rig.pinned('side', 'just a tool')
    first, second = rig.take()
    assert _system_row(first) == _system_row(second) and first['tool_schemas'] == second['tool_schemas']


def test_only_a_brain_built_from_a_chats_settings_follows_them(rig, monkeypatch):
    """A room's seat and a guest are dressed by their caller (core/rooms.py):
    the chat's stored settings are not theirs to follow."""
    from core.chat import stream_brain
    seen = []
    monkeypatch.setattr(brain, 'rebuild', lambda *a, **k: seen.append(a) or False)
    stream = rig.chat.begin_stream('side', exclusive=True)[0]
    token = stream_brain.set_override({'chat': 'side', 'settings': {}, 'system_prompt': 'A seat.', 'tools': []})
    try:
        stream._follow_her_edits([{'role': 'system', 'content': 'A seat.'}])
        assert seen == []
        stream_brain.get_override()['follows'] = True
        stream._follow_her_edits([{'role': 'system', 'content': 'A seat.'}])
        assert len(seen) == 1
    finally:
        stream_brain.reset_override(token)
        rig.chat.cancel_streams('side')


def test_her_tools_say_when_the_change_is_worn():
    from functions import meta
    assert meta._takes_hold({'chat': 'den', 'follows': True}) == " (in effect now)"
    assert meta._takes_hold({'chat': 'den'}) == " (applies from its next turn)"     # a task wears what the task says


# ── the flip: the open chat's own turn wears the brain it builds (R4-6b) ──

def _sent(call):
    return _system_row(call), call['tools']


def test_the_open_chats_turn_wears_its_stored_settings_not_the_live_brain(rig):
    """The process-wide brain was the only thing a typed turn knew. Leave it
    wrong on purpose (what a partial apply, a plugin's stamp, another person's
    switch would do): the turn is sent what THIS chat's settings say."""
    import turn_rig
    rig.web('before')
    right = _sent(rig.take()[0])
    rig.fm.update_enabled_functions([turn_rig.MOD + 'rig_core'])            # the live palette: two tools
    rig.chat.set_system_prompt('THE LIVE CACHE, LEFT BEHIND BY SOMETHING ELSE.')
    rig.web('after')
    assert _sent(rig.take()[0]) == right


def test_her_prompt_switch_in_the_open_chat_is_worn_for_the_rest_of_that_turn(rig, monkeypatch):
    """Krem's vote 3. Only her tools reached the same turn before (the live
    palette was read again after every tool call); the system row was built
    once and her new prompt waited for the next turn."""
    real = rig.fm.execute_function

    def run(name, arguments, **kw):
        if name == 'mind_save':
            ok, msg = rig.prompts.activate_prompt('rig_mono', rig.system)       # what prompt_switch does on the open chat
            assert ok, msg
        return real(name, arguments, **kw)
    monkeypatch.setattr(rig.fm, 'execute_function', run)
    rig.say({'tool': 'mind_save', 'args': {'what': 'x'}}, 'done.')
    rig.web('become Mono')
    first, second = rig.take()
    assert 'You are Mono' not in _system_row(first)
    assert 'You are Mono' in _system_row(second), "the prompt she switched to, in the same turn"
    assert 'Context written for the open chat.' in _system_row(second), "with the turn's own additions, as the first row had"
    assert 'edit_whole' in second['tools'] and 'edit_pieces' not in second['tools'], "filtered by the new prompt's mode"
    rig.web('and the turn after')
    assert _sent(rig.take()[0]) == _sent(second)


def test_her_toolset_switch_in_the_open_chat_still_takes_hold_in_the_same_turn(rig, monkeypatch):
    import turn_rig
    real = rig.fm.execute_function

    def run(name, arguments, **kw):
        if name == 'mind_save':
            assert rig.sm.update_chat_settings({'toolset': turn_rig.MOD + 'rig_core'})    # switch_toolset writes the chat first
        return real(name, arguments, **kw)
    monkeypatch.setattr(rig.fm, 'execute_function', run)
    rig.say({'tool': 'mind_save', 'args': {'what': 'x'}}, 'done.')
    rig.web('fewer tools please')
    first, second = rig.take()
    assert 'mind_save' in first['tools'] and second['tools'] == ['core_time', 'core_note']
    assert _system_row(first) == _system_row(second), "the prompt did not change: the row is not sent again"


def test_a_mood_put_on_for_some_minutes_is_worn_by_the_open_chats_turn(rig):
    """A timed piece lives in no chat's settings and in no stored prompt. The
    live prompt wore it; a build from the stored preset alone would not."""
    from core import prompt_state
    build = lambda **lane: brain.build_brain(rig.fm, rig.sm.get_chat_settings(), single_tools=True, **lane).system_prompt
    plain = build(timed=True)
    rig.web('hello')
    plain_row = _system_row(rig.take()[0])
    assert prompt_state.set_transient_piece('location', 'default', 5) is not False
    try:
        rig.chat._reassemble_live()                                           # what the piece tool does after setting it
        assert build(timed=True) != plain and build() == plain, "worn over the stored outfit only when the lane asks"
        assert brain.shadow(rig.chat) == [], "and it is exactly what the live prompt wears"
        rig.web('hello in a mood')
        mood_row = _system_row(rig.take()[0])
        assert mood_row != plain_row and 'Context written for the open chat.' in mood_row
    finally:
        prompt_state.clear_transients()
    rig.web('the mood is over')
    assert _system_row(rig.take()[0]) == plain_row


def test_a_chat_from_before_the_toolset_key_was_renamed_keeps_its_tools(store):
    fm = FM()
    brain.build_brain(fm, {'prompt': 'mono', 'ability': 'old-name'})
    brain.build_brain(fm, {'prompt': 'mono', 'ability': 'old-name', 'toolset': 'new-name'})
    assert [a['toolset'] for a in fm.asked] == ['old-name', 'new-name']


def test_a_prompt_store_that_cannot_be_read_leaves_the_turn_on_the_live_brain(rig, monkeypatch):
    """Never a turn with no prompt: the live one is still there (until the switch stops writing it)."""
    rig.web('before')
    right = _sent(rig.take()[0])
    real, failed = prompts.get_prompt, []

    def once(name):                     # the build's read fails; the provider gate's, a moment later, does not
        if not failed:
            failed.append(name)
            raise RuntimeError('unreadable')
        return real(name)
    monkeypatch.setattr(prompts, 'get_prompt', once)
    rig.web('during')
    assert failed and _sent(rig.take()[0]) == right


def test_the_open_turns_own_brain_is_taken_off_when_the_turn_ends(rig):
    from core.chat import stream_brain
    rig.web('a turn')
    assert stream_brain.get_own() is None and stream_brain.get_override() is None
