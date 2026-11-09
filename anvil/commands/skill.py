"""``/skill`` 与 ``/skill:<name>`` —— 技能显式触发。

渐进的第三层: 模型通常会用 ``read`` 自己加载匹配的技能, 但它**可能漏**。
``/skill:<name>`` 让用户强制加载, 参数拼在正文后面当附加要求。

行为对齐 pi:

- ``/skill``           列出所有技能
- ``/skill:<name>``    加载该技能正文, 参数作为附加请求
"""

from __future__ import annotations

from ..context.skills import (
    discover_skills,
    find_skill,
    load_skill_body,
    render_skills,
)
from .base import CommandContext, CommandResult, SlashCommand


class SkillCommand(SlashCommand):
    """``/skill`` —— 列出或加载技能。"""

    name = "skill"
    description = "列出可用技能; /skill:<name> 加载指定技能"
    argument_hint = "[<name> [附加要求]]"

    async def execute(self, args: str, ctx: CommandContext) -> CommandResult:
        skills, diags = discover_skills(ctx.cwd)

        # 无参数 → 列表
        if not args.strip():
            if not skills:
                return CommandResult(
                    message="没有可用技能。\n"
                    "放一个 SKILL.md 到:\n"
                    f"  {ctx.cwd}/.anvil/skills/<name>/SKILL.md  (项目级)\n"
                    "  ~/.anvil/skills/<name>/SKILL.md            (用户级)"
                )
            lines = ["可用技能:"]
            for s in skills:
                lines.append(f"  {s.name:20s} {s.description}")
            if diags:
                lines.append("")
                lines.append("诊断:")
                lines.extend(f"  {d}" for d in diags)
            return CommandResult(
                message="\n".join(lines),
                data={"skills": [s.to_dict() for s in skills]},
            )

        # 有参数 → 加载
        parts = args.strip().split(None, 1)
        target = parts[0]
        extra = parts[1] if len(parts) > 1 else ""

        skill = find_skill(skills, target)
        if skill is None:
            names = ", ".join(s.name for s in skills) or "(无)"
            return CommandResult(
                message=f'没有叫 "{target}" 的技能。可用: {names}',
                success=False,
            )

        body = load_skill_body(skill)
        message = f"已加载技能 {skill.name}\n\n{body}"
        if extra:
            message += f"\n\n附加要求: {extra}"

        return CommandResult(
            message=message,
            data={
                "skill": skill.to_dict(),
                "body": body,
                "extra": extra,
                # 给调用方一个「原样塞进对话」的候选文本
                "prompt": _compose_prompt(skill, body, extra),
            },
        )


def _compose_prompt(skill, body: str, extra: str) -> str:
    """拼成可直接发给模型的文本。"""
    text = (
        f"<skill name=\"{skill.name}\">\n"
        f"技能目录: {skill.dir}\n\n"
        f"{body}\n"
        "</skill>"
    )
    if extra:
        text += f"\n\n{extra}"
    return text


class SkillsCommand(SlashCommand):
    """``/skills`` —— ``/skill`` 的别名, 手滑打复数的不少。"""

    name = "skills"
    description = "列出可用技能 (同 /skill)"

    async def execute(self, args: str, ctx: CommandContext) -> CommandResult:
        return await SkillCommand().execute(args, ctx)


__all__ = ["SkillCommand", "SkillsCommand"]
