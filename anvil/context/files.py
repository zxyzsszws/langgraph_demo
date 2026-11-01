"""项目上下文文件 (AGENTS.md) 的发现与加载。

参考 pi coding agent 的 ``dist/core/resource-loader.js``
里的 ``loadProjectContextFiles`` / ``loadContextFileFromDir``。

pi 的规则:

1. **全局目录** (如 ``~/.anvil/agent``) 先加载
2. **从 cwd 向上逐级查找**, 每个目录取第一个命中的候选文件
3. 候选文件名有优先级: ``AGENTS.override.md`` > ``AGENTS.md`` > ``AGENTS.MD``
   > ``CLAUDE.md`` > ``CLAUDE.MD``
4. **离 cwd 最近的排前面** (pi 用 ``unshift``)
5. 同一路径只加载一次 (``seenPaths`` 去重)

渲染格式对齐 pi 的 ``renderProjectContext``::

    <project_context>
    Project-specific instructions and guidelines:
    <project_instructions path="...">
    ...
    </project_instructions>
    </project_context>

用法::

    from anvil.context import load_context_files

    for f in load_context_files(cwd):
        print(f.path, f.content)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


#: 每个目录里候选文件名的优先级。第一个存在的就用它, 后面的忽略。
CONTEXT_FILENAMES = (
    "AGENTS.override.md",
    "AGENTS.md",
    "AGENTS.MD",
    "CLAUDE.md",
    "CLAUDE.MD",
)

#: 全局目录名 (相对用户 home)。
#:
#: **刻意不用 pi 的 ``~/.pi/agent``** —— 共用的话会互相污染:
#: pi 改了全局 AGENTS.md, anvil 也跟着变, 两边行为就不确定了。
#: 各自一份, 互不影响。
GLOBAL_DIR = Path.home() / ".anvil" / "agent"


@dataclass(frozen=True)
class ContextFile:
    """一个上下文文件。"""

    path: Path
    content: str


def _strip_bom(text: str) -> str:
    """去掉 UTF-8 BOM。"""
    return text.lstrip("\ufeff")


def _load_from_dir(directory: Path) -> ContextFile | None:
    """在一个目录里找第一个命中的候选文件。"""
    for filename in CONTEXT_FILENAMES:
        candidate = directory / filename
        if not candidate.is_file():
            continue
        try:
            content = _strip_bom(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            # 读不了就当没有, 不该因为一个坏文件让整个 prompt 崩掉
            continue
        return ContextFile(path=candidate, content=content)
    return None


def load_context_files(
    cwd: str | Path | None = None,
    global_dir: str | Path | None = GLOBAL_DIR,
) -> list[ContextFile]:
    """发现并加载上下文文件。

    Args:
        cwd: 从这里开始向上查找。
        global_dir: 全局目录 (默认 ``~/.anvil/agent``)。传 ``None`` 跳过。

    Returns:
        全局文件在前, 其后是各级祖先目录的文件, **离 cwd 最近的排前面**。
    """
    resolved_cwd = Path(cwd).resolve() if cwd else Path.cwd().resolve()

    files: list[ContextFile] = []
    seen: set[Path] = set()

    # --- 1. 全局目录 ---
    if global_dir is not None:
        global_context = _load_from_dir(Path(global_dir).resolve())
        if global_context:
            files.append(global_context)
            seen.add(global_context.path.resolve())

    # --- 2. 从 cwd 向上逐级查找 ---
    ancestor_files: list[ContextFile] = []
    current = resolved_cwd
    while True:
        context_file = _load_from_dir(current)
        if context_file and context_file.path.resolve() not in seen:
            # pi 用 unshift, 所以越靠近 cwd 的越靠前
            ancestor_files.insert(0, context_file)
            seen.add(context_file.path.resolve())

        parent = current.parent
        if parent == current:
            break
        current = parent

    files.extend(ancestor_files)
    return files


def render_project_context(files: list[ContextFile]) -> str:
    """渲染成 pi 的 ``<project_context>`` 段。

    对齐 pi 的 ``renderProjectContext``::

        Project-specific instructions and guidelines:
        <project_instructions path="...">
        content
        </project_instructions>

    与 pi 的一处差异: 先把 ``content`` 首尾空白去掉再包。
    文件通常以换行结尾, 直接拼会得到 ``...最后一行\n\n</project_instructions>``
    (多一个空行)。视觉和 token 上都是浪费。
    """
    if not files:
        return ""

    parts = ["Project-specific instructions and guidelines:"]
    for f in files:
        # 路径统一用正斜杠, 跟 pi 一致 (Windows 上是 C:/... 而不是 C:\...)
        path = str(f.path).replace("\\", "/")
        body = f.content.strip()
        parts.append(
            f'<project_instructions path="{path}">\n{body}\n</project_instructions>'
        )

    return "\n\n".join(parts)
