"""简易 Web 前端 —— 实时展示 agent 执行过程。

技术选型: FastAPI + SSE (Server-Sent Events)。

- ``GET  /``              前端页面 (单文件, 无构建步骤)
- ``POST /api/run``       启动一次工作流, 返回 job id
- ``GET  /api/stream/{id}`` SSE 流, 推送进度事件
- ``GET  /api/report/{id}`` 取最终报告 (Markdown)
- ``GET  /api/graph``     取 Mermaid 拓扑图

启动::

    python -m report_agent.web --port 8000
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from .config import Settings, build_dependencies
from .graph import arun_stream, build_graph

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


# ------------------------------------------------------------------ 任务管理
@dataclass
class Job:
    """一次工作流执行。"""

    id: str
    topic: str
    created_at: float = field(default_factory=time.time)
    status: str = "running"  # running / done / error
    error: str | None = None
    report: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    task: asyncio.Task | None = None

    def push(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        self.queue.put_nowait(event)


class JobStore:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = asyncio.Lock()

    async def create(self, topic: str) -> Job:
        async with self._lock:
            job = Job(id=uuid.uuid4().hex[:12], topic=topic)
            self._jobs[job.id] = job
            return job

    def get(self, job_id: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return job

    def list(self) -> list[dict[str, Any]]:
        return [
            {
                "id": j.id,
                "topic": j.topic,
                "status": j.status,
                "created_at": j.created_at,
                "events": len(j.events),
                "error": j.error,
            }
            for j in sorted(self._jobs.values(), key=lambda x: -x.created_at)
        ]


STORE = JobStore()


# ------------------------------------------------------------------ 请求模型
class RunRequest(BaseModel):
    topic: str
    max_sections: int | None = None
    max_revisions: int | None = None
    search_timeout: int | None = None


# ------------------------------------------------------------------ 执行
async def _execute(job: Job, settings: Settings) -> None:
    """跑一次工作流, 把事件推进 job 的队列。"""
    try:
        async for event in arun_stream(job.topic, settings):
            job.push(event)
            if event.get("type") == "final":
                job.report = event.get("report", "")
        job.status = "done"
    except Exception as exc:  # noqa: BLE001 - 任务失败也要通知前端
        logger.exception("工作流执行失败")
        job.status = "error"
        job.error = str(exc)
        job.push({"type": "error", "message": str(exc)})
    finally:
        job.queue.put_nowait(None)  # 结束哨兵


# ------------------------------------------------------------------ 应用
def create_app() -> FastAPI:
    app = FastAPI(title="Report Agent", docs_url="/api/docs")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/graph")
    async def graph() -> JSONResponse:
        """Mermaid 拓扑图。"""
        app_ = build_graph(Settings())
        try:
            mermaid = app_.get_graph().draw_mermaid()
        except Exception as exc:  # noqa: BLE001
            logger.warning("画图失败: %s", exc)
            mermaid = ""
        return JSONResponse({"mermaid": mermaid})

    @app.post("/api/run")
    async def start(req: RunRequest) -> JSONResponse:
        topic = (req.topic or "").strip()
        if not topic:
            raise HTTPException(status_code=400, detail="主题不能为空")

        overrides: dict[str, Any] = {}
        if req.max_sections is not None:
            overrides["max_sections"] = max(1, min(req.max_sections, 12))
        if req.max_revisions is not None:
            overrides["max_revisions"] = max(0, min(req.max_revisions, 5))
        if req.search_timeout is not None:
            overrides["search_timeout"] = max(5, min(req.search_timeout, 120))

        settings = build_dependencies(Settings(**overrides))
        job = await STORE.create(topic)
        job.task = asyncio.create_task(_execute(job, settings))
        return JSONResponse({"id": job.id, "topic": topic})

    @app.get("/api/stream/{job_id}")
    async def stream(job_id: str) -> StreamingResponse:
        job = STORE.get(job_id)

        async def gen() -> AsyncIterator[str]:
            # 已结束的任务: 把历史事件补发一遍
            if job.status != "running":
                for event in job.events:
                    yield _sse(event)
                yield _sse({"type": "end", "status": job.status, "error": job.error})
                return

            # 正在跑: 先补发已有的, 再接实时队列
            for event in list(job.events):
                yield _sse(event)

            while True:
                try:
                    event = await asyncio.wait_for(job.queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"  # 防中间代理断连
                    continue
                if event is None:
                    break
                yield _sse(event)

            yield _sse({"type": "end", "status": job.status, "error": job.error})

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/report/{job_id}")
    async def report(job_id: str) -> JSONResponse:
        job = STORE.get(job_id)
        return JSONResponse(
            {
                "id": job.id,
                "status": job.status,
                "error": job.error,
                "report": job.report,
            }
        )

    @app.get("/api/jobs")
    async def jobs() -> JSONResponse:
        return JSONResponse({"jobs": STORE.list()})

    return app


def _sse(payload: dict[str, Any]) -> str:
    """把一条事件序列化成 SSE 帧。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


app = create_app()
