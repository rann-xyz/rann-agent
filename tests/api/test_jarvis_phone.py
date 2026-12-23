"""Tests for the JARVIS phone (web UI + voice/text endpoints)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rann_agent.web.app import app


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def auth_client(client):
    response = client.post(
        "/auth/register", json={"email": "phone@example.com", "password": "Password123!"}
    )
    assert response.status_code == 200, response.text
    return client


class FakeVoice:
    """Deterministic stand-in for VoiceIO (no network / audio hardware)."""

    def __init__(self, lang: str = "id"):
        self.lang = lang

    def transcribe(self, audio_path, language=None):
        return "status sistem"

    def synthesize(self, text, output_path=None):
        path = Path(output_path)
        path.write_bytes(b"ID3fake")
        return path


class TestJarvisPhonePage:
    def test_page_is_served(self, client):
        response = client.get("/jarvis")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert "JARVIS" in response.text
        assert "callBtn" in response.text  # the phone call button
        assert "/api/jarvis/text" in response.text


class TestJarvisEndpointsAuth:
    def test_text_requires_auth(self, client):
        response = client.post("/api/jarvis/text", json={"message": "halo"})
        assert response.status_code == 401

    def test_voice_requires_auth(self, client):
        response = client.post("/api/jarvis/voice", files={"file": ("a.webm", b"x", "audio/webm")})
        assert response.status_code == 401

    def test_audio_requires_auth(self, client):
        assert client.get("/api/jarvis/audio/whatever.mp3").status_code == 401


class TestJarvisText:
    def test_status_intent(self, auth_client):
        response = auth_client.post("/api/jarvis/text", json={"message": "status sistem"})
        assert response.status_code == 200
        data = response.json()
        assert "RANN system health" in data["reply"]
        assert "audio" in data

    def test_empty_message_rejected(self, auth_client):
        response = auth_client.post("/api/jarvis/text", json={"message": "   "})
        assert response.status_code == 400

    def test_audio_file_is_served(self, auth_client, monkeypatch):
        import rann_agent.api.jarvis_routes as routes

        monkeypatch.setattr(routes, "VoiceIO", FakeVoice)

        response = auth_client.post("/api/jarvis/text", json={"message": "status sistem"})
        audio = response.json()["audio"]
        assert audio and audio.startswith("/api/jarvis/audio/")

        audio_response = auth_client.get(audio)
        assert audio_response.status_code == 200
        assert audio_response.headers["content-type"] == "audio/mpeg"


class TestJarvisVoice:
    def test_garbage_audio_returns_422(self, client):
        response = client.post(
            "/auth/register", json={"email": "garbage@example.com", "password": "Password123!"}
        )
        assert response.status_code == 200, response.text

        response = client.post(
            "/api/jarvis/voice",
            files={"file": ("speech.webm", b"\x00\x01not-audio" * 20, "audio/webm")},
            data={"lang": "id"},
        )
        assert response.status_code == 422

    def test_voice_roundtrip(self, auth_client, monkeypatch):
        import rann_agent.api.jarvis_routes as routes

        monkeypatch.setattr(routes, "VoiceIO", FakeVoice)

        response = auth_client.post(
            "/api/jarvis/voice",
            files={"file": ("speech.webm", b"fake audio bytes", "audio/webm")},
            data={"lang": "id"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["transcript"] == "status sistem"
        assert "RANN system health" in data["reply"]
        assert data["audio"]

    def test_empty_upload_rejected(self, auth_client):
        response = auth_client.post(
            "/api/jarvis/voice", files={"file": ("speech.webm", b"", "audio/webm")}
        )
        assert response.status_code == 400

    def test_audio_path_traversal_blocked(self, auth_client):
        response = auth_client.get("/api/jarvis/audio/..%2F..%2Fetc%2Fpasswd")
        assert response.status_code == 404


class TestJarvisWorkspace:
    def test_agent_workspace_is_per_user(self, auth_client):
        import rann_agent.api.jarvis_routes as routes

        user_id = auth_client.get("/auth/session").json()["user"]["id"]
        jarvis = routes._jarvis_for(user_id)

        workspace = Path(jarvis.workspace_root)
        assert workspace.name == f"jarvis-{user_id}"
        assert workspace.is_dir()
        assert workspace != Path.cwd()
        assert routes._jarvis_for(user_id) is jarvis  # cached per user
