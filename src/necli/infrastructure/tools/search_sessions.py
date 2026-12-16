from dataclasses import asdict
from datetime import date, datetime

from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.session import SessionRepository
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def _date_range_error(*, args: dict) -> str | None:
    """Reject reversed calendar bounds after both dates have passed format validation"""
    start = args.get("date_from")
    end = args.get("date_to")

    if start is not None and end is not None and start > end:
        return "date_from must not be later than date_to"

    return None


class SearchSessionsTool:
    """Search persisted conversations through an explicitly supplied repository"""

    def __init__(self, *, repository: SessionRepository) -> None:
        """Store the archive repository"""
        self.repository = repository

    def execute(self, *, call: ToolCall, exclude_session_id: str) -> ToolResult:
        """Return dated excerpts from prior sessions without changing their archives"""
        date_from = None
        date_to = None

        if "date_from" in call.args:
            date_from = date.fromisoformat(call.args["date_from"])

        if "date_to" in call.args:
            date_to = date.fromisoformat(call.args["date_to"])

        try:
            result = self.repository.search(
                query=call.args["query"], exclude_session_id=exclude_session_id,
                date_from=date_from, date_to=date_to,
                limit=call.args["limit"], offset=call.args["offset"],
            )
        except OSError as error:
            return ToolResult(
                name=call.tool_name, status="error", exit_code=1, command=call.command,
                output=f"Session search failed: {type(error).__name__}: {error}",
            )

        lines = [f"Found {len(result.matches)} matching messages"]

        for match in result.matches:
            lines.extend([
                f"\nSession: {match.session_id} | {match.title}",
                f"Directory: {match.working_dir}",
                f"Message: {match.message_id} | {match.role} | {datetime.fromtimestamp(match.timestamp).isoformat(sep=' ', timespec='seconds')}",
                f"Archive: {match.history_path}",
                match.snippet,
            ])

        if result.has_more:
            lines.append(f"\nMore results available with offset={call.args['offset'] + len(result.matches)}")

        for warning in result.warnings:
            lines.append(f"\nWarning: {warning}")

        return ToolResult(
            name=call.tool_name, status="ok", command=call.command, output="\n".join(lines),
            result_kind="search_results",
            data={
                "results": [asdict(obj=match) for match in result.matches],
                "has_more": result.has_more, "warnings": list(result.warnings),
            },
            effects=(ResourceEffect(kind="read", resource="session archives"),),
        )


def execute_unbound(*, call: ToolCall) -> ToolResult:
    """Reject execution without a composed archive repository"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires an injected session repository")


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe local read-only session search"""
    return PermissionRequest(risk=RiskAssessment(level="read_only"), operation=call.tool_name)


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="search_sessions",
        description=(
            "Search past saved sessions across all projects for literal text without case sensitivity. "
            "query must contain non-whitespace search text, never use a space to browse a date range. "
            "Searches user and assistant messages, including archived messages after compression, "
            "but excludes the current session. Optional date_from and date_to are inclusive local "
            "calendar dates of messages, formatted YYYY-MM-DD. Results are newest first and include "
            "excerpts and history.json paths for further reading. Maintains a local search index. "
            "Does not modify archives"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "date_from": {"type": "string", "format": "date"},
                "date_to": {"type": "string", "format": "date"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "offset": {"type": "integer", "minimum": 0, "maximum": 100000, "default": 0},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode), scheduling="parallel_safe",
            stream_phase="inline", read_only=True,
        ),
        category="search",
        nonblank_arguments=("query",),
        argument_error=_date_range_error,
    ),
    handler=execute_unbound,
    permission_assessor=assess_permission,
    permission_required=False,
    requires_unrestricted_filesystem=True,
)
