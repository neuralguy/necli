"""Format session timestamps in the device local time zone

Functions:
    format_local: Format a Unix timestamp as a local date and time
    format_relative: Format a Unix timestamp as concise relative time
"""

import time
from datetime import datetime

from config.i18n import plural


def format_local(ts: float, short: bool = False) -> str:
    """Format a Unix timestamp as a local date and time"""

    if short:
        fmt = "%m-%d %H:%M"
    else:
        fmt = "%Y-%m-%d %H:%M:%S"

    return datetime.fromtimestamp(ts).strftime(fmt)


def format_relative(ts: float) -> str:
    """Format a Unix timestamp as concise relative time"""
    now = time.time()
    diff = now - ts
    diff = max(diff, 0)

    if diff < 60:
        return "just now"

    if diff < 3600:
        minutes = int(diff // 60)
        return f"{minutes} {plural(minutes, 'minute', 'minutes')} ago"

    if diff < 86400:
        hours = int(diff // 3600)

        if hours == 1:
            return "an hour ago"

        return f"{hours} {plural(hours, 'hour', 'hours')} ago"

    if diff < 86400 * 7:
        days = int(diff // 86400)

        if days == 1:
            return "yesterday"

        return f"{days} {plural(days, 'day', 'days')} ago"

    date = datetime.fromtimestamp(ts)
    current_date = datetime.fromtimestamp(now)

    if date.year == current_date.year:
        return date.strftime("%b %d")

    return date.strftime("%b %d %Y")
