"""Searches DuckDuckGo for multiple queries and formats the results for tool output.

Constants:
    _MAX_RETRIES - Sets the number of retry attempts used by _search_with_retry.

Functions:
    _search_with_retry - Searches DuckDuckGo and retries failed requests.
    execute_web_search - Searches validated queries and formats results for the model.
"""

from __future__ import annotations

import time

from ddgs import DDGS

from config.logger import logger
from tools.runtime.models import ToolCall, ToolResult

_MAX_RETRIES = 2


def _search_with_retry(query: str, max_results: int) -> list:
    """Search the web and retry transient failures before the final attempt."""
    for attempt in range(_MAX_RETRIES):
        try:
            return DDGS().text(query=query, max_results=max_results)
        except Exception:
            time.sleep(attempt + 1)

    return DDGS().text(query=query, max_results=max_results)


def execute_web_search(call: ToolCall) -> ToolResult:
    """Execute one or more web searches and format their results for the model."""
    args = call.args

    queries = [query.strip() for query in args["queries"]]

    max_results = args["max_results"]

    all_lines: list[str] = []
    for qidx, query in enumerate(queries):
        try:
            results = _search_with_retry(query=query, max_results=max_results)
        except Exception as e:
            logger.warning(f"web_search failed | query={query!r} error={e}")
            all_lines.append(f"[Query {qidx + 1}: {query}]")
            all_lines.append(f"  Search failed: {e}")
            all_lines.append("")
            continue

        all_lines.append(f"[Query {qidx + 1}: {query}]")
        if not results:
            all_lines.append("  No results found.")
        else:
            for i, r in enumerate(results):
                title = r.get("title", "")
                result_url = r.get("href", r.get("link", ""))
                snippet = r.get("body", "")
                all_lines.append(f"  [{i}] {title}")
                all_lines.append(f"      {result_url}")
                all_lines.append(f"      {snippet}")
        all_lines.append("")

    return ToolResult(
        name="web_search",
        status="ok",
        output="\n".join(all_lines).strip(),
        exit_code=0,
        command=f"web_search [{', '.join(queries)}]",
    )
