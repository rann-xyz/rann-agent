# RANN Security Model

This document describes what the code actually enforces. Anything not listed
here should be treated as unimplemented.

## Status

| Area | Status | Notes |
|------|--------|-------|
| Authentication | Implemented | Cookie sessions, PBKDF2-HMAC-SHA256 (600k), one active session per user |
| Authorization | Implemented | Every project-scoped endpoint verifies ownership |
| Execution isolation | Implemented, runtime-unverified | Container backend is the default and fails closed; Docker runtime tests are skipped when no Docker daemon is available |
| Workspace isolation | Implemented | Tools are scoped to the project workspace (`RANN_WORKSPACE_ROOT`) |
| SSRF protection | Implemented | `web_extract` refuses loopback/private/link-local URLs |
| CSRF | Partial | Cookie is `SameSite=Lax`; there is no CSRF token header check |

## Authentication

- Passwords: PBKDF2-HMAC-SHA256, 600,000 iterations, 32-byte salt.
- Sessions: random 256-bit session id in an `HttpOnly`, `SameSite=Lax` cookie
  (`Secure` by default; set `ENVIRONMENT=development` for plain HTTP).
- Session expiry is checked on every request; revoked sessions and disabled
  accounts are rejected.
- Login and registration are rate limited per client IP (in-memory).

## Authorization

- Project, file, terminal-session and agent-session endpoints all verify that
  the project belongs to the authenticated user (404 for unknown projects,
  403 for other users' projects).
- User identity is always derived from the session cookie. `X-User-ID` headers
  and body fields are ignored.

## Execution

All agent-controlled command execution goes through `rann_agent.execution`:

| `RANN_EXECUTION_BACKEND` | Backend | Isolation |
|---|---|---|
| `container` (default) | `ContainerExecutionBackend` | Docker: `--cap-drop ALL`, `--no-new-privileges`, `--read-only`, `--user 1000:1000`, `--network none`, memory/CPU/PID limits, env allowlist |
| `fake_container` | `FakeContainerBackend` | **Development only** - host subprocess, not a sandbox |
| `local` | `LocalExecutionBackend` | **Development only** - host subprocess, least isolation |

- The default is `container`. If Docker is unavailable the backend raises
  `RuntimeError("FAIL CLOSED ...")` instead of silently running commands on the host.
- Unknown values of `RANN_EXECUTION_BACKEND` raise `ValueError` (no silent downgrade).
- The container mounts only the project workspace at `/workspace`; the Docker
  socket is never mounted.
- Jobs are bound to the project workspace; strings are split with `shlex` and
  executed without a shell.

### Runtime verification

`tests/security/test_execution_isolation.py` contains container integration
tests. They are skipped automatically when no Docker daemon is reachable.

```bash
pytest tests/security/ -v
```

## Known limitations

- In-memory rate limiting is per-process (use a shared store for multi-worker deployments).
- No CSRF token check; state-changing requests rely on `SameSite=Lax` cookies.
- Terminal WebSocket and agent WebSocket require Docker sandbox containers.
