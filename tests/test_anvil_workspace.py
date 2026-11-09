"""Workspace 与会话上下文区间测试。

两件事分开测：

1. **workspace** —— 命名目录实体 + 会话绑定。核心断言不是"字段存下来了"，
   而是"工具真的读到了那个目录"，否则这功能等于装饰。
2. **context 区间** —— 为将来的 ``/compact`` 预留的元数据。目前只存不用，
   所以测的是**存得对、夹取安全、不影响实际行为**。

第 2 点特别容易写错：区间是 checkpointer 原生数组下标，不是 UI 序号。
UI 会过滤掉 ``<system-reminder>`` 那一行，序号会平移 —— 用 UI 序号当边界，
存下来的值会指向错误的消息。
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from anvil.api import ApiService
from anvil.api.errors import ApiError
from anvil.store import SessionStore


# ---------------------------------------------------------------- 辅助
def _seed_thread(store: SessionStore, thread_id: str) -> None:
    """往 checkpoint 表里塞一个线程。

    直接写表比走图快得多, 而且不依赖模型。列名跟着 LangGraph 的
    ``SqliteSaver`` 走 —— 它改列名时这个测试会直接报错, 而不是静默
    插失败。
    """
    # checkpointer 的表是**懒建**的 —— 没跑过图就没有 checkpoints 表。
    store.checkpointer()
    conn = store.conn
    conn.execute(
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
    conn.commit()


def _thread_ids(store: SessionStore) -> list[str]:
    """库里现存的所有 checkpoint 线程。"""
    rows = store.conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
    return sorted(r[0] for r in rows)


# ---------------------------------------------------------------- 夹具
@pytest.fixture()
def dirs(tmp_path):
    """两个彼此独立的项目目录，各自放一个标志文件。"""
    a = tmp_path / "proj_a"
    b = tmp_path / "proj_b"
    a.mkdir()
    b.mkdir()
    (a / "only_in_a.txt").write_text("A", encoding="utf-8")
    (b / "only_in_b.txt").write_text("B", encoding="utf-8")
    return a, b


@pytest.fixture()
def svc(tmp_path):
    store = SessionStore.open(tmp_path / "sessions.db")
    service = ApiService(store=store, cwd=str(tmp_path))
    yield service
    service.close()


@pytest.fixture()
def client(tmp_path):
    """HTTP 版本的客户端 —— 路由层行为 (如 /browse 不被 /{id} 吃掉) 只能这么测。"""
    from fastapi.testclient import TestClient
    from anvil.server.app import create_app

    store = SessionStore.open(tmp_path / "api.db")
    service = ApiService(store=store, cwd=str(tmp_path))
    with TestClient(create_app(service)) as c:
        yield c
    service.close()


@pytest.fixture()
def sess(svc, tmp_path):
    """Create a session inside its own workspace.

    A session must belong to a workspace -- the binding decides the tool root,
    so a bare session would have nowhere to read or write.
    """
    root = tmp_path / "sess_root"
    root.mkdir(exist_ok=True)
    w = svc.create_workspace(str(root))
    return svc.create_session(workspace_id=w.workspace_id)


# ---------------------------------------------------------------- workspace 存储
def test_create_workspace(svc, dirs):
    a, _ = dirs
    w = svc.create_workspace(str(a), name="项目A")
    assert w.workspace_id.startswith("ws-")
    assert w.name == "项目A"
    assert w.path == str(a.resolve())


def test_workspace_name_defaults_to_dirname(svc, dirs):
    a, _ = dirs
    assert svc.create_workspace(str(a)).name == "proj_a"


def test_empty_name_falls_back_to_dirname(svc, dirs):
    """名字留空不该产生一个没有标签的工作区。"""
    a, _ = dirs
    assert svc.create_workspace(str(a), name="   ").name == "proj_a"


def test_create_workspace_rejects_missing_path(svc, tmp_path):
    from anvil.api.errors import ApiError

    with pytest.raises(ApiError):
        svc.create_workspace(str(tmp_path / "nope"))


def test_create_workspace_rejects_file(svc, tmp_path):
    """路径存在但是个文件 —— 当工作区用会立刻炸在工具层，提前拒绝。"""
    from anvil.api.errors import ApiError

    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(ApiError):
        svc.create_workspace(str(f))


def test_create_workspace_rejects_empty(svc):
    from anvil.api.errors import ApiError

    with pytest.raises(ApiError):
        svc.create_workspace("   ")


def test_workspace_path_is_resolved(svc, dirs):
    """存绝对规范路径 —— 相对路径在换个进程 cwd 后就指错了。"""
    a, _ = dirs
    w = svc.create_workspace(str(a / ".." / "proj_a"))
    assert w.path == str(a.resolve())


def test_list_workspaces_empty(svc):
    assert svc.list_workspaces() == []


def test_list_workspaces(svc, dirs):
    a, b = dirs
    svc.create_workspace(str(a), name="A")
    svc.create_workspace(str(b), name="B")
    names = {w.name for w in svc.list_workspaces()}
    assert names == {"A", "B"}


def test_rename_workspace(svc, dirs):
    a, _ = dirs
    w = svc.create_workspace(str(a), name="旧名")
    out = svc.rename_workspace(w.workspace_id, "新名")
    assert out.name == "新名"
    assert out.path == w.path  # 改名不动路径


def test_rename_missing_workspace_404(svc):
    from anvil.api.errors import ApiError

    with pytest.raises(ApiError):
        svc.rename_workspace("ws-nope", "x")


# ---------------------------------------------------------------- 绑定
def test_session_bound_at_creation(svc, dirs):
    a, _ = dirs
    w = svc.create_workspace(str(a))
    s = svc.create_session(workspace_id=w.workspace_id)
    assert s.workspace_id == w.workspace_id


def test_create_session_with_unknown_workspace_400(svc):
    """绑到不存在的 workspace 会造出一个指向空目录的会话。"""
    from anvil.api.errors import ApiError

    with pytest.raises(ApiError):
        svc.create_session(workspace_id="ws-nope")


def test_session_requires_workspace(svc):
    """会话不能脱离 workspace 创建。"""
    from anvil.api.errors import ApiError

    with pytest.raises(ApiError):
        svc.create_session()


def test_workspace_cannot_be_changed(svc, dirs, sess):
    """绑定不可变更 —— 换根目录会让历史里的相对路径指向别的文件。"""
    a, _ = dirs
    w = svc.create_workspace(str(a))
    # 服务层已经没有 bind/set_workspace 这类入口
    assert not hasattr(svc, "bind_workspace")
    assert not hasattr(svc.workspaces, "bind_session")
    # 会话保持创建时的绑定
    assert svc.get_session(sess.thread_id).workspace_id == sess.workspace_id


def test_workspace_session_count(svc, dirs):
    a, _ = dirs
    w = svc.create_workspace(str(a))
    svc.create_session(workspace_id=w.workspace_id)
    svc.create_session(workspace_id=w.workspace_id)
    s = sess
    assert svc.workspaces.get(w.workspace_id).session_count == 2


def test_sessions_in_workspace(svc, dirs):
    a, b = dirs
    wa = svc.create_workspace(str(a))
    wb = svc.create_workspace(str(b))
    sa = svc.create_session(workspace_id=wa.workspace_id)
    svc.create_session(workspace_id=wb.workspace_id)
    ids = [s.thread_id for s in svc.store.sessions_in_workspace(wa.workspace_id)]
    assert ids == [sa.thread_id]


# ---------------------------------------------------------------- 删除语义
def test_delete_workspace_cascades_to_sessions(svc, dirs):
    """删工作区**连带删掉**它下面的会话。

    为什么不留: 确认框已经写明「N 个会话会一并删除」, 用户点了确认。
    留着它们会变成悬空会话 —— 工作区没了, 但会话还在列表里, 用户不知道
    它们已经「改了家」(cwd 退回进程目录)。
    """
    a, _ = dirs
    w = svc.create_workspace(str(a))
    s = svc.create_session(workspace_id=w.workspace_id)

    svc.delete_workspace(w.workspace_id)

    with pytest.raises(ApiError):
        svc.get_session(s.thread_id)
    assert [x.thread_id for x in svc.list_sessions(include_archived=True)] == []


def test_delete_workspace_only_touches_its_own_sessions(svc, dirs):
    """删 A 工作区不能碰到 B 工作区的会话。"""
    a, b = dirs
    wa = svc.create_workspace(str(a))
    wb = svc.create_workspace(str(b))
    sa = svc.create_session(workspace_id=wa.workspace_id)
    sb = svc.create_session(workspace_id=wb.workspace_id)

    svc.delete_workspace(wa.workspace_id)

    with pytest.raises(ApiError):
        svc.get_session(sa.thread_id)
    assert svc.get_session(sb.thread_id) is not None


def test_delete_workspace_is_idempotent(svc, dirs):
    a, _ = dirs
    w = svc.create_workspace(str(a))
    svc.delete_workspace(w.workspace_id)
    svc.delete_workspace(w.workspace_id)  # 不抛
    assert svc.list_workspaces() == []


def test_delete_workspace_cascades_to_btw_and_subagents(svc, dirs):
    """删工作区 → 会话没了 → 会话的 btw / subagent 线程也没了。"""
    a, _ = dirs
    w = svc.create_workspace(str(a))
    s = svc.create_session(workspace_id=w.workspace_id)

    _seed_thread(svc.store, f"{s.thread_id}#btw")
    _seed_thread(svc.store, f"{s.thread_id}#sub-20261104-abcd")
    svc.store.record_subagent_run(
        run_id="20261104-abcd",
        agent="counter",
        parent_id=s.thread_id,
        thread_id=f"{s.thread_id}#sub-20261104-abcd",
        status="ok",
    )

    svc.delete_workspace(w.workspace_id)

    assert _thread_ids(svc.store) == []
    assert svc.store.subagent_runs_for(s.thread_id) == []


# ---------------------------------------------------------------- 工具真的换了目录
def test_workspace_changes_tool_root(svc, sess, dirs):
    """核心断言：绑了 workspace 的会话，工具看到的就是那个目录。"""
    from anvil.tools.read import read as read_tool

    a, b = dirs
    wa = svc.create_workspace(str(a))
    wb = svc.create_workspace(str(b))
    sa = svc.create_session(workspace_id=wa.workspace_id)
    sb = svc.create_session(workspace_id=wb.workspace_id)

    import asyncio

    async def go():
        agent_a, _ = await svc.runner.get(
            sa.thread_id, "build", None, sa.workspace_id
        )
        agent_b, _ = await svc.runner.get(
            sb.thread_id, "build", None, sb.workspace_id
        )
        with agent_a.tool_scope():
            seen_a = read_tool.invoke({"path": "."})
        with agent_b.tool_scope():
            seen_b = read_tool.invoke({"path": "."})
        return agent_a, agent_b, seen_a, seen_b

    agent_a, agent_b, seen_a, seen_b = asyncio.run(go())

    assert agent_a.cwd == str(a.resolve())
    assert agent_b.cwd == str(b.resolve())
    assert "only_in_a.txt" in seen_a and "only_in_b.txt" not in seen_a
    assert "only_in_b.txt" in seen_b and "only_in_a.txt" not in seen_b


def test_workspace_enters_agent_cache_key(svc, sess, dirs):
    """换 workspace 必须重建 agent，否则工具还指着旧目录。"""
    a, b = dirs
    wa = svc.create_workspace(str(a))
    wb = svc.create_workspace(str(b))
    s = svc.create_session(workspace_id=wa.workspace_id)

    import asyncio

    async def go():
        x, _ = await svc.runner.get(s.thread_id, "build", None, wa.workspace_id)
        y, _ = await svc.runner.get(s.thread_id, "build", None, wb.workspace_id)
        z, _ = await svc.runner.get(s.thread_id, "build", None, wa.workspace_id)
        return x, y, z

    x, y, z = asyncio.run(go())
    assert x is not y
    assert x is z  # 同参数复用


def test_deleted_workspace_falls_back_to_default_cwd(svc, sess, dirs):
    """工作区被删后, 会话不该直接失效。

    绑定不可变更, 但工作区可以被删除。此时 cwd_for 退回进程目录, 会话
    仍然可用 —— 一个悬空的元信息引用不该让整个会话打不开。
    """
    a, _ = dirs
    w = svc.create_workspace(str(a))
    assert svc.runner.cwd_for(w.workspace_id) == str(a.resolve())
    svc.delete_workspace(w.workspace_id)
    assert svc.runner.cwd_for(w.workspace_id) == svc.runner.cwd


# ---------------------------------------------------------------- prompt 跟随
def test_prompt_cwd_follows_workspace(svc, sess, dirs):
    """<cwd> 段必须跟着 workspace 走，否则模型会去错目录找文件。"""
    a, _ = dirs
    w = svc.create_workspace(str(a))
    s = svc.create_session(workspace_id=w.workspace_id)

    import asyncio

    async def go():
        agent, _ = await svc.runner.get(s.thread_id, "build", None, w.workspace_id)
        return agent

    agent = asyncio.run(go())
    # prompt 里的路径统一成正斜杠 —— 反斜杠在这里会被当成空白转义
    expected = str(a.resolve()).replace("\\", "/")
    assert expected in agent.build_prompt().text


# ---------------------------------------------------------------- 上下文区间
def test_default_context_range_is_whole_history(svc, sess):
    s = sess
    assert (s.context_start, s.context_end) == (0, -1)
    assert s.context_range(10) == (0, 10)


def test_set_context_range(svc, sess):
    s = sess
    out = svc.set_context_range(s.thread_id, 2, 8)
    assert (out.context_start, out.context_end) == (2, 8)
    assert out.context_range(20) == (2, 8)


def test_context_end_minus_one_means_to_end(svc, sess):
    s = sess
    out = svc.set_context_range(s.thread_id, 3, -1)
    assert out.context_range(20) == (3, 20)


def test_context_range_clamps_to_total(svc, sess):
    """消息被删后区间可能越界，不能切出负长度。"""
    s = sess
    out = svc.set_context_range(s.thread_id, 5, 50)
    start, end = out.context_range(8)
    assert (start, end) == (5, 8)
    assert end >= start


def test_context_range_clamps_start_beyond_total(svc, sess):
    s = sess
    out = svc.set_context_range(s.thread_id, 99, -1)
    start, end = out.context_range(4)
    assert start == end == 4  # 空区间，不是负的


def test_context_range_rejects_negative_start(svc, sess):
    from anvil.api.errors import ApiError

    s = sess
    with pytest.raises(ApiError):
        svc.set_context_range(s.thread_id, -1, 5)


def test_context_range_rejects_end_before_start(svc, sess):
    from anvil.api.errors import ApiError

    s = sess
    with pytest.raises(ApiError):
        svc.set_context_range(s.thread_id, 9, 3)


def test_context_range_missing_session_404(svc):
    from anvil.api.errors import ApiError

    with pytest.raises(ApiError):
        svc.set_context_range("nope", 0, 5)


def test_context_range_persists(svc, sess):
    s = sess
    svc.set_context_range(s.thread_id, 1, 4)
    assert (svc.get_session(s.thread_id).context_start,
            svc.get_session(s.thread_id).context_end) == (1, 4)


def test_context_range_does_not_affect_history(svc, sess):
    """区间目前只是元数据 —— 不该过滤掉 history() 的返回。"""
    s = sess
    svc.set_context_range(s.thread_id, 99, 100)
    assert svc.get_session(s.thread_id).message_count == 0


# ---------------------------------------------------------------- 迁移
def test_migration_adds_columns_to_old_db(tmp_path):
    """老 sessions.db 没有新列，打开时必须自动补上。

    不补的话任何 SELECT workspace_id 都会抛 no such column，
    也就是升级后整个应用起不来。
    """
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE anvil_sessions (
            thread_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '',
            cwd TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
            agent_profile TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0,
            message_count INTEGER NOT NULL DEFAULT 0,
            prompt_hash TEXT NOT NULL DEFAULT '', archived INTEGER NOT NULL DEFAULT 0,
            metadata TEXT NOT NULL DEFAULT '{}');
        """
    )
    conn.execute("INSERT INTO anvil_sessions (thread_id, title) VALUES ('old-1','老会话')")
    conn.commit()
    conn.close()

    store = SessionStore.open(db)
    try:
        cols = {r[1] for r in store.conn.execute("PRAGMA table_info(anvil_sessions)")}
        assert {"workspace_id", "context_start", "context_end"} <= cols

        info = store.get("old-1")
        assert info.title == "老会话"
        assert info.workspace_id == ""
        assert (info.context_start, info.context_end) == (0, -1)
    finally:
        store.close()


def test_migration_is_idempotent(tmp_path):
    """再次打开不能因为列已存在而失败（SQLite 没有 ADD COLUMN IF NOT EXISTS）。"""
    path = tmp_path / "s.db"
    for _ in range(3):
        store = SessionStore.open(path)
        store.close()


def test_workspace_table_created(svc):
    tables = {
        r[0] for r in svc.store.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert "anvil_workspaces" in tables


# ---------------------------------------------------------------- 目录浏览
#
# 手输路径是最差的方案: 打错一个字符要等第一次工具调用才暴露, 而且错误
# 信息离出错的地方很远。这里测浏览接口 —— 前端用它替代输入框。
def test_browse_without_path_lists_roots(svc):
    out = svc.workspaces.browse("")
    assert out["path"] == ""
    assert out["parent"] is None
    assert out["entries"], "至少要有一个可用起点"
    for e in out["entries"]:
        assert e["name"], "根目录项必须有名字, 否则界面上是一行空白"
        assert e["path"]


def test_browse_lists_only_directories(svc, dirs):
    a, _ = dirs
    (a / "file.txt").write_text("x", encoding="utf-8")
    out = svc.workspaces.browse(str(a))
    names = [e["name"] for e in out["entries"]]
    assert "file.txt" not in names, "工作区只能是目录, 文件不该出现"


def test_browse_hides_hidden_and_noise_dirs(svc, dirs):
    a, _ = dirs
    for name in (".git", "__pycache__", "$RECYCLE.BIN"):
        (a / name).mkdir()
    (a / "src").mkdir()
    names = [e["name"] for e in svc.workspaces.browse(str(a))["entries"]]
    assert "src" in names
    assert ".git" not in names
    assert "__pycache__" not in names


def test_browse_reports_parent(svc, dirs):
    a, _ = dirs
    out = svc.workspaces.browse(str(a))
    # tmp_path 下还有别的测试目录, 父级必须是它
    assert out["parent"] == str(a.resolve().parent)


def test_browse_rejects_missing_path(svc, tmp_path):
    from anvil.api.errors import ApiError

    with pytest.raises(ApiError):
        svc.workspaces.browse(str(tmp_path / "nope"))


def test_browse_rejects_a_file(svc, dirs):
    from anvil.api.errors import ApiError

    a, _ = dirs
    with pytest.raises(ApiError):
        svc.workspaces.browse(str(a / "only_in_a.txt"))


def test_browse_result_is_usable_as_workspace(svc, dirs):
    """浏览出来的路径必须能直接拿来建工作区 —— 否则界面点两下还是错的。"""
    a, _ = dirs
    entries = svc.workspaces.browse(str(a.parent))["entries"]
    target = next(e for e in entries if e["path"] == str(a.resolve()))
    w = svc.create_workspace(target["path"])
    assert w.path == str(a.resolve())


# ---------------------------------------------------------------- 绑定不可变
def test_session_binding_is_immutable_via_api(client, make_workspace, make_session):
    """PATCH 不能改 workspace —— 换根目录会让历史里的相对路径错位。"""
    ws1 = make_workspace(client, "one")
    ws2 = make_workspace(client, "two")
    tid = make_session(client, workspace_id=ws1)

    r = client.patch(f"/api/sessions/{tid}", json={"workspace_id": ws2})
    assert r.status_code == 400
    assert "workspace" in r.json()["error"]["message"]
    # 原绑定没被改动
    assert client.get(f"/api/sessions/{tid}").json()["workspace_id"] == ws1


def test_patch_still_allows_title_and_model(client, make_workspace, make_session):
    """拒绝 workspace 不能顺带把正常的部分更新也挡掉。"""
    ws = make_workspace(client)
    tid = make_session(client, workspace_id=ws)

    r = client.patch(f"/api/sessions/{tid}", json={"title": "改名了"})
    assert r.status_code == 200
    assert r.json()["title"] == "改名了"
    assert r.json()["workspace_id"] == ws


def test_browse_route_not_shadowed_by_id_route(client):
    """/api/workspaces/browse 必须比 /{workspace_id} 先匹配。"""
    r = client.get("/api/workspaces/browse")
    assert r.status_code == 200
    assert "entries" in r.json()
