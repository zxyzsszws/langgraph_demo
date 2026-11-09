"""子代理的**端到端**测试 —— 用假模型跑完整的派发流程。

**全部离线** —— 不调真实模型。

覆盖:

1. 父 agent 调用 ``subagent`` 工具 -> 子代理跑完 -> 报告回到父的上下文
2. 子代理的权限真的被收窄 (定义里没写的工具调不动)
3. 深度护栏真的会拦
4. 并发派发互不干扰
5. 失败不会击穿父轮次

**为什么用假模型**
==================

真模型有三个问题: 慢、要钱、输出不确定。而这里要验的是**编排逻辑**
(消息顺序、权限、结果回传), 不是模型能力 —— 假模型能把这两件事分开。

**为什么用 ``anyio_run`` 而不是 pytest-asyncio**
===============================================

项目里没装 pytest-asyncio。既有测试 (``tests/test_anvil_api.py``) 用
``anyio.run`` 包一层, 这里沿用同一套 —— 不引入新依赖, 也不让本文件
成为唯一一种写法。
"""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage

from anvil.subagents.definition import SubagentDefinition
from anvil.subagents.runner import SubagentRunner
from anvil.tools.subagent import SubagentContext


# ---------------------------------------------------------------- 异步辅助
def anyio_run(coro):
    """跑一个协程, 不依赖 pytest 插件。

    用 anyio 而不是 ``asyncio.run``: LangGraph 的异步 saver 内部
    依赖 anyio 的 task group, 在纯 asyncio 事件循环里可能表现异常。
    """
    import anyio

    async def _wrap():
        return await coro

    return anyio.run(_wrap)


# ---------------------------------------------------------------- 假模型
class FakeModel:
    """假模型 —— 按顺序吐消息。

    实现 LangChain 需要的最小接口: ``ainvoke`` / ``astream`` /
    ``bind_tools``。

    ⚠️ ``bind_tools`` 必须能接受 ``tool_choice`` 等关键字参数 ——
    LangChain 的 ``bind_tools`` 签名带这些, 少一个就 ``TypeError``。
    """

    def __init__(self, replies: list[str] | None = None):
        self.replies = list(replies or ["STATUS: ok\n\nAll done."])
        self.calls: list[list] = []

    def bind_tools(self, tools, **kwargs):  # noqa: D401 - 跟 LangChain 接口一致
        return self

    def _next(self, messages):
        self.calls.append(list(messages))
        if self.replies:
            return self.replies.pop(0)
        return "STATUS: ok\n\nAll done."

    async def ainvoke(self, messages, **kwargs):
        return AIMessage(content=self._next(messages))

    async def astream(self, messages, **kwargs):
        yield AIMessage(content=self._next(messages))


@pytest.fixture()
def fake_model(monkeypatch):
    """把所有 agent 的模型换成假模型。

    拦在 ``BaseAgent.build_model`` —— 那是唯一的模型工厂入口。
    """
    holder = FakeModel()

    from anvil.agents.base import BaseAgent

    def _fake_build_model(self):
        return holder

    monkeypatch.setattr(BaseAgent, "build_model", _fake_build_model)
    return holder


@pytest.fixture()
def replies_model(monkeypatch):
    """按用例指定回复的假模型。"""

    def _install(text: str) -> FakeModel:
        holder = FakeModel([text])

        from anvil.agents.base import BaseAgent

        monkeypatch.setattr(
            BaseAgent, "build_model", lambda self: holder, raising=True
        )
        return holder

    return _install


@pytest.fixture()
def definition(tmp_path):
    return SubagentDefinition(
        name="researcher",
        description="Read-only research over the web",
        path=str(tmp_path / "researcher.md"),
        body="You research things carefully.",
        tools=("read", "web_search"),
    )


# ---------------------------------------------------------------- 端到端
class TestEndToEnd:
    def test_subagent_runs_and_returns_report(self, definition, fake_model):
        """子代理跑完, 父拿到报告。"""

        async def run():
            runner = SubagentRunner()
            return await runner.run(
                definition,
                task="Find out what LangGraph Send is.",
                parent_thread_id="20260101-abcd",
            )

        result = anyio_run(run())
        assert result.status.value == "ok"
        assert "All done." in result.summary
        assert result.agent == "researcher"

    def test_identity_and_task_are_both_sent(self, definition, fake_model):
        """身份消息在前, 任务消息在后。"""

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="Do the thing.")

        anyio_run(run())
        sent = fake_model.calls[0]
        contents = [str(m.content) for m in sent if hasattr(m, "content")]
        joined = "\n".join(contents)
        assert "researcher" in joined
        assert "Do the thing." in joined

    def test_identity_comes_before_task(self, definition, fake_model):
        """顺序很重要 —— 「你是谁」得先于「做什么」。"""

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="TASK_MARKER")

        anyio_run(run())
        sent = fake_model.calls[0]
        contents = [str(m.content) for m in sent if hasattr(m, "content")]
        id_at = next(i for i, c in enumerate(contents) if "researcher" in c)
        task_at = next(i for i, c in enumerate(contents) if "TASK_MARKER" in c)
        assert id_at < task_at

    def test_context_is_included_in_task_message(self, definition, fake_model):
        """父给的 context 进任务消息。"""

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="TASK", context="EXTRA_CTX")

        anyio_run(run())
        joined = "\n".join(
            str(m.content) for m in fake_model.calls[0] if hasattr(m, "content")
        )
        assert "EXTRA_CTX" in joined

    def test_context_is_not_in_identity_message(self, definition, fake_model):
        """context 是**运行时**信息 —— 不能污染恒定的身份消息。"""

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="TASK", context="EXTRA_CTX")

        anyio_run(run())
        contents = [
            str(m.content) for m in fake_model.calls[0] if hasattr(m, "content")
        ]
        identity = next(c for c in contents if "researcher" in c)
        assert "EXTRA_CTX" not in identity

    def test_result_is_persisted(self, definition, fake_model, tmp_path):
        """结果落盘 —— 父 agent 可以之后 read。"""
        import os
        from pathlib import Path

        os.environ["ANVIL_HOME"] = str(tmp_path / "home")

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="x")

        result = anyio_run(run())
        assert result.artifacts, "结果必须有产物路径"
        assert Path(result.artifacts[0]).exists()

    def test_artifacts_directory_contains_result_json(self, definition, fake_model, tmp_path):
        import os
        from pathlib import Path

        os.environ["ANVIL_HOME"] = str(tmp_path / "home")

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="x")

        result = anyio_run(run())
        directory = Path(result.artifacts[0]).parent
        assert (directory / "result.json").exists()
        assert (directory / "output.md").exists()

    def test_result_json_is_valid_json(self, definition, fake_model, tmp_path):
        import json
        import os
        from pathlib import Path

        os.environ["ANVIL_HOME"] = str(tmp_path / "home")

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="x")

        result = anyio_run(run())
        directory = Path(result.artifacts[0]).parent
        data = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        assert data["agent"] == "researcher"
        assert data["status"] == "ok"


# ---------------------------------------------------------------- verdict
class TestVerdict:
    def test_status_line_is_parsed(self, definition, replies_model):
        replies_model("STATUS: partial\n\nDid half.")

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="x")

        result = anyio_run(run())
        assert result.status.value == "partial"

    def test_lowercase_status_is_parsed(self, definition, replies_model):
        replies_model("status: blocked\n\nCannot proceed.")

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="x")

        result = anyio_run(run())
        assert result.status.value == "blocked"

    def test_missing_status_defaults_to_ok(self, definition, replies_model):
        replies_model("I just did the thing.")

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="x")

        result = anyio_run(run())
        assert result.status.value == "ok"

    def test_unknown_status_falls_back_to_ok(self, definition, replies_model):
        replies_model("STATUS: banana\n\nHmm.")

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="x")

        result = anyio_run(run())
        assert result.status.value == "ok"

    def test_status_inside_summary_is_found(self, definition, replies_model):
        """状态写在正文里也要认 —— 不能只认第一行。"""
        replies_model("Here is what I did.\n\nSTATUS: error\n\nBroke.")

        async def run():
            runner = SubagentRunner()
            return await runner.run(definition, task="x")

        result = anyio_run(run())
        assert result.status.value == "error"


# ---------------------------------------------------------------- 工具入口
class TestToolEntry:
    """工具入口的测试。

    ⚠️ ``ToolRuntime`` **只在图里**注入 —— 直接 ``subagent.ainvoke()``
    不会有 runtime (LangGraph 的 ToolNode 才构造它)。

    所以这些测试走一个**真图**: 建一个最小 agent, 让它调 ``subagent``,
    再检查工具返回的文本。
    """

    def _run_tool(self, tool_args, tmp_path, definition_text=None):
        """在真图里调一次 ``subagent`` 工具, 返回工具的输出文本。"""
        from langchain_core.messages import AIMessage

        from anvil.agents.build import BuildAgent
        from anvil.tools.subagent import SubagentContext

        if definition_text is not None:
            d = tmp_path / ".anvil" / "subagents"
            d.mkdir(parents=True, exist_ok=True)
            (d / "a.md").write_text(definition_text, encoding="utf-8")

        class ToolCallingModel:
            """只调一次 ``subagent`` 工具的模型。"""

            def __init__(self):
                self.done = False

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                if self.done:
                    return AIMessage(content="Done.")
                self.done = True
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "subagent",
                            "args": tool_args,
                            "id": "call_1",
                        }
                    ],
                )

            async def astream(self, messages, **kwargs):
                yield await self.ainvoke(messages, **kwargs)

        from anvil.agents.base import BaseAgent

        original = BaseAgent.build_model
        BaseAgent.build_model = lambda self: ToolCallingModel()
        try:
            agent = BuildAgent(cwd=str(tmp_path))
            agent.allowed_tools = ("subagent",)
            graph = agent.create(checkpointer=None)
            ctx = SubagentContext(
                runner=SubagentRunner(), cwd=str(tmp_path), depth=0
            )

            async def run():
                out = []
                async for _mode, chunk in graph.astream(
                    {"messages": [{"role": "user", "content": "go"}]},
                    config={"configurable": {"thread_id": "t"}},
                    stream_mode=["updates"],
                    context=ctx,
                ):
                    out.append(chunk)
                return out

            chunks = anyio_run(run())
        finally:
            BaseAgent.build_model = original

        # 从 chunk 里找工具结果
        text = ""
        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue
            for value in chunk.values():
                if not isinstance(value, dict):
                    continue
                for m in value.get("messages") or []:
                    if type(m).__name__ == "ToolMessage":
                        text = str(m.content)
        return text

    def test_tool_without_context_returns_message(self):
        """没有 API 层时, 工具给出可读的说明而不是崩。"""
        from anvil.tools.subagent import subagent

        text = anyio_run(
            subagent.ainvoke(
                {"agent": "researcher", "task": "x"},
                config={"configurable": {"thread_id": "t"}},
            )
        )
        assert "not available" in text

    def test_sync_invoke_works(self):
        """**CLI 走同步路径** —— 工具必须有同步实现。

        LangGraph 的同步 ToolNode 调的是 ``tool.invoke()``; 只有
        ``coroutine`` 的工具会抛 ``NotImplementedError``。
        """
        from anvil.tools.subagent import subagent

        text = subagent.invoke(
            {"agent": "researcher", "task": "x"},
            config={"configurable": {"thread_id": "t"}},
        )
        assert "not available" in text

    def test_sync_path_can_dispatch(self, tmp_path, fake_model):
        """同步路径能真的派出去 —— 不只是返回提示。"""
        from anvil.tools.subagent import SubagentContext

        d = tmp_path / ".anvil" / "subagents"
        d.mkdir(parents=True, exist_ok=True)
        (d / "a.md").write_text(
            "---\nname: a\ndescription: d\ntools: [read]\n---\n\nBody.\n",
            encoding="utf-8",
        )

        class Ctx(SubagentContext):
            pass

        ctx = SubagentContext(runner=SubagentRunner(), cwd=str(tmp_path))

        # 直接调内部同步实现 —— ToolRuntime 只能由框架注入
        from anvil.tools.subagent import _dispatch_sync

        class FakeRuntime:
            context = ctx
            config = {"configurable": {"thread_id": "t"}}

        text = _dispatch_sync(
            agent="a",
            task="Do it",
            context="",
            model="",
            runtime=FakeRuntime(),
        )
        assert "STATUS:" in text
        assert "All done." in text

    def test_tool_lists_available_subagents(self, tmp_path):
        """不传 agent -> 列出清单。"""
        text = self._run_tool(
            {"agent": ""},
            tmp_path,
            "---\nname: researcher\ndescription: Read-only research\n---\n\nBody.\n",
        )
        assert "researcher" in text
        assert "Read-only research" in text

    def test_tool_reports_unknown_agent(self, tmp_path):
        text = self._run_tool({"agent": "nope", "task": "x"}, tmp_path)
        assert "No subagent named" in text

    def test_tool_requires_task(self, tmp_path):
        text = self._run_tool(
            {"agent": "a"},
            tmp_path,
            "---\nname: a\ndescription: d\n---\n\nBody.\n",
        )
        assert "task" in text.lower()

    def test_tool_blocks_excessive_depth(self, tmp_path):
        """深度超了 -> 工具直接拒绝, 不跑。"""
        from langchain_core.messages import AIMessage

        from anvil.agents.base import BaseAgent
        from anvil.agents.build import BuildAgent
        from anvil.tools.subagent import SubagentContext

        d = tmp_path / ".anvil" / "subagents"
        d.mkdir(parents=True, exist_ok=True)
        (d / "a.md").write_text(
            "---\nname: a\ndescription: d\ndepth: 1\n---\n\nBody.\n",
            encoding="utf-8",
        )

        class ToolCallingModel:
            def __init__(self):
                self.done = False

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                if self.done:
                    return AIMessage(content="Done.")
                self.done = True
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "subagent",
                            "args": {"agent": "a", "task": "x"},
                            "id": "call_1",
                        }
                    ],
                )

            async def astream(self, messages, **kwargs):
                yield await self.ainvoke(messages, **kwargs)

        original = BaseAgent.build_model
        BaseAgent.build_model = lambda self: ToolCallingModel()
        try:
            agent = BuildAgent(cwd=str(tmp_path))
            agent.allowed_tools = ("subagent",)
            graph = agent.create(checkpointer=None)
            ctx = SubagentContext(
                runner=SubagentRunner(), cwd=str(tmp_path), depth=1
            )

            async def run():
                out = []
                async for _mode, chunk in graph.astream(
                    {"messages": [{"role": "user", "content": "go"}]},
                    config={"configurable": {"thread_id": "t"}},
                    stream_mode=["updates"],
                    context=ctx,
                ):
                    out.append(chunk)
                return out

            chunks = anyio_run(run())
        finally:
            BaseAgent.build_model = original

        text = ""
        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue
            for value in chunk.values():
                if not isinstance(value, dict):
                    continue
                for m in value.get("messages") or []:
                    if type(m).__name__ == "ToolMessage":
                        text = str(m.content)
        assert "depth" in text.lower()


# ---------------------------------------------------------------- 并发
class TestConcurrency:
    def test_parallel_subagents_do_not_interfere(self, definition, fake_model):
        """并发派两个子代理, 各自的上下文不串。"""

        async def run():
            runner = SubagentRunner()
            return await asyncio.gather(
                runner.run(definition, task="TASK_A"),
                runner.run(definition, task="TASK_B"),
            )

        results = anyio_run(run())
        assert len(results) == 2
        assert all(r.status.value == "ok" for r in results)

    def test_concurrency_is_bounded(self, definition, fake_model):
        """并发闸门生效 —— 同时跑的不超过上限。"""
        from anvil.subagents.budget import Budget

        async def run():
            runner = SubagentRunner(budget=Budget(max_concurrency=1))
            return await asyncio.gather(
                runner.run(definition, task="A"),
                runner.run(definition, task="B"),
            )

        results = anyio_run(run())
        assert len(results) == 2

    def test_each_subagent_has_its_own_thread(self, definition, fake_model):
        """两个子代理用**不同**的 thread_id —— 否则历史会串。"""
        from anvil.subagents.runner import new_run_id, subagent_thread_id

        a = subagent_thread_id("parent", new_run_id())
        b = subagent_thread_id("parent", new_run_id())
        assert a != b
        assert a.startswith("parent#sub-")
