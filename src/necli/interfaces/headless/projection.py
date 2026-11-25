from typing import Any

from necli.core.models.agent_events import ModelResponseReceived, ToolFinished
from necli.core.models.events import AgentEvent
from necli.core.models.usage import cache_read_part, usage_parts


class HeadlessProjection:
    """Collect events and output text without rendering"""

    def __init__(self, *, collect_details: bool = True) -> None:
        """Initialize event collections and usage counters"""
        self._collect_details = collect_details
        self._outputs: list[str] = []
        self.model_calls = 0
        self.input_tokens = 0
        self.cache_read_tokens = 0
        self.output_tokens = 0
        self.tool_calls = 0
        self.responses: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []

    def emit(self, *, event: AgentEvent) -> None:
        """Collect typed response and tool completion facts"""
        if isinstance(event, ModelResponseReceived):
            self.model_calls += 1
            input_tokens, output_tokens = usage_parts(usage=event.usage)
            cache_tokens = cache_read_part(usage=event.usage)
            self.input_tokens += input_tokens
            self.cache_read_tokens += cache_tokens
            self.output_tokens += output_tokens

            if self._collect_details:
                self.responses.append({"text": event.text, "input_tokens": input_tokens - cache_tokens,
                                       "cache_read_tokens": cache_tokens, "output_tokens": output_tokens})

        if isinstance(event, ToolFinished):
            self.tool_calls += 1

            if self._collect_details:
                self.tools.append({"name": event.call.tool_name, "args": dict(event.call.args),
                                   "status": event.result.status, "exit_code": event.result.exit_code,
                                   "output": event.result.output, "command": event.result.command})

    def write(self, *, text: str) -> None:
        """Collect output text"""
        self._outputs.append(text)

    @property
    def output(self) -> str:
        """Return accumulated output"""
        return "".join(self._outputs)
