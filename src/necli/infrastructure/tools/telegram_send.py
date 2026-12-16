from itertools import groupby
from pathlib import Path
from stat import S_ISREG

from necli.application.workspace_context import checked_path, get_working_dir
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.interaction import FileDeliveryPort
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the files sent to the authorized Telegram chat"""
    return PermissionRequest(
        risk=RiskAssessment(level="tool", facts=("Uploads local files to the authorized Telegram chat",)),
        operation=call.tool_name,
        resources=tuple(file["path"] for file in call.args["files"]),
    )


def create_telegram_send_tool(*, delivery: FileDeliveryPort) -> RegisteredTool:
    """Bind attachment delivery to the current Telegram turn"""
    async def execute(*, call: ToolCall) -> ToolResult:
        """Send consecutive photos as albums and report each file in input order"""
        outcomes = {}
        failed = False
        files = call.args["files"]
        rich_text = call.args.get("rich_text", "")
        groups = groupby(enumerate(files), key=lambda item: item[1]["as"] == "photo")

        for as_photo, group in groups:
            ready = []

            for index, file in group:
                raw_path = file["path"]

                try:
                    path = Path(raw_path).expanduser()

                    if not path.is_absolute():
                        path = Path(get_working_dir()) / path

                    path = checked_path(path=path)

                    if not S_ISREG(path.stat().st_mode):
                        raise ValueError("Not a regular file")
                except (OSError, RuntimeError, ValueError) as error:
                    outcomes[index] = f"Failed {raw_path!r}: {error}"
                    failed = True
                else:
                    ready.append((index, raw_path, path))

            batch_size = 1

            if as_photo:
                batch_size = 10

            for offset in range(0, len(ready), batch_size):
                batch = ready[offset:offset + batch_size]

                try:
                    paths = [path for _, _, path in batch]

                    if rich_text:
                        message_ids = await delivery.send_files(paths=paths, as_photo=as_photo, rich_text=rich_text)
                        rich_text = ""
                    else:
                        message_ids = await delivery.send_files(paths=paths, as_photo=as_photo)
                except (OSError, RuntimeError, ValueError) as error:
                    for index, raw_path, _ in batch:
                        outcomes[index] = f"Failed {raw_path!r}: {error}"

                    failed = True
                else:
                    for (index, raw_path, _), message_id in zip(batch, message_ids, strict=True):
                        outcomes[index] = f"Sent {raw_path!r} (message ID: {message_id})"

        status = "ok"

        if failed:
            status = "error"

        return ToolResult(name=call.tool_name, status=status, output="\n".join(outcomes[index] for index in range(len(files))), exit_code=int(failed), command=call.command)

    return RegisteredTool(
        descriptor=ToolDescriptor(
            name="telegram_send",
            description="Send local files to the current authorized Telegram chat. Use when the user asks for a file or photo to be delivered. Put consecutive photos in the same call to send them as albums. Reports the outcome for each file",
            input_schema={
                "type": "object",
                "properties": {
                    "rich_text": {"type": "string", "maxLength": 4000, "description": "Optional report text for the first successful upload, with files embedded after the text when Rich Messages are available"},
                    "files": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string", "minLength": 1, "description": "Absolute path or path relative to the working directory"},
                                "as": {"type": "string", "enum": ["document", "photo"], "default": "document", "description": "Use photo for an inline image or document to preserve the original file"},
                            },
                            "required": ["path"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["files"],
                "additionalProperties": False,
            },
            policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="after_stream", always_enabled=True),
            category="integration",
        ),
        handler=execute,
        permission_assessor=assess_permission,
        permission_required=False,
        available=delivery.can_send_files,
    )
