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


def test_queued_skill_message_waits_for_a_normal_user_turn(tmp_path: Path) -> None:
    """Keep a queued skill message across continuation turns and deliver it on the next ordinary turn"""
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

    async def deliver_requests() -> None:
        """Prepare each request type and observe the queued message"""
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
        contents = [m.content for m in prepared.profile.model.canonical_request.messages]
        assert contents == [expected, "hello"]
        assert context.skills.state.pending_messages == []
        prepared = await lifecycle.prepare(
            request=AgentRunRequest(request=UserRequest(text="follow-up"))
        )
        contents = [m.content for m in prepared.profile.model.canonical_request.messages]
        assert contents == ["follow-up"]
        assert context.skills.state.pending_messages == []

    asyncio.run(main=deliver_requests())
