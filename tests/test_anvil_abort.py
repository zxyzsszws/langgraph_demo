"""中止 (abort) 的测试。

中止曾经是个空壳 —— 接口返回 ``{"aborted": true}`` 但图还在跑, 用户
看着界面继续转。这里钉住"真的停下来了"这个行为。

为什么不用真实模型: 用一个只有模型调用慢、其它都真实的替身, 就能在
毫秒级别复现"模型思考中途点停止"的场景。
"""

from __future__ import annotations

import asyncio

import pytest

from anvil.api.runner import AgentRunner
from anvil.api.errors import ApiError
from anvil.store import SessionStore


# ---------------------------------------------------------------- 基础设施
@pytest.fixture()
def store(tmp_path):
    s = SessionStore.open(tmp_path / "abort.db")
    yield s
    s.close()


@pytest.fixture()
def runner(store):
    return AgentRunner(store=store)


class _SlowGraph:
    """一个永远不结束的图, 用来模拟模型正在长考。"""

    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = False

    async def astream(self, payload, config=None, stream_mode=None):
        self.started.set()
        try:
            while True:
                await asyncio.sleep(3600)
                yield ("updates", {})  # pragma: no cover - 不会到这里
        except asyncio.CancelledError:
            self.cancelled = True
            raise


# ---------------------------------------------------------------- 任务注册
def test_register_and_unregister(runner):
    async def main():
        task = asyncio.current_task()
        runner.register_task("t1", task)
        assert runner.is_running("t1") is True
        runner.unregister_task("t1")
        assert runner.is_running("t1") is False

    asyncio.run(main())


def test_unregister_only_removes_matching_task(runner):
    """慢任务退出时不能删掉同一会话里新起来的那个。"""

    async def main():
        old = asyncio.current_task()
        runner.register_task("t1", old)

        async def newbie():
            await asyncio.sleep(3600)

        new = asyncio.create_task(newbie())
        try:
            runner.register_task("t1", new)
            # 老任务退出, 传自己的句柄 -> 不应该删掉 new
            runner.unregister_task("t1", old)
            assert runner.is_running("t1") is True
        finally:
            new.cancel()
            with pytest.raises(asyncio.CancelledError):
                await new

    asyncio.run(main())


def test_cancel_returns_false_when_idle(runner):
    assert asyncio.run(runner.cancel("nope")) is False


def test_cancel_stops_a_running_task(runner):
    """核心行为: cancel 之后任务真的不再运行。"""

    async def main():
        ran_to_end = {"v": False}

        async def long_job():
            try:
                await asyncio.sleep(3600)
                ran_to_end["v"] = True
            except asyncio.CancelledError:
                raise

        task = asyncio.create_task(long_job())
        runner.register_task("t1", task)
        await asyncio.sleep(0)  # 让任务真的跑起来

        cancelled = await runner.cancel("t1")
        assert cancelled is True
        assert task.done() is True
        assert task.cancelled() is True
        assert ran_to_end["v"] is False
        assert runner.is_running("t1") is False

    asyncio.run(main())


def test_cancel_waits_for_task_to_finish(runner):
    """cancel 返回时任务必须已经退出 —— 否则重发消息会撞上还没释放的锁。"""

    async def main():
        cleaned = {"v": False}

        async def job():
            try:
                await asyncio.sleep(3600)
            finally:
                # 模拟清理工作 (关连接、写磁盘)
                await asyncio.sleep(0.05)
                cleaned["v"] = True

        task = asyncio.create_task(job())
        runner.register_task("t1", task)
        await asyncio.sleep(0)

        await runner.cancel("t1")
        assert cleaned["v"] is True, "cancel 没有等任务收尾"

    asyncio.run(main())


def test_evict_clears_task_reference(runner):
    async def main():
        task = asyncio.create_task(asyncio.sleep(3600))
        runner.register_task("t1", task)
        runner.evict("t1")
        assert "t1" not in runner._tasks
        task.cancel()

    asyncio.run(main())


# ---------------------------------------------------------------- 图层面
def test_graph_astream_receives_cancellation():
    """图本身要能感知取消 —— LangGraph 靠 CancelledError 传播。"""

    async def main():
        graph = _SlowGraph()
        got = []

        async def consume():
            try:
                async for _ in graph.astream({}):
                    got.append(1)
            except asyncio.CancelledError:
                raise

        task = asyncio.create_task(consume())
        await graph.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert graph.cancelled is True
        assert got == []

    asyncio.run(main())


# ---------------------------------------------------------------- 事件
def test_aborted_event_exists():
    from anvil.api.models import Event, EventType

    e = Event(EventType.ABORTED, {"thread_id": "t1"})
    d = e.to_dict()
    assert d["type"] == "aborted"
    assert d["data"]["thread_id"] == "t1"


def test_aborted_event_serializes():
    import json

    from anvil.api.models import Event, EventType

    s = json.dumps(Event(EventType.ABORTED, {"thread_id": "t"}).to_dict())
    assert '"aborted"' in s
