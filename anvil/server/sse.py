"""SSE 编码 —— 把 :class:`anvil.api.Event` 流转成 ``text/event-stream`` 文本。

单独一个模块, 因为它解决的是一个**独立问题**: 事件生成器可能
长时间不出结果, 而中间代理会在 30-60s 后掐断空闲连接。所以产生
和保活必须是两个并发任务。
"""

from __future__ import annotations

import asyncio
import json

from anvil.api import ApiError

#: SSE 保活间隔 (秒)。中间代理通常在 30-60s 后断连空闲连接。
PING_INTERVAL = 15.0

_DONE = object()


def fmt(event: str, data: dict) -> str:
    """格式化一条 SSE 消息。

    ``ensure_ascii=False`` 是必须的 —— 默认转义会把中文变成
    ``\\u4f60\\u597d``, 前端能解但日志里没法读。
    """
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def encode(agen):
    """把事件生成器转成 SSE 文本流, 顺带做保活。

    用一个队列把「产生事件」和「发送字节」解耦, 这样可以在
    ``queue.get()`` 上加超时 —— 超时就发 ping, 而不是傻等。
    """
    queue: asyncio.Queue = asyncio.Queue()

    async def produce():
        try:
            async for ev in agen:
                await queue.put(ev)
        except ApiError as exc:
            queue.put_nowait(("error", exc.kind, exc.message))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 任何异常都要让前端知道
            queue.put_nowait(("error", "internal", f"{type(exc).__name__}: {exc}"))
        finally:
            queue.put_nowait(_DONE)

    task = asyncio.create_task(produce())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=PING_INTERVAL)
            except TimeoutError:
                yield fmt("ping", {})
                continue

            if item is _DONE:
                break
            if isinstance(item, tuple) and item and item[0] == "error":
                yield fmt("error", {"kind": item[1], "message": item[2]})
                break
            yield fmt(str(item.type), item.data)
    finally:
        task.cancel()


#: StreamingResponse 需要的响应头。
#:
#: ``X-Accel-Buffering: no`` 给 nginx 看 —— 不加的话它会缓冲整个
#: 响应, 流式效果直接消失。
STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}
