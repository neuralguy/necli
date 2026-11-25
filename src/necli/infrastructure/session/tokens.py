from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import TYPE_CHECKING

try:
    import tiktoken
except ImportError:  # Token-counting strategies select this only when required.
    tiktoken = None

if TYPE_CHECKING:
    from tiktoken.core import Encoding

# Text at or below this length is encoded whole. Longer text uses a measured
# tokens-per-char ratio so very large tool outputs do not block the event loop.
_EXACT_TOKEN_CHARS = 8_000

# Maps an exact-count key to its measured token count. The key is the text when
# it fits in memory and a content hash otherwise, so repeated counting of the same
# message reuses the measurement instead of re-encoding it.
_exact_char_cache: dict[tuple[str, str], int] = {}

# Maps an exact-count key and encoding to tokens per char, used to extrapolate
# long variations of the same text without another full encode.
_encoding_char_cache: dict[tuple[str, str], float] = {}


@lru_cache(maxsize=4)
def _get_encoding(encoding_name: str) -> Encoding:
    """Load and cache a required tiktoken encoding"""
    if tiktoken is None:
        raise RuntimeError("token encoding requires the optional tiktoken package")
    return tiktoken.get_encoding(encoding_name=encoding_name)


def _exact_cache_key(text: str) -> str:
    """Return a bounded cache key that identifies a measured text"""
    if len(text) <= _EXACT_TOKEN_CHARS:
        return text
    return hashlib.blake2b(text.encode(encoding="utf-8", errors="replace"), digest_size=8).hexdigest()


def _count_tiktoken_with_ratio(text: str, encoding_name: str) -> int:
    """Count large text from a measured tokens-per-char ratio

    A repeated measurement of the same growing text is reused directly. Otherwise
    a prefix short enough to encode quickly provides the ratio, and the full text
    scales by its length.
    """
    key = (encoding_name, _exact_cache_key(text=text))
    cached = _exact_char_cache.get(key)

    if cached is not None:
        return cached

    ratio_key = key
    ratio = _encoding_char_cache.get(ratio_key)

    if ratio is None:
        encoding = _get_encoding(encoding_name=encoding_name)
        sample = text[: _EXACT_TOKEN_CHARS]
        sample_tokens = len(encoding.encode_ordinary(text=sample))
        ratio = sample_tokens / len(sample)

        if len(_encoding_char_cache) >= 512:
            _encoding_char_cache.clear()

        _encoding_char_cache[ratio_key] = ratio

    total = max(1, int(ratio * len(text)))

    if len(_exact_char_cache) >= 512:
        _exact_char_cache.clear()

    _exact_char_cache[key] = total
    return total


def _is_model_family(model: str, family: str) -> bool:
    """Detect a model family in display names and provider identifiers"""
    return family in model.casefold()


def _count_tiktoken(text: str, encoding_name: str) -> int:
    """Count text with a named tiktoken encoding"""
    if len(text) > _EXACT_TOKEN_CHARS:
        return _count_tiktoken_with_ratio(text=text, encoding_name=encoding_name)

    key = (encoding_name, _exact_cache_key(text=text))
    cached = _exact_char_cache.get(key)

    if cached is not None:
        return cached

    encoding = _get_encoding(encoding_name=encoding_name)
    tokens = len(encoding.encode_ordinary(text=text))

    if len(_exact_char_cache) >= 512:
        _exact_char_cache.clear()

    _exact_char_cache[key] = tokens
    return tokens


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

    # The project deliberately declares tiktoken as an optional dependency.
    # Its absence must not stop an entire agent turn before the API request.
    # These are *estimates*, never a substitute for provider-reported usage.
    if tiktoken is None:
        return _count_gemini_heuristic(text=text)

    return _count_tiktoken(text=text, encoding_name=encoding_name)
