"""read tool -- read file contents, or list a directory.

Supports ranged reads (offset / limit). Large files are truncated by line
count or byte count so a single file can never flood the context.

Passing a directory lists its entries -- there is no separate ``list_dir``
tool, and a read-only agent (only ``read`` available) must still be able
to inspect the directory structure.
"""

from __future__ import annotations

from langchain_core.tools import tool

from ._common import read_text, resolve_path

#: Truncation thresholds: line count or byte count, whichever hits first
DEFAULT_MAX_LINES = 2000
DEFAULT_MAX_BYTES = 50 * 1024

#: Max entries shown when listing a directory
MAX_DIR_ENTRIES = 500


def _list_dir(abs_path) -> str:
    """List directory contents. Directories first, then sorted by name."""
    try:
        entries = sorted(
            abs_path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
        )
    except OSError as exc:
        raise ValueError(f"Cannot read directory {abs_path}: {exc}") from exc

    if not entries:
        return "(empty directory)"

    shown = entries[:MAX_DIR_ENTRIES]
    lines = []
    for entry in shown:
        try:
            is_dir = entry.is_dir()
        except OSError:
            is_dir = False
        lines.append(f"{entry.name}/" if is_dir else entry.name)

    out = "\n".join(lines)
    if len(entries) > MAX_DIR_ENTRIES:
        out += f"\n\n[{len(entries) - MAX_DIR_ENTRIES} more entries not shown]"
    return out


@tool
def read(
    path: str,
    offset: int | None = None,
    limit: int | None = None,
) -> str:
    """Read file contents; pass a directory to list its entries.

    Text files are returned with line numbers. Large files are truncated
    (2000 lines or 50KB by default, whichever comes first); use ``offset`` /
    ``limit`` to read them in chunks.

    Args:
        path: File or directory path (relative or absolute).
        offset: Starting line number (1-based).
        limit: Maximum number of lines to read.
    """
    abs_path = resolve_path(path)

    if not abs_path.exists():
        raise ValueError(f"File does not exist: {path}")

    # Directory -> list contents (there is no separate list_dir tool)
    if abs_path.is_dir():
        return _list_dir(abs_path)

    content = read_text(abs_path)

    lines = content.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    total = len(lines)
    start = max(1, offset or 1)
    end = min(total, (offset or 1) + (limit or DEFAULT_MAX_LINES) - 1)

    if start > total:
        raise ValueError(
            f"offset {start} is beyond end of file ({total} lines total)."
        )

    out = "\n".join(f"{i:>6}\t{lines[i - 1]}" for i in range(start, end + 1))

    # Byte truncation
    encoded = out.encode("utf-8")
    if len(encoded) > DEFAULT_MAX_BYTES:
        out = encoded[:DEFAULT_MAX_BYTES].decode("utf-8", errors="ignore")
        out += f"\n\n[Output truncated; file has {total} lines total]"

    # Hint that more remains
    if end < total:
        out += (
            f"\n\n[{total - end} more lines; continue with offset={end + 1}]"
        )

    return out


__all__ = ["read", "DEFAULT_MAX_LINES", "DEFAULT_MAX_BYTES", "MAX_DIR_ENTRIES"]
