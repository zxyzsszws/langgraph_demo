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

    # 流式下每个 chunk 只带一小段, 累积到同一个键上。
    if isinstance(message, AIMessageChunk):
        prev = message.additional_kwargs.get(REASONING_KEY, "")
        message.additional_kwargs[REASONING_KEY] = (prev or "") + text
    else:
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
        """流式：每个 chunk 的 ``delta.reasoning_content`` 累积起来。"""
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


__all__ = ["REASONING_KEY", "StoringChatOpenAI", "attach_reasoning", "reasoning_of"]
