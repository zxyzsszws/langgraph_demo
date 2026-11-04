"""把模型的 thinking 内容保留下来。

问题
====

``ChatOpenAI`` 只映射它认识的字段。代理返回的 ``reasoning_content``
（开启 ``reasoning_effort`` 后出现）会被直接丢掉 —— ``AIMessage`` 的
``content`` 里只剩最终答案，思考过程一行不剩。

实测:

.. code-block:: text

    message keys == ['content', 'reasoning_content', 'role']
    ->  LangChain 转换后 additional_kwargs == {'refusal': None}

要显示 thinking，就得在 LangChain 转换**之前**把它捞出来。

做法
====

两个钩子，覆盖同步和流式两条路径:

- :meth:`StoringChatOpenAI._create_chat_result` —— 非流式
- :meth:`StoringChatOpenAI._convert_chunk_to_generation_chunk` —— 流式

两者拿到的都是**原始 dict**（``model_dump()`` 之后），所以
``reasoning_content`` 还在里面。

存到哪
======

``AIMessage.additional_kwargs["reasoning_content"]``。

为什么不拼进 ``content``: 那样它会成为模型下一轮看到的正文的一部分 ——
正是用户要避免的。

为什么不新增消息类型: ``additional_kwargs`` 本来就是这个用途（放模型
特有的、不进正文的元数据），而且它会被 checkpointer 原样序列化，
刷新后还在。

为什么它**不会**污染上下文: ``ChatOpenAI._convert_message_to_dict``
只映射已知字段，``additional_kwargs`` 里的未知键不进 wire format。
这条有测试盯着（``test_not_sent_back``），因为它是整个方案的支点 ——
一旦上游改变行为，thinking 就会悄悄开始烧 token。

chunk 上的形态: 增量, 不是累积
=============================

**这一条踩过坑, 而且踩得很隐蔽。**

现象 (2026-11 实测, ``workbuddycn-deepseek-v4.1-flash``):

.. code-block:: text

    流式 thinking 总长度: 66
    历史 reasoning 总长度: 121
    -> 用户看到: 回答过程中思考过程要么不完整、要么完全不显示;
       刷新页面后却是完整的。

原因: 早期实现**假设 chunk 上的 ``reasoning_content`` 是累积的**
(每个 chunk 带从头到现在的全文), 于是按差量发:

.. code-block:: python

    if full.startswith(prev) and len(full) > len(prev):
        yield full[len(prev):]

但这个代理发的是**增量** —— 每个 chunk 只带自己那一段:

.. code-block:: text

    chunk 1: len=60  'The user asks in Chinese: ...'
    chunk 2: len=62  ' Simple answer.\n\nWait — is there a test angle? ...'
    chunk 3: len=61  ' "1. test 2. bash" is vague. ...'
    chunk 4: len=22  ' one sentence Chinese.'

第二个 chunk 不以第一个开头 → 前缀条件不成立 → **整段被丢掉**。
只有第一段发得出去, 所以前端只看到 66 字符。

为什么以前会以为它是累积的
==========================

因为 LangChain 的 chunk 合并 (``merge_dicts``) 对字符串是**拼接**::

    merged["reasoning_content"] += right_v

所以最终的 ``AIMessage`` 上是完整文本。看起来像「累积」, 其实那是
**合并之后**的形态, 不是单个 chunk 的形态。

两条路径的形态对照
==================

.. code-block:: text

    单个 chunk:  增量   (只带自己那段)
    最终消息:    拼接   (merge_dicts 把所有 chunk 加起来)

搞混这两个就等于用错了算法。

那累积型代理怎么办
==================

**不用管。** 因为累积型在**历史路径上同样是错的**:

.. code-block:: text

    累积型 chunk: ['A', 'AB', 'ABC']
    拼接后:       'A' + 'AB' + 'ABC' = 'AABABC'   # 垃圾
    增量型 chunk: ['AAA', 'BBB', 'CCC']
    拼接后:       'AAABBBCCC'                    # 正确

历史路径由 LangChain 的合并逻辑决定, 我们改不了。要让累积型也正确,
只能在**模型层**把累积值转成增量 —— 那需要知道每轮的 completion id,
而且会把复杂度推到不该在的地方。

实测这个代理是增量型, 所以按增量处理即可。若将来换成累积型代理,
症状会重新出现 (流式重复显示 N 次), 那时再在模型层做归一化。
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_openai import ChatOpenAI

#: 代理在响应里放思考过程的字段名。
#:
#: 不走标准 —— 这是 DeepSeek / vLLM 系的约定。OpenAI 官方用
#: ``reasoning.summary``（Responses API），本项目走的是 Chat Completions，
#: 所以按这个字段名取。取不到就什么都不做，不影响正常回答。
REASONING_KEY = "reasoning_content"


def attach_reasoning(message: Any, raw: dict) -> None:
    """把 ``raw`` 里的思考过程挂到 ``message.additional_kwargs``。

    Args:
        message: ``AIMessage`` 或 ``AIMessageChunk``。
        raw: 原始响应里的 ``message`` / ``delta`` dict。

    没有该字段时静默返回 —— 关掉 ``reasoning_effort`` 后本来就没有，
    那不是错误。
    """
    text = raw.get(REASONING_KEY)
    if not text or not isinstance(text, str):
        return
    if not isinstance(message.additional_kwargs, dict):
        return

    # 流式下每个 chunk 是**新对象**, ``additional_kwargs`` 也是新 dict,
    # 所以这里直接覆盖 —— 拼接由 LangChain 的 merge_dicts 负责
    # (它对字符串是 ``+=``)。
    #
    # 不要在这里自己累加: 那样得到的不是「这一轮的完整思考」, 而是
    # 「每个 chunk 各自的思考」—— 数值上恰好一样, 但语义上不对,
    # 而且会让人以为 chunk 上是累积形态。
    message.additional_kwargs[REASONING_KEY] = text


class StoringChatOpenAI(ChatOpenAI):
    """``ChatOpenAI`` 的子类，保留 ``reasoning_content``。"""

    def _create_chat_result(self, response, generation_info=None):
        """非流式：从原始 dict 里捞 thinking。

        调用父类后再补 —— 父类负责把 ``content`` / ``tool_calls`` 等
        正常字段建好，这里只加一个父类不认识的字段。
        """
        result = super()._create_chat_result(response, generation_info)

        try:
            raw = response if isinstance(response, dict) else response.model_dump(warnings=False)
            choices = raw.get("choices") or []
            for i, gen in enumerate(result.generations):
                if i >= len(choices):
                    break
                attach_reasoning(gen.message, choices[i].get("message") or {})
        except Exception:  # noqa: BLE001 - 附加信息失败不该让请求失败
            pass

        return result

    def _convert_chunk_to_generation_chunk(
        self, chunk, default_chunk_class, base_generation_info
    ):
        """流式：把每个 chunk 的 ``delta.reasoning_content`` 挂上去。

        每个 chunk 挂**自己那一段**（增量）。拼接成完整思考是 LangChain
        的事 —— 见模块文档「chunk 上的形态: 增量, 不是累积」。
        """
        gen = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if gen is None:
            return None

        try:
            choices = (chunk.get("choices") or []) or (
                chunk.get("chunk", {}).get("choices") or []
            )
            if choices:
                attach_reasoning(gen.message, choices[0].get("delta") or {})
        except Exception:  # noqa: BLE001
            pass

        return gen


def reasoning_of(message: Any) -> str:
    """取一条消息的思考过程（没有则空串）。"""
    if not isinstance(message, AIMessage):
        return ""
    val = (message.additional_kwargs or {}).get(REASONING_KEY)
    return val if isinstance(val, str) else ""


class ReasoningDelta:
    """把 chunk 上的思考过程转成流式增量。

    chunk 上的 ``reasoning_content`` 是**增量**（每个 chunk 只带自己
    那一段）—— 见模块文档。所以这里的算法就是「直接发」。

    但不能**无条件**直接发
    ======================

    有两种情况会发重复:

    - 代理重发同样的内容 (某些代理在 tool_call 前后会重发一次)
    - chunk 的形态其实是累积型 (少见, 但不是不可能)

    所以要挡一下「跟已发内容完全相同」的那一种。这挡不掉「累积型」
    (它的值一直在变), 但挡掉重复足够。

    为什么不按差量发 (老做法)
    ==========================

    老做法假设 chunk 是累积的, 于是算 ``full[len(prev):]``。遇到增量型
    chunk 时前缀条件不成立 → **整段丢弃** → 前端只看到第一段 thinking。
    这就是「回答过程中思考过程不完整」的直接原因。

    为什么不用「取最长值」
    ====================

    那样在累积型下能拼对, 但增量型下会把**整段历史**反复发出去 ——
    前端显示成 N 遍重复。

    跨轮次
    ======

    **每个 agent 回合**用一个独立的实例。思考过程是「这一轮」的 ——
    下一轮的 thinking 不该跟这一轮的接在一起。共用一个实例的话,
    第二轮的第一段可能被当成「重复」而丢掉, 表现为「只有第一轮有
    思考过程」。
    """

    def __init__(self) -> None:
        self._seen: str = ""

    def delta(self, text: str) -> str:
        """算出应该发出去的那一段。

        Args:
            text: chunk 上的思考过程（增量形态）。

        Returns:
            要发给前端的增量。空串表示这一段不用发。
        """
        if not text:
            return ""

        # 完全跟已发内容一样 -> 不重复发
        #
        # 只挡「完全相同」这一种, 不挡「包含」——
        # 增量型 chunk 的内容可能跟之前某段重复 (模型反复说同一句),
        # 那也是真实内容, 挡掉就丢信息了。
        if text == self._seen:
            return ""

        self._seen += text
        return text

    def reset(self) -> None:
        """清空已发状态（换了一个 agent 回合时调用）。"""
        self._seen = ""


__all__ = [
    "REASONING_KEY",
    "ReasoningDelta",
    "StoringChatOpenAI",
    "attach_reasoning",
    "reasoning_of",
]
