"""``subagent`` 工具 —— 派一个子代理出去干活。

**为什么是工具而不是 API**
==========================

父 agent 的「派活」是一个**运行时决定**的动作: 看情况决定派谁、派几个、
派什么任务。工具是这个决定的自然载体 —— 模型在对话里直接说「派个
researcher 去查 X」, 不需要用户先去配置什么。

**工具的职责边界**
==================

这个工具只做三件事:

1. 查定义 (找不到就报错, 让模型改用别的办法)
2. 派出去跑
3. 把结果渲染成给父 agent 看的文本

**它不做的事**: 不解析子代理的输出格式 (那是子代理自己的责任, 由
:mod:`anvil.subagents.runner` 兜底), 不替父 agent 做判断。

**``runtime`` 参数**
===================

工具需要拿到「子代理服务」才能派活。这个对象通过 LangGraph 的
``runtime.context`` 传进来。

.. important::

   ``runtime`` 的类型标注**必须是** ``ToolRuntime[...]``。

   试过的三种写法:

   - ``runtime: Any`` → **不注入**, 而且会出现在 ``args_schema`` 里。
     模型会以为要提供它, 于是瞎编一个传进来。
   - ``runtime: ToolRuntime`` → pydantic 生成不了 JSON Schema
     (``CallableSchema`` 报错), 工具清单接口会掉到兜底分支, 把
     ``runtime`` 暴露给模型。
   - ``runtime: ToolRuntime[SubagentContext, Any]`` → **正确**:
     框架注入, ``tool_call_schema`` 里没有它。

   代价: 带 ``ToolRuntime`` 标注的工具, ``args_schema.model_json_schema()``
   会抛异常。所以 :func:`anvil.api.catalog.list_tools` 必须优先用
   ``tool_call_schema`` (那是模型真正看到的 schema), 并显式剔除注入参数。

**同步 / 异步**
===============

父 agent 有两条路径: CLI 同步 (``invoke``), Web 异步 (``astream``)。

子代理的图必须异步跑 (它自己可能要调工具)。所以工具实现成
**async**, 同步路径由 :func:`run_subagent_sync` 兜底。

**权限**
========

``subagent`` 工具本身**不在**任何默认白名单里。父 agent 想用它,
必须显式允许 —— 因为「能派活」是**扩大**权限的能力 (子代理可能有父
没有的工具)。

护栏是唯一的执行点, 与 anvil 的既有约定一致。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from langchain_core.tools import StructuredTool, tool

from ..subagents.definition import SubagentDefinition
from ..subagents.registry import discover_subagents, find_subagent
from ..subagents.result import format_for_parent

try:  # pragma: no cover - 取决于 langgraph 版本
    from langgraph.prebuilt import ToolRuntime
except ImportError:  # pragma: no cover
    ToolRuntime = None  # type: ignore[assignment]


class SubagentContext:
    """子代理工具需要的运行时上下文。

    通过 ``runtime.context`` 传进工具 (LangGraph 的标准通道)。

    Attributes:
        runner: :class:`~anvil.subagents.runner.SubagentRunner`。
        cwd: 子代理的工作目录。默认继承父的。
        depth: 父 agent 当前深度 (主会话 = 0)。
        definitions: 已发现的子代理定义。为空则现场发现。
    """

    __slots__ = ("runner", "cwd", "depth", "definitions")

    def __init__(
        self,
        runner: Any,
        cwd: str | None = None,
        depth: int = 0,
        definitions: list[SubagentDefinition] | None = None,
    ) -> None:
        self.runner = runner
        self.cwd = cwd
        self.depth = depth
        self.definitions = definitions or []


# ---------------------------------------------------------------- 查找
def _resolve_definition(
    name: str, context: SubagentContext | None
) -> SubagentDefinition | None:
    """按名字找子代理定义。"""
    if context is None:
        return None
    if context.definitions:
        found = find_subagent(context.definitions, name)
        if found is not None:
            return found
    # 现场发现一次 (定义可能刚被加进来)
    definitions, _ = discover_subagents(context.cwd)
    return find_subagent(definitions, name)


def _available_names(context: SubagentContext | None) -> str:
    """列出可用的子代理名 (给错误信息用)。"""
    if context is None:
        return "(none)"
    definitions = context.definitions
    if not definitions:
        definitions, _ = discover_subagents(context.cwd)
    names = sorted(d.name for d in definitions)
    return ", ".join(names) if names else "(none)"


def _list_definitions(context: SubagentContext) -> str:
    """列出所有可用的子代理。"""
    definitions = context.definitions
    if not definitions:
        definitions, _ = discover_subagents(context.cwd)
    if not definitions:
        return (
            "No subagents are defined. Create one at "
            "<cwd>/.anvil/subagents/<name>.md or "
            "~/.anvil/subagents/<name>.md."
        )
    lines = ["Available subagents:"]
    for d in definitions:
        lines.append(f"- {d.name}: {d.description}")
    return "\n".join(lines)


def _parent_thread_id(runtime: Any) -> str:
    """从 runtime 的 config 里取父会话 ID。

    取不到就返回空串 —— 子代理仍然能跑, 只是没有「父子」关系标记。
    """
    config = getattr(runtime, "config", None) or {}
    configurable = config.get("configurable") or {}
    thread_id = configurable.get("thread_id")
    return str(thread_id) if thread_id else ""


# ---------------------------------------------------------------- 实现
async def _dispatch(
    agent: str,
    task: str,
    context: str,
    model: str,
    runtime: Any,
) -> str:
    """``subagent`` 工具的真正实现。

    拆出来是因为 ``runtime`` 的存在与否取决于 langgraph 版本 ——
    工具签名必须跟着变, 但逻辑不变。
    """
    ctx = getattr(runtime, "context", None)
    if not isinstance(ctx, SubagentContext):
        return (
            "The subagent tool is not available in this environment. "
            "It requires the anvil API layer."
        )

    target = (agent or "").strip()

    # 没给名字 -> 列清单。这是最有用的「错误」: 模型通常只是想看看
    # 有哪些子代理可派。
    if not target:
        return _list_definitions(ctx)

    definition = _resolve_definition(target, ctx)
    if definition is None:
        return (
            f"No subagent named {target!r}. "
            f"Available subagents: {_available_names(ctx)}."
        )

    if not task or not task.strip():
        return "The 'task' argument is required. Describe the subtask to delegate."

    # 深度护栏
    reason = ctx.runner.check_depth(definition, ctx.depth)
    if reason:
        return reason

    # 模型覆盖
    if model:
        definition = replace(definition, model=model)

    result = await ctx.runner.run(
        definition,
        task=task,
        parent_thread_id=_parent_thread_id(runtime),
        context=context,
        cwd=ctx.cwd,
        depth=ctx.depth,
    )

    return format_for_parent(result)


# ---------------------------------------------------------------- 工具
#: 工具说明 (两个实现共用 —— 字节必须一致, 否则 prompt 会变)。
_SUBAGENT_DESCRIPTION = """Delegate a focused subtask to a subagent and get its report back.

Use this when a subtask is self-contained: it needs its own reasoning
space, or it would flood this conversation with intermediate output.
The subagent runs with its own context and its own tool permissions,
and returns a short report. Large outputs are written to files — read
those paths if you need the details.

Args:
    agent: Name of the subagent to run. Call it with no task to list
        the available subagents.
    task: The subtask, written as a complete brief. The subagent
        cannot see this conversation, so include everything it needs.
    context: Extra context from this conversation, such as what you
        have already found or decided.
    model: Optional model override for this run.
    runtime: Injected by the framework.
"""

#: 同步实现。
#:
#: CLI 走的是同步 ``invoke()``。子代理的图是异步的, 所以这里
#: ``asyncio.run`` 建一个**临时**事件循环。
#:
#: ⚠️ 临时事件循环意味着异步 checkpointer 不可用 (aiosqlite 的连接
#: 绑定在创建它的事件循环上)。所以同步路径下子代理**不落盘** ——
#: 结果只回给父 agent。
#:
#: 这是**有意的取舍**: CLI 是单人使用的交互场景, 历史留存的
#: 价值低于 Web 场景; 而 Web 场景走的是异步路径, 有完整落盘。
def _dispatch_sync(
    agent: str,
    task: str,
    context: str,
    model: str,
    runtime: Any,
) -> str:
    """同步派发 (CLI 路径)。"""
    ctx = getattr(runtime, "context", None)
    if not isinstance(ctx, SubagentContext):
        return (
            "The subagent tool is not available in this environment. "
            "It requires the anvil API layer."
        )

    target = (agent or "").strip()
    if not target:
        return _list_definitions(ctx)

    definition = _resolve_definition(target, ctx)
    if definition is None:
        return (
            f"No subagent named {target!r}. "
            f"Available subagents: {_available_names(ctx)}."
        )

    if not task or not task.strip():
        return "The 'task' argument is required. Describe the subtask to delegate."

    reason = ctx.runner.check_depth(definition, ctx.depth)
    if reason:
        return reason

    if model:
        definition = replace(definition, model=model)

    async def _go():
        return await ctx.runner.run(
            definition,
            task=task,
            parent_thread_id=_parent_thread_id(runtime),
            context=context,
            cwd=ctx.cwd,
            depth=ctx.depth,
        )

    try:
        result = asyncio.run(_go())
    except RuntimeError as exc:
        # 已经有事件循环在跑 (不该发生, 但要给个能读的错误)
        return f"Could not run the subagent: {exc}"
    return format_for_parent(result)


if ToolRuntime is not None:

    async def _subagent_async(
        agent: str,
        task: str = "",
        context: str = "",
        model: str = "",
        runtime: ToolRuntime[SubagentContext, Any] = None,  # type: ignore[valid-type]
    ) -> str:
        """(async) 派发子代理。"""
        return await _dispatch(
            agent=agent,
            task=task,
            context=context,
            model=model,
            runtime=runtime,
        )

    def _subagent_sync(
        agent: str,
        task: str = "",
        context: str = "",
        model: str = "",
        runtime: ToolRuntime[SubagentContext, Any] = None,  # type: ignore[valid-type]
    ) -> str:
        """(sync) 派发子代理 —— CLI 路径。"""
        return _dispatch_sync(
            agent=agent,
            task=task,
            context=context,
            model=model,
            runtime=runtime,
        )

    #: 工具对象。
    #:
    #: 用 ``StructuredTool.from_function(func, coroutine)`` 而不是
    #: ``@tool`` 装饰器 —— 因为装饰器**只能**从函数里认出 async 或
    #: sync 之一, 而 anvil 两条路径都要。
    #:
    #: ⚠️ 两个实现的签名必须**完全一致** —— ``from_function`` 会从
    #: ``func`` 推断 ``args_schema``。签名不一致会导致 schema 与实际
    #: 参数对不上。
    subagent = StructuredTool.from_function(
        func=_subagent_sync,
        coroutine=_subagent_async,
        name="subagent",
        description=_SUBAGENT_DESCRIPTION,
    )

else:  # pragma: no cover - 老版本 langgraph 没有 ToolRuntime

    async def _subagent_async(
        agent: str,
        task: str = "",
        context: str = "",
        model: str = "",
    ) -> str:
        """(async) 老版本 langgraph: 不支持 runtime 注入。"""
        return (
            "The subagent tool is not available in this environment: "
            "the installed langgraph version has no ToolRuntime support."
        )

    def _subagent_sync(
        agent: str,
        task: str = "",
        context: str = "",
        model: str = "",
    ) -> str:
        """(sync) 老版本 langgraph: 不支持 runtime 注入。"""
        return (
            "The subagent tool is not available in this environment: "
            "the installed langgraph version has no ToolRuntime support."
        )

    subagent = StructuredTool.from_function(
        func=_subagent_sync,
        coroutine=_subagent_async,
        name="subagent",
        description=_SUBAGENT_DESCRIPTION,
    )


# ---------------------------------------------------------------- 同步降级
__all__ = ["SubagentContext", "subagent"]
