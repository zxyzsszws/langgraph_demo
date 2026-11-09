"""子代理的预算 —— 令牌 / 工具次数 / 深度 / 墙钟。

**为什么要预算**
================

子代理跑起来和父 agent 一样会调模型、跑命令。没有上限的话:

- 一个子代理可以烧掉父会话的十倍令牌
- 无限循环的工具调用能把机器卡死
- 嵌套子代理会指数级放大

**soft / hard 两档**
==================

- **soft 到达** → 给子代理发一条提醒, 让它自己收尾
- **hard 到达** → **拒绝后续工具调用**, 让它还能把已有的东西报告出来

关键: **不强杀在跑的调用**。杀掉会留下半个产物 —— 一个写了一半的文件、
一个跑了一半的子任务。宁可让子代理带着残缺结果退出, 也不要留下
不一致的状态。

这与 pi-subagents 的 ``usageBudget.tokens:{soft,hard}`` 语义一致:
硬预算耗尽 → 拒绝后续**启动**, 不强杀在跑的。

**超时用协作式取消**
===================

LangGraph 的 ``TimeoutPolicy`` 明确说明超时依赖 asyncio 取消 ——
同步阻塞的代码不会及时触发。所以子代理里**不能**有长阻塞的同步调用。

anvil 的工具都是同步 ``@tool``, 但 LangChain 对同步工具走线程池
(``run_in_executor`` → ``copy_context().run``), 所以它们**不阻塞**
事件循环。见 ``anvil/docs/subagents-design.md`` 16.2。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class ToolBudget:
    """工具调用次数预算。

    Attributes:
        soft: 提醒阈值。到达后开始给子代理发提醒。
        hard: 硬上限。到达后拒绝后续工具调用。
    """

    soft: int = 40
    hard: int = 60

    def __post_init__(self) -> None:
        if self.soft < 0:
            self.soft = 0
        if self.hard < self.soft:
            self.hard = self.soft

    @property
    def unlimited(self) -> bool:
        """是否等于「不限制」。"""
        return self.hard <= 0


@dataclass
class TokenBudget:
    """令牌预算。

    Attributes:
        soft: 提醒阈值。
        hard: 硬上限。到达后拒绝后续工具调用。
    """

    soft: int = 100_000
    hard: int = 150_000

    def __post_init__(self) -> None:
        if self.soft < 0:
            self.soft = 0
        if self.hard < self.soft:
            self.hard = self.soft

    @property
    def unlimited(self) -> bool:
        return self.hard <= 0


@dataclass
class Budget:
    """一次子代理运行的全部预算。

    Attributes:
        timeout_ms: 整体墙钟上限 (毫秒)。``0`` = 不限。
        tool_budget: 工具调用次数预算。
        token_budget: 令牌预算。
        max_depth: 嵌套深度上限。
        max_concurrency: 同时运行的子代理数上限。
    """

    timeout_ms: int = 900_000
    tool_budget: ToolBudget = field(default_factory=ToolBudget)
    token_budget: TokenBudget = field(default_factory=TokenBudget)
    max_depth: int = 2
    max_concurrency: int = 8

    def __post_init__(self) -> None:
        if self.timeout_ms < 0:
            self.timeout_ms = 0
        if self.max_depth < 0:
            self.max_depth = 0
        if self.max_concurrency < 1:
            self.max_concurrency = 1


#: 默认预算。
DEFAULT_BUDGET = Budget()


@dataclass
class BudgetState:
    """预算的运行时状态。

    单独于 :class:`Budget` —— 前者是配置 (可复用), 后者是一次运行的
    计数器。
    """

    budget: Budget = field(default_factory=Budget)
    tool_calls: int = 0
    tokens: int = 0
    started_at: float = field(default_factory=time.monotonic)

    # ---------------------------------------------------------------- 查询
    @property
    def elapsed_ms(self) -> int:
        """已经过了多少毫秒。"""
        return int((time.monotonic() - self.started_at) * 1000)

    @property
    def timed_out(self) -> bool:
        """是否超过墙钟上限。"""
        if self.budget.timeout_ms <= 0:
            return False
        return self.elapsed_ms >= self.budget.timeout_ms

    @property
    def tools_exhausted(self) -> bool:
        """工具预算是否耗尽。"""
        tb = self.budget.tool_budget
        if tb.unlimited:
            return False
        return self.tool_calls >= tb.hard

    @property
    def tokens_exhausted(self) -> bool:
        """令牌预算是否耗尽。"""
        tb = self.budget.token_budget
        if tb.unlimited:
            return False
        return self.tokens >= tb.hard

    @property
    def exhausted(self) -> bool:
        """是否**硬**预算耗尽 —— 该拒绝后续工具调用了。"""
        return self.tools_exhausted or self.tokens_exhausted or self.timed_out

    def tool_soft_reached(self) -> bool:
        """是否到达工具软阈值 (该提醒了)。"""
        tb = self.budget.tool_budget
        if tb.unlimited or tb.soft <= 0:
            return False
        return self.tool_calls >= tb.soft

    def token_soft_reached(self) -> bool:
        """是否到达令牌软阈值。"""
        tb = self.budget.token_budget
        if tb.unlimited or tb.soft <= 0:
            return False
        return self.tokens >= tb.soft

    def soft_reached(self) -> bool:
        """是否到达任一软阈值。"""
        return self.tool_soft_reached() or self.token_soft_reached()

    # ---------------------------------------------------------------- 记账
    def record_tool(self, count: int = 1) -> None:
        """记工具调用。

        Args:
            count: 调用次数。默认 1。批量记账时传实际次数 ——
                工具调用是在图跑完之后**一次性**统计出来的, 不是边跑边记。
        """
        if count > 0:
            self.tool_calls += count

    def record_tokens(self, count: int) -> None:
        """记令牌用量。"""
        if count > 0:
            self.tokens += count

    # ---------------------------------------------------------------- 提醒
    def reminder(self) -> str | None:
        """软阈值到达时给子代理的提醒文本。

        Returns:
            提醒文本; 没到软阈值时返回 ``None``。

        这条提醒走**消息**, 不走 system prompt —— 与 anvil 处理模式提示
        的策略一致 (见 :mod:`anvil.middleware.reminder`)。
        """
        if not self.soft_reached():
            return None

        reasons: list[str] = []
        if self.tool_soft_reached():
            reasons.append(
                f"tool calls ({self.tool_calls}/{self.budget.tool_budget.hard})"
            )
        if self.token_soft_reached():
            reasons.append(
                f"tokens ({self.tokens}/{self.budget.token_budget.hard})"
            )

        return (
            "Budget notice: you have used most of your "
            + " and ".join(reasons)
            + " allowance. Stop exploring and report what you have now. "
            "Set status to 'partial' if the task is not finished."
        )


__all__ = [
    "DEFAULT_BUDGET",
    "Budget",
    "BudgetState",
    "TokenBudget",
    "ToolBudget",
]
