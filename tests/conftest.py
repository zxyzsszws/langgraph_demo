"""Shared test fixtures.

Why ``make_workspace`` exists
=============================

A session **must** belong to a workspace: the binding decides the tool root,
and a session without one has no idea where to read or write. Tests therefore
cannot create a bare session any more -- they create a workspace first.

Centralising it here keeps that constraint in one place instead of sprinkling
"create a workspace, then a session" across every test file.
"""

from __future__ import annotations

import pytest


@pytest.fixture()
def make_workspace(tmp_path):
    """Factory: create a workspace directory and register it.

    Returns:
        A callable ``(client, name="ws") -> workspace_id``.
    """

    def _make(client, name: str = "ws"):
        path = tmp_path / name
        path.mkdir(exist_ok=True)
        resp = client.post("/api/workspaces", json={"path": str(path), "name": name})
        assert resp.status_code == 201, resp.text
        return resp.json()["workspace_id"]

    return _make


@pytest.fixture()
def make_session(make_workspace):
    """Factory: create a workspace (if needed) and a session inside it.

    Returns:
        A callable ``(client, **session_fields) -> thread_id``.
    """

    def _make(client, workspace_id: str = "", **fields):
        ws = workspace_id or make_workspace(client)
        body = {"workspace_id": ws, **fields}
        resp = client.post("/api/sessions", json=body)
        assert resp.status_code == 201, resp.text
        return resp.json()["thread_id"]

    return _make
