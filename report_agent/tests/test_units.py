"""离线单元测试: 只测纯逻辑, 不需要网络/真实 LLM。"""

from __future__ import annotations

import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from report_agent.config import (
    RobustSearchRetriever,
    SearchHit,
    Settings,
    _looks_relevant,
    build_dependencies,
    build_search_retriever,
)
from report_agent.nodes import _extract_urls, _notes_to_markdown
from report_agent.schemas import ResearchPlan, SectionPlan


# ------------------------------------------------------------------ 配置
def test_settings_defaults_match_readme():
    s = Settings()
    assert s.openai_api_url == "http://127.0.0.1:3065/v1"
    assert s.chat_model_name == "workbuddycn-deepseek-v4.1-flash"
    assert s.max_revisions == 2


def test_settings_env_override(monkeypatch):
    monkeypatch.setenv("REPORT_CHAT_MODEL", "env-model")
    monkeypatch.setenv("REPORT_MAX_REVISIONS", "5")
    monkeypatch.setenv("REPORT_OPENAI_API_URL", "http://example/v1")

    s = Settings()
    assert s.chat_model_name == "env-model"
    assert s.max_revisions == 5
    assert s.openai_api_url == "http://example/v1"


def test_writer_model_falls_back_to_chat_model():
    assert Settings(chat_model_name="main").writer_model == "main"
    assert (
        Settings(chat_model_name="main", writer_model_name="writer").writer_model
        == "writer"
    )


# ------------------------------------------------------------ 相关性判断
def test_relevance_rejects_generic_results():
    generic = [
        SearchHit("中华人民共和国_百度百科", "https://baike.baidu.com/x", "中国成立于1949年")
    ]
    assert _looks_relevant("中国AI大模型 市场规模", generic) is False


def test_relevance_accepts_matching_results():
    good = [
        SearchHit(
            "2025中国AI大模型市场规模",
            "https://x/1",
            "2025年中国AI大模型市场规模达到495亿元",
        )
    ]
    assert _looks_relevant("中国AI大模型 市场规模", good) is True


def test_relevance_empty_is_false():
    assert _looks_relevant("任何查询", []) is False


# ---------------------------------------------------------------- 搜索器
class _StubRetriever(RobustSearchRetriever):
    """把 provider 换掉, 只验证调度/缓存/deadline 逻辑。"""

    def __init__(self, providers, **kwargs):
        kwargs.setdefault("deadline", 2)
        kwargs.setdefault("max_concurrency", 2)
        # 单测不能发真实网络请求 —— 预热会污染 deadline 计时
        kwargs.setdefault("warm_up", False)
        super().__init__(**kwargs)
        self._providers = providers
        self.calls: list[str] = []


def test_search_returns_first_relevant_source():
    def dead(q, budget):
        raise RuntimeError("boom")

    def good(q, budget):
        return [SearchHit("中国AI大模型", "https://x", "中国AI大模型市场规模")]

    r = _StubRetriever([("dead", dead), ("good", good)])
    out = r.invoke("中国AI大模型 市场规模")
    assert "搜索结果" in out
    assert "https://x" in out


def test_search_caches_results():
    hits = [SearchHit("中国AI大模型", "https://x", "中国AI大模型市场规模")]
    calls: list[str] = []

    def good(q, budget):
        calls.append(q)
        return hits

    r = _StubRetriever([("good", good)])
    r.invoke("中国AI大模型 市场规模")
    r.invoke("中国AI大模型 市场规模")
    assert len(calls) == 1, "相同 query 应命中缓存"


def test_search_respects_deadline():
    def slow(q, budget):
        time.sleep(3)
        return [SearchHit("随便", "https://x", "中国AI大模型")]

    r = _StubRetriever([("slow", slow)], deadline=1)
    started = time.monotonic()
    out = r.invoke("中国AI大模型 市场规模")
    elapsed = time.monotonic() - started

    assert out.startswith("（搜索无结果")
    assert elapsed < 3, f"应在 deadline 附近返回, 实际 {elapsed:.1f}s"


def test_search_reports_no_result():
    def empty(q, budget):
        return []

    r = _StubRetriever([("empty", empty)])
    assert r.invoke("中国AI大模型").startswith("（搜索无结果")


# ------------------------------------------------------- 依赖注入的幂等性
def test_build_dependencies_keeps_injected_objects():
    sentinel_retriever = object()
    sentinel_agent = object()
    settings = Settings(
        search_retriever=sentinel_retriever, research_agent=sentinel_agent
    )
    result = build_dependencies(settings)
    assert result.search_retriever is sentinel_retriever
    assert result.research_agent is sentinel_agent


# --------------------------------------------------------------- 小工具
def test_extract_urls_dedupes_and_strips_punctuation():
    text = "见 https://a.com/x。另见 https://a.com/x 和 https://b.com/y"
    assert _extract_urls(text) == ["https://a.com/x", "https://b.com/y"]


def test_notes_to_markdown_handles_empty():
    assert _notes_to_markdown([]) == "- （未检索到可靠信息）"
    assert _notes_to_markdown(["A", " ", "B"]) == "- A\n- B"


def test_plan_schema_defaults():
    plan = ResearchPlan(title="T", introduction="I")
    assert plan.sections == []
    assert plan.conclusion_points == []
    assert SectionPlan(title="S", description="D").keywords == []


# ------------------------------------------------------ plan 的降级与去重
class _FakeChatModel:
    """返回固定 JSON 的假模型。"""

    def __init__(self, payload):
        self.payload = payload

    def with_structured_output(self, schema, **kwargs):  # noqa: ARG002
        payload = self.payload

        class _R:
            def invoke(self, messages):  # noqa: ARG002
                return schema.model_validate_json(payload)

        return _R()


def test_plan_dedupes_section_titles():
    from report_agent.nodes import Nodes

    payload = (
        '{"title":"T","introduction":"I","sections":['
        '{"title":"A","description":"d","keywords":[]},'
        '{"title":"A","description":"dup","keywords":[]},'
        '{"title":"B","description":"d","keywords":[]}],'
        '"conclusion_points":[]}'
    )
    settings = Settings(llm_factory=lambda s, p: _FakeChatModel(payload))
    nodes = Nodes(settings)
    out = nodes.plan({"input": "主题"})

    assert [s.title for s in out["sections"]] == ["A", "B"]
    assert out["title"] == "T"


def test_plan_falls_back_when_model_fails():
    from report_agent.nodes import Nodes

    class _Boom:
        def with_structured_output(self, *a, **k):  # noqa: ARG002
            raise RuntimeError("Billing daily count exceeded")

    settings = Settings(llm_factory=lambda s, p: _Boom(), max_retries=0)
    nodes = Nodes(settings)
    out = nodes.plan({"input": "中国AI"})

    assert out["sections"], "规划失败也应给出兜底章节"
    assert out["title"] == "中国AI"


# --------------------------------------------------- worker 失败不炸整张图
def test_write_single_degrades_to_notes():
    from report_agent.nodes import Nodes

    class _Boom:
        def with_structured_output(self, *a, **k):  # noqa: ARG002
            raise RuntimeError("Billing daily count exceeded")

    settings = Settings(llm_factory=lambda s, p: _Boom(), max_retries=0)
    nodes = Nodes(settings)
    out = nodes.write_single({"title": "背景", "notes": "- 原始要点 A"})

    body = out["drafts"]["背景"]
    assert "原始要点 A" in body
    assert "自动处理失败" in body


def test_review_single_failure_counts_as_pass():
    from report_agent.nodes import Nodes

    class _Boom:
        def with_structured_output(self, *a, **k):  # noqa: ARG002
            raise RuntimeError("boom")

    settings = Settings(llm_factory=lambda s, p: _Boom(), max_retries=0)
    nodes = Nodes(settings)
    out = nodes.review_single({"title": "背景", "draft": "正文"})

    assert out["reviews"]["背景"] == [], "评审失败应视为通过, 不阻塞交付"


def test_research_single_survives_agent_failure():
    from report_agent.nodes import Nodes

    class _BoomAgent:
        def invoke(self, *a, **k):  # noqa: ARG002
            raise RuntimeError("agent down")

    class _BoomLLM:
        def with_structured_output(self, *a, **k):  # noqa: ARG002
            raise RuntimeError("llm down")

    settings = Settings(
        llm_factory=lambda s, p: _BoomLLM(),
        research_agent=_BoomAgent(),
        max_retries=0,
        stage_timeout=1,  # 别让退避重试把测试拖成 30s
    )
    nodes = Nodes(settings)
    out = nodes.research_single({"title": "背景", "topic": "T"})

    assert "background" not in out["notes"]  # 用标题做 key
    assert out["notes"]["背景"]  # 仍有兜底笔记, 不会空


# --------------------------------------------------- 真实源的解析 (离线样例)
def test_search_360_parses_html(monkeypatch):
    """用固定 HTML 快照验证 360 解析, 不打网络。"""
    from report_agent import config as cfg

    html = """
    <ul>
      <li class="res-list">
        <h3><a href="https://example.com/a">中国AI大模型市场规模突破700亿</a></h3>
        <p class="res-desc">机构报告:2026年中国AI大模型市场规模将突破700亿元</p>
      </li>
      <li class="res-list">
        <h3><a href="/link?u=1">国产AI芯片进展</a></h3>
        <div class="res-desc">昇腾、昆仑芯等国产AI芯片最新进展</div>
      </li>
      <li class="res-list"><!-- 无链接, 应被跳过 --></li>
    </ul>
    """

    class _Resp:
        text = html

        def raise_for_status(self):
            return None

    monkeypatch.setattr(cfg._SEARCH_SESSION, "get", lambda *a, **k: _Resp())
    hits = cfg._search_360("中国AI大模型 市场规模", 5, 10)

    assert len(hits) == 2
    assert hits[0].title == "中国AI大模型市场规模突破700亿"
    assert hits[0].url == "https://example.com/a"
    assert "700亿" in hits[0].snippet
    assert hits[1].url.startswith("https://www.so.com/"), "站内相对链接应补全"


def test_search_360_respects_limit(monkeypatch):
    from report_agent import config as cfg

    rows = "".join(
        f'<li class="res-list"><h3><a href="https://x/{i}">标题{i}</a></h3>'
        f'<p class="res-desc">摘要{i}</p></li>'
        for i in range(10)
    )

    class _Resp:
        text = f"<ul>{rows}</ul>"

        def raise_for_status(self):
            return None

    monkeypatch.setattr(cfg._SEARCH_SESSION, "get", lambda *a, **k: _Resp())
    assert len(cfg._search_360("查询", 3, 10)) == 3


def test_search_360_raises_on_http_error(monkeypatch):
    from report_agent import config as cfg

    class _Resp:
        text = ""

        def raise_for_status(self):
            raise RuntimeError("503")

    monkeypatch.setattr(cfg._SEARCH_SESSION, "get", lambda *a, **k: _Resp())
    with pytest.raises(RuntimeError):
        cfg._search_360("查询", 5, 10)


def test_provider_order_prefers_fast_cn_engines():
    """神马/360 移动版必须排在最前: 桌面站按 IP 限流后基本不可用。"""
    r = build_search_retriever(Settings())
    names = [n for n, _ in r._providers]
    assert names[0] == "sm"
    assert names.index("360-m") < names.index("ddg")
    assert names.index("sogou-m") < names.index("ddg")


# -------------------------------------------- 相关性闸门 (中文分词/空格)
def test_relevance_handles_spaced_out_cjk_highlight():
    """360 会把命中词拆开加空格, 闸门不能因此误杀。"""
    hits = [
        SearchHit(
            "2025 , 国产 智能 算力芯片 或将突破万亿市场",
            "https://news.example.com/1",
            "英伟达与国产算力芯片的最新进展",
        )
    ]
    assert _looks_relevant("国产算力芯片 智算中心 供给 2025", hits) is True


def test_relevance_rejects_unrelated_cjk():
    hits = [
        SearchHit(
            "百度百科 - 人工智能",
            "https://baike.baidu.com/x",
            "人工智能是研究、开发用于模拟、延伸和扩展人的智能的理论",
        )
    ]
    assert _looks_relevant("国产算力芯片 智算中心 供给 2025", hits) is False


def test_relevance_mixed_language_query():
    hits = [
        SearchHit(
            "China enterprise LLM API token consumption 2025 report",
            "https://x/1",
            "Enterprise deployment of large language models and agents in 2025",
        )
    ]
    assert _looks_relevant("China enterprise LLM API token consumption 2025", hits)


# ------------------------------------------------------- 阶段时间预算
def test_stage_timeout_budget_stops_retrying():
    """上游 503 排队时, 不能无限重试把整轮工作流拖死。"""
    from report_agent import nodes as nd

    calls = {"n": 0}

    class _Boom:
        def with_structured_output(self, *a, **k):  # noqa: ARG002
            class _R:
                def invoke(self, *a, **k):  # noqa: ARG002
                    calls["n"] += 1
                    raise RuntimeError("503 qoder_model_busy RESOURCE_LIMIT")

            return _R()

    settings = Settings(
        llm_factory=lambda s, p: _Boom(),
        max_retries=3,
        stage_timeout=1,  # 1 秒预算
    )
    with pytest.raises(RuntimeError, match="时间预算|结构化输出失败"):
        nd._invoke_structured(
            settings,
            purpose="review",
            schema=object,
            system="s",
            user="u",
        )
    assert calls["n"] < 6, f"预算耗尽后应停止重试, 实际调用 {calls['n']} 次"


def test_fatal_error_is_not_retried():
    from report_agent import nodes as nd

    calls = {"n": 0}

    class _Boom:
        def with_structured_output(self, *a, **k):  # noqa: ARG002
            class _R:
                def invoke(self, *a, **k):  # noqa: ARG002
                    calls["n"] += 1
                    raise RuntimeError("Billing daily count exceeded")

            return _R()

    settings = Settings(llm_factory=lambda s, p: _Boom(), max_retries=3)
    with pytest.raises(RuntimeError, match="不重试"):
        nd._invoke_structured(
            settings,
            purpose="review",
            schema=object,
            system="s",
            user="u",
        )
    assert calls["n"] == 1, f"额度错误不该重试, 实际调用 {calls['n']} 次"


# ------------------------------------------------- 反爬识别与冷却机制
def test_search_360_detects_antibot_page(monkeypatch):
    """360 的「访问异常页面」状态码是 200, 必须显式识别, 否则当成 0 结果。"""
    from report_agent import config as cfg

    class _Resp:
        text = "<html><title>访问异常页面</title></html>"
        url = "https://www.so.com/s?q=x"

        def raise_for_status(self):
            return None

    monkeypatch.setattr(cfg._SEARCH_SESSION, "get", lambda *a, **k: _Resp())
    with pytest.raises(RuntimeError, match="反爬"):
        cfg._search_360("查询", 5, 10)


def test_search_sogou_detects_antibot_page(monkeypatch):
    from report_agent import config as cfg

    class _Resp:
        text = "<html>请输入验证码</html>"
        url = "https://www.sogou.com/antispider/?m=1"

        def raise_for_status(self):
            return None

    monkeypatch.setattr(cfg._SEARCH_SESSION, "get", lambda *a, **k: _Resp())
    with pytest.raises(RuntimeError, match="反爬"):
        cfg._search_sogou("查询", 5, 10)


def test_throttled_source_enters_cooldown():
    """被限流的源要进入冷却, 后续查询直接跳过它, 不再浪费预算。"""
    from report_agent.config import _is_throttled

    assert _is_throttled(RuntimeError("被 360 反爬拦截 (访问异常页面)")) is True
    assert _is_throttled(RuntimeError("antispider")) is True
    assert _is_throttled(RuntimeError("普通错误")) is False


def test_cooldown_skips_source():
    r = RobustSearchRetriever(deadline=2, max_concurrency=2, cooldown=60)
    calls: list[str] = []

    def blocked(q, budget):
        calls.append(q)
        raise RuntimeError("被 360 反爬拦截 (访问异常页面)")

    def ok(q, budget):
        calls.append(q)
        return [SearchHit("中国AI大模型", "https://x", "中国AI大模型市场规模")]

    r._providers = [("360", blocked), ("sogou", ok)]

    r.invoke("查询1")
    assert r._in_cooldown("360") is True
    n_after_first = len(calls)

    r.invoke("查询2")
    # 第二次不应再调 360 (仍在冷却期)
    assert len(calls) == n_after_first + 1, "冷却期内不应重复请求被限流的源"


# --------------------------------------------------- 报告来源保全
def test_assemble_appends_sources_when_model_drops_urls():
    from report_agent.nodes import Nodes

    class _LLM:
        def with_structured_output(self, schema, **k):  # noqa: ARG002
            class _R:
                def invoke(self, *a, **k):  # noqa: ARG002
                    return schema.model_validate(
                        {"value": "# 标题\n\n正文没有链接。"}
                    )

            return _R()

    settings = Settings(llm_factory=lambda s, p: _LLM())
    nodes = Nodes(settings)
    out = nodes.assemble(
        {
            "input": "主题",
            "plan": None,
            "sections": [],
            "drafts": {},
            "sources": {"第一节": ["https://a.com/1", "https://b.com/2"]},
        }
    )
    report = out["final_report"]
    assert "## 参考来源" in report
    assert "https://a.com/1" in report
    assert "https://b.com/2" in report


def test_assemble_keeps_urls_already_in_text():
    from report_agent.nodes import Nodes

    class _LLM:
        def with_structured_output(self, schema, **k):  # noqa: ARG002
            class _R:
                def invoke(self, *a, **k):  # noqa: ARG002
                    return schema.model_validate(
                        {"value": "# 标题\n\n见 https://x.com/1 的数据。"}
                    )

            return _R()

    settings = Settings(llm_factory=lambda s, p: _LLM())
    nodes = Nodes(settings)
    out = nodes.assemble(
        {
            "input": "主题",
            "plan": None,
            "sections": [],
            "drafts": {},
            "sources": {"第一节": ["https://a.com/1"]},
        }
    )
    assert "## 参考来源" not in out["final_report"]


# ------------------------------------------------- 近似 query 复用
def test_similar_query_reuses_cached_result():
    """换几个词重搜同一件事时, 不应该再打网络 (会被限流)。"""
    calls: list[str] = []

    def good(q, budget):
        calls.append(q)
        return [SearchHit("中国AI大模型", "https://x", "中国AI大模型市场规模")]

    r = _StubRetriever([("good", good)])
    r.invoke("中国AI大模型 市场规模 2025")
    r.invoke("中国AI大模型 市场规模 2026")

    assert len(calls) == 1, f"近似 query 应复用缓存, 实际请求 {len(calls)} 次"


def test_different_query_not_reused():
    calls: list[str] = []

    def good(q, budget):
        calls.append(q)
        return [SearchHit("标题", "https://x", "完全不同的内容")]

    r = _StubRetriever([("good", good)])
    r.invoke("大模型 算力")
    r.invoke("光伏 装机量")

    assert len(calls) == 2


# ----------------------------------------------------- 会话与预热
def test_search_uses_shared_session(monkeypatch):
    """搜索要走带 cookie 的会话, 否则会被当成爬虫返回「访问异常页面」。"""
    from report_agent import config as cfg

    seen: dict[str, object] = {}

    class _Resp:
        text = '<ul><li class="res-list"><h3><a href="https://x/1">标题</a></h3></li></ul>'
        url = "https://www.so.com/s?q=x"

        def raise_for_status(self):
            return None

    def _get(url, params, headers=None):  # noqa: ARG001
        seen["url"] = url
        return _Resp()

    monkeypatch.setattr(cfg._SEARCH_SESSION, "get", _get)
    hits = cfg._search_360("查询", 5, 10)
    assert len(hits) == 1
    assert seen["url"] == "https://www.so.com/s"


def test_warm_up_runs_once():
    r = build_search_retriever(Settings())
    assert r._warmed is False
    r._warm_up()
    assert r._warmed is True
    r._warm_up()  # 幂等
    assert r._warmed is True


# -------------------------------------------------- 神马搜索解析
def test_search_sm_parses_html(monkeypatch):
    from report_agent import config as cfg

    html = """
    <div class="sc">
      <div class="qk-title-content"><a class="qk-title-text qk-font-bold"
         href="https://finance.sina.cn/tech/1">大模型算力需求旺盛-新浪财经</a></div>
      <div class="qk-paragraph"><div class="qk-paragraph-text">算力需求分析</div></div>
    </div>
    <div class="sc">
      <a class="qk-title-text" href="https://a.com/2">国产AI芯片新突破-人民网</a>
    </div>
    """

    class _Resp:
        text = html
        url = "https://yz.m.sm.cn/s"
        status_code = 200

        def raise_for_status(self):
            return None

    monkeypatch.setattr(cfg._SEARCH_SESSION, "get", lambda *a, **k: _Resp())
    hits = cfg._search_sm("大模型 算力", 5, 10)

    assert len(hits) == 2
    assert hits[0].title == "大模型算力需求旺盛-新浪财经"
    assert hits[0].url == "https://finance.sina.cn/tech/1"
    assert hits[0].snippet == "算力需求分析"


def test_jump_url_unwrap():
    from report_agent.config import _unwrap_jump_url

    assert _unwrap_jump_url(
        "https://m.so.com/jump?u=https%3A%2F%2Fwww.sohu.com%2Fa%2F1"
    ) == "https://www.sohu.com/a/1"
    assert _unwrap_jump_url("https://x.com/plain") == "https://x.com/plain"


# ---------------------------------------------------- stale 兜底
def test_stale_results_used_when_all_sources_blocked():
    """所有源被限流时, 退回最近一次成功结果, 而不是交白卷。"""
    r = _StubRetriever([("dead", lambda q, b: (_ for _ in ()).throw(RuntimeError("x")))])
    # 先成功一次
    r._providers = [
        (
            "good",
            lambda q, b: [SearchHit("大模型算力体系", "https://x/1", "大模型算力体系构建")],
        )
    ]
    r.invoke("大模型 算力")
    # 再让所有源失败
    r._providers = [
        ("bad", lambda q, b: (_ for _ in ()).throw(RuntimeError("被限流")))
    ]
    out = r.invoke("大模型 算力")
    assert "https://x/1" in out, "应退回上一次成功的结果"


def test_stale_results_not_used_when_irrelevant():
    """stale 结果跟 query 无关时不能拿来凑数 (否则会串味)。"""
    r = _StubRetriever(
        [("good", lambda q, b: [SearchHit("光伏装机", "https://x/1", "光伏装机量统计")])]
    )
    r.invoke("光伏 装机量")
    r._providers = [("bad", lambda q, b: (_ for _ in ()).throw(RuntimeError("x")))]
    out = r.invoke("大模型 算力 2025")
    assert out.startswith("（搜索无结果")
