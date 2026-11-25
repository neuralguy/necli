import asyncio
from unittest.mock import AsyncMock, Mock

from necli.core.models.provider_messages import AIMessage
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.tools.files.read import TOOL
from tests.agent.subagents.test_injected_boundaries import worker


def test_scout_keeps_tools_available_across_batches_without_cumulative_cap(tmp_path):
    """Execute distinct calls across batches without hiding tools while rejecting duplicates"""
    executor = Mock(execute=AsyncMock(return_value=ToolResult(name="read", status="ok", output="content")))
    calls = [{"id": str(index), "name": "read", "args": {"path": f"{index}.py"}} for index in range(25)]
    calls.insert(1, {"id": "duplicate", "name": "read", "args": {"path": "0.py"}})
    model = Mock(request=AsyncMock(side_effect=[
        AIMessage(content="", tool_calls=calls),
        AIMessage(content="", tool_calls=[{"id": "next", "name": "read", "args": {"path": "next.py"}}]),
        AIMessage(content="FINDINGS\nComplete report"),
    ]))
    runner = worker(tmp_path=tmp_path, model_access=model, executor=executor)
    runner.catalog = Mock(descriptors=Mock(return_value=[TOOL.descriptor]))

    final, _, error = asyncio.run(main=runner.run())

    assert final == "FINDINGS\nComplete report"
    assert error is None
    assert executor.execute.await_count == 26
    assert [call.kwargs["call"].args["path"] for call in executor.execute.await_args_list] == [
        *[f"{index}.py" for index in range(25)], "next.py",
    ]
    schemas = model.request.call_args_list[0].kwargs["tools"]
    assert [schema["function"]["name"] for schema in schemas] == ["read"]

    for request in model.request.call_args_list[1:]:
        assert request.kwargs["tools"] == schemas

    outputs = [message.content for message in runner.messages if getattr(message, "tool_call_id", None)]
    assert outputs == [
        "content",
        "[error exit=1]\nDuplicate scout tool call. Use the previous result and return findings when sufficient",
        *["content"] * 25,
    ]


def test_scout_repeated_calls_remind_after_thirty_without_stopping(tmp_path):
    """Warn after 30 and every 10 further attempted calls, including duplicates."""
    executor = Mock(execute=AsyncMock(return_value=ToolResult(name="read", status="ok", output="content")))
    tool_request = AIMessage(content="", tool_calls=[
        {"id": "call", "name": "read", "args": {"path": "a.py"}},
    ])
    model = Mock(request=AsyncMock(side_effect=[tool_request] * 40 + [
        AIMessage(content="FINDINGS\nFinal answer"),
    ]))
    runner = worker(tmp_path=tmp_path, model_access=model, executor=executor)
    runner.catalog = Mock(descriptors=Mock(return_value=[TOOL.descriptor]))

    text, iterations, error = asyncio.run(main=runner.run())

    assert (text, iterations, error) == ("FINDINGS\nFinal answer", 41, None)
    assert executor.execute.await_count == 1
    reminders = [message.content for message in runner.messages
                 if "Stop investigating now" in message.content]
    assert len(reminders) == 2
    assert "30 tools" in reminders[0]
    assert "40 tools" in reminders[1]
    assert model.request.await_count == 41


def test_other_roles_can_repeat_calls(tmp_path):
    """Keep repeated calls available to implementation workers"""
    executor = Mock(execute=AsyncMock(return_value=ToolResult(name="read", status="ok", output="content")))
    runner = worker(tmp_path=tmp_path, executor=executor)
    runner.role = "implement"
    runner.catalog = Mock(descriptors=Mock(return_value=[TOOL.descriptor]))
    call = ToolCall(tool_name="read", command="read", args={"path": "a.py"})

    results = asyncio.run(main=runner._execute_tool_calls(calls=[call, call]))

    assert [result.status for result in results] == ["ok", "ok"]
    assert executor.execute.await_count == 2
