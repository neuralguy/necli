from __future__ import annotations

import html

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.constants import VIEW_OUTPUT_BUDGET


def escape_html(value: object) -> str:
    """Escape a value for Telegram HTML text"""
    return html.escape(s=str(value), quote=False)


def fit_head(
    text: str,
    budget: int = VIEW_OUTPUT_BUDGET,
    *,
    localization: Localization,
) -> str:
    """Return the beginning of text with an omitted-line marker when needed"""
    if len(text) <= budget:
        return text

    cut = text.rfind("\n", 0, budget)
    if cut > budget // 2:
        head = text[:cut]
        omitted = text.count("\n", cut + 1) + 1
    else:
        head = text[:budget]
        omitted = text.count("\n", budget + 1) + 1

    return f"{head.rstrip()}\n{localization.t(key='tgm.lines_more', n=omitted)}"


def clip(text: str, limit: int) -> str:
    """Normalize and limit text for a Telegram card"""
    text = " ".join(text.split())

    if len(text) <= limit:
        return text

    return text[: limit - 1] + "…"
