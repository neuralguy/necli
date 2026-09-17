"""Extract JSON values from model response text

Functions:
    extract_json: Parses a JSON value from bare or prose-embedded text
"""

from __future__ import annotations

import json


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
