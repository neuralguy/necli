from __future__ import annotations

import time

try:
    from ddgs import DDGS
except ImportError:  # Optional search backend.
    DDGS = None


from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.tools.runtime.catalog import RegisteredTool

_MAX_RETRIES = 2


def _search_with_retry(query: str, max_results: int) -> list:
    """Search the web and retry transient failures before the final attempt."""
    if DDGS is None:
        raise RuntimeError("web search requires the optional ddgs package")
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
    structured_results = []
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
                structured_results.append(
                    {"query": query, "title": title, "url": result_url, "snippet": snippet}
                )
        all_lines.append("")

    return ToolResult(
        name="web_search",
        status="ok",
        output="\n".join(all_lines).strip(),
        exit_code=0,
        command=f"web_search [{', '.join(queries)}]",
        result_kind="search_results",
        data={"results": structured_results, "matches": len(structured_results)},
        effects=(ResourceEffect(kind="network_read", resource=", ".join(queries)),),
    )


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the network queries for permission review"""
    return PermissionRequest(
        risk=RiskAssessment(level="read_only", facts=("Searches public web indexes",)),
        operation="web_search",
        resources=tuple(call.args["queries"]),
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="web_search",
        description="Search the web",
        input_schema={
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 5,
                    "description": "Search queries",
                },
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "Max results per query, default 5",
                    "default": 5,
                },
            },
            "required": ["queries"],
        },
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode),
            scheduling="parallel_safe",
            stream_phase="inline",
            read_only=True,
            allowed_roles=frozenset({"implementer", "mentor"}),
        ),
        category="network",
        result_kind="search_results",
    ),
    handler=execute_web_search,
    permission_assessor=assess_permission,
)
