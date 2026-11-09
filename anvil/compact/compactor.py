"""压缩的执行过程 —— 切历史、调模型、写回元信息。

调用链::

    MessageService.compact(thread_id)
      → Compactor.compact()            # 本模块
        → plan_split()                 # 切在哪
        → trim_transcript()            # 旧历史怎么裁
        → 模型总结 + 模板校验 + 重试一次
        → store.set_context_range()    # 推进区间
        → store.set_compaction()       # 记摘要

为什么摘要存元信息而不是伪消息
==============================

见 ``anvil/compact/prompt.py`` 顶部注释。一句话: 撤销压缩要能只清字段,
而不是去改 checkpoint 里的消息数组。

为什么保留尾部按"消息条数 + token"双限
======================================

只按 token: 一条巨大的工具结果 (一次目录树、一个长文件) 能把预算一次吃光,
于是"保留最近对话"退化成"保留那一条 grep 输出", 上一轮的问答反而没了。

只按条数: 6 条消息可能是 200 token, 也可能是 200k token。

所以两个都要: 条数保证"最近几轮一定在", token 保证"不会把窗口占满"。
"""

from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from ..api.context import count_tokens
from .budget import Budget
from .prompt import (
    DEFAULT_KEEP_MESSAGES,
    CompactionError,
    CompactionResult,
    _RETRY_NUDGE,
    build_summary_prompt,
    checkpoint_message,
    matches_template,
    render_transcript,
    trim_transcript,
)

#: 摘要本身允许的最大长度。超过就截断 —— 一个跑飞了的模型可能返回几十 KB,
#: 那比不压缩还糟 (压缩的目的是变小)。
MAX_SUMMARY_CHARS = 20_000

#: 摘要至少要这么长。太短说明模型没在总结 (比如只回了一行 "## Objective"),
#: 拿它替换掉整段历史等于丢数据。
MIN_SUMMARY_CHARS = 40


def plan_split(
    messages: list,
    budget: Budget,
    keep_messages: int = DEFAULT_KEEP_MESSAGES,
) -> int:
    """决定保留尾部的起点下标。

    从末尾往前走, 只要"再加一条还不超预算"就继续收。遇到以下情况停:

    - 已经收够 ``keep_messages`` 条
    - token 再加就超 ``budget.keep_tokens``
    - 已经到开头

    Args:
        messages: 全部消息。
        budget: 预算。
        keep_messages: 至少保留的条数 (有余量时会更多)。

    Returns:
        尾部起点下标, ``0 <= keep_from <= len(messages)``。

    边界: 消息少到不需要压缩时返回 0 (即"全保留"), 调用方据此判断无事可做。
    """
    total = len(messages)
    if total == 0:
        return 0

    limit = budget.keep_tokens
    used = 0
    keep_from = total

    for idx in range(total - 1, -1, -1):
        cost = count_tokens(_msg_text(messages[idx]))

        # 收下这条会不会超预算。超了就停 —— 但**已有内容时**才停,
        # 因为一条超预算的消息如果是唯一的尾部, 那也只能留着它。
        would_exceed = used + cost > limit
        if would_exceed and used > 0:
            break

        used += cost
        keep_from = idx

        # 条数够了并且预算也吃得差不多了 → 再往前就没必要了。
        # 注意这里是 `and`: 只满足条数而 token 还很宽松时继续多收几条,
        # 保留更多原文总比多摘一段强。
        if total - keep_from >= keep_messages and used >= limit * 0.5:
            break

    return keep_from


def _msg_text(msg: Any) -> str:
    """取一条消息的文本 (含 tool_calls), 用于估算 token。"""
    content = getattr(msg, "content", "")
    if isinstance(content, list):
        content = "\n".join(
            str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in content
        )
    text = str(content or "")

    calls = getattr(msg, "tool_calls", None) or []
    if calls:
        text += str(calls)
    return text


#: 调模型生成摘要的函数签名。
#:
#: 单独抽出来是为了测试能注入假模型 —— 压缩逻辑的真实风险在切分和校验,
#: 不在模型本身, 所以不该为了测它而去打网络。
Summarizer = Callable[[str], Awaitable[str]]


class Compactor:
    """执行一次压缩。

    Args:
        store: 会话存储 —— 读写 ``context_start`` 与摘要元信息。
        summarizer: 调模型的函数。接收提示词, 返回模型输出。
        budget_for: 给定 thread_id 返回该会话的 :class:`Budget`。
            做成回调而不是传一个数, 是因为预算依赖会话当前的模型,
            而模型可以随时被切换。
    """

    def __init__(
        self,
        store: Any,
        summarizer: Summarizer,
        budget_for: Callable[[str], Budget],
    ) -> None:
        self.store = store
        self.summarizer = summarizer
        self.budget_for = budget_for

    def native_supported(self) -> bool:
        """是否支持 provider 原生压缩。

        永远 ``False``: 我们走 OpenAI 兼容的 ``/v1/chat/completions``,
        没有对应接口。留这个方法是为了两件事:

        1. 让"为什么没有 native 路径"在代码里可查, 而不只写在文档里
        2. 将来接入时改这一处, :meth:`compact` 的分支就接上了

        opencode 的 native 路径会保存 ``native.messages`` 并直接恢复,
        不走 Markdown 摘要。
        """
        return False

    async def compact(
        self,
        thread_id: str,
        messages: list,
        existing: str | None = None,
        keep_messages: int = DEFAULT_KEEP_MESSAGES,
        force: bool = False,
    ) -> CompactionResult:
        """压一次。

        Args:
            thread_id: 会话 ID。
            messages: 当前历史 (从 checkpointer 读出的原始数组)。
            existing: 上一次的摘要。非空则做增量压缩。
            keep_messages: 至少保留的尾部条数。
            force: ``True`` 时即使没到阈值也压 (``/compact`` 手动调用即如此)。

        Returns:
            :class:`CompactionResult`。

        Raises:
            CompactionError: 历史太短 / 模型输出不合模板 / 模型报错。
        """
        budget = self.budget_for(thread_id)
        tokens_before = sum(count_tokens(_msg_text(m)) for m in messages)

        keep_from = plan_split(messages, budget, keep_messages)

        # 尾部起点是 0 意味着"整段历史都要保留", 没有可压缩的部分。
        if keep_from <= 0:
            raise CompactionError(
                "历史还很短, 没有可压缩的部分。", kind="too_short"
            )

        head = messages[:keep_from]
        tail = messages[keep_from:]

        transcript, level = trim_transcript(head, budget.transcript_tokens)
        if not transcript.strip():
            raise CompactionError("旧历史是空的, 无法生成摘要。", kind="too_short")

        summary, attempts = await self._summarize(transcript, existing)

        recent = render_transcript(tail)
        tokens_after = count_tokens(summary) + count_tokens(recent)

        return CompactionResult(
            summary=summary,
            keep_from=keep_from,
            old_messages=len(head),
            kept_messages=len(tail),
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            incremental=bool(existing),
            attempts=attempts,
            extra={"trim_level": level},
        )

    async def _summarize(
        self, transcript: str, existing: str | None
    ) -> tuple[str, int]:
        """调模型生成摘要, 带一次模板校验重试。

        Returns:
            ``(summary, attempts)``。

        Raises:
            CompactionError: 两次都没通过。
        """
        prompt = build_summary_prompt(existing)
        conversation = f"{transcript}\n\n{prompt}"

        raw = await self._call(conversation)
        if matches_template(raw) and len(raw.strip()) >= MIN_SUMMARY_CHARS:
            return self._clean(raw), 1

        # 第一次不合模板 —— 追加一句精确的纠正再试。
        #
        # 只重试一次: 模型对"输出格式"这类指令通常是稳定符合或稳定不符合,
        # 无上限重试会把一次 20 秒的压缩拖成几分钟, 而且很少能救回来。
        retry = f"{conversation}\n\n{_RETRY_NUDGE}\n\nPrevious response:\n{raw}"
        raw2 = await self._call(retry)

        if not raw2.strip():
            raise CompactionError("Compaction produced no summary", kind="no_summary")
        if not matches_template(raw2):
            raise CompactionError(
                "Compaction summary did not match the required template",
                kind="bad_template",
            )
        if len(raw2.strip()) < MIN_SUMMARY_CHARS:
            raise CompactionError(
                "摘要太短, 不足以替代历史。", kind="too_short"
            )
        return self._clean(raw2), 2

    async def _call(self, prompt: str) -> str:
        """调一次模型, 把异常转成 :class:`CompactionError`。"""
        try:
            out = await self.summarizer(prompt)
        except Exception as exc:  # noqa: BLE001 - 上游错误要带上原因
            raise CompactionError(
                f"调用模型失败: {type(exc).__name__}: {exc}", kind="model_error"
            ) from exc
        return out if isinstance(out, str) else str(out)

    @staticmethod
    def _clean(text: str) -> str:
        """清理模型输出。

        去掉外层可能被包上的 ``<summary>`` 包装 (增量压缩的提示词里明确
        要求不要包, 但模型不一定听) 和首尾空白, 再按长度上限截断。
        """
        body = text.strip()
        for tag in ("<summary>", "</summary>", "<conversation-checkpoint>",
                    "</conversation-checkpoint>"):
            body = body.replace(tag, "")
        body = body.strip()
        if len(body) > MAX_SUMMARY_CHARS:
            body = body[:MAX_SUMMARY_CHARS] + "\n\n...[summary truncated]"
        return body


__all__ = [
    "Compactor",
    "MAX_SUMMARY_CHARS",
    "MIN_SUMMARY_CHARS",
    "Summarizer",
    "checkpoint_message",
    "plan_split",
]
