"""Web 前端 (FastAPI + SSE) 的测试。

用 TestClient + 假 LLM 跑通整条链路:
    POST /api/run  ->  GET /api/stream/{id}  (SSE)  ->  GET /api/report/{id}
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from report_agent.config import Settings, build_dependencies
from report_agent.graph import build_graph
from report_agent.schemas import (
    AssembledReport,
    ResearchNotes,
    ResearchPlan,
    ReviewFeedback,
    SectionDraft,
    SectionPlan,
)
from report_agent.web import create_app


class _FakeSearch:
    def invoke(self, query: str) -> str:
        return "搜索结果：这是一条关于该主题的事实与数据。来源 https://example.com/a"


class _FakeResearchAgent:
    def invoke(self, *args, **kwargs):  # noqa: ARG002
        return {"messages": [AIMessage(content="调研完成")]}


class _FakeLLM:
    """极简假模型: 按**目标 schema** 返回构造好的 Pydantic 实例。

    真实场景里 ``with_structured_output`` 负责把 JSON 解析成 Pydantic 对象,
    这里直接跳过那层, 避免依赖提示词文本 (提示词一改就容易坏)。
    """

    def __init__(self) -> None:
        self.calls = 0
        self.errors: list[str] = []

    def with_structured_output(self, schema, **kwargs):  # noqa: ARG002
        return _BoundFake(self, schema)

    def bind_tools(self, *args, **kwargs):  # noqa: ARG002
        return self

    def invoke(self, prompt, *args, **kwargs):  # noqa: ARG002
        self.calls += 1
        return AIMessage(content=json.dumps({"body": "正文"}, ensure_ascii=False))


def _make(schema):
    """按 schema 造一个合法的实例。"""
    if schema is ResearchPlan:
        return ResearchPlan(
            title="测试报告",
            introduction="本报告回答测试主题的核心问题。",
            sections=[
                SectionPlan(
                    title="章节一", description="第一部分", keywords=["测试", "示例"]
                ),
                SectionPlan(
                    title="章节二", description="第二部分", keywords=["测试", "样例"]
                ),
            ],
            conclusion_points=["要点一", "要点二"],
        )
    if schema is ResearchNotes:
        return ResearchNotes(
            section_title="章节一",
            notes=["调研笔记, 含来源 https://example.com/a"],
        )
    if schema is SectionDraft:
        return SectionDraft(
            section_title="章节一",
            content="章节正文, 引用 https://example.com/a",
        )
    if schema is ReviewFeedback:
        return ReviewFeedback(section_title="章节一", issues=[])
    if schema is AssembledReport:
        return AssembledReport(
            value="# 完整报告\n\n## 引言\n介绍。\n\n## 章节一\n正文。\n\n"
            "来源 https://example.com/a"
        )
    raise NotImplementedError(schema)


class _BoundFake:
    """模拟 ``with_structured_output`` 的行为: 返回 Pydantic 实例。"""

    def __init__(self, llm: _FakeLLM, schema) -> None:
        self.llm = llm
        self.schema = schema

    def invoke(self, prompt, *args, **kwargs):  # noqa: ARG002
        self.llm.calls += 1
        try:
            return _make(self.schema)
        except Exception as exc:  # noqa: BLE001 - 记录后回退, 便于排查
            self.llm.errors.append(f"{self.schema.__name__}: {exc}")
            raise

    def bind_tools(self, *args, **kwargs):  # noqa: ARG002
        return self


@pytest.fixture()
def client(monkeypatch):
    """把真实依赖换成假的, 让测试不触网、不调模型。"""
    import report_agent.web as web_mod

    fake_llm = _FakeLLM()
    settings = Settings(chat_model_name="fake")
    settings.llm_factory = lambda _s, _p: fake_llm
    settings.search_retriever = _FakeSearch()
    settings.research_agent = _FakeResearchAgent()
    settings = build_dependencies(settings)

    # 替换 arun_stream, 让它跑假图
    from report_agent.graph import arun_stream as real_arun

    async def fake_arun(topic, s=None, **kw):  # noqa: ARG001
        app = build_graph(s or settings)
        final = {}
        async for mode, chunk in app.astream(
            {"input": topic, "current_revision": 0},
            config={"recursion_limit": 100},
            stream_mode=["updates", "values"],
        ):
            if mode == "values":
                final = chunk
                continue
            for _node, upd in (chunk or {}).items():
                if not isinstance(upd, dict):
                    continue
                for e in upd.get("progress") or []:
                    yield {"type": "event", **e}
        yield {"type": "final", "report": final.get("final_report", ""), "revision": 0}

    monkeypatch.setattr(web_mod, "arun_stream", fake_arun)

    # Settings() 传进 api/run, 也要替换成假的
    real_settings = web_mod.Settings

    class _PatchedSettings(real_settings):
        def __init__(self, **kw):
            kw.setdefault("chat_model_name", "fake")
            super().__init__(**kw)
            self.llm_factory = lambda _s, _p: fake_llm
            self.search_retriever = _FakeSearch()
            self.research_agent = _FakeResearchAgent()

    monkeypatch.setattr(web_mod, "Settings", _PatchedSettings)
    monkeypatch.setattr(web_mod, "build_dependencies", lambda s: build_dependencies(s))
    monkeypatch.setattr(web_mod, "build_graph", build_graph)

    with TestClient(create_app()) as c:
        yield c


def test_index_page_served(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Report Agent" in resp.text
    assert "EventSource" in resp.text


def test_graph_api(client):
    resp = client.get("/api/graph")
    assert resp.status_code == 200
    mermaid = resp.json()["mermaid"]
    assert "plan" in mermaid
    assert "assemble" in mermaid


def test_run_and_stream(client):
    resp = client.post("/api/run", json={"topic": "测试主题", "max_sections": 2})
    assert resp.status_code == 200
    job_id = resp.json()["id"]

    with client.stream("GET", f"/api/stream/{job_id}") as s:
        assert s.status_code == 200
        assert s.headers["content-type"].startswith("text/event-stream")
        body = "".join(s.iter_text())

    events = []
    for line in body.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))

    assert events, "SSE 应有事件"
    types = {e.get("type") for e in events}
    assert "event" in types
    assert "final" in types
    assert "end" in types

    stages = {e["stage"] for e in events if e.get("type") == "event"}
    assert {"plan", "research", "write", "review"} <= stages

    # 事件里应带时间戳, 前端用它排序
    for e in events:
        if e.get("type") == "event":
            assert "ts" in e
            assert "message" in e

    end = [e for e in events if e.get("type") == "end"][0]
    assert end["status"] in ("done", "error")


def test_run_requires_topic(client):
    resp = client.post("/api/run", json={"topic": "   "})
    assert resp.status_code == 400


def test_stream_unknown_job(client):
    resp = client.get("/api/stream/does-not-exist")
    assert resp.status_code == 404


def test_report_endpoint(client):
    resp = client.post("/api/run", json={"topic": "测试主题"})
    job_id = resp.json()["id"]
    with client.stream("GET", f"/api/stream/{job_id}") as s:
        "".join(s.iter_text())  # 跑完

    rep = client.get(f"/api/report/{job_id}")
    assert rep.status_code == 200
    data = rep.json()
    assert data["id"] == job_id
    assert data["status"] in ("done", "error")
    assert isinstance(data["report"], str)
