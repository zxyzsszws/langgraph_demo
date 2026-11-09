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

    def test_chunk_holds_only_its_own_segment(self):
        """流式 chunk 上挂的是**自己那一段** (增量), 不是累积。

        实测 (2026-11, workbuddycn-deepseek-v4.1-flash): 4 个 chunk 的
        长度分别是 60 / 62 / 61 / 22, 且第二个**不以第一个开头** ——
        明确是增量形态。

        拼接成完整思考是 LangChain 的事 (``merge_dicts`` 对 str 做
        ``+=``), 不是这里的职责。

        踩过的坑: 早期实现在这里自己累加, 于是**同一个** chunk 对象
        上反复 attach 会变成 "AAA" -> "AAABBB"。看起来像「累积形态」,
        实际上真实运行时里每个 chunk 都是**新对象**、新 dict, 那个
        累加分支从来没生效过 —— 正是这个误解, 让上层按「累积型」
        去算差量, 结果把后面几段全丢了。
        """
        from langchain_core.messages import AIMessageChunk

        c1 = AIMessageChunk(content="")
        attach_reasoning(c1, {REASONING_KEY: "Let me "})
        attach_reasoning(c1, {REASONING_KEY: "think."})
        assert reasoning_of(c1) == "think."

    def test_two_chunks_hold_their_own_segments(self):
        """真实运行时的形态: 两个 chunk 各带各的, 合并后才是完整的。"""
        from langchain_core.messages import AIMessageChunk

        c1 = AIMessageChunk(content="")
        c2 = AIMessageChunk(content="")
        attach_reasoning(c1, {REASONING_KEY: "Let me "})
        attach_reasoning(c2, {REASONING_KEY: "think."})
        assert reasoning_of(c1) == "Let me "
        assert reasoning_of(c2) == "think."

        # LangChain 合并 chunk 时对字符串做 += -> 完整思考
        merged = c1 + c2
        assert reasoning_of(merged) == "Let me think."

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


# ---------------------------------------------------------------- 流式增量
class TestReasoningDelta:
    """思考过程的流式增量计算。

    问题
    ====

    早期实现**假设 chunk 上的 ``reasoning_content`` 是累积的**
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
    只有第一段发得出去。

    实测 (2026-11, workbuddycn-deepseek-v4.1-flash): 流式 thinking 66 字符,
    历史里的完整 reasoning 121 字符 —— 差的那 55 字符被前缀条件挡掉了。

    **用户看到的现象**: 模型回答过程中思考过程要么不完整、要么不显示;
    刷新页面后却是完整的 (刷新走历史路径, 不经过这里)。
    """

    def test_incremental_chunks_are_all_forwarded(self):
        """增量型: 每段都发出去, 拼起来等于全部。"""
        from anvil.config.reasoning import ReasoningDelta

        d = ReasoningDelta()
        parts = ["The user asks ", "for quicksort.", " One sentence."]
        out = [d.delta(p) for p in parts]
        assert "".join(out) == "".join(parts)

    def test_real_world_chunk_shapes(self):
        """实测抓到的四个 chunk 原样喂进去, 一段都不能丢。"""
        from anvil.config.reasoning import ReasoningDelta

        chunks = [
            "The user asks in Chinese: explain quicksort in one sentence.",
            " Simple answer.\n\nWait — is there a test angle? The instructi",
            ' "1. test 2. bash" is vague. Probably just answer.\n\nAnswer i',
            " one sentence Chinese.",
        ]
        d = ReasoningDelta()
        out = [d.delta(c) for c in chunks]
        assert all(out), "每个 chunk 都必须发出去"
        assert "".join(out) == "".join(chunks)

    def test_empty_is_ignored(self):
        from anvil.config.reasoning import ReasoningDelta

        d = ReasoningDelta()
        assert d.delta("") == ""

    def test_identical_repeat_is_not_duplicated(self):
        """完全相同的一段不该发两遍。"""
        from anvil.config.reasoning import ReasoningDelta

        d = ReasoningDelta()
        assert d.delta("same") == "same"
        assert d.delta("same") == ""

    def test_partial_overlap_is_kept(self):
        """内容有重叠但不完全相同 -> 保留 (那是真实内容)。"""
        from anvil.config.reasoning import ReasoningDelta

        d = ReasoningDelta()
        assert d.delta("the answer is 42") == "the answer is 42"
        assert d.delta("42") == "42"

    def test_reset_clears_state(self):
        """换回合时清空 —— 否则下一轮的 thinking 会被当成重复丢掉。"""
        from anvil.config.reasoning import ReasoningDelta

        d = ReasoningDelta()
        d.delta("first turn")
        d.reset()
        assert d.delta("second turn") == "second turn"

    def test_longer_chunk_is_not_sliced(self):
        """不能按差量切片。

        踩过的坑: 用「累积型」假设算 ``full[len(prev):]``,
        增量型的第二段 (50 字符) 比上一段 (10 字符) 长, 于是被切片成
        40 字符的垃圾 —— 前端冒出半截乱码。
        """
        from anvil.config.reasoning import ReasoningDelta

        d = ReasoningDelta()
        first = "short"
        second = "x" * 100
        out = [d.delta(first), d.delta(second)]
        assert out[1] == second
        assert "".join(out) == first + second


class TestStreamedReasoningMatchesHistory:
    """**流式发出去的 thinking 必须等于历史里的 reasoning**。

    这是用户能直接看到的契约: 回答过程中看到的思考过程, 刷新后应该
    一模一样。两者走的是完全不同的路径 ——
    流式走 ``ReasoningDelta``, 历史走 ``_convert`` —— 只有比对才能
    保证它们一致。
    """

    def _stream_and_history(self, chunk_reasoning: list[str]):
        """跑一遍假的 agent 流, 返回 (流式拼起来的, 历史里的)。

        历史路径要**忠实于真实运行时**: LangChain 把流式 chunk 合并成
        一条 ``AIMessage`` 时, ``additional_kwargs`` 里的字符串是
        **拼接**的 (``merge_dicts`` 对 str 做 ``+=``)。

        所以这里也用 chunk 相加来模拟 —— 用 ``add_messages`` 会得到
        「替换」而不是「拼接」, 那不是真实行为。
        """
        from anvil.api.messages import MessageService
        from langchain_core.messages import AIMessage, AIMessageChunk

        svc = object.__new__(MessageService)

        # --- 历史路径 (与真实运行时一致: chunk 相加) ---
        merged = AIMessageChunk(content="")
        for r in chunk_reasoning:
            merged = merged + AIMessageChunk(
                content="", additional_kwargs={REASONING_KEY: r}
            )
        hist = svc._convert(
            [AIMessage(content="answer", additional_kwargs=dict(merged.additional_kwargs))],
            {},
        )
        history_think = hist[0].reasoning if hist else ""

        # --- 流式路径 ---
        from anvil.config.reasoning import ReasoningDelta

        d = ReasoningDelta()
        streamed = "".join(d.delta(r) for r in chunk_reasoning)

        return streamed, history_think

    def test_incremental_shape_matches(self):
        streamed, history = self._stream_and_history(
            ["The user asks ", "for quicksort", " in one sentence"]
        )
        assert streamed == history
        assert streamed == "The user asks for quicksort in one sentence"

    def test_real_world_shape_matches(self):
        """实测抓到的 chunk 序列: 流式与历史必须一致。"""
        chunks = [
            "The user asks in Chinese: explain quicksort in one sentence.",
            " Simple answer.\n\nWait — is there a test angle? The instructi",
            ' "1. test 2. bash" is vague. Probably just answer.\n\nAnswer i',
            " one sentence Chinese.",
        ]
        streamed, history = self._stream_and_history(chunks)
        assert streamed == history
        assert streamed == "".join(chunks)

    def test_single_chunk_matches(self):
        streamed, history = self._stream_and_history(["all at once"])
        assert streamed == history


class TestThinkingAcrossTurns:
    """**每一轮都要有思考过程**。

    老实现用 ``think_seen["send"]`` 一个 key 存所有轮次已发的内容 ——
    第二轮的 thinking 会被当成「已经发过」而整段丢掉。

    表现: 第一轮有思考过程, 后面几轮全是空的。刷新页面倒是能看到
    (历史路径跟 ``think_seen`` 无关)。
    """

    def _service(self, tmp_path):
        from anvil.api.service import ApiService
        from anvil.store import SessionStore

        store = SessionStore.open(tmp_path / "sessions.db")
        svc = ApiService(store=store, cwd=str(tmp_path))
        return svc, store

    def test_each_turn_emits_its_own_thinking(self, tmp_path, monkeypatch):
        """两轮对话, 两轮都有 thinking。"""
        import asyncio

        from langchain_core.messages import AIMessageChunk

        svc, store = self._service(tmp_path)
        monkeypatch.setenv("ANVIL_HOME", str(tmp_path))

        # 每轮推两个 chunk —— 形态跟真实代理一致 (增量)。
        turns = [
            ["Turn one, part A ", "part B."],
            ["Turn two, part A ", "part B."],
        ]
        state = {"i": 0}

        class _FakeAgent:
            recursion_limit = 10

            def tool_scope(self):
                import contextlib

                return contextlib.nullcontext()

        class _FakeGraph:
            async def astream(self, payload, config=None, stream_mode=None,
                             context=None):
                idx = min(state["i"], len(turns) - 1)
                state["i"] += 1
                for r in turns[idx]:
                    yield ("messages", (
                        AIMessageChunk(
                            content="",
                            id="x",
                            additional_kwargs={REASONING_KEY: r},
                        ),
                        {},
                    ))
                yield ("messages", (
                    AIMessageChunk(content="answer", id="x"),
                    {},
                ))

        async def fake_get(thread_id, mode, model=None, workspace_id=""):
            return _FakeAgent(), _FakeGraph()

        svc.runner.get = fake_get  # type: ignore[assignment]

        ws_id = svc.create_workspace(str(tmp_path)).workspace_id
        session = svc.sessions.create_session(agent_profile="build", workspace_id=ws_id)
        tid = session.thread_id

        async def main():
            out = []
            for _ in range(2):
                think = ""
                async for ev in svc.messages.send(tid, "hi"):
                    if ev.type.value == "thinking":
                        think += ev.data.get("delta") or ""
                out.append(think)
            return out

        try:
            results = asyncio.run(main())
        finally:
            store.close()

        assert results[0] == "Turn one, part A part B."
        assert results[1] == "Turn two, part A part B."

    def test_reasoning_delta_instance_is_per_turn(self):
        """源码层面: 每个回合都新建一个 ReasoningDelta。

        这条是**结构**上的保证 —— 比行为测试更早发现问题。
        行为测试要跑完整的服务链路, 慢; 这条一眼能看出回归。
        """
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[1]
            / "anvil"
            / "api"
            / "messages.py"
        ).read_text(encoding="utf-8")

        # send() 和 btw() 各有一个 —— 且都在函数体内部 (不是模块级)。
        assert src.count("ReasoningDelta()") == 2, (
            "send() 和 btw() 各应有一个 ReasoningDelta 实例"
        )
        # 不能有模块级的共享实例
        assert "_SHARED_THINK" not in src
