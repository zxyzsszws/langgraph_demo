"""会话服务 —— 对 :class:`SessionStore` 的 API 包装。

主要做三件事:

1. 把存储层对象转成对外模型 (:class:`SessionOut`)
2. 把「不存在」这类情况翻译成 :class:`ApiError`
3. 补上存储层不关心的默认值 (标题、模式等)

**不加任何业务规则** —— 存储层已经在做幂等、归档、裁剪,
这里只做协议适配。
"""

from __future__ import annotations

import os
from pathlib import Path

from ..config import Settings
from ..store import SessionStore, new_thread_id
from .errors import bad_request, not_found
from .models import SessionOut, StatsOut

#: 合法的模式名。与 ``anvil.agents`` 的两个子类对应。
VALID_MODES = ("build", "plan")


class SessionService:
    """会话 CRUD。

    Args:
        store: 会话存储。默认用 ``~/.anvil/sessions.db``。
        settings: 运行配置 (用于填 ``model`` 字段)。
    """

    def __init__(
        self,
        store: SessionStore | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.store = store or SessionStore()

    # ---------------------------------------------------------------- 读
    def list_sessions(
        self, limit: int = 20, include_archived: bool = False
    ) -> list[SessionOut]:
        """列出会话, 按 ``updated_at`` 降序。"""
        infos = self.store.list(limit=limit, include_archived=include_archived)
        return [SessionOut.from_info(i) for i in infos]

    def get_session(self, thread_id: str) -> SessionOut:
        """取单个会话。

        Raises:
            ApiError: 会话不存在 (``not_found``)。
        """
        info = self.store.get(thread_id)
        if info is None:
            raise not_found(f"会话不存在: {thread_id}")
        return SessionOut.from_info(info)

    def exists(self, thread_id: str) -> bool:
        return self.store.get(thread_id) is not None

    def stats(self) -> StatsOut:
        """会话库统计。"""
        raw = self.store.stats()
        db_path = str(getattr(self.store, "db_path", "") or "")
        db_bytes = 0
        if db_path and Path(db_path).exists():
            db_bytes = Path(db_path).stat().st_size
        return StatsOut(
            sessions=int(raw.get("sessions", 0)),
            messages=int(raw.get("messages", 0)),
            archived=int(raw.get("archived", 0)),
            db_bytes=db_bytes,
            db_path=db_path,
        )

    # ---------------------------------------------------------------- 写
    def create_session(
        self,
        title: str = "",
        cwd: str = "",
        agent_profile: str = "build",
        thread_id: str | None = None,
        workspace_id: str = "",
    ) -> SessionOut:
        """新建会话。

        Args:
            title: 标题, 可空。
            cwd: 工作目录, 空则用进程当前目录。
            agent_profile: ``build`` 或 ``plan``。
            thread_id: 指定 ID (测试用), 空则自动生成。
            workspace_id: 所属 workspace。必填, 且必须已存在。

        Raises:
            ApiError: 模式非法 / 没给 workspace / workspace 不存在。
        """
        if agent_profile not in VALID_MODES:
            raise bad_request(
                f"未知模式: {agent_profile!r}, 应为 {list(VALID_MODES)} 之一"
            )
        if not workspace_id:
            raise bad_request("必须指定 workspace_id 才能新建会话")
        if self.store.get_workspace(workspace_id) is None:
            raise bad_request(f"workspace 不存在: {workspace_id}")
        tid = thread_id or new_thread_id()
        info = self.store.create(
            tid,
            title=title,
            cwd=cwd or str(os.getcwd()),
            model=self.settings.chat_model_name,
            agent_profile=agent_profile,
            workspace_id=workspace_id,
        )
        return SessionOut.from_info(info)

    def rename_session(self, thread_id: str, title: str) -> SessionOut:
        """改名。

        Raises:
            ApiError: 会话不存在。
        """
        if not self.store.rename(thread_id, title):
            raise not_found(f"会话不存在: {thread_id}")
        return self.get_session(thread_id)

    def set_model(self, thread_id: str, model: str) -> SessionOut:
        """换会话使用的模型。

        模型存在会话级别而不是全局设置里 —— 换模型应该是“我这一条对话
        换个更好的模型重试”，不该顺手改掉别人会话的配置。

        Raises:
            ApiError: 会话不存在 / 模型不在可选列表里。
        """
        model = (model or "").strip()
        if not model:
            raise bad_request("model 不能为空")

        allowed = {m["id"] for m in self.settings.available_models()}
        if model not in allowed:
            raise bad_request(
                f"未知模型: {model!r}，可选 {sorted(allowed)}"
            )

        if not self.store.set_model(thread_id, model):
            raise not_found(f"会话不存在: {thread_id}")
        return self.get_session(thread_id)

    def set_archived(self, thread_id: str, archived: bool) -> SessionOut:
        """归档 / 取消归档。"""
        if not self.store.set_archived(thread_id, archived):
            raise not_found(f"会话不存在: {thread_id}")
        return self.get_session(thread_id)

    def delete_session(self, thread_id: str) -> dict:
        """删除会话 (幂等), **并级联删掉它下面的所有东西**。

        级联范围: 该会话的 **btw 线程** + **所有 subagent 线程**。

        为什么要级联
        ============

        会话派生出去的线程是**独立的 checkpoint 线程**:
        ``<id>#btw`` 和 ``<id>#sub-<run_id>``。它们不在 ``anvil_sessions``
        表里 —— 会话列表看不到它们, 也没有任何接口能访问。但它们**一直
        占着磁盘**。

        实测 (老版本): 删掉全部会话后, 库里还留着 8 个 ``#btw`` 线程共
        80 个 checkpoint, 没有任何入口能清理它们。

        不级联 = **假删除**: 索引没了, 数据还在。

        Returns:
            统计信息: ``{"threads": N, "btw": N, "subagents": N}``。
        """
        from .cascade import purge_session

        return purge_session(self.store, thread_id)

    def _purge_checkpoints(self, thread_id: str) -> None:
        """尽力删除该 thread 的 checkpoint 数据, **并级联删掉它的旁路线程**。

        失败只打印, 不抛 —— 删除会话本身已经成功,
        残留 checkpoint 不影响正确性 (thread_id 不会复用)。

        为什么要级联 btw
        ----------------

        ``<id>#btw`` 是以主会话 ID 为前缀的独立 checkpoint 线程。删主会话
        时如果不一起删, 它会变成**孤儿**: 会话列表里看不到, ``/btw`` 也
        访问不到 (接口先校验主会话存在), 但磁盘上一直占着。

        实测: 删掉全部会话后, 库里还留着 8 个 ``#btw`` 线程共 80 个
        checkpoint, 没有任何入口能清理它们。

        用**完整后缀匹配** ``'<id>#btw'`` 而不是 ``'<id>%'``:
        后者在 ``abc`` 和 ``abcd`` 同时存在时会误伤另一个会话。
        ``#`` 不是合法会话 ID 字符, 所以这个后缀是唯一的、不会撞。

        注: 这个方法保留给**只清 checkpoint** 的场景 (比如 ``/btw
        --clear``)。整会话删除走 :meth:`delete_session` → ``cascade``。
        """
        try:
            conn = self.store.conn
            for tid in (thread_id, f"{thread_id}#btw"):
                for table in ("writes", "checkpoints", "checkpoint_blobs"):
                    try:
                        conn.execute(f"DELETE FROM {table} WHERE thread_id = ?", (tid,))
                    except Exception:  # noqa: BLE001 - 表可能不存在 (老版本 schema)
                        continue
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 清理失败不该让删除失败
            print(f"  [api] 清理 checkpoint 失败 (忽略): {exc}")

    def purge_orphan_btw(self) -> int:
        """清理所有找不到主会话的 ``#btw`` 线程。

        Returns:
            清掉的线程数。

        为什么需要它: 级联删除只对**今后**的删除生效。已经删掉的主会话
        留下的孤儿得单独扫一次 —— 否则它们永远留在库里, 而且用户完全
        看不到 (会话列表按 ``anvil_sessions`` 渲染)。

        判定方式是最直白的那个: 扫出所有以 ``#btw`` 结尾的 thread_id,
        逐个问主会话还在不在。
        """
        suffix = "#btw"
        removed = 0
        try:
            conn = self.store.conn
            rows = conn.execute(
                "SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id LIKE ?",
                (f"%{suffix}",),
            ).fetchall()
            for (tid,) in rows:
                if not tid.endswith(suffix):
                    continue
                parent = tid[: -len(suffix)]
                if self.exists(parent):
                    continue
                for table in ("writes", "checkpoints", "checkpoint_blobs"):
                    try:
                        conn.execute(f"DELETE FROM {table} WHERE thread_id = ?", (tid,))
                    except Exception:  # noqa: BLE001
                        continue
                removed += 1
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            print(f"  [api] 清理孤儿 btw 失败 (忽略): {exc}")
        return removed

    # ---------------------------------------------------------------- 内部
    def touch(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        agent_profile: str | None = None,
        message_count: int | None = None,
    ) -> None:
        """更新会话元信息 (发消息后调用)。"""
        self.store.touch(
            thread_id,
            title=title,
            agent_profile=agent_profile,
            message_count=message_count,
        )


__all__ = ["SessionService", "VALID_MODES"]
