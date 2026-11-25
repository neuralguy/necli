from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.frontend.maintenance import FrontendMaintenanceService
from necli.bootstrap import terminal_root


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [None, "compress"])
async def test_terminal_compression_forwards_prompt_and_action(monkeypatch, action):
    """Pass the assembled prompt through the production terminal callback"""
    compress_history = AsyncMock(return_value=("summary", "compression-model"))
    helpers = Mock(return_value=SimpleNamespace(compress_history=compress_history))
    api_session = object()
    monkeypatch.setattr(target=terminal_root, name="create_model_helpers", value=helpers)
    monkeypatch.setattr(
        target=terminal_root,
        name="build_api_session",
        value=Mock(return_value=api_session),
    )
    monkeypatch.setattr(
        target=terminal_root,
        name="bind_interactive_invocation",
        value=lambda **kwargs: kwargs["bootstrap"],
    )
    bootstrap = terminal_root.build_terminal_invocation()
    maintenance = FrontendMaintenanceService(
        session_service=None,
        recap_generator=bootstrap.recap_generator,
        compression_generator=bootstrap.compression_generator,
        compression_prompt="instructions",
    )

    if action is None:
        result = await maintenance.generate_compression(history_text="conversation")
        expected_action = "autoprune"
    else:
        result = await maintenance.generate_compression(history_text="conversation", action=action)
        expected_action = action

    assert result == ("summary", "compression-model")
    compress_history.assert_awaited_once_with(
        compress_prompt="instructions\n\nconversation", action=expected_action
    )
    assert helpers.call_args.kwargs["session"] is api_session
