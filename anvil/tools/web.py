"""联网工具 —— ``web_search`` 与 ``fetch_url``。

这两个工具让 agent 能查资料、读网页。

**为什么要单独一层**
==================

搜索有真实的工程约束: 搜索引擎按 IP 限流, 每次查询都要走网络, 而且
降级链可能有多个源要试。这些都不该散落在 agent 的调用路径上, 所以
这里用一个**全局单例** :class:`SearchRetriever` 承接:

* query 级缓存 —— 同一个检索式只打一次网络
* 并发闸门 —— 同一时刻只允许一个搜索请求在飞
* 冷却表 —— 被限流的源自动跳过一段时间

工具本身只是薄薄一层包装, 全部逻辑在 :mod:`anvil.search`。

**为什么是工具而不是 bash**
==========================

``bash`` 可以 ``curl`` 任何地址, 但:

1. 输出格式不可控, 模型要自己从 HTML 里抠正文
2. 没有 SSRF 防护 —— curl 到 ``169.254.169.254`` 就能拿到云凭据
3. 没有超时和大小限制, 一次 ``curl`` 能把几百 MB 灌进上下文

``fetch_url`` 这三样都做了。

**为什么模块叫 ``web`` 而不是 ``web_search``**
=========================================

工具函数叫 ``web_search``。如果模块也叫 ``web_search``, 那
``anvil/tools/__init__.py`` 里的 ``from .web_search import web_search``
会把包属性 ``web_search`` 覆盖成工具对象 —— 于是

.. code-block:: python

    import anvil.tools.web_search as m   # m 拿到的是工具, 不是模块!
    from anvil.tools import web_search    # 同样是工具

因为 ``import x.y as z`` 会先查属性。模块名一旦和导出的名字撞车,
这个模块就再也无法用正常方式 import 了。

其余工具模块都遵循「动词」命名 (``read`` / ``edit`` / ``write`` /
``bash``), 这里用 ``web`` 保持一致。
"""

from __future__ import annotations

import threading

from langchain_core.tools import tool

from ..search import FetchError, SearchError, SearchRetriever, format_hits

#: 全局检索器。进程内单例, 缓存/闸门/冷却表都在它身上。
_RETRIEVER: SearchRetriever | None = None
_RETRIEVER_LOCK = threading.Lock()

#: 搜索是否被显式禁用 (测试开关)
_DISABLED = False


def get_retriever() -> SearchRetriever:
    """返回全局检索器 (懒创建)。

    配置从 :class:`~anvil.config.Settings` 读, 按标准优先级
    (环境变量 > settings.json > 代码默认)。
    """
    global _RETRIEVER
    if _RETRIEVER is None:
        with _RETRIEVER_LOCK:
            if _RETRIEVER is None:
                _RETRIEVER = _build_retriever()
    return _RETRIEVER


def _build_retriever() -> SearchRetriever:
    """按当前配置建检索器。配置读不到时用默认值。"""
    try:
        from ..config import Settings

        settings = Settings()
    except Exception:  # noqa: BLE001 - 配置坏了不该让搜索不可用
        return SearchRetriever(max_results=6, timeout=25, deadline=25)
    return SearchRetriever.from_settings(settings)


def is_disabled() -> bool:
    """搜索是否被禁用。

    看两个地方: 测试用的显式开关, 和配置里的 ``search.enabled``。
    配置每次都读一遍 —— ``Settings`` 的叠层开销很小, 而这样用户在
    改完 ``settings.json`` 后不用重启进程就能生效。
    """
    if _DISABLED:
        return True
    try:
        from ..config import Settings

        return not Settings().search_enabled
    except Exception:  # noqa: BLE001 - 配置坏了不该让搜索不可用
        return False


def set_disabled(disabled: bool) -> None:
    """禁用/启用搜索 (测试用)。

    禁用时 ``web_search`` 直接返回说明, 不去打网络 ——
    用户显式关掉搜索时, 每次都去试一遍再报错只是浪费往返。
    """
    global _DISABLED
    _DISABLED = bool(disabled)


def set_retriever(retriever: SearchRetriever | None) -> None:
    """替换全局检索器 (测试用)。传 ``None`` 恢复默认。"""
    global _RETRIEVER
    with _RETRIEVER_LOCK:
        _RETRIEVER = retriever


@tool
def web_search(query: str, num_results: int = 6) -> str:
    """Search the web and return titles, URLs and snippets.

    Use this for facts you do not know or that may have changed: library
    APIs, error messages, recent releases, standards, anything you would
    otherwise guess at.

    Write the query as a short keyword phrase rather than a full
    question — search engines match keywords, not prose. Try a different
    phrasing if the first attempt returns nothing relevant.

    Every result carries its source URL. Quote that URL when you use the
    information, so the user can check it.

    Args:
        query: Search terms.
        num_results: Maximum number of results to return.
    """
    retriever = get_retriever()
    if is_disabled():
        return (
            "Web search is disabled in this session's settings "
            "(search.enabled = false). Answer from what you already know, "
            "or tell the user that lookup is turned off."
        )
    try:
        hits = retriever.search(query)
    except SearchError as exc:
        return (
            f"Search failed for {query!r}: {exc}\n\n"
            "Try different keywords, or answer without this lookup if the "
            "information is not essential."
        )

    if num_results and num_results < len(hits):
        hits = hits[:num_results]
    return format_hits(query, hits)


@tool
def fetch_url(url: str, max_chars: int = 20000) -> str:
    """Fetch a web page and return its readable text content.

    Use this after web_search when you need the details of a specific page
    rather than its snippet. Only public http(s) addresses are allowed.

    The page is converted to plain text with navigation and scripts
    removed, then truncated. A long page is cut off with a note saying
    how much was left out.

    Args:
        url: The address to fetch.
        max_chars: Maximum number of characters of page text to return.
    """
    from ..search import fetch

    try:
        return fetch(url, max_chars=max_chars)
    except FetchError as exc:
        return f"Could not fetch {url!r}: {exc}"


__all__ = ["fetch_url", "get_retriever", "set_retriever", "web_search"]
