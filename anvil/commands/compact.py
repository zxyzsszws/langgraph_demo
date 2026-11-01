"""``/compact`` —— 把长历史换成一页结构化摘要。

用法::

    /compact                  压缩当前会话
    /compact --keep 10        至少保留最近 10 条消息
    /compact --undo           撤销上次压缩, 历史恢复完整
    /compact --status         只看状态, 不压

为什么是手动命令而不是自动触发
==============================

opencode 在上下文接近上限时自动压缩。这里不做自动, 理由:

自动压缩会在用户不知情的情况下**改写模型看到的历史**。等模型做出一个
莫名其妙的判断时, 你已经想不起来"它其实没看见那段原始对话"。手动触发
让这一步始终是有意识的行为。

代价是用户可能忘记压, 然后在某轮撞上窗口上限。所以
``GET /compact`` 返回 ``needs_compaction``, 前端可以提示 ——
**提示**而不是替你压。

为什么摘要内容对用户可见
========================

摘要会替代一整段历史。如果用户看不到它, 压缩就变成了一次黑箱改写: 之后
模型说的话或许全基于一份漏了关键约束的摘要, 而用户还以为上下文完好。
所以 ``/compact`` 会把摘要原样打出来。
"""

from __future__ import annotations

from .base import CommandContext, CommandResult, SlashCommand


class CompactCommand(SlashCommand):
    """``/compact`` —— 压缩会话历史。"""

    name = "compact"
    description = "把会话历史压缩成结构化摘要 (可 --undo 撤销)"
    argument_hint = "[--keep N] [--undo] [--status]"

    async def execute(self, args: str, ctx: CommandContext) -> CommandResult:
        undo, status, keep = self._parse(args)

        if ctx.compactor is None:
            return CommandResult(
                message="当前环境不支持压缩 (没有可用的会话存储)。",
                success=False,
            )

        if not ctx.thread_id:
            return CommandResult(
                message="没有绑定会话, 无法压缩。在会话中运行 /compact。",
                success=False,
            )

        if undo:
            return self._undo(ctx)
        if status:
            return self._status(ctx)

        if keep is not None and keep < 1:
            return CommandResult(message="--keep 必须 >= 1", success=False)

        return await self._run(ctx, keep or 6)

    # ---------------------------------------------------------------- 子命令
    def _undo(self, ctx: CommandContext) -> CommandResult:
        ok = ctx.compactor.undo(ctx.thread_id)
        if not ok:
            return CommandResult(
                message="没有可撤销的压缩记录。",
                success=False,
            )
        return CommandResult(
            message="已撤销压缩, 上下文恢复完整历史。",
            data={"undo": True, "thread_id": ctx.thread_id},
        )

    def _status(self, ctx: CommandContext) -> CommandResult:
        state = ctx.compactor.store.get_compaction(ctx.thread_id) or {}
        budget = ctx.compactor.budget(ctx.thread_id)

        lines = [
            f"窗口: {budget.window:,} token",
            f"触发阈值: {budget.threshold_tokens:,}",
            f"保留尾部: {budget.keep_tokens:,}",
        ]
        if state.get("summary"):
            lines.insert(
                0,
                f"已压缩: 保留 {state.get('old_messages', '?')} 条之前的摘要, "
                f"省下 {state.get('tokens_before', 0) - state.get('tokens_after', 0):,} token",
            )
        else:
            lines.insert(0, "未压缩。")
        return CommandResult(
            message="\n".join(lines),
            data={"status": True, "compacted": bool(state.get("summary"))},
        )

    async def _run(self, ctx: CommandContext, keep: int) -> CommandResult:
        """真正执行压缩。

        历史从 store 现读 —— 不接受调用方传来的消息列表。多一个入口就
        多一处"传进来的历史和库里的不一致"的机会, 而压缩是按**下标**切
        历史的, 起点错一位就是错位替换。
        """
        import asyncio

        from ..compact.prompt import CompactionError

        try:
            raw = await self._raw_history(ctx)
        except Exception as exc:  # noqa: BLE001
            return CommandResult(
                message=f"读取历史失败: {type(exc).__name__}: {exc}",
                success=False,
            )

        try:
            result = await ctx.compactor.compact(ctx.thread_id, raw, keep_messages=keep)
        except CompactionError as exc:
            return CommandResult(
                message=f"压缩失败: {exc}",
                success=False,
                data={"error": str(exc), "kind": getattr(exc, "kind", "")},
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            return CommandResult(
                message=f"压缩失败: {type(exc).__name__}: {exc}",
                success=False,
            )

        saved = result.saved
        head = (
            f"已压缩: {result.old_messages} 条旧消息 → 摘要,"
            f" 保留最近 {result.kept_messages} 条"
        )
        if saved > 0:
            head += f", 省下约 {saved:,} token"
        elif saved < 0:
            # 摘要比原文还长 —— 通常是原文本身很短。值得说出来, 否则用户
            # 会以为压缩失败。
            head += f", 但摘要比原文多 {-saved:,} token (原文本身很短)"
        else:
            head += ", 体积基本不变"

        note = ""
        if result.incremental:
            note = "\n(在已有摘要上增量更新)"

        return CommandResult(
            message=f"{head}{note}\n\n{result.summary}",
            data=result.to_dict(),
        )

    async def _raw_history(self, ctx: CommandContext) -> list:
        """从存储读原始消息数组。"""
        store = ctx.compactor.store
        saver = await store.async_checkpointer()
        config = {"configurable": {"thread_id": ctx.thread_id}}
        try:
            checkpoint = await saver.aget_tuple(config)
        except Exception:  # noqa: BLE001
            return []
        if checkpoint is None:
            return []
        return list(
            (checkpoint.checkpoint or {}).get("channel_values", {}).get("messages", [])
        )

    # ---------------------------------------------------------------- 参数
    @staticmethod
    def _parse(args: str) -> tuple[bool, bool, int | None]:
        """解析参数。

        Returns:
            ``(undo, status, keep)``。
        """
        undo = False
        status = False
        keep: int | None = None

        tokens = args.split()
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in ("--undo", "-u"):
                undo = True
            elif tok in ("--status", "-s"):
                status = True
            elif tok in ("--keep", "-k") and i + 1 < len(tokens):
                try:
                    keep = int(tokens[i + 1])
                except ValueError:
                    pass
                i += 1
            elif tok.startswith("--keep="):
                try:
                    keep = int(tok.split("=", 1)[1])
                except ValueError:
                    pass
            i += 1

        return undo, status, keep


__all__ = ["CompactCommand"]
