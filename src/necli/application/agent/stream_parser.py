import re

from necli.application.planning.service import strip_plan_progress
from necli.application.agent.sanitizer import (
    _ROLE_LEAK_RE,
    _strip_proxy_markers,
    strip_fake_runtime_tool_results,
    strip_reasoning_tags,
)


def _clean_display_text(text: str) -> str:
    """Remove transport and runtime artifacts from text rendered during streaming"""
    result = _strip_proxy_markers(text=text)
    result = strip_reasoning_tags(text=result)
    result = strip_fake_runtime_tool_results(text=result)
    result = _ROLE_LEAK_RE.sub(repl="", string=result)
    result = strip_plan_progress(text=result)
    # Matches three or more consecutive newline characters
    return re.sub(pattern=r"\n{3,}", repl="\n\n", string=result).strip()
