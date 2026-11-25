import asyncio
from types import SimpleNamespace

from necli.interfaces.telegram.bridge import IncomingMessage
from necli.interfaces.telegram.status import (
    apply_mode,
    format_status,
    hard_stop,
    mode_view,
    queue_telegram_action,
    soft_stop,
    start_new_chat,
)


class FakeLocalization:
    """Supply deterministic translations and durations"""

    def t(self, *, key, **values):
        """Return a readable translation key"""
        return key

    def format_duration(self, seconds):
        """Render a duration as text"""
        return f"{seconds}s"


class FakeRuntime:
    """Record mode and stop actions"""

    def __init__(self):
        """Initialize observable run state"""
        self.mode = "agent"
        self.agent_run = SimpleNamespace(
            model=SimpleNamespace(provider_id="provider", model_id="m1", display_name="Model")
        )
        self.session = SimpleNamespace(context_tokens=50, message_count=0, total_cost=0, messages=[])
        self.working_directory = "/work"
        self.model_label = "Model"
        self.stops = []

    def set_mode(self, *, mode):
        """Store selected mode"""
        self.mode = mode

    def soft_stop(self):
        """Record graceful stop"""
        self.stops.append("soft")
        return True

    def hard_stop(self):
        """Record immediate stop"""
        self.stops.append("hard")


class FakeProviders:
    """Supply provider views and record provider commands"""

    def get_provider(self, *, provider_id):
        """Return the configured provider view"""
        return SimpleNamespace(
            descriptor=SimpleNamespace(capabilities=SimpleNamespace(composite=False, usage_reporting=False)),
            models=(SimpleNamespace(model_id="m1", context_window=100),),
        )

    def usage(self, *, provider_id):
        """Return provider usage"""
        return SimpleNamespace(values={"balance": 0.0})


class FakeBridge:
    """Record callback and queue interactions"""

    def __init__(self):
        """Initialize fake transport state"""
        self.agent_busy = False
        self.is_running = True
        self.chat_id = 4
        self.incoming_queue = asyncio.Queue()
        self.edits = []
        self.answers = []
        self.cancel_active_turn = None

    async def edit_inline_message(self, **values):
        """Record an inline message edit"""
        self.edits.append(values)

    async def answer_callback(self, **values):
        """Record a callback answer"""
        self.answers.append(values)


def test_status_includes_session_model_context_limit_and_balance():
    """Check status output uses the provided services and projection"""
    runtime = FakeRuntime()
    providers = FakeProviders()
    services = SimpleNamespace(providers=providers, runtime=runtime)
    projection = SimpleNamespace(working=None)
    status = format_status(
        services=services,
        bridge=FakeBridge(),
        projection=projection,
        localization=FakeLocalization(),
    )
    assert "Model" in status
    assert "50" in status and "100" in status
    balance = next(line for line in status.splitlines() if "tgm.provider_balance" in line)
    assert "0$" in balance


def test_mode_controls_and_selection_update_runtime():
    """Check mode display and application use the supplied dependencies"""
    runtime = FakeRuntime()
    bridge = FakeBridge()
    localization = FakeLocalization()
    _, rows = mode_view(runtime=runtime, localization=localization)
    assert [[data for _, data in row] for row in rows] == [
        ["modeset:agent"],
        ["modeset:planning"],
        ["modeset:swarm"],
    ]
    asyncio.run(
        apply_mode(
            cb=object(),
            new_mode="planning",
            runtime=runtime,
            bridge=bridge,
            localization=localization,
        )
    )
    assert runtime.mode == "planning"
    assert len(bridge.edits) == 1


def test_stop_and_new_chat_interrupt_runtime_and_queue_actions():
    """Check interruption and action queue behavior"""
    runtime = FakeRuntime()
    bridge = FakeBridge()
    localization = FakeLocalization()
    assert soft_stop(runtime=runtime) is True
    asyncio.run(hard_stop(cb=object(), runtime=runtime, bridge=bridge, localization=localization))
    start_new_chat(runtime=runtime, bridge=bridge)
    queue_telegram_action(action="compress", placeholder_id=7, bridge=bridge)
    assert runtime.stops == ["soft", "hard", "hard"]
    assert bridge.incoming_queue.get_nowait() == IncomingMessage(
        text="__tg_action__:new_chat", chat_id=4, user_id=0, username=""
    )
    assert bridge.incoming_queue.get_nowait().text == "__tg_action__:compress:7"
