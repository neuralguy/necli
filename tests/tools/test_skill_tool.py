from unittest.mock import Mock

from necli.application.skills.service import SkillService
from necli.core.models.tools import ToolCall
from necli.infrastructure.skills.filesystem import FilesystemSkillRepository
from necli.infrastructure.tools.skill_tool import TOOL, SkillTool


def test_skill_tool_loads_instructions_and_reports_available_skills(tmp_path):
    """Load instructions and report available names through an owned service"""
    repository = FilesystemSkillRepository()
    repository.bundled_dir = tmp_path / "bundled"
    repository.user_dir = tmp_path / "user"
    service = SkillService(repository=repository, formatter=Mock(), diagnostics=Mock())
    service.create(name="probe", description="Probe", body="Probe instructions")
    tool = SkillTool(skill_service=service)
    result = tool.execute(
        call=ToolCall(command="skill probe", tool_name="skill", args={"name": "probe"})
    )

    assert result.status == "ok"
    assert "Probe instructions" in result.output
    assert result.result_kind == "instructions"
    assert result.effects[0].metadata["resource_type"] == "skill"
    assert TOOL.descriptor.policy.context_retention.value == "ephemeral"

    missing = tool.execute(
        call=ToolCall(command="skill absent", tool_name="skill", args={"name": "absent"})
    )

    assert missing.status == "error"
    assert missing.data["available"] == ["probe"]
