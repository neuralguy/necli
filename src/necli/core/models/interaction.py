from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PollStep:
    """Describe a poll question and its options"""

    question: str
    options: tuple[str, ...]
    multiple: bool = False


@dataclass(frozen=True, slots=True)
class PollRequest:
    """Group poll steps into a request"""

    steps: tuple[PollStep, ...]


@dataclass(frozen=True, slots=True)
class PollAnswer:
    """Record selections for a poll question"""

    question: str
    selections: tuple[str, ...]
