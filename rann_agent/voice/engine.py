"""Voice I/O (text-to-speech and speech-to-text).

Backends are picked at runtime, best first:

- TTS: ``edge-tts`` (natural voices, optional), ``gTTS``, ``espeak``
- STT: ``SpeechRecognition`` (Google Web Speech API, needs network)
- Audio conversion: ``ffmpeg`` (16 kHz mono WAV)
- Microphone capture: ``sounddevice`` + ``numpy`` (optional, desktop only)
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path

__all__ = ["VoiceCapabilities", "VoiceError", "VoiceIO", "detect_capabilities"]


class VoiceError(RuntimeError):
    """Raised when a voice backend is missing or a speech operation fails."""


@dataclass
class VoiceCapabilities:
    """Which voice backends are available on this machine."""

    tts: str | None
    stt: bool
    ffmpeg: bool
    microphone: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "tts": self.tts,
            "stt": self.stt,
            "ffmpeg": self.ffmpeg,
            "microphone": self.microphone,
        }

    @property
    def ready(self) -> bool:
        return self.tts is not None


def _has_module(name: str) -> bool:
    try:
        __import__(name)
        return True
    except Exception:
        return False


def _tts_backend() -> str | None:
    if _has_module("gtts"):
        return "gtts"
    if _has_module("edge_tts"):
        return "edge-tts"
    if shutil.which("espeak") or shutil.which("espeak-ng"):
        return "espeak"
    return None


def detect_capabilities() -> VoiceCapabilities:
    """Inspect the machine and report which voice features will work."""
    mic = _has_module("sounddevice") and _has_module("numpy")
    try:
        import speech_recognition  # noqa: F401

        stt = True
    except Exception:
        stt = False
    return VoiceCapabilities(
        tts=_tts_backend(),
        stt=stt,
        ffmpeg=shutil.which("ffmpeg") is not None,
        microphone=mic,
    )


class VoiceIO:
    """High-level voice interface used by the CLI and Jarvis."""

    def __init__(
        self,
        lang: str = "en",
        voice: str | None = None,
        output_dir: str | Path | None = None,
    ):
        self.lang = lang
        self.voice = voice
        self.output_dir = (
            Path(output_dir) if output_dir else Path(tempfile.gettempdir()) / "rann_voice"
        )
        self.output_dir.mkdir(parents=True, exist_ok=True)

    # -- text to speech -----------------------------------------------------
    def synthesize(self, text: str, output_path: str | Path | None = None) -> Path:
        """Convert text to an audio file and return its path."""
        text = (text or "").strip()
        if not text:
            raise VoiceError("Nothing to say (empty text)")

        out = (
            Path(output_path)
            if output_path
            else self.output_dir / f"speech_{uuid.uuid4().hex[:8]}.mp3"
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        errors: list[str] = []

        # 1) gTTS - reliable, needs network
        try:
            from gtts import gTTS

            gTTS(text=text, lang=self.lang).save(str(out))
            if out.exists() and out.stat().st_size > 0:
                return out
        except Exception as exc:  # noqa: BLE001 - try the next backend
            errors.append(f"gtts: {exc}")

        # 2) edge-tts - nicer voices, optional dependency
        try:
            import edge_tts

            voice = self.voice or self._edge_voice()
            asyncio.run(edge_tts.Communicate(text, voice).save(str(out)))
            if out.exists() and out.stat().st_size > 0:
                return out
        except Exception as exc:  # noqa: BLE001
            errors.append(f"edge-tts: {exc}")

        # 3) espeak - offline fallback
        exe = shutil.which("espeak") or shutil.which("espeak-ng")
        if exe:
            wav_path = out.with_suffix(".wav")
            try:
                subprocess.run(
                    [exe, "-w", str(wav_path), text],
                    check=True,
                    capture_output=True,
                    timeout=120,
                )
                return wav_path
            except Exception as exc:  # noqa: BLE001
                errors.append(f"espeak: {exc}")

        raise VoiceError("No TTS backend available (pip install gtts). " + "; ".join(errors))

    def _edge_voice(self) -> str:
        if str(self.lang).lower().startswith("id"):
            return "id-ID-GadisNeural"
        return "en-US-AriaNeural"

    def speak(self, text: str, output_path: str | Path | None = None, play: bool = True) -> Path:
        """Synthesize ``text`` and optionally play it."""
        path = self.synthesize(text, output_path)
        if play:
            self.play(path)
        return path

    def play(self, audio_path: str | Path) -> bool:
        """Play an audio file with whatever player is installed."""
        path = Path(audio_path)
        players = [
            ("ffplay", ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]),
            ("afplay", ["afplay"]),
            ("aplay", ["aplay", "-q"]),
            ("mpg123", ["mpg123", "-q"]),
        ]
        for exe, base in players:
            if shutil.which(exe):
                try:
                    subprocess.run(base + [str(path)], capture_output=True, timeout=300)
                    return True
                except Exception:  # noqa: BLE001, S112
                    continue
        return False

    # -- speech to text -----------------------------------------------------
    def to_wav(self, src: str | Path, dst: str | Path | None = None) -> Path:
        """Return a 16 kHz mono WAV copy of ``src`` (converted with ffmpeg)."""
        src = Path(src)
        if not src.exists():
            raise VoiceError(f"Audio file not found: {src}")
        if src.suffix.lower() == ".wav":
            return src
        if shutil.which("ffmpeg") is None:
            raise VoiceError("ffmpeg is required to convert audio (apt install ffmpeg)")
        out = Path(dst) if dst else src.with_suffix(".wav")
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(out),
                ],
                check=True,
                capture_output=True,
                timeout=180,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode(errors="replace").strip()[-200:]
            raise VoiceError(f"Could not decode audio file: {detail or exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise VoiceError("Audio conversion timed out") from exc
        return out

    def transcribe(self, audio_path: str | Path, language: str | None = None) -> str:
        """Transcribe an audio file to text."""
        wav_path = self.to_wav(audio_path)
        try:
            import speech_recognition as sr
        except ImportError as exc:
            raise VoiceError(
                "STT needs the SpeechRecognition package: pip install SpeechRecognition"
            ) from exc

        recognizer = sr.Recognizer()
        try:
            with sr.AudioFile(str(wav_path)) as source:
                audio = recognizer.record(source)
        except Exception as exc:  # noqa: BLE001 - unreadable audio file
            raise VoiceError(f"Could not read audio file: {exc}") from exc

        stt_lang = language or ("id-ID" if str(self.lang).lower().startswith("id") else "en-US")
        try:
            return recognizer.recognize_google(audio, language=stt_lang)
        except sr.UnknownValueError:
            return ""
        except sr.RequestError as exc:
            raise VoiceError(f"STT service unavailable: {exc}") from exc

    def listen(self, seconds: float = 5.0, language: str | None = None) -> str:
        """Record from the microphone and transcribe it."""
        if not detect_capabilities().microphone:
            raise VoiceError(
                "Microphone capture needs 'sounddevice' and numpy: pip install sounddevice numpy"
            )
        import numpy as np
        import sounddevice as sd

        rate = 16000
        recording = sd.rec(int(seconds * rate), samplerate=rate, channels=1, dtype="int16")
        sd.wait()

        path = self.output_dir / f"input_{uuid.uuid4().hex[:8]}.wav"
        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(rate)
            wav_file.writeframes(np.asarray(recording).tobytes())

        return self.transcribe(path, language=language)

    def describe(self) -> dict[str, object]:
        info: dict[str, object] = dict(detect_capabilities().to_dict())
        info["lang"] = self.lang
        info["output_dir"] = str(self.output_dir)
        return info
