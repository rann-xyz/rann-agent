"""
RANN Agent Web interface module.

The FastAPI application is imported lazily to avoid a circular import between
``rann_agent.web`` and ``rann_agent.api.server`` (which imports the websocket
router from ``rann_agent.web.websocket_terminal``).
"""

__all__ = ["app"]


def __getattr__(name: str):
    if name == "app":
        from rann_agent.web.app import app

        return app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
