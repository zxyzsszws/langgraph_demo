"""``/btw`` —— 旁路问答（side conversation）。

用法::

    /btw              打开旁路问答面板
    /btw --clear      清空这段问答（不动主对话）

为什么它是一个**占位**命令
==========================

真正的 btw 对话是**持续的多轮流式问答**, 而命令层（:class:`SlashCommand`）
的契约是「一次调用 → 一段文本」。把流式对话塞进这个契约里只会变成
一个畸形的特例, 而且 CLI 和 Web 两边的实现会分叉。

所以:

- **Web**: :func:`App.vue <anvil.desktop.web.src.App>` 在把输入发给
  ``/api/commands`` **之前**就拦下 ``/btw``, 打开面板。
- **CLI**: 这个命令返回一句提示, 指路到 Web UI。

保留这个类是为了让 ``/btw`` 出现在命令补全和 ``/help`` 里 —— 不被
发现的功能等于不存在。

为什么不复用主会话 agent
========================

btw 的 agent (:class:`~anvil.agents.btw.BtwAgent`) **一个工具都没有**。
用户问「这是什么意思」时不该触发一串文件读取 —— 那既慢又会在主会话
的历史里留下痕迹。消息落在 ``<主id>#btw`` 这个独立 checkpoint 线程,
主会话的 ``history()`` 读不到。
"""

from __future__ import annotations

from .base import CommandContext, CommandResult, SlashCommand


class BtwCommand(SlashCommand):
    """``/btw`` —— 旁路问答。"""

    name = "btw"
    description = "旁路问答：不调用工具、不进入主对话历史"
    argument_hint = "[--clear]"

    async def execute(self, args: str, ctx: CommandContext) -> CommandResult:
        if "--clear" in args or args.strip() == "-c":
            if not ctx.thread_id:
                return CommandResult(
                    message="没有绑定会话。",
                    success=False,
                )
            return CommandResult(
                message=(
                    f"旁路问答线程: {ctx.thread_id}#btw\n"
                    "在 Web UI 里运行 /btw --clear 可以清空它。"
                )
            )

        if not ctx.thread_id:
            return CommandResult(
                message="旁路问答需要绑定一个会话。先发一条消息, 再运行 /btw。",
                success=False,
            )

        return CommandResult(
            message=(
                "旁路问答在 Web UI 里使用: 运行 `python -m anvil server` 打开界面，\n"
                "输入 /btw 会打开侧边面板。\n\n"
                "它没有工具、不会读写文件，对话也不会进入主会话历史。"
            )
        )
