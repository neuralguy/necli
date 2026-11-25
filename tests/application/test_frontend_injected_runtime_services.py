from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, create_autospec

import pytest

from necli.application.conversation import ApiSession
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.providers.service import ProviderService
from necli.application.sessions.service import SessionService
from necli.core.models.agent import ModelSelection
from necli.core.models.providers import ProviderCapabilities
from necli.core.ports.providers import ProviderAdminPort


@pytest.mark.parametrize(
    "name,kwargs,returns_value",
    [
        ("create", {"working_dir": "/work"}, True),
        ("create", {}, True),
        ("load", {"session_id": "saved"}, True),
        ("save", {"session": object()}, False),
        ("rename", {"session": object(), "user_text": "question"}, False),
        ("location", {"session": object(), "create": True}, True),
        ("list_sessions", {"limit": 7, "fast": True}, True),
        ("get_statistics", {"days": 3}, True),
    ],
)
def test_session_delegation(*, name, kwargs, returns_value):
    """Verify frontend persistence forwards arguments and preserves result identity"""
    persistence = create_autospec(spec=SessionService, instance=True)
    frontend = FrontendSessionService(session_service=persistence)
    result = getattr(frontend, name)(**kwargs)
    expected = dict(kwargs)

    if name == "create" and not kwargs:
        expected = {"working_dir": ""}

    getattr(persistence, name).assert_called_once_with(**expected)

    if returns_value:
        assert result is getattr(persistence, name).return_value
    else:
        assert result is None


def test_session_error_propagation():
    """Verify missing sessions and persistence failures retain their underlying behavior"""
    persistence = create_autospec(spec=SessionService, instance=True)
    persistence.load.return_value = None
    persistence.save.side_effect = OSError("persistence failed")
    frontend = FrontendSessionService(session_service=persistence)
    assert frontend.load(session_id="missing") is None

    with pytest.raises(expected_exception=OSError, match="persistence failed"):
        frontend.save(session=object())


@pytest.mark.asyncio
@pytest.mark.parametrize("persisted", [True, False])
async def test_refresh_preserves_explicit_state(*, persisted):
    """Verify refresh preserves native state even when persisted history differs"""
    selection = ModelSelection(
        provider_id="sample", model_id="selected", display_name="Selected model"
    )
    old_state = ApiSession(
        provider_id=selection.provider_id, model_id=selection.model_id, gateway=Mock()
    )
    old_state.add_user(content="native history")
    old_state.request_count = 8
    old_state.image_fallback = True
    old_state.image_description_cache["image"] = "description"
    new_state = ApiSession(
        provider_id=selection.provider_id, model_id=selection.model_id, gateway=Mock()
    )
    old = SimpleNamespace(
        session=old_state,
        close=AsyncMock(),
        activate=Mock(side_effect=AssertionError("ambient activation")),
    )
    new = SimpleNamespace(session=new_state)
    gateway = Mock()
    gateway.open.return_value = new
    context = SimpleNamespace(
        api_session=old_state,
        conversation=old,
        mode="planning",
        session_id="saved",
        plan_dir="/plan",
    )
    run = SimpleNamespace(
        conversation=old,
        model=selection,
        context=context,
        session=None,
        runtime=SimpleNamespace(model_gateway=gateway),
    )

    if persisted:
        run.session = SimpleNamespace(messages=["different persisted history"])

    def replace_conversation(*, conversation):
        """Synchronize explicit run and context conversation state"""
        run.conversation = conversation
        run.model = ModelSelection(provider_id="sample", model_id="selected")
        run.context.api_session = conversation.session
        run.context.conversation = conversation

    run.replace_conversation = replace_conversation
    invalidation = Mock()
    lifecycle = Mock()
    lifecycle.attach_mock(mock=invalidation, attribute="invalidate")
    lifecycle.attach_mock(mock=old.close, attribute="close")
    lifecycle.attach_mock(mock=gateway.open, attribute="open")
    changed = Mock()
    runtime = FrontendRuntimeService(
        agent_run=run, invalidate_model_callback=invalidation, on_model_changed=changed
    )
    assert await runtime.refresh_active_model() is new
    assert [entry[0] for entry in lifecycle.mock_calls] == ["invalidate", "close", "open"]
    gateway.open.assert_called_once_with(selection=selection)
    assert run.model is selection
    assert run.context is context
    assert context.api_session is new_state
    assert context.conversation is new
    assert (context.mode, context.session_id, context.plan_dir) == ("planning", "saved", "/plan")
    assert new_state.messages == old_state.messages
    assert new_state.messages is not old_state.messages
    assert new_state.request_count == 8
    assert new_state.image_fallback is True
    assert new_state.image_description_cache == {"image": "description"}
    assert new_state.image_description_cache is not old_state.image_description_cache
    old.activate.assert_not_called()
    changed.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["invalidate", "close", "open"])
async def test_refresh_propagates_failure(*, stage):
    """Verify refresh exposes the original failing lifecycle operation"""
    old = SimpleNamespace(session=Mock(), close=AsyncMock())
    gateway = Mock()
    invalidation = Mock()
    operations = {"invalidate": invalidation, "close": old.close, "open": gateway.open}
    operations[stage].side_effect = RuntimeError("refresh failed")
    run = SimpleNamespace(
        conversation=old,
        model=ModelSelection(provider_id="sample", model_id="selected"),
        runtime=SimpleNamespace(model_gateway=gateway),
        replace_conversation=Mock(),
    )
    runtime = FrontendRuntimeService(agent_run=run, invalidate_model_callback=invalidation)

    with pytest.raises(expected_exception=RuntimeError, match="refresh failed"):
        await runtime.refresh_active_model()

    assert run.conversation is old
    run.replace_conversation.assert_not_called()


def test_provider_capabilities():
    """Verify configured capabilities use only the existing administration port"""
    admin = create_autospec(spec=ProviderAdminPort, instance=True)
    capabilities = ProviderCapabilities(configurable=False, usage_reporting=True)
    admin.get_provider.return_value = SimpleNamespace(
        descriptor=SimpleNamespace(capabilities=capabilities)
    )
    service = ProviderService(admin=admin)
    assert service.capabilities(provider_id="sample") is capabilities
    admin.get_provider.assert_called_once_with(provider_id="sample")
    admin.get_provider.return_value = None
    assert service.capabilities(provider_id="missing") is None
