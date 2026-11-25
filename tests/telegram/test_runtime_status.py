import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.commands import cmd_status
from necli.interfaces.telegram.projection import TelegramProjection
from necli.interfaces.telegram.status import format_status


def test_status_displays_runtime_mode_model_and_working_directory():
    runtime = SimpleNamespace(
        session=SimpleNamespace(context_tokens=10, message_count=2, total_cost=0.01),
        model_label="sample-model",
        working_directory="/tmp",
        mode="planning",
    )
    projection = SimpleNamespace(working=None)

    runtime.agent_run = SimpleNamespace(
        model=SimpleNamespace(provider_id="provider", model_id="sample-model")
    )
    providers = SimpleNamespace(get_provider=lambda *, provider_id: None)
    services = SimpleNamespace(runtime=runtime, providers=providers)
    bridge = SimpleNamespace(agent_busy=False)
    localization = SimpleNamespace(t=lambda *, key, **kwargs: key)
    text = format_status(
        services=services, bridge=bridge, projection=projection, localization=localization
    )

    assert "planning" in text
    assert "sample-model" in text
    assert "/tmp" in text


@pytest.mark.parametrize("silent", [False, True])
async def test_requested_status_tracks_turn_lifecycle_independently_of_typing(*, silent):
    """Report work through tool execution and background waits in either delivery mode"""
    settings = SimpleNamespace(get=lambda *, key, default=None: silent)
    runtime = SimpleNamespace(
        session=SimpleNamespace(context_tokens=10, message_count=2, total_cost=0.01),
        agent_run=SimpleNamespace(model=SimpleNamespace(provider_id="provider", model_id="model")),
        model_label="model",
        working_directory="/tmp",
        mode="agent",
    )
    services = SimpleNamespace(
        settings=settings,
        runtime=runtime,
        providers=SimpleNamespace(get_provider=lambda *, provider_id: None),
        background=SimpleNamespace(running=lambda: False),
    )
    localization = SimpleNamespace(t=lambda *, key: key, get_lang=lambda: "en")
    bridge = TelegramBridge(services=services, localization=localization, diagnostics=SimpleNamespace())
    bridge._running = True
    bridge._send_queue = asyncio.Queue()
    state = SimpleNamespace(projection=TelegramProjection())
    activities = []

    await cmd_status(arg="", message=None, bridge=bridge, services=services, state=state, localization=localization)
    activities.append(bridge._send_queue.get_nowait()[0].splitlines()[1].split(maxsplit=1)[1])
    bridge.begin_turn()

    for stage in ("request", "tools", "background", "resumed", "completed"):
        if stage == "request":
            bridge.start_typing()
        elif stage == "tools":
            bridge.stop_typing()
        elif stage == "background":
            await bridge.end_turn(waiting=True)
        elif stage == "resumed":
            bridge.begin_turn()
        else:
            await bridge.end_turn()

        await cmd_status(arg="", message=None, bridge=bridge, services=services, state=state, localization=localization)
        activities.append(bridge._send_queue.get_nowait()[0].splitlines()[1].split(maxsplit=1)[1])

    assert activities == [
        "tgm.st_idle",
        "tgm.st_working",
        "tgm.st_working",
        "tgm.st_working",
        "tgm.st_working",
        "tgm.st_idle",
    ]
    assert bridge._send_queue.empty()


@pytest.mark.parametrize("silent", [False, True])
async def test_requested_status_bypasses_silent_buffer(*, silent):
    """Deliver requested status while retaining buffered tool output"""
    values = {"telegram_silent_mode": silent}
    settings = SimpleNamespace(get=lambda *, key, default=None: values.get(key, default))
    services = SimpleNamespace(settings=settings, runtime=SimpleNamespace(session=None))
    localization = SimpleNamespace(t=lambda *, key: key, get_lang=lambda: "en")
    bridge = TelegramBridge(services=services, localization=localization, diagnostics=SimpleNamespace())
    bridge._running = True
    bridge._send_queue = asyncio.Queue()
    bridge.begin_turn()
    bridge.send(text="tool output", tool_result=True)
    state = SimpleNamespace(projection=SimpleNamespace(working=None))

    await cmd_status(arg="", message=None, bridge=bridge, services=services, state=state, localization=localization)

    if not silent:
        assert bridge._send_queue.get_nowait() == ("tool output", None)

    assert bridge._send_queue.get_nowait() == ("tgm.stop_none", None)
    assert bridge._send_queue.empty()

    if silent:
        assert bridge._silent_buffer == [("tool output", None)]
    else:
        assert bridge._silent_buffer == []
