from typing import Protocol


class PricingCatalog(Protocol):
    """Supply current token prices for a model"""

    def get_pricing(self, *, model: str) -> tuple[float, float]:
        """Return input and output prices per million tokens"""
        ...


class ModelStatisticsCatalog(PricingCatalog, Protocol):
    """Provide pricing and context metadata from the selected frontend's providers."""

    def get_context_limit(self, *, model: str) -> int:
        """Return the effective context window for the selected model."""
        ...
