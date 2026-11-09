"""Agent 运行器 —— 实例缓存 + 并发控制。

为什么要缓存实例
================

``BaseAgent.create()`` 会构造 prompt、中间件、LangGraph 图, 是重活。
每次请求新建会:

1. 浪费时间 (实测 prompt 构造 + 图编译约 50-200ms)
2. 重新打印 ``dump_context`` 输出 (如果开了)
3. 破坏 ``reset_context_cache()`` 的语义

所以按 ``(thread_id, mode)`` 缓存。

为什么要并发控制
================

同一个 ``thread_id`` 同时跑两个任务, LangGraph 的 checkpoint 会互相覆盖 ——
后写入的把先写入的消息抹掉。这不是竞态那么隐蔽的问题, 是**确定性**的数据丢失。

用 :class:`asyncio.Lock` 按 thread 串行化, 冲突时抛 ``busy``。
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..agents import BuildAgent, BtwAgent, PlanAgent
from ..agents.base import BaseAgent
from ..config import Settings
from ..store import SessionStore
from .errors import bad_request
from .sessions import VALID_MODES


class AgentRunner:
    """管 agent 实例的生命周期。

    Args:
        store: 会话存储 —— 用它的 checkpointer。
        settings: 运行配置。
        cwd: 工具根目录。空则用进程当前目录。
    """

    def __init__(
        self,
        store: SessionStore,
        settings: Settings | None = None,
        cwd: str | None = None,
    ) -> None:
        self.store = store
        self.settings = settings or Settings()
        self.cwd = cwd

        #: ``(thread_id, mode, model, workspace_id)`` → (agent, 图)
        #: 模型和 workspace 都进键: 任一变化都必须重建, 否则 agent
        #: 还用着旧的模型或旧的工具根目录
        self._cache: dict[tuple[str, str, str, str], tuple[BaseAgent, object]] = {}

        #: ``thread_id`` → 锁。串行化同一会话的并发请求。
        self._locks: dict[str, asyncio.Lock] = {}

        #: ``thread_id`` → 压缩摘要的提供者。用于把
        #: ``<conversation-checkpoint>`` 注入每次模型调用。
        #:
        #: 由 :class:`~anvil.api.messages.MessageService` 设置 —— 它才知道
        #: 摘要存在哪个会话的元信息里。抽查不到就是"没压缩过", 不注入。
        self.checkpoint_provider: Any = None

        #: ``thread_id`` → 正在跑的任务。用于真正的中止。
        #:
        #: 为什么要存任务而不只存个标志: 图一旦进入 ``astream``, 只有
        #: ``Task.cancel()`` 能让它停下来。设标志位的话要等下一个 chunk
        #: 才生效, 而模型正在思考时可能几十秒没有 chunk —— 用户点了停止
        #: 却看着界面继续转, 那等于没做。
        self._tasks: dict[str, asyncio.Task[None]] = {}

        #: 子代理运行器 (懒创建)。见 :meth:`subagent_runner`。
        self._subagent_runner: Any = None

    # ---------------------------------------------------------------- 实例
    def agent_class(self, mode: str) -> type[BaseAgent]:
        """模式 → agent 类。

        Raises:
            ApiError: 未知模式。
        """
        if mode == "plan":
            return PlanAgent
        if mode == "build":
            return BuildAgent
        if mode == "btw":
            return BtwAgent
        raise bad_request(f"未知模式: {mode!r}, 应为 {list(VALID_MODES)} 之一")

    def settings_for(self, model: str | None) -> Settings:
        """按会话模型派生一份 Settings。

        为什么是副本而不是改全局: ``self.settings`` 是进程级共享对象,
        改它会串到其它会话。``model_copy`` 出的副本共享同一个 LLM 缓存
        键, 不会额外建连接。
        """
        if not model or model == self.settings.chat_model_name:
            return self.settings
        return self.settings.model_copy(update={"chat_model_name": model})

    def cwd_for(self, workspace_id: str = "") -> str | None:
        """Resolve the working directory for a session.

        A bound workspace wins; otherwise fall back to the runner default
        (which is the process cwd, i.e. the pre-workspace behaviour).
        """
        if not workspace_id:
            return self.cwd
        ws = self.store.get_workspace(workspace_id)
        # 绑着但已被删除的 workspace: 退回默认, 不要让会话失效
        return ws.path if ws is not None else self.cwd

    async def get(
        self,
        thread_id: str,
        mode: str,
        model: str | None = None,
        workspace_id: str = "",
    ) -> tuple[BaseAgent, object]:
        """取 (实例, 图), 按需构造。

        ``model`` 为空时用全局默认; 传了就按会话模型构造。
        ``workspace_id`` 决定工具根目录, 也进缓存键 —— 同一个会话
        换 workspace 后必须重建实例, 否则工具还指着老目录。

        注意 ``create()`` 时传了**异步** checkpointer ——
        ``SqliteSaver`` (同步版) 不支持 ``astream_events``,
        而事件流必须走异步。

        图会从既有 checkpoint 恢复历史, 不需要手工喂 messages。
        """
        key = (thread_id, mode, model or "", workspace_id or "")
        if key not in self._cache:
            cls = self.agent_class(mode)
            agent = cls(
                settings=self.settings_for(model),
                cwd=self.cwd_for(workspace_id),
                # 摘要按会话现取。agent 实例是缓存的, 而摘要可能在之后
                # 又被更新一次 —— 传死字符串会让它一直注入旧的那份。
                checkpoint=self._checkpoint_cb(thread_id),
            )
            saver = await self.store.async_checkpointer()
            graph = agent.create(checkpointer=saver)
            self._cache[key] = (agent, graph)
        return self._cache[key]

    async def btw(
        self,
        thread_id: str,
        model: str | None = None,
        workspace_id: str = "",
    ) -> tuple[BaseAgent, object]:
        """取旁路问答用的 (实例, 图)。

        与 :meth:`get` 的区别有四处, 每一处都是**故意**的:

        1. **独立 thread_id** (``<主id>#btw``) —— btw 的消息落在
           checkpointer 里另一个线程下, 主会话的 ``history()`` 读不到,
           ``/compact`` 也碰不到。这是"不污染主会话"的实现方式。
        2. **不进缓存** —— btw 是一次性的, 缓存下来只会占内存。
        3. **不注入压缩摘要** —— 摘要描述的是主会话, 与题外话无关,
           塞进去反而让模型把主任务的上下文混进来。
        4. **工具根目录跟主会话一致** —— 见下面的说明。

        为什么第 4 条不能想当然
        ======================

        曾经写成 ``cwd=self.cwd`` —— 也就是进程的当前目录。结果是:
        主会话建在 WPS workspace 下, 工具的根目录是 WPS; 一执行
        ``/btw``, 工具的根目录变成进程 cwd (启动 anvil 的那个目录)。

        用户看到的现象是「btw 里列出来的文件跟主会话完全不是一批」,
        而且**没法解释** —— 因为两个面板长得一样, 都是同一个
        ``BtwAgent``, 只有工具根目录不同。

        btw 是**主会话的旁路**, 不是独立会话。它问的是"刚才那个
        目录里的那个文件", 工具根目录却指向别处 —— 问的和答的不是
        同一个世界。

        所以这里必须走 :meth:`cwd_for`, 跟主会话共用同一套解析逻辑
        (绑定的 workspace 优先, 绑着但已删除则退回默认)。
        """
        from ..agents.btw import btw_thread_id

        agent = BtwAgent(
            settings=self.settings_for(model),
            cwd=self.cwd_for(workspace_id),
            checkpoint=None,
        )
        saver = await self.store.async_checkpointer()
        graph = agent.create(checkpointer=saver)
        return agent, graph

    def btw_thread_for(self, thread_id: str) -> str:
        """主会话 ID → 它对应的 btw 线程 ID。"""
        from ..agents.btw import btw_thread_id

        return btw_thread_id(thread_id)

    # ---------------------------------------------------------------- 子代理
    def subagent_runner(self) -> Any:
        """子代理运行器 (懒创建)。

        与 agent 实例缓存**分开** —— 子代理没有「按会话缓存」的意义,
        它是个无状态的派发器, 只带预算和并发闸门。

        共享一个实例的理由: 并发闸门 (``Semaphore``) 必须是**全局**的,
        否则每个会话各自算并发上限, N 个会话就能跑 N 倍的子代理。
        """
        if self._subagent_runner is None:
            from ..subagents.runner import SubagentRunner

            self._subagent_runner = SubagentRunner(
                settings=self.settings,
                cwd=self.cwd,
                store=self.store,
            )
        return self._subagent_runner

    def subagent_context(self, workspace_id: str = "") -> Any:
        """构造子代理工具需要的运行时上下文。

        传给图的 ``context=`` 参数 —— 工具通过 ``runtime.context`` 拿到它。
        """
        from ..tools.subagent import SubagentContext

        return SubagentContext(
            runner=self.subagent_runner(),
            cwd=self.cwd_for(workspace_id),
            depth=0,
        )

    def _checkpoint_cb(self, thread_id: str):
        """给某个会话构造 checkpoint 提供者。

        返回 ``None`` 表示这个 runner 不做注入 (没接压缩服务时)。
        """
        provider = self.checkpoint_provider
        if provider is None:
            return None
        return lambda: provider(thread_id)

    def evict(self, thread_id: str) -> None:
        """丢掉某会话的所有实例 (删除/归档时调用)。"""
        for key in [k for k in self._cache if k[0] == thread_id]:
            del self._cache[key]
        self._locks.pop(thread_id, None)
        self._tasks.pop(thread_id, None)

    def clear(self) -> None:
        """清空所有缓存。"""
        self._cache.clear()
        self._locks.clear()

    # ---------------------------------------------------------------- 并发
    def lock(self, thread_id: str) -> asyncio.Lock:
        """取某个会话的锁 (没有则创建)。"""
        if thread_id not in self._locks:
            self._locks[thread_id] = asyncio.Lock()
        return self._locks[thread_id]

    def is_running(self, thread_id: str) -> bool:
        """该会话是否有任务在执行。"""
        task = self._tasks.get(thread_id)
        if task is not None and not task.done():
            return True
        lk = self._locks.get(thread_id)
        return lk is not None and lk.locked()

    def register_task(self, thread_id: str, task: asyncio.Task) -> None:
        """登记正在跑的任务, 供 :meth:`cancel` 中止。"""
        self._tasks[thread_id] = task

    def unregister_task(self, thread_id: str, task: asyncio.Task | None = None) -> None:
        """注销任务。

        Args:
            task: 传入时只在登记的就是它才删 —— 避免慢任务退出时
                误删同一会话里新起来的那个。
        """
        cur = self._tasks.get(thread_id)
        if cur is None:
            return
        if task is None or cur is task:
            self._tasks.pop(thread_id, None)

    async def cancel(self, thread_id: str) -> bool:
        """中止该会话正在跑的任务。

        Returns:
            是否真的中止了一个在跑的任务。

        Note:
            调用方要 ``await`` 它 —— 取消是异步生效的, 立刻返回 True 只表示
            "已发出取消", 不代表图已经退出。
        """
        task = self._tasks.get(thread_id)
        if task is None or task.done():
            return False
        task.cancel()
        # 等它真的结束, 否则紧接着重发消息会撞上还没退出的锁
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        self._tasks.pop(thread_id, None)
        return True

    # ---------------------------------------------------------------- 元信息
    def describe_modes(self) -> list[dict]:
        """所有模式的描述 (给 ``GET /api/modes``)。

        直接问 agent 类要 —— 不在 Web 层硬编码工具列表。
        """
        out = []
        for mode in VALID_MODES:
            agent = self.agent_class(mode)(settings=self.settings, cwd=self.cwd)
            profile = agent.profile
            out.append(
                {
                    "name": profile.name,
                    "description": profile.description,
                    "allowed_tools": list(profile.allowed_tools),
                    "writable_dirs": list(profile.writable_dirs),
                }
            )
        return out


__all__ = ["AgentRunner"]
