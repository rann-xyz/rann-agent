"""
Runtime Agent

Phase 1: Core runtime with explicit state machine, events, budget, and verification.
As required by MASTER PROMPT Section 6, 7, 8, 14, 23-24.
"""

import asyncio
import copy
import os
from collections.abc import AsyncIterator, Callable
from typing import Any

import structlog

from rann_agent.core.budget import Budget, BudgetEngine
from rann_agent.core.config import Config
from rann_agent.core.context import Context
from rann_agent.core.events import (
    EventEmitter,
    EventStatus,
    EventType,
)
from rann_agent.core.exceptions import (
    BudgetExceededError,
)
from rann_agent.core.lifecycle import AgentLifecycle
from rann_agent.core.llm_provider import LLMProvider
from rann_agent.core.prompts import build_system_prompt
from rann_agent.core.state import AgentState
from rann_agent.core.verification import (
    VerificationEngine,
    VerificationLevel,
    VerificationResult,
)
from rann_agent.intelligence.enhanced_brain import (
    ContextManager,
    ResponseFormatter,
    ThinkingEngine,
)
from rann_agent.intelligence.self_improvement import (
    ConversationMemory,
    LearningEngine,
    SelfCorrection,
)
from rann_agent.memory.manager import MemoryManager
from rann_agent.orchestration.coordinator import Coordinator
from rann_agent.tools.registry import ToolRegistry
from rann_agent.utils.datetime_compat import UTC, datetime

logger = structlog.get_logger()


class RuntimeAgent:
    """
    Phase 1 Runtime Agent with explicit state machine and events.

    Key improvements over legacy Agent:
    - Explicit state machine (CREATED → ... → COMPLETED/FAILED)
    - Structured event emission for every action
    - Budget enforcement (token, time, tool, cost)
    - Verification engine with evidence-based proof-of-completion
    - Lifecycle manager for checkpoint/resume
    """

    def __init__(
        self,
        config: Config | None = None,
        provider: str | None = None,
        model: str | None = None,
        tools: list[str] | None = None,
        memory: bool = True,
        budget: Budget | None = None,
        verification_level: VerificationLevel = VerificationLevel.MODERATE,
        workspace_root: str | None = None,
        user_id: str | None = None,
    ):
        self.config = copy.deepcopy(config) if config is not None else Config.load()

        # Override config
        if provider:
            self.config.agent.llm.provider = provider
        if model:
            self.config.agent.llm.model = model
        if tools is not None:
            self.config.tools.enabled = tools

        # Core components
        self.llm = LLMProvider(self.config)
        self.workspace_root = workspace_root
        self.user_id = user_id
        self.tools = ToolRegistry(self.config, workspace_root=workspace_root, user_id=user_id)
        self.memory = MemoryManager(self.config, user_id=user_id) if memory else None
        self.coordinator = (
            Coordinator(self.config, self) if self.config.agent.orchestration.enabled else None
        )

        # Enhanced brain: thinking, context, response formatting
        self.thinking_engine = ThinkingEngine(llm_provider=self.llm)
        self.context_manager = ContextManager()
        self.response_formatter = ResponseFormatter()

        # Self-improvement: learning and self-correction
        self.self_correction = SelfCorrection()
        self.learning_engine = LearningEngine()
        self.conversation_memory = ConversationMemory()

        # Phase 1: State machine (use lifecycle's)
        self._state = AgentState.QUEUED
        self._lifecycle_state = None  # Set during execute()

        # Phase 1: Events
        self._events: EventEmitter = None  # Created per-run

        # Phase 1: Budget
        self._budget_engine = BudgetEngine(budget)

        # Phase 1: Verification
        self._verification = VerificationEngine(verification_level)

        # Session state
        self.context = Context()
        self.session_id: str | None = None
        self.run_id: str | None = None

        # Recovery strategies
        self._recovery_strategies: list[Callable] = []

        logger.info(
            "runtime_agent_init",
            provider=self.llm.provider,
            model=self.llm.model,
            tools=len(self.tools.get_enabled()),
            verification_level=verification_level.value,
        )

    @property
    def state(self) -> AgentState:
        return self._state

    @property
    def is_terminal(self) -> bool:
        return self._state in {
            AgentState.COMPLETED,
            AgentState.FAILED,
            AgentState.CANCELLED,
            AgentState.TIMED_OUT,
            AgentState.BLOCKED,
            AgentState.ROLLED_BACK,
        }

    def add_recovery_strategy(self, strategy: Callable) -> None:
        """Add a recovery strategy function"""
        self._recovery_strategies.append(strategy)

    def _set_state(self, state: AgentState, reason: str | None = None) -> None:
        """Track state for logging. Lifecycle owns the state machine."""
        # Always follow lifecycle state when available
        if self._lifecycle_state:
            self._state = self._lifecycle_state.state
        else:
            self._state = state

        if self._events:
            self._events.create_event(
                EventType.STATE_CHANGED,
                component="runtime_agent",
                from_state=self._state.value,
                to_state=state.value,
                reason=reason,
            )

        logger.debug("runtime_state_sync", to_state=state.value, reason=reason)

    async def execute(
        self,
        goal: str,
        context: str | None = None,
        max_turns: int | None = None,
    ) -> dict[str, Any]:
        """
        Execute a task with full Phase 1 infrastructure.

        States: CREATED → INITIALIZING → UNDERSTANDING → PLANNING → EXECUTING → VERIFYING → COMPLETED/FAILED
        """
        self.run_id = self._generate_run_id()
        self.session_id = self.run_id
        self._events = EventEmitter(self.run_id)

        # Override budget max_turns
        if max_turns:
            self._budget_engine.budget.max_turns = max_turns

        lifecycle = AgentLifecycle(self.run_id, goal, self._budget_engine.budget)
        self._lifecycle_state = lifecycle.state_machine

        try:
            async with lifecycle.run():
                # ANALYZING
                self._set_state(AgentState.ANALYZING)
                self.context = Context()
                self.context.add_system_message(self._build_system_prompt())
                self.context.add_user_message(goal, context)

                lifecycle.events.emit(
                    lifecycle.events.create_event(
                        EventType.CONTEXT_BUILT,
                        message_count=len(self.context.messages),
                    )
                )

                # THINKING PHASE - Think before executing
                thinking_result = await self.thinking_engine.think(
                    task=goal, enable_web_search=True
                )

                # Add thinking trace to context
                thinking_summary = f"""Task Analysis:
- Type: {thinking_result["execution_plan"]["task_type"]}
- Estimated steps: {len(thinking_result["execution_plan"]["steps"])}
- Thinking phases completed: {len(thinking_result["thinking_trace"])}
"""
                self.context.add_system_message(thinking_summary)

                lifecycle.events.emit(
                    lifecycle.events.create_event(
                        EventType.MEMORY_RETRIEVED, memory_length=len(thinking_summary)
                    )
                )

                # Load memory
                if self.memory:
                    memory_context = await self.memory.get_relevant_context(goal)
                    if memory_context:
                        self.context.add_system_message(f"Relevant memory:\n{memory_context}")
                        lifecycle.events.emit(
                            lifecycle.events.create_event(
                                EventType.MEMORY_RETRIEVED,
                                memory_length=len(memory_context),
                            )
                        )

                # CONTEXT_READY
                self._set_state(AgentState.CONTEXT_READY)
                await asyncio.sleep(0)  # Allow event processing

                # PLANNING
                self._set_state(AgentState.PLANNING)
                lifecycle.events.emit(
                    lifecycle.events.create_event(EventType.PLAN_CREATED, strategy="direct")
                )

                # EXECUTING
                self._set_state(AgentState.EXECUTING)
                lifecycle.events.emit(
                    lifecycle.events.create_event(EventType.RUN_STARTED, status=EventStatus.SUCCESS)
                )

                final_result = await self._execute_loop(lifecycle)

                # VERIFYING
                self._set_state(AgentState.VERIFYING)
                verification = await self._verify_result(final_result, lifecycle)

                if not verification.passed:
                    self._set_state(AgentState.FAILED, reason="verification_failed")
                    final_result["verification_failed"] = True
                    final_result["verification_result"] = verification.to_dict()
                    return final_result

                lifecycle.events.emit(
                    lifecycle.events.create_event(
                        EventType.VERIFICATION_PASSED, status=EventStatus.SUCCESS
                    )
                )

                self._set_state(AgentState.COMPLETED)

                # Save to memory
                if self.memory:
                    await self.memory.save_session(
                        session_id=self.session_id,
                        goal=goal,
                        result=final_result,
                        turns=lifecycle.budget_engine.tracker.turns,
                    )
                    lifecycle.events.emit(
                        lifecycle.events.create_event(
                            EventType.MEMORY_STORED, status=EventStatus.SUCCESS
                        )
                    )

                # LEARNING: Record successful task for future reference
                self.learning_engine.learn_from_success(
                    task=goal,
                    task_type=(
                        self.thinking_engine.thought_chain[1].metadata.get("task_type", "general")
                        if len(self.thinking_engine.thought_chain) > 1
                        else "general"
                    ),
                    solution=final_result.get("output", ""),
                    verification="passed",
                )

                # Record in conversation memory
                self.conversation_memory.add_user_message(goal)
                self.conversation_memory.add_assistant_message(
                    final_result.get("output", ""),
                    metadata={
                        "run_id": self.run_id,
                        "turns": lifecycle.budget_engine.tracker.turns,
                    },
                )

                final_result["events"] = lifecycle.events.get_trace()
                final_result["budget"] = lifecycle.budget_engine.get_status()

                return final_result

        except BudgetExceededError as e:
            # Learning from failure
            self.self_correction.record_attempt(goal, success=False)
            self.learning_engine.learn_from_failure(
                task=goal,
                task_type="budget_exceeded",
                error="Budget exhausted",
                recovery="Reduce task scope or increase budget",
            )
            # Lifecycle already set state to FAILED
            return {
                "error": "Budget exhausted",
                "details": e.details,
                "state": self._state.value,
            }

        except Exception as e:
            # Learning from failure
            self.self_correction.record_attempt(goal, success=False)
            self.learning_engine.learn_from_failure(
                task=goal,
                task_type="error",
                error=str(e),
                recovery="Task failed - check logs for details",
            )
            # Lifecycle already set state to FAILED
            logger.error("execute_failed", run_id=self.run_id, error=str(e))
            return {"error": str(e), "state": self._state.value}

        return {"error": "Unexpected: no result returned", "state": self._state.value}

    async def _execute_loop(self, lifecycle: AgentLifecycle) -> dict[str, Any]:
        """Main execution loop with state transitions and budget tracking"""
        turn = 0

        while not lifecycle.state_machine.is_terminal():
            # Check budget
            lifecycle.check_budget()

            # EXECUTING state (inside loop)
            self._set_state(AgentState.EXECUTING)

            # Get LLM response
            messages = self.context.get_messages()

            lifecycle.events.emit(
                lifecycle.events.create_event(
                    EventType.MODEL_REQUESTED,
                    component="llm",
                    model=self.llm.model,
                    message_count=len(messages),
                )
            )

            try:
                response = await self.llm.complete_with_retry(
                    messages, tools=self.tools.get_definitions()
                )
            except Exception as e:
                lifecycle.events.emit(
                    lifecycle.events.create_event(
                        EventType.MODEL_RESPONDED,
                        component="llm",
                        status=EventStatus.FAILURE,
                        error=str(e),
                    )
                )
                # Self-healing: generate and apply fixes
                self.self_correction.record_attempt(
                    str(self.context.messages[-1])[:50], success=False
                )
                error_msg = str(e)
                fixes = self.self_correction.generate_fixes(error_msg)
                logger.warning(
                    "llm_error_with_fixes",
                    error=error_msg[:200],
                    fix_count=len(fixes),
                    top_fix=fixes[0] if fixes else None,
                )
                # Store fixes in context for the next attempt
                if fixes:
                    fix_summary = "## Previous attempt failed with error:\n"
                    fix_summary += f"{error_msg}\n\n## Suggested fixes:\n"
                    for i, f in enumerate(fixes, 1):
                        fix_summary += f"{i}. [{f['strategy']}] {f['action']}"
                        if f.get("command"):
                            fix_summary += f"\n   Command: `{f['command']}`"
                        fix_summary += "\n"
                    self.context.add_system_message(fix_summary)

                # Retry once with fix context, then raise if it fails again
                try:
                    response = await self.llm.complete_with_retry(
                        messages, tools=self.tools.get_definitions()
                    )
                except Exception:
                    raise  # Give up on second failure

            # Record model call
            usage = response.get("usage", {})
            input_tokens = usage.get("input_tokens", 0)
            output_tokens = usage.get("output_tokens", 0)
            lifecycle.record_model_call(input_tokens, output_tokens)
            lifecycle.record_turn()

            lifecycle.events.emit(
                lifecycle.events.create_event(
                    EventType.MODEL_RESPONDED,
                    component="llm",
                    status=EventStatus.SUCCESS,
                    model=self.llm.model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            )

            # Parse tool calls
            tool_calls = self._extract_tool_calls(response)

            if not tool_calls:
                # No tool calls - we're done
                self.context.add_assistant_message(response.get("content", ""))
                lifecycle.events.emit(
                    lifecycle.events.create_event(
                        EventType.TASK_COMPLETED,
                        status=EventStatus.SUCCESS,
                        output_length=len(response.get("content", "")),
                    )
                )

                return {
                    "done": True,
                    "output": response.get("content"),
                    "metadata": {"tokens": usage, "model": self.llm.model},
                    "turns": turn,
                }

            # Record the assistant turn that requested the tool calls (OpenAI protocol)
            for index, tool_call in enumerate(tool_calls):
                if not tool_call.get("id"):
                    tool_call["id"] = f"call_{turn}_{index}"
            self.context.add_assistant_tool_calls(tool_calls)

            # VERIFYING (tool execution complete, check results)
            self._set_state(AgentState.VERIFYING)

            tool_results = []
            for tool_call in tool_calls:
                tool_name = tool_call.get("name") or tool_call.get("function", {}).get(
                    "name", "unknown"
                )

                lifecycle.events.emit(
                    lifecycle.events.create_event(
                        EventType.TOOL_STARTED, component="tools", tool=tool_name
                    )
                )

                try:
                    result = await self.tools.execute(tool_name, tool_call.get("parameters") or {})
                    lifecycle.record_tool_call()

                    lifecycle.events.emit(
                        lifecycle.events.create_event(
                            EventType.TOOL_COMPLETED,
                            component="tools",
                            tool=tool_name,
                            status=EventStatus.SUCCESS,
                            success=result.get("success", False),
                        )
                    )

                except Exception as e:
                    lifecycle.events.emit(
                        lifecycle.events.create_event(
                            EventType.TOOL_FAILED,
                            component="tools",
                            tool=tool_name,
                            status=EventStatus.FAILURE,
                            error=str(e),
                        )
                    )
                    result = {"success": False, "error": str(e), "tool": tool_name}

                tool_results.append(result)
                self.context.add_tool_message(
                    tool_call["id"],
                    tool_name,
                    self._format_tool_result(result),
                )

            lifecycle.events.emit(
                lifecycle.events.create_event(
                    EventType.OBSERVATION_CREATED, tool_count=len(tool_results)
                )
            )

            turn += 1

            # Check max turns
            if turn >= self._budget_engine.budget.max_turns:
                logger.warning("max_turns_reached", turns=turn)
                break

        return {"done": False, "turns": turn, "tool_results": tool_results}

    def _build_system_prompt(self) -> str:
        """System prompt describing the agent, its workspace and its tools."""
        workspace = self.workspace_root or os.getcwd()
        return build_system_prompt(workspace, [tool.name for tool in self.tools.get_enabled()])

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

    async def _verify_result(
        self, result: dict[str, Any], lifecycle: AgentLifecycle
    ) -> VerificationResult:
        """Run verification on result"""
        if result.get("done") and result.get("output"):
            # Basic output verification
            self._verification.add_assertion(
                "has_output",
                "Result has non-empty output",
                lambda: bool(result.get("output")),
            )

        return await self._verification.verify(
            task=result.get("output", ""),
            output=result,
            context={"session_id": self.session_id},
        )

    def _extract_tool_calls(self, response: dict) -> list[dict]:
        """Extract tool calls from LLM response - supports function calling and text markup"""
        # Support both OpenAI and Anthropic function calling formats
        if "tool_calls" in response:
            return response["tool_calls"]

        # Anthropic-style
        if "content" in response and isinstance(response["content"], list):
            for block in response["content"]:
                if block.get("type") == "tool_use":
                    return [
                        {
                            "name": block.get("name"),
                            "parameters": block.get("input", {}),
                        }
                    ]

        # Text-based tool markup: <tool_name>\nkey: value\n</tool_name>
        content = response.get("content", "")
        if not content or not isinstance(content, str):
            return []

        import re

        # Match <write>\npath: ...\ncontent: ...\n</write>
        write_match = re.search(r"<write>\s*\n(.*?)\n</write>", content, re.DOTALL)
        if write_match:
            params = {}
            for line in write_match.group(1).split("\n"):
                if ": " in line or ":" in line:
                    idx = line.index(": ") if ": " in line else line.index(":")
                    key = line[:idx].strip()
                    val = line[idx + 1 :].strip() if ": " in line else line[idx + 1 :].strip()
                    params[key] = val
            return [{"name": "write", "parameters": params}]

        # Match <bash>\ncommand: ...\n</bash>
        bash_match = re.search(r"<bash>\s*\n(.*?)\n</bash>", content, re.DOTALL)
        if bash_match:
            params = {}
            for line in bash_match.group(1).split("\n"):
                if ": " in line or ":" in line:
                    idx = line.index(": ") if ": " in line else line.index(":")
                    key = line[:idx].strip()
                    val = line[idx + 1 :].strip() if ": " in line else line[idx + 1 :].strip()
                    params[key] = val
            return [{"name": "bash", "parameters": params}]

        # Match <read>\npath: ...\n</read>
        read_match = re.search(r"<read>\s*\n(.*?)\n</read>", content, re.DOTALL)
        if read_match:
            params = {}
            for line in read_match.group(1).split("\n"):
                if ": " in line or ":" in line:
                    idx = line.index(": ") if ": " in line else line.index(":")
                    key = line[:idx].strip()
                    val = line[idx + 1 :].strip() if ": " in line else line[idx + 1 :].strip()
                    params[key] = val
            return [{"name": "read", "parameters": params}]

        return []

    def _generate_run_id(self) -> str:
        """Generate unique run ID"""
        import uuid

        return f"{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}_{str(uuid.uuid4())[:8]}"

    async def stream(
        self,
        goal: str,
        context: str | None = None,
    ) -> AsyncIterator[str]:
        """Stream execution tokens"""
        logger.info("stream_start", goal=goal[:100])

        self.run_id = self._generate_run_id()
        self.context.add_user_message(goal, context)

        async for token in self.llm.stream(self.context.get_messages()):
            yield token

    def get_trace(self) -> list[dict[str, Any]]:
        """Get event trace"""
        if self._events:
            return self._events.get_trace()
        return []

    def spawn_coordinator(self) -> "Coordinator":
        """Spawn a coordinator for multi-agent"""
        if not self.coordinator:
            self.coordinator = Coordinator(self.config, self)
        return self.coordinator
