"""``BaseAgent`` —— 两个 agent 的公共构造逻辑。

公共的部分:

- **模型** —— 同一个 LLM 工厂, 同一个模型
- **system prompt** —— **同一个** prompt (逐字节恒定, 缓存友好)
- **中间件** —— 观测 + 护栏
- **配置** —— ``anvil.config.Settings``
- **API 层工具声明** —— **同一套** (这一点很关键, 见下)

唯一的差别是 :attr:`BaseAgent.allowed_tools` —— 护栏允许调用的工具。

三层「工具」的区别
==================

.. code-block:: text

    层          字段                     作用
    --------------------------------  ------------------------------
    prompt      ``build_prompt()``       永远列全量工具 (缓存恒定)
    API 绑定     ``api_tools``            永远绑定全量工具 (缓存共享)
    执行许可     ``allowed_tools``        真正的差别在这里 (护栏拦截)

.. warning::

   **为什么 API 层不能裁工具?**

   实测数据 (``anvil/docs/probes/_tools_cache_order.py``)::

       全工具 (热)        cached=2560 (93.6%)
       换成子集           cached= 128 ( 5.1%)   <- 几乎全灭
       换回全工具         cached=2560 (93.6%)

   provider 内部的缓存前缀顺序是 ``tools -> system -> messages``。
   所以 ``tools`` 在 ``messages`` **之前** —— 只改 tools, 它后面
   全部 messages 的缓存都会失效。

   也就是说, 「build 绑 4 个工具、plan 绑 1 个工具」这种设计
   **每次切换都要把 messages 重算一遍**, 且损失随对话变长而恶化。

   正确做法: 两个 agent 绑**完全相同**的工具, 靠护栏限制实际能调什么。
   实测切换代价从 1124 tokens 降到 160 tokens (见
   ``_probes/_same_tools_plan.py``)。

   代价是只读模式下模型偶尔会照着 prompt 去调写工具、被护栏拒绝。
   但那是**一次性 18 tokens**, 而裁工具是**每次切换 1124 tokens**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from langchain.agents import create_agent
from langchain_core.tools import BaseTool

from ..config import Settings, create_chat_model
from ..middleware import default_middleware, reset_context_cache
from ..context import build_system_prompt
from ..tools import ALL_TOOLS


@dataclass(frozen=True)
class AgentProfile:
    """一个 agent 形态的描述。"""

    name: str
    """标识名, 如 ``"build"`` / ``"plan"``。"""

    description: str
    """一句话说明。"""

    allowed_tools: tuple[str, ...] = field(default_factory=tuple)
    """护栏允许调用的工具名 (真正的权限边界)。"""

    api_tools: tuple[str, ...] = field(default_factory=tuple)
    """API 层声明的工具名 (所有 agent 都相同)。"""

    writable_dirs: tuple[str, ...] = field(default_factory=tuple)
    """额外允许写入的目录 (工作区之外)。空 = 只能写工作区。"""


class BaseAgent:
    """Agent 构造基类。

    子类只需声明 :attr:`allowed_tools` (和可选的 :attr:`profile_name` /
    :attr:`description`), 剩下的模型 / prompt / 中间件全都从这里继承。
    """

    #: 护栏允许调用的工具名。子类覆盖 —— **这是两个 agent 唯一的差别**。
    #:
    #: 空值 = **什么都不能调** (fail-closed)。
    #:
    #: 不是「不限制」—— 因为这是唯一的权限防线 (API 层绑全量工具,
    #: 见模块文档), 空值若意味着「不限制」, 那么忘声明 `allowed_tools`
    #: 的子类会静默变成全权限, 这是真发生过的风险。
    allowed_tools: Sequence[str] = ()

    #: ``edit`` / ``write`` 额外允许写入的目录 (工作区之外)。
    #:
    #: plan 模式下写入权只开给计划目录 —— 参考 opencode:
    #: 允许写计划文件, 但不得改其它任何文件。
    writable_dirs: tuple[Path, ...] = ()

    #: 模式提示生成器。子类覆盖为**方法**, 或赋一个可调用对象。
    #:
    #: 返回 ``None`` 表示不发提示 (如 build 默认状态)。
    #:
    #: **提示走 messages 末尾, 不进 system prompt** —— 这样模式切换
    #: 不影响 prompt cache 前缀。详见 ``anvil/middleware/reminder.py``。
    reminder_builder: Callable[[], str | None] | None = None

    #: API 层绑定的工具。**所有 agent 都相同**, 不要覆盖。
    #:
    #: 覆盖它会让 prompt cache 失效 (tools 位于 messages 之前),
    #: 详见模块文档。
    api_tools: Sequence[BaseTool] = tuple(ALL_TOOLS)

    #: 标识名。
    profile_name: str = "base"

    #: 一句话说明。
    description: str = ""

    #: system prompt 里是否加载项目上下文 (AGENTS.md 等)。
    load_context: bool = True

    #: system prompt 里是否加载技能段。
    #:
    #: ``btw`` 关掉它: 技能段的意义是"告诉我该用哪个技能去干活", 而 btw
    #: 没有工具, 加载了也用不上, 只会诱导模型去 ``read`` 一个它读不到的文件。
    load_skills: bool = True

    #: 是否告诉模型"本次没有可用工具"。
    #:
    #: 默认 ``False`` —— 多出这一段会改变 prompt 字节, 破坏缓存。
    #: 只有 ``allowed_tools`` 为空的 agent 才该打开。
    #: 覆盖 system prompt 的 preamble。``None`` 用默认值。
    preamble: str | None = None

    #: 单次运行的递归上限 (LangGraph 的 ``recursion_limit``)。
    recursion_limit: int = 50

    def __init__(
        self,
        settings: Settings | None = None,
        include_context: bool = False,
        cwd: str | None = None,
        full_context: bool = False,
        checkpoint: Any = None,
    ) -> None:
        """构造。

        Args:
            settings: 运行配置。默认新建一份。
            include_context: 是否挂上 ``dump_context`` 中间件
                (打印每次模型请求的完整上下文, 调试用)。
            cwd: 工作目录。默认当前目录。
            full_context: 是否**不截断**任何内容 (完整工具 schema +
                完整消息正文)。
            checkpoint: 压缩摘要的提供者 (无参回调, 返回摘要文本)。
                给了就每次模型调用都注入 ``<conversation-checkpoint>``。
                用回调而不是字符串: 会话可能再压一次, 而 agent 实例是
                缓存的 —— 传死字符串的话它会一直注入旧摘要。
        """
        self.settings = settings or Settings()
        self.include_context = include_context
        self.full_context = full_context
        self.cwd = cwd
        self.checkpoint = checkpoint

        # 工具根目录**不在这里改**。
        #
        # 曾经在构造函数里 ``set_tool_root(cwd)``, 但那是进程级全局状态:
        # 构造第二个 agent 就会把第一个 agent 的工具根目录改掉。Web 服务
        # 里多个会话同时活着 (各自绑不同 workspace) 时, 这会变成静默的
        # 跨会话读写错目录。改成 :meth:`tool_scope` 显式圈定作用域,
        # 由调用方在**执行**时包一层。

    # ---------------------------------------------------------------- profile
    @property
    def profile(self) -> AgentProfile:
        """当前形态的描述。"""
        return AgentProfile(
            name=self.profile_name,
            description=self.description,
            allowed_tools=tuple(self.allowed_tools),
            api_tools=tuple(getattr(t, "name", "") for t in self.api_tools),
            writable_dirs=tuple(str(p) for p in self.resolved_writable_dirs()),
        )

    @property
    def tool_names(self) -> list[str]:
        """护栏允许的工具名。"""
        return list(self.allowed_tools)

    def resolved_writable_dirs(self) -> tuple[Path, ...]:
        """展开 ``~`` 后的可写目录列表。"""
        return tuple(Path(p).expanduser().resolve() for p in self.writable_dirs)

    # ---------------------------------------------------------------- 模式提示
    def reminder(self) -> str | None:
        """本 agent 的模式提示文本。没有就返回 ``None``。"""
        builder = self.reminder_builder
        if builder is None:
            return None
        # 子类可以把它写成方法 (bound method) 或赋成普通可调用对象
        return builder()

    def with_reminder(self, input_data: Any) -> Any:
        """原样返回输入。

        模式提示**不在这里**追加, 也不在中间件里 —— 它在
        :meth:`anvil.api.messages.MessageService.set_mode` 时准备好, 由下一次
        ``send()`` 拼进消息并落盘。

        为什么不在中间件: ``wrap_model_call`` 每次模型调用都会跑一遍
        (一次用户提问可能十几次), 除非把提示落盘, 否则它判断不出"这次
        是不是已经发过了"。而落盘是写 checkpoint —— 与其在中间件里做那件
        事, 不如在「切换模式」这个唯一的入口做一次。

        保留本方法是为了让 ``invoke`` / ``ainvoke`` 的调用路径不变。
        """
        return input_data

    # ---------------------------------------------------------------- prompt
    def build_prompt(self):
        """构造 system prompt。

        **始终用全量工具** —— 与本 agent 的权限无关。
        这样 build / plan 的 prompt 逐字节相同, 共用缓存条目。

        ``anvil.context.build_system_prompt`` 内部的 ``stable_tool_names()``
        已经保证这一点, 这里只是不把任何工具集传进去。

        ``load_subagents`` **必须**保持默认 (``True``) —— 父 agent 需要
        持续知道有哪些子代理可派。关掉它, ``subagent`` 工具就成了
        一个模型不知道怎么用的盲盒。
        """
        return build_system_prompt(
            cwd=self.cwd,
            load_context=self.load_context,
            load_skills=self.load_skills,
        )

    # ---------------------------------------------------------------- model
    def build_model(self):
        """造模型。"""
        return create_chat_model(self.settings, purpose="chat")

    # ---------------------------------------------------------------- create
    def tool_scope(self):
        """Scope the file tools to this agent's ``cwd``.

        Use as a context manager around execution::

            with agent.tool_scope():
                await graph.astream(...)

        Why not set it in ``__init__``: the tool root is per-context state,
        and several agents with different workspaces may exist at once.
        Setting it at construction time made the *last* agent win, so an
        earlier session would read and write inside a later session's
        workspace.
        """
        from ..tools._common import use_tool_root

        return use_tool_root(self.cwd)

    def create(self, **kwargs: Any):
        """造出真正的 LangChain agent。

        Args:
            **kwargs: 透传给 ``create_agent`` (如 ``checkpointer``)。

        Returns:
            ``CompiledStateGraph``。
        """
        prompt = self.build_prompt()

        # 清掉上一个 agent 留下的 system prompt 缓存, 避免重复打印
        reset_context_cache()

        options: dict[str, Any] = {
            "model": self.build_model(),
            # 引擎层绑全量工具 —— 请求字节恒定, 缓存才能共享
            "tools": list(self.api_tools),
            "system_prompt": prompt.text,
            "middleware": default_middleware(
                include_context=self.include_context,
                # 权限边界只在这里体现。
                #
                # 注意**不是** ``set(...) or None`` —— 空集合必须真的表示
                # 「一个也不允许」, 否则忘了声明 allowed_tools 的子类
                # 会 fail-open 变成全权限。
                allowed_tools=set(self.allowed_tools),
                full_context=self.full_context,
                writable_dirs=self.resolved_writable_dirs(),
                checkpoint=self.checkpoint,
                # 模式提示**不**在这里注入。
                #
                # 它在 MessageService.set_mode() 时准备好, 由下一次 send()
                # 拼进消息并落盘 —— 于是整个会话里只有模式真正切换的那一次
                # 会多出一条, 而不是每次模型调用都多一条。
                #
                # 放中间件里做不到: 中间件每次 wrap_model_call 都会跑一遍
                # (一次提问十几次), 除非落盘否则判断不出"这次是不是已经
                # 发过了"。而落盘又需要写 checkpoint —— 与其在中间件里做
                # 那件事, 不如在切换模式这个唯一的入口做。
            ),
            # 工具异常兜给模型, 不让整轮崩。
            # 这里不靠 `tool_node` —— `create_agent` 不接这个参数。
            # 改在中间件最内层捕 (见 guard 的 _safe_call)。
        }
        options.update(kwargs)
        return create_agent(**options)

    def invoke(self, input: Any, **kwargs: Any):
        """跑一次 agent, 自动带上 ``recursion_limit`` 和模式提示。"""
        config = dict(kwargs.pop("config", None) or {})
        config.setdefault("recursion_limit", self.recursion_limit)
        return self.create().invoke(
            self.with_reminder(input), config=config, **kwargs
        )

    async def ainvoke(self, input: Any, **kwargs: Any):
        """异步跑一次 agent, 自动带上 ``recursion_limit`` 和模式提示。"""
        config = dict(kwargs.pop("config", None) or {})
        config.setdefault("recursion_limit", self.recursion_limit)
        agent = self.create()
        return await agent.ainvoke(
            self.with_reminder(input), config=config, **kwargs
        )

    # ---------------------------------------------------------------- 诊断
    def describe(self) -> str:
        """一句话描述这个 agent (给日志/帮助用)。"""
        names = ", ".join(self.allowed_tools) or "(none)"
        return f"{self.profile_name}: {self.description} [allowed: {names}]"

    def check_prompt_invariant(self) -> bool:
        """自查: 本 agent 的 prompt 是否与全量工具的 prompt 相同。"""
        from ..context import build_system_prompt as _build

        return self.build_prompt().text == _build(
            cwd=self.cwd, load_context=self.load_context
        ).text

    def check_api_tools_invariant(self, other: "BaseAgent | None" = None) -> bool:
        """自查: 本 agent 的 API 工具声明是否与另一个 agent 相同。

        这是**缓存护栏** —— 有人给某个 agent 单独裁 ``api_tools``
        时会立刻发现 (那样每次切换都要重算全部 messages 缓存)。
        """
        if other is None:
            from .build import BuildAgent

            other = BuildAgent()
        mine = [getattr(t, "name", "") for t in self.api_tools]
        theirs = [getattr(t, "name", "") for t in other.api_tools]
        return mine == theirs

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.describe()}>"
