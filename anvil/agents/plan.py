"""``PlanAgent`` —— 计划模式。

参考 opencode 的实现方式重构：

.. code-block:: text

    能力           build    plan
    --------------------------------
    读文件          ✅       ✅
    写计划目录       ✅       ✅（仅 ~/.anvil/plan）
    改其它文件       ✅       ❌
    执行 bash       ✅       ❌
    联网搜索/抓取     ✅       ✅（只读，不动项目）

三层机制
--------

1. **模式提示** —— 一句 ``<system-reminder>`` 追加到 messages **末尾**，
   不是写进 system prompt。这样切换模式不影响 prompt cache 前缀。

2. **护栏白名单** —— ``allowed_tools`` 去掉 ``bash``，
   但**保留** ``edit`` / ``write``。
   为什么保留：计划要能保存成文件。

3. **可写目录** —— ``writable_dirs`` 只开计划目录。
   ``write`` 落到别处会被护栏拦下。

为什么能写 ``write`` 却改不了代码
---------------------------------

护栏分两层判断：

.. code-block:: text

    allowed_tools  ->  write 在允许列表里   ✅ 放行到下一层
    writable_dirs  ->  路径在 ~/.anvil/plan  ✅ 允许
                    ->  路径在别处            ❌ 拒绝

所以模型拿着 ``write`` 也越不出计划目录。

与旧实现的差别
--------------

旧版 plan agent 的 ``allowed_tools = ("read",)``，**完全不能写**。
结果是模型给出计划后无法落盘，只能把内容留在对话里。

新版允许写计划目录，与 opencode 行为一致。
"""

from __future__ import annotations

from pathlib import Path

from ..middleware.reminder import build_plan_reminder
from .base import BaseAgent


def default_plan_dir() -> Path:
    """默认计划目录：``~/.anvil/plan``。

    与会话库 (``~/.anvil/sessions.db``) 同一个 home，
    一处管理所有 anvil 状态。``ANVIL_HOME`` 可覆盖。
    """
    from ..store import anvil_home

    return anvil_home() / "plan"


class PlanAgent(BaseAgent):
    """计划模式 agent —— 只读 + 可写计划目录。

    Example::

        from anvil.agents import PlanAgent

        agent = PlanAgent()
        result = agent.invoke({"messages": [{"role": "user", "content": "..."}]})
        # 模式提示会自动追加到消息末尾
    """

    profile_name = "plan"
    description = "计划模式, 只读项目, 只能把计划写到指定目录"

    #: 允许 read/edit/write 与联网工具，**不含 bash** ——
    #: bash 能绕过目录限制（`echo > /etc/x`）。
    #:
    #: 联网工具（web_search / fetch_url）**是允许的** —— 做计划经常需要
    #: 查外部资料（库的当前版本、某个 API 的现状），而这两个工具是
    #: 只读的：既不改本地文件，也不执行命令，不破坏「plan 不动项目」
    #: 的语义。
    #:
    #: ``subagent`` **是允许的** —— 做计划前的调研是最典型的「可独立
    #: 派活」场景（多个主题并行查资料）。安全边界在**子代理自己的**
    #: ``tools`` 白名单上：定义里没写 ``bash`` 的子代理就碰不到 bash，
    #: 与父 agent 的权限无关。
    allowed_tools = (
        "read",
        "edit",
        "write",
        "web_search",
        "fetch_url",
        "subagent",
    )

    def __init__(
        self,
        settings=None,
        include_context: bool = False,
        cwd: str | None = None,
        full_context: bool = False,
        plan_dir: str | Path | None = None,
        checkpoint=None,
    ) -> None:
        """构造。

        Args:
            plan_dir: 计划目录。默认 ``~/.anvil/plan``。
            checkpoint: 压缩摘要提供者, 透传给基类。
        """
        self.plan_dir = Path(plan_dir).expanduser().resolve() if plan_dir else default_plan_dir()
        super().__init__(
            settings=settings,
            include_context=include_context,
            cwd=cwd,
            full_context=full_context,
            checkpoint=checkpoint,
        )

    @property
    def writable_dirs(self) -> tuple[Path, ...]:
        """只有计划目录可写。"""
        return (self.plan_dir,)

    def reminder_builder(self) -> str:
        """进入 plan 模式的提示。"""
        return build_plan_reminder(self.plan_dir)

    def ensure_plan_dir(self) -> Path:
        """确保计划目录存在。"""
        self.plan_dir.mkdir(parents=True, exist_ok=True)
        return self.plan_dir
