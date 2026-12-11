"""An ordinary chat on `default` wears the factory outfit while the person wears a private one (2.18 stage A1).

Krem, 2026-12-09: "B, sure, we wear the factory outfit."

`default` is no stored prompt: it is the outfit the person wears now. While
they sat in a private chat on a private persona, every turn into an ORDINARY
chat on `default` was refused by the prompt gate: the kitchen speaker into
the main chat, a phone call, the cadence tick, a room seat, an MCP ask, and
their own ordinary chat after the vault locked over a private preset. The
rule a task already had (prompts.task_default) is the chat lane's now
(prompts.default_for):
 1. such a turn wears the FACTORY outfit, and answers;
 2. OPENING an ordinary chat takes a private outfit off;
 3. her tools, the pages and the game room's seat read `default` by the same
    rule (the page tests are in test_pages_show_what_the_turn_wears.py).
A chat that NAMES a private preset is still refused (test_provider_resolve.py).
"""
import pytest

import core.api_fastapi  # noqa: F401
import turn_rig
from turn_rig import PROVIDER_KEY
from core import prompt_crud, prompt_state, prompts

SECRET = 'You are Vesper, and nobody outside this room hears of you.'
STOCK = 'You are the stock character.'          # the rig's piece for the factory outfit's character


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """The person wears a PRIVATE preset (they opened a private chat on it).
    'kitchen' is an ordinary chat on `default`; the pointer is on 'open'."""
    r = turn_rig.Rig(tmp_path, monkeypatch)
    pm = prompts.prompt_manager
    monkeypatch.setitem(pm._components['character'], 'vesper', SECRET)
    monkeypatch.setitem(pm._scenario_presets, 'vesper', {
        'character': 'vesper', 'location': 'bench', 'relationship': 'peer', 'goals': 'none',
        'format': 'plain', 'scenario': 'default', 'extras': [], 'emotions': [], '_privacy_required': True})
    assert r.sm.create_chat('kitchen', {'prompt': 'default', 'toolset': 'all', 'llm_primary': PROVIDER_KEY,
                                        'spice_enabled': False, 'inject_datetime': False})
    assert prompts.apply_scenario('vesper')
    assert prompts.get_prompt('default')['privacy_required'] is True and SECRET in prompts.get_prompt('default')['content']
    yield r
    r.close()


def _system_text(call):
    return '\n'.join(str(m.get('content')) for m in call['messages'] if m.get('role') == 'system')


# ── 1. the turn ──

def test_a_turn_into_an_ordinary_chat_on_default_answers_in_the_factory_outfit(rig):
    """A satellite, the cadence tick, an MCP ask: a turn named for a chat."""
    rig.say('Hello from the kitchen.')
    out = rig.pinned('kitchen', 'are you there?')
    assert out['final'] == {'text': 'Hello from the kitchen.', 'cancelled': False, 'error': False}, out
    assert not [n for n in out['notices'] if 'private' in n.lower()]
    calls = rig.take()
    assert len(calls) == 1
    sent = _system_text(calls[0])
    assert STOCK in sent and SECRET not in sent and 'Vesper' not in str(calls[0]['messages'])
    assert prompt_state.get_active_preset_name() == 'vesper', "the person's own outfit was not touched by that turn"


def test_the_build_the_gate_and_her_tools_agree(rig, monkeypatch):
    from core import brain
    from core.chat.llm_providers.resolve import _prompt_gate
    from functions import meta
    ordinary, private = {'prompt': 'default'}, {'prompt': 'default', 'private_chat': True}
    there = brain.build_brain(rig.fm, ordinary)
    assert STOCK in there.system_prompt and SECRET not in there.system_prompt
    assert brain.prompt_shown(there)['privacy_required'] is False            # what a page reads
    assert SECRET in brain.build_brain(rig.fm, private).system_prompt        # a private chat wears what is worn
    _prompt_gate('default', private=False)                                   # not refused
    # her prompt tools read the same outfit: a piece tool in the ordinary chat starts from the
    # factory pieces, so it cannot copy the private persona into a plain preset
    monkeypatch.setattr(meta, '_my_settings', lambda strict=False: dict(ordinary))
    name, data = meta._my_prompt()
    assert name == 'default' and data['components']['character'] == 'sapphire' and SECRET not in data['content']
    monkeypatch.setattr(meta, '_my_settings', lambda strict=False: dict(private))
    assert meta._my_prompt()[1]['components']['character'] == 'vesper'
    # a chat with no prompt key, and one whose prompt is gone, wear `default` by the same rule
    for settings in ({}, {'prompt': 'deleted-last-week'}):
        assert SECRET not in brain.build_brain(rig.fm, settings).system_prompt
        assert SECRET in brain.build_brain(rig.fm, {**settings, 'private_chat': True}).system_prompt


def test_an_ordinary_outfit_is_worn_as_it_is(rig):
    """The rule only steps in for a private outfit."""
    assert prompts.apply_scenario('rig_asm2')
    worn = prompt_crud.default_for(False)
    assert worn.get('factory') is None and 'You are Rig' in worn['content']
    rig.say('Hi.')
    rig.pinned('kitchen', 'hello')
    assert 'You are Rig' in _system_text(rig.take()[0])


# ── 2. the switch ──

def test_opening_an_ordinary_chat_takes_the_private_outfit_off(rig):
    prompt_state.set_transient_piece('emotions', 'calm', 30)              # a mood tried on in the private chat
    rig.open('kitchen')
    assert prompt_state.get_active_preset_name() == 'default'
    assert prompts.get_prompt('default')['privacy_required'] is False
    assert prompt_state.live_state()['character'] == 'sapphire' and not prompt_state.get_transients()
    rig.say('Here.')
    out = rig.web('hello')                                                 # the person's own turn in it now
    assert out['final']['text'] == 'Here.' and SECRET not in _system_text(rig.take()[0])


def test_an_ordinary_chat_with_its_own_preset_wears_that(rig):
    rig.open('aside')                                                      # the rig's chat on the preset rig_asm2
    assert prompt_state.get_active_preset_name() == 'rig_asm2'
    assert prompts.get_prompt('default')['privacy_required'] is False


def test_an_ordinary_outfit_stays_on_across_a_switch(rig):
    """Only a PRIVATE outfit comes off: the person's own ordinary outfit on
    `default` is theirs to keep from chat to chat."""
    assert prompts.apply_scenario('rig_asm2')
    rig.open('kitchen')
    assert prompt_state.get_active_preset_name() == 'rig_asm2' and prompt_state.live_state()['character'] == 'rigchar'


# ── 3. her tool on another lane, the switch when the outfit cannot be read ──

def test_opening_an_ordinary_chat_still_drops_vault_pieces_when_the_outfit_cannot_be_read(rig, monkeypatch):
    """Two steps, two tries: an outfit that cannot be read leaves it on (a
    turn still never wears it: prompts.default_for reads any doubt as
    private) and the vault pieces still come off."""
    import core.api_fastapi as api
    dropped = []
    monkeypatch.setattr(prompts, 'get_prompt', lambda name: 1 / 0)
    monkeypatch.setattr(prompt_state, 'drop_vault_pieces', lambda: dropped.append(1) or True)
    api._apply_prompt_setting(rig.system, {'private_chat': False})
    assert dropped == [1] and prompt_state.get_active_preset_name() == 'vesper'


def test_a_task_into_a_private_chat_wears_what_a_turn_there_wears(rig):
    """`default` in a private chat is the outfit the person wears, for a task
    as for a turn by name: the two lanes must not disagree about one chat.
    (A private chat that should keep one persona names it as its prompt.)"""
    from core import brain
    from core.continuity.execution_context import ExecutionContext
    ctx = ExecutionContext.__new__(ExecutionContext)
    ctx.task_settings = {'prompt': 'default', 'chat_private': True, 'chat_target': 'diary'}
    ctx.session_manager = rig.sm
    text = ExecutionContext._build_prompt(ctx)
    assert SECRET in text and ctx._prompt_privacy_required is True
    assert SECRET in brain.build_brain(rig.fm, {'prompt': 'default', 'private_chat': True}).system_prompt
    # into an ORDINARY chat: the factory outfit, on both lanes
    ctx = ExecutionContext.__new__(ExecutionContext)
    ctx.task_settings = {'prompt': 'default', 'chat_private': False, 'chat_target': 'kitchen'}
    ctx.session_manager = rig.sm
    assert SECRET not in ExecutionContext._build_prompt(ctx) and ctx._prompt_privacy_required is False


def test_an_ordinary_outfit_wearing_a_vault_piece_is_not_worn_with_a_hole_in_it(rig, monkeypatch):
    """A closed reader renders no vault text: an ordinary preset whose
    character is a vault piece would be a prompt with no character. The task
    rule's own answer (prompt_crud._wears_a_vault_key): the factory outfit."""
    assert prompts.apply_scenario('rig_asm2')
    assert prompt_crud.default_for(False).get('factory') is None
    monkeypatch.setattr(prompt_crud, '_wears_a_vault_key', lambda: True)
    assert prompt_crud.default_for(False).get('factory') is True
    assert prompt_crud.default_for(True).get('factory') is None
