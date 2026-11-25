def usage_parts(usage: dict | None) -> tuple[int, int]:
    """Extract input and output token counts from provider usage"""
    values = usage or {}

    def first_value(*keys: str) -> int:
        """Return the first nonzero integer value for the supplied usage keys"""
        for key in keys:
            try:
                value = int(values.get(key, 0) or 0)
            except (TypeError, ValueError):
                continue

            if value:
                return value

        return 0

    input_tokens = first_value("input_tokens", "input", "prompt_tokens")
    output_tokens = first_value("output_tokens", "output", "completion_tokens")
    total_tokens = first_value("total_tokens", "total")

    if total_tokens:
        if not input_tokens and output_tokens:
            input_tokens = max(0, total_tokens - output_tokens)
        elif not output_tokens and input_tokens:
            output_tokens = max(0, total_tokens - input_tokens)
        elif not input_tokens and not output_tokens:
            input_tokens = total_tokens

    return input_tokens, output_tokens


def cache_read_part(usage: dict | None) -> int:
    """Extract cache-read tokens from provider usage"""
    values = usage or {}

    for key in ("cache_read", "cache_read_input_tokens", "cache_read_tokens", "cached_tokens"):
        try:
            value = int(values.get(key, 0) or 0)
        except (TypeError, ValueError):
            continue

        if value:
            return value

    return 0


def input_cost_with_cache(
    input_tokens: int,
    input_price: float,
    *,
    cache_creation_tokens: int = 0,
    cache_creation_factor: float = 1.25,
    cache_read_tokens: int = 0,
    cache_read_factor: float = 0.1,
) -> float:
    """Price input tokens, partitioning cache creation/read before normal input."""
    total_tokens = max(0, input_tokens)
    read_tokens = min(total_tokens, max(0, cache_read_tokens))
    creation_tokens = min(total_tokens - read_tokens, max(0, cache_creation_tokens))
    regular_tokens = total_tokens - read_tokens - creation_tokens
    return (
        (regular_tokens + creation_tokens * cache_creation_factor + read_tokens * cache_read_factor)
        * input_price
        / 1_000_000
    )
