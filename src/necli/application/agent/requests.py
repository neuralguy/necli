from collections.abc import Callable
from dataclasses import dataclass

from necli.core.models.agent import UserRequest
from necli.core.models.background import BackgroundTaskNotification
from necli.core.ports.events import EventSink
from necli.core.ports.interaction import FileDeliveryPort


@dataclass(frozen=True)
class AgentRunRequest:
    """Carries caller-owned inputs for one agent turn"""

    request: UserRequest
    on_chunk: Callable[[str], None] | None = None
    history: str | None = None
    is_continuation: bool = False
    background_resume: bool = False
    user_initiated: bool = True
    background_notifications: list[BackgroundTaskNotification] | None = None
    runtime_events: tuple[str, ...] = ()
    event_sink: EventSink | None = None
    file_delivery: FileDeliveryPort | None = None
