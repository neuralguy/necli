import asyncio
import threading
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from necli.application.agent.subagent_api import (
    _ApiSubagentRunner,
    _finalize_subagent,
    resolve_subagent_task_model,
    run_api_subagents,
)
from necli.application.agent.subagents.control import SubagentControl
from necli.application.agent.subagents.format import format_subagent_block
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.application.prompts.assembler import PromptContextAssembler
from necli.core.models.agent import ModelSelection
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.provider_messages import AIMessage, ToolMessage
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.models.workspace import WorkspaceLease


def assembler():
    """Create the actual assembler with deterministic acquisition inputs"""
    return PromptContextAssembler(
        working_directory=lambda path: path,
        git_branch=lambda path: "",
        platform_text=lambda: "test",
        project_instructions=lambda path: "",
        user_role=lambda: None,
        skills=lambda: [],
        mcp_tools=lambda: [],
        clock=lambda: datetime(year=2026, month=10, day=7),
    )


def descriptor(*, name="shell", roles=frozenset({"scout"}), background=True):
    """Create a canonical role-aware descriptor"""
    return ToolDescriptor(
        name=name,
        description="test tool",
        category="process",
        input_schema={
            "type": "object",
            "properties": {"command": {"type": "string"}, "background": {"type": "boolean"}},
            "required": ["command", "background"],
        },
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT, AgentMode.PLANNING}),
            scheduling="serial",
            stream_phase="after_stream",
            allowed_roles=roles,
            background_capable=background,
        ),
    )


def worker(*, tmp_path, model_access=None, executor=None, **kwargs):
    """Construct a worker with explicit canonical runtime ports"""
    catalog = Mock()
    catalog.descriptors.return_value = [descriptor()]
    catalog.get.return_value = descriptor()

    if model_access is None:
        model_access = Mock(request=AsyncMock(return_value=AIMessage(content="FINDINGS\nfinal\nCODE\nIMPORTS\nnone")))

    if executor is None:
        executor = Mock(
            execute=AsyncMock(
                return_value=ToolResult(name="shell", status="ok", output="tool content")
            )
        )

    return _ApiSubagentRunner(
        index=0,
        prompt="task",
        provider_id="p",
        model_id="m",
        proof="proof",
        event_sink=Mock(),
        run_id="run",
        control=SubagentControl(cancellation_factory=Mock(return_value=Mock())),
        lease=None,
        role="scout",
        project_root=str(tmp_path),
        model_access=model_access,
        foreground_timeout_seconds=300.0,
        diagnostics=MagicMock(),
        prompt_assembler=assembler(),
        prompt_builder=Mock(build=Mock(return_value="test system")),
        build_system_extension=lambda **kwargs: "",
        catalog=catalog,
        executor=executor,
        store=Mock(progress_path=tmp_path / "progress.md", shared_path=tmp_path / "shared.md"),
        **kwargs,
    )


def test_control_uses_injected_cancellation():
    """Use the supplied cancellation source without constructing tools infrastructure"""
    source = Mock()
    factory = Mock(return_value=source)
    control = SubagentControl(cancellation_factory=factory)
    callback = Mock()
    control.bind_cancel(callback=callback)
    control.set_in_tool_thread(in_tool_thread=True)
    assert control.cancel_scope is source
    assert control.request_cancel() is True
    assert control.request_cancel() is False
    source.cancel.assert_called_once_with()
    callback.assert_called_once_with(True)


def test_worker_executes_injected_port_and_preserves_output(tmp_path):
    """Exercise the common model loop and its canonical execution boundary"""
    model = Mock(
        request=AsyncMock(
            side_effect=[
                AIMessage(
                    content="working",
                    tool_calls=[
                        {
                            "id": "c1",
                            "name": "shell",
                            "args": {"command": "pwd", "background": True},
                        }
                    ],
                ),
                AIMessage(content="IMPLEMENTATION\nfinal output\nCHANGED\nnone\nVERIFICATION\nnone"),
            ]
        )
    )
    executor = Mock(
        execute=AsyncMock(
            return_value=ToolResult(name="shell", status="ok", output="unmodified tool output")
        )
    )
    runner = worker(tmp_path=tmp_path, model_access=model, executor=executor)
    runner.role = "implement"
    result = asyncio.run(runner.run())
    assert result == ("IMPLEMENTATION\nfinal output\nCHANGED\nnone\nVERIFICATION\nnone", 2, None)
    execution = executor.execute.call_args.kwargs
    assert execution["working_directory"] == tmp_path
    assert execution["call"].args["background"] is False
    messages = [message for message in runner.messages if isinstance(message, ToolMessage)]
    assert messages[0].content == "unmodified tool output"
    assert runner.control.in_tool_thread is False


def test_worker_cancels_without_waiting_for_tool_thread(tmp_path):
    """Interrupt the model loop while its synchronous tool remains blocked"""
    started = threading.Event()
    release = threading.Event()

    def blocked_tool():
        """Hold synchronous execution until the test releases its worker"""
        started.set()
        assert release.wait(timeout=5)
        return ToolResult(name="shell", status="ok", output="finished")

    async def execute(*, call, working_directory):
        """Execute the tool through a real worker thread"""
        return await asyncio.to_thread(blocked_tool)

    async def check_cancellation():
        """Cancel the active runner before releasing the blocked tool"""
        model = Mock(request=AsyncMock(return_value=AIMessage(
            content="working",
            tool_calls=[{"id": "c1", "name": "shell", "args": {"command": "pwd"}}],
        )))
        runner = worker(tmp_path=tmp_path, model_access=model, executor=Mock(execute=execute))
        runner.role = "implement"
        task = asyncio.create_task(coro=runner.run())
        runner.control.bind_task(task=task)

        try:
            assert await asyncio.to_thread(started.wait, timeout=2)
            assert runner.control.in_tool_thread
            assert runner.control.request_cancel()

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(fut=task, timeout=0.5)

            assert not release.is_set()
            assert not runner.control.in_tool_thread
            assert model.request.call_count == 1
        finally:
            release.set()

    asyncio.run(main=check_cancellation())


def test_worker_restricts_role_git_and_background(tmp_path):
    """Reject unpermitted calls before invoking the execution port"""
    runner = worker(tmp_path=tmp_path)
    calls = [
        ToolCall(command="git status", args={"command": "git status"}),
        ToolCall(command="write", tool_name="write"),
    ]
    results = asyncio.run(runner._execute_tool_calls(calls=calls))
    assert [result.status for result in results] == ["error", "error"]
    runner.executor.execute.assert_not_called()
    # A scout cannot receive arbitrary shell, even with background removed.
    assert runner._tools_schema() == []
    assert "background" in runner.catalog.descriptors.return_value[0].input_schema["properties"]


def test_worker_collects_filesystem_writes(tmp_path):
    """Collect write effects independently of tool names and ignore read effects"""
    executor = Mock(execute=AsyncMock(return_value=ToolResult(
        name="shell", status="error", output="partial write", effects=[
            ResourceEffect(kind="create", resource="created.txt", metadata={"resource_type": "filesystem"}),
            ResourceEffect(kind="modify", resource=str(tmp_path / "modified.txt"), metadata={"resource_type": "filesystem"}),
            ResourceEffect(kind="delete", resource="deleted.txt", metadata={"resource_type": "filesystem"}),
            ResourceEffect(kind="read", resource="read.txt", metadata={"resource_type": "filesystem"}),
            ResourceEffect(kind="process", resource="process"),
        ],
    )))
    runner = worker(tmp_path=tmp_path, executor=executor)
    runner.role = "implement"
    asyncio.run(runner._execute_tool_calls(calls=[ToolCall(command="write", tool_name="shell", args={"command": "write"})]))
    assert runner.files_changed == {
        str(tmp_path / "created.txt"), str(tmp_path / "modified.txt"), str(tmp_path / "deleted.txt"),
    }


def test_worker_budget_keeps_response_separate(tmp_path):
    """Stop before requesting a model and return machine-readable budget facts"""
    runner = worker(tmp_path=tmp_path, max_wall_sec=0)
    assert asyncio.run(runner.run()) == ("", 1, "budget:wall")
    runner.model_access.request.assert_not_called()


def test_model_routes_preserve_precedence():
    """Use helper for verification and preserve explicit model precedence"""
    routes = Mock()
    routes.effective_route.return_value = ModelSelection(provider_id="helper", model_id="hm")
    providers = Mock()
    providers.get_provider.return_value = None
    providers.resolve_model.return_value = ("resolved", "explicit")
    common = dict(
        requested_provider=None,
        preset_model=None,
        default_provider_id="main",
        default_model_id="mm",
        routes=routes,
        providers=providers,
    )
    assert resolve_subagent_task_model(
        requested_model=None, role="verify", model_route="auto", **common
    ) == ("helper", "hm")
    assert resolve_subagent_task_model(
        requested_model=None, role="scout", model_route="auto", **common
    ) == ("helper", "hm")
    assert resolve_subagent_task_model(
        requested_model="explicit", role="verify", model_route="main", **common
    ) == ("resolved", "explicit")


def test_role_provider_and_legacy_helper_precedence():
    """Prefer explicit providers while recovering legacy helper model selections"""
    routes = Mock()
    routes.effective_route.return_value = ModelSelection(provider_id="chatgpt", model_id="gpt-6-luna")
    providers = Mock()
    providers.get_provider.return_value = None
    providers.resolve_model.return_value = ("nararouter", "other")
    common = dict(role="scout", model_route=None, default_provider_id="nararouter", default_model_id="terra", routes=routes, providers=providers)
    assert resolve_subagent_task_model(requested_model=None, requested_provider=None, preset_model="gpt-6-luna", **common) == ("chatgpt", "gpt-6-luna")
    assert resolve_subagent_task_model(requested_model=None, requested_provider=None, preset_model="gpt-6-luna", preset_provider="chatgpt-2", **common) == ("chatgpt-2", "gpt-6-luna")
    assert resolve_subagent_task_model(requested_model="other", requested_provider="nararouter", preset_model="gpt-6-luna", preset_provider="chatgpt-2", **common) == ("nararouter", "other")
    assert resolve_subagent_task_model(requested_model=None, requested_provider=None, preset_model="other", **common) == ("nararouter", "other")


def test_finalization_releases_after_failure(tmp_path):
    """Preserve finalization and release errors rather than swallowing either"""
    provisioner = Mock()
    provisioner.finalize.side_effect = RuntimeError("finalize")
    provisioner.release.side_effect = RuntimeError("release")
    lease = WorkspaceLease(path=tmp_path, branch="branch", run_id="run", index=0, base_sha="base")
    result = SubagentResult(task_index=0, response="partial content")
    _finalize_subagent(
        result=result,
        task=SubagentTask(prompt="task", role="scout"),
        lease=lease,
        provisioner=provisioner,
    )
    provisioner.release.assert_called_once_with(lease=lease)
    assert "finalize" in result.error
    assert "release" in result.error
    assert result.response == "partial content"


def test_result_format_retains_error_and_output():
    """Retain model output and canonical elapsed facts even when interrupted"""
    text = format_subagent_block(
        result=SubagentResult(task_index=0, response="partial", error="interrupted", elapsed=1.25),
        total=1,
    )
    assert "elapsed_seconds: 1.25" in text
    assert "error: interrupted" in text
    assert "partial" in text
    assert "DONE" not in text


def test_dependency_waves_persist_and_skip_failed_predecessors(tmp_path):
    """Execute real dependency waves and persist failures before skipping successors"""
    store = Mock(
        progress_path=tmp_path / "progress.md",
        shared_path=tmp_path / "shared.md",
        append=AsyncMock(),
    )
    catalog = Mock()
    catalog.descriptors.return_value = []
    model = Mock(
        request=AsyncMock(side_effect=[RuntimeError("failed"), AIMessage(content="FINDINGS\nindependent\nCODE\nIMPORTS\nnone")])
    )
    routes = Mock()
    routes.effective_route.return_value = ModelSelection(provider_id="p", model_id="m")
    providers = Mock()
    tasks = [
        SubagentTask(prompt="fail", role="scout", phase="first"),
        SubagentTask(prompt="dependent", role="scout", depends_on=[1], phase="second"),
        SubagentTask(prompt="independent", role="scout"),
    ]
    results = asyncio.run(
        run_api_subagents(
            tasks=tasks,
            proof="proof",
            default_provider_id="p",
            default_model_id="m",
            event_sink=Mock(),
            run_id="run",
            controls=[
                SubagentControl(cancellation_factory=Mock(return_value=Mock())) for _ in tasks
            ],
            max_concurrency=1,
            leases=[None] * len(tasks),
            project_root=str(tmp_path),
            provisioner=Mock(),
            preset_service=Mock(),
            scheduler=SubagentScheduler(),
            store=store,
            model_access=model,
            routes=routes,
            providers=providers,
            prompt_assembler_factory=lambda **kwargs: assembler(),
            prompt_builder=Mock(build=Mock(return_value="test system")),
            build_system_extension=lambda **kwargs: "",
            catalog=catalog,
            executor_factory=lambda **kwargs: Mock(execute=AsyncMock()),
            foreground_timeout_seconds=300.0,
            diagnostics=MagicMock(),
        )
    )
    assert results[0].error == "RuntimeError: failed"
    assert results[1].error == "dependency_failed:1"
    assert results[1].phase == "second"
    assert results[2].response == "FINDINGS\nindependent\nCODE\nIMPORTS\nnone"
    assert [call.kwargs["result"].task_index for call in store.append.call_args_list] == [0, 2, 1]
    assert all(call.kwargs["total"] == 3 for call in store.append.call_args_list)
