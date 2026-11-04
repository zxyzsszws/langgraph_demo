"""消息服务 —— 发消息并把执行过程转成事件流。

这是整个 API 层最核心的部分。

事件来源
========

用 LangGraph 的 ``astream_events(version="v2")``, 它同时给出:

======================  =====================================
事件                     含义
======================  =====================================
``on_chat_model_stream``  模型输出的增量 token
``on_chat_model_end``     一条完整的 AIMessage (含 tool_calls)
``on_tool_start``         工具开始
``on_tool_end``           工具结束
======================  =====================================

**为什么用 astream_events 而不是 astream**
    ``astream(stream_mode="updates")`` 只在节点边界给数据 ——
    一个 agent 节点内部可能调用 5 次模型, 但只算一个「更新」。
    那样前端只能看到「转圈 → 突然出现一大段文本」,
    拿不到逐个 token 的效果。

**token 与 message 的关系**
    两种事件都会发。``token`` 供前端流式渲染,
    ``message`` 是最终版 —— 前端应以它为准覆盖。
    这样即使某个 token 事件丢了, 最终内容仍然正确。

工具被拦截
==========

护栏拒绝工具时, LangGraph 会正常走 ``on_tool_end``, 结果是
一条说明原因的消息。这里通过关键字识别并标 ``rejected=True`` ——
它是模型执行的一部分, **不是错误**。
"""

from __future__ import annotations

import json

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from ..api.models import (
    Event,
    EventType,
    MessageOut,
    MessageRole,
    MessageType,
    ToolCallOut,
    ToolResultOut,
)
from ..api.errors import ApiError, ErrorKind
from ..api.runner import AgentRunner
from ..api.sessions import VALID_MODES, SessionService
from ..config import Settings
from ..config.reasoning import ReasoningDelta, reasoning_of
from ..middleware.reminder import is_reminder
from ..store import SessionStore

#: 护栏拒绝消息的特征词。用于把 ToolMessage 标记成 ``rejected``。
#:
#: 用特征词而不是结构化标记, 是因为护栏返回的就是普通 ToolMessage ——
#: 加结构化字段要改 anvil 的中间件签名, 而那会影响 CLI 路径。
#: 特征词由 ``anvil/middleware/guard.py`` 的 ``_reject`` 保证。
#: Markers that identify a guard rejection in a ToolMessage.
#:
#: These must stay in sync with the strings produced by
#: anvil.middleware.guard -- if they drift, the web UI stops showing
#: rejected tool calls as rejected and renders them as ordinary results.
_REJECT_MARKERS = (
    "Blocked by security policy",
    "is not available in this agent",
    "exposes no tools",
)


def _is_rejected(text: str) -> bool:
    """Whether a tool result is a guard rejection."""
    return any(m in text for m in _REJECT_MARKERS)


def _content_to_text(content: Any) -> str:
    """把 LangChain 的 content 转成纯文本。

    content 可能是 str, 也可能是 ``[{"type": "text", "text": ...}]``
    这种块列表 (多模态模型)。API 层只暴露拼好的文本。
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


#: 可以作为流式增量向下转发的消息类型。
#:
#: 只收模型自己输出的东西 —— ``AIMessageChunk`` 是流式增量的真实类型,
#: ``AIMessage`` 是不支持真流式的后端一次性给出的整块。两者都算正文。
#:
#: **不能把 ``ToolMessage`` 算进来**。``stream_mode="messages"`` 会把它也
#: 推出来, 其 content 就是完整的工具结果; 当成 token 发下去会拼进正文
#: 气泡并被 Markdown 渲染。而刷新后走历史重建路径 (``_convert`` 按类型
#: 分开) 就没有了 —— 两边不一致, 表现为"只在运行过程中出现"。
_MODEL_OUTPUT_TYPES = frozenset({"AIMessageChunk", "AIMessage"})


def _is_model_output(msg: Any) -> bool:
    """这条流式消息是不是模型自己的输出 (可以当增量发)。

    Args:
        msg: LangGraph ``stream_mode="messages"`` 推出的消息对象。

    Returns:
        ``True`` 表示是 AI 输出。用类名判断而不是 ``isinstance``:
        ``AIMessageChunk`` 在不同版本里继承链不一样, 按名字更稳。
    """
    return type(msg).__name__ in _MODEL_OUTPUT_TYPES


def _usage_from(output: Any) -> dict:
    """从模型输出提取 token 用量。

    ``usage_metadata`` 挂在 **AIMessage 本身** 上 (不在事件 metadata 里)。
    OpenAI 兼容接口会顺带给出 ``input_token_details.cache_read`` ——
    那就是 prompt cache 命中的 token 数。
    """
    usage = getattr(output, "usage_metadata", None) or {}
    details = usage.get("input_token_details") or {}
    return {
        "input_tokens": usage.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "cached_tokens": details.get("cache_read", 0) or 0,
    }


def _tool_result_event(
    call_id: str, name: str, text: str, started_at: dict[str, float]
) -> Event:
    """构造 ``tool_end`` 事件。

    三种情况都走这里:

    - 正常结束 (``on_tool_end``)
    - 工具抛异常 (``on_tool_error``)
    - 护栏拦截 (也是 ``on_tool_error``)

    ``rejected`` 用特征词判断 —— 护栏的拒绝消息有固定前缀。
    """
    started = started_at.pop(call_id, None)
    duration = int((time.time() - started) * 1000) if started else 0
    rejected = _is_rejected(text)
    return Event.tool_end(
        ToolResultOut(
            call_id=call_id,
            name=name,
            content=text,
            ok=not rejected and not text.startswith("工具报错"),
            duration_ms=duration,
            rejected=rejected,
        )
    )


class MessageService:
    """发消息与事件流。

    Args:
        sessions: 会话服务。
        runner: agent 运行器。
        settings: 运行配置。
    """

    def __init__(
        self,
        sessions: SessionService,
        runner: AgentRunner,
        settings: Settings | None = None,
    ) -> None:
        self.sessions = sessions
        self.runner = runner
        self.settings = settings or Settings()
        self.store: SessionStore = sessions.store

        # 压缩服务按需构造 (它要读会话模型来算预算, 而模型随时可能变)。
        from ..compact import CompactionService

        self.compaction = CompactionService(
            store=self.store,
            settings=self.settings,
            model_for=lambda tid: (self.sessions.get_session(tid).model or None),
            context_for=self._overhead_for,
        )

        # 让 agent 在每次模型调用时注入 <conversation-checkpoint>。
        # 挂在 runner 上而不是 agent 上: agent 实例是缓存的, 而摘要
        # 会在会话进行中被更新。
        self.runner.checkpoint_provider = self.compaction.checkpoint

        #: ``thread_id`` → 待注入的模式提示。
        #:
        #: 只在 ``set_mode`` 时写入, 由下一次 ``send`` 取走并拼进消息
        #: (随消息落盘, 于是之后的模型调用都能看到)。
        #:
        #: 为什么不放在中间件里每次模型调用都注入: 一次提问模型会被调用
        #: 十几次, 每次都追加就是十几份重复。实测一个会话堆了 12 条相同的
        #: "You are NO LONGER in Plan mode", 912 tokens —— 占全部 token 的
        #: 68%, 比整个 system prompt (1343 tokens) 还多。而那个会话根本
        #: 没进过 plan 模式。
        #:
        #: 语义上「现在是什么模式」只在**切换时**变一次, 所以只该注入一次。
        self._pending_reminder: dict[str, str] = {}

    # ---------------------------------------------------------------- 历史
    async def history(self, thread_id: str) -> list[MessageOut]:
        """读某会话的历史消息。

        从 checkpointer 的最终状态取 ``messages``。
        """
        if not self.sessions.exists(thread_id):
            from .errors import not_found

            raise not_found(f"会话不存在: {thread_id}")

        return await self._history_unchecked(thread_id)

    async def _history_unchecked(self, thread_id: str) -> list[MessageOut]:
        """读任意 checkpoint 线程的历史, **不校验**它是不是注册会话。

        ``#btw`` 这类派生线程不会出现在 ``anvil_sessions`` 表里 ——
        它们不是会话, 只是同一会话的旁路线程。用 ``history()`` 读会
        报"会话不存在"。这个方法跳过那层校验。
        """
        raw = await self._raw_unchecked(thread_id)
        return self._convert(raw, await self._timestamps(thread_id, len(raw)))

    # ---------------------------------------------------------------- 子代理
    async def subagent_history(
        self, thread_id: str, run_id: str = ""
    ) -> list[MessageOut]:
        """读某个子代理运行的完整对话。

        子代理的对话在**独立的 checkpoint 线程**里
        (``<父id>#sub-<run_id>``), 不在主会话里 —— 主会话只看到子代理的
        **最终报告** (一段文本)。想看子代理到底怎么想的, 必须读它的
        线程。

        Args:
            thread_id: 父会话 ID。
            run_id: 子代理运行 ID。空串表示**最近一次**。

        Returns:
            消息列表 (与主会话的 ``/messages`` 同构)。

        找不到时返回空列表 —— 而不是 404。因为「这个子代理没留下对话」
        是正常情况 (CLI 同步路径不落盘)。
        """
        runs = self._subagent_runs(thread_id)
        if not runs:
            return []

        target = runs[0]
        if run_id:
            for row in runs:
                if row.get("run_id") == run_id:
                    target = row
                    break
            else:
                return []

        sub_tid = target.get("thread_id") or ""
        if not sub_tid:
            return []
        return await self._history_unchecked(sub_tid)

    def _subagent_runs(self, thread_id: str) -> list[dict]:
        """列出会话派过的子代理运行 (新 → 旧)。

        读索引表 ``anvil_subagent_runs``。老版本没记这张表 —— 那时用
        **前缀扫描** checkpoint 表兜底, 按 run_id 从线程 ID 反推。
        """
        try:
            rows = self.store.subagent_runs_for(thread_id)
        except Exception:  # noqa: BLE001 - 表可能不存在 (老库)
            rows = []

        if rows:
            return rows

        # 兜底: 从 checkpoint 表里找 ``<父id>#sub-<run_id>`` 形态的线程
        try:
            tids = self.store.thread_ids_with_prefix(f"{thread_id}#sub-")
        except Exception:  # noqa: BLE001
            tids = []

        out = []
        for tid in tids:
            run_id = tid.split("#sub-", 1)[-1]
            out.append(
                {
                    "run_id": run_id,
                    "agent": "",
                    "parent_id": thread_id,
                    "thread_id": tid,
                    "status": "",
                    "created_at": 0.0,
                    "updated_at": 0.0,
                }
            )
        return out

    async def subagent_runs(self, thread_id: str) -> list[dict]:
        """列出会话派过的子代理运行 + 各自的最终结果。

        给前端的「子代理」面板用: 每个子代理一行 —— 名字、状态、
        最终回答。
        """
        out = []
        for row in self._subagent_runs(thread_id):
            item = dict(row)
            sub_tid = item.get("thread_id") or ""
            summary = ""
            if sub_tid:
                raw = await self._raw_unchecked(sub_tid)
                # 子代理的最后一条模型输出 = 它的最终回答
                for msg in reversed(raw):
                    if type(msg).__name__ != "AIMessage":
                        continue
                    text = _content_to_text(msg.content).strip()
                    if text:
                        summary = text
                        break
            item["summary"] = summary
            out.append(item)
        return out

    async def _raw_unchecked(self, thread_id: str) -> list:
        """读任意 checkpoint 线程的**原始** LangChain 消息。

        与 :meth:`_history_unchecked` 的区别只在于不做扁平化 ——
        上下文视图需要保留 ``tool_calls`` 和精确正文, 那是 ``MessageOut``
        丢掉的东西。
        """
        saver = await self.store.async_checkpointer()
        config = {"configurable": {"thread_id": thread_id}}
        try:
            checkpoint = await saver.aget_tuple(config)
        except Exception:  # noqa: BLE001 - 没有历史是正常情况
            return []
        if checkpoint is None:
            return []
        return list(
            (checkpoint.checkpoint or {}).get("channel_values", {}).get("messages", [])
        )

    async def _timestamps(self, thread_id: str, count: int) -> dict[int, float]:
        """从 checkpoint 链还原每条消息的创建时间。

        LangChain 的 HumanMessage/AIMessage 没有 ``created_at``，所以直接读
        它只能得到 0。但 checkpointer 每步都存一个 checkpoint，其 id 是
        **UUIDv6**，前 48 位就是写入时刻的 100ns 时间戳 —— 消息数第一次
        增长到 N 的那个 checkpoint 的时间，就是第 N-1 条消息的时间。

        Args:
            count: 当前消息总数，用于只关心前 count 条。

        Returns:
            下标 → unix 秒。取不到时返回空字典（前端就不显示时间），
            不抛错 —— 时间只是锦上添花，不该让历史接口失败。
        """
        try:
            from langgraph.checkpoint.base.id import UUID as _UUID6

            saver = await self.store.async_checkpointer()
            config = {"configurable": {"thread_id": thread_id}}
            # checkpoint 按新→旧遍历。记住"第一次见到够多消息"的时间，
            # 倒着写进下标。
            stamps: dict[int, float] = {}
            seen = 0
            async for tup in saver.alist(config, limit=500):
                msgs = (tup.checkpoint or {}).get("channel_values", {}).get("messages", [])
                n = len(msgs)
                if n <= seen:
                    continue
                try:
                    cid = tup.config["configurable"]["checkpoint_id"]
                    ts = (_UUID6(hex=cid).time - 0x01B21DD213814000) / 1e7
                except Exception:  # noqa: BLE001 - id 不是 v6 时跳过
                    continue
                # 从 n-1 倒填到 seen，这些消息都属于这个时刻
                for pos in range(seen, min(n, count)):
                    stamps[pos] = ts
                seen = n
                if seen >= count:
                    break
            return stamps
        except Exception:  # noqa: BLE001
            return {}

    async def raw_history(self, thread_id: str) -> list:
        """Original LangChain messages, for context inspection.

        Unlike :meth:`history`, this keeps the framework objects intact --
        the context view needs tool_calls and exact content, which the
        flattened MessageOut view discards.
        """
        if not self.sessions.exists(thread_id):
            from .errors import not_found

            raise not_found(f"会话不存在: {thread_id}")

        return await self._raw_unchecked(thread_id)

    def _convert(
        self, messages: list, stamps: dict[int, float]
    ) -> list[MessageOut]:
        """把 LangChain 消息转成对外模型，带上时间。

        Args:
            stamps: 消息下标 → 创建时间（从 checkpoint 链还原）。
                缺失的会用 0.0，前端就不显示时间。
        """
        out: list[MessageOut] = []
        idx = 0
        for pos, msg in enumerate(messages):
            kind = type(msg).__name__
            created = stamps.get(pos, 0.0)

            if kind == "HumanMessage":
                # 模式提示 (system-reminder) 也要进 checkpointer ——
                # 它必须存在于上下文里, 模型才能知道自己处于什么模式。
                # 但它是**实现细节**, 不该出现在前端的历史列表里。
                if is_reminder(_content_to_text(msg.content)):
                    continue
                out.append(
                    MessageOut(
                        id=f"msg-{idx}",
                        role=MessageRole.USER,
                        type=MessageType.TEXT,
                        content=_content_to_text(msg.content),
                        created_at=created,
                    )
                )
                idx += 1
            elif kind == "AIMessage":
                text = _content_to_text(msg.content)
                # thinking 挂在同一轮回答上, 不是独立消息 —— 它没有
                # 自己的时间点, 和答案是一起产生的。
                think = reasoning_of(msg)
                if text or think:
                    out.append(
                        MessageOut(
                            id=f"msg-{idx}",
                            role=MessageRole.ASSISTANT,
                            type=MessageType.TEXT,
                            content=text,
                            created_at=created,
                            reasoning=think,
                        )
                    )
                    idx += 1
                for call in getattr(msg, "tool_calls", None) or []:
                    out.append(
                        MessageOut(
                            id=f"msg-{idx}",
                            role=MessageRole.ASSISTANT,
                            type=MessageType.TOOL_CALL,
                            content="",
                            created_at=created,
                            tool=ToolCallOut(
                                name=call.get("name", ""),
                                args=call.get("args") or {},
                                call_id=call.get("id", ""),
                            ),
                        )
                    )
                    idx += 1
            elif kind == "ToolMessage":
                text = _content_to_text(msg.content)
                out.append(
                    MessageOut(
                        id=f"msg-{idx}",
                        role=MessageRole.TOOL,
                        type=MessageType.TOOL_RESULT,
                        content=text,
                        created_at=created,
                        result=ToolResultOut(
                            call_id=getattr(msg, "tool_call_id", ""),
                            name=getattr(msg, "name", "") or "",
                            content=text,
                            ok=not _is_rejected(text),
                            duration_ms=0,
                            rejected=_is_rejected(text),
                        ),
                    )
                )
                idx += 1
            elif kind == "SystemMessage":
                # system prompt 不暴露给前端 —— 它是实现细节,
                # 而且很长, 每次都传会浪费带宽。
                continue
        return out

    # ---------------------------------------------------------------- 发消息
    async def send(
        self,
        thread_id: str,
        content: str,
        mode: str | None = None,
    ) -> AsyncIterator[Event]:
        """发一条消息, 产出事件流。

        Args:
            thread_id: 会话 ID。
            content: 消息正文。
            mode: 覆盖会话模式。``None`` 则用会话记录的
                ``agent_profile``, 再退到 ``build``。

        Yields:
            :class:`Event` —— 顺序保证见 ``api.md`` 5.5 节。

        Raises:
            ApiError: 会话不存在 / 模式非法 / 已有任务在跑。
        """
        if not content or not content.strip():
            from .errors import bad_request

            raise bad_request("消息内容不能为空")

        info = self.sessions.get_session(thread_id)  # 不存在会抛 not_found
        use_mode = mode or info.agent_profile or "build"
        if use_mode not in VALID_MODES:
            from .errors import bad_request

            raise bad_request(f"未知模式: {use_mode!r}")

        lock = self.runner.lock(thread_id)
        if lock.locked():
            from .errors import busy

            raise busy(f"会话 {thread_id} 正在执行中, 请稍后")

        async with lock:
            agent, graph = await self.runner.get(
                thread_id, use_mode, info.model, info.workspace_id
            )

            before = self.store.message_count(thread_id)
            yield Event.start(thread_id, use_mode, before)

            # 模式提示只在**刚切换过模式**时追加一条, 并随本次消息落盘。
            #
            # 取走即删: 下一次提问不再重复。这就是"切换时注入一次"。
            new_messages = [{"role": "user", "content": content}]
            reminder = self._pending_reminder.pop(thread_id, None)
            if reminder:
                new_messages.append({"role": "user", "content": reminder})

            payload = {"messages": new_messages}
            config = {
                "configurable": {"thread_id": thread_id},
                "recursion_limit": agent.recursion_limit,
            }

            yield Event.message(
                MessageOut(
                    id=f"msg-{before}",
                    role=MessageRole.USER,
                    type=MessageType.TEXT,
                    content=content,
                    created_at=time.time(),
                )
            )

            usage: dict = {}
            #: 思考过程的流式增量计算器。
            #:
            #: chunk 上的 ``reasoning_content`` 是**增量** (每块只带自己
            #: 那一段) —— 实测确认, 见 ``config/reasoning.py`` 的模块文档。
            #:
            #: 关键: **每个 agent 回合**要有一个新的实例。思考过程是
            #: 「这一轮」的 —— 下一轮的 thinking 不该跟这一轮的接在一起。
            #: 共用一个的话, 第二轮的 thinking 会被当成「已经发过」而丢掉,
            #: 表现为「只有第一轮有思考过程」。
            think_delta = ReasoningDelta()
            counter = {"n": before + 1}
            started: dict[str, float] = {}
            announced: set[str] = set()   # 已发过 tool_start 的 call_id

            def next_id() -> str:
                n = counter["n"]
                counter["n"] += 1
                return f"msg-{n}"

            try:
                # 用 astream 双模式而不是 astream_events:
                #
                # - ``messages``: 逐个 AIMessageChunk —— 拿到 token 增量
                # - ``updates``:  节点边界的完整状态 —— 拿到工具调用与结果
                #
                # 为什么不用 astream_events:
                # 工具被中间件拦截时, 它**完全不发** ``on_tool_*`` 事件
                # (guard 在 ToolNode 之前就返回了)。那样前端会看到
                # 工具卡片永远停在「执行中」。实测确认。
                # 工具根目录按会话的 workspace 圈定 —— read/write/bash
                # 的相对路径都基于它。用 token 作用域而不是全局设置,
                # 因为同一进程里可能同时跑着不同 workspace 的会话。
                #
                # 为什么要包一层 Task: 中止要能真的停下来。图跑在
                # ``async for`` 里时, 只有 ``Task.cancel()`` 会打断它;
                # 该 flag 的话得等下一个 chunk, 而模型思考时可能几十秒
                # 没有 chunk。任务存进 runner, ``/abort`` 才能找到它。
                own_task = asyncio.current_task()
                if own_task is not None:
                    self.runner.register_task(thread_id, own_task)

                with agent.tool_scope():
                    stream = graph.astream(
                        payload,
                        config=config,
                        stream_mode=["updates", "messages"],
                        # ``subagent`` 工具通过 ``runtime.context`` 拿到
                        # 派发服务。这是 LangGraph 的标准通道 ——
                        # 不需要把服务塞进全局变量, 也不会串到别的会话。
                        context=self.runner.subagent_context(info.workspace_id),
                    )
                    async for mode, chunk in stream:
                        # ---------------- 增量 token ----------------
                        if mode == "messages":
                            msg, _meta = chunk
                            # 只转发 **模型输出** 的增量。
                            #
                            # 踩过的坑: ``stream_mode="messages"`` 不只发
                            # token —— 它会把流经图的**所有**消息都推出来,
                            # 包括 ``ToolMessage``。不过滤的话工具结果全文会
                            # 被当成 ``token`` 发给前端, 拼进 "assistant 正文"
                            # 里被 Markdown 渲染; 刷新后走历史重建路径
                            # (``_convert`` 按类型分开) 又消失。实测确认。
                            #
                            # 只认 AIMessageChunk / AIMessage: 其余类型
                            # (ToolMessage、HumanMessage 回显) 的补充信息
                            # 由下面的 ``updates`` 分支负责。
                            if not _is_model_output(msg):
                                continue
                            delta = _content_to_text(getattr(msg, "content", ""))
                            if delta:
                                yield Event.token(f"msg-{counter['n']}", delta)

                            # 思考过程增量。
                            #
                            # chunk 上的 ``reasoning_content`` 是**增量**
                            # (每块只带自己那段) —— 实测确认, 见
                            # ``config/reasoning.py`` 的模块文档。
                            #
                            # 老实现**假设它是累积的**, 于是算差量发。
                            # 遇到增量型 chunk 时前缀条件不成立 -> 整段
                            # 被丢 -> 前端只看到第一段 thinking。
                            # 这就是「回答过程中思考过程不完整」的成因。
                            d = think_delta.delta(reasoning_of(msg) or "")
                            if d:
                                yield Event.thinking(f"msg-{counter['n']}", d)
                            got = _usage_from(msg)
                            if got["input_tokens"]:
                                usage = got
                            continue

                        # ---------------- 节点更新 ----------------
                        if not isinstance(chunk, dict):
                            continue
                        for node, value in chunk.items():
                            if not isinstance(value, dict):
                                continue
                            for m in value.get("messages") or []:
                                kind = type(m).__name__

                                if kind == "AIMessage":
                                    # 本轮的完整文本 (token 已流式发过, 这里定稿)
                                    text = _content_to_text(m.content)
                                    if text:
                                        yield Event.message(
                                            MessageOut(
                                                id=next_id(),
                                                role=MessageRole.ASSISTANT,
                                                type=MessageType.TEXT,
                                                content=text,
                                                created_at=time.time(),
                                            )
                                        )
                                    # 工具调用 —— 先发一条 message (前端据此
                                    # 建卡片), 再发 tool_start (标记开始执行)。
                                    #
                                    # 两个事件都要: ``message`` 是数据模型的一部分
                                    # (刷新后从历史重建卡片也靠它), ``tool_start``
                                    # 是实时的执行信号。
                                    for call in getattr(m, "tool_calls", None) or []:
                                        cid = str(call.get("id", ""))
                                        if cid in announced:
                                            continue
                                        announced.add(cid)
                                        started[cid] = time.time()
                                        yield Event.message(
                                            MessageOut(
                                                id=next_id(),
                                                role=MessageRole.ASSISTANT,
                                                type=MessageType.TOOL_CALL,
                                                created_at=time.time(),
                                                tool=ToolCallOut(
                                                    name=call.get("name", ""),
                                                    args=call.get("args") or {},
                                                    call_id=cid,
                                                ),
                                            )
                                        )
                                        yield Event.tool_start(
                                            cid, call.get("name", ""), call.get("args") or {}
                                        )

                                elif kind == "ToolMessage":
                                    cid = str(getattr(m, "tool_call_id", "") or "")
                                    name = getattr(m, "name", "") or ""
                                    text = _content_to_text(m.content)
                                    yield _tool_result_event(cid, name, text, started)

            except asyncio.CancelledError:
                # 用户点了停止。发一个 ``aborted`` 让前端收尾 ——
                # 不发的话前端只看到连接断了, 分不清是中止还是网络故障。
                yield Event(EventType.ABORTED, {"thread_id": thread_id})
                raise
            except ApiError:
                raise
            except Exception as exc:  # noqa: BLE001 - 模型/网络错误要转成事件
                yield Event.error(
                    str(ErrorKind.LLM_ERROR),
                    f"{type(exc).__name__}: {exc}",
                )
                return
            finally:
                self.runner.unregister_task(thread_id)

            # --- 收尾 ---
            after = self.store.message_count(thread_id)
            self.sessions.touch(
                thread_id,
                agent_profile=use_mode,
                message_count=after,
            )
            yield Event.done(thread_id, after, usage)

    # ---------------------------------------------------------------- 旁路问答
    async def btw(
        self,
        thread_id: str,
        content: str,
        mode: str | None = None,
    ) -> AsyncIterator[Event]:
        """旁路问答 (``/btw``) —— 无工具, 不写主会话历史。

        Args:
            thread_id: **主**会话 ID。btw 自己的线程由它派生。
            content: 问题正文。
            mode: 用哪个会话的模型。``None`` 用主会话记录的那个。

        Yields:
            与 :meth:`send` 同构的事件流, 但**没有** ``tool_start`` /
            ``tool_end`` —— btw 没有任何工具。

        Raises:
            ApiError: 主会话不存在 / 内容为空。

        与 :meth:`send` 的三个关键差别
        ------------------------------

        1. **写进另一个 checkpoint 线程** (``<主id>#btw``)。
           主会话的 ``history()`` 读的是 ``<主id>``, 所以这里写多少条都
           不会出现在主会话里 —— 这不是"事后删除", 而是从根上分开。

        2. **不复用主会话的历史**。btw 从空白开始: 用户问的是顺带一提的
           问题, 语义上不依赖主对话。把主会话几十条消息塞进去既慢又会
           把主任务的上下文混进来。

        3. **不更新会话索引**。不 ``touch()`` —— 主会话的
           ``message_count`` / ``updated_at`` 不该因为一句题外话而变。

        注意 btw 的**多次提问之间**是保留历史的 (同一个 ``#btw`` 线程)。
        那样追问才连得上, 同时又不会漏进主会话。
        """
        if not content or not content.strip():
            from .errors import bad_request

            raise bad_request("消息内容不能为空")

        info = self.sessions.get_session(thread_id)  # 不存在会抛 not_found
        use_model = self.runner.settings_for(info.model or None)

        btw_tid = self.runner.btw_thread_for(thread_id)
        agent, graph = await self.runner.btw(
            thread_id,
            info.model or None,
            # 工具根目录跟主会话一致 —— btw 是主会话的旁路, 不是
            # 独立会话。曾经漏传, 导致 btw 的 cwd 变成进程 cwd,
            # 跟主会话指向完全不同的目录。
            workspace_id=info.workspace_id,
        )

        config = {
            "configurable": {"thread_id": btw_tid},
            "recursion_limit": agent.recursion_limit,
        }

        # 首轮把**主会话的历史**拼进来, 让 btw 能接着主对话说话。
        #
        # 为什么只拼首轮: 拼进来之后 ``#btw`` 线程自己就有了完整历史
        # (主历史那部分 + 后续问答)。每轮都重拼会让上下文指数增长 ——
        # 第二轮会把"主历史 + 第一轮问答 + 主历史 + 它的回答"再存一遍。
        #
        # 代价: 主会话在 btw 开始之后继续说, btw 是看不到的。这是快照
        # 语义 —— 想要最新上下文就清空重开。换成每轮同步会带来"要不要
        # 去重""两边的消息怎么对齐"这些没有正确答案的问题。
        fresh = await self._btw_is_fresh(btw_tid)

        messages: list[dict] = []
        if fresh:
            messages.extend(await self._btw_context(thread_id))

        # 提示放在主历史**之后**、问题**之前**。
        #
        # 放最前面的话, 模型读完一大段主对话后早就忘了这条约束; 放最后
        # 作为紧邻问题的说明, 才是它真正会照着做的位置。
        #
        # 为什么只放一次: 它描述的是不变的前提（这里没有工具）, 不是可变
        # 的状态。同一段文本重复 N 次只是白烧 token。但完全不放也不行 ——
        # 模型多轮之后会把这前提忘掉, 重新开始尝试调用。
        if fresh:
            note = agent.reminder()
            if note:
                messages.append({"role": "user", "content": note})

        messages.append({"role": "user", "content": content})
        payload = {"messages": messages}

        yield Event.start(btw_tid, "btw", 0)

        usage: dict = {}
        think_delta = ReasoningDelta()
        counter = {"n": 0}

        def next_id() -> str:
            n = counter["n"]
            counter["n"] += 1
            return f"btw-{n}"

        own_task = asyncio.current_task()
        if own_task is not None:
            self.runner.register_task(btw_tid, own_task)

        try:
            with agent.tool_scope():
                stream = graph.astream(
                    payload, config=config, stream_mode=["updates", "messages"]
                )
                async for mode_name, chunk in stream:
                    if mode_name == "messages":
                        msg, _meta = chunk
                        # 同 send(): 只转发模型输出。btw 没工具, 理论上不会
                        # 有 ToolMessage, 但共用同一套代码就该守同一条规则 ——
                        # 否则以后给 btw 开工具时这个坑会静默复活。
                        if not _is_model_output(msg):
                            continue
                        delta = _content_to_text(getattr(msg, "content", ""))
                        if delta:
                            yield Event.token(f"btw-{counter['n']}", delta)
                        # 思考过程增量。与 send() 同一套逻辑 ——
                        # chunk 上的 reasoning_content 是**增量** (每块
                        # 只带自己那段), 见 ReasoningDelta。
                        d = think_delta.delta(reasoning_of(msg) or "")
                        if d:
                            yield Event.thinking(f"btw-{counter['n']}", d)
                        got = _usage_from(msg)
                        if got["input_tokens"]:
                            usage = got
                        continue

                    if not isinstance(chunk, dict):
                        continue
                    for _node, value in chunk.items():
                        if not isinstance(value, dict):
                            continue
                        for m in value.get("messages") or []:
                            if type(m).__name__ != "AIMessage":
                                continue
                            text = _content_to_text(m.content)
                            if not text:
                                continue
                            yield Event.message(
                                MessageOut(
                                    id=next_id(),
                                    role=MessageRole.ASSISTANT,
                                    type=MessageType.TEXT,
                                    content=text,
                                    created_at=time.time(),
                                )
                            )

        except asyncio.CancelledError:
            yield Event(EventType.ABORTED, {"thread_id": btw_tid})
            raise
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            yield Event.error(
                str(ErrorKind.LLM_ERROR),
                f"{type(exc).__name__}: {exc}",
            )
            return
        finally:
            self.runner.unregister_task(btw_tid)

        yield Event.done(btw_tid, counter["n"], usage)

    async def _btw_context(self, thread_id: str) -> list[dict]:
        """取主会话的历史, 转成可以直接塞进 payload 的形状。

        Args:
            thread_id: 主会话 ID。

        Returns:
            ``[{"role": ..., "content": ...}, ...]``, 与 ``messages`` 入参
            同构。主会话为空时返回空列表。

        **形状必须与主会话逐字节一致**, 否则 prompt cache 全线失效
        -----------------------------------------------------------

        provider 的缓存前缀顺序是 ``tools → system → messages``, 按 token
        序列逐块匹配。这里只要改动任何一条消息的角色、内容或顺序, 从改动
        那一条起后面全部对不上, 命中率会断崖式下跌。

        曾经的做法是把工具交互"压平"成纯对话::

            AIMessage(tool_calls=['read'])   ->  (丢弃, content 为空)
            ToolMessage('   1	---
  ...') ->  user: "[read result]
   1	---..."

        看起来更干净, 而且不用让 btw 理解 tool_calls。实测代价是灾难性的:
        真实会话(32 条, 8 次工具调用)下 btw 首轮 cached_tokens 从 3840
        掉到 768 —— **19%**, 而且更糟: 如果同时给 btw 传了相同的 tools,
        前缀在 tools 段命中一部分, messages 段立刻分叉, 反而比完全不带
        tools 更差。

        现在的做法是**原样保留** ``AIMessage.tool_calls`` 与 ``ToolMessage``。
        btw 的 agent 没有工具, 但它看到"主对话里调用过什么、返回了什么"
        完全是合理的 —— 那是历史记录, 不是当前能力。真正阻止它调工具的是
        guard(``allowed_tools = ()``), 与上下文形状无关。

        实测(真实会话, 主会话缓存已建立):

        ========================================  =========
        做法                                       命中率
        ========================================  =========
        无 tools + 压平形状(旧)                       92%
        有 tools + 压平形状                          19%
        无 tools + 原始消息对象(新)                   95%
        有 tools + 原始消息对象                       95%
        ========================================  =========

        保留"无 tools"而不是给 btw 补一套相同的 tools: 后者虽然也是 95%,
        但让 btw 的请求带上它会尝试调用的工具, 而它实际一个都不能用 ——
        guard 会拒绝, 白烧一次往返。既然效果相同, 就别制造这个诱惑。

        唯一被丢掉的是 ``SystemMessage``: btw 有自己的 system prompt, 两份
        身份说明混在一起会互相冲突。system 消息只出现在开头, 丢掉它不影响
        后续前缀的连续性(实测 95%)。
        """
        try:
            raw = await self._raw_unchecked(thread_id)
        except Exception:  # noqa: BLE001 - 取不到就当没有上下文
            return []

        out: list[dict] = []
        for m in raw:
            kind = type(m).__name__

            if kind == "SystemMessage":
                # 见上: btw 有自己的身份说明
                continue

            if kind == "HumanMessage":
                text = _content_to_text(m.content)
                if text.strip():
                    out.append({"role": "user", "content": text})
                continue

            if kind == "ToolMessage":
                # 原样保留工具结果。``tool_call_id`` 是必填的 —— 丢掉它
                # provider 会拒绝这条消息, 而且前缀形状也就变了。
                entry = {
                    "role": "tool",
                    "content": _content_to_text(m.content),
                    "tool_call_id": getattr(m, "tool_call_id", "") or "",
                }
                name = getattr(m, "name", "") or ""
                if name:
                    entry["name"] = name
                out.append(entry)
                continue

            if kind == "AIMessage":
                text = _content_to_text(m.content)
                calls = getattr(m, "tool_calls", None) or []
                if not calls and not text.strip():
                    # 彻底的空气泡, 没有信息量
                    continue

                entry = {"role": "assistant", "content": text}
                if calls:
                    # 形状照着 OpenAI wire format: ``function.arguments``
                    # 是 JSON **字符串**。LangChain 的 tool_calls 里
                    # arguments 已经是 dict, 这里转回去, 让 provider 收到
                    # 的前缀与主会话保持一致。
                    entry["tool_calls"] = [
                        {
                            "id": c.get("id", ""),
                            "type": "function",
                            "function": {
                                "name": c.get("name", ""),
                                "arguments": json.dumps(c.get("args") or {}, ensure_ascii=False),
                            },
                        }
                        for c in calls
                    ]
                out.append(entry)
                continue

            # 未知类型直接跳过, 不让它污染前缀

        return out

    async def _btw_is_fresh(self, btw_tid: str) -> bool:
        """判断这个 btw 线程是否还没有任何消息。

        Returns:
            ``True`` 表示可以注入开头的提示。

        为什么问 checkpointer 而不是查进程内状态: 服务重启后线程还在,
        内存标记却没了 —— 用内存标记会导致重启后重复注入提示。以库里的
        真实状态为准, 重启多少次都只有一次。
        """
        try:
            return not await self._raw_unchecked(btw_tid)
        except Exception:  # noqa: BLE001 - 探测失败按"已有历史"处理
            return False

    async def btw_history(self, thread_id: str) -> list[MessageOut]:
        """读旁路问答的历史 —— **只含 btw 自己的问答**。

        与 :meth:`history` 相同的转换, 只是读 ``#btw`` 线程。
        前端重新打开弹窗时用它恢复之前的问答。

        为什么要裁剪
        ============

        ``#btw`` 线程的 checkpoint 里**含主会话历史** —— 首轮为了“能
        接着主对话说话”, 把主历史整段拼进了 payload (见 :meth:`btw`)。
        那是给**模型**看的上下文, 不该出现在 btw 面板里。

        实测的坑: 不裁剪时 ``btw_history()`` 返回 8 条, 其中 6 条是主
        会话的消息。表现是“刷新后再打开 btw, 主对话的内容全跑到侧边栏
        里了” —— 而首次打开是对的 (流式路径只 append 新内容)。

        分界点用 ``<system-reminder>``
        ============================

        btw 的提示严格位于“主历史之后、第一个问题之前”, 且整个线程里
        只出现一次。所以第一条 reminder 之后的内容就是 btw 自己的。

        不用“记住拼了 N 条”: 那需要在 checkpoint state 里加字段 (等于
        改 ``create_agent`` 的 schema), 而这个标记本来就存在、本来就
        只出现一次、还正好在边界上。
        """
        btw_tid = self.runner.btw_thread_for(thread_id)
        # 必须用 _history_unchecked: ``#btw`` 不是注册会话, 走 history()
        # 会被"会话不存在"挡住 —— 于是弹窗永远显示空。
        raw = await self._raw_unchecked(btw_tid)
        if not raw:
            return []

        # 找第一条 reminder 的位置。找不到说明这条线程不是按正常流程
        # 建的 (旧数据 / 被外部写入) —— 那时宁可全部返回, 也不要因为
        # 猜错边界而把用户的问答砍掉。
        start = 0
        for i, msg in enumerate(raw):
            if type(msg).__name__ == "HumanMessage" and is_reminder(
                _content_to_text(msg.content)
            ):
                start = i + 1
                break

        kept = raw[start:]
        stamps = await self._timestamps(btw_tid, len(raw))
        # 下标要跟着偏移, 否则时间戳会整体错位到前面的主历史上
        shifted = {i: stamps.get(start + i, 0.0) for i in range(len(kept))}
        return self._convert(kept, shifted)

    async def clear_btw(self, thread_id: str) -> dict:
        """清空旁路问答的历史。

        ``/btw --clear`` 用它。**只删 btw 线程**, 主会话不受影响。

        必须**同时**清两样东西, 少一样都是假的:

        1. ``anvil_sessions`` 里的元数据行 —— 但 ``#btw`` 根本不在那张表
           里, 所以这一步对它是空操作, 只是为了和 :meth:`Sessions.delete`
           的形状对齐 (万一将来 btw 也登记成会话)。
        2. **checkpointer 里的消息** —— 真正存对话的地方。

        漏掉第 2 步的表现: 清空后前端列表变空 (内存清了), 一刷新
        全回来 (从 checkpoint 重读)。实测就是这么个 bug。

        正常删会话走的是 :meth:`SessionService.delete_session`, 它做的是
        ``store.delete()`` + ``_purge_checkpoints()``。这里不能直接复用
        —— 那会连带校验会话存在性, 而 ``#btw`` 不是会话。
        """
        btw_tid = self.runner.btw_thread_for(thread_id)

        # 先清缓存: agent 实例可能正握着一个读过的图, 不 evict 会让
        # 下一次调用看到陈旧的 state。
        self.runner.evict(btw_tid)

        self.store.delete(btw_tid)          # 对 #btw 是空操作, 保留以示对齐
        purged = self._purge_btw_checkpoints(btw_tid)

        return {
            "thread_id": thread_id,
            "btw_thread_id": btw_tid,
            "cleared": purged,
        }

    def _purge_btw_checkpoints(self, btw_tid: str) -> bool:
        """删掉该 btw 线程在 checkpointer 里的全部记录。

        Returns:
            ``True`` 表示确实删掉了东西。

        为什么直接写 SQL 而不走 ``SqliteSaver``: LangGraph 的 checkpointer
        没有公开的"删除一个 thread"接口, 只有 ``adelete_thread`` 在某些
        版本里存在。直接删表最稳, 且与 :meth:`SessionService._purge_checkpoints`
        的做法一致 —— 那边也是手写 DELETE。

        失败只吞掉并返回 ``False``: 清空失败不该让接口 500, 前端会看到
        ``cleared: false`` 并保持列表原样。
        """
        try:
            conn = self.store.conn
            total = 0
            for table in ("writes", "checkpoints", "checkpoint_blobs"):
                try:
                    cur = conn.execute(
                        f"DELETE FROM {table} WHERE thread_id = ?", (btw_tid,)
                    )
                    total += cur.rowcount or 0
                except Exception:  # noqa: BLE001 - 表可能不存在 (老 schema)
                    continue
            conn.commit()
            return total > 0
        except Exception:  # noqa: BLE001
            return False

    # ---------------------------------------------------------------- 压缩
    def _overhead_for(self, thread_id: str) -> tuple[int, int]:
        """system prompt 与工具 schema 的 token 占用。

        用于把这两块从窗口里扣掉再判断"还剩多少能说话"。取不到就返回
        ``(0, 0)`` —— 保守方向是让压缩更晚触发, 而不是更早误触发。
        """
        try:
            from .context import _tool_schema_text, count_tokens

            info = self.sessions.get_session(thread_id)
            agent, _ = self.runner._cache.get(
                (thread_id, info.agent_profile or "build", info.model or "", info.workspace_id or ""),
                (None, None),
            )
            if agent is None:
                agent = self.runner.agent_class(info.agent_profile or "build")(
                    settings=self.runner.settings_for(info.model),
                    cwd=self.runner.cwd_for(info.workspace_id),
                )
            prompt_text = agent.build_prompt().text
            tools_text = _tool_schema_text(list(getattr(agent, "api_tools", ()) or ()))
            return count_tokens(prompt_text), count_tokens(tools_text)
        except Exception:  # noqa: BLE001 - 只是估算, 失败就当 0
            return 0, 0

    async def compact(self, thread_id: str, keep_messages: int = 6) -> dict:
        """手动压缩一个会话。

        Args:
            thread_id: 会话 ID。
            keep_messages: 至少保留的尾部条数。

        Returns:
            压缩结果字典 (含摘要、省下的 token、区间)。

        Raises:
            ApiError: 会话不存在 / 正在执行中 / 历史太短 / 模型输出不合模板。
        """
        from .errors import ApiError, ErrorKind, busy, not_found

        if not self.sessions.exists(thread_id):
            raise not_found(f"会话不存在: {thread_id}")

        # 正在跑的话不压: 历史正在被写入, 此刻算出的 keep_from 立刻就过期,
        # 而且压缩请求和会话请求会争同一个模型连接。
        if self.runner.is_running(thread_id):
            raise busy(f"会话 {thread_id} 正在执行中, 无法压缩")

        lock = self.runner.lock(thread_id)
        if lock.locked():
            raise busy(f"会话 {thread_id} 正在执行中, 无法压缩")

        async with lock:
            raw = await self.raw_history(thread_id)
            from ..compact import CompactionError

            try:
                result = await self.compaction.compact(
                    thread_id, raw, keep_messages=keep_messages
                )
            except CompactionError as exc:
                raise ApiError(
                    ErrorKind.BAD_REQUEST, str(exc)
                ) from exc

            self.sessions.touch(thread_id, message_count=self.store.message_count(thread_id))
            return result.to_dict()

    def undo_compaction(self, thread_id: str) -> dict:
        """撤销压缩, 历史恢复完整。"""
        from .errors import not_found

        if not self.sessions.exists(thread_id):
            raise not_found(f"会话不存在: {thread_id}")
        ok = self.compaction.undo(thread_id)
        return {"thread_id": thread_id, "restored": bool(ok)}

    def compaction_state(self, thread_id: str) -> dict:
        """压缩状态: 是否已压缩、摘要、用量与阈值。"""
        from .errors import not_found

        if not self.sessions.exists(thread_id):
            raise not_found(f"会话不存在: {thread_id}")

        data = self.store.get_compaction(thread_id) or {}
        info = self.sessions.get_session(thread_id)
        out = {
            "thread_id": thread_id,
            "compacted": bool(data.get("summary")),
            "summary": data.get("summary") or "",
            "keep_from": data.get("keep_from", 0),
            "created_at": data.get("created_at", 0.0),
            "context_start": info.context_start,
        }
        out["budget"] = self.compaction.budget(thread_id).to_dict()
        return out

    # ---------------------------------------------------------------- 模式
    async def set_mode(self, thread_id: str, mode: str) -> dict:
        """改会话模式。

        模式**不**重建会话 —— 只更新元信息。

        Returns:
            ``{"thread_id", "mode", "plan_dir", "allowed_tools"}``
        """
        if mode not in VALID_MODES:
            from .errors import bad_request

            raise bad_request(f"未知模式: {mode!r}, 应为 {list(VALID_MODES)} 之一")

        info = self.sessions.get_session(thread_id)  # 校验存在
        prev_mode = info.agent_profile or "build"
        self.sessions.touch(thread_id, agent_profile=mode)

        agent, _ = await self.runner.get(thread_id, mode, info.model, info.workspace_id)

        # 只有**真的换模式**才准备提示。
        # 重复点同一个模式不该往上下文里塞重复声明。
        if mode != prev_mode:
            reminder = agent.reminder()
            if reminder:
                self._pending_reminder[thread_id] = reminder
        profile = agent.profile
        plan_dir = ""
        if mode == "plan":
            plan_dir = str(agent.plan_dir) if hasattr(agent, "plan_dir") else ""

        return {
            "thread_id": thread_id,
            "mode": mode,
            "plan_dir": plan_dir,
            "allowed_tools": list(profile.allowed_tools),
        }


__all__ = ["MessageService"]
