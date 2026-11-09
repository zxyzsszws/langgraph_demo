"""网页正文抓取 —— 把 URL 变成模型能读的文字。

搜索只给标题和摘要。要回答"这篇文章具体说了什么", 模型得能读到正文。

抓完要做的事
============

1. **剥掉噪音**: script / style / nav / header / footer / aside / 导航栏
   这些标签里的文字不是正文, 留着会浪费大量 token。
2. **挑正文容器**: 优先 ``<article>`` / ``<main>`` / 正文 div;
   找不到就退回整页文本。
3. **压缩空白**: HTML 里的换行和缩进对模型没有信息量。
4. **截断**: 页面可能有几十万字。超出预算的部分直接砍掉, 并告诉模型
   还有多少 —— 让它知道"这不是全文"。

安全
====

这是 SSRF 入口, 必须挡住内网地址 (``http://127.0.0.1``、``169.254.169.254``
这类云元数据端点)。解析 DNS 之后**检查真实 IP**, 而不是只看域名 ——
``http://evil.com/`` 完全可以解析到 ``127.0.0.1``。
"""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlparse

from .providers import BROWSER_HEADERS
from .session import get_session

#: 抓回来的正文最多保留多少字符
DEFAULT_MAX_CHARS = 20000

#: 抓取超时 (秒)
DEFAULT_TIMEOUT = 20

#: 这些标签里的内容直接丢掉
_DROP_TAGS = (
    "script",
    "style",
    "noscript",
    "nav",
    "header",
    "footer",
    "aside",
    "form",
    "iframe",
    "svg",
    "button",
)

#: 优先作为正文容器的选择器, 按优先级排
_CONTENT_SELECTORS = (
    "article",
    "main",
    "[role=main]",
    "#content",
    ".article-content",
    ".post-content",
    ".entry-content",
    ".content",
)

_MULTI_BLANK = re.compile(r"\n{3,}")
_SPACES = re.compile(r"[ \t]{2,}")


class FetchError(RuntimeError):
    """抓取失败。"""


def is_safe_url(url: str) -> bool:
    """判断 URL 是否允许抓取。

    挡掉:

    * 非 http(s) 协议 (``file://``, ``gopher://`` …)
    * 指向内网/回环/链路本地的主机
    * 主机名解析到内网 IP 的情况 (DNS rebinding 的基本防护)
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = parsed.hostname
    if not host:
        return False

    # 字面量 IP
    try:
        addr = ipaddress.ip_address(host)
        return not _is_private(addr)
    except ValueError:
        pass

    # 域名: 解析后逐个检查
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        raw = info[4][0]
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            return False
        if _is_private(addr):
            return False
    return True


def _is_private(addr) -> bool:
    """内网 / 回环 / 保留地址都算不安全。"""
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def _extract_text(html: str) -> tuple[str, str]:
    """从 HTML 里提取正文。

    Returns:
        ``(title, text)``。找不到正文容器时 ``text`` 是整页文本。
    """
    from bs4 import BeautifulSoup

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:  # noqa: BLE001
        soup = BeautifulSoup(html, "html.parser")

    title = ""
    if soup.title and soup.title.string:
        title = soup.title.string.strip()
    if not title and soup.h1:
        title = soup.h1.get_text(" ", strip=True)

    for tag in soup(list(_DROP_TAGS)):
        tag.decompose()

    node = None
    for selector in _CONTENT_SELECTORS:
        found = soup.select_one(selector)
        if found is not None and len(found.get_text(strip=True)) > 200:
            node = found
            break

    if node is None:
        body = soup.body or soup
        text = body.get_text("\n", strip=True)
    else:
        text = node.get_text("\n", strip=True)

    # 压缩空白
    text = _SPACES.sub(" ", text)
    text = "\n".join(ln.strip() for ln in text.splitlines())
    text = _MULTI_BLANK.sub("\n\n", text)
    return title, text.strip()


#: 跟随 JS 重定向的最大层数
#:
#: 有些站点用 ``<script>window.location=...</script>`` 或
#: ``<meta http-equiv="refresh">`` 跳转, 而不是 HTTP 3xx。
#: GitHub Pages、ReadTheDocs、Netlify 站点都这么干 —— 它们的
#: ``.html`` 页面只剩一个跳转壳, 不跟过去就只能拿到
#: ``[Redirecting...]`` 这种没用的东西。
#:
#: 限制层数是防环: A 跳 B、B 跳 A 会无限循环。
_MAX_REDIRECTS = 3

#: 识别「这是一个跳转壳」的标志
#:
#: 注意要允许尾部的标点 —— 实际页面写的是 ``Redirecting...``,
#: 不是 ``Redirecting``。第一版正则没考虑省略号, 结果跳转壳识别不出来,
#: 抓回来的正文就是一句 "Redirecting..."。
_REDIRECT_TITLE_RE = re.compile(
    r"^\s*(redirect(ing)?|moved|跳转|页面已移动)\s*[.…]*\s*$", re.IGNORECASE
)


def _extract_redirect_target(html: str, base_url: str) -> str:
    """从跳转壳页面里找出真正要去的地址。

    看三处, 按可靠性排:

    1. ``<meta http-equiv="refresh" content="0; url=...">``
    2. ``<script>`` 里的 ``location.replace(...)`` / ``location.href = ...``
    3. ``<link rel="canonical">``

    canonical 排最后但不能省 —— langchain-ai.github.io 的重定向壳
    就是这么写的:

    .. code-block:: html

        <title>Redirecting...</title>
        <link rel="canonical" href="https://docs.langchain.com/oss/...">
        <script>var anchor=...;location.href = "https://docs.langchain.com/..."</script>

    Returns:
        绝对地址; 找不到就返回空串。
    """
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin

    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:  # noqa: BLE001
        return ""

    # 1. meta refresh
    for meta in soup.find_all("meta"):
        if (meta.get("http-equiv") or "").lower() != "refresh":
            continue
        content = meta.get("content") or ""
        m = re.search(r"url\s*=\s*['\"]?([^'\";\s]+)", content, re.IGNORECASE)
        if m:
            return urljoin(base_url, m.group(1).strip())

    # 2. script 里��� location
    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        m = re.search(
            r"location\.(?:replace|assign)\s*\(\s*['\"]([^'\"]+)['\"]", text
        ) or re.search(
            r"location\.href\s*=\s*['\"]([^'\"]+)['\"]", text
        )
        if m:
            return urljoin(base_url, m.group(1).strip())

    # 3. canonical
    for link in soup.find_all("link"):
        rel = link.get("rel") or []
        if isinstance(rel, str):
            rel = [rel]
        if "canonical" in [r.lower() for r in rel]:
            href = (link.get("href") or "").strip()
            if href:
                return urljoin(base_url, href)

    return ""


def _looks_like_redirect_shell(html: str) -> bool:
    """判断这个页面是不是一个跳转壳（而不是真文章）。"""
    from bs4 import BeautifulSoup

    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:  # noqa: BLE001
        return False
    title = soup.title.get_text(strip=True) if soup.title else ""
    if not _REDIRECT_TITLE_RE.match(title):
        return False
    # 标题像 "Redirecting" 时, 正文应该也短
    body = soup.body.get_text(" ", strip=True) if soup.body else ""
    return len(body) < 200


def fetch(
    url: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    timeout: int = DEFAULT_TIMEOUT,
) -> str:
    """抓取 URL 的正文。

    Args:
        url: 目标地址。
        max_chars: 正文最多保留多少字符。
        timeout: 单次请求超时 (秒)。

    Returns:
        形如 ``"[Title]\\n\\n正文……"`` 的文本。超长时会附上截断说明。

    Raises:
        FetchError: 地址不安全、请求失败、或页面没有正文。
    """
    url = (url or "").strip()
    if not url:
        raise FetchError("Empty URL.")
    if not is_safe_url(url):
        raise FetchError(
            f"Refusing to fetch {url!r}: not a public http(s) address."
        )

    visited: set[str] = set()
    html = ""
    final_url = url
    for _ in range(_MAX_REDIRECTS + 1):
        if url in visited:
            raise FetchError(f"Redirect loop detected at {url!r}.")
        visited.add(url)

        html, final_url = _fetch_once(url, timeout=timeout)
        if not _looks_like_redirect_shell(html):
            break

        target = _extract_redirect_target(html, final_url)
        if not target or target == final_url:
            break
        if not is_safe_url(target):
            raise FetchError(f"Refusing to follow redirect to {target!r}.")
        url = target
    else:
        # 循环跑完还没拿到非跳转壳的页面
        raise FetchError(f"Too many redirects while fetching {url!r}.")

    return _render(html, final_url, max_chars=max_chars)


def _fetch_once(url: str, *, timeout: int) -> tuple[str, str] | None:
    """请求一次, 返回 ``(html, 最终地址)``。失败抛 :class:`FetchError`。"""
    try:
        resp = get_session().get(url, headers=BROWSER_HEADERS, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"Request failed: {exc}") from exc

    status = getattr(resp, "status_code", 0)
    if status >= 400:
        raise FetchError(f"HTTP {status} for {url}")

    content_type = ""
    try:
        content_type = (resp.headers.get("Content-Type") or "").lower()
    except Exception:  # noqa: BLE001
        pass
    if content_type and "html" not in content_type and "text" not in content_type:
        raise FetchError(
            f"Unsupported content type {content_type!r} for {url} "
            "(only HTML and plain text are extracted)."
        )

    return resp.text, getattr(resp, "url", url) or url


def _render(html: str, url: str, *, max_chars: int) -> str:
    """把 HTML 渲染成给模型看的文本。"""
    title, text = _extract_text(html)
    if not text:
        raise FetchError(f"No readable text found at {url}")

    header = f"[{title}]" if title else f"[{url}]"
    if len(text) > max_chars:
        text = text[:max_chars] + (
            f"\n\n[Truncated: the page has {len(text)} characters, "
            f"showing the first {max_chars}.]"
        )
    return f"{header}\n\n{text}"


__all__ = [
    "DEFAULT_MAX_CHARS",
    "DEFAULT_TIMEOUT",
    "FetchError",
    "fetch",
    "is_safe_url",
]
