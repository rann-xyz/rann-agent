"""Workspace path-join behaviour: absolute paths are accepted only inside the workspace."""

from __future__ import annotations

import pytest

from rann_agent.core.security import WorkspaceSecurity


class TestSafeJoin:
    def test_relative_path(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        assert (
            WorkspaceSecurity.safe_join(workspace, "sub/file.txt")
            == (workspace / "sub/file.txt").resolve()
        )

    def test_absolute_path_inside_workspace_is_allowed(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        target = workspace / "notes.txt"
        assert WorkspaceSecurity.safe_join(workspace, str(target)) == target.resolve()

    def test_absolute_path_outside_workspace_is_rejected(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        with pytest.raises(ValueError, match="Absolute path outside workspace"):
            WorkspaceSecurity.safe_join(workspace, "/etc/passwd")

    def test_traversal_is_rejected(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        with pytest.raises(ValueError, match="Path traversal"):
            WorkspaceSecurity.safe_join(workspace, "../escape.txt")

    def test_existence_check_accepts_absolute_inside(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        target = workspace / "exists.txt"
        target.write_text("x")

        path, exists = WorkspaceSecurity.safe_join_with_existence_check(
            workspace, str(target), must_exist=True
        )
        assert path == target.resolve()
        assert exists is True
