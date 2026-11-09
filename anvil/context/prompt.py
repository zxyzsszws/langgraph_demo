"""System prompt 构造。

结构对齐 pi coding agent 的 ``dist/core/system-prompt.js``:

.. code-block:: text

    <preamble>         你是谁、能做什么
    <tools>            工具清单 (一行一个)
    <rules>            使用规则 (去重保序)
    <cwd>              工作目录
    <project_context>  项目上下文 (AGENTS.md 等, 有才出现)

每段包一层 ``<标签>``, 标签名就是 section 的 key
(pi 叫 ``buildSystemPromptSections``, 用同样的 ``<${name}>`` 写法)。

.. warning::

   **system prompt 必须逐字节恒定。**

   provider 的 prompt cache 是前缀式的, 缓存顺序为::

       tools  ->  system  ->  messages

   改 system prompt 里任意一段, 会级联失效该段之后的所有内容
   (含全部 messages)。改 ``tools`` 参数本身也会。

   所以「限制可用工具」**不能**靠改 prompt, 也不是靠裁 API 工具:

   1. ``<tools>`` / ``<rules>`` 段始终按**全量**工具生成 —— 恒定不变
   2. API 绑定的 ``tools`` 也始终是**全量** —— 请求字节恒定
   3. 真正的权限差异由中间件 (``anvil/middleware/guard.py``) 执行

   详见 ``anvil/docs/prompt-cache.md`` 第 11 节和
   ``anvil/agents/base.py`` 的模块文档。

与 pi 的差异
============

- pi 把 snippet / guideline 挂在工具定义上 (``promptSnippet`` /
  ``promptGuidelines``); 本模块用一张表集中管理, 因为我们的工具是
  LangChain ``@tool``, 没有 pi 那样的自定义注册表可以挂元数据。
- pi 有 ``docs`` / ``skills`` 段 (讲 pi 自己的文档在哪), anvil 没有对应物。
- pi 的 ``preamble`` 段不加标签 (要当正文直接读), 这里默认加
  (可用 ``wrap_preamble=False`` 切回)。

用法::

    from anvil.context import build_system_prompt

    prompt = build_system_prompt()      # prompt.text 是最终字符串
    prompt.sections                     # 各段原文, 便于 diff / 单独替换
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .files import ContextFile, load_context_files, render_project_context
from .skills import Skill, discover_skills, render_skills


# ---------------------------------------------------------------- 工具元数据
@dataclass(frozen=True)
class ToolPrompt:
    """一个工具对 system prompt 的贡献。

    对应 pi 里的 ``promptSnippet`` + ``promptGuidelines``。
    """

    snippet: str
    """一句话说明, 出现在 ``<tools>`` 段。"""

    guidelines: tuple[str, ...] = ()
    """具体使用规则, 出现在 ``<rules>`` 段。"""


#: 工具元数据表。key 是工具名。
#:
#: 写法约定 (为了让 ``<rules>`` 读起来统一):

#: - 每条规则都是**祈使句**, 不以句号结尾 (和拼写一致的短句混排时不割裂)
#: - 一条规则只讲一件事; 细则拆开写, 不要塞进长句
#: - 同一个工具的规则按「什么时候用 → 怎么用 → 注意什么」排
TOOL_PROMPTS: dict[str, ToolPrompt] = {
    "read": ToolPrompt(
        snippet="Read a file, or list a directory's entries",
        guidelines=(
            "Use read to examine files instead of cat or sed",
            "Pass a directory to read to list its entries",
            "Large files are truncated — use offset and limit to page through",
        ),
    ),
    "edit": ToolPrompt(
        snippet="Make precise file edits by exact text replacement",
        guidelines=(
            "Use edit for precise changes — oldText must match the file exactly",
            "Put independent edits in one edit call rather than several calls",
            "Every oldText matches the original file, not the result of earlier edits",
            "Keep oldText short — just enough to be unique, with no padding",
        ),
    ),
    "write": ToolPrompt(
        snippet="Create a new file, or overwrite an existing one",
        guidelines=(
            "Use write only for new files or complete rewrites, never for partial changes",
        ),
    ),
    "bash": ToolPrompt(
        snippet="Run a shell command and return its output",
        guidelines=(
            "Use bash to run tests, linters, and build commands",
            "Quote paths containing spaces or backslashes, e.g. \"C:/Program Files/x\"",
        ),
    ),
    "web_search": ToolPrompt(
        snippet="Search the web and get titles, URLs and snippets",
        guidelines=(
            "Use web_search for facts you do not know or that may have changed",
            "Search with short keyword phrases, not full questions",
            "Every result carries a source URL — cite it when you use the information",
        ),
    ),
    "fetch_url": ToolPrompt(
        snippet="Fetch a web page and get its readable text",
        guidelines=(
            "Use fetch_url to read a specific page after web_search found it",
            "Prefer the snippet unless you need the page's actual details",
        ),
    ),
    "subagent": ToolPrompt(
        snippet="Delegate a self-contained subtask to a subagent and get a report back",
        guidelines=(
            "Use subagent for a subtask that is self-contained and would otherwise flood this conversation",
            "The subagent cannot see this conversation — write the task as a complete brief",
            "Subagents run with their own tool permissions; check what the subagent can do before relying on it",
            "Call subagent with no task to list the available subagents",
        ),
    ),
}


# ---------------------------------------------------------------- 固定段落
PREAMBLE = (
    "You are an expert coding assistant operating inside anvil, "
    "a coding agent harness. You help users by reading files, "
    "executing commands, editing code, and writing new files."
)

TOOLS_FOOTER = (
    "In addition to the tools above, you may have access to other custom "
    "tools depending on the project."
)

#: 无论有没有工具都会加的通用规则 (放在 ``<rules>`` 最后)
BASE_GUIDELINES = (
    "Be concise in your responses",
    "Show file paths clearly when working with files",
)


#: 无工具 agent 的额外说明 (放在 ``<tools>`` 段之前)。
#:
#: **恒定**的工具顺序。
#:
#: system prompt 的 ``<tools>`` / ``<rules>`` 段按这个顺序生成,
#: 与「当前实际可调用哪些工具」无关 —— 这样切换工具集时
#: system prompt 逐字节不变, prompt cache 前缀不会级联失效。
#:
#: 顺序也必须固定: 顺序变了等于内容变了, 同样会毁掉缓存。
STABLE_TOOL_ORDER: tuple[str, ...] = (
    "read",
    "edit",
    "write",
    "bash",
    "web_search",
    "fetch_url",
    "subagent",
)


# ---------------------------------------------------------------- 构造
@dataclass
class SystemPrompt:
    """构造好的 system prompt。

    ``sections`` 是各段内容 (未加标签), ``text`` 是最终拼给模型的字符串。
    """

    sections: dict[str, str] = field(default_factory=dict)
    text: str = ""

    def section_names(self) -> list[str]:
        """段名列表 (渲染顺序)。"""
        return list(self.sections)

    def sizes(self) -> dict[str, int]:
        """各段字符数, 便于诊断「哪段占了大头」。"""
        return {name: len(content) for name, content in self.sections.items()}


def render_sections(
    sections: dict[str, str], wrap_preamble: bool = True
) -> str:
    """把各段渲染成带标签的文本。

    标签名就是 section 的 key::

        <tools>
        ...
        </tools>

    Args:
        sections: 各段内容。空值会被跳过。
        wrap_preamble: 是否给 ``preamble`` 也加标签。
            pi 默认不加 (preamble 要当正文直接读), 这里默认加。
    """
    parts = []
    for name, content in sections.items():
        if not content:
            continue
        if name == "preamble" and not wrap_preamble:
            parts.append(content)
        else:
            parts.append(f"<{name}>\n{content}\n</{name}>")
    return "\n\n".join(parts)


def _tool_names(tools) -> list[str]:
    """从 LangChain 工具列表里取出工具名。"""
    names = []
    for tool in tools:
        name = getattr(tool, "name", None)
        if name:
            names.append(name)
    return names


def stable_tool_names(tools=None) -> list[str]:
    """返回用于生成 prompt 段的**恒定**工具名列表。

    列表完全由 :data:`TOOL_PROMPTS` 注册表 + :data:`STABLE_TOOL_ORDER`
    决定, **与传入的 ``tools`` 无关**。

    为什么这样:
        切换可用工具集时, 如果 prompt 跟着变, provider 的 prompt cache
        会级联失效 (实测 cached 直接从 93.6% 掉到 5.1%)。所以 prompt
        段必须恒定, 工具限制交给中间件拦截。

    Args:
        tools: 实际可用的工具。仅用于**诊断** ——
            如果某个工具没在 :data:`TOOL_PROMPTS` 里注册, 它就不会出现在
            prompt 的 ``<tools>`` 段里。调用方可用
            :func:`unregistered_tool_names` 自行检查。

    .. note::
        新增工具时, 必须同时加到 :data:`TOOL_PROMPTS` 和
        :data:`STABLE_TOOL_ORDER`, 否则 prompt 里不会出现它。
    """
    ordered = [n for n in STABLE_TOOL_ORDER if n in TOOL_PROMPTS]
    # 注册表里没排进固定顺序的, 按名字排序追加 (确定性, 与传入的 tools 无关)
    extra = sorted(n for n in TOOL_PROMPTS if n not in ordered)
    return ordered + extra


def unregistered_tool_names(tools) -> list[str]:
    """返回没在 :data:`TOOL_PROMPTS` 注册的工具名。

    这些工具不会出现在 prompt 的 ``<tools>`` 段里 ——
    模型看不到它们的名字, 只会从 API 的 ``tools`` 参数里发现。
    """
    return [n for n in _tool_names(tools) if n not in TOOL_PROMPTS]


def build_rules(names: list[str]) -> list[str]:
    """按工具名生成规则列表, 去重保序。

    对应 pi 的 ``buildRules``, 顺序为:

    1. 条件规则 —— 有 shell 工具但没有专用搜索工具时, 提示用它做文件操作
    2. 逐工具 guideline —— 按 ``names`` 顺序
    3. 通用规则 —— :data:`BASE_GUIDELINES`

    去重是**真的按内容去重** (strip 后完全相等), 所以同一句话
    写在两处 (比如条件规则和某个工具的 guideline 里) 只出现一次。

    Args:
        names: 工具名列表。传 :func:`stable_tool_names` 的结果
            (全量) 可保持规则段恒定。
    """
    rules: list[str] = []
    seen: set[str] = set()

    def add(rule: str) -> None:
        normalized = rule.strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            rules.append(normalized)

    # --- 1. 条件规则
    # 对齐 pi: 只有在「有 shell 但没有专用 ls/grep/find 工具」时才提示,
    # 否则专用工具更合适, 不该鼓励用 shell 去翻文件。
    has_shell = "bash" in names
    has_dedicated = any(n in names for n in ("ls", "grep", "find"))
    if has_shell and not has_dedicated:
        add("Use bash for file operations like ls, rg, find")

    # --- 2. 逐工具 guideline
    for name in names:
        meta = TOOL_PROMPTS.get(name)
        if meta:
            for guideline in meta.guidelines:
                add(guideline)

    # --- 3. 通用规则
    for guideline in BASE_GUIDELINES:
        add(guideline)

    return rules


def build_sections(
    tools=None,
    cwd: str | Path | None = None,
    context_files: list[ContextFile] | None = None,
    skills: list[Skill] | None = None,
    subagents: list | None = None,
) -> dict[str, str]:
    """构造各段内容。

    Args:
        tools: 工具列表。**只用于诊断**,
            ``<tools>`` / ``<rules>`` 段始终按全量工具生成 (恒定)。
        cwd: 工作目录。
        context_files: 已加载的项目上下文文件。
            不传则**不自动加载** (调用方可以自己控制)。
            要自动发现就传 ``load_context_files(cwd)``。
        skills: 已发现的技能 (级别 1: name / description / location)。
            不传则不加 ``<skills>`` 段 —— 保证「没装技能」的 prompt
            和引入技能前**逐字节相同**。
        subagents: 已发现的子代理定义 (name / description)。
            不传则不加 ``<subagents>`` 段 —— 同理, 保证「没装子代理」
            的 prompt 与引入本功能前**逐字节相同**。
        no_tools: 告知模型本次没有可用工具。默认 ``False``,
            所以只有显式打开时才多出这一段 —— 其余 agent 的 prompt
            逐字节不变。
        preamble: 覆盖默认的 ``PREAMBLE``。``None`` 用默认值。
    """
    names = stable_tool_names(tools)

    # <tools>
    visible = [n for n in names if n in TOOL_PROMPTS]
    if visible:
        tool_lines = "\n".join(f"- {n}: {TOOL_PROMPTS[n].snippet}" for n in visible)
    else:
        tool_lines = "(none)"
    tools_section = f"{tool_lines}\n\n{TOOLS_FOOTER}"

    # <rules>
    rules_section = "\n".join(f"- {r}" for r in build_rules(names))

    # <cwd>
    cwd_text = str(Path(cwd).resolve() if cwd else Path.cwd()).replace("\\", "/")

    sections = {
        "preamble": PREAMBLE,
        "tools": tools_section,
        "rules": rules_section,
    }

    sections["cwd"] = cwd_text

    # <project_context> —— 有才加 (pi 也是这样, 没文件就不出现这一段)
    if context_files:
        rendered = render_project_context(context_files)
        if rendered:
            sections["project_context"] = rendered

    # <skills> —— 同理, 没技能就不出现。
    # 只放 name/description/location, 正文由模型自己 read (渐进式)。
    if skills:
        rendered_skills = render_skills(skills)
        if rendered_skills:
            sections["skills"] = rendered_skills

    # <subagents> —— 同理, 没子代理就不出现。
    #
    # 只放 name/description —— 父 agent 需要**持续知道**有哪些子代理可派,
    # 所以这份清单进 system prompt (与 skills 同款做法)。
    #
    # 字节稳定性靠两点: 清单按 name 排序 (registry 保证), 且没子代理时
    # 整段不出现。
    if subagents:
        from ..subagents.registry import render_subagents

        rendered_subagents = render_subagents(subagents)
        if rendered_subagents:
            sections["subagents"] = rendered_subagents

    return sections


def build_system_prompt(
    tools=None,
    cwd: str | Path | None = None,
    wrap_preamble: bool = True,
    load_context: bool = True,
    load_skills: bool = True,
    load_subagents: bool = True,
) -> SystemPrompt:
    """构造完整的 system prompt。

    段与段之间空一行, 每段包一层 ``<标签>``。

    Args:
        tools: 工具列表。**只用于诊断** —— ``<tools>`` / ``<rules>``
            段始终按全量工具生成, 保证 system prompt **逐字节恒定**,
            切换可用工具集时 prompt cache 前缀不会级联失效。
        cwd: 工作目录。
        wrap_preamble: 是否给 ``preamble`` 也加标签。
        load_context: 是否自动发现并加载 AGENTS.md 等上下文文件。
            关掉则只传显式给的 ``context_files``。
        load_skills: 是否自动发现技能。关掉则不加 ``<skills>`` 段。
        load_subagents: 是否自动发现子代理。关掉则不加 ``<subagents>`` 段。
        no_tools: 告知模型本次没有可用工具。默认 ``False``。
        preamble: 覆盖默认 preamble。``None`` 用默认值。

    注意: 技能**列表**进 prompt, 技能**正文**不进 —— 正文由模型在
    判断任务匹配后用 ``read`` 读 (渐进式加载, 见 :mod:`.skills`)。
    没装技能时本函数产出的字节与引入技能前完全相同。

    子代理同理: 只有**清单**进 prompt, 定义正文是子代理自己的身份,
    不进父 agent 的上下文 (见 :mod:`anvil.subagents`)。
    """
    resolved_cwd = Path(cwd).resolve() if cwd else Path.cwd().resolve()

    context_files: list[ContextFile] = []
    if load_context:
        context_files = load_context_files(resolved_cwd)

    skills: list[Skill] = []
    if load_skills:
        skills, _diagnostics = discover_skills(resolved_cwd)
        # 诊断信息不打断构造 —— 坏技能只是不被收录, 由调用方决定怎么报

    subagents: list = []
    if load_subagents:
        from ..subagents.registry import discover_subagents

        subagents, _sub_diags = discover_subagents(resolved_cwd)
        # 同上 —— 坏定义只是不被收录

    sections = build_sections(
        tools,
        resolved_cwd,
        context_files,
        skills,
        subagents,
    )
    text = render_sections(sections, wrap_preamble=wrap_preamble)
    return SystemPrompt(sections=sections, text=text)


__all__ = [
    "BASE_GUIDELINES",
    "Skill",
    "PREAMBLE",
    "STABLE_TOOL_ORDER",
    "TOOL_PROMPTS",
    "TOOLS_FOOTER",
    "SystemPrompt",
    "ToolPrompt",
    "build_rules",
    "build_sections",
    "build_system_prompt",
    "render_sections",
    "stable_tool_names",
    "unregistered_tool_names",
]
