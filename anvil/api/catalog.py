"""静态清单 —— 工具 / 模式 / 命令 / 模型 / 技能。

这些数据都从 anvil 的真实注册表读, **不在 Web 层硬编码**。
加一个工具或命令时只改 anvil, API 自动跟上。
"""

from __future__ import annotations

from typing import Any

from ..tools import ALL_TOOLS
from .models import CommandResultOut, ModeInfo, ToolInfo


def list_tools() -> list[ToolInfo]:
    """所有工具的元信息 (含参数 schema)。

    Returns:
        按 ``anvil.tools.ALL_TOOLS`` 的顺序。
    """
    out: list[ToolInfo] = []
    for tool in ALL_TOOLS:
        args: dict[str, dict[str, Any]] = {}
        schema = getattr(tool, "args_schema", None)
        required: set[str] = set()

        if schema is not None:
            try:
                js = schema.model_json_schema()
                required = set(js.get("required") or [])
                for name, prop in (js.get("properties") or {}).items():
                    args[name] = {
                        "type": prop.get("type", "string"),
                        "required": name in required,
                    }
                    desc = prop.get("description")
                    if desc:
                        args[name]["description"] = desc
            except Exception:  # noqa: BLE001 - schema 生成失败不该让接口挂掉
                pass

        if not args:
            # 退回到 pydantic 直接读字段
            fields = getattr(schema, "model_fields", {}) if schema else {}
            for name, f in fields.items():
                ann = getattr(f, "annotation", str)
                args[name] = {
                    "type": getattr(ann, "__name__", str(ann)),
                    "required": f.is_required(),
                }

        out.append(
            ToolInfo(
                name=tool.name,
                description=(tool.description or "").strip().split("\n")[0],
                args=args,
            )
        )
    return out


def list_modes(runner) -> list[ModeInfo]:
    """所有模式。

    Args:
        runner: :class:`AgentRunner` —— 从它拿 agent 实例的 profile。
    """
    return [ModeInfo(**m) for m in runner.describe_modes()]


def list_commands() -> list[dict[str, str]]:
    """注册的斜杠命令。

    读 ``anvil.commands.registry`` 的默认注册表。
    """
    from ..commands import default_registry

    items = []
    for cmd in default_registry().all():
        if getattr(cmd, "hidden", False):
            continue
        items.append(
            {
                "name": f"/{cmd.name}",
                "description": cmd.description,
                "argument_hint": getattr(cmd, "argument_hint", "") or "",
            }
        )
    return items


async def run_command(line: str, context) -> CommandResultOut:
    """执行一条斜杠命令。

    Args:
        line: 完整的命令行, 如 ``"/init --dry-run"``。
        context: :class:`anvil.commands.base.CommandContext`。

    Returns:
        ``handled=False`` 表示不是命令, 调用方应当作普通消息处理。

    命令异常被隔离 —— 与 ``CommandRegistry.execute`` 的约定一致。
    """
    from ..commands import default_registry

    registry = default_registry()
    if not registry.is_command(line):
        return CommandResultOut(handled=False)

    result = await registry.execute(line, context)
    if result is None:
        return CommandResultOut(handled=False)

    resolved = registry.resolve(line)
    return CommandResultOut(
        handled=True,
        name=resolved[0].name if resolved else line.strip().split(" ", 1)[0].lstrip("/"),
        output=result.message,
        error=None if result.success else (result.message or "命令失败"),
        exit_code=0 if result.success else 1,
        # 命令可以交回一段“原样发给模型”的文本。
        #
        # 目前只有 ``/skill:<name>`` 会填它: 技能正文 + 用户附加要求拼成
        # 一条 user 消息。不传出去的话技能就只是“显示了一下”, 模型根本
        # 没看到 —— 那 /skill:xxx 和 /skill 就没区别了。
        prompt=str(result.data.get("prompt") or ""),
    )


__all__ = ["list_commands", "list_modes", "list_tools", "run_command"]


def list_models(settings=None) -> list[dict]:
    """可选模型列表。

    来源是用户的 ``~/.anvil/settings.json``。没配 ``models`` 段时
    退回「当前这一个」—— 让 UI 的下拉框至少有东西可选。
    """
    from ..config import Settings

    s = settings or Settings()
    return s.available_models()


def list_skills(cwd: str | None = None) -> dict:
    """已发现的技能（级别 1 信息）。

    只返回 name / description / location —— 正文要模型自己读，
    这也是前端不该缓存正文的原因。
    """
    from ..context.skills import discover_skills

    skills, diags = discover_skills(cwd)
    return {
        "skills": [s.to_dict() for s in skills],
        "diagnostics": [str(d) for d in diags],
    }
