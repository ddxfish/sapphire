"""The spice of a chat that is not the one on screen (core/chat/turn_spice.py).

Krem's ruling, 2026-12-05 (fork C): such a chat wears a spice of its OWN, from
its own set, at its own rhythm. tests/test_turn_golden.py holds the line a
turn is sent; these are the rules of the pick.
"""
import random

import pytest

from core import prompts, prompt_state
from core.chat import turn_spice, stream_brain
from core.spice_sets import spice_set_manager

SPICES = {'tone': ['Be dry.', 'Be warm.', 'Be brisk.'], 'length': ['Shorter.', 'Longer.'], 'unused': ['Never.']}
SETS = {'default': {'categories': ['length'], 'emoji': ''}, 'dry': {'categories': ['tone'], 'emoji': ''}}


@pytest.fixture(autouse=True)
def world(monkeypatch):
    monkeypatch.setattr(turn_spice, '_held', {})
    monkeypatch.setattr(prompts.prompt_manager, '_spices', {k: list(v) for k, v in SPICES.items()})
    monkeypatch.setattr(spice_set_manager, '_sets', {k: dict(v) for k, v in SETS.items()})
    monkeypatch.setattr(prompt_state, 'random', random.Random(7))


def test_the_lines_come_from_the_chats_own_set():
    assert set(turn_spice.pool({'spice_set': 'dry'})) == set(SPICES['tone'])
    assert set(turn_spice.pool({})) == set(SPICES['length']), "a chat that names no set: `default`"
    assert set(turn_spice.pool({'spice_set': 'deleted-set'})) == set(SPICES['length']), "a set that is gone: `default`"
    for turn in range(1, 40):
        assert turn_spice.line_for('aside', {'spice_set': 'dry', 'spice_turns': 1}, turn) in SPICES['tone']


def test_with_no_set_at_all_every_line_is_in_the_pool(monkeypatch):
    monkeypatch.setattr(spice_set_manager, '_sets', {})
    assert len(turn_spice.pool({'spice_set': 'dry'})) == 6


def test_it_turns_over_on_the_chats_own_rhythm_and_never_repeats_a_line_back_to_back():
    settings = {'spice_set': 'dry', 'spice_turns': 3}
    worn = [turn_spice.line_for('aside', settings, turn) for turn in range(1, 13)]
    assert worn[0] and worn[0] == worn[1], "turns 1 and 2: the first pick"
    for turn in (3, 6, 9, 12):
        assert worn[turn - 1] != worn[turn - 2], f"a new line at turn {turn}"
        if turn < 12:
            assert worn[turn - 1] == worn[turn] == worn[turn + 1], "held until the next third turn"


def test_a_chat_with_spice_off_wears_none_and_forgets_its_line():
    assert turn_spice.line_for('aside', {'spice_set': 'dry'}, 1)
    assert turn_spice.line_for('aside', {'spice_set': 'dry', 'spice_enabled': False}, 2) == ''
    assert turn_spice._held == {}


def test_a_chat_whose_set_changed_does_not_keep_a_line_from_the_old_one():
    assert turn_spice.line_for('aside', {'spice_set': 'dry', 'spice_turns': 50}, 1) in SPICES['tone']
    assert turn_spice.line_for('aside', {'spice_set': 'default', 'spice_turns': 50}, 2) in SPICES['length']


def test_an_empty_set_wears_nothing(monkeypatch):
    monkeypatch.setattr(spice_set_manager, '_sets', {'default': {'categories': ['gone'], 'emoji': ''}})
    assert turn_spice.line_for('aside', {}, 1) == '' and turn_spice._held == {}


def test_each_chat_keeps_its_own_line():
    a = turn_spice.line_for('aside', {'spice_set': 'dry', 'spice_turns': 99}, 1)
    b = turn_spice.line_for('kitchen', {'spice_set': 'default', 'spice_turns': 99}, 1)
    assert a in SPICES['tone'] and b in SPICES['length']
    assert turn_spice.line_for('aside', {'spice_set': 'dry', 'spice_turns': 99}, 2) == a


def test_the_turn_in_progress_wears_the_line_its_rail_gave_it(monkeypatch):
    token = stream_brain.set_own({'system_prompt': 'x', 'tools': None, 'spice': 'Be warm.'})
    try:
        assert turn_spice.worn() == 'Be warm.', "the open chat's own typed turn"
    finally:
        stream_brain.reset_own(token)
    token = stream_brain.set_override({'chat': 'aside', 'settings': {}, 'spice': 'Be dry.'})
    try:
        assert turn_spice.worn() == 'Be dry.'
    finally:
        stream_brain.reset_override(token)
    token = stream_brain.set_override({'chat': 'aside', 'settings': {}, 'spice': ''})
    try:
        assert turn_spice.worn() == '', "its own chat has spice off: none, not the open chat's"
    finally:
        stream_brain.reset_override(token)
    # a carrier nobody gave a line (the prompt preview of another chat, a guest): what ITS chat holds
    held = turn_spice.line_for('previewed', {'spice_enabled': True}, 1)
    assert held
    token = stream_brain.set_override({'chat': 'previewed', 'settings': {}})
    try:
        assert turn_spice.worn() == held
    finally:
        stream_brain.reset_override(token)
    token = stream_brain.set_override({'chat': '', 'settings': {}})              # no chat at all: none
    try:
        assert turn_spice.worn() == ''
    finally:
        stream_brain.reset_override(token)


def test_with_no_turn_at_all_a_page_reads_the_line_of_the_chat_on_screen(monkeypatch):
    import types
    import core.api_fastapi as api
    line = turn_spice.line_for('desk', {'spice_enabled': True}, 1)
    sm = types.SimpleNamespace(get_active_chat_name=lambda: 'desk')
    monkeypatch.setattr(api, 'get_system', lambda: types.SimpleNamespace(llm_chat=types.SimpleNamespace(session_manager=sm)))
    assert line and turn_spice.worn() == line
    sm.get_active_chat_name = lambda: 'another'
    assert turn_spice.worn() == ''
