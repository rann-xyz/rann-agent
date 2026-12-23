"""Tests for JARVIS mode: diagnostics, self-healing, intent routing and voice hooks."""

from __future__ import annotations

import pytest

from rann_agent.core.diagnostics import format_report, run_diagnostics
from rann_agent.core.healer import SystemHealer
from rann_agent.jarvis import Jarvis
from rann_agent.voice import VoiceError, VoiceIO, detect_capabilities


class TestDiagnostics:
    def test_report_structure(self):
        report = run_diagnostics()

        assert "checks" in report
        assert report["total"] == len(report["checks"])
        assert report["passed"] <= report["total"]
        names = {c["name"] for c in report["checks"]}
        assert {
            "python",
            "core_imports",
            "config",
            "workspace",
            "database",
            "tools",
            "execution_backend",
            "memory",
            "voice",
        } <= names

    def test_format_report_is_readable(self):
        report = run_diagnostics()
        text = format_report(report)
        assert "RANN system health" in text
        assert "python" in text

    def test_missing_workspace_is_detected_and_fixable(self, tmp_path, monkeypatch):
        root = tmp_path / "does-not-exist-yet"
        monkeypatch.setenv("RANN_WORKSPACE_ROOT", str(root))

        report = run_diagnostics()
        workspace = next(c for c in report["checks"] if c["name"] == "workspace")
        assert workspace["ok"] is False
        assert workspace["fixable"] is True
        assert workspace["remedy"] == "make_workspace"

    def test_healer_creates_workspace(self, tmp_path, monkeypatch):
        root = tmp_path / "heal" / "workspaces"
        monkeypatch.setenv("RANN_WORKSPACE_ROOT", str(root))

        result = SystemHealer().heal()
        remedies = {fix["remedy"]: fix for fix in result["fixes"]}
        assert remedies["make_workspace"]["applied"] is True
        assert root.is_dir()
        assert result["after"]["passed"] > result["before"]["passed"]

    def test_healer_repairs_corrupt_database(self, tmp_path, monkeypatch):
        from rann_agent.storage.database import Database

        bad_db = tmp_path / "rann.db"
        bad_db.write_bytes(b"this is definitely not sqlite")
        monkeypatch.setenv("RANN_DB_PATH", str(bad_db))
        Database.reset()

        result = SystemHealer().heal()

        remedies = {fix["remedy"]: fix for fix in result["fixes"]}
        assert remedies["repair_database"]["applied"] is True
        backups = list(tmp_path.glob("rann.db.corrupt-*"))
        assert backups, "corrupt database should be kept aside, not deleted"
        # A fresh, usable database exists again
        db_check = next(c for c in result["after"]["checks"] if c["name"] == "database")
        assert db_check["ok"] is True
        Database.reset()


class TestJarvisRouting:
    def test_classify(self):
        jarvis = Jarvis()
        assert jarvis.classify("status sistem") == "status"
        assert jarvis.classify("how healthy is the system?") == "status"
        assert jarvis.classify("perbaiki sistem") == "heal"
        assert jarvis.classify("fix yourself") == "heal"
        assert jarvis.classify("create a file hello.txt") == "agent"

    async def test_ask_status_returns_report(self):
        jarvis = Jarvis()
        answer = await jarvis.ask("status sistem")
        assert "RANN system health" in answer

    async def test_ask_heal_triggers_healer(self, tmp_path, monkeypatch):
        root = tmp_path / "ws"
        monkeypatch.setenv("RANN_WORKSPACE_ROOT", str(root))

        answer = await Jarvis().ask("perbaiki sistem")
        assert "Perbaikan selesai" in answer
        assert root.is_dir()

    async def test_ask_agent_delegates(self):
        class FakeAgent:
            async def execute(self, text, context=None):
                return {"done": True, "output": f"agent handled: {text}"}

        jarvis = Jarvis()
        jarvis._agent = FakeAgent()
        assert await jarvis.ask("hello world") == "agent handled: hello world"

    async def test_conversation_history_is_passed_to_agent(self):
        seen: list[dict] = []

        class RecordingAgent:
            async def execute(self, text, context=None):
                seen.append({"text": text, "context": context})
                return {"output": f"answer to {text}"}

        jarvis = Jarvis()
        jarvis._agent = RecordingAgent()
        await jarvis.ask("first question")
        await jarvis.ask("second question")

        assert seen[0]["context"] is None
        assert "first question" in seen[1]["context"]
        assert "answer to first question" in seen[1]["context"]


class TestVoiceHooks:
    def test_capabilities_shape(self):
        caps = detect_capabilities()
        assert "tts" in caps.to_dict()
        assert isinstance(caps.stt, bool)
        assert isinstance(caps.ffmpeg, bool)

    def test_empty_text_raises(self, tmp_path):
        voice = VoiceIO(output_dir=tmp_path)
        with pytest.raises(VoiceError):
            voice.synthesize("   ")

    def test_jarvis_speak_uses_voice(self):
        calls = []

        class FakeVoice:
            def speak(self, text, play=True):
                calls.append(text)
                return "/tmp/fake.mp3"

        jarvis = Jarvis(voice=FakeVoice())
        path = jarvis.speak("hello there")
        assert path == "/tmp/fake.mp3"
        assert calls == ["hello there"]

    def test_jarvis_speak_without_voice_returns_none(self):
        assert Jarvis().speak("hello") is None
