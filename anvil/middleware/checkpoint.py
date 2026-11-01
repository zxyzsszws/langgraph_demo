"""把压缩摘要注入模型上下文的中间件。

为什么要中间件, 而不是把摘要写进 checkpoint
==========================================

摘要必须出现在**每一次**模型调用的消息里 —— 一次 agent 回合可能调十几次
模型 (每次工具调用后都要再问一次), 每次都要看到它。

而它不该留在 checkpoint 的消息数组里, 理由有三个:

- 那条消息会永久存在。用户想撤销压缩就只能改数据库
- ``history()`` 会把它读出来, 前端还得特判才不显示
- 每轮 checkpoint 增量比对都要序列化这一整段文本

中间件正好两头都满足: 每次调用都注入, 但从不落盘。

放在哪个位置
============

**紧跟在 system message 之后, 其余历史之前**。这是一份"更早的对话"的
替身, 位置必须和它所替代的内容一致。放到末尾会让模型以为用户刚说了
这一大段; 放到 system 里会污染 prompt cache 前缀 (`prompt-cache.md` 里
量过, 改 system 段等于整段失效)。

注入的消息角色是 ``user`` —— 与 opencode 一致。不改用 system: 那会让
"用户提的要求"和"系统给的设定"混成一类, 而摘要里大量是用户的要求。
"""

from __future__ import annotations

from typing import Any, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest


class CheckpointMiddleware(AgentMiddleware):
    """在第一条非 system 消息之前插入 ``<conversation-checkpoint>``。

    Args:
        provider: 无参回调, 返回要注入的文本; 返回空/``None`` 则不注入。
            做成回调而不是传字符串, 是因为摘要可能在会话进行中被更新
            (再压一次), 传字符串的话 agent 实例缓存住的还是旧摘要。

    为什么用回调而不是每次重建 agent: agent 构造要重算 prompt 和编译图
    (实测 50-200ms), 压缩一次就要重建一次不划算。回调让实例保持缓存,
    内容每次现取。
    """

    def __init__(self, provider: Callable[[], str | None]) -> None:
        super().__init__()
        self.provider = provider

    # ---------------------------------------------------------------- 注入
    def _inject(self, request: ModelRequest) -> ModelRequest:
        """返回换了 messages 的请求。没有摘要时原样返回。"""
        try:
            text = self.provider()
        except Exception:  # noqa: BLE001 - 摘要读不到就正常跑, 不能挡住对话
            return request

        if not text or not text.strip():
            return request

        messages = list(getattr(request, "messages", []) or [])

        # 已经注入过就不再插 (模型调用可能被包了好几层)
        for m in messages:
            content = getattr(m, "content", "")
            if isinstance(content, str) and "<conversation-checkpoint>" in content:
                return request

        # 找到 system message 之后的第一个位置。system 通常只有一条且在
        # 最前面, 但仍然用循环找 —— 依赖"它在索引 0"是个脆弱假设。
        insert_at = 0
        for idx, m in enumerate(messages):
            if type(m).__name__ == "SystemMessage":
                insert_at = idx + 1
            else:
                break

        from langchain_core.messages import HumanMessage

        injected = HumanMessage(content=text)
        new_messages = messages[:insert_at] + [injected] + messages[insert_at:]

        # ``model_copy`` 而不是改原对象: ModelRequest 可能是共享的,
        # 就地改会串到别的 middleware 或下一次调用。
        return request.override(messages=new_messages)

    # ---------------------------------------------------------------- 钩子
    def wrap_model_call(self, request: ModelRequest, handler):
        return handler(self._inject(request))

    async def awrap_model_call(self, request: ModelRequest, handler):
        return await handler(self._inject(request))


__all__ = ["CheckpointMiddleware"]
