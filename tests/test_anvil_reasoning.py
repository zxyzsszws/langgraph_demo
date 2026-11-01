"""思考过程（reasoning / thinking）的测试。

需求只有一条，但它有个非常容易踩反的支点:

    **要能看到 thinking, 但不能让它进入下一轮的 context。**

这句话拆开来是三个必须同时成立的事实:

1. 模型返回的 ``reasoning_content`` 被**保留**下来（否则前端看不到）
2. 它被**存进 checkpoint**（否则刷新就没了）
3. 它**不进入**发回模型的 prompt（否则用户的目的落空, 还白烧 token）

第 3 条最容易做错 —— 顺手把 thinking 拼进 ``content`` 就全完了:
模型会把上一轮的思考当成自己说过的话, 而且每一轮都在累积。

实测的字段事实（见 ``anvil/config/reasoning.py`` 的说明）:

- 代理只认 ``reasoning_effort``。``{"thinking": {...}}`` /
  ``{"enable_thinking": true}`` / ``{"thinking": true}`` 都返回 200,
  但 ``completion_thinking_tokens: 0``, 且响应里没有 ``reasoning_content``。
- LangChain ``ChatOpenAI`` **丢弃**这个字段, 必须自己从原始 dict 里捞。
"""

from __future__ import annotations

import pytest

from anvil.config.reasoning import (
    REASONING_KEY,
    StoringChatOpenAI,
    attach_reasoning,
    reasoning_of,
)


# ---------------------------------------------------------------- 抓取
class TestAttachReasoning:
    def test_attaches_to_message(self):
        from langchain_core.messages import AIMessage

        m = AIMessage(content="391")
        attach_reasoning(m, {REASONING_KEY: "17*23=391, easy."})
        assert reasoning_of(m) == "17*23=391, easy."

    def test_missing_field_is_silent(self):
        """没开 reasoning_effort 时本来就没有, 那不是错误。"""
        from langchain_core.messages import AIMessage

        m = AIMessage(content="391")
        attach_reasoning(m, {})
        assert reasoning_of(m) == ""

    def test_empty_string_is_silent(self):
        from langchain_core.messages import AIMessage

        m = AIMessage(content="391")
        attach_reasoning(m, {REASONING_KEY: ""})
        assert reasoning_of(m) == ""

    def test_non_string_is_ignored(self):
        """类型不对就跳过 —— 附加信息不该让请求失败。"""
        from langchain_core.messages import AIMessage

        m = AIMessage(content="391")
        attach_reasoning(m, {REASONING_KEY: {"weird": "shape"}})
        assert reasoning_of(m) == ""

    def test_chunks_accumulate(self):
        """流式 chunk 上挂的是**增量**, 要拼起来。

        实测: 代理把整段思考放在**第一个** chunk, 后面全是空。但别的
        代理可能是逐 token 的, 所以按累积处理。
        """
        from langchain_core.messages import AIMessageChunk

        c1 = AIMessageChunk(content="")
        attach_reasoning(c1, {REASONING_KEY: "Let me "})
        attach_reasoning(c1, {REASONING_KEY: "think."})
        assert reasoning_of(c1) == "Let me think."

    def test_full_message_replaces_not_appends(self):
        """非流式消息是覆盖 —— 它只有一份完整的思考。"""
        from langchain_core.messages import AIMessage

        m = AIMessage(content="x")
        attach_reasoning(m, {REASONING_KEY: "first"})
        attach_reasoning(m, {REASONING_KEY: "second"})
        assert reasoning_of(m) == "second"

    def test_non_ai_message_has_none(self):
        from langchain_core.messages import HumanMessage

        assert reasoning_of(HumanMessage(content="hi")) == ""


# ---------------------------------------------------------------- 关键契约
class TestNotSentBack:
    """**整个方案的支点**: thinking 不能进入下一轮的 wire format。

    一旦上游 ``ChatOpenAI`` 开始透传 ``additional_kwargs`` 里的未知键,
    thinking 就会悄悄变成 context 的一部分 —— 模型会看到自己上一轮的
    思考, 每轮都在累积, token 成本还会翻倍。而且不会报错, 只是"变贵了"。

    所以这条必须有测试盯着, 不能只写在注释里。
    """

    def _model(self):
        from anvil.config import Settings, create_chat_model

        return create_chat_model(Settings())

    def test_additional_kwargs_are_not_in_wire_messages(self):
        from langchain_core.messages import AIMessage, HumanMessage

        m = self._model()
        msgs = [
            HumanMessage(content="hi"),
            AIMessage(
                content="hello",
                additional_kwargs={REASONING_KEY: "SECRET_THINKING_MARKER"},
            ),
            HumanMessage(content="what did I say?"),
        ]
        payload = m._get_request_payload(msgs)
        import json

        wire = json.dumps(payload, ensure_ascii=False)
        assert "SECRET_THINKING_MARKER" not in wire
        assert REASONING_KEY not in wire

    def test_wire_message_only_has_content_and_role(self):
        """确认它确实被映射成了最朴素的形状。"""
        from langchain_core.messages import AIMessage

        m = self._model()
        payload = m._get_request_payload(
            [AIMessage(content="hi", additional_kwargs={REASONING_KEY: "x"})]
        )
        msg = payload["messages"][0]
        assert msg["content"] == "hi"
        assert msg["role"] == "assistant"
        assert REASONING_KEY not in msg


# ---------------------------------------------------------------- 配置
class TestSettings:
    def test_default_is_off(self):
        """默认请求 thinking。

        **已推翻** 「默认关闭」这个决定。原来的理由是多花 token、首字延迟
        变长，但那笔账算错了:

        - 代价: 实测一道简单算术题多 42-50 个 thinking token。
        - 收益: 能看到模型在想什么。

        真正的代价是**功能隐形**: 默认关闭且没有任何界面开关, 用户不读
        代码就不知道有这个能力, 于是前端永远看不到思考块, 只能怀疑
        "显示坏了"。实测就发生过这件事。
        """
        from anvil.config import Settings

        assert Settings().reasoning_effort == "medium"

    def test_can_be_turned_off_explicitly(self):
        """空串是合法的“关闭”，不是“未设”。

        没有这条区分的话，用户在 settings.json 里写空串会被当成未设，
        又落回默认值 —— 明确要求关掉却被静默重新打开。
        """
        from anvil.config import Settings

        assert Settings(reasoning_effort="").reasoning_effort == ""

    def test_default_stores_when_present(self):
        """即使没开, 存下来的开关也是开的 —— 代理自己返回时也能显示。"""
        from anvil.config import Settings

        assert Settings().store_reasoning is True

    def test_effort_goes_into_extra_body(self):
        """``ChatOpenAI`` 没有一等参数, 只能走 ``extra_body``。"""
        from anvil.config import Settings, create_chat_model

        m = create_chat_model(Settings(reasoning_effort="high"))
        assert m.extra_body == {"reasoning_effort": "high"}

    def test_off_means_no_extra_body(self):
        from anvil.config import Settings, create_chat_model

        m = create_chat_model(Settings(reasoning_effort=""))
        assert not getattr(m, "extra_body", None)

    def test_model_class_is_the_storing_variant(self):
        """工厂必须产出子类, 否则 thinking 会被 LangChain 丢掉。"""
        from anvil.config import Settings, create_chat_model

        assert isinstance(create_chat_model(Settings()), StoringChatOpenAI)

    def test_env_var_can_enable(self, monkeypatch):
        from anvil.config import Settings

        monkeypatch.setenv("ANVIL_REASONING_EFFORT", "medium")
        assert Settings().reasoning_effort == "medium"


# ---------------------------------------------------------------- 对外模型
class TestMessageOut:
    def test_reasoning_is_exported(self):
        from anvil.api.models import MessageOut, MessageRole

        m = MessageOut(
            id="m1",
            role=MessageRole.ASSISTANT,
            content="391",
            reasoning="17*23 = 391",
        )
        d = m.to_dict()
        assert d["reasoning"] == "17*23 = 391"

    def test_empty_reasoning_is_omitted(self):
        """没有 thinking 时不发这个键 —— 前端就不用判空。"""
        from anvil.api.models import MessageOut, MessageRole

        d = MessageOut(id="m1", role=MessageRole.ASSISTANT, content="391").to_dict()
        assert "reasoning" not in d

    def test_event_type_exists(self):
        """``thinking`` 与 ``token`` 分开: 前端要分开放(折叠/展开)。"""
        from anvil.api.models import EventType

        assert EventType.THINKING == "thinking"

    def test_thinking_event_shape(self):
        from anvil.api.models import Event

        e = Event.thinking("msg-1", "let me think")
        assert e.type.value == "thinking"
        assert e.data["id"] == "msg-1"
        assert e.data["delta"] == "let me think"


# ---------------------------------------------------------------- 历史转换
class TestHistoryConversion:
    def test_convert_carries_reasoning(self):
        """``_convert`` 要把 additional_kwargs 里的 thinking 带出来。"""
        from anvil.api.models import MessageRole
        from anvil.api.messages import MessageService
        from langchain_core.messages import AIMessage, HumanMessage

        svc = object.__new__(MessageService)
        out = svc._convert(
            [
                HumanMessage(content="17*23?"),
                AIMessage(
                    content="391",
                    additional_kwargs={REASONING_KEY: "17 times 23 is 391"},
                ),
            ],
            {},
        )
        assert out[1].role == MessageRole.ASSISTANT
        assert out[1].content == "391"
        assert out[1].reasoning == "17 times 23 is 391"

    def test_reasoning_without_content_still_shows(self):
        """只有 thinking、没有正文的消息也要出现。

        工具调用的那一轮常常是这样: 模型想了一段, 然后直接调工具,
        content 是空串。丢掉它等于丢掉那轮的思考。
        """
        from anvil.api.messages import MessageService
        from langchain_core.messages import AIMessage

        svc = object.__new__(MessageService)
        out = svc._convert(
            [AIMessage(content="", additional_kwargs={REASONING_KEY: "I should read the file"})],
            {},
        )
        assert len(out) == 1
        assert out[0].reasoning == "I should read the file"
