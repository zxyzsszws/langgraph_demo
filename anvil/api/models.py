"""数据模型 —— 纯 dataclass, 无框架依赖。

全部提供 ``to_dict()``, Web 层直接 ``json.dumps``。
字段命名与 ``anvil/desktop/docs/api.md`` 严格一致, 改这里必须同步文档。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from ..store import SessionInfo


# ---------------------------------------------------------------- 会话
@dataclass(slots=True)
class SessionOut:
    """会话的对外表示。"""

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

    #: 绑定的 workspace。空串 = 未绑定, 用进程 cwd。
    workspace_id: str = ""

    #: 进上下文的消息下标区间 ``[context_start, context_end)``。
    #: ``context_end = -1`` 表示到结尾。为将来的 /compact 预留。
    context_start: int = 0
    context_end: int = -1

    def context_range(self, total: int) -> tuple[int, int]:
        """Resolve the context window against the real message count.

        Mirrors :meth:`anvil.store.SessionInfo.context_range` so the API layer
        does not have to reach into storage objects.
        """
        start = max(0, min(self.context_start, total))
        end = total if self.context_end < 0 else min(self.context_end, total)
        return start, max(start, end)

    @classmethod
    def from_info(cls, info: SessionInfo) -> SessionOut:
        """从存储层对象转换。"""
        return cls(
            thread_id=info.thread_id,
            title=info.title,
            cwd=info.cwd,
            model=info.model,
            agent_profile=info.agent_profile,
            created_at=info.created_at,
            updated_at=info.updated_at,
            message_count=info.message_count,
            prompt_hash=info.prompt_hash,
            archived=bool(info.archived),
            metadata=dict(info.metadata or {}),
            workspace_id=info.workspace_id,
            context_start=info.context_start,
            context_end=info.context_end,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class WorkspaceOut:
    """A workspace: a named directory sessions can be bound to."""

    workspace_id: str
    name: str = ""
    path: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    #: How many sessions are currently bound here. Lets the UI warn before
    #: deleting a workspace that is in use.
    session_count: int = 0

    @classmethod
    def from_info(cls, info: Any, session_count: int = 0) -> WorkspaceOut:
        return cls(
            workspace_id=info.workspace_id,
            name=info.display_name,
            path=info.path,
            created_at=info.created_at,
            updated_at=info.updated_at,
            session_count=session_count,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class StatsOut:
    """会话库统计。"""

    sessions: int = 0
    messages: int = 0
    archived: int = 0
    db_bytes: int = 0
    db_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ContextOut:
    """What the model is actually being sent.

    Backs the "context" button in the web UI. Deliberately separates the
    cheap always-on numbers from the expensive text dumps: ``system_prompt``
    and ``messages`` are only populated when ``debug=True``, because the
    prompt alone is several KB.

    Attributes:
        thread_id: Session the snapshot belongs to.
        mode: Agent mode (build / plan) used for the prompt.
        model: Model name (never part of the prompt itself).
        system_tokens: Estimated tokens of the system prompt.
        tools_tokens: Estimated tokens of the tool schemas.
        messages_tokens: Estimated tokens of the conversation messages.
        total_tokens: Sum of the three estimates above.
        system_chars: Exact character count of the system prompt.
        message_count: Number of messages in the conversation.
        system_prompt: Full system prompt text (debug only).
        system_sections: Section name -> character count (debug only).
        tools: Tool names in declaration order (debug only).
        messages: Most recent messages, oldest first (debug only).
    """

    thread_id: str = ""
    mode: str = "build"
    model: str = ""
    system_tokens: int = 0
    tools_tokens: int = 0
    messages_tokens: int = 0
    total_tokens: int = 0
    system_chars: int = 0
    message_count: int = 0
    system_prompt: str = ""
    system_sections: dict[str, int] = field(default_factory=dict)
    tools: list[str] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- 消息
class MessageRole(StrEnum):
    """消息角色。"""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class MessageType(StrEnum):
    """消息细分类 —— 一个 assistant 消息可能只是文本, 也可能带工具调用。"""

    TEXT = "text"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"


@dataclass(slots=True)
class ToolCallOut:
    """一次工具调用。"""

    name: str
    args: dict[str, Any] = field(default_factory=dict)
    call_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ToolResultOut:
    """一次工具结果。"""

    call_id: str = ""
    name: str = ""
    content: str = ""
    ok: bool = True
    duration_ms: int = 0
    rejected: bool = False
    """被护栏拦下 —— 是模型执行的一部分, 不是错误。"""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MessageOut:
    """一条消息的对外表示。"""

    id: str
    role: MessageRole
    type: MessageType = MessageType.TEXT
    content: str = ""
    created_at: float = 0.0
    tool: ToolCallOut | None = None
    result: ToolResultOut | None = None

    #: 模型的思考过程（"thinking"）。
    #:
    #: 只给前端看 —— **不会**进入下一轮 context。它存在 checkpoint 的
    #: ``additional_kwargs`` 里，而 ``ChatOpenAI`` 转 wire format 时只映射
    #: 已知字段，未知键被丢掉。这条由 ``test_anvil_reasoning`` 盯着。
    #:
    #: 空串表示这次回答没有 thinking（没开 ``reasoning_effort``，或模型
    #: 不支持）。
    reasoning: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "role": str(self.role),
            "type": str(self.type),
            "content": self.content,
            "created_at": self.created_at,
        }
        if self.reasoning:
            d["reasoning"] = self.reasoning
        if self.tool is not None:
            d["tool"] = self.tool.to_dict()
        if self.result is not None:
            d["result"] = self.result.to_dict()
        return d


# ---------------------------------------------------------------- 清单
@dataclass(slots=True)
class ToolInfo:
    """一个工具的元信息。"""

    name: str
    description: str
    args: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ModeInfo:
    """一个 agent 模式。"""

    name: str
    description: str = ""
    allowed_tools: list[str] = field(default_factory=list)
    writable_dirs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CommandResultOut:
    """斜杠命令的执行结果。"""

    handled: bool = False
    name: str = ""
    output: str = ""
    error: str | None = None
    exit_code: int = 0

    #: 要**原样当成一条 user 消息**发出去的文本。
    #:
    #: 只有部分命令会给: ``/skill:<name>`` 用它把技能正文和用户的附加
    #: 要求拼成一整段。前端拿到就调 ``send(prompt)``。
    #:
    #: 踩过的坑: ``SkillCommand`` 一直在 ``data['prompt']`` 里拼好了这段
    #: 文本, 而这个数据模型没这个字段, 于是 ``catalog.run_command()`` 把
    #: 它丢掉了 —— 前端 `if (r.handled && r.prompt)` 永远为假。
    #: 表现是 ``/skill:pdf-tools xxx`` 完全没有反应: 技能加载了、提示也
    #: 显示了, 但**没有发给模型**。
    prompt: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- 事件
class EventType(StrEnum):
    """SSE 事件名。与 ``api.md`` 5.3 节一一对应。"""

    START = "start"
    MESSAGE = "message"
    TOKEN = "token"
    THINKING = "thinking"
    """模型的思考过程增量。

    与 ``TOKEN`` 分开是因为前端要**分开放**：思考过程默认折叠, 正文默认
    展开。混在同一个事件里前端只能靠猜。

    它也不进 context —— 见 :class:`MessageOut` 的 ``reasoning`` 说明。
    """
    TOOL_START = "tool_start"
    TOOL_END = "tool_end"
    MODE = "mode"
    ERROR = "error"
    DONE = "done"
    ABORTED = "aborted"
    PING = "ping"


@dataclass(slots=True)
class Event:
    """一个事件流元素。

    Attributes:
        type: 事件名 (同时也是 SSE 的 ``event:`` 字段)。
        data: 事件负载, 会被 ``json.dumps``。
    """

    type: EventType
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"type": str(self.type), "data": self.data}

    # --- 便捷构造 ---
    @classmethod
    def start(cls, thread_id: str, mode: str, message_count: int) -> Event:
        return cls(
            EventType.START,
            {"thread_id": thread_id, "mode": mode, "message_count": message_count},
        )

    @classmethod
    def token(cls, message_id: str, delta: str) -> Event:
        return cls(EventType.TOKEN, {"id": message_id, "delta": delta})

    @classmethod
    def thinking(cls, message_id: str, delta: str) -> Event:
        return cls(EventType.THINKING, {"id": message_id, "delta": delta})

    @classmethod
    def message(cls, msg: MessageOut) -> Event:
        return cls(EventType.MESSAGE, msg.to_dict())

    @classmethod
    def tool_start(cls, call_id: str, name: str, args: dict) -> Event:
        return cls(
            EventType.TOOL_START,
            {"call_id": call_id, "name": name, "args": args},
        )

    @classmethod
    def tool_end(cls, result: ToolResultOut) -> Event:
        return cls(EventType.TOOL_END, result.to_dict())

    @classmethod
    def done(cls, thread_id: str, message_count: int, usage: dict) -> Event:
        return cls(
            EventType.DONE,
            {
                "thread_id": thread_id,
                "message_count": message_count,
                "usage": usage,
            },
        )

    @classmethod
    def error(cls, kind: str, message: str) -> Event:
        return cls(EventType.ERROR, {"kind": kind, "message": message})

    @classmethod
    def ping(cls) -> Event:
        return cls(EventType.PING, {})


__all__ = [
    "CommandResultOut",
    "Event",
    "EventType",
    "MessageOut",
    "MessageRole",
    "MessageType",
    "ModeInfo",
    "SessionOut",
    "StatsOut",
    "ToolCallOut",
    "ToolInfo",
    "ToolResultOut",
]
