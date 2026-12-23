"""
RANN Execution Backend - Secure Isolation Layer

This module provides secure isolation between the API process and agent execution.

SECURITY NOTICE:
- LocalExecutionBackend: DEVELOPMENT ONLY
- ContainerExecutionBackend: Required for production
- Execution MUST fail closed if container runtime unavailable
- NO environment variable inheritance
- NO host filesystem access
- NO network when disabled
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Optional

# ============================================================================
# STATUS ENUMERATIONS
# ============================================================================


class ExecutionStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    CONTAINER_ERROR = "container_error"
    RESOURCE_LIMITED = "resource_limited"


# ============================================================================
# RESOURCE & POLICY DEFINITIONS
# ============================================================================


@dataclass
class ResourcePolicy:
    timeout_seconds: int = 60
    memory_bytes: int = 256 * 1024 * 1024
    cpu_shares: int = 512
    pid_limit: int = 10
    max_output_bytes: int = 1024 * 1024
    disk_quota_bytes: int = 100 * 1024 * 1024


@dataclass
class ExecutionPolicy:
    network_allowed: bool = False
    resource_limits: ResourcePolicy = field(default_factory=ResourcePolicy)
    allowed_env: dict[str, str] = field(
        default_factory=lambda: {
            "PATH": "/usr/bin:/bin",
            "HOME": "/tmp/rann_workspace",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
        }
    )
    allowed_paths: list[str] = field(default_factory=lambda: ["/tmp", "/workspace"])


# ============================================================================
# EXECUTION JOBS
# ============================================================================


@dataclass
class ExecutionJob:
    """
    A unit of work for the execution backend.

    SECURITY: All identity fields are SERVER-DERIVED only.
    Client-provided identity fields are IGNORED.
    """

    job_id: str
    user_id: str  # SERVER-DERIVED from authenticated session
    run_id: str  # SERVER-DERIVED from server
    workspace_id: str
    command: str
    policy: ExecutionPolicy = field(default_factory=ExecutionPolicy)
    workspace_path: str | None = None  # host path mounted/used as the working directory
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    status: ExecutionStatus = ExecutionStatus.QUEUED
    started_at: datetime | None = None
    completed_at: datetime | None = None
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    killed: bool = False
    container_id: str | None = None


@dataclass
class ExecutionResult:
    success: bool
    stdout: str
    stderr: str
    exit_code: int | None
    duration_seconds: float
    status: ExecutionStatus
    job_id: str
    killed: bool = False


# ============================================================================
# EXECUTION BACKEND INTERFACE
# ============================================================================


class ExecutionBackend:
    """Abstract interface for execution backends."""

    DEVELOPMENT_ONLY: bool = False
    REQUIRE_CONTAINER: bool = False

    async def submit(self, job: ExecutionJob) -> str:
        raise NotImplementedError

    async def get_status(self, job_id: str) -> ExecutionStatus:
        raise NotImplementedError

    async def get_result(self, job_id: str) -> ExecutionResult:
        raise NotImplementedError

    async def cancel(self, job_id: str) -> bool:
        raise NotImplementedError

    def is_available(self) -> bool:
        """Check if backend is available for production use."""
        return False


# ============================================================================
# LOCAL EXECUTION BACKEND (DEVELOPMENT ONLY)
# ============================================================================


def kill_process_tree(proc) -> None:
    """Kill a subprocess together with its children (its process group)."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


class LocalExecutionBackend(ExecutionBackend):
    """
    Local subprocess execution backend.

    ⚠️  DEVELOPMENT ONLY ⚠️
    This backend runs in the same process space.

    NOT A SANDBOX. FOR PRODUCTION, USE ContainerExecutionBackend.
    """

    DEVELOPMENT_ONLY = True
    REQUIRE_CONTAINER = False  # Can run without container

    def __init__(self):
        self._jobs: dict[str, ExecutionJob] = {}
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def is_available(self) -> bool:
        """Available but marked DEVELOPMENT_ONLY."""
        return True

    async def submit(self, job: ExecutionJob) -> str:
        job.status = ExecutionStatus.RUNNING
        job.started_at = datetime.now(timezone.utc)
        self._jobs[job.job_id] = job
        self._tasks[job.job_id] = asyncio.create_task(self._execute_job(job))
        return job.job_id

    async def _execute_job(self, job: ExecutionJob):
        try:
            # Build safe environment - NO os.environ inheritance
            env = dict(job.policy.allowed_env)

            # Use the job's workspace when provided, otherwise an isolated temp dir
            if job.workspace_path:
                workspace = Path(job.workspace_path)
                workspace.mkdir(parents=True, exist_ok=True)
                ephemeral_workspace = False
            else:
                workspace = Path(f"/tmp/rann_ws_{job.job_id}")
                workspace.mkdir(parents=True, exist_ok=True)
                ephemeral_workspace = True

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
                    # Kill the whole process group (children keep the pipes open)
                    kill_process_tree(proc)
                    try:
                        stdout, stderr = await asyncio.wait_for(communicate, timeout=5)
                    except asyncio.TimeoutError:
                        communicate.cancel()
                        stdout, stderr = b"", b""
                    job.status = ExecutionStatus.TIMEOUT
                    job.killed = True
                    job.exit_code = -1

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
                    job.exit_code = proc.returncode
                    job.killed = True
                else:
                    job.exit_code = proc.returncode
                    job.status = ExecutionStatus.COMPLETED

            finally:
                if ephemeral_workspace:
                    shutil.rmtree(workspace, ignore_errors=True)

        except Exception as e:
            job.status = ExecutionStatus.FAILED
            job.stderr = str(e)
            job.exit_code = 1

        finally:
            job.completed_at = datetime.now(timezone.utc)
            if job.job_id in self._processes:
                del self._processes[job.job_id]

    async def get_status(self, job_id: str) -> ExecutionStatus:
        job = self._jobs.get(job_id)
        return job.status if job else ExecutionStatus.FAILED

    async def get_result(self, job_id: str) -> ExecutionResult:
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

        # Wait for the background task to finish before reporting a result.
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


# ============================================================================
# CONTAINER EXECUTION BACKEND (PRODUCTION)
# ============================================================================


class ContainerExecutionBackend(ExecutionBackend):
    """
    Container-based execution backend for production.

    This backend provides OS-level isolation through containers.

    Requirements:
    - Docker CLI or compatible container runtime
    - Network permissions to create containers
    - Access to container image
    """

    DEVELOPMENT_ONLY = False
    REQUIRE_CONTAINER = True

    def __init__(self):
        self._jobs: dict[str, ExecutionJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._check_docker()

    def _check_docker(self):
        """Check that the Docker CLI exists AND the daemon is reachable."""
        self._docker_available = shutil.which("docker") is not None
        if self._docker_available:
            try:
                result = subprocess.run(
                    ["docker", "version", "--format", "{{.Server.Version}}"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                output = f"{result.stdout}{result.stderr}".lower()
                self._docker_available = (
                    result.returncode == 0
                    and bool(result.stdout.strip())
                    and "cannot connect" not in output
                )
            except Exception:
                self._docker_available = False

    def is_available(self) -> bool:
        """Check if container runtime is available."""
        return self._docker_available

    async def submit(self, job: ExecutionJob) -> str:
        """Submit job for container execution. FAIL CLOSED if unavailable."""
        if not self._docker_available:
            raise RuntimeError(
                "FAIL CLOSED: ContainerExecutionBackend unavailable. "
                "Docker runtime not found. "
                "Set RANN_EXECUTION_BACKEND=fake_container for development testing only."
            )

        job.status = ExecutionStatus.RUNNING
        job.started_at = datetime.now(timezone.utc)
        self._jobs[job.job_id] = job
        self._tasks[job.job_id] = asyncio.create_task(self._run_job(job))
        return job.job_id

    async def _run_job(self, job: ExecutionJob):
        try:
            await self._execute_in_container(job)
        except Exception as e:
            job.status = ExecutionStatus.FAILED
            job.stderr = str(e)
            job.completed_at = datetime.now(timezone.utc)

    async def _execute_in_container(self, job: ExecutionJob):
        """Execute job in Docker container with full isolation."""

        # Use the job's workspace when provided, otherwise an isolated temp dir
        ephemeral_workspace = job.workspace_path is None
        if ephemeral_workspace:
            host_workspace = Path(f"/tmp/rann_container_ws_{job.job_id}")
        else:
            host_workspace = Path(job.workspace_path)
        host_workspace.mkdir(parents=True, exist_ok=True)

        # Generate unique container ID with timestamp for uniqueness
        container_name = f"rann_exec_{job.job_id[:8]}_{uuid.uuid4().hex[:8]}"

        container_created = False
        try:
            # Build docker run command with security options
            docker_cmd = self._build_container_command(job, host_workspace, container_name)

            # Execute docker command
            proc = await asyncio.create_subprocess_exec(
                *docker_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            self._jobs[job.job_id].container_id = container_name
            container_created = True

            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=job.policy.resource_limits.timeout_seconds
                )

                job.stdout = stdout.decode()[: job.policy.resource_limits.max_output_bytes]
                job.stderr = stderr.decode()

                if proc.returncode == 0:
                    job.status = ExecutionStatus.COMPLETED
                elif proc.returncode == 137:  # SIGKILL (typically OOM)
                    job.status = ExecutionStatus.FAILED
                    job.stderr += " (killed by OOM killer)"
                elif proc.returncode == -9:  # SIGKILL (we killed it)
                    job.status = ExecutionStatus.TIMEOUT
                    job.killed = True
                else:
                    job.status = ExecutionStatus.FAILED

                job.exit_code = proc.returncode

            except asyncio.TimeoutError:
                # Kill container on timeout
                await self._kill_container(container_name)
                job.status = ExecutionStatus.TIMEOUT
                job.killed = True
                job.exit_code = -1
                job.stderr = "Execution timed out"

            except Exception as e:
                # Ensure container is cleaned up on unexpected errors
                if container_created:
                    await self._kill_container(container_name)
                job.status = ExecutionStatus.FAILED
                job.stderr = f"Execution error: {e}"
                job.exit_code = 1

        finally:
            # Cleanup ephemeral host workspace only (never the project workspace)
            if ephemeral_workspace:
                shutil.rmtree(host_workspace, ignore_errors=True)

        job.completed_at = datetime.now(timezone.utc)

    def _build_container_command(
        self, job: ExecutionJob, workspace: Path, container_name: str
    ) -> list[str]:
        """Build secure Docker run command."""

        # Base docker run command
        cmd = [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
        ]

        # Security: no new privileges
        cmd.extend(["--security-opt", "no-new-privileges"])

        # Security: drop all capabilities
        cmd.extend(["--cap-drop", "ALL"])

        # Security: read-only root filesystem
        cmd.extend(["--read-only"])

        # Security: non-root user (UID 1000 is common non-root)
        cmd.extend(["--user", "1000:1000"])

        # Security: no host network when disabled
        if not job.policy.network_allowed:
            cmd.extend(["--network", "none"])

        # Security: limit resources
        cmd.extend(["--memory", f"{job.policy.resource_limits.memory_bytes}"])
        cmd.extend(["--memory-swap", f"{job.policy.resource_limits.memory_bytes}"])
        cmd.extend(["--cpus", str(job.policy.resource_limits.cpu_shares / 1024)])
        cmd.extend(["--pids-limit", str(job.policy.resource_limits.pid_limit)])
        cmd.extend(["--ulimit", "nofile=1024:1024"])

        # Workspace mount (only writable location)
        cmd.extend(["-v", f"{workspace}:/workspace:rw"])

        # Add tmpfs for /dev/shm (better than host /tmp mount)
        cmd.extend(["--tmpfs", "/dev/shm"])

        # Deny Docker socket access by explicitly NOT mounting it
        # No host filesystem mounts other than workspace

        # Set working directory
        cmd.extend(["-w", "/workspace"])

        # Environment allowlist only
        for key, value in job.policy.allowed_env.items():
            cmd.extend(["-e", f"{key}={value}"])

        # Python image
        cmd.append("python:3.11-slim")

        # The command to execute: strings run through /bin/sh -c (shell syntax allowed)
        if isinstance(job.command, str):
            cmd.extend(["/bin/sh", "-c", job.command])
        else:
            cmd.extend(job.command)

        return cmd

    async def _kill_container(self, container_name: str):
        """Kill and remove a container."""
        try:
            await asyncio.create_subprocess_exec("docker", "kill", container_name)
            # Container will be auto-removed due to --rm
        except Exception:
            pass

    async def get_status(self, job_id: str) -> ExecutionStatus:
        job = self._jobs.get(job_id)
        return job.status if job else ExecutionStatus.FAILED

    async def get_result(self, job_id: str) -> ExecutionResult:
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
        """Cancel execution by killing container."""
        job = self._jobs.get(job_id)
        if not job:
            return False

        container_name = job.container_id
        if container_name:
            try:
                await self._kill_container(container_name)
            except Exception:
                pass

        job.status = ExecutionStatus.CANCELLED
        job.killed = True
        job.completed_at = datetime.now(timezone.utc)
        return True


# ===========================================================================#
# FACTORY FUNCTION
# ===========================================================================#


def get_execution_backend() -> ExecutionBackend:
    """
    Get the configured execution backend.

    Backend selection (RANN_EXECUTION_BACKEND):
    1. container (DEFAULT, production) -> ContainerExecutionBackend (Docker required)
    2. fake_container (development)    -> FakeContainerBackend (host subprocess, NOT a sandbox)
    3. local (development)             -> LocalExecutionBackend (host subprocess, least isolation)

    FAIL CLOSED behavior:
    - The default is the container backend; if Docker is unavailable it raises RuntimeError.
    - Development backends must be selected explicitly, never implicitly.
    - Unknown values raise ValueError instead of silently downgrading to a weaker backend.
    """
    backend_type = os.environ.get("RANN_EXECUTION_BACKEND", "container").strip().lower()

    if backend_type in ("container", "docker"):
        backend = ContainerExecutionBackend()
        if not backend.is_available():
            raise RuntimeError(
                "FAIL CLOSED: ContainerExecutionBackend unavailable. "
                "Docker runtime not found. "
                "Set RANN_EXECUTION_BACKEND=fake_container for development testing only or "
                "install Docker for production isolation."
            )
        return backend
    if backend_type == "fake_container":
        # Development only: host subprocess, NOT a security sandbox
        return FakeContainerBackend()
    if backend_type == "local":
        # Development only: least secure backend
        return LocalExecutionBackend()

    raise ValueError(
        f"Unknown RANN_EXECUTION_BACKEND={backend_type!r}. "
        "Valid values: container (default), fake_container, local."
    )


# Public re-exports (imported late to avoid a circular import at module load)
from rann_agent.execution.fake_container import FakeContainerBackend  # noqa: E402

__all__ = [
    "ExecutionStatus",
    "ResourcePolicy",
    "ExecutionPolicy",
    "ExecutionJob",
    "ExecutionResult",
    "ExecutionBackend",
    "LocalExecutionBackend",
    "ContainerExecutionBackend",
    "FakeContainerBackend",
    "get_execution_backend",
]
