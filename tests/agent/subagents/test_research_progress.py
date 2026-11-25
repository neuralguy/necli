import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from necli.core.models.effects import ResourceEffect
from necli.core.models.provider_messages import AIMessage, HumanMessage
from necli.core.models.tools import ToolResult
from necli.infrastructure.tools.files.patch import TOOL as PATCH
from necli.infrastructure.tools.files.read import TOOL as READ
from tests.agent.subagents.test_injected_boundaries import descriptor, worker


@pytest.mark.parametrize(argnames="role", argvalues=["implement", "verify", "merge"])
def test_worker_warns_then_stops_unbounded_research_without_removing_tools(tmp_path, role):
    """Deliver actionable feedback before terminating repeated inspection with tools still exposed"""
    requests = []

    async def request(**kwargs):
        """Keep requesting source files after receiving research progress feedback"""
        requests.append(kwargs)
        return AIMessage(content="Inspecting more", tool_calls=[{
            "id": str(len(requests)), "name": "read", "args": {"path": f"{len(requests)}.py"},
        }])

    runner = worker(tmp_path=tmp_path, model_access=Mock(request=request))
    runner.role = role
    runner.catalog = Mock(descriptors=Mock(return_value=[READ.descriptor]))
    runner.executor.execute.return_value = ToolResult(name="read", status="ok", output="source")

    assert asyncio.run(main=runner.run()) == ("Inspecting more", 36, "budget:research_stalled")
    assert len(requests) == 36
    assert all(request["tools"] == requests[0]["tools"] for request in requests)
    assert [schema["function"]["name"] for schema in requests[-1]["tools"]] == ["read"]
    feedback = [message.content for message in runner.messages if isinstance(message, HumanMessage)]
    assert len(feedback) == 2
    assert feedback[-1] == {
        "implement": "Research is not producing implementation or verification progress. Make the smallest justified implementation change and run focused checks. Do not keep expanding the investigation or rereading files. All tools remain available. Use further inspection only for a concrete blocker. If you cannot proceed, return the required final answer with the blocker and unverified work. Continued investigation without a successful change or actionable command will stop this worker",
        "verify": "Research is not producing implementation or verification progress. Run the checks needed for the supplied acceptance criteria and report PASS or FAIL with evidence. Do not keep expanding the investigation or rereading files. All tools remain available. Use further inspection only for a concrete blocker. If you cannot proceed, return the required final answer with the blocker and unverified work. Continued investigation without a successful change or actionable command will stop this worker",
        "merge": "Research is not producing implementation or verification progress. Perform the assigned merge or resolve the identified conflicts and run focused checks. Do not keep expanding the investigation or rereading files. All tools remain available. Use further inspection only for a concrete blocker. If you cannot proceed, return the required final answer with the blocker and unverified work. Continued investigation without a successful change or actionable command will stop this worker",
    }[role]


@pytest.mark.parametrize(argnames="progress", argvalues=["patch", "check"])
def test_successful_edit_or_check_resets_research_guard(tmp_path, progress):
    """Allow investigation after an observable edit or a completed check"""
    calls = [{"id": str(index), "name": "read", "args": {"path": f"{index}.py"}} for index in range(24)]
    final = "IMPLEMENTATION\nDone\nCHANGED\nsource.py\nVERIFICATION\nChecked"

    if progress == "patch":
        action = {"id": "action", "name": "patch_file", "args": {"path": "source.py", "patches": []}}
        result = ToolResult(name="patch_file", status="ok", output="Updated", effects=(
            ResourceEffect(kind="modify", resource="source.py", metadata={"resource_type": "filesystem"}),
        ))
    else:
        action = {"id": "action", "name": "shell", "args": {"command": "python -m pytest tests/test_feature.py"}}
        result = ToolResult(name="shell", status="ok", output="1 passed")

    model = Mock(request=AsyncMock(side_effect=[
        AIMessage(content="", tool_calls=calls),
        AIMessage(content="", tool_calls=[action]),
        AIMessage(content="", tool_calls=[{
            "id": f"more-{index}", "name": "read", "args": {"path": f"more-{index}.py"},
        } for index in range(23)]),
        AIMessage(content=final),
    ]))
    runner = worker(tmp_path=tmp_path, model_access=model)
    runner.role = "implement"
    runner.catalog = Mock(descriptors=Mock(return_value=[READ.descriptor, PATCH.descriptor, descriptor()]))
    runner.executor.execute.side_effect = [
        *[ToolResult(name="read", status="ok", output="source")] * 24,
        result,
        *[ToolResult(name="read", status="ok", output="source")] * 23,
    ]

    assert asyncio.run(main=runner.run()) == (final, 4, None)
    assert runner.executor.execute.await_count == 48
    assert len([message for message in runner.messages if isinstance(message, HumanMessage)]) == 2


@pytest.mark.parametrize(argnames="command", argvalues=["cat source.py", "git diff --stat"])
def test_shell_inspection_does_not_reset_research_guard(tmp_path, command):
    """Count shell file reads and read-only Git inspection as research rather than progress"""
    model = Mock(request=AsyncMock(return_value=AIMessage(content="", tool_calls=[{
        "id": "read", "name": "shell", "args": {"command": command},
    }])))
    runner = worker(tmp_path=tmp_path, model_access=model)
    runner.role = "verify"

    assert asyncio.run(main=runner.run()) == ("", 36, "budget:research_stalled")
    assert runner.executor.execute.await_count == 36


def test_failed_edit_does_not_reset_research_guard(tmp_path):
    """Stop research that only alternates inspection with unsuccessful edit attempts"""
    model = Mock(request=AsyncMock(return_value=AIMessage(content="", tool_calls=[{
        "id": "edit", "name": "patch_file", "args": {"path": "source.py", "patches": []},
    }])))
    runner = worker(tmp_path=tmp_path, model_access=model)
    runner.role = "implement"
    runner.catalog = Mock(descriptors=Mock(return_value=[PATCH.descriptor]))
    runner.executor.execute.return_value = ToolResult(name="patch_file", status="error", output="No match")

    assert asyncio.run(main=runner.run()) == ("", 36, "budget:research_stalled")
    assert runner.executor.execute.await_count == 36
