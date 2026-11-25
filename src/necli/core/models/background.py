from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BackgroundJobState:
    """Carry immutable managed job metadata without retained output"""

    id: str
    command: str
    cwd: str
    source_tool_call_id: str
    status: str
    exit_code: int
    started_at: float
    finished_at: float
    delivered: bool
    revision: int
    cancel_requested: bool
    deliver_result: bool
    visible: bool
    timeout: float


@dataclass(frozen=True, slots=True)
class BackgroundJobSnapshot(BackgroundJobState):
    """Carry managed job metadata and the complete retained output"""

    output: str


@dataclass(frozen=True, slots=True)
class BackgroundTaskNotification:
    """Carry a completed background shell event until provider serialization"""

    task_id: str
    source_tool_call_id: str
    status: str
    exit_code: int
    elapsed_seconds: float
    command: str
    cwd: str
    output: str
