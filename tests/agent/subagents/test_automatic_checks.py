import asyncio
from unittest.mock import Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.specs import build_subagent_task_specs
from necli.core.models.agent import ModelSelection
from necli.core.models.subagents import SubagentTask
from necli.core.models.workspace import AgentPreset
from tests.agent.subagents.test_subagent_orchestration import Provisioner, Store, instance


@pytest.mark.parametrize("mode", ["agent", "swarm"])
@pytest.mark.parametrize("role", ["verify", "reviewer"])
def test_public_verifier_allowed(mode, role):
    """Resolve explicitly scheduled system and user verification roles"""
    task = {"label": "review", "prompt": "review", "role": role, "acceptance": ["works"]}
    args = task

    if mode == "swarm":
        args = {"phases": [{"tasks": [task]}]}

    profile = AgentPreset(name="reviewer", description="Review", base="verify")
    tasks, _ = build_subagent_task_specs(args=args, mode=mode, presets={"reviewer": profile})
    assert tasks[0].role == "verify"
    assert tasks[0].acceptance == ["works"]

    if role == "reviewer":
        assert tasks[0].preset_snapshot is profile


@pytest.mark.parametrize("mode", ["agent", "swarm"])
def test_public_merge_remains_reserved(mode):
    """Keep integration workers private to the orchestrator"""
    task = {"label": "merge", "prompt": "merge", "role": "merge"}
    args = task

    if mode == "swarm":
        args = {"phases": [{"tasks": [task]}]}

    with pytest.raises(expected_exception=ValueError, match="reserved for automatic"):
        build_subagent_task_specs(args=args, mode=mode)


@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize("verdict", ["PASS", "FAIL"])
def test_implementation_only_runs_explicit_review(monkeypatch, tmp_path, review, verdict):
    """Run only requested workers and return findings without automatic repairs"""
    calls = []

    async def scripted(self):
        """Record worker execution and inspect inherited acceptance criteria"""
        calls.append(self.role)
        assert self.goal_items == (("1.1", "works"),)

        if self.role == "implement":
            return "IMPLEMENTATION\nDone\nCHANGED\nnone\nVERIFICATION\nchecked", []

        assert (self.provider_id, self.model_id) == ("chatgpt-2", "shared")
        assert "IMPLEMENTATION\nDone" in self.dep_context
        outstanding = "none"

        if verdict == "FAIL":
            outstanding = "repair needed"

        return f"CHECKED\nbehavior checked\nGOAL\n[1.1] works - {verdict}\nOUTSTANDING\n{outstanding}", []

    monkeypatch.setattr(target=_ApiSubagentRunner, name="_call_model", value=scripted)
    task_specs = [{"tasks": [{"label": "fix", "prompt": "make it work", "role": "implement", "acceptance": ["works"]}]}]

    if review:
        task_specs.append({"tasks": [{"label": "review", "prompt": "check the result", "role": "verify", "depends_on": [1]}]})

    profile = AgentPreset(name="verify", description="Review", base="verify", system=True, provider="chatgpt-2", model="shared")
    tasks, _ = build_subagent_task_specs(args={"phases": task_specs}, presets={"verify": profile})
    store = Store(directory=tmp_path)
    orchestration = instance(tmp_path=tmp_path, store=store, provisioner=Provisioner(), count=len(tasks))
    orchestration._providers.get_provider.return_value = None
    results = asyncio.run(main=orchestration.run(tasks=tasks))
    assert all(result.error is None for result in results)
    expected = ["implement"]

    if review:
        expected.append("verify")
        assert verdict in results[1].response

    assert calls == expected
    assert len(store.results) == len(tasks)
    events = [call.kwargs["event"] for call in orchestration._event_sink.emit.call_args_list]
    terminal = [event for event in events if getattr(event, "kind", "") in {"done", "error"} and event.index == 0]
    assert len(terminal) == 1
    assert not any(getattr(event, "kind", "") == "waiting" for event in events)


def test_scout_legacy_helper_runtime(monkeypatch, tmp_path):
    """Route legacy scout profiles through the configured helper provider"""
    observed = []

    async def scripted(self):
        """Capture the actual provider assigned to the scout worker"""
        observed.append((self.provider_id, self.model_id))
        return "FINDINGS\nDone\nCODE\nIMPORTS\nnone", []

    monkeypatch.setattr(target=_ApiSubagentRunner, name="_call_model", value=scripted)
    orchestration = instance(tmp_path=tmp_path, store=Store(directory=tmp_path), provisioner=Provisioner())
    orchestration._routes = Mock()
    orchestration._routes.effective_route.return_value = ModelSelection(provider_id="chatgpt", model_id="gpt-6-luna")
    profile = AgentPreset(name="scout", description="", base="scout", model="gpt-6-luna")
    result = asyncio.run(main=orchestration.run(tasks=[SubagentTask(prompt="inspect", role="scout", preset="scout", preset_snapshot=profile)]))
    assert result[0].error is None
    assert observed == [("chatgpt", "gpt-6-luna")]


def test_merge_runner_uses_saved_provider(tmp_path):
    """Apply the merge profile provider independently from the main model"""
    store = Store(directory=tmp_path)
    orchestration = instance(tmp_path=tmp_path, store=store, provisioner=Provisioner())
    profile = AgentPreset(name="merge", description="Merge", base="merge", model="shared", provider="chatgpt-2", path=tmp_path / "agents" / "merge")
    orchestration._preset_service.repository.directory = tmp_path / "agents"
    orchestration._preset_service.load.return_value = profile
    orchestration._providers.get_provider.return_value = None
    worker = orchestration._make_merge_runner(store=store, proof="proof")
    assert (worker.provider_id, worker.model_id) == ("chatgpt-2", "shared")
