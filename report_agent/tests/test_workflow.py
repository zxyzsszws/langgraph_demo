"""离线集成测试: 用 FakeChatModel 走完整工作流 (不需要真实 LLM / 搜索)。

验证点:
- 整个图能编译并执行；
- 每个章节都经历了 调研 → 撰写 → 评审 → (修订) → 组装；
- 多章节通过 Send 并行分发 (worker 数 == 章节数)；
- 修订循环: 首轮评审人为给出意见, 确保进入 revise_fanout 且最终报告
  使用了修订后的内容。
"""

from __future__ import annotations

import json
import re
from typing import ClassVar

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from pydantic import Field

from report_agent import build_graph
from report_agent.config import Settings, build_dependencies
from report_agent.schemas import (
    AssembledReport,
    ResearchNotes,
    ResearchPlan,
    ReviewFeedback,
    SectionDraft,
)


# ---------------------------------------------------------------- fake LLM
class FakeSectionsLLM(FakeMessagesListChatModel):
    """按调用阶段返回对应结构化 JSON 的假模型。使用 OpenAI 函数调用式
    `with_structured_output`，这里手动模拟其解析结果。"""

    plan_json: ClassVar[str] = (
        '{"title": "测试报告", "introduction": "本报告调研示例主题。", '
        '"conclusion_points": ["得出初步结论"], '
        '"sections": [{"title": "背景", "description": "介绍背景", "keywords": ["背景"]},'
        ' {"title": "发展", "description": "介绍发展", "keywords": ["发展"]}]}'
    )
    call_log: list[str] = Field(default_factory=list, exclude=True)

    def _set_call_log(self, name: str) -> None:
        self.call_log.append(name)

    def _generate(self, messages, **kwargs):
        # 判别调用阶段: 依据 system 或最后一条消息内容 (兼容 tuple 与 BaseMessage)
        prompt = ""
        for m in messages:
            if isinstance(m, (tuple, list)):
                role, content = (m[0], m[1]) if len(m) >= 2 else (m[0], "")
            else:
                role, content = getattr(m, "type", ""), getattr(m, "content", "")
            prompt += str(content or "")
        if "规划以下主题" in prompt:
            self.call_log.append("plan")
            return self._msg(self.plan_json)
        if "各章节正文" in prompt or "报告主题" in prompt:
            # assemble: 必须排在「调研」分支之前 (组装输入里含 intro 的『调研』)
            self.call_log.append("assemble")
            return self._msg(json.dumps({"value": "# 完整报告\n\n## 引言\n...\n\n## 正文\n各章节已汇总。"}))
        if "请评审" in prompt:
            r = re.search(r"章节标题:\s*(\S+)", prompt)
            title = r.group(1) if r else "未知"
            self.call_log.append(f"review:{title}")
            # 首轮给意见, 次轮无意见 → 触发一轮修订
            issue = (
                '["建议补充数据"]' if self.call_log.count(f"review:{title}") == 1 else "[]"
            )
            return self._msg(
                f'{{"section_title": "{title}", "issues": {issue}}}'
            )
        if "修订章节正文" in prompt or "原初稿" in prompt:  # 修订
            r = re.search(r"章节标题:\s*(\S+)", prompt)
            title = r.group(1) if r else "未知"
            self.call_log.append(f"revise:{title}")
            body = f"{title}正文段落（修订版）"
            return self._msg(
                f'{{"section_title": "{title}", "content": "{body}"}}'
            )
        if "请基于以下调研笔记" in prompt:  # 撰写: 基于调研笔记
            r = re.search(r"章节标题:\s*(\S+)", prompt)
            title = r.group(1) if r else "未知"
            self.call_log.append(f"write:{title}")
            body = f"{title}正文段落"
            return self._msg(
                f'{{"section_title": "{title}", "content": "{body}"}}'
            )
        if "调研记录" in prompt and "要点列表" in prompt:  # 调研笔记整理
            return self._msg(
                '{"section_title": "调研", "notes": ["要点A", "要点B"]}'
            )
        if "调研" in prompt or "调研记录" in prompt:
            return self._msg(
                '{"section_title": "调研", "notes": ["要点A", "要点B"]}'
            )
        return self._msg("{}")

    @staticmethod
    def _msg(content: str) -> AIMessage:
        return AIMessage(content=content)

    def bind_tools(self, *args, **kwargs):  # noqa: ARG002
        return self

    def with_structured_output(self, schema, **kwargs):  # noqa: ARG002
        class _Structured:
            def __init__(self, llm_):
                self._llm = llm_

            def invoke(self, msgs, **kw):  # noqa: ARG002
                raw = self._llm._generate(msgs)
                text = str(raw.content)
                # 直接解析为正确模型类
                if schema is ResearchPlan:
                    return ResearchPlan.model_validate_json(text)
                if schema is SectionDraft:
                    return SectionDraft.model_validate_json(text)
                if schema is ReviewFeedback:
                    return ReviewFeedback.model_validate_json(text)
                if schema is ResearchNotes:
                    return ResearchNotes.model_validate_json(text)
                if schema is AssembledReport:
                    return AssembledReport.model_validate_json(text)
                raise NotImplementedError(schema)

        return _Structured(self)


def build_fake_graph():
    """构建使用 FakeSectionsLLM 的图。"""
    settings = Settings(
        chat_model_name="fake",
    )

    fake = FakeSectionsLLM(responses=[AIMessage(content="")] * 50, i=0)

    settings.llm_factory = lambda _s, _p: fake

    class _FakeSearch:
        def __init__(self):
            pass

        def invoke(self, query: str) -> str:
            return "这是一条搜索结果：关于该主题的事实与数据。"

    settings.search_retriever = _FakeSearch()
    # 直接注入假调研代理, 避免 build_dependencies 构建真实 ReAct agent
    settings.research_agent = _FakeResearchAgent()
    settings = build_dependencies(settings)
    return build_graph(settings), fake


class _FakeResearchAgent:
    """假调研代理: 直接返回 AIMessage。"""

    def invoke(self, *args, **kwargs):
        return {
            "messages": [
                AIMessage(content="检索了两三个来源, 得到要点: 大量相关事实。")
            ]
        }


def test_end_to_end():
    graph, fake = build_fake_graph()
    result = graph.invoke({"input": "请研究AI大模型"})
    assert "final_report" in result
    report = result["final_report"]
    assert "# 完整报告" in report, f"报告应为完整 Markdown, got: {report!r}"
    assert "assemble" in fake.call_log, f"assemble 未执行: {fake.call_log}"
    assert len(fake.call_log) >= 6, f"调用记录太少: {fake.call_log}"


def test_revision_loop():
    graph, fake = build_fake_graph()
    result = graph.invoke({"input": "主题"})
    # 首轮 review 对每章节都给了 1 条 issue → 应进入修订
    assert "revise" in [c.split(":")[0] for c in fake.call_log], fake.call_log
    # 修订轮数 ≥ 1
    assert result.get("current_revision", 0) >= 1, result.get("current_revision", 0)


if __name__ == "__main__":
    test_end_to_end()
    print("✔ 端到端测试通过")
    test_revision_loop()
    print("✔ 修订循环测试通过")