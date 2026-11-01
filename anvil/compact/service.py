"""压缩的对外入口 —— 把 store / 模型 / 预算接起来。

分两层:

- :mod:`anvil.compact.compactor` 只做"怎么压" (切分、提示词、校验)
- 本模块做"压什么" (读哪份历史、用哪个模型、写给哪个会话)

分开放是因为前者可以纯函数测试, 后者要碰数据库和网络。

摘要走哪个模型
==============

**用会话当前的模型**。不另配一个"摘要专用小模型", 理由:

- 摘要质量直接决定压缩后能不能接着干活。用个小模型省下的那点钱,
  换来的是一份漏掉关键约束的摘要 —— 之后每一轮对话都建立在这个漏洞上
- 用户已经为这个会话选了模型, 这里再偷偷换一个是意外行为

代价是摘要请求要花一次会话模型的调用。可以接受: 压缩是手动触发的,
不是每轮都跑。
"""

from __future__ import annotations

from typing import Any

from ..api.context import count_tokens
from ..config import Settings
from .budget import Budget
from .compactor import Compactor
from .prompt import DEFAULT_KEEP_MESSAGES, CompactionError, CompactionResult

__all__ = ["CompactionError", "CompactionResult", "CompactionService"]


class CompactionService:
    """把 :class:`Compactor` 接到真实的存储和模型上。

    Args:
        store: 会话存储。
        settings: 运行配置 —— 用 ``window_for`` 算预算。
        model_for: ``thread_id → model``。``None`` 则用 settings 的默认模型。
        context_for: ``thread_id → (system_tokens, tools_tokens)``。
            用于把 prompt 与工具 schema 的占用从窗口里扣掉。不传则按 0 算
            (保守, 只会让压缩更早触发)。
    """

    def __init__(
        self,
        store: Any,
        settings: Settings | None = None,
        model_for: Any = None,
        context_for: Any = None,
    ) -> None:
        self.store = store
        self.settings = settings or Settings()
        self._model_for = model_for
        self._context_for = context_for

    # ---------------------------------------------------------------- 预算
    def budget(self, thread_id: str) -> Budget:
        """算某个会话的预算。

        每次现算而不是缓存: 会话的模型可以被切走 (``PATCH /model``),
        缓存住会让压缩按旧模型的窗口来, 于是切到大窗口模型后还是压得很早。
        """
        model = None
        if self._model_for is not None:
            try:
                model = self._model_for(thread_id)
            except Exception:  # noqa: BLE001 - 查不到就用默认
                model = None

        window = self.settings.window_for(model)
        system_tokens = tools_tokens = 0
        if self._context_for is not None:
            try:
                system_tokens, tools_tokens = self._context_for(thread_id)
            except Exception:  # noqa: BLE001
                pass

        return Budget(
            window=window,
            system_tokens=system_tokens,
            tools_tokens=tools_tokens,
        )

    # ---------------------------------------------------------------- 执行
    async def compact(
        self,
        thread_id: str,
        messages: list,
        keep_messages: int = DEFAULT_KEEP_MESSAGES,
    ) -> CompactionResult:
        """压缩一个会话。

        Args:
            thread_id: 会话 ID。
            messages: 当前历史 (checkpointer 原始数组)。
            keep_messages: 至少保留的尾部条数。

        Returns:
            :class:`CompactionResult`, 并且**已经写进存储**。

        Raises:
            CompactionError: 压缩失败。此时存储**未被修改** ——
                要么全成功, 要么不动, 不留半成品状态。
        """
        existing = self.store.get_compaction(thread_id) or {}
        previous = existing.get("summary") if isinstance(existing, dict) else None

        compactor = Compactor(
            store=self.store,
            summarizer=self._summarizer(thread_id),
            budget_for=self.budget,
        )

        result = await compactor.compact(
            thread_id,
            messages,
            existing=previous,
            keep_messages=keep_messages,
            force=True,
        )

        # 写在这里而不是 Compactor 里: Compactor 若要持久化就得知道存储
        # 结构, 那就不好纯函数测试了。
        model = self._model_for(thread_id) if self._model_for else ""
        self.store.set_compaction(
            thread_id,
            result.summary,
            result.keep_from,
            model=model or "",
            extra={
                "tokens_before": result.tokens_before,
                "tokens_after": result.tokens_after,
                "old_messages": result.old_messages,
                "kept_messages": result.kept_messages,
                "incremental": result.incremental,
                "trim_level": result.extra.get("trim_level"),
            },
        )
        return result

    def undo(self, thread_id: str) -> bool:
        """撤销压缩, 历史恢复完整。"""
        return self.store.clear_compaction(thread_id)

    # ---------------------------------------------------------------- 状态
    def checkpoint(self, thread_id: str) -> str | None:
        """当前会话的摘要文本 (没有则 ``None``)。"""
        data = self.store.get_compaction(thread_id)
        return data.get("summary") if isinstance(data, dict) else None

    def usage(self, thread_id: str, messages: list) -> dict:
        """上下文用量快照, 给 UI 判断"要不要压"。"""
        total = sum(count_tokens(_text(m)) for m in messages)
        budget = self.budget(thread_id)
        return {
            "message_tokens": total,
            "window": budget.window,
            "overhead": budget.overhead,
            "threshold_tokens": budget.threshold_tokens,
            "keep_tokens": budget.keep_tokens,
            "needs_compaction": budget.needs_compaction(total),
            "ratio": round(budget.usage_ratio(total), 4),
        }

    # ---------------------------------------------------------------- 内部
    def _summarizer(self, thread_id: str):
        """构造"给定提示词, 返回文本"的回调。

        这里直接建一个模型实例而不是复用会话的 agent: 摘要请求是独立的
        一次补全, 不需要工具、不需要中间件、不需要进 checkpoint。
        复用 agent 反而会把它拽进会话的历史里。
        """
        from ..config import create_chat_model

        model_name = ""
        if self._model_for is not None:
            try:
                model_name = self._model_for(thread_id) or ""
            except Exception:  # noqa: BLE001
                model_name = ""

        settings = self.settings
        if model_name and model_name != settings.chat_model_name:
            settings = settings.model_copy(update={"chat_model_name": model_name})

        llm = create_chat_model(settings)

        async def call(prompt: str) -> str:
            from langchain_core.messages import HumanMessage

            out = await llm.ainvoke([HumanMessage(content=prompt)])
            content = getattr(out, "content", "")
            if isinstance(content, list):
                return "".join(
                    str(p.get("text", "")) if isinstance(p, dict) else str(p)
                    for p in content
                )
            return str(content or "")

        return call


def _text(msg: Any) -> str:
    content = getattr(msg, "content", "")
    if isinstance(content, list):
        content = "\n".join(
            str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in content
        )
    return str(content or "") + str(getattr(msg, "tool_calls", "") or "")
