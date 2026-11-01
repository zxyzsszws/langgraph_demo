"""``show_progress`` 的日志格式。

它只做“看”, 但输出是调试时唯一的时间线来源 —— 格式退化了排查会变盲。
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from anvil.middleware.observer import (
    MSG_HISTORY,
    MSG_PREVIEW_CHARS,
    _brief,
    _clip,
    format_progress,
)


def run(state):
    """格式化一次。

    不直接调 ``show_progress``: ``@before_model`` 会把它包成 middleware
    对象, 从外面调不到原函数。所以纯逻辑抽到了 ``format_progress``。
    """
    return format_progress(state.get("messages") or [])


class TestBrief:
    def test_human_shows_content(self):
        assert "hello" in _brief(HumanMessage(content="hello"))

    def test_ai_shows_content(self):
        assert "answer" in _brief(AIMessage(content="answer"))

    def test_tool_marks_its_name(self):
        """一串 ToolMessage 不标名字就无从分辨是哪次调用。"""
        out = _brief(ToolMessage(content="data", tool_call_id="c1", name="read"))
        assert out.startswith("<read>")

    def test_tool_without_name_has_no_marker(self):
        out = _brief(ToolMessage(content="data", tool_call_id="c1"))
        assert not out.startswith("<")

    def test_tool_call_is_rendered_as_call(self):
        """工具调用消息的正文往往是空的，真正有用的是 tool_calls。"""
        m = AIMessage(
            content="",
            tool_calls=[{"name": "bash", "args": {"command": "ls"}, "id": "c1"}],
        )
        out = _brief(m)
        assert "bash(ls)" in out

    def test_tool_call_keeps_leading_text(self):
        m = AIMessage(
            content="Let me check.",
            tool_calls=[{"name": "read", "args": {"path": "a.py"}, "id": "c1"}],
        )
        out = _brief(m)
        assert out.startswith("Let me check.")
        assert "read(a.py)" in out

    def test_multiple_tool_calls(self):
        m = AIMessage(
            content="",
            tool_calls=[
                {"name": "bash", "args": {}, "id": "c1"},
                {"name": "read", "args": {"path": "b"}, "id": "c2"},
            ],
        )
        out = _brief(m)
        assert "bash" in out and "read" in out

    def test_reminder_is_summarized(self):
        """提示正文很长且每次都一样，只标身份。"""
        m = HumanMessage(content="<system-reminder>\n" + "x" * 500 + "\n</system-reminder>")
        out = _brief(m)
        assert out == "<system-reminder> ..."

    def test_single_line_output(self):
        """换行会让日志排版散架。"""
        out = _brief(HumanMessage(content="line1\nline2\n\nline3"))
        assert "\n" not in out

    def test_truncated(self):
        out = _brief(HumanMessage(content="x" * 1000))
        assert len(out) <= MSG_PREVIEW_CHARS + 3
        assert out.endswith("...")


class TestProgressLog:
    def test_empty_state(self):
        out = run({"messages": []})
        assert "共 0 条" in out

    def test_counts_all_messages(self):
        out = run({"messages": [HumanMessage(content=f"m{i}") for i in range(5)]})
        # 总共 5 条，但只回看 3 条 —— 数字差一眼能看出被截了
        assert "共 5 条" in out
        assert f"最近 {MSG_HISTORY} 条" in out

    def test_shows_chronological_order(self):
        """旧 -> 新。倒序会让读者反向重建时间线。"""
        msgs = [HumanMessage(content="first"), AIMessage(content="second")]
        out = run({"messages": msgs})
        assert out.index("first") < out.index("second")

    def test_indexes_are_absolute(self):
        """编号是全局下标，不是窗口内下标。"""
        msgs = [HumanMessage(content=f"m{i}") for i in range(6)]
        out = run({"messages": msgs})
        assert "#5" in out
        assert "#3" in out
        assert "#2" not in out

    def test_fewer_than_window(self):
        out = run({"messages": [HumanMessage(content="only")]})
        assert "最近 1 条" in out

    def test_does_not_mutate_state(self):
        state = {"messages": [HumanMessage(content="hi")]}
        run(state)
        assert len(state["messages"]) == 1


class TestClip:
    def test_short_untouched(self):
        assert _clip("abc", 10) == "abc"

    def test_whitespace_collapsed(self):
        assert _clip("a\n\n  b", 100) == "a b"

    def test_exact_boundary(self):
        assert _clip("abcd", 4) == "abcd"
        assert _clip("abcde", 4) == "abcd..."
