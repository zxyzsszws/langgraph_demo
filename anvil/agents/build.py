"""``BuildAgent`` —— 全工具 agent（默认形态）。

权限: ``read`` / ``edit`` / ``write`` / ``bash``，工作区任意位置。

模式提示
--------

从 plan 切回 build 时，历史里还留着「You are in Plan mode」那条提示，
模型会以为限制仍然生效、拒绝改代码。

所以 build 也要发一条**撤销提示**，参考 opencode：

.. code-block:: text

    <system-reminder>
    You are NO LONGER in Plan mode. The previous Plan restrictions
    no longer apply. Any Plan mode instructions from earlier in this
    conversation are no longer active.
    </system-reminder>

同样放在 messages **末尾**，不影响缓存前缀。

为什么 build 也要发提示
-----------------------

一个会话可能在 build / plan 之间来回切换。每条提示都是**状态声明**，
不是「一次性设置」—— 模型只认最后读到的那条。
"""

from __future__ import annotations

from ..middleware.reminder import build_build_reminder
from ..tools import ALL_TOOL_NAMES
from .base import BaseAgent


class BuildAgent(BaseAgent):
    """全工具 agent。

    Example::

        from anvil.agents import BuildAgent

        agent = BuildAgent().create()
        result = agent.invoke({"messages": [{"role": "user", "content": "..."}]})
    """

    profile_name = "build"
    description = "全工具 agent, 可读写文件、执行命令"

    allowed_tools = ALL_TOOL_NAMES
    """全量工具都有权限。"""

    def reminder_builder(self) -> str:
        """撤销 plan 限制的提示。

        即使从没进过 plan 模式，发这条也无害 —— 它只是重申
        「当前没有 plan 限制」。保持**恒定输出**，不随状态变化。
        """
        return build_build_reminder()
