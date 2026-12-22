"""
Terminal Sessions API Router

Provides:
- Create terminal sessions
- List terminal sessions
- Close terminal sessions

All operations go through TerminalSessionManager (not direct Docker).
Every endpoint verifies project ownership before doing anything.
"""

import structlog
from fastapi import APIRouter, Depends, HTTPException

from rann_agent.auth.router import AuthUser, require_auth
from rann_agent.storage.database import Database
from rann_agent.web.websocket_terminal import terminal_manager

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/api", tags=["terminal"])


def _get_owned_project(project_id: str, user_id: str):
    """Fetch a project and verify it is owned by ``user_id``.

    Raises 404 when the project does not exist and 403 when it belongs to
    someone else.
    """
    db = Database()
    project = (
        db._get_conn()
        .execute("SELECT id, owner_id FROM projects WHERE id = ?", (project_id,))
        .fetchone()
    )

    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if project["owner_id"] != user_id:
        raise HTTPException(status_code=403, detail="Access denied")
    return project


@router.post("/projects/{project_id}/terminal/sessions")
async def create_terminal_session(
    project_id: str,
    user: AuthUser = Depends(require_auth),
):
    """Create a new terminal session for a project."""
    _get_owned_project(project_id, user.id)

    try:
        session = await terminal_manager.create_session(
            user_id=user.id,
            project_id=project_id,
            container_id=None,  # resolved from the project sandbox when the WebSocket attaches
        )
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))

    logger.info(
        "terminal_session_created", user_id=user.id, project_id=project_id, session_id=session.id
    )

    return {
        "id": session.id,
        "project_id": project_id,
        "status": session.status.value,
        "cols": session.cols,
        "rows": session.rows,
        "created_at": session.created_at.isoformat(),
    }


@router.get("/projects/{project_id}/terminal/sessions")
async def list_terminal_sessions(
    project_id: str,
    user: AuthUser = Depends(require_auth),
):
    """List terminal sessions for a project owned by the authenticated user."""
    _get_owned_project(project_id, user.id)

    sessions = terminal_manager.list_sessions(project_id=project_id)

    return [
        {
            "id": s.id,
            "user_id": s.user_id,
            "project_id": s.project_id,
            "status": s.status.value,
            "cols": s.cols,
            "rows": s.rows,
            "created_at": s.created_at.isoformat(),
            "last_activity": s.last_activity.isoformat(),
        }
        for s in sessions
    ]


@router.delete("/projects/{project_id}/terminal/sessions/{session_id}")
async def close_terminal_session(
    project_id: str,
    session_id: str,
    user: AuthUser = Depends(require_auth),
):
    """Close a terminal session."""
    _get_owned_project(project_id, user.id)

    session = await terminal_manager.get_session(session_id)

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    if session.project_id != project_id:
        raise HTTPException(status_code=404, detail="Session not found")

    if session.user_id != user.id:
        raise HTTPException(status_code=403, detail="Access denied")

    await terminal_manager.remove_session(session_id)

    logger.info("terminal_session_closed", user_id=user.id, session_id=session_id)

    return {"success": True, "message": "Session closed"}
