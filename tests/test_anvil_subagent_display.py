"""子代理的**独立展示** —— API 层。

三件事:

1. ``GET /api/sessions/{id}/subagents`` —— 列出这个会话派过的子代理
   (名字 / 状态 / 最终回答)。
2. ``GET /api/sessions/{id}/subagents/{run_id}/messages`` —— 读某个子代理
   的**完整对话**。
3. 删除会话 → 子代理的对话一起没了 (级联)。

为什么要有第 2 个接口
====================

父会话里只有子代理的**最终报告** (一段文本)。子代理的中间过程 —— 它
调了什么工具、改了什么主意 —— 在**独立线程**里, 父会话看不到。

用户想核对「这个结论怎么来的」时, 主对话里查不到, 所以得有个地方能看。

为什么不用 ``GET /api/sessions/{id}/messages`` 直接返回
========================================================

因为主会话消息的形状是「父 agent 说的话」。子代理的对话混进去会让
「谁在说话」变得无法辨认, 而且子代理的中间过程可能很长。

**分开**更清楚: 主对话是主线, 子代理面板是支线。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from anvil.api import ApiService
from anvil.server.app import create_app
from anvil.store import SessionStore


# ---------------------------------------------------------------- 夹具
@pytest.fixture()
def svc(tmp_path):
    store = SessionStore.open(tmp_path / "sessions.db")
    service = ApiService(store=store, cwd=str(tmp_path))
    yield service
    service.close()


@pytest.fixture()
def client(svc):
    app = create_app(svc)
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def session(client, tmp_path):
    root = tmp_path / "ws"
    root.mkdir(exist_ok=True)
    ws = client.post(
        "/api/workspaces",
        json={"path": str(root), "name": "ws"},
    ).json()
    r = client.post(
        "/api/sessions",
        json={
            "title": "t",
            "agent_profile": "build",
            "workspace_id": ws["workspace_id"],
        },
    )
    assert r.status_code == 201
    return r.json()


# ---------------------------------------------------------------- 辅助
def _seed_messages(store, thread_id: str, messages: list[dict]) -> None:
    """往 checkpoint 里塞一组消息。

    走 checkpointer 的 ``put`` —— 格式是 LangGraph 内部结构, 手写容易
    跟真实运行对不上 (那就测不到真问题了)。
    """
    from langchain_core.messages import AIMessage, HumanMessage

    saver = store.checkpointer()
    objs = []
    for m in messages:
        if m["role"] == "user":
            objs.append(HumanMessage(m["content"]))
        elif m["role"] == "assistant":
            objs.append(AIMessage(m["content"]))
        else:
            objs.append(AIMessage(m["content"]))
    cfg = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    saver.put(
        cfg,
        {
            "id": "chk-1",
            "ts": "2026-01-01T00:00:00.000000+00:00",
            "channel_values": {"messages": objs},
            "channel_versions": {"messages": "1"},
            "versions_seen": {"messages": "1"},
        },
        {},
        {"messages": "1"},
    )


def _register_run(store, parent_id: str, run_id: str, agent: str = "counter") -> str:
    """登记一次子代理运行, 返回它的线程 ID。"""
    thread_id = f"{parent_id}#sub-{run_id}"
    store.record_subagent_run(
        run_id=run_id,
        agent=agent,
        parent_id=parent_id,
        thread_id=thread_id,
        status="ok",
    )
    return thread_id


# ---------------------------------------------------------------- 列表
def test_list_subagents_empty(client, session):
    """没派过子代理 → 空列表, 不是 404。"""
    r = client.get(f"/api/sessions/{session['thread_id']}/subagents")
    assert r.status_code == 200
    assert r.json()["subagents"] == []


def test_list_subagents_returns_runs(client, session, svc):
    tid = session["thread_id"]
    sub_tid = _register_run(svc.store, tid, "20261104-abcd")
    _seed_messages(
        svc.store,
        sub_tid,
        [{"role": "user", "content": "add them up"},
         {"role": "assistant", "content": "The total is 50."}],
    )

    r = client.get(f"/api/sessions/{tid}/subagents")
    assert r.status_code == 200
    runs = r.json()["subagents"]
    assert len(runs) == 1
    assert runs[0]["run_id"] == "20261104-abcd"
    assert runs[0]["agent"] == "counter"
    assert runs[0]["status"] == "ok"
    # 最终回答 = 子代理最后一条模型输出
    assert "50" in runs[0]["summary"]


def test_list_subagents_requires_existing_session(client):
    r = client.get("/api/sessions/nope/subagents")
    assert r.status_code == 404


# ---------------------------------------------------------------- 完整对话
def test_subagent_messages_returns_dialogue(client, session, svc):
    tid = session["thread_id"]
    sub_tid = _register_run(svc.store, tid, "20261104-abcd")
    _seed_messages(
        svc.store,
        sub_tid,
        [{"role": "user", "content": "add them up"},
         {"role": "assistant", "content": "The total is 50."}],
    )

    r = client.get(f"/api/sessions/{tid}/subagents/20261104-abcd/messages")
    assert r.status_code == 200
    msgs = r.json()["messages"]
    assert len(msgs) == 2
    assert msgs[0]["role"] == "user"
    assert "add them up" in msgs[0]["content"]
    assert "50" in msgs[1]["content"]


def test_subagent_messages_unknown_run_returns_empty(client, session):
    """找不到的 run → 空列表, 不是 404。

    理由: 「这个子代理没留下对话」是**正常情况** (CLI 同步路径不落盘),
    不该当成错误。
    """
    tid = session["thread_id"]
    r = client.get(f"/api/sessions/{tid}/subagents/nope/messages")
    assert r.status_code == 200
    assert r.json()["messages"] == []


def test_subagent_dialogue_is_separate_from_main(client, session, svc):
    """子代理的对话**不进**主会话。

    这是「单独展示」的前提 —— 混进主会话就分不清谁在说话, 而且会
    撑爆主对话的阅读体验。
    """
    tid = session["thread_id"]
    sub_tid = _register_run(svc.store, tid, "20261104-abcd")
    _seed_messages(
        svc.store,
        sub_tid,
        [{"role": "user", "content": "sub-only-question"},
         {"role": "assistant", "content": "sub-only-answer"}],
    )
    _seed_messages(
        svc.store,
        tid,
        [{"role": "user", "content": "main-question"},
         {"role": "assistant", "content": "main-answer"}],
    )

    main = client.get(f"/api/sessions/{tid}/messages").json()["messages"]
    text = json.dumps(main, ensure_ascii=False)
    assert "sub-only-question" not in text
    assert "main-question" in text


def test_subagent_messages_read_the_subagent_thread(client, session, svc):
    """子代理接口读的是**子代理线程**, 不是主会话线程。

    上一条只断言了「主会话里没有子代理的内容」—— 那还不够:
    万一接口读错了线程 (读了主会话), 主会话里同样没有子代理的内容,
    断言照样绿。所以这里要**正向**断言接口返回的是子代理的内容。
    """
    tid = session["thread_id"]
    sub_tid = _register_run(svc.store, tid, "20261104-abcd")
    _seed_messages(
        svc.store,
        sub_tid,
        [{"role": "user", "content": "sub-only-question"},
         {"role": "assistant", "content": "sub-only-answer"}],
    )
    _seed_messages(
        svc.store,
        tid,
        [{"role": "user", "content": "main-question"},
         {"role": "assistant", "content": "main-answer"}],
    )

    msgs = client.get(
        f"/api/sessions/{tid}/subagents/20261104-abcd/messages"
    ).json()["messages"]
    text = json.dumps(msgs, ensure_ascii=False)
    assert "sub-only-question" in text
    assert "sub-only-answer" in text
    # 读错了线程的话这里会看到主会话的内容
    assert "main-question" not in text
    assert "main-answer" not in text


# ---------------------------------------------------------------- 级联
def test_delete_session_removes_subagent_dialogue(client, session, svc):
    """删会话 → 子代理的对话也没了。

    不级联 = 假删除: 索引没了, 数据还在磁盘上, 而且没有任何入口能访问。
    """
    tid = session["thread_id"]
    sub_tid = _register_run(svc.store, tid, "20261104-abcd")
    _seed_messages(
        svc.store,
        sub_tid,
        [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}],
    )

    assert client.delete(f"/api/sessions/{tid}").status_code == 204

    rows = svc.store.conn.execute(
        "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", (sub_tid,)
    ).fetchone()[0]
    assert rows == 0
    assert svc.store.subagent_runs_for(tid) == []


def test_delete_workspace_removes_subagent_dialogue(client, session, svc):
    """删工作区 → 会话没了 → 子代理对话也没了。"""
    tid = session["thread_id"]
    sub_tid = _register_run(svc.store, tid, "20261104-abcd")
    _seed_messages(
        svc.store,
        sub_tid,
        [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}],
    )
    ws_id = session["workspace_id"]

    assert client.delete(f"/api/workspaces/{ws_id}").status_code == 204

    rows = svc.store.conn.execute(
        "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", (sub_tid,)
    ).fetchone()[0]
    assert rows == 0
