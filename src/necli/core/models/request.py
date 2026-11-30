from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import BaseMessage
from necli.core.models.tools import ToolDescriptor
from necli.core.ports.events import EventSink
from necli.core.ports.result_cache import ResultCachePort


@dataclass(frozen=True, slots=True)
class ImageInput:
    """Identifies an image supplied to a model"""

    path: str


@dataclass(frozen=True, slots=True)
class GenerationParameters:
    """Carries optional generation controls"""

    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """Carries the normalized model input"""

    messages: tuple[ModelMessage, ...]
    system_prompt: str
    tools: tuple[ToolDescriptor, ...] = ()
    images: tuple[ImageInput, ...] = ()
    parameters: GenerationParameters = GenerationParameters()
    metadata: Mapping[str, object] = field(default_factory=dict)
    tool_results: tuple[Mapping[str, object], ...] = ()
    extras: str | Mapping[str, object] = field(default_factory=dict)
    background_notifications: tuple[object, ...] = ()
    result_cache: ResultCachePort | None = None
    persist_text: str | None = None
    native_messages: tuple[BaseMessage, ...] = ()
    generation_options: Mapping[str, Any] = field(default_factory=dict)
    stream: bool = True
    throttle_text: bool = True
    bill_usage: bool = True
    retry_on_error: bool = True
    report_round_model: bool = True
    event_sink: EventSink | None = None
    routing_state: dict[str, list[dict]] | None = None
