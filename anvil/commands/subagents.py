"""``/subagents`` —— 列出可用的子代理。

与 ``/skill`` 同款: 无参数列出全部, 有参数显示单个的详情。

**为什么需要这个命令**
======================

子代理清单已经进了 system prompt 的 ``<subagents>`` 段, 所以模型**知道**
有哪些子代理。用户也需要知道 —— 尤其是想看某个子代理能用什么工具、
能派多深的时候。

命令只展示, 不派活 —— 派活是模型的决定 (通过 ``subagent`` 工具)。
"""

from __future__ import annotations

from ..subagents.registry import discover_subagents, find_subagent
from .base import CommandContext, CommandResult, SlashCommand


class SubagentsCommand(SlashCommand):
    """``/subagents`` —— 列出可用的子代理。"""

    name = "subagents"
    description = "列出可用子代理; /subagents <name> 查看详情"
    argument_hint = "[<name>]"

    async def execute(self, args: str, ctx: CommandContext) -> CommandResult:
        definitions, diags = discover_subagents(ctx.cwd)

        target = args.strip()
        if not target:
            if not definitions:
                return CommandResult(
                    message="没有可用子代理。\n"
                    "放一个 Markdown 文件到:\n"
                    f"  {ctx.cwd}/.anvil/subagents/<name>.md  (项目级)\n"
                    "  ~/.anvil/subagents/<name>.md            (用户级)\n"
                    "\n"
                    "文件格式:\n"
                    "  ---\n"
                    "  name: researcher\n"
                    "  description: 一句话说明\n"
                    "  tools: [web_search, fetch_url, read]\n"
                    "  ---\n"
                    "\n"
                    "正文就是子代理的身份说明。"
                )
            lines = ["可用子代理:"]
            for d in definitions:
                lines.append(f"  {d.name:20s} {d.description}")
            if diags:
                lines.append("")
                lines.append("诊断:")
                lines.extend(f"  {d}" for d in diags)
            return CommandResult(
                message="\n".join(lines),
                data={"subagents": [d.to_dict() for d in definitions]},
            )

        definition = find_subagent(definitions, target)
        if definition is None:
            names = ", ".join(d.name for d in definitions) or "(无)"
            return CommandResult(
                message=f'没有叫 "{target}" 的子代理。可用: {names}',
                success=False,
            )

        tools = ", ".join(definition.effective_tools) or "(无)"
        lines = [
            f"子代理 {definition.name}",
            f"  说明:     {definition.description}",
            f"  工具:     {tools}",
            f"  模型:     {definition.model}",
            f"  可派深度: {definition.depth}",
            f"  文件:     {definition.path}",
        ]
        if definition.disallowed_tools:
            lines.append(f"  禁用工具: {', '.join(definition.disallowed_tools)}")
        if definition.skills:
            lines.append(f"  预载技能: {', '.join(definition.skills)}")
        if definition.body:
            lines.append("")
            lines.append("身份说明:")
            lines.append(definition.body)

        return CommandResult(
            message="\n".join(lines),
            data={"subagent": definition.to_dict()},
        )


__all__ = ["SubagentsCommand"]
