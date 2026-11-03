"""各个搜索源的具体实现。

每个函数的约定:

* 签名 ``(query: str, limit: int) -> list[SearchHit]``
* 源不可用时**抛异常** (由降级链捕获并继续下一个源)
* 返回的每条命中都保证 ``url`` 非空 (见 :mod:`anvil.search.providers`)

HTTP 会话统一走 :class:`anvil.search.session.Session`, 它负责带 cookie
和预热 —— 搜索引擎的反爬很看重 cookie, 裸请求会被当爬虫。
"""

from __future__ import annotations

import json
import re
from typing import Any

from .providers import (
    BROWSER_HEADERS,
    MOBILE_HEADERS,
    SearchHit,
    _mk,
    _pick_href,
)
from .session import get_session

#: 神马搜索的标题节点 —— 注意它是 <div>, 地址在父级 <a> 上
_SM_TITLE = "qk-title-text"
_SM_SNIPPET = ("qk-paragraph-text", "qk-paragraph-value")


def _soup(html: str):
    """解析 HTML。没装 lxml 就退回内置解析器。"""
    from bs4 import BeautifulSoup

    try:
        return BeautifulSoup(html, "lxml")
    except Exception:  # noqa: BLE001 - lxml 缺失或不可用
        return BeautifulSoup(html, "html.parser")


def search_sm(query: str, limit: int) -> list[SearchHit]:
    """神马搜索 (sm.cn) 移动入口。

    实测本机网络下最不容易被封, 约 0.6s 返回, 相关性好。

    .. note::

       这里的 URL 提取是这个源的关键。标题文本在 ``<div class="qk-title-text">``
       里, 真实地址在它的**父级** ``<a href>`` 上。早期版本只读节点自己的
       ``href``, 恒为空, 导致这个源的命中全部没有来源地址。
    """
    resp = get_session().get(
        "https://yz.m.sm.cn/s", params={"q": query}, headers=MOBILE_HEADERS
    )
    resp.raise_for_status()
    text = resp.text
    if resp.status_code in (403, 429) or "访问异常" in text:
        raise RuntimeError("被神马搜索反爬拦截")

    soup = _soup(text)
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select("div.sc"):
        node = item.select_one(f".{_SM_TITLE}") or item.select_one("a")
        title = node.get_text(" ", strip=True) if node is not None else ""
        if not title or title in seen:
            continue
        # 关键: 从标题节点往上找带 href 的 <a>
        url = _pick_href(node)
        snippet_node = None
        for sel in _SM_SNIPPET:
            snippet_node = item.select_one(f".{sel}")
            if snippet_node is not None:
                break
        hit = _mk(
            title,
            url,
            snippet_node.get_text(" ", strip=True) if snippet_node is not None else "",
        )
        if hit is None:
            continue
        seen.add(hit.title)
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


def search_360_mobile(query: str, limit: int) -> list[SearchHit]:
    """360 移动版 (m.so.com)。

    桌面版按 IP 限流很凶, 几分钟就能把 IP 打到「访问异常页面」;
    移动版是另一套策略, 实测稳定 (约 0.9s, 结果相关, URL 真实)。
    """
    resp = get_session().get(
        "https://m.so.com/s", params={"q": query}, headers=MOBILE_HEADERS
    )
    resp.raise_for_status()
    text = resp.text
    if resp.status_code in (403, 429) or "访问异常" in text:
        raise RuntimeError("被 360 移动版反爬拦截")

    soup = _soup(text)
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select(".res-list, .result, .so-result"):
        link = item.select_one("a.res-link, a[data-mdurl], h3 a, a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title or title in seen:
            continue
        url = _pick_href(link)
        if not url:
            # 360 有时把真实地址放在 data-mdurl 上
            url = item.get("data-mdurl") or ""
        snippet_node = item.select_one(
            ".res-desc, .summary, .res-rich-text, p"
        )
        hit = _mk(
            title,
            url,
            snippet_node.get_text(" ", strip=True) if snippet_node is not None else "",
        )
        if hit is None:
            continue
        seen.add(hit.title)
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


def search_360(query: str, limit: int) -> list[SearchHit]:
    """360 桌面版 (www.so.com)。"""
    resp = get_session().get(
        "https://www.so.com/s", params={"q": query}, headers=BROWSER_HEADERS
    )
    resp.raise_for_status()
    text = resp.text
    if resp.status_code in (403, 429) or "访问异常" in text:
        raise RuntimeError("被 360 反爬拦截")

    soup = _soup(text)
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select("li.res-list, .res-list"):
        link = item.select_one("h3 a, a.res-link")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title or title in seen:
            continue
        url = _pick_href(link) or item.get("data-mdurl") or ""
        snippet_node = item.select_one(".res-desc, .summary, .res-rich-text")
        hit = _mk(
            title,
            url,
            snippet_node.get_text(" ", strip=True) if snippet_node is not None else "",
        )
        if hit is None:
            continue
        seen.add(hit.title)
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


def search_sogou_mobile(query: str, limit: int) -> list[SearchHit]:
    """搜狗移动版 (m.sogou.com)。"""
    resp = get_session().get(
        "https://m.sogou.com/web/searchList.jsp",
        params={"keyword": query},
        headers=MOBILE_HEADERS,
    )
    resp.raise_for_status()
    text = resp.text
    if resp.status_code in (403, 429) or "antispider" in text.lower():
        raise RuntimeError("被搜狗移动版反爬拦截")

    soup = _soup(text)
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select(".vrwrap, .results .vrwrap, .rb"):
        link = item.select_one("h3 a, a.vr-title, a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title or title in seen:
            continue
        url = _pick_href(link)
        snippet_node = item.select_one(".text-layout, .str-info, .str_info")
        hit = _mk(
            title,
            url,
            snippet_node.get_text(" ", strip=True) if snippet_node is not None else "",
        )
        if hit is None:
            continue
        seen.add(hit.title)
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


def search_sogou(query: str, limit: int) -> list[SearchHit]:
    """搜狗桌面版 (www.sogou.com)。

    实测限流很严 (3 次里只有 1 次过), 所以排在移动版后面。
    """
    resp = get_session().get(
        "https://www.sogou.com/web", params={"query": query}, headers=BROWSER_HEADERS
    )
    resp.raise_for_status()
    text = resp.text
    if resp.status_code in (403, 429) or "antispider" in text.lower():
        raise RuntimeError("被搜狗反爬拦截")

    soup = _soup(text)
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select(".vrwrap, .rb"):
        link = item.select_one("h3 a, a.vr-title")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title or title in seen:
            continue
        url = _pick_href(link)
        snippet_node = item.select_one(".str-text-info, .text-layout")
        hit = _mk(
            title,
            url,
            snippet_node.get_text(" ", strip=True) if snippet_node is not None else "",
        )
        if hit is None:
            continue
        seen.add(hit.title)
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


def search_baidu(query: str, limit: int) -> list[SearchHit]:
    """百度 (www.baidu.com)。

    实测在本机网络下**三次全部被反爬拦截**, 保留它只是为了在别的网络
    环境里还有得选。排在靠后位置, 不浪费降级链的时间预算。
    """
    resp = get_session().get(
        "https://www.baidu.com/s", params={"wd": query}, headers=BROWSER_HEADERS
    )
    resp.raise_for_status()
    text = resp.text
    if resp.status_code in (403, 429) or "wappass.baidu.com" in text:
        raise RuntimeError("被百度反爬拦截")

    soup = _soup(text)
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select("div.result, div.c-container"):
        link = item.select_one("h3 a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title or title in seen:
            continue
        url = _pick_href(link)
        snippet_node = item.select_one(".c-abstract, .content-right_8Zs40")
        hit = _mk(
            title,
            url,
            snippet_node.get_text(" ", strip=True) if snippet_node is not None else "",
        )
        if hit is None:
            continue
        seen.add(hit.title)
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


def search_bing_rss(query: str, limit: int) -> list[SearchHit]:
    """Bing 的 RSS 输出 (``format=rss``)。

    比抓 HTML 稳得多 —— RSS 是给程序用的, 没有反爬那套东西, 而且
    实测最快 (0.5s)。

    代价: **中文相关性差**。实测英文查询 3/3 相关, 中文只有 2/3 ——
    Bing 会把中文查询降级成"百科首页"这类无关结果。所以它排在
    国内源之后, 只在前面的都失败时兜底。
    """
    resp = get_session().get(
        "https://www.bing.com/search",
        params={"q": query, "format": "rss", "count": str(max(limit, 10))},
        headers=BROWSER_HEADERS,
    )
    resp.raise_for_status()

    soup = _soup(resp.text)
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select("item"):
        title_el = item.select_one("title")
        link_el = item.select_one("link")
        desc_el = item.select_one("description")
        if title_el is None or link_el is None:
            continue
        title = title_el.get_text(" ", strip=True)
        if not title or title in seen:
            continue
        hit = _mk(
            title,
            link_el.get_text(" ", strip=True),
            desc_el.get_text(" ", strip=True) if desc_el is not None else "",
        )
        if hit is None:
            continue
        seen.add(hit.title)
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


def search_ddg(query: str, limit: int) -> list[SearchHit]:
    """DuckDuckGo (通过 ddgs 库)。

    排在最后: 实测平均 2.1s 且经常空手而归, 但它是唯一不依赖国内
    站点结构的源, 在别的网络环境里是最后的救命稻草。
    """
    from ddgs import DDGS

    with DDGS(timeout=15) as client:
        raw = list(client.text(query, max_results=limit))

    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in raw:
        title = str(item.get("title") or "").strip()
        url = str(item.get("href") or item.get("url") or "").strip()
        if not title or title in seen:
            continue
        hit = _mk(title, url, str(item.get("body") or ""))
        if hit is None:
            continue
        seen.add(hit.title)
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


#: 降级链。顺序 = 实测"成功率 × 有 URL × 相关性"从高到低。
#:
#: 注意不是按速度排 —— ``ddg`` 有时 0.5s 就返回, 但平均 2.1s 且经常
#: 空手而归; ``bing-rss`` 最快 (0.5s) 但中文相关性只有 2/3。
PROVIDERS: tuple[tuple[str, Any], ...] = (
    ("sm", search_sm),
    ("360-m", search_360_mobile),
    ("sogou-m", search_sogou_mobile),
    ("360", search_360),
    ("bing-rss", search_bing_rss),
    ("sogou", search_sogou),
    ("baidu", search_baidu),
    ("ddg", search_ddg),
)

__all__ = [
    "PROVIDERS",
    "search_360",
    "search_360_mobile",
    "search_baidu",
    "search_bing_rss",
    "search_ddg",
    "search_sm",
    "search_sogou",
    "search_sogou_mobile",
]
