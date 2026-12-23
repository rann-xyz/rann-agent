"""System diagnostics: self-evaluation checks for RANN.

``run_diagnostics()`` inspects the interpreter, configuration, storage,
workspace, execution backend and voice stack and returns a structured report.
Every check that the healer can repair carries a ``remedy`` key.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__all__ = [
    "Check",
    "check_llm_live",
    "format_report",
    "run_diagnostics",
    "workspace_root",
]

DATA_DIR = Path.home() / ".rann-agent"


def workspace_root() -> Path:
    """Return the workspace root used for project workspaces."""
    return Path(os.environ.get("RANN_WORKSPACE_ROOT", str(DATA_DIR / "workspaces"))).expanduser()


@dataclass
class Check:
    """Result of one diagnostic check."""

    name: str
    ok: bool
    detail: str = ""
    severity: str = "error"  # error | warn | info
    fixable: bool = False
    remedy: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "detail": self.detail,
            "severity": self.severity,
            "fixable": self.fixable,
            "remedy": self.remedy,
            "meta": self.meta,
        }


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


def _check_python() -> Check:
    version = sys.version_info
    ok = version >= (3, 10)
    return Check(
        "python",
        ok,
        f"Python {version.major}.{version.minor}.{version.micro}",
        severity="error",
    )


def _check_core_imports() -> Check:
    try:
        from rann_agent.core.budget import Budget  # noqa: F401
        from rann_agent.core.runtime import RuntimeAgent  # noqa: F401
        from rann_agent.storage.database import Database  # noqa: F401

        return Check("core_imports", True, "core modules import")
    except Exception as exc:  # noqa: BLE001
        return Check("core_imports", False, f"import failed: {exc}", severity="error")


def _check_config(config) -> Check:
    try:
        from rann_agent.core.config import Config

        cfg = config if config is not None else Config.load()
        provider = str(cfg.agent.llm.provider).lower()
        model = cfg.get_llm_model()
        key = cfg.get_api_key(provider)

        if provider == "ollama":
            return Check("config", True, f"provider=ollama model={model}")

        if not key:
            return Check(
                "config",
                False,
                f"no API key for provider '{provider}' "
                "(set LLM_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY)",
                severity="error",
                fixable=False,
                remedy="configure_llm",
            )
        return Check("config", True, f"provider={provider} model={model}")
    except Exception as exc:  # noqa: BLE001
        return Check("config", False, f"config error: {exc}", severity="error")


def _check_workspace() -> Check:
    path = workspace_root()
    try:
        writable = path.is_dir() and os.access(path, os.W_OK)
    except OSError:
        writable = False
    if writable:
        return Check("workspace", True, str(path))
    return Check(
        "workspace",
        False,
        f"workspace root missing or not writable: {path}",
        severity="error",
        fixable=True,
        remedy="make_workspace",
        meta={"path": str(path)},
    )


def _check_data_dir() -> Check:
    try:
        writable = DATA_DIR.is_dir() and os.access(DATA_DIR, os.W_OK)
    except OSError:
        writable = False
    if writable:
        return Check("data_dir", True, str(DATA_DIR))
    return Check(
        "data_dir",
        False,
        f"data directory missing or not writable: {DATA_DIR}",
        severity="error",
        fixable=True,
        remedy="make_data_dir",
        meta={"path": str(DATA_DIR)},
    )


def _check_database() -> Check:
    try:
        from rann_agent.storage.database import Database, get_db_path

        path = get_db_path()
        db = Database()
        conn = db._get_conn()
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        tables = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        size_kb = path.stat().st_size / 1024 if path.exists() else 0

        if integrity != "ok":
            return Check(
                "database",
                False,
                f"integrity check failed: {integrity}",
                severity="error",
                fixable=True,
                remedy="repair_database",
                meta={"path": str(path)},
            )
        if tables == 0:
            return Check(
                "database",
                False,
                "database has no tables",
                severity="error",
                fixable=True,
                remedy="repair_database",
                meta={"path": str(path)},
            )
        return Check("database", True, f"{tables} tables, {size_kb:.0f} KB at {path}")
    except Exception as exc:  # noqa: BLE001
        return Check(
            "database",
            False,
            f"database error: {exc}",
            severity="error",
            fixable=True,
            remedy="repair_database",
        )


def _check_tools(config) -> Check:
    try:
        from rann_agent.tools.registry import ToolRegistry

        cfg = config if config is not None else _safe_config()
        registry = ToolRegistry(cfg)
        enabled = [tool.name for tool in registry.get_enabled()]
        if not enabled:
            return Check(
                "tools",
                False,
                "no tools enabled in config.tools.enabled",
                severity="error",
            )
        return Check("tools", True, f"{len(enabled)} tools enabled: {', '.join(enabled[:6])}")
    except Exception as exc:  # noqa: BLE001
        return Check("tools", False, f"tool registry error: {exc}", severity="error")


def _check_execution_backend() -> Check:
    requested = os.environ.get("RANN_EXECUTION_BACKEND", "container").strip().lower()
    try:
        if requested in ("fake_container", "local"):
            return Check(
                "execution_backend",
                True,
                f"development backend '{requested}' (host subprocess, not a sandbox)",
                severity="info",
            )
        if requested in ("container", "docker"):
            from rann_agent.execution import ContainerExecutionBackend

            available = ContainerExecutionBackend().is_available()
            if available:
                return Check("execution_backend", True, "container backend (Docker available)")
            return Check(
                "execution_backend",
                False,
                "Docker not available: container backend will fail closed "
                "(set RANN_EXECUTION_BACKEND=fake_container for local development)",
                severity="warn",
            )
        return Check(
            "execution_backend",
            False,
            f"unknown RANN_EXECUTION_BACKEND={requested!r}",
            severity="error",
        )
    except Exception as exc:  # noqa: BLE001
        return Check("execution_backend", False, f"backend check error: {exc}", severity="error")


def _check_memory(config) -> Check:
    try:
        from rann_agent.memory.manager import MemoryManager

        cfg = config if config is not None else _safe_config()
        manager = MemoryManager(cfg)
        return Check("memory", True, f"memory store at {manager.db_path}")
    except Exception as exc:  # noqa: BLE001
        return Check(
            "memory",
            False,
            f"memory error: {exc}",
            severity="warn",
            fixable=True,
            remedy="make_data_dir",
        )


def _check_disk() -> Check:
    try:
        usage = shutil.disk_usage(str(Path.home()))
        free_mb = usage.free / (1024 * 1024)
        ok = free_mb > 100
        return Check(
            "disk",
            ok,
            f"{free_mb:.0f} MB free",
            severity="warn" if not ok else "info",
        )
    except Exception as exc:  # noqa: BLE001
        return Check("disk", False, f"disk check failed: {exc}", severity="info")


def _check_voice() -> Check:
    try:
        from rann_agent.voice import detect_capabilities

        caps = detect_capabilities()
        if caps.tts:
            return Check("voice", True, f"tts={caps.tts} stt={caps.stt} mic={caps.microphone}")
        return Check(
            "voice",
            False,
            "no TTS backend (pip install gtts) - voice replies are disabled",
            severity="warn",
            fixable=True,
            remedy="install_voice_deps",
        )
    except Exception as exc:  # noqa: BLE001
        return Check("voice", False, f"voice check failed: {exc}", severity="warn")


def _safe_config():
    from rann_agent.core.config import Config

    return Config.load()


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run_diagnostics(config=None) -> dict[str, Any]:
    """Run every check and return a structured report."""
    try:
        cfg = config if config is not None else _safe_config()
    except Exception:  # noqa: BLE001 - config check reports the problem
        cfg = None

    checks = [
        _check_python(),
        _check_core_imports(),
        _check_config(cfg),
        _check_workspace(),
        _check_data_dir(),
        _check_database(),
        _check_tools(cfg),
        _check_execution_backend(),
        _check_memory(cfg),
        _check_disk(),
        _check_voice(),
    ]

    errors = [c for c in checks if not c.ok and c.severity == "error"]
    warnings = [c for c in checks if not c.ok and c.severity == "warn"]
    passed = sum(1 for c in checks if c.ok)

    return {
        "ok": not errors,
        "healthy": not errors and not warnings,
        "passed": passed,
        "total": len(checks),
        "errors": len(errors),
        "warnings": len(warnings),
        "checks": [c.to_dict() for c in checks],
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


async def check_llm_live(config=None) -> Check:
    """Make a real (tiny) LLM call to verify credentials and connectivity."""
    try:
        from rann_agent.core.llm_provider import LLMProvider

        cfg = config if config is not None else _safe_config()
        provider = LLMProvider(cfg)
        response = await provider.complete(
            [{"role": "user", "content": "Reply with the single word: ok"}]
        )
        content = (response.get("content") or "").strip()
        return Check(
            "llm_live",
            bool(content),
            f"model {provider.model} replied: {content[:60]!r}",
            severity="error",
        )
    except Exception as exc:  # noqa: BLE001
        return Check("llm_live", False, f"LLM call failed: {exc}", severity="error")


def format_report(report: dict[str, Any], show_ok: bool = True) -> str:
    """Render a diagnostics report as a readable text block."""
    lines = [
        f"RANN system health: {report['passed']}/{report['total']} checks passed "
        f"({report['errors']} errors, {report['warnings']} warnings)"
    ]
    for check in report["checks"]:
        if check["ok"] and not show_ok:
            continue
        if check["ok"]:
            icon = "OK  "
        elif check["severity"] == "error":
            icon = "FAIL"
        elif check["severity"] == "warn":
            icon = "WARN"
        else:
            icon = "INFO"
        line = f"[{icon}] {check['name']}: {check['detail']}"
        if not check["ok"] and check.get("fixable") and check.get("remedy"):
            line += f"  (fixable: {check['remedy']})"
        lines.append(line)
    return "\n".join(lines)
