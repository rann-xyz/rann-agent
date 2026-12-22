"""
Regression tests: agent-controlled execution must route through ExecutionBackend.

Static, AST-based checks (no Docker required). These replace the previous
print-only "audit" script, which had no assertions, imported a hardcoded
developer path and therefore always "passed" as long as it could be imported.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "rann_agent"
TOOLS_DIR = PACKAGE_ROOT / "tools"

# Tools that must never run commands directly: they have to go through the
# execution backend (which is fail-closed and container-isolated by default).
EXECUTION_TOOLS = [
    "terminal.py",
    "code_exec.py",
    "git.py",
    "advanced_tools.py",
    "testing_tools.py",
    "intelligence_tools.py",
]

# Local operator-facing helpers that are NOT reachable from the agent tool
# registry: their commands only come from the local CLI user.
NON_AGENT_MODULES = {"real_terminal.py"}


def _iter_python_files(root: Path) -> list[Path]:
    return sorted(root.rglob("*.py"))


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _dotted_name(node: ast.AST) -> str | None:
    """Return a dotted name for ast.Name / ast.Attribute / ast.Call chains."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _dotted_name(node.func)
    return None


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT))


@pytest.mark.security
class TestNoShellExecutionSinks:
    """No module in the package may spawn a shell with attacker-controlled input."""

    def test_no_os_system_or_popen(self):
        offenders: list[str] = []
        for path in _iter_python_files(PACKAGE_ROOT):
            for node in ast.walk(_parse(path)):
                if isinstance(node, ast.Call) and _dotted_name(node.func) in {
                    "os.system",
                    "os.popen",
                }:
                    offenders.append(f"{_rel(path)}:{node.lineno}")
        assert not offenders, f"os.system/os.popen calls found: {offenders}"

    def test_no_shell_true_in_subprocess_calls(self):
        offenders: list[str] = []
        for path in _iter_python_files(PACKAGE_ROOT):
            for node in ast.walk(_parse(path)):
                if not isinstance(node, ast.Call):
                    continue
                for keyword in node.keywords:
                    if (
                        keyword.arg == "shell"
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value is True
                    ):
                        offenders.append(f"{_rel(path)}:{node.lineno}")
        assert not offenders, f"subprocess calls with shell=True found: {offenders}"

    def test_no_asyncio_create_subprocess_shell(self):
        offenders: list[str] = []
        for path in _iter_python_files(PACKAGE_ROOT):
            for node in ast.walk(_parse(path)):
                if isinstance(node, ast.Call) and _dotted_name(node.func) in {
                    "asyncio.create_subprocess_shell",
                }:
                    offenders.append(f"{_rel(path)}:{node.lineno}")
        assert not offenders, f"create_subprocess_shell calls found: {offenders}"


@pytest.mark.security
class TestToolsRouteThroughExecutionBackend:
    """Every agent tool that executes commands must use the execution backend."""

    @pytest.mark.parametrize("filename", EXECUTION_TOOLS)
    def test_tool_imports_execution_backend(self, filename):
        path = TOOLS_DIR / filename
        assert path.exists(), f"missing tool module: {filename}"

        imported: set[str] = set()
        for node in ast.walk(_parse(path)):
            if isinstance(node, ast.ImportFrom) and node.module == "rann_agent.execution":
                imported.update(alias.name for alias in node.names)

        assert "get_execution_backend" in imported, (
            f"{filename} does not import get_execution_backend from rann_agent.execution"
        )

    @pytest.mark.parametrize("filename", EXECUTION_TOOLS)
    def test_tool_does_not_import_subprocess_or_os_exec(self, filename):
        path = TOOLS_DIR / filename
        for node in ast.walk(_parse(path)):
            if isinstance(node, ast.Import):
                names = {alias.name for alias in node.names}
                assert "subprocess" not in names, f"{filename} imports subprocess directly"
                assert "pty" not in names, f"{filename} imports pty directly"
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "subprocess", f"{filename} imports from subprocess"
                assert node.module != "pty", f"{filename} imports from pty"

    def test_no_tool_module_bypasses_backend_with_subprocess(self):
        """No agent tool (outside NON_AGENT_MODULES) may touch subprocess directly."""
        offenders: list[str] = []
        for path in _iter_python_files(TOOLS_DIR):
            if path.name in NON_AGENT_MODULES:
                continue
            for node in ast.walk(_parse(path)):
                if isinstance(node, ast.Import):
                    if any(alias.name == "subprocess" for alias in node.names):
                        offenders.append(f"{_rel(path)}:{node.lineno}")
                elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                    offenders.append(f"{_rel(path)}:{node.lineno}")
        assert not offenders, f"agent tools importing subprocess directly: {offenders}"


@pytest.mark.security
class TestServerDerivedIdentity:
    """Identity fields on execution jobs must come from the authenticated session."""

    def test_terminal_tool_reads_user_from_session(self):
        source = (TOOLS_DIR / "terminal.py").read_text(encoding="utf-8")
        assert "get_current_user_id" in source
        assert "rann_agent.auth.session" in source

    def test_terminal_tool_does_not_take_user_id_from_tool_kwargs(self):
        tree = _parse(TOOLS_DIR / "terminal.py")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _dotted_name(node.func) == "ExecutionJob":
                for keyword in node.keywords:
                    if keyword.arg == "user_id":
                        assert not isinstance(keyword.value, ast.Subscript), (
                            "user_id must not be read from a mapping/kwargs"
                        )
