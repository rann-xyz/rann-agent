"""Self-healing: apply automatic repairs for fixable diagnostic failures."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rann_agent.core.diagnostics import DATA_DIR, run_diagnostics, workspace_root

__all__ = ["FixResult", "SystemHealer"]


@dataclass
class FixResult:
    """Outcome of one repair attempt."""

    remedy: str
    applied: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"remedy": self.remedy, "applied": self.applied, "detail": self.detail}


class SystemHealer:
    """Runs diagnostics and fixes what it can.

    Repairs are conservative: create missing directories, rebuild a broken
    database, optionally install the voice extras. Nothing here deletes user
    data - a corrupt database is moved aside, not removed.
    """

    def __init__(self, config=None, allow_install: bool = False):
        self.config = config
        self.allow_install = allow_install

    # -- remedies -----------------------------------------------------------
    def _fix_make_workspace(self) -> FixResult:
        path = workspace_root()
        try:
            path.mkdir(parents=True, exist_ok=True)
            ok = path.is_dir() and os.access(path, os.W_OK)
            return FixResult(
                "make_workspace",
                ok,
                f"created {path}" if ok else f"could not create {path}",
            )
        except Exception as exc:  # noqa: BLE001
            return FixResult("make_workspace", False, str(exc))

    def _fix_make_data_dir(self) -> FixResult:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            (DATA_DIR / "data").mkdir(exist_ok=True)
            (DATA_DIR / "workspaces").mkdir(exist_ok=True)
            return FixResult("make_data_dir", True, f"ensured {DATA_DIR}")
        except Exception as exc:  # noqa: BLE001
            return FixResult("make_data_dir", False, str(exc))

    def _fix_repair_database(self) -> FixResult:
        from rann_agent.storage.database import Database, get_db_path

        path = get_db_path()
        backup: Path | None = None
        try:
            if path.exists():
                integrity = "corrupt"
                try:
                    conn = sqlite3.connect(str(path))
                    try:
                        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                    finally:
                        conn.close()
                except sqlite3.DatabaseError:
                    integrity = "corrupt"
                if integrity != "ok":
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
                    backup = path.with_name(f"{path.name}.corrupt-{stamp}")
                    path.replace(backup)

            Database.reset()
            db = Database()  # recreates the schema
            db._ensure_schema()
            detail = f"schema ready at {path}"
            if backup:
                detail += f" (corrupt file kept as {backup.name})"
            return FixResult("repair_database", True, detail)
        except Exception as exc:  # noqa: BLE001
            return FixResult("repair_database", False, str(exc))

    def _fix_install_voice_deps(self) -> FixResult:
        if not self.allow_install:
            return FixResult("install_voice_deps", False, "not attempted (run with --install)")
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-q", "gtts", "SpeechRecognition"],
                capture_output=True,
                text=True,
                timeout=600,
            )
            ok = proc.returncode == 0
            detail = (proc.stderr or proc.stdout or "").strip()[-200:] or "installed"
            return FixResult("install_voice_deps", ok, detail)
        except Exception as exc:  # noqa: BLE001
            return FixResult("install_voice_deps", False, str(exc))

    # -- driver -------------------------------------------------------------
    def heal(self, dry_run: bool = False) -> dict[str, Any]:
        """Run diagnostics, apply the fixable remedies, then re-check."""
        before = run_diagnostics(self.config)
        handlers = {
            "make_workspace": self._fix_make_workspace,
            "make_data_dir": self._fix_make_data_dir,
            "repair_database": self._fix_repair_database,
            "install_voice_deps": self._fix_install_voice_deps,
        }

        fixes: list[FixResult] = []
        seen: set[str] = set()
        for check in before["checks"]:
            if check["ok"] or not check.get("fixable"):
                continue
            remedy = check.get("remedy")
            if not remedy or remedy in seen:
                continue
            seen.add(remedy)

            if dry_run:
                fixes.append(FixResult(remedy, False, "dry-run: would apply"))
                continue

            handler = handlers.get(remedy)
            fixes.append(handler() if handler else FixResult(remedy, False, "no handler"))

        after = before if dry_run else run_diagnostics(self.config)
        return {
            "before": before,
            "fixes": [fix.to_dict() for fix in fixes],
            "after": after,
            "improved": after["passed"] > before["passed"],
            "ok": after["ok"],
        }
