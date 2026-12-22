"""
RANN Agent Web Application

Re-exports the FastAPI app for use with uvicorn/test client.
"""

from rann_agent.api.server import app  # noqa: F401

__all__ = ["app"]


if __name__ == "__main__":
    import os

    import uvicorn

    uvicorn.run(
        "rann_agent.web.app:app",
        host=os.environ.get("RANN_HOST", "127.0.0.1"),
        port=int(os.environ.get("RANN_PORT", "8000")),
    )
