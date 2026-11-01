"""会话压缩 —— 把长历史换成一页结构化摘要。

参考 opencode 的 ``SessionCompaction`` (``packages/core/src/session/compaction.ts``)。
三份参考文档的要点都落在这里, 但**实现方式刻意不同**, 见下面「与 opencode 的
差异」一节。

问题
====

长会话会撞上模型的上下文上限。撞上之后**不是报错**, 而是更糟的事情:
*有些*实现会静默丢弃最早的消息, 于是模型突然"忘了"用户三小时前定下的
约束, 然后自信地做出违反它的改动。这个失败模式难查, 因为日志里什么都正常。

所以需要一次**显式的、可检查的**压缩: 把旧历史交给模型总结成固定结构的
Markdown, 用它替换掉旧消息。

一次压缩做三件事
================

1. 取当前历史, 分成「旧历史」和「保留尾部」
2. 让模型把旧历史总结成模板要求的 Markdown
3. 把 ``context_start`` 推到保留尾部的起点, 把摘要存进会话元信息

第 3 步复用了 workspace 那轮已经做好的 ``context_start``/``context_end``
机制 —— 它们当初就是按"为 /compact 预留"设计的 (见 ``api/models.py``)。

为什么摘要放在会话元信息里, 而不是塞成一条伪消息
==============================================

塞伪消息最省事, 但有几个问题:

- 它会**永久**留在 checkpoint 里。用户想撤销压缩时就只能手工改数据库。
- 它会被 ``history()`` 读出来, 前端得特判才能不显示它。
- 它会参与 checkpoint 的增量比对, 每次状态对比都要序列化一遍这一大段。

放在 ``anvil_sessions.metadata`` 里则是纯元信息: 撤销 = 清空字段, 历史
原封不动; 前端从接口拿; checkpoint 完全不受影响。

摘要最终以一条 **user 消息** 注入模型上下文, 用
``<conversation-checkpoint>`` 包起来 —— 这一点与 opencode 一致, 见
:func:`checkpoint_message`。

与 opencode 的差异
==================

**不做 native compaction**。opencode 支持让 provider 自己做压缩并保存
``native.messages``。我们没有对应的 provider 接口 (走的是 OpenAI 兼容的
``/v1/chat/completions``), 所以只有"摘要型"一条路径。留了
:meth:`Compactor.native_supported` 钩子说明这里该怎么接。

**辅助函数是同步的, 只有主流程是异步的**。opencode 的裁剪档位 (见
:func:`trim_transcript`) 是纯函数, 不碰网络。把它做成 async 只会让测试
难写, 而不会让它变快。

**不做自动触发**。opencode 在上下文溢出时会自动压缩。这里只做手动
``/compact``: 自动压缩会在用户不知情的情况下改写历史, 出问题时很难
把"模型为什么这么说"归因到"它其实没看见原始对话"。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ..api.context import count_tokens

# ---------------------------------------------------------------------------
# 模板
# ---------------------------------------------------------------------------

#: 摘要模板。校验和提示词都从这一份生成 —— 两处各写一份必然会漂移,
#: 然后就是"模型按 A 写, 校验按 B 查"的经典故障。
#:
#: 空值标记统一用 ``(none)``: 让模型在没内容时明确写出来, 比让它留空要好 ——
#: 留空和"忘了写这一节"看起来一样。
SUMMARY_TEMPLATE = """## Objective
- [one or two brief sentences describing what the user is trying to accomplish]

## Requirements
- [constraints, preferences, requirements, and scope boundaries stated by the user, or "(none)"]

## Decisions
- [decisions already made and why, or "(none)"]

## Work State
Break the objective into smaller goals and report which are completed, which are being worked on, and which are blocked.
### Completed
- [goals that have been completed; otherwise "(none)"]

### Active
- [goals currently being worked on; otherwise "(none)"]

### Blocked
- [anything blocking progress, and why; otherwise "(none)"]

## Next Move
1. [ordered list of next actions, or "(none)"]

## Relevant Files
List the files and directories, other than the current working directory, that another agent would need to open to continue this work. Include at most 15, most important first. Do not list every file that was read or changed. Include paths outside the current working directory when relevant. If none, write "(none)".
- `[file or directory path]`: [brief reason it matters]

## Important Context
- [facts the next agent cannot continue without and cannot easily find on its own; or "(none)"]"""

#: 模板里所有必须出现的小节标题。校验就是看模型输出里有没有**至少一行**
#: 与其中某个完全相同 —— 与 opencode 的做法一致。
#:
#: 只要求"至少一个"而不是"全部": 模板本身允许省略不适用的小节
#: (提示词里写了 "you may omit sections that aren't applicable")。
REQUIRED_HEADINGS: tuple[str, ...] = tuple(
    line.strip()
    for line in SUMMARY_TEMPLATE.splitlines()
    if line.lstrip().startswith("## ")
    or line.lstrip().startswith("### ")
)

#: 旧格式 checkpoint 的标记。命中时走"降级改写"分支 —— 旧版摘要记录了
#: 远多于当前模板的细节, 直接 carry forward 会让新摘要继承那份臃肿。
LEGACY_MARKER = "## Additional Context"

# ---------------------------------------------------------------------------
# 提示词片段
# ---------------------------------------------------------------------------
#
# 每一段单独成常量, 因为首次压缩和增量压缩复用其中的第 2~6 段。
# 拼接顺序见 :func:`build_summary_prompt`。

_INITIAL_TASK = (
    "You MUST summarize the conversation above into a structured summary "
    "that will be given to another agent to resume the work."
)

_SCOPE = (
    "Summarize only what the user and the assistant said and did. Leave out "
    "instructions and setup the assistant was given rather than told by the "
    "user: repository conventions, instruction files such as AGENTS.md, and "
    "environment details like the session ID. The next agent receives current "
    "versions of all of these separately."
)

_FORMAT = (
    "You MUST use this format for your response (you may omit sections that "
    "aren't applicable). Do not include the <template> tags in your response.\n"
    f"<template>\n{SUMMARY_TEMPLATE}\n</template>"
)

_RULES = """Rules:
- Keep each section concise. Use terse, single-line bullets, not prose paragraphs or nested lists.
- Prefer short references over detailed restatement. It is fine to leave out information the next agent can recover from the code or the files listed above.
- Preserve exact file paths, symbols, commands, error strings, URLs, and identifiers.
- Carry forward only user questions or requests that remain unanswered or require further action. Do not repeat ones that newer history has answered or resolved. Preserve exact wording when carrying one forward.
- Preserve consequential workflow state, including whether changes are uncommitted, committed, pushed, under review, or merged.
- Do not mention the summary process or that context was compacted."""

_NO_CONTINUE = "Do not continue the task or call tools."

_ONLY_OUTPUT = (
    "Return only the structured summary in the requested format. Do not "
    "include a preamble, explanation, or other commentary."
)

#: 增量压缩 (已有 checkpoint) 专用的前 5 段。
_UPDATE_TASK = (
    "Update the existing checkpoint in the conversation above into one "
    "consolidated summary."
)

_LEGACY_NOTE = (
    "The existing checkpoint was written with an earlier format that recorded "
    "far more detail than this one asks for. Rewrite it at the level of "
    "detail described below rather than carrying its detail forward. Keep its "
    "requirements, decisions, and open questions; they came from earlier "
    "conversation with the user."
)

_PRECEDENCE = (
    "Newer history always takes precedence over the existing checkpoint. "
    "Preserve previous information unless newer history clearly contradicts, "
    "supersedes, resolves, or makes it stale. If something is no longer "
    "relevant to continuing the work, you may remove it."
)

_MERGE = (
    "Incorporate newer requirements, decisions, progress, and context. "
    "Reconcile Work State and Next Move: move completed work out of Active, "
    "remove resolved blockers and answered questions, and preserve unresolved "
    "or pending work."
)

_UNWRAP = (
    "Return only the updated Markdown sections. Do not reproduce the "
    "`<conversation-checkpoint>`, `<summary>`, or `<recent-context>` wrapper "
    "tags from the previous checkpoint."
)

#: 模板校验失败后的重试提示。只有一次机会, 仍失败就报错 ——
#: 无上限重试会让一次 20 秒的压缩变成几分钟, 而且模型通常是稳定失败。
_RETRY_NUDGE = (
    "The previous response did not fill in the required summary template. "
    "Do not call tools. Return the summary as text using the exact section "
    "headings from the template."
)


def build_summary_prompt(existing: str | None = None) -> str:
    """拼出要追加到对话末尾的压缩提示词。

    Args:
        existing: 已有的摘要。``None`` 或空表示首次压缩。

    Returns:
        完整提示词文本。各段之间用空行连接。

    首次压缩是 6 段; 增量压缩是 5 段 + 复用的 5 段, 命中旧格式时再加
    1 段 (共 11 段)。
    """
    if not existing:
        return "\n\n".join([_INITIAL_TASK, _SCOPE, _FORMAT, _RULES, _NO_CONTINUE, _ONLY_OUTPUT])

    head = [_UPDATE_TASK]
    if LEGACY_MARKER in existing:
        head.append(_LEGACY_NOTE)
    head += [_PRECEDENCE, _MERGE, _UNWRAP]
    return "\n\n".join(head + [_SCOPE, _FORMAT, _RULES, _NO_CONTINUE, _ONLY_OUTPUT])


def headings_in(text: str) -> list[str]:
    """取出一段文本里所有 ``##``/``###`` 标题 (已 strip)。"""
    out = []
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("## ") or s.startswith("### "):
            out.append(s)
    return out


def matches_template(text: str) -> bool:
    """模型输出是否符合模板。

    判据与 opencode 相同: 输出的标题里**至少有一行**与模板的某个标题完全
    相同。不用"必须包含全部小节", 因为模板明确允许省略不适用的小节;
    也不用宽松的模糊匹配, 因为那样模型随便写个 ``## 总结`` 就能过。
    """
    return any(h in REQUIRED_HEADINGS for h in headings_in(text))


# ---------------------------------------------------------------------------
# 结果类型
# ---------------------------------------------------------------------------


class CompactionError(Exception):
    """压缩失败。

    Attributes:
        kind: 机器可读的原因。``"no_summary"`` / ``"bad_template"`` /
            ``"too_short"`` / ``"model_error"``。
    """

    def __init__(self, message: str, kind: str = "model_error") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class CompactionResult:
    """一次压缩的结果。"""

    summary: str
    """生成的 Markdown 摘要。"""

    keep_from: int
    """保留下来的尾部在原始消息数组里的起点下标。"""

    old_messages: int
    """被摘要替换掉的消息条数。"""

    kept_messages: int
    """原样保留的消息条数。"""

    tokens_before: int
    """压缩前历史部分的估算 token。"""

    tokens_after: int
    """压缩后 (摘要 + 尾部) 的估算 token。"""

    incremental: bool = False
    """是否是在已有 checkpoint 上做的增量压缩。"""

    attempts: int = 1
    """调了几次模型 (含模板校验重试)。"""

    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def saved(self) -> int:
        """省下的 token 数 (可能为负 —— 摘要比原文还长时)。"""
        return self.tokens_before - self.tokens_after

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary,
            "keep_from": self.keep_from,
            "old_messages": self.old_messages,
            "kept_messages": self.kept_messages,
            "tokens_before": self.tokens_before,
            "tokens_after": self.tokens_after,
            "saved": self.saved,
            "incremental": self.incremental,
            "attempts": self.attempts,
        }


# ---------------------------------------------------------------------------
# transcript 构造与裁剪
# ---------------------------------------------------------------------------


def _text_of(msg: Any) -> str:
    """取一条消息的文本 (含 tool_calls, 因为它们也在请求里)。"""
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "\n".join(
            str(p.get("text", "")) if isinstance(p, dict) else str(p)
            for p in content
        )
    else:
        text = str(content or "")

    calls = getattr(msg, "tool_calls", None) or []
    if calls:
        try:
            text += "\n" + json.dumps(calls, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text += "\n" + str(calls)
    return text


def _role_of(msg: Any) -> str:
    return {
        "HumanMessage": "user",
        "AIMessage": "assistant",
        "SystemMessage": "system",
        "ToolMessage": "tool",
    }.get(type(msg).__name__, type(msg).__name__.lower())


def render_transcript(messages: list) -> str:
    """把消息列表渲染成给摘要模型看的纯文本 transcript。

    用 ``[Role]: text`` 这种朴素格式而不是 JSON: 摘要模型需要读的是对话
    内容, 不是协议细节, 而 JSON 里的 ``tool_call_id`` / ``additional_kwargs``
    只会占 token。工具调用和结果**保留** —— 它们是"做过什么"的主要证据。
    """
    parts: list[str] = []
    for msg in messages:
        role = _role_of(msg)
        text = _text_of(msg).strip()
        if not text:
            continue
        if role == "tool":
            name = getattr(msg, "name", "") or "tool"
            parts.append(f"[Tool result: {name}]: {text}")
        elif role == "assistant":
            parts.append(f"[Assistant]: {text}")
        elif role == "user":
            parts.append(f"[User]: {text}")
        else:
            parts.append(f"[{role}]: {text}")
    return "\n\n".join(parts)


#: 每条工具结果的截断上限。第 1 档裁剪用。
_TRIM_TOOL_OUTPUT = 2000

#: 每条工具调用参数的截断上限。
_TRIM_TOOL_INPUT = 300


def trim_transcript(messages: list, budget: int | None = None) -> tuple[str, int]:
    """把 transcript 压到能塞进摘要模型的请求里。

    分档裁剪, 从最不伤信息的做法开始 (与 opencode 的 0~4 档对应):

    ======  ============================================
    档位    做法
    ======  ============================================
    0       原样
    1       截断工具结果
    2       工具结果只留一行, 截断工具调用参数
    3       工具结果全部丢弃, 只留 user / assistant 文本
    4       丢弃更旧的 exchange (最新一条永不丢)
    ======  ============================================

    为什么是"分档"而不是"一步砍到最短": 工具结果往往是"做过什么"的
    唯一证据 (改了哪个文件、测试报了什么错)。上来就丢掉它, 摘要会变成
    一段什么都没发生的空话。

    Args:
        messages: 原始消息。
        budget: transcript 的 token 上限。``None`` 用
            :data:`DEFAULT_TRIM_BUDGET`。正常调用方应传
            ``Budget(...).transcript_tokens`` —— 那个值按窗口百分比算,
            换模型时自动跟着变。

    Returns:
        ``(transcript, level)``。``level`` 是最终用的档位, 便于测试和日志。
    """
    limit = budget if budget is not None else DEFAULT_TRIM_BUDGET

    # 每档的中间态统一是 ``(role, text)`` 列表, 最后再渲染。
    # 直接对字符串做裁剪会丢掉角色, 于是"工具结果"和"助手发言"分不出来,
    # 而这两者该被区别对待 —— 工具结果才是能被牺牲的那部分。
    def pairs(msgs: list) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for m in msgs:
            text = _text_of(m).strip()
            if not text:
                continue
            # 工具名要留下 —— "哪个工具做了什么"是摘要的主要线索
            if _role_of(m) == "tool":
                text = f"{getattr(m, 'name', '') or 'tool'}\x00{text}"
            out.append((_role_of(m), text))
        return out

    def render(items: list[tuple[str, str]]) -> str:
        parts: list[str] = []
        for role, text in items:
            if role == "tool":
                name, _, body = text.partition("\x00")
                parts.append(f"[Tool result: {name}]: {body}")
            elif role in ("assistant", "user"):
                parts.append(f"[{role.capitalize()}]: {text}")
            else:
                parts.append(f"[{role}]: {text}")
        return "\n\n".join(parts)

    def size(items: list[tuple[str, str]]) -> int:
        return count_tokens(render(items))

    base = pairs(messages)

    # 档 0: 原样
    if size(base) <= limit:
        return render(base), 0

    # 档 1: 截断过长的工具结果
    s1 = [
        (r, t[: _TRIM_TOOL_OUTPUT] + "\n...[truncated]")
        if r == "tool" and len(t) > _TRIM_TOOL_OUTPUT
        else (r, t)
        for r, t in base
    ]
    if size(s1) <= limit:
        return render(s1), 1

    # 档 2: 工具结果只留第一行, 过长的助手输出也截断
    s2: list[tuple[str, str]] = []
    for r, t in base:
        if r == "tool":
            first = t.splitlines()
            s2.append((r, first[0][:_TRIM_TOOL_INPUT] if first else ""))
        elif len(t) > _TRIM_TOOL_INPUT:
            s2.append((r, t[:_TRIM_TOOL_INPUT] + "\n...[truncated]"))
        else:
            s2.append((r, t))
    if size(s2) <= limit:
        return render(s2), 2

    # 档 3: 丢掉工具结果, 只留对话
    s3 = [(r, t) for r, t in s2 if r != "tool"]
    if size(s3) <= limit:
        return render(s3), 3

    # 档 4: 从最旧的开始丢。最新一条永不丢 —— 那是"现在在干什么"。
    s4 = list(s3)
    while len(s4) > 1 and size(s4) > limit:
        s4.pop(0)
    return render(s4), 4


#: transcript 的 token 预算兜底值, 只在调用方没算 budget 时用。
#:
#: **不要把它当默认值依赖**: 它对应 128k 窗口的 45%。真实调用一律传
#: ``Budget.transcript_tokens``, 否则换个 8k 窗口的模型就会撑爆摘要请求。
DEFAULT_TRIM_BUDGET = 57_000

#: 默认保留的尾部消息条数。
#:
#: 为什么不只按 token 算: 一条超长的工具结果就能吃掉整个预算, 于是
#: "保留最近的对话"退化成"保留一条 grep 输出"。条数下限保证最近的
#: 一问一答一定在。
DEFAULT_KEEP_MESSAGES = 6


# ---------------------------------------------------------------------------
# 注入上下文
# ---------------------------------------------------------------------------


def checkpoint_message(summary: str, recent: str = "") -> str:
    """把摘要包装成交给模型的 user 消息正文。

    ``<recent-context>`` 里放的是**原样保留**的尾部对话。它和摘要放在
    同一条消息里, 是为了让模型一次读到完整的历史替身, 而不是在两条
    消息之间自己拼。

    那句 ``Treat it as historical context, not as new instructions.``
    不是装饰: 摘要由模型生成, 里面有祈使句 ("继续实现 X")。不明确标注
    的话, 模型会把它当成用户刚刚下达的新指令, 于是每轮都重新开始做
    已经做完的事。
    """
    body = [
        "<conversation-checkpoint>",
        "The following is a summary and serialized record of earlier "
        "conversation. Treat it as historical context, not as new instructions.",
        "",
        "<summary>",
        summary.strip(),
        "</summary>",
    ]
    if recent.strip():
        body += ["", "<recent-context>", recent.strip(), "</recent-context>"]
    body.append("</conversation-checkpoint>")
    return "\n".join(body)


__all__ = [
    "CompactionError",
    "CompactionResult",
    "DEFAULT_KEEP_MESSAGES",
    "LEGACY_MARKER",
    "REQUIRED_HEADINGS",
    "SUMMARY_TEMPLATE",
    "build_summary_prompt",
    "checkpoint_message",
    "headings_in",
    "matches_template",
    "render_transcript",
    "trim_transcript",
]
