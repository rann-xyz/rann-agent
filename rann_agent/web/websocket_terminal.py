"""
Real PTY Terminal Implementation for RANN Agent.

Architecture:
    Browser -> WebSocket -> FastAPI -> TerminalSessionManager -> Docker exec -> Container PTY -> Shell

SECURITY:
- The shell always runs inside the project's Docker sandbox container.
- If the Docker sandbox is unavailable the connection is refused (fail closed).
- Only the project owner may open a terminal.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

import structlog
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from rann_agent.storage.database import Database

logger = structlog.get_logger(__name__)


class TerminalStatus(str, Enum):
    """Terminal session lifecycle states."""

    CREATED = "created"  # Resource allocated, no WebSocket
    ATTACHED = "attached"  # WebSocket connected and active
    DETACHED = "detached"  # WebSocket disconnected, PTY alive
    CLOSED = "closed"  # Session terminated
    FAILED = "failed"  # Error state


class TerminalMessage:
    """WebSocket message types."""

    INPUT = "input"
    OUTPUT = "output"
    STDOUT = "stdout"
    STDERR = "stderr"
    EXIT = "exit"
    ERROR = "error"
    PING = "ping"
    PONG = "pong"
    RESIZE = "resize"
    STATUS = "status"


# Configuration
MAX_MESSAGE_BYTES = int(os.environ.get("TERMINAL_MAX_MESSAGE_BYTES", "1048576"))
MAX_SESSIONS_PER_USER = int(os.environ.get("TERMINAL_MAX_SESSIONS_PER_USER", "5"))
MAX_SESSIONS_PER_PROJECT = int(os.environ.get("TERMINAL_MAX_SESSIONS_PER_PROJECT", "2"))
IDLE_TIMEOUT = int(os.environ.get("TERMINAL_IDLE_TIMEOUT", "3600"))
DETACHED_TIMEOUT = int(os.environ.get("TERMINAL_DETACHED_TIMEOUT", "300"))


@dataclass
class TerminalSession:
    """Active terminal session.

    This is SESSION STATE, not WebSocket state: a WebSocket can attach to and
    detach from a session without destroying it.
    """

    id: str
    user_id: str
    project_id: str
    container_id: str | None = None
    exec_id: str | None = None
    status: TerminalStatus = TerminalStatus.CREATED
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_activity: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    cols: int = 120
    rows: int = 32
    websocket_active: bool = False


class TerminalSessionManager:
    """Manages terminal sessions with limits and locking."""

    def __init__(self):
        self._sessions: dict[str, TerminalSession] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, session_id: str) -> asyncio.Lock:
        """Get atomic lock for session operations."""
        if session_id not in self._locks:
            self._locks[session_id] = asyncio.Lock()
        return self._locks[session_id]

    def _user_sessions(self, user_id: str) -> list[TerminalSession]:
        return [s for s in self._sessions.values() if s.user_id == user_id]

    def _project_sessions(self, project_id: str) -> list[TerminalSession]:
        return [s for s in self._sessions.values() if s.project_id == project_id]

    async def create_session(
        self, user_id: str, project_id: str, container_id: str, cols: int = 120, rows: int = 32
    ) -> TerminalSession:
        """Create a terminal session, enforcing per-user / per-project limits."""
        if len(self._user_sessions(user_id)) >= MAX_SESSIONS_PER_USER:
            raise ValueError("Maximum terminal sessions per user exceeded")

        if len(self._project_sessions(project_id)) >= MAX_SESSIONS_PER_PROJECT:
            raise ValueError("Maximum terminal sessions per project exceeded")

        session = TerminalSession(
            id=f"term_{uuid.uuid4().hex[:12]}",
            user_id=user_id,
            project_id=project_id,
            container_id=container_id,
            cols=cols,
            rows=rows,
            status=TerminalStatus.CREATED,
        )
        self._sessions[session.id] = session
        logger.info("terminal_session_created", session_id=session.id)
        return session

    async def get_session(self, session_id: str) -> TerminalSession | None:
        """Get a session by ID."""
        return self._sessions.get(session_id)

    async def find_session(self, session_id: str) -> TerminalSession | None:
        """Find an existing session by ID (for reconnect)."""
        session = self._sessions.get(session_id)
        if session and session.status == TerminalStatus.DETACHED:
            idle = (datetime.now(timezone.utc) - session.last_activity).total_seconds()
            if idle > DETACHED_TIMEOUT:
                await self.close_session(session_id)
                return None
        return session

    def list_sessions(self, project_id: str | None = None) -> list[TerminalSession]:
        """List sessions (optionally filtered by project)."""
        sessions = list(self._sessions.values())
        if project_id is not None:
            sessions = [s for s in sessions if s.project_id == project_id]
        return sessions

    async def close_session(self, session_id: str) -> bool:
        """Close and remove a session."""
        session = self._sessions.pop(session_id, None)
        self._locks.pop(session_id, None)
        if session is None:
            return False
        session.status = TerminalStatus.CLOSED
        session.websocket_active = False
        return True

    async def remove_session(self, session_id: str) -> bool:
        """Remove a session (alias of close_session)."""
        return await self.close_session(session_id)

    async def attach_websocket(self, session_id: str, websocket: Any) -> TerminalSession:
        """Atomically attach a WebSocket to a session."""
        lock = self._get_lock(session_id)
        async with lock:
            session = self._sessions.get(session_id)
            if not session:
                raise ValueError("Session not found")

            if session.websocket_active:
                raise ValueError("Terminal already attached")

            if session.status == TerminalStatus.CLOSED:
                raise ValueError("Session closed")

            session.websocket_active = True
            session.status = TerminalStatus.ATTACHED
            session.last_activity = datetime.now(timezone.utc)
            return session

    async def detach_websocket(self, session_id: str):
        """Detach the WebSocket from a session (on disconnect)."""
        lock = self._get_lock(session_id)
        async with lock:
            session = self._sessions.get(session_id)
            if session:
                session.websocket_active = False
                session.status = TerminalStatus.DETACHED
                session.last_activity = datetime.now(timezone.utc)

    async def update_activity(self, session_id: str):
        """Update last activity timestamp."""
        if session_id in self._sessions:
            self._sessions[session_id].last_activity = datetime.now(timezone.utc)


# Global manager
terminal_manager = TerminalSessionManager()


class RealPTYTerminal:
    """PTY terminal bound to a Docker exec session."""

    def __init__(
        self,
        project_id: str,
        websocket: Any,
        user_id: str,
        container_id: str,
        session: TerminalSession | None = None,
    ):
        self.project_id = project_id
        self.websocket = websocket
        self.user_id = user_id
        self.container_id = container_id
        self.session = session
        self._running = False
        self._docker_client = None
        self._exec_id: str | None = None
        self._socket = None

    async def connect(self) -> bool:
        """Connect to the terminal session."""
        started = await self._start_pty()
        if started:
            self._running = True
        return started

    async def _start_pty(self) -> bool:
        """Start a PTY shell inside the Docker container."""
        try:
            import docker

            self._docker_client = docker.from_env()

            exec_resp = self._docker_client.api.exec_create(
                self.container_id,
                cmd=["/bin/bash", "-i"],
                stdin=True,
                stdout=True,
                stderr=True,
                tty=True,
                attach_stdin=True,
                attach_stdout=True,
                attach_stderr=True,
            )

            self._exec_id = exec_resp.get("Id")
            if self.session is not None and self._exec_id:
                self.session.exec_id = self._exec_id
                self._docker_client.api.exec_resize(
                    self._exec_id, self.session.rows, self.session.cols
                )

            self._socket = self._docker_client.api.exec_attach(
                self._exec_id,
                detach_keys=False,
                stream=True,
                tty=True,
            )
            return True

        except Exception as e:
            if self.session is not None:
                self.session.status = TerminalStatus.FAILED
            logger.error("pty_start_failed", error=str(e))
            await self._send_error("PTY_START_FAILED", "Failed to start terminal")
            return False

    async def _send_message(self, msg_type: str, data: Any | None = None) -> bool:
        """Send a JSON message to the WebSocket."""
        if not self.websocket or self.websocket.client_state != WebSocketState.CONNECTED:
            return False

        message: dict[str, Any] = {"type": msg_type}
        if data is not None:
            if isinstance(data, str) and len(data.encode("utf-8")) > MAX_MESSAGE_BYTES:
                data = data[:MAX_MESSAGE_BYTES]
            message["data"] = data

        try:
            await self.websocket.send_text(json.dumps(message))
            return True
        except Exception:
            return False

    async def _send_error(self, code: str, message: str):
        """Send an error message."""
        await self._send_message(TerminalMessage.ERROR, {"code": code, "message": message})

    async def handle_input(self, data: str):
        """Write input to the PTY."""
        if not self._running or not self._socket:
            return

        try:
            sock = self._socket._sock
            payload = data.encode("utf-8", errors="replace")
            if hasattr(sock, "sendall"):
                await asyncio.to_thread(sock.sendall, payload)
            elif hasattr(sock, "send"):
                await asyncio.to_thread(sock.send, payload)
        except Exception:
            pass

    async def handle_resize(self, cols: int, rows: int):
        """Resize the PTY via the Docker API."""
        if not self.session or not self._docker_client or not self._exec_id:
            return

        self.session.cols = cols
        self.session.rows = rows

        try:
            await asyncio.to_thread(self._docker_client.api.exec_resize, self._exec_id, rows, cols)
            await self._send_message(TerminalMessage.STATUS, {"cols": cols, "rows": rows})
        except Exception:
            pass

    async def handle_ping(self):
        """Handle ping."""
        await self._send_message(TerminalMessage.PONG)

    async def stream_output(self):
        """Stream PTY output to the WebSocket without blocking the event loop."""
        if not self._socket:
            return

        try:
            sock = self._socket._sock
            while self._running:
                try:
                    data = await asyncio.to_thread(sock.recv, 4096)
                except (BlockingIOError, InterruptedError):
                    await asyncio.sleep(0.01)
                    continue
                except OSError:
                    break

                if not data:
                    break

                text = data.decode("utf-8", errors="replace")
                await self._send_message(TerminalMessage.OUTPUT, text)

            await self._send_message(TerminalMessage.EXIT, {"code": 0})

        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def handle_messages(self):
        """Main message handler loop."""
        reader_task = asyncio.create_task(self.stream_output())

        try:
            while True:
                try:
                    msg = await self.websocket.receive_text()
                except WebSocketDisconnect:
                    break

                if not self._running:
                    break

                if self.session is not None:
                    await terminal_manager.update_activity(self.session.id)

                try:
                    data = json.loads(msg)
                except (json.JSONDecodeError, TypeError):
                    await self._send_error("INVALID_MESSAGE", "Invalid JSON")
                    continue

                mtype = data.get("type")

                if mtype == TerminalMessage.INPUT:
                    await self.handle_input(data.get("data", ""))
                elif mtype == TerminalMessage.RESIZE:
                    await self.handle_resize(int(data.get("cols", 120)), int(data.get("rows", 32)))
                elif mtype == TerminalMessage.PING:
                    await self.handle_ping()

        except WebSocketDisconnect:
            pass
        finally:
            self._running = False
            if reader_task:
                reader_task.cancel()
                try:
                    await reader_task
                except asyncio.CancelledError:
                    pass
            await self.cleanup()

    async def cleanup(self):
        """Clean up terminal resources."""
        self._running = False

        if self._docker_client and self._exec_id:
            try:
                await asyncio.to_thread(
                    self._docker_client.api.exec_kill, self._exec_id, signal.SIGTERM
                )
            except Exception:
                pass

        if self.session is not None:
            await terminal_manager.detach_websocket(self.session.id)

        if self.websocket and self.websocket.client_state == WebSocketState.CONNECTED:
            try:
                await self.websocket.close()
            except Exception:
                pass


# Router
router = APIRouter(prefix="/ws", tags=["websocket"])


async def get_user_id(websocket: WebSocket) -> str | None:
    """Extract and validate the authenticated user from the session cookie."""
    session_id = websocket.cookies.get("session")
    if not session_id:
        return None

    try:
        db = Database()
        row = (
            db._get_conn()
            .execute(
                """SELECT u.id, s.revoked_at, s.expires_at
               FROM sessions s
               JOIN users u ON s.user_id = u.id
               WHERE s.session_id = ?""",
                (session_id,),
            )
            .fetchone()
        )

        if not row or row["revoked_at"]:
            return None

        expires_at = datetime.fromisoformat(row["expires_at"])
        if datetime.now(timezone.utc) > expires_at:
            return None

        return row["id"]

    except Exception as e:
        logger.error("auth_failed", error=str(e))
        return None


async def _resolve_sandbox_container(project_id: str) -> str | None:
    """Return the Docker container for a project's sandbox, creating it if needed.

    Returns None when Docker is unavailable - callers must fail closed.
    """
    try:
        from rann_agent.execution.docker_sandbox import get_sandbox_manager

        manager = get_sandbox_manager()
        sandbox = await manager.ensure_running(project_id)
        return sandbox.container_id
    except Exception as e:
        logger.warning("sandbox_unavailable", project_id=project_id, error=str(e))
        return None


@router.websocket("/projects/{project_id}/terminal")
async def terminal_endpoint(
    websocket: WebSocket, project_id: str, user_id: str | None = Depends(get_user_id)
):
    """
    Real PTY WebSocket terminal.

    URL: ws://api.rann.xyz/ws/projects/{project_id}/terminal[?session_id=...]

    Protocol:
    - Input: {"type": "input", "data": "..."}
    - Resize: {"type": "resize", "cols": 120, "rows": 40}
    - Ping: {"type": "ping"}
    - Output: {"type": "output", "data": "..."}
    - Error: {"type": "error", "code": "...", "message": "..."}
    - Exit: {"type": "exit", "code": 0}
    """
    await websocket.accept()

    if not user_id:
        await websocket.close(code=1008)  # Policy violation
        return

    # Verify project ownership
    try:
        db = Database()
        project = (
            db._get_conn()
            .execute("SELECT owner_id FROM projects WHERE id = ?", (project_id,))
            .fetchone()
        )
    except Exception as e:
        logger.error("terminal_project_lookup_failed", error=str(e))
        project = None

    if not project or project["owner_id"] != user_id:
        await websocket.close(code=1008)
        return

    container_id = await _resolve_sandbox_container(project_id)
    if not container_id:
        await websocket.send_text(
            json.dumps(
                {
                    "type": TerminalMessage.ERROR,
                    "data": {
                        "code": "SANDBOX_UNAVAILABLE",
                        "message": "Terminal requires a running Docker sandbox",
                    },
                }
            )
        )
        await websocket.close(code=1011)
        return

    # Attach to an existing session or create a new one
    session: TerminalSession | None = None
    requested_session_id = websocket.query_params.get("session_id")
    if requested_session_id:
        candidate = await terminal_manager.find_session(requested_session_id)
        if candidate and candidate.user_id == user_id and candidate.project_id == project_id:
            session = candidate

    try:
        if session is None:
            session = await terminal_manager.create_session(
                user_id=user_id, project_id=project_id, container_id=container_id
            )
        elif session.container_id is None:
            session.container_id = container_id
        await terminal_manager.attach_websocket(session.id, websocket)
    except ValueError as e:
        await websocket.send_text(
            json.dumps(
                {
                    "type": TerminalMessage.ERROR,
                    "data": {"code": "TERMINAL_ALREADY_ATTACHED", "message": str(e)},
                }
            )
        )
        await websocket.close(code=1008)
        return

    terminal = RealPTYTerminal(
        project_id, websocket, user_id, container_id=session.container_id, session=session
    )

    try:
        if await terminal.connect():
            await terminal.handle_messages()
    except Exception as e:
        logger.error("terminal_error", error=str(e))
    finally:
        await terminal.cleanup()
