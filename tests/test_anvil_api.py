"""anvil.api 层的测试。

**全部离线** —— 不调用真实模型。

分两类:

1. **纯逻辑** (会话 CRUD、清单、事件模型) —— 直接断言
2. **事件流** —— 用假模型替换 LLM 工厂, 走完整的 astream_events 路径

第 2 类的价值在于验证**事件映射逻辑**: LangGraph 的事件名 →
API 的 ``EventType``。这部分容易写错且不容易肉眼发现。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from anvil.api import ApiService
from anvil.api.errors import ApiError, ErrorKind
from anvil.tools import ALL_TOOL_NAMES
from anvil.api.models import EventType, MessageRole, MessageType
from anvil.store import SessionStore


# ---------------------------------------------------------------- 夹具
@pytest.fixture()
def store(tmp_path):
    """临时会话库。"""
    s = SessionStore.open(tmp_path / "sessions.db")
    yield s
    s.close()


@pytest.fixture()
def svc(store, monkeypatch):
    """基于临时库的 ApiService。"""
    monkeypatch.setenv("ANVIL_HOME", str(store.db_path.parent))
    service = ApiService(store=store, cwd=str(store.db_path.parent))
    yield service
    service.runner.clear()


@pytest.fixture()
def ws(svc, tmp_path):
    """A workspace, because a session cannot exist without one."""
    root = tmp_path / "ws"
    root.mkdir(exist_ok=True)
    return svc.create_workspace(str(root)).workspace_id


# ---------------------------------------------------------------- 健康
def test_health_contains_required_fields(svc):
    h = svc.health()
    assert h["ok"] is True
    for key in ("anvil_home", "db_path", "model", "base_url", "cwd"):
        assert key in h


# ---------------------------------------------------------------- 会话 CRUD
def test_create_session(svc, ws):
    s = svc.create_session(workspace_id=ws, title="测试")
    assert s.thread_id
    assert s.title == "测试"
    assert s.agent_profile == "build"
    assert s.archived is False


def test_create_session_with_plan_mode(svc, ws):
    s = svc.create_session(workspace_id=ws, agent_profile="plan")
    assert s.agent_profile == "plan"


def test_create_session_rejects_bad_mode(svc, ws):
    with pytest.raises(ApiError) as exc:
        svc.create_session(workspace_id=ws, agent_profile="nonsense")
    assert exc.value.kind == ErrorKind.BAD_REQUEST


def test_list_sessions_sorted_desc(svc, ws):
    a = svc.create_session(workspace_id=ws, title="a", thread_id="20260101-aaaa")
    b = svc.create_session(workspace_id=ws, title="b", thread_id="20260102-bbbb")
    svc.rename_session(a.thread_id, "a2")  # 更新 → updated_at 变新
    listed = svc.list_sessions()
    ids = [s.thread_id for s in listed]
    assert b.thread_id in ids and a.thread_id in ids
    # 刚改过的排前面
    assert ids[0] == a.thread_id


def test_get_missing_session_raises_not_found(svc):
    with pytest.raises(ApiError) as exc:
        svc.get_session("nope")
    assert exc.value.kind == ErrorKind.NOT_FOUND


def test_rename_session(svc, ws):
    s = svc.create_session(workspace_id=ws, title="旧")
    updated = svc.rename_session(s.thread_id, "新")
    assert updated.title == "新"


def test_rename_missing_raises(svc):
    with pytest.raises(ApiError):
        svc.rename_session("nope", "x")


def test_delete_session_is_idempotent(svc, ws):
    s = svc.create_session(workspace_id=ws)
    svc.delete_session(s.thread_id)
    svc.delete_session(s.thread_id)  # 不抛
    assert svc.list_sessions() == []


# ---------------------------------------------------------------- 级联删除
def _seed_thread(store, thread_id: str) -> None:
    """往 checkpoint 表里塞一个线程 (不依赖模型, 不跑图)。"""
    import json

    store.checkpointer()  # 表是懒建的
    store.conn.execute(
        "INSERT INTO checkpoints "
        "(thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, "
        "type, checkpoint, metadata) "
        "VALUES (?, '', ?, NULL, 'json', ?, ?)",
        (
            thread_id,
            "chk-seed",
            json.dumps({"messages": ["hi"]}),
            json.dumps({"source": "seed", "step": 0}),
        ),
    )
    store.conn.commit()


def _thread_ids(store) -> list[str]:
    rows = store.conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
    return sorted(r[0] for r in rows)


def test_delete_session_cascades_to_btw(svc, ws):
    """删会话 → ``#btw`` 线程也删掉。

    不级联的话 ``#btw`` 会变成孤儿: 会话列表里看不到, ``/btw`` 接口
    又先校验主会话存在 —— 永远访问不到, 但磁盘一直占着。
    """
    s = svc.create_session(workspace_id=ws)
    _seed_thread(svc.store, s.thread_id)
    _seed_thread(svc.store, f"{s.thread_id}#btw")

    svc.delete_session(s.thread_id)

    assert _thread_ids(svc.store) == []


def test_delete_session_cascades_to_subagents(svc, ws):
    """删会话 → 它派过的子代理线程也删掉。"""
    s = svc.create_session(workspace_id=ws)
    sub_tid = f"{s.thread_id}#sub-20261104-abcd"
    _seed_thread(svc.store, s.thread_id)
    _seed_thread(svc.store, sub_tid)
    svc.store.record_subagent_run(
        run_id="20261104-abcd",
        agent="counter",
        parent_id=s.thread_id,
        thread_id=sub_tid,
        status="ok",
    )

    svc.delete_session(s.thread_id)

    assert _thread_ids(svc.store) == []
    assert svc.store.subagent_runs_for(s.thread_id) == []


def test_delete_session_does_not_touch_other_sessions(svc, ws):
    """删 A 会话不能碰到 B 会话的线程 —— 线程 ID 前缀相近也要分清。"""
    s1 = svc.create_session(workspace_id=ws)
    s2 = svc.create_session(workspace_id=ws)
    _seed_thread(svc.store, s1.thread_id)
    _seed_thread(svc.store, f"{s1.thread_id}#btw")
    _seed_thread(svc.store, s2.thread_id)
    _seed_thread(svc.store, f"{s2.thread_id}#btw")

    svc.delete_session(s1.thread_id)

    assert _thread_ids(svc.store) == sorted(
        [s2.thread_id, f"{s2.thread_id}#btw"]
    )


def test_delete_session_returns_cascade_stats(svc, ws):
    s = svc.create_session(workspace_id=ws)
    _seed_thread(svc.store, s.thread_id)
    _seed_thread(svc.store, f"{s.thread_id}#btw")

    stats = svc.delete_session(s.thread_id)

    assert stats["btw"] == 1
    assert stats["threads"] >= 1


def test_delete_evicts_agent_cache(svc, ws):
    import anyio

    s = svc.create_session(workspace_id=ws)

    async def preload():
        await svc.runner.get(s.thread_id, "build")

    anyio.run(preload)
    assert svc.runner._cache
    svc.delete_session(s.thread_id)
    assert not svc.runner._cache


def test_archive_hides_from_list(svc, ws):
    s = svc.create_session(workspace_id=ws)
    svc.set_archived(s.thread_id, True)
    assert s.thread_id not in [x.thread_id for x in svc.list_sessions()]
    assert s.thread_id in [
        x.thread_id for x in svc.list_sessions(include_archived=True)
    ]


def test_stats_counts(svc, ws):
    svc.create_session(workspace_id=ws)
    svc.create_session(workspace_id=ws)
    st = svc.stats()
    assert st.sessions == 2
    assert st.db_bytes > 0
    assert st.db_path.endswith(".db")


# ---------------------------------------------------------------- 清单
def test_tools_listed(svc):
    tools = svc.tools()
    names = [t.name for t in tools]
    # 与 ALL_TOOL_NAMES 一致 —— 加工具时这里不用改
    assert names == list(ALL_TOOL_NAMES)
    read = next(t for t in tools if t.name == "read")
    assert "path" in read.args
    assert read.args["path"]["required"] is True


def test_modes_differ_only_in_permission(svc):
    modes = {m.name: m for m in svc.modes()}
    assert set(modes) == {"build", "plan"}
    # plan 没有 bash
    assert "bash" not in modes["plan"].allowed_tools
    # plan 保留写能力 (写计划目录)
    assert "write" in modes["plan"].allowed_tools
    # plan 有可写目录, build 没有
    assert modes["plan"].writable_dirs
    assert modes["build"].writable_dirs == []


def test_commands_listed(svc):
    cmds = svc.commands()
    names = [c["name"] for c in cmds]
    assert "/init" in names


# ---------------------------------------------------------------- 事件模型
def test_event_to_dict_shape():
    from anvil.api.models import Event

    e = Event.start("t1", "build", 3)
    d = e.to_dict()
    assert d["type"] == "start"
    assert d["data"]["thread_id"] == "t1"
    assert d["data"]["mode"] == "build"


def test_tool_result_rejected_flag():
    from anvil.api.models import ToolResultOut

    r = ToolResultOut(
        call_id="c1",
        name="bash",
        content="Blocked by security policy: out of workspace",
        ok=False,
        rejected=True,
    )
    d = r.to_dict()
    assert d["rejected"] is True
    assert d["ok"] is False


def test_message_to_dict_omits_empty_tool():
    from anvil.api.models import MessageOut

    m = MessageOut(id="m1", role=MessageRole.USER, content="hi")
    d = m.to_dict()
    assert "tool" not in d
    assert "result" not in d
    assert d["type"] == "text"


# ---------------------------------------------------------------- 参数校验
def test_send_rejects_empty_content(svc, ws):
    s = svc.create_session(workspace_id=ws)

    async def run():
        async for _ in svc.send_message(s.thread_id, "   "):
            pass

    with pytest.raises(ApiError) as exc:
        anyio_run(run())
    assert exc.value.kind == ErrorKind.BAD_REQUEST


def test_send_rejects_missing_session(svc):
    async def run():
        async for _ in svc.send_message("nope", "hi"):
            pass

    with pytest.raises(ApiError) as exc:
        anyio_run(run())
    assert exc.value.kind == ErrorKind.NOT_FOUND


def test_send_rejects_bad_mode(svc, ws):
    s = svc.create_session(workspace_id=ws)

    async def run():
        async for _ in svc.send_message(s.thread_id, "hi", mode="nope"):
            pass

    with pytest.raises(ApiError) as exc:
        anyio_run(run())
    assert exc.value.kind == ErrorKind.BAD_REQUEST


def test_set_mode_returns_plan_dir(svc, ws):
    s = svc.create_session(workspace_id=ws)

    async def run():
        return await svc.set_mode(s.thread_id, "plan")

    out = anyio_run(run())
    assert out["mode"] == "plan"
    assert out["plan_dir"]
    assert "bash" not in out["allowed_tools"]


def test_set_mode_rejects_bad(svc, ws):
    s = svc.create_session(workspace_id=ws)

    async def run():
        return await svc.set_mode(s.thread_id, "nope")

    with pytest.raises(ApiError):
        anyio_run(run())


# ---------------------------------------------------------------- 历史
def test_history_empty_for_new_session(svc, ws):
    s = svc.create_session(workspace_id=ws)

    async def run():
        return await svc.history(s.thread_id)

    assert anyio_run(run()) == []


def test_history_missing_session_raises(svc):
    async def run():
        return await svc.history("nope")

    with pytest.raises(ApiError):
        anyio_run(run())


# ---------------------------------------------------------------- 异步辅助
def anyio_run(coro):
    """跑一个协程, 不依赖 pytest 插件。

    用 anyio 而不是 ``asyncio.run``: LangGraph 的异步 saver 内部
    依赖 anyio 的 task group, 在纯 asyncio 事件循环里可能表现异常。
    """
    import anyio

    async def _wrap():
        return await coro

    return anyio.run(_wrap)


# ---------------------------------------------------------------- 事件流 (端到端)
@pytest.mark.integration
def test_stream_end_to_end(svc, ws):
    """走真实模型, 验证事件序列完整。

    标记为 integration —— CI 没有本地代理时会跳过。
    """
    s = svc.create_session(workspace_id=ws, title="流测试")

    async def run():
        events = []
        async for ev in svc.send_message(s.thread_id, "只回复两个字: 收到"):
            events.append(ev)
        return events

    try:
        events = anyio_run(run())
    except Exception as exc:  # noqa: BLE001 - 无代理时跳过
        pytest.skip(f"模型不可用: {exc}")

    kinds = [str(e.type) for e in events]
    assert kinds[0] == EventType.START
    assert kinds[-1] == EventType.DONE
    assert EventType.ERROR not in kinds
    # 至少有一个完整消息和增量 token
    assert EventType.MESSAGE in kinds
    assert EventType.TOKEN in kinds

    done = events[-1]
    assert done.data["thread_id"] == s.thread_id
    assert done.data["usage"]["input_tokens"] > 0


@pytest.mark.integration
def test_stream_excludes_mode_reminder(svc, ws):
    """模式提示不应出现在历史里 —— 它是实现细节。"""
    s = svc.create_session(workspace_id=ws, title="模式提示")

    async def run():
        async for _ in svc.send_message(s.thread_id, "只回复 OK"):
            pass
        return await svc.history(s.thread_id)

    try:
        hist = anyio_run(run())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"模型不可用: {exc}")

    for m in hist:
        assert "system-reminder" not in m.content


@pytest.mark.integration
def test_second_turn_has_history(svc, ws):
    """第二轮能读到第一轮的历史 (checkpointer 生效)。"""
    s = svc.create_session(workspace_id=ws, title="多轮")

    async def run():
        async for _ in svc.send_message(s.thread_id, "记住数字 42, 只回复 OK"):
            pass
        async for _ in svc.send_message(s.thread_id, "我刚才说的数字是多少? 只回复数字"):
            pass
        return await svc.history(s.thread_id)

    try:
        hist = anyio_run(run())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"模型不可用: {exc}")

    user_msgs = [m for m in hist if m.role == MessageRole.USER]
    assert len(user_msgs) == 2
    assert "42" in user_msgs[0].content


# ---------------------------------------------------------------- 工具事件映射
@pytest.mark.integration
def test_tool_events_emitted(svc, ws):
    """工具调用必须产生 message(tool_call) + tool_start + tool_end。

    这是修过的 bug: 早先用 ``astream_events``, 被中间件拦截的调用
    **完全不发** ``on_tool_*`` 事件, 前端卡片永远停在「执行中」。
    改用 ``astream(updates+messages)`` 后才有完整事件。
    """
    s = svc.create_session(workspace_id=ws, title="工具事件")

    async def run():
        events = []
        async for ev in svc.send_message(s.thread_id, "用 read 读 anvil/__init__.py"):
            events.append(ev)
        return events

    try:
        events = anyio_run(run())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"模型不可用: {exc}")

    kinds = [str(e.type) for e in events]
    assert "tool_start" in kinds, "缺少 tool_start"
    assert "tool_end" in kinds, "缺少 tool_end"

    # 每个 tool_start 后面都要有同名 call_id 的 tool_end
    starts = [e.data["call_id"] for e in events if str(e.type) == "tool_start"]
    ends = [e.data["call_id"] for e in events if str(e.type) == "tool_end"]
    for cid in starts:
        assert cid in ends, f"call_id {cid} 没有对应的 tool_end"

    # 必须有一条 tool_call 类型的 message (前端据此建卡片)
    tool_call_msgs = [
        e for e in events
        if str(e.type) == "message" and e.data.get("type") == "tool_call"
    ]
    assert tool_call_msgs


@pytest.mark.integration
def test_rejected_tool_marked(svc, ws):
    """plan 模式下 bash 被拦截, tool_end 必须标 rejected=True。"""
    s = svc.create_session(workspace_id=ws, title="拦截", agent_profile="plan")

    async def run():
        events = []
        async for ev in svc.send_message(
            s.thread_id, "用 bash 执行 ls", mode="plan"
        ):
            events.append(ev)
        return events

    try:
        events = anyio_run(run())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"模型不可用: {exc}")

    ends = [e.data for e in events if str(e.type) == "tool_end" and e.data.get("name") == "bash"]
    if not ends:
        pytest.skip("模型没调用 bash")
    assert ends[0]["rejected"] is True
    assert ends[0]["ok"] is False
    assert ("not available in this agent" in ends[0]["content"]
                or "Blocked by security policy" in ends[0]["content"])


# ---------------------------------------------------------------- 模型清单
def test_models_falls_back_to_current(svc):
    """没配 settings.json 时, 至少返回当前模型 —— 下拉框不该是空的。"""
    items = svc.models()
    assert len(items) == 1
    assert items[0]["id"] == svc.settings.model_name


def test_models_reads_settings_file(store, monkeypatch, tmp_path):
    """``~/.anvil/settings.json`` 里的 models 段应被读出来。"""
    import json

    home = tmp_path / "home"
    home.mkdir()
    (home / "settings.json").write_text(
        json.dumps({"models": [{"id": "a", "label": "A"}, {"id": "b"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ANVIL_HOME", str(home))
    monkeypatch.delenv("ANVIL_CHAT_MODEL", raising=False)

    s = ApiService(store=store, cwd=str(tmp_path))
    try:
        items = s.models()
        assert [m["id"] for m in items] == ["a", "b"]
        assert items[0]["label"] == "A"
        assert items[1]["label"] == "b"
    finally:
        s.close()


def test_health_reports_settings_source(svc):
    """health 要说明配置从哪来 —— 排查「改了没生效」先看这里。"""
    h = svc.health()
    assert "settings" in h
    assert "path" in h["settings"]
    assert "exists" in h["settings"]
    assert isinstance(h["settings"]["models"], int)


# ---------------------------------------------------------------- 命令骨架
#
# 实测的 bug: ``/skill:pdf-tools can I use this?`` 完全没有反应。
#
# ``SkillCommand`` 一直在 ``result.data['prompt']`` 里拼好了「技能正文 +
# 用户问题」, 但 ``CommandResultOut`` 没有这个字段 —— ``catalog.run_command()``
# 把它丢掉了。前端 ``if (r.handled && r.prompt)`` 永远为假, 于是技能只是
# "显示了一下", 模型根本没看到。


def _skill_ctx(tmp_path):
    """造一个带 pdf-tools 技能的目录。"""
    from anvil.commands import CommandContext

    d = tmp_path / "proj"
    sk = d / ".anvil" / "skills" / "pdf-tools"
    sk.mkdir(parents=True)
    body = chr(10).join([
        '---',
        'name: pdf-tools',
        'description: PDF things.',
        '---',
        '',
        '# PDF tools',
        '',
        'Use extract.sh.',
        '',
    ])
    (sk / "SKILL.md").write_text(body, encoding="utf-8")
    return CommandContext(cwd=d), d


def test_command_out_has_prompt_field():
    """数据模型必须有 prompt —— 没有它整条链路就是断的。"""
    from anvil.api.models import CommandResultOut

    out = CommandResultOut(handled=True, prompt="hi")
    assert out.to_dict()["prompt"] == "hi"


def test_command_out_prompt_defaults_empty():
    from anvil.api.models import CommandResultOut

    assert CommandResultOut().prompt == ""


def test_skill_command_returns_prompt(tmp_path):
    """``/skill:<name> 问题`` 要把技能正文和问题拼成一条消息。"""
    import asyncio

    from anvil.api.catalog import run_command

    ctx, _ = _skill_ctx(tmp_path)
    r = asyncio.run(run_command("/skill:pdf-tools can I use this?", ctx))
    d = r.to_dict()

    assert d["handled"] is True
    assert d["prompt"], "prompt 被丢掉了 —— 模型收不到技能"
    # 技能正文在里面
    assert "Use extract.sh." in d["prompt"]
    # 用户的问题也在里面
    assert "can I use this?" in d["prompt"]
    # 包在 <skill> 标签里, 模型能分清哪段是技能
    assert d["prompt"].startswith('<skill name="pdf-tools">')


def test_skill_list_has_no_prompt(tmp_path):
    """``/skill`` 只是列表, 不该给模型发东西。"""
    import asyncio

    from anvil.api.catalog import run_command

    ctx, _ = _skill_ctx(tmp_path)
    d = asyncio.run(run_command("/skill", ctx)).to_dict()
    assert d["handled"] is True
    assert d["prompt"] == ""
    assert "pdf-tools" in d["output"]


def test_skill_without_extra_has_prompt(tmp_path):
    """不带附加要求也要给 prompt —— 否则模型不知道技能被加载了。"""
    import asyncio

    from anvil.api.catalog import run_command

    ctx, _ = _skill_ctx(tmp_path)
    d = asyncio.run(run_command("/skill:pdf-tools", ctx)).to_dict()
    assert d["prompt"]
    assert "Use extract.sh." in d["prompt"]


def test_unknown_command_has_no_prompt(tmp_path):
    """未知命令不能凭空产生 prompt —— 那会往对话里塞垃圾。"""
    import asyncio

    from anvil.api.catalog import run_command

    ctx, _ = _skill_ctx(tmp_path)
    d = asyncio.run(run_command("/nonsense", ctx)).to_dict()
    assert d["handled"] is False
    assert d["prompt"] == ""


# ---------------------------------------------------------------- 流式过滤
#
# 实测的 bug: ``stream_mode="messages"`` 不只发 token —— 它把流经图的**所有**
# 消息都推出来, 包括 ``ToolMessage``。不过滤的话工具结果全文会被当成
# ``token`` 发给前端, 拼进 "assistant 正文" 里被 Markdown 渲染。
#
# 更迷惑的是它**只在运行过程中出现**: 刷新后走历史重建路径 (``_convert``
# 按消息类型分开), 工具结果回到卡片里, 正文就干净了。同一个会话两种表现,
# 用户会以为是渲染问题。


def test_is_model_output_accepts_ai_chunks():
    from anvil.api.messages import _is_model_output
    from langchain_core.messages import AIMessage, AIMessageChunk

    assert _is_model_output(AIMessageChunk(content="x")) is True
    assert _is_model_output(AIMessage(content="x")) is True


def test_is_model_output_rejects_tool_message():
    """这是本 bug 的核心: ToolMessage 绝不能当 token 发下去。"""
    from anvil.api.messages import _is_model_output
    from langchain_core.messages import ToolMessage

    m = ToolMessage(content="     1	import os", tool_call_id="c1", name="read")
    assert _is_model_output(m) is False


def test_is_model_output_rejects_human_echo():
    from anvil.api.messages import _is_model_output
    from langchain_core.messages import HumanMessage

    assert _is_model_output(HumanMessage(content="hi")) is False


def test_is_model_output_rejects_unknown_objects():
    """防御: 任何不认识的东西都不该当正文发。"""
    from anvil.api.messages import _is_model_output

    class Weird:
        content = "boom"

    assert _is_model_output(Weird()) is False
    assert _is_model_output(None) is False
