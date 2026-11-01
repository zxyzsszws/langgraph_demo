"""``/btw`` —— 旁路问答（side conversation）。

设计取向：**除了权限，什么都不改**。

btw 的 agent 就是 :class:`~anvil.agents.build.BuildAgent` 本身，只有两处
不同：

1. **``allowed_tools = ()``** —— 护栏拒绝一切工具调用（fail-closed）。
2. **一条 ``<system-reminder>`` 消息** —— 告诉模型"这一轮没有工具，
   直接回答就好"。

system prompt、tools 声明、AGENTS.md、技能段、preamble —— 全部与主
会话**逐字节相同**。

为什么不动 system prompt
========================

改动 system prompt 是最容易想到、也是代价最大的做法。它有三个问题：

1. **缓存前缀失配**。provider 按 ``system + tools`` 整体前缀索引缓存
   （见 ``docs/prompt-cache.md``）。改 system 就等于另起一条缓存链 ——
   而 btw 和主会话是交替使用的，每次切换都要重新处理整段前缀。

2. **改动会蔓延**。让 prompt 感知"无工具"意味着 ``build_sections`` 要
   多一个开关、``BaseAgent`` 要多两个类属性，然后每个新 agent 都得
   想一遍"我要不要关掉它们"。这类开关会一直长下去。

3. **本来就不需要**。``<tools>`` 段列出全部工具声明这件事，对无权限的
   agent 并没有害处 —— 有害的是模型**不知道**自己没权限。而这件事
   一条消息就能说清。

所以这里把「能不能调」和「知不知道能不能调」分开：

- 能不能调 → 护栏（唯一执行点）
- 知不知道 → reminder 消息

reminder 为什么放在 messages 里而不是 system prompt
==================================================

沿用与 build/plan 模式提示相同的策略（``anvil/middleware/reminder.py``）：
模式提示也是追加到**消息末尾**，不是塞进 system prompt。

两个理由都成立：

- 追加消息只污染 ``messages`` 段，``system`` 前缀仍可复用 —— 命中率
  比改 system 高一档。
- system prompt 的字节稳定性是硬约束（见 ``AGENTS.md``）。任何"按 agent
  形状改变 system"的机制都会让这条约束无法审计。

与模式提示的差别
================

模式提示是**随状态迁移**注入一次（``set_mode`` 时写、下一次 ``send``
消费并落盘），因为它描述的是"模式变了"这件事。

btw 的提示是**每一轮都要有** —— 它是无状态的，不存在"上一次已经告诉过
模型"这回事。让模型多轮之后忘掉"我没有工具"，它就会重新开始试。

所以 ``BtwAgent.reminder()`` 每次返回同一条文本，由调用方放进**第一条**
user 消息里（见 ``MessageService.btw``）。同一内容在同一线程里重复出现
是浪费，但只出现一次又不够 —— 折中的做法是：**只在每次 btw 会话的
开头注入一次**，因为它是不变的前提而不是可变的状态。

（实测：一段 btw 会话里模型调用 2-4 次，重复注入会把这 40 tokens 乘以
次数。而这个前提在整个线程生命周期内都不变，一次足够。）
"""

from __future__ import annotations

from .build import BuildAgent


#: 旁路问答的提示正文。
#:
#: 措辞刻意区分了**能力**与**意图**：「no tools are available」是陈述
#: 事实，「do not attempt」是要求行为。只给前者，模型会礼貌地问用户
#: 要不要读文件；只给后者，模型会不知道自己为什么被拒。
BTW_NOTE = (
    "This is a side conversation. No tools are available here, so answer "
    "directly from what you already know and keep it brief. Do not attempt "
    "to call any tool — if a request genuinely needs file access or command "
    "execution, say so plainly instead of guessing."
)


def btw_thread_id(thread_id: str) -> str:
    """由主会话 ID 派生 btw 线程 ID。

    Args:
        thread_id: 主会话 ID。空/None 时返回 ``"btw"``。

    Returns:
        ``<thread_id>#btw``。

    用 ``#`` 而不是 ``-btw``：``#`` 不是合法会话 ID 字符，一眼能看出这是
    派生的子线程，也永远不会和真实会话撞名。用 ``-btw`` 会让它看起来
    像另一个普通会话 —— 而会话列表里查不到它，会造成困惑。
    """
    base = (thread_id or "").strip()
    return f"{base}#btw" if base else "btw"


class BtwAgent(BuildAgent):
    """旁路问答的 agent。

    继承 :class:`BuildAgent` —— **只覆盖权限**，其余一切照旧。

    为什么不继承 :class:`~anvil.agents.base.BaseAgent` 再逐个设属性：
    那样每加一个 agent 级开关（加载技能、加载上下文、preamble……）都得
    在 btw 里再想一遍要不要关。继承 build 意味着"和主会话完全一样，
    除了工具"这个语义是**默认**的，而不是靠一堆属性碰巧对齐。

    Example::

        from anvil.agents import BtwAgent

        agent = BtwAgent()
        print(agent.reminder())
    """

    profile_name = "btw"
    description = "旁路问答：不调用工具，不写入主会话历史"

    #: 一个工具都不给。
    #:
    #: 必须是空**元组**而不是 ``None`` —— 护栏把空集合解释为「全部拒绝」,
    #: 而 ``None`` 在历史实现里曾表示「不限制」。这里是 fail-closed 的
    #: 唯一防线, 不能依赖调用方记得传参。
    allowed_tools = ()

    #: 不发模式提示 —— btw 没有"模式"的概念。
    #:
    #: build/plan 的模式提示描述的是「当前模式允许做什么」，而 btw 只有
    #: 一种状态。发一条"你在 Build 模式"反而是噪音 —— 用户不在那个模式
    #: 里，他只是在问一句题外话。
    reminder_builder = None

    def reminder(self) -> str | None:
        """返回本轮应该附带的提示消息。

        Returns:
            一条 ``<system-reminder>`` 包裹的文本，每次调用内容相同。

        用与模式提示相同的包裹格式（:func:`anvil.middleware.reminder._wrap`），
        这样 ``MessageService.history()`` 能按同一规则跳过它 —— 否则
        用户会在主对话和 btw 面板里都看到这些内部提示。
        """
        from ..middleware.reminder import _wrap

        return _wrap(BTW_NOTE)
