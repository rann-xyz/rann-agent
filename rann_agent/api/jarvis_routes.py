"""JARVIS phone: a telephone-style web UI plus voice/text endpoints.

Routes:
- ``GET  /jarvis``                 -> the phone page (self-contained HTML)
- ``POST /api/jarvis/text``        -> text message -> reply (+ spoken audio)
- ``POST /api/jarvis/voice``       -> audio upload -> transcript + reply + spoken audio
- ``GET  /api/jarvis/audio/{name}`` -> generated speech file
"""

from __future__ import annotations

import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from rann_agent.api.jarvis_html import JARVIS_HTML
from rann_agent.auth.router import AuthUser, require_auth
from rann_agent.core.diagnostics import workspace_root
from rann_agent.jarvis import Jarvis
from rann_agent.voice import VoiceError, VoiceIO

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["jarvis"])

AUDIO_DIR = Path(tempfile.gettempdir()) / "rann_jarvis_audio"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_REPLY_CHARS = 1500

_JARVIS_LOCK = threading.Lock()
_JARVIS_CACHE: dict[str, Jarvis] = {}


def _jarvis_for(user_id: str) -> Jarvis:
    """Return a cached Jarvis bound to the user's own workspace.

    Every user gets ``<workspace_root>/jarvis-<user_id>`` so the agent never
    works in (or writes to) the server's own directory, and consecutive
    messages share one conversation history.
    """
    with _JARVIS_LOCK:
        jarvis = _JARVIS_CACHE.get(user_id)
        if jarvis is None:
            workspace = Path(workspace_root()) / f"jarvis-{user_id}"
            workspace.mkdir(parents=True, exist_ok=True)
            jarvis = Jarvis(workspace_root=str(workspace), user_id=user_id)
            _JARVIS_CACHE[user_id] = jarvis
        return jarvis


def _audio_dir() -> Path:
    """Return the audio dir, pruning files older than an hour."""
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - 3600
    for entry in AUDIO_DIR.glob("*"):
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                entry.unlink()
        except OSError:
            pass
    return AUDIO_DIR


def _synthesize(voice: VoiceIO, text: str) -> str | None:
    """Synthesize ``text`` to speech; returns the file name (or None)."""
    try:
        out = _audio_dir() / f"reply_{uuid.uuid4().hex[:12]}.mp3"
        path = voice.synthesize(text[:MAX_REPLY_CHARS], output_path=out)
        return path.name
    except Exception as exc:  # noqa: BLE001 - voice is best effort
        logger.warning("jarvis_tts_failed", error=str(exc))
        return None


@router.get("/jarvis", response_class=HTMLResponse)
async def jarvis_page() -> HTMLResponse:
    """Telephone-style web UI for JARVIS."""
    return HTMLResponse(JARVIS_HTML)


@router.post("/api/jarvis/text")
async def jarvis_text(payload: dict[str, Any], user: AuthUser = Depends(require_auth)):
    """Handle a typed message and return the reply (with optional audio)."""
    message = str(payload.get("message") or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="message is required")

    jarvis = _jarvis_for(user.id)
    reply = await jarvis.ask(message)

    voice = VoiceIO(lang=str(payload.get("lang") or "id"))
    audio = _synthesize(voice, reply)
    return {"reply": reply, "audio": f"/api/jarvis/audio/{audio}" if audio else None}


@router.post("/api/jarvis/voice")
async def jarvis_voice(
    file: UploadFile = File(...),
    lang: str = Form("id"),
    user: AuthUser = Depends(require_auth),
):
    """Transcribe uploaded speech, ask JARVIS and speak the answer."""
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty audio upload")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="audio too large")

    suffix = Path(file.filename or "speech.webm").suffix or ".webm"
    src = _audio_dir() / f"in_{uuid.uuid4().hex[:12]}{suffix}"
    src.write_bytes(data)

    voice = VoiceIO(lang=lang)
    try:
        transcript = voice.transcribe(src)
        if not transcript.strip() and lang != "en":
            transcript = voice.transcribe(src, language="en-US")
            if transcript.strip():
                voice = VoiceIO(lang="en")
    except VoiceError as exc:
        src.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=f"speech recognition failed: {exc}")

    src.unlink(missing_ok=True)

    if not transcript.strip():
        return {
            "transcript": "",
            "reply": "Maaf, saya tidak mendengar suara. Coba lagi.",
            "audio": None,
        }

    jarvis = _jarvis_for(user.id)
    try:
        reply = await jarvis.ask(transcript)
    except Exception as exc:  # noqa: BLE001
        logger.error("jarvis_ask_failed", error=str(exc))
        raise HTTPException(status_code=500, detail=str(exc))

    audio = _synthesize(voice, reply)
    return {
        "transcript": transcript,
        "reply": reply,
        "audio": f"/api/jarvis/audio/{audio}" if audio else None,
    }


@router.get("/api/jarvis/audio/{name}")
async def jarvis_audio(name: str, user: AuthUser = Depends(require_auth)):
    """Serve a generated speech file."""
    if name.startswith(".") or "/" in name or "\\" in name or ".." in name:
        raise HTTPException(status_code=404, detail="Not found")
    path = _audio_dir() / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, media_type="audio/mpeg")
