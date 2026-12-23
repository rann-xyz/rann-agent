"""
Context manager for conversation state
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Message:
    role: str  # user | assistant | system | tool
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)


class Context:
    """
    Manages conversation context and message history
    """

    def __init__(self, max_length: int = 100000):
        self.messages: list[Message] = []
        self.max_length = max_length
        self.tool_results: list[dict] = []

    def add_user_message(self, content: str, additional_context: str | None = None):
        """Add user message"""
        full_content = content
        if additional_context:
            full_content = f"{content}\n\nContext:\n{additional_context}"

        self.messages.append(Message(role="user", content=full_content))

    def add_assistant_message(self, content: str, metadata: dict | None = None):
        """Add assistant message"""
        self.messages.append(Message(role="assistant", content=content, metadata=metadata or {}))

    def add_system_message(self, content: str):
        """Add system message"""
        self.messages.append(Message(role="system", content=content))

    def add_tool_results(self, results: list[dict]):
        """Add tool execution results"""
        self.tool_results.extend(results)

        # Format tool results as assistant message
        formatted = self._format_tool_results(results)
        self.add_assistant_message(formatted, metadata={"tool_results": results})

    def _format_tool_results(self, results: list[dict]) -> str:
        """Format tool results for LLM consumption"""
        formatted = []
        for r in results:
            tool_name = r.get("tool", "unknown")
            success = r.get("success", False)
            output = r.get("output", "")
            error = r.get("error", "")

            if success:
                formatted.append(f"✅ {tool_name}:\n{output}")
            else:
                formatted.append(f"❌ {tool_name} failed:\n{error}")

        return "\n\n".join(formatted)

    def add_tool_message(self, tool_call_id: str, name: str, content: str):
        """Add a tool result message (OpenAI tool-call protocol)."""
        self.messages.append(
            Message(
                role="tool",
                content=content,
                metadata={"tool_call_id": tool_call_id, "name": name},
            )
        )

    def add_assistant_tool_calls(self, tool_calls: list[dict[str, Any]]):
        """Record the assistant turn that requested tool calls."""
        self.messages.append(
            Message(role="assistant", content="", metadata={"tool_calls": tool_calls})
        )

    def get_messages(self) -> list[dict[str, Any]]:
        """Get messages in LLM API format (OpenAI tool-calling compatible)."""
        import json

        result: list[dict[str, Any]] = []
        for msg in self.messages:
            if msg.role == "assistant" and msg.metadata.get("tool_calls"):
                serialized = []
                for tool_call in msg.metadata["tool_calls"]:
                    arguments = tool_call.get("arguments")
                    if arguments is None:
                        arguments = json.dumps(tool_call.get("parameters") or {})
                    elif not isinstance(arguments, str):
                        arguments = json.dumps(arguments)
                    serialized.append(
                        {
                            "id": tool_call.get("id") or "call_0",
                            "type": "function",
                            "function": {
                                "name": tool_call.get("name"),
                                "arguments": arguments,
                            },
                        }
                    )
                result.append(
                    {"role": "assistant", "content": msg.content or None, "tool_calls": serialized}
                )
            elif msg.role == "tool":
                result.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg.metadata.get("tool_call_id") or "call_0",
                        "name": msg.metadata.get("name"),
                        "content": msg.content,
                    }
                )
            else:
                result.append({"role": msg.role, "content": msg.content})
        return result

    def get_context_length(self) -> int:
        """Estimate context length in characters"""
        return sum(len(msg.content) for msg in self.messages)

    def compress(self):
        """Compress context if needed"""
        if self.get_context_length() > self.max_length:
            # Keep system messages + last N messages
            system_msgs = [m for m in self.messages if m.role == "system"]
            recent_msgs = self.messages[-20:]  # Keep last 20
            self.messages = system_msgs + recent_msgs

    def clear(self):
        """Clear all messages"""
        self.messages = []
        self.tool_results = []
