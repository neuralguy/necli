"""Estimate token counts locally for supported and custom model identifiers

Functions:
    _get_encoding: Loads and caches a required tiktoken encoding
    _is_model_family: Detects a model family in display names and provider identifiers
    _count_tiktoken: Counts text with a named tiktoken encoding
    _count_gemini_heuristic: Estimates Gemini SentencePiece tokens by character class
    count_tokens: Selects the appropriate local token-counting strategy
"""

from __future__ import annotations

from functools import lru_cache

import tiktoken
from tiktoken.core import Encoding


@lru_cache(maxsize=4)
def _get_encoding(encoding_name: str) -> Encoding:
    """Load and cache a required tiktoken encoding"""
    return tiktoken.get_encoding(encoding_name=encoding_name)


def _is_model_family(model: str, family: str) -> bool:
    """Detect a model family in display names and provider identifiers"""
    return family in model.casefold()


def _count_tiktoken(text: str, encoding_name: str) -> int:
    """Count text with a named tiktoken encoding"""
    encoding = _get_encoding(encoding_name=encoding_name)
    return len(encoding.encode(text=text))


def _count_gemini_heuristic(text: str) -> int:
    """Estimate Gemini SentencePiece tokens by character class"""
    tokens = 0.0

    for character in text:
        codepoint = ord(character)

        if codepoint <= 127:
            if character.isdigit():
                tokens += 0.7
            elif character.isspace():
                tokens += 0.1
            else:
                tokens += 0.25
        elif 0x0400 <= codepoint <= 0x04FF:
            tokens += 0.6
        elif 0x4E00 <= codepoint <= 0x9FFF:
            tokens += 0.7
        else:
            tokens += 0.5

    return max(1, int(tokens))


def count_tokens(text: str, model: str = "") -> int:
    """Count tokens using Gemini heuristics or the nearest local BPE encoding"""

    if not text:
        return 0

    if _is_model_family(model=model, family="gemini"):
        return _count_gemini_heuristic(text=text)

    encoding_name = "o200k_base"

    if _is_model_family(model=model, family="claude"):
        encoding_name = "cl100k_base"

    return _count_tiktoken(text=text, encoding_name=encoding_name)
