"""bash tool -- run shell commands in the current working directory.

Based on pi coding agent's bash tool:

    pi-coding-agent/dist/core/tools/bash.js
    pi-coding-agent/dist/core/tools/output-accumulator.js

Key design points (same as pi):

1. **Merges stdout and stderr** -- the model sees everything at once.
2. **Keeps the tail** -- truncation preserves the **last** N lines/bytes
   rather than the head. (Diagnostics for a failing command usually sit
   at the end.)
3. **Spills to disk on truncation** -- the full output is written to a
   temp file and its path appears in the result.
4. **A non-zero exit code is not an exception** -- it is returned with
   the exit code noted so the model can judge. Only timeouts/aborts
   raise.
5. **Optional timeout** -- no default limit; pass ``timeout`` (seconds).
6. **Cross-platform shell resolution** -- Git Bash on Windows, /bin/bash
   on Unix.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from ._common import resolve_path, tool_root
from langchain_core.tools import tool

#: Output truncation thresholds: line count or byte count, first hit wins
DEFAULT_MAX_LINES = 2000
DEFAULT_MAX_BYTES = 50 * 1024

#: Prefix for the temp file that holds full output after truncation
TEMP_FILE_PREFIX = "anvil-bash"


# --------------------------------------------------------------------------
# Shell resolution
# --------------------------------------------------------------------------
def find_bash() -> str | None:
    """Locate a usable bash executable.

    On Windows prefer Git Bash (bundled with Git), otherwise fall back to
    whatever ``bash`` is on PATH.
    """
    if sys.platform == "win32":
        candidates = [
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files\Git\usr\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
        ]
        for c in candidates:
            if Path(c).exists():
                return c
    return shutil.which("bash")


def bash_is_git_bash() -> bool:
    """True when the executable is Git Bash, not the WSL bash."""
    b = find_bash()
    return bool(b and "system32" not in b.lower())


def _shell_argv(command: str) -> list[str]:
    """Build the subprocess argv.

    On Windows this is ``bash -c <command>``. If only the WSL ``bash.exe``
    (``C:\\Windows\\System32\\bash.exe``), which expects the command on
    stdin, so fall back to PowerShell instead.
    """
    bash = find_bash()

    if bash and "system32" not in bash.lower():
        return [bash, "-c", command]

    # Fallback: PowerShell
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if pwsh:
        return [pwsh, "-NoProfile", "-Command", command]

    return ["cmd", "/c", command]


def quote_path(path: str) -> str:
    """Turn a path into a string the shell parses correctly.

    Backslashes in Windows paths act as escapes in bash
    (``C:\\Users`` becomes ``CUsers``), so convert to forward slashes
    and quote. Git Bash accepts the ``C:/Users/...`` form.
    """
    # Backslashes to forward slashes, then escape quotes the shell
    # would otherwise treat as syntax
    safe = path.replace("\\", "/").replace('"', '\\"')
    return f'"{safe}"'


def _to_posix(path: Path) -> str:
    """Windows path -> the POSIX form Git Bash understands.

    ``C:\\Users\\foo`` becomes ``/c/Users/foo``.
    """
    s = str(path).replace("\\", "/")
    if len(s) > 1 and s[1] == ":":
        return "/" + s[0].lower() + s[2:]
    return s


def _build_env() -> dict[str, str]:
    """Build the subprocess environment.

    Notes:
    - ``PYTHONIOENCODING=utf-8`` -- keeps non-ASCII output from being
      mangled.
    - Put the current Python environment's ``Scripts`` directory first on
      PATH. Otherwise ``python`` inside Git Bash resolves to the
      WindowsApps store stub, which fails immediately with exit code 49
      (observed in practice).
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"

    scripts_dir = Path(sys.executable).parent
    if scripts_dir.is_dir():
        path_key = "PATH" if "PATH" in env else "Path"
        current = env.get(path_key, "")
        env[path_key] = f"{scripts_dir}{os.pathsep}{current}" if current else str(scripts_dir)

    return env


# --------------------------------------------------------------------------
# Output accumulation and truncation
# --------------------------------------------------------------------------
def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _truncate_tail(text: str, max_lines: int = DEFAULT_MAX_LINES, max_bytes: int = DEFAULT_MAX_BYTES) -> tuple[str, bool, int]:
    """Keep the tail of the output.

    Returns ``(text, truncated, total_lines)``.
    """
    total_lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    truncated = False

    # Truncate by line count first
    lines = text.split("\n")
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
        text = "\n".join(lines)
        truncated = True

    # Then by byte count
    encoded = text.encode("utf-8")
    if len(encoded) > max_bytes:
        text = encoded[-max_bytes:].decode("utf-8", errors="ignore")
        truncated = True

    return text, truncated, total_lines


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the whole process tree after a timeout.

    Killing only the parent is not enough -- ``bash -c "sleep 30"`` forks a
    child that outlives the parent and keeps the stdout pipe open, so the
    caller waits forever.

    On Windows ``taskkill /T`` only reaches direct descendants and is
    unreliable for processes bash re-forks, so PowerShell is used to
    enumerate descendants recursively and kill them one by one.
    """
    if proc.poll() is not None:
        return

    if sys.platform == "win32":
        _kill_tree_windows(proc.pid)
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass

    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass

    # Note: do NOT close(proc.stdout) here.
    # close() needs a file lock while the reader thread is blocked in
    # read(), so it waits until the pipe really closes -- measured to hang
    # for 28s. reader.join(timeout=3) below is the fallback instead.


def _kill_tree_windows(root_pid: int) -> None:
    """Windows: enumerate descendants recursively and kill them all."""
    try:
        script = (
            "$root = {pid};"
            "$all = Get-CimInstance Win32_Process;"
            "$kids = @{{}};"
            "foreach ($p in $all) {{"
            "  if ($kids.ContainsKey($p.ParentProcessId)) {{ $kids[$p.ParentProcessId] += $p.ProcessId }}"
            "  else {{ $kids[$p.ParentProcessId] = @($p.ProcessId) }}"
            "}};"
            "$queue = @($root); $victims = @();"
            "while ($queue.Count -gt 0) {{"
            "  $cur = $queue[0]; $queue = @($queue | Select-Object -Skip 1);"
            "  if ($kids.ContainsKey($cur)) {{"
            "    foreach ($k in $kids[$cur]) {{ $victims += $k; $queue += $k }}"
            "  }}"
            "}};"
            "foreach ($v in $victims) {{ Stop-Process -Id $v -Force -ErrorAction SilentlyContinue }}"
        ).format(pid=root_pid)
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            shell=False,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        pass

    # Fallback: taskkill /T at least kills direct descendants
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(root_pid)],
            capture_output=True,
            shell=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass


# --------------------------------------------------------------------------
# The tool
# --------------------------------------------------------------------------
@tool
def bash(
    command: str,
    timeout: int | None = None,
    cwd: str | None = None,
) -> str:
    """Run a shell command and return its stdout and stderr.

    Runs in the current working directory. stdout and stderr are merged.

    - Long output **keeps the tail** and spills the full text to a temp
      file whose path is included in the result.
    - A non-zero exit code is not an error; the result ends with
      ``Command exited with code N``.
    - Destructive commands (``rm -rf /``, disk formatting, ...) are the
      caller's responsibility.

    Args:
        command: Shell command to run.
        timeout: Timeout in seconds. Omit for no limit.
        cwd: Working directory (relative or absolute). Defaults to the
            current directory.
    """
    if not command or not command.strip():
        raise ValueError("command must not be empty.")

    if timeout is not None:
        if not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("timeout must be a positive number of seconds.")
        timeout = float(timeout)

    argv = _shell_argv(command)

    # Working directory
    work_dir = None
    if cwd:
        work_dir = resolve_path(cwd)
        if not work_dir.is_dir():
            raise ValueError(f"Working directory does not exist: {cwd}")
    else:
        # Without cwd, use the tool root (consistent with read/write)
        work_dir = tool_root()
        if not work_dir.is_dir():
            work_dir = None

    # Merge stdout / stderr
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            shell=False,
            cwd=str(work_dir) if work_dir else None,
            env=_build_env(),
            # On Unix give the child its own session so the whole group can
            # be killed at once
            start_new_session=(sys.platform != "win32"),
        )
    except FileNotFoundError:
        raise ValueError(f"Could not find a shell: {argv[0]}") from None

    # Read the pipe on a separate thread so a full pipe cannot deadlock the
    # child
    chunks: list[bytes] = []
    stop = threading.Event()

    def _reader() -> None:
        assert proc.stdout is not None
        try:
            while not stop.is_set():
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        except (ValueError, OSError):
            # Pipe was closed; this is a normal exit
            pass

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()

    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)

    # Wait at most 1.5s for the reader thread.
    # After a timeout, leftover children may still hold the pipe's write
    # end, leaving the reader blocked in read(). Do not wait forever, and
    # do not close the pipe either -- that waits on a file lock and was
    # measured to hang for 28s. Give up at the deadline; whatever was
    # already read is still usable.
    reader.join(timeout=1.5)
    stop.set()

    full = _decode(b"".join(chunks))
    text, truncated, total_lines = _truncate_tail(full)

    if timed_out:
        status = f"Command timed out after {timeout:g} seconds"
        if truncated:
            status += (
                f"\n[showing the last {DEFAULT_MAX_LINES} lines of "
                f"{total_lines}]"
            )
        return f"{text}\n\n{status}" if text else status

    result = text if text else "(no output)"

    if truncated:
        # Spill the full output to disk
        try:
            fd, path = tempfile.mkstemp(prefix=TEMP_FILE_PREFIX, suffix=".log")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(full)
            result += (
                f"\n\n[Output truncated; showing the last "
                f"{DEFAULT_MAX_LINES} lines / "
                f"{DEFAULT_MAX_BYTES // 1024}KB of {total_lines} lines. "
                f"Full output: {path}]"
            )
        except OSError:
            result += f"\n\n[Output truncated; {total_lines} lines total]"

    if proc.returncode != 0:
        result += f"\n\nCommand exited with code {proc.returncode}"

    return result


__all__ = ["bash", "DEFAULT_MAX_LINES", "DEFAULT_MAX_BYTES", "find_bash"]
