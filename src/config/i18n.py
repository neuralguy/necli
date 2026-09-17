"""Translate interface text and format localized durations

Constants:
    SUPPORTED_LANGS: Lists selectable interface language identifiers
    LANG_DISPLAY: Maps interface language identifiers to native labels

Objects:
    _TABLES: Maps interface languages to translation tables

Functions:
    _count_of: Extracts an integer count from a translation argument
    _pick_form: Selects a plural form for a language and count
    plural: Selects a word form using the active language
    get_lang: Returns the active supported language
    set_lang: Persists a supported language or the default
    _expand_plural: Expands one localized plural template group
    t: Translates and interpolates one interface key
    format_duration: Formats a duration with localized compact units
"""

from __future__ import annotations

import math
import re
from string import Formatter
from typing import Any

from config.locales import EN, RU
from config.settings import get as _get
from config.settings import set_value as _set

SUPPORTED_LANGS: tuple[str, ...] = ("en", "ru")

LANG_DISPLAY: dict[str, str] = {
    "en": "English",
    "ru": "Русский",
}

# Match a named plural group containing pipe-separated forms inside one brace pair
_PLURAL_RE = re.compile(r"\{(\w+)\|([^{}]*)\}")


def _count_of(value: Any) -> int:
    """Extract an integer count from a translation argument"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    # Match the first signed integer or decimal number in a display value
    match = re.search(r"-?\d+(?:\.\d+)?", str(value))

    if match is None:
        return 0

    return int(float(match.group()))


def _pick_form(n: int, forms: tuple[str, ...], lang: str) -> str:
    """Select a plural form for a language and count"""
    last = len(forms) - 1
    k = abs(n)
    if lang == "ru":
        if k % 10 == 1 and k % 100 != 11:
            i = 0
        elif k % 10 in (2, 3, 4) and k % 100 not in (12, 13, 14):
            i = 1
        else:
            i = 2
    elif k == 1:
        i = 0
    else:
        i = 1
    return forms[min(i, last)]


def plural(n: int, *forms: str) -> str:
    """Select a word form using the active language's plural rules"""
    if not forms:
        raise ValueError("plural requires at least one word form")

    return _pick_form(n=n, forms=forms, lang=get_lang())


_TABLES: dict[str, dict[str, str]] = {
    "en": EN,
    "ru": RU,
}


def get_lang() -> str:
    """Return the active supported interface language"""
    lang = _get(key="language", default="en")

    if lang not in SUPPORTED_LANGS:
        return "en"
    return lang


def set_lang(lang: str) -> None:
    """Persist a supported interface language or the default"""

    if lang not in SUPPORTED_LANGS:
        lang = "en"

    _set(key="language", value=lang)


def _expand_plural(m: re.Match[str], kwargs: dict[str, Any], lang: str) -> str:
    """Expand one localized plural template group"""
    name = m.group(1)
    if name not in kwargs:
        return m.group(0)
    variants = tuple(v.strip() for v in m.group(2).split("|"))
    n = _count_of(kwargs[name])
    return f"{n} {_pick_form(n=n, forms=variants, lang=lang)}"


def t(key: str, **kwargs: Any) -> str:
    """Translate and interpolate one key with English and key fallbacks"""
    lang = get_lang()
    table = _TABLES.get(lang, EN)
    s = table.get(key)
    if s is None:
        s = EN.get(key, key)
    if kwargs and "|" in s:
        s = _PLURAL_RE.sub(
            lambda match: _expand_plural(m=match, kwargs=kwargs, lang=lang),
            s,
        )
    if kwargs:
        return Formatter().vformat(format_string=s, args=(), kwargs=kwargs)
    return s


def format_duration(
    seconds: float,
    *,
    decimal_seconds: bool = False,
    milliseconds: bool = False,
) -> str:
    """Format a duration with localized compact units and optional sub-second precision"""
    try:
        value = max(0.0, float(seconds))
    except (TypeError, ValueError):
        value = 0.0
    if not math.isfinite(value):
        value = 0.0

    if milliseconds and 0 < value < 1:
        return f"{round(value * 1000):g}{t(key='time.unit_ms')}"

    if decimal_seconds and value < 60:
        rounded = round(value, 1)
        if 0 < rounded < 60:
            return f"{rounded:.1f}{t(key='time.unit_s')}"

    total = max(0, round(value))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours}{t(key='time.unit_h')}")
    if minutes:
        parts.append(f"{minutes}{t(key='time.unit_m')}")
    if secs or not parts:
        parts.append(f"{secs}{t(key='time.unit_s')}")

    return t(key="time.separator").join(parts)
