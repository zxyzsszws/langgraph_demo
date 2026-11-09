"""Context inspection endpoint tests.

The "context" button in the web UI asks two different questions:

1. How big is the context? (always -- cheap, just numbers)
2. What exactly is in it? (only with ``?debug=1`` -- the system prompt alone
   is several KB)

The tests below pin that split down: the debug payload must not leak into the
default response, and the token estimates must stay consistent with the text
they describe.
"""

from __future__ import annotations

import pytest

from anvil.tools import ALL_TOOL_NAMES
from anvil.api.context import count_tokens
from anvil.store import SessionStore
from anvil.api import ApiService
from anvil.server.app import create_app
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path):
    store = SessionStore.open(tmp_path / "sessions.db")
    svc = ApiService(store=store, cwd=str(tmp_path))
    with TestClient(create_app(svc)) as c:
        yield c
    svc.close()


@pytest.fixture()
def tid(client, make_session):
    return make_session(client)


# ---------------------------------------------------------------- 接口
def test_context_returns_counts(client, tid):
    r = client.get(f"/api/sessions/{tid}/context")
    assert r.status_code == 200
    d = r.json()

    assert d["thread_id"] == tid
    for key in (
        "system_tokens",
        "tools_tokens",
        "messages_tokens",
        "total_tokens",
        "system_chars",
        "message_count",
    ):
        assert key in d, key
        assert isinstance(d[key], int), key


def test_context_total_is_sum(client, tid):
    d = client.get(f"/api/sessions/{tid}/context").json()
    assert d["total_tokens"] == (
        d["system_tokens"] + d["tools_tokens"] + d["messages_tokens"]
    )


def test_context_counts_are_positive(client, tid):
    """A fresh session still has a system prompt and tool schemas."""
    d = client.get(f"/api/sessions/{tid}/context").json()
    assert d["system_tokens"] > 0
    assert d["tools_tokens"] > 0
    assert d["system_chars"] > 0


def test_context_empty_session_has_no_messages(client, tid):
    d = client.get(f"/api/sessions/{tid}/context").json()
    assert d["message_count"] == 0
    assert d["messages_tokens"] == 0


def test_context_missing_session_404(client):
    r = client.get("/api/sessions/nope/context")
    assert r.status_code == 404


# ---------------------------------------------------------------- debug 开关
def test_context_hides_details_by_default(client, tid):
    """Default response must not ship the prompt -- that is the whole point."""
    d = client.get(f"/api/sessions/{tid}/context").json()
    assert d["system_prompt"] == ""
    assert d["system_sections"] == {}
    assert d["tools"] == []
    assert d["messages"] == []


def test_context_debug_returns_prompt(client, tid):
    d = client.get(f"/api/sessions/{tid}/context", params={"debug": "1"}).json()
    assert d["system_prompt"]
    assert d["system_prompt"].startswith("<preamble>")
    assert len(d["system_prompt"]) == d["system_chars"]


def test_context_debug_returns_sections(client, tid):
    d = client.get(f"/api/sessions/{tid}/context", params={"debug": "1"}).json()
    secs = d["system_sections"]
    assert "preamble" in secs and "tools" in secs
    # Section sizes must add up to something close to the prompt itself
    assert sum(secs.values()) <= d["system_chars"] * 1.2


def test_context_debug_returns_tool_order(client, tid):
    d = client.get(f"/api/sessions/{tid}/context", params={"debug": "1"}).json()
    assert d["tools"] == list(ALL_TOOL_NAMES)


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "TRUE"])
def test_context_debug_flag_accepts_common_spellings(client, tid, value):
    d = client.get(f"/api/sessions/{tid}/context", params={"debug": value}).json()
    assert d["system_prompt"]


@pytest.mark.parametrize("value", ["0", "false", "no", ""])
def test_context_debug_flag_off(client, tid, value):
    d = client.get(f"/api/sessions/{tid}/context", params={"debug": value}).json()
    assert d["system_prompt"] == ""


# ---------------------------------------------------------------- messages 参数
def test_context_messages_limit_is_clamped(client, tid):
    """A huge or bogus limit must not blow up the endpoint."""
    for raw in ("9999", "-5", "abc"):
        r = client.get(
            f"/api/sessions/{tid}/context",
            params={"debug": "1", "messages": raw},
        )
        assert r.status_code == 200, raw


# ---------------------------------------------------------------- 估算
def test_count_tokens_basic():
    assert count_tokens("") == 0
    assert count_tokens("hello world") > 0
    assert count_tokens("x" * 400) > count_tokens("x" * 40)


def test_count_tokens_scales_roughly_linearly():
    short = count_tokens("The quick brown fox. " * 10)
    long = count_tokens("The quick brown fox. " * 100)
    assert long > short * 5


def test_count_tokens_never_negative():
    for text in ("", " ", "\n\n", "中文测试", "🎉🎉"):
        assert count_tokens(text) >= 0


# ---------------------------------------------------------------- 真实消息
def test_context_includes_messages_in_debug(tmp_path):
    """With real messages in the checkpoint, debug shows the tail."""
    from langchain_core.messages import AIMessage, HumanMessage

    store = SessionStore.open(tmp_path / "s.db")
    svc = ApiService(store=store, cwd=str(tmp_path))
    with TestClient(create_app(svc)) as c:
        ws = c.post("/api/workspaces", json={"path": str(tmp_path)}).json()
        tid_ = c.post(
            "/api/sessions", json={"workspace_id": ws["workspace_id"]}
        ).json()["thread_id"]

        import asyncio

        async def seed():
            saver = await store.async_checkpointer()
            msgs = [HumanMessage(content="hi"), AIMessage(content="hello")]
            # Write a checkpoint shaped like LangGraph's own
            from langgraph.checkpoint.base import Checkpoint, CheckpointMetadata

            cfg = {"configurable": {"thread_id": tid_, "checkpoint_ns": ""}}
            ckpt = Checkpoint(
                v=1,
                id="test-checkpoint",
                ts="2024-01-01T00:00:00+00:00",
                channel_values={"messages": msgs},
                channel_versions={},
                versions_seen={},
            )
            await saver.aput(
                cfg, ckpt, CheckpointMetadata(source="input", step=0), {}
            )

        asyncio.run(seed())

        d = c.get(
            f"/api/sessions/{tid_}/context", params={"debug": "1", "messages": 10}
        ).json()
        assert d["message_count"] == 2
        assert [m["role"] for m in d["messages"]] == ["user", "assistant"]
        assert d["messages"][0]["content"] == "hi"
        assert d["messages_tokens"] > 0

    svc.close()


def test_context_flags_mode_reminders(tmp_path):
    """Mode reminders arrive as user messages but are not user input.

    Without this flag a debug view looks like the user typed the same
    instruction twice.
    """
    from langchain_core.messages import HumanMessage

    store = SessionStore.open(tmp_path / "s.db")
    svc = ApiService(store=store, cwd=str(tmp_path))
    with TestClient(create_app(svc)) as c:
        ws = c.post("/api/workspaces", json={"path": str(tmp_path)}).json()
        tid_ = c.post(
            "/api/sessions", json={"workspace_id": ws["workspace_id"]}
        ).json()["thread_id"]

        import asyncio

        async def seed():
            from langgraph.checkpoint.base import Checkpoint, CheckpointMetadata

            saver = await store.async_checkpointer()
            msgs = [
                HumanMessage(content="real question"),
                HumanMessage(
                    content="<system-reminder>\nYou are NO LONGER in Plan mode.\n</system-reminder>"
                ),
            ]
            cfg = {"configurable": {"thread_id": tid_, "checkpoint_ns": ""}}
            ckpt = Checkpoint(
                v=1,
                id="ck2",
                ts="2024-01-01T00:00:00+00:00",
                channel_values={"messages": msgs},
                channel_versions={},
                versions_seen={},
            )
            await saver.aput(cfg, ckpt, CheckpointMetadata(source="input", step=0), {})

        asyncio.run(seed())

        d = c.get(
            f"/api/sessions/{tid_}/context", params={"debug": "1", "messages": 10}
        ).json()
        roles = [m["role"] for m in d["messages"]]
        assert roles == ["user", "reminder"]
        assert d["messages"][1].get("system_reminder") is True

    svc.close()

# ---------------------------------------------------------------- 会话编辑
def test_rename_session(client, tid):
    r = client.patch(f"/api/sessions/{tid}", json={"title": "新名字"})
    assert r.status_code == 200
    assert r.json()["title"] == "新名字"
    assert client.get(f"/api/sessions/{tid}").json()["title"] == "新名字"


def test_rename_does_not_clobber_model(client, tid):
    """PATCH 是部分更新 —— 只给 title 不能把 model 抹掉。"""
    before = client.get(f"/api/sessions/{tid}").json()["model"]
    r = client.patch(f"/api/sessions/{tid}", json={"title": "x"})
    assert r.json()["model"] == before


def test_patch_without_fields_is_noop(client, tid):
    before = client.get(f"/api/sessions/{tid}").json()
    r = client.patch(f"/api/sessions/{tid}", json={})
    assert r.status_code == 200
    assert r.json()["title"] == before["title"]
    assert r.json()["model"] == before["model"]


def test_rename_missing_session_404(client):
    assert client.patch("/api/sessions/nope", json={"title": "x"}).status_code == 404


def test_delete_session(client, tid):
    assert client.delete(f"/api/sessions/{tid}").status_code == 204
    assert client.get(f"/api/sessions/{tid}").status_code == 404


def test_delete_session_removes_from_list(client, tid):
    client.delete(f"/api/sessions/{tid}")
    ids = [s["thread_id"] for s in client.get("/api/sessions").json()["sessions"]]
    assert tid not in ids


def test_delete_is_idempotent(client, tid):
    """重复删除不该炸 —— UI 上可能点两下。"""
    client.delete(f"/api/sessions/{tid}")
    assert client.delete(f"/api/sessions/{tid}").status_code in (204, 404)


# ---------------------------------------------------------------- 模型切换
def test_set_model_roundtrip(client, tid):
    model = client.get("/api/models").json()["models"][0]["id"]
    r = client.patch(f"/api/sessions/{tid}", json={"model": model})
    assert r.status_code == 200
    assert r.json()["model"] == model


def test_set_model_keeps_title(client, tid):
    client.patch(f"/api/sessions/{tid}", json={"title": "标题"})
    model = client.get("/api/models").json()["models"][0]["id"]
    r = client.patch(f"/api/sessions/{tid}", json={"model": model})
    assert r.json()["title"] == "标题"


def test_set_unknown_model_400(client, tid):
    r = client.patch(f"/api/sessions/{tid}", json={"model": "no-such-model"})
    assert r.status_code == 400
    assert r.json()["error"]["kind"] == "bad_request"


def test_set_empty_model_400(client, tid):
    r = client.patch(f"/api/sessions/{tid}", json={"model": "  "})
    assert r.status_code == 400


def test_models_endpoint_lists_default(client):
    """没配 models 段时至少要有当前这一个 —— 下拉框不能是空的。"""
    models = client.get("/api/models").json()["models"]
    assert len(models) >= 1
    assert all("id" in m for m in models)


# ---------------------------------------------------------------- 模型隔离
def test_runner_uses_per_session_model(tmp_path):
    """换模型必须真的换到 agent 的 settings 上, 且不污染全局。"""
    from anvil.config import Settings

    store = SessionStore.open(tmp_path / "s.db")
    settings = Settings()
    svc = ApiService(store=store, cwd=str(tmp_path), settings=settings)
    try:
        ws = svc.create_workspace(path=str(tmp_path))
        tid_ = svc.create_session(workspace_id=ws.workspace_id).thread_id

        import asyncio

        async def go():
            a1, _ = await svc.runner.get(tid_, "build")
            a2, _ = await svc.runner.get(tid_, "build", "another-model")
            a3, _ = await svc.runner.get(tid_, "build")
            return a1, a2, a3

        a1, a2, a3 = asyncio.run(go())
        assert a1.settings.model_name == settings.chat_model_name
        assert a2.settings.model_name == "another-model"
        # 不同模型不能共用实例, 否则还在用旧模型
        assert a1 is not a2
        # 同参数要复用, 否则每轮重建
        assert a1 is a3
        # 全局配置不能被改
        assert settings.chat_model_name == a1.settings.model_name
    finally:
        svc.close()


def test_settings_for_returns_shared_when_default(tmp_path):
    """同模型时返回原对象 —— 不必要地复制会让 LLM 缓存失效。"""
    from anvil.config import Settings

    store = SessionStore.open(tmp_path / "s.db")
    settings = Settings()
    svc = ApiService(store=store, cwd=str(tmp_path), settings=settings)
    try:
        assert svc.runner.settings_for(None) is settings
        assert svc.runner.settings_for(settings.chat_model_name) is settings
        other = svc.runner.settings_for("other")
        assert other is not settings
        assert other.chat_model_name == "other"
        assert settings.chat_model_name != "other"
    finally:
        svc.close()

