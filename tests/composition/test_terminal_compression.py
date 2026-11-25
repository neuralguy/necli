from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.frontend.maintenance import FrontendMaintenanceService
from necli.bootstrap import headless_root, terminal_root
from necli.core.models.agent import ModelSelection
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ImageInput, ModelRequest
from necli.core.models.streaming import Completed, Failed


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [None, "compress"])
async def test_terminal_compression_forwards_prompt_and_action(monkeypatch, action):
    """Pass the assembled prompt through the production terminal callback"""
    compress_history = AsyncMock(return_value=("summary", "compression-model"))
    helpers = Mock(return_value=SimpleNamespace(compress_history=compress_history))
    api_session = object()
    monkeypatch.setattr(target=headless_root, name="create_model_helpers", value=helpers)
    monkeypatch.setattr(
        target=headless_root,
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


class ScriptedPhotoGateway:
    """Record transport requests and simulate an image-incompatible main model"""

    def __init__(self, *, fail_main):
        """Initialize scripted failure and request observations"""
        self.fail_main = fail_main
        self.requests = []

    def open(self, *, selection):
        """Return a transport conversation for the selected model"""
        return ScriptedPhotoConversation(gateway=self, selection=selection)


class ScriptedPhotoConversation:
    """Implement the helper and main transport conversation boundary"""

    capabilities = None

    def __init__(self, *, gateway, selection):
        """Store the transport and selected model"""
        self.gateway = gateway
        self.selection = selection

    async def events(self, *, request):
        """Record main requests and optionally reject the first image request"""
        self.gateway.requests.append((self.selection, deepcopy(request.native_messages)))

        if self.gateway.fail_main:
            self.gateway.fail_main = False
            raise ValueError("vision unsupported")

        yield Completed(message=None, metadata={"text": "answer", "raw_text": "answer"})

    async def invoke(self, *, request):
        """Record the auxiliary request and return its image description"""
        self.gateway.requests.append((self.selection, deepcopy(request.native_messages)))
        return Completed(message=None, metadata={"text": "a chart"})


def photo_request(*, text, image_path=None):
    """Build a canonical request with an optional image"""
    images = ()

    if image_path is not None:
        images = (ImageInput(path=str(object=image_path)),)

    return ModelRequest(
        messages=(ModelMessage(role="user", content=text),),
        system_prompt="", images=images, stream=False,
    )


def contains_photo(*, messages):
    """Detect image parts in captured neutral messages"""
    return any(
        isinstance(message.content, list)
        and any(part.get("type") == "image_url" for part in message.content)
        for message in messages
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["fallback", "all", "unconfigured"])
@pytest.mark.parametrize("image_format", ["png", "svg"])
async def test_terminal_image_routing_and_fallback(*, monkeypatch, tmp_path, mode, image_format):
    """Exercise production composition through canonical requests and the helper transport"""
    image = tmp_path / f"chart.{image_format}"

    if image_format == "svg":
        image.write_text(
            data='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="12">'
            '<rect width="16" height="12" fill="red"/></svg>',
            encoding="utf-8",
        )
    else:
        image.write_bytes(data=b"image bytes")

    transport = ScriptedPhotoGateway(fail_main=mode != "all")
    route = ModelSelection(provider_id="vision", model_id="describer")
    routes = Mock()
    routes.configured_route.return_value = route
    routes.effective_route.return_value = route
    routes.image_mode.return_value = mode

    if mode == "unconfigured":
        routes.configured_route.return_value = None
        routes.image_mode.return_value = "fallback"

    settings = Mock()
    settings.get.side_effect = lambda **kwargs: kwargs.get("default")
    monkeypatch.setattr(target=headless_root, name="UiSettingsAdapter", value=Mock(return_value=settings))
    monkeypatch.setattr(target=headless_root, name="ProviderModelGateway", value=Mock(return_value=transport))
    monkeypatch.setattr(target=headless_root, name="create_model_route_resolver", value=Mock(return_value=routes))
    monkeypatch.setattr(target=terminal_root, name="bind_interactive_invocation", value=lambda **kwargs: kwargs["bootstrap"])
    monkeypatch.setattr(target=terminal_root, name="BASE_DIR", value=tmp_path)
    monkeypatch.setattr(target=headless_root, name="BASE_DIR", value=tmp_path)
    monkeypatch.setattr(target=headless_root, name="APIS_FILE", value=tmp_path / "apis.json")
    monkeypatch.setattr(target=headless_root, name="UI_FILE", value=tmp_path / "ui.json")
    monkeypatch.setattr(target=headless_root, name="SESSIONS_DIR", value=tmp_path / "sessions")
    monkeypatch.setattr(target=headless_root, name="USER_PROMPTS_DIR", value=tmp_path / "prompts")
    monkeypatch.setattr(target=headless_root, name="USER_PROMPT_FILE", value=tmp_path / "prompt.txt")
    bootstrap = terminal_root.build_terminal_invocation()
    conversation = bootstrap.container.runtime.model_gateway.open(
        selection=ModelSelection(provider_id="main", model_id="text")
    )
    result = await conversation.invoke(request=photo_request(text="caption", image_path=image))

    if mode == "unconfigured":
        assert isinstance(result, Failed)
        assert str(object=result.error) == "vision unsupported"
        assert len(transport.requests) == 1
        assert contains_photo(messages=transport.requests[0][1])
        routes.effective_route.assert_not_called()
        return

    assert isinstance(result, Completed)
    assert result.message.content == "answer"
    second = await conversation.invoke(request=photo_request(text="next"))
    assert isinstance(second, Completed)
    requests = transport.requests
    models = [selection.model_id for selection, _ in requests]

    if mode == "fallback":
        assert models == ["text", "describer", "text", "text"]
        assert contains_photo(messages=requests[0][1])
        helper_index = 1
        retry_index = 2
    else:
        assert models == ["describer", "text", "text"]
        helper_index = 0
        retry_index = 1

    assert contains_photo(messages=requests[helper_index][1])
    assert not contains_photo(messages=requests[retry_index][1])
    assert any("a chart" in str(object=message.content) for message in requests[retry_index][1])
    assert not contains_photo(messages=requests[-1][1])
    assert conversation.session.image_description_cache[str(object=image)] == "a chart"
    routes.effective_route.assert_called_once_with(kind="image", main_provider="main", main_model="text")
