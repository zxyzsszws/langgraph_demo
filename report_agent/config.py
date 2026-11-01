"""配置与依赖注入。

这里是「全部外部依赖」的唯一入口:

- ``Settings``              : 从环境变量 / ``.env`` 读取配置
- ``create_chat_model``     : LLM 工厂 (OpenAI Chat Completions 协议)
- ``RobustSearchRetriever`` : 360 / 搜狗 / Bing / DDGS 多源降级搜索
- ``build_research_agent``  : 带搜索工具的 ReAct 调研 agent

测试时把 ``llm_factory`` / ``search_retriever`` / ``research_agent`` 直接塞进
``Settings`` 即可完全离线运行, 不需要真实网络和真实模型。
"""

from __future__ import annotations

import functools
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool, tool
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- 默认值
# 注意: 模型是 DeepSeek, 但走的是 OpenAI Chat Completions 协议
DEFAULT_BASE_URL = "http://127.0.0.1:3065/v1"
DEFAULT_API_KEY = "sk-a2a-e8343f4fa956f521026e6f65de52b163"
DEFAULT_MODEL = "workbuddycn-deepseek-v4.1-flash"
"""默认主模型。

选型依据 (本机代理实测): flash 系列最稳最快 —— 约 3-7s 返回,
``with_structured_output(method="function_calling")`` 与工具调用都正常。
``json_schema`` 方式本代理一律返回 ValidationError, 所以 function_calling
是主路径、json_schema 只是理论上的兜底。
"""

# 直接请求 HTML 搜索页时必须带浏览器 UA, 否则会被当成爬虫或用验真页拦截
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# 移动版 UA: 移动站与桌面站的反爬策略分开, 移动版通常更宽松
_MOBILE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
        "Mobile/15E148 Safari/604.1"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# 搜索引擎会把命中词拆开加空格, 比对中文关键词前先抹掉「汉字之间的空格」
_CJK_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")


class Settings(BaseSettings):
    """运行配置。字段均可用 ``REPORT_*`` 环境变量覆盖。"""

    model_config = SettingsConfigDict(
        env_prefix="REPORT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        arbitrary_types_allowed=True,
        populate_by_name=True,
    )

    # ---- LLM (OpenAI Chat Completions 协议)
    openai_api_url: str = DEFAULT_BASE_URL
    openai_api_key: str = DEFAULT_API_KEY
    chat_model_name: str = Field(
        DEFAULT_MODEL,
        validation_alias=AliasChoices("REPORT_CHAT_MODEL", "chat_model_name"),
    )
    writer_model_name: str | None = Field(
        None,
        validation_alias=AliasChoices("REPORT_WRITER_MODEL", "writer_model_name"),
        description="撰写/修订/组装阶段使用的模型, 为空则复用主模型",
    )
    temperature: float = 0.3
    request_timeout: int = 180
    max_retries: int = 2
    """结构化输出解析失败时的重试次数。"""
    stage_timeout: int = 300
    """单个阶段 (plan/write/review/assemble 等) 的墙钟预算 (秒)。

    上游排队时单次请求可能挂 1-3 分钟, 没有这个上限, 一次组装就能把整轮
    工作流拖到超时。超出预算时抛错, 由节点走降级路径。
    """

    # ---- 搜索
    tavily_api_key: str = ""
    max_search_results: int = 5
    search_timeout: int = 30
    """单次搜索的硬上限 (秒)。ddgs 实测 5-25s 波动, 低于 20 容易全超时。"""

    # ---- 工作流
    max_revisions: int = Field(
        2, validation_alias=AliasChoices("REPORT_MAX_REVISIONS", "max_revisions")
    )
    max_sections: int = 6
    max_research_steps: int = 8
    """单个章节的调研 agent 最大步数 (防止死循环)。"""

    # ---- 依赖注入 (测试可覆盖)
    llm_factory: Callable[[Settings, str], BaseChatModel] | None = None
    search_retriever: Any = None
    research_agent: Any = None

    # ---- 只读派生值
    @property
    def writer_model(self) -> str:
        return self.writer_model_name or self.chat_model_name


# ---------------------------------------------------------------- LLM
@functools.lru_cache(maxsize=32)
def _cached_chat_model(
    base_url: str, api_key: str, model: str, temperature: float, timeout: int
) -> BaseChatModel:
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key,
        temperature=temperature,
        timeout=timeout,
        # 重试统一交给上层 _invoke_structured 控制:
        # 客户端再自动重试 2 次会和外层重试相乘 (3×2×2=18 次请求),
        # 遇到上游排队 503 时能把一次调用拖到十几分钟。
        max_retries=0,
        # 协议是 OpenAI Chat Completions, 不是 Responses API
        use_responses_api=False,
    )


def create_chat_model(settings: Settings, purpose: str = "chat") -> BaseChatModel:
    """LLM 工厂。``purpose`` ∈ plan/research/write/review/revise/assemble。

    README 里「各阶段各用一个模型」: 撰写类阶段可用 ``writer_model_name`` 单独指定。
    """
    if settings.llm_factory is not None:
        return settings.llm_factory(settings, purpose)

    model = (
        settings.writer_model
        if purpose in {"write", "revise", "assemble"}
        else settings.chat_model_name
    )
    return _cached_chat_model(
        settings.openai_api_url,
        settings.openai_api_key,
        model,
        settings.temperature,
        settings.request_timeout,
    )


# ---------------------------------------------------------------- 搜索
@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str


class _SearchSession:
    """带 cookie 的 HTTP 会话 (线程本地)。

    搜索引擎的反爬很看重 cookie: 直接裸请求会被当成爬虫, 返回「访问异常页面」
    或跳 antispider。先访问一次首页拿 cookie, 再请求搜索页, 成功率会高很多。
    """

    def __init__(self) -> None:
        import threading

        self._local = threading.local()

    def _session(self) -> Any:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            session.headers.update(_BROWSER_HEADERS)
            self._local.session = session
        return session

    def get(self, url: str, *, params: dict, headers: dict | None = None) -> Any:
        session = self._session()
        if headers:
            session.headers.update(headers)
        try:
            resp = session.get(url, params=params, timeout=20)
        finally:
            if headers:
                for key in headers:
                    session.headers.pop(key, None)
        return resp

    def warm_up(self, url: str) -> None:
        """先访问一次首页, 拿 cookie。失败无所谓。"""
        try:
            self._session().get(url, timeout=10)
        except Exception:  # noqa: BLE001 - 预热失败不影响后续
            pass


_SEARCH_SESSION = _SearchSession()


def _format_hits(query: str, hits: list[SearchHit]) -> str:
    lines = [f"搜索结果 (query={query!r}, 共 {len(hits)} 条):"]
    for i, hit in enumerate(hits, 1):
        lines.append(f"{i}. {hit.title}")
        if hit.url:
            lines.append(f"   URL: {hit.url}")
        if hit.snippet:
            lines.append(f"   {hit.snippet}")
    return "\n".join(lines)


def _looks_relevant(query: str, hits: list[SearchHit]) -> bool:
    """粗粒度相关性检查。

    目标: 识别「假装成功但整页无关」的搜索源 (Bing HTML 会把中文查询
    降级成「中华人民共和国_百度百科」这种百科首页), 让它们降级。

    中文没有空格分词, 而且搜索引擎常把命中词拆开加空格 (360 会把
    「国产算力芯片」渲染成「国产 智能 算力芯片」), 所以:

    1. 比对前先抹掉「汉字之间的空格」;
    2. 中文词按 3 字滑窗切分, 只要一个片段命中就算这个词相关;
    3. 判定看的是**最相关的那一条**, 而不是整页平均 —— 检索式往往很长
       (「工信部 2025年 全国算力总规模 智能算力占比35% …」), 要求
       整页命中 1/3 的词会让真正相关的结果被误杀。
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
        elif len(word) <= 3:
            groups.append({word})
        else:
            groups.append({word[i : i + 3] for i in range(len(word) - 2)})

    if not groups:
        return True

    # 判定看最相关的那一条: 检索式很长时, 整页平均命中会误杀真结果
    best = 0
    for hit in hits:
        blob = f"{hit.title} {hit.snippet} {hit.url}".lower()
        blob = _CJK_SPACE_RE.sub("", blob)  # 抹掉汉字之间的空格
        matched = sum(1 for group in groups if any(t in blob for t in group))
        best = max(best, matched)

    # 命中词数 ≥ 2, 或 ≥ 检索式词数的 1/3 (至少 1)
    return best >= 2 or best >= max(1, (len(groups) + 2) // 3)


def _query_tokens(query: str) -> set[str]:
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
            tokens.update(word[i : i + 2] for i in range(len(word) - 1))
    return tokens


def _is_throttled(exc: Exception) -> bool:
    """判断错误是否是「被限流/反爬拦截」。

    这类错误重试无意义 (换源更有效), 而且应该给该源一段冷却期。
    """
    text = str(exc)
    return any(
        marker in text
        for marker in (
            "反爬",
            "访问异常",
            "antispider",
            "验证码",
            "rate limit",
            "429",
            "Too Many Requests",
        )
    )


def _search_tavily(
    query: str, limit: int, timeout: int, api_key: str
) -> list[SearchHit]:
    from tavily import TavilyClient

    client = TavilyClient(api_key=api_key)
    data = client.search(query=query, max_results=limit, timeout=timeout)
    return [
        SearchHit(
            title=str(item.get("title", "")).strip(),
            url=str(item.get("url", "")).strip(),
            snippet=str(item.get("content", "")).strip(),
        )
        for item in data.get("results", [])
    ]


def _search_bing_rss(query: str, limit: int, timeout: int) -> list[SearchHit]:
    """Bing 的 RSS 输出: 无需 key, 结构稳定, 但偶尔会忽略查询词。"""
    resp = requests.get(
        "https://www.bing.com/search",
        params={"q": query, "format": "rss", "count": limit},
        headers={"User-Agent": "Mozilla/5.0 (compatible; report-agent/1.0)"},
        timeout=timeout,
    )
    resp.raise_for_status()

    root = ET.fromstring(resp.content)
    hits: list[SearchHit] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        snippet = (item.findtext("description") or "").strip()
        if title or url:
            hits.append(SearchHit(title=title, url=url, snippet=snippet))
        if len(hits) >= limit:
            break
    return hits


def _search_sm(query: str, limit: int, timeout: int) -> list[SearchHit]:
    """神马搜索 (夸克/搜狗的移动入口, sm.cn)。

    实测这是本机网络下**最不容易被封**的源: 桌面站的 IP 封禁一轮下来,
    sm.cn 往往还能用 (约 1s 返回, 结果相关, 链接是真实地址)。
    """
    resp = _SEARCH_SESSION.get(
        "https://yz.m.sm.cn/s",
        params={"q": query},
        headers=_MOBILE_HEADERS,
    )
    resp.raise_for_status()

    if resp.status_code in (403, 429) or "访问异常" in resp.text:
        raise RuntimeError("被神马搜索反爬拦截")

    soup = BeautifulSoup(resp.text, "lxml")
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select("div.sc"):
        link = item.select_one(".qk-title-text") or item.select_one("a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if len(title) < 8 or title in seen:
            continue
        snippet_node = item.select_one(".qk-paragraph-text") or item.select_one(
            ".qk-paragraph-value"
        )
        href = (link.get("href") or "").strip()
        if href.startswith("//"):
            href = "https:" + href
        seen.add(title)
        hits.append(
            SearchHit(
                title=title,
                url=href,
                snippet=snippet_node.get_text(" ", strip=True)
                if snippet_node is not None
                else "",
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _search_360_mobile(query: str, limit: int, timeout: int) -> list[SearchHit]:
    """360 移动版 (m.so.com)。

    实测: 桌面版 (www.so.com) 按 IP 限流很凶, 几分钟就能把 IP 打到
    「访问异常页面」; 而移动版是另一套反爬策略, 实测稳定可用 (约 1s 返回,
    结果相关性好), 因此把它放在源列表最前面。
    """
    resp = _SEARCH_SESSION.get(
        "https://m.so.com/s",
        params={"q": query},
        headers=_MOBILE_HEADERS,
    )
    resp.raise_for_status()

    if "访问异常" in resp.text:
        raise RuntimeError("被 360 反爬拦截 (访问异常页面)")

    soup = BeautifulSoup(resp.text, "lxml")
    hits: list[SearchHit] = []
    for item in soup.select("div.res-list, div.g-card.res-list"):
        link = item.select_one(".res-title a") or item.select_one("a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title:
            continue
        snippet_node = item.select_one(".res-supplement") or item.select_one("p")
        href = (link.get("href") or "").strip()
        if href.startswith("//"):
            href = "https:" + href
        hits.append(
            SearchHit(
                title=title,
                url=_unwrap_jump_url(href),
                snippet=snippet_node.get_text(" ", strip=True)
                if snippet_node is not None
                else "",
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _unwrap_jump_url(url: str) -> str:
    """把 ``/jump?u=<urlencoded>`` 还原成真实地址。

    360 的移动版结果链接是跳转包装, 保留它对使用者没意义, 还原后才是
    可直接引用的来源。
    """
    from urllib.parse import parse_qs, unquote, urlparse

    if not url:
        return url
    try:
        parsed = urlparse(url)
        target = parse_qs(parsed.query).get("u", [""])[0]
        if target:
            return unquote(target)
    except Exception:  # noqa: BLE001 - 解析失败就用原值
        return url
    return url


def _search_360(query: str, limit: int, timeout: int) -> list[SearchHit]:
    """360 搜索 (so.com)。

    实测这是本机网络下**最快最准**的源: 0.5s 返回、中文关键词匹配准确。
    反倒是 DDGS 在这条网上被限流严重 (常见 20-30s 后失败)。

    360 对高频访问会返回「访问异常页面」(状态码仍是 200), 所以必须显式识别,
    否则会被当成「搜到了 0 条」而白白切到下一个源。
    """
    resp = _SEARCH_SESSION.get(
        "https://www.so.com/s",
        params={"q": query},
    )
    resp.raise_for_status()

    # 反爬拦截页: 状态码仍是 200, 但内容是「访问异常页面」
    if "访问异常" in resp.text or "访问异常" in getattr(resp, "url", ""):
        raise RuntimeError("被 360 反爬拦截 (访问异常页面)")

    soup = BeautifulSoup(resp.text, "lxml")
    hits: list[SearchHit] = []
    for item in soup.select("li.res-list"):
        link = item.select_one("h3 a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title:
            continue
        snippet_node = item.select_one(".res-desc") or item.select_one("p")
        href = (link.get("href") or "").strip()
        if href.startswith("/"):  # 360 的站内跳转, 打开意义不大
            href = "https://www.so.com" + href
        if "/s?q=" in href:  # 搜索结果页的回显链接, 不是正文
            continue
        hits.append(
            SearchHit(
                title=title,
                url=href,
                snippet=snippet_node.get_text(" ", strip=True)
                if snippet_node is not None
                else "",
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _search_sogou_mobile(query: str, limit: int, timeout: int) -> list[SearchHit]:
    """搜狗移动版 (m.sogou.com)。

    实测: 桌面版经常跳 antispider, 移动版却一直可用 (约 1s 返回,
    结果相关性好), 而且反爬策略与桌面版分开, 所以它比桌面版可靠得多。
    """
    resp = _SEARCH_SESSION.get(
        "https://m.sogou.com/web/searchList.jsp",
        params={"keyword": query},
        headers=_MOBILE_HEADERS,
    )
    resp.raise_for_status()

    if "antispider" in getattr(resp, "url", "") or "请输入验证码" in resp.text:
        raise RuntimeError("被搜狗反爬拦截")

    soup = BeautifulSoup(resp.text, "lxml")
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in soup.select("div.vrwrap, .vrwrap, div.results > div"):
        link = item.select_one("a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if len(title) < 8 or title in seen:  # 过滤导航/重复项
            continue
        snippet_node = item.select_one(".text-layout") or item.select_one("p")
        href = (link.get("href") or "").strip()
        if href.startswith("/"):
            href = "https://m.sogou.com" + href
        seen.add(title)
        hits.append(
            SearchHit(
                title=title,
                url=href,
                snippet=snippet_node.get_text(" ", strip=True)
                if snippet_node is not None
                else "",
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _search_baidu(query: str, limit: int, timeout: int) -> list[SearchHit]:
    """百度搜索。

    作为 360 被限流时的主要备份: 约 1s 返回, 中文相关性不错。
    百度链接是 ``www.baidu.com/link?url=`` 形式的跳转, 保留即可。
    """
    resp = _SEARCH_SESSION.get(
        "https://www.baidu.com/s",
        params={"wd": query},
    )
    resp.raise_for_status()

    if "wappass.baidu.com" in getattr(resp, "url", "") or "请输入验证码" in resp.text:
        raise RuntimeError("被百度反爬拦截")

    soup = BeautifulSoup(resp.text, "lxml")
    hits: list[SearchHit] = []
    for item in soup.select("div.result, div.c-container"):
        heading = item.select_one("h3")
        link = heading.select_one("a") if heading else item.select_one("a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title:
            continue
        snippet_node = (
            item.select_one(".c-abstract")
            or item.select_one("[class*=abstract]")
            or item.select_one("[class*=content-right]")
        )
        hits.append(
            SearchHit(
                title=title,
                url=(link.get("href") or "").strip(),
                snippet=snippet_node.get_text(" ", strip=True)
                if snippet_node is not None
                else "",
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _search_sogou(query: str, limit: int, timeout: int) -> list[SearchHit]:
    """搜狗 (桌面版)。常跳 antispider 验真页, 所以只当备用。"""
    resp = _SEARCH_SESSION.get(
        "https://www.sogou.com/web",
        params={"query": query},
    )
    resp.raise_for_status()

    if "antispider" in getattr(resp, "url", "") or "请输入验证码" in resp.text:
        raise RuntimeError("被搜狗反爬拦截")

    soup = BeautifulSoup(resp.text, "lxml")
    hits: list[SearchHit] = []
    for item in soup.select("div.vrwrap"):
        link = item.select_one("h3 a")
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        if not title:
            continue
        snippet_node = (
            item.select_one(".text-layout")
            or item.select_one("div.str_info")
            or item.select_one("p")
        )
        href = (link.get("href") or "").strip()
        if href.startswith("/"):
            href = "https://www.sogou.com" + href
        hits.append(
            SearchHit(
                title=title,
                url=href,
                snippet=snippet_node.get_text(" ", strip=True)
                if snippet_node is not None
                else "",
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _search_ddg(
    query: str, limit: int, timeout: int, attempts: int = 1
) -> list[SearchHit]:
    """DDGS 的 ``auto`` 后端 —— 仅作为最后兼容源。

    实测 (本机网络): ``auto`` 是唯一可能拿到结果的 backend, 但经常被限流,
    单次耗时 5-30s。因此它被排在国内搜索引擎之后, 只在前面的源全失败时兜底。
    """
    import time as _time

    from ddgs import DDGS

    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            with DDGS(timeout=timeout) as ddgs:
                rows = ddgs.text(query, max_results=limit)
        except Exception as exc:  # noqa: BLE001 - 限流/超时都值得重试
            last_error = exc
        else:
            if rows:
                return [
                    SearchHit(
                        title=str(row.get("title", "")).strip(),
                        url=str(row.get("href") or row.get("url") or "").strip(),
                        snippet=str(row.get("body") or row.get("snippet") or "").strip(),
                    )
                    for row in rows
                ]
            last_error = RuntimeError("空结果")

        if attempt + 1 < attempts:
            _time.sleep(0.5)

    raise RuntimeError(f"DDGS 失败: {last_error}")


class RobustSearchRetriever:
    """多搜索源降级 + 全局并发闸门 + query 级缓存。

    设计要点 (每一条都是被真实限流教出来的):

    1. **并发闸门**: 工作流会并行跑多个章节, 如果每个章节同时把搜索引擎
       轰一遍, 公网会立刻限流。这里用信号量把「同时在飞的搜索请求」限制在
       ``max_concurrency`` 以内, 并在 **闸门外** 就开始计时。
    2. **源之间串行降级**: 只对真正可能返回结果的源依次尝试。并发竞速在
       搜索引擎上是反效果 —— 它会成倍放大请求量, 让所有源一起被限流。
    3. **超时不叠加**: 每个源有独立的小超时, 总耗时受 ``deadline`` 约束;
       拿到第一个相关结果就返回。
    4. **query 级缓存**: 同一检索式只真正打一次网络。
    5. **被限流的源自动冷却**: 搜索站点按 IP 限流 (360 会返回「访问异常页面」,
       搜狗会跳 antispider)。某个源一旦被拦, 就给它一段冷却期, 期间直接
       跳过, 避免每次搜索都把预算浪费在已知会被拒的请求上。

    暴露 ``invoke(query) -> str``, 与 LangChain Retriever 的调用习惯一致。
    """

    def __init__(
        self,
        tavily_api_key: str = "",
        max_results: int = 5,
        timeout: int = 20,
        *,
        deadline: float | None = None,
        max_concurrency: int = 3,
        cache_size: int = 256,
        cooldown: float = 120.0,
        warm_up: bool = True,
    ) -> None:
        import threading

        self.max_results = max_results
        self.timeout = timeout
        # 单次 invoke 的硬上限 (秒): 超时就放弃, 让 agent 继续往下走
        self.deadline = float(deadline if deadline is not None else timeout)
        self._cache: dict[str, str] = {}
        self._cache_size = cache_size
        self._gate = threading.Semaphore(max(1, max_concurrency))
        self._max_concurrency = max(1, max_concurrency)
        # 源名 -> 冷却截止时间 (monotonic)
        self._cooldown_until: dict[str, float] = {}
        self._cooldown = cooldown
        self._lock = threading.Lock()
        # 主动节流: 两次搜索请求之间的最小间隔 (秒)。
        # 限流按 IP 计算, 所以这个间隔是全局的, 不是按站点。
        self._min_interval = 2.5
        self._last_request: dict[str, float] = {}
        self._warmed = not warm_up
        """首次搜索前是否要预热 (访问首页拿 cookie)。

        预热会发**真实网络请求** (每个 URL 最多 10s), 单测里要关掉,
        否则会污染 deadline 计时, 让无关断言超时。
        """
        # 最近一次成功的搜索结果 (限流时的 stale 兜底)
        self._recent: list[SearchHit] = []

        # 顺序 = 实测成功率从高到低; 国内源快且准, DDGS 只做最后兜底
        providers: list[tuple[str, Callable[[str, int], list[SearchHit]]]] = []
        if tavily_api_key:
            providers.append(
                (
                    "tavily",
                    lambda q, b: _search_tavily(q, max_results, b, tavily_api_key),
                )
            )
        providers.append(
            ("sm", lambda q, b: _search_sm(q, max_results, b))
        )
        providers.append(
            ("360-m", lambda q, b: _search_360_mobile(q, max_results, b))
        )
        providers.append(("360", lambda q, b: _search_360(q, max_results, b)))
        providers.append(
            ("sogou-m", lambda q, b: _search_sogou_mobile(q, max_results, b))
        )
        providers.append(("baidu", lambda q, b: _search_baidu(q, max_results, b)))
        providers.append(("sogou", lambda q, b: _search_sogou(q, max_results, b)))
        providers.append(
            ("bing-rss", lambda q, b: _search_bing_rss(q, max_results, b))
        )
        providers.append(("ddg", lambda q, b: _search_ddg(q, max_results, b)))
        self._providers = providers

    # ------------------------------------------------------------- 内部
    def _search_all_sources(
        self, query: str
    ) -> tuple[list[SearchHit] | None, list[str]]:
        import time as _time

        errors: list[str] = []
        started = _time.monotonic()

        for name, provider in self._providers:
            remaining = self.deadline - (_time.monotonic() - started)
            if remaining <= 0.5:
                errors.append(f"{name}: 跳过 (剩余预算不足)")
                break

            # 被限流的源在冷却期内直接跳过
            if self._in_cooldown(name):
                errors.append(f"{name}: 冷却中")
                continue

            # 闸门等待也算进总预算, 但每个源的单次耗时另外受限
            if not self._gate.acquire(timeout=remaining):
                errors.append(f"{name}: 等待并发额度超时")
                break

            try:
                self._throttle(name)
                hits = self._call_with_timeout(
                    provider, query, min(remaining, float(self.timeout))
                )
            except Exception as exc:  # noqa: BLE001 - 单源失败不影响其他源
                logger.debug("搜索源 %s 失败: %s", name, exc)
                errors.append(f"{name}: {exc}")
                if _is_throttled(exc):
                    self._start_cooldown(name)
                continue
            finally:
                self._gate.release()

            if hits is None:  # 硬超时
                errors.append(f"{name}: 超时放弃")
                continue
            if hits and _looks_relevant(query, hits):
                logger.debug("搜索源 %s 命中 %d 条", name, len(hits))
                return hits, errors
            errors.append(f"{name}: 无结果或不相关")

        return None, errors

    def _warm_up(self) -> None:
        """首次搜索前先访问一次首页拿 cookie, 避开反爬页。"""
        with self._lock:
            if self._warmed:
                return
            self._warmed = True
        for url in ("https://m.so.com/", "https://m.sogou.com/"):
            _SEARCH_SESSION.warm_up(url)

    # ------------------------------------------------------------- 冷却
    def _in_cooldown(self, name: str) -> bool:
        import time as _time

        with self._lock:
            until = self._cooldown_until.get(name, 0.0)
        return _time.monotonic() < until

    def _start_cooldown(self, name: str) -> None:
        import time as _time

        with self._lock:
            self._cooldown_until[name] = _time.monotonic() + self._cooldown
        logger.info("搜索源 %s 被限流, 冷却 %.0fs", name, self._cooldown)

    def _throttle(self, name: str) -> None:
        """全局最小请求间隔节流。

        关键: 限流是**按 IP** 算的, 不是按站点。所以 360/百度/搜狗 算同一个
        配额池 —— 每个源各自节流没用, 必须全局串行 + 统一间隔。
        """
        import time as _time

        with self._lock:
            last = self._last_request.get("_global", 0.0)
            wait = self._min_interval - (_time.monotonic() - last)
            if wait > 0:
                # 睡眠放在锁外, 否则会把整个搜索器堵死
                pass
            else:
                self._last_request["_global"] = _time.monotonic()
                return
        if wait > 0:
            time.sleep(wait)
        with self._lock:
            self._last_request["_global"] = _time.monotonic()

    @staticmethod
    def _call_with_timeout(
        provider: Callable[[str, int], list[SearchHit]], query: str, budget: float
    ) -> list[SearchHit] | None:
        """硬墙钟超时。

        只给 requests/ddgs 传 timeout 不够可靠 (它们多半只限制单次 socket
        操作, 重试/分段读取还会叠加), 所以这里用独立线程 + join(timeout) 兜底。
        返回 None 表示超时放弃。
        """
        import threading

        box: dict[str, Any] = {}

        def _run() -> None:
            try:
                box["value"] = provider(query, max(1, int(budget)))
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc

        thread = threading.Thread(target=_run, daemon=True, name="search-call")
        thread.start()
        thread.join(timeout=budget)
        if thread.is_alive():
            return None
        if "error" in box:
            raise box["error"]
        return box.get("value") or []

    # ------------------------------------------------------------- 公开
    def invoke(self, query: str) -> str:
        query = (query or "").strip()
        if not query:
            return "（搜索无结果: 空查询）"

        self._warm_up()

        cached = self._cache.get(query)
        if cached is not None:
            return cached

        # 近似 query 复用: 调研 agent 经常换几个词重搜同一件事,
        # 而每多打一次网络就多一次被限流的概率。
        similar = self._find_similar(query)
        if similar is not None:
            logger.info("搜索复用: %r ~ %r", query, similar)
            return self._cache[similar]

        hits, errors = self._search_all_sources(query)
        if hits is None:
            # 所有源都被限流时, 退回到最近一次成功的结果 (stale 兜底):
            # 宁可给不完美但相关的结果, 也不要交一份没有依据的空白章节。
            stale = self._recent_results()
            if stale and self._stale_is_usable(query, stale):
                logger.warning("搜索被限流, 退回最近一次成功结果: %s", query)
                text = _format_hits(query, stale)
            else:
                logger.warning("搜索无结果 (%s): %s", query, "; ".join(errors))
                text = f"（搜索无结果: {query}）"
        else:
            text = _format_hits(query, hits)
            self._remember_results(hits)

        if len(self._cache) >= self._cache_size:
            self._cache.clear()
        self._cache[query] = text
        return text

    def _remember_results(self, hits: list[SearchHit]) -> None:
        with self._lock:
            self._recent = list(hits)

    def _recent_results(self) -> list[SearchHit]:
        with self._lock:
            return list(self._recent)

    def _stale_is_usable(self, query: str, hits: list[SearchHit]) -> bool:
        """stale 结果也要跟当前 query 相关, 否则会串味。

        没有这道检查的话, 一次成功的旧结果会被后续所有查询重复引用,
        看起来「都有结果」, 实际全是同一批内容。
        """
        return _looks_relevant(query, hits)

    def _find_similar(self, query: str) -> str | None:
        """找一个与 query 足够相似的已缓存检索式。

        判定: 中文按 2 字滑窗、英文按词, 两边重合度够高就算相似。
        """
        import re as _re

        tokens = _query_tokens(query)
        if not tokens:
            return None
        for cached_query in self._cache:
            other = _query_tokens(cached_query)
            if not other:
                continue
            overlap = len(tokens & other) / max(len(tokens | other), 1)
            if overlap >= 0.6:
                return cached_query
        return None

    def close(self) -> None:
        """兼容旧接口; 当前实现无需常驻资源。"""
        return None


def build_search_retriever(settings: Settings) -> Any:
    if settings.search_retriever is not None:
        return settings.search_retriever
    # ddgs 的 auto 后端要并发试几个引擎, 实测成功耗时 5-25s 波动很大。
    # 这里的 timeout 只作为「单次 socket 上限」传给 ddgs;
    # 真正的总时长由 deadline (搜索墙钟) 卡住。
    return RobustSearchRetriever(
        tavily_api_key=settings.tavily_api_key,
        max_results=settings.max_search_results,
        timeout=min(settings.search_timeout, 20),
        deadline=settings.search_timeout,
        # 限流按 IP 算, 所以同一时刻只允许一个搜索请求在飞。
        # 并发搜索只会让所有源一起被封, 反而更慢。
        max_concurrency=1,
    )


# ------------------------------------------------------- 调研 agent (ReAct)
RESEARCH_AGENT_PROMPT = """你是专业的调研助手。围绕给定章节, 使用 web_search 工具联网检索。

要求:
1. 用不同角度的关键词检索 1-3 次, 中文和英文都可以试;
2. 优先采信权威来源 (政府/研究机构/主流媒体/官方文档), 记录具体数字与时间;
3. 不要编造。无法确认的信息要明确写"未找到可靠来源";
4. 最后用 Markdown 要点列表总结 5-8 条事实, 每条尽量带上来源 URL。

**检索预算**: 最多检索 2-3 次, 每次可以并行发 2 条检索式。不要反复换词重搜
同一件事 —— 搜索引擎会按 IP 限流, 多搜几次往往只会拿到「访问异常」页。
如果某次检索返回「搜索无结果」, 就换角度再试一次, 仍无结果就直接用已有信息总结,
并在总结里注明信息不足。
"""


def build_search_tool(retriever: Any) -> BaseTool:
    @tool("web_search")
    def web_search(query: str) -> str:
        """联网搜索。输入一句简洁的检索式 (中文或英文), 返回标题、URL 与摘要。"""
        return retriever.invoke(query)

    return web_search


def build_research_agent(settings: Settings) -> Any:
    """构建 ReAct 调研 agent (内部会调用 web_search 工具)。"""
    if settings.research_agent is not None:
        return settings.research_agent

    retriever = build_search_retriever(settings)
    tools = [build_search_tool(retriever)]
    llm = create_chat_model(settings, purpose="research")

    try:  # langchain 1.x
        from langchain.agents import create_agent

        return create_agent(
            llm,
            tools=tools,
            system_prompt=RESEARCH_AGENT_PROMPT,
        )
    except Exception:  # pragma: no cover - 兼容旧版 langgraph
        from langgraph.prebuilt import create_react_agent

        return create_react_agent(llm, tools, prompt=RESEARCH_AGENT_PROMPT)


# ---------------------------------------------------------------- 入口
def build_dependencies(settings: Settings) -> Settings:
    """把缺失的依赖补齐。幂等: 已注入的对象不会被覆盖。"""
    if settings.search_retriever is None:
        settings.search_retriever = build_search_retriever(settings)
    if settings.research_agent is None:
        settings.research_agent = build_research_agent(settings)
    return settings
