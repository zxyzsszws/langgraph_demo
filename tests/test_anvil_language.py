"""Limits what language may reach the model.

The system prompt is English, so every other piece of text sent to the model
must be English too. Mixed-language instruction context measurably degrades
tool-call accuracy and makes output language drift.

What counts as "reaching the model":

- tool descriptions (sent as the API ``tools`` parameter every turn)
- tool result text and exception messages (become ``ToolMessage``)
- guard rejection messages (also ``ToolMessage``)
- mode reminders (appended to the end of messages)
- ``AGENTS.md`` (injected as ``<project_context>``)
- skill metadata and bodies

What does NOT count, and may stay Chinese:

- ``anvil/docs/`` design documents
- Chinese comments in code
- CLI text shown to the human
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from anvil.context import build_system_prompt
from anvil.middleware.guard import GuardMiddleware, _check_command, _check_path
from anvil.tools.bash import bash as bash_tool
from anvil.tools.edit import edit as edit_tool
from anvil.tools.read import read as read_tool
from anvil.tools.write import write as write_tool

#: CJK ideographs plus the CJK punctuation/fullwidth-forms blocks
CJK = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")

#: Repository root -- two levels up from this test file
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def cjk_count(text: str) -> int:
    return len(CJK.findall(str(text)))


# ---------------------------------------------------------------- 工具描述
@pytest.mark.parametrize(
    "tool",
    [read_tool, edit_tool, write_tool, bash_tool],
)
def test_tool_description_is_english(tool):
    """Tool descriptions ship in the API ``tools`` payload on every request."""
    desc = tool.description or ""
    assert desc, f"{tool.name} has no description"
    assert cjk_count(desc) == 0, (
        f"{tool.name} description contains CJK: "
        f"{[ln for ln in desc.splitlines() if CJK.search(ln)][:3]}"
    )


@pytest.mark.parametrize(
    "tool",
    [read_tool, edit_tool, write_tool, bash_tool],
)
def test_tool_arg_descriptions_are_english(tool):
    """Argument descriptions are part of the JSON schema sent to the model."""
    for arg, spec in (tool.args or {}).items():
        text = str(spec.get("description", ""))
        assert cjk_count(text) == 0, f"{tool.name}.{arg} description has CJK: {text}"


# ---------------------------------------------------------------- 系统提示
def test_system_prompt_is_english(tmp_path, monkeypatch):
    """The full system prompt, including AGENTS.md, must contain no CJK."""
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path / "home"))
    sp = build_system_prompt(cwd=PROJECT_ROOT)
    assert cjk_count(sp.text) == 0, (
        "system prompt contains CJK in sections: "
        f"{[k for k, v in sp.sections.items() if cjk_count(v)]}"
    )


def test_agents_md_is_english():
    """AGENTS.md is injected verbatim as ``<project_context>``."""
    path = PROJECT_ROOT / "AGENTS.md"
    assert path.exists()
    text = path.read_text(encoding="utf-8")
    assert cjk_count(text) == 0, (
        "AGENTS.md contains CJK: "
        f"{[ln for ln in text.splitlines() if CJK.search(ln)][:3]}"
    )


# ---------------------------------------------------------------- 模式提示
def test_mode_reminders_are_english(tmp_path):
    from anvil.middleware.reminder import build_build_reminder, build_plan_reminder

    assert cjk_count(build_plan_reminder(tmp_path)) == 0
    assert cjk_count(build_build_reminder()) == 0


# ---------------------------------------------------------------- 护栏消息
def test_guard_rejection_is_english():
    g = GuardMiddleware(allowed_tools={"read"})
    for reason in (
        _check_command("rm -rf /"),
        _check_path("/etc/passwd"),
    ):
        assert reason, "expected a rejection reason"
        assert cjk_count(reason) == 0, reason


def test_guard_tool_allowlist_message_is_english():
    from anvil.middleware.guard import _reject

    class FakeRequest:
        tool_call = {"name": "write", "args": {}, "id": "c1"}

    msg = _reject(FakeRequest(), "write is not allowed")
    assert cjk_count(msg.content) == 0, msg.content


# ---------------------------------------------------------------- 同步契约
def test_reject_markers_match_guard_output():
    """``api/messages.py`` recognizes rejections by string prefix.

    If the guard's wording changes and these markers do not, the web UI
    silently renders rejected tool calls as ordinary results.
    """
    from anvil.api.messages import _REJECT_MARKERS
    from anvil.middleware.guard import _reject

    class FakeRequest:
        tool_call = {"name": "write", "args": {}, "id": "c1"}

    blocked = _reject(FakeRequest(), "Path is outside the workspace: /etc").content

    g = GuardMiddleware(allowed_tools={"read"})

    class Disallowed:
        tool_call = {"name": "write", "args": {"path": "x"}, "id": "c2"}

    denied = g.wrap_tool_call(Disallowed(), lambda r: "EXEC").content

    g2 = GuardMiddleware(allowed_tools=set())

    class Nothing:
        tool_call = {"name": "read", "args": {"path": "x"}, "id": "c3"}

    empty = g2.wrap_tool_call(Nothing(), lambda r: "EXEC").content

    from anvil.api.messages import _is_rejected

    for text in (blocked, denied, empty):
        assert _is_rejected(text), (
            f"rejection not recognized by _REJECT_MARKERS: {text!r}\n"
            f"markers = {_REJECT_MARKERS}"
        )
