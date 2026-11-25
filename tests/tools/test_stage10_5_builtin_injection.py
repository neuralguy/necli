import asyncio
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest

import necli.infrastructure.tools.subagent as subagent_module
from necli.application.prompts.builder import PromptBuilder
from necli.bootstrap.prompts import build_subagent_system_extension
from necli.core.models.agent import ModelSelection
from necli.core.models.prompts import PromptTemplates
from necli.core.models.subagents import SubagentResult
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.mcp_client import MCPTool, register_mcp_tools
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.runtime.expand_result import TOOL as EXPAND_TOOL
from necli.infrastructure.tools.runtime.expand_result import ExpandResultTool
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.infrastructure.tools.subagent import SubagentTool


def subagent_tool(*, tmp_path, background, supervisor):
    """Construct a delegation handler with explicitly supplied runtime collaborators"""
    return SubagentTool(
        model=ModelSelection(provider_id="provider", model_id="main"),
        working_directory=tmp_path,
        event_sink=Mock(),
        max_concurrency=3,
        background_tasks=set(),
        background=background,
        background_supervisor=supervisor,
        cancellation_factory=partial(CancellationScope, processes=supervisor),
        provisioner=Mock(),
        preset_service=Mock(**{"list.return_value": []}),
        scheduler=Mock(),
        store_factory=Mock(),
        model_access=Mock(),
        routes=Mock(),
        providers=Mock(),
        prompt_assembler_factory=Mock(),
        prompt_builder=PromptBuilder(
            templates=PromptTemplates(
                role="Test role",
                role_enforcement="Test enforcement",
                base="{externals}",
                mode_planning="Planning",
                subagents_swarm="Swarm",
                subagents_agent="Test guide",
            )
        ),
        build_system_extension=build_subagent_system_extension,
        catalog=Mock(),
        executor_factory=Mock(),
        foreground_timeout_seconds=60,
        diagnostics=Mock(),
    )


def test_subagent_resolves_preset_provider_and_emits_model_label(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from necli.core.models.workspace import AgentPreset
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    tool = subagent_tool(tmp_path=tmp_path, background=False, supervisor=supervisor)
    tool.mode = "agent"
    tool.preset_service.list.return_value = [AgentPreset(name="scout", description="", base="scout", model="shared", provider="chatgpt-2")]
    tool.providers.get_provider.return_value = SimpleNamespace(enabled=True, models=[SimpleNamespace(model_id="shared", display_name="shared")])
    orchestrator = Mock(run=AsyncMock(return_value=[SubagentResult(task_index=0, response="done")]), run_dir=None, merge_status="")
    monkeypatch.setattr(subagent_module, "SubagentOrchestrator", Mock(return_value=orchestrator))
    call = ToolCall(command="delegate", tool_name="subagent", args={"prompt": "inspect", "role": "scout", "label": "find"})
    result = asyncio.run(tool.execute(call=call))
    assert result.status == "ok"
    tool.providers.get_provider.assert_called_with(provider_id="chatgpt-2")
    event = tool.event_sink.emit.call_args_list[0].kwargs["event"]
    assert event.model_labels == ("shared",)
    supervisor.close()


def test_subagent_foreground_preserves_phase_dependencies(tmp_path, monkeypatch):
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    tool = subagent_tool(tmp_path=tmp_path, background=False, supervisor=supervisor)
    orchestrator = Mock(
        run=AsyncMock(return_value=[SubagentResult(task_index=0, response="done")]), run_dir=None, merge_status=""
    )
    constructor = Mock(return_value=orchestrator)
    resolver = Mock(return_value=("provider", "helper"))
    monkeypatch.setattr(target=subagent_module, name="SubagentOrchestrator", value=constructor)
    monkeypatch.setattr(target=subagent_module, name="resolve_subagent_task_model", value=resolver)
    call = ToolCall(
        command="delegate",
        tool_name="subagent",
        args={
            "phases": [
                {"name": "first", "tasks": [{"prompt": "inspect", "role": "scout", "label": "find"}]},
                {"name": "second", "tasks": [{"prompt": "implement", "role": "implement",
                                                "label": "build", "depends_on": [1],
                                                "acceptance": ["it works"]}]},
            ]
        },
    )
    result = asyncio.run(main=tool.execute(call=call))
    tasks = orchestrator.run.call_args.kwargs["tasks"]

    assert result.status == "ok"
    assert tasks[1].depends_on == [1]
    assert tasks[1].acceptance == ["it works"]
    assert all(task.model == "default" and task.provider == "default" for task in tasks)
    tool.providers.get_provider.assert_not_called()
    assert len(constructor.call_args.kwargs["controls"]) == 2
    supervisor.close()


@pytest.mark.asyncio
async def test_subagent_cancellation_queues_worker_marker_without_wakeup(tmp_path, monkeypatch):
    """Retain the cancelled worker identity without publishing a completion"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    tool = subagent_tool(tmp_path=tmp_path, background=True, supervisor=supervisor)
    tool.mode = "agent"
    started = asyncio.Event()
    constructor = Mock()

    async def run(*, tasks):
        """Wait for cancellation through the worker control exposed to the frontend"""
        assert tasks[0].prompt == "inspect"
        control = constructor.call_args.kwargs["controls"][0]
        control.bind_task(task=asyncio.current_task())
        started.set()
        await asyncio.Event().wait()

    constructor.return_value = Mock(run=run, run_dir=None, merge_status="")
    monkeypatch.setattr(target=subagent_module, name="SubagentOrchestrator", value=constructor)
    monkeypatch.setattr(target=subagent_module, name="resolve_subagent_task_model", value=Mock(return_value=("provider", "helper")))
    supervisor.register_event_loop(loop=asyncio.get_running_loop())

    try:
        result = await tool.execute(call=ToolCall(command="delegate", tool_name="subagent", args={"prompt": "inspect", "role": "scout", "label": "find"}))
        assert result.status == "ok"
        await asyncio.wait_for(fut=started.wait(), timeout=5)
        event = tool.event_sink.emit.call_args_list[0].kwargs["event"]
        control = event.controls[0]
        assert control.request_cancel()
        assert not control.request_cancel()
        await asyncio.gather(*tool.background_tasks, return_exceptions=True)
        await asyncio.sleep(delay=0)
        assert not supervisor.get_finish_event().is_set()
        assert supervisor.drain() == []
        assert supervisor.consume_interruptions() == (
            f"[Subagent interrupted by user: {event.run_id}, worker 1]\nTask: find",
        )
        assert supervisor.consume_interruptions() == ()
    finally:
        supervisor.close()


async def test_cancellation_waits_for_subagent_archive_before_releasing_run(tmp_path, monkeypatch):
    """Join an ongoing archive write without delivering a result after cancellation"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    tool = subagent_tool(tmp_path=tmp_path, background=True, supervisor=supervisor)
    tool.mode = "agent"
    archive_started = asyncio.Event()
    release = asyncio.Event()

    async def save(*, run_id):
        """Hold the archive until the caller has requested cancellation"""
        assert run_id == result.data["subagent_run_id"]
        archive_started.set()
        await release.wait()
        return ()

    tool.save_run = save
    monkeypatch.setattr(target=subagent_module, name="SubagentOrchestrator", value=Mock(return_value=Mock(
        run=AsyncMock(return_value=[SubagentResult(task_index=0, response="done")]), run_dir=None, merge_status="",
    )))
    monkeypatch.setattr(target=subagent_module, name="resolve_subagent_task_model", value=Mock(return_value=("provider", "helper")))
    result = await tool.execute(call=ToolCall(command="delegate", tool_name="subagent", args={"prompt": "inspect", "role": "scout", "label": "find"}))
    task = next(iter(tool.background_tasks))

    try:
        await asyncio.wait_for(fut=archive_started.wait(), timeout=5)
        task.cancel()
        await asyncio.sleep(delay=0)
        assert not task.done()
        assert supervisor.drain() == []
    finally:
        release.set()
        with pytest.raises(expected_exception=asyncio.CancelledError):
            await task
        supervisor.close()

    assert supervisor.drain() == []
    assert tool.event_sink.emit.call_args.kwargs["event"] == subagent_module.SubagentRunArchiveCompleted(
        run_id=result.data["subagent_run_id"], saved=True,
    )


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.asyncio
async def test_subagent_background_publication(tmp_path, monkeypatch, failure):
    """Publish exactly one owned result and remove the completed background task"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    tool = subagent_tool(tmp_path=tmp_path, background=True, supervisor=supervisor)
    tool.mode = "agent"
    run = AsyncMock(return_value=[SubagentResult(task_index=0, response="done")])

    if failure:
        run.side_effect = RuntimeError("probe failure")

    monkeypatch.setattr(
        target=subagent_module,
        name="SubagentOrchestrator",
        value=Mock(return_value=Mock(run=run, run_dir=None, merge_status="")),
    )
    monkeypatch.setattr(
        target=subagent_module,
        name="resolve_subagent_task_model",
        value=Mock(return_value=("provider", "helper")),
    )
    result = await tool.execute(
        call=ToolCall(
            command="delegate",
            tool_name="subagent",
            args={"prompt": "work", "label": "probe", "role": "scout"},
            id="delegated-call",
        )
    )
    tasks = tuple(tool.background_tasks)

    assert result.status == "ok"
    assert supervisor.running()
    await asyncio.gather(*tasks)
    delivered = supervisor.drain()

    assert len(delivered) == 1
    assert delivered[0].command == "delegate"
    assert delivered[0].source_call_id == "delegated-call"
    assert delivered[0].result_kind == "subagent"
    assert (delivered[0].status == "error") == failure
    assert not supervisor.running()
    assert not tool.background_tasks
    assert supervisor.drain() == []
    supervisor.close()


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.asyncio
async def test_subagent_background_cancellation(tmp_path, monkeypatch, started):
    """Release external work even when cancellation precedes coroutine startup"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    tool = subagent_tool(tmp_path=tmp_path, background=True, supervisor=supervisor)
    tool.mode = "agent"
    entered = asyncio.Event()
    release = asyncio.Event()

    async def run(*, tasks):
        """Signal startup and remain active until cancellation"""
        assert tasks
        entered.set()
        await release.wait()
        return []

    monkeypatch.setattr(
        target=subagent_module,
        name="SubagentOrchestrator",
        value=Mock(return_value=Mock(run=run, run_dir=None, merge_status="")),
    )
    monkeypatch.setattr(
        target=subagent_module,
        name="resolve_subagent_task_model",
        value=Mock(return_value=("provider", "helper")),
    )
    await tool.execute(
        call=ToolCall(
            command="delegate", tool_name="subagent", args={"prompt": "work", "label": "probe", "role": "scout"}
        )
    )
    task = next(iter(tool.background_tasks))

    if started:
        await entered.wait()

    task.cancel()

    with pytest.raises(expected_exception=asyncio.CancelledError):
        await task

    assert not supervisor.has_pending_finished()
    delivered = supervisor.drain()
    assert delivered == []
    assert not supervisor.running()
    assert not tool.background_tasks
    assert supervisor.drain() == []
    supervisor.close()


def test_expand_result_uses_only_injected_cache():
    """Read only the owned cache and reject the unbound static template"""
    cache = ResultCache()
    result_id = cache.store(text="full output")
    call = ToolCall(command="expand", tool_name="expand_tool_result", args={"id": result_id})
    result = ExpandResultTool(cache=cache).execute(call=call)

    assert result.output == "full output"
    assert result.full_content
    assert ExpandResultTool(cache=ResultCache()).execute(call=call).status == "error"

    with pytest.raises(expected_exception=RuntimeError, match="injected cache"):
        EXPAND_TOOL.handler(call=call)


def test_mcp_registration_binds_owned_manager():
    """Bind a dynamic tool to the same manager and registry that supplied it"""
    manager = Mock()
    manager.list_tools.return_value = [
        MCPTool(server_id="probe", name="lookup", full_name="mcp__probe__lookup")
    ]
    expected = ToolResult(name="mcp__probe__lookup", status="ok", output="probe")
    manager.call_tool.return_value = expected
    registry = ToolRegistry()
    register_mcp_tools(manager=manager, registry=registry)
    registered = registry.get(name="mcp__probe__lookup")
    call = ToolCall(command="lookup", tool_name="mcp__probe__lookup", args={"query": "value"})

    assert registered.handler(call=call) is expected
    assert registered.permission_required
    manager.call_tool.assert_called_once_with(full_name="mcp__probe__lookup", args=call.args)
