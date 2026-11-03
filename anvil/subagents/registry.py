"""子代理的发现与查找。

搜索位置与 :mod:`anvil.context.skills` 同构::

    <cwd>/.anvil/subagents/<name>.md      项目级（优先级高）
    ~/.anvil/subagents/<name>.md           用户级

项目级在前 —— 同名时项目内的覆盖全局的。

**排序是硬要求**
================

返回的列表**按 name 排序**。这不只是美观:

- 定义列表会进父 agent 的**可见清单** (父要知道有哪些子代理可派)
- 那份清单进 system prompt -> 顺序变了等于内容变了 -> 缓存前缀失效

这与 skills 的要求完全一致 (见 :mod:`anvil.context.skills`)。

**为什么子代理清单进 system prompt 而不是像 btw 那样走消息**
==========================================================

因为父 agent 需要**持续知道**有哪些子代理可选。btw 的「你没有工具」
是一次性前提, 而子代理清单是**能力清单** —— 父每一轮都要能参考它。

但这份清单的**内容是恒定的** (排序 + 只放 name/description),
所以它进 system prompt 不会破坏缓存 —— 前提是:

1. 集合不变时字节不变 (排序保证)
2. 没有子代理时**不出现**这一段 (与 skills 的 ``<skills>`` 段同理)

第 2 条很重要: 没装子代理的用户, prompt 必须与引入本功能前**逐字节相同**。
"""

from __future__ import annotations

import os
from pathlib import Path

from .definition import (
    SUBAGENTS_DIRNAME,
    SubagentDefinition,
    SubagentDiagnostic,
    parse_definition,
)


def subagents_dirs(cwd: str | Path | None = None, home: Path | None = None) -> list[Path]:
    """子代理搜索路径, **项目级在前**（优先级更高）。

    与 :func:`anvil.context.skills.skills_dirs` 同一套逻辑 ——
    两处都读 ``ANVIL_HOME`` 覆盖。
    """
    dirs: list[Path] = []
    if cwd:
        dirs.append(Path(cwd).resolve() / ".anvil" / SUBAGENTS_DIRNAME)
    if home is not None:
        base = home
    else:
        override = os.environ.get("ANVIL_HOME")
        base = (
            Path(override).expanduser().resolve()
            if override
            else Path.home() / ".anvil"
        )
    dirs.append(base / SUBAGENTS_DIRNAME)
    return dirs


def _load_one(path: Path) -> tuple[SubagentDefinition | None, list[SubagentDiagnostic]]:
    """读并解析一个定义文件。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, [
            SubagentDiagnostic("warning", f"读取失败: {exc}", str(path))
        ]
    return parse_definition(text, path)


def _discover_in(root: Path) -> list[Path]:
    """列出某个目录下的所有 ``<name>.md``。"""
    if not root.is_dir():
        return []
    out: list[Path] = []
    for entry in sorted(root.glob("*.md")):
        if entry.is_file():
            out.append(entry)
    return out


def discover_subagents(
    cwd: str | Path | None = None,
    home: Path | None = None,
) -> tuple[list[SubagentDefinition], list[SubagentDiagnostic]]:
    """扫描所有子代理目录。

    Args:
        cwd: 工作目录 (决定项目级路径)。
        home: anvil home。默认读 ``ANVIL_HOME`` 或 ``~/.anvil``。

    Returns:
        ``(definitions, diagnostics)``。``definitions`` **按 name 排序** ——
        这是 prompt cache 的要求, 不是美观问题。
    """
    found: dict[str, SubagentDefinition] = {}
    diags: list[SubagentDiagnostic] = []
    seen_paths: set[Path] = set()

    for root in subagents_dirs(cwd, home):
        for md in _discover_in(root):
            real = md.resolve()
            if real in seen_paths:
                continue
            seen_paths.add(real)

            definition, d = _load_one(real)
            diags.extend(d)
            if definition is None:
                continue

            existing = found.get(definition.name)
            if existing is not None:
                # 项目级先扫, 所以已存在的是优先级更高的那个
                diags.append(
                    SubagentDiagnostic(
                        "collision",
                        f'子代理名 "{definition.name}" 冲突, 保留 {existing.path}',
                        str(definition.path),
                    )
                )
                continue
            found[definition.name] = definition

    ordered = [found[n] for n in sorted(found)]
    return ordered, diags


def find_subagent(
    definitions: list[SubagentDefinition], name: str
) -> SubagentDefinition | None:
    """按名字找一个子代理定义。"""
    target = (name or "").strip()
    if not target:
        return None
    for d in definitions:
        if d.name == target:
            return d
    return None


def render_subagents(definitions: list[SubagentDefinition]) -> str:
    """渲染 ``<subagents>`` 段。

    只放 name / description —— 与 skills 的渐进加载同款:
    父 agent 看到「有哪些子代理、各管什么」, 需要细节时再问。

    没有子代理时返回空串 —— 调用方据此**不产生这一段**。
    """
    if not definitions:
        return ""

    lines = []
    for d in definitions:
        lines.append(f"- {d.name}: {d.description}")
    return "\n".join(lines)


__all__ = [
    "discover_subagents",
    "find_subagent",
    "render_subagents",
    "subagents_dirs",
]
