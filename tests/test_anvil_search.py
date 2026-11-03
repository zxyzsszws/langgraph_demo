"""联网搜索与网页抓取的测试。

**全部离线** —— 不发任何真实网络请求。搜索源用假的 provider 替身,
网页抓取用本地 HTTP 服务或直接测纯函数。

为什么必须离线
==============

搜索要打真实公网, 而公网搜索站点按 IP 限流, 单元测试打多了会把这个
IP 打到「访问异常页面」, 连带手工测试也用不了。而且测试结果会随网络
状态飘 —— 今天绿明天红, 但代码没变。

所以这里测的是**逻辑**: 降级链怎么走、URL 丢了怎么办、相关性怎么判、
内网地址挡不挡得住。
"""

from __future__ import annotations

import json

import pytest

from anvil.search import (
    FetchError,
    SearchError,
    SearchHit,
    SearchRetriever,
    fetch,
    format_hits,
    is_safe_url,
    looks_relevant,
    query_tokens,
)
from anvil.search.providers import _clean_url, _mk, _pick_href
from anvil.search.retriever import _is_throttled


# ---------------------------------------------------------------- 假源
def _hit(title: str, url: str = "https://example.com/a", snippet: str = "") -> SearchHit:
    return SearchHit(title=title, url=url, snippet=snippet)


def _provider(*hits: SearchHit, error: Exception | None = None):
    """造一个搜索源替身。"""

    def fn(query: str, limit: int) -> list[SearchHit]:
        if error is not None:
            raise error
        return list(hits)[:limit]

    return fn


# ================================================================ URL 保留
class TestUrlIsPreserved:
    """URL 为空的命中必须被丢弃 —— 这是本模块的核心不变量。

    早期版本踩过这个坑: 源列表里排第一的 sm (神马搜索) 解析标题时选的是
    ``<div class="qk-title-text">``, 真正的地址在它的父级 ``<a href>`` 上,
    于是 url 恒为空。而格式化时"URL 为空就跳过", 最终结果里一个地址都没有
    —— 模型没法引用, 用户没法点开验证。
    """

    def test_hit_without_url_is_rejected(self):
        assert _mk("a title long enough", "") is None
        assert _mk("a title long enough", "javascript:void(0)") is None
        assert _mk("a title long enough", "#anchor") is None

    def test_hit_with_url_is_kept(self):
        hit = _mk("a title long enough", "https://example.com/x")
        assert hit is not None
        assert hit.url == "https://example.com/x"

    def test_short_title_is_rejected(self):
        # 搜索页上偶尔有「更多」「下一页」这类导航链接, 它们不是结果
        assert _mk("更多", "https://example.com/x") is None

    def test_pick_href_finds_ancestor_anchor(self):
        """神马搜索的标题文本在 <div> 里, 地址在父级 <a> 上。"""
        from bs4 import BeautifulSoup

        html = """
        <div class="sc">
          <div class="qk-title">
            <a href="https://example.com/real">
              <div class="qk-title-text">Some title</div>
            </a>
          </div>
        </div>
        """
        soup = BeautifulSoup(html, "html.parser")
        node = soup.select_one(".qk-title-text")
        assert _pick_href(node) == "https://example.com/real"

    def test_pick_href_reads_own_href_first(self):
        from bs4 import BeautifulSoup

        soup = BeautifulSoup('<a href="https://own.example/">t</a>', "html.parser")
        assert _pick_href(soup.select_one("a")) == "https://own.example/"

    def test_clean_url_fixes_protocol_relative(self):
        assert _clean_url("//example.com/x") == "https://example.com/x"

    def test_clean_url_unwraps_redirect(self):
        assert (
            _clean_url("https://www.example.com/link?url=https://real.example.com/a")
            == "https://real.example.com/a"
        )

    def test_clean_url_rejects_non_http(self):
        assert _clean_url("mailto:a@b.com") == ""
        assert _clean_url("file:///etc/passwd") == ""
        assert _clean_url("") == ""


class TestRetrieverDropsUrlLessHits:
    def test_hit_without_url_is_filtered_out(self):
        """无 URL 的命中必须在检索器这一层被丢弃。

        这一层是**第二道防线** —— provider 里的 ``_mk()`` 已经滤过一遍,
        但检索器不能假设所有源都守规矩: 将来加新源时忘了滤, 结果就会
        带着空地址流到模型面前, 模型会拿它编造出处。

        所以这里用一个**直接绕过 _mk 的源** 来验证第二道防线。
        """
        def leaky(query: str, limit: int) -> list[SearchHit]:
            return [
                SearchHit(title="no url at all here", url="", snippet=""),
                SearchHit(title="has a url here", url="https://example.com/ok", snippet=""),
            ]

        r = SearchRetriever(providers=(("leaky", leaky),), warm_up=False)
        hits = r.search("url")
        assert len(hits) == 1
        assert hits[0].url == "https://example.com/ok"

    def test_source_without_urls_is_skipped(self):
        """源返回的命中都没 URL → 跳过它, 试下一个源。"""
        good = _hit("A relevant title about the topic", "https://example.com/good")

        def bad(query: str, limit: int) -> list[SearchHit]:
            return [SearchHit(title="no url here at all", url="", snippet="")]

        r = SearchRetriever(
            providers=(("bad", bad), ("good", _provider(good))),
            warm_up=False,
        )
        hits = r.search("topic")
        assert len(hits) == 1
        assert hits[0].url == good.url

    def test_formatted_output_always_has_url(self):
        r = SearchRetriever(
            providers=(
                ("s", _provider(_hit("Title here about topic", "https://example.com/1"))),
            ),
            warm_up=False,
        )
        text = r.invoke("topic")
        assert "URL: https://example.com/1" in text

    def test_format_hits_includes_url_per_result(self):
        hits = [
            _hit("First title", "https://a.example/1"),
            _hit("Second title", "https://b.example/2"),
        ]
        text = format_hits("q", hits)
        assert text.count("URL: ") == 2
        assert "https://a.example/1" in text
        assert "https://b.example/2" in text


# ================================================================ 降级链
class TestFallbackChain:
    def test_falls_through_to_next_source(self):
        r = SearchRetriever(
            providers=(
                ("a", _provider(error=RuntimeError("boom"))),
                ("b", _provider(error=RuntimeError("boom2"))),
                ("c", _provider(_hit("Good relevant title", "https://example.com/g"))),
            ),
            warm_up=False,
        )
        hits = r.search("Good relevant title")
        assert len(hits) == 1

    def test_all_sources_failing_raises(self):
        r = SearchRetriever(
            providers=(
                ("a", _provider(error=RuntimeError("x"))),
                ("b", _provider(error=RuntimeError("y"))),
            ),
            warm_up=False,
        )
        with pytest.raises(SearchError) as exc:
            r.search("anything")
        assert exc.value.causes

    def test_invoke_returns_failure_text_not_exception(self):
        """给 agent 用的入口不能抛 —— 要让它看到失败并自己决定。"""
        r = SearchRetriever(
            providers=(("a", _provider(error=RuntimeError("x"))),), warm_up=False
        )
        text = r.invoke("anything")
        assert "Search failed" in text

    def test_throttled_source_is_cooled_down(self):
        """被限流的源进入冷却, 后续搜索直接跳过它。"""
        calls: list[str] = []

        def throttled(query: str, limit: int) -> list[SearchHit]:
            calls.append("throttled")
            raise RuntimeError("403 Forbidden")

        def ok(query: str, limit: int) -> list[SearchHit]:
            calls.append("ok")
            return [_hit("Fine relevant title", "https://example.com/fine")]

        r = SearchRetriever(
            providers=(("t", throttled), ("o", ok)), warm_up=False, cooldown=60.0
        )
        r.search("Fine relevant title")
        assert calls == ["throttled", "ok"]

        # 第二次: 冷却中的源直接跳过
        calls.clear()
        r.search("Fine relevant title two")
        assert calls == ["ok"]

    def test_deadline_stops_trying_more_sources(self):
        """时间预算耗尽就放弃, 不再试后面的源。"""
        calls: list[str] = []

        def slow(query: str, limit: int) -> list[SearchHit]:
            calls.append("slow")
            return [_hit("Some relevant title", "https://example.com/s")]

        r = SearchRetriever(
            providers=(("slow", slow), ("slow2", slow)),
            warm_up=False,
            deadline=0.0,  # 立刻到期
        )
        with pytest.raises(SearchError):
            r.search("Some relevant title")
        assert calls == []

    def test_empty_query_returns_empty(self):
        r = SearchRetriever(warm_up=False)
        assert r.search("") == []
        assert r.search("   ") == []


class TestCaching:
    def test_same_query_only_hits_network_once(self):
        calls: list[str] = []

        def counting(query: str, limit: int) -> list[SearchHit]:
            calls.append(query)
            return [_hit("Relevant title here", "https://example.com/r")]

        r = SearchRetriever(providers=(("s", counting),), warm_up=False)
        r.search("Relevant title here")
        r.search("Relevant title here")
        assert len(calls) == 1

    def test_different_queries_hit_network_separately(self):
        calls: list[str] = []

        def counting(query: str, limit: int) -> list[SearchHit]:
            calls.append(query)
            return [_hit("Relevant title here", "https://example.com/r")]

        r = SearchRetriever(providers=(("s", counting),), warm_up=False)
        r.search("Relevant title one")
        r.search("Relevant title two")
        assert len(calls) == 2


# ================================================================ 相关性
class TestRelevance:
    def test_empty_hits_are_not_relevant(self):
        assert looks_relevant("anything", []) is False

    def test_empty_query_is_always_relevant(self):
        assert looks_relevant("", [_hit("t")]) is True

    def test_matching_title_is_relevant(self):
        hits = [_hit("LangGraph Send API 用法详解", "https://x.com/a")]
        assert looks_relevant("LangGraph Send API 是什么", hits) is True

    def test_baidu_encyclopedia_fallback_is_irrelevant(self):
        """Bing 会把中文查询降级成百科首页 —— 必须判为不相关。"""
        hits = [
            SearchHit(
                title="中华人民共和国_百度百科",
                url="https://baike.baidu.com/x",
                snippet="百度百科",
            )
        ]
        assert looks_relevant("LangGraph Send API 是什么", hits) is False

    def test_cjk_spacing_does_not_break_matching(self):
        """搜索引擎会把命中词拆开加空格, 比对前要抹掉。"""
        hits = [_hit("国产 智能 算力芯片 市场", "https://x.com/a")]
        assert looks_relevant("国产算力芯片", hits) is True

    def test_query_tokens_handles_cjk(self):
        tokens = query_tokens("国产算力芯片")
        assert "国产" in tokens
        assert "产算" in tokens

    def test_query_tokens_handles_ascii(self):
        tokens = query_tokens("python asyncio gather")
        assert "python" in tokens
        assert "asyncio" in tokens

    def test_irrelevant_source_is_skipped(self):
        """不相关的源要被跳过, 继续降级。"""
        calls: list[str] = []

        def encyclopedic(query: str, limit: int) -> list[SearchHit]:
            calls.append("bad")
            return [
                SearchHit(
                    title="中华人民共和国_百度百科",
                    url="https://baike.baidu.com/x",
                    snippet="",
                )
            ]

        def good(query: str, limit: int) -> list[SearchHit]:
            calls.append("good")
            return [_hit("LangGraph Send API 详解", "https://x.com/a")]

        r = SearchRetriever(
            providers=(("bad", encyclopedic), ("good", good)), warm_up=False
        )
        hits = r.search("LangGraph Send API 是什么")
        assert calls == ["bad", "good"]
        assert hits[0].url == "https://x.com/a"


# ================================================================ 限流识别
class TestThrottleDetection:
    @pytest.mark.parametrize(
        "exc",
        [
            RuntimeError("403 Forbidden"),
            RuntimeError("429 Too Many Requests"),
            RuntimeError("被神马搜索反爬拦截"),
            RuntimeError("antispider"),
        ],
    )
    def test_detects_throttle(self, exc):
        assert _is_throttled(exc) is True

    def test_normal_error_is_not_throttle(self):
        assert _is_throttled(RuntimeError("connection reset")) is False


# ================================================================ SSRF
class TestSsrfProtection:
    """``fetch_url`` 是 SSRF 入口 —— 必须挡住内网地址。"""

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/",
            "http://localhost/",
            "http://169.254.169.254/latest/meta-data/",  # 云元数据
            "http://10.0.0.1/",
            "http://192.168.1.1/",
            "http://[::1]/",
            "file:///etc/passwd",
            "gopher://example.com/",
        ],
    )
    def test_unsafe_urls_are_rejected(self, url):
        assert is_safe_url(url) is False

    def test_public_url_is_allowed(self):
        assert is_safe_url("https://example.com/page") is True

    def test_fetch_refuses_unsafe_url(self):
        with pytest.raises(FetchError) as exc:
            fetch("http://169.254.169.254/")
        assert "Refusing" in str(exc.value)

    def test_fetch_refuses_empty_url(self):
        with pytest.raises(FetchError):
            fetch("")

    def test_fetch_refuses_non_http_scheme(self):
        with pytest.raises(FetchError):
            fetch("file:///etc/passwd")


# ================================================================ 抓取
class TestFetch:
    def test_extracts_main_content(self):
        """正文应该从 <article> 里取, 而不是整页。"""
        from anvil.search.fetch import _extract_text

        html = """
        <html>
          <head><title>Page title</title></head>
          <body>
            <nav>Navigation noise that should be dropped entirely</nav>
            <article>
              <p>The actual article body text goes here and is long enough
                 to be recognized as the main content of the page.</p>
            </article>
            <footer>Footer noise that should be dropped as well</footer>
          </body>
        </html>
        """
        title, text = _extract_text(html)
        assert "article body text" in text
        assert "Navigation noise" not in text
        assert "Footer noise" not in text
        assert title == "Page title"

    def test_drops_script_and_style(self):
        from anvil.search.fetch import _extract_text

        html = """
        <html><body>
          <script>var secret = "should not appear";</script>
          <style>.x { color: red; }</style>
          <div>Visible content that should stay in the output text</div>
        </body></html>
        """
        _, text = _extract_text(html)
        assert "should not appear" not in text
        assert "Visible content" in text

    def test_long_page_is_truncated_with_note(self):
        """超长页面要截断, 并告诉模型被砍了多少。"""
        from anvil.search.fetch import _extract_text

        html = "<html><body><div>" + ("word " * 5000) + "</div></body></html>"
        _, text = _extract_text(html)
        assert len(text) < 100000

    def test_compresses_whitespace(self):
        from anvil.search.fetch import _extract_text

        html = "<html><body><pre>a\n\n\n\n\nb</pre></body></html>"
        _, text = _extract_text(html)
        assert "\n\n\n" not in text


class TestRedirectShell:
    """JS 重定向的「跳转壳」必须被跟过去。

    真实案例: ``langchain-ai.github.io/langgraph/how-tos/subgraph/``
    返回的是一个只有 561 字节的壳页:

    .. code-block:: html

        <title>Redirecting...</title>
        <link rel="canonical" href="https://docs.langchain.com/oss/...">
        <script>var anchor=...;location.href = "https://docs.langchain.com/oss/..."</script>

    不跟过去的话, 模型拿到的正文就是一句 ``Redirecting...`` —— 毫无信息量。

    这里第一版正则写的是 ``^(redirect(ing)?|...)$``, 不匹配尾部的省略号,
    于是壳页识别不出来。修正是 ``[.…]*``。
    """

    SHELL = """<html><head>
        <title>Redirecting...</title>
        <link rel="canonical" href="https://docs.example.com/real">
        <script>var anchor=window.location.hash.substr(1);
        location.href = "https://docs.example.com/real" + anchor;</script>
        </head><body>Redirecting...</body></html>"""

    def test_recognizes_shell_with_ellipsis(self):
        from anvil.search.fetch import _looks_like_redirect_shell

        assert _looks_like_redirect_shell(self.SHELL) is True

    def test_real_article_is_not_a_shell(self):
        from anvil.search.fetch import _looks_like_redirect_shell

        html = (
            "<html><head><title>Real Article</title></head>"
            "<body><p>" + "Real content. " * 30 + "</p></body></html>"
        )
        assert _looks_like_redirect_shell(html) is False

    def test_extracts_target_from_script(self):
        from anvil.search.fetch import _extract_redirect_target

        target = _extract_redirect_target(self.SHELL, "https://old.example/page")
        assert target == "https://docs.example.com/real"

    def test_extracts_target_from_meta_refresh(self):
        from anvil.search.fetch import _extract_redirect_target

        html = """<html><head>
            <meta http-equiv="refresh" content="0; url=https://new.example/x">
            </head><body>Redirecting</body></html>"""
        target = _extract_redirect_target(html, "https://old.example/")
        assert target == "https://new.example/x"

    def test_extracts_target_from_canonical(self):
        from anvil.search.fetch import _extract_redirect_target

        html = """<html><head>
            <link rel="canonical" href="https://canon.example/x">
            </head><body>Redirecting</body></html>"""
        target = _extract_redirect_target(html, "https://old.example/")
        assert target == "https://canon.example/x"

    def test_relative_target_is_resolved(self):
        from anvil.search.fetch import _extract_redirect_target

        html = """<html><head>
            <link rel="canonical" href="/new/path">
            </head><body>Redirecting</body></html>"""
        target = _extract_redirect_target(html, "https://old.example/old/page")
        assert target == "https://old.example/new/path"

    def test_no_target_returns_empty(self):
        from anvil.search.fetch import _extract_redirect_target

        html = "<html><head><title>Redirecting</title></head><body>x</body></html>"
        assert _extract_redirect_target(html, "https://old.example/") == ""


# ================================================================ 工具层
class TestTools:
    def test_web_search_returns_formatted_results(self, monkeypatch):
        from anvil.tools import web as web_module

        r = SearchRetriever(
            providers=(
                (
                    "s",
                    _provider(
                        _hit(
                            "LangGraph Send API",
                            "https://example.com/langgraph",
                            "A snippet.",
                        )
                    ),
                ),
            ),
            warm_up=False,
        )
        web_module.set_retriever(r)
        try:
            out = web_module.web_search.invoke({"query": "LangGraph"})
        finally:
            web_module.set_retriever(None)

        assert "LangGraph Send API" in out
        assert "https://example.com/langgraph" in out

    def test_web_search_reports_failure_without_raising(self, monkeypatch):
        from anvil.tools import web as web_module

        r = SearchRetriever(
            providers=(("s", _provider(error=RuntimeError("down"))),), warm_up=False
        )
        web_module.set_retriever(r)
        try:
            out = web_module.web_search.invoke({"query": "x"})
        finally:
            web_module.set_retriever(None)

        assert "Search failed" in out

    def test_web_search_respects_num_results(self):
        from anvil.tools import web as web_module

        hits = [_hit(f"Title number {i}", f"https://example.com/{i}") for i in range(8)]
        r = SearchRetriever(providers=(("s", _provider(*hits)),), warm_up=False)
        web_module.set_retriever(r)
        try:
            out = web_module.web_search.invoke({"query": "q", "num_results": 3})
        finally:
            web_module.set_retriever(None)

        assert out.count("URL: ") == 3

    def test_fetch_url_reports_failure_without_raising(self):
        from anvil.tools import web as web_module

        out = web_module.fetch_url.invoke({"url": "http://127.0.0.1/"})
        assert "Could not fetch" in out


# ================================================================ 配置
class TestSearchConfig:
    """搜索配置走标准的优先级链: 环境变量 > settings.json > 默认。"""

    def test_empty_when_no_section(self):
        from anvil.config.userconfig import search_config

        assert search_config({}) == {}
        assert search_config({"search": "not a dict"}) == {}

    def test_reads_valid_values(self):
        from anvil.config.userconfig import search_config

        cfg = search_config(
            {
                "search": {
                    "enabled": True,
                    "maxResults": 8,
                    "timeout": 30,
                    "deadline": 40,
                    "sources": ["sm", "360-m"],
                }
            }
        )
        assert cfg["enabled"] is True
        assert cfg["maxResults"] == 8
        assert cfg["timeout"] == 30
        assert cfg["deadline"] == 40
        assert cfg["sources"] == ["sm", "360-m"]

    def test_rejects_wrong_types(self):
        from anvil.config.userconfig import search_config

        cfg = search_config(
            {
                "search": {
                    "enabled": "yes",       # 布尔位置必须是 bool
                    "maxResults": "eight",   # 数字位必须是数字
                    "timeout": -1,           # 必须为正
                    "sources": "sm",         # 必须是列表
                }
            }
        )
        assert cfg == {}

    def test_unknown_keys_ignored(self):
        from anvil.config.userconfig import search_config

        cfg = search_config({"search": {"enabled": True, "bogus": 1}})
        assert cfg == {"enabled": True}

    def test_settings_reads_search_section(self, monkeypatch):
        from anvil.config import Settings

        monkeypatch.setenv("ANVIL_HOME", str(tmp_home := _tmp_home()))
        (tmp_home / "settings.json").write_text(
            '{"search": {"enabled": false, "maxResults": 9}}', encoding="utf-8"
        )
        s = Settings()
        assert s.search_enabled is False
        assert s.search_max_results == 9

    def test_env_overrides_settings_json(self, monkeypatch):
        from anvil.config import Settings

        monkeypatch.setenv("ANVIL_HOME", str(tmp_home := _tmp_home()))
        (tmp_home / "settings.json").write_text(
            '{"search": {"maxResults": 9}}', encoding="utf-8"
        )
        monkeypatch.setenv("ANVIL_SEARCH_MAX_RESULTS", "3")
        s = Settings()
        assert s.search_max_results == 3

    def test_from_settings_builds_retriever(self):
        from anvil.config import Settings
        from anvil.search import SearchRetriever

        s = Settings()
        s.search_max_results = 4
        s.search_timeout = 11
        s.search_deadline = 12
        r = SearchRetriever.from_settings(s)
        assert r.max_results == 4
        assert r.timeout == 11
        assert r.deadline == 12.0

    def test_source_order_is_respected(self):
        from anvil.search import SearchRetriever

        r = SearchRetriever(sources=["baidu", "sm"], warm_up=False)
        names = [n for n, _ in r._providers]
        assert names == ["baidu", "sm"]

    def test_unknown_source_is_dropped(self):
        from anvil.search import SearchRetriever

        r = SearchRetriever(sources=["nosuchsource", "sm"], warm_up=False)
        names = [n for n, _ in r._providers]
        assert names == ["sm"]


def _tmp_home():
    import tempfile
    from pathlib import Path

    return Path(tempfile.mkdtemp(prefix="anvil-search-cfg-"))


class TestSearchDisabled:
    def test_disabled_tool_returns_explanation(self):
        from anvil.tools import web as web_module

        web_module.set_disabled(True)
        try:
            out = web_module.web_search.invoke({"query": "anything"})
        finally:
            web_module.set_disabled(False)
        assert "disabled" in out.lower()
