"""Immediate cancellation of inline merge workers through their controls."""
from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.agent import ModelSelection
from necli.core.models.subagents import SubagentResult
from tests.agent.subagents.helpers import collaborators, control
from tests.agent.subagents.test_isolated_worktree_dependency_and_merge import repository


class Store:
    """Expose the run directory without progress persistence"""

    def __init__(self, path):
        """Store the scripted run directory"""
        self.run_directory = path


def coordinator(tmp_path, root, provisioner, aux_control_factory, event_sink):
    """Compose an isolated orchestrator with a captured auxiliary control factory"""
    return SubagentOrchestrator(
        model=ModelSelection(provider_id="p", model_id="m"),
        working_dir=str(root), event_sink=event_sink, run_id="cancel",
        controls=[control()], max_concurrency=2,
        provisioner=provisioner, preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: Store(tmp_path / "logs"),
        isolate=True, aux_control_factory=aux_control_factory, **collaborators(),
    )


def test_cancelling_merge_worker_interrupts_its_in_flight_model_request(monkeypatch, tmp_path):
    """Stop an inline merge worker immediately instead of waiting for its response"""
    root, provisioner = repository(tmp_path)
    lease = provisioner.prepare(working_directory=root, run_id="cancel", count=1)[0]
    (lease.path / "base.txt").write_text("change 1\n")
    provisioner.checkpoint(lease=lease, prompt="change 1", failed=False)
    interrupted = []
    aux_controls = []
    event_sink = Mock()

    async def blocked(runner):
        """Suspend the merge model request until cancellation arrives"""
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            interrupted.append("cancelled")
            raise

        return "Integrated all branches.", []

    def aux_control_factory():
        """Create one captured control for the inline merge worker"""
        one = control()
        aux_controls.append(one)
        return one

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", blocked)
    orch = coordinator(tmp_path, root, provisioner, aux_control_factory, event_sink)

    async def scenario():
        """Cancel the merge worker while its model request is in flight"""
        merge = asyncio.create_task(coro=orch._merge_final(
            eligible=[lease],
            results=[SubagentResult(task_index=0, response="change 1", branch=lease.branch, changed_ranges={"base.txt": ("1-1",)})],
            store=Store(tmp_path / "logs"), proof=f"Working directory: {root}",
        ))

        while not aux_controls:
            await asyncio.sleep(delay=0.01)

        aux_controls[0].request_cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(merge, timeout=3)

    asyncio.run(scenario())

    assert interrupted == ["cancelled"]
    assert aux_controls[0].cancel_requested
    emitted = [call.kwargs["event"] for call in event_sink.emit.call_args_list]
    assert any(getattr(event, "text", "") == "Merge was interrupted" for event in emitted)
