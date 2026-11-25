from unittest.mock import AsyncMock

import pytest

from necli.interfaces.telegram import credentials, providers


@pytest.mark.asyncio
async def test_provider_menu_renders_using_injected_services_and_bridge():
    provider = type(
        "Provider",
        (),
        {
            "descriptor": type(
                "Descriptor",
                (),
                {
                    "id": "provider-id",
                    "name": "Provider",
                    "capabilities": type("Capabilities", (), {"configurable": True})(),
                },
            )()
        },
    )()
    services = type(
        "Services",
        (),
        {
            "providers": type("ProviderService", (), {"list_providers": lambda self: [provider]})(),
            "settings": type("Settings", (), {"get": lambda self, *, key: "provider-id"})(),
        },
    )()
    bridge = type("Bridge", (), {"edit_inline_message": AsyncMock()})()
    localization = type("Localization", (), {"t": lambda self, *, key, **values: key})()

    await providers.show_providers(
        cb=object(),
        services=services,
        bridge=bridge,
        state=object(),
        localization=localization,
    )

    bridge.edit_inline_message.assert_awaited_once()
    assert "provider-id" in repr(bridge.edit_inline_message.await_args.kwargs["reply_markup"])


@pytest.mark.asyncio
async def test_credential_menu_reads_injected_provider_credentials():
    services = type(
        "Services",
        (),
        {
            "providers": type(
                "ProviderService",
                (),
                {"credentials": lambda self, *, provider_id: ({"key": "secret-key"},)},
            )(),
        },
    )()
    bridge = type("Bridge", (), {"edit_inline_message": AsyncMock()})()
    localization = type("Localization", (), {"t": lambda self, *, key, **values: key})()

    await credentials.show_keys(
        cb=object(),
        provider_id="provider-id",
        services=services,
        bridge=bridge,
        state=object(),
        localization=localization,
    )

    bridge.edit_inline_message.assert_awaited_once()
    assert "provider-id" in repr(bridge.edit_inline_message.await_args.kwargs["reply_markup"])
