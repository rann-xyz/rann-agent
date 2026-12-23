"""Tool-calling loop tests with a scripted LLM (no network access)."""

import json
from unittest.mock import patch

import pytest

from rann_agent.core.runtime import RuntimeAgent


class ScriptedLLM:
    """Minimal LLM stub returning canned responses in order."""

    provider = "scripted"
    model = "scripted-model"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def complete_with_retry(self, messages, tools=None):
        self.calls.append((messages, tools))
        return self.responses.pop(0)

    async def complete(self, messages, tools=None):
        return await self.complete_with_retry(messages, tools)

    async def stream(self, messages):  # pragma: no cover - not used here
        yield ""


@pytest.mark.asyncio
async def test_runtime_agent_executes_tool_calls(tmp_path):
    llm = ScriptedLLM(
        [
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "name": "write_file",
                        "parameters": {"path": "note.txt", "content": "hello from tool"},
                    }
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
            {
                "content": "Wrote note.txt",
                "usage": {"input_tokens": 20, "output_tokens": 7},
            },
        ]
    )

    with patch("rann_agent.core.runtime.LLMProvider", return_value=llm):
        agent = RuntimeAgent(workspace_root=str(tmp_path), user_id="test-user")

    result = await agent.execute("write a file")

    # Final answer
    assert result["done"] is True
    assert result["output"] == "Wrote note.txt"

    # The tool really ran in the workspace
    assert (tmp_path / "note.txt").read_text() == "hello from tool"

    # Tool definitions were offered to the model
    first_messages, first_tools = llm.calls[0]
    tool_names = {t["function"]["name"] for t in first_tools}
    assert {"write_file", "read_file", "terminal"} <= tool_names

    # The system prompt is present on the first call
    assert first_messages[0]["role"] == "system"
    assert str(tmp_path) in first_messages[0]["content"]

    # Second request carries the assistant tool_call and a tool-role result
    second_messages = llm.calls[1][0]
    assistant_calls = [
        m for m in second_messages if m["role"] == "assistant" and m.get("tool_calls")
    ]
    assert assistant_calls
    assert assistant_calls[0]["tool_calls"][0]["id"] == "call_1"
    assert (
        json.loads(assistant_calls[0]["tool_calls"][0]["function"]["arguments"])["path"]
        == "note.txt"
    )

    tool_messages = [m for m in second_messages if m["role"] == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0]["tool_call_id"] == "call_1"
    assert "Written" in tool_messages[0]["content"]
