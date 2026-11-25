import asyncio
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.subagents.activity import SubagentActivity
from necli.bootstrap.run_tools import RegistryRunToolServicesFactory
from necli.core.models.agent_events import (
    SubagentProgressEvent,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentWorkerRegistered,
)
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.tasks import TOOL, TasksTool


class Settings:
    """Return unmodified tool settings"""

    def get(self, *, key, default=None):
        """Return the caller's default"""
        return default


class Permissions:
    """Allow the read-only integration invocation"""

    async def decide(self, *, request):
        """Allow the requested operation"""
        return PermissionDecision(allowed=True)


@pytest.mark.asyncio
async def test_shell_tasks_through_executor(tmp_path):
    """Inspect a real process through composed services without consuming delivery"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    context = AgentContext(working_dir=str(tmp_path), permission_policy=Permissions())
    hooks = Mock()
    hooks.run.return_value = {}
    factory = RegistryRunToolServicesFactory(registry=registry, settings=Settings(), hooks=hooks, diagnostics=Mock(), cancellation_factory=Mock, background_process_control=supervisor)
    services = factory(context=context, model=Mock(), interaction=None, background=True)

    try:
        identifier = supervisor.start_background(command="sleep 0.3; echo task-marker", cwd=str(tmp_path), env=dict(os.environ), source_tool_call_id="source")
        delegated = asyncio.create_task(coro=asyncio.sleep(delay=0), name="subagent-run-test")
        context.background_tasks.add(delegated)
        context.tool_executor = services.executor
        context.tool_catalog = services.catalog
        active = (await execute_and_show_async(calls=[ToolCall(command="tasks", tool_name="tasks", args={})], event_handler=NullEventSink(), context=context))[0]
        await delegated
        job = json.loads(s=active.output)["shell_jobs"][0]
        assert job["id"] == identifier
        assert job["status"] == "running"
        assert job["source_tool_call_id"] == "source"
        deadline = time.monotonic() + 5

        while supervisor.snapshot(job_id=identifier).status == "running":
            assert time.monotonic() < deadline
            time.sleep(0.01)

        finished = await services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"id": identifier}), working_directory=tmp_path)
        assert "task-marker" in finished.output
        assert supervisor.has_pending_finished()
        empty = await services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={}), working_directory=tmp_path)
        assert json.loads(s=empty.output)["shell_jobs"] == []
        history = await services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"include_finished": True}), working_directory=tmp_path)
        assert len(json.loads(s=history.output)["shell_jobs"]) == 1
        unknown = await services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"id": "missing"}), working_directory=tmp_path)
        assert unknown.status == "error"
        invalid = await services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"include_finished": "yes"}), working_directory=tmp_path)
        assert invalid.status == "error"
        assert len(supervisor.drain()) == 1
    finally:
        supervisor.close()


def test_subagents_phases_calls_and_auxiliary_workers():
    """Inspect phase dependencies and lifecycle details including sparse worker indices"""
    activity = SubagentActivity()
    control = SimpleNamespace(cancel_requested=False, in_tool_thread=False)
    activity.emit(event=SubagentRunStarted(run_id="run", tasks=(SubagentTask(prompt="inspect", role="scout", phase="research", label="first"), SubagentTask(prompt="verify", role="verify", phase="check", depends_on=[1])), model_labels=("one", "two"), controls=(control, control), name="goal", phased=True))
    activity.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="started"))
    call = ToolCall(command="read", tool_name="read", args={"path": "file"}, id="read-1")
    activity.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="tool_started", call=call))
    activity.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="tool_finished", call=call, result=ToolResult(name="read", status="ok", output="contents")))
    activity.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="usage", usage={"input_tokens": 10}))
    activity.emit(event=SubagentWorkerRegistered(run_id="run", index=7, label="merge", role="implement", phase="integration", model_label="three", prompt="merge", control=control))
    activity.emit(event=SubagentProgressEvent(run_id="run", index=7, kind="started"))
    control.cancel_requested = True
    snapshot = activity.snapshots()[0]
    assert snapshot["workers"][1]["depends_on"] == [1]
    assert snapshot["workers"][0]["calls"][0]["result"]["output"] == "contents"
    assert snapshot["workers"][0]["usage"]["input_tokens"] == 10
    assert snapshot["workers"][2]["cancel_requested"]
    assert [phase["status"] for phase in snapshot["phases"]] == ["running", "pending", "running"]
    snapshot["workers"][0]["output"] = "changed"
    assert activity.snapshots()[0]["workers"][0]["output"] == ""
    activity.emit(event=SubagentRunFinished(run_id="run", results=(SubagentResult(task_index=0, response="answer"),)))
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())

    try:
        tool = TasksTool(background=supervisor, subagents=activity)
        assert tool.execute(call=ToolCall(command="tasks", args={})).data["subagent_runs"] == []
        result = tool.execute(call=ToolCall(command="tasks", args={"id": "run"}))
        assert result.data["subagent_runs"][0]["results"][0]["response"] == "answer"
        assert result.data["subagent_runs"][0]["workers"][1]["status"] == "cancelled"
        assert SubagentActivity().snapshots() == []
    finally:
        supervisor.close()


def test_tasks_available_to_main_modes_only():
    """Expose read-only inspection in each main mode without granting worker access"""
    assert TOOL.descriptor.policy.allowed_modes == frozenset(AgentMode)
    assert TOOL.descriptor.policy.read_only
    assert not TOOL.descriptor.policy.allowed_roles
