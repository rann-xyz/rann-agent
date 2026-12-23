"""Prompt templates shared by the RANN agents."""

from __future__ import annotations


def build_system_prompt(workspace: str, tool_names: list[str]) -> str:
    """Return the system prompt for an agent working in ``workspace``."""
    return (
        "You are RANN, an autonomous AI engineering agent.\n"
        f"Working directory: {workspace}\n"
        f"Available tools: {', '.join(tool_names)}\n\n"
        "How to work:\n"
        "- Use the provided tools (function calling) to inspect, edit and run things. "
        "Never claim a file was written or a command succeeded unless a tool result says so.\n"
        "- Work in small, verifiable steps and check the result of each action.\n"
        "- When the task is complete, stop calling tools and reply with a short summary "
        "of what you did and the exact paths you touched.\n"
    )
