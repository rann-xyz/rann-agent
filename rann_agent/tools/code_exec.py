"""
Code Execution Tool - Routes ALL code execution through ExecutionBackend

SECURITY: This tool NO LONGER executes code directly.
All execution routes through the ExecutionBackend abstraction.
"""

import uuid
from pathlib import Path
from typing import Any

import structlog

from rann_agent.auth.session import get_current_user_id
from rann_agent.core.security import WorkspaceGuard
from rann_agent.execution import (
    ExecutionJob,
    ExecutionPolicy,
    ExecutionStatus,
    get_execution_backend,
)
from rann_agent.tools.registry import Tool, ToolResult

logger = structlog.get_logger()


class CodeExecTool(Tool):
    """Execute Python code through isolated execution backend."""

    name = "code_exec"
    description = "Execute Python code through sandboxed execution backend"
    parameters = {
        "code": {"type": "string", "required": True},
        "timeout": {"type": "integer", "default": 30},
        "language": {"type": "string", "default": "python"},
    }

    DEFAULT_WORKSPACE = Path.cwd()

    def __init__(
        self,
        config,
        session_id: str | None = None,
        workspace_root: str | Path | None = None,
        user_id: str | None = None,
    ):
        self.config = config
        if workspace_root is not None:
            self.workspace_root = Path(workspace_root).expanduser().resolve()
        else:
            self.workspace_root = self.DEFAULT_WORKSPACE.resolve()
        self.guard = WorkspaceGuard(self.workspace_root)
        self.session_id = session_id
        self.user_id = user_id

    async def execute(
        self,
        code: str,
        timeout: int | None = None,
        language: str = "python",
        **kwargs,
    ) -> dict[str, Any]:
        """Execute Python code through ExecutionBackend.

        SECURITY: Never executes directly in API process.
        Always routes through backend for isolation.
        """

        # Server-derived identity (passed in by the authenticated request) or
        # resolved from the server-side session store
        user_id = self.user_id or await get_current_user_id(self.session_id)
        if not user_id:
            return ToolResult(
                tool=self.name,
                success=False,
                error="Authentication required - no active session",
            ).to_dict()

        # Generate server-side identifiers
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        job_id = f"exec_{uuid.uuid4().hex[:12]}"
        workspace_id = f"ws_{uuid.uuid4().hex[:8]}"

        # Create execution policy
        policy = ExecutionPolicy()
        policy.resource_limits.timeout_seconds = timeout or 30

        # Build the argv directly: works in the container (no host temp file needed)
        if language == "python":
            command = ["python3", "-c", code]
        else:
            return ToolResult(
                tool=self.name,
                success=False,
                error=f"Language not supported: {language}",
            ).to_dict()

        # Create execution job
        job = ExecutionJob(
            job_id=job_id,
            user_id=user_id,
            run_id=run_id,
            workspace_id=workspace_id,
            command=command,
            policy=policy,
            workspace_path=str(self.workspace_root),
        )

        try:
            # Get execution backend
            backend = get_execution_backend()

            # Submit to backend
            await backend.submit(job)

            # Wait for completion and get the result
            result = await backend.get_result(job_id)

            return ToolResult(
                tool=self.name,
                success=result.success,
                output=result.stdout,
                error=result.stderr if not result.success else None,
                metadata={
                    "job_id": job_id,
                    "status": result.status.value,
                    "exit_code": result.exit_code,
                    "duration": result.duration_seconds,
                },
            ).to_dict()

        except RuntimeError as e:
            if "unavailable" in str(e).lower():
                return ToolResult(
                    tool=self.name,
                    success=False,
                    error=f"Execution backend unavailable: {e}",
                ).to_dict()
            raise

        except Exception as e:
            return ToolResult(
                tool=self.name,
                success=False,
                error=f"Execution failed: {e}",
            ).to_dict()
