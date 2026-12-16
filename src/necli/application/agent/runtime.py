from __future__ import annotations

from dataclasses import dataclass, field

from necli.application.agent.telemetry import RunTelemetry
from necli.core.ports.background import BackgroundManager
from necli.core.ports.decisions import DecisionService
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink
from necli.core.ports.model import ModelGateway
from necli.core.ports.tools import ToolCatalog, ToolExecutor


@dataclass(slots=True)
class AgentRuntime:
    """Groups services shared by one or more agent runs"""

    model_gateway: ModelGateway
    background: BackgroundManager
    event_sink: EventSink
    tool_catalog: ToolCatalog
    tool_executor: ToolExecutor
    diagnostics: DiagnosticSink
    telemetry: RunTelemetry
    decisions: DecisionService
    _closed: bool = field(default=False, init=False)

    async def close(self) -> None:
        """Close shared resources once after all runs have completed"""

        if self._closed:
            return

        self._closed = True
        self.background.close()
        await self.model_gateway.close()
