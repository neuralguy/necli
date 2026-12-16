from collections.abc import Mapping, Sequence
from typing import Protocol

from necli.core.models.decisions import (
    DecisionImage,
    DecisionQuestion,
    DecisionResult,
    DecisionState,
)

SUBQ_API_KEY_SETTING = "subq_api_key"


class DecisionService(Protocol):
    """Evaluate caller-supplied state without choosing what the application does next"""

    def is_configured(self) -> bool:
        """Report whether credentials are present without contacting the service"""
        ...

    async def decide(
        self,
        *,
        state: DecisionState,
        questions: Mapping[str, DecisionQuestion],
        images: Sequence[DecisionImage] = (),
    ) -> DecisionResult:
        """Evaluate named questions together or raise a decision error"""
        ...
