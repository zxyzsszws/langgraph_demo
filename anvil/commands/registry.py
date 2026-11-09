"""命令注册表。

对齐 pi 的 ``registerCommand`` 语义:

- 校验 name 非空、handler 存在
- 同名命令后注册的覆盖先注册的 (pi 用 ``Map.set``)
- 查找命令 O(1)

额外做了 pi 没有的事: **错误隔离**。
pi 捕获 handler 抛出的异常并上报, 但不中断会话;
这里同样 —— 命令出错只返回失败结果, 不往上抛。
"""

from __future__ import annotations

from typing import Iterable

from .base import CommandContext, CommandResult, SlashCommand, parse_command


class CommandRegistry:
    """命令注册表。"""

    def __init__(self) -> None:
        self._commands: dict[str, SlashCommand] = {}

    # ---------------------------------------------------------------- 注册
    def register(self, command: SlashCommand, *, overwrite: bool = True) -> SlashCommand:
        """注册一个命令。

        Args:
            command: 命令实例。
            overwrite: 同名时是否覆盖。``False`` 则保留先注册的那个。

        Raises:
            ValueError: 命令名非法。
        """
        name = SlashCommand.validate_name(command.name)
        command.name = name

        if name in self._commands and not overwrite:
            return self._commands[name]

        self._commands[name] = command
        return command

    def register_all(self, commands: Iterable[SlashCommand]) -> None:
        """批量注册。"""
        for command in commands:
            self.register(command)

    def unregister(self, name: str) -> bool:
        """注销一个命令。返回是否真的移除了。"""
        return self._commands.pop(name.lstrip("/"), None) is not None

    # ---------------------------------------------------------------- 查询
    def resolve(self, text: str) -> tuple[SlashCommand, str] | None:
        """把一条输入解析成 ``(命令, 参数)``。

        这是唯一一处「名字怎么解释」的逻辑, ``is_command`` /
        ``execute`` 都走它 —— 免得解析规则分叉。

        命名空间回落::

            /skill:pdf-tools foo
            → 命令 "skill", 参数 "pdf-tools foo"

        冒号后面是**参数**而不是命令名的一部分。因此查不到
        ``skill:pdf-tools`` 时, 退一步查 ``skill`` 并把冒号后的内容
        前置到参数里。

        Args:
            text: 完整输入, 如 ``"/skill:pdf-tools foo"``。

        Returns:
            ``(command, args)``; 不是命令或匹配不到时返回 ``None``。
        """
        parsed = parse_command(text)
        if parsed is None:
            return None

        name, args = parsed
        command = self.get(name)
        if command is not None:
            return command, args

        if ":" in name:
            base, _, rest = name.partition(":")
            command = self.get(base)
            if command is not None:
                return command, f"{rest} {args}".strip() if args else rest

        return None

    def get(self, name: str) -> SlashCommand | None:
        """按名字取命令。"""
        return self._commands.get(name.lstrip("/"))

    def has(self, name: str) -> bool:
        """是否存在该命令。"""
        return name.lstrip("/") in self._commands

    def names(self) -> list[str]:
        """所有命令名 (已排序)。"""
        return sorted(self._commands)

    def all(self) -> list[SlashCommand]:
        """所有命令 (已排序)。"""
        return [self._commands[n] for n in self.names()]

    def visible(self) -> list[SlashCommand]:
        """所有**可见**命令 (排除 hidden), 已排序。"""
        return [c for c in self.all() if not c.hidden]

    def __len__(self) -> int:
        return len(self._commands)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self.has(name)

    # ---------------------------------------------------------------- 执行
    def is_command(self, text: str) -> bool:
        """判断输入是不是一条已注册的命令。

        对齐 pi 的 ``isExtensionCommand``。``/skill:pdf-tools`` 这类
        命名空间写法也算命令 —— 走 :meth:`resolve` 统一判断。
        """
        return self.resolve(text) is not None

    async def execute(
        self, text: str, ctx: CommandContext | None = None
    ) -> CommandResult | None:
        """尝试执行一条命令。

        Args:
            text: 用户输入 (形如 ``/init`` 或 ``/init some/path``)。
            ctx: 执行上下文, 不传则新建一个。

        Returns:
            执行结果; **不是命令**时返回 ``None``
            (调用方据此把输入当成普通消息发给模型)。

        注意: 就算命令抛了异常, 这里也**不往上抛**, 而是返回失败结果。
        这是 pi 的行为 —— 命令出错不该把整个 agent 带崩。
        """
        resolved = self.resolve(text)
        if resolved is None:
            return None
        command, args = resolved
        name = command.name

        context = ctx if ctx is not None else CommandContext()

        try:
            result = await command.execute(args, context)
        except Exception as exc:  # noqa: BLE001 - 命令异常要隔离
            return CommandResult(
                message=f"命令 /{name} 执行失败: {exc}",
                success=False,
                data={"error": str(exc), "command": name},
            )

        if result is None:
            result = CommandResult()

        # 命令的输出也合并进 message, 免得调用方漏掉
        if context.output and not result.message:
            result.message = "\n".join(context.output)

        return result

    def help_text(self) -> str:
        """生成帮助文本。"""
        commands = self.visible()
        if not commands:
            return "(没有可用的命令)"

        width = max(len(c.usage()) for c in commands)
        lines = ["可用命令:"]
        for command in commands:
            lines.append(f"  {command.usage().ljust(width)}  {command.description}")
        return "\n".join(lines)
