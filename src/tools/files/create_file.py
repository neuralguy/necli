"""Create new text files or fully overwrite existing text files

Functions:
    create_file - Writes the validated content to the requested workspace path
"""

from agent.workspace import resolve_path
from config.atomic import atomic_write_text
from config.logger import logger
from tools.runtime.models import ToolCall, ToolResult


def create_file(call: ToolCall) -> ToolResult:
    """Write validated text content to a new or existing workspace file"""
    path_string = call.args["path"]
    content = call.args["content"]
    path = resolve_path(path=path_string)

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        existed = path.exists()

        if existed:
            atomic_write_text(path=path, text=content, encoding="utf-8")
            action = "Overwritten"
        else:
            path.write_text(content, encoding="utf-8")
            action = "Created"

        lines = content.count("\n")
        if content and not content.endswith("\n"):
            lines += 1

        logger.info(f"create_file: {action.lower()} {path_string} with {lines} lines")

        return ToolResult(
            name="create_file",
            status="ok",
            output=f"✓ {action}: {path_string} ({lines} lines)",
            exit_code=0,
            command=call.command,
        )
    except Exception as error:
        logger.opt(exception=True).warning(f"create_file failed for {path_string}: {error}")
        return ToolResult(
            name="create_file",
            status="error",
            output=f"Write error: {error}",
            exit_code=1,
            command=call.command,
        )
