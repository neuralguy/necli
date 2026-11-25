from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.agent.context import AgentContext
from necli.application.conversation import ApiSession
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.permissions.policy import ConfiguredPermissionPolicy
from necli.application.planning.service import PlanCommand
from necli.bootstrap.planning import create_plan_service
from necli.bootstrap.session import create_session_service
from necli.core.models.agent_events import PlanUpdated
from necli.core.models.permission import PermissionDecision
from necli.infrastructure.configuration.permissions import (
    get_decision,
    get_scope,
    reset_all,
    set_decision,
)
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter


class Gateway:
    """Provide the required gateway contract for neutral API sessions"""

    def open(self, *, selection):
        """Reject unused provider conversations"""
        raise AssertionError("provider conversation is not expected")


def make_run(*, session=None, api_session):
    """Create a run-shaped owner with explicitly owned model history"""
    conversation = SimpleNamespace(session=api_session)
    conversation.reset = lambda: api_session.messages.clear()
    run = SimpleNamespace(
        session=session, conversation=conversation,
        context=SimpleNamespace(plan=None, plan_service=None),
    )
    run.replace_session = lambda *, session: setattr(run, "session", session)
    return run


@pytest.fixture
def session_service(tmp_path):
    """Compose real persistence under the test's temporary directory"""
    return create_session_service(
        root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter()
    )


@pytest.mark.asyncio
async def test_new_chat_replaces_run_and_api_session(session_service):
    """Verify new chat switches run ownership and resets owned model history"""
    old = session_service.create(working_dir="/old")
    old.add_user_message(content="old question")
    api_session = ApiSession(provider_id="test", model_id="model", gateway=Gateway())
    api_session.add_user(content="stale model input")
    run = make_run(session=old, api_session=api_session)
    created = await FrontendSessionService(session_service=session_service).new_chat(
        agent_run=run, working_dir="/new"
    )
    assert run.session is created
    assert run.conversation.session is api_session
    assert created.working_dir == "/new"
    assert api_session.messages == []
    assert session_service.load(session_id=created.id) is None


@pytest.mark.asyncio
async def test_switch_session_restores_history_and_rejects_missing_id(session_service):
    """Verify saved dialogue restoration and missing session failure"""
    saved = session_service.create(working_dir="/work")
    saved.add_user_message(content="question")
    saved.add_assistant_message(content="answer", model="model")
    session_service.save(session=saved)
    api_session = ApiSession(provider_id="test", model_id="model", gateway=Gateway())
    run = make_run(api_session=api_session)
    service = FrontendSessionService(session_service=session_service)
    loaded = await service.switch_session(agent_run=run, session_id=saved.id)
    assert run.session is loaded
    assert [message.content for message in api_session.messages] == ["question", "answer"]

    with pytest.raises(ValueError, match="Session not found"):
        await service.switch_session(agent_run=run, session_id="missing-session")

    assert run.session is loaded
    assert [message.content for message in api_session.messages] == ["question", "answer"]


@pytest.mark.asyncio
async def test_branch_copies_distinct_history(session_service):
    """Verify branch history is copied and source messages remain independent"""
    source = session_service.create(working_dir="/work")
    source.add_user_message(content="question")
    source.add_assistant_message(content="answer", model="model")
    api_session = ApiSession(provider_id="test", model_id="model", gateway=Gateway())
    run = make_run(api_session=api_session)
    branch = await FrontendSessionService(session_service=session_service).branch(
        agent_run=run, session=source
    )
    assert branch.id != source.id
    assert [message.to_dict() for message in branch.messages] == [
        message.to_dict() for message in source.messages
    ]
    assert branch.messages is not source.messages
    assert all(
        branch_message is not source_message
        for branch_message, source_message in zip(branch.messages, source.messages, strict=True)
    )
    branch.messages[0].content = "branch edit"
    assert source.messages[0].content == "question"


@pytest.mark.asyncio
async def test_compress_persists_full_boundary_without_archiving_loss(session_service):
    """Verify compression persists and replays a full boundary without losing history"""
    session = session_service.create(working_dir="/work")
    session.add_user_message(content="question")
    session.add_assistant_message(content="answer", model="model")
    original_ids = [message.id for message in session.messages]
    api_session = ApiSession(provider_id="test", model_id="model", gateway=Gateway())
    run = make_run(session=session, api_session=api_session)
    await FrontendSessionService(session_service=session_service).compress(
        agent_run=run, session=session, compressed_text="summary", model="model"
    )
    restored = session_service.load(session_id=session.id)
    assert len(session.compressions) == 1
    assert session.compressions[0].compression_type == "full"
    assert [message.id for message in session.messages] == original_ids
    assert restored.compressions[0].summary == "summary"
    assert [message.id for message in restored.messages] == original_ids
    assert [message.content for message in api_session.messages] == ["summary"]


@pytest.mark.asyncio
async def test_compress_invalidator_observes_owned_session_and_preserves_other_run(session_service):
    """Verify invalidation observes the owner and leaves another run independent"""
    session = session_service.create()
    session.add_user_message(content="question")
    session.add_assistant_message(content="answer", model="model")
    api_session = ApiSession(provider_id="test", model_id="model", gateway=Gateway())
    other_session = ApiSession(provider_id="other", model_id="other-model", gateway=Gateway())
    other_session.add_user(content="independent question")
    run = make_run(session=session, api_session=api_session)
    other_run = make_run(api_session=other_session)
    observed = []
    service = FrontendSessionService(
        session_service=session_service,
        invalidate_model_callback=lambda: observed.append(run.conversation.session),
    )
    await service.compress(agent_run=run, session=session, compressed_text="summary")
    assert observed == [api_session]
    assert run.conversation.session is api_session
    assert [message.content for message in api_session.messages] == ["summary"]
    assert other_run.conversation.session is other_session
    assert [message.content for message in other_session.messages] == ["independent question"]


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("reload_plan", [False, True])
async def test_compression_preserves_full_plan_and_continues_updates(session_service, partial, reload_plan):
    """Preserve plan persistence, model context and presentation across compression"""
    session = session_service.create(working_dir="/work")
    session.add_user_message(content="question")
    session.add_assistant_message(content="first stage done", model="model")
    directory = session_service.location(session=session, create=True)
    service = create_plan_service(directory=directory)
    service.apply(command=PlanCommand(action="create", data={
        "goal": "Complete the task",
        "steps": [
            {"title": "Investigate", "status": "done"},
            {"title": "Implement", "status": "in_progress"},
            {"title": "Verify", "status": "pending"},
            {"title": "Publish", "status": "pending"},
        ],
    }))
    before = (directory / ".plan.md").read_text(encoding="utf-8")

    if reload_plan:
        service = create_plan_service(directory=directory)

    api_session = ApiSession(provider_id="test", model_id="model", gateway=Gateway())
    run = make_run(session=session, api_session=api_session)
    sink = Mock()
    run.context = AgentContext(plan_service=service, event_handler=sink)
    options = {}

    if partial:
        session.add_user_message(content="continue")
        options["tail_index"] = 2

    await FrontendSessionService(session_service=session_service).compress(
        agent_run=run, session=session, compressed_text="summary", **options,
    )
    expected = (
        "summary\n\n[Active plan]\nGoal: Complete the task\n"
        "1. [done] Investigate\n2. [in_progress] Implement\n"
        "3. [pending] Verify\n4. [pending] Publish"
    )
    assert session.latest_compression.summary == expected
    assert session_service.load(session_id=session.id).latest_compression.summary == expected
    assert api_session.messages[0].content == expected
    assert (directory / ".plan.md").read_text(encoding="utf-8") == before
    sink.emit.assert_called_once_with(event=PlanUpdated(plan=service.plan))

    if partial:
        assert api_session.messages[1].content == "continue"

    result = service.apply(command=PlanCommand(action="update", data={"index": 2, "status": "done"}))
    assert result.changed
    assert create_plan_service(directory=directory).load().current_step_index == 2


@pytest.mark.asyncio
async def test_permission_session_scope_precedes_wildcard():
    """Verify explicit session allow overrides a process wildcard deny"""
    reset_all()
    try:
        set_decision(tool="*", decision="deny", scope="process")
        set_decision(tool="specific", decision="allow", scope="session")
        confirmation = SimpleNamespace(decide=lambda *, request: PermissionDecision(allowed=True))
        policy = ConfiguredPermissionPolicy(
            decision_lookup=get_decision, confirmation_policy=confirmation
        )
        assert get_scope(tool="specific") == "session"
        assert await policy.decide(
            request=SimpleNamespace(operation="specific")
        ) == PermissionDecision(allowed=True)
        assert (await policy.decide(request=SimpleNamespace(operation="other"))).allowed is False
    finally:
        reset_all()
