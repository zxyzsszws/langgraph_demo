"""门面 —— 把各服务组装成一个对象。

Web 层只需要 ``ApiService`` 一个入口。

.. code-block:: python

    svc = ApiService()
    svc.create_session(title="测试")
    async for ev in svc.send_message(tid, "你好"):
        ...

生命周期
========

``ApiService`` 持有 :class:`SessionStore` (数据库连接) 和 agent 缓存,
应当**整个进程一个实例**, 不要每次请求新建。

FastAPI 用 ``lifespan`` 管::

    @asynccontextmanager
    async def lifespan(app):
        app.state.api = ApiService()
        yield
        app.state.api.close()
"""

from __future__ import annotations

import os
from typing import Any

from ..config import Settings
from ..store import SessionStore, anvil_home, default_db_path
from .catalog import (
    list_commands,
    list_modes,
    list_models,
    list_skills,
    list_subagents,
    list_tools,
    run_command,
)
from .context import DEFAULT_DEBUG_MESSAGES, build_context
from .messages import MessageService
from .models import (
    CommandResultOut,
    ContextOut,
    Event,
    MessageOut,
    SessionOut,
    StatsOut,
    WorkspaceOut,
)
from .runner import AgentRunner
from .sessions import VALID_MODES, SessionService
from .workspaces import WorkspaceService


class ApiService:
    """API 门面。

    Args:
        store: 会话存储。默认用 ``~/.anvil/sessions.db``。
        settings: 运行配置。默认从环境变量读。
        cwd: 工具根目录。默认进程当前目录。
    """

    def __init__(
        self,
        store: SessionStore | None = None,
        settings: Settings | None = None,
        cwd: str | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.cwd = cwd or os.getcwd()
        # SessionStore 需要显式 open() 才可用。这里统一打开,
        # 让调用方不必记得 —— Web 层只想要一个能用的门面。
        self.store = store or SessionStore.open()
        self.sessions = SessionService(self.store, self.settings)
        self.runner = AgentRunner(self.store, self.settings, self.cwd)
        self.messages = MessageService(self.sessions, self.runner, self.settings)
        self.workspaces = WorkspaceService(self.store)

    # ---------------------------------------------------------------- 维护
    def purge_orphan_btw(self) -> int:
        """清掉主会话已不存在的 ``#btw`` 线程。

        Returns:
            清掉的线程数。

        暴露出来是为了两件事: 服务启动时自动扫一次 (老版本升级上来时
        库里有旧孤儿), 以及给一个手动入口。

        删除主会话时已经级联删 btw 了, 这里处理的是"级联生效之前就
        留下的"以及"绕过 API 直接删库"这两种情况。
        """
        return self.sessions.purge_orphan_btw()

    # ---------------------------------------------------------------- 健康
    def health(self) -> dict:
        """健康检查信息。

        含 ``settings`` 段 —— 告诉调用方配置从哪来、读没读到。
        排查「我明明改了 settings.json 怎么没生效」时先看这里。
        """
        from ..config import describe

        return {
            "ok": True,
            "anvil_home": str(anvil_home()),
            "db_path": str(default_db_path()),
            "model": self.settings.chat_model_name,
            "base_url": self.settings.openai_api_url,
            "cwd": self.cwd,
            "settings": describe(self.settings.user_settings),
        }

    # ---------------------------------------------------------------- 会话
    def list_sessions(
        self, limit: int = 20, include_archived: bool = False
    ) -> list[SessionOut]:
        return self.sessions.list_sessions(limit, include_archived)

    def create_session(
        self,
        title: str = "",
        cwd: str = "",
        agent_profile: str = "build",
        thread_id: str | None = None,
        workspace_id: str = "",
    ) -> SessionOut:
        # 绑了 workspace 就校验它存在, 否则会建出一个指向空目录的会话
        if workspace_id:
            self.workspaces.get(workspace_id)
        return self.sessions.create_session(
            title=title or "",
            cwd=cwd,
            agent_profile=agent_profile,
            thread_id=thread_id,
            workspace_id=workspace_id,
        )

    def get_session(self, thread_id: str) -> SessionOut:
        return self.sessions.get_session(thread_id)

    def rename_session(self, thread_id: str, title: str) -> SessionOut:
        return self.sessions.rename_session(thread_id, title)

    def delete_session(self, thread_id: str) -> dict:
        """删除会话, 并清掉缓存的 agent 实例。

        不 evict 的话, 缓存里的图还持有旧 checkpointer 状态,
        如果带着同一个 thread_id 新建会话会读到脏数据。

        **级联**: 会话 + 它的 btw 线程 + 所有 subagent 线程。
        见 :mod:`anvil.api.cascade`。

        Returns:
            统计信息: ``{"threads": N, "btw": N, "subagents": N}``。
        """
        stats = self.sessions.delete_session(thread_id)
        self.runner.evict(thread_id)
        return stats

    def set_model(self, thread_id: str, model: str) -> SessionOut:
        """换会话模型并清掉缓存的 agent 实例。

        必须 evict: 实例按 (thread, mode, model) 缓存, 但旧模型的实例
        还占着内存; 而且换回来时重新构造能保证 prompt/工具一致。
        """
        out = self.sessions.set_model(thread_id, model)
        self.runner.evict(thread_id)
        return out

    def set_archived(self, thread_id: str, archived: bool) -> SessionOut:
        if archived:
            self.runner.evict(thread_id)
        return self.sessions.set_archived(thread_id, archived)

    # ---------------------------------------------------------------- 工作区
    def list_workspaces(self) -> list[WorkspaceOut]:
        return self.workspaces.list()

    def create_workspace(self, path: str, name: str = "") -> WorkspaceOut:
        return self.workspaces.create(path, name)

    def delete_workspace(self, workspace_id: str) -> dict:
        """删除 workspace **及其下的所有会话** (级联)。

        会话会连带删掉它们自己的派生线程 (btw + 子代理) —— 见
        :mod:`anvil.api.cascade`。

        必须 evict 绑定过它的会话 —— 那些 agent 实例的 cwd 指向已删目录,
        继续跑会往不存在的地方写文件。

        Returns:
            统计信息: ``{"sessions": N, "threads": N, "btw": N, "subagents": N}``。

        为什么从「解绑」改成「级联删」
        ==============================

        老行为是「删工作区只解绑会话」, 理由是「破坏面太大」。但那个理由
        站不住:

        - 用户点删除时看到的确认框写着「下面的 N 个会话会一并删除」,
          还点了确认 —— 那就是明确授权。
        - 不级联的话, 会话变成**悬空**的: 工作区没了, 会话还在, 但工具
          根目录已经没了 (退回进程 cwd)。用户看着列表里的会话, 不知道
          它们已经「改了家」。

        现在的规则是「确认框说清楚, 删就删干净」。
        """
        from .cascade import purge_workspace

        # 先收集 —— 删完就拿不到了
        sessions = self.store.sessions_in_workspace(workspace_id)

        # evict 必须在删除**之前**做: 实例还持有 workspace_id,
        # 删完就查不到了。
        for info in sessions:
            self.runner.evict(info.thread_id)

        stats = purge_workspace(self.store, workspace_id)
        return stats

    def rename_workspace(self, workspace_id: str, name: str) -> WorkspaceOut:
        return self.workspaces.rename(workspace_id, name)

    # 会话不能换 workspace —— 绑定决定工具根目录, 而历史消息里的工具调用
    # 记的是相对路径。换根目录会让旧路径指向别的文件, 模型接着推理就读到
    # 无关内容。这个能力曾被实现过, 现在刻意不再提供; 要换目录请新建会话。

    def set_context_range(
        self, thread_id: str, start: int, end: int = -1
    ) -> SessionOut:
        """设置进上下文的消息区间 ``[start, end)``。

        为将来的 ``/compact`` 预留: 目前只存不用, 不影响实际上下文。
        """
        from .errors import bad_request

        try:
            ok = self.store.set_context_range(thread_id, start, end)
        except ValueError as exc:
            raise bad_request(str(exc)) from exc
        if not ok:
            from .errors import not_found

            raise not_found(f"会话不存在: {thread_id}")
        return self.sessions.get_session(thread_id)

    def stats(self) -> StatsOut:
        return self.sessions.stats()

    # ---------------------------------------------------------------- 消息
    async def history(self, thread_id: str) -> list[MessageOut]:
        return await self.messages.history(thread_id)

    def send_message(self, thread_id: str, content: str, mode: str | None = None):
        """发消息, 返回**事件异步生成器**。

        注意这是**普通函数** (不是 async) —— 它直接返回生成器, 调用方
        ``async for`` 迭代即可::

            async for event in svc.send_message(tid, "你好"):
                ...

        ``send()`` 内部做了参数校验 (会话存在、非空、非忙),
        但校验发生在**首次迭代时** —— 生成器是惰性的。
        所以拿生成器本身不会抛异常; 想让校验立即发生就别用 ``async for``,
        而是先 ``agen = svc.send_message(...)`` 再 ``await agen.__anext__()``。
        """
        return self.messages.send(thread_id, content, mode)

    # ---------------------------------------------------------------- 旁路
    def btw(self, thread_id: str, content: str, mode: str | None = None):
        """旁路问答的事件流。

        与 :meth:`send_message` 一样返回生成器 (不是 async 函数),
        且**没有** busy 检查 —— btw 写的是另一个 checkpoint 线程,
        主会话正在跑也不冲突。

        例外是**同一个 btw 线程**: 连点两次会争同一个锁。那个检查在
        ``messages.btw`` 内部, 由 runner 的 task 注册保证。
        """
        return self.messages.btw(thread_id, content, mode)

    async def btw_history(self, thread_id: str) -> list:
        """读旁路问答历史。重新打开弹窗时用它恢复。"""
        return await self.messages.btw_history(thread_id)

    async def clear_btw(self, thread_id: str) -> dict:
        """清空旁路问答历史 (只删 ``#btw`` 线程)。"""
        return await self.messages.clear_btw(thread_id)

    async def subagent_runs(self, thread_id: str) -> list[dict]:
        """列出会话派过的子代理运行 (名字 / 状态 / 最终回答)。"""
        return await self.messages.subagent_runs(thread_id)

    async def subagent_history(self, thread_id: str, run_id: str = "") -> list:
        """读某个子代理运行的完整对话。"""
        return await self.messages.subagent_history(thread_id, run_id)

    async def context(
        self,
        thread_id: str,
        debug: bool = False,
        debug_messages: int = DEFAULT_DEBUG_MESSAGES,
    ) -> ContextOut:
        """Snapshot of what the model will be sent for this session.

        Answers the web UI's "context" button: token counts always, plus the
        system prompt and recent messages when debug is set.
        """
        info = self.sessions.get_session(thread_id)

        # The prompt depends on the agent shape, so build it via a real agent
        # rather than a bare function -- build/plan differ only in permissions,
        # but reusing the agent keeps this honest if that changes.
        agent = self.runner.agent_class(info.agent_profile)(
            settings=self.runner.settings_for(info.model),
            cwd=self.runner.cwd_for(info.workspace_id),
        )
        raw = await self.messages.raw_history(thread_id)

        return await build_context(
            thread_id=thread_id,
            mode=info.agent_profile,
            model_name=info.model or self.settings.chat_model_name,
            agent=agent,
            raw_messages=raw,
            debug=debug,
            debug_messages=debug_messages,
        )

    # ---------------------------------------------------------------- 压缩
    async def compact(self, thread_id: str, keep_messages: int = 6) -> dict:
        """压缩会话历史, 历史换成结构化摘要。

        见 :mod:`anvil.compact`。
        """
        return await self.messages.compact(thread_id, keep_messages=keep_messages)

    def undo_compaction(self, thread_id: str) -> dict:
        """撤销压缩。"""
        return self.messages.undo_compaction(thread_id)

    def compaction_state(self, thread_id: str) -> dict:
        """压缩状态与预算 (给 UI 显示"要不要压")。"""
        return self.messages.compaction_state(thread_id)

    async def set_mode(self, thread_id: str, mode: str) -> dict:
        return await self.messages.set_mode(thread_id, mode)

    def is_running(self, thread_id: str) -> bool:
        return self.runner.is_running(thread_id)

    async def abort(self, thread_id: str) -> bool:
        """中止正在跑的任务。

        Returns:
            是否真的中止了一个在跑的任务。
        """
        return await self.runner.cancel(thread_id)

    # ---------------------------------------------------------------- 清单
    def tools(self):
        return list_tools()

    def modes(self):
        return list_modes(self.runner)

    def models(self) -> list[dict]:
        """可选模型 (来自 ``~/.anvil/settings.json``)。"""
        return list_models(self.settings)

    def skills(self) -> dict:
        """已发现的技能 (name / description / location)。"""
        return list_skills(self.cwd)

    def subagents(self) -> dict:
        """已发现的子代理 (name / description / 工具白名单)。"""
        return list_subagents(self.cwd)

    def commands(self):
        return list_commands()

    async def run_command(
        self,
        line: str,
        cwd: str | None = None,
        thread_id: str = "",
    ) -> CommandResultOut:
        """执行斜杠命令。

        Args:
            line: 完整命令行, 如 ``"/compact"``。
            cwd: 命令的工作目录。默认用服务的 cwd。
            thread_id: 会话 ID。``/compact`` 需要它才知道压哪个会话;
                不给时压缩类命令会报"没有绑定的会话"。

        以前这里把 ``model`` 写死成 ``None``, 于是 ``/init`` 的第三步
        (用模型生成指南) 永远失败, 报"当前上下文没有可用的模型"。
        现在按会话取模型 —— 会话没记录时退回全局默认, 而不是 ``None``。
        """
        from ..commands import CommandContext

        model: Any = None
        if thread_id:
            try:
                info = self.sessions.get_session(thread_id)
                model = self.runner.settings_for(info.model).chat_model_name
            except Exception:  # noqa: BLE001 - 会话不存在就用默认模型
                model = self.settings.chat_model_name
        else:
            model = self.settings.chat_model_name

        ctx = CommandContext(
            cwd=cwd or self.cwd,
            model=model,
            thread_id=thread_id,
            # /compact 用它在存储里写摘要。不传的话命令会明确报"不支持"。
            compactor=self.messages.compaction,
        )
        return await run_command(line, ctx)

    # ---------------------------------------------------------------- 生命周期
    def close(self) -> None:
        """释放资源。"""
        self.runner.clear()
        try:
            self.store.close()
        except Exception:  # noqa: BLE001 - 关闭失败不该抛
            pass

    def __enter__(self) -> ApiService:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


__all__ = ["ApiService", "VALID_MODES"]
