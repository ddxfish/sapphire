"""A task run in a chat set to one private provider runs on that provider (2026-12-10).

A chat pinned to a provider ticked "Local / private server" never falls back:
"This chat is set to X only, so nothing else was tried." A scheduled task in
that chat brought its own brain (the task's, its persona's, or Auto) and was
handed the chat's whole history. So the nightly /compact-daily task of a
local-only chat sent its transcript to whatever cloud model Auto picked,
every night, while the summary itself was written on the local pin.
Found by the Opus hunt on local memory, walking the owner's two-chat setup."""
import pytest

from core.chat.llm_providers import resolve
from core.continuity.executor import ContinuityExecutor

keep = ContinuityExecutor._keep_to_the_chats_private_pin


MIXED = {'glm-local': {'enabled': True}, 'claude': {'enabled': True}}
ALL_LOCAL = {'glm-local': {'enabled': True}, 'other-local': {'enabled': True}, 'claude': {'enabled': False}}


@pytest.fixture(autouse=True)
def one_private_provider(monkeypatch):
    monkeypatch.setattr(resolve, 'is_local', lambda key, conf=None: key in ('glm-local', 'other-local'))
    monkeypatch.setattr(resolve, 'providers_config', lambda: MIXED)


@pytest.mark.parametrize('task, chat, runs_on', [
    # the task defers (Auto), or its persona brought a cloud pair: the chat's private pin wins
    ({'provider': 'auto', 'model': ''}, {'llm_primary': 'glm-local', 'llm_model': 'glm-5'}, ('glm-local', 'glm-5')),
    ({'provider': 'claude', 'model': 'opus'}, {'llm_primary': 'glm-local', 'llm_model': ''}, ('glm-local', '')),
    ({}, {'llm_primary': 'glm-local', 'llm_model': 'glm-5'}, ('glm-local', 'glm-5')),
    # the task's own provider is private too: it stands
    ({'provider': 'other-local', 'model': 'q'}, {'llm_primary': 'glm-local', 'llm_model': 'glm-5'}, ('other-local', 'q')),
    # a chat on Auto, or set to a cloud provider, promises nothing: untouched
    ({'provider': 'auto', 'model': ''}, {'llm_primary': 'auto'}, ('auto', '')),
    ({'provider': 'claude', 'model': 'opus'}, {}, ('claude', 'opus')),
    ({'provider': 'auto', 'model': ''}, {'llm_primary': 'claude', 'llm_model': 'opus'}, ('auto', '')),
    ({'provider': 'glm-local', 'model': 'x'}, {'llm_primary': 'claude', 'llm_model': 'opus'}, ('glm-local', 'x')),
])
def test_a_task_in_a_private_pinned_chat_runs_on_the_chats_provider(task, chat, runs_on):
    settings = dict(task)
    keep(settings, chat)
    assert (settings.get('provider', 'auto'), settings.get('model', '')) == runs_on


OUT_OF_AUTO = {'glm-local': {'enabled': True}, 'claude': {'enabled': True, 'use_as_fallback': False}}


@pytest.mark.parametrize('task, chat, runs_on', [
    # the chat is on Auto and Auto can only land on private models: her turns there read
    # private-model memory, so a task naming the cloud provider left out of Auto runs on Auto
    ({'provider': 'claude', 'model': 'opus'}, {}, ('auto', '')),
    ({'provider': 'claude', 'model': 'opus'}, {'llm_primary': 'auto'}, ('auto', '')),
    ({'provider': 'glm-local', 'model': 'x'}, {}, ('glm-local', 'x')),         # a private one stands
    ({'provider': 'auto', 'model': ''}, {}, ('auto', '')),
    ({}, {}, ('auto', '')),
    # a private chat's own gate refuses a cloud task with words: left to it
    ({'provider': 'claude', 'model': 'opus'}, {'private_chat': True}, ('claude', 'opus')),
    ({'provider': 'claude', 'model': 'opus'}, {'llm_primary': 'none'}, ('claude', 'opus')),
])
def test_a_task_in_a_chat_whose_auto_only_reaches_private_models_stays_on_them(monkeypatch, task, chat, runs_on):
    monkeypatch.setattr(resolve, 'providers_config', lambda: OUT_OF_AUTO)
    settings = dict(task)
    keep(settings, chat)
    assert (settings.get('provider', 'auto'), settings.get('model', '')) == runs_on


def test_when_private_cannot_be_told_the_task_runs_on_its_chats_own_provider(monkeypatch):
    """The chat's provider is where its words already go: never a worse answer."""
    monkeypatch.setattr(resolve, 'is_local', lambda key, conf=None: 1 / 0)
    settings = {'provider': 'auto', 'model': ''}
    keep(settings, {'llm_primary': 'glm-local', 'llm_model': 'glm-5'})
    assert (settings['provider'], settings['model']) == ('glm-local', 'glm-5')


def _run_in_chat(chat_settings, task):
    from unittest.mock import MagicMock, patch
    system = MagicMock()
    sm = system.llm_chat.session_manager
    sm.read_chat_settings.return_value = chat_settings
    sm.read_chat_messages.return_value = [{'role': 'user', 'content': 'something only the local model should read'}]
    sm.append_messages_to_chat.return_value = True
    hold = MagicMock()
    hold.cancel_flag = False
    system.llm_chat.begin_stream.return_value = (hold, 'sid', 'sunshine')
    ex = ContinuityExecutor(system)
    result = {'success': False, 'errors': [], 'responses': [], 'iterations_completed': 0}
    with patch('core.continuity.execution_context.ExecutionContext') as EC:
        ctx = EC.return_value
        ctx.run.return_value = 'reply'
        ctx.degraded_reason = None
        ctx.cancelled = False
        ctx.new_messages = [{'role': 'user', 'content': 'ping'}, {'role': 'assistant', 'content': 'reply'}]
        ex._run_foreground(dict(task), result, target_chat='sunshine')
    return EC.call_args.args[2], sm.read_chat_messages.call_args


TASK = {'name': 'nightly', 'chat_target': 'sunshine', 'initial_message': 'Run /compact-daily.',
        'prompt': 'default', 'toolset': 'none', 'tts_enabled': False}


def test_the_nightly_task_of_a_local_only_chat_is_run_on_the_chats_model():
    """The whole lane: the context is built for the chat's provider, and the
    chat's history is read for it, not for the task's Auto."""
    settings, read = _run_in_chat({'llm_primary': 'glm-local', 'llm_model': 'glm-5'}, {**TASK, 'provider': 'auto'})
    assert (settings['provider'], settings['model']) == ('glm-local', 'glm-5')
    assert read.kwargs['provider'] == 'glm-local'
    settings, read = _run_in_chat({'llm_primary': 'glm-local', 'llm_model': 'glm-5'},
                                  {**TASK, 'provider': 'claude', 'model': 'opus'})
    assert (settings['provider'], settings['model']) == ('glm-local', 'glm-5')


def test_a_task_in_an_ordinary_chat_keeps_its_own_model():
    settings, read = _run_in_chat({'llm_primary': 'claude', 'llm_model': 'opus'}, {**TASK, 'provider': 'auto'})
    assert settings['provider'] == 'auto' and read.kwargs['provider'] == 'auto'
    settings, _ = _run_in_chat({}, {**TASK, 'provider': 'claude', 'model': 'sonnet'})
    assert (settings['provider'], settings['model']) == ('claude', 'sonnet')


# The mirror (the hunt before Blue, 2026-12-10): a task on a private model run
# in a chat set to a cloud provider. Its tool results and answer are that
# chat's history, sent to the cloud provider on the chat's next turn.

def test_a_task_written_into_a_cloud_chat_reads_memory_as_that_cloud():
    settings, _ = _run_in_chat({'llm_primary': 'claude', 'llm_model': 'opus'}, {**TASK, 'provider': 'glm-local'})
    assert settings['provider'] == 'glm-local' and settings['reads_as_cloud'] is True
    settings, _ = _run_in_chat({'llm_primary': 'glm-local', 'llm_model': 'glm-5'}, {**TASK, 'provider': 'auto'})
    assert settings['reads_as_cloud'] is False


def test_a_task_written_into_a_chat_on_auto_reads_as_cloud_while_a_cloud_provider_is_in_reach(monkeypatch):
    """The chat's next turn can land on the cloud provider and is sent what
    the task wrote. With every provider Auto can use private, it cannot."""
    settings, _ = _run_in_chat({}, {**TASK, 'provider': 'glm-local'})
    assert settings['reads_as_cloud'] is True
    monkeypatch.setattr(resolve, 'providers_config', lambda: ALL_LOCAL)
    settings, _ = _run_in_chat({}, {**TASK, 'provider': 'glm-local'})
    assert settings['reads_as_cloud'] is False


def test_read_by_cloud_fails_closed(monkeypatch):
    assert resolve.read_by_cloud({'llm_primary': 'claude'}) is True
    assert resolve.read_by_cloud({'llm_primary': 'glm-local'}) is False
    assert resolve.read_by_cloud({'llm_primary': 'auto'}) is True and resolve.read_by_cloud({}) is True
    assert resolve.read_by_cloud({'llm_primary': 'auto'}, ALL_LOCAL) is False and resolve.read_by_cloud({}, ALL_LOCAL) is False
    # no turns of its own, and a task in it brings any model: nothing is promised there
    assert resolve.read_by_cloud({'llm_primary': 'none'}, ALL_LOCAL) is True
    assert resolve.read_by_cloud(None, ALL_LOCAL) is True                    # settings that could not be read
    monkeypatch.setattr(resolve, 'is_local', lambda key, conf=None: 1 / 0)
    assert resolve.read_by_cloud({'llm_primary': 'glm-local'}) is True


def test_the_run_tells_her_tools_who_reads_it():
    """ExecutionContext carries it into tool_context, where the memory
    engine's reader rule looks (palace_tools._read_by_others)."""
    import inspect
    from core.continuity import execution_context
    src = inspect.getsource(execution_context)
    assert "reader='cloud' if self.task_settings.get('reads_as_cloud') else None" in src
    from core.chat.function_manager import set_tool_context, tool_context
    try:
        assert set_tool_context(None, provider='glm-local', reader='cloud')['reader'] == 'cloud'
        assert 'reader' not in set_tool_context(None, provider='glm-local', reader=None)
    finally:
        tool_context.set(None)
