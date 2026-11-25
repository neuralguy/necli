from pathlib import Path

from necli.application.agent.subagents.specs import build_subagent_task_specs
from necli.application.presets.service import AgentPresetService
from necli.infrastructure.presets.filesystem import FilesystemAgentPresetRepository


def test_profile_snapshot_survives_later_edit(tmp_path: Path) -> None:
    """Keep already scheduled instructions stable across profile edits"""
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))
    profile = service.create(name="research", description="Find", body="Original instructions", base="scout")
    tasks, _ = build_subagent_task_specs(
        args={"label": "find", "role": "research", "prompt": "Find callers"},
        mode="agent", presets={profile.name: profile},
    )
    service.create(name="research", description="Find", body="New instructions", base="scout")
    assert tasks[0].preset_snapshot.body == "Original instructions"
    assert service.load(name="research").body == "New instructions"
