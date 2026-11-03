"""用户配置 —— ``~/.anvil/settings.json``。

参照 pi 的做法: 把**会随环境变化**的参数放进用户目录的 JSON,
而不是写死在代码里或只靠环境变量。

为什么需要它
------------
改个模型名要 ``export ANVIL_CHAT_MODEL=...`` 或者翻源码改常量,
这在开发 agent 本身时尤其烦 —— 试不同模型看表现是常态。
一个 JSON 文件改完就生效, CLI 和 Web 都能读到。

文件位置
--------
``~/.anvil/settings.json`` (``ANVIL_HOME`` 可覆盖目录)。

格式
----
::

    {
      "model": {
        "baseUrl": "http://127.0.0.1:3065/v1",
        "apiKey": "sk-...",
        "default": "workbuddycn-deepseek-v4.1-flash",
        "temperature": 0.3,
        "timeout": 180
      },
      "models": [
        { "id": "workbuddycn-deepseek-v4.1-flash", "label": "DeepSeek Flash" },
        { "id": "workbuddycn-glm-5.3-flash", "label": "GLM Flash" }
      ]
    }

优先级
------
**环境变量 > settings.json > 代码默认值**

与 pi 一致。理由: 环境变量是「这一次运行」的临时覆盖 (CI、脚本、
临时调试), 文件是「长期偏好」。临时的不该被长期的压住。

文件不存在、损坏、字段类型不对 —— 一律静默回退到下一层。
配置错误不该让 agent 起不来。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

#: 配置文件名 (放在 anvil home 下)。
SETTINGS_FILENAME = "settings.json"

#: ``model`` 段允许的键。未知键忽略 —— 手写 JSON 容易多打一个字。
_MODEL_KEYS = (
    "baseUrl",
    "apiKey",
    "default",
    "temperature",
    "timeout",
    "reasoningEffort",
)

#: 允许**空串**的键。
#:
#: 其余字符串键统一用 ``value.strip()`` 做「空即未设」判断。但 ``reasoningEffort``
#: 的空串有明确含义 —— 「我不想要思考过程」。
#:
#: 没有这条区分的话, 用户在 settings.json 里写 ``"reasoningEffort": ""``
#: 会被当成未设, 于是又落回代码默认值 ``"medium"`` —— 用户明确要求关掉,
#: 却被静默重新打开。这类“配置不生效”最难排查。
_MAY_BE_EMPTY = ("reasoningEffort",)


def settings_path(home: Path | None = None) -> Path:
    """返回 ``settings.json`` 的路径。"""
    if home is not None:
        return home / SETTINGS_FILENAME
    override = os.environ.get("ANVIL_HOME")
    base = Path(override).expanduser().resolve() if override else Path.home() / ".anvil"
    return base / SETTINGS_FILENAME


def load_settings(path: Path | None = None) -> dict:
    """读配置文件。

    任何错误都返回空 dict —— 配置坏了不该让 agent 起不来,
    静默回退到环境变量 / 默认值, 由 :func:`describe` 告知用户。
    """
    p = path or settings_path()
    try:
        raw = p.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _model_section(data: dict) -> dict:
    """取出 ``model`` 段并做类型校验。"""
    section = data.get("model")
    if not isinstance(section, dict):
        return {}
    out = {}
    for key in _MODEL_KEYS:
        if key not in section:
            continue
        value = section[key]
        if key in ("temperature", "timeout"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue  # 类型不对就当没写
            out[key] = value
        else:
            if key in _MAY_BE_EMPTY:
                # 空串是合法值 (表示关闭), 原样保留
                if isinstance(value, str):
                    out[key] = value.strip()
                continue
            if isinstance(value, str) and value.strip():
                out[key] = value.strip()
    return out


def model_config(data: dict | None = None) -> dict:
    """从配置里取模型相关设置 (已校验)。"""
    return _model_section(data if data is not None else load_settings())


#: ``search`` 段允许的键。
_SEARCH_KEYS = (
    "enabled",
    "maxResults",
    "timeout",
    "deadline",
    "sources",
)

#: ``search`` 段里必须是数字的键
_SEARCH_NUMERIC_KEYS = ("maxResults", "timeout", "deadline")


def search_config(data: dict | None = None) -> dict:
    """从配置里取搜索相关设置 (已校验)。

    配置样例::

        {
          "search": {
            "enabled": true,
            "maxResults": 6,
            "timeout": 25,
            "deadline": 25,
            "sources": ["sm", "360-m"]
          }
        }

    ``sources`` 是**按优先级排的降级顺序** —— 第一个放在最前。
    空列表表示「用内置默认顺序」。
    """
    src = data if data is not None else load_settings()
    section = src.get("search")
    if not isinstance(section, dict):
        return {}
    out: dict[str, Any] = {}
    for key in _SEARCH_KEYS:
        if key not in section:
            continue
        value = section[key]
        if key == "enabled":
            if isinstance(value, bool):
                out[key] = value
            continue
        if key in _SEARCH_NUMERIC_KEYS:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if value <= 0:
                continue
            out[key] = int(value)
            continue
        if key == "sources":
            if not isinstance(value, list):
                continue
            names = [s.strip() for s in value if isinstance(s, str) and s.strip()]
            if names:
                out[key] = names
            continue
    return out


def model_list(data: dict | None = None) -> list[dict]:
    """取模型列表。

    每项 ``{"id": str, "label": str}``。没有 ``models`` 段时返回空列表 ——
    调用方自己决定退回什么 (通常是「当前这一个模型」)。
    """
    src = data if data is not None else load_settings()
    items = src.get("models")
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        if isinstance(item, str) and item.strip():
            out.append({"id": item.strip(), "label": item.strip()})
        elif isinstance(item, dict):
            mid = item.get("id")
            if isinstance(mid, str) and mid.strip():
                label = item.get("label")
                out.append(
                    {
                        "id": mid.strip(),
                        "label": (label.strip() if isinstance(label, str) and label.strip() else mid.strip()),
                    }
                )
    return out


def write_default_settings(path: Path | None = None, *, overwrite: bool = False) -> Path | None:
    """写一份带注释提示的模板。

    Returns:
        写入的路径; 已存在且 ``overwrite=False`` 时返回 ``None``。

    不写 apiKey —— 让用户自己填, 避免把代码里的默认 key 落到磁盘上。
    """
    p = path or settings_path()
    if p.exists() and not overwrite:
        return None
    p.parent.mkdir(parents=True, exist_ok=True)

    from .settings import DEFAULT_BASE_URL, DEFAULT_MODEL

    template = {
        "$comment": "anvil 用户配置。环境变量 ANVIL_* 优先级高于本文件。",
        "model": {
            "baseUrl": DEFAULT_BASE_URL,
            "apiKey": "",
            "default": DEFAULT_MODEL,
            "temperature": 0.3,
            "timeout": 180,
        },
        "models": [
            {"id": DEFAULT_MODEL, "label": "DeepSeek Flash"},
        ],
        "search": {
            "$comment": "联网搜索。sources 是降级顺序, 第一个先试; 留空用内置默认。",
            "enabled": True,
            "maxResults": 6,
            "timeout": 25,
            "deadline": 25,
        },
    }
    p.write_text(json.dumps(template, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def describe(data: dict | None = None) -> dict:
    """给 CLI / API 用的摘要, 说明配置从哪来。"""
    src = data if data is not None else load_settings()
    p = settings_path()
    model = _model_section(src)
    search = search_config(src)
    return {
        "path": str(p),
        "exists": p.is_file(),
        "keys": sorted(model),
        "models": len(model_list(src)),
        "search": search,
    }


__all__: Any = [
    "SETTINGS_FILENAME",
    "describe",
    "load_settings",
    "model_config",
    "model_list",
    "settings_path",
    "write_default_settings",
]
