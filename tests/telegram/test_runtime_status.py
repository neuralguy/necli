import asyncio
from types import SimpleNamespace

import pytest

from necli.core.models.providers import ProviderCapabilities
from necli.core.models.session import Message
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.commands import cmd_status
from necli.interfaces.telegram.projection import TelegramProjection


@pytest.mark.parametrize(
    ("usage", "quota_line"),
    (
        ({"five_hour_remaining_percent": 0, "remaining_percent": 37.5}, "<b>Остаток лимита:</b> 5 ч: 0% · Неделя: 37.5%"),
        ({}, "<b>Остаток лимита:</b> —"),
    ),
)
async def test_requested_status_lists_session_totals_and_subscription_quota(*, usage, quota_line):
    """Send separate session totals from recorded requests and individual tool calls"""
    runtime = SimpleNamespace(
        session=SimpleNamespace(
            context_tokens=10,
            message_count=2,
            total_cost=0.01,
            messages=[
                Message(role="user", content="First question"),
                Message(role="assistant", content=""),
                Message(role="tool_call", content="", tool_calls=[{"name": "read"}, {"name": "read"}]),
                Message(role="tool_result", content="Combined results"),
                Message(role="assistant", content="Answer"),
                Message(role="user", content="Second question"),
                Message(role="assistant", content="Another answer"),
                Message(role="background_result", content="Done", tool_calls=[{"name": "read"}]),
            ],
        ),
        model_label="sample-model",
        working_directory="/tmp",
        mode="planning",
    )
    runtime.agent_run = SimpleNamespace(
        model=SimpleNamespace(provider_id="provider", model_id="sample-model")
    )
    provider = SimpleNamespace(
        descriptor=SimpleNamespace(capabilities=ProviderCapabilities(usage_reporting=True)),
        models=(),
    )
    providers = SimpleNamespace(
        get_provider=lambda *, provider_id: provider,
        usage=lambda *, provider_id: SimpleNamespace(values=usage),
    )
    settings = SimpleNamespace(get=lambda *, key, default=None: "ru" if key == "language" else default)
    services = SimpleNamespace(runtime=runtime, providers=providers, settings=settings)
    localization = Localization(settings=settings)
    bridge = TelegramBridge(services=services, localization=localization, diagnostics=SimpleNamespace())
    bridge._running = True
    bridge._send_queue = asyncio.Queue()
    state = SimpleNamespace(projection=TelegramProjection())

    await cmd_status(arg="", message=None, bridge=bridge, services=services, state=state, localization=localization)

    text, _ = bridge._send_queue.get_nowait()
    lines = text.splitlines()
    assert lines[0].split(maxsplit=1)[1] == "простаивает"
    assert lines[1:5] == [
        "режим: <code>planning</code>",
        "модель: <code>sample-model</code>",
        "провайдер: <code>provider</code>",
        "папка: <code>/tmp</code>",
    ]
    assert lines[6:11] == [
        "сообщений: 2",
        "запросов за сессию: 3",
        "вызовов инструментов за сессию: 2",
        "стоимость: ≈$0.0100",
        quota_line,
    ]
    assert all(line == line.lstrip() for line in lines)


@pytest.mark.parametrize("silent", [False, True])
async def test_requested_status_tracks_turn_lifecycle_independently_of_typing(*, silent):
    """Report work through tool execution and background waits in either delivery mode"""
    settings = SimpleNamespace(get=lambda *, key, default=None: silent)
    runtime = SimpleNamespace(
        session=SimpleNamespace(context_tokens=10, message_count=0, total_cost=0, messages=[]),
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
    activities.append(bridge._send_queue.get_nowait()[0].splitlines()[0].split(maxsplit=1)[1])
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
        activities.append(bridge._send_queue.get_nowait()[0].splitlines()[0].split(maxsplit=1)[1])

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
