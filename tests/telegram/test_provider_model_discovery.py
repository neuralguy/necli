import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from necli.bootstrap.providers import create_provider_services
from necli.infrastructure.providers.config import ApiConfiguration
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram import models_menu, providers
from necli.interfaces.telegram.menu_state import TelegramMenuState


@pytest.mark.parametrize(
    "api_key,status_code,expected_models",
    [("sample-key", 200, ["catalog-model"]), ("-", 200, ["catalog-model"]), ("sample-key", 401, [])],
)
def test_provider_creation_loads_models_without_chat_notifications(
    monkeypatch, tmp_path, api_key, status_code, expected_models
):
    """Exercise provider creation, catalog persistence, and the Telegram model menu"""
    settings = Mock()
    settings.get.return_value = None
    bundle = create_provider_services(
        configuration=ApiConfiguration(file=tmp_path / "apis.json"),
        settings=settings,
        definitions_directory=tmp_path / "definitions",
    )
    services = SimpleNamespace(providers=bundle.providers, settings=settings)
    state = TelegramMenuState(diagnostics=Mock())
    bridge = SimpleNamespace(send_immediate=AsyncMock(), edit_inline_message=AsyncMock())
    localization = Localization(settings=settings)
    monkeypatch.setattr(
        providers,
        "ask_value",
        AsyncMock(side_effect=["Test Provider", "compatible", "https://catalog.invalid/v1", api_key]),
    )
    requests = []
    original_client = httpx.AsyncClient

    def respond(request):
        """Return a catalog or reject its credentials at the HTTP boundary"""
        requests.append(request)

        if status_code == 401:
            return httpx.Response(status_code=401)

        return httpx.Response(status_code=200, json={"data": [{"id": "catalog-model"}]})

    class CatalogClient(original_client):
        """Send catalog requests through the test transport"""

        def __init__(self, **kwargs):
            """Install the test transport"""
            super().__init__(transport=httpx.MockTransport(handler=respond), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", CatalogClient)

    async def exercise_menus():
        """Finish the form, wait for its background request, and open Models"""
        cb = object()
        await providers.add_provider_flow(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization,
        )
        (task,) = state._tasks
        assert not task.done()
        await asyncio.wait(fs={task})
        bridge.send_immediate.assert_awaited_once()
        bridge.edit_inline_message.assert_not_awaited()
        await models_menu.show_models(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization,
        )
        bridge.edit_inline_message.assert_awaited_once()

    asyncio.run(main=exercise_menus())

    (request,) = requests
    assert (request.method, str(request.url)) == ("GET", "https://catalog.invalid/v1/models")

    if api_key == "-":
        assert "Authorization" not in request.headers
    else:
        assert request.headers["Authorization"] == f"Bearer {api_key}"

    provider = bundle.providers.get_provider(provider_id="test_provider")
    assert [model.model_id for model in provider.models] == expected_models
    assert [(provider_id, model.model_id) for provider_id, model in state.model_entries] == [
        ("test_provider", model_id) for model_id in expected_models
    ]
