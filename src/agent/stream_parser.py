"""Cleans native-tool streaming text before it reaches the terminal.

Constants:
    _PROXY_RESUME_RE - Matches proxy continuation markers removed from streamed text
    _PROXY_PREAMBLE_RE - Matches date preambles inserted by proxy streams
    _PROXY_QUERY_TAG_RE - Matches line-bound query wrapper tags inserted by proxy streams

Functions:
    _strip_proxy_markers - Removes continuation markers and proxy wrappers from text
    _clean_display_text - Removes non-display artifacts from streamed model text
"""

import re

from agent.planner import strip_plan_progress
from agent.sanitizer import (
    _ROLE_LEAK_RE,
    strip_fake_runtime_tool_results,
    strip_reasoning_tags,
)

# Matches an optional word prefix followed by the `*resume*` continuation marker and trailing whitespace
_PROXY_RESUME_RE = re.compile(pattern=r"\w*\*resume\*\s*", flags=re.IGNORECASE)
# Matches a line-start date preamble with an optional bracketed `user` label
_PROXY_PREAMBLE_RE = re.compile(
    pattern=r"^[ \t]*(?:\[?user\]?)?[ \t]*current date:[^\n]*\n?",
    flags=re.IGNORECASE | re.MULTILINE,
)
# Matches a line-start opening or closing query tag with surrounding whitespace
_PROXY_QUERY_TAG_RE = re.compile(
    pattern=r"^[ \t]*</?query>[ \t]*\n?",
    flags=re.IGNORECASE | re.MULTILINE,
)


def _strip_proxy_markers(text: str) -> str:
    """Remove continuation markers and wrappers inserted by proxy streams"""
    result = _PROXY_RESUME_RE.sub(repl="", string=text)
    result = _PROXY_PREAMBLE_RE.sub(repl="", string=result)
    return _PROXY_QUERY_TAG_RE.sub(repl="", string=result)


def _clean_display_text(text: str) -> str:
    """Remove transport and runtime artifacts from text rendered during streaming"""
    result = _strip_proxy_markers(text=text)
    result = strip_reasoning_tags(text=result)
    result = strip_fake_runtime_tool_results(text=result)
    result = _ROLE_LEAK_RE.sub(repl="", string=result)
    result = strip_plan_progress(text=result)
    # Matches three or more consecutive newline characters
    return re.sub(pattern=r"\n{3,}", repl="\n\n", string=result).strip()
