from __future__ import annotations

import json
import re

# Matches an escaped backslash pair, a unicode escape, a valid single-char escape, a lone invalid escape with its char captured, or a truncated unicode marker
_INVALID_ESCAPE_RE = re.compile(r'\\\\|\\u[0-9a-fA-F]{4}|\\["\\/bfnrt]|\\([^"\\/bfnrtu])|\\u')


def _strip_invalid_escape(match: re.Match) -> str:
    """Return the replacement text for one escape token keeping valid escapes intact"""
    invalid_char = match.group(1)

    if invalid_char is not None:
        return invalid_char

    if match.group(0) == "\\u":
        return "u"

    return match.group(0)


def fix_invalid_json_escapes(json_str: str) -> str:
    """Fix invalid JSON escape sequences while preserving valid ones"""
    return _INVALID_ESCAPE_RE.sub(_strip_invalid_escape, json_str)


def loads_lenient(text: str) -> object:
    """Parse JSON preferring raw text and falling back to escape repair"""
    try:
        return json.loads(text)
    except json.JSONDecodeError as raw_error:
        fixed = fix_invalid_json_escapes(text)

        if fixed == text:
            raise raw_error

        try:
            return json.loads(fixed)
        except json.JSONDecodeError:
            raise raw_error from None


def extract_json(text: str) -> object | None:
    """Parse a JSON value from bare or prose-embedded text"""
    text = text.strip()

    if not text:
        return None

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()

    for index, character in enumerate(text):
        if character not in "[{":
            continue

        try:
            value, _ = decoder.raw_decode(s=text[index:])
        except json.JSONDecodeError:
            continue

        return value

    return None
