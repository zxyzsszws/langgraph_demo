"""压缩预算 —— 所有"留多少、切在哪、什么时候该压"都按窗口百分比算。

为什么不用固定 token 数
=======================

opencode 的默认 ``keep`` 是 15000 token。那是给某个特定窗口调的常数。
拿到不同模型上, 同一个数字必然有一半是错的:

===============  ==========================================
窗口             15000 意味着
===============  ==========================================
8k               **比整个窗口还大** —— 压缩根本不生效
32k              47%, 保留太多, 压了等于没压
128k             12%, 还凑合
200k             7.5%, 白白扔掉 92% 的可用空间
100 万           1.5%, 基本等于把所有历史都摘掉
===============  ==========================================

所以这里全部用**窗口的百分比**表达, 再乘出具体 token 数。换模型时
行为自动跟着走, 不需要重新调参。

三个预算
========

:attr:`Budget.keep_tokens`
    压缩后**原样保留**的最近对话的 token 上限。

    保留的必须是原文而不是摘要: 摘要会丢字面细节 (具体的报错字符串、
    变量名、用户的原话)。而这些恰恰是"接着干"最需要的东西 —— 用户
    说"就按我刚才说的那样改", 指的是原文, 不是摘要。

:attr:`Budget.transcript_tokens`
    送去给摘要模型看的**旧历史**的 token 上限。

    它决定"摘要模型能看到多少"。太小会把中段历史整个漏掉, 摘要里
    于是出现断层; 太大则会撞上摘要模型自己的窗口。

:attr:`Budget.threshold_tokens`
    历史超过这个数就**建议**压缩。

    留出余量而不是贴着窗口上限: 等到真撞上上限时, 请求本身已经发不出去
    了, 连压缩请求都可能被拒。必须在还能发请求的时候就动手。

为什么预留了工具 token
======================

``total_tokens`` 里除了消息还有 system prompt 和工具 schema。判断"该不该
压"时如果只看消息, 会把这两块漏掉 —— 而工具 schema 在大工具集下能占
好几千。所以 :meth:`Budget.available` 先扣掉它们。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Budget:
    """一次压缩决策所需的全部数字。

    Attributes:
        window: 模型上下文窗口 (token)。
        system_tokens: system prompt 的估算 token。
        tools_tokens: 工具 schema 的估算 token。
    """

    window: int
    system_tokens: int = 0
    tools_tokens: int = 0

    # ------------------------------------------------------------ 百分比
    #: 保留尾部的比例。15% 在 128k 窗口上是约 19000 token —— 够放最近
    #: 几轮完整对话 (含工具结果), 又不会把窗口占满。
    KEEP_RATIO = 0.15

    #: 送进摘要模型的旧历史比例。45% 给它留足空间: 摘要要看的是"全部
    #: 发生过什么", 看得太少就总结不出来。
    TRANSCRIPT_RATIO = 0.45

    #: 触发建议压缩的比例。70% 留 30% 余量给下一轮的工具结果 ——
    #: 一次 grep 就能回来几万 token, 贴着上限会直接溢出。
    THRESHOLD_RATIO = 0.70

    #: 各预算的下限。窗口极小时 (8k) 百分比算出来的数会小到没法用:
    #: 保留 1200 token 连一个文件都放不下, 摘要模型也读不出东西。
    MIN_KEEP = 2_000
    MIN_TRANSCRIPT = 6_000

    # ------------------------------------------------------------ 换算
    @property
    def keep_tokens(self) -> int:
        """压缩后原样保留的最近对话的 token 上限。"""
        return max(self.MIN_KEEP, int(self.window * self.KEEP_RATIO))

    @property
    def transcript_tokens(self) -> int:
        """送给摘要模型的旧历史 token 上限。"""
        return max(self.MIN_TRANSCRIPT, int(self.window * self.TRANSCRIPT_RATIO))

    @property
    def threshold_tokens(self) -> int:
        """历史超过这个数就建议压缩。

        封顶在 ``window - keep``: 再高就没有压缩的意义 (压完还是满的)。
        """
        return min(
            int(self.window * self.THRESHOLD_RATIO),
            max(self.MIN_KEEP, self.window - self.keep_tokens),
        )

    @property
    def overhead(self) -> int:
        """system prompt + 工具 schema 占掉的 token。"""
        return self.system_tokens + self.tools_tokens

    def available(self, message_tokens: int) -> int:
        """消息之后还剩多少窗口空间 (扣掉 system 与工具)。"""
        return max(0, self.window - self.overhead - message_tokens)

    def needs_compaction(self, message_tokens: int) -> bool:
        """当前历史是否已经到该压的程度。"""
        return message_tokens >= self.threshold_tokens

    def usage_ratio(self, message_tokens: int) -> float:
        """消息占整个窗口的比例, 0~1。给 UI 画进度条用。

        分母用 ``window`` 而不是 ``window - overhead``: 用户想知道的是
        "还剩多少地方能说话", 而 overhead 是固定的, 摊进去反而让人
        算不明白为什么显示 60% 就已经撑了。
        """
        if self.window <= 0:
            return 0.0
        return min(1.0, message_tokens / self.window)

    def to_dict(self) -> dict:
        """给接口/前端用的可读形式。"""
        return {
            "window": self.window,
            "system_tokens": self.system_tokens,
            "tools_tokens": self.tools_tokens,
            "keep_tokens": self.keep_tokens,
            "transcript_tokens": self.transcript_tokens,
            "threshold_tokens": self.threshold_tokens,
            "ratios": {
                "keep": self.KEEP_RATIO,
                "transcript": self.TRANSCRIPT_RATIO,
                "threshold": self.THRESHOLD_RATIO,
            },
        }


__all__ = ["Budget"]
