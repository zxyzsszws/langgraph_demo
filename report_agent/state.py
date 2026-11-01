"""LangGraph 状态定义。

并行阶段 (research / write / review / revise) 的 worker 各自只返回
``{章节标题: 产物}`` 的一小片字典, 由 ``operator.or_`` 归约器合并回主状态,
因此同一阶段跑多少个 worker 都不会互相覆盖。
"""

from __future__ import annotations

import operator
from typing import Annotated, TypedDict

from .schemas import ResearchPlan, SectionPlan


class WorkflowState(TypedDict, total=False):
    # ---- 输入 / 规划
    input: str
    """用户输入的主题。"""
    title: str
    """报告标题 (来自 plan)。"""
    plan: ResearchPlan
    sections: list[SectionPlan]

    # ---- map-reduce 产物: 键统一用「章节标题」
    notes: Annotated[dict[str, str], operator.or_]
    """章节标题 -> 调研笔记 (Markdown 列表文本)。"""
    sources: Annotated[dict[str, list[str]], operator.or_]
    """章节标题 -> 参考来源 URL 列表。"""
    drafts: Annotated[dict[str, str], operator.or_]
    """章节标题 -> 章节正文 (Markdown)。"""
    reviews: Annotated[dict[str, list[str]], operator.or_]
    """章节标题 -> 待修订问题列表 (空列表表示通过)。"""

    # ---- 质量循环
    current_revision: int
    """已经执行的修订轮数。"""
    pending_titles: list[str]
    """下一轮需要修订的章节标题。"""

    # ---- 输出
    final_report: str

    # ---- 实时进度 (仅供前端展示, 不参与业务逻辑)
    progress: Annotated[list[dict], operator.add]
    """节点执行过程中发出的进度事件, 由前端渲染成时间线。"""


class ResearchTask(TypedDict, total=False):
    """Send() 传给 research_single 的任务描述。"""

    topic: str
    title: str
    description: str
    keywords: list[str]


class WriteTask(TypedDict, total=False):
    """Send() 传给 write_single 的任务描述。"""

    title: str
    description: str
    notes: str
    topic: str
    report_title: str


class ReviewTask(TypedDict, total=False):
    """Send() 传给 review_single 的任务描述。"""

    title: str
    draft: str
    description: str
    topic: str


class ReviseTask(TypedDict, total=False):
    """Send() 传给 revise_single 的任务描述。"""

    title: str
    draft: str
    issues: list[str]
    notes: str
    topic: str
    description: str
