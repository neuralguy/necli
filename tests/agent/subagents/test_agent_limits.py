"""A running background delegation must reserve the single agent-mode slot."""

import asyncio

import pytest

from necli.core.models.tools import ToolCall
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from tests.tools.test_stage10_5_builtin_injection import subagent_tool


@pytest.mark.asyncio
async def test_agent_rejects_second_background_delegation(tmp_path):
    """Reject another launch while a background worker owns the agent slot"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    tool = subagent_tool(tmp_path=tmp_path, background=True, supervisor=supervisor)
    pending = asyncio.create_task(coro=asyncio.Event().wait(), name="subagent-run-existing")
    tool.background_tasks.add(pending)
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

        supervisor.close()
