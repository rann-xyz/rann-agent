"""
Core Agent Implementation
"""

import asyncio
import copy
import os
from collections.abc import AsyncIterator
from typing import Any

import structlog

from rann_agent.core.config import Config
from rann_agent.core.context import Context
from rann_agent.core.llm_provider import LLMProvider
from rann_agent.core.prompts import build_system_prompt
from rann_agent.intelligence.self_improvement import SelfCorrection
from rann_agent.memory.manager import MemoryManager
from rann_agent.orchestration.coordinator import Coordinator
from rann_agent.tools.registry import ToolRegistry

logger = structlog.get_logger()


class Agent:
    """
    Main Agent class - orchestrates LLM, tools, memory, and self-healing
    """

    def __init__(
        self,
        config: Config | None = None,
        provider: str | None = None,
        model: str | None = None,
        tools: list[str] | None = None,
        memory: bool = True,
        workspace_root: str | None = None,
        user_id: str | None = None,
    ):
        """
        Initialize the agent

        Args:
            config: Configuration object (loads from config.yaml if None)
            provider: LLM provider override (anthropic|openai|ollama)
            model: Model name override
            tools: List of tool names to enable
            memory: Enable persistent memory
        """
        self.config = copy.deepcopy(config) if config is not None else Config.load()

        # Override config with params
        if provider:
            self.config.agent.llm.provider = provider
        if model:
            self.config.agent.llm.model = model
        if tools is not None:
            self.config.tools.enabled = tools

        # Initialize components
        self.llm = LLMProvider(self.config)
        self.workspace_root = workspace_root
        self.user_id = user_id
        self.tools = ToolRegistry(self.config, workspace_root=workspace_root, user_id=user_id)
        self.memory = MemoryManager(self.config, user_id=user_id) if memory else None
        self.coordinator = (
            Coordinator(self.config, self) if self.config.agent.orchestration.enabled else None
        )

        # Session state
        self.context = Context()
        self.session_id = None
        self.self_correction = SelfCorrection()

        logger.info(
            "agent_initialized",
            provider=self.llm.provider,
            model=self.llm.model,
            tools=len(self.tools.get_enabled()),
        )

    async def execute(
        self,
        goal: str,
        context: str | None = None,
        max_turns: int = 50,
    ) -> dict[str, Any]:
        """
        Execute a task (async)

        Args:
            goal: What to accomplish
            context: Additional context
            max_turns: Maximum conversation turns

        Returns:
            Execution result with output, tool calls, metadata
        """
        logger.info("execute_start", goal=goal[:100])

        # Initialize session
        self.session_id = self._generate_session_id()
        self.context.add_system_message(self._build_system_prompt())
        self.context.add_user_message(goal, context)

        # Load memory
        if self.memory:
            memory_context = await self.memory.get_relevant_context(goal)
            if memory_context:
                self.context.add_system_message(f"Relevant memory:\n{memory_context}")

        turn = 0
        final_result = None

        try:
            while turn < max_turns:
                turn += 1
                logger.debug("turn_start", turn=turn)

                # Get LLM response
                response = await self._execute_turn()

                # Check if done
                if response.get("done"):
                    final_result = response
                    break

                # Check for errors and apply self-healing
                if response.get("error") and self.config.agent.self_healing.enabled:
                    logger.warning("error_detected", error=response["error"])
                    healed = await self._self_heal(response["error"])
                    if healed:
                        continue
                    else:
                        raise Exception(f"Failed to heal error: {response['error']}")

            # Save to memory
            if self.memory and final_result:
                await self.memory.save_session(
                    session_id=self.session_id,
                    goal=goal,
                    result=final_result,
                    turns=turn,
                )

            logger.info("execute_complete", turns=turn, session_id=self.session_id)
            return final_result or {"error": "Max turns reached", "output": None}

        except Exception as e:
            logger.error("execute_failed", error=str(e), session_id=self.session_id)
            raise

    async def execute_sync(self, goal: str, **kwargs) -> dict[str, Any]:
        """Synchronous wrapper for execute()"""
        return await self.execute(goal, **kwargs)

    async def stream(
        self,
        goal: str,
        context: str | None = None,
    ) -> AsyncIterator[str]:
        """
        Stream execution with real-time token output

        Args:
            goal: What to accomplish
            context: Additional context

        Yields:
            Token strings as they're generated
        """
        logger.info("stream_start", goal=goal[:100])

        self.session_id = self._generate_session_id()
        self.context.add_user_message(goal, context)

        async for token in self.llm.stream(self.context.get_messages()):
            yield token

    def _build_system_prompt(self) -> str:
        """System prompt describing the agent, its workspace and its tools."""
        return build_system_prompt(
            self.workspace_root or os.getcwd(), [t.name for t in self.tools.get_enabled()]
        )

    @staticmethod
    def _format_tool_result(result: dict[str, Any], max_chars: int = 12000) -> str:
        """Format a tool result for a tool-role message."""
        lines = [f"success: {bool(result.get('success'))}"]
        if result.get("output"):
            lines.append(f"output:\n{result['output']}")
        if result.get("error"):
            lines.append(f"error:\n{result['error']}")
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n...[truncated]"
        return text

    async def _execute_turn(self) -> dict[str, Any]:
        """Execute one conversation turn"""
        messages = self.context.get_messages()

        # Call LLM with retry logic (tools enabled for function calling)
        response = await self.llm.complete_with_retry(messages, tools=self.tools.get_definitions())

        # Parse tool calls
        tool_calls = self._extract_tool_calls(response)

        # Execute tools (parallel if possible)
        if tool_calls:
            for index, call in enumerate(tool_calls):
                if not call.get("id"):
                    call["id"] = f"call_{index}"
            self.context.add_assistant_tool_calls(tool_calls)

            tool_results = await self._execute_tools(tool_calls)

            for call, result in zip(tool_calls, tool_results, strict=False):
                self.context.add_tool_message(
                    call["id"], call.get("name", "unknown"), self._format_tool_result(result)
                )
            return {"done": False, "tool_results": tool_results}

        # No more tool calls, we're done
        self.context.add_assistant_message(response.get("content", ""))
        return {
            "done": True,
            "output": response.get("content"),
            "metadata": {
                "tokens": response.get("usage"),
                "model": self.llm.model,
            },
        }

    async def _execute_tools(self, tool_calls: list[dict]) -> list[dict]:
        """Execute tool calls (parallel when possible)"""
        if self.config.advanced.parallel_tools:
            # Execute in parallel
            tasks = [self.tools.execute(call["name"], call["parameters"]) for call in tool_calls]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            # Handle exceptions
            formatted_results = []
            for i, result in enumerate(results):
                if isinstance(result, Exception):
                    formatted_results.append(
                        {
                            "tool": tool_calls[i]["name"],
                            "success": False,
                            "error": str(result),
                        }
                    )
                else:
                    formatted_results.append(result)
            return formatted_results
        else:
            # Execute sequentially
            results = []
            for call in tool_calls:
                result = await self.tools.execute(call["name"], call["parameters"])
                results.append(result)
            return results

    async def _self_heal(self, error: str) -> bool:
        """
        Self-healing error recovery

        Returns:
            True if healed, False if failed
        """
        logger.info("self_heal_start", error=error[:200])

        for attempt in range(self.config.agent.self_healing.max_retries):
            logger.debug("heal_attempt", attempt=attempt + 1)

            # Analyze error
            analysis = await self._analyze_error(error)

            # Search for similar past resolutions
            if self.memory:
                similar = await self.memory.search_similar_errors(error)
                if similar:
                    logger.info("found_similar_resolution", count=len(similar))
                    # Try the most successful past fix
                    fix = similar[0]["fix"]
                    success = await self._apply_fix(fix)
                    if success:
                        return True

            # Generate new fix strategies
            fixes = await self._generate_fixes(error, analysis)

            # Try each fix
            for fix in fixes:
                logger.debug("trying_fix", strategy=fix.get("strategy"))
                success = await self._apply_fix(fix)
                if success:
                    # Learn from this success
                    if self.memory and self.config.agent.self_healing.learn_from_errors:
                        await self.memory.save_error_resolution(error, fix)
                    return True

        logger.warning("self_heal_failed", error=error[:200])
        return False

    async def _analyze_error(self, error: str) -> dict[str, Any]:
        """Analyze error with LLM"""
        prompt = f"""Analyze this error and provide:
1. Error type/category
2. Root cause
3. Suggested fix strategies

Error:
{error}

Respond in JSON format."""

        response = await self.llm.complete([{"role": "user", "content": prompt}])
        # Parse JSON from response
        return {"analysis": response.get("content")}

    async def _generate_fixes(self, error: str, analysis: dict) -> list[dict]:
        """Generate potential fixes using strategy registry + LLM analysis."""
        # Use fix_strategies.py for targeted, rule-based fixes
        fixes = self.self_correction.generate_fixes(error, max_fixes=5)

        # Optionally enhance with LLM analysis for complex errors
        if len(fixes) < 3 and self.llm:
            prompt = f"""Given this error and analysis, suggest additional fix strategies:

Error: {error}
Analysis: {analysis}
Existing fixes: {fixes}

For each fix, provide: strategy name, action, command (if applicable).
Respond concisely in JSON format as an array of objects."""
            try:
                response = await self.llm.complete([{"role": "user", "content": prompt}])
                # Merge LLM suggestions with strategy-based ones
                content = response.get("content", "")
                if content:
                    import json as _json

                    try:
                        llm_fixes = _json.loads(content)
                        if isinstance(llm_fixes, list):
                            for f in llm_fixes:
                                if isinstance(f, dict) and f.get("strategy") not in [
                                    x["strategy"] for x in fixes
                                ]:
                                    fixes.append(f)
                    except Exception:
                        pass  # Ignore parse errors
            except Exception:
                pass  # Keep strategy-based fixes if LLM fails

        return fixes

    async def _apply_fix(self, fix: dict) -> bool:
        """Apply a fix and verify"""
        try:
            if "command" in fix:
                result = await self.tools.execute("terminal", {"command": fix["command"]})
                return result.get("success", False)
            return False
        except Exception as e:
            logger.error("fix_failed", error=str(e))
            return False

    def _extract_tool_calls(self, response: dict) -> list[dict]:
        """Extract tool calls from LLM response"""
        # Parse tool calls from response
        # This depends on the LLM response format
        if "tool_calls" in response:
            return response["tool_calls"]
        return []

    def _generate_session_id(self) -> str:
        """Generate unique session ID"""
        import uuid

        from rann_agent.utils.datetime_compat import UTC, datetime

        timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        short_uuid = str(uuid.uuid4())[:8]
        return f"{timestamp}_{short_uuid}"

    def spawn_coordinator(self) -> "Coordinator":
        """Spawn a coordinator for multi-agent orchestration"""
        if not self.coordinator:
            self.coordinator = Coordinator(self.config, self)
        return self.coordinator

    async def generate_plan(self, goal: str, context: str | None = None) -> dict:
        """Generate execution plan without executing

        SAFE DRY-RUN MODE: This method validates the task format and
        generates a structural plan WITHOUT:
        - Calling the LLM provider
        - Executing any tools
        - Making network requests
        - Performing side effects

        Args:
            goal: What to accomplish
            context: Additional context

        Returns:
            Execution plan dictionary (simulated, not executed)
        """
        self.session_id = self._generate_session_id()
        self.context.add_user_message(goal, context)

        # Build plan without calling LLM - analyze goal locally
        plan = {
            "goal": goal,
            "context": context,
            "steps": [
                {
                    "step": 1,
                    "tool": None,  # Will be determined by real execution
                    "parameters": {"goal": goal, "context": context},
                    "would_execute": False,  # CRITICAL: Never actually execute in dry-run
                }
            ],
            "tools_required": [],
            "safe_to_execute": True,  # No tools will be called
            "simulated": True,
            "note": "This is a structural validation plan. The LLM would analyze this goal and determine tool calls during real execution. No operations were performed.",
        }

        # Basic goal validation
        if not goal or not goal.strip():
            plan["error"] = "Empty goal provided"
            plan["valid"] = False
        else:
            plan["valid"] = True

        return plan
