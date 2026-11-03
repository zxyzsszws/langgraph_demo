"""搜索降级链 —— 多源依次尝试, 拿到相关结果就停。

设计要点 (每一条都是被真实限流教出来的)
========================================

1. **源之间串行降级**: 只对真正可能返回结果的源依次尝试。并发竞速在
   搜索引擎上是反效果 —— 它会成倍放大请求量, 让所有源一起被限流。
2. **超时预算**: 整个 ``invoke`` 有硬上限 (deadline), 到点就放弃,
   让 agent 继续往下走, 而不是卡死。
3. **query 级缓存**: 同一检索式只真正打一次网络。
4. **被限流的源自动冷却**: 搜索站点按 IP 限流 (360 会返回「访问异常页面」,
   搜狗会跳 antispider)。某个源一旦被拦, 就给它一段冷却期, 期间直接
   跳过, 避免每次搜索都把预算浪费在已知会被拒的请求上。
5. **URL 为空的命中一律丢弃**: 见 :mod:`anvil.search.providers`。
6. **主动节流**: 两次搜索请求之间的最小间隔。限流按 IP 算, 所以这个
   间隔是全局的, 不是按站点。
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Callable

from .providers import CJK_SPACE_RE, SearchHit
from .sources import PROVIDERS

#: 两次搜索请求之间的最小间隔 (秒)。限流按 IP 算, 所以是全局的。
MIN_INTERVAL = 2.5

#: 源被限流后的冷却时长 (秒)
COOLDOWN = 120.0

#: 相关性判定: 命中词数下限
_MIN_MATCHED = 2


def query_tokens(query: str) -> set[str]:
    """把检索式切成可比较的 token 集合。

    中文按 2 字滑窗 (比 3 字更容易在改写后仍然重叠), 英文/数字按词。
    """
    tokens: set[str] = set()
    for word in (query or "").split():
        word = word.strip().strip('"\'“”‘’')
        if not word:
            continue
        if word.isascii():
            if len(word) >= 2:
                tokens.add(word.lower())
        elif len(word) <= 2:
            tokens.add(word)
        else:
            for i in range(len(word) - 1):
                tokens.add(word[i : i + 2])
    return tokens


def looks_relevant(query: str, hits: list[SearchHit]) -> bool:
    """粗粒度相关性检查。

    目标是识别「假装成功但整页无关」的搜索源 —— Bing HTML 会把中文
    查询降级成「中华人民共和国_百度百科」这种百科首页, 让它们降级。

    中文没有空格分词, 而且搜索引擎常把命中词拆开加空格 (360 会把
    「国产算力芯片」渲染成「国产 智能 算力芯片」), 所以:

    1. 比对前先抹掉「汉字之间的空格」;
    2. 中文词按 2 字滑窗切分, 只要一个片段命中就算这个词相关;
    3. 判定看的是**最相关的那一条**, 而不是整页平均 —— 检索式往往很长
       (「工信部 2025年 全国算力总规模 …」), 要求整页命中 1/3 的词会让
       真正相关的结果被误杀。
    """
    if not hits:
        return False

    query = (query or "").strip()
    if not query:
        return True

    groups: list[set[str]] = []
    for word in query.split():
        word = word.strip()
        if not word:
            continue
        if word.isascii():
            if len(word) >= 2:
                groups.append({word.lower()})
        elif len(word) <= 2:
            groups.append({word})
        else:
            groups.append({word[i : i + 2] for i in range(len(word) - 1)})

    if not groups:
        return True

    best = 0
    for hit in hits:
        blob = f"{hit.title} {hit.snippet} {hit.url}".lower()
        blob = CJK_SPACE_RE.sub("", blob)
        matched = sum(1 for group in groups if any(t in blob for t in group))
        best = max(best, matched)

    return best >= _MIN_MATCHED or best >= max(1, (len(groups) + 2) // 3)


class SearchRetriever:
    """多搜索源降级 + 全局并发闸门 + query 级缓存。

    暴露 :meth:`invoke` (返回给模型的文本) 和 :meth:`search`
    (返回结构化的 :class:`SearchHit` 列表)。
    """

    def __init__(
        self,
        *,
        max_results: int = 5,
        timeout: int = 20,
        deadline: float | None = None,
        max_concurrency: int = 1,
        cache_size: int = 256,
        cooldown: float = COOLDOWN,
        warm_up: bool = True,
        providers: tuple[tuple[str, Callable[[str, int], list[SearchHit]]], ...] | None = None,
        sources: list[str] | None = None,
    ) -> None:
        self.max_results = max_results
        self.timeout = timeout
        #: 单次 invoke 的硬上限 (秒): 超时就放弃, 让 agent 继续往下走
        self.deadline = float(deadline if deadline is not None else timeout)
        self._providers = providers if providers is not None else PROVIDERS
        if sources:
            # 只保留用户指定的源, 并按用户给的顺序重排
            wanted = {s.strip() for s in sources if s and s.strip()}
            by_name = dict(self._providers)
            self._providers = tuple(
                (name, by_name[name]) for name in sources if name in by_name
            )

        self._cache: OrderedDict[str, list[SearchHit]] = OrderedDict()
        self._cache_size = cache_size
        self._cache_lock = threading.Lock()

        # 并发闸门: 同一时刻只允许 N 个搜索请求在飞
        self._gate = threading.Semaphore(max(1, max_concurrency))

        # 源名 -> 冷却截止时间 (monotonic)
        self._cooldown_until: dict[str, float] = {}
        self._cooldown = cooldown

        # 主动节流: 两次请求之间的最小间隔 (全局, 限流按 IP 算)
        self._min_interval = MIN_INTERVAL
        self._last_request = 0.0
        self._throttle_lock = threading.Lock()

        self._warmed = not warm_up
        """首次搜索前是否要预热 (访问首页拿 cookie)。

        预热会发**真实网络请求**, 单测里要关掉, 否则会污染 deadline 计时。
        """

        # 最近一次成功的结果 (限流时的 stale 兜底)
        self._recent: list[SearchHit] = []

    # ------------------------------------------------------------- 构造
    @classmethod
    def from_settings(cls, settings, *, warm_up: bool = True) -> "SearchRetriever":
        """按 :class:`~anvil.config.Settings` 构造。

        配置优先级和其他地方一致: **环境变量 > settings.json > 代码默认**,
        因为 ``Settings`` 自己已经叠好了三层。

        Args:
            settings: :class:`Settings` 实例。
            warm_up: 首次搜索前是否预热 (拿 cookie)。测试里要关掉。
        """
        return cls(
            max_results=getattr(settings, "search_max_results", 6),
            timeout=getattr(settings, "search_timeout", 25),
            deadline=getattr(settings, "search_deadline", 25),
            max_concurrency=1,
            sources=list(getattr(settings, "search_sources", None) or []) or None,
            warm_up=warm_up,
        )

    # ------------------------------------------------------------- 缓存
    def _cache_get(self, key: str) -> list[SearchHit] | None:
        with self._cache_lock:
            hits = self._cache.get(key)
            if hits is not None:
                self._cache.move_to_end(key)
            return hits

    def _cache_put(self, key: str, hits: list[SearchHit]) -> None:
        with self._cache_lock:
            self._cache[key] = hits
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)

    # ------------------------------------------------------------- 冷却
    def _in_cooldown(self, name: str) -> bool:
        return time.monotonic() < self._cooldown_until.get(name, 0.0)

    def _cool_down(self, name: str) -> None:
        self._cooldown_until[name] = time.monotonic() + self._cooldown

    # ------------------------------------------------------------- 节流
    def _throttle(self) -> None:
        """保证两次请求之间至少隔 ``_min_interval`` 秒。"""
        with self._throttle_lock:
            now = time.monotonic()
            wait = self._last_request + self._min_interval - now
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
            self._last_request = now

    # ------------------------------------------------------------- 预热
    def _ensure_warm(self) -> None:
        if self._warmed:
            return
        self._warmed = True
        try:
            from .session import get_session

            get_session().warm_up()
        except Exception:  # noqa: BLE001 - 预热失败不影响后续
            pass

    # ------------------------------------------------------------- 主逻辑
    def search(self, query: str) -> list[SearchHit]:
        """搜索, 返回带 URL 的命中列表。

        依次尝试各源, 第一个返回**相关**结果的源就赢。
        """
        query = (query or "").strip()
        if not query:
            return []

        cached = self._cache_get(query)
        if cached is not None:
            return list(cached)

        self._ensure_warm()

        errors: list[str] = []
        started = time.monotonic()

        for name, provider in self._providers:
            remaining = self.deadline - (time.monotonic() - started)
            if remaining <= 0.5:
                errors.append(f"{name}: skipped (out of time budget)")
                break

            if self._in_cooldown(name):
                errors.append(f"{name}: cooling down")
                continue

            try:
                self._gate.acquire()
                try:
                    self._throttle()
                    hits = provider(query, self.max_results)
                finally:
                    self._gate.release()
            except Exception as exc:  # noqa: BLE001 - 任何源失败都继续降级
                msg = str(exc)
                if _is_throttled(exc):
                    self._cool_down(name)
                errors.append(f"{name}: {msg[:120]}")
                continue

            # **URL 为空的命中一律丢弃** —— 没有出处的结果没法引用,
            # 给了模型只会诱发幻觉。
            usable = [h for h in hits if h.url]
            if not usable:
                errors.append(f"{name}: no result with a usable URL")
                continue

            if not looks_relevant(query, usable):
                errors.append(f"{name}: results look irrelevant")
                continue

            self._cache_put(query, usable)
            self._recent = usable
            return list(usable)

        # 全都失败了 —— 拿最近一次成功的结果兜底 (stale but better than nothing)
        if self._recent:
            self._cache_put(query, self._recent)
            return list(self._recent)

        raise SearchError(
            "No search source returned usable results. " + "; ".join(errors),
            causes=errors,
        )

    def invoke(self, query: str) -> str:
        """搜索并格式化成给模型看的文本。"""
        try:
            hits = self.search(query)
        except SearchError as exc:
            return f"Search failed: {exc}"
        return format_hits(query, hits)


class SearchError(RuntimeError):
    """搜索失败。

    Attributes:
        causes: 每个源的失败原因。
    """

    def __init__(self, message: str, causes: list[str] | None = None) -> None:
        super().__init__(message)
        self.causes = causes or []


def _is_throttled(exc: Exception) -> bool:
    """判断异常是不是"被限流"。

    各家的表现不一样:

    * HTTP 403 / 429
    * 「访问异常」「反爬」「antispider」「验证码」这类页面文案
    * ddgs 的 "No results found" (它把限流也归到这里)

    marker 列表比 ``report_agent`` 的那份多两项 —— 「反爬」和
    「验证码」。前者是神马搜索被拦时的原文 (见 ``report_agent/config.py``
    的 ``_is_throttled``), 后者是 360 桌面版跳验证码时的提示。
    少了它们, 被限流的源会进不了冷却表, 每次搜索都要在它身上浪费一次
    超时。
    """
    text = str(exc).lower()
    if any(
        k in text
        for k in (
            "403",
            "429",
            "访问异常",
            "反爬",
            "antispider",
            "captcha",
            "验证码",
        )
    ):
        return True
    if isinstance(exc, Exception) and "no results found" in text:
        return True
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status in (403, 429):
        return True
    response = getattr(exc, "response", None)
    if response is not None and getattr(response, "status_code", None) in (403, 429):
        return True
    return False


def format_hits(query: str, hits: list[SearchHit]) -> str:
    """把命中格式化成给模型看的文本。

    格式是刻意的: **每条都必须带 URL**, 且编号清晰。模型要引用来源,
    就需要一个能原样抄进回答里的地址。
    """
    if not hits:
        return f"No results for {query!r}."

    lines = [f"Search results for {query!r} ({len(hits)} results):"]
    for i, hit in enumerate(hits, 1):
        lines.append(f"{i}. {hit.title}")
        lines.append(f"   URL: {hit.url}")
        if hit.snippet:
            lines.append(f"   {hit.snippet}")
    return "\n".join(lines)


__all__ = [
    "COOLDOWN",
    "MIN_INTERVAL",
    "SearchError",
    "SearchHit",
    "SearchRetriever",
    "format_hits",
    "looks_relevant",
    "query_tokens",
]
