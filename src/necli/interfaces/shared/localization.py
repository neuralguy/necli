from __future__ import annotations

import math
import re
from string import Formatter
from typing import Any

from necli.core.ports.settings import SettingsPort
from necli.resources.bundle.locales import EN, RU

DEFAULT_LANGUAGE = "en"
SUPPORTED_LANGS: tuple[str, ...] = ("en", "ru")
LANG_DISPLAY: dict[str, str] = {
    "en": "English",
    "ru": "Русский",
}

# Match a named plural group containing pipe-separated forms inside one brace pair
_PLURAL_RE = re.compile(r"\{(\w+)\|([^{}]*)\}")

_TABLES: dict[str, dict[str, str]] = {
    "en": EN,
    "ru": RU,
}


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


def plural(n: int, *forms: str, language: str = DEFAULT_LANGUAGE) -> str:
    """Select a word form using the supplied language's plural rules"""

    if not forms:
        raise ValueError("plural requires at least one word form")

    return _pick_form(n=n, forms=forms, lang=language)


def _expand_plural(m: re.Match[str], kwargs: dict[str, Any], lang: str) -> str:
    """Expand one localized plural template group"""
    name = m.group(1)

    if name not in kwargs:
        return m.group(0)

    variants = tuple(v.strip() for v in m.group(2).split("|"))
    n = _count_of(value=kwargs[name])
    return f"{n} {_pick_form(n=n, forms=variants, lang=lang)}"


def t(*, key: str, language: str = DEFAULT_LANGUAGE, **kwargs: Any) -> str:
    """Translate and interpolate one key with English and key fallbacks"""
    table = _TABLES.get(language, EN)
    s = table.get(key)

    if s is None:
        s = EN.get(key, key)

    if kwargs and "|" in s:
        s = _PLURAL_RE.sub(
            lambda match: _expand_plural(m=match, kwargs=kwargs, lang=language),
            s,
        )

    if kwargs:
        return Formatter().vformat(format_string=s, args=(), kwargs=kwargs)

    return s


def format_duration(
    seconds: float,
    *,
    language: str = DEFAULT_LANGUAGE,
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
        return f"{round(value * 1000):g}{t(key='time.unit_ms', language=language)}"

    if decimal_seconds and value < 60:
        rounded = round(value, 1)

        if 0 < rounded < 60:
            return f"{rounded:.1f}{t(key='time.unit_s', language=language)}"

    total = max(0, round(value))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    parts: list[str] = []

    if hours:
        parts.append(f"{hours}{t(key='time.unit_h', language=language)}")

    if minutes:
        parts.append(f"{minutes}{t(key='time.unit_m', language=language)}")

    if secs or not parts:
        parts.append(f"{secs}{t(key='time.unit_s', language=language)}")

    return t(key="time.separator", language=language).join(parts)


class Localization:
    """Supply the current persisted language without a global configuration dependency"""

    def __init__(self, *, settings: SettingsPort) -> None:
        """Bind the settings port owned by composition"""
        self._settings = settings

    def get_lang(self) -> str:
        """Read the current supported interface language"""
        language = self._settings.get(key="language", default=DEFAULT_LANGUAGE)

        if language not in SUPPORTED_LANGS:
            return DEFAULT_LANGUAGE

        return language

    def set_lang(self, lang: str) -> None:
        """Persist a supported interface language or the default"""

        if lang not in SUPPORTED_LANGS:
            lang = DEFAULT_LANGUAGE

        self._settings.set_value(key="language", value=lang)

    def t(self, *, key: str, **kwargs: Any) -> str:
        """Translate one key using the current configured language"""
        return t(key=key, language=self.get_lang(), **kwargs)

    def plural(self, n: int, *forms: str) -> str:
        """Select a word form using the current configured language"""
        return plural(n, *forms, language=self.get_lang())

    def format_duration(
        self,
        seconds: float,
        *,
        decimal_seconds: bool = False,
        milliseconds: bool = False,
    ) -> str:
        """Format a duration using the current configured language"""
        return format_duration(
            seconds=seconds,
            language=self.get_lang(),
            decimal_seconds=decimal_seconds,
            milliseconds=milliseconds,
        )
