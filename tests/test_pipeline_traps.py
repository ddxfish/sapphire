"""[REGRESSION_GUARD] One bad value must not break every turn (found by the pre-release hunt, 2.18).

Each of these was a single value, from a file a person can edit or a plugin anyone can write, that failed
every turn of a chat or of the whole app until it was found and fixed by hand.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize('value, want', [(10, 10), ('10', 10), (10.5, 10), ('5.5', 5), (None, 7), ('many', 7), (0, 7), (-3, 7), (True, 1)])
def test_a_count_from_the_settings_is_a_whole_number_whatever_was_saved(value, want):
    from core.chat.chat_streaming import _whole
    assert _whole(value, 7) == want
    list(range(_whole(value, 7)))
    [1, 2, 3][:_whole(value, 7)]


def test_the_counts_are_read_through_it_everywhere_a_turn_loops():
    stream = (ROOT / 'core' / 'chat' / 'chat_streaming.py').read_text()
    assert 'range(config.MAX_TOOL_ITERATIONS)' not in stream and '[:config.MAX_PARALLEL_TOOLS]' not in stream
    assert '< config.MAX_PARALLEL_TOOLS' not in stream
    tasks = (ROOT / 'core' / 'continuity' / 'execution_context.py').read_text()
    assert tasks.count('_whole(') >= 2


def test_what_a_plugin_adds_to_the_prompt_is_made_text_and_a_null_context_is_empty():
    """prompt_inject: one None appended by one plugin raised in the join, in every chat. custom_context:
    a stored null raised on every turn of that chat."""
    src = (ROOT / 'core' / 'chat' / 'chat.py').read_text()
    fire = src.index('hook_runner.fire("prompt_inject", inject_event)')
    join = src.index('chr(10).join(context_parts)')
    made_text = src.index('context_parts = [p if isinstance(p, str) else str(p) for p in context_parts if p is not None]')
    assert fire < made_text < join
    assert "chat_settings.get('custom_context', '').strip()" not in src
    parts = ['who she is', None, 42, 'the scene']
    parts = [p if isinstance(p, str) else str(p) for p in parts if p is not None]
    assert chr(10).join(parts) == 'who she is\n42\nthe scene'


def test_a_tool_call_written_with_no_arguments_is_a_call_with_none():
    src = (ROOT / 'core' / 'chat' / 'chat_tool_calling.py').read_text()
    assert 'function_call_data["function_call"]["arguments"]' not in src
    assert 'function_call_data["function_call"].get("arguments") or {}' in src


def test_a_task_with_no_chat_that_ends_without_an_answer_says_so():
    """It reported success and delivered nothing: someone writing to her bot was simply ignored."""
    src = (ROOT / 'core' / 'continuity' / 'executor.py').read_text()
    lane = src[src.index('P3-T5 (background/ephemeral path') - 900:src.index('P3-T5 (background/ephemeral path')]
    assert 'elif not response and getattr(ctx, "degraded_reason", None):' in lane
    assert 'result["degraded"] = ctx.degraded_reason' in lane and 'CONTINUITY_TASK_ERROR' in lane
