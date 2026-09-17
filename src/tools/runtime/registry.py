"""Register tool handlers and expose execution, availability, and mode policies

Constants:
    PLANNING_TOOLS - Lists tools available in planning mode
    SWARM_TOOLS - Lists tools available in swarm and automatic modes

Objects:
    TOOL_REGISTRY - Maps built-in and dynamically registered MCP tool names to handlers

Functions:
    _run_pre_tool_hooks - Runs pre-execution hooks and returns a blocked result when requested
    _run_post_tool_hooks - Runs post-execution hooks and appends their additional context
    list_tools - Returns all registered tool names in sorted order
    get_disabled_tools - Returns tool names disabled in user settings
    is_tool_enabled - Reports whether a tool is enabled in user settings
    set_tool_enabled - Persists the enabled state of one tool
    list_tool_info - Returns registered tool descriptions and enabled states for the tools menu
    is_tool_allowed - Reports whether a tool call is permitted in the active agent mode
    build_blocked_result - Builds the error result for a disabled or mode-restricted tool
    execute_call - Validates and executes one tool call
"""

from agent.workspace import get_working_dir
from apis.lsp_client import execute_lsp_references
from apis.mcp_client import get_mcp_tool_schemas
from config import READ_ONLY_TOOLS
from config.settings import get, set_value
from hooks import run_hooks
from tools.files.create_file import create_file
from tools.files.docx_tool import docx
from tools.files.grep import execute_grep
from tools.files.patch import patch_file
from tools.files.pptx_tool import pptx
from tools.files.read import read
from tools.memory_tool import memory
from tools.plan import execute_plan
from tools.poll import execute_poll
from tools.runtime.arg_validation import validate_and_normalize
from tools.runtime.execution import execute_tool_call
from tools.runtime.expand_result import execute_expand_tool_result
from tools.runtime.models import ToolCall, ToolResult
from tools.shell import execute_shell
from tools.skill_tool import execute_skill
from tools.web.image_search import execute_image_search
from tools.web.web_fetch import execute_web_fetch
from tools.web.web_search import execute_web_search

TOOL_REGISTRY = {
    "shell": execute_shell,
    "read": read,
    "grep": execute_grep,
    "patch_file": patch_file,
    "create_file": create_file,
    "docx": docx,
    "pptx": pptx,
    "poll": execute_poll,
    "skill": execute_skill,
    "web_search": execute_web_search,
    "web_fetch": execute_web_fetch,
    "image_search": execute_image_search,
    "expand_tool_result": execute_expand_tool_result,
    "memory": memory,
    "plan": execute_plan,
    "lsp_references": execute_lsp_references,
}

PLANNING_TOOLS = READ_ONLY_TOOLS.union({"poll", "skill", "web_search", "web_fetch"})
SWARM_TOOLS = PLANNING_TOOLS.union({"shell", "subagent"})


def _run_pre_tool_hooks(call: ToolCall) -> ToolResult | None:
    """Run pre-execution hooks and return a blocked result when requested"""
    outcome = run_hooks(
        event="PreToolUse",
        payload={"tool_name": call.tool_name, "tool_input": dict(call.args)},
        working_dir=get_working_dir(),
    )
    if not outcome.blocked:
        return None

    return ToolResult(
        name=call.tool_name,
        status="error",
        output=f"⚠︎ {outcome.block_reason or 'Blocked by PreToolUse hook'}",
        exit_code=2,
        command=call.command,
    )


def _run_post_tool_hooks(call: ToolCall, result: ToolResult) -> None:
    """Run post-execution hooks and append their additional context to the result"""
    outcome = run_hooks(
        event="PostToolUse",
        payload={
            "tool_name": call.tool_name,
            "tool_input": dict(call.args),
            "tool_response": {
                "status": result.status,
                "exit_code": result.exit_code,
            },
        },
        working_dir=get_working_dir(),
    )
    if not outcome.context_text:
        return

    separator = "\n\n" if result.output else ""
    result.output = f"{result.output}{separator}[hook] {outcome.context_text}"


def list_tools() -> list[str]:
    """Return all registered tool names in sorted order"""
    return sorted(TOOL_REGISTRY)


def get_disabled_tools() -> set[str]:
    """Return tool names disabled in user settings"""
    return {name for name in get(key="disabled_tools", default=[]) if isinstance(name, str)}


def is_tool_enabled(tool_name: str) -> bool:
    """Report whether a tool is enabled in user settings"""
    if tool_name == "plan":
        return True

    return tool_name not in get_disabled_tools()


def set_tool_enabled(tool_name: str, enabled: bool) -> None:
    """Persist the enabled state of one tool"""
    disabled = get_disabled_tools()
    disabled.discard("plan")

    if enabled:
        disabled.discard(tool_name)
    else:
        disabled.add(tool_name)

    set_value(key="disabled_tools", value=sorted(disabled))


def list_tool_info() -> list[dict[str, object]]:
    """Return registered tool descriptions and enabled states for the tools menu"""
    from apis.tool_schemas import TOOL_SCHEMAS

    descriptions = {
        schema["function"]["name"]: " ".join(
            schema["function"].get("description", "").split()
        ).split(". ", 1)[0]
        for schema in [*TOOL_SCHEMAS, *get_mcp_tool_schemas()]
    }
    return [
        {
            "name": name,
            "description": descriptions.get(name, "External tool"),
            "enabled": is_tool_enabled(tool_name=name),
        }
        for name in sorted(TOOL_REGISTRY)
    ]


def is_tool_allowed(tool_name: str, mode: str, args: dict) -> bool:
    """Report whether a tool call is permitted in the active agent mode"""
    if not is_tool_enabled(tool_name=tool_name):
        return False

    if mode == "agent" or tool_name == "plan":
        return True

    if tool_name == "memory":
        return args.get("action") in {"list", "read"}

    if mode in {"swarm", "auto"}:
        return tool_name in SWARM_TOOLS

    return tool_name in PLANNING_TOOLS


def build_blocked_result(call: ToolCall, mode: str) -> ToolResult:
    """Build the error result for a disabled or mode-restricted tool"""
    if not is_tool_enabled(tool_name=call.tool_name):
        return ToolResult(
            name=call.tool_name,
            status="error",
            output=(
                f"Инструмент '{call.tool_name}' отключён пользователем. Включите его через /tools"
            ),
            exit_code=1,
            command=call.command,
        )

    allowed = SWARM_TOOLS if mode in {"swarm", "auto"} else PLANNING_TOOLS
    allowed = allowed | {"plan"}
    return ToolResult(
        name=call.tool_name,
        status="error",
        output=(
            f"Tool '{call.tool_name}' is not allowed in {mode} mode. "
            f"Only {', '.join(sorted(allowed))} are available"
        ),
        exit_code=1,
        command=call.command,
    )


def execute_call(call: ToolCall) -> ToolResult:
    """Validate and execute one tool call"""
    return execute_tool_call(
        call=call,
        catalog=TOOL_REGISTRY,
        enabled=is_tool_enabled,
        validate=validate_and_normalize,
        run_pre_tool_hooks=_run_pre_tool_hooks,
        run_post_tool_hooks=_run_post_tool_hooks,
    )
