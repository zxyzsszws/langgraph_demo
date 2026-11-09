"""Workspace service -- named directories sessions can be bound to.

Why a workspace entity at all
=============================

Before this, ``ApiService.cwd`` was a single process-wide directory, so every
session ran against the same tree. A session did carry a ``cwd`` field, but
nothing used it: the agent took its tool root from the runner, not the
session. Workspaces make that per-session choice real and give it a name.

Why deleting a workspace keeps its sessions
===========================================

Destructive defaults are the wrong default. A user clicking "delete" on a
workspace means "detach this directory", not "throw away my conversations".
So deletion unbinds sessions (they fall back to the process cwd) and leaves
the sessions themselves untouched.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..store import SessionStore
from .errors import bad_request, not_found
from .models import SessionOut, WorkspaceOut


class WorkspaceService:
    """CRUD for workspaces, plus session binding."""

    def __init__(self, store: SessionStore) -> None:
        self.store = store

    # ---------------------------------------------------------------- 查询
    def list(self) -> list[WorkspaceOut]:
        """All workspaces, most recently updated first."""
        counts = self._session_counts()
        return [
            WorkspaceOut.from_info(w, counts.get(w.workspace_id, 0))
            for w in self.store.list_workspaces()
        ]

    def get(self, workspace_id: str) -> WorkspaceOut:
        ws = self.store.get_workspace(workspace_id)
        if ws is None:
            raise not_found(f"Workspace not found: {workspace_id}")
        count = len(self.store.sessions_in_workspace(workspace_id))
        return WorkspaceOut.from_info(ws, count)

    def _session_counts(self) -> dict[str, int]:
        """session count per workspace id.

        Counted in one pass rather than per workspace: the UI shows the list
        with counts, and N+1 queries on a list endpoint is how lists get slow.
        """
        counts: dict[str, int] = {}
        for s in self.store.list(limit=10_000, include_archived=True):
            if s.workspace_id:
                counts[s.workspace_id] = counts.get(s.workspace_id, 0) + 1
        return counts

    # ---------------------------------------------------------------- 增删
    def create(self, path: str, name: str = "") -> WorkspaceOut:
        """Register a directory as a workspace.

        The path is validated here so a typo fails immediately, at the moment
        the user can still see what they typed -- not on the first tool call,
        where the failure looks like "the agent cannot find my file".

        Raises:
            ApiError: empty path, missing path, or not a directory.
        """
        raw = (path or "").strip()
        if not raw:
            raise bad_request("path 不能为空")

        resolved = Path(raw).expanduser()
        try:
            resolved = resolved.resolve()
        except OSError as exc:
            raise bad_request(f"Invalid path: {raw} ({exc})") from exc

        if not resolved.exists():
            raise bad_request(f"路径不存在: {resolved}")
        if not resolved.is_dir():
            raise bad_request(f"不是目录: {resolved}")

        try:
            info = self.store.create_workspace(str(resolved), name=name.strip())
        except ValueError as exc:
            raise bad_request(str(exc)) from exc
        return WorkspaceOut.from_info(info, 0)

    def delete(self, workspace_id: str) -> None:
        """Delete a workspace **row** and unbind whatever is left.

        幂等: 删一个不存在的 id 不报错 —— UI 可能跟另一个标签页竞争。

        注意: 这个方法**不删会话**。级联删除在
        :meth:`anvil.api.service.ApiService.delete_workspace` 里做 ——
        因为它还要 evict 缓存里的 agent 实例, 那是存储层管不到的事。

        直接调这个方法只删工作区记录, 会话会被解绑 (workspace_id 置空)。
        """
        self.store.delete_workspace(workspace_id)

    def rename(self, workspace_id: str, name: str) -> WorkspaceOut:
        """Rename a workspace. The path stays put."""
        ws = self.store.get_workspace(workspace_id)
        if ws is None:
            raise not_found(f"Workspace not found: {workspace_id}")
        self.store.rename_workspace(workspace_id, name.strip())
        return self.get(workspace_id)

    # ---------------------------------------------------------------- 浏览
    #
    # Sessions are created *inside* a workspace and never move, so the UI no
    # longer needs "switch workspace on this session". It still needs a way to
    # pick a directory -- and a browser cannot read the real path of an
    # <input type=file> picker, so typing was the only option. That was the
    # worst of both worlds: easy to mistype, impossible to verify.
    # This endpoint lets the UI browse the filesystem instead.

    def browse(self, path: str = "") -> dict:
        """List sub-directories of ``path`` for a directory picker.

        Files are omitted on purpose: a workspace is always a directory, and
        listing files would only add noise to the picker.

        Returns:
            ``{"path", "parent", "entries": [{"name", "path"}], "roots": [...]}``

        Raises:
            ApiError: the path does not exist or is not a directory.
        """
        raw = (path or "").strip()

        if not raw:
            # No path yet: offer the drives (Windows) or / (POSIX).
            return {
                "path": "",
                "parent": None,
                "entries": [
                    # Path("C:\\").name is empty -- a nameless row is unusable
                    {"name": r.name or str(r), "path": str(r)}
                    for r in self._roots()
                ],
                "roots": [str(r) for r in self._roots()],
            }

        target = Path(raw).expanduser()
        try:
            target = target.resolve()
        except OSError as exc:
            raise bad_request(f"Invalid path: {raw} ({exc})") from exc
        if not target.exists():
            raise bad_request(f"路径不存在: {target}")
        if not target.is_dir():
            raise bad_request(f"不是目录: {target}")

        entries = []
        try:
            for child in sorted(
                target.iterdir(), key=lambda p: p.name.lower()
            ):
                # Skip hidden and noise directories: they are never workspaces
                # and would bury the real ones.
                if child.name.startswith((".", "$", "__")):
                    continue
                try:
                    if not child.is_dir():
                        continue
                except OSError:
                    continue  # permission denied on a single entry
                entries.append({"name": child.name, "path": str(child)})
        except PermissionError as exc:
            raise bad_request(f"没有权限读取: {target}") from exc

        parent = str(target.parent) if target.parent != target else None
        return {
            "path": str(target),
            "parent": parent,
            "entries": entries,
            "roots": [str(r) for r in self._roots()],
        }

    @staticmethod
    def _roots() -> list[Path]:
        """Top-level starting points: drives on Windows, ``/`` elsewhere."""
        if os.name == "nt":
            drives = []
            for letter in "CDEFGHIJKLMNOPQRSTUVWXYZAB":
                p = Path(f"{letter}:\\")
                try:
                    if p.exists():
                        drives.append(p)
                except OSError:
                    continue
            return drives
        return [Path("/")]


__all__ = ["WorkspaceService"]
