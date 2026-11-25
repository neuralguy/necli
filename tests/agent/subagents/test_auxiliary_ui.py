"""Checkpoint 08: automated merge and integration review are observable and billed."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.bootstrap.session import create_session_service
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.core.models.agent_events import (
    SubagentProgressEvent, SubagentRunFinished, SubagentRunStarted,
    SubagentWorkerRegistered,
)
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.subagent_read_model import (
    MAX_RESPONSE_CHARS, MAX_RESPONSE_HISTORY, MAX_TOOL_EVENTS,
    MAX_TOOL_OUTPUT_CHARS, SubagentBuffer,
)
from necli.interfaces.telegram.projection import TelegramProjection
from tests.agent.subagents.helpers import control
from tests.agent.subagents.test_integration_review_publication_gate import (
    _orchestrator, _script, _tasks,
)
from tests.agent.subagents.test_isolated_worktree_dependency_and_merge import repository


def test_automatic_workers_are_visible_and_accounted_once(monkeypatch, tmp_path, bound_ui_settings):
    """Exercise a real isolate pipeline and replay its events into both interfaces."""
    root, provisioner = repository(tmp_path)
    _script(monkeypatch)
    original = _ApiSubagentRunner._call_model

    async def metered(worker):
        result = await original(worker)
        if worker.role == "merge" or (worker.role == "verify" and worker.index >= 2):
            worker._track_usage({"input_tokens": 21, "output_tokens": 8, "cache_read_tokens": 4})
        return result

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", metered)
    events = []
    orchestrator = _orchestrator(root, provisioner, tmp_path)
    orchestrator._aux_control_factory = control
    orchestrator._event_sink = SimpleNamespace(emit=lambda *, event: events.append(event))
    tasks = _tasks()
    results = asyncio.run(orchestrator.run(tasks))
    assert orchestrator.merge_status.startswith("merge: ok")

    registered = [e for e in events if isinstance(e, SubagentWorkerRegistered)]
    assert [(e.index, e.role, e.phase) for e in registered] == [
        (2, "merge", "Final merge"), (3, "verify", "Integration verify"),
    ]
    assert all(e.control not in orchestrator._controls for e in registered)
    assert registered[0].control is not registered[1].control
    for worker in registered:
        assert any(isinstance(e, SubagentProgressEvent) and e.index == worker.index and e.kind == "started" for e in events)
        assert any(isinstance(e, SubagentProgressEvent) and e.index == worker.index and e.kind == "done" for e in events)
        assert len([e for e in events if isinstance(e, SubagentProgressEvent) and e.index == worker.index and e.kind == "usage"]) == 1

    monkeypatch.setattr("necli.interfaces.cli.ui.agent.subagent_view.get_shell", lambda: None)
    cli = CliAgentProjection()
    session_usages = []
    service = create_session_service(root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=SimpleNamespace(count=lambda *, text, model="": len(text)))
    cli.session = service.create()
    cli.session.add_user_message(content="work")
    cli.session.add_subagent_usage = lambda **data: session_usages.append(data)
    cli.save_session = service.save
    telegram = TelegramProjection()
    start = SubagentRunStarted(
        run_id=orchestrator._run_id, tasks=tuple(tasks), model_labels=("m", "m"),
        controls=tuple(orchestrator._controls), phased=True,
    )
    for projection in (cli, telegram):
        projection.emit(start)
        for event in events:
            projection.emit(event)
        if projection is cli:
            buffers = cli.subagents[orchestrator._run_id][1]

        projection.emit(SubagentRunFinished(run_id=orchestrator._run_id, results=tuple(results)))

    assert cli.subagents == {}
    assert [buffer.role for buffer in buffers] == ["implement", "verify", "merge", "verify"]
    assert [buffer.status for buffer in buffers] == ["done"] * 4
    assert [buffer.total_tokens for buffer in buffers[-2:]] == [29, 29]
    assert len(session_usages) == 2
    assert [record["model"] for record in session_usages] == ["m", "m"]
    telegram_buffers = telegram.subagent_runs[orchestrator._run_id].buffers
    assert [buffer.status for buffer in telegram_buffers] == ["done"] * 4
    assert [buffer.total_tokens for buffer in telegram_buffers[-2:]] == [29, 29]


def test_buffer_retains_bounded_recent_history():
    """Bound retained details without losing the lifetime call count"""
    buffer = SubagentBuffer(index=0, prompt="test")
    for step in range(MAX_TOOL_EVENTS + 10):
        buffer.on_iteration(step)
        buffer.on_chunk("r" * (MAX_RESPONSE_CHARS + 10))
        buffer.on_tool_start(tool_name="shell", command=f"command-{step}")
        buffer.on_tool_done(output="x" * (MAX_TOOL_OUTPUT_CHARS + 600))
    buffer.on_iteration(MAX_TOOL_EVENTS + 10)
    assert len(buffer.tool_events) == MAX_TOOL_EVENTS
    assert buffer.tool_calls == MAX_TOOL_EVENTS + 10
    assert len(buffer.response_history) <= MAX_RESPONSE_HISTORY
    assert all(len(value) <= MAX_RESPONSE_CHARS + 30 for value in buffer.response_history.values())
    assert max(len(event.full_output) for event in buffer.tool_events) == MAX_TOOL_OUTPUT_CHARS
    archived = buffer.to_dict()
    assert len(archived["tool_events"]) == MAX_TOOL_EVENTS
    restored = SubagentBuffer.from_dict(data=archived)
    assert len(restored.tool_events) == MAX_TOOL_EVENTS
    assert restored.tool_calls == MAX_TOOL_EVENTS + 10

    restored.on_tool_start(tool_name="read", command="next")
    assert restored.tool_calls == MAX_TOOL_EVENTS + 11
    assert len(restored.response_history) <= MAX_RESPONSE_HISTORY


def test_usage_sequence_is_unique_across_model_loop_restarts(tmp_path):
    """Nudge loops restart kernel iteration numbers, not usage accounting IDs."""
    root, provisioner = repository(tmp_path)
    orchestrator = _orchestrator(root, provisioner, tmp_path)
    events = []
    orchestrator._event_sink = SimpleNamespace(emit=lambda *, event: events.append(event))
    from tests.agent.subagents.test_merge import WorkflowStore
    worker = orchestrator._make_merge_runner(
        store=WorkflowStore(tmp_path / "scratch"), proof="test",
    )
    worker.iterations = 1
    worker._track_usage({"input_tokens": 12, "output_tokens": 3})
    worker.iterations = 1  # New _run_kernel after an invalid integration attempt.
    worker._track_usage({"input_tokens": 15, "output_tokens": 2})
    assert [e.iteration for e in events if isinstance(e, SubagentProgressEvent) and e.kind == "usage"] == [0, 1]
