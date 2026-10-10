from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.infrastructure.providers.model_catalog import MODEL_DEFINITIONS, get_pricing


class ModelPricingCatalog:
    """Read the configured model catalog"""

    def get_pricing(self, *, model: str) -> tuple[float, float]:
        """Return current input and output prices"""
        return get_pricing(model=model)


class FrontendModelStatistics:
    """Read model metadata through this frontend's providers, not global config."""

    def __init__(self, *, providers, settings):
        self._providers = providers
        self._settings = settings

    def _find(self, model: str):
        active_provider = self._settings.get(key="active_api", default="")
        known = self._providers.list_providers()
        for provider in sorted(known, key=lambda item: item.descriptor.id != active_provider):
            for item in provider.models:
                if model.casefold() in (item.model_id.casefold(), item.display_name.casefold()):
                    return item
        return None

    def get_pricing(self, *, model: str) -> tuple[float, float]:
        match = self._find(model)
        if match is not None:
            return float(match.input_price), float(match.output_price)
        # Static fallback catalog only. Never consult another run's active config.
        for item in MODEL_DEFINITIONS:
            if model.casefold() in (
                item.display_name.casefold(),
                *(name.casefold() for name in item.identifiers),
            ):
                return item.pricing.input_price, item.pricing.output_price
        return 0.0, 0.0

    def get_context_limit(self, *, model: str) -> int:
        match = self._find(model)
        return (
            int(match.context_window)
            if match is not None and match.context_window > 0
            else DEFAULT_CONTEXT_LIMIT
        )
