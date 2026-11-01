"""历史消息时间戳的测试。

LangChain 的 HumanMessage/AIMessage 没有 ``created_at``, 直接读只会得到
0.0 —— 界面上所有消息时间都显示成 1970 或不显示。这里验证从 checkpoint
链还原时间的做法。
"""

from __future__ import annotations

import asyncio
import datetime

import pytest

from anvil.api.messages import MessageService
from anvil.api.runner import AgentRunner
from anvil.api.sessions import SessionService
from anvil.store import SessionStore


@pytest.fixture()
def svc(tmp_path):
    store = SessionStore.open(tmp_path / "ts.db")
    sessions = SessionService(store)
    runner = AgentRunner(store=store)
    service = MessageService(sessions, runner)
    yield service, sessions, store
    store.close()


def test_checkpoint_id_encodes_time():
    """前提验证: checkpoint id 是 UUIDv6, 前 48 位就是时间。

    这条不测我们的代码, 测的是我们**依赖的假设** —— 上游换了生成方式,
    这里先红, 而不是时间悄悄全变成 1970。
    """
    from langgraph.checkpoint.base.id import UUID as UUID6

    cid = "1f1d3a12-717b-6908-804f-c6db330dfb0f"
    u = UUID6(hex=cid)
    assert u.version == 6
    # 1582-10-15 → 1970 之间的 100ns 数
    secs = (u.time - 0x01B21DD213814000) / 1e7
    dt = datetime.datetime.fromtimestamp(secs)
    assert dt.year == 2026
    assert dt.month == 10


def test_no_history_gives_empty_stamps(svc):
    service, sessions, store = svc
    ws = store.create_workspace(str(store.db_path.parent))
    info = sessions.create_session(workspace_id=ws.workspace_id)
    stamps = asyncio.run(service._timestamps(info.thread_id, 0))
    assert stamps == {}


def test_timestamps_never_raise_on_bad_input(svc):
    """时间只是锦上添花, 取不到不该让历史接口 500。"""
    service, sessions, _ = svc
    stamps = asyncio.run(service._timestamps("does-not-exist", 10))
    assert isinstance(stamps, dict)


def test_convert_uses_stamps():
    """_convert 要把下标对上时间, 缺的保持 0.0。"""
    from langchain_core.messages import AIMessage, HumanMessage

    raw = [HumanMessage(content="a"), AIMessage(content="b")]
    svc = MessageService.__new__(MessageService)
    out = svc._convert(raw, {0: 1000.0, 1: 1001.0})
    assert [m.created_at for m in out] == [1000.0, 1001.0]


def test_convert_without_stamps_is_zero():
    from langchain_core.messages import HumanMessage

    svc = MessageService.__new__(MessageService)
    out = svc._convert([HumanMessage(content="a")], {})
    assert out[0].created_at == 0.0


def test_convert_skips_reminder_but_keeps_time_aligned():
    """跳过 system-reminder 不能把后面消息的时间错位。"""
    from langchain_core.messages import HumanMessage

    raw = [
        HumanMessage(content="first"),
        HumanMessage(content="<system-reminder>mode</system-reminder>"),
        HumanMessage(content="third"),
    ]
    svc = MessageService.__new__(MessageService)
    out = svc._convert(raw, {0: 100.0, 1: 200.0, 2: 300.0})
    assert [m.content for m in out] == ["first", "third"]
    assert [m.created_at for m in out] == [100.0, 300.0]
