"""CLI commands for JARVIS mode: diagnostics, self-healing and voice chat."""

from __future__ import annotations

import asyncio
import json

import click

from rann_agent.core.diagnostics import format_report, run_diagnostics
from rann_agent.core.healer import SystemHealer


def register_jarvis_commands(cli):
    """Attach the status / heal / jarvis / voice commands to the CLI."""

    @cli.command("status")
    @click.option("--json", "as_json", is_flag=True, help="Print the report as JSON")
    @click.option("--live", is_flag=True, help="Also make a real LLM call")
    def status_cmd(as_json: bool, live: bool):
        """Evaluate the system and print a health report."""
        report = run_diagnostics()

        if live:
            from rann_agent.core.diagnostics import check_llm_live

            check = asyncio.run(check_llm_live())
            report["checks"].append(check.to_dict())
            report["total"] += 1
            if check.ok:
                report["passed"] += 1
            else:
                report["errors"] += 1
                report["ok"] = False

        if as_json:
            click.echo(json.dumps(report, indent=2))
        else:
            click.echo(format_report(report))

        if not report["ok"]:
            raise SystemExit(1)

    @cli.command("heal")
    @click.option("--dry-run", is_flag=True, help="Show what would be repaired")
    @click.option(
        "--install",
        "allow_install",
        is_flag=True,
        help="Allow pip installs for optional voice dependencies",
    )
    def heal_cmd(dry_run: bool, allow_install: bool):
        """Diagnose the system and automatically repair what is fixable."""
        result = SystemHealer(allow_install=allow_install).heal(dry_run=dry_run)
        before, after = result["before"], result["after"]

        click.echo(f"Before: {before['passed']}/{before['total']} checks OK")
        for fix in result["fixes"]:
            mark = "fixed" if fix["applied"] else "skipped"
            click.echo(f"  - {fix['remedy']}: {mark} ({fix['detail']})")
        if not result["fixes"]:
            click.echo("  nothing fixable found")
        click.echo(f"After:  {after['passed']}/{after['total']} checks OK")

        if not after["ok"]:
            raise SystemExit(1)

    @cli.command("jarvis")
    @click.option("--once", default=None, help="Ask one question and exit")
    @click.option("--voice", is_flag=True, help="Speak replies and listen from the microphone")
    @click.option("--lang", default="en", help="Voice language (en/id)")
    @click.option("--workspace", default=None, help="Working directory for the agent")
    @click.option("--seconds", default=5.0, help="Microphone capture length per voice turn")
    def jarvis_cmd(once: str | None, voice: bool, lang: str, workspace: str | None, seconds: float):
        """JARVIS assistant: chat, evaluate the system, repair itself, speak replies."""
        from rann_agent.jarvis import Jarvis
        from rann_agent.voice import VoiceIO

        voice_io = VoiceIO(lang=lang) if voice else None
        jarvis = Jarvis(workspace_root=workspace, voice=voice_io)

        if once is not None:
            answer = asyncio.run(jarvis.ask(once))
            click.echo(answer)
            if voice_io:
                jarvis.speak(answer)
            return

        click.echo("RANN JARVIS — type 'exit' to quit. Try: status sistem / perbaiki sistem")
        while True:
            try:
                if voice_io:
                    text = voice_io.listen(seconds=seconds)
                    click.echo(f"you (voice): {text}")
                else:
                    text = click.prompt("you", prompt_suffix="> ", default="").strip()
            except (KeyboardInterrupt, EOFError):
                click.echo("\nbye")
                break
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                click.echo(f"voice error: {exc}")
                continue

            if not text:
                continue
            if text.lower() in {"exit", "quit", "keluar"}:
                break

            answer = asyncio.run(jarvis.ask(text))
            click.echo(f"jarvis: {answer}")
            if voice_io:
                jarvis.speak(answer)

    @cli.group("voice")
    def voice_group():
        """Voice utilities: text-to-speech and speech-to-text."""

    @voice_group.command("say")
    @click.argument("text")
    @click.option("--lang", default="en", help="Language code (en/id)")
    @click.option("--out", default=None, help="Output audio file")
    @click.option("--play/--no-play", default=True, help="Play the audio after synthesis")
    def voice_say(text: str, lang: str, out: str | None, play: bool):
        """Synthesize speech for a piece of text."""
        from rann_agent.voice import VoiceIO

        path = VoiceIO(lang=lang).speak(text, output_path=out, play=play)
        click.echo(str(path))

    @voice_group.command("transcribe")
    @click.argument("audio")
    @click.option("--lang", default=None, help="STT language code (default: en-US)")
    def voice_transcribe(audio: str, lang: str | None):
        """Transcribe an audio file to text."""
        from rann_agent.voice import VoiceIO

        click.echo(VoiceIO().transcribe(audio, language=lang))

    @voice_group.command("capabilities")
    def voice_capabilities():
        """Show which voice backends are available."""
        from rann_agent.voice import detect_capabilities

        click.echo(json.dumps(detect_capabilities().to_dict(), indent=2))
