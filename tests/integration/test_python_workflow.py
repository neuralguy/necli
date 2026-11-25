import asyncio
import json
import os
import signal
import textwrap
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.activity import SubagentActivity
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.bootstrap.subagents import _SubagentCatalog
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.agent import ModelSelection
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision
from necli.core.models.tools import ToolCall
from necli.infrastructure.persistence.workflows import WorkflowRepository
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.subagent import SubagentTool
from necli.infrastructure.tools import workflow as workflow_tool
from necli.infrastructure.tools.workflow import TOOL, WorkflowTool
from tests.agent.subagents.helpers import collaborators
from tests.agent.subagents.test_isolated_worktree_dependency_and_merge import git, repository


class Runtime:
    """Exercise real tools, worker loops, persistence and Python with an offline model"""

    def __init__(self, *, project, data, approve=None, provisioner=None, concurrency=2):
        """Bind test-owned services and a real workflow registration"""
        self.project = project
        self.data = data
        self.settings = SimpleNamespace(get=lambda *, key, default=None: default)
        self.activity = SubagentActivity()
        self.registry = create_builtin_tool_registry()
        deps = collaborators()
        deps["catalog"] = _SubagentCatalog(registry=self.registry, settings=self.settings)
        workers = SubagentTool(
            model=ModelSelection(provider_id="p", model_id="m"), working_directory=project,
            event_sink=self.activity, max_concurrency=concurrency, background_tasks=set(), background=True,
            background_supervisor=Mock(), cancellation_factory=self.cancel_scope, provisioner=provisioner,
            preset_service=Mock(list=Mock(return_value=[]), load=Mock(return_value=None)),
            scheduler=SubagentScheduler(), store_factory=None, **deps,
        )
        self.tool = WorkflowTool(workers=workers, repository=WorkflowRepository(root=data))
        self.registry.register(tool=replace(TOOL, handler=self.tool.execute, prepare=self.tool.prepare))
        self.policy = SimpleNamespace(decide=approve or self.allow)

    @staticmethod
    def cancel_scope():
        """Create an independent production cancellation scope"""
        return CancellationScope(processes=Mock())

    @staticmethod
    async def allow(*, request):
        """Assert the existing policy describes Python execution"""
        assert request.operation == "workflow"
        assert request.risk.facts == ("Runs Python code with the user's permissions",)
        return PermissionDecision(allowed=True)

    def script(self, *, code):
        """Write a project workflow source"""
        script = self.project / ".necli" / "workflow" / "example.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(textwrap.dedent(text=code), encoding="utf-8")
        return script

    async def execute(self, *, reference=".necli/workflow/example.py", mode=AgentMode.SWARM, tool="workflow", worker=False):
        """Execute through effective catalog, permission and tool dispatch"""
        catalog_type = RegistryToolCatalog
        if worker:
            catalog_type = _SubagentCatalog
        catalog = catalog_type(registry=self.registry, settings=self.settings)
        executor = RegistryToolExecutor(
            registry=self.registry, catalog=catalog, permission_policy=self.policy, event_sink=self.activity,
            hooks=Mock(run=Mock(return_value={})), diagnostics=Mock(), cancellation_factory=self.cancel_scope,
            mode=mode, handler_context=lambda **_: nullcontext(), bind_cancellation=lambda **_: None,
        )
        return await executor.execute(call=ToolCall(command="", tool_name=tool, args={"workflow": str(reference)}), working_directory=self.project)


def reports(*, result):
    """Read the independently durable workflow and worker reports"""
    run = Path(result.data["report_path"])
    tasks = [json.loads(path.read_text()) for path in (run.parent / "tasks").glob("*.json")]
    return json.loads(run.read_text()), sorted(tasks, key=lambda task: (task["phase_index"], task["label"]))


@pytest.mark.parametrize("mode", list(AgentMode))
async def test_modes_and_direct_execution(tmp_path, mode):
    """Expose only the selected delegation and retain common Swarm tools"""
    runtime = Runtime(project=tmp_path, data=tmp_path / "data")
    catalog = RegistryToolCatalog(registry=runtime.registry, settings=runtime.settings)
    names = {descriptor.name for descriptor in catalog.descriptors(mode=mode)}
    assert ("subagent" in names) == (mode == AgentMode.AGENT)
    assert ("workflow" in names) == (mode == AgentMode.SWARM)
    assert "read" in names
    if mode != AgentMode.PLANNING:
        assert {"create_file", "patch_file", "shell", "web_search"} <= names
    if mode != AgentMode.SWARM:
        assert "not available" in (await runtime.execute(mode=mode)).output
    if mode != AgentMode.AGENT:
        assert "not available" in (await runtime.execute(mode=mode, tool="subagent")).output

    for tool in ("subagent", "workflow"):
        assert "not available" in (await runtime.execute(mode=AgentMode.PLANNING, tool=tool, worker=True)).output


@pytest.mark.parametrize("retry", [True, False])
async def test_real_python_controls_verification_retries(tmp_path, monkeypatch, retry):
    """Persist every attempt and distinguish successful execution from negative or missing evidence"""
    runtime = Runtime(project=tmp_path, data=tmp_path / "data")
    runtime.script(code='''
        from necli.workflow import Agent, Task, WorkflowFailed
        async def run(workflow):
            for attempt in range(2):
                async with workflow.phase(name="repair", brief="Preserve the API") as phase:
                    change = await phase.run(task=Task(agent=Agent(), label="repair", prompt="repair it", acceptance=("works.",)))
                async with workflow.phase(name="review") as phase:
                    review = await phase.run(task=Task(agent=Agent(role="verify"), label="review", prompt="check it", depends_on=(change,)))
                assert review.status == "ok"
                if review.verdict == "pass":
                    return {"attempts": attempt + 1}
            raise WorkflowFailed("Attempts exhausted")
    ''')
    (tmp_path / "evidence.txt").write_text("evidence")

    async def request(worker):
        """Return deterministic model reports and exercise an actual worker tool check"""
        if worker.role == "implement":
            assert worker.brief == "Preserve the API"
            return "IMPLEMENTATION\nChanged\nCHANGED\nnone\nVERIFICATION\nnone", []
        assert "Acceptance criteria:\n- works." in worker.dep_context
        key, criterion = worker.goal_items[0]
        if worker.index == 3 and retry:
            result = await worker._execute_tool_calls(calls=[ToolCall(command="", tool_name="read", args={"path": "evidence.txt", "offset": 0, "limit": 1000})])
            assert result[0].status == "ok", result[0].output
        vote = "FAIL" if worker.index == 1 else "PASS"
        return f"CHECKED\nevidence.txt was read\nGOAL\n[{key}] {criterion.removesuffix('.')} - {vote}\nOUTSTANDING\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", request)
    result = await runtime.execute()
    run, tasks = reports(result=result)
    assert len(tasks) == 4
    assert [task["status"] for task in tasks] == ["ok"] * 4, tasks[-1]["error"]
    assert [task["verdict"] for task in tasks] == [None, "fail", None, "pass" if retry else "inconclusive"]
    assert tasks[1]["criterion_results"] == {"1.1": "fail"}
    assert tasks[3]["criterion_results"] == {"3.1": "pass"}
    assert tasks[1]["depends_on"] == [tasks[0]["task_id"]]
    if retry:
        assert (result.status, run["summary"]) == ("ok", {"attempts": 2})
    else:
        assert (result.status, run["error"]) == ("error", "Attempts exhausted")


async def test_registry_identity_snapshot_denial_and_cross_project(tmp_path, monkeypatch):
    """Read the live source for ID runs while preserving approval snapshots and project context"""
    async def approve(*, request):
        """Modify the on-disk source while the approved snapshot is held by the executor"""
        source.write_text(body.replace("version one", "version two"))
        return PermissionDecision(allowed=True)

    body = '''import os, sys
from pathlib import Path
async def run(workflow):
    async with workflow.phase(name="no workers"):
        print("version one")
    return {"cwd": str(Path.cwd()), "key": os.getenv("OPENAI_API_KEY"), "args": sys.argv[1:]}
'''
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-be-inherited")
    data = tmp_path / "data"
    first_project = tmp_path / "first"
    runtime = Runtime(project=first_project, data=data, approve=approve)
    source = runtime.script(code=body)
    first = await runtime.execute()
    workflow_id = first.data["workflow_id"]
    run, _ = reports(result=first)
    assert run["script_sha256"] == sha256(body.encode()).hexdigest()
    assert (data / workflow_id / "workflow.py").read_bytes() == body.encode()
    assert (Path(first.data["report_path"]).parent / "stdout.log").read_text() == "version one\n"

    async def deny(*, request):
        """Deny the update through the same policy"""
        return PermissionDecision(allowed=False, reason="denied")

    runtime.policy.decide = deny
    for reference in (source, workflow_id):
        assert (await runtime.execute(reference=reference)).output == "[permission denied] denied"

    assert (data / workflow_id / "workflow.py").read_bytes() == body.encode()
    assert len(list((data / workflow_id / "results").iterdir())) == 1
    runtime.policy.decide = runtime.allow
    second = await runtime.execute(reference=workflow_id)
    assert second.data["workflow_id"] == workflow_id
    assert second.data["run_id"] != first.data["run_id"]
    assert (data / workflow_id / "workflow.py").read_text() == body.replace("version one", "version two")
    second_report, _ = reports(result=second)
    assert second_report["script_sha256"] == sha256(source.read_bytes()).hexdigest()
    assert (Path(second.data["report_path"]).parent / "stdout.log").read_text() == "version two\n"
    source.write_text(body.replace("version one", "version three"))

    other = Runtime(project=tmp_path / "other", data=data)
    other.script(code=body)
    third = await other.execute(reference=workflow_id)
    report, _ = reports(result=third)
    assert (report["project"], report["summary"]) == (str(other.project), {"cwd": str(other.project), "key": None, "args": []})
    assert (Path(third.data["report_path"]).parent / "stdout.log").read_text() == "version three\n"
    source.unlink()
    missing = await other.execute(reference=workflow_id)
    assert missing.status == "error"
    assert missing.output.startswith(f"Cannot read workflow source {source}:")
    assert len(list((data / workflow_id / "results").iterdir())) == 3
    source.symlink_to(other.project / ".necli/workflow/example.py")
    assert (await other.execute(reference=workflow_id)).output == "Workflow path must stay inside the project's .necli/workflow directory"
    assert (await other.execute()).data["workflow_id"] != workflow_id
    assert not list(data.glob("*/results/*/workflow.py"))


@pytest.mark.parametrize("code,reason", [("not valid syntax!", "SyntaxError"), ("def run(workflow): pass", "async def run"), ("async def run(workflow, other): pass", "one workflow argument")])
async def test_bad_python_and_entry_point_have_durable_failures(tmp_path, code, reason):
    """Return the cause of interpreter and entry-point failures"""
    runtime = Runtime(project=tmp_path, data=tmp_path / "data")
    runtime.script(code=code)
    result = await runtime.execute()
    run, _ = reports(result=result)
    assert (result.status, run["status"]) == ("error", "error")
    assert reason in run["error"]


async def test_path_escape_and_unknown_id(tmp_path):
    """Reject traversal, symlinks leaving the workflow folder, and unknown identities"""
    runtime = Runtime(project=tmp_path, data=tmp_path / "data")
    source = runtime.script(code="raise AssertionError('must not execute')")
    outside = tmp_path / "outside.py"
    source.rename(outside)
    source.symlink_to(outside)
    for ref in (source, outside, ".necli/workflow/../../outside.py"):
        assert "must stay inside" in (await runtime.execute(reference=ref)).output
    assert (await runtime.execute(reference="wf-0000000000000000")).output == "Unknown workflow ID: wf-0000000000000000"
    assert not runtime.data.exists()


async def test_batch_order_brief_and_host_validation(tmp_path, monkeypatch):
    """Enforce phase ownership and budget while preserving ordered parallel results"""
    runtime = Runtime(project=tmp_path, data=tmp_path / "data", concurrency=2)
    runtime.script(code='''
        from dataclasses import replace
        from necli.workflow import Agent, Task
        async def run(workflow):
            scout = Agent(role="scout")
            phase = workflow.phase(name="Research", brief="Common brief")
            async def reject(call, text):
                try:
                    await call
                except ValueError as error:
                    assert text in str(error), str(error)
                else:
                    raise AssertionError(text)
            await reject(phase.run(task=Task(agent=scout, label="Outside", prompt="outside")), "active phase")
            async with phase:
                batch = [Task(agent=scout, label=str(i), prompt=str(i)) for i in range(3)]
                results = await phase.parallel(tasks=batch)
                await reject(workflow.phase(name="Nested").__aenter__(), "Close the current phase")
                await reject(phase.run(task=Task(agent=scout, label="Same phase", prompt="same", depends_on=(results[0],))), "earlier phase")
            async with workflow.phase(name="Later") as phase:
                foreign = replace(results[0], task_id="another-run")
                await reject(phase.run(task=Task(agent=scout, label="Bad", prompt="bad", depends_on=(foreign,))), "from this run")
                await reject(phase.parallel(tasks=[batch[0]] * 98), "at most 100")
            return [result.report for result in results]
    ''')
    active, peak, finished = 0, 0, []

    async def request(worker):
        """Delay completion so the host must preserve order and honor concurrency"""
        nonlocal active, peak
        assert worker.brief == "Common brief"
        active += 1
        peak = max(peak, active)
        worker.first_response.set()
        if worker.index == 0:
            await asyncio.sleep(0.03)
        finished.append(worker.index)
        active -= 1
        return f"FINDINGS\nworker-{worker.index}", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", request)
    result = await runtime.execute()
    run, tasks = reports(result=result)
    assert (run["status"], len(tasks), peak, finished) == ("ok", 3, 2, [1, 2, 0])
    assert run["summary"] == ["FINDINGS\nworker-0", "FINDINGS\nworker-1", "FINDINGS\nworker-2"]


async def test_cancel_one_worker_and_skip_its_dependent(tmp_path, monkeypatch):
    """Keep siblings running and block only tasks that depend on cancelled execution"""
    runtime = Runtime(project=tmp_path, data=tmp_path / "data")
    runtime.script(code='''
        from necli.workflow import Agent, Task
        async def run(workflow):
            scout = Agent(role="scout")
            async with workflow.phase(name="Research") as phase:
                stopped, sibling = await phase.parallel(tasks=[Task(agent=scout, label=name, prompt=name) for name in ("stopped", "sibling")])
            async with workflow.phase(name="Next") as phase:
                dependent = await phase.run(task=Task(agent=scout, label="dependent", prompt="dependent", depends_on=(stopped,)))
            return [stopped.status, sibling.status, dependent.status]
    ''')
    started = asyncio.Event()

    async def request(worker):
        """Hold the first worker and let cancellation release its warmup peers"""
        assert worker.prompt != "dependent"
        if worker.prompt == "stopped":
            started.set()
            await asyncio.Future()
        return "FINDINGS\nsibling finished", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", request)
    job = asyncio.create_task(runtime.execute())
    await asyncio.wait_for(started.wait(), timeout=10)
    run_id = runtime.activity.snapshots()[0]["id"]
    assert runtime.activity.request_cancel(run_id=run_id, worker_index=1)
    result = await asyncio.wait_for(job, timeout=10)
    run, tasks = reports(result=result)
    assert (result.status, run["summary"]) == ("ok", ["cancelled", "ok", "skipped"])
    assert tasks[-1]["error"] == "dependency_failed:1"


@pytest.mark.parametrize("final", ["pass", "fail", "cancel"])
async def test_git_publishes_selected_snapshots_only(tmp_path, monkeypatch, final):
    """Use real branches, inherited snapshots and the independent publication gate"""
    project, workspace = repository(tmp_path)
    runtime = Runtime(project=project, data=tmp_path / "data", provisioner=workspace)
    base = git(project, "rev-parse", "HEAD")
    runtime.script(code='''
        from necli.workflow import Agent, Task
        async def run(workflow):
            workflow.configure(isolate=True, start_from="working")
            agent = Agent()
            async with workflow.phase(name="Candidates") as phase:
                first, rejected = await phase.parallel(tasks=[Task(agent=agent, label=name, prompt=name, acceptance=("works",)) for name in ("first", "rejected")])
            async with workflow.phase(name="Improve") as phase:
                selected = await phase.run(task=Task(agent=agent, label="selected", prompt="selected", acceptance=("works",), workspace_from=(first,)))
            return workflow.complete(publish=(selected,), summary={"selected": selected.task_id})
    ''')
    reviewing = asyncio.Event()

    async def request(worker):
        """Implement divergent changes and verify the actual integrated file"""
        cwd = Path(worker.working_dir)
        path = cwd / "feature.txt"
        if worker.role == "implement":
            if worker.prompt == "rejected":
                assert not path.exists()
                (cwd / "rejected.txt").write_text("not selected")
            elif worker.prompt == "first":
                path.write_text("first version")
            else:
                assert path.read_text() == "first version"
                path.write_text("selected version")
            return "IMPLEMENTATION\nChanged\nCHANGED\nfeature\nVERIFICATION\nnone", []
        assert "INTEGRATION REVIEW" in worker.prompt
        assert path.read_text() == "selected version"
        assert not (cwd / "rejected.txt").exists()
        if final == "cancel":
            reviewing.set()
            await asyncio.Future()
        checks = await worker._execute_tool_calls(calls=[ToolCall(command="", tool_name="read", args={"path": "feature.txt", "offset": 0, "limit": 1000})])
        assert checks[0].status == "ok", checks[0].output
        vote = "PASS" if final == "pass" else "FAIL"
        return f"CHECKED\nfeature.txt inspected\nGOAL\n[1.1] works - {vote}\nOUTSTANDING\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", request)
    job = asyncio.create_task(runtime.execute())
    if final == "cancel":
        await asyncio.wait_for(reviewing.wait(), timeout=10)
        assert runtime.activity.request_cancel(run_id=runtime.activity.snapshots()[0]["id"])
    result = await job
    report, tasks = reports(result=result)
    revision = workspace.resolve_handoff(working_directory=project).base_sha
    assert git(project, "rev-parse", "HEAD") == base
    assert not (project / "feature.txt").exists()
    assert not (project / "rejected.txt").exists()
    assert len(tasks) == 3
    if final == "pass":
        assert result.status == "ok" and revision != base, result.output
        assert report["git"]["published_revision"] == revision
        assert git(project, "show", f"{revision}:feature.txt") == "selected version"
        assert "rejected.txt" not in git(project, "ls-tree", "--name-only", revision)
        assert all(not Path(task["worktree_path"]).exists() for task in tasks)
    else:
        assert result.status == "error" and revision == base
        assert report["status"] == ("cancelled" if final == "cancel" else "error")
        assert report["git"]["published_revision"] is None


async def test_host_deadline_includes_python_between_phases(tmp_path, monkeypatch):
    """Enforce the run deadline even when the script is not calling the SDK"""
    runtime = Runtime(project=tmp_path, data=tmp_path / "data")
    runtime.script(code='''
        import asyncio
        async def run(workflow):
            async with workflow.phase(name="Finished"):
                pass
            print("between phases", flush=True)
            await asyncio.sleep(60)
    ''')
    monkeypatch.setattr(workflow_tool, "subagent_budgets", lambda *, task_count: (0, 1.0))
    result = await asyncio.wait_for(runtime.execute(), timeout=10)
    run, tasks = reports(result=result)
    assert (run["status"], run["error"], tasks) == ("error", "Workflow run exceeded its wall-clock limit", [])
    assert (Path(result.data["report_path"]).parent / "stdout.log").read_text() == "between phases\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX process states")
@pytest.mark.parametrize("during_worker", [False, True])
async def test_cancellation_saves_partials_and_stops_python_tree(tmp_path, monkeypatch, during_worker):
    """Cancel from run activity both between phases and during a worker"""
    runtime = Runtime(project=tmp_path, data=tmp_path / "data")
    runtime.script(code=f'''
        import os, subprocess, sys
        from necli.workflow import Agent, Task
        async def run(workflow):
            scout = Agent(role="scout")
            async with workflow.phase(name="Completed") as phase:
                await phase.run(task=Task(agent=scout, label="done", prompt="done"))
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            print(os.getpid(), child.pid, flush=True)
            if {during_worker!r}:
                async with workflow.phase(name="Active") as phase:
                    await phase.run(task=Task(agent=scout, label="active", prompt="active"))
            else:
                while True:
                    pass
    ''')
    active = asyncio.Event()

    async def request(worker):
        """Provide one completed report and hold the second worker until cancellation"""
        if worker.prompt == "active":
            active.set()
            await asyncio.Future()
        return "FINDINGS\ncompleted", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", request)
    job = asyncio.create_task(runtime.execute())

    async def running_processes():
        """Wait for the actual PID report instead of UI output"""
        while True:
            logs = list(runtime.data.glob("*/results/*/stdout.log"))
            if logs and (payload := logs[0].read_text()).endswith("\n"):
                return [int(pid) for pid in payload.split()]
            await asyncio.sleep(0.01)

    pids = await asyncio.wait_for(running_processes(), timeout=10)
    if during_worker:
        await asyncio.wait_for(active.wait(), timeout=10)
    assert runtime.activity.request_cancel(run_id=runtime.activity.snapshots()[0]["id"])
    result = await asyncio.wait_for(job, timeout=10)
    run, tasks = reports(result=result)
    assert run["status"] == "cancelled"
    assert [(task["label"], task["status"]) for task in tasks] == ([('done', 'ok'), ('active', 'cancelled')] if during_worker else [('done', 'ok')])
    with pytest.raises(ProcessLookupError):
        os.kill(pids[0], signal.SIGCONT)
    proc = Path(f"/proc/{pids[1]}/stat")
    if proc.exists():
        assert proc.read_text().split(") ", 1)[1][0] in {"Z", "X"}
