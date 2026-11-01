"""Security guard middleware.

Blocks three classes of dangerous operation:

- **Unauthorized tools** -- a tool this agent did not bind is refused
- **bash commands** -- a dangerous pattern (removing root, formatting,
  powering off, ...) is refused
- **File paths** -- anything outside the workspace is refused

Key mechanism: ``wrap_tool_call`` returns without calling the handler, so
the tool never runs. A ``ToolMessage`` goes back to the model telling it
the call was rejected so it can try another approach.

It lives in its own module so the guard can be reused -- any agent needs
it attached.

.. warning::

   **The tool allowlist is not optional.**

   The ``<tools>`` section produced by ``anvil.context`` is **constant**
   (for prompt caching), so a plan agent's system prompt also lists
   ``edit`` / ``write`` / ``bash``. The model will very likely try to
   call them.

   LangGraph **loops forever** on a call to an **unbound** tool
   (measured: the model was invoked 6+ times without converging)
   because the tool node has nothing to dispatch to.

   So there has to be an explicit interception that returns a readable
   ToolMessage and steers the model to a permitted tool.
"""

from __future__ import annotations

import re
from pathlib import Path

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage


#: Dangerous bash command patterns
DANGEROUS_PATTERNS = [
    r"rm\s+(-[rf]+\s+)*(/|~|\*)",  # rm -rf /
    r":\(\)\s*\{.*\};\s*:",           # fork bomb
    r"mkfs",                        # format a filesystem
    r"dd\s+if=.*of=/dev/",          # raw write to a device
    r">\s*/dev/sd[a-z]",            # write to a raw disk
    r"shutdown|reboot|halt",        # power off / reboot
]

#: Tools guarded by path restrictions
_PATH_TOOLS = {"read", "edit", "write"}

#: Write tools (honor the writable_dirs allowlist)
_WRITE_TOOLS = {"edit", "write"}

#: Root directories the tools may touch
WORKSPACE = Path.cwd().resolve()


def _reject(request: ToolCallRequest, reason: str) -> ToolMessage:
    """Build a "rejected" ToolMessage."""
    name = request.tool_call.get("name")
    print(f"  [guard] blocked: {reason}")
    return ToolMessage(
        content=f"Blocked by security policy: {reason}",
        tool_call_id=request.tool_call.get("id", "unknown"),
        name=name,
    )


def _check_command(command: str) -> str | None:
    """Return a reason when the command matches a dangerous pattern."""
    for pattern in DANGEROUS_PATTERNS:
        if re.search(pattern, command, re.IGNORECASE):
            return f"Command contains a dangerous operation ({pattern}): {command}"
    return None


def _check_path(raw: str) -> str | None:
    """Return a reason when the path escapes the workspace."""
    target = Path(raw)
    if not target.is_absolute():
        target = WORKSPACE / target
    try:
        target = target.resolve()
    except OSError:
        return f"Cannot resolve path: {raw}"
    if not (target == WORKSPACE or WORKSPACE in target.parents):
        return f"Path is outside the workspace: {raw}"
    return None


class GuardMiddleware(AgentMiddleware):
    """Security guard middleware.

    Implements **both the sync and async paths** -- ``wrap_tool_call`` and
    ``awrap_tool_call``.

    Why not the ``@wrap_tool_call`` decorator:
        The decorator only supports **one** direction (a sync function only
        covers ``invoke``; an async function only covers ``ainvoke``). anvil
        needs both -- the CLI uses ``invoke``, while ``/init``'s exploration
        phase uses ``ainvoke``. Implementing only one side makes the other
        raise ``NotImplementedError: ... implementation of wrap_tool_call is
        not available``.
    """

    def __init__(
        self,
        allowed_tools: set[str] | None = None,
        writable_dirs: tuple[Path, ...] = (),
    ) -> None:
        """Constructor.

        Args:
            allowed_tools: Set of tool names that may be called. ``None``
                means unrestricted.
            writable_dirs: Directories the write tools (``edit`` /
                ``write``) may **additionally** write to.

                Background: in read-only mode the model can still call
                ``write`` to persist a plan into a designated directory.
                Such directories usually sit outside the workspace
                (e.g. ``~/.anvil/plan``) and would otherwise be rejected
                by ``_check_path``.

                This can only narrow, never widen: paths inside the
                workspace are already writable; these are exceptions
                outside it.
        """
        super().__init__()
        self.allowed_tools = allowed_tools
        self.writable_dirs = tuple(p.resolve() for p in writable_dirs)

    # ---------------------------------------------------------------- Checks
    def _check_write_dir(self, raw: str) -> bool:
        """Whether the path falls under one of the writable directories."""
        target = Path(raw)
        if not target.is_absolute():
            target = WORKSPACE / target
        try:
            target = target.resolve()
        except OSError:
            return False
        for allowed in self.writable_dirs:
            if target == allowed or allowed in target.parents:
                return True
        return False

    def _check(self, request: ToolCallRequest) -> str | None:
        """Return a rejection reason, or None when the call is allowed."""
        name = request.tool_call.get("name")
        args = request.tool_call.get("args") or {}

        # --- Tool allowlist (must come first) ---
        if self.allowed_tools is not None and name not in self.allowed_tools:
            available = ", ".join(sorted(self.allowed_tools))
            if available:
                return (
                    f"Tool {name!r} is not available in this agent. "
                    f"Available tools: {available}."
                )
            return f"This agent exposes no tools, so {name!r} cannot be called."

        if name == "bash":
            reason = _check_command(str(args.get("command", "")))
            if reason:
                return reason

        if name in _PATH_TOOLS:
            raw_path = str(args.get("path", ""))
            # Write tools: allowlisted writable dirs are permitted
            # (reads remain confined to the workspace)
            if name in _WRITE_TOOLS and self._check_write_dir(raw_path):
                return None
            reason = _check_path(raw_path)
            if reason:
                return reason

        return None

    # ---------------------------------------------------------------- Sync
    # ---------------------------------------------------------------- Errors
    @staticmethod
    def _error_message(exc: Exception) -> str:
        """Turn a tool exception into text the model can read.

        A tool's ``ValueError`` is **intentional** -- facts like "file does
        not exist" or "oldText matched several times" are exactly what the
        model needs in order to correct itself. Pass them back instead of
        letting the whole agent fail.

        Unexpected exceptions keep their type name, which helps debugging
        -- the message alone cannot tell a deliberate tool error from a
        bug in the code.
        """
        message = str(exc).strip()
        if isinstance(exc, (ValueError, FileNotFoundError, PermissionError)):
            return (
                f"Tool error: {message}" if message else "Tool error (no details)"
            )
        return f"Internal tool error ({type(exc).__name__}): {message}"

    def _tool_message(self, request: ToolCallRequest, content: str) -> ToolMessage:
        """Build a ToolMessage addressed back to the model."""
        return ToolMessage(
            content=content,
            tool_call_id=request.tool_call.get("id", "unknown"),
            name=request.tool_call.get("name"),
        )

    # ---------------------------------------------------------------- Sync
    def wrap_tool_call(self, request: ToolCallRequest, handler):
        """Synchronous path."""
        reason = self._check(request)
        if reason:
            return _reject(request, reason)
        try:
            return handler(request)
        except Exception as exc:  # noqa: BLE001 - tool errors must go back to the model
            print(f"  [guard] tool exception: {type(exc).__name__}: {exc}")
            return self._tool_message(request, self._error_message(exc))

    # ---------------------------------------------------------------- Async
    async def awrap_tool_call(self, request: ToolCallRequest, handler):
        """Asynchronous path."""
        reason = self._check(request)
        if reason:
            return _reject(request, reason)
        try:
            return await handler(request)
        except Exception as exc:  # noqa: BLE001 - tool errors must go back to the model
            print(f"  [guard] tool exception: {type(exc).__name__}: {exc}")
            return self._tool_message(request, self._error_message(exc))


def make_guard(
    allowed_tools: set[str] | None = None,
    writable_dirs: tuple[Path, ...] = (),
) -> GuardMiddleware:
    """Build a guard middleware.

    Args:
        allowed_tools: Set of tool names that may be called. ``None``
            means unrestricted (right for an all-tools agent). Supplying
            a set permits only those -- this is how a read-only agent is
            built: even if the model follows the system prompt and calls
            ``write``, the call is rejected.
        writable_dirs: Extra directories (outside the workspace) that
            ``edit`` / ``write`` may write to. In plan mode, for example,
            only the plan directory is allowed.

    Returns:
        A ``GuardMiddleware`` that works on **both** the sync and async
        paths (``invoke`` and ``ainvoke``).
    """
    return GuardMiddleware(allowed_tools=allowed_tools, writable_dirs=writable_dirs)


#: Default guard -- unrestricted tool set (right for an all-tools agent)
guard = make_guard()
"""Default guard with an unrestricted tool set."""
