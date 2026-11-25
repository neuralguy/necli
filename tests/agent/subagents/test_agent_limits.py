"""A running background delegation must reserve the single agent-mode slot."""

import asyncio

import pytest

from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.subagent import SubagentTool


@pytest.mark.asyncio
async def test_agent_rejects_second_background_delegation():
    pending = asyncio.create_task(asyncio.Event().wait(), name="subagent-run-existing")
    tool = object.__new__(SubagentTool)
    tool.skill_service = None
    tool.mode = "agent"
    tool.background_tasks = {pending}
    try:
        result = await tool.execute(call=ToolCall(
            command="subagent", tool_name="subagent",
            args={"label": "another", "role": "scout", "prompt": "Investigate"},
        ))
        assert result.status == "error"
        assert "one active subagent" in result.output
    finally:
        pending.cancel()
        try:
            await pending
        except asyncio.CancelledError:
            pass
