"""带 cookie 的 HTTP 会话 (线程本地)。

搜索引擎的反爬很看重 cookie: 裸请求会被当成爬虫, 返回「访问异常页面」
或跳 antispider。先访问一次首页拿 cookie, 再请求搜索页, 成功率会高很多。

线程本地
========

``requests.Session`` 不是线程安全的。搜索可能在多个线程里并发发生
(比如 agent 同时发几个查询), 共用一个 Session 会导致 cookie 互相覆盖,
于是并发越高越容易被判定为爬虫。
"""

from __future__ import annotations

import threading
from typing import Any

from .providers import BROWSER_HEADERS

#: 预热要访问的首页 —— 拿到 cookie 就行, 内容无所谓
_WARMUP_URLS = (
    "https://yz.m.sm.cn/",
    "https://m.so.com/",
)


class Session:
    """线程本地的 HTTP 会话。"""

    def __init__(self) -> None:
        self._local = threading.local()
        self._warmed: set[str] = set()
        self._lock = threading.Lock()

    def _session(self) -> Any:
        session = getattr(self._local, "session", None)
        if session is None:
            import requests

            session = requests.Session()
            session.headers.update(BROWSER_HEADERS)
            self._local.session = session
        return session

    def get(
        self,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        timeout: int = 20,
    ) -> Any:
        """发一个 GET 请求。

        ``headers`` 只作用于这一次请求 —— 桌面版和移动版的 UA 不能同时
        挂在同一个 Session 上, 否则后一次请求会被前一次的头覆盖。
        """
        session = self._session()
        old: dict[str, str] = {}
        if headers:
            old = {k: session.headers.get(k) for k in headers}
            session.headers.update(headers)
        try:
            return session.get(url, params=params or {}, timeout=timeout)
        finally:
            for key, value in old.items():
                if value is None:
                    session.headers.pop(key, None)
                else:
                    session.headers[key] = value

    def warm_up(self, urls: tuple[str, ...] = _WARMUP_URLS) -> None:
        """访问首页拿 cookie。失败无所谓 —— 只是成功率的问题。

        每个 URL 只预热一次。预热会发**真实网络请求** (每个最多 10s),
        单测里要关掉, 否则会污染计时。
        """
        for url in urls:
            with self._lock:
                if url in self._warmed:
                    continue
                self._warmed.add(url)
            try:
                self._session().get(url, timeout=10)
            except Exception:  # noqa: BLE001 - 预热失败不影响后续
                pass


_SESSION = Session()


def get_session() -> Session:
    """返回全局会话。"""
    return _SESSION


__all__ = ["Session", "get_session"]
