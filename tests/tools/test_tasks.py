import asyncio
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.messages import build_structured_tool_results
from necli.application.agent.subagents.activity import SubagentActivity
from necli.application.agent.subagents.control import SubagentControl
from necli.bootstrap.run_tools import RegistryRunToolServicesFactory
from necli.bootstrap.session import create_session_service
from necli.core.models.agent_events import (
    SubagentProgressEvent,
    SubagentRunArchiveCompleted,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentWorkerRegistered,
)
from necli.core.models.archive import ArchivedMapping
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.tasks import TOOL, TasksTool, assess_permission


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
async def test_shell_job_inspection_and_finished_delivery_through_executor(tmp_path):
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
        supervisor.start_background(command="sleep 30", cwd=str(tmp_path), env=dict(os.environ), visible=False, deliver_result=False)
        identifier = supervisor.start_background(command="sleep 0.3; echo task-marker", cwd=str(tmp_path), env=dict(os.environ), source_tool_call_id="source")
        delegated = asyncio.create_task(coro=asyncio.sleep(delay=0), name="subagent-run-test")
        context.background_tasks.add(delegated)
        context.tool_executor = services.executor
        context.tool_catalog = services.catalog
        active = (await execute_and_show_async(calls=[ToolCall(command="tasks", tool_name="tasks", args={})], event_handler=NullEventSink(), context=context))[0]
        await delegated
        job, = json.loads(s=active.output)["shell_jobs"]
        assert job["id"] == identifier
        assert job["status"] == "running"
        assert job["source_tool_call_id"] == "source"
        assert 0 <= job["elapsed_seconds"] < 5
        deadline = time.monotonic() + 5

        while supervisor.snapshot(job_id=identifier).status == "running":
            assert time.monotonic() < deadline
            time.sleep(0.01)

        finished = await services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"id": identifier}), working_directory=tmp_path)
        assert finished.data["shell_jobs"][0]["output"] == "task-marker\n"
        default = await services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={}), working_directory=tmp_path)
        assert default.data["shell_jobs"] == []
        history = await services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"include_finished": True}), working_directory=tmp_path)
        assert [job["id"] for job in history.data["shell_jobs"]] == [identifier]
        assert 0 <= finished.data["shell_jobs"][0]["elapsed_seconds"] < 5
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


async def test_subagent_inspection_tracks_phases_workers_and_results():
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
        assert (await tool.execute(call=ToolCall(command="tasks", args={}))).data["subagent_runs"] == []
        result = await tool.execute(call=ToolCall(command="tasks", args={"id": "run"}))
        assert result.data["subagent_runs"][0]["results"][0]["response"] == "answer"
        assert result.data["subagent_runs"][0]["workers"][1]["status"] == "cancelled"
    finally:
        supervisor.close()


@pytest.mark.parametrize(argnames="finished", argvalues=[False, True])
async def test_tasks_passes_complete_subagent_response_to_model(task_runtime, finished):
    """Preserve long live and completed worker responses in model tool messages"""
    runtime = task_runtime
    response = "begin\n" + "full worker response\n" * 4000 + "end"
    control = SubagentControl(cancellation_factory=lambda: CancellationScope(processes=runtime.supervisor))
    activity = runtime.context.subagent_activity
    activity.emit(event=SubagentRunStarted(run_id="run", tasks=(SubagentTask(prompt="inspect", role="scout"),), model_labels=("one",), controls=(control,), name="goal", phased=False))
    activity.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="chunk", text="begin"))
    activity.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="chunk", text=response))

    if finished:
        activity.emit(event=SubagentRunFinished(run_id="run", results=(SubagentResult(task_index=0, response=response),)))

    runtime.context.tool_catalog = runtime.services.catalog
    call = ToolCall(command="tasks", tool_name="tasks", args={"id": "run"})
    result = await runtime.services.executor.execute(call=call, working_directory=runtime.directory)
    messages = build_structured_tool_results(results=[result], calls=[call], round_index=0, context=runtime.context)
    assert result.status == "ok", result.output
    assert len(result.output) > 50000
    assert messages[0]["output"] == result.output
    run = json.loads(s=messages[0]["output"])["subagent_runs"][0]
    assert run["workers"][0]["output"] == response

    if finished:
        assert run["results"][0]["response"] == response


async def test_finished_subagent_inspection_uses_disk_without_retaining_payloads(tmp_path):
    """Preserve full completed inspection across reopening without resident calls or controls"""
    counter = SimpleNamespace(count=lambda *, text, model="": len(text))
    service = create_session_service(root=tmp_path, pricing=ModelPricingCatalog(), token_counter=counter)
    session = service.create()
    session.add_user_message(content="inspect")
    activity = SubagentActivity()
    activity.bind_session(session=session)
    control = SimpleNamespace(cancel_requested=False, in_tool_thread=False)
    output = "complete tool output\n" * 10000
    activity.emit(event=SubagentRunStarted(run_id="archived", tasks=(SubagentTask(prompt="inspect", role="scout"),), model_labels=("one",), controls=(control,), name="goal", phased=False))
    call = ToolCall(id="source", tool_name="read", command="read", args={"path": "file"})
    activity.emit(event=SubagentProgressEvent(run_id="archived", index=0, kind="tool_started", call=call))
    activity.emit(event=SubagentProgressEvent(run_id="archived", index=0, kind="tool_finished", call=call, result=ToolResult(name="read", status="ok", output=output)))
    activity.emit(event=SubagentRunFinished(run_id="archived", results=(SubagentResult(task_index=0, response=output),)))
    await service.save_subagent_run(session=session, run_id="archived")
    activity.emit(event=SubagentRunArchiveCompleted(run_id="archived", saved=True))
    assert isinstance(activity._runs["archived"], ArchivedMapping)
    assert "workers" not in activity._runs["archived"]
    assert activity._controls == {}
    assert activity.snapshots(include_finished=False) == []
    reopened = service.load(session_id=session.id)
    restored = SubagentActivity()
    restored.bind_session(session=reopened)
    snapshot = restored.snapshots(run_id="archived")[0]
    assert snapshot["workers"][0]["calls"][0]["result"]["output"] == output
    assert snapshot["results"][0]["response"] == output
    assert restored.request_cancel(run_id="archived") is False
    assert "workers" not in restored._runs["archived"]


def test_tasks_available_to_main_modes_only():
    """Expose task control in each main mode without granting worker access"""
    assert TOOL.descriptor.policy.allowed_modes == frozenset(AgentMode)
    assert not TOOL.descriptor.policy.read_only
    assert not TOOL.descriptor.policy.allowed_roles


@pytest.fixture
def task_runtime(tmp_path):
    """Compose the real task executor and cancellation owners"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    context = AgentContext(working_dir=str(tmp_path), permission_policy=Permissions())
    hooks = Mock()
    hooks.run.return_value = {}
    factory = RegistryRunToolServicesFactory(registry=registry, settings=Settings(), hooks=hooks, diagnostics=Mock(), cancellation_factory=Mock, background_process_control=supervisor)
    services = factory(context=context, model=Mock(), interaction=None, background=True)

    try:
        yield SimpleNamespace(supervisor=supervisor, context=context, services=services, directory=tmp_path)
    finally:
        supervisor.close()


async def test_tasks_cancels_real_shell_process_without_delivering_completion(task_runtime):
    """Stop a managed command through schema validation and the real executor"""
    runtime = task_runtime
    identifier = runtime.supervisor.start_background(command="sleep 30", cwd=str(runtime.directory), env=dict(os.environ))
    result = await runtime.services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"action": "cancel", "id": identifier}), working_directory=runtime.directory)
    assert result.status == "ok", result.output
    assert result.data["cancellation"] == {"id": identifier, "worker_index": None, "requested": True}
    deadline = time.monotonic() + 5

    while runtime.supervisor.snapshot(job_id=identifier).status == "running":
        assert time.monotonic() < deadline
        await asyncio.sleep(delay=0.01)

    snapshot = runtime.supervisor.snapshot(job_id=identifier)
    assert snapshot.status == "cancelled"
    assert snapshot.cancel_requested
    assert not runtime.supervisor.has_pending_finished()
    repeated = await runtime.services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"action": "cancel", "id": identifier}), working_directory=runtime.directory)
    assert repeated.data["cancellation"]["requested"] is False


@pytest.mark.parametrize(argnames="worker_index", argvalues=[None, 2])
async def test_tasks_cancels_owned_subagent_workers_on_their_event_loop(task_runtime, worker_index):
    """Cancel live workers or the whole run without affecting a different run"""
    runtime = task_runtime
    activity = runtime.context.subagent_activity
    controls = [SubagentControl(cancellation_factory=lambda: CancellationScope(processes=runtime.supervisor)) for _ in range(3)]
    workers = [asyncio.create_task(coro=asyncio.sleep(delay=30)) for _ in controls]

    for control, worker in zip(controls, workers, strict=True):
        control.bind_task(task=worker)

    activity.emit(event=SubagentRunStarted(run_id="run", tasks=(SubagentTask(prompt="one", role="scout"), SubagentTask(prompt="two", role="verify")), model_labels=("one", "two"), controls=tuple(controls[:2]), name="goal", phased=True))
    activity.emit(event=SubagentRunStarted(run_id="other", tasks=(SubagentTask(prompt="other", role="scout"),), model_labels=("other",), controls=(controls[2],), name="other", phased=False))
    args = {"action": "cancel", "id": "run"}

    if worker_index is not None:
        args["worker_index"] = worker_index

    try:
        missing = await runtime.services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"action": "cancel", "id": "run", "worker_index": 99}), working_directory=runtime.directory)
        assert missing.status == "error"
        assert not any(control.cancel_requested for control in controls)
        result = await runtime.services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args=args), working_directory=runtime.directory)
        await asyncio.sleep(delay=0)
        await asyncio.sleep(delay=0)
        assert result.status == "ok", result.output
        assert result.data["cancellation"] == {"id": "run", "worker_index": worker_index, "requested": True}
        assert workers[1].cancelled()
        assert controls[1].cancel_requested
        assert not workers[2].done()
        assert not controls[2].cancel_requested

        if worker_index is None:
            assert workers[0].cancelled()
        else:
            assert not workers[0].done()

    finally:
        for worker in workers:
            worker.cancel()

        await asyncio.gather(*workers, return_exceptions=True)


@pytest.mark.parametrize(argnames="args", argvalues=[{"action": "cancel"}, {"action": "stop", "id": "run"}, {"action": "cancel", "id": "run", "worker_index": 0}, {"id": "run", "worker_index": 1}])
async def test_tasks_rejects_invalid_cancellation_arguments(task_runtime, args):
    """Reject malformed cancellation requests at the shared schema boundary"""
    result = await task_runtime.services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args=args), working_directory=task_runtime.directory)
    assert result.status == "error"
    assert result.output.startswith("Invalid arguments for tasks")


async def test_tasks_reports_missing_cancellation_targets(task_runtime):
    """Report unknown runs and worker indexes without cancelling other workers"""
    result = await task_runtime.services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"action": "cancel", "id": "missing"}), working_directory=task_runtime.directory)
    assert result.status == "error"
    assert result.output == "Task or subagent worker 'missing' was not found"


async def test_task_cancellation_requires_permission(task_runtime):
    """Do not cancel work when the permission policy rejects task control"""
    permissions = SimpleNamespace(decide=AsyncMock(return_value=PermissionDecision(allowed=False, reason="denied")))
    task_runtime.services.executor.permission_policy = permissions
    result = await task_runtime.services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={"action": "cancel", "id": "missing"}), working_directory=task_runtime.directory)
    assert result.status == "error"
    assert result.output == "[permission denied] denied"
    assert permissions.decide.call_args.kwargs["request"].risk.level == "tool"
    assert assess_permission(call=ToolCall(command="tasks", args={})).risk.level == "read_only"


async def test_shell_duration_uses_monotonic_time_while_runs_use_calendar_time(task_runtime, monkeypatch):
    """Keep process duration independent of calendar time and preserve run timing"""
    runtime = task_runtime
    started = time.monotonic()
    identifier = runtime.supervisor.start_background(command="sleep 30", cwd=str(runtime.directory), env=dict(os.environ))
    run_started = time.time()
    control = SubagentControl(cancellation_factory=lambda: CancellationScope(processes=runtime.supervisor))
    runtime.context.subagent_activity.emit(event=SubagentRunStarted(run_id="run", tasks=(SubagentTask(prompt="inspect", role="scout"),), model_labels=("one",), controls=(control,), name="goal", phased=False))
    monkeypatch.setattr(target="necli.infrastructure.tools.tasks.time.time", name=lambda: run_started + 60)
    result = await runtime.services.executor.execute(call=ToolCall(command="tasks", tool_name="tasks", args={}), working_directory=runtime.directory)
    assert result.status == "ok", result.output
    job = result.data["shell_jobs"][0]
    assert job["id"] == identifier
    assert 0 <= job["elapsed_seconds"] <= time.monotonic() - started
    assert result.data["subagent_runs"][0]["elapsed_seconds"] == pytest.approx(expected=60, abs=0.1)
