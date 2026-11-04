"""CLI 路径的子代理接线测试。

CLI 不走 ``ApiService`` —— 它自己建 agent、自己 ``invoke()``。所以
``context=`` 得**单独**接线。

漏了会怎样: CLI 里的 ``subagent`` 工具会返回「工具在此环境不可用」。
用户看到的是一句莫名其妙的拒绝, 不知道是功能坏了还是配置问题。

所以这里断言 ``invoke`` 真的收到了 ``context=``。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


@pytest.fixture()
def fake_agent(monkeypatch):
    """把 CLI 的 agent 换成假的, 顺便录下 ``invoke`` 收到的参数。"""
    from anvil.cli import agent as cli_agent

    captured: dict = {}

    class FakeAgent:
        def invoke(self, payload, config=None, context=None):
            captured["context"] = context
            captured["config"] = config
            captured["payload"] = payload
            return {"messages": []}

    class FakeInstance:
        profile_name = "build"

        def __init__(self, *a, **k):
            pass

        def create(self, checkpointer=None):
            return FakeAgent()

        def build_prompt(self):
            class P:
                text = "fake prompt"

            return P()

    monkeypatch.setattr(cli_agent, "BuildAgent", FakeInstance)
    monkeypatch.setattr(cli_agent, "PlanAgent", FakeInstance)
    monkeypatch.setattr(cli_agent, "create_chat_model", lambda *a, **k: None)
    return captured


def test_cli_one_shot_passes_subagent_context(fake_agent, monkeypatch, tmp_path):
    """一次性调用 (``python -m anvil "问题"``) 必须带 ``context=``。"""
    from anvil.cli import agent as cli_agent

    monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["anvil", "hello"])

    cli_agent.main()

    assert "context" in fake_agent, "invoke 没被调用"
    ctx = fake_agent["context"]
    assert ctx is not None, "invoke 没带 context —— CLI 的子代理会答「工具不可用」"
    assert ctx.cwd == str(tmp_path)
    assert ctx.depth == 0
    assert ctx.runner is not None


def test_subagent_context_helper_builds_context(tmp_path):
    """``_subagent_context`` 要返回带 runner / cwd / depth 的上下文。"""
    from anvil.cli.agent import _subagent_context
    from anvil.tools.subagent import SubagentContext

    ctx = _subagent_context(str(tmp_path))

    assert isinstance(ctx, SubagentContext)
    assert ctx.cwd == str(tmp_path)
    assert ctx.depth == 0
    # runner 必须存在 —— 没有它工具会答「不可用」
    assert ctx.runner is not None


def test_cli_source_passes_context_to_invoke():
    """静态守卫: 两个 ``invoke`` 调用都得带 ``context=``。

    为什么要有这条: 上面两条测试只覆盖了一次性调用路径。交互模式
    (``current_agent()`` 那个) 有**另一个** ``invoke``, 有人把那里的
    ``context=`` 删掉, 测试照样绿。
    """
    src = Path(__file__).resolve().parents[1] / "anvil" / "cli" / "agent.py"
    text = src.read_text(encoding="utf-8")

    invokes = text.count(".invoke(")
    with_context = text.count("context=_subagent_context(")
    assert invokes >= 2, f"找不到 invoke 调用 (找到 {invokes} 处)"
    assert with_context >= invokes, (
        f"有 {invokes} 处 invoke 但只有 {with_context} 处传了 context —— "
        "CLI 的子代理会答「工具不可用」"
    )
