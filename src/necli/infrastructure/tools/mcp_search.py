from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.runtime.catalog import RegisteredTool

MCP_SEARCH_NAME = "mcp_search"


@dataclass(frozen=True, slots=True, kw_only=True)
class MCPToolRegistration(RegisteredTool):
    """Associate a remote tool registration with its MCP server metadata"""

    server_id: str
    server_description: str


def _words(*, text: str) -> list[str]:
    """Split case-folded names and descriptions at non-alphanumeric characters"""
    characters = []

    for char in text.casefold():
        if char.isalnum():
            characters.append(char)
        else:
            characters.append(" ")

    return "".join(characters).split()


def ranked_matches(*, tools: Iterable[MCPToolRegistration], query: str, server: str | None) -> list[str]:
    """Find exact names first, then rank keyword matches with a higher weight for names"""
    query = query.strip().casefold()
    query_words = _words(text=query)
    terms = set(query_words)
    matches = []

    for tool in tools:
        if server is not None and tool.server_id != server:
            continue

        descriptor = tool.descriptor
        name = descriptor.name.removeprefix(f"mcp__{tool.server_id}__").casefold()
        name_words = _words(text=name)
        exact = 0

        if query == descriptor.name.casefold():
            exact = 2
        elif query == name or (query_words and query_words == name_words):
            exact = 1

        name_hits = terms.intersection(name_words)
        description_hits = (terms - name_hits).intersection(_words(text=descriptor.description))
        score = 3 * len(name_hits) + len(description_hits)

        if exact or score:
            matches.append((-exact, -score, descriptor.name))

    return [name for _, _, name in sorted(matches)[:5]]


def server_summaries(*, tools: Iterable[MCPToolRegistration]) -> list[str]:
    """Format the tool owners as server IDs with optional short descriptions"""
    servers = {tool.server_id: tool.server_description for tool in tools}
    summaries = []

    for server_id, description in sorted(servers.items()):
        description = " ".join(description.split()).split(". ", 1)[0]

        if len(description) > 180:
            description = f"{description[:180].rstrip()}…"

        if description:
            summaries.append(f"{server_id}: {description}")
        else:
            summaries.append(server_id)

    return summaries


def _assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe a lookup of local tool metadata"""
    return PermissionRequest(risk=RiskAssessment(level="read_only"), operation=call.tool_name, parameters=call.args)


def create_mcp_search_tool(*, handler: Callable[..., Awaitable[ToolResult]]) -> RegisteredTool:
    """Bind MCP discovery to the active turn catalog"""
    return RegisteredTool(
        descriptor=ToolDescriptor(
            name=MCP_SEARCH_NAME,
            description="Find an MCP tool before calling it. Matches are available as native tools starting with the next model request",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Exact tool name or short English keywords"},
                    "server": {"type": "string", "description": "Exact server ID to search"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            nonblank_arguments=("query", "server"),
            policy=ToolPolicy(
                allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM}), scheduling="serial",
                stream_phase="inline", read_only=True, always_enabled=True,
            ),
            category="mcp",
        ),
        handler=handler,
        permission_assessor=_assess_permission,
        permission_required=False,
        requires_unrestricted_filesystem=True,
    )
