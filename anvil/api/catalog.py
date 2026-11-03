"""静态清单 —— 工具 / 模式 / 命令 / 模型 / 技能。

这些数据都从 anvil 的真实注册表读, **不在 Web 层硬编码**。
加一个工具或命令时只改 anvil, API 自动跟上。
"""

from __future__ import annotations

from typing import Any

from ..tools import ALL_TOOLS
from .models import CommandResultOut, ModeInfo, ToolInfo


def _is_injected_param(name: str, schema: Any) -> bool:
    """Whether a tool parameter is injected by the framework.

    Injected parameters are filled in by LangGraph, not by the model:
    ``ToolRuntime``-annotated parameters, ``InjectedToolArg``,
    ``InjectedToolCallId``, ``InjectedState``...

    The check is deliberately conservative: anything we cannot positively
    identify as a normal parameter is dropped. The cost of a false positive
    is a missing argument in the tool list; the cost of a false negative is
    the model inventing a value for a parameter it must not set.
    """
    if schema is None:
        return False

    # --- 1. 用模型真正看到的 schema ---
    #
    # ``tool_call_schema`` already excludes injected parameters. If it
    # lists the name, the parameter is a normal one.
    call_schema = getattr(schema, "tool_call_schema", None)
    if call_schema is not None:
        fields = getattr(call_schema, "model_fields", None)
        if fields is not None:
            return name not in fields

    # --- 2. 看标注是不是注入类型 ---
    fields = getattr(schema, "model_fields", {}) or {}
    field = fields.get(name)
    if field is None:
        return False

    annotation = getattr(field, "annotation", None)
    if annotation is None:
        return False

    return _annotation_is_injected(annotation)


def _annotation_is_injected(annotation: Any) -> bool:
    """Whether an annotation is one of the injected-parameter markers."""
    from typing import get_args, get_origin

    # ``Annotated[ToolRuntime[...], InjectedToolArg]``
    if get_origin(annotation) is not None:
        origin = get_origin(annotation)
        if str(origin) in ("<class 'typing.Annotated'>", "typing.Annotated"):
            for arg in get_args(annotation):
                if _annotation_is_injected(arg):
                    return True
            return False

    # 直接标注 (无 Annotated 包装)
    name = getattr(annotation, "__name__", "") or str(annotation)
    base = str(annotation).split("[", 1)[0]
    for marker in (
        "ToolRuntime",
        "InjectedToolArg",
        "InjectedToolCallId",
        "InjectedState",
        "InjectedStore",
        "_DirectlyInjectedToolArg",
    ):
        if marker in name or marker in base:
            return True
    return False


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
            # 优先用 ``tool_call_schema`` —— 它是**模型真正看到的** schema,
            # 注入参数已经被剔除。带 ``ToolRuntime`` 标注的工具, 它的
            # ``args_schema.model_json_schema()`` 会报错, 所以它尤其重要。
            source = getattr(schema, "tool_call_schema", None) or schema
            try:
                js = source.model_json_schema()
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

        # 去掉**注入参数** —— 它们由框架填, 不该让模型提供。
        #
        # 哪些算注入参数: 工具函数里带 ``ToolRuntime`` 标注的参数
        # (LangGraph 的 ``_DirectlyInjectedToolArg``)。``subagent`` 工具
        # 就有一个 ``runtime`` 参数。
        #
        # 为什么这里必须处理: 带 ``ToolRuntime`` 标注的工具,
        # ``args_schema.model_json_schema()`` 会**报错** (pydantic 生成
        # 不了 ``CallableSchema`` 的 JSON Schema), 于是上面那个 except
        # 分支会掉到 pydantic 字段兜底 —— 而兜底会把 ``runtime`` 也
        # 列出来。那等于告诉模型「请提供 runtime 参数」, 它会瞎编一个
        # 传进来, 然后工具拿到的就不是框架注入的那份了。
        #
        # ``tool_call_schema`` 是**模型真正看到的** schema (注入参数已
        # 被剔除), 所以优先用它。
        args = {
            name: spec
            for name, spec in args.items()
            if not _is_injected_param(name, schema)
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


__all__ = [
    "list_commands",
    "list_modes",
    "list_skills",
    "list_subagents",
    "list_tools",
    "run_command",
]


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


def list_subagents(cwd: str | None = None) -> dict:
    """已发现的子代理（级别 1 信息）。

    只返回 name / description / 工具白名单 —— 定义正文是子代理自己的
    身份，不该塞给父 agent 的调用方。
    """
    from ..subagents.registry import discover_subagents

    definitions, diags = discover_subagents(cwd)
    return {
        "subagents": [d.to_dict() for d in definitions],
        "diagnostics": [str(d) for d in diags],
    }
