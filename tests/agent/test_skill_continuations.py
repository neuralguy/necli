import asyncio
from pathlib import Path
from types import SimpleNamespace

from necli.application.agent.context import AgentContext
from necli.application.agent.requests import AgentRunRequest
from necli.application.skills.service import SkillService
from necli.core.models.agent import UserRequest
from necli.core.models.skills import SkillInfo
from necli.resources.prompts.skills import format_skill_activation
from tests.agent.explicit_services import make_run
from tests.agent.test_runner import Conversation


def test_main_lifecycle_preserves_skill_activation_until_normal_user_turn(tmp_path: Path) -> None:
    """Check continuation and background preparation retain a queued activation"""
    context = AgentContext(working_dir=str(tmp_path))
    run = make_run(context=context, conversation=Conversation())
    info = SkillInfo(
        name="probe", description="Probe skill", path=tmp_path / "probe", body="Probe body"
    )
    context.skills = SkillService(
        repository=SimpleNamespace(load=lambda *, name: info),
        formatter=SimpleNamespace(format_skill_activation=format_skill_activation),
        diagnostics=context.diagnostics,
    )
    context.skills.activate(name="probe")
    expected = format_skill_activation(name="probe", body="Probe body")
    lifecycle = run.engine.services(request=AgentRunRequest(request=UserRequest(text="hello")))

    async def prepare_requests() -> None:
        """Check queued skill delivery across continuation and ordinary requests"""
        for request in (
            AgentRunRequest(request=UserRequest(text="continue"), is_continuation=True),
            AgentRunRequest(
                request=UserRequest(text="resume"), is_continuation=True, background_resume=True
            ),
        ):
            prepared = await lifecycle.prepare(request=request)
            message = prepared.profile.model.canonical_request.messages[0].content
            assert "Probe body" not in message
            assert context.skills.state.pending_messages == [expected]

        prepared = await lifecycle.prepare(
            request=AgentRunRequest(request=UserRequest(text="hello"))
        )
        message = prepared.profile.model.canonical_request.messages[0].content
        assert expected in message
        assert context.skills.state.pending_messages == []
        prepared = await lifecycle.prepare(
            request=AgentRunRequest(request=UserRequest(text="follow-up"))
        )
        message = prepared.profile.model.canonical_request.messages[0].content
        assert expected not in message
        assert context.skills.state.pending_messages == []

    asyncio.run(main=prepare_requests())
