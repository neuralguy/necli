import math
from typing import Any


def _format_reset_after(*, seconds: int | float | None, weekly: bool) -> str:
    """Format a usage reset countdown for compact presentation"""
    if seconds is None:
        if weekly:
            return "1w"

        return "5h"

    total_minutes = max(0, math.ceil(float(seconds) / 60))

    if weekly:
        days, minutes = divmod(total_minutes, 1440)
        hours, minutes = divmod(minutes, 60)
        return f"{days}:{hours:02d}:{minutes:02d}d"

    hours, minutes = divmod(total_minutes, 60)
    return f"{hours}:{minutes:02d}h"


def format_provider_usage(*, usage: dict[str, Any] | None) -> str:
    """Format subscription remainders and countdowns from a neutral snapshot"""
    values = []

    for percentage_key, reset_key, weekly in (
        ("five_hour_remaining_percent", "five_hour_reset_after_seconds", False),
        ("remaining_percent", "reset_after_seconds", True),
    ):
        seconds = None

        if usage is not None:
            seconds = usage.get(reset_key)

        label = _format_reset_after(seconds=seconds, weekly=weekly)

        if usage is not None and usage.get(percentage_key) is not None:
            values.append(f"{float(usage[percentage_key]):g}%-{label}")
        else:
            values.append(f"—%-{label}")

    return "|".join(values)
