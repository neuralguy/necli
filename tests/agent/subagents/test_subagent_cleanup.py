"""Cancellation must never discard changes merely because results were not assembled."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.agent import ModelSelection
from necli.core.models.subagents import SubagentTask
from tests.agent.subagents.helpers import collaborators, control
from tests.agent.subagents.test_isolated_worktree_dependency_and_merge import git, repository


class WorkflowStore:
    def __init__(self, path):
        self.run_directory = path

    def initialize(self, *, total):
        self.run_directory.mkdir(parents=True, exist_ok=True)


def orchestrator(tmp_path, root, workspace):
    return SubagentOrchestrator(
        model=ModelSelection(provider_id="p", model_id="m"),
        working_dir=str(root), event_sink=Mock(), run_id="cancel-checkpoint14",
        controls=[control()], max_concurrency=1,
        provisioner=workspace, preset_service=Mock(), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: WorkflowStore(tmp_path / "reports"),
        isolate=True, **collaborators(),
    )


@pytest.mark.parametrize("staged", [False, True])
def test_cancelled_workflow_retains_partial_implementation_files(monkeypatch, tmp_path, staged):
    root, workspace = repository(tmp_path)
    orch = orchestrator(tmp_path, root, workspace)
    captured = []

    async def interrupted(**kwargs):
        lease = kwargs["leases"][0]
        captured.append(lease)
        (lease.path / "new_untracked.txt").write_text("do not discard me\n")
        (lease.path / "base.txt").write_text("partially changed\n")
        if staged:
            git(lease.path, "add", "base.txt")
        raise asyncio.CancelledError()

    monkeypatch.setattr("necli.application.agent.subagents.orchestrator.run_api_subagents", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch.run([SubagentTask(role="implement", prompt="edit")] ))
    lease = captured[0]
    assert lease.path.exists()
    assert (lease.path / "new_untracked.txt").read_text() == "do not discard me\n"
    assert (lease.path / "base.txt").read_text() == "partially changed\n"
    assert (root / "base.txt").read_text() == "base\n"
    assert git(root, "rev-parse", "HEAD") == git(lease.path, "rev-parse", "HEAD")


def test_cancelled_workflow_releases_clean_worktrees(monkeypatch, tmp_path):
    root, workspace = repository(tmp_path)
    orch = orchestrator(tmp_path, root, workspace)
    captured = []

    async def interrupted(**kwargs):
        captured.extend(kwargs["leases"])
        raise asyncio.CancelledError()

    monkeypatch.setattr("necli.application.agent.subagents.orchestrator.run_api_subagents", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch.run([SubagentTask(role="implement", prompt="edit")]))
    assert not captured[0].path.exists()


def test_cancelled_workflow_retains_unfinished_integration(monkeypatch, tmp_path):
    root, workspace = repository(tmp_path)
    orch = orchestrator(tmp_path, root, workspace)
    integrations = []

    async def interrupted(**kwargs):
        lease = orch._new_integration()
        integrations.append(lease)
        (lease.path / "conflict.txt").write_text("unsaved resolution\n")
        raise asyncio.CancelledError()

    monkeypatch.setattr("necli.application.agent.subagents.orchestrator.run_api_subagents", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch.run([SubagentTask(role="implement", prompt="edit")]))
    assert (integrations[0].path / "conflict.txt").read_text() == "unsaved resolution\n"
    assert (root / "base.txt").read_text() == "base\n"


def test_failed_cleanliness_inspection_preserves_workspace(monkeypatch, tmp_path):
    root, workspace = repository(tmp_path)
    orch = orchestrator(tmp_path, root, workspace)
    captured = []

    async def interrupted(**kwargs):
        captured.extend(kwargs["leases"])
        raise asyncio.CancelledError()

    monkeypatch.setattr("necli.application.agent.subagents.orchestrator.run_api_subagents", interrupted)
    monkeypatch.setattr(workspace, "has_uncommitted_changes", lambda **kwargs: (_ for _ in ()).throw(OSError("git unavailable")))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch.run([SubagentTask(role="implement", prompt="edit")]))
    assert captured[0].path.exists()


def test_cancelled_workflow_writes_recovery_manifest(monkeypatch, tmp_path):
    import json

    root, workspace = repository(tmp_path)
    orch = orchestrator(tmp_path, root, workspace)
    captured = []

    async def interrupted(**kwargs):
        lease = kwargs["leases"][0]
        captured.append(lease)
        (lease.path / "unfinished.txt").write_text("restore me\n")
        raise asyncio.CancelledError()

    monkeypatch.setattr("necli.application.agent.subagents.orchestrator.run_api_subagents", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch.run([SubagentTask(role="implement", prompt="edit")]))
    path = tmp_path / "reports" / "recovery.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["run_id"] == "cancel-checkpoint14"
    assert report["project"] == str(root)
    assert report["retained_worktrees"] == [{
        "kind": "task", "path": str(captured[0].path),
        "branch": captured[0].branch, "reason": "uncommitted changes",
    }]
    assert "git -C" in (tmp_path / "reports" / "RECOVERY.md").read_text()
    assert (captured[0].path / "unfinished.txt").read_text() == "restore me\n"


def test_clean_cancellation_does_not_claim_recovery_needed(monkeypatch, tmp_path):
    root, workspace = repository(tmp_path)
    orch = orchestrator(tmp_path, root, workspace)

    async def interrupted(**kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr("necli.application.agent.subagents.orchestrator.run_api_subagents", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch.run([SubagentTask(role="implement", prompt="edit")]))
    assert not (tmp_path / "reports" / "recovery.json").exists()


def test_recovery_report_contains_dirty_final_integration(monkeypatch, tmp_path):
    import json

    root, workspace = repository(tmp_path)
    orch = orchestrator(tmp_path, root, workspace)

    async def interrupted(**kwargs):
        lease = orch._new_integration()
        orch.integration_branch = lease.branch
        (lease.path / "unfinished.txt").write_text("conflict resolution\n")
        raise asyncio.CancelledError()

    monkeypatch.setattr("necli.application.agent.subagents.orchestrator.run_api_subagents", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch.run([SubagentTask(role="implement", prompt="edit")]))
    report = json.loads((tmp_path / "reports" / "recovery.json").read_text())
    assert report["retained_worktrees"][0]["kind"] == "final-integration"
    assert Path(report["retained_worktrees"][0]["path"]).exists()


def test_recovery_report_records_failed_git_inspection(monkeypatch, tmp_path):
    import json

    root, workspace = repository(tmp_path)
    orch = orchestrator(tmp_path, root, workspace)
    monkeypatch.setattr(workspace, "has_uncommitted_changes", lambda **kwargs: (_ for _ in ()).throw(OSError("no git")))

    async def interrupted(**kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr("necli.application.agent.subagents.orchestrator.run_api_subagents", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch.run([SubagentTask(role="implement", prompt="edit")]))
    report = json.loads((tmp_path / "reports" / "recovery.json").read_text())
    assert report["retained_worktrees"][0]["reason"].startswith("inspection failed:")
