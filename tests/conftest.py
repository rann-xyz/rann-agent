"""
Pytest configuration and fixtures
"""

import asyncio
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

# Hermetic test environment: temp HOME, throw-away SQLite DB, relaxed cookies.
_TEST_HOME = tempfile.mkdtemp(prefix="rann-test-home-")
os.environ["HOME"] = _TEST_HOME
os.environ.setdefault("ENVIRONMENT", "development")
os.environ["RANN_DB_PATH"] = str(Path(_TEST_HOME) / "rann.db")

# Set mock API keys BEFORE importing anything that reads them.
# These are forced (not setdefault) so tests never call a real LLM endpoint.
os.environ["ANTHROPIC_API_KEY"] = "test-anthropic-key"
os.environ["OPENAI_API_KEY"] = "test-openai-key"
os.environ["OLLAMA_HOST"] = "http://localhost:11434"
for _key in ("LLM_API_KEY", "CUSTOM_API_KEY", "LLM_API_BASE", "LLM_MODEL"):
    os.environ.pop(_key, None)


@pytest.fixture(autouse=True)
def reset_database():
    """Give every test a clean database and rate-limit state."""
    from rann_agent.auth import router as auth_router
    from rann_agent.storage.database import Database

    Database.reset()
    auth_router._rate_limits.clear()
    yield
    Database.reset()
    auth_router._rate_limits.clear()


@pytest.fixture
async def client():
    """Async HTTP client bound to the FastAPI application."""
    from httpx import ASGITransport, AsyncClient

    from rann_agent.web.app import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


# Configure asyncio for pytest
@pytest.fixture(scope="session")
def event_loop():
    """Create event loop for async tests"""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def temp_dir():
    """Create temporary directory for tests"""
    tmp = tempfile.mkdtemp()
    yield Path(tmp)
    shutil.rmtree(tmp)


@pytest.fixture
def mock_llm_provider():
    """Mock LLM provider for testing"""
    provider = Mock()
    provider.complete = AsyncMock(
        return_value={
            "content": "Mocked response",
            "usage": {"input_tokens": 10, "output_tokens": 20},
            "model": "mock-model",
        }
    )
    provider.stream = AsyncMock(return_value=iter(["Mocked", " stream", " response"]))
    return provider


@pytest.fixture
def mock_config():
    """Mock configuration for testing"""
    from rann_agent.core.config import Config

    config = Config()
    config.agent.llm.provider = "mock"
    config.agent.llm.model = "mock-model"
    config.tools.enabled = ["terminal", "files"]

    return config


@pytest.fixture
def mock_agent_with_llm(mock_llm_provider):
    """Create a mock agent with mocked LLM provider"""
    from rann_agent.core.agent import Agent

    with patch("rann_agent.core.agent.LLMProvider", return_value=mock_llm_provider):
        agent = Agent()
        agent.llm = mock_llm_provider
        return agent


@pytest.fixture
def sample_files(temp_dir):
    """Create sample files for testing"""
    # Create test files
    (temp_dir / "test.py").write_text("print('hello')")
    (temp_dir / "test.txt").write_text("Sample text content")
    (temp_dir / "subdir").mkdir()
    (temp_dir / "subdir" / "nested.txt").write_text("Nested file")

    return temp_dir
