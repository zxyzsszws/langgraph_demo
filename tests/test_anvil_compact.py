"""压缩的测试。

分三层测, 对应三个模块:

- :class:`TestBudget` —— 预算按窗口百分比缩放 (换成固定 token 就全错)
- :class:`TestPrompt` —— 提示词分段、模板校验、transcript 裁剪
- :class:`TestCompactor` —— 切分与失败路径 (注入假模型, 不打网络)
- :class:`TestCompactionApi` —— 存储与 HTTP 端到端

压缩的核心风险是**切错位置**: 起点错一位就是拿错的内容替换历史, 而且
不报错。所以切分逻辑测得最细。
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from anvil.compact.budget import Budget
from anvil.compact.compactor import Compactor, plan_split
from anvil.compact.prompt import (
    DEFAULT_KEEP_MESSAGES,
    LEGACY_MARKER,
    REQUIRED_HEADINGS,
    build_summary_prompt,
    checkpoint_message,
    matches_template,
    render_transcript,
    trim_transcript,
)
from anvil.compact.service import CompactionError


def arun(coro):
    """跑一个协程。

    项目里没装 pytest-asyncio (其它测试都用 ``asyncio.run``), 这里跟齐,
    免得为了几个用例多一个测试依赖。
    """
    import asyncio

    return asyncio.run(coro)

# --------------------------------------------------------------- 工具


def make_history(turns: int = 12, size: int = 200) -> list:
    """造一段有 user / assistant / tool 的完整历史。"""
    out: list = []
    for i in range(turns):
        out.append(HumanMessage(f"user question {i} " + "a" * size))
        out.append(AIMessage(f"assistant reply {i} " + "b" * size))
        out.append(
            ToolMessage(
                f"tool output {i} " + "c" * size,
                tool_call_id=f"call-{i}",
                name="bash",
            )
        )
    return out


GOOD_SUMMARY = """## Objective
- Implement the compaction feature.

## Requirements
- (none)

## Decisions
- (none)

## Work State
### Completed
- (none)

### Active
- writing tests

### Blocked
- (none)

## Next Move
1. run pytest

## Relevant Files
- `anvil/compact/`: the implementation

## Important Context
- (none)
"""


class FakeSummarizer:
    """记录调用次数与提示词的假模型。"""

    def __init__(self, replies: list[str] | None = None) -> None:
        self.replies = list(replies or [GOOD_SUMMARY])
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.replies:
            return GOOD_SUMMARY
        return self.replies.pop(0)


# --------------------------------------------------------------- 预算
class TestBudget:
    """"留多少"必须跟着窗口走。"""

    @pytest.mark.parametrize("window", [8_000, 32_000, 128_000, 200_000, 1_000_000])
    def test_all_budgets_scale_with_window(self, window: int) -> None:
        """每个预算都随窗口单调增长 —— 固定值做不到这一点。"""
        small = Budget(window)
        big = Budget(window * 2)
        assert big.keep_tokens >= small.keep_tokens
        assert big.transcript_tokens >= small.transcript_tokens
        assert big.threshold_tokens >= small.threshold_tokens

    def test_keep_is_a_fraction_not_a_constant(self) -> None:
        """大窗口下保留的必须远多于 15000 —— 否则就等于把窗口浪费掉。"""
        assert Budget(1_000_000).keep_tokens > 100_000
        # 小窗口下也不该超过窗口本身 (那会让压缩不生效)
        assert Budget(8_000).keep_tokens < 8_000

    def test_threshold_leaves_headroom(self) -> None:
        """阈值必须明显低于窗口 —— 贴着上限时连压缩请求都发不出去。"""
        for window in (8_000, 128_000, 200_000):
            b = Budget(window)
            assert b.threshold_tokens < window
            assert b.threshold_tokens > b.keep_tokens

    def test_minimums_protect_tiny_windows(self) -> None:
        """8k 窗口按 15% 只有 1200 token, 连一个文件都放不下。"""
        b = Budget(8_000)
        assert b.keep_tokens >= Budget.MIN_KEEP
        assert b.transcript_tokens >= Budget.MIN_TRANSCRIPT

    def test_overhead_is_subtracted_from_available(self) -> None:
        b = Budget(100_000, system_tokens=5_000, tools_tokens=3_000)
        assert b.overhead == 8_000
        assert b.available(50_000) == 100_000 - 8_000 - 50_000

    def test_available_never_negative(self) -> None:
        b = Budget(1_000, system_tokens=5_000)
        assert b.available(0) == 0

    def test_needs_compaction(self) -> None:
        b = Budget(100_000)
        assert not b.needs_compaction(b.threshold_tokens - 1)
        assert b.needs_compaction(b.threshold_tokens)

    def test_usage_ratio_bounded(self) -> None:
        b = Budget(100_000)
        assert b.usage_ratio(0) == 0.0
        assert b.usage_ratio(50_000) == 0.5
        # 超出窗口也封顶在 1.0 —— 前端画进度条不能溢出
        assert b.usage_ratio(500_000) == 1.0

    def test_to_dict_roundtrip(self) -> None:
        d = Budget(128_000).to_dict()
        assert d["window"] == 128_000
        assert set(d["ratios"]) == {"keep", "transcript", "threshold"}


# --------------------------------------------------------------- 提示词
class TestPrompt:
    def test_initial_prompt_has_all_sections(self) -> None:
        p = build_summary_prompt()
        assert "You MUST summarize the conversation above" in p
        assert "Summarize only what the user and the assistant said" in p
        assert "<template>" in p
        assert "Rules:" in p
        assert "Do not continue the task or call tools." in p
        assert "Return only the structured summary" in p

    def test_initial_prompt_omits_incremental_parts(self) -> None:
        p = build_summary_prompt()
        assert "Update the existing checkpoint" not in p
        assert "Newer history always takes precedence" not in p

    def test_incremental_prompt_updates_instead_of_rewriting(self) -> None:
        p = build_summary_prompt("## Objective\n- old work")
        assert "Update the existing checkpoint" in p
        # 复用首次压缩的规则段
        assert "Summarize only what the user and the assistant said" in p
        assert "Rules:" in p
        assert "Newer history always takes precedence" in p

    def test_incremental_prompt_asks_to_unwrap(self) -> None:
        """第二次压缩时对话里已经有 <conversation-checkpoint> 包装。"""
        p = build_summary_prompt("## Objective\n- old")
        assert "<recent-context>" in p
        assert "Do not reproduce" in p

    def test_legacy_checkpoint_gets_downgrade_note(self) -> None:
        p = build_summary_prompt(f"{LEGACY_MARKER}\n- lots of old detail")
        assert "earlier format" in p

    def test_new_format_checkpoint_no_downgrade_note(self) -> None:
        p = build_summary_prompt("## Objective\n- new format")
        assert "earlier format" not in p

    def test_template_headings_are_extracted(self) -> None:
        assert "## Objective" in REQUIRED_HEADINGS
        assert "### Completed" in REQUIRED_HEADINGS
        assert "### Blocked" in REQUIRED_HEADINGS
        assert "## Next Move" in REQUIRED_HEADINGS

    def test_matches_template_accepts_real_output(self) -> None:
        assert matches_template(GOOD_SUMMARY)

    def test_matches_template_rejects_prose(self) -> None:
        assert not matches_template("好的, 我总结一下: 用户想做压缩。")

    def test_matches_template_rejects_wrong_headings(self) -> None:
        assert not matches_template("## 总结\n- something")

    def test_matches_template_accepts_partial(self) -> None:
        """模板允许省略不适用的小节, 所以只命中一个标题就算通过。"""
        assert matches_template("## Objective\n- only this section")

    def test_matches_template_rejects_empty(self) -> None:
        assert not matches_template("")
        assert not matches_template("   ")


# --------------------------------------------------------------- transcript
class TestTranscript:
    def test_render_keeps_tool_results(self) -> None:
        """工具结果是"做过什么"的主要证据, 不能丢。"""
        text = render_transcript(make_history(1))
        assert "[User]" in text
        assert "[Assistant]" in text
        assert "[Tool result: bash]" in text

    def test_render_skips_empty_messages(self) -> None:
        text = render_transcript([HumanMessage(""), AIMessage("hi")])
        assert "[User]" not in text
        assert "hi" in text

    def test_trim_level_zero_when_small(self) -> None:
        text, level = trim_transcript(make_history(1), budget=1_000_000)
        assert level == 0
        assert "[Tool result: bash]" in text

    def test_trim_degrades_on_huge_input(self) -> None:
        """超大输入必须降档, 但不能降到最后只剩一句话。"""
        history = make_history(60, size=4_000)
        text, level = trim_transcript(history, budget=5_000)
        assert level >= 1, "远超预算时必须裁剪"
        assert len(text) > 0

    def test_trim_never_returns_empty_for_nonempty_input(self) -> None:
        """最新一条永不丢 —— 那是"现在在干什么"。"""
        history = make_history(30, size=2_000)
        text, _ = trim_transcript(history, budget=1)
        assert text.strip()

    def test_tighter_budget_gives_shorter_or_equal_transcript(self) -> None:
        history = make_history(20, size=500)
        loose, _ = trim_transcript(history, budget=100_000)
        tight, _ = trim_transcript(history, budget=2_000)
        assert len(tight) <= len(loose)

    def test_level_2_drops_tool_detail_first(self) -> None:
        """裁剪的优先级: 先牺牲工具结果, 保住对话本身。"""
        history = make_history(10, size=3_000)
        _, level = trim_transcript(history, budget=3_000)
        assert level >= 2


# --------------------------------------------------------------- 切分
class TestPlanSplit:
    """切错位置是压缩最危险的失败模式 —— 起点错一位就拿错内容替换历史。"""

    def test_empty_history(self) -> None:
        assert plan_split([], Budget(128_000)) == 0

    def test_short_history_keeps_everything(self) -> None:
        history = make_history(1)
        assert plan_split(history, Budget(128_000), DEFAULT_KEEP_MESSAGES) == 0

    def test_keeps_at_least_requested_count(self) -> None:
        history = make_history(30)
        keep_from = plan_split(history, Budget(128_000), keep_messages=6)
        assert len(history) - keep_from >= 6

    def test_keep_from_is_a_valid_index(self) -> None:
        history = make_history(20)
        for window in (8_000, 32_000, 128_000):
            for keep in (1, 6, 20):
                idx = plan_split(history, Budget(window), keep)
                assert 0 <= idx <= len(history)

    def test_budget_bounds_the_tail(self) -> None:
        """窗口很小时不能把整段历史都当尾部 —— 那就等于没压。"""
        history = make_history(40, size=2_000)
        keep_from = plan_split(history, Budget(8_000), keep_messages=2)
        assert keep_from > 0
        assert len(history) - keep_from < len(history)

    def test_larger_budget_keeps_more(self) -> None:
        history = make_history(40, size=1_000)
        small = plan_split(history, Budget(16_000), 4)
        big = plan_split(history, Budget(200_000), 4)
        assert big <= small, "预算越大, 保留得越多 (起点越靠前)"

    def test_never_returns_index_past_end(self) -> None:
        history = make_history(5)
        assert plan_split(history, Budget(8_000), 1000) <= len(history)


# --------------------------------------------------------------- Compactor
class TestCompactor:
    """"怎么压" —— 用假模型, 不碰网络。"""

    def make(self, replies: list[str] | None = None, window: int = 32_000):
        fake = FakeSummarizer(replies)
        c = Compactor(
            store=None,
            summarizer=fake,
            budget_for=lambda tid: Budget(window),
        )
        return c, fake

    def test_happy_path(self) -> None:
        c, fake = self.make()
        history = make_history(30, size=1_000)
        result = arun(c.compact("t1", history, keep_messages=4))

        assert result.summary.startswith("## Objective")
        assert result.old_messages > 0
        assert result.kept_messages >= 4
        assert result.old_messages + result.kept_messages == len(history)
        assert result.attempts == 1
        assert fake.prompts, "必须真的调用了模型"

    def test_keep_from_matches_split(self) -> None:
        """结果里的 keep_from 必须与实际切分一致 —— 存储靠它推进区间。"""
        c, _ = self.make()
        history = make_history(30, size=1_000)
        result = arun(c.compact("t1", history, keep_messages=4))
        expected = plan_split(history, Budget(32_000), 4)
        assert result.keep_from == expected

    def test_too_short_raises(self) -> None:
        c, _ = self.make()
        with pytest.raises(CompactionError) as exc:
            arun(c.compact("t1", make_history(1), keep_messages=6))
        assert exc.value.kind == "too_short"

    def test_empty_history_raises(self) -> None:
        c, _ = self.make()
        with pytest.raises(CompactionError):
            arun(c.compact("t1", [], keep_messages=6))

    def test_retries_once_on_bad_template(self) -> None:
        """第一次不合模板时追加纠正提示重试一次。"""
        c, fake = self.make(replies=["这是一段散文, 没有标题", GOOD_SUMMARY])
        result = arun(c.compact("t1", make_history(30, size=1_000), keep_messages=4))

        assert result.attempts == 2
        assert len(fake.prompts) == 2
        assert "did not fill in the required summary template" in fake.prompts[1]
        # 重试提示里要带上上一次的输出, 否则模型不知道错在哪
        assert "这是一段散文" in fake.prompts[1]

    def test_two_bad_attempts_raise(self) -> None:
        c, _ = self.make(replies=["散文一", "散文二"])
        with pytest.raises(CompactionError) as exc:
            arun(c.compact("t1", make_history(30, size=1_000), keep_messages=4))
        assert exc.value.kind == "bad_template"

    def test_empty_output_raises(self) -> None:
        c, _ = self.make(replies=["", ""])
        with pytest.raises(CompactionError) as exc:
            arun(c.compact("t1", make_history(30, size=1_000), keep_messages=4))
        assert exc.value.kind == "no_summary"

    def test_too_short_summary_raises(self) -> None:
        """只回一个标题等于什么都没总结, 拿它替换历史是丢数据。"""
        c, _ = self.make(replies=["## Objective", "## Objective"])
        with pytest.raises(CompactionError):
            arun(c.compact("t1", make_history(30, size=1_000), keep_messages=4))

    def test_model_error_is_wrapped(self) -> None:
        class Boom:
            async def __call__(self, prompt: str) -> str:
                raise RuntimeError("连接超时")

        c = Compactor(store=None, summarizer=Boom(), budget_for=lambda t: Budget(32_000))
        with pytest.raises(CompactionError) as exc:
            arun(c.compact("t1", make_history(30, size=1_000), keep_messages=4))
        assert exc.value.kind == "model_error"
        assert "连接超时" in str(exc.value)

    def test_incremental_uses_existing_summary(self) -> None:
        c, fake = self.make()
        arun(
            c.compact(
                "t1",
                make_history(30, size=1_000),
                existing="## Objective\n- old",
                keep_messages=4,
            )
        )
        assert "Update the existing checkpoint" in fake.prompts[0]
        assert "## Objective\n- old" not in fake.prompts[0], "旧摘要不该原样拼进提示词"

    def test_strips_wrapper_tags_from_output(self) -> None:
        wrapped = f"<summary>\n{GOOD_SUMMARY}\n</summary>"
        c, _ = self.make(replies=[wrapped])
        result = arun(c.compact("t1", make_history(30, size=1_000), keep_messages=4))
        assert "<summary>" not in result.summary
        assert result.summary.startswith("## Objective")

    def test_truncates_runaway_summary(self) -> None:
        from anvil.compact.compactor import MAX_SUMMARY_CHARS

        huge = "## Objective\n- x\n" + ("padding line\n" * 5000)
        c, _ = self.make(replies=[huge])
        result = arun(c.compact("t1", make_history(30, size=1_000), keep_messages=4))
        assert len(result.summary) <= MAX_SUMMARY_CHARS + 100
        assert "[summary truncated]" in result.summary

    def test_tokens_after_reflects_summary_plus_tail(self) -> None:
        c, _ = self.make()
        history = make_history(30, size=1_000)
        result = arun(c.compact("t1", history, keep_messages=4))
        assert result.tokens_after > 0
        assert result.tokens_after < result.tokens_before

    def test_native_not_supported(self) -> None:
        """走 OpenAI 兼容协议, 没有原生压缩接口。"""
        c = Compactor(store=None, summarizer=FakeSummarizer(), budget_for=lambda t: Budget(1000))
        assert c.native_supported() is False

    def test_trim_level_recorded(self) -> None:
        c, _ = self.make(window=8_000)
        result = arun(c.compact("t1", make_history(30, size=2_000), keep_messages=2))
        assert "trim_level" in result.extra


# --------------------------------------------------------------- 注入格式
class TestCheckpointMessage:
    def test_wraps_with_tags(self) -> None:
        text = checkpoint_message("## Objective\n- x")
        assert text.startswith("<conversation-checkpoint>")
        assert text.endswith("</conversation-checkpoint>")
        assert "<summary>" in text

    def test_carries_the_no_new_instructions_warning(self) -> None:
        """摘要里有祈使句。不标注的话模型会当成用户刚下的新指令。"""
        text = checkpoint_message("## Next Move\n1. 继续实现 X")
        assert "not as new instructions" in text

    def test_includes_recent_context(self) -> None:
        text = checkpoint_message("## Objective\n- x", "[User]: hi\n\n[Assistant]: hello")
        assert "<recent-context>" in text
        assert "[User]: hi" in text

    def test_omits_empty_recent_block(self) -> None:
        text = checkpoint_message("## Objective\n- x", "")
        assert "<recent-context>" not in text


# --------------------------------------------------------------- 存储 + API
class TestCompactionApi:
    """端到端: 存储写入、区间推进、撤销、HTTP 路由。"""

    @pytest.fixture()
    def svc(self, tmp_path):
        from anvil.api.service import ApiService
        from anvil.store import SessionStore

        store = SessionStore.open(tmp_path / "compact.db")
        service = ApiService(store=store, cwd=str(tmp_path))
        yield service
        service.close()

    @pytest.fixture()
    def session(self, svc, tmp_path):
        root = tmp_path / "ws"
        root.mkdir(exist_ok=True)
        ws = svc.create_workspace(str(root))
        return svc.create_session(workspace_id=ws.workspace_id)

    def test_set_and_get_compaction(self, svc, session) -> None:
        store = svc.store
        store.set_compaction(session.thread_id, "## Objective\n- x", 7, model="m")

        data = store.get_compaction(session.thread_id)
        assert data["summary"] == "## Objective\n- x"
        assert data["keep_from"] == 7
        assert data["model"] == "m"

    def test_compaction_advances_context_start(self, svc, session) -> None:
        """摘要与区间必须一起写 —— 分开会出现半成品状态。"""
        svc.store.set_compaction(session.thread_id, "## Objective\n- x", 5)
        info = svc.get_session(session.thread_id)
        assert info.context_start == 5
        assert info.context_end == -1

    def test_clear_compaction_restores_full_history(self, svc, session) -> None:
        svc.store.set_compaction(session.thread_id, "## Objective\n- x", 9)
        assert svc.store.clear_compaction(session.thread_id) is True

        assert svc.store.get_compaction(session.thread_id) is None
        info = svc.get_session(session.thread_id)
        assert info.context_start == 0
        assert info.context_end == -1

    def test_compaction_state_endpoint(self, svc, session) -> None:
        state = svc.compaction_state(session.thread_id)
        assert state["compacted"] is False
        assert state["summary"] == ""
        assert state["budget"]["window"] > 0
        assert "threshold_tokens" in state["budget"]

    def test_compaction_state_after_set(self, svc, session) -> None:
        svc.store.set_compaction(session.thread_id, "## Objective\n- x", 3)
        state = svc.compaction_state(session.thread_id)
        assert state["compacted"] is True
        assert state["keep_from"] == 3

    def test_undo_compaction(self, svc, session) -> None:
        svc.store.set_compaction(session.thread_id, "## Objective\n- x", 4)
        out = svc.undo_compaction(session.thread_id)
        assert out["restored"] is True
        assert svc.store.get_compaction(session.thread_id) is None

    def test_compaction_state_unknown_session(self, svc) -> None:
        from anvil.api.errors import ApiError

        with pytest.raises(ApiError):
            svc.compaction_state("20260101-nope")

    def test_budget_follows_session_model(self, svc, session) -> None:
        """换模型 → 换窗口 → 换预算。缓存住就会按旧窗口算。"""
        a = svc.compaction_state(session.thread_id)["budget"]["window"]
        assert a > 0

        # 直接给当前模型声明一个大窗口, 验证预算真的会跟着重算
        svc.settings.user_settings = {
            "models": [{"id": svc.settings.chat_model_name, "contextWindow": 400_000}]
        }
        b = svc.compaction_state(session.thread_id)["budget"]["window"]
        assert b == 400_000
        assert b != a

    def test_window_for_uses_per_model_override(self, tmp_path) -> None:
        from anvil.config import Settings

        s = Settings()
        s.user_settings = {
            "models": [
                {"id": "big", "contextWindow": 500_000},
                {"id": "small", "contextWindow": 8_000},
            ]
        }
        assert s.window_for("big") == 500_000
        assert s.window_for("small") == 8_000
        # 没声明的模型退回全局
        assert s.window_for("unknown") == s.context_window


# --------------------------------------------------------------- HTTP
class TestCompactRoutes:
    @pytest.fixture()
    def client(self, tmp_path):
        from fastapi.testclient import TestClient

        from anvil.api.service import ApiService
        from anvil.server.app import create_app
        from anvil.store import SessionStore

        store = SessionStore.open(tmp_path / "routes.db")
        service = ApiService(store=store, cwd=str(tmp_path))
        with TestClient(create_app(service)) as c:
            c.api_service = service
            yield c
        service.close()

    @pytest.fixture()
    def sid(self, client, tmp_path):
        root = tmp_path / "ws"
        root.mkdir(exist_ok=True)
        ws = client.api_service.create_workspace(str(root))
        return client.api_service.create_session(workspace_id=ws.workspace_id).thread_id

    def test_get_compaction(self, client, sid) -> None:
        r = client.get(f"/api/sessions/{sid}/compact")
        assert r.status_code == 200
        body = r.json()
        assert body["compacted"] is False
        assert "budget" in body

    def test_compact_empty_session_is_400(self, client, sid) -> None:
        """历史太短 → 400, 不是 500。"""
        r = client.post(f"/api/sessions/{sid}/compact", json={})
        assert r.status_code == 400
        assert "error" in r.json()

    def test_compact_unknown_session_is_404(self, client) -> None:
        r = client.post("/api/sessions/20260101-zzzz/compact", json={})
        assert r.status_code == 404

    def test_bad_keep_messages_is_400(self, client, sid) -> None:
        r = client.post(f"/api/sessions/{sid}/compact", json={"keep_messages": "abc"})
        assert r.status_code == 400

    def test_delete_undoes_compaction(self, client, sid) -> None:
        client.api_service.store.set_compaction(sid, "## Objective\n- x", 3)
        r = client.delete(f"/api/sessions/{sid}/compact")
        assert r.status_code in (200, 204)
        assert client.api_service.store.get_compaction(sid) is None


# --------------------------------------------------------------- 命令
class TestCompactCommand:
    """/compact 的参数解析与错误分支。"""

    def make_ctx(self, svc=None, thread_id="t1"):
        from anvil.commands.base import CommandContext

        return CommandContext(cwd=".", model="m", thread_id=thread_id, compactor=svc)

    def test_reports_missing_compactor(self) -> None:
        from anvil.commands.compact import CompactCommand

        result = arun(CompactCommand().execute("", self.make_ctx(None)))
        assert not result.success
        assert "不支持压缩" in result.message

    def test_reports_missing_session(self) -> None:
        from anvil.commands.compact import CompactCommand

        result = arun(CompactCommand().execute("", self.make_ctx(object(), thread_id="")))
        assert not result.success
        assert "没有绑定会话" in result.message

    def test_undo_without_record(self, tmp_path) -> None:
        from anvil.commands.compact import CompactCommand
        from anvil.compact import CompactionService
        from anvil.store import SessionStore

        store = SessionStore.open(tmp_path / "c.db")
        try:
            svc = CompactionService(store)
            result = arun(CompactCommand().execute("--undo", self.make_ctx(svc)))
            assert not result.success
            assert "没有可撤销" in result.message
        finally:
            store.close()

    def test_parse_flags(self) -> None:
        from anvil.commands.compact import CompactCommand

        parse = CompactCommand._parse
        assert parse("") == (False, False, None)
        assert parse("--undo") == (True, False, None)
        assert parse("--status") == (False, True, None)
        assert parse("--keep 10") == (False, False, 10)
        assert parse("--keep=12") == (False, False, 12)
        assert parse("-k 3") == (False, False, 3)

    def test_registered_in_default_registry(self) -> None:
        from anvil.commands import default_registry

        assert "compact" in default_registry().names()


# --------------------------------------------------------------- 中间件注入
class TestCheckpointMiddleware:
    """摘要必须每次模型调用都注入, 但从不落盘。"""

    def make_request(self, messages):
        from langchain.agents.middleware.types import ModelRequest
        from langchain_core.messages import SystemMessage

        return ModelRequest(
            model=None,
            messages=[SystemMessage("you are anvil")] + messages,
        )

    def test_injects_after_system_message(self) -> None:
        from anvil.middleware.checkpoint import CheckpointMiddleware

        mw = CheckpointMiddleware(lambda: "<conversation-checkpoint>SUM</conversation-checkpoint>")
        req = self.make_request([HumanMessage("hi")])
        out = mw._inject(req)

        assert out.messages[0].content == "you are anvil"
        assert "SUM" in out.messages[1].content
        assert out.messages[2].content == "hi"

    def test_no_summary_leaves_request_untouched(self) -> None:
        from anvil.middleware.checkpoint import CheckpointMiddleware

        mw = CheckpointMiddleware(lambda: None)
        req = self.make_request([HumanMessage("hi")])
        assert mw._inject(req) is req

    def test_provider_error_does_not_break_the_turn(self) -> None:
        """读摘要失败不能挡住对话。"""
        from anvil.middleware.checkpoint import CheckpointMiddleware

        def boom():
            raise RuntimeError("db gone")

        mw = CheckpointMiddleware(boom)
        req = self.make_request([HumanMessage("hi")])
        assert mw._inject(req) is req

    def test_does_not_inject_twice(self) -> None:
        """模型调用可能被包几层, 重复注入会让摘要占两份 token。"""
        from anvil.middleware.checkpoint import CheckpointMiddleware

        mw = CheckpointMiddleware(lambda: "<conversation-checkpoint>SUM</conversation-checkpoint>")
        once = mw._inject(self.make_request([HumanMessage("hi")]))
        twice = mw._inject(once)

        count = sum(
            1 for m in twice.messages if "<conversation-checkpoint>" in str(m.content)
        )
        assert count == 1

    def test_injected_message_is_user_role(self) -> None:
        """不用 system: 摘要里大量是用户的要求, 混进 system 会变味。"""
        from anvil.middleware.checkpoint import CheckpointMiddleware

        mw = CheckpointMiddleware(lambda: "SUM")
        out = mw._inject(self.make_request([HumanMessage("hi")]))
        assert type(out.messages[1]).__name__ == "HumanMessage"

    def test_default_middleware_puts_it_outermost(self) -> None:
        """必须最先生效 —— 否则 dump_context 打印的和实际发出的不一致。"""
        from anvil.middleware import default_middleware

        mw = default_middleware(include_context=True, checkpoint=lambda: "SUM")
        assert type(mw[0]).__name__ == "CheckpointMiddleware"
