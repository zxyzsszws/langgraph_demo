"""上下文中间件的测试。

``dump_context`` 的用途是「看清 provider 真正收到了什么」, 所以要锁住:

1. **按缓存前缀顺序输出** —— system -> tools -> messages
2. **工具 schema 完整** —— 不能只打印名字
3. **同步和异步都支持** —— CLI 同步, ``/init`` 探索异步
4. **token 分布汇总** —— 能直接看出哪段占大头
"""

from __future__ import annotations

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from anvil.middleware import default_middleware
from anvil.middleware.context import (
    MAX_BODY_CHARS,
    DumpContextMiddleware,
    _dump,
    _estimate_tokens,
    _format_args,
    _tool_name,
    _tool_schema,
)


# ---------------------------------------------------------------- 假工具
@tool
def sample_read(path: str, offset: int | None = None) -> str:
    """读取文件内容。

    Args:
        path: 文件路径。
        offset: 起始行号。
    """
    return "content"


@tool
def sample_write(path: str, content: str) -> str:
    """写文件。"""
    return "written"


# ---------------------------------------------------------------- 假请求
class _FakeSystem:
    def __init__(self, content: str):
        self.content = content


class _FakeRequest:
    """最小可用的 ModelRequest 替身。"""

    def __init__(
        self,
        system: str = "<preamble>hello</preamble>",
        messages=None,
        tools=None,
    ):
        self.system_message = _FakeSystem(system) if system else None
        self.messages = messages if messages is not None else [
            HumanMessage(content="读一下 x")
        ]
        self.tools = tools if tools is not None else [sample_read]
        self.tool_choice = None
        self.response_format = None
        self.model_settings = {}
        self.runtime = None
        self.state = {"messages": self.messages}


# ---------------------------------------------------------------- 工具 schema
def test_tool_name_from_object():
    assert _tool_name(sample_read) == "sample_read"


def test_tool_name_from_openai_dict():
    payload = {"type": "function", "function": {"name": "foo"}}
    assert _tool_name(payload) == "foo"


def test_tool_name_from_flat_dict():
    assert _tool_name({"name": "bar"}) == "bar"


def test_tool_schema_has_description_and_parameters():
    schema = _tool_schema(sample_read)
    assert "读取文件内容" in schema["description"]
    params = schema["parameters"]
    assert params["properties"]["path"]["type"] == "string"
    assert "offset" in params["properties"]


def test_tool_schema_removes_duplicate_description():
    """pydantic 会把 docstring 塞进 parameters.description, 重复了要去掉。"""
    schema = _tool_schema(sample_read)
    params = schema["parameters"]
    assert "description" not in params
    assert "读取文件内容" in schema["description"]


def test_tool_schema_from_openai_dict():
    payload = {
        "type": "function",
        "function": {
            "name": "foo",
            "description": "d",
            "parameters": {"type": "object", "description": "d", "properties": {}},
        },
    }
    schema = _tool_schema(payload)
    assert schema["description"] == "d"
    assert "description" not in schema["parameters"]


# ---------------------------------------------------------------- 参数格式化
def test_format_args_single_line():
    assert _format_args({"path": "a.py"}) == "path='a.py'"


def test_format_args_empty():
    assert _format_args({}) == "{}"


def test_format_args_non_dict():
    assert _format_args("x") == "x"


def test_format_args_truncates():
    out = _format_args({"path": "x" * 1000}, limit=50)
    assert "…" in out


# ---------------------------------------------------------------- token 估算
def test_estimate_tokens_empty():
    assert _estimate_tokens("") == 0


def test_estimate_tokens_cjk_is_denser():
    assert _estimate_tokens("中文字符测试内容") > _estimate_tokens("abcdefgh")


# ---------------------------------------------------------------- 输出
def test_dump_prints_all_three_sections(capsys):
    _dump(_FakeRequest())
    out = capsys.readouterr().out

    assert "[0] system message" in out
    assert "[1] tool declarations" in out
    assert "[2] 消息" in out


def test_dump_shows_tool_schema_not_just_names(capsys):
    _dump(_FakeRequest())
    out = capsys.readouterr().out

    # 不只是名字
    assert "sample_read" in out
    assert "properties" in out
    assert "path" in out


def test_dump_shows_token_distribution(capsys):
    _dump(_FakeRequest())
    out = capsys.readouterr().out

    assert "token 分布" in out
    assert "[0] system message" in out
    assert "合计" in out


def test_dump_warns_below_cache_threshold(capsys):
    """前缀太短要提示不会命中缓存。"""
    _dump(_FakeRequest(system="短", tools=[]))
    out = capsys.readouterr().out
    assert "缓存门槛" in out


def test_dump_truncates_body_by_default(capsys):
    long_text = "x" * (MAX_BODY_CHARS + 500)
    _dump(_FakeRequest(messages=[HumanMessage(content=long_text)]))
    out = capsys.readouterr().out
    assert "…" in out


def test_dump_full_does_not_truncate(capsys):
    long_text = "x" * (MAX_BODY_CHARS + 500)
    _dump(_FakeRequest(messages=[HumanMessage(content=long_text)]), full=True)
    out = capsys.readouterr().out
    assert "…" not in out
    assert f"内容 ({len(long_text)} 字符)" in out


def test_dump_shows_tool_calls(capsys):
    msg = AIMessage(
        content="",
        tool_calls=[{"name": "sample_read", "args": {"path": "a.py"}, "id": "c1"}],
    )
    _dump(_FakeRequest(messages=[msg]))
    out = capsys.readouterr().out
    assert "-> sample_read(path='a.py')" in out


def test_dump_shows_tool_message_metadata(capsys):
    msg = ToolMessage(content="result", tool_call_id="c1", name="sample_read")
    _dump(_FakeRequest(messages=[msg]))
    out = capsys.readouterr().out
    assert "name: sample_read" in out
    assert "tool_call_id: c1" in out


def test_dump_handles_empty_system(capsys):
    _dump(_FakeRequest(system=""))
    out = capsys.readouterr().out
    assert "(无)" in out


# ---------------------------------------------------------------- 同步/异步
def test_middleware_supports_both_paths():
    """必须同时支持 invoke 和 ainvoke。"""
    mw = DumpContextMiddleware()
    assert hasattr(mw, "wrap_model_call")
    assert hasattr(mw, "awrap_model_call")


def test_middleware_sync_invokes_handler(capsys):
    mw = DumpContextMiddleware()
    sentinel = object()
    result = mw.wrap_model_call(_FakeRequest(), lambda req: sentinel)
    assert result is sentinel
    assert "[0] system message" in capsys.readouterr().out


def test_middleware_async_invokes_handler(capsys):
    import asyncio

    mw = DumpContextMiddleware()
    sentinel = object()

    async def handler(req):
        return sentinel

    result = asyncio.run(mw.awrap_model_call(_FakeRequest(), handler))
    assert result is sentinel
    assert "[0] system message" in capsys.readouterr().out


# ---------------------------------------------------------------- 集成
def test_default_middleware_includes_context():
    mw = default_middleware(include_context=True)
    assert len(mw) == 4


def test_default_middleware_full_context_flag():
    mw = default_middleware(include_context=True, full_context=True)
    ctx_mw = mw[0]
    assert isinstance(ctx_mw, DumpContextMiddleware)
    assert ctx_mw.full is True
