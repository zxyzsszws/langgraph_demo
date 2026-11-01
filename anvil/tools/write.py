"""write tool -- create or overwrite a file.

Use only for new files or a full rewrite; use ``edit`` for targeted changes.
"""

from __future__ import annotations

from langchain_core.tools import tool

from ._common import lock_for, resolve_path, write_text


@tool
def write(path: str, content: str) -> str:
    """Write a file: create it if missing, overwrite it if present.
    Parent directories are created automatically.

    Use only for new files or a full rewrite; use ``edit`` for targeted
    changes.

    Args:
        path: File path (relative or absolute).
        content: Full file contents.
    """
    abs_path = resolve_path(path)

    with lock_for(abs_path):
        try:
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            write_text(abs_path, content)
        except OSError as exc:
            raise ValueError(f"Write failed: {exc}") from None

    return f"Successfully wrote to {path}"


__all__ = ["write"]
