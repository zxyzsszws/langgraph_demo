"""搜索源 —— 每个源一个函数, 签名统一。

设计要点
========

**一个源一个函数**, 全部返回 ``list[SearchHit]``, 抛异常表示"这个源不可用"。
降级链由 :mod:`anvil.search.retriever` 负责, 这里只管把结果挖出来。

**URL 必须留住**
----------------

这是本模块存在的核心理由。早期版本的源列表把 ``sm`` (神马搜索) 排在
第一位, 它又快 (0.6s) 又相关, 但它解析标题时选的是 ``.qk-title-text``
—— 那是个 ``<div>``, 真正的地址在它的**父级** ``<a href>`` 上。
于是 ``hit.url`` 恒为空字符串, 而格式化时"URL 为空就跳过"，
最终结果里**一个 URL 都没有**。

模型拿不到来源地址就没法引用, 用户也没法点开验证。所以这里的规则是:

    **URL 为空的命中一律丢弃。**

宁可少几条, 也不给模型看"有标题但没出处"的东西 —— 那是最容易诱发
幻觉的形态。

源的实测表现 (本机网络, 2026-11)
--------------------------------

============  ====  ====  =====  ====
源            成功  有URL  相关   耗时
============  ====  ====  =====  ====
sm            3/3   0/3   3/3    0.6s  <- 修了 URL 提取后可用
360-m         3/3   3/3   3/3    0.9s
360           3/3   3/3   3/3    0.9s
sogou-m       3/3   3/3   3/3    0.8s
bing-rss      3/3   3/3   2/3    0.5s
baidu         0/3   -     -      -     <- 全被拦
sogou         1/3   1/3   1/3    0.6s  <- 限流严
ddg           2/3   2/3   2/3    2.1s  <- 慢且不稳
============  ====  ====  =====  ====

顺序按"成功率 × 有 URL × 相关性"排, 不按单纯的速度 —— ``ddg`` 最快
的一档是 0.5s, 但它 2.1s 平均且经常空手而归。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: 桌面版 UA
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

#: 移动版 UA —— 移动站与桌面站的反爬策略分开, 移动版通常更宽松
MOBILE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
        "Mobile/15E148 Safari/604.1"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

#: 搜索引擎会把命中词拆开加空格, 比对中文关键词前先抹掉「汉字之间的空格」
CJK_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")


@dataclass(frozen=True)
class SearchHit:
    """一条搜索结果。

    Attributes:
        title: 标题。
        url: 真实地址。**不允许为空** —— 空地址的命中在
            :func:`anvil.search.retriever.collect` 里被丢弃。
        snippet: 摘要, 可能是空串。
    """

    title: str
    url: str
    snippet: str = ""


def _clean_url(url: str) -> str:
    """清洗链接, 返回空串表示这个链接不能用。

    处理三件事:

    1. 协议相对链接 (``//example.com/x``) 补上 ``https:``
    2. 跳转包装 (``https://www.example.com/link?url=REAL``) 拆出真实地址
    3. 非 http(s) 的地址 (``javascript:``, ``#``, ``mailto:``) 直接丢掉
    """
    url = (url or "").strip()
    if not url:
        return ""

    if url.startswith("//"):
        url = "https:" + url

    # 常见的跳转包装
    for wrapper in ("url=", "target=", "u=", "link="):
        if wrapper in url and url.startswith("http"):
            tail = url.split(wrapper, 1)[1]
            tail = tail.split("&", 1)[0]
            if tail.startswith("http"):
                url = tail

    if not url.startswith(("http://", "https://")):
        return ""
    return url


def _pick_href(node) -> str:
    """从一个节点（或其祖先）里找出真实链接。

    神马搜索的标题文本在 ``<div class="qk-title-text">`` 里, 地址在它的
    父级 ``<a href>`` 上; 360 的标题文本直接带 ``href``。两种结构都要
    能取到, 所以先看自己, 再往上找最近的带 ``href`` 的 ``<a>``。
    """
    if node is None:
        return ""
    href = (node.get("href") or "").strip()
    if href:
        return href
    ancestor = node.find_parent("a", href=True)
    if ancestor is not None:
        return (ancestor.get("href") or "").strip()
    return ""


def _mk(title: str, url: str, snippet: str = "") -> SearchHit | None:
    """构造一条命中; 标题太短或 URL 无效时返回 ``None``。

    "标题太短"是有意义的过滤: 搜索页上偶尔会出现「更多」「下一页」
    这类导航链接, 它们不是结果。
    """
    title = (title or "").strip()
    url = _clean_url(url)
    if len(title) < 6 or not url:
        return None
    return SearchHit(title=title, url=url, snippet=(snippet or "").strip())
