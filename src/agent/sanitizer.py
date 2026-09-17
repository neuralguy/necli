"""Sanitize assistant text that is displayed or persisted.

Constants:
    _ROLE_LEAK_RE - Matches truncated assistant role prefixes consumed by the streaming parser

Objects:
    logger - Records response-sanitization diagnostics

Functions:
    strip_reasoning_tags - Removes complete and unfinished reasoning blocks from assistant text
    strip_fake_runtime_tool_results - Removes echoed runtime tool-result envelopes from assistant text
    sanitize_response - Removes provider and transport artifacts from assistant text
"""

import re

from config.logger import logger

# Matches a line-start assistant role prefix truncated before an uppercase response character
_ROLE_LEAK_RE = re.compile(
    r"(?m)^[ \t]*(?:assistant|assistan|assista|assist|assis|assi|ass)(?=[A-ZА-ЯЁ])"
)


def strip_reasoning_tags(text: str) -> str:
    """Remove complete and unfinished provider reasoning blocks from assistant text"""
    if "<think>" not in text.lower():
        return text

    # Matches complete opening and closing think tags with their content and trailing whitespace
    result = re.sub(r"<think>.*?</think>\s*", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Matches an opening think tag and all remaining text when its closing tag is absent
    return re.sub(r"<think>.*\Z", "", result, flags=re.DOTALL | re.IGNORECASE)


def strip_fake_runtime_tool_results(text: str) -> str:
    """Remove echoed runtime tool-result envelopes from assistant text"""
    # Matches complete runtime tool-result or summary envelopes and their content
    result = re.sub(
        r"<runtime_tool_results(?:_summary)?\b[\s\S]*?</runtime_tool_results(?:_summary)?>",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # Matches standalone runtime tool-result summary tags with optional self-closing syntax
    return re.sub(
        r"<runtime_tool_results_summary\b[^>]*/?>",
        "",
        result,
        flags=re.IGNORECASE,
    )


def sanitize_response(text: str) -> str:
    """Return assistant prose without provider and transport artifacts"""
    result = strip_reasoning_tags(text=text)
    result = strip_fake_runtime_tool_results(text=result)
    # Matches complete echoed tool result or output elements and their content
    result = re.sub(
        r"<tool_(?:result|output)\b[^>]*>[\s\S]*?</tool_(?:result|output)>",
        "",
        result,
        flags=re.IGNORECASE,
    )
    result = _ROLE_LEAK_RE.sub("", result)
    # Matches opening or closing native tool-call XML elements with optional attributes
    result = re.sub(
        r"</?(?:antml:)?(?:parameter|invoke|function_calls)(?:\s+[^>]*)?>",
        "",
        result,
        flags=re.IGNORECASE,
    )
    # Matches complete SVG presentation elements and their content
    result = re.sub(r"<svg[^>]*>.*?</svg>", "", result, flags=re.DOTALL)
    # Matches opening or closing presentation HTML elements and their attributes
    result = re.sub(
        r"</?(?:div|span|pre|button|code|path|a|img|br|hr|p|ul|ol|li|table|tr|td|th|thead|tbody|h[1-6])[^>]*>",
        "",
        result,
    )

    from agent.stream_parser import _strip_proxy_markers

    result = _strip_proxy_markers(result)
    # Matches any remaining opening or closing query tags
    result = re.sub(r"</?query>", "", result, flags=re.IGNORECASE)
    # Matches three or more consecutive newline characters
    result = re.sub(r"\n{3,}", "\n\n", result)

    final = result.strip()

    if len(text) - len(final) > 50:
        logger.debug(
            f"sanitize_response: removed {len(text) - len(final)} chars "
            f"(from {len(text)} → {len(final)})"
        )

    return final
