from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.callbacks import route_callback
from necli.interfaces.telegram.menu_state import TelegramMenuState


@pytest.mark.asyncio
async def test_stale_callback_uses_owning_localization():
    settings = SimpleNamespace(language="en")
    localization = Localization(settings=SimpleNamespace(
        get=lambda *, key, default=None: settings.language if key == "language" else default,
    ))
    bridge = SimpleNamespace(answer_callback=AsyncMock())
    state = TelegramMenuState(diagnostics=SimpleNamespace())
    messages = []

    for language in ("en", "ru"):
        settings.language = language
        await route_callback(
            data="confirm:yes:expired", cb=object(), bridge=bridge, state=state,
            services=SimpleNamespace(), localization=localization,
            subagent_views=None, poll=None, user_prompts=None,
        )
        call = bridge.answer_callback.await_args.kwargs
        assert call["show_alert"] is True
        assert call["text"] != "tgm.stale_menu"
        messages.append(call["text"])

    assert messages[0] != messages[1]
