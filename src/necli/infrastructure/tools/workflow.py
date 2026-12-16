from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from necli.application.agent.subagents.control import SubagentControl
from necli.application.agent.subagents.scheduler import subagent_budgets
from necli.application.agent.subagents.specs import build_subagent_task
from necli.application.agent.subagents.structured_output import response_validator
from necli.core.models.agent_events import (
    SubagentRunFinished,
    SubagentRunStarted,
    WorkflowPhaseChanged,
)
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.persistence.workflows import (
    WorkflowRepository,
    WorkflowRunStore,
    WorkflowSource,
)
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.infrastructure.tools.subagent import TOOL as SUBAGENT
from necli.infrastructure.tools.subagent import SubagentTool
from necli.infrastructure.tools.workflow_process import run_python

_WORKFLOW_TASK = replace(SUBAGENT.descriptor, input_schema={
    **SUBAGENT.descriptor.input_schema,
    "properties": {**SUBAGENT.descriptor.input_schema["properties"], "schema": {"type": ["object", "boolean"]}},
})


class WorkflowRun:
    """Validate requests and own all worker, phase, dependency and publication state"""

    def __init__(self, *, workers: SubagentTool, store: WorkflowRunStore, run_id: str,
                 control: SubagentControl, timeout: float) -> None:
        """Open a private orchestration session for one Python invocation"""
        self.workers = workers
        self.run_id = run_id
        self.store = store
        self.orchestrator = workers.orchestrator(run_id=run_id, controls=[])
        self.control = control
        self.deadline = asyncio.get_running_loop().time() + timeout
        self.settings: tuple[bool, str] | None = None
        self.phase = None
        self.phase_count = 0
        self.indexes: dict[str, int] = {}
        self.publish: list[int] = []
        self.summary = None
        self.error = None
        self.finished = False

    def _references(self, *, ids, earlier: bool, workspace: bool) -> list[int]:
        """Accept only completed references issued by this host and eligible snapshots"""
        if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids) or len(ids) != len(set(ids)):
            raise ValueError("Expected distinct workflow task results")

        if workspace and ids and (self.settings is None or not self.settings[0]):
            raise ValueError("Workspace inheritance and publication require isolate=True")

        indexes = []
        for task_id in ids:
            index = self.indexes.get(task_id)
            if index not in self.store.results:
                raise ValueError("Dependency must reference a completed task from this run")

            _, task, _ = self.store.tasks[index]
            if earlier and task.phase_index >= self.phase_count:
                raise ValueError("Dependency must reference a task in an earlier phase")

            result = self.store.results[index]
            if workspace and (task.role != "implement" or result.status != "ok" or not result.commit_sha):
                raise ValueError("Workspace inheritance and publication require a successful isolated implementation")
            if workspace and not earlier and (not result.has_changes or result.commits_count <= 0):
                raise ValueError("Publication requires an implementation with committed changes")

            indexes.append(index)
        return indexes

    async def _tasks(self, *, payload) -> list[dict]:
        """Validate a complete batch before registering and dispatching any new workers"""
        if self.phase is None or type(payload.get("phase")) is not int or payload["phase"] != self.phase_count:
            raise ValueError("Tasks can only run inside their active phase")

        requests = payload.get("tasks")
        if not isinstance(requests, list):
            raise ValueError("Expected a list of workflow tasks")

        offset = len(self.store.tasks)
        if offset + len(requests) > 100:
            raise ValueError("Workflow supports at most 100 tasks per run")

        if not requests:
            return []

        name, brief = self.phase
        presets = {preset.name: preset for preset in self.workers.preset_service.list()}
        task_specs = []
        workspace_from = {}
        records = []
        for index, item in enumerate(requests, start=offset):
            if not isinstance(item, dict) or not isinstance(item.get("task"), dict):
                raise ValueError("Invalid workflow task request")

            raw, error = validate_and_normalize(tool_name="workflow task", args=item["task"], descriptor=_WORKFLOW_TASK)
            if error:
                raise ValueError(error)

            task = build_subagent_task(raw=raw, location=f"task {index + 1}", phase=name,
                                       phase_index=self.phase_count, brief=brief, presets=presets)
            task.schema = raw.get("schema")

            if task.schema is not None:
                if task.code:
                    raise ValueError(f"task {index + 1}: schema cannot be combined with code=True")

                try:
                    response_validator(schema=task.schema)
                except ValueError as failure:
                    raise ValueError(f"task {index + 1}: invalid response schema: {failure}") from failure

            self.workers.validate_task(task=task, index=index + 1)
            dependencies = self._references(ids=item.get("depends_on"), earlier=True, workspace=False)
            task.depends_on = [dep + 1 for dep in dependencies]
            workspace_from[index] = tuple(self._references(ids=item.get("workspace_from"), earlier=True, workspace=True))

            if task.role == "verify" and self.settings is not None and self.settings[0]:
                implementations = {dep for dep in dependencies if self.store.tasks[dep][1].role == "implement"}

                if implementations != set(workspace_from[index]):
                    raise ValueError(
                        f"task {index + 1}: isolated verify must reference the same implementations "
                        "in depends_on and workspace_from"
                    )

            task_specs.append(task)
            records.append({"depends_on": item["depends_on"], "workspace_from": item["workspace_from"]})

        previous_tasks = tuple(record[1] for record in self.store.tasks.values())
        for index, (task, record) in enumerate(zip(task_specs, records, strict=True), start=offset):
            task_id = f"task-{uuid4().hex}"
            self.indexes[task_id] = index
            self.store.append_task(index=index, task_id=task_id, task=task, dependencies=record)

        results = await self.orchestrator.execute_phase(
            tasks=task_specs, controls=[SubagentControl(cancellation_factory=self.workers.cancellation_factory) for _ in task_specs],
            previous_tasks=previous_tasks, previous_results=dict(self.store.results), workspace_from=workspace_from,
        )
        return [self.store.result_payload(result=result) for result in results]

    def check_deadline(self) -> None:
        """Reject a request or publication after cancellation or the absolute deadline"""
        if self.control.cancel_requested:
            raise asyncio.CancelledError
        if asyncio.get_running_loop().time() >= self.deadline:
            raise asyncio.TimeoutError

    async def dispatch(self, *, request):
        """Apply one message, rejecting illegal state transitions in the host"""
        self.check_deadline()
        if not isinstance(request, dict) or self.finished:
            raise ValueError("Invalid request or workflow already finished")

        match request.get("op"):
            case "configure":
                isolate = request.get("isolate")
                start_from = request.get("start_from", "latest")
                if self.settings is not None or self.phase_count:
                    raise ValueError("Configure the workflow before its first phase")
                if type(isolate) is not bool or start_from not in ("latest", "working") or (not isolate and "start_from" in request):
                    raise ValueError("start_from must be latest or working and requires isolate=True")
                await self.orchestrator.open(store=self.store, isolate=isolate, start_from=start_from)
                self.settings = isolate, start_from
            case "begin":
                name, brief = request.get("name"), request.get("brief")
                if self.phase is not None:
                    raise ValueError("Close the current phase before starting another")
                if self.settings is None or not isinstance(name, str) or not name.strip() or not isinstance(brief, str):
                    raise ValueError("A phase requires a name and an optional string brief")
                self.phase_count += 1
                self.phase = name.strip(), brief
                self.workers.event_sink.emit(event=WorkflowPhaseChanged(
                    run_id=self.run_id, index=self.phase_count, name=self.phase[0], active=True,
                ))
                return self.phase_count
            case "end":
                if self.phase is None or type(request.get("phase")) is not int or request["phase"] != self.phase_count:
                    raise ValueError("No matching active phase to close")
                name, _ = self.phase
                self.phase = None
                self.workers.event_sink.emit(event=WorkflowPhaseChanged(
                    run_id=self.run_id, index=self.phase_count, name=name, active=False,
                ))
            case "tasks":
                return await self._tasks(payload=request)
            case "finish":
                if self.phase is not None or self.phase_count == 0:
                    raise ValueError("Workflow must finish at least one named phase")
                self.publish = self._references(ids=request.get("publish"), earlier=False, workspace=True)
                self.summary = request.get("summary")
                json.dumps(obj=self.summary, allow_nan=False)
                self.finished = True
            case "failed":
                self.error = str(request.get("message"))[:4000] or "Workflow failed"
                self.finished = True
            case _:
                raise ValueError("Unknown workflow request")
        return None

    async def finalize(self) -> None:
        """Publish only after Python exits successfully and the final review passes"""
        self.check_deadline()
        if self.error:
            raise RuntimeError(self.error)
        if not self.finished:
            raise RuntimeError("Python workflow exited without returning from its entry point")

        if self.publish:
            outcome = await self.orchestrator.finalize(
                tasks=[self.store.tasks[index][1] for index in self.publish],
                results=[self.store.results[index] for index in self.publish],
                before_publish=self.check_deadline,
            )
            if not outcome.startswith("merge: ok"):
                raise RuntimeError(outcome)


class WorkflowTool:
    """Run or schedule a Python workflow using the turn's delegation services"""

    def __init__(self, *, workers: SubagentTool, repository: WorkflowRepository) -> None:
        """Bind shared workers and repository services to the current turn"""
        self.workers = workers
        self.repository = repository

    def prepare(self, *, call: ToolCall, working_directory: Path) -> WorkflowSource:
        """Capture the exact source snapshot before applying the normal tool policy"""
        return self.repository.read(reference=call.args["workflow"], working_directory=working_directory)

    async def execute(self, *, call: ToolCall, prepared: WorkflowSource) -> ToolResult:
        """Start the approved workflow and return its result or a waiting marker"""
        workflow_id, generation = self.repository.register(source=prepared)
        run_id = f"run-{uuid4().hex}"

        if not self.workers.background:
            return await self._run(call=call, prepared=prepared, workflow_id=workflow_id, run_id=run_id, generation=generation)

        supervisor = self.workers.background_supervisor
        started = False

        async def deliver() -> None:
            """Run the workflow and publish its final result to the waiting conversation"""
            nonlocal started
            started = True

            try:
                result = await self._run(call=call, prepared=prepared, workflow_id=workflow_id, run_id=run_id, generation=generation)
            except asyncio.CancelledError:
                supervisor.finish_external_work()
                raise
            except Exception as failure:
                self.workers.diagnostics.record(level="error", event_name="workflow.run_failed", message="Workflow execution failed", values={"error": repr(failure)})
                result = ToolResult(name="workflow", status="error", command=call.command, exit_code=1,
                                    output=f"Workflow {workflow_id} ({run_id}) failed: {failure}", result_kind="workflow")

            result.source_call_id = call.id
            supervisor.publish_external_result(result=result)

        def release(task: asyncio.Task) -> None:
            """Release task ownership and balance registration if execution never started"""
            self.workers.background_tasks.discard(task)

            if not started:
                supervisor.finish_external_work()

        supervisor.register_external_work()
        job = asyncio.create_task(coro=deliver(), name=f"subagent-run-{run_id}")
        self.workers.background_tasks.add(job)
        job.add_done_callback(release)
        return ToolResult(name="workflow", status="ok", command=call.command, exit_code=0, result_kind="workflow",
                          output=f"Started workflow {workflow_id} ({run_id}) in background",
                          data={"wait_for_background": True, "workflow_id": workflow_id, "run_id": run_id})

    async def _run(self, *, call: ToolCall, prepared: WorkflowSource, workflow_id: str, run_id: str, generation: str) -> ToolResult:
        """Run Python, archive worker reports and deliver the script's selected output"""
        workflow_directory = self.repository.root / workflow_id
        directory = workflow_directory / "results" / run_id
        store = WorkflowRunStore(directory=directory, cache=workflow_directory / "cache" / generation,
                                 workflow_id=workflow_id, run_id=run_id, source=prepared)
        _, timeout = subagent_budgets(task_count=100)
        control = SubagentControl(cancellation_factory=self.workers.cancellation_factory)
        run = WorkflowRun(workers=self.workers, store=store, run_id=run_id, control=control, timeout=timeout)
        status, error = "ok", None

        async def execute_script() -> None:
            """Run Python and finalize Git under the same wall-clock deadline"""
            try:
                await run_python(source=prepared, directory=directory, dispatch=run.dispatch)
            except RuntimeError as failure:
                if run.error is not None:
                    raise RuntimeError(run.error) from failure
                raise
            await run.finalize()

        job = asyncio.create_task(execute_script(), name=run_id)
        control.bind_task(task=job)
        self.workers.event_sink.emit(event=SubagentRunStarted(run_id=run_id, tasks=(), model_labels=(), controls=(),
                                                             name=prepared.filename.stem, phased=True, run_control=control))
        interrupted = False
        timed_out = False
        try:
            await asyncio.wait_for(job, timeout=max(0.0, run.deadline - asyncio.get_running_loop().time()))
        except asyncio.TimeoutError:
            timed_out = True
            status, error = "error", "Workflow run exceeded its wall-clock limit"
        except asyncio.CancelledError:
            status, error = "cancelled", "Workflow cancelled"
            interrupted = not control.cancel_requested
        except Exception as failure:
            status, error = "error", str(failure)[:4000] or type(failure).__name__
        finally:
            control.bind_task(task=None)
            orchestrator = run.orchestrator
            try:
                await asyncio.to_thread(orchestrator.close, cancelled=status == "cancelled" or timed_out)
            except Exception as failure:
                status, error = "error", f"Workflow cleanup failed: {failure}"
            git = None
            if run.publish:
                git = {"selected_tasks": [store.tasks[index][0] for index in run.publish],
                       "status": orchestrator.merge_status, "integration_review": orchestrator.integration_review,
                       "published_revision": orchestrator.integration_revision,
                       "branch": orchestrator.integration_branch, "worktree": orchestrator.integration_worktree}
            store.finish(status=status, summary=run.summary, error=error, git=git)
            self.workers.event_sink.emit(event=SubagentRunFinished(
                run_id=run_id, results=tuple(store.results.values()), status=status, error=error or "",
            ))
            try:
                await self.workers.archive(run_id=run_id)
            except Exception as failure:
                self.workers.diagnostics.record(level="error", event_name="workflow.session_archive_failed",
                                                message="Workflow report saved but session archive failed",
                                                values={"run_id": run_id, "error": str(failure)})

        if interrupted:
            raise asyncio.CancelledError

        result = {"workflow_id": workflow_id, "run_id": run_id, "status": status, "report_path": str(store.report_path)}
        if error:
            result["error"] = error.splitlines()[0][:500]

        effects = tuple(ResourceEffect(kind="modify", resource=path, metadata={"resource_type": "filesystem"})
                        for index, worker in store.results.items() if worker.worktree_path is None and store.origins[index] == store.tasks[index][0]
                        for path in worker.files_changed)
        if status != "ok":
            tool_status = "error"
            output = json.dumps(obj=result, ensure_ascii=False)
        else:
            tool_status = "ok"

            if isinstance(run.summary, str):
                output = run.summary
            else:
                output = json.dumps(obj=run.summary, ensure_ascii=False)

        return ToolResult(name="workflow", status=tool_status, output=output,
                          command=call.command, exit_code=int(tool_status == "error"), result_kind="workflow", data=result, effects=effects)


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe execution of the selected Python script to the existing permission policy"""
    return PermissionRequest(operation=call.tool_name, resources=(call.args["workflow"],), parameters=call.args,
                             risk=RiskAssessment(level="tool", facts=("Runs Python code with the user's permissions",)))


async def execute_unbound(*, call: ToolCall) -> ToolResult:
    """Report an uncomposed workflow runtime"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires injected workflow collaborators")


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="workflow", description="Run a Python workflow from the project or by saved ID",
        input_schema={"type": "object", "properties": {"workflow": {"type": "string",
                      "description": "A saved workflow ID or a .py file under the project's .necli/workflow directory"}},
                      "required": ["workflow"], "additionalProperties": False},
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.SWARM}), scheduling="serial", stream_phase="after_stream", delegation=True),
        category="agent", result_kind="workflow",
        nonblank_arguments=("workflow",),
    ),
    handler=execute_unbound, permission_assessor=assess_permission,
    requires_unrestricted_filesystem=True,
)
