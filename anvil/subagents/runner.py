"""子代理的派发 —— 建实例、跑图、收结果。

**子代理不是新概念**
====================

它就是 :class:`~anvil.agents.base.BaseAgent` 的一个实例, 只有两处不同:

1. ``allowed_tools`` —— 收窄到定义文件声明的白名单
2. **身份消息** —— 定义文件正文, 作为第一条 user 消息注入

于是子代理的 system prompt 与主会话**逐字节相同**, API 层绑的工具也
与主会话**完全相同**。缓存前缀因此共享 —— 引入子代理不会让缓存命中率
下降 (见 ``anvil/docs/subagents-design.md`` 9.1)。

**隔离边界**
============

======================  ==========================================
共享                    隔离
======================  ==========================================
system prompt           对话历史 (子代理只看自己的)
API 工具声明 (全量)      工具执行权限 (``allowed_tools``)
工作目录                 会话存储 (独立 ``thread_id``)
配置 / 模型              checkpointer (独立)
======================  ==========================================

**不继承主会话历史** —— 与 btw 相反。btw 继承历史是因为它是「同一件事的
旁路问一句」; 子代理是「独立的一件事」, 继承会把它的上下文撑爆。

**thread_id 命名空间**
=====================

子代理用 ``<父id>#sub-<run_id>``。用 ``#`` 前缀的理由与 btw 一致:
``#`` 不是合法会话 ID 字符, 一眼看出是派生的子线程, 也不会和真实会话
撞名。

**同步 / 异步**
===============

anvil 有两条调用路径: CLI 用同步 ``invoke()``, Web 用异步 ``astream()``。

子代理的图要跑异步 (它自己可能要调工具、要并发), 所以:

- 异步路径: 直接 ``await graph.astream(...)``
- 同步路径: 用 ``asyncio.run`` 在**当前线程**跑

同步路径那条有个坑: 同步工具在 LangChain 里走线程池
(``run_in_executor`` → ``copy_context().run``), 而 ``asyncio.run`` 建的是
**新事件循环**。子代理的工具调用发生在新循环里, 与外层的 ``ContextVar``
(``_TOOL_ROOT``) 是两份 —— 但 ``copy_context()`` 会在进入线程时拷贝, 所以
工具仍能看到正确的 root。见 ``anvil/docs/subagents-design.md`` 16.1。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any

from ..config import Settings
from .budget import Budget, BudgetState
from .definition import SubagentDefinition
from .result import SubagentResult, Verdict, persist, persist_transcript


def new_run_id() -> str:
    """生成一次子代理运行的 ID。

    格式 ``20261028-a3f9`` —— 与会话 ID 同款 (日期 + 4 位短随机),
    便于按时间排序, 也便于在目录里一眼看出批次。
    """
    return f"{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:4]}"


def subagent_thread_id(parent_thread_id: str, run_id: str) -> str:
    """父会话 ID + 运行 ID → 子代理的 thread_id。

    用 ``#sub-`` 而不是 ``-sub-``: ``#`` 不是合法会话 ID 字符, 一眼能
    看出这是派生的子线程, 也永远不会和真实会话撞名。
    """
    base = (parent_thread_id or "").strip()
    return f"{base}#sub-{run_id}" if base else f"#sub-{run_id}"


#: 子代理的身份消息模板。
#:
#: **必须是英文** —— 一切发给模型的内容都是英文 (见 ``AGENTS.md``)。
#:
#: 身份消息是**恒定**的 (同一个 agent 类型每次都一样) —— 这样多个子代理
#: 之间能共享 prompt cache 前缀。
#:
#: ⚠️ 这里**不能**带任何运行时信息 (父会话名、模型名、时间戳) ——
#: 那会让每次派发的 messages 段都不同, 缓存就没了。运行时信息要放在
#: **任务消息**里 (那是最后一条, 不影响前缀复用)。
IDENTITY_TEMPLATE = (
    "You are the '{name}' subagent.\n"
    "\n"
    "{body}\n"
    "\n"
    "When you finish, reply with a final report and set the status:\n"
    "  ok      - the task is complete\n"
    "  partial - you completed part of it; say what is missing\n"
    "  blocked - you could not proceed (missing permission, missing "
    "information, or a precondition that failed)\n"
    "  error   - something failed\n"
)


def build_identity(definition: SubagentDefinition) -> str:
    """构造子代理的身份消息。

    Args:
        definition: 子代理定义。

    Returns:
        身份消息正文。定义没有正文时也能用 (只有名字和状态说明)。
    """
    body = definition.body.strip() or (
        f"Your role is: {definition.description}"
    )
    return IDENTITY_TEMPLATE.format(name=definition.name, body=body)


def build_task(
    definition: SubagentDefinition,
    task: str,
    context: str = "",
) -> str:
    """构造子代理的任务消息。

    任务消息是**最后**一条 —— 运行时信息都放这里, 不影响缓存前缀。
    """
    parts = [task.strip()]
    if context.strip():
        parts.append("")
        parts.append("Additional context from the parent agent:")
        parts.append(context.strip())
    return "\n".join(parts)


@dataclass
class SubagentRun:
    """一次子代理运行的句柄。"""

    run_id: str
    definition: SubagentDefinition
    thread_id: str
    result: SubagentResult


class SubagentRunner:
    """派发子代理。

    Args:
        settings: 运行配置 (派发时按定义里的 model 派生副本)。
        cwd: 子代理的工作目录。默认继承父的。
        store: 会话存储 —— 用它的 checkpointer (子代理要独立落盘)。
        budget: 默认预算。
    """

    def __init__(
        self,
        settings: Settings | None = None,
        cwd: str | None = None,
        store: Any = None,
        budget: Budget | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.cwd = cwd
        self.store = store
        self.budget = budget or Budget()

        #: 同时运行的子代理数 (跨所有父会话)。
        self._semaphore = asyncio.Semaphore(self.budget.max_concurrency)

    # ---------------------------------------------------------------- 模型
    def settings_for(self, definition: SubagentDefinition) -> Settings:
        """按定义里的 model 派生一份 Settings。

        ``inherit`` 用父的模型 —— 不派生副本, 直接用共享的那份。
        """
        model = definition.model
        if not model or model == "inherit":
            return self.settings
        if model == self.settings.chat_model_name:
            return self.settings
        return self.settings.model_copy(update={"chat_model_name": model})

    # ---------------------------------------------------------------- 实例
    def build_agent(
        self,
        definition: SubagentDefinition,
        cwd: str | None = None,
    ) -> Any:
        """按定义造子代理实例。

        只覆盖 ``allowed_tools`` —— 其余全部继承基类的默认 (也就是与
        主会话**逐字节相同**的 system prompt 与全量 API 工具)。

        ``BaseAgent`` 的导入放在函数体内: ``anvil.tools`` → ``anvil
        .subagents`` → ``anvil.agents.base`` → ``anvil.tools`` 会形成
        循环导入。函数内导入打断它。
        """
        from ..agents.build import BuildAgent

        tools = definition.effective_tools
        agent = BuildAgent(
            settings=self.settings_for(definition),
            cwd=cwd or self.cwd,
            checkpoint=None,
        )
        # 实例属性覆盖类属性 —— 子代理的权限就是这么收窄的。
        agent.allowed_tools = tools
        return agent

    # ---------------------------------------------------------------- 深度
    def check_depth(self, definition: SubagentDefinition, depth: int) -> str | None:
        """检查嵌套深度。

        Args:
            definition: 目标子代理定义。
            depth: 父 agent 当前所处的深度 (主会话 = 0)。

        Returns:
            拒绝原因; 通过时返回 ``None``。
        """
        if depth + 1 > definition.depth:
            return (
                f"Subagent {definition.name!r} allows depth "
                f"{definition.depth}, but the parent is already at depth "
                f"{depth}. Finish the current task instead of delegating "
                "further."
            )
        if depth + 1 > self.budget.max_depth:
            return (
                f"Maximum subagent depth ({self.budget.max_depth}) reached. "
                "Finish the current task instead of delegating further."
            )
        return None

    # ---------------------------------------------------------------- 执行
    async def run(
        self,
        definition: SubagentDefinition,
        task: str,
        parent_thread_id: str = "",
        context: str = "",
        cwd: str | None = None,
        depth: int = 0,
        timeout_ms: int | None = None,
    ) -> SubagentResult:
        """跑一个子代理, 返回结果。

        这个方法**永远不抛异常** —— 失败会变成 ``status="error"`` 的
        结果。理由与 anvil 其它地方一致: 工具失败不该击穿整轮对话,
        而子代理失败对父 agent 来说只是「这个方向没走通」。
        """
        run_id = new_run_id()
        thread_id = subagent_thread_id(parent_thread_id, run_id)
        state = BudgetState(budget=self.budget)
        started = time.monotonic()

        # 记一笔 —— 删父会话时要靠它找到这个子代理的 checkpoint 线程。
        #
        # 不记的话, 级联删除就只能靠前缀扫描 (``<父id>#sub-``) 猜, 而
        # 猜意味着可能误伤。没有 store 时 (CLI 同步路径) 记不了 ——
        # 那条路径本来也不落盘。
        self._record_run(run_id, definition, parent_thread_id, thread_id, "running")

        identity = build_identity(definition)
        task_text = build_task(definition, task, context)

        agent = self.build_agent(definition, cwd=cwd)

        try:
            async with self._semaphore:
                messages = await self._execute(
                    agent=agent,
                    thread_id=thread_id,
                    identity=identity,
                    task_text=task_text,
                    state=state,
                    timeout_ms=timeout_ms,
                )
        except asyncio.TimeoutError:
            return self._failure(
                run_id, definition, started,
                "The subagent exceeded its time budget and was stopped.",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 子代理失败不该击穿父轮次
            return self._failure(
                run_id, definition, started,
                f"The subagent failed: {type(exc).__name__}: {exc}",
            )

        result = self._build_result(run_id, definition, started, messages, state)
        self._record_run(
            run_id, definition, parent_thread_id, thread_id, str(result.status)
        )
        return result

    def _record_run(
        self,
        run_id: str,
        definition: SubagentDefinition,
        parent_thread_id: str,
        thread_id: str,
        status: str,
    ) -> None:
        """把一次子代理运行记进索引表。

        失败只忽略 —— 索引表是**辅助**信息, 它的作用是让级联删除能精确
        找到子代理线程。记不上时级联删除会退回到前缀扫描, 仍然能工作
        (只是慢一点、可能多删一点)。所以它不该让子代理运行失败。
        """
        store = self.store
        if store is None:
            return
        try:
            store.record_subagent_run(
                run_id=run_id,
                agent=definition.name,
                parent_id=parent_thread_id or "",
                thread_id=thread_id,
                status=status,
            )
        except Exception:  # noqa: BLE001 - 索引失败不该让子代理失败
            pass

    async def _execute(
        self,
        agent: Any,
        thread_id: str,
        identity: str,
        task_text: str,
        state: BudgetState,
        timeout_ms: int | None,
    ) -> list:
        """跑子代理的图, 返回消息列表。

        身份消息与任务消息的顺序:

        .. code-block:: text

            system:   <与主会话逐字节相同>
            messages:
              1. user: <身份>      ← 恒定, 来自定义文件
              2. user: <任务>      ← 每次不同

        身份在前 —— 它是「你是谁」, 得先知道这个再读任务。
        """
        payload = {
            "messages": [
                {"role": "user", "content": identity},
                {"role": "user", "content": task_text},
            ]
        }

        config = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": agent.recursion_limit,
        }

        graph = agent.create(checkpointer=await self._checkpointer())

        timeout = (timeout_ms if timeout_ms is not None else self.budget.timeout_ms)
        limit = timeout / 1000 if timeout > 0 else None

        collected: list = []

        async def _drive():
            with agent.tool_scope():
                stream = graph.astream(
                    payload, config=config, stream_mode=["updates", "messages"]
                )
                async for mode_name, chunk in stream:
                    if mode_name == "messages":
                        msg, _meta = chunk
                        state.record_tokens(_usage_tokens(msg))
                        collected.append(msg)
                    elif isinstance(chunk, dict):
                        for value in chunk.values():
                            if not isinstance(value, dict):
                                continue
                            for m in value.get("messages") or []:
                                if type(m).__name__ == "AIMessage":
                                    collected.append(m)

        if limit:
            await asyncio.wait_for(_drive(), timeout=limit)
        else:
            await _drive()

        return collected

    async def _checkpointer(self):
        """取 checkpointer。没有 store 时返回 ``None`` (不落盘)。"""
        if self.store is None:
            return None
        try:
            return await self.store.async_checkpointer()
        except Exception:  # noqa: BLE001 - 没落盘能力不该让子代理跑不了
            return None

    # ---------------------------------------------------------------- 结果
    def _build_result(
        self,
        run_id: str,
        definition: SubagentDefinition,
        started: float,
        messages: list,
        state: BudgetState,
    ) -> SubagentResult:
        """从子代理的消息里提取结果。"""
        output = _last_text(messages)
        tool_calls = sum(
            len(getattr(m, "tool_calls", None) or [])
            for m in messages
        )
        state.record_tool(tool_calls)

        result = SubagentResult(
            run_id=run_id,
            agent=definition.name,
            status=Verdict.OK,
            summary=output,
            output=output,
            tool_calls=tool_calls,
            duration_ms=int((time.monotonic() - started) * 1000),
            usage={"tokens": state.tokens},
        )

        verdict = _parse_verdict(output)
        if verdict is not None:
            result.status = verdict

        # 硬预算耗尽 -> 结果不是「完成」
        if state.exhausted and result.status == Verdict.OK:
            result.status = Verdict.PARTIAL
            result.notes = (
                "The subagent reached its budget limit before finishing. "
                "Treat the result as partial."
            )

        # 落盘
        try:
            directory = persist(result)
            result.artifacts = [str(directory / "output.md")]
        except OSError:
            pass
        persist_transcript(run_id, messages)

        return result

    def _failure(
        self,
        run_id: str,
        definition: SubagentDefinition,
        started: float,
        message: str,
    ) -> SubagentResult:
        """构造一个失败结果。"""
        result = SubagentResult(
            run_id=run_id,
            agent=definition.name,
            status=Verdict.ERROR,
            summary=message,
            output=message,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        try:
            directory = persist(result)
            result.artifacts = [str(directory / "output.md")]
        except OSError:
            pass
        return result


# ---------------------------------------------------------------- 辅助
def _usage_tokens(msg: object) -> int:
    """从消息里取令牌用量。"""
    usage = getattr(msg, "usage_metadata", None) or {}
    if not isinstance(usage, dict):
        return 0
    return int(usage.get("total_tokens") or 0)


def _last_text(messages: list) -> str:
    """取最后一条有正文的模型输出。"""
    for msg in reversed(messages):
        if type(msg).__name__ not in ("AIMessage", "AIMessageChunk"):
            continue
        content = getattr(msg, "content", "")
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
                elif isinstance(block, str):
                    parts.append(block)
            content = "".join(parts)
        text = str(content or "").strip()
        if text:
            return text
    return ""


def _parse_verdict(text: str) -> Verdict | None:
    """从子代理的输出里解析状态。

    认两种写法:

    - ``STATUS: ok`` (推荐, 与 :func:`anvil.subagents.result.format_for_parent`
      的输出格式一致)
    - ``status: ok`` (宽松匹配)

    解析不到就返回 ``None`` —— 调用方按 ``ok`` 处理, 但**不**因此
    报错: 一个没写状态的子代理不该被当成失败。
    """
    if not text:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        low = stripped.lower()
        if low.startswith("status:"):
            value = stripped.split(":", 1)[1].strip().lower()
            try:
                return Verdict(value)
            except ValueError:
                continue
    return None


__all__ = [
    "IDENTITY_TEMPLATE",
    "SubagentRun",
    "SubagentRunner",
    "build_identity",
    "build_task",
    "new_run_id",
    "subagent_thread_id",
]
