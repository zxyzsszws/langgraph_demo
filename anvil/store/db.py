"""会话持久化 —— 消息、会话元数据。

存储位置: ``~/.anvil/sessions.db`` (单个 SQLite 文件)

两套表, 职责分离
================

.. code-block:: text

    LangGraph checkpointer 表   消息状态、断点、时间旅行 (由 LangGraph 管)
              +
    anvil_sessions 表          可查询的元数据索引 (由本模块管)

两者用 ``thread_id`` 关联。**checkpointer 是真相**, ``anvil_sessions``
是派生索引 —— 丢了可以从 checkpointer 重建。

.. warning::

   **Windows 上必须开 WAL 模式。**

   实测 (4 线程 × 20 次写入, 默认配置)::

       OperationalError: database is locked   ← 2/4 线程失败

   开 WAL 后::

       错误数: 0

   见 ``anvil/docs/sessions.md`` 第 9 节。

用法::

    from anvil.store import SessionStore

    with SessionStore.open() as store:
        tid = store.new_thread_id()
        saver = store.checkpointer()
        # ... 传给 agent.create(checkpointer=saver)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator


#: anvil 的 home 目录。环境变量 ``ANVIL_HOME`` 可覆盖 (测试用)。
def anvil_home() -> Path:
    """返回 anvil 的状态目录 (默认 ``~/.anvil``)。"""
    override = os.environ.get("ANVIL_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".anvil"


def default_db_path() -> Path:
    """会话库路径 (默认 ``~/.anvil/sessions.db``)。"""
    return anvil_home() / "sessions.db"


#: SQLite 忙等超时 (毫秒)。
BUSY_TIMEOUT_MS = 5000

#: 单个会话最多保留多少条消息 (None = 不限)。
MAX_MESSAGES_PER_THREAD = 2000


@dataclass
class SessionInfo:
    """一条会话的元数据。

    只有索引信息, 不含消息本体 (消息在 checkpointer 里)。
    """

    thread_id: str
    title: str = ""
    cwd: str = ""
    model: str = ""
    agent_profile: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    message_count: int = 0
    prompt_hash: str = ""
    archived: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    #: Workspace this session belongs to. Empty means "no workspace" -- the
    #: session then runs against the process cwd, which is the pre-workspace
    #: behaviour.
    workspace_id: str = ""

    #: Half-open range ``[start, end)`` of *checkpointer* message indices that
    #: are loaded into the model context. ``end = -1`` means "to the end".
    #:
    #: Deliberately indices into the raw ``channel_values["messages"]`` array,
    #: **not** the UI message numbers: the UI skips ``<system-reminder>`` rows,
    #: so its numbering shifts whenever one is filtered out and a stored
    #: boundary would silently point at the wrong message.
    #:
    #: Reserved for a future ``/compact``; nothing enforces it yet.
    context_start: int = 0
    context_end: int = -1

    def context_range(self, total: int) -> tuple[int, int]:
        """Resolve the context window against the real message count.

        Clamps into ``[0, total]`` so a stale range after messages were
        deleted can never produce a negative slice.
        """
        start = max(0, min(self.context_start, total))
        end = total if self.context_end < 0 else min(self.context_end, total)
        return start, max(start, end)

    def age_seconds(self) -> float:
        """距最后一次更新过了多久。"""
        return max(0.0, time.time() - self.updated_at)


#: 会话表的列清单 —— ``get`` / ``list`` 共用。
#:
#: 抽出来是因为加列时漏改一处会得到「列表里有、详情里没有」的错位,
#: 而且 ``_row_to_info`` 按位置解包, 列顺序必须完全一致。
_SESSION_COLUMNS = (
    "thread_id, title, cwd, model, agent_profile, created_at, updated_at,"
    " message_count, prompt_hash, archived, metadata,"
    " workspace_id, context_start, context_end"
)


def _row_to_info(row: tuple) -> SessionInfo:
    """把一行 ``_SESSION_COLUMNS`` 结果转成 :class:`SessionInfo`。

    按位置解包, 顺序必须与 ``_SESSION_COLUMNS`` 一一对应。
    """
    return SessionInfo(
        thread_id=row[0], title=row[1], cwd=row[2], model=row[3],
        agent_profile=row[4], created_at=row[5], updated_at=row[6],
        message_count=row[7], prompt_hash=row[8], archived=bool(row[9]),
        metadata=json.loads(row[10] or "{}"),
        workspace_id=row[11] or "",
        context_start=row[12] or 0,
        context_end=row[13] if row[13] is not None else -1,
    )


def _row_to_workspace(row: tuple) -> WorkspaceInfo:
    """把一行 workspace 记录转成 :class:`WorkspaceInfo`。"""
    return WorkspaceInfo(
        workspace_id=row[0], name=row[1], path=row[2],
        created_at=row[3], updated_at=row[4],
    )


@dataclass(slots=True)
class WorkspaceInfo:
    """A named directory sessions can be bound to.

    Why a separate table instead of a plain path string on the session: a
    path is easy to typo, can be moved, and carries no label. A workspace
    row gives the UI something to show, gives sessions a shared identity,
    and lets ``path`` be validated once at creation time.
    """

    workspace_id: str
    name: str = ""
    path: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0

    @property
    def display_name(self) -> str:
        """Name if set, otherwise the directory name -- never empty."""
        return self.name or Path(self.path).name or self.path


def new_thread_id() -> str:
    """生成一个可读且唯一的会话 ID。

    格式: ``20261028-a3f9`` (日期 + 4 位短随机)。

    为什么不用纯 UUID: 会话 ID 要能在命令行里``--resume``,
    32 位十六进制不好念也不好敲; 纯时间戳又可能撞。
    """
    return f"{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:4]}"


def new_workspace_id() -> str:
    """生成 workspace id。

    用纯 uuid 前缀而不是日期格式 —— workspace 是长期存在的实体,
    不像会话那样需要按天排序, 也不需要被人念出来。
    """
    return "ws-" + uuid.uuid4().hex[:8]


def _iso(ts: float) -> str:
    """时间戳转可读字符串。"""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


class SessionStore:
    """会话存储。

    必须用 :meth:`open` 或 ``with`` 语句, 保证连接正确关闭
    (WAL 模式下还有 ``-wal`` / ``-shm`` 需要落盘)。

    不做单例 —— 谁打开谁关闭, 避免全局状态。
    """

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else default_db_path()
        self._conn: sqlite3.Connection | None = None
        self._saver = None
        self._async_saver = None
        # sqlite3 在 ``check_same_thread=False`` 下**不是**线程安全的,
        # 同一个连接被多线程并发写会破坏事务状态。自备一把锁。
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- 生命周期
    @classmethod
    def open(cls, db_path: Path | None = None) -> "SessionStore":
        """打开 (必要时创建) 会话库。"""
        store = cls(db_path)
        store._connect()
        return store

    def _connect(self) -> None:
        """建连接、开 WAL、建表。"""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(
            str(self.db_path),
            timeout=BUSY_TIMEOUT_MS / 1000,
            # 允许跨线程 —— 调用方可能在 worker 线程里记会话
            check_same_thread=False,
        )

        # WAL: 允许读写并发。Windows 上不开会频繁 "database is locked"。
        conn.execute("PRAGMA journal_mode=WAL")
        # 每次连接都要设, 默认值不够
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        # NORMAL 在 WAL 下已足够安全 (崩溃最多丢最后一个事务)
        conn.execute("PRAGMA synchronous=NORMAL")

        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS anvil_sessions (
                thread_id      TEXT PRIMARY KEY,
                title          TEXT NOT NULL DEFAULT '',
                cwd            TEXT NOT NULL DEFAULT '',
                model          TEXT NOT NULL DEFAULT '',
                agent_profile  TEXT NOT NULL DEFAULT '',
                created_at     REAL NOT NULL DEFAULT 0,
                updated_at     REAL NOT NULL DEFAULT 0,
                message_count  INTEGER NOT NULL DEFAULT 0,
                prompt_hash    TEXT NOT NULL DEFAULT '',
                archived       INTEGER NOT NULL DEFAULT 0,
                metadata       TEXT NOT NULL DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_sessions_updated
                ON anvil_sessions(updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_sessions_archived
                ON anvil_sessions(archived, updated_at DESC);

            CREATE TABLE IF NOT EXISTS anvil_workspaces (
                workspace_id   TEXT PRIMARY KEY,
                name           TEXT NOT NULL DEFAULT '',
                path           TEXT NOT NULL,
                created_at     REAL NOT NULL DEFAULT 0,
                updated_at     REAL NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS anvil_subagent_runs (
                run_id      TEXT PRIMARY KEY,
                agent       TEXT NOT NULL DEFAULT '',
                parent_id   TEXT NOT NULL DEFAULT '',
                thread_id   TEXT NOT NULL DEFAULT '',
                status      TEXT NOT NULL DEFAULT '',
                created_at  REAL NOT NULL DEFAULT 0,
                updated_at  REAL NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_subagent_runs_parent
                ON anvil_subagent_runs(parent_id);
            CREATE INDEX IF NOT EXISTS idx_subagent_runs_created
                ON anvil_subagent_runs(created_at DESC);
            """
        )
        self._migrate(conn)
        conn.commit()
        self._conn = conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """把老库补齐到当前 schema。

        为什么必须做: ``CREATE TABLE IF NOT EXISTS`` 对**已存在**的表是空操作,
        所以给 ``anvil_sessions`` 加列后, 老的 sessions.db 不会自动多出这些列,
        之后任何 ``SELECT workspace_id`` 都会抛 ``no such column``。

        每列单独判断 —— SQLite 没有 ``ADD COLUMN IF NOT EXISTS``。
        """
        have = {
            row[1]
            for row in conn.execute("PRAGMA table_info(anvil_sessions)").fetchall()
        }

        #: 列名 -> 列定义。只增不改, 保证老数据可读。
        wanted = {
            # 绑定的 workspace。空串 = 没有 workspace, 用进程 cwd。
            "workspace_id": "TEXT NOT NULL DEFAULT ''",
            # 进上下文的 checkpointer 消息下标区间, 左闭右开 [start, end)。
            # -1 表示"从开头" / "到结尾"。为将来的 compact 预留, 目前不生效。
            "context_start": "INTEGER NOT NULL DEFAULT 0",
            "context_end": "INTEGER NOT NULL DEFAULT -1",
        }

        for column, ddl in wanted.items():
            if column not in have:
                conn.execute(f"ALTER TABLE anvil_sessions ADD COLUMN {column} {ddl}")

    def close(self) -> None:
        """关闭连接。

        同步与异步 saver 都关。异步连接的 ``close()`` 是协程,
        这里不能 await —— 没跑完的事件循环没关系: SQLite 在进程
        退出时会回收文件描述符。但**长了会卡住解释器退出**,
        所以要显式调度。
        """
        if self._async_saver is not None:
            try:
                import asyncio

                coro = self._async_saver.conn.close()
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    # 没有运行中的循环 —— 自己跑一下
                    asyncio.run(coro)
                else:
                    # 在循环里: 无法同步等待, 只能排成任务
                    loop.create_task(coro)
            except Exception:  # noqa: BLE001 - 关闭失败不该抛
                pass
            finally:
                self._async_saver = None

        if self._saver is not None:
            try:
                self._saver.conn.close()
            except Exception:  # noqa: BLE001 - 关闭失败不该抛
                pass
            finally:
                self._saver = None
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def __enter__(self) -> "SessionStore":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ---------------------------------------------------------------- checkpointer
    def checkpointer(self):
        """返回 LangGraph 的 ``SqliteSaver``, 绑定到同一个库文件。

        懒加载 —— 没装 ``langgraph-checkpoint-sqlite`` 时只有调用这个
        方法才报错, 不影响其他功能。

        .. note::

           **不要用** ``SqliteSaver.from_conn_string(...).__enter__()``。
           它是个 ``@contextmanager``, 事后拿不到 generator 引用,
           会被 GC 回收并把连接关掉, 之后所有操作报
           ``Cannot operate on a closed database``。

           直接自己建连接交给 ``SqliteSaver(conn)`` 更明确。
        """
        if self._saver is not None:
            return self._saver

        from langgraph.checkpoint.sqlite import SqliteSaver

        conn = sqlite3.connect(
            str(self.db_path),
            timeout=BUSY_TIMEOUT_MS / 1000,
            # LangGraph 可能在别的线程调 saver
            check_same_thread=False,
        )
        # 每条连接都要设 busy_timeout, 否则并发写会失败
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode=WAL")

        saver = SqliteSaver(conn)
        # 建 checkpointer 自己的表
        saver.setup()
        self._saver = saver
        return saver

    async def async_checkpointer(self):
        """返回 LangGraph 的 ``AsyncSqliteSaver``, 绑定到同一个库文件。

        为什么需要异步版
        ================

        ``SqliteSaver`` **不支持** ``astream_events`` / ``ainvoke`` —— 它会抛
        ``NotImplementedError: The SqliteSaver does not support async methods``。

        Web 层必须用异步接口 (SSE 要逐个 token 推, 阻塞式拿不到流)。
        所以这里额外提供一个异步 saver, 读写**同一个** db 文件。

        两个 saver 并存是安全的: SQLite 的 WAL 模式允许跨连接并发读,
        而且它们不会同时写同一个 thread (API 层用 per-thread 锁串行化)。

        懒加载 + 缓存 —— 一个进程里只建一次。

        .. note::

           与 :meth:`checkpointer` 同理, **不要**用
           ``AsyncSqliteSaver.from_conn_string(...).__aenter__()``——
           那也是 async contextmanager, 拿不到引用会被 GC 回收。
        """
        if self._async_saver is not None:
            return self._async_saver

        import aiosqlite
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        conn = await aiosqlite.connect(
            str(self.db_path),
            timeout=BUSY_TIMEOUT_MS / 1000,
        )
        await conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        await conn.execute("PRAGMA journal_mode=WAL")

        saver = AsyncSqliteSaver(conn)
        await saver.setup()
        self._async_saver = saver
        return saver

    # ---------------------------------------------------------------- 会话 CRUD
    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("SessionStore 未打开; 用 SessionStore.open() 或 with")
        return self._conn

    def _write(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        """带锁执行一条写语句并提交。"""
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def _read(self, sql: str, params: tuple | list = ()) -> list:
        """带锁执行一条读语句。"""
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def exists(self, thread_id: str) -> bool:
        """会话是否存在。"""
        rows = self._read(
            "SELECT 1 FROM anvil_sessions WHERE thread_id = ?", (thread_id,)
        )
        return bool(rows)

    def ensure(self, thread_id: str, **fields: Any) -> SessionInfo:
        """确保会话记录存在 (不存在就建一条空记录)。"""
        if not self.exists(thread_id):
            self.create(thread_id, **fields)
        return self.get(thread_id)  # type: ignore[return-value]

    def create(
        self,
        thread_id: str | None = None,
        *,
        title: str = "",
        cwd: str = "",
        model: str = "",
        agent_profile: str = "",
        prompt_hash: str = "",
        metadata: dict[str, Any] | None = None,
        workspace_id: str = "",
    ) -> SessionInfo:
        """新建会话记录。

        Args:
            workspace_id: 所属 workspace。

        Note:
            **不校验** ``workspace_id`` —— 这是业务约束, 由
            :class:`anvil.api.sessions.SessionService` 强制执行。
            存储层保持通用: 它同时服务于历史数据迁移、测试夹具和 CLI,
            在底层硬性拒绝只会把这些调用方一起挡住, 而不增加任何安全性。
        """
        tid = thread_id or new_thread_id()
        now = time.time()
        info = SessionInfo(
            thread_id=tid,
            title=title,
            cwd=cwd,
            model=model,
            agent_profile=agent_profile,
            created_at=now,
            updated_at=now,
            prompt_hash=prompt_hash,
            metadata=metadata or {},
            workspace_id=workspace_id,
        )
        self._write(
            """
            INSERT OR IGNORE INTO anvil_sessions
                (thread_id, title, cwd, model, agent_profile,
                 created_at, updated_at, message_count, prompt_hash, archived, metadata,
                 workspace_id, context_start, context_end)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                info.thread_id, info.title, info.cwd, info.model,
                info.agent_profile, info.created_at, info.updated_at,
                info.message_count, info.prompt_hash, 0,
                json.dumps(info.metadata, ensure_ascii=False),
                info.workspace_id, info.context_start, info.context_end,
            ),
        )
        return info

    def get(self, thread_id: str) -> SessionInfo | None:
        """读一条会话元数据。"""
        rows = self._read(
            f"SELECT {_SESSION_COLUMNS} FROM anvil_sessions WHERE thread_id = ?",
            (thread_id,),
        )
        return _row_to_info(rows[0]) if rows else None

    def touch(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        agent_profile: str | None = None,
        message_count: int | None = None,
    ) -> None:
        """更新会话的活跃时间 (及可选字段)。"""
        sets = ["updated_at = ?"]
        params: list[Any] = [time.time()]
        if title is not None:
            sets.append("title = ?")
            params.append(title)
        if agent_profile is not None:
            sets.append("agent_profile = ?")
            params.append(agent_profile)
        if message_count is not None:
            sets.append("message_count = ?")
            params.append(message_count)
        params.append(thread_id)
        self._write(
            f"UPDATE anvil_sessions SET {', '.join(sets)} WHERE thread_id = ?",
            params,
        )

    def rename(self, thread_id: str, title: str) -> bool:
        """改标题。"""
        cur = self._write(
            "UPDATE anvil_sessions SET title = ?, updated_at = ? WHERE thread_id = ?",
            (title, time.time(), thread_id),
        )
        return cur.rowcount > 0

    def set_archived(self, thread_id: str, archived: bool = True) -> bool:
        """归档 / 取消归档。"""
        cur = self._write(
            "UPDATE anvil_sessions SET archived = ? WHERE thread_id = ?",
            (1 if archived else 0, thread_id),
        )
        return cur.rowcount > 0

    def set_model(self, thread_id: str, model: str) -> bool:
        """改会话绑定层模型。

        模型是按会话存的, 不是全局设置 —— 用户可能想在不丢掉上下文的前提下
        换个模型重试（比如 flash 答偏了换一个强的）。
        """
        cur = self._write(
            "UPDATE anvil_sessions SET model = ?, updated_at = ? WHERE thread_id = ?",
            (model, time.time(), thread_id),
        )
        return cur.rowcount > 0

    def delete(self, thread_id: str) -> bool:
        """删除会话元数据 (消息由调用方另外清 checkpointer)。"""
        cur = self._write(
            "DELETE FROM anvil_sessions WHERE thread_id = ?", (thread_id,)
        )
        return cur.rowcount > 0

    def list(
        self,
        *,
        limit: int = 20,
        include_archived: bool = False,
    ) -> list[SessionInfo]:
        """列出会话, 最近活跃的在前。"""
        sql = f"SELECT {_SESSION_COLUMNS} FROM anvil_sessions"
        params: list[Any] = []
        if not include_archived:
            sql += " WHERE archived = 0"
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)

        return [_row_to_info(r) for r in self._read(sql, params)]

    # ---------------------------------------------------------------- workspace
    def create_workspace(
        self, path: str, name: str = "", workspace_id: str | None = None
    ) -> WorkspaceInfo:
        """建一个 workspace。

        ``path`` 必须已存在且是目录 —— 允许记录一个不存在的路径只会把
        问题推后到第一次工具调用, 那时报错信息离原因已经很远了。
        """
        resolved = Path(path).expanduser().resolve()
        if not resolved.exists():
            raise ValueError(f"Workspace path does not exist: {resolved}")
        if not resolved.is_dir():
            raise ValueError(f"Workspace path is not a directory: {resolved}")

        now = time.time()
        info = WorkspaceInfo(
            workspace_id=workspace_id or new_workspace_id(),
            name=name or resolved.name,
            path=str(resolved),
            created_at=now,
            updated_at=now,
        )
        self._write(
            "INSERT INTO anvil_workspaces"
            " (workspace_id, name, path, created_at, updated_at)"
            " VALUES (?,?,?,?,?)",
            (info.workspace_id, info.name, info.path, info.created_at, info.updated_at),
        )
        return info

    def get_workspace(self, workspace_id: str) -> WorkspaceInfo | None:
        rows = self._read(
            "SELECT workspace_id, name, path, created_at, updated_at"
            " FROM anvil_workspaces WHERE workspace_id = ?",
            (workspace_id,),
        )
        return _row_to_workspace(rows[0]) if rows else None

    def list_workspaces(self) -> list[WorkspaceInfo]:
        """所有 workspace, 最近更新的在前。"""
        rows = self._read(
            "SELECT workspace_id, name, path, created_at, updated_at"
            " FROM anvil_workspaces ORDER BY updated_at DESC"
        )
        return [_row_to_workspace(r) for r in rows]

    def delete_workspace(self, workspace_id: str) -> bool:
        """删一个 workspace。

        绑在它上面的会话**不删**, 但会被解除绑定、回退到进程 cwd ——
        连带删除会话的破坏面太大, 用户点删除时想的是"去掉这个目录",
        不是"删掉我的对话"。

        ⚠️ 这里**不**级联删会话。会话由 :meth:`anvil.api.service.ApiService
        .delete_workspace` 在**服务层**级联 (它还要 evict agent 实例、
        清 checkpoint)。存储层只管元数据 —— 它不知道 checkpoint 的存在。
        """
        self._write(
            "UPDATE anvil_sessions SET workspace_id = '' WHERE workspace_id = ?",
            (workspace_id,),
        )
        cur = self._write(
            "DELETE FROM anvil_workspaces WHERE workspace_id = ?", (workspace_id,)
        )
        return cur.rowcount > 0

    # ---------------------------------------------------------------- 子代理
    def record_subagent_run(
        self,
        run_id: str,
        agent: str,
        parent_id: str,
        thread_id: str,
        status: str = "",
    ) -> None:
        """记一次子代理运行。

        为什么要这张表
        =============

        子代理的对话存在 **checkpointer 的独立线程**里
        (``<父id>#sub-<run_id>``), 不在 ``anvil_sessions`` 里。没有这张
        索引表, 就没人能回答两个问题:

        - 「这个会话派过哪些子代理?」(展示用)
        - 「删这个会话, 要连带删哪些 checkpoint 线程?」(级联删除用)

        后者是**硬需求**: checkpoint 线程的 ID 是**推导**出来的
        (``<父id>#sub-*``), 不查表就只能靠前缀匹配 —— 而前缀匹配会误伤
        (``abc`` 和 ``abcd`` 同时存在时, ``abc#sub-`` 会命中 ``abcd#sub-``?
        不会, 因为分隔符不同 —— 但 ``abc#sub-`` 与 ``abc#subagent`` 就说不清了)。

        记在这里, 级联删除就能**精确**按 run_id 拼出线程 ID。
        """
        now = time.time()
        self._write(
            "INSERT OR REPLACE INTO anvil_subagent_runs"
            " (run_id, agent, parent_id, thread_id, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (run_id, agent, parent_id, thread_id, status, now, now),
        )

    def subagent_runs_for(self, parent_id: str) -> list[dict]:
        """某个父会话派过的所有子代理运行。"""
        rows = self._read(
            "SELECT run_id, agent, parent_id, thread_id, status, created_at,"
            " updated_at FROM anvil_subagent_runs"
            " WHERE parent_id = ? ORDER BY created_at DESC",
            (parent_id,),
        )
        return [
            {
                "run_id": r[0],
                "agent": r[1],
                "parent_id": r[2],
                "thread_id": r[3],
                "status": r[4],
                "created_at": r[5],
                "updated_at": r[6],
            }
            for r in rows
        ]

    def delete_subagent_runs(self, parent_id: str) -> list[str]:
        """删掉某个父会话的子代理运行记录, 返回被删的 thread_id 列表。

        返回 thread_id 是为了让调用方能**连带清 checkpoint** ——
        光删索引表, 对话还在库里, 那是假删除。
        """
        rows = self._read(
            "SELECT thread_id FROM anvil_subagent_runs WHERE parent_id = ?",
            (parent_id,),
        )
        threads = [r[0] for r in rows if r and r[0]]
        self._write(
            "DELETE FROM anvil_subagent_runs WHERE parent_id = ?", (parent_id,)
        )
        return threads

    # ---------------------------------------------------------------- 线程清理
    def delete_threads(self, thread_ids: list[str]) -> int:
        """删掉若干 checkpoint 线程的全部数据。

        删三张表: ``writes`` / ``checkpoints`` / ``checkpoint_blobs``。
        少删一张就是**假删除** —— 前端刷新后对话又回来了。

        Args:
            thread_ids: 线程 ID 列表。空列表直接返回。

        Returns:
            实际删掉的线程数。
        """
        if not thread_ids:
            return 0
        removed = 0
        for tid in thread_ids:
            if not tid:
                continue
            hit = False
            for table in ("writes", "checkpoints", "checkpoint_blobs"):
                try:
                    cur = self._write(
                        f"DELETE FROM {table} WHERE thread_id = ?", (tid,)
                    )
                except Exception:  # noqa: BLE001 - 表可能不存在 (老版本 schema)
                    continue
                if cur.rowcount > 0:
                    hit = True
            if hit:
                removed += 1
        return removed

    def thread_ids_with_prefix(self, prefix: str) -> list[str]:
        """所有以 ``prefix`` 开头的 checkpoint 线程 ID。

        用于**兜底**清理: 索引表可能缺行 (老版本没记), 但 checkpoint
        还在。
        """
        rows = self._read(
            "SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id LIKE ?",
            (f"{prefix}%",),
        )
        return [r[0] for r in rows if r and r[0]]

    def rename_workspace(self, workspace_id: str, name: str) -> bool:
        """改 workspace 名称 (路径不变)。"""
        cur = self._write(
            "UPDATE anvil_workspaces SET name = ?, updated_at = ?"
            " WHERE workspace_id = ?",
            (name, time.time(), workspace_id),
        )
        return cur.rowcount > 0

    # 会话**不能**换 workspace。
    #
    # 曾经有过 set_session_workspace(), 已被移除。原因: 绑定决定工具根目录,
    # 而历史消息里工具调用记的是相对路径 —— 换根目录后旧消息的路径会指向
    # 别的地方, 模型接着往下推理就会读到完全无关的文件。这不是"支持一个
    # 功能", 是制造一个静默的数据错位。要换目录请新建会话。

    def set_context_range(self, thread_id: str, start: int, end: int) -> bool:
        """设置进上下文的消息下标区间 ``[start, end)``。

        ``end = -1`` 表示到结尾。存的是 checkpointer 原生数组下标,
        不是 UI 显示序号 —— 见 :attr:`SessionInfo.context_start`。
        """
        if start < 0:
            raise ValueError("context_start must be >= 0")
        if end != -1 and end < start:
            raise ValueError("context_end must be -1 or >= context_start")
        cur = self._write(
            "UPDATE anvil_sessions SET context_start = ?, context_end = ?,"
            " updated_at = ? WHERE thread_id = ?",
            (start, end, time.time(), thread_id),
        )
        return cur.rowcount > 0

    # ---------------------------------------------------------------- 压缩
    #
    # 摘要存在 metadata 里而不是新开一列。理由: 它是一块可变、结构可能演进
    # 的附属数据, 而 metadata 已经是 JSON 列 —— 加列要写迁移, 而且以后想
    # 多存几个字段 (比如摘要生成时的模型名) 又要再加一列。

    #: metadata 里存摘要的键。
    COMPACTION_KEY = "compaction"

    def set_compaction(
        self,
        thread_id: str,
        summary: str,
        keep_from: int,
        *,
        model: str = "",
        extra: dict | None = None,
    ) -> bool:
        """记录一次压缩的结果。

        同时把 ``context_start`` 推到 ``keep_from`` —— 两件事必须一起做,
        分开做就会出现"摘要存了但历史没切"或反过来, 而两种半成品状态都会
        让下一次加载历史时行为难以预料。

        Args:
            thread_id: 会话 ID。
            summary: Markdown 摘要。
            keep_from: 保留尾部的起点下标 (checkpointer 原始数组下标)。
            model: 生成摘要用的模型, 便于事后核对。
            extra: 附加信息 (token 数、档位等)。

        Returns:
            是否真的更新了行。
        """
        info = self.get(thread_id)
        if info is None:
            return False

        meta = dict(info.metadata or {})
        meta[self.COMPACTION_KEY] = {
            "summary": summary,
            "keep_from": keep_from,
            "model": model,
            "created_at": time.time(),
            **(extra or {}),
        }

        cur = self._write(
            "UPDATE anvil_sessions SET metadata = ?, context_start = ?,"
            " context_end = -1, updated_at = ? WHERE thread_id = ?",
            (
                json.dumps(meta, ensure_ascii=False),
                max(0, int(keep_from)),
                time.time(),
                thread_id,
            ),
        )
        return cur.rowcount > 0

    def get_compaction(self, thread_id: str) -> dict | None:
        """读回压缩记录。没有则返回 ``None``。"""
        info = self.get(thread_id)
        if info is None:
            return None
        data = (info.metadata or {}).get(self.COMPACTION_KEY)
        return data if isinstance(data, dict) else None

    def clear_compaction(self, thread_id: str) -> bool:
        """撤销压缩: 清掉摘要并把区间复位。

        这是压缩必须可逆的地方。用户看到压缩后的摘要不对 (漏了关键约束,
        或者把某个猜测写成了决定), 唯一的补救是回到原始历史 —— 如果
        压缩不可撤销, 那这个功能就带着一个不可恢复的破坏力。
        """
        info = self.get(thread_id)
        if info is None:
            return False

        meta = dict(info.metadata or {})
        meta.pop(self.COMPACTION_KEY, None)

        cur = self._write(
            "UPDATE anvil_sessions SET metadata = ?, context_start = 0,"
            " context_end = -1, updated_at = ? WHERE thread_id = ?",
            (json.dumps(meta, ensure_ascii=False), time.time(), thread_id),
        )
        return cur.rowcount > 0

    def sessions_in_workspace(self, workspace_id: str) -> list[SessionInfo]:
        """某个 workspace 下的会话。"""
        return [
            _row_to_info(r)
            for r in self._read(
                f"SELECT {_SESSION_COLUMNS} FROM anvil_sessions"
                " WHERE workspace_id = ? ORDER BY updated_at DESC",
                (workspace_id,),
            )
        ]

    def render_list(self, limit: int = 20, include_archived: bool = False) -> str:
        """把会话列表渲染成给人看的文本。"""
        sessions = self.list(limit=limit, include_archived=include_archived)
        if not sessions:
            return "（还没有会话）"

        lines = [f"{'ID':<16} {'消息':>4}  {'更新':<16} 标题", "-" * 68]
        for s in sessions:
            title = s.title or "(未命名)"
            if len(title) > 34:
                title = title[:33] + "…"
            mark = " [归档]" if s.archived else ""
            lines.append(
                f"{s.thread_id:<16} {s.message_count:>4}  "
                f"{_iso(s.updated_at):<16} {title}{mark}"
            )
        return "\n".join(lines)

    # ---------------------------------------------------------------- 消息
    def message_count(self, thread_id: str) -> int:
        """从 checkpointer 数出真实消息数。

        用 checkpointer 的 state 而不是查表 —— 它的表结构是 LangGraph
        内部 KV, 不适合直接查。
        """
        try:
            saver = self.checkpointer()
            snapshot = saver.get_tuple({"configurable": {"thread_id": thread_id}})
        except Exception:  # noqa: BLE001 - 数不出来不算错
            return 0
        if snapshot is None:
            return 0
        values = (getattr(snapshot, "checkpoint", None) or {}).get(
            "channel_values", {}
        )
        return len(values.get("messages", []) or [])

    def prune(
        self,
        *,
        older_than_days: float | None = None,
        keep_last: int | None = None,
        dry_run: bool = False,
    ) -> list[str]:
        """清理旧会话。

        Args:
            older_than_days: 只清理超过这么多天没动过的。
            keep_last: 只保留最近 N 个会话, 其余清理。
            dry_run: 只报告会删什么, 不真删。

        Returns:
            被清理 (或将被清理) 的 thread_id 列表。
        """
        targets: list[str] = []

        if older_than_days is not None:
            cutoff = time.time() - older_than_days * 86400
            rows = self._read(
                "SELECT thread_id FROM anvil_sessions WHERE updated_at < ?",
                (cutoff,),
            )
            targets.extend(r[0] for r in rows)

        if keep_last is not None:
            rows = self._read(
                "SELECT thread_id FROM anvil_sessions"
                " ORDER BY updated_at DESC LIMIT -1 OFFSET ?",
                (keep_last,),
            )
            for r in rows:
                if r[0] not in targets:
                    targets.append(r[0])

        if dry_run or not targets:
            return targets

        for tid in targets:
            self.delete(tid)
            self._delete_checkpoints(tid)
        return targets

    def _delete_checkpoints(self, thread_id: str) -> None:
        """删掉某个会话在 checkpointer 里的状态。"""
        try:
            saver = self.checkpointer()
            saver.delete_thread(thread_id)
        except Exception:  # noqa: BLE001 - 元数据已删就算成功
            pass

    # ---------------------------------------------------------------- 统计
    def stats(self) -> dict[str, Any]:
        """库的整体情况 (给 ``/sessions --stats`` 用)。"""
        total = self._read(
            "SELECT COUNT(*), COALESCE(SUM(message_count),0) FROM anvil_sessions"
        )[0]
        size = self.db_path.stat().st_size if self.db_path.exists() else 0
        wal = self.db_path.with_suffix(self.db_path.suffix + "-wal")
        wal_size = wal.stat().st_size if wal.exists() else 0
        return {
            "sessions": total[0],
            "messages": total[1],
            "db_bytes": size,
            "wal_bytes": wal_size,
            "path": str(self.db_path),
        }

    def render_stats(self) -> str:
        """渲染统计信息。"""
        s = self.stats()
        return (
            f"会话库: {s['path']}\n"
            f"  会话数: {s['sessions']}\n"
            f"  消息数: {s['messages']}\n"
            f"  库大小: {s['db_bytes'] / 1024:.1f} KB"
            + (f"  (+ WAL {s['wal_bytes'] / 1024:.1f} KB)" if s["wal_bytes"] else "")
        )


__all__ = [
    "BUSY_TIMEOUT_MS",
    "MAX_MESSAGES_PER_THREAD",
    "SessionInfo",
    "SessionStore",
    "anvil_home",
    "default_db_path",
    "new_thread_id",
]
