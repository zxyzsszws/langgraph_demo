"""Pydantic 结构化模型。

所有跟模型交互的阶段都通过 ``with_structured_output`` 拿到这些对象，
保证下游节点拿到的字段是稳定、可解析的。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


# --------------------------------------------------------------- plan
class SectionPlan(BaseModel):
    """章节规划: 一个章节要调研/撰写什么。"""

    title: str = Field(description="章节标题, 简短且唯一")
    description: str = Field(description="本章节要覆盖的内容范围")
    keywords: list[str] = Field(
        default_factory=list, description="检索用关键词, 2-4 个"
    )


class ResearchPlan(BaseModel):
    """整份报告的规划。"""

    title: str = Field(description="报告标题")
    introduction: str = Field(description="报告要回答的核心问题与写作意图")
    sections: list[SectionPlan] = Field(
        default_factory=list, description="正文章节, 3-6 个, 标题互不重复"
    )
    conclusion_points: list[str] = Field(
        default_factory=list, description="结论部分需要回应的要点"
    )


# ------------------------------------------------------------- research
class ResearchNotes(BaseModel):
    """单个章节的调研笔记。"""

    section_title: str = Field(description="所属章节标题")
    notes: list[str] = Field(
        default_factory=list,
        description="调研要点, 每条一个事实/数据/观点, 尽量带来源",
    )


# ---------------------------------------------------------------- write
class SectionDraft(BaseModel):
    """单个章节的正文。"""

    section_title: str = Field(description="章节标题")
    content: str = Field(description="章节正文, Markdown, 不含章节标题本身")


# --------------------------------------------------------------- review
class ReviewFeedback(BaseModel):
    """单个章节的评审意见。"""

    section_title: str = Field(description="章节标题")
    issues: list[str] = Field(
        default_factory=list,
        description="必须修订的问题; 没有问题时返回空列表",
    )


# ------------------------------------------------------------- assemble
class AssembledReport(BaseModel):
    """最终组装好的完整报告。"""

    value: str = Field(
        description="完整报告的 Markdown 全文, 含标题、引言、各章节正文、结论"
    )
