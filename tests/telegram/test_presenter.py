from __future__ import annotations

import necli.interfaces.telegram.bridge as bridge_module
from necli.core.models.agent_events import (
    AgentNotice,
    ModelResponseReceived,
    PlanUpdated,
    StatusChanged,
    StreamChunkReceived,
    SubagentFinished,
    SubagentStarted,
    SubagentStatusChanged,
    ToolFinished,
)
from necli.core.models.planning import Plan, PlanStep, StepStatus
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import CompositeEventSink
from necli.interfaces.telegram.presenter import TelegramEventHandler
from necli.interfaces.telegram.projection import TelegramProjection


class _FakeBridge:
    """Record Telegram effects without transport"""

    is_silent_turn = False

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.streamed: list[str] = []
        self.finished: list[str | None] = []
        self.reasoning: str | None = None
        self.recorded: list[tuple] = []
        self.status_updates: list[dict] = []
        self.typing_starts = 0
        self.typing_stops = 0

    def send(self, text: str, reply_markup=None, *, tool_result: bool = False) -> None:
        """Record each projected outgoing message"""
        self.sent.append(text)

    def stream_text(self, *, text: str) -> None:
        """Record a stream preview"""
        self.streamed.append(text)

    def finish_stream(self, *, text: str | None, reasoning: str | None = None) -> bool:
        """Record final rendering and request normal delivery"""
        self.finished.append(text)
        self.reasoning = reasoning
        return False

    def record_tool_result(self, call, result) -> None:
        self.recorded.append((call, result))

    def update_task_status(self, **kwargs) -> None:
        self.status_updates.append(kwargs)

    def start_typing(self) -> None:
        self.typing_starts += 1

    def stop_typing(self) -> None:
        self.typing_stops += 1


class _Settings:
    """Provide configured Telegram event settings"""

    def get(self, *, key, default=None):
        """Read configured values"""
        return default


class _Localization:
    """Translate Telegram event messages"""

    def t(self, *, key, **kwargs):
        """Return the translated event message"""
        return key

    def format_duration(self, *, seconds, decimal_seconds=False):
        """Format a duration"""
        return f"{seconds:.1f}s"


def _handler(bridge):
    """Construct a handler with isolated collaborators"""
    return TelegramEventHandler(
        bridge=bridge,
        projection=TelegramProjection(),
        settings=_Settings(),
        localization=_Localization(),
        on_subagent_run=lambda **kwargs: None,
    )


class _IndependentSink:
    """Record event delivery without inheriting from another presenter"""

    def __init__(self) -> None:
        self.events = []

    def emit(self, event) -> None:
        self.events.append(event)


def _install_bridge() -> _FakeBridge:
    bridge = _FakeBridge()
    bridge_module._bridge = bridge
    return bridge


def test_emit_model_response_mirrors_assistant_and_usage() -> None:
    bridge = _install_bridge()
    handler = _handler(bridge)

    handler.emit(event=StreamChunkReceived(text="chunk"))
    handler.emit(
        event=ModelResponseReceived(
            text="answer", usage={"input": 10, "output": 5, "cache_read": 2}
        )
    )

    assert bridge.sent == ["answer"]
    assert bridge.streamed == ["chunk"]
    assert bridge.finished == ["answer"]
    assert bridge.status_updates == [
        {"request": True, "input_tokens": 10, "cache_tokens": 2, "output_tokens": 5}
    ]
    assert bridge.typing_starts == 1
    assert bridge.typing_stops == 1
    bridge_module._bridge = None


def test_emit_tool_finish_records_and_mirrors_every_result() -> None:
    bridge = _install_bridge()
    handler = _handler(bridge)
    call = ToolCall(command="ls", tool_name="shell", args={"command": "ls"})
    result = ToolResult(name="shell", status="ok", output="file", exit_code=0)

    handler.emit(event=ToolFinished(call=call, result=result))

    assert bridge.recorded == [(call, result)]
    assert len(bridge.sent) == 1
    assert "ls" in bridge.sent[0]
    assert "file" in bridge.sent[0]
    bridge_module._bridge = None


def test_emit_status_and_plan_mirror() -> None:
    bridge = _install_bridge()
    handler = _handler(bridge)
    plan = Plan(goal="Ship it", steps=[PlanStep(title="Only", status=StepStatus.DONE)])

    handler.emit(event=StatusChanged(message="working", level="info"))
    handler.emit(event=PlanUpdated(plan=plan))

    assert len(bridge.sent) == 2
    assert "working" in bridge.sent[0]
    assert "Only" in bridge.sent[1]
    bridge_module._bridge = None


def test_emit_agent_notice_sends_message() -> None:
    bridge = _install_bridge()
    handler = _handler(bridge)

    handler.emit(event=AgentNotice(code="help.reflect", parameters={}))

    assert bridge.sent
    bridge_module._bridge = None


def test_emit_subagent_events_are_ignored() -> None:
    bridge = _install_bridge()
    handler = _handler(bridge)

    handler.emit(event=SubagentStarted(index=0, total=2, prompt="p"))
    handler.emit(event=SubagentStatusChanged(index=0, message="m"))
    handler.emit(event=SubagentFinished(index=0, result=None))

    assert bridge.sent == []
    bridge_module._bridge = None


def test_emit_starts_typing() -> None:
    bridge = _install_bridge()
    handler = _handler(bridge)

    handler.emit(event=StreamChunkReceived(text="chunk"))

    assert bridge.typing_starts == 1
    assert bridge.streamed == ["chunk"]
    bridge_module._bridge = None


def test_mirror_user_sends_input() -> None:
    bridge = _install_bridge()
    handler = _handler(bridge)

    handler.mirror_user(text="hello")

    assert len(bridge.sent) == 1
    assert "hello" in bridge.sent[0]
    bridge_module._bridge = None


def test_mirror_cancelled_assistant_sends_partial_response() -> None:
    bridge = _install_bridge()
    handler = _handler(bridge)

    handler.mirror_assistant(text="partial", cancelled=True)

    assert len(bridge.sent) == 1
    assert "partial" in bridge.sent[0]
    bridge_module._bridge = None


def test_model_response_finalizes_reasoning_even_without_answer() -> None:
    """Keep reasoning from a model response that did not produce answer text"""
    bridge = _FakeBridge()
    handler = _handler(bridge)

    handler.emit(event=ModelResponseReceived(text="", reasoning="deep thought"))

    assert bridge.finished == [None]
    assert bridge.reasoning == "💭 <i>Thinking</i>\n<blockquote>deep thought</blockquote>"
    assert bridge.sent == []


def test_composite_fanout_is_independent() -> None:
    _install_bridge()
    telegram_sink = _handler(bridge_module._bridge)
    independent_sink = _IndependentSink()
    sink = CompositeEventSink(sinks=(telegram_sink, independent_sink))
    event = StatusChanged(message="fanout", level="info")

    sink.emit(event=event)

    assert independent_sink.events == [event]
    assert len(bridge_module._bridge.sent) == 1
    assert "fanout" in bridge_module._bridge.sent[0]
    bridge_module._bridge = None
