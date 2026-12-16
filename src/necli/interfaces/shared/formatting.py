def format_tokens(tokens: int) -> str:
    """Format a token count with a compact unit suffix"""
    if tokens < 1000:
        return str(tokens)

    if tokens < 1_000_000:
        return f"{tokens / 1000:.1f}K"

    return f"{tokens / 1_000_000:.2f}M"


def format_cost(cost: float) -> str:
    """Format a monetary cost with scale-appropriate precision"""

    if cost < 0.001:
        return f"${cost:.6f}"

    if cost < 1:
        return f"${cost:.4f}"

    return f"${cost:.2f}"
