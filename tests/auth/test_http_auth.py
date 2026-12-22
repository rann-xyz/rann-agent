"""HTTP-level authentication tests for the RANN Public API (cookie sessions)."""

import pytest
from fastapi.testclient import TestClient

from rann_agent.web.app import app


@pytest.fixture
def client():
    """Create test client."""
    return TestClient(app)


class TestRegistration:
    def test_register_success(self, client):
        response = client.post(
            "/auth/register", json={"email": "testuser@example.com", "password": "SecurePass123!"}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authenticated"] is True
        assert data["user"]["email"] == "testuser@example.com"
        assert "token" not in data

    def test_register_weak_password(self, client):
        response = client.post(
            "/auth/register", json={"email": "weakpass@example.com", "password": "short"}
        )
        assert response.status_code == 422

    def test_register_duplicate_email(self, client):
        body = {"email": "dup@example.com", "password": "Password123!"}
        client.post("/auth/register", json=body)
        response = client.post("/auth/register", json=body)
        assert response.status_code == 409


class TestLogin:
    def test_login_success(self, client):
        client.post(
            "/auth/register", json={"email": "login@example.com", "password": "Password123!"}
        )
        response = client.post(
            "/auth/login", json={"email": "login@example.com", "password": "Password123!"}
        )
        assert response.status_code == 200
        assert response.json()["authenticated"] is True

    def test_login_invalid_password(self, client):
        client.post(
            "/auth/register",
            json={"email": "wrongpass@example.com", "password": "CorrectPass123!"},
        )
        response = client.post(
            "/auth/login", json={"email": "wrongpass@example.com", "password": "WrongPass456!"}
        )
        assert response.status_code == 401

    def test_login_nonexistent_user(self, client):
        response = client.post(
            "/auth/login", json={"email": "nobody@example.com", "password": "Password123!"}
        )
        assert response.status_code == 401


class TestSession:
    def test_session_valid(self, client):
        client.post(
            "/auth/register", json={"email": "session@example.com", "password": "Password123!"}
        )
        response = client.get("/auth/session")
        assert response.status_code == 200
        assert response.json()["authenticated"] is True
        assert response.json()["user"]["email"] == "session@example.com"

    def test_session_invalid(self, client):
        response = client.get("/auth/session")
        assert response.status_code == 200
        assert response.json()["authenticated"] is False


class TestLogout:
    def test_logout_success(self, client):
        client.post(
            "/auth/register", json={"email": "logout@example.com", "password": "Password123!"}
        )
        assert client.post("/auth/logout").status_code == 200
        assert client.get("/auth/session").json()["authenticated"] is False


class TestProtectedEndpoints:
    def test_projects_requires_auth(self, client):
        response = client.get("/api/projects")
        assert response.status_code == 401

    def test_projects_with_auth(self, client):
        client.post(
            "/auth/register", json={"email": "taskuser@example.com", "password": "Password123!"}
        )
        response = client.get("/api/projects")
        assert response.status_code == 200
        assert isinstance(response.json(), list)


class TestIdentitySpoofing:
    def test_identity_cannot_be_spoofed(self, client):
        client.post(
            "/auth/register", json={"email": "user-a@example.com", "password": "Password123!"}
        )
        response = client.get("/api/projects", headers={"X-User-ID": "user-b"})
        assert response.status_code == 200
        assert isinstance(response.json(), list)
