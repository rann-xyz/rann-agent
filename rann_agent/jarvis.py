"""JARVIS mode: a self-evaluating, self-healing assistant with voice I/O.

``Jarvis.ask()`` routes a request to one of three behaviours:

- system evaluation  ("status sistem", "health", "evaluate yourself")
- self-repair        ("perbaiki sistem", "fix yourself", "heal")
- everything else    -> the RANN agent (tool calling, workspace, real work)

The voice helpers wrap :class:`rann_agent.voice.VoiceIO` so the same loop can
talk (TTS) and listen (STT) when the machine has the audio dependencies.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rann_agent.core.diagnostics import format_report, run_diagnostics
from rann_agent.core.healer import SystemHealer

__all__ = ["Jarvis"]

_STATUS_RE = re.compile(
    r"\b(status|health\w*|kesehatan|sehat\w*|diagnos\w*|cek sistem|system check|"
    r"kondisi|evaluasi|evaluate|evaluation|self[- ]?eval\w*)\b",
    re.IGNORECASE,
)
_HEAL_RE = re.compile(
    r"\b(perbaiki|perbaikin|benerin|fix|heal|repair|pulihkan)\b.{0,20}"
    r"\b(sistem|system|diri|dirimu|sendiri|yourself|self)\b|"
    r"\b(heal|self[- ]?heal|fix yourself|perbaiki diri|pulihkan sistem)\b",
    re.IGNORECASE,
)


class Jarvis:
    """Autonomous assistant: chat + system evaluation + self-healing + voice."""

    def __init__(
        self,
        config=None,
        workspace_root: str | None = None,
        user_id: str = "jarvis",
        voice=None,
        allow_install: bool = False,
        on_event: Callable[[str, Any], None] | None = None,
    ):
        self.config = config
        self.workspace_root = workspace_root
        self.user_id = user_id
        self.voice = voice
        self.allow_install = allow_install
        self.on_event = on_event or (lambda kind, data: None)
        self.history: list[dict[str, str]] = []
        self._agent = None

    # -- conversation history ----------------------------------------------
    def _history_context(self, limit: int = 6) -> str | None:
        """Render recent turns so the agent keeps the conversation going."""
        if not self.history:
            return None
        lines = [f"{item['role']}: {item['text']}" for item in self.history[-limit:]]
        return "Recent conversation:\n" + "\n".join(lines)

    def _record(self, user_text: str, reply: str) -> None:
        self.history.append({"role": "user", "text": (user_text or "")[:500]})
        self.history.append({"role": "assistant", "text": (reply or "")[:500]})
        if len(self.history) > 16:
            self.history = self.history[-16:]

    # -- capabilities -------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """Evaluate the system and return the diagnostics report."""
        return run_diagnostics(self.config)

    def heal(self, dry_run: bool = False) -> dict[str, Any]:
        """Run diagnostics and repair whatever is fixable."""
        healer = SystemHealer(self.config, allow_install=self.allow_install)
        return healer.heal(dry_run=dry_run)

    def _agent_instance(self):
        if self._agent is None:
            from rann_agent.core.budget import Budget
            from rann_agent.core.runtime import RuntimeAgent

            self._agent = RuntimeAgent(
                config=self.config,
                budget=Budget(max_tokens=50000, max_turns=30),
                workspace_root=self.workspace_root,
                user_id=self.user_id,
            )
        return self._agent

    # -- routing ------------------------------------------------------------
    def classify(self, text: str) -> str:
        """Return 'heal', 'status' or 'agent' for a request."""
        if _HEAL_RE.search(text):
            return "heal"
        if _STATUS_RE.search(text):
            return "status"
        return "agent"

    async def ask(self, text: str) -> str:
        """Answer a request (status, heal, or delegate to the RANN agent)."""
        text = (text or "").strip()
        if not text:
            return ""

        intent = self.classify(text)

        if intent == "heal":
            result = self.heal()
            fixed = [fix["remedy"] for fix in result["fixes"] if fix["applied"]]
            after = result["after"]
            self.on_event("heal", result)
            message = (
                f"Perbaikan selesai: {len(fixed)} diperbaiki"
                f" ({', '.join(fixed) or '-'}). "
                f"Status: {after['passed']}/{after['total']} check OK, "
                f"{after['errors']} error, {after['warnings']} warning."
            )
            return message

        if intent == "status":
            report = self.status()
            self.on_event("status", report)
            return format_report(report)

        agent = self._agent_instance()
        context = self._history_context()
        result = await agent.execute(text, context=context)
        output = result.get("output") or result.get("error") or "(no output)"
        self.on_event("agent", result)
        self._record(text, output)
        return output

    # -- voice helpers ------------------------------------------------------
    def speak(self, text: str, play: bool = True) -> Path | None:
        """Speak ``text`` through the configured voice (returns the audio file)."""
        if self.voice is None or not (text or "").strip():
            return None
        try:
            path = self.voice.speak(text, play=play)
            self.on_event("speech", {"path": str(path)})
            return path
        except Exception as exc:  # noqa: BLE001 - voice must never break the assistant
            self.on_event("speech_error", {"error": str(exc)})
            return None

    def listen(self, seconds: float = 5.0) -> str:
        """Record from the microphone and return the transcript."""
        if self.voice is None:
            raise RuntimeError("Voice is not configured")
        return self.voice.listen(seconds=seconds)

    # -- autonomous guardian ------------------------------------------------
    async def guardian(
        self,
        interval: float = 60.0,
        iterations: int | None = None,
        auto_heal: bool = True,
    ) -> list[dict[str, Any]]:
        """Evaluate the system periodically and heal fixable problems."""
        history: list[dict[str, Any]] = []
        run = 0
        while iterations is None or run < iterations:
            report = self.status()
            entry: dict[str, Any] = {"report": report}
            self.on_event("status", report)

            if auto_heal and not report["healthy"]:
                entry["heal"] = self.heal()
                self.on_event("heal", entry["heal"])

            history.append(entry)
            run += 1
            if iterations is not None and run >= iterations:
                break
            await asyncio.sleep(interval)

        return history
