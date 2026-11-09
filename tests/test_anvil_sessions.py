"""会话存储测试。

锁住这些不变量:

1. **WAL 模式必须开着** —— Windows 上不开会 "database is locked"
2. **存储位置在 ~/.anvil** —— 可用 ANVIL_HOME 覆盖
3. **元数据 CRUD 正确** —— 增删改查、归档、清理
4. **与 checkpointer 关联** —— message_count 能从真实状态数出来
5. **不看真库** —— 所有测试用临时目录
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from anvil.store import (
    SessionInfo,
    SessionStore,
    anvil_home,
    default_db_path,
    new_thread_id,
)


# ---------------------------------------------------------------- 夹具
@pytest.fixture()
def store(tmp_path, monkeypatch):
    """用临时目录的独立库, 不碰 ~/.anvil。"""
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
    with SessionStore.open() as s:
        yield s


# ---------------------------------------------------------------- 路径
def test_anvil_home_defaults_to_home_dir(monkeypatch):
    monkeypatch.delenv("ANVIL_HOME", raising=False)
    assert anvil_home() == Path.home() / ".anvil"


def test_anvil_home_honors_env(monkeypatch, tmp_path):
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path / "custom"))
    assert anvil_home() == (tmp_path / "custom").resolve()


def test_default_db_path_under_anvil_home(monkeypatch, tmp_path):
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
    assert default_db_path() == tmp_path / "sessions.db"


# ---------------------------------------------------------------- WAL
def test_wal_mode_enabled(store):
    """WAL 必须开着 —— 否则 Windows 并发写会锁死。"""
    mode = store.conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"


def test_busy_timeout_set(store):
    timeout = store.conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert timeout >= 5000


def test_db_file_created(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path / "nested" / "dir"))
    with SessionStore.open() as s:
        s.create("x")
    assert (tmp_path / "nested" / "dir" / "sessions.db").exists()


# ---------------------------------------------------------------- thread id
def test_new_thread_id_format():
    tid = new_thread_id()
    date, _, suffix = tid.partition("-")
    assert len(date) == 8 and date.isdigit()
    assert len(suffix) == 4 and all(c in "0123456789abcdef" for c in suffix)


def test_new_thread_id_is_mostly_unique():
    """短 ID 有碰撞概率, 不能断言「50 个绝不重复」。

    后缀是 4 位十六进制 = 65536 种。同一天内抽 50 次,
    生日问题给出的碰撞概率约 1.9% —— 断言零碰撞会让测试
    大约每 50 次跑挂一次 (实测踩到过)。
    这里改为断言「绝大多数唯一」。真正的唯一性由 ``anvil_sessions``
    表上的 ``thread_id TEXT PRIMARY KEY`` 保证 —— 撞了会在 create()
    时报错, 而不是静默覆盖别人的会话。
    """
    ids = {new_thread_id() for _ in range(50)}
    assert len(ids) >= 49


# ---------------------------------------------------------------- CRUD
def test_create_and_get(store):
    info = store.create("t1", title="标题", cwd="/x", model="m", agent_profile="build")
    assert isinstance(info, SessionInfo)
    got = store.get("t1")
    assert got is not None
    assert got.title == "标题"
    assert got.cwd == "/x"
    assert got.agent_profile == "build"
    assert got.message_count == 0


def test_exists(store):
    assert store.exists("nope") is False
    store.create("t1")
    assert store.exists("t1") is True


def test_get_missing_returns_none(store):
    assert store.get("nope") is None


def test_create_is_idempotent(store):
    store.create("t1", title="第一次")
    store.create("t1", title="第二次")
    # INSERT OR IGNORE —— 不覆盖已有记录
    assert store.get("t1").title == "第一次"


def test_ensure_creates_when_missing(store):
    info = store.ensure("t9", title="自动建")
    assert info.thread_id == "t9"
    assert info.title == "自动建"


def test_touch_updates_count(store):
    store.create("t1")
    store.touch("t1", message_count=7)
    assert store.get("t1").message_count == 7


def test_touch_updates_title(store):
    store.create("t1")
    store.touch("t1", title="新标题")
    assert store.get("t1").title == "新标题"


def test_touch_bumps_updated_at(store):
    store.create("t1")
    before = store.get("t1").updated_at
    store.touch("t1", message_count=1)
    assert store.get("t1").updated_at >= before


def test_rename(store):
    store.create("t1", title="旧")
    assert store.rename("t1", "新") is True
    assert store.get("t1").title == "新"


def test_rename_missing_returns_false(store):
    assert store.rename("nope", "x") is False


def test_archive_hides_from_list(store):
    store.create("t1")
    store.set_archived("t1", True)
    assert store.list() == []
    assert len(store.list(include_archived=True)) == 1


def test_delete(store):
    store.create("t1")
    assert store.delete("t1") is True
    assert store.get("t1") is None


# ---------------------------------------------------------------- 列表
def test_list_orders_by_updated_desc(store):
    store.create("old")
    store.create("new")
    store.touch("old", message_count=1)  # old 反而更新
    ids = [s.thread_id for s in store.list()]
    assert ids[0] == "old"


def test_list_respects_limit(store):
    for i in range(5):
        store.create(f"t{i}")
    assert len(store.list(limit=2)) == 2


def test_render_list_empty(store):
    assert "还没有会话" in store.render_list()


def test_render_list_shows_title(store):
    store.create("t1", title="我的会话")
    assert "我的会话" in store.render_list()


def test_render_list_truncates_long_title(store):
    store.create("t1", title="很长的标题" * 20)
    assert "…" in store.render_list()


# ---------------------------------------------------------------- 清理
def test_prune_older_than(store):
    store.create("old")
    store.touch("old")
    # 把更新时间推到 100 天前
    store.conn.execute(
        "UPDATE anvil_sessions SET updated_at = ? WHERE thread_id = ?",
        (0.0, "old"),
    )
    store.conn.commit()
    store.create("new")

    removed = store.prune(older_than_days=30)
    assert "old" in removed
    assert store.get("new") is not None


def test_prune_keep_last(store):
    for i in range(5):
        store.create(f"t{i}")
        store.conn.execute(
            "UPDATE anvil_sessions SET updated_at = ? WHERE thread_id = ?",
            (float(i), f"t{i}"),
        )
    store.conn.commit()

    removed = store.prune(keep_last=2)
    assert len(removed) == 3
    assert len(store.list()) == 2


def test_prune_dry_run_deletes_nothing(store):
    store.create("t1")
    removed = store.prune(keep_last=0, dry_run=True)
    assert removed == ["t1"]
    assert store.get("t1") is not None


def test_prune_nothing_to_do(store):
    store.create("t1")
    assert store.prune(keep_last=10) == []


# ---------------------------------------------------------------- 统计
def test_stats_counts_sessions(store):
    store.create("t1")
    store.create("t2")
    store.touch("t1", message_count=5)
    stats = store.stats()
    assert stats["sessions"] == 2
    assert stats["messages"] == 5


def test_stats_reports_path(store):
    stats = store.stats()
    assert stats["path"].endswith("sessions.db")
    assert stats["db_bytes"] > 0


def test_render_stats_contains_numbers(store):
    store.create("t1")
    out = store.render_stats()
    assert "会话数" in out
    assert "消息数" in out


# ---------------------------------------------------------------- 并发
def test_concurrent_writes_no_lock_error(store):
    """WAL 开着的意义: 并发写不该 "database is locked"。"""
    errors: list[str] = []

    def work(i: int) -> None:
        try:
            store.create(f"c{i}", title=f"并发{i}")
            store.touch(f"c{i}", message_count=i)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{i}: {type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == [], f"并发写入出错: {errors}"


# ---------------------------------------------------------------- 生命周期
def test_closed_store_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
    s = SessionStore.open()
    s.close()
    with pytest.raises(RuntimeError, match="未打开"):
        _ = s.conn


def test_context_manager_closes(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
    with SessionStore.open() as s:
        s.create("t1")
    with pytest.raises(Exception):
        _ = s.conn.execute("SELECT 1")


def test_metadata_roundtrip(store):
    store.create("t1", metadata={"tag": "实验", "n": 3})
    got = store.get("t1")
    assert got.metadata == {"tag": "实验", "n": 3}


# ---------------------------------------------------------------- checkpointer
def test_checkpointer_attaches_to_same_db(store):
    """checkpointer 必须绑在同一个库文件上。"""
    saver = store.checkpointer()
    assert saver is not None
    assert store.checkpointer() is saver, "应复用同一个实例"


def test_checkpointer_creates_its_tables(store):
    """SqliteSaver.setup() 要建出自己的表。"""
    store.checkpointer()
    rows = store._read(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )
    names = {r[0] for r in rows}
    assert "checkpoints" in names
    assert "anvil_sessions" in names


def test_message_count_zero_for_new_thread(store):
    assert store.message_count("nonexistent") == 0


def test_checkpointer_survives_close_and_reopen(tmp_path, monkeypatch):
    """关库再开会话还在 (跨进程语义的单进程版)。"""
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
    with SessionStore.open() as s:
        s.create("t1", title="持久")
        s.checkpointer()
    with SessionStore.open() as s:
        assert s.get("t1").title == "持久"


def test_delete_checkpoints_not_fatal_for_missing(store):
    """清一个不存在的会话不该抛。"""
    store._delete_checkpoints("nonexistent")
