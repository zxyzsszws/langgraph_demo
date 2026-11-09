"""子代理的结果 —— 结构化 verdict + 产物落盘。

**为什么必须有结构化 verdict**
==============================

子代理「正常结束」**不等于**「任务意图被完成」。

一个子代理可能:
- 发现自己需要某个它没有的工具, 于是只回答了能回答的部分
- 遇到了它没法解决的问题, 于是写了一段说明就退出了
- 判断这个任务根本不该做

这三种情况在「进程正常退出」这个信号上**完全一样**。如果父 agent 只看
「跑完了」, 就会把失败当成成功。

所以子代理必须显式报告状态, 父 agent 只认这个状态:

===========  =========================================================
``status``   含义
===========  =========================================================
``ok``       任务完成
``partial``  完成了一部分, 剩下的说明白了 (预算耗尽 / 工具不够)
``blocked``  被挡住了 —— 缺权限 / 缺信息 / 前置条件不满足
``error``    出错了
===========  =========================================================

**双通道产物**
==============

大产物不塞进父 agent 的上下文 —— 落盘, 只回传路径。

- 小结果: 父 agent 直接读到摘要
- 大结果: 父 agent 得到路径, 需要细节时自己 ``read``

这与 Claude Code 的 ``outputFile`` / ``persistedOutputPath``、pi-subagents
的 ``artifactPaths`` 是同一个模式。纯文本回传会在大产物场景撑爆父
上下文; 纯路径回传则无法做小粒度聚合。两个都要。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class Verdict(StrEnum):
    """子代理对自己这轮工作的判定。"""

    OK = "ok"
    PARTIAL = "partial"
    BLOCKED = "blocked"
    ERROR = "error"


#: 状态 -> 给父 agent 的一句话说明。
#:
#: 这些字���**会进父 agent 的上下文**, 所以必须是英文
#: (见 ``AGENTS.md``: 一切发给模型的内容都是英文)。
VERDICT_HINTS: dict[str, str] = {
    Verdict.OK: "The subtask completed successfully.",
    Verdict.PARTIAL: (
        "The subtask was only partially completed. Read the summary for "
        "what is missing."
    ),
    Verdict.BLOCKED: (
        "The subtask was blocked and could not be completed as specified. "
        "Read the summary and decide whether to handle it yourself."
    ),
    Verdict.ERROR: "The subtask failed with an error. Read the summary.",
}


@dataclass(slots=True)
class SubagentResult:
    """一次子代理运行的完整结果。

    Attributes:
        run_id: 本次运行的 ID, 也用作产物目录名。
        agent: 子代理定义名。
        status: 判定。
        summary: 一段摘要 —— 父 agent 读到的正文。
        output: 子代理的完整最终文本 (可能很长, 已落盘)。
        artifacts: 产物文件的绝对路径。
        findings: 关键发现列表。
        notes: 备注 (给父 agent 的额外提醒)。
        tool_calls: 子代理用掉的工具调用次数。
        duration_ms: 耗时。
        usage: 令牌用量。
    """

    run_id: str
    agent: str
    status: Verdict = Verdict.OK
    summary: str = ""
    output: str = ""
    artifacts: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    notes: str = ""
    tool_calls: int = 0
    duration_ms: int = 0
    usage: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "agent": self.agent,
            "status": str(self.status),
            "summary": self.summary,
            "output": self.output,
            "artifacts": list(self.artifacts),
            "findings": list(self.findings),
            "notes": self.notes,
            "tool_calls": self.tool_calls,
            "duration_ms": self.duration_ms,
            "usage": dict(self.usage),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SubagentResult":
        raw_status = str(data.get("status") or Verdict.OK)
        try:
            status = Verdict(raw_status)
        except ValueError:
            status = Verdict.ERROR
        return cls(
            run_id=str(data.get("run_id") or ""),
            agent=str(data.get("agent") or ""),
            status=status,
            summary=str(data.get("summary") or ""),
            output=str(data.get("output") or ""),
            artifacts=list(data.get("artifacts") or []),
            findings=list(data.get("findings") or []),
            notes=str(data.get("notes") or ""),
            tool_calls=int(data.get("tool_calls") or 0),
            duration_ms=int(data.get("duration_ms") or 0),
            usage=dict(data.get("usage") or {}),
        )


#: 摘要回传给父 agent 时的长度上限。
#:
#: 超过就截断并提示去读产物文件。这个数字决定「父 agent 的上下文
#: 被子代理结果吃掉多少」—— 所以要小。
SUMMARY_LIMIT = 4000

#: 单个 finding 的长度上限。
FINDING_LIMIT = 500


def format_for_parent(result: SubagentResult) -> str:
    """把结果渲染成给父 agent 的文本。

    这段文本会作为 ``subagent`` 工具的返回值进入父 agent 的上下文,
    所以:

    - **英文** (一切发给模型的内容都是英文)
    - 恒定的结构, 让父 agent 每次都看到同样的字段
    - 摘要超长时截断, 并明确指向产物文件
    """
    lines: list[str] = []

    lines.append(f"STATUS: {result.status}")
    hint = VERDICT_HINTS.get(result.status)
    if hint:
        lines.append(hint)

    summary = result.summary or "(no summary)"
    if len(summary) > SUMMARY_LIMIT:
        summary = summary[:SUMMARY_LIMIT] + (
            f"\n... [truncated, {len(result.summary)} chars total]"
        )
    lines.append("")
    lines.append("SUMMARY:")
    lines.append(summary)

    if result.findings:
        lines.append("")
        lines.append("FINDINGS:")
        for f in result.findings:
            text = f if len(f) <= FINDING_LIMIT else f[:FINDING_LIMIT] + "..."
            lines.append(f"- {text}")

    if result.artifacts:
        lines.append("")
        lines.append("ARTIFACTS:")
        for path in result.artifacts:
            lines.append(f"- {path}")
        lines.append(
            "(Read these files if you need the full output; "
            "do not assume the summary contains everything.)"
        )

    if result.notes:
        lines.append("")
        lines.append("NOTES:")
        lines.append(result.notes)

    lines.append("")
    lines.append(
        f"(tool calls: {result.tool_calls}, duration: {result.duration_ms} ms)"
    )

    return "\n".join(lines)


# ---------------------------------------------------------------- 落盘
def artifacts_root(home: Path | None = None) -> Path:
    """产物根目录: ``~/.anvil/subagents``。

    Args:
        home: anvil home。默认读 ``ANVIL_HOME`` 或 ``~/.anvil``。
    """
    import os

    if home is None:
        override = os.environ.get("ANVIL_HOME")
        home = (
            Path(override).expanduser().resolve()
            if override
            else Path.home() / ".anvil"
        )
    return Path(home) / "subagents"


def run_dir(run_id: str, home: Path | None = None) -> Path:
    """某次运行的产物目录。"""
    return artifacts_root(home) / run_id


def persist(result: SubagentResult, home: Path | None = None) -> Path:
    """把结果落盘。

    落盘三样东西:

    - ``result.json`` —— 结构化结果 (机器读)
    - ``output.md``  —— 子代理的完整最终文本 (人读)
    - ``transcript.jsonl`` —— 完整消息历史 (复盘用)

    **总是落盘**, 即使结果很小 —— 这样父 agent 随时可以 ``read`` 全文,
    不需要「结果大了才存」的两套逻辑。

    Args:
        result: 要落盘的结果。
        home: anvil home。

    Returns:
        产物目录。
    """
    directory = run_dir(result.run_id, home)
    directory.mkdir(parents=True, exist_ok=True)

    (directory / "result.json").write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (directory / "output.md").write_text(result.output or "", encoding="utf-8")
    (directory / "meta.json").write_text(
        json.dumps(
            {
                "run_id": result.run_id,
                "agent": result.agent,
                "status": str(result.status),
                "created_at": time.time(),
                "duration_ms": result.duration_ms,
                "tool_calls": result.tool_calls,
                "usage": result.usage,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return directory


def persist_transcript(
    run_id: str, messages: list, home: Path | None = None
) -> Path | None:
    """把子代理的消息历史落盘。

    不记 reasoning 内容 —— 那是模型的内部思考, 落盘没有价值。

    Returns:
        文件路径; 目录创建失败时返回 ``None`` (不该让记录失败影响主流程)。
    """
    try:
        directory = run_dir(run_id, home)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "transcript.jsonl"
        with path.open("w", encoding="utf-8") as fh:
            for m in messages:
                fh.write(json.dumps(_msg_to_dict(m), ensure_ascii=False) + "\n")
        return path
    except (OSError, TypeError, ValueError):
        return None


def _msg_to_dict(msg: object) -> dict:
    """把一条 LangChain 消息压成可序列化的字典。"""
    kind = type(msg).__name__
    content = getattr(msg, "content", "")
    if not isinstance(content, str):
        content = str(content)

    out: dict = {"type": kind, "content": content}

    calls = getattr(msg, "tool_calls", None) or []
    if calls:
        out["tool_calls"] = [
            {"name": c.get("name"), "args": c.get("args")} for c in calls
        ]
    if kind == "ToolMessage":
        out["tool_call_id"] = getattr(msg, "tool_call_id", "")
        out["name"] = getattr(msg, "name", "")

    return out


__all__ = [
    "FINDING_LIMIT",
    "SUMMARY_LIMIT",
    "VERDICT_HINTS",
    "SubagentResult",
    "Verdict",
    "artifacts_root",
    "format_for_parent",
    "persist",
    "persist_transcript",
    "run_dir",
]
