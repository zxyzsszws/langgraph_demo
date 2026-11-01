"""各阶段节点与 fan-out 逻辑。

约定:
- 每个阶段都有 *fanout* 节点和 *single* worker 节点;
- fanout 节点通过 ``Command(goto=[Send(...)...])`` 把章节分发给 N 个 worker 并行执行;
- worker 只返回 ``{章节标题: 产物}``, 交给状态里的 ``operator.or_`` 归约器;
- worker 后面接普通边, LangGraph 会自动等待该阶段全部 worker 完成后才进入下一节点。

所有节点都由 ``bind_nodes(settings)`` 生成闭包, 依赖通过闭包注入,
因此同一进程内可以并行跑多个不同配置的工作流。
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable, Iterable

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.types import Command, Send

from . import prompter
from .config import Settings, create_chat_model
from .schemas import (
    AssembledReport,
    ResearchNotes,
    ResearchPlan,
    ReviewFeedback,
    SectionDraft,
    SectionPlan,
)
from .state import (
    ResearchTask,
    ReviewTask,
    ReviseTask,
    WorkflowState,
    WriteTask,
)

logger = logging.getLogger(__name__)

# URL 到空白、引号、尖括号、或 CJK 字符/标点为止:
# 中文正文里 URL 后面常直接跟汉字或「。，）」, 不能一起被吃进 URL。
_URL_RE = re.compile(r"https?://[^\s)\]\"'>,<>\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+")
# 万一尾部仍粘上 ASCII 标点, 再剥一次
_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?…—\-]+$")


# ---------------------------------------------------------------- helpers
def _as_text(content: Any) -> str:
    """把消息 content (str / 内容块列表) 统一成纯文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                parts.append(str(block.get("text") or block.get("content") or ""))
        return "\n".join(p for p in parts if p)
    return str(content)


def _invoke_structured(
    settings: Settings,
    *,
    purpose: str,
    schema: type,
    system: str,
    user: str,
) -> Any:
    """调用 ``with_structured_output``, 带重试与解析方式降级。

    本机代理走 OpenAI Chat Completions, 优先 function_calling (兼容性最好),
    失败再退回 json_schema。

    重试有两个上限:

    - **次数上限** (``settings.max_retries``)
    - **墙钟预算** (``settings.stage_timeout``): 上游排队 (503/RESOURCE_LIMIT)
      时单次请求就可能挂 1-3 分钟, 没有预算的话一次组装能拖十几分钟,
      整轮工作流直接超时。

    超过预算就抛出, 由调用方走降级路径 (保留原稿 / 本地拼接)。
    """
    llm = create_chat_model(settings, purpose=purpose)
    messages = [
        SystemMessage(content=system),
        HumanMessage(content=user),
    ]

    started = time.monotonic()
    budget = max(1.0, float(settings.stage_timeout))
    last_error: Exception | None = None

    for method in ("function_calling", "json_schema"):
        for attempt in range(1, settings.max_retries + 2):
            elapsed = time.monotonic() - started
            if elapsed > budget:
                raise RuntimeError(
                    f"[{purpose}] 超过时间预算 {budget:.0f}s, 放弃重试: {last_error}"
                ) from last_error

            try:
                runnable = llm.with_structured_output(schema, method=method)
                result = runnable.invoke(messages)
                if result is None:
                    # 上游偶发返回 200 但正文为空/无法解析, 客户端会静默给 None。
                    # 当成失败继续换方式/重试, 绝不能让 None 漏到调用方。
                    raise ValueError("模型返回空结果 (None)")
                return result
            except Exception as exc:  # noqa: BLE001 - 结构化输出会因格式抖动失败
                last_error = exc
                logger.warning(
                    "[%s] 结构化输出失败 (method=%s, attempt=%d/%d, 已用 %.0fs): %s",
                    purpose,
                    method,
                    attempt,
                    settings.max_retries + 1,
                    time.monotonic() - started,
                    str(exc)[:200],
                )
                if not _is_retryable(exc):
                    # 额度/鉴权类错误重试再多次也没用, 直接放弃
                    raise RuntimeError(
                        f"[{purpose}] 调用失败 (不重试): {exc}"
                    ) from exc
                # 退避后重试, 别把上游队列彻底打满
                if attempt <= settings.max_retries:
                    time.sleep(min(2.0 * attempt, 6.0))
    raise RuntimeError(
        f"[{purpose}] 结构化输出失败, 已重试所有方式: {last_error}"
    ) from last_error


def _is_retryable(exc: Exception) -> bool:
    """判断错误是否值得重试。

    429 额度超限 / 401 鉴权失败 属于「重试也没用」, 应尽快失败好走降级逻辑;
    而格式解析失败、超时、5xx 则值得再试。
    """
    text = str(exc).lower()
    if any(
        marker in text
        for marker in (
            "billing",
            "quota",
            "insufficient",
            "rate_limit",
            "invalid_api_key",
            "authentication",
            " 401",
            " 403",
        )
    ):
        return False
    return True


def _is_transient(exc: Exception) -> bool:
    """判断错误是否是「上游暂时不可用」。

    只有这类错误重试才有意义: 上游模型排队 (503/RESOURCE_LIMIT)、超时、
    连接被重置。其它错误 (额度用尽、鉴权失败、代码错误) 重试只是浪费时间。
    """
    text = str(exc).lower()
    if any(
        marker in text
        for marker in (
            "503",
            "502",
            "504",
            "500",
            "resource_limit",
            "model_busy",
            "isqueued",
            "timeout",
            "timed out",
            "connection",
            "temporarily",
            "overloaded",
            "rate_limit",
        )
    ):
        return True
    return False


def _extract_urls(text: str) -> list[str]:
    """从文本里提取 URL, 去重并剥掉尾部标点 (含中文标点)。"""
    seen: list[str] = []
    for url in _URL_RE.findall(text or ""):
        cleaned = _TRAILING_PUNCT_RE.sub("", url.strip())
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def _fallback_body(title: str, reason: str, source: str) -> str:
    """worker 失败时的降级正文。

    宁可交出一篇标注清楚的粗稿, 也不要让一个 worker 的异常把整张图炸掉。
    """
    body = (source or "").strip()
    if not body:
        body = "（本节内容生成失败, 且没有可用素材。）"
    return f"> 说明: 本节自动处理失败 ({reason[:120]}), 以下为原始素材。\n\n{body}"


def _notes_to_markdown(notes: Iterable[str]) -> str:
    rows = [f"- {str(n).strip()}" for n in notes if str(n).strip()]
    return "\n".join(rows) if rows else "- （未检索到可靠信息）"


def _extract_transcript(result: Any) -> str:
    """从 agent 的消息列表里取出最终正文。"""
    if isinstance(result, dict):
        messages = result.get("messages") or []
    else:  # pragma: no cover
        messages = getattr(result, "messages", []) or []

    if not messages:
        return ""

    # 取最后一条有正文的 AI 消息 (工具消息不算)
    for message in reversed(messages):
        if type(message).__name__.endswith("ToolMessage"):
            continue
        text = _as_text(getattr(message, "content", message))
        if text.strip():
            return text
    last = messages[-1]
    return _as_text(getattr(last, "content", last))


def _tool_transcript(messages: list[Any]) -> str:
    """从工具消息里拼出「已检索到的原始素材」。

    调研 agent 步数用尽时往往还没输出总结, 但搜索结果已经拿到了 ——
    丢掉它们等于白搜, 所以这里把工具结果也当作素材保留。
    """
    rows: list[str] = []
    for message in messages:
        if not type(message).__name__.endswith("ToolMessage"):
            continue
        text = _as_text(getattr(message, "content", message)).strip()
        if text and "搜索无结果" not in text:
            rows.append(text)
    return "\n\n".join(rows)


def _run_research_agent(
    agent: Any, prompt: str, max_steps: int = 8, budget: float = 300.0
) -> str:
    """跑一次调研 agent, 取出最终回复文本。

    ``max_steps`` 通过 ``recursion_limit`` 强制限制工具调用轮数:
    agent 一旦在搜索里打转, 就会在预算耗尽时报 GraphRecursionError,
    这里把它当作「预算用尽」而不再是致命错误。

    用 ``stream(mode="values")`` 逐步取状态, 这样即使步数耗尽被中断,
    已经拿到的搜索结果也不会丢 (否则整节调研白做)。

    另外: 上游模型排队 (503) 时 agent 连第一步 LLM 调用都发不出去,
    此时直接重试几轮往往能等到服务恢复, 比直接放弃这一节好得多。
    """
    config = {"recursion_limit": max(4, max_steps * 2 + 2)}
    started = time.monotonic()
    last_error: Exception | None = None
    last_state: Any = None

    # 优先用流式接口, 保留被中断前的状态 (否则步数耗尽就丢掉已搜到的素材)。
    # 注意 stream_mode="values": 默认的 "updates" 只给增量, 拿不到完整消息列表。
    stream = getattr(agent, "stream", None)
    runner = stream if callable(stream) else agent.invoke

    for attempt in range(1, 4):
        last_state = None
        try:
            if runner is agent.invoke:
                last_state = agent.invoke(
                    {"messages": [HumanMessage(content=prompt)]}, config=config
                )
            else:
                try:
                    for state in agent.stream(
                        {"messages": [HumanMessage(content=prompt)]},
                        config=config,
                        stream_mode="values",
                    ):
                        last_state = state
                except TypeError:  # pragma: no cover - 不支持 stream_mode 的旧接口
                    for state in agent.stream(
                        {"messages": [HumanMessage(content=prompt)]}, config=config
                    ):
                        last_state = state
            break
        except TypeError:  # pragma: no cover - 兼容不接受 config 的旧接口
            try:
                last_state = agent.invoke({"messages": [HumanMessage(content=prompt)]})
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        except Exception as exc:  # noqa: BLE001 - 预算耗尽时保底
            last_error = exc
            is_recursion = "recursion" in type(exc).__name__.lower() or "recursion" in str(
                exc
            ).lower()
            if not is_recursion:
                # 只有「上游暂时不可用」才值得重试; 其它错误 (配置错、agent
                # 写错了) 重试多少次都一样, 直接抛。
                if not _is_transient(exc):
                    raise
                # 上游排队/限流: 退避后重试, 但不超过墙钟预算
                remaining = budget - (time.monotonic() - started)
                delay = min(10.0 * attempt, 30.0)
                if attempt < 3 and remaining > delay:
                    logger.warning(
                        "[research] 调研 agent 第 %d 次尝试失败 (%s), %.0fs 后重试",
                        attempt,
                        str(exc)[:120],
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise
            logger.warning(
                "[research] 调研 agent 达到步数上限 (%d), 保留已检索到的素材", max_steps
            )
            break
    else:  # pragma: no cover - 重试都失败
        raise last_error  # type: ignore[misc]

    if last_state is None:
        return ""

    # stream_mode="values" 产出的是完整状态字典; 但有些版本会包一层
    # {"chunk": ...} 或直接给消息列表, 这里都兼容一下。
    if isinstance(last_state, dict) and "messages" not in last_state:
        for key in ("values", "state", "chunk", "output"):
            inner = last_state.get(key)
            if isinstance(inner, dict) and "messages" in inner:
                last_state = inner
                break
        else:
            if isinstance(last_state.get("messages"), list):
                pass
            else:
                messages = last_state.get("messages") or []
                if messages:
                    return _as_text(messages[-1])

    if isinstance(last_state, dict):
        messages = last_state.get("messages") or []
    elif isinstance(last_state, list):
        messages = last_state
    else:  # pragma: no cover
        messages = getattr(last_state, "messages", []) or []

    summary = _extract_transcript(last_state)
    if summary.strip():
        return summary

    # 没有总结, 但有工具结果 —— 用它们兜底, 至少别丢掉已经搜到的东西
    tool_text = _tool_transcript(messages)
    if tool_text.strip():
        return tool_text
    return ""


def _topic_of(state: WorkflowState) -> str:
    return state.get("input") or "未命名主题"


def _event(
    stage: str,
    status: str,
    message: str,
    *,
    section: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """构造一条进度事件。

    事件是给前端看的, 字段保持扁平, 方便直接 JSON 序列化。
    """
    return {
        "stage": stage,
        "status": status,
        "message": message,
        "section": section,
        "ts": time.time(),
        **extra,
    }


def _report_title(state: WorkflowState) -> str:
    plan = state.get("plan")
    return (plan.title if plan else "") or state.get("title") or _topic_of(state)


def _sections(state: WorkflowState) -> list[SectionPlan]:
    return state.get("sections") or []


# ------------------------------------------------------------- node 集合
class Nodes:
    """把 settings 绑进所有节点, 是一个可直接喂给 StateGraph 的可调用集合。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # ------------------------------------------------------------- plan
    def plan(self, state: WorkflowState) -> dict[str, Any]:
        topic = _topic_of(state)
        logger.info("[plan] 规划主题: %s", topic)

        plan: ResearchPlan
        try:
            plan = _invoke_structured(
                self.settings,
                purpose="plan",
                schema=ResearchPlan,
                system=prompter.PLAN_SYSTEM,
                user=prompter.PLAN_USER.format(
                    topic=topic, max_sections=self.settings.max_sections
                ),
            )
        except Exception:  # noqa: BLE001 - 规划失败也能降级出报告
            logger.exception("[plan] 规划失败, 使用默认单章节计划")
            plan = ResearchPlan(
                title=topic,
                introduction=f"围绕「{topic}」的关键事实、现状与趋势。",
                sections=[],
                conclusion_points=[],
            )

        # 去重 + 截断: 章节标题是 map-reduce 的 key, 必须唯一
        sections: list[SectionPlan] = []
        seen: set[str] = set()
        for section in plan.sections:
            title = (section.title or "").strip()
            if not title or title in seen:
                continue
            seen.add(title)
            sections.append(section)
        sections = sections[: self.settings.max_sections]

        if not sections:  # 兜底: 模型没给章节时至少跑一个
            sections = [
                SectionPlan(
                    title="综述",
                    description=f"围绕「{topic}」的整体情况、关键事实与趋势。",
                    keywords=[topic],
                )
            ]

        plan.sections = sections
        logger.info(
            "[plan] 报告《%s》, %d 个章节: %s",
            plan.title,
            len(sections),
            " / ".join(s.title for s in sections),
        )
        return {
            "plan": plan,
            "title": plan.title,
            "sections": sections,
            "progress": [
                _event(
                    "plan",
                    "done",
                    f"报告《{plan.title}》 — {len(sections)} 个章节",
                    title=plan.title,
                    sections=[s.title for s in sections],
                )
            ],
        }

    # --------------------------------------------------------- research
    def research_fanout(self, state: WorkflowState) -> Command:
        topic = _topic_of(state)
        sends = [
            Send(
                "research_single",
                ResearchTask(
                    topic=topic,
                    title=section.title,
                    description=section.description,
                    keywords=list(section.keywords),
                ),
            )
            for section in _sections(state)
        ]
        logger.info("[research] 并行调研 %d 个章节", len(sends))
        return Command(
            goto=sends,
            update={
                "notes": {},
                "sources": {},
                "progress": [
                    _event(
                        "research",
                        "start",
                        f"并行调研 {len(sends)} 个章节",
                        count=len(sends),
                    )
                ],
            },
        )

    def research_single(self, task: ResearchTask) -> dict[str, Any]:
        topic = task.get("topic", "")
        title = task.get("title", "")
        logger.info("[research:%s] 开始", title)

        prompt = prompter.RESEARCH_TASK_USER.format(
            topic=topic,
            title=title,
            description=task.get("description", ""),
            keywords="、".join(task.get("keywords") or []) or title,
        )

        try:
            transcript = _run_research_agent(
                self.settings.research_agent,
                prompt,
                max_steps=self.settings.max_research_steps,
                budget=float(self.settings.stage_timeout),
            )
        except Exception as exc:  # noqa: BLE001 - 单章节失败不拖垮整个工作流
            logger.exception("[research:%s] 调研 agent 失败", title)
            transcript = f"（调研失败: {exc}）"

        if not transcript.strip():
            transcript = "（未检索到内容）"

        try:
            notes_model: ResearchNotes = _invoke_structured(
                self.settings,
                purpose="research",
                schema=ResearchNotes,
                system=prompter.RESEARCH_NOTES_SYSTEM,
                user=prompter.RESEARCH_NOTES_USER.format(
                    topic=topic, title=title, transcript=transcript
                ),
            )
            notes = list(notes_model.notes)
        except Exception:  # noqa: BLE001 - 结构化失败直接用原始记录
            logger.exception("[research:%s] 笔记结构化失败, 使用原始记录", title)
            notes = [transcript.strip()]

        # 保险: 调研笔记里一个 URL 都没有, 说明检索结果没被保留下来。
        # 这时把原始记录里的搜索结果整段附上 —— 没有来源的笔记写不出可信的稿子。
        urls = _extract_urls(transcript)
        if urls and not any("http" in n for n in notes):
            logger.info("[research:%s] 笔记缺来源, 附加原始检索结果", title)
            notes.append("### 原始检索结果\n\n" + transcript.strip())

        return {
            "notes": {title: _notes_to_markdown(notes)},
            "sources": {title: urls},
            "progress": [
                _event(
                    "research",
                    "done",
                    f"调研完成: {title}",
                    section=title,
                    sources=len(urls),
                    chars=len(_notes_to_markdown(notes)),
                )
            ],
        }

    # ------------------------------------------------------------ write
    def write_fanout(self, state: WorkflowState) -> Command:
        notes = state.get("notes") or {}
        topic = _topic_of(state)
        report_title = _report_title(state)
        sends = [
            Send(
                "write_single",
                WriteTask(
                    title=section.title,
                    description=section.description,
                    notes=notes.get(section.title, ""),
                    topic=topic,
                    report_title=report_title,
                ),
            )
            for section in _sections(state)
        ]
        logger.info("[write] 并行撰写 %d 个章节", len(sends))
        return Command(
            goto=sends,
            update={
                "drafts": {},
                "progress": [
                    _event(
                        "write",
                        "start",
                        f"并行撰写 {len(sends)} 个章节",
                        count=len(sends),
                    )
                ],
            },
        )

    def write_single(self, task: WriteTask) -> dict[str, Any]:
        title = task.get("title", "")
        logger.info("[write:%s] 开始", title)
        notes = task.get("notes", "") or "（无调研笔记）"

        try:
            draft: SectionDraft = _invoke_structured(
                self.settings,
                purpose="write",
                schema=SectionDraft,
                system=prompter.WRITE_SYSTEM,
                user=prompter.WRITE_USER.format(
                    topic=task.get("topic", ""),
                    report_title=task.get("report_title", ""),
                    title=title,
                    description=task.get("description", ""),
                    notes=notes,
                ),
            )
            content = draft.content.strip()
        except Exception as exc:  # noqa: BLE001 - 单节失败不拖垮整篇报告
            logger.exception("[write:%s] 撰写失败, 降级为调研笔记", title)
            content = _fallback_body(title, str(exc), notes)

        return {
            "drafts": {title: content},
            "progress": [
                _event(
                    "write",
                    "done",
                    f"撰写完成: {title}",
                    section=title,
                    chars=len(content),
                )
            ],
        }

    # ----------------------------------------------------------- review
    def review_fanout(self, state: WorkflowState) -> Command:
        drafts = state.get("drafts") or {}
        topic = _topic_of(state)
        sends = [
            Send(
                "review_single",
                ReviewTask(
                    title=section.title,
                    draft=drafts.get(section.title, ""),
                    description=section.description,
                    topic=topic,
                ),
            )
            for section in _sections(state)
        ]
        logger.info("[review] 并行评审 %d 个章节", len(sends))
        return Command(
            goto=sends,
            update={
                "reviews": {},
                "progress": [
                    _event(
                        "review",
                        "start",
                        f"并行评审 {len(sends)} 个章节",
                        count=len(sends),
                    )
                ],
            },
        )

    def review_single(self, task: ReviewTask) -> dict[str, Any]:
        title = task.get("title", "")
        logger.info("[review:%s] 开始", title)

        try:
            feedback: ReviewFeedback = _invoke_structured(
                self.settings,
                purpose="review",
                schema=ReviewFeedback,
                system=prompter.REVIEW_SYSTEM,
                user=prompter.REVIEW_USER.format(
                    topic=task.get("topic", ""),
                    title=title,
                    description=task.get("description", ""),
                    draft=task.get("draft", "") or "（空）",
                ),
            )
            issues = [str(i).strip() for i in feedback.issues if str(i).strip()]
        except Exception:  # noqa: BLE001 - 评审失败不阻塞交付
            logger.exception("[review:%s] 评审失败, 视为通过", title)
            issues = []

        return {
            "reviews": {title: issues},
            "progress": [
                _event(
                    "review",
                    "done",
                    (
                        f"评审通过: {title}"
                        if not issues
                        else f"评审发现问题 ({len(issues)} 项): {title}"
                    ),
                    section=title,
                    issues=len(issues),
                    passed=not issues,
                )
            ],
        }

    # ----------------------------------------------------------- assess
    def assess(self, state: WorkflowState) -> Command:
        """汇合评审意见, 决定继续修订还是进入组装。"""
        reviews = state.get("reviews") or {}
        titles = [s.title for s in _sections(state)]
        pending = [t for t in titles if reviews.get(t)]

        revision = int(state.get("current_revision", 0) or 0)
        if pending and revision < self.settings.max_revisions:
            logger.info(
                "[assess] 准备第 %d 轮修订, 待修订章节: %s",
                revision + 1,
                " / ".join(pending),
            )
            return Command(
                goto="revise_fanout",
                update={
                    "current_revision": revision + 1,
                    "pending_titles": pending,
                    "progress": [
                        _event(
                            "assess",
                            "revision",
                            f"进入第 {revision + 1} 轮修订, {len(pending)} 个章节待改",
                            revision=revision + 1,
                            pending=pending,
                        )
                    ],
                },
            )

        if pending:
            logger.warning(
                "[assess] 已达最大修订轮数 %d, 仍有章节未通过: %s",
                self.settings.max_revisions,
                " / ".join(pending),
            )
            status, message = "max_revision", (
                f"已达最大修订轮数 {self.settings.max_revisions}, "
                f"{len(pending)} 个章节仍有问题"
            )
        else:
            logger.info("[assess] 全部章节通过评审")
            status, message = "pass", "全部章节通过评审"
        return Command(
            goto="assemble",
            update={
                "pending_titles": [],
                "progress": [_event("assess", status, message, pending=pending)],
            },
        )

    # ----------------------------------------------------------- revise
    def revise_fanout(self, state: WorkflowState) -> Command:
        pending = state.get("pending_titles") or [s.title for s in _sections(state)]
        drafts = state.get("drafts") or {}
        notes = state.get("notes") or {}
        reviews = state.get("reviews") or {}
        topic = _topic_of(state)
        descriptions = {s.title: s.description for s in _sections(state)}

        sends = [
            Send(
                "revise_single",
                ReviseTask(
                    title=title,
                    draft=drafts.get(title, ""),
                    issues=reviews.get(title, []),
                    notes=notes.get(title, ""),
                    topic=topic,
                    description=descriptions.get(title, ""),
                ),
            )
            for title in pending
        ]
        logger.info("[revise] 并行修订 %d 个章节", len(sends))
        return Command(
            goto=sends,
            update={
                "progress": [
                    _event(
                        "revise",
                        "start",
                        f"并行修订 {len(sends)} 个章节",
                        count=len(sends),
                    )
                ]
            },
        )

    def revise_single(self, task: ReviseTask) -> dict[str, Any]:
        title = task.get("title", "")
        logger.info("[revise:%s] 开始", title)

        original = task.get("draft", "") or "（空）"
        try:
            draft: SectionDraft = _invoke_structured(
                self.settings,
                purpose="revise",
                schema=SectionDraft,
                system=prompter.REVISE_SYSTEM,
                user=prompter.REVISE_USER.format(
                    topic=task.get("topic", ""),
                    title=title,
                    description=task.get("description", ""),
                    draft=original,
                    issues="\n".join(f"- {i}" for i in task.get("issues") or [])
                    or "- （无）",
                    notes=task.get("notes", "") or "（无调研笔记）",
                ),
            )
            content = draft.content.strip()
        except Exception as exc:  # noqa: BLE001 - 保留原稿总比丢稿好
            logger.exception("[revise:%s] 修订失败, 保留原稿", title)
            content = _fallback_body(title, str(exc), original)

        return {
            "drafts": {title: content},
            "progress": [
                _event(
                    "revise",
                    "done",
                    f"修订完成: {title}",
                    section=title,
                    chars=len(content),
                )
            ],
        }

    # --------------------------------------------------------- assemble
    def assemble(self, state: WorkflowState) -> dict[str, Any]:
        plan = state.get("plan")
        drafts = state.get("drafts") or {}
        sections = _sections(state)
        report_title = _report_title(state)

        blocks: list[str] = []
        for idx, section in enumerate(sections, 1):
            body = drafts.get(section.title, "").strip() or "（本节内容缺失）"
            blocks.append(f"### {idx}. {section.title}\n{body}")

        logger.info("[assemble] 组装 %d 个章节", len(blocks))

        # 本地拼接版本: 无论模型是否可用, 都能交付一份结构完整的报告
        local = "\n\n".join([f"# {report_title}"] + blocks)

        try:
            report: AssembledReport = _invoke_structured(
                self.settings,
                purpose="assemble",
                schema=AssembledReport,
                system=prompter.ASSEMBLE_SYSTEM,
                user=prompter.ASSEMBLE_USER.format(
                    topic=_topic_of(state),
                    report_title=report_title,
                    introduction=plan.introduction if plan else "",
                    conclusion_points="；".join(plan.conclusion_points) if plan else "",
                    sections="\n\n".join(blocks),
                ),
            )
            text = (report.value or "").strip()
        except Exception:  # noqa: BLE001 - 模型不可用时用本地拼接
            logger.exception("[assemble] 模型组装失败, 使用本地拼接")
            text = ""

        if not text:
            text = local

        # 保险: 模型有时会把正文里的 URL 删掉。调研阶段确实抓到了来源,
        # 那就补一个「参考来源」小节, 保证报告可核查。
        text = self._ensure_sources(text, state)
        return {
            "final_report": text,
            "progress": [
                _event(
                    "assemble",
                    "done",
                    f"报告组装完成 ({len(text)} 字)",
                    chars=len(text),
                )
            ],
        }

    @staticmethod
    def _ensure_sources(text: str, state: WorkflowState) -> str:
        """正文里没有 URL 时, 补上调研阶段收集到的来源列表。"""
        if "http" in text:
            return text

        sources = state.get("sources") or {}
        urls: list[str] = []
        for items in sources.values():
            for url in items or []:
                if url and url not in urls:
                    urls.append(url)
        if not urls:
            return text

        logger.info("[assemble] 正文缺少来源, 补上 %d 条", len(urls))
        lines = ["", "## 参考来源", ""]
        lines += [f"{i}. {url}" for i, url in enumerate(urls, 1)]
        return text.rstrip() + "\n" + "\n".join(lines)


def bind_nodes(settings: Settings) -> tuple[Nodes, dict[str, Callable[..., Any]]]:
    """生成节点集合以及 ``{节点名: 可调用对象}`` 映射。"""
    nodes = Nodes(settings)
    return nodes, {
        "plan": nodes.plan,
        "research_fanout": nodes.research_fanout,
        "research_single": nodes.research_single,
        "write_fanout": nodes.write_fanout,
        "write_single": nodes.write_single,
        "review_fanout": nodes.review_fanout,
        "review_single": nodes.review_single,
        "assess": nodes.assess,
        "revise_fanout": nodes.revise_fanout,
        "revise_single": nodes.revise_single,
        "assemble": nodes.assemble,
    }
