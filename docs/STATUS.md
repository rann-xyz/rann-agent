# RANN Status

| Check | Result |
|-------|--------|
| Test suite | `pytest tests/` - 538 passed, 31 skipped (Docker-dependent) |
| Lint | `ruff check .` clean, `ruff format --check .` clean |
| API server | `python -m rann_agent.web.app` starts |
| Packaging | `pip install -e .` installs the `rann` CLI |
| Docker runtime tests | Skipped (no Docker daemon in CI) |

## Security status

- Authentication and authorization: implemented and covered by tests
  (`tests/auth/`, `tests/api/`, `tests/security/`).
- Execution isolation: the container backend is the default and fails closed
  when Docker is unavailable. Runtime container tests are skipped when no
  Docker daemon is reachable.
- Development backends (`fake_container`, `local`) run on the host and must
  only be used explicitly (`RANN_EXECUTION_BACKEND=fake_container`).

See `SECURITY.md` for the details.
