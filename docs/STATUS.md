# RANN Status

| Check | Result |
|-------|--------|
| Test suite | `pytest tests/` - 561 passed, 32 skipped (Docker-dependent) |
| Lint | `ruff check .` clean, `ruff format --check .` clean |
| API server | `python -m rann_agent.web.app` starts |
| Packaging | `pip install -e .` installs the `rann` CLI |
| Docker runtime tests | Skipped (no Docker daemon in CI) |

## JARVIS features

- Voice chat (TTS via gTTS/edge-tts/espeak, STT via SpeechRecognition), `rann jarvis --voice`
- System self-evaluation (`rann status`), auto-repair (`rann heal`), guardian loop (`Jarvis.guardian`)
- JARVIS phone website (`/jarvis`): browser mic -> STT -> Jarvis -> spoken reply, session auth via /api/jarvis/*

## Security status

- Authentication and authorization: implemented and covered by tests
  (`tests/auth/`, `tests/api/`, `tests/security/`).
- Execution isolation: the container backend is the default and fails closed
  when Docker is unavailable. Runtime container tests are skipped when no
  Docker daemon is reachable.
- Development backends (`fake_container`, `local`) run on the host and must
  only be used explicitly (`RANN_EXECUTION_BACKEND=fake_container`).

See `SECURITY.md` for the details.
