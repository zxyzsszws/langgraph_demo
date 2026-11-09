"""斜杠命令的抽象层。

参考 pi coding agent 的 ``dist/core/agent-session.js`` 里的
``_tryExecuteExtensionCommand`` 和 ``dist/core/extensions/loader.js``
里的 ``registerCommand``。

pi 的核心约定:

- 命令元数据是 ``{ name, description, argumentHint? }``
- 注册时校验: name 必须是非空字符串, handler 必须是函数
- 解析: ``/name args`` —— 名字取 ``/`` 之后到**第一个空格**, 其余是 args
- handler 签名: ``handler(args: str, ctx: CommandContext)``
- **异常被捕获并上报, 不中断会话** (命令出错不该把整个 agent 带崩)
- 以 ``/`` 开头的输入**先**尝试匹配命令, 匹配不到才发给模型

本模块把这些约定落成 Python 的抽象类。
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


#: 命令名合法性: 字母开头, 只含字母/数字/连字符/下划线/冒号
#: (冒号留给 ``/skill:xxx`` 这类带命名空间的命令)
COMMAND_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_:-]*$")


@dataclass
class CommandResult:
    """命令执行结果。

    命令**不直接打印** —— 结果回传给调用方 (CLI / 测试), 由调用方决定怎么呈现。
    """

    message: str = ""
    """给用户看的一段文本。"""

    messages: list[Any] = field(default_factory=list)
    """要注入对话的消息 (可选)。

    多数命令只需要 ``message``; 但像 ``/init`` 生成的说明,
    可能希望同时给模型看一眼。
    """

    success: bool = True
    """命令是否正常完成。失败时 ``message`` 里说明原因。"""

    data: dict[str, Any] = field(default_factory=dict)
    """结构化结果, 供程序化消费 (比如测试断言)。"""

    def __bool__(self) -> bool:
        return self.success


class CommandContext:
    """命令执行上下文。

    pi 的对应物是 ``extensionRunner.createCommandContext()``, 里面挂着
    session 控制方法 (newSession / fork / reload 等) 和信息读取方法。

    这里给一个更轻的版本: 文件系统操作 + 输出 + 会话控制。
    全部有默认实现, 子类按需覆盖。
    """

    def __init__(
        self,
        cwd: str | Path | None = None,
        model: Any = None,
        thread_id: str = "",
        compactor: Any = None,
    ) -> None:
        self.cwd = Path(cwd).resolve() if cwd else Path.cwd().resolve()
        self.model = model
        """可选的模型。``/init`` 用它生成指南内容。"""

        self.thread_id = thread_id
        """当前会话 ID。``/compact`` 需要它才知道压哪个会话。"""

        self.compactor = compactor
        """压缩服务 (``CompactionService``)。``None`` 表示当前环境不支持压缩。

        做成可选而不是必传: ``/init`` 这类命令在纯文件环境下也能跑,
        而 CLI 里可能根本没有会话概念。
        """

        self._output: list[str] = []

    # ---------------------------------------------------------------- 输出
    def emit(self, text: str) -> None:
        """记录一段输出。"""
        self._output.append(text)

    @property
    def output(self) -> list[str]:
        """已记录的所有输出。"""
        return list(self._output)

    # ---------------------------------------------------------------- 文件
    def read_file(self, path: str | Path) -> str:
        """读文件, 返回文本。"""
        target = self._resolve(path)
        return target.read_text(encoding="utf-8")

    def write_file(self, path: str | Path, content: str) -> Path:
        """写文件 (自动建父目录), 返回绝对路径。"""
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def exists(self, path: str | Path) -> bool:
        """路径是否存在。"""
        return self._resolve(path).exists()

    def list_dir(self, path: str | Path = ".") -> list[Path]:
        """列目录内容, 已排序。不存在返回空列表。"""
        target = self._resolve(path)
        if not target.is_dir():
            return []
        return sorted(target.iterdir())

    def _resolve(self, path: str | Path) -> Path:
        """相对路径按 cwd 解析。"""
        p = Path(path)
        return p if p.is_absolute() else (self.cwd / p)

    # ---------------------------------------------------------------- 会话
    def new_session(self) -> None:
        """开新会话。默认无操作 (CLI 层可覆盖)。"""

    def reload(self) -> None:
        """重新加载资源。默认无操作 (CLI 层可覆盖)。"""


class SlashCommand(ABC):
    """斜杠命令的抽象基类。

    子类必须提供 ``name`` / ``description`` / ``execute``。

    Example::

        class HelloCommand(SlashCommand):
            name = "hello"
            description = "打个招呼"

            async def execute(self, args: str, ctx: CommandContext) -> CommandResult:
                return CommandResult(message=f"你好{args}")
    """

    #: 命令名 (不含斜杠), 如 ``"init"``
    name: str = ""

    #: 一句话说明, 用于帮助列表
    description: str = ""

    #: 参数提示, 如 ``"<path>"``。没有参数则留空。
    argument_hint: str = ""

    #: 是否需要在帮助里隐藏
    hidden: bool = False

    @abstractmethod
    async def execute(self, args: str, ctx: CommandContext) -> CommandResult:
        """执行命令。

        Args:
            args: ``/name`` 之后、第一个空格之后的全部内容。
                没有参数时是空字符串。
            ctx: 执行上下文。
        """

    # ---------------------------------------------------------------- 工具
    @classmethod
    def validate_name(cls, name: str) -> str:
        """校验并规范化命令名。

        Raises:
            ValueError: 名字为空或含非法字符。
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("命令名不能为空。")
        normalized = name.strip().lstrip("/")
        if not COMMAND_NAME_RE.match(normalized):
            raise ValueError(
                f"命令名非法: {name!r}。"
                "只允许字母开头, 后跟字母/数字/下划线/连字符/冒号。"
            )
        return normalized

    def usage(self) -> str:
        """用法提示, 如 ``/init [path]``。"""
        hint = f" {self.argument_hint}" if self.argument_hint else ""
        return f"/{self.name}{hint}"

    def to_dict(self) -> dict[str, Any]:
        """转成可序列化字典 (给帮助列表用)。"""
        return {
            "name": self.name,
            "description": self.description,
            "argumentHint": self.argument_hint,
            "usage": self.usage(),
        }

    def __repr__(self) -> str:
        return f"<{type(self).__name__} /{self.name}>"


def parse_command(text: str) -> tuple[str, str] | None:
    """解析 ``/name args``。

    对齐 pi 的解析逻辑::

        const spaceIndex = text.indexOf(" ");
        const commandName = spaceIndex === -1 ? text.slice(1) : text.slice(1, spaceIndex);
        const args = spaceIndex === -1 ? "" : text.slice(spaceIndex + 1);

    Args:
        text: 用户输入。

    Returns:
        ``(name, args)``; 不是命令 (不以 ``/`` 开头) 时返回 ``None``。
    """
    if not text.startswith("/"):
        return None

    body = text[1:]
    if not body:
        return None

    space_index = body.find(" ")
    if space_index == -1:
        return body, ""

    return body[:space_index], body[space_index + 1 :]
