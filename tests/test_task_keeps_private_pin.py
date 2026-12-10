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


@pytest.fixture(autouse=True)
def one_private_provider(monkeypatch):
    monkeypatch.setattr(resolve, 'is_local', lambda key, conf=None: key in ('glm-local', 'other-local'))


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
