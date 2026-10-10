def format_tokens(tokens: int) -> str:
    """Format a token count with a compact unit suffix"""
    if tokens < 1000:
        return str(tokens)

    if tokens < 1_000_000:
        return f"{tokens / 1000:.1f}K"

    return f"{tokens / 1_000_000:.2f}M"
