"""FastAPI 应用 —— 路由声明。

**薄协议层**: 把 HTTP 请求翻译成 :meth:`anvil.api.ApiService` 调用,
把事件流交给 :mod:`anvil.server.sse` 编码。**不含业务逻辑。**

分层::

    app.py (这里)  →  anvil.api.ApiService  →  anvil.agents / anvil.store

之所以单独成包而不是散在 ``anvil/`` 根目录: FastAPI 是**可选依赖**,
只用 CLI 的人不该被迫安装 web 框架。
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from anvil.api import ApiError, ApiService
from anvil.api.errors import HTTP_STATUS, ErrorKind, bad_request, busy
from anvil.api.models import EventType
from anvil.server.sse import STREAM_HEADERS, encode, fmt

#: 静态资源目录 (index.html + vendor/)。
#:
#: 前端刻意放在 ``anvil/desktop/`` 而不是 ``anvil/server/static/``:
#: 前端和后端可以各自独立演进 (比如以后前端换成 Vue 工程),
#: 后端不需要跟着动目录结构。
STATIC_DIR = Path(__file__).resolve().parent.parent / "desktop" / "static"


def create_app(service: ApiService | None = None) -> FastAPI:
    """构造 FastAPI 应用。

    Args:
        service: 注入的 ApiService (测试用)。默认自己建一个。
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not hasattr(app.state, "api"):
            app.state.api = ApiService()

        # 启动时扫一次孤儿 btw。
        #
        # 删主会话时已经级联删 btw 了, 但那条规则只对**今后**的删除
        # 生效 —— 从旧版本升级上来的库里已经有孤儿 (实测 8 个线程
        # 80 个 checkpoint), 而且没有任何 UI 入口能看到它们。
        #
        # 放在启动时而不是删会话时: 删会话时多一次全表扫描会拖慢
        # 那个请求, 而启动本来就要等。
        try:
            removed = app.state.api.purge_orphan_btw()
            if removed:
                print(f"  [anvil] 清理了 {removed} 个孤儿旁路线程")
        except Exception:  # noqa: BLE001 - 清理失败不该挡住启动
            pass

        yield
        app.state.api.close()

    app = FastAPI(title="anvil", version="0.1.0", lifespan=lifespan)
    if service is not None:
        app.state.api = service

    def api(request: Request) -> ApiService:
        return request.app.state.api

    # ---------------------------------------------------------------- 异常
    # 统一出口: 业务层只抛 ApiError, 到边界才翻译成状态码。
    # 这样 ApiService 完全不知道 HTTP 的存在 (可离线测试)。
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return JSONResponse(exc.to_dict(), status_code=HTTP_STATUS.get(exc.kind, 500))

    # ---------------------------------------------------------------- 健康
    @app.get("/api/health")
    async def health(request: Request):
        return api(request).health()

    # ---------------------------------------------------------------- 会话
    @app.get("/api/sessions")
    async def list_sessions(request: Request, limit: int = 20, include_archived: bool = False):
        items = api(request).list_sessions(limit=limit, include_archived=include_archived)
        return {"sessions": [s.to_dict() for s in items], "total": len(items)}

    @app.post("/api/sessions", status_code=201)
    async def create_session(request: Request):
        body = await _json(request)
        s = api(request).create_session(
            title=body.get("title", ""),
            cwd=body.get("cwd", ""),
            agent_profile=body.get("agent_profile", "build"),
            workspace_id=body.get("workspace_id", ""),
        )
        return s.to_dict()

    @app.get("/api/sessions/{thread_id}")
    async def get_session(request: Request, thread_id: str):
        return api(request).get_session(thread_id).to_dict()

    @app.patch("/api/sessions/{thread_id}")
    async def patch_session(request: Request, thread_id: str):
        """Partial update of a session.

        ``title`` and ``model`` are independent -- sending only one must not
        wipe the other, so each is applied only when present in the body.

        ``workspace_id`` is deliberately **not** patchable: the binding decides
        the tool root, and past tool calls recorded relative paths against it.
        Moving a session would silently re-point those paths at other files.
        """
        body = await _json(request)
        svc = api(request)
        if "workspace_id" in body:
            from anvil.api.errors import bad_request

            raise bad_request(
                "会话的 workspace 不可更改；要换目录请新建会话"
            )
        out = None
        if "title" in body:
            out = svc.rename_session(thread_id, body.get("title", ""))
        if "model" in body:
            out = svc.set_model(thread_id, body.get("model", ""))
        if "context_start" in body or "context_end" in body:
            info = svc.get_session(thread_id)
            out = svc.set_context_range(
                thread_id,
                body.get("context_start", info.context_start),
                body.get("context_end", info.context_end),
            )
        if out is None:
            out = svc.get_session(thread_id)
        return out.to_dict()

    @app.delete("/api/sessions/{thread_id}", status_code=204)
    async def delete_session(request: Request, thread_id: str):
        # 级联: 会话 + 它的 btw 线程 + 所有 subagent 线程。
        # 返回体是 204 (空), 所以统计信息不进响应 —— 前端不需要知道
        # 删了多少, 只需要知道「删干净了」。
        api(request).delete_session(thread_id)
        return None

    @app.post("/api/sessions/{thread_id}/archive")
    async def archive_session(request: Request, thread_id: str):
        body = await _json(request)
        flag = bool(body.get("archived", True))
        return api(request).set_archived(thread_id, flag).to_dict()

    # ---------------------------------------------------------------- 工作区
    @app.get("/api/workspaces")
    async def list_workspaces(request: Request):
        return {"workspaces": [w.to_dict() for w in api(request).list_workspaces()]}

    @app.post("/api/workspaces", status_code=201)
    async def create_workspace(request: Request):
        body = await _json(request)
        w = api(request).create_workspace(
            path=body.get("path", ""), name=body.get("name", "")
        )
        return w.to_dict()

    # 注意顺序: FastAPI 按注册顺序匹配, 所以 /browse 必须在 /{workspace_id}
    # 之前注册, 否则 "browse" 会被当成一个 workspace id。
    @app.get("/api/workspaces/browse")
    async def browse_workspace(
        request: Request, path: str = "", limit: int = 200
    ):
        """List sub-directories so the UI can pick one instead of typing."""
        return api(request).workspaces.browse(path)

    @app.get("/api/workspaces/{workspace_id}")
    async def get_workspace(request: Request, workspace_id: str):
        return api(request).workspaces.get(workspace_id).to_dict()

    @app.patch("/api/workspaces/{workspace_id}")
    async def patch_workspace(request: Request, workspace_id: str):
        body = await _json(request)
        if "name" in body:
            return api(request).rename_workspace(
                workspace_id, body.get("name", "")
            ).to_dict()
        return api(request).workspaces.get(workspace_id).to_dict()

    @app.delete("/api/workspaces/{workspace_id}", status_code=204)
    async def delete_workspace(request: Request, workspace_id: str):
        """Delete a workspace **and every session inside it** (cascading).

        Sessions go with it, and each session takes its own derived threads
        (btw + subagents) along. Only the directory on disk is left alone.
        """
        api(request).delete_workspace(workspace_id)
        return None

    # ---------------------------------------------------------------- 消息
    @app.get("/api/sessions/{thread_id}/messages")
    async def get_messages(request: Request, thread_id: str):
        msgs = await api(request).history(thread_id)
        return {"thread_id": thread_id, "messages": [m.to_dict() for m in msgs]}

    @app.get("/api/sessions/{thread_id}/context")
    async def get_context(request: Request, thread_id: str):
        """Context snapshot: token counts, plus details when ``?debug=1``.

        Debug output is opt-in because the system prompt alone is several KB
        and would swamp the numbers the UI actually shows.
        """
        params = request.query_params

        def _flag(name: str) -> bool:
            return params.get(name, "").lower() in ("1", "true", "yes", "on")

        debug = _flag("debug")
        try:
            limit = int(params.get("messages", 8))
        except (TypeError, ValueError):
            limit = 8
        limit = max(0, min(limit, 50))

        snap = await api(request).context(
            thread_id, debug=debug, debug_messages=limit
        )
        return snap.to_dict()

    @app.post("/api/sessions/{thread_id}/messages")
    async def post_message(request: Request, thread_id: str):
        body = await _json(request)
        content = (body.get("content") or "").strip()
        mode = body.get("mode")
        stream = bool(body.get("stream", True))

        svc = api(request)

        # 参数校验必须在**开流之前**做。
        #
        # 一旦返回 StreamingResponse, 200 响应头就已经发出去了,
        # 之后发现「会话不存在」只能走 ``event: error`` —— 前端拿到
        # 200 + 错误事件, 很难区分于正常结束。所以这里显式预检。
        svc.sessions.get_session(thread_id)  # 不存在 → 404
        if not content:
            raise bad_request("消息内容不能为空")
        if svc.is_running(thread_id):
            raise busy(f"会话 {thread_id} 正在执行中, 请稍后")

        if not stream:
            return await _collect(svc, thread_id, content, mode)

        return StreamingResponse(
            encode(svc.send_message(thread_id, content, mode)),
            media_type="text/event-stream",
            headers=STREAM_HEADERS,
        )

    @app.get("/api/sessions/{thread_id}/stream")
    async def stream_session(request: Request, thread_id: str):
        """只读订阅 —— 目前等同于「重发历史」, 给刷新页面用。"""
        svc = api(request)

        async def gen():
            for m in await svc.history(thread_id):
                yield fmt("message", m.to_dict())
            yield fmt(EventType.PING, {})

        return StreamingResponse(
            gen(), media_type="text/event-stream", headers=STREAM_HEADERS
        )

    @app.post("/api/sessions/{thread_id}/mode")
    async def set_mode(request: Request, thread_id: str):
        body = await _json(request)
        return await api(request).set_mode(thread_id, body.get("mode", "build"))

    @app.post("/api/sessions/{thread_id}/abort", status_code=202)
    async def abort(request: Request, thread_id: str):
        svc = api(request)
        # 真的取消任务, 不只置标志位 —— 见 runner.cancel 的说明
        cancelled = await svc.abort(thread_id)
        if not cancelled:
            return JSONResponse({"aborted": False}, status_code=204)
        return {"aborted": True}

    # ---------------------------------------------------------------- 旁路问答
    @app.post("/api/sessions/{thread_id}/btw")
    async def post_btw(request: Request, thread_id: str):
        """旁路问答 (``/btw``) —— 无工具, 不写主会话历史。

        与 ``/messages`` 的一处重要差别: **没有 busy 检查**。
        btw 写的是 ``<主id>#btw`` 这个独立 checkpoint 线程, 主会话正在
        跑也不冲突 —— 用户就是想趁 agent 干活时问一句题外话。
        """
        body = await _json(request)
        content = (body.get("content") or "").strip()
        mode = body.get("mode")

        svc = api(request)
        svc.sessions.get_session(thread_id)   # 不存在 → 404
        if not content:
            raise bad_request("消息内容不能为空")

        if not bool(body.get("stream", True)):
            return await _collect_btw(svc, thread_id, content, mode)

        return StreamingResponse(
            encode(svc.btw(thread_id, content, mode)),
            media_type="text/event-stream",
            headers=STREAM_HEADERS,
        )

    @app.get("/api/sessions/{thread_id}/btw")
    async def get_btw(request: Request, thread_id: str):
        """读旁路问答历史 (重新打开弹窗时恢复)。"""
        svc = api(request)
        svc.sessions.get_session(thread_id)
        items = await svc.btw_history(thread_id)
        # to_dict 而不是 model_dump: MessageOut 的 to_dict 会把 role/type
        # 转成字符串并与 /messages、/stream 的输出保持同一形状。
        return {"messages": [m.to_dict() for m in items]}

    @app.get("/api/sessions/{thread_id}/subagents")
    async def get_subagents(request: Request, thread_id: str):
        """列出会话派过的子代理 (名字 / 状态 / 最终回答)。

        子代理的对话在**独立线程**里 —— 主会话只看到最终报告。
        这个接口让前端能单独展示子代理做了什么。
        """
        svc = api(request)
        svc.sessions.get_session(thread_id)
        runs = await svc.messages.subagent_runs(thread_id)
        return {"subagents": runs}

    @app.get("/api/sessions/{thread_id}/subagents/{run_id}/messages")
    async def get_subagent_messages(request: Request, thread_id: str, run_id: str):
        """读某个子代理运行的完整对话。"""
        svc = api(request)
        svc.sessions.get_session(thread_id)
        items = await svc.messages.subagent_history(thread_id, run_id)
        return {"run_id": run_id, "messages": [m.to_dict() for m in items]}

    @app.delete("/api/sessions/{thread_id}/btw")
    async def delete_btw(request: Request, thread_id: str):
        """清空旁路问答历史。只删 ``#btw`` 线程, 主会话不受影响。"""
        svc = api(request)
        svc.sessions.get_session(thread_id)
        return await svc.clear_btw(thread_id)

    # ---------------------------------------------------------------- 压缩
    @app.get("/api/sessions/{thread_id}/compact")
    async def get_compaction(request: Request, thread_id: str):
        """压缩状态: 是否已压、摘要、预算与阈值。"""
        return api(request).compaction_state(thread_id)

    @app.post("/api/sessions/{thread_id}/compact")
    async def compact(request: Request, thread_id: str):
        """手动压缩。

        Body: ``{"keep_messages": 6}`` (可选)。

        错误: 404 会话不存在 / 409 正在执行 / 400 历史太短或摘要不合模板。
        """
        body = await _json(request)
        keep = body.get("keep_messages")
        try:
            keep_n = int(keep) if keep is not None else 6
        except (TypeError, ValueError):
            raise bad_request(f"keep_messages 必须是整数: {keep!r}")
        return await api(request).compact(thread_id, keep_messages=max(1, keep_n))

    @app.delete("/api/sessions/{thread_id}/compact")
    async def undo_compact(request: Request, thread_id: str):
        """撤销压缩, 历史恢复完整。"""
        return api(request).undo_compaction(thread_id)

    # ---------------------------------------------------------------- 清单
    @app.get("/api/tools")
    async def tools(request: Request):
        return {"tools": [t.to_dict() for t in api(request).tools()]}

    @app.get("/api/modes")
    async def modes(request: Request):
        return {"modes": [m.to_dict() for m in api(request).modes()]}

    @app.get("/api/skills")
    async def skills(request: Request):
        return api(request).skills()

    @app.get("/api/subagents")
    async def subagents(request: Request):
        return api(request).subagents()

    @app.get("/api/models")
    async def models(request: Request):
        return {"models": api(request).models()}

    @app.get("/api/commands")
    async def commands(request: Request):
        return {"commands": api(request).commands()}

    @app.post("/api/commands")
    async def run_command(request: Request):
        """执行斜杠命令。

        Body: ``{"line": "/compact", "thread_id": "..."}``。

        ``thread_id`` 是会话级命令必需的 —— ``/compact`` 得知道压哪个会话。
        不传时压缩类命令会明确报"没有绑定会话", 而不是静默压错对象。
        """
        body = await _json(request)
        result = await api(request).run_command(
            body.get("line", ""),
            thread_id=body.get("thread_id") or "",
        )
        return result.to_dict()

    @app.get("/api/stats")
    async def stats(request: Request):
        return api(request).stats().to_dict()

    # ---------------------------------------------------------------- 静态
    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.get("/")
        async def index():
            return FileResponse(str(STATIC_DIR / "index.html"))

    return app


# ---------------------------------------------------------------- 辅助
async def _json(request: Request) -> dict:
    """读 JSON body, 空 body 当空 dict。

    宽容处理是刻意的 —— 例如 ``POST /sessions/xxx/archive`` 不带 body
    时应该按「archived=true」处理, 而不是 422。
    """
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def _collect(svc: ApiService, thread_id: str, content: str, mode) -> dict:
    """非流式: 收完整事件流, 只回最终结果。"""
    reply, usage = "", {}
    async for ev in svc.send_message(thread_id, content, mode):
        if ev.type == EventType.TOKEN:
            reply += ev.data.get("delta", "")
        elif ev.type == EventType.ERROR:
            raise ApiError(
                ErrorKind(ev.data.get("kind", "internal")),
                ev.data.get("message", ""),
            )
        elif ev.type == EventType.DONE:
            usage = ev.data.get("usage", {})
    info = svc.get_session(thread_id)
    return {
        "thread_id": thread_id,
        "reply": reply,
        "mode": info.agent_profile,
        "message_count": info.message_count,
        "usage": usage,
    }


async def _collect_btw(svc: ApiService, thread_id: str, content: str, mode) -> dict:
    """非流式的旁路问答。"""
    reply, usage = "", {}
    async for ev in svc.btw(thread_id, content, mode):
        if ev.type == EventType.TOKEN:
            reply += ev.data.get("delta", "")
        elif ev.type == EventType.ERROR:
            raise ApiError(
                ErrorKind(ev.data.get("kind", "internal")),
                ev.data.get("message", ""),
            )
        elif ev.type == EventType.DONE:
            usage = ev.data.get("usage", {})
    return {
        "thread_id": thread_id,
        "btw_thread_id": svc.runner.btw_thread_for(thread_id),
        "reply": reply,
        "usage": usage,
    }


def _factory_for_reload() -> FastAPI:
    """给 ``uvicorn --reload`` 用的工厂。

    uvicorn 的 reload 模式只能接受 import string, 拿不到 CLI 参数,
    所以 cwd 通过环境变量传进来。
    """
    import os

    from anvil.api import ApiService

    return create_app(ApiService(cwd=os.environ.get("ANVIL_SERVER_CWD")))
