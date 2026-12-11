"""Private-model memory is read only in a chat that stays on private models (2026-12-10).

A chat on Auto with a local and a cloud provider switched on: one turn lands
on the local model, reads private-model memories and says them; the next turn
lands on the cloud provider and is sent that reply as the chat's history.
Nobody switched anything. So a turn reads as a private model only where every
later turn of the chat does too: the chat is set to ONE private provider, or
it is on Auto and every provider Auto can use is private. The same rule a
chat room's seats got (core/rooms.heard_by_cloud).

Driven through the real engine (tests/turn_rig.py); what her tools are told
about the reader is what is asserted. Mind Palace's reader rule takes that
word (its own test: test_private_model.py, "core says reader='cloud'").
"""
import pytest

import core.api_fastapi  # noqa: F401
import turn_rig
from turn_rig import PROVIDER_KEY, TEMPLATE
from core.chat import function_manager

CLOUD = {'enabled': True, 'template': TEMPLATE, 'model': 'far-1', 'display_name': 'Far away'}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


@pytest.fixture
def told(monkeypatch):
    """What each turn told her tools: (provider, reader)."""
    seen, real = [], function_manager.set_tool_context

    def spy(scopes=None, **fields):
        if 'provider' in fields:
            seen.append((fields.get('provider'), fields.get('reader')))
        return real(scopes, **fields)
    monkeypatch.setattr(function_manager, 'set_tool_context', spy)
    return seen


def _providers(rig, **more):
    from core.settings_manager import settings
    mine = dict(settings._config['LLM_CUSTOM_PROVIDERS'])
    rig.mp.setitem(settings._config, 'LLM_CUSTOM_PROVIDERS', {**mine, **more})


def _turn(rig, told, **chat):
    del told[:]
    assert rig.sm.set_named_chat_settings('open', chat)
    rig.say('Hello.')
    rig.web('hi')
    assert len(told) == 1, told
    return told[0]


def test_a_chat_set_to_one_private_provider_reads_as_private(rig, told):
    _providers(rig, far=CLOUD)                                     # a cloud provider is on, and out of this chat's reach
    assert _turn(rig, told, llm_primary=PROVIDER_KEY) == (PROVIDER_KEY, None)


def test_a_chat_on_auto_reads_as_cloud_while_a_cloud_provider_is_in_reach(rig, told):
    assert _turn(rig, told, llm_primary='auto') == (PROVIDER_KEY, None)        # every provider is private
    _providers(rig, far=CLOUD)
    assert _turn(rig, told, llm_primary='auto') == (PROVIDER_KEY, 'cloud'), \
        "the turn landed on the local model; the next one can land on the cloud provider and is sent its words"


def test_a_cloud_provider_left_out_of_auto_or_switched_off_is_not_in_reach(rig, told):
    _providers(rig, far={**CLOUD, 'use_as_fallback': False})
    assert _turn(rig, told, llm_primary='auto') == (PROVIDER_KEY, None)
    _providers(rig, far={**CLOUD, 'enabled': False})
    assert _turn(rig, told, llm_primary='auto') == (PROVIDER_KEY, None)
