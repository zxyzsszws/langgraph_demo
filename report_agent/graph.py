"""StateGraph 组装。

拓扑 (与 README 一致):

    START → plan
            → research_fanout ──Send──▶ research_single ×N
            → write_fanout    ──Send──▶ write_single    ×N
            → review_fanout   ──Send──▶ review_single   ×N
            → assess ──(有待修订 且 未达 max_revisions)──▶ revise_fanout ──Send──▶ revise_single ×N ──▶ review_fanout
            └──(无问题 或 已达上限)──▶ assemble → final_report → END
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from .config import Settings, build_dependencies
from .nodes import bind_nodes
from .state import WorkflowState


def build_graph(settings: Settings | None = None):
    """编译工作流。依赖缺失时会自动补全 (真实 LLM / 搜索)。"""
    settings = build_dependencies(settings or Settings())
    _, node_map = bind_nodes(settings)

    graph = StateGraph(WorkflowState)

    # ---- 注册节点; fanout / assess 用 Command 决定去向, 需要 destinations 声明
    graph.add_node("plan", node_map["plan"])

    graph.add_node(
        "research_fanout",
        node_map["research_fanout"],
        destinations=("research_single",),
    )
    graph.add_node("research_single", node_map["research_single"])

    graph.add_node(
        "write_fanout",
        node_map["write_fanout"],
        destinations=("write_single",),
    )
    graph.add_node("write_single", node_map["write_single"])

    graph.add_node(
        "review_fanout",
        node_map["review_fanout"],
        destinations=("review_single",),
    )
    graph.add_node("review_single", node_map["review_single"])

    graph.add_node(
        "assess",
        node_map["assess"],
        destinations=("assemble", "revise_fanout"),
    )

    graph.add_node(
        "revise_fanout",
        node_map["revise_fanout"],
        destinations=("revise_single",),
    )
    graph.add_node("revise_single", node_map["revise_single"])

    graph.add_node("assemble", node_map["assemble"])

    # ---- 主链路
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "research_fanout")

    # ---- map 阶段 → reduce 阶段
    graph.add_edge("research_single", "write_fanout")
    graph.add_edge("write_single", "review_fanout")
    graph.add_edge("review_single", "assess")

    # ---- quality loop: 修订后回到评审
    graph.add_edge("revise_single", "review_fanout")

    # ---- 汇合, 结束
    graph.add_edge("assemble", END)

    return graph.compile()


def run(
    topic: str,
    settings: Settings | None = None,
    *,
    recursion_limit: int = 100,
) -> dict[str, Any]:
    """执行一次完整工作流, 返回最终 state。"""
    settings = build_dependencies(settings or Settings())
    app = build_graph(settings)

    # 章节数 × 阶段数的上限会随配置变化, 给足递归预算
    limit = max(recursion_limit, 8 + settings.max_sections * 8)
    return app.invoke(
        {"input": topic, "current_revision": 0},
        config={"recursion_limit": limit},
    )


async def arun_stream(
    topic: str,
    settings: Settings | None = None,
    *,
    recursion_limit: int = 100,
):
    """异步执行工作流, 逐条产出进度事件。

    同时订阅两种流:

    - ``updates`` : 节点刚写入的增量 (含 ``progress`` 事件列表)
    - ``values``  : 完整状态快照 (章节列表、草稿等)

    产出的事件:

    - ``{"type": "event", ...}``  业务进度
    - ``{"type": "state", ...}``  状态快照
    - ``{"type": "final", ...}``  最终报告 (最后一个)
    """
    settings = build_dependencies(settings or Settings())
    app = build_graph(settings)
    limit = max(recursion_limit, 8 + settings.max_sections * 8)

    final_state: dict[str, Any] = {}
    async for mode, chunk in app.astream(
        {"input": topic, "current_revision": 0},
        config={"recursion_limit": limit},
        stream_mode=["updates", "values"],
    ):
        if mode == "values":
            if isinstance(chunk, dict):
                final_state = chunk
                snap = _snapshot(chunk)
                if snap:
                    yield {"type": "state", **snap}
            continue

        if not isinstance(chunk, dict):
            continue
        for node, update in chunk.items():
            if not isinstance(update, dict):
                continue
            for event in update.get("progress") or []:
                yield {"type": "event", **event}

    yield {
        "type": "final",
        "report": final_state.get("final_report", ""),
        "sections": [
            getattr(s, "title", "")
            for s in (final_state.get("sections") or [])
        ],
        "sources": final_state.get("sources") or {},
        "revision": final_state.get("current_revision", 0),
    }


def _snapshot(state: dict[str, Any]) -> dict[str, Any]:
    """从完整状态里抽出前端关心的字段。"""
    out: dict[str, Any] = {}
    plan = state.get("plan")
    if plan is not None:
        out["title"] = getattr(plan, "title", None)
    sections = state.get("sections") or []
    if sections:
        out["sections"] = [
            {
                "title": getattr(s, "title", ""),
                "description": getattr(s, "description", ""),
            }
            for s in sections
        ]
    for key in ("notes", "drafts"):
        value = state.get(key)
        if value:
            out[key] = {k: str(v) for k, v in value.items()}
    reviews = state.get("reviews")
    if reviews:
        out["reviews"] = {k: list(v or []) for k, v in reviews.items()}
    if state.get("final_report"):
        out["final_report"] = state["final_report"]
    return out
