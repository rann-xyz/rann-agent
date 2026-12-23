"""
RANN Fake Container Runtime

A process-based development backend used when Docker is unavailable.
Provides workspace and environment isolation, timeout enforcement and cleanup.

SECURITY: This backend is NOT a sandbox. Subprocesses run on the host as the
API user, so it must never be exposed to untrusted input. Use
ContainerExecutionBackend for production isolation.
"""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timezone
from pathlib import Path

import structlog

from rann_agent.execution import (
    ExecutionBackend,
    ExecutionJob,
    ExecutionPolicy,
    ExecutionResult,
    ExecutionStatus,
    kill_process_tree,
)

logger = structlog.get_logger(__name__)


class FakeContainerBackend(ExecutionBackend):
    """
    Development backend without Docker.

    Provides:
    - Restricted environment variables (allowlist only)
    - Workspace filesystem isolation (/tmp/rann_fake_ws_<job_id>)
    - Timeout enforcement
    - Output limits
    - Cleanup after execution

    NOT a security sandbox - processes run on the host.
    """

    DEVELOPMENT_ONLY = True
    REQUIRE_CONTAINER = False  # Works without Docker

    # Defence-in-depth blocklist: obvious destructive commands are rejected.
    # This is NOT a security boundary (substring checks are trivially bypassed);
    # the container backend is the only real isolation boundary.
    FORBIDDEN_PATTERNS = [
        "rm -rf /",
        "mkfs",
        "dd if=",
        "> /dev/sd",
        "chmod 777 /",
        "/etc/passwd",
        "/etc/shadow",
        "/var/run/docker",
        "/proc/sys",
    ]

    def __init__(self):
        self._jobs: dict[str, ExecutionJob] = {}
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._workspaces: dict[str, Path] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def is_available(self) -> bool:
        """Always available - works without Docker."""
        return True

    def _is_command_allowed(self, command: str) -> tuple[bool, str]:
        """Check if command is safe to execute."""
        for pattern in self.FORBIDDEN_PATTERNS:
            if pattern in command:
                return False, f"Forbidden pattern: {pattern}"
        return True, ""

    def _build_safe_env(self, policy: ExecutionPolicy, workspace: Path) -> dict[str, str]:
        """Build a safe environment for execution (allowlist only)."""
        env = dict(policy.allowed_env)
        env["PWD"] = str(workspace)
        env["HOME"] = str(workspace)

        # Defence in depth: strip anything that looks like a secret.
        sensitive_prefixes = ("RANN_SECRET", "API_KEY", "PASSWORD", "TOKEN", "SECRET", "CREDS")
        for key in list(env.keys()):
            if key.upper().startswith(sensitive_prefixes):
                del env[key]

        return env

    async def submit(self, job: ExecutionJob) -> str:
        """Submit job for sandboxed execution."""
        job.status = ExecutionStatus.RUNNING
        job.started_at = datetime.now(timezone.utc)
        self._jobs[job.job_id] = job
        self._tasks[job.job_id] = asyncio.create_task(self._execute_job(job))
        return job.job_id

    async def _execute_job(self, job: ExecutionJob):
        """Execute job in a subprocess with restricted environment."""
        ephemeral = job.workspace_path is None
        if ephemeral:
            workspace = Path(f"/tmp/rann_fake_ws_{job.job_id}")
        else:
            workspace = Path(job.workspace_path)
        workspace.mkdir(parents=True, exist_ok=True)

        try:
            # Track workspace for cleanup
            self._workspaces[job.job_id] = workspace

            # Validate command
            allowed, reason = self._is_command_allowed(job.command)
            if not allowed:
                job.status = ExecutionStatus.FAILED
                job.stderr = f"Command blocked: {reason}"
                job.exit_code = 1
                return

            # Build safe environment
            env = self._build_safe_env(job.policy, workspace)

            # Execute with resource limits
            try:
                cmd = job.command
                if isinstance(cmd, str):
                    # Shell syntax (pipes, &&, ;) is expected in terminal commands.
                    cmd = ["/bin/sh", "-c", cmd]

                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    cwd=str(workspace),
                    start_new_session=True,
                )

                self._processes[job.job_id] = proc

                communicate = asyncio.ensure_future(proc.communicate())
                try:
                    stdout, stderr = await asyncio.wait_for(
                        asyncio.shield(communicate),
                        timeout=job.policy.resource_limits.timeout_seconds,
                    )
                except asyncio.TimeoutError:
                    # Kill the process group: children keep the pipes open
                    kill_process_tree(proc)
                    try:
                        stdout, stderr = await asyncio.wait_for(communicate, timeout=5)
                    except asyncio.TimeoutError:
                        communicate.cancel()
                        stdout, stderr = b"", b""
                    job.status = ExecutionStatus.TIMEOUT
                    job.killed = True
                    job.exit_code = -1
                    job.stderr = "Process killed due to timeout"

                stdout = stdout.decode(errors="replace")[
                    : job.policy.resource_limits.max_output_bytes
                ]
                stderr = stderr.decode(errors="replace")[
                    : job.policy.resource_limits.max_output_bytes
                ]

                job.stdout = stdout
                job.stderr = stderr
                if job.status == ExecutionStatus.TIMEOUT:
                    pass  # finalised by the timeout handler above
                elif job.status == ExecutionStatus.CANCELLED:
                    job.killed = True
                    job.exit_code = proc.returncode
                else:
                    job.exit_code = proc.returncode
                    job.status = (
                        ExecutionStatus.COMPLETED
                        if proc.returncode == 0
                        else ExecutionStatus.FAILED
                    )

            except Exception as e:
                job.status = ExecutionStatus.FAILED
                job.stderr = f"Execution error: {e}"
                job.exit_code = 1

        except Exception as e:
            job.status = ExecutionStatus.FAILED
            job.stderr = str(e)
            job.exit_code = 1
        finally:
            job.completed_at = datetime.now(timezone.utc)

            # Cleanup process reference
            if job.job_id in self._processes:
                del self._processes[job.job_id]

            # Cleanup the ephemeral workspace only (never the project workspace)
            if job.job_id in self._workspaces:
                try:
                    if ephemeral:
                        shutil.rmtree(self._workspaces[job.job_id], ignore_errors=True)
                    del self._workspaces[job.job_id]
                except Exception:
                    pass

    async def get_status(self, job_id: str) -> ExecutionStatus:
        """Get job status."""
        job = self._jobs.get(job_id)
        return job.status if job else ExecutionStatus.FAILED

    async def get_result(self, job_id: str) -> ExecutionResult:
        """Get job result (waits for the job to finish)."""
        job = self._jobs.get(job_id)
        if not job:
            return ExecutionResult(
                success=False,
                stdout="",
                stderr="Job not found",
                exit_code=None,
                duration_seconds=0,
                status=ExecutionStatus.FAILED,
                job_id=job_id,
            )

        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        duration = 0
        if job.started_at and job.completed_at:
            duration = (job.completed_at - job.started_at).total_seconds()

        return ExecutionResult(
            success=job.status == ExecutionStatus.COMPLETED,
            stdout=job.stdout,
            stderr=job.stderr,
            exit_code=job.exit_code,
            duration_seconds=duration,
            status=job.status,
            job_id=job.job_id,
            killed=job.killed,
        )

    async def cancel(self, job_id: str) -> bool:
        """Cancel execution by killing process."""
        proc = self._processes.get(job_id)
        if proc:
            try:
                kill_process_tree(proc)
                await proc.wait()
            except Exception:
                pass

        job = self._jobs.get(job_id)
        if job:
            job.status = ExecutionStatus.CANCELLED
            job.killed = True
            job.completed_at = datetime.now(timezone.utc)
            return True
        return False
