from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

import necli.application.agent.subagent_api as subagent_api
from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.application.prompts.builder import PromptBuilder
from necli.bootstrap.prompts import build_subagent_system_extension
from necli.core.models.agent_events import SubagentProgressEvent
from necli.core.models.mode import AgentMode
from necli.core.models.prompts import PromptTemplates
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.core.models.workspace import WorkspaceLease, WorkspaceOutcome
from necli.resources.prompts import base, subagents
from tests.agent.subagents.helpers import collaborators
from tests.agent.subagents.helpers import control as SubagentControl


def prompt_builder():
    """Bind production resource text at the test composition boundary"""
    return PromptBuilder(
        templates=PromptTemplates(
            role=base.ROLE,
            role_enforcement=base.ROLE_ENFORCEMENT,
            base=base.BASE,
            mode_planning=base.MODE_PLANNING,
            subagents_swarm=base.SUBAGENTS_SWARM,
            subagents_agent=base.SUBAGENTS_AGENT,
        )
    )


def make_runner(**kwargs):
    """Construct a runner with required explicit collaborators"""
    services = collaborators()
    kwargs.setdefault("project_root", str(Path.cwd()))
    kwargs.setdefault("foreground_timeout_seconds", services["foreground_timeout_seconds"])
    kwargs.setdefault("diagnostics", services["diagnostics"])
    kwargs.setdefault("model_access", services["model_access"])
    kwargs.setdefault(
        "prompt_assembler",
        services["prompt_assembler_factory"](),
    )
    kwargs.setdefault("catalog", services["catalog"])
    kwargs.setdefault("executor", services["executor_factory"]())
    kwargs.setdefault(
        "store", Mock(progress_path=Path("progress.md"), shared_path=Path("shared.md"))
    )
    return _ApiSubagentRunner(
        **kwargs,
        prompt_builder=prompt_builder(),
        build_system_extension=build_subagent_system_extension,
    )


def run_api_subagents(**kwargs):
    """Supply explicit wave dependencies and resource extensions"""
    kwargs.pop("run_dir")
    kwargs["store"] = kwargs.pop("progress_repository")
    services = collaborators()
    services.update(
        prompt_builder=prompt_builder(), build_system_extension=build_subagent_system_extension
    )
    return subagent_api.run_api_subagents(**kwargs, **services)


class RecordingSink:
    """Collect emitted progress events"""

    def __init__(self) -> None:
        """Initialize an empty event collection"""
        self.events = []

    def emit(self, event) -> None:
        """Record one event"""
        self.events.append(event)


class FinalizingProvisioner:
    """Finalize leases with scripted neutral outcomes"""

    def __init__(self, *, outcome: WorkspaceOutcome | None = None) -> None:
        """Store the scripted outcome"""
        self.outcome = outcome
        self.finalized: list = []

    def checkpoint(self, *, lease, prompt, failed):
        """Record one finalize request and return the scripted outcome"""
        self.finalized.append((lease, prompt, failed))

        if self.outcome is not None:
            return self.outcome

        if failed:
            return WorkspaceOutcome()

        return WorkspaceOutcome(
            commit_sha="sha",
            commits_count=1,
            files_changed=("a.py",),
            diff_stat="1 +",
            has_changes=True,
        )

    def release(self, lease) -> None:
        """Release one lease without Git access"""


class InheritingProvisioner(FinalizingProvisioner):
    """Record dependency inheritance without Git access"""

    def __init__(self) -> None:
        """Start with no inherited leases"""
        super().__init__()
        self.inherited: list = []

    def inherit(self, *, lease, predecessors):
        """Record one inheritance request and keep the lease unchanged"""
        self.inherited.append((lease, tuple(predecessors)))
        return lease

    def has_uncommitted_changes(self, *, lease):
        """Report clean dependency worktrees"""
        return False


class FakePresetService:
    """Serve preset loading without filesystem access"""

    def load(self, name):
        """Return no preset for any name"""
        return None


class ScriptedRepo:
    """Record progress appends without touching real run directories"""

    def __init__(self) -> None:
        """Start with an empty appended list"""
        self.appended: list[SubagentResult] = []
        self.run_directory = Path(".")
        self.progress_path = Path("progress.md")
        self.shared_path = Path("shared.md")

    def initialize(self, total: int) -> None:
        """Record one initialization request"""

    async def append(self, *, result: SubagentResult) -> None:
        """Record one appended result"""
        self.appended.append(result)


def test_scheduler_builds_waves_respecting_dependencies():
    """Verify dependency ordering produces sequential waves"""
    graph = SubagentScheduler().build_graph(
        tasks=[
            SubagentTask(prompt="a", role="scout", depends_on=[2]),
            SubagentTask(prompt="b", role="scout"),
        ]
    )
    assert [list(wave.task_indexes) for wave in SubagentScheduler().waves(graph=graph)] == [
        [1],
        [0],
    ]


@pytest.mark.parametrize(
    ("max_concurrency", "expected_peak"),
    [(30, 30), (100, 30), (0, 30), (-1, 30), (3, 3)],
)
def test_run_api_subagents_limits_active_model_calls(
    monkeypatch, tmp_path, max_concurrency, expected_peak,
):
    """Measure active model calls through the runtime with queued overflow tasks"""
    active = 0
    peak = 0

    async def execute():
        """Hold the first workers until the expected concurrency is reached"""
        release = asyncio.Event()

        async def fake_call_model(runner):
            """Measure overlapping requests and release workers at the expected cap"""
            nonlocal active, peak
            active += 1
            peak = max(peak, active)

            if active == expected_peak:
                release.set()

            try:
                await asyncio.wait_for(fut=release.wait(), timeout=5)
                await asyncio.sleep(delay=0)
                return "FINDINGS\nfinal text\nIMPORTS\nnone", []
            finally:
                active -= 1

        monkeypatch.setattr(
            target=_ApiSubagentRunner, name="_call_model", value=fake_call_model,
        )
        tasks = [SubagentTask(prompt=f"Task {index}", role="scout") for index in range(35)]
        return await run_api_subagents(
            tasks=tasks,
            proof="Concurrency regression",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=RecordingSink(),
            run_id="concurrency",
            controls=[SubagentControl() for _ in tasks],
            max_concurrency=max_concurrency,
            leases=[None] * len(tasks),
            project_root=str(tmp_path),
            provisioner=FinalizingProvisioner(),
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=ScriptedRepo(),
        )

    results = asyncio.run(main=execute())
    assert peak == expected_peak
    assert active == 0
    assert len(results) == 35
    assert all(result.status == "ok" for result in results)


def test_run_api_subagents_runs_tasks_and_emits_events(monkeypatch, tmp_path):
    """Verify task completion and factual progress delivery"""

    async def fake_call_model(runner) -> tuple:
        return "FINDINGS\nfinal text\nIMPORTS\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", fake_call_model)
    sink = RecordingSink()
    repo = ScriptedRepo()
    tasks = [SubagentTask(prompt="task", role="scout", model="m")]
    results = asyncio.run(
        run_api_subagents(
            tasks=tasks,
            proof="x",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=sink,
            run_id="run",
            controls=[SubagentControl()],
            max_concurrency=1,
            leases=[None],
            project_root=str(tmp_path),
            provisioner=FinalizingProvisioner(),
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=repo,
        )
    )

    assert results[0].response == "FINDINGS\nfinal text\nIMPORTS\nnone"
    assert [result.task_index for result in repo.appended] == [0]
    assert all(isinstance(event, SubagentProgressEvent) for event in sink.events)
    assert [event.kind for event in sink.events] == ["queued", "started", "iteration", "done"]


def test_run_api_subagents_dependency_setup_error_emits_errors(tmp_path):
    """Verify an invalid dependency graph returns errors for every task"""
    sink = RecordingSink()
    tasks = [SubagentTask(prompt="task", role="scout", depends_on=[99])]
    results = asyncio.run(
        run_api_subagents(
            tasks=tasks,
            proof="x",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=sink,
            run_id="run",
            controls=[SubagentControl()],
            max_concurrency=1,
            leases=[None],
            project_root=str(tmp_path),
            provisioner=FinalizingProvisioner(),
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=ScriptedRepo(),
        )
    )

    assert "references missing task 99" in results[0].error
    assert sink.events[0].kind == "error"


def test_scheduler_cycle_raises_value_error():
    """Verify cycles report all one-based task numbers"""
    tasks = [
        SubagentTask(prompt="a", role="scout", depends_on=[2]),
        SubagentTask(prompt="b", role="scout", depends_on=[1]),
    ]

    with pytest.raises(ValueError, match=r"^dependency cycle among task\(s\): 1, 2$"):
        SubagentScheduler().build_graph(tasks=tasks)


def test_scheduler_dependency_context_formats_predecessors():
    """Verify predecessor result text is labeled for the dependent task"""
    task = SubagentTask(prompt="task", role="scout", depends_on=[2])
    predecessor = SubagentResult(task_index=1, response="pred output")

    context = SubagentScheduler().dependency_context(task=task, results={1: predecessor})

    assert context == "--- Subagent 2 result ---\npred output"


@pytest.mark.parametrize("role", ["scout", "implement", "verify", "merge"])
def test_runner_prompt_is_independent_of_main_instructions(role):
    """Build actual worker prompts without acquiring or rendering parent instructions"""
    runner = make_runner(
        index=0, prompt="task", provider_id="prov", model_id="m",
        proof="MAIN PROOF SENTINEL", event_sink=RecordingSink(), run_id="run",
        control=SubagentControl(), lease=None, role=role,
    )
    runner.prompt_assembler._project_instructions = Mock(side_effect=AssertionError("project instructions acquired"))
    runner.prompt_assembler._user_role = Mock(side_effect=AssertionError("main role acquired"))
    prompt = runner._build_system_prompt()
    assert "MAIN PROOF SENTINEL" not in prompt
    assert base.ROLE not in prompt
    assert base.ROLE_ENFORCEMENT not in prompt
    assert base.RULES not in prompt
    assert "AGENTS.md contents" not in prompt
    assert f"ROLE: {role.upper()}" in prompt
    assert f"Working directory: {runner.working_dir}" in prompt

    assert base.TOOL_CALL_FORMAT in prompt
    if role == "implement":
        assert subagents.OUTCOME_DISCIPLINE in prompt
        assert subagents.VERIFICATION in prompt
    else:
        assert subagents.OUTCOME_DISCIPLINE not in prompt
        assert subagents.VERIFICATION not in prompt


def test_runner_emits_usage_with_explicit_iteration():
    """Verify usage progress uses a per-response sequence, independent of kernel loops."""
    sink = RecordingSink()
    runner = make_runner(
        index=0,
        prompt="p",
        provider_id="prov",
        model_id="m",
        proof="x",
        event_sink=sink,
        run_id="run",
        control=SubagentControl(),
        lease=None,
        role="scout",
    )
    runner.iterations = 2
    runner._track_usage({"input_tokens": 7, "output_tokens": 3})

    usage = next(event for event in sink.events if event.kind == "usage")
    assert usage.iteration == 0
    assert usage.usage == {"input_tokens": 7, "output_tokens": 3}


def test_runner_emits_iteration_with_zero_based_index(monkeypatch):
    """Verify iteration progress uses the canonical zero-based task index"""
    sink = RecordingSink()
    runner = make_runner(
        index=3,
        prompt="p",
        provider_id="prov",
        model_id="m",
        proof="x",
        event_sink=sink,
        run_id="run",
        control=SubagentControl(),
        lease=None,
        role="scout",
    )

    async def fake_call_model():
        return "FINDINGS\ndone", []

    monkeypatch.setattr(runner, "_call_model", fake_call_model)
    asyncio.run(runner.run())
    iteration = next(event for event in sink.events if event.kind == "iteration")
    assert (iteration.index, iteration.iteration) == (3, 0)


def test_run_api_subagents_runs_waves_and_records_progress(monkeypatch, tmp_path):
    """Verify dependent workers share request prefixes without losing individual context"""
    prompts = {}

    async def fake_call_model(runner):
        """Capture the actual messages assembled for each worker request"""
        prompts[runner.index] = tuple(message.content for message in runner.messages)
        return f"FINDINGS\nresult {runner.index}\nIMPORTS\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", fake_call_model)
    sink = RecordingSink()
    repo = ScriptedRepo()
    tasks = [
        SubagentTask(prompt="first", role="scout"),
        SubagentTask(prompt="second", role="scout", depends_on=[1], brief="Shared brief", acceptance=["Check second"]),
        SubagentTask(prompt="third", role="scout", depends_on=[1], brief="Shared brief", acceptance=["Check third"]),
    ]
    second_path = tmp_path / "worker-2"
    third_path = tmp_path / "worker-3"

    results = asyncio.run(
        run_api_subagents(
            tasks=tasks,
            proof="x",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=sink,
            run_id="run",
            controls=[SubagentControl(), SubagentControl(), SubagentControl()],
            max_concurrency=1,
            leases=[None, WorkspaceLease(path=second_path), WorkspaceLease(path=third_path)],
            project_root=str(tmp_path),
            provisioner=FinalizingProvisioner(),
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=repo,
        )
    )

    assert [result.response for result in results] == [
        "FINDINGS\nresult 0\nIMPORTS\nnone",
        "FINDINGS\nresult 1\nIMPORTS\nnone",
        "FINDINGS\nresult 2\nIMPORTS\nnone",
    ]
    assert [result.task_index for result in repo.appended] == [0, 1, 2]
    assert [event.index for event in sink.events if event.kind == "done"] == [0, 1, 2]
    second_system, second_task = prompts[1]
    third_system, third_task = prompts[2]
    second_prefix, _, second_tail = second_system.partition("ACCEPTANCE CRITERIA\n")
    third_prefix, _, third_tail = third_system.partition("ACCEPTANCE CRITERIA\n")
    assert second_prefix == third_prefix
    assert "Shared brief" in second_prefix
    assert "FINDINGS\nresult 0\nIMPORTS\nnone" in second_prefix
    assert "# Environment\n- Platform:" in second_prefix
    assert second_tail == f"[2.1] Check second\n\n- Working directory: {second_path}"
    assert third_tail == f"[3.1] Check third\n\n- Working directory: {third_path}"
    assert (second_task, third_task) == ("second", "third")


def test_run_api_subagents_dependency_failure_skips_dependents(monkeypatch, tmp_path):
    """Verify a failed predecessor skips dependents while unrelated tasks run"""

    async def fake_call_model(runner):
        if runner.index == 0:
            raise RuntimeError("tool pipeline exploded")
        return f"FINDINGS\nresult {runner.index}\nIMPORTS\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", fake_call_model)
    sink = RecordingSink()
    repo = ScriptedRepo()
    tasks = [
        SubagentTask(prompt="fail", role="scout"),
        SubagentTask(prompt="skip", role="scout", depends_on=[1]),
        SubagentTask(prompt="independent", role="scout"),
    ]

    results = asyncio.run(
        run_api_subagents(
            tasks=tasks,
            proof="x",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=sink,
            run_id="run",
            controls=[SubagentControl() for _ in tasks],
            max_concurrency=1,
            leases=[None] * len(tasks),
            project_root=str(tmp_path),
            provisioner=FinalizingProvisioner(),
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=repo,
        )
    )

    assert results[0].error == "RuntimeError: tool pipeline exploded"
    assert results[1].error == "dependency_failed:1"
    assert results[2].response == "FINDINGS\nresult 2\nIMPORTS\nnone"
    assert [result.task_index for result in repo.appended] == [0, 2, 1]


def test_run_api_subagents_skips_dependency_merge_for_cancelled_task(monkeypatch, tmp_path):
    """Verify a cancelled dependent never triggers workspace inheritance or merges"""

    async def fake_call_model(runner):
        return f"IMPLEMENTATION\nresult {runner.index}\nCHANGED\nnone\nVERIFICATION\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", fake_call_model)
    sink = RecordingSink()
    repo = ScriptedRepo()
    provisioner = InheritingProvisioner()
    tasks = [
        SubagentTask(prompt="implement", role="implement"),
        SubagentTask(prompt="verify", role="verify", depends_on=[1]),
    ]
    controls = [SubagentControl(), SubagentControl()]
    controls[1].cancel_requested = True

    results = asyncio.run(
        run_api_subagents(
            tasks=tasks,
            proof="x",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=sink,
            run_id="run",
            controls=controls,
            max_concurrency=1,
            leases=[Mock(path=tmp_path, branch="impl"), Mock(path=tmp_path, branch="verify")],
            project_root=str(tmp_path),
            provisioner=provisioner,
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=repo,
        )
    )

    assert results[0].response == "IMPLEMENTATION\nresult 0\nCHANGED\nnone\nVERIFICATION\nnone"
    assert results[1].error == "interrupted"
    assert results[1].status == "error"
    assert provisioner.inherited == []


def test_run_api_subagents_dependency_setup_error_fails_all(tmp_path):
    """Verify dependency setup errors fail and persist every task"""
    sink = RecordingSink()
    repo = ScriptedRepo()
    tasks = [
        SubagentTask(prompt="a", role="scout", depends_on=[99]),
        SubagentTask(prompt="b", role="scout", depends_on=[99]),
    ]

    results = asyncio.run(
        run_api_subagents(
            tasks=tasks,
            proof="x",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=sink,
            run_id="run",
            controls=[SubagentControl(), SubagentControl()],
            max_concurrency=1,
            leases=[None, None],
            project_root=str(tmp_path),
            provisioner=FinalizingProvisioner(),
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=repo,
        )
    )

    assert all("references missing task 99" in result.error for result in results)
    assert [result.task_index for result in repo.appended] == [0, 1]


def test_run_api_subagents_resolves_requested_model_and_provider(monkeypatch, tmp_path):
    """Verify explicit task model and provider reach the runner"""
    calls = []

    async def fake_call_model(runner):
        calls.append((runner.provider_id, runner.model_id))
        return "FINDINGS\ndone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", fake_call_model)
    task = SubagentTask(prompt="task", role="scout", model="custom-model", provider="custom-prov")

    asyncio.run(
        run_api_subagents(
            tasks=[task],
            proof="x",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=RecordingSink(),
            run_id="run",
            controls=[SubagentControl()],
            max_concurrency=1,
            leases=[None],
            project_root=str(tmp_path),
            provisioner=FinalizingProvisioner(),
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=ScriptedRepo(),
        )
    )

    assert ("custom-prov", "custom-model") in calls


def test_run_api_subagents_tool_pipeline_failure_marks_error(monkeypatch, tmp_path):
    """Verify tool pipeline exceptions produce error results"""

    async def fake_call_model(runner):
        raise RuntimeError("tool pipeline exploded")

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", fake_call_model)
    results = asyncio.run(
        run_api_subagents(
            tasks=[SubagentTask(prompt="task", role="scout")],
            proof="x",
            default_provider_id="prov",
            default_model_id="dm",
            event_sink=RecordingSink(),
            run_id="run",
            controls=[SubagentControl()],
            max_concurrency=1,
            leases=[None],
            project_root=str(tmp_path),
            provisioner=FinalizingProvisioner(),
            preset_service=FakePresetService(),
            run_dir="",
            scheduler=SubagentScheduler(),
            progress_repository=ScriptedRepo(),
        )
    )

    assert results[0].error == "RuntimeError: tool pipeline exploded"


def test_runner_run_stops_when_wall_clock_budget_expires(monkeypatch):
    """Verify expired budgets stop before issuing a model request"""
    monkeypatch.setattr(subagent_api.time, "monotonic", lambda: 10.0)
    runner = make_runner(
        index=0,
        prompt="p",
        provider_id="prov",
        model_id="m",
        proof="x",
        event_sink=RecordingSink(),
        run_id="run",
        control=SubagentControl(),
        lease=None,
        role="scout",
        max_wall_sec=1,
    )
    runner.activity_start_time = 0
    model_calls = []

    async def fake_call_model():
        model_calls.append(True)
        return "", []

    monkeypatch.setattr(runner, "_call_model", fake_call_model)

    result = asyncio.run(runner.run())

    assert result == ("", 1, "budget:wall")
    assert model_calls == []


def test_runner_run_stops_after_one_model_timeout(monkeypatch):
    """Stop a timed out model request without starting another retry budget"""
    runner = make_runner(
        index=0,
        prompt="p",
        provider_id="prov",
        model_id="m",
        proof="x",
        event_sink=RecordingSink(),
        run_id="run",
        control=SubagentControl(),
        lease=None,
        role="scout",
    )

    attempts = []

    async def timeout():
        """Record the timed out model request"""
        attempts.append(True)
        raise asyncio.TimeoutError

    monkeypatch.setattr(runner, "_call_model", timeout)

    result = asyncio.run(runner._run_kernel())

    assert result == ("", 1, "budget:timeout")
    assert len(attempts) == 1


def test_runner_run_propagates_model_cancellation(monkeypatch):
    """Verify cancellation is not converted to a subagent error result"""
    runner = make_runner(
        index=0,
        prompt="p",
        provider_id="prov",
        model_id="m",
        proof="x",
        event_sink=RecordingSink(),
        run_id="run",
        control=SubagentControl(),
        lease=None,
        role="scout",
    )

    async def cancel():
        raise asyncio.CancelledError

    monkeypatch.setattr(runner, "_call_model", cancel)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(runner._run_kernel())


def test_runner_tool_restrictions_and_schema_allowlist():
    """Verify scouts cannot run processes and worker shell cannot background"""

    runner = make_runner(
        index=0,
        prompt="p",
        provider_id="prov",
        model_id="m",
        proof="x",
        event_sink=RecordingSink(),
        run_id="run",
        control=SubagentControl(),
        lease=None,
        role="scout",
    )

    shell = runner.catalog.get(name="shell")

    def file_policy(roles):
        """Build fixture role restrictions"""
        return ToolPolicy(
            allowed_modes=frozenset({AgentMode.PLANNING}),
            scheduling="serial",
            stream_phase="inline",
            allowed_roles=frozenset(roles),
        )

    descriptors = [
        shell,
        ToolDescriptor(
            name="patch_file",
            description="Write file",
            category="filesystem",
            input_schema={"type": "object", "properties": {}},
            policy=file_policy({"implementer"}),
        ),
        ToolDescriptor(
            name="read",
            description="Read file",
            category="filesystem",
            input_schema={"type": "object", "properties": {}},
            policy=file_policy({"scout", "implementer"}),
        ),
    ]
    runner.catalog = Mock()
    runner.catalog.descriptors.return_value = descriptors
    schemas = runner._tools_schema()
    names = {schema["function"]["name"] for schema in schemas}

    assert names == {"read"}
    runner.role = "implement"
    schemas = runner._tools_schema()
    assert {schema["function"]["name"] for schema in schemas} == {"shell", "read", "patch_file"}
    shell_schema = next(schema for schema in schemas if schema["function"]["name"] == "shell")
    assert "background" not in shell_schema["function"]["parameters"]["properties"]
    assert "background" not in shell_schema["function"]["parameters"].get("required", [])
