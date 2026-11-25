import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.agent.subagent_api import run_api_subagents
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.mode import AgentMode
from necli.core.models.provider_messages import AIMessage, ToolMessage
from necli.core.models.subagents import SubagentTask
from necli.core.models.tools import ToolDescriptor, ToolPolicy, ToolResult
from tests.agent.subagents.helpers import collaborators, control


@pytest.mark.parametrize("outcome", ["response", "error", "cancel"])
def test_swarm_releases_workers_after_first_response_or_termination(tmp_path, outcome):
    """Gate peers on a complete response and preserve phase barriers without deadlocks"""
    async def scenario():
        """Exercise actual worker requests, tool execution and phased persistence"""
        first_started = asyncio.Event()
        release_response = asyncio.Event()
        peers_started = asyncio.Event()
        tool_started = asyncio.Event()
        release_tool = asyncio.Event()
        requests = []
        final = "FINDINGS\ncomplete"
        tasks = [
            SubagentTask(prompt="first", role="scout", phase_index=1),
            SubagentTask(prompt="second", role="scout", phase_index=1),
            SubagentTask(prompt="third", role="scout", phase_index=1),
            SubagentTask(prompt="later", role="scout", phase_index=2),
        ]
        controls = [control() for task in tasks]
        services = collaborators()

        async def request(**kwargs):
            """Hold the first stream open and observe when peer requests arrive"""
            prompt = kwargs["messages"][1].content
            requests.append(prompt)

            if prompt == "first" and not any(isinstance(message, ToolMessage) for message in kwargs["messages"]):
                kwargs["on_chunk"]("partial")
                first_started.set()
                await release_response.wait()

                if outcome == "error":
                    raise RuntimeError("first request failed")

                return AIMessage(content="working", tool_calls=[{
                    "id": "read-first", "name": "read", "args": {"path": "source.py"},
                }])

            if "second" in requests and "third" in requests:
                peers_started.set()

            if prompt == "later" and outcome == "response":
                assert release_tool.is_set()

            return AIMessage(content=final)

        async def execute(**kwargs):
            """Keep the first task active after its response has released peers"""
            assert kwargs["call"].tool_name == "read"
            tool_started.set()
            await release_tool.wait()
            return ToolResult(name="read", status="ok", output="source content")

        catalog = Mock()
        catalog.descriptors.return_value = [ToolDescriptor(
            name="read", description="Read source", category="filesystem",
            input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
            policy=ToolPolicy(
                allowed_modes=frozenset({AgentMode.PLANNING}),
                scheduling="serial", stream_phase="after_stream",
            ),
        )]
        services["catalog"] = catalog
        services["model_access"] = Mock(request=request)
        services["executor_factory"] = lambda **kwargs: Mock(execute=execute)
        store = Mock(append=AsyncMock())
        run = asyncio.create_task(coro=run_api_subagents(
            tasks=tasks, proof="proof", default_provider_id="p", default_model_id="m",
            event_sink=Mock(), run_id="run", controls=controls, max_concurrency=3,
            leases=[None] * len(tasks), project_root=str(tmp_path), provisioner=Mock(),
            preset_service=Mock(), scheduler=SubagentScheduler(), store=store, **services,
        ))
        await first_started.wait()
        turn = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(turn.set_result, None)
        await turn
        assert requests == ["first"]

        if outcome == "cancel":
            controls[0].request_cancel()
        else:
            release_response.set()

        await peers_started.wait()

        if outcome == "response":
            await tool_started.wait()
            assert "later" not in requests
            assert not run.done()
            release_tool.set()

        results = await run
        assert [result.response for result in results[1:]] == [final, final, final]
        assert requests[-1] == "later"

        if outcome == "response":
            assert results[0].response == final
            assert requests.count("first") == 2
        elif outcome == "error":
            assert results[0].error == "RuntimeError: first request failed"
        else:
            assert results[0].error == "interrupted"

    asyncio.run(asyncio.wait_for(fut=scenario(), timeout=5))
