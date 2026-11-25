from necli.core.models.usage import cache_cost_params, input_cost_with_cache
from necli.core.ports.pricing import PricingCatalog


class UsageAccounting:
    """Own the pricing dependency for session accounting"""

    def __init__(self, *, pricing: PricingCatalog):
        """Store the injected pricing catalog"""
        self.pricing = pricing

    def compute(self, *, usages) -> dict:
        """Calculate compression-aware per-model accounting"""
        by_model = {}
        prices = {}

        for model_raw, all_input, output_tokens, usage in usages:
            model = model_raw or "unknown"
            values = by_model.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "input_cost": 0.0, "output_cost": 0.0, "cache_read_tokens": 0, "cache_read_billed_tokens": 0.0, "total_cost": 0.0})
            price = prices.get(model)

            if price is None:
                price = self.pricing.get_pricing(model=model)
                prices[model] = price

            price_in, price_out = price
            params = cache_cost_params(usage=usage)
            values["input_tokens"] += all_input
            values["cache_read_tokens"] += min(all_input, params["cache_read_tokens"])
            values["cache_read_billed_tokens"] += min(all_input, params["cache_read_tokens"]) * params["cache_read_factor"]
            values["output_tokens"] += output_tokens
            values["input_cost"] += input_cost_with_cache(input_tokens=all_input, input_price=price_in, **params)
            values["output_cost"] += output_tokens * price_out / 1_000_000

        for values in by_model.values():
            values["total_cost"] = values["input_cost"] + values["output_cost"]

        return by_model

    def subagent_cost(self, *, usage: dict) -> float:
        """Calculate billed subagent usage"""
        total = 0.0

        for model, tokens in usage.items():
            price_in, price_out = self.pricing.get_pricing(model=model)
            total += input_cost_with_cache(input_tokens=tokens["input_tokens"], input_price=price_in, cache_read_tokens=tokens["cache_read_tokens"])
            total += tokens["output_tokens"] * price_out / 1_000_000

        return total
