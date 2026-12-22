"""
Tests for the WebSocket terminal.

Cover:
- TerminalSessionManager lifecycle and limits
- Message protocol constants
- Authentication requirement on the WebSocket endpoint
- No host shell execution (PTY is created through Docker exec)
"""

import inspect

import pytest
from fastapi.testclient import TestClient

from rann_agent.web.app import app
from rann_agent.web.websocket_terminal import (
    RealPTYTerminal,
    TerminalMessage,
    TerminalSessionManager,
    TerminalStatus,
)


@pytest.fixture
def client():
    """Create test client."""
    return TestClient(app)


@pytest.fixture
def terminal_manager():
    """Create a fresh terminal session manager."""
    return TerminalSessionManager()


class TestTerminalSessionManager:
    """Terminal session lifecycle."""

    async def test_create_session(self, terminal_manager):
        session = await terminal_manager.create_session("user_1", "project_1", "container_1")

        assert session.id.startswith("term_")
        assert session.user_id == "user_1"
        assert session.project_id == "project_1"
        assert session.status == TerminalStatus.CREATED

    async def test_get_session(self, terminal_manager):
        session = await terminal_manager.create_session("user_1", "project_1", "container_1")
        retrieved = await terminal_manager.get_session(session.id)
        assert retrieved is not None
        assert retrieved.id == session.id

    async def test_remove_session(self, terminal_manager):
        session = await terminal_manager.create_session("user_1", "project_1", "container_1")

        assert await terminal_manager.remove_session(session.id) is True
        assert await terminal_manager.get_session(session.id) is None
        assert await terminal_manager.remove_session(session.id) is False

    async def test_attach_and_detach(self, terminal_manager):
        session = await terminal_manager.create_session("user_1", "project_1", "container_1")

        await terminal_manager.attach_websocket(session.id, object())
        assert session.status == TerminalStatus.ATTACHED
        assert session.websocket_active is True

        with pytest.raises(ValueError, match="already attached"):
            await terminal_manager.attach_websocket(session.id, object())

        await terminal_manager.detach_websocket(session.id)
        assert session.status == TerminalStatus.DETACHED
        assert session.websocket_active is False

    async def test_session_limit_per_project(self, terminal_manager):
        from rann_agent.web import websocket_terminal

        original = websocket_terminal.MAX_SESSIONS_PER_PROJECT
        websocket_terminal.MAX_SESSIONS_PER_PROJECT = 2
        try:
            await terminal_manager.create_session("user_1", "project_1", "c1")
            await terminal_manager.create_session("user_1", "project_1", "c1")
            with pytest.raises(ValueError, match="per project"):
                await terminal_manager.create_session("user_1", "project_1", "c1")
        finally:
            websocket_terminal.MAX_SESSIONS_PER_PROJECT = original

    async def test_list_sessions_filters_by_project(self, terminal_manager):
        await terminal_manager.create_session("user_1", "project_a", "c1")
        await terminal_manager.create_session("user_1", "project_b", "c2")

        sessions = terminal_manager.list_sessions(project_id="project_a")
        assert len(sessions) == 1
        assert sessions[0].project_id == "project_a"


class TestTerminalMessage:
    """Terminal message protocol."""

    def test_message_types(self):
        assert hasattr(TerminalMessage, "INPUT")
        assert hasattr(TerminalMessage, "OUTPUT")
        assert hasattr(TerminalMessage, "STDOUT")
        assert hasattr(TerminalMessage, "STDERR")
        assert hasattr(TerminalMessage, "EXIT")
        assert hasattr(TerminalMessage, "ERROR")
        assert hasattr(TerminalMessage, "PING")
        assert hasattr(TerminalMessage, "PONG")
        assert hasattr(TerminalMessage, "RESIZE")
        assert hasattr(TerminalMessage, "STATUS")


class TestTerminalWebSocketAuth:
    """The WebSocket endpoint must require authentication."""

    def test_websocket_requires_auth(self, client):
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/projects/test-project/terminal") as websocket:
                websocket.receive_text()


class TestTerminalSecurity:
    """The terminal must never execute a shell on the host."""

    def test_terminal_does_not_use_subprocess(self):
        source = inspect.getsource(RealPTYTerminal)
        assert "subprocess" not in source

    def test_pty_is_created_through_docker_exec(self):
        source = inspect.getsource(RealPTYTerminal._start_pty)
        assert "exec_create" in source

    def test_output_streaming_is_non_blocking(self):
        """recv() must be offloaded to a thread so the event loop is not blocked."""
        source = inspect.getsource(RealPTYTerminal.stream_output)
        assert "to_thread" in source


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
