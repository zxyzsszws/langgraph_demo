"""观测中间件。

只做「看」的事, 不改变任何行为:

- ``show_progress`` —— 每次调模型前, 打印当前消息状态
- ``show_tool`` —— 包住每次工具调用, 打印工具名 + 参数 + 耗时 + 结果摘要

放在一起是因为它们都是「调试 / 演示用」的可观测性中间件,
生产环境通常整套关掉。

.. note::

   ``show_tool`` 同时实现了**同步和异步**两条路径
   (``wrap_tool_call`` / ``awrap_tool_call``)。

   LangChain 的 ``@wrap_tool_call`` 装饰器只支持一个方向:
   同步函数 → 只支持 ``invoke``, 异步函数 → 只支持 ``ainvoke``。
   anvil 两种都要用 (CLI 同步, ``/init`` 探索阶段异步),
   所以这里用子类实现两条路径。
"""

from __future__ import annotations

import time

from langchain.agents.middleware import (
    AgentMiddleware,
    ToolCallRequest,
    before_model,
)


#: 结果摘要的最大字符数
PREVIEW_CHARS = 80

#: ``show_progress`` 里每条消息正文的截断长度。
#:
#: 不截的话一次工具循环能刷屏几十屏 —— system prompt 本身就 5000+ 字,
#: 一个 ``read`` 结果可能上万字, 而这里要的是“看懂对话到哪一步了”,
#: 不是完整内容。
MSG_PREVIEW_CHARS = 160

#: 每次调模型前回看几条。
#:
#: 3 条是权衡: 1 条看不出上下文 (只知道上一条是什么), 5 条以上在大
#: 工具循环里会把日志淹掉。三条刚好能看出“用户问什么 -> 模型要干什么
#: -> 工具返回什么”这个最基本的推进节奏。
MSG_HISTORY = 3


def _brief(msg, limit: int = MSG_PREVIEW_CHARS) -> str:
    """把一条消息压成一行。

    单独提出来是因为三种内容需要三种处理: 正文要折行, 工具调用要
    展开成 ``name(args)``, 工具结果要标明是谁返回的 —— 否则日志里
    一串 ``ToolMessage`` 根本分不清是哪次调用。

    Args:
        msg: LangChain 消息对象。
        limit: 正文最长多少字。

    Returns:
        单行摘要, 不含换行 (换行会让日志排版散架)。
    """
    kind = type(msg).__name__

    # 工具调用: 正文往往是空的, 真正有用的是 tool_calls
    calls = getattr(msg, "tool_calls", None) or []
    if calls:
        names = ", ".join(
            f"{c.get('name')}({_arg_preview(c.get('args'))})" for c in calls
        )
        text = f" -> {names}"
        body = str(getattr(msg, "content", "") or "").strip()
        if body:
            text = f" {_clip(body, limit)}{text}"
        return text.strip()

    content = getattr(msg, "content", "")
    if not isinstance(content, str):
        content = str(content)
    text = _clip(content, limit)

    # 工具结果标明来源: 一串 ToolMessage 不标名字无从分辨
    name = getattr(msg, "name", None)
    if kind == "ToolMessage" and name:
        text = f"<{name}> {text}"

    # 旁路/模式提示: 正文很长且每次都一样, 只标身份
    if "<system-reminder>" in content[:40]:
        text = "<system-reminder> ..."

    return text


def _clip(text: str, limit: int) -> str:
    """折成单行并截断。"""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    return flat[:limit] + "..."


def _arg_preview(args) -> str:
    """工具参数的一行预览。"""
    if not isinstance(args, dict) or not args:
        return ""
    items = list(args.items())
    # 只有一个参数时只显示值 —— ``read(path=D:/...)`` 比 ``read(D:/...)`` 啰嗦
    if len(items) == 1:
        return _clip(str(items[0][1]), 60)
    return _clip(", ".join(f"{k}={_clip(str(v), 40)}" for k, v in items), 60)


def format_progress(messages: list) -> str:
    """把最近几条消息格式化成多行文本。

    纯函数, 不打印 —— 打印部分交给 :func:`show_progress`。拆开是为了
    能直接断言输出内容: ``@before_model`` 会把函数包成 middleware
    对象, 从外面调不到原函数。

    Args:
        messages: 当前对话的全部消息。

    Returns:
        可打印的多行文本 (不含末尾换行)。
    """
    recent = messages[-MSG_HISTORY:]
    start = len(messages) - len(recent)

    lines = [f"  [hook] 调模型前 (共 {len(messages)} 条, 最近 {len(recent)} 条):"]

    # 正序 (旧 -> 新): 日志是从上往下读的, 倒序会让“上一个动作”
    # 出现在最上面, 读者得反向重建时间线。
    for i, msg in enumerate(recent, start=start):
        kind = type(msg).__name__.replace("Message", "")
        lines.append(f"           #{i:<3} {kind:<10} {_brief(msg)}")

    return "\n".join(lines)


@before_model
def show_progress(state, runtime) -> None:
    """每次调模型前跑一次, 打印最近几条消息。

    注意: ``before_model`` 在**每一轮**模型/工具循环里都会触发,
    不是只跑一次。所以这里能看到对话在推进。

    打印 **最近几条** 而不只是上一条的类型: 只看“上一条是 ToolMessage”
    根本判断不了对话进行到哪了 —— 是刚读完文件? 刚被护栏拦了?
    还是模型连续调了三次工具? 回看几条才看得出节奏。

    这是调试输出, 不参与任何决策。
    """
    print(format_progress(state.get("messages") or []))


class ShowToolMiddleware(AgentMiddleware):
    """打印工具调用过程的中间件 (同步 + 异步都支持)。"""

    def wrap_tool_call(self, request: ToolCallRequest, handler):
        """同步路径。"""
        name = request.tool_call.get("name")
        args = request.tool_call.get("args")

        t0 = time.perf_counter()
        print(f"  [hook] 调用工具 {name}({args})")

        result = handler(request)

        dt = (time.perf_counter() - t0) * 1000
        text = str(getattr(result, "content", result))
        print(f"  [hook]   -> 完成 {dt:.0f}ms | {text[:PREVIEW_CHARS]}")

        return result

    async def awrap_tool_call(self, request: ToolCallRequest, handler):
        """异步路径。"""
        name = request.tool_call.get("name")
        args = request.tool_call.get("args")

        t0 = time.perf_counter()
        print(f"  [hook] 调用工具 {name}({args})")

        result = await handler(request)

        dt = (time.perf_counter() - t0) * 1000
        text = str(getattr(result, "content", result))
        print(f"  [hook]   -> 完成 {dt:.0f}ms | {text[:PREVIEW_CHARS]}")

        return result


#: 工具调用观测中间件
show_tool = ShowToolMiddleware()
"""打印每次工具调用的名字、参数、耗时和结果摘要。"""
