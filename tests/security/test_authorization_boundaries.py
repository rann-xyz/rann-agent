"""
Authorization and isolation regression tests.

Covers the multi-tenant boundaries that were previously missing:
- cross-user project access (PATCH / DELETE)
- SSRF guard for web extraction
- user-scoped agent memory
"""

import pytest

from rann_agent.tools.web import is_url_allowed


async def _register(client, email: str):
    response = await client.post(
        "/auth/register", json={"email": email, "password": "Password123!"}
    )
    assert response.status_code == 200, response.text


class TestProjectOwnership:
    """A user must never modify or delete another user's project."""

    async def test_cross_user_patch_and_delete_are_denied(self, client):
        from httpx import ASGITransport, AsyncClient

        from rann_agent.web.app import app

        await _register(client, "alice@example.com")
        created = await client.post("/api/projects", json={"name": "alice-project"})
        project_id = created.json()["id"]

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as bob:
            await _register(bob, "bob@example.com")

            patch = await bob.patch(f"/api/projects/{project_id}", json={"name": "pwned"})
            assert patch.status_code == 403

            delete = await bob.delete(f"/api/projects/{project_id}")
            assert delete.status_code == 403

            listing = await bob.get("/api/projects")
            assert listing.json() == []

        # Alice's project is untouched
        own = await client.get(f"/api/projects/{project_id}")
        assert own.status_code == 200
        assert own.json()["name"] == "alice-project"


class TestSSRFGuard:
    """web_extract must refuse private / link-local / non-http URLs."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/admin",
            "http://localhost:8000/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/",
            "http://192.168.1.1/",
            "file:///etc/passwd",
            "gopher://127.0.0.1:6379/",
        ],
    )
    def test_private_urls_blocked(self, url):
        assert is_url_allowed(url) is False

    def test_public_ip_allowed(self):
        assert is_url_allowed("http://1.1.1.1/") is True


class TestMemoryScoping:
    """Agent memory must not leak one user's sessions into another user's context."""

    async def test_memory_is_scoped_per_user(self, tmp_path):
        from rann_agent.core.config import Config
        from rann_agent.memory.manager import MemoryManager

        config = Config()
        config.database_url = f"sqlite:///{tmp_path / 'memory.db'}"

        alice = MemoryManager(config, user_id="user_alice")
        bob = MemoryManager(config, user_id="user_bob")

        await alice.save_session("s1", "deploy the secret widget", {"output": "done"}, 1)

        assert "deploy the secret widget" in await alice.get_relevant_context("deploy secret")
        assert await bob.get_relevant_context("deploy secret") == ""
