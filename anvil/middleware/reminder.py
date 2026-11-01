"""模式提示 (system-reminder) —— 参考 opencode 的实现。

核心思路
========

模式的差别**不写进 system prompt**, 而是作为一条消息**追加到 messages 末尾**。

.. code-block:: text

    [0] system message      ← 恒定, 两种模式完全相同
    [1] tool declarations   ← 恒定
    [2..n] 历史消息          ← 重用
    [n+1] 模式提示 ← 追加在这里

为什么这样做
------------

provider 的 prompt cache 是**前缀式**的::

    tools → system → messages

只要改动发生在**末尾**, 前面的前缀全部命中。

实测 (``anvil/docs/probes/`` 同类验证, 61 条消息)::

    基线(热)        cached=1024 (84.8%)
    末尾加提示       cached=1024 (83.2%)   ← 前缀完整命中
    末尾加提示(热)   cached=1024 (83.2%)

对比把模式写进 system prompt: 那样会级联失效
system 之后的一切 (含全部 messages)。

好处
----

1. **缓存零成本切换** —— build / plan 共用同一条缓存链
2. **提示可以带动态内容** —— 例如计划目录的**绝对路径**,
   写进 system prompt 会让 prompt 随 `$HOME` 变化, 恒定段就没意义了
3. **语义正确** —— 「现在处于什么模式」本来就是会变的状态,
   不该混进「你是谁」的说明里

切回 build 时必须发一条**撤销提示**
-----------------------------------

模型读到历史里「You are in Plan mode」会一直认为自己在 plan 模式。
所以切回 build 要显式撤销, 否则旧提示还在上下文里起作用。

参考 opencode 的做法::

    <system-reminder>
    You are NO LONGER in Plan mode. The previous Plan restrictions
    no longer apply. Any Plan mode instructions from earlier in this
    conversation are no longer active.
    </system-reminder>

追加由谁做
==========

**既不是 ``with_reminder``, 也不是中间件** —— 而是
:meth:`anvil.api.messages.MessageService.set_mode`, 由下一次 ``send`` 拼进
消息并落盘。

规则: **只在模式真正切换时, 注入一条。**

为什么不是每条消息都注入
------------------------

曾经的做法是无条件追加, 理由是"提示本身无害, 多发几条只是重申状态"。
实测推翻了这个判断 (会话 20261029-30b0, 50 条消息)::

    12 条提醒 ≈ 912 tokens
    system prompt = 1343 tokens
    → 提醒占全部 token 的 68%

而且那 12 条**全是同一条** "You are NO LONGER in Plan mode" ——
那个会话从没进过 plan 模式。一次 agent 回合模型会被调用十几次,
提示跟着走完整个回合, 单次对话就能留下好几条。

比浪费 token 更麻烦的是语义: 历史里堆着互相矛盾的声明
(plan / 不是 plan / plan ...), 模型只能靠"最后一条优先"猜现在是什么
模式。猜错就会在 plan 下改代码, 或在 build 下拒绝改代码。

为什么不在中间件里做
--------------------

``wrap_model_call`` 每次模型调用都会跑一遍, 它看不到"这次是不是已经发过
了" —— 除非把提示落盘。而落盘就是写 checkpoint, 与其在中间件里做那件
事, 不如在「切换模式」这个唯一的入口做一次。

本模块只负责**构造**和**识别**提示文本, 不决定什么时候注入。
"""

from __future__ import annotations

from pathlib import Path


#: 模式提示的标签名。用 XML 包裹, 与 system prompt 的段落风格一致。
PLAN_REMINDER_TAG = "system-reminder"


def _wrap(body: str) -> str:
    """把正文包成 ``<system-reminder>`` 块。"""
    nl = chr(10)
    return f"<{PLAN_REMINDER_TAG}>{nl}{body.strip()}{nl}</{PLAN_REMINDER_TAG}>"


def build_plan_reminder(plan_dir: str | Path) -> str:
    """生成「进入 plan 模式」的提示。

    Args:
        plan_dir: 计划文件的唯一允许写入目录。

    Returns:
        一句 ``<system-reminder>`` 文本。

    .. note::

       提示里写的是**绝对路径** —— 模型需要知道具体写哪儿。
       正因为放在 messages 末尾 (而非 system prompt),
       这个路径变化才不影响缓存。
    """
    resolved = str(Path(plan_dir).expanduser().resolve()).replace("\\", "/")

    body = f"""You are in Plan mode. Discuss the plan with the user directly in the conversation.
Do not create or update plan files unless the user explicitly asks you to; when they do, write them only in:
{resolved}

Do not modify any other files or ask a subagent to do so.

You remain in Plan mode until the user switches agents. If the user asks you to implement changes, do not do so. Tell them they need to switch agents."""
    return _wrap(body)


def build_build_reminder() -> str:
    """生成「退出 plan 模式」的提示。

    切回 build 时必须发 —— 否则历史里的 plan 提示仍然生效,
    模型会拒绝改代码。

    Returns:
        一句 ``<system-reminder>`` 文本。
    """
    body = """You are NO LONGER in Plan mode. The previous Plan restrictions no longer apply. Any Plan mode instructions from earlier in this conversation are no longer active."""
    return _wrap(body)


def is_reminder(text: str) -> bool:
    """判断一段文本是不是模式提示 (用于过滤/诊断)。"""
    return text.lstrip().startswith(f"<{PLAN_REMINDER_TAG}>")


def reminder_kind(text: str | None) -> str | None:
    """判断一段提示属于哪种模式。

    Returns:
        ``"plan"`` / ``"build"``, 不是提示或无法判断时返回 ``None``。
    """
    if not text or not is_reminder(text):
        return None
    return "build" if "NO LONGER" in text else "plan"


__all__ = [
    "PLAN_REMINDER_TAG",
    "build_build_reminder",
    "build_plan_reminder",
    "is_reminder",
    "reminder_kind",
]
