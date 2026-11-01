"""上下文中间件 —— 打印**完整的**模型请求上下文。

用户看到的就是 provider 真正收到的东西, 按**缓存前缀顺序**排列:

.. code-block:: text

    [0] system message      ← 每轮重发, 位置固定
    [1] tool declarations   ← 每轮重发, 位置固定
    [2] 历史消息            ← 随对话增长

这正好对应 provider 的 prompt cache 前缀, 所以能直接看出
「哪一段占了多少 token」「改哪里会毁掉缓存」。

用 ``wrap_model_call`` 而不是 ``before_model``:
``before_model`` 只能拿到 state, 看不到「这次请求实际带上了什么」;
``wrap_model_call`` 拿到的是 ``ModelRequest``, 也就是真正发给模型的东西。

用法::

    from anvil.middleware import dump_context

    agent = create_agent(..., middleware=[dump_context])

开关:
- ``full=True`` —— 不截断任何内容, 打印完整 schema 和完整消息
- ``show_system='always'`` —— 每轮都打 system prompt 全文
  (默认只在第一次打, 之后提示「未变化」)
"""

from __future__ import annotations

import json
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest


#: 单条消息正文最多打印多少字符 (full=True 时不限制)
MAX_BODY_CHARS = 500

#: 工具参数最多打印多少字符
MAX_ARGS_CHARS = 300

#: 工具 schema 最多打印多少字符 (full=True 时不限制)
MAX_SCHEMA_CHARS = 400

#: 已经打印过的 system prompt (避免每轮重复刷屏)
_SEEN_SYSTEM_PROMPTS: set[str] = set()


def _truncate(text: str, limit: int | None) -> str:
    """超长截断并标注剩余量。``limit=None`` 表示不截断。"""
    if limit is None or len(text) <= limit:
        return text
    return f"{text[:limit]} … (+{len(text) - limit} 字符)"


def _safe_repr(obj: Any, limit: int | None = MAX_ARGS_CHARS) -> str:
    """把任意对象转成可读字符串, 出错也不抛。"""
    if obj is None:
        return "None"
    if isinstance(obj, str):
        return _truncate(obj, limit)
    try:
        return _truncate(json.dumps(obj, ensure_ascii=False, default=str, indent=2), limit)
    except (TypeError, ValueError):
        return _truncate(repr(obj), limit)


def _estimate_tokens(text: str) -> int:
    """粗略 token 估算。

    不是精确值 —— 中英混排差异很大, 这里只用来给个量级感。
    规则: 英文按 4 字符/token, CJK 按 1.5 字符/token。
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return int(cjk / 1.5 + other / 4)


def _message_text(msg: Any) -> str:
    """取消息正文。多模态 content 是 block 列表, 拼成文本。"""
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text", "")))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return str(content)


def _describe_messages(
    messages: list, body_limit: int | None
) -> list[dict[str, Any]]:
    """把消息列表压成结构化摘要。"""
    out = []
    for msg in messages:
        kind = type(msg).__name__
        entry: dict[str, Any] = {"type": kind}

        # tool_calls 是 AIMessage 独有的
        calls = getattr(msg, "tool_calls", None)
        if calls:
            entry["tool_calls"] = [
                {"name": c.get("name"), "args": _format_args(c.get("args", {}))}
                for c in calls
            ]

        # tool 结果
        if kind == "ToolMessage":
            entry["tool_call_id"] = getattr(msg, "tool_call_id", None)
            entry["name"] = getattr(msg, "name", None)
            entry["status"] = getattr(msg, "status", None)

        text = _message_text(msg)
        entry["chars"] = len(text)
        entry["content"] = _truncate(text, body_limit)

        out.append(entry)
    return out


def _format_args(args: Any, limit: int | None = MAX_ARGS_CHARS) -> str:
    """把工具参数格式化成一行 (或多行缩进对齐)。

    ``json.dumps(indent=2)`` 出来的多行 JSON 嵌在
    ``-> read({...})`` 里会缩进错位, 所以这里压缩成单行;
    太长时才换行。
    """
    if not isinstance(args, dict):
        return _truncate(str(args), limit)

    if not args:
        return "{}"

    parts = []
    for key, value in args.items():
        text = value if isinstance(value, str) else json.dumps(
            value, ensure_ascii=False, default=str
        )
        parts.append(f"{key}={text!r}")

    one_line = ", ".join(parts)
    return _truncate(one_line, limit)


def _tool_name(tool: Any) -> str:
    """从各种形态的工具定义里取名字。"""
    if isinstance(tool, dict):
        name = tool.get("name")
        if not name:
            fn = tool.get("function")
            if isinstance(fn, dict):
                name = fn.get("name")
        return str(name or "?")
    return str(getattr(tool, "name", None) or "?")


def _tool_schema(tool: Any) -> Any:
    """取工具的 schema (参数定义 + 描述)。

    LangChain 的工具对象上有 ``args_schema`` (pydantic 模型);
    已经转成 OpenAI 格式的 dict 则直接用 ``function.parameters``。

    注意: pydantic 生成的 JSON Schema 会把 docstring 同时放进
    ``parameters.description`` 和顶层 ``description`` ——
    实际发给 provider 时只有一份, 这里去掉重复的那份。
    """
    if isinstance(tool, dict):
        fn = tool.get("function")
        if isinstance(fn, dict):
            params = fn.get("parameters")
            desc = fn.get("description")
            if isinstance(params, dict) and params.get("description") == desc:
                params = {k: v for k, v in params.items() if k != "description"}
            return {"description": desc, "parameters": params}
        return tool

    schema = getattr(tool, "args_schema", None)
    desc = getattr(tool, "description", None) or ""

    params: Any = None
    if schema is not None:
        # pydantic 模型 -> JSON Schema
        if hasattr(schema, "model_json_schema"):
            try:
                params = schema.model_json_schema()
            except Exception:  # noqa: BLE001 - 只影响调试输出
                params = None
        elif isinstance(schema, dict):
            params = schema

    if params is None:
        params = {"__note__": "拿不到参数 schema"}
    elif isinstance(params, dict) and "description" in params:
        # pydantic 生成的 parameters.description 是 docstring 的**缩进版**,
        # 跟顶层 description 不完全一样, 但内容重复 —— 一律去掉。
        params = {k: v for k, v in params.items() if k != "description"}

    return {"description": desc, "parameters": params}


def _describe_runtime(runtime: Any) -> dict[str, Any]:
    """提取 runtime 里的可读信息。"""
    if runtime is None:
        return {}

    info: dict[str, Any] = {}

    context = getattr(runtime, "context", None)
    if context is not None:
        info["context"] = _safe_repr(context, MAX_ARGS_CHARS)

    info["has_store"] = getattr(runtime, "store", None) is not None
    info["has_stream_writer"] = getattr(runtime, "stream_writer", None) is not None

    previous = getattr(runtime, "previous", None)
    if previous is not None:
        info["previous"] = _safe_repr(previous, MAX_ARGS_CHARS)

    return info


def reset_context_cache() -> None:
    """清空「已打印过的 system prompt」缓存。

    每次新建 agent 时调一下, 避免上一个 agent 的 prompt 让下一个不打印全文。
    """
    _SEEN_SYSTEM_PROMPTS.clear()


def _model_name(request: ModelRequest) -> str:
    """取模型名。不同封装层字段不一样, 逐个试。"""
    model = getattr(request, "model", None)
    if model is None:
        return "?"
    for attr in ("model_name", "model", "model_id"):
        value = getattr(model, attr, None)
        if isinstance(value, str) and value:
            return value
    # 有些实现把名字塞在 model_kwargs 里
    kwargs = getattr(model, "model_kwargs", None)
    if isinstance(kwargs, dict):
        for key in ("model", "model_name"):
            value = kwargs.get(key)
            if isinstance(value, str) and value:
                return value
    return type(model).__name__


def _print_system(request: ModelRequest, full: bool) -> None:
    """打印 system prompt。"""
    system = getattr(request, "system_message", None)
    system_text = system.content if system is not None else None

    print("\n--- [0] system message ---")
    if not system_text:
        print("  (无)")
        return

    if not full and system_text in _SEEN_SYSTEM_PROMPTS:
        print(f"  (同上, {len(system_text)} 字符, 未变化)")
        return

    for line in str(system_text).splitlines() or [""]:
        print(f"  | {line}")
    print(
        f"  [长度 {len(system_text)} 字符, 约 {_estimate_tokens(str(system_text))} tokens]"
    )
    _SEEN_SYSTEM_PROMPTS.add(str(system_text))


def _print_tools(request: ModelRequest, full: bool) -> None:
    """打印工具声明 (完整 schema, 不只是名字)。"""
    tools = getattr(request, "tools", None) or []
    schema_limit = None if full else MAX_SCHEMA_CHARS

    print(f"\n--- [1] tool declarations ({len(tools)} 个) ---")
    if not tools:
        print("  (无)")
        return

    for i, tool in enumerate(tools, start=1):
        name = _tool_name(tool)
        schema = _tool_schema(tool)
        rendered = _safe_repr(schema, schema_limit)

        print(f"\n  [{i}] {name}")
        for line in rendered.splitlines() or [""]:
            print(f"      | {line}")


def _print_messages(request: ModelRequest, full: bool) -> None:
    """打印历史消息 (完整内容, 不截断或按 limit 截断)。"""
    messages = getattr(request, "messages", None) or []
    body_limit = None if full else MAX_BODY_CHARS
    entries = _describe_messages(messages, body_limit)

    print(f"\n--- [2] 消息 ({len(messages)} 条) ---")
    for i, entry in enumerate(entries, start=1):
        print(f"\n  [{i}] {entry['type']}")
        for key in ("name", "tool_call_id", "status"):
            if entry.get(key) is not None:
                print(f"      {key}: {entry[key]}")
        if entry.get("tool_calls"):
            for call in entry["tool_calls"]:
                print(f"      -> {call['name']}({call['args']})")
        print(f"      内容 ({entry.get('chars', 0)} 字符):")
        for line in str(entry.get("content", "")).splitlines() or [""]:
            print(f"      | {line}")

    total_chars = sum(e.get("chars", 0) for e in entries)
    print(
        f"\n  [消息合计 {total_chars} 字符, 约 {_estimate_tokens(str(total_chars))} tokens]"
    )


def _print_config(request: ModelRequest) -> None:
    """打印请求配置和 runtime。"""
    print("\n--- [3] 请求配置 ---")
    print(f"  model         : {_model_name(request)}")
    print(f"  tool_choice   : {_safe_repr(getattr(request, 'tool_choice', None))}")
    print(f"  response_fmt  : {_safe_repr(getattr(request, 'response_format', None))}")
    print(f"  model_settings: {_safe_repr(getattr(request, 'model_settings', None))}")

    runtime_info = _describe_runtime(getattr(request, "runtime", None))
    if runtime_info:
        print("\n--- runtime ---")
        for key, value in runtime_info.items():
            print(f"  {key}: {value}")

    state = getattr(request, "state", None)
    if state is not None:
        try:
            print(f"\n--- state 键 ---\n  {list(state.keys())}")
        except (AttributeError, TypeError):
            pass


def _print_summary(request: ModelRequest) -> None:
    """打印各部分的 token 占用汇总。

    这是最有用的一张表 —— 能直接看出
    「哪一段占了大头」「改哪里会毁掉缓存」。
    """
    system = getattr(request, "system_message", None)
    system_text = str(system.content) if system is not None and system.content else ""

    tools = getattr(request, "tools", None) or []
    tools_text = json.dumps(
        [_tool_schema(t) for t in tools], ensure_ascii=False, default=str
    )

    messages = getattr(request, "messages", None) or []
    messages_text = "\n".join(_message_text(m) for m in messages)

    rows = [
        ("[0] system message", system_text),
        ("[1] tool declarations", tools_text),
        ("[2] 消息", messages_text),
    ]

    print("\n--- token 分布 ---")
    print(f"  {'':<24}{'字符':>9}{'~tokens':>9}{'占比':>8}")
    print(f"  {'-' * 50}")

    total_chars = sum(len(text) for _, text in rows)
    total_tokens = sum(_estimate_tokens(text) for _, text in rows)

    for label, text in rows:
        chars = len(text)
        tokens = _estimate_tokens(text)
        pct = (tokens / total_tokens * 100) if total_tokens else 0
        print(f"  {label:<24}{chars:>9}{tokens:>9}{pct:>7.1f}%")

    print(f"  {'-' * 50}")
    print(f"  {'合计':<24}{total_chars:>9}{total_tokens:>9}")

    # 缓存门槛提示
    if total_tokens < 1024:
        print(
            f"\n  [!] 总前缀 ~{total_tokens} tokens, **低于 1024 的缓存门槛** —— "
            "不会命中 prompt cache。"
        )


def _dump(request: ModelRequest, label: str = "", full: bool = False) -> None:
    """把完整请求上下文打印出来。

    按 provider 实际收到的顺序: system -> tools -> messages。
    """
    print("\n" + "=" * 74)
    title = "完整请求上下文"
    if full:
        title += " (完整, 不截断)"
    if label:
        title += f" {label}"
    print(f"  {title}")
    print("=" * 74)

    _print_system(request, full)
    _print_tools(request, full)
    _print_messages(request, full)
    _print_config(request)
    _print_summary(request)

    print("=" * 74 + "\n")


class DumpContextMiddleware(AgentMiddleware):
    """打印完整请求上下文的中间件。

    **同时实现同步和异步两条路径** (``wrap_model_call`` /
    ``awrap_model_call``)。

    为什么不用 ``@wrap_model_call`` 装饰器:
        装饰器只支持**一个**方向 (同步函数 → 只支持 ``invoke``,
        异步函数 → 只支持 ``ainvoke``)。而 anvil 两种都要用 ——
        CLI 用 ``invoke``, ``/init`` 的探索阶段用 ``ainvoke``。
    """

    def __init__(self, full: bool = False) -> None:
        """构造。

        Args:
            full: 是否**不截断**任何内容 (完整 schema + 完整消息)。
        """
        super().__init__()
        self.full = full

    def wrap_model_call(self, request: ModelRequest, handler):
        """同步路径。"""
        _dump(request, full=self.full)
        return handler(request)

    async def awrap_model_call(self, request: ModelRequest, handler):
        """异步路径。"""
        _dump(request, full=self.full)
        return await handler(request)


#: 默认版 —— 消息正文按 ``MAX_BODY_CHARS`` 截断, schema 按 ``MAX_SCHEMA_CHARS``
dump_context = DumpContextMiddleware(full=False)

#: 完整版 —— 什么都不截断
dump_context_full = DumpContextMiddleware(full=True)
