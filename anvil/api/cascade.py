"""级联删除 —— 删一个东西, 连带删掉它下面的所有东西。

**为什么要有这个模块**
======================

anvil 的数据是**树状**的:

.. code-block:: text

    workspace
      └── session
            ├── btw 线程        (<session>#btw)
            └── subagent 线程   (<session>#sub-<run_id>)

删中间那一层, 下面那层就成了**孤儿** —— 会话列表里看不到, 没有任何
接口能访问, 但它一直占着磁盘。

实测 (老版本): 删掉全部会话后, 库里还留着 8 个 ``#btw`` 线程共 80 个
checkpoint, 没有任何入口能清理它们。子代理的 ``#sub-`` 线程同理。

**级联规则**
============

======================  ==================================================
删除                    连带删除
======================  ==================================================
workspace               该 workspace 下的**所有 session**
session                 该 session 的 **btw 线程** + **所有 subagent 线程**
======================  ==================================================

**为什么改成级联**
==================

老规则是「删 workspace 只解绑会话」, 理由是「破坏面太大」。但那个理由
站不住:

- 用户点「删除工作区」, 看到确认框里写着「下面的 N 个会话会一并删除」,
  还点「删除」—— 那就是明确授权。
- 不级联的话, 会话变成**悬空**的: 工作区没了, 会话还在, 但它的工具
  根目录已经没了 (退回进程 cwd)。用户看着列表里的会话, 不知道它们
  已经"改了家"。

现在的规则是「确认框说清楚, 删就删干净」。

**删干净是什么意思**
====================

不只是删索引行。每层数据都在两个地方:

- ``anvil_sessions`` / ``anvil_subagent_runs`` —— **索引**
- checkpointer 的 ``writes`` / ``checkpoints`` / ``checkpoint_blobs``
  —— **真相**

只删索引是**假删除**: 前端刷新后对话又回来了。所以两层都要删。

**子代理线程的 ID 怎么找**
==========================

子代理线程 ID 是 ``<父id>#sub-<run_id>``, **推导**出来的。这里用
``anvil_subagent_runs`` 索引表拿精确值 —— 不用前缀匹配。

为什么不用前缀匹配: ``<父id>#sub-`` 这个前缀看起来够唯一, 但
``abc`` 与 ``abcd`` 同时存在时, ``abc#sub-`` 不会误伤 ``abcd#sub-``
(分隔符不同) —— 但反过来, 如果将来出现别的派生后缀, 前缀匹配就危险了。
索引表是**精确**的, 不用赌。

不过索引表也可能缺行 (老版本没记这数据) —— 所以额外做一次**兜底**:
按 ``<父id>#sub-`` 前缀扫 checkpoint 表。兜底只在索引表为空时才用,
避免重复劳动。

**为什么 btw 不需要索引表**
===========================

``<session>#btw`` 的线程 ID 是**完全确定**的 (``<session>`` + 固定后缀),
不需要查表就知道。所以 btw 不进索引表。
"""

from __future__ import annotations

from typing import Any

#: btw 线程的后缀。与 :func:`anvil.agents.btw.btw_thread_id` 保持一致。
BTW_SUFFIX = "#btw"

#: 子代理线程的后缀前缀。与
#: :func:`anvil.subagents.runner.subagent_thread_id` 保持一致。
SUBAGENT_SUFFIX = "#sub-"


def derived_thread_ids(thread_id: str) -> list[str]:
    """一个会话派生出哪些线程。

    Args:
        thread_id: 父会话 ID。

    Returns:
        派生线程 ID 列表 (btw + 子代理的**确定性**部分)。

    注意: 子代理的 run_id 是随机的, 只能靠索引表拿到。所以这里只返回
    btw —— 那一半是完全确定的。
    """
    if not thread_id:
        return []
    return [f"{thread_id}{BTW_SUFFIX}"]


def collect_session_threads(store: Any, thread_id: str) -> list[str]:
    """列出一个会话下的所有派生线程 (btw + 子代理)。

    顺序: 先查索引表 (精确), 再按需兜底 (前缀扫描)。

    Args:
        store: :class:`~anvil.store.SessionStore`。
        thread_id: 父会话 ID。

    Returns:
        要删的线程 ID 列表。**不包含**父会话自己。
    """
    threads: list[str] = []

    # btw —— ID 完全确定
    threads.extend(derived_thread_ids(thread_id))

    # 子代理 —— 先查索引表
    indexed = []
    try:
        indexed = store.subagent_runs_for(thread_id)
    except Exception:  # noqa: BLE001 - 索引表可能还不存在 (老库)
        indexed = []

    for row in indexed:
        tid = row.get("thread_id") or ""
        if tid and tid not in threads:
            threads.append(tid)

    # 兜底: 索引表空 —— 说明这会话的子代理是**老版本**跑的, 没记索引。
    # 那就按前缀扫一遍 checkpoint 表。
    #
    # 只在索引表为空时才做: 否则每次删除都要全表扫一遍前缀, 慢且没用
    # (索引表准的时候前缀扫是冗余的)。
    if not indexed:
        try:
            for tid in store.thread_ids_with_prefix(f"{thread_id}{SUBAGENT_SUFFIX}"):
                if tid and tid not in threads:
                    threads.append(tid)
        except Exception:  # noqa: BLE001
            pass

    return threads


def purge_session(store: Any, thread_id: str) -> dict:
    """删一个会话及其全部派生线程。

    做三件事:

    1. 删 ``anvil_sessions`` 里的元数据行
    2. 删 checkpointer 里的**父线程** + 派生线程 (btw + 子代理)
    3. 删 ``anvil_subagent_runs`` 里的索引行

    Args:
        store: :class:`~anvil.store.SessionStore`。
        thread_id: 会话 ID。

    Returns:
        统计信息: ``{"threads": N, "btw": N, "subagents": N}``。

    为什么第 3 步不能省
    -------------------

    索引行留着的话, 以后再删同一个会话 (或者同一个 workspace 被删两次)
    会去清一批**已经不存在的**线程 —— 无害但浪费。更糟的是: 索引行留着,
    「这个会话派过哪些子代理」就会答出一个已经不存在的会话的记录,
    前端会显示幽灵条目。
    """
    stats = {"threads": 0, "btw": 0, "subagents": 0}

    # 先收集再删 —— 删了索引就拿不到 thread_id 了
    derived = collect_session_threads(store, thread_id)
    stats["btw"] = sum(1 for t in derived if t.endswith(BTW_SUFFIX))
    stats["subagents"] = sum(
        1 for t in derived if SUBAGENT_SUFFIX in t
    )

    # 1. 元数据
    try:
        store.delete(thread_id)
    except Exception:  # noqa: BLE001 - 元数据删除失败不该阻断后面的清理
        pass

    # 2. checkpoint —— 父线程 + 派生线程一起删
    try:
        store.delete_threads([thread_id, *derived])
    except Exception:  # noqa: BLE001
        pass
    stats["threads"] = 1 + len(derived)

    # 3. 子代理索引
    try:
        store.delete_subagent_runs(thread_id)
    except Exception:  # noqa: BLE001
        pass

    return stats


def purge_workspace(store: Any, workspace_id: str) -> dict:
    """删一个 workspace 及其下的所有会话 (含各自的派生线程)。

    Args:
        store: :class:`~anvil.store.SessionStore`。
        workspace_id: 工作区 ID。

    Returns:
        统计信息: ``{"sessions": N, "threads": N, "btw": N, "subagents": N}``。
    """
    stats = {"sessions": 0, "threads": 0, "btw": 0, "subagents": 0}

    try:
        sessions = store.sessions_in_workspace(workspace_id)
    except Exception:  # noqa: BLE001
        sessions = []

    for info in sessions:
        sub = purge_session(store, info.thread_id)
        stats["sessions"] += 1
        stats["threads"] += sub["threads"]
        stats["btw"] += sub["btw"]
        stats["subagents"] += sub["subagents"]

    # 最后删工作区本身。
    #
    # 存储层的 ``delete_workspace`` 会把剩余会话解绑 —— 上面已经删干净了,
    # 所以那一步是空操作, 但保留它更安全 (万一上面某步失败了)。
    try:
        store.delete_workspace(workspace_id)
    except Exception:  # noqa: BLE001
        pass

    return stats


__all__ = [
    "BTW_SUFFIX",
    "SUBAGENT_SUFFIX",
    "collect_session_threads",
    "derived_thread_ids",
    "purge_session",
    "purge_workspace",
]
