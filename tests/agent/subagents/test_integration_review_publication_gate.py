"""Checkpoint 07: a separate integration reviewer gates cross-run handoff."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.integration_review import assess_integration_review
from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.agent import ModelSelection
from necli.core.models.subagents import SubagentTask
from necli.core.models.tools import ToolCall
from necli.core.models.workspace import AgentPreset
from tests.agent.subagents.helpers import collaborators, control
from tests.agent.subagents.test_isolated_worktree_dependency_and_merge import git, repository
from tests.agent.subagents.test_merge import WorkflowStore, perform_merge


def _orchestrator(root, provisioner, tmp_path, *, run_id="review-test"):
    return SubagentOrchestrator(
        model=ModelSelection(provider_id="p", model_id="m"),
        working_dir=str(root), event_sink=Mock(), run_id=run_id,
        controls=[control(), control()], max_concurrency=2,
        provisioner=provisioner, preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: WorkflowStore(tmp_path / "logs" / run_id),
        isolate=True, **collaborators(),
    )


def _tasks():
    return [
        SubagentTask(role="implement", prompt="introduce a new feature", acceptance=["feature works"], phase_index=1),
        SubagentTask(role="verify", prompt="verify feature", depends_on=[1], phase_index=2),
    ]


def _script(monkeypatch, *, integrate="pass"):
    seen = []

    async def scripted(worker):
        cwd = Path(worker.working_dir)
        if worker.role == "implement":
            (cwd / "feature.txt").write_text("working\n")
            if worker.run_id == "second":
                (cwd / "increment.txt").write_text("second round\n")
            seen.append("implement")
            return ("IMPLEMENTATION\nDone.\nCHANGED\nfeature.txt - added\n"
                    "VERIFICATION\nmanual - done", [])
        if worker.role == "merge":
            seen.append("merge")
            perform_merge(worker)
            return "Merged into integration branch", []
        if worker.index == 1:
            assert (cwd / "feature.txt").read_text() == "working\n"
            seen.append("verify")
            return ("CHECKED\nfeature.txt - inspected\nGOAL\n"
                    "[1.1] feature works - ✅\nOUTSTANDING\nnone", [])
        assert worker.index == 3 and worker.role == "verify"
        seen.append("integration verify")
        assert "INTEGRATION REVIEW" in worker.prompt
        assert worker.goal_items == (("1.1", "feature works"),)
        assert (cwd / "feature.txt").read_text() == "working\n"
        assert "subagent/" in worker.lease.branch
        if integrate not in {"no-tools", "error"}:
            # Actually execute a permitted check through the worker tool layer.
            results = await worker._execute_tool_calls(calls=[ToolCall(
                command="", tool_name="shell",
                args={"command": 'python -c "from pathlib import Path; assert Path(\'feature.txt\').read_text() == \'working\\n\'"'},
            )])
            assert results[0].status == "ok", results[0].output
        if integrate == "error":
            raise RuntimeError("simulated API failure")
        if integrate == "write":
            (cwd / "feature.txt").write_text("incorrect reviewer write\n")
        verdict = "❌" if integrate == "reject" else "✅"
        outstanding = "feature works - now: broken; expected: working; evidence: test failure" if integrate == "reject" else "none"
        return (f"CHECKED\nfeature.txt - inspected\nGOAL\n"
                f"[1.1] feature works - {verdict}\nOUTSTANDING\n{outstanding}", [])

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", scripted)
    return seen


def test_integration_review_runs_after_merge_and_before_handoff(monkeypatch, tmp_path):
    root, provisioner = repository(tmp_path)
    original = git(root, "rev-parse", "HEAD")
    events = _script(monkeypatch)
    orch = _orchestrator(root, provisioner, tmp_path)
    results = asyncio.run(orch.run(_tasks()))
    assert [result.status for result in results] == ["ok", "ok"]
    assert events == ["implement", "verify", "merge", "integration verify"]
    assert orch.integration_review == "ok"
    assert orch.merge_status.startswith("merge: ok")
    assert provisioner.resolve_handoff(working_directory=root).base_sha != original
    assert git(root, "rev-parse", "HEAD") == original
    assert not (root / "feature.txt").exists()
    assert (Path(orch.integration_worktree) / "feature.txt").read_text() == "working\n"
    report = (tmp_path / "logs" / "review-test" / "results" / "integration_verify.md").read_text()
    assert "status: ok" in report and "observed checks: 1" in report
    assert "feature works - ✅" in report


@pytest.mark.parametrize("kind, message", [
    ("no-tools", "no successful"),
    ("reject", "not accepted"),
    ("write", "worktree was modified"),
    ("error", "review execution failed"),
])
def test_review_failures_never_publish_but_preserve_branch(monkeypatch, tmp_path, kind, message):
    root, provisioner = repository(tmp_path)
    original = git(root, "rev-parse", "HEAD")
    _script(monkeypatch, integrate=kind)
    orch = _orchestrator(root, provisioner, tmp_path)
    results = asyncio.run(orch.run(_tasks()))
    assert [result.status for result in results] == ["ok", "ok"]
    assert orch.merge_status.startswith("merge: not published")
    assert message in orch.merge_status
    assert provisioner.resolve_handoff(working_directory=root).base_sha == original
    assert orch.integration_branch
    assert (Path(orch.integration_worktree) / "feature.txt").read_text() == "working\n"
    assert git(root, "status", "--porcelain", "--untracked-files=no") == ""
    report = (tmp_path / "logs" / "review-test" / "results" / "integration_verify.md")
    assert report.exists()
    assert "status: ok" not in report.read_text()


def test_integration_review_uses_verify_profile(monkeypatch, tmp_path):
    """Apply the verify role model and instructions to the automatic reviewer"""
    root, provisioner = repository(tmp_path)
    _script(monkeypatch)
    orch = _orchestrator(root, provisioner, tmp_path)
    profile = AgentPreset(
        name="verify", base="verify", description="Review", body="Profile instructions",
        model="shared", provider="chatgpt-2", path=tmp_path / "agents" / "verify",
    )
    orch._preset_service.repository.directory = tmp_path / "agents"
    orch._preset_service.load.side_effect = lambda *, name: {"verify": profile}.get(name)
    run = _ApiSubagentRunner.run
    reviewers = []

    async def capture(worker, *, system_prompt=None):
        """Record the automatic reviewer without replacing its execution path"""
        if worker.role == "verify" and worker.index == 3:
            reviewers.append((worker.provider_id, worker.model_id, worker.preset))

        return await run(worker, system_prompt=system_prompt)

    monkeypatch.setattr(target=_ApiSubagentRunner, name="run", value=capture)
    results = asyncio.run(main=orch.run(tasks=_tasks()))
    assert [result.status for result in results] == ["ok", "ok"]
    assert orch.integration_review == "ok"
    assert reviewers == [("chatgpt-2", "shared", profile)]


def test_review_gate_rejects_claimed_success_without_real_evidence():
    goals = (("1.1", "feature works"),)
    text = "CHECKED\nread feature - passed\nGOAL\n[1.1] feature works - ✅\nOUTSTANDING\nnone"
    assert assess_integration_review(response=text, criteria=goals, observed_checks=0)[0] is False
    assert assess_integration_review(response=text, criteria=goals, observed_checks=1)[0] is True
    assert assess_integration_review(response=text.replace("✅", "PASS"), criteria=goals, observed_checks=1)[0] is True
    assert assess_integration_review(response=text.replace("feature works -", "feature works. -"), criteria=goals, observed_checks=1)[0] is True
    for bad in (
        text.replace("feature works - ✅", "feature works - ❌"),
        text.replace("feature works - ✅", "feature works - FAIL"),
        text.replace("[1.1] feature works", "[1.1] something else"),
        text.replace("[1.1] feature works", "[1.1] feature sometimes works."),
        text.replace("[1.1]", "[2.1]"),
        text.replace("OUTSTANDING\nnone", "OUTSTANDING\nunresolved"),
        text.replace("read feature - passed", "none"),
        text.replace("[1.1] feature works - ✅", "[1.1] feature works - ✅\n[1.1] feature works - ✅"),
    ):
        assert assess_integration_review(response=bad, criteria=goals, observed_checks=1)[0] is False


def test_failed_review_does_not_overwrite_previous_published_handoff(monkeypatch, tmp_path):
    root, provisioner = repository(tmp_path)
    _script(monkeypatch)
    first = _orchestrator(root, provisioner, tmp_path, run_id="first")
    asyncio.run(first.run(_tasks()))
    valid = provisioner.resolve_handoff(working_directory=root).base_sha
    _script(monkeypatch, integrate="reject")
    second = _orchestrator(root, provisioner, tmp_path, run_id="second")
    asyncio.run(second.run(_tasks()))
    assert second.merge_status.startswith("merge: not published")
    assert provisioner.resolve_handoff(working_directory=root).base_sha == valid
    assert (Path(second.integration_worktree) / "feature.txt").exists()
