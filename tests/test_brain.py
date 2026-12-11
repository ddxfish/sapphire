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


# ── the open chat's own turns, on the real engine ──
# (While a process-wide prompt and tool list still existed beside the built
# brain, every typed turn compared the two and logged a `[BRAIN] drift` line:
# `brain.shadow`. With one source there is nothing to compare; it went with
# the prompt cache, v3 rung 4-6d.)

@pytest.fixture
def rig(tmp_path, monkeypatch):
    import turn_rig
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def test_what_a_page_is_shown_for_the_open_chat_is_what_its_turn_is_sent(rig):
    """One build, read twice: by the turn and by `open_brain` (the pages).
    On an assembled prompt, on a monolith with extras, before and after turns."""
    names = lambda tools: [t['function']['name'] for t in tools or []]
    for chat in ('open', 'side', 'aside'):
        rig.open(chat)
        for text in ('hello', 'again'):
            with rig._acting():
                shown = brain.open_brain(rig.chat)
            rig.web(text)
            call = rig.take()[0]
            assert call['tools'] == names(shown.tools), chat
            assert _system_row(call).startswith(_named(shown.system_prompt)), chat


def _named(text):
    return (text or '').replace('{user_name}', 'Tester').replace('{ai_name}', 'Sapphire')


def test_nothing_in_the_process_holds_a_prompt(rig):
    from core.chat.chat import LLMChat
    assert not hasattr(brain, 'shadow') and not hasattr(brain, 'drifts')
    for gone in ('current_system_prompt', '_prompt_reader', '_live_prompt_for_turn', '_reassemble_live', '_live_reader'):
        assert not hasattr(rig.chat, gone) and not hasattr(LLMChat, gone), gone


def test_the_two_prompt_names_kept_for_plugins(rig, caplog):
    """docs/plugin-author/hooks.md promised them."""
    with rig._acting():
        assert rig.chat.get_system_prompt_template() == brain.open_brain(rig.chat).system_prompt != ''
        rig.web('before')
        right = _sent(rig.take()[0])
        with caplog.at_level('WARNING'):
            assert rig.chat.set_system_prompt('SOMETHING A PLUGIN PUSHED') is False
    assert any('does nothing since v3' in r.getMessage() for r in caplog.records)
    rig.web('after')
    assert _sent(rig.take()[0]) == right, "it changes nothing"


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
    on_default = {'settings': {}, 'system_prompt': 'The default outfit.', 'tools': ['kept']}
    assert brain.rebuild(FM(), on_default) is False and on_default['system_prompt'] == 'The default outfit.', \
        "an unreadable store never swaps a chat on `default` into the factory outfit mid-turn"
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


def test_the_open_chats_turn_wears_its_stored_settings_whatever_the_person_is_wearing(rig):
    """The process-wide brain was the only thing a typed turn knew. What is
    left of it is the outfit the PERSON wears (core/prompt_state.py), which a
    chat on a named prompt does not read. Leave it wrong on purpose: the turn
    is sent what THIS chat's settings say."""
    from core import prompt_state
    rig.web('before')
    right = _sent(rig.take()[0])
    with rig._acting():
        prompt_state._assembled_state['character'] = 'sapphire'          # the stock one, not this chat's `rigchar`
        prompt_state._assembled_state['active_preset'] = 'something else'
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
    """A timed piece lives in no chat's settings and in no stored prompt: the
    person wears it, and the open chat's turn lays it over its stored outfit."""
    from core import prompt_state
    build = lambda **lane: brain.build_brain(rig.fm, rig.sm.get_chat_settings(), single_tools=True, **lane).system_prompt
    plain = build(timed=True)
    rig.web('hello')
    plain_row = _system_row(rig.take()[0])
    assert prompt_state.set_transient_piece('location', 'default', 5) is not False
    try:
        assert build(timed=True) != plain and build() == plain, "worn over the stored outfit only when the lane asks"
        with rig._acting():
            assert brain.open_brain(rig.chat).system_prompt == build(timed=True), "and a page shows it worn"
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


def test_a_prompt_store_that_fails_once_costs_the_turn_nothing(rig, monkeypatch):
    """The build's read of the prompt store fails; the turn builds once more
    where the prompt is sent (chat.py _get_system_prompt) and wears its own.
    It used to fall back to a process-wide prompt: whatever chat wrote it last."""
    rig.web('before')
    right = _sent(rig.take()[0])
    real, failed = prompts.get_prompt, []

    def once(name):                     # the build's read fails; the next, a moment later, does not
        if not failed:
            failed.append(name)
            raise RuntimeError('unreadable')
        return real(name)
    monkeypatch.setattr(prompts, 'get_prompt', once)
    rig.web('during')
    assert failed and _sent(rig.take()[0]) == right


def test_a_prompt_store_that_stays_unreadable_never_sends_another_chats_prompt(rig, monkeypatch):
    """The turn is REFUSED, fail closed: the provider gate cannot tell whether
    this chat's prompt is private (llm_providers/resolve.py _prompt_gate), so
    nothing is sent. There is no process-wide prompt left for such a turn to
    wear instead, which would have been another chat's, unseen by that gate."""
    from core.chat.llm_providers.resolve import PrivacyRefused
    rig.open('side')
    rig.web('a turn in another chat first')         # (its prompt was what the process held, once)
    rig.take()
    rig.open('open')

    def never(name):
        raise RuntimeError('unreadable')
    monkeypatch.setattr(prompts, 'get_prompt', never)
    with pytest.raises(PrivacyRefused):
        rig.web('during')
    assert rig.take() == [], "nothing reached the model"


def test_with_no_prompt_text_a_turn_says_so_in_plain_words(rig, monkeypatch):
    """Where the prompt is sent: no text on the turn's carrier and none from a
    build gives the words every by-name lane has always sent then."""
    from core.chat import stream_brain
    monkeypatch.setattr(brain, 'open_brain', lambda llm: (_ for _ in ()).throw(RuntimeError('unreadable')))
    token = stream_brain.set_own({'system_prompt': None, 'tools': None})
    try:
        with rig._acting():
            assert rig.chat._get_system_prompt()[0].startswith('System prompt not loaded.')
    finally:
        stream_brain.reset_own(token)


def test_the_open_turns_own_brain_is_taken_off_when_the_turn_ends(rig):
    from core.chat import stream_brain
    rig.web('a turn')
    assert stream_brain.get_own() is None and stream_brain.get_override() is None
