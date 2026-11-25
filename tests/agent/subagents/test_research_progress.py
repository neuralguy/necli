import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from necli.core.models.provider_messages import AIMessage, HumanMessage
from necli.core.models.tools import ToolResult
from necli.infrastructure.tools.files.read import TOOL as READ
from tests.agent.subagents.test_injected_boundaries import worker


@pytest.mark.parametrize(argnames="role, final", argvalues=[
    ("implement", "IMPLEMENTATION\nCompleted\nCHANGED\nnone\nVERIFICATION\nsource inspected"),
    ("verify", "CHECKED\nsource inspected\nGOAL\nOUTSTANDING\nnone"),
    ("merge", "Completed"),
])
def test_worker_continues_research_without_progress_reminders(tmp_path, role, final):
    """Keep tools available beyond the former research limit without injecting guidance"""
    responses = [AIMessage(content="Inspecting more", tool_calls=[{
        "id": str(index), "name": "read", "args": {"path": f"{index}.py"},
    }]) for index in range(50)]
    model = Mock(request=AsyncMock(side_effect=[*responses, AIMessage(content=final)]))
    runner = worker(tmp_path=tmp_path, model_access=model)
    runner.role = role
    runner.catalog = Mock(descriptors=Mock(return_value=[READ.descriptor]))
    runner.executor.execute.return_value = ToolResult(name="read", status="ok", output="source")

    assert asyncio.run(main=runner.run()) == (final, 51, None)
    assert runner.executor.execute.await_count == 50
    assert all(call.kwargs["tools"] == [{"type": "function", "function": {
        "name": "read", "description": READ.descriptor.description,
        "parameters": dict(READ.descriptor.input_schema),
    }}] for call in model.request.call_args_list)
    assert [message.content for message in runner.messages if isinstance(message, HumanMessage)] == ["task"]
    runner.diagnostics.record.assert_not_called()


@pytest.mark.parametrize(argnames="role", argvalues=["implement", "verify", "merge"])
@pytest.mark.parametrize(argnames="budget", argvalues=["wall", "context"])
def test_worker_research_stops_at_resource_budget(tmp_path, role, budget):
    """Stop prolonged inspection only when the configured resource budget is exhausted"""
    requests = 0
    runner = worker(tmp_path=tmp_path)
    runner.role = role
    runner.catalog = Mock(descriptors=Mock(return_value=[READ.descriptor]))
    runner.executor.execute.return_value = ToolResult(name="read", status="ok", output="source")

    async def request(**kwargs):
        """Exhaust a resource budget after passing the former research cutoff"""
        nonlocal requests
        requests += 1

        usage = {}

        if requests == 40:
            if budget == "wall":
                runner.activity_start_time -= runner.max_wall_sec + 1
            else:
                usage = {"input_tokens": runner.max_context_tokens + 1}

        return AIMessage(content="Inspecting more", tool_calls=[{
            "id": str(requests), "name": "read", "args": {"path": f"{requests}.py"},
        }], usage_metadata=usage)

    runner.model_access = Mock(request=request)

    assert asyncio.run(main=runner.run()) == ("Inspecting more", 41, f"budget:{budget}")
    assert runner.executor.execute.await_count == 40
    assert [message.content for message in runner.messages if isinstance(message, HumanMessage)] == ["task"]
