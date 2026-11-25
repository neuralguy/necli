import ast
import importlib
from pathlib import Path

from necli.core.models.agent_events import AgentNotice, ModelResponseReceived, SubagentRunStarted
from necli.interfaces.telegram.presenter import TelegramEventHandler
from necli.interfaces.telegram.projection import TelegramProjection


class _Bridge:
    """Record presenter effects"""

    def __init__(self):
        """Initialize effects"""
        self.sent = []
        self.streamed = []
        self.finished = []
        self.status = []

    def send(self, *, text):
        """Record a sent message"""
        self.sent.append(text)

    def stream_text(self, *, text):
        """Record a stream preview"""
        self.streamed.append(text)

    def finish_stream(self, *, text):
        """Record final rendering and request normal delivery"""
        self.finished.append(text)
        return False

    def update_task_status(self, **values):
        """Record token status"""
        self.status.append(values)

    def stop_typing(self):
        """Record typing completion"""
        pass


class _Settings:
    """Provide per-instance settings"""

    def __init__(self, **values):
        """Store settings"""
        self.values = values

    def get(self, *, key, default=None):
        """Return a configured value"""
        return self.values.get(key, default)


class _Localization:
    """Provide per-instance localization"""

    def __init__(self, *, label):
        """Store translated label"""
        self.label = label
        self.durations = []

    def t(self, *, key, **kwargs):
        """Translate a notice"""
        return self.label

    def format_duration(self, *, seconds, decimal_seconds=False):
        """Format and record elapsed time"""
        self.durations.append(seconds)
        return f"{self.label}:{seconds}"


def _handler(*, tool_io=True, header=False, thinking=True, label="one"):
    """Build one fully isolated handler"""
    bridge = _Bridge()
    localization = _Localization(label=label)
    callbacks = []
    handler = TelegramEventHandler(
        bridge=bridge,
        projection=TelegramProjection(),
        settings=_Settings(
            telegram_tool_io=tool_io,
            telegram_assistant_header=header,
            telegram_show_thinking=thinking,
        ),
        localization=localization,
        on_subagent_run=lambda **values: callbacks.append(values["tracker"]),
    )
    return handler, bridge, localization, callbacks


def test_handler_instances_keep_injected_state_separate():
    """Check instance-specific flags, formatting, and callbacks"""
    first, first_bridge, first_localization, first_callbacks = _handler(
        tool_io=False, header=True, thinking=False
    )
    second, second_bridge, second_localization, second_callbacks = _handler(
        tool_io=True, header=False, thinking=True, label="two"
    )
    first.emit(event=ModelResponseReceived(text="first", reasoning="thought"))
    second.emit(event=ModelResponseReceived(text="second", reasoning="thought"))
    first.emit(event=AgentNotice(code="notice", parameters={}))
    second.emit(event=AgentNotice(code="notice", parameters={}))

    assert first_bridge.finished == [first_bridge.sent[0]]
    assert second_bridge.finished == [second_bridge.sent[1]]
    assert first_bridge.sent[0].startswith("🤖 <b>Assistant</b>")
    assert "💭" not in first_bridge.sent[0]
    assert any(text.startswith("second") for text in second_bridge.sent)
    assert any("💭" in text for text in second_bridge.sent)
    assert first_bridge.sent[-1] == "ℹ️ one"
    assert second_bridge.sent[-1] == "ℹ️ two"
    assert first_localization is not second_localization
    assert first_callbacks == second_callbacks == []
    assert first.projection is not second.projection


def test_subagent_callback_receives_this_handlers_projection():
    """Check injected subagent callbacks receive local projection state"""
    handler, _bridge, _localization, callbacks = _handler()
    event = SubagentRunStarted(
        run_id="run", name="work", tasks=(), model_labels=(), controls=(), phased=False
    )

    handler.emit(event=event)

    assert callbacks == [handler.projection.active_subagent_run]


def test_presentation_modules_import_without_forbidden_dependencies():
    """Reject ambient UI, configuration, tools, and composition imports"""
    forbidden = {"config", "tools", "ui", "composition"}

    for module_name in (
        "necli.interfaces.telegram.event_mirror",
        "necli.interfaces.telegram.presenter",
    ):
        source_path = Path(importlib.import_module(module_name).__file__)
        tree = ast.parse(source_path.read_text())
        imports = []

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append((node.module or "").split(".")[0])

        assert forbidden.isdisjoint(imports)
