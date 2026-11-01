"""技能（skills）—— 渐进式加载的专门能力包。

一个技能是**一个目录**，里面有 ``SKILL.md``::

    pdf-tools/
    ├── SKILL.md          说明 + frontmatter (name / description)
    ├── scripts/
    │   └── extract.sh
    └── references/
        └── formats.md

三级渐进加载
------------
沿用 Agent Skills 规范 / pi 的做法::

    级别 1  name + description + location   →  始终在 system prompt 里
    级别 2  SKILL.md 正文                    →  模型判断匹配时用 read 读
    级别 3  scripts/ references/ 等          →  正文里再按需读

**为什么必须渐进**: 一个技能正文动辄几千 token, 装十个就把上下文
吃光了。而模型只需要「知道它存在、什么时候该用」—— 这部分用
description 就够了。级别 1 的成本约 40 tokens/技能。

搜索位置
--------
::

    <cwd>/.anvil/skills/<name>/SKILL.md     项目级 (优先级高)
    ~/.anvil/skills/<name>/SKILL.md         用户级

项目级在前 —— 同一个名字, 项目内的覆盖全局的。

prompt cache 约束
-----------------
这个模块产出的 ``<skills>`` 段直接进 system prompt, 所以:

1. **必须按 name 排序**。文件系统返回顺序不保证稳定, 直接遍历会让
   prompt 字节随机变化, 每次启动都失效缓存。
   (pi 没排序 —— 那是它的隐患, 这里不能照抄。)
2. **技能集合变化 = prompt 变化**。加/删一个技能会失效整个前缀。
   这是渐进的代价, 可以接受: 技能集合本来就不该频繁变。
3. **无技能时不出现** ``<skills>`` 段。保证「没装技能」的用户
   prompt 与引入本模块前逐字节相同。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

#: 技能清单文件名。
SKILL_FILENAME = "SKILL.md"

#: 技能目录名 (相对 ``.anvil`` / anvil home)。
SKILLS_DIRNAME = "skills"

#: 规范上限。
MAX_NAME_LENGTH = 64
MAX_DESCRIPTION_LENGTH = 1024

#: 合法技能名: 小写字母、数字、连字符, 首尾不能是连字符, 不能连续。
_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: ``---\n...\n---\n`` 形式的 frontmatter。
_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)


# ---------------------------------------------------------------- 数据结构
@dataclass(frozen=True)
class Skill:
    """一个已发现的技能 (级别 1 信息)。"""

    name: str
    description: str
    path: Path
    """``SKILL.md`` 的绝对路径。"""

    #: 额外 frontmatter 字段 (license / compatibility / metadata 等)。
    extra: dict = field(default_factory=dict)

    @property
    def dir(self) -> Path:
        """技能目录 —— 正文里相对路径以此为基准。"""
        return self.path.parent

    @property
    def disable_model_invocation(self) -> bool:
        """True 表示只能通过 ``/skill:<name>`` 显式触发, 不进 prompt 列表。"""
        return bool(self.extra.get("disable-model-invocation"))

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "path": str(self.path),
            "dir": str(self.dir),
            "disable_model_invocation": self.disable_model_invocation,
        }


@dataclass
class SkillDiagnostic:
    """发现过程中的问题。不阻止启动 —— 和 pi 一致, 只告警。"""

    level: str  # "warning" | "collision"
    message: str
    path: str = ""

    def __str__(self) -> str:
        return f"[{self.level}] {self.message}" + (f" ({self.path})" if self.path else "")


# ---------------------------------------------------------------- frontmatter
def parse_frontmatter(text: str) -> tuple[dict, str]:
    """拆出 YAML frontmatter 和正文。

    没有 frontmatter 时返回 ``({}, 原文)``。

    只依赖 PyYAML —— 手写解析会在 ``description: |`` 这类多行写法上翻车。
    """
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    raw = match.group(1)
    body = text[match.end() :]
    try:
        import yaml

        data = yaml.safe_load(raw)
    except Exception:  # noqa: BLE001 - frontmatter 坏了当没有
        return {}, text
    return (data if isinstance(data, dict) else {}), body


# ---------------------------------------------------------------- 发现
def skills_dirs(cwd: str | Path | None = None, home: Path | None = None) -> list[Path]:
    """技能搜索路径, **项目级在前**（优先级更高）。"""
    dirs: list[Path] = []
    if cwd:
        dirs.append(Path(cwd).resolve() / ".anvil" / SKILLS_DIRNAME)
    if home is not None:
        base = home
    else:
        override = os.environ.get("ANVIL_HOME")
        base = Path(override).expanduser().resolve() if override else Path.home() / ".anvil"
    dirs.append(base / SKILLS_DIRNAME)
    return dirs


def _validate(name: str, description: str) -> list[str]:
    """按规范校验。返回错误信息列表。"""
    errors = []
    if len(name) > MAX_NAME_LENGTH:
        errors.append(f"name 超过 {MAX_NAME_LENGTH} 字符 ({len(name)})")
    if not _NAME_RE.match(name):
        errors.append("name 只能含小写字母/数字/连字符, 且首尾不能是连字符")
    if not description:
        errors.append("description 为空 (必需)")
    elif len(description) > MAX_DESCRIPTION_LENGTH:
        errors.append(f"description 超过 {MAX_DESCRIPTION_LENGTH} 字符 ({len(description)})")
    return errors


def _load_one(path: Path) -> tuple[Skill | None, list[SkillDiagnostic]]:
    """从一个 ``SKILL.md`` 读出技能。"""
    diags: list[SkillDiagnostic] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return None, [SkillDiagnostic("warning", f"读取失败: {exc}", str(path))]

    meta, _body = parse_frontmatter(text)

    name = meta.get("name")
    description = meta.get("description")
    # 没写 name 时用目录名 —— 目录名才是「用户心里的名字」
    if not isinstance(name, str) or not name.strip():
        name = path.parent.name
    name = name.strip()

    if not isinstance(description, str):
        description = ""
    description = " ".join(description.split())  # 压平换行, 免得撑爆一行

    errors = _validate(name, description)
    if errors:
        for e in errors:
            diags.append(SkillDiagnostic("warning", e, str(path)))
        return None, diags

    extra = {k: v for k, v in meta.items() if k not in ("name", "description")}
    return Skill(name=name, description=description, path=path.resolve(), extra=extra), diags


def _discover_in(root: Path) -> list[Path]:
    """在目录下找 ``SKILL.md``。

    规则 (与 pi 一致):

    - 目录里有 ``SKILL.md`` → 当作技能, **不再往里递归**
    - 否则递归子目录

    Returns:
        排序后的 ``SKILL.md`` 路径。**排序是必须的**, 见模块文档。
    """
    if not root.is_dir():
        return []

    found: list[Path] = []

    def walk(d: Path, depth: int = 0) -> None:
        if depth > 6:  # 防止符号链接成环
            return
        # 当前目录本身是技能?
        candidate = d / SKILL_FILENAME
        if candidate.is_file():
            found.append(candidate)
            return  # 不再往里找
        try:
            children = sorted(d.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for child in children:
            if child.is_dir() and not child.name.startswith("."):
                walk(child, depth + 1)

    walk(root)
    return found


def discover_skills(
    cwd: str | Path | None = None,
    home: Path | None = None,
) -> tuple[list[Skill], list[SkillDiagnostic]]:
    """扫描所有技能目录。

    Returns:
        ``(skills, diagnostics)``。``skills`` **按 name 排序** ——
        这是 prompt cache 的要求, 不是美观问题。
    """
    skills: dict[str, Skill] = {}
    diags: list[SkillDiagnostic] = []
    seen_paths: set[Path] = set()

    for root in skills_dirs(cwd, home):
        for skill_md in _discover_in(root):
            real = skill_md.resolve()
            if real in seen_paths:
                continue
            seen_paths.add(real)

            skill, d = _load_one(real)
            diags.extend(d)
            if skill is None:
                continue

            existing = skills.get(skill.name)
            if existing is not None:
                # 项目级先扫, 所以已存在的是优先级更高的那个
                diags.append(
                    SkillDiagnostic(
                        "collision",
                        f'技能名 "{skill.name}" 冲突, 保留 {existing.path}',
                        str(skill.path),
                    )
                )
                continue
            skills[skill.name] = skill

    # 按 name 排序 —— **恒定**的 prompt 字节
    ordered = [skills[n] for n in sorted(skills)]
    return ordered, diags


# ---------------------------------------------------------------- 渲染
def _xml_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_skills(skills: list[Skill], read_tool: str = "read") -> str:
    """把技能列表渲染成 ``<skills>`` 段的内容。

    只含 name / description / location —— 正文留给模型自己读。

    Args:
        skills: 已排序的技能列表。
        read_tool: 用来读正文的工具名, 写进提示语。

    Returns:
        段内容; 没有可展示的技能时返回空串 (整段不出现)。
    """
    visible = [s for s in skills if not s.disable_model_invocation]
    if not visible:
        return ""

    lines = [
        "The following skills provide specialized instructions for specific tasks.",
        f"Use {read_tool} to load a skill's file when the task matches its description.",
        "When a skill file references a relative path, resolve it against the skill",
        "directory (parent of SKILL.md) and use that absolute path in tool commands.",
        "",
        "<available_skills>",
    ]
    for skill in visible:
        lines.append("  <skill>")
        lines.append(f"    <name>{_xml_escape(skill.name)}</name>")
        lines.append(f"    <description>{_xml_escape(skill.description)}</description>")
        lines.append(f"    <location>{_xml_escape(str(skill.path))}</location>")
        lines.append("  </skill>")
    lines.append("</available_skills>")
    return "\n".join(lines)


def load_skill_body(skill: Skill) -> str:
    """读技能正文 (级别 2)。供 ``/skill:<name>`` 这类显式触发用。"""
    text = skill.path.read_text(encoding="utf-8", errors="replace")
    _meta, body = parse_frontmatter(text)
    return body.strip() or text.strip()


def find_skill(skills: list[Skill], name: str) -> Skill | None:
    """按名字查技能。"""
    for s in skills:
        if s.name == name:
            return s
    return None


__all__ = [
    "MAX_DESCRIPTION_LENGTH",
    "MAX_NAME_LENGTH",
    "SKILL_FILENAME",
    "SKILLS_DIRNAME",
    "Skill",
    "SkillDiagnostic",
    "discover_skills",
    "find_skill",
    "load_skill_body",
    "parse_frontmatter",
    "render_skills",
    "skills_dirs",
]
