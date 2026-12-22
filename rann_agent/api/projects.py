"""
Project API Router for RANN Agent

Provides:
- Create projects
- List user projects
- Get project details
- Update project metadata
- Delete projects

All operations require authentication and enforce ownership.
"""

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

import structlog
from fastapi import APIRouter, Body, Depends, HTTPException

from rann_agent.auth.router import AuthUser, require_auth
from rann_agent.storage.database import Database

logger = structlog.get_logger()

router = APIRouter(prefix="/api", tags=["projects"])

WORKSPACES_ROOT = Path(
    os.environ.get("RANN_WORKSPACE_ROOT", str(Path.home() / ".rann-agent" / "workspaces"))
).expanduser()


def generate_project_id() -> str:
    """Generate server-side project ID."""
    import secrets

    return f"proj_{secrets.token_urlsafe(16)}"


def get_project_workspace(project_id: str) -> str:
    """Get the workspace path for a project."""
    return str(WORKSPACES_ROOT / project_id)


def _require_owned_project(conn, project_id: str, user_id: str):
    """Return the project row if it exists and is owned by ``user_id``."""
    project = conn.execute(
        "SELECT id, owner_id, workspace_path FROM projects WHERE id = ?", (project_id,)
    ).fetchone()

    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if project["owner_id"] != user_id:
        raise HTTPException(status_code=403, detail="Access denied")

    return project


@router.post("/projects")
async def create_project(
    name: Annotated[str, Body(..., embed=True, min_length=1, max_length=120)],
    user: AuthUser = Depends(require_auth),
):
    """Create a new project owned by the authenticated user."""
    db = Database()
    now = datetime.now(timezone.utc).isoformat()

    project_id = generate_project_id()
    workspace = get_project_workspace(project_id)

    try:
        # Create workspace directory
        Path(workspace).mkdir(parents=True, exist_ok=True)

        # Create project record
        conn = db._get_conn()
        conn.execute(
            """INSERT INTO projects
               (id, owner_id, name, workspace_path, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (project_id, user.id, name, workspace, now, now),
        )
        conn.commit()
        conn.close()

        logger.info("project_created", user_id=user.id, project_id=project_id)

        return {
            "id": project_id,
            "name": name,
            "workspace": workspace,
            "created_at": now,
            "updated_at": now,
        }

    except Exception as e:
        logger.error("project_create_error", error=str(e))
        raise HTTPException(status_code=500, detail="Failed to create project")


@router.get("/projects")
async def list_projects(user: AuthUser = Depends(require_auth)):
    """List all projects owned by the authenticated user."""
    db = Database()

    conn = db._get_conn()
    projects = conn.execute(
        "SELECT id, name, created_at, updated_at FROM projects WHERE owner_id = ? ORDER BY created_at DESC",
        (user.id,),
    ).fetchall()
    conn.close()

    return [
        {
            "id": p["id"],
            "name": p["name"],
            "created_at": p["created_at"],
            "updated_at": p["updated_at"],
        }
        for p in projects
    ]


@router.get("/projects/{project_id}")
async def get_project(project_id: str, user: AuthUser = Depends(require_auth)):
    """Get project details if owned by the authenticated user."""
    db = Database()
    conn = db._get_conn()
    _require_owned_project(conn, project_id, user.id)
    project = conn.execute(
        "SELECT id, name, owner_id, created_at, updated_at FROM projects WHERE id = ?",
        (project_id,),
    ).fetchone()
    conn.close()

    return {
        "id": project["id"],
        "name": project["name"],
        "created_at": project["created_at"],
        "updated_at": project["updated_at"],
    }


@router.patch("/projects/{project_id}")
async def update_project(
    project_id: str,
    name: str | None = Body(default=None, embed=True, min_length=1, max_length=120),
    user: AuthUser = Depends(require_auth),
):
    """Update project metadata (owner only)."""
    db = Database()

    conn = db._get_conn()
    _require_owned_project(conn, project_id, user.id)

    if name:
        conn.execute(
            "UPDATE projects SET name = ?, updated_at = ? WHERE id = ?",
            (name, datetime.now(timezone.utc).isoformat(), project_id),
        )
        conn.commit()

    conn.close()
    return {"success": True}


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str, user: AuthUser = Depends(require_auth)):
    """Delete a project and its workspace contents (owner only)."""
    db = Database()

    conn = db._get_conn()
    project = _require_owned_project(conn, project_id, user.id)

    # Delete project record
    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    conn.commit()
    conn.close()

    # Remove the workspace directory (only if it is inside the managed root)
    try:
        workspace = Path(project["workspace_path"]).resolve()
        if workspace.is_dir() and WORKSPACES_ROOT.resolve() in workspace.parents:
            import shutil

            shutil.rmtree(workspace, ignore_errors=True)
    except OSError:
        pass

    return {"success": True, "message": "Project deleted"}
