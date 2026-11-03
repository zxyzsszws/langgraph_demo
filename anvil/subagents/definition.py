"""子代理定义 —— 从 Markdown 文件描述一个「可以派出去的 agent」。

一个子代理定义是一个 Markdown 文件::

    <cwd>/.anvil/subagents/researcher.md      项目级（优先级高）
    ~/.anvil/subagents/researcher.md           用户级

格式::

    ---
    name: researcher
    description: Read-only research over the web and the repo
    model: inherit
    tools: [web_search, fetch_url, read]
    disallowedTools: [bash]
    skills: [web-research]
    depth: 1
    ---

    You are a research subagent.

    Work rules:
    - ...

**为什么用 Markdown 文件**
========================

和 :mod:`anvil.context.skills` 是同一个格式家族 —— frontmatter 放元数据,
正文放给模型看的说明。这样:

- 写起来像写文档, 不像写配置
- 正文**直接就是**发给模型的身份说明, 不用再抄一遍
- 复用 skills 的 frontmatter 解析 (:func:`~anvil.context.skills.parse_frontmatter`),
  不引入第二套 YAML 解析

**与 skills 的区别**
===================

============  ==========================  =========================
              skills                       subagents
============  ==========================  =========================
粒度          一个「能力包」                一个「agent」
发现          目录 + ``SKILL.md``           单个 ``<name>.md``
正文          渐进加载 (模型自己 read)      **直接进子代理的第一条消息**
正文去向      模型用 ``read`` 读            注入子代理的 messages
============  ==========================  =========================

skills 的正文是「按需读的参考资料」; subagent 的正文是「这个 agent 是谁」
—— 后者必须在开工前就知道。

**权限: fail-closed**
=====================

``tools`` 省略 = **一个工具都不给**。

这与 Claude Code 相反 (它的 agent 定义里 ``tools`` 省略表示「继承父的
全部工具」)。**这是有意的分歧**:

- Claude Code 的 agent 定义是用户手写的静态文件, 作者清楚自己要什么
- anvil 的子代理类型会越来越多, 漏写 ``tools`` 的后果是「静默获得
  全部权限」—— 这是 anvil 明确拒绝的失败模式 (见
  :mod:`anvil.agents.base` 的模块文档)

所以: 权限字段解析失败时**当空集**, 绝不当「全部允许」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..context.skills import parse_frontmatter

#: 子代理目录名 (相对 ``.anvil`` / anvil home)。
SUBAGENTS_DIRNAME = "subagents"

#: 合法子代理名: 小写字母、数字、连字符, 首尾不能是连字符, 不能连续。
#:
#: 与技能名同一套规则 —— 名字会进文件名, 也会进 thread_id。
_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: 名字长度上限。
MAX_NAME_LENGTH = 64

#: 描述长度上限。
MAX_DESCRIPTION_LENGTH = 1024

#: 默认深度。
#:
#: ``1`` = 这个子代理**不能**再派子代理。
#:
#: 深度护栏是两道防线里的**第二道**; 第一道是「子代理默认没有
#: ``subagent`` 工具」(物理上做不到)。所以默认值取最紧的 1。
DEFAULT_DEPTH = 1

#: 深度上限 (硬天花板)。
#:
#: 再深的嵌套对模型没有意义, 而且每一层都吃一份上下文。
MAX_DEPTH = 3


@dataclass(frozen=True)
class SubagentDefinition:
    """一个已发现的子代理定义。

    Attributes:
        name: 标识名, 如 ``"researcher"``。
        description: 一行摘要 —— 父 agent 据此判断该不该派它。
        path: 定义文件的绝对路径。
        body: 正文 —— **直接**作为子代理的第一条消息。
        model: ``"inherit"`` 或具体模型名。
        tools: 白名单。空元组 = 一个工具都不给 (fail-closed)。
        disallowed_tools: 黑名单。在白名单基础上再挖掉。
        skills: 预载进子代理上下文的技能名。
        depth: 这个子代理可被派发的最大深度。
    """

    name: str
    description: str
    path: Path
    body: str = ""

    #: 模型。``"inherit"`` = 用父 agent 的模型。
    model: str = "inherit"

    #: 工具白名单。**空 = 全部拒绝**。
    tools: tuple[str, ...] = ()

    #: 工具黑名单。
    disallowed_tools: tuple[str, ...] = ()

    #: 预载的技能名。
    skills: tuple[str, ...] = ()

    #: 可被派发的最大深度。
    depth: int = DEFAULT_DEPTH

    @property
    def effective_tools(self) -> tuple[str, ...]:
        """白名单减去黑名单。

        白名单是**上限**, 黑名单只能收紧 —— 不能凭空加权限。
        """
        if not self.tools:
            # 没有白名单 = 没有权限。黑名单无从收紧起。
            return ()
        blocked = set(self.disallowed_tools)
        return tuple(t for t in self.tools if t not in blocked)

    def to_dict(self) -> dict:
        """转成可序列化字典 (给 API / 前端)。"""
        return {
            "name": self.name,
            "description": self.description,
            "path": str(self.path),
            "model": self.model,
            "tools": list(self.effective_tools),
            "disallowed_tools": list(self.disallowed_tools),
            "skills": list(self.skills),
            "depth": self.depth,
        }


@dataclass
class SubagentDiagnostic:
    """发现过程中的问题。不阻止启动 —— 和 skills 一致, 只告警。

    但**权限字段**的解析失败不在此列: 那会让 agent 变成全权限。
    那种情况按空集处理 (fail-closed), 并在这里告警。
    """

    level: str  # "warning" | "collision"
    message: str
    path: str = ""

    def __str__(self) -> str:
        suffix = f" ({self.path})" if self.path else ""
        return f"[{self.level}] {self.message}{suffix}"


# ---------------------------------------------------------------- 解析
def _as_str_list(value: object) -> tuple[str, ...] | None:
    """把 frontmatter 的列表字段解析成字符串元组。

    Returns:
        解析成功返回元组; **解析失败返回 ``None``** —— 调用方据此
        区分「用户没写」和「用户写了但格式不对」。这两种情况的处理
        必须不同: 没写是默认值, 写错了是 fail-closed。
    """
    if value is None:
        return None
    if isinstance(value, str):
        # 逗号分隔 —— 与 Claude Code 的 ``allowed-tools: a, b`` 同款
        parts = [p.strip() for p in value.split(",")]
        return tuple(p for p in parts if p)
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            if not isinstance(item, str):
                return None
            item = item.strip()
            if item:
                out.append(item)
        return tuple(out)
    return None


def _as_depth(value: object) -> int | None:
    """解析 ``depth`` 字段。"""
    if value is None:
        return None
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, min(depth, MAX_DEPTH))


def parse_definition(text: str, path: Path) -> tuple[SubagentDefinition | None, list[SubagentDiagnostic]]:
    """解析一个子代理定义文件。

    Args:
        text: 文件内容。
        path: 文件路径 (用于报错定位)。

    Returns:
        ``(definition, diagnostics)``。``definition`` 为 ``None`` 表示
        这份定义不可用 (缺 name / description, 或名字非法)。
    """
    diags: list[SubagentDiagnostic] = []
    data, body = parse_frontmatter(text)

    raw_name = data.get("name")
    name = str(raw_name).strip() if raw_name is not None else ""
    if not name:
        diags.append(
            SubagentDiagnostic("warning", "子代理定义缺少 name", str(path))
        )
        return None, diags
    if not _NAME_RE.match(name) or len(name) > MAX_NAME_LENGTH:
        diags.append(
            SubagentDiagnostic(
                "warning",
                f"子代理名 {name!r} 非法 (只允许小写字母/数字/连字符)",
                str(path),
            )
        )
        return None, diags

    raw_desc = data.get("description")
    description = str(raw_desc).strip() if raw_desc is not None else ""
    if not description:
        diags.append(
            SubagentDiagnostic("warning", f"子代理 {name!r} 缺少 description", str(path))
        )
        return None, diags
    if len(description) > MAX_DESCRIPTION_LENGTH:
        description = description[:MAX_DESCRIPTION_LENGTH]

    # --- 权限: 白名单 ---
    tools = _as_str_list(data.get("tools"))
    if tools is None and "tools" in data:
        # 写了但解析不了 -> fail-closed
        diags.append(
            SubagentDiagnostic(
                "warning",
                f"子代理 {name!r} 的 tools 字段格式非法, 按「无权限」处理",
                str(path),
            )
        )
        tools = ()

    # --- 权限: 黑名单 ---
    disallowed = _as_str_list(data.get("disallowedTools"))
    if disallowed is None and "disallowedTools" in data:
        diags.append(
            SubagentDiagnostic(
                "warning",
                f"子代理 {name!r} 的 disallowedTools 字段格式非法, 已忽略",
                str(path),
            )
        )
        disallowed = ()

    # --- 模型 ---
    raw_model = data.get("model")
    model = str(raw_model).strip() if raw_model is not None else ""
    if not model:
        model = "inherit"
    elif model.lower() in {"inherit", "parent", ""}:
        model = "inherit"

    # --- 技能 ---
    skills = _as_str_list(data.get("skills")) or ()

    # --- 深度 ---
    depth = _as_depth(data.get("depth"))
    if depth is None:
        if "depth" in data:
            diags.append(
                SubagentDiagnostic(
                    "warning",
                    f"子代理 {name!r} 的 depth 字段非法, 用默认值 {DEFAULT_DEPTH}",
                    str(path),
                )
            )
        depth = DEFAULT_DEPTH

    definition = SubagentDefinition(
        name=name,
        description=description,
        path=path,
        body=body.strip(),
        model=model,
        tools=tuple(tools or ()),
        disallowed_tools=tuple(disallowed or ()),
        skills=skills,
        depth=depth,
    )
    return definition, diags


__all__ = [
    "DEFAULT_DEPTH",
    "MAX_DEPTH",
    "SUBAGENTS_DIRNAME",
    "SubagentDefinition",
    "SubagentDiagnostic",
    "parse_definition",
]
