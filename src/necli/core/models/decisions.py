from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

JsonValue = str | int | float | bool | None | dict[str, "JsonValue"] | list["JsonValue"]
DecisionState = str | dict[str, JsonValue] | list[JsonValue]


@dataclass(frozen=True, slots=True, kw_only=True)
class YesNoQuestion:
    """Ask for the probability that a condition holds"""

    instructions: str
    yes: JsonValue = None
    no: JsonValue = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ChoiceQuestion:
    """Ask which named option fits best, optionally describing each option"""

    instructions: str
    options: Mapping[str, JsonValue]


@dataclass(frozen=True, slots=True, kw_only=True)
class ScoreQuestion:
    """Ask for a score over ordered levels from lowest to highest"""

    instructions: str
    levels: Sequence[JsonValue]


DecisionQuestion = YesNoQuestion | ChoiceQuestion | ScoreQuestion


@dataclass(frozen=True, slots=True, kw_only=True)
class DecisionImage:
    """Attach image bytes explicitly to the state being evaluated"""

    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    data: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class YesNoAnswer:
    """Report the probability of a yes answer without applying a threshold"""

    probability: float


@dataclass(frozen=True, slots=True, kw_only=True)
class ChoiceAnswer:
    """Report the selected option, distribution and model confidence"""

    choice: str
    probabilities: Mapping[str, float]
    confidence: float


@dataclass(frozen=True, slots=True, kw_only=True)
class ScoreAnswer:
    """Report the weighted score, level descriptions, distribution and confidence"""

    score: float
    legend: Mapping[str, JsonValue]
    probabilities: Mapping[str, float]
    confidence: float


DecisionAnswer = YesNoAnswer | ChoiceAnswer | ScoreAnswer


@dataclass(frozen=True, slots=True, kw_only=True)
class DecisionResult:
    """Return answers by question name with model and input usage metadata"""

    answers: Mapping[str, DecisionAnswer]
    model: str
    input_tokens: int


class DecisionError(RuntimeError):
    """Report a failed decision without requiring callers to handle transport errors"""

    def __init__(self, *, message: str, status_code: int | None = None) -> None:
        """Keep the HTTP status when the decision API rejects a request"""
        super().__init__(message)
        self.status_code = status_code


class DecisionNotConfigured(DecisionError):
    """Report that a decision request cannot start without credentials"""
