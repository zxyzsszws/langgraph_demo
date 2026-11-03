"""anvil 专用配置。

只保留 agent 需要的部分: LLM 连接参数 + 模型工厂。

与 ``report_agent/config.py`` 的区别:
- 不含搜索引擎逻辑 (Tavily / 360 / 搜狗 / 百度 / Bing RSS / DuckDuckGo …)
- 不含工作流参数 (max_revisions / max_sections / max_research_steps …)
- 环境变量前缀用 ``ANVIL_``, 与 report_agent 的 ``REPORT_`` 互不干扰

默认值与 report_agent 保持一致 (同一个本地代理、同一批模型),
这样两边跑出来的效果可比。
"""

from __future__ import annotations

import functools
from typing import Callable

from langchain_core.language_models import BaseChatModel
from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# ---------------------------------------------------------------- 默认值
# 注意: 模型是 DeepSeek 系, 但走的是 OpenAI Chat Completions 协议
#
# 端口与 ``report_agent.config`` 保持一致 —— 两个包虽然独立,
# 但连的是同一个本地代理服务。用环境变量覆盖:
#   ANVIL_OPENAI_API_URL=http://127.0.0.1:3065/v1
DEFAULT_BASE_URL = "http://127.0.0.1:3065/v1"
DEFAULT_API_KEY = "sk-a2a-e8343f4fa956f521026e6f65de52b163"
DEFAULT_MODEL = "workbuddycn-deepseek-v4.1-flash"
"""默认主模型。

选型依据 (本机代理实测): flash 系列最稳最快 —— 约 3-7s 返回,
``with_structured_output(method="function_calling")`` 与工具调用都正常。
``json_schema`` 方式本代理一律返回 ValidationError。
"""

DEFAULT_CONTEXT_WINDOW = 128_000
"""模型的上下文窗口 (token)。

**必须可配**: 压缩的每一项预算都按这个数的百分比算, 写死一个数就必然
对一半模型是错的 —— 8k 窗口的模型会溢出, 200k 窗口的模型则浪费掉 95%
的可用空间。这个默认值只用于"什么都不知道"的情况。

按模型覆盖: ``settings.json`` 里 ``models[].contextWindow``。
"""


class Settings(BaseSettings):
    """运行配置。字段均可用 ``ANVIL_*`` 环境变量覆盖。"""

    model_config = SettingsConfigDict(
        env_prefix="ANVIL_",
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
        validation_alias=AliasChoices("ANVIL_CHAT_MODEL", "chat_model_name"),
    )
    temperature: float = 0.3
    request_timeout: int = 180

    #: 请求模型的思考过程（"thinking" / reasoning）。
    #:
    #: 值为 OpenAI 的 ``reasoning_effort`` 档位（``"low"`` / ``"medium"`` /
    #: ``"high"``），空串表示不请求。
    #:
    #: 为什么是 ``reasoning_effort`` 而不是别的参数: 代理只认这一个。
    #: 实测 ``{"thinking": {"type": "enabled"}}`` / ``{"enable_thinking": true}``
    #: / ``{"thinking": true}`` 都被接受但**静默忽略**
    #: （``completion_thinking_tokens: 0``），只有 ``reasoning_effort``
    #: 会让响应多出 ``reasoning_content`` 字段。
    #:
    #: 为什么默认 ``"medium"`` 而不是关掉:
    #:
    #: 曾经默认空串，理由是“增加 thinking token、首字延迟变长”。但实测
    #: 一个简单算术题只多 42-50 个 token，而**代价是功能隐形** —— 用户
    #: 不读代码就不知道有这个开关，于是前端永远看不到思考块，还以为是
    #: 显示坏了。一个默认关闭、又没有任何界面的功能等于不存在。
    #:
    #: 想关掉就设 ``ANVIL_REASONING_EFFORT=""``（或 settings.json 里写空串）。
    reasoning_effort: str = "medium"

    #: 是否把 thinking 内容存进 checkpoint。
    #:
    #: 存下来是为了前端能回看（刷新后仍在）。它**不会**进入下一轮的
    #: context —— ``ChatOpenAI`` 转 wire format 时只映射已知字段，
    #: ``additional_kwargs`` 里的未知键会被丢掉（见
    #: ``tests/test_anvil_reasoning.py::test_not_sent_back``）。
    store_reasoning: bool = True

    #: 当前模型的上下文窗口 (token)。压缩预算按它算百分比。
    #: 见 :data:`DEFAULT_CONTEXT_WINDOW` 说明为什么必须可配。
    context_window: int = DEFAULT_CONTEXT_WINDOW
    max_retries: int = 2
    """模型调用失败时的重试次数。"""

    # ---- 联网搜索
    #
    #: 搜索的开关。关掉后 ``web_search`` 工具直接返回「已禁用」,
    #: 而不是去打网络然后失败 —— 用户显式关掉搜索时, 每次都去试一遍
    #: 再报错只会浪费往返。
    search_enabled: bool = True

    #: 一次搜索返回多少条结果。
    search_max_results: int = 6

    #: 单个源的超时 (秒)。
    search_timeout: int = 25

    #: 整个检索的时间预算 (秒) —— 降级链跑完一整轮的最长时间。
    #:
    #: 为什么需要它: 降级链有 8 个源, 每个都可能卡满超时。
    #: 没有总预算的话, 一次失败的搜索要等 8×timeout 秒 —— 而 agent
    #: 的单轮延迟预算往往比这还短。
    search_deadline: int = 25

    #: 搜索源的降级顺序 (空 = 用内置默认)。
    search_sources: list[str] = Field(default_factory=list)

    # ---- 依赖注入 (测试可覆盖)
    llm_factory: Callable[[Settings, str], BaseChatModel] | None = None

    #: 实际读到的 ``settings.json`` (None 表示没读或读失败)。
    #: 只用于诊断输出, 不参与 LLM 调用。
    user_settings: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _apply_user_settings(self) -> "Settings":
        """把 ``~/.anvil/settings.json`` 叠到默认值之上。

        优先级: **环境变量 > settings.json > 代码默认值**

        ``model_fields_set`` 精确记录了「哪些字段是外部显式给的」——
        环境里设了 ``ANVIL_OPENAI_API_URL`` 它就在里面, 只吃默认值的
        字段不在。所以对着「不在集合里」的字段填文件值, 环境变量
        自然就压住了文件。
        """
        try:
            from .userconfig import load_settings, model_config

            data = load_settings()
            cfg = model_config(data)
        except Exception:  # noqa: BLE001 - 配置坏了不该让 agent 起不来
            return self

        self.user_settings = data
        mapping = {
            "openai_api_url": "baseUrl",
            "openai_api_key": "apiKey",
            "chat_model_name": "default",
            "temperature": "temperature",
            "request_timeout": "timeout",
            "reasoning_effort": "reasoningEffort",
        }
        for attr, key in mapping.items():
            if key not in cfg or attr in self.model_fields_set:
                continue
            setattr(self, attr, cfg[key])

        # 搜索配置 (``search`` 段) —— 独立于 ``model`` 段
        try:
            from .userconfig import search_config

            scfg = search_config(data)
        except Exception:  # noqa: BLE001 - 配置坏了不该让 agent 起不来
            scfg = {}
        search_mapping = {
            "search_enabled": "enabled",
            "search_max_results": "maxResults",
            "search_timeout": "timeout",
            "search_deadline": "deadline",
            "search_sources": "sources",
        }
        for attr, key in search_mapping.items():
            if key not in scfg or attr in self.model_fields_set:
                continue
            setattr(self, attr, scfg[key])
        return self

    @property
    def model_name(self) -> str:
        return self.chat_model_name

    def window_for(self, model: str | None = None) -> int:
        """某个模型的上下文窗口。

        Args:
            model: 模型 id。``None`` 表示当前模型。

        Returns:
            窗口 token 数。查不到就用 ``self.context_window``。

        查找顺序是**按模型查 ``settings.json``, 再退回全局配置**。
        不反过来: 全局值是给"不知道窗口多大"的模型兜底用的, 一旦某个
        模型明确声明了窗口, 就该以它为准, 否则所有模型都被拉回到同一个
        保守值上, 大窗口白拿着。
        """
        target = model or self.chat_model_name
        # 直接读原始 ``models`` 段, 不走 ``userconfig.model_config()`` ——
        # 那个函数只保留 id/label, 而 ``contextWindow`` 正是我们要的字段,
        # 经它一手就被丢掉了。
        items = (self.user_settings or {}).get("models")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict) or item.get("id") != target:
                    continue
                value = item.get("contextWindow") or item.get("context_window")
                if isinstance(value, int) and value > 0:
                    return value
        return self.context_window or DEFAULT_CONTEXT_WINDOW

    def available_models(self) -> list[dict]:
        """可选模型列表 (来自 ``settings.json``)。

        没有配置时退回「当前这一个」—— 至少让 UI 的模型选择器
        有东西可选, 而不是空下拉框。
        """
        from .userconfig import model_list

        items = model_list(self.user_settings)
        if items:
            return items
        return [{"id": self.model_name, "label": self.model_name}]


# ---------------------------------------------------------------- LLM
@functools.lru_cache(maxsize=32)
def _cached_chat_model(
    base_url: str,
    api_key: str,
    model: str,
    temperature: float,
    timeout: int,
    reasoning_effort: str = "",
) -> BaseChatModel:
    from .reasoning import StoringChatOpenAI

    return StoringChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key,
        temperature=temperature,
        timeout=timeout,
        # 重试交给上层控制: 客户端再自动重试会和外层重试相乘
        # (3×2=6 次请求), 遇到上游排队 503 时能把一次调用拖到十几分钟。
        max_retries=0,
        # 协议是 OpenAI Chat Completions, 不是 Responses API
        use_responses_api=False,
        # 空串表示不请求 thinking。非空时原样作为 extra_body 传下去 ——
        # ChatOpenAI 没有 reasoning_effort 的一等参数, 只能走 extra_body。
        **({"extra_body": {"reasoning_effort": reasoning_effort}} if reasoning_effort else {}),
    )


def create_chat_model(settings: Settings, purpose: str = "chat") -> BaseChatModel:
    """LLM 工厂。

    ``purpose`` 保留是为了和 report_agent 的调用签名一致, anvil 里目前只有
    ``chat`` 一种用途, 但以后想按用途分模型 (比如写作用更稳的模型) 时
    不用改调用方。
    """
    if settings.llm_factory is not None:
        return settings.llm_factory(settings, purpose)

    return _cached_chat_model(
        settings.openai_api_url,
        settings.openai_api_key,
        settings.model_name,
        settings.temperature,
        settings.request_timeout,
        settings.reasoning_effort,
    )
