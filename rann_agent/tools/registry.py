"""
Tool registry and execution system
"""

from abc import ABC, abstractmethod
from typing import Any

import structlog

logger = structlog.get_logger()


class Tool(ABC):
    """Base class for all tools"""

    name: str = "base_tool"
    description: str = "Base tool"
    parameters: dict[str, Any] = {}

    @abstractmethod
    async def execute(self, **kwargs) -> dict[str, Any]:
        """
        Execute the tool

        Returns:
            Dict with keys: success, output, error, metadata
        """

    def validate_parameters(self, **kwargs) -> bool:
        """Validate input parameters"""
        for param, spec in self.parameters.items():
            if spec.get("required", False) and param not in kwargs:
                raise ValueError(f"Missing required parameter: {param}")
        return True


class ToolResult:
    """Standardized tool result"""

    def __init__(
        self,
        tool: str,
        success: bool,
        output: str | None = None,
        error: str | None = None,
        metadata: dict | None = None,
    ):
        self.tool = tool
        self.success = success
        self.output = output
        self.error = error
        self.metadata = metadata or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "metadata": self.metadata,
        }


class ToolRegistry:
    """
    Central registry for all tools.

    ``workspace_root`` scopes every tool to a single project directory and
    ``user_id`` is the server-derived identity of the authenticated caller.
    """

    def __init__(self, config, workspace_root=None, user_id: str | None = None):
        self.config = config
        self.workspace_root = workspace_root
        self.user_id = user_id
        self.tools: dict[str, Tool] = {}

        # Register built-in tools
        self._register_builtin_tools()

        logger.info("tool_registry_init", tools=len(self.tools))

    def _register_builtin_tools(self):
        """Register all built-in tools."""
        from rann_agent.tools.code_exec import CodeExecTool
        from rann_agent.tools.files import FileReadTool, FileSearchTool, FileWriteTool
        from rann_agent.tools.git import GitTool
        from rann_agent.tools.terminal import TerminalTool
        from rann_agent.tools.web import WebExtractTool, WebSearchTool

        workspace = self.workspace_root

        self.tools[TerminalTool.name] = TerminalTool(
            self.config, workspace_root=workspace, user_id=self.user_id
        )
        self.tools[FileReadTool.name] = FileReadTool(self.config, workspace_root=workspace)
        self.tools[FileWriteTool.name] = FileWriteTool(self.config, workspace_root=workspace)
        self.tools[FileSearchTool.name] = FileSearchTool(self.config, workspace_root=workspace)
        self.tools[WebSearchTool.name] = WebSearchTool(self.config)
        self.tools[WebExtractTool.name] = WebExtractTool(self.config)
        self.tools[CodeExecTool.name] = CodeExecTool(
            self.config, workspace_root=workspace, user_id=self.user_id
        )
        self.tools[GitTool.name] = GitTool(
            self.config, workspace_root=workspace, user_id=self.user_id
        )

    def register(self, tool: Tool):
        """Register a custom tool."""
        self.tools[tool.name] = tool
        logger.info("tool_registered", name=tool.name)

    # Class-level aliases for tool name compatibility
    TOOL_ALIASES = {
        "shell": "terminal",  # Map 'shell' alias to 'terminal' tool
        "read_file": "file_read",
        "search_files": "file_search",
    }

    def get(self, name: str) -> Tool | None:
        """Get a tool by name (with alias support)."""
        tool = self.tools.get(name)
        if tool:
            return tool

        if name in self.TOOL_ALIASES:
            return self.tools.get(self.TOOL_ALIASES[name])

        return None

    def _is_enabled(self, name: str) -> bool:
        """Return True when the tool (or one of its aliases) is enabled."""
        enabled = self.config.tools.enabled
        if name in enabled:
            return True
        return any(alias in enabled for alias, real in self.TOOL_ALIASES.items() if real == name)

    def get_enabled(self) -> list[Tool]:
        """Get list of enabled tools."""
        return [tool for name, tool in self.tools.items() if self._is_enabled(name)]

    async def execute(self, name: str, parameters: dict[str, Any]) -> dict[str, Any]:
        """
        Execute a tool by name

        Args:
            name: Tool name
            parameters: Tool parameters

        Returns:
            Tool result dict
        """
        tool = self.get(name)
        if not tool:
            return ToolResult(tool=name, success=False, error=f"Tool not found: {name}").to_dict()

        # Check if tool is enabled
        resolved_name = self.TOOL_ALIASES.get(name, name)
        if not self._is_enabled(resolved_name):
            return ToolResult(tool=name, success=False, error=f"Tool not enabled: {name}").to_dict()

        try:
            # Validate parameters
            tool.validate_parameters(**parameters)

            # Execute
            logger.debug("tool_execute_start", tool=name, params=parameters)
            result = await tool.execute(**parameters)
            logger.debug("tool_execute_complete", tool=name, success=result.get("success"))

            return result

        except Exception as e:
            logger.error("tool_execute_failed", tool=name, error=str(e))
            return ToolResult(tool=name, success=False, error=str(e)).to_dict()

    def list_tools(self) -> list[dict[str, str]]:
        """List all available tools."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "enabled": self._is_enabled(tool.name),
            }
            for tool in self.tools.values()
        ]

    def get_definitions(self) -> list[dict[str, Any]]:
        """Get OpenAI-compatible tool definitions for LLM function calling."""
        definitions = []
        for tool in self.tools.values():
            if not self._is_enabled(tool.name):
                continue
            # Add the primary tool name
            definitions.append(
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": {
                            "type": "object",
                            "properties": tool.parameters,
                            "required": (
                                [k for k, v in tool.parameters.items() if v.get("required", False)]
                                if tool.parameters
                                else []
                            ),
                        },
                    },
                }
            )
            # Add alias names for compatibility (with proper JSON schema structure)
            for alias_name, real_name in self.TOOL_ALIASES.items():
                if real_name == tool.name:
                    definitions.append(
                        {
                            "type": "function",
                            "function": {
                                "name": alias_name,
                                "description": f"Alias for {tool.name}: {tool.description}",
                                "parameters": {
                                    "type": "object",
                                    "properties": tool.parameters,
                                    "required": (
                                        [
                                            k
                                            for k, v in tool.parameters.items()
                                            if v.get("required", False)
                                        ]
                                        if tool.parameters
                                        else []
                                    ),
                                },
                            },
                        }
                    )
        return definitions
