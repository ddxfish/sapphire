"""A task's tool step keeps its reasoning ONCE (2026-11-30).

openai_compat hands back a reasoning model's tool-call reply with the
reasoning both in `content` (wrapped, or substituted for empty content) and in
`thinking`. ExecutionContext saved both: the UI drew two identical think
blocks per tool step, and history replay sent the inline copy to the model on
every later turn (the strip was skipped whenever `thinking` was set).
"""
from unittest.mock import patch

from core import think
from core.chat.history import ConversationHistory
from test_execctx_retry import _build_ctx, _text_response, _tool_call_response

R = "I should check the calendar first."


def _run_with(content):
    tc = _tool_call_response()
    tc.content, tc.thinking = content, R
    ctx, _ = _build_ctx({"prompt": "p", "toolset": "t"}, [tc, _text_response("done")])
    with patch("core.chat.history.count_tokens", return_value=10):
        ctx.run("go")
    return next(m for m in ctx.new_messages if m.get("tool_calls"))


def test_tool_step_row_holds_reasoning_only_in_thinking():
    for content in (R, think.wrap(R, "Let me look.")):   # substituted, and wrapped ahead of prose
        row = _run_with(content)
        assert row["content"] == "" and row["thinking"] == R


def test_rows_saved_before_the_fix_show_once_and_never_replay():
    h = ConversationHistory()
    h.messages = [{"role": "user", "content": "go"},
                  {"role": "assistant", "content": think.wrap(R), "thinking": R,
                   "tool_calls": [{"id": "c1", "type": "function",
                                   "function": {"name": "x", "arguments": "{}"}}]},
                  {"role": "tool", "tool_call_id": "c1", "name": "x", "content": "ok"},
                  {"role": "assistant", "content": "done"}]
    shown = h.get_messages_for_display()[1]["content"]
    assert [k for k, _, _ in think.segments(shown)].count("think") == 1
    with patch("core.chat.history.count_tokens", return_value=10):
        sent = h.get_messages_for_llm()
    assert not any(R in str(m.get("content", "")) for m in sent)
