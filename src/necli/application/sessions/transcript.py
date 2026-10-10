import json
from pathlib import Path

from necli.core.models.effects import ArtifactRef, ResourceEffect, ToolMetrics
from necli.core.models.tools import ToolCall, ToolResult


def serialize_tool_call(*, call: ToolCall) -> dict:
    """Capture a tool invocation"""
    return {
        "id": call.id,
        "command": call.command,
        "tool_name": call.tool_name,
        "args": dict(call.args),
    }


def deserialize_tool_call(d: dict) -> ToolCall:
    """Restore a tool invocation"""
    return ToolCall(
        id=d.get("id", ""),
        command=d.get("command", ""),
        tool_name=d.get("tool_name", ""),
        args=dict(d.get("args") or {}),
    )


def serialize_tool_result(*, result: ToolResult) -> dict:
    """Capture structured execution metadata"""
    output = result.to_dict()
    output.update(
        elapsed=result.elapsed,
        full_content=result.full_content,
        fatal=result.fatal,
        source_call_id=result.source_call_id,
        result_kind=result.result_kind,
        data=dict(result.data),
        effects=[
            {
                "kind": effect.kind,
                "resource": effect.resource,
                "start": effect.start,
                "end": effect.end,
                "metadata": dict(effect.metadata),
            }
            for effect in result.effects
        ],
        artifacts=[
            {"kind": artifact.kind, "path": artifact.path, "summary": artifact.summary}
            for artifact in result.artifacts
        ],
        metrics={"elapsed": result.metrics.elapsed, "retries": result.metrics.retries},
    )

    if result.line_starts is not None:
        output["line_starts"] = list(result.line_starts)

    if result.patch_changes is not None:
        output["patch_changes"] = [dict(change) for change in result.patch_changes]

    if result.image_path is not None:
        output["image_path"] = str(result.image_path)

    if result.image_paths:
        output["image_paths"] = [str(path) for path in result.image_paths]

    return output


def deserialize_tool_result(d: dict) -> ToolResult:
    """Restore structured execution metadata"""
    record = d.get("execution_record")

    if isinstance(record, dict):
        d = record["result"]

    result = ToolResult(
        name=d.get("name", "unknown"),
        status=d.get("status", "ok"),
        output=d.get("output", ""),
        exit_code=int(d.get("exit_code") or 0),
        command=d.get("command", ""),
        elapsed=float(d.get("elapsed") or 0),
        full_content=bool(d.get("full_content", False)),
        fatal=bool(d.get("fatal", False)),
        source_call_id=d.get("source_call_id", ""),
        result_kind=d.get("result_kind", "text"),
        data=d.get("data", {}),
        effects=tuple(ResourceEffect(**effect) for effect in d.get("effects", [])),
        artifacts=tuple(ArtifactRef(**artifact) for artifact in d.get("artifacts", [])),
        metrics=ToolMetrics(**d.get("metrics", {})),
    )

    if d.get("image_path"):
        result.image_path = Path(d["image_path"])

    if d.get("image_paths"):
        result.image_paths = [Path(path) for path in d["image_paths"]]

    if d.get("line_starts") is not None:
        result.line_starts = [int(value) for value in d["line_starts"]]

    if isinstance(d.get("patch_changes"), list):
        result.patch_changes = [
            dict(change) for change in d["patch_changes"] if isinstance(change, dict)
        ]

    return result


def message_tool_calls(*, message) -> list[ToolCall]:
    """Restore canonical calls or legacy native call JSON"""
    if message.tool_calls:
        calls = []

        for call in message.tool_calls:
            command = call["name"]

            if command == "shell":
                command = str(call.get("args", {}).get("command") or command)

            calls.append(
                ToolCall(
                    id=call.get("id", ""),
                    command=command,
                    tool_name=call["name"],
                    args=call.get("args", {}),
                )
            )

        return calls

    return parse_tool_calls_json(content=message.content)


def parse_tool_calls_json(content: str) -> list[ToolCall]:
    """Read legacy native call JSON"""
    try:
        data = json.loads(s=content)
    except json.JSONDecodeError:
        return []

    if not isinstance(data, list):
        return []

    calls = []

    for item in data:
        if not isinstance(item, dict):
            continue

        name = str(item.get("name") or "shell")
        args = item.get("args")

        if not isinstance(args, dict):
            args = {}

        command = name

        if name == "shell":
            command = str(args.get("command") or name)
        calls.append(
            ToolCall(id=str(item.get("id") or ""), command=command, tool_name=name, args=args)
        )

    return calls


def parse_tool_results(text: str) -> list[ToolResult]:
    """Read legacy textual results"""
    segments = []
    current = []

    for line in text.split("\n"):
        if line.startswith("$ ") and current:
            segments.append("\n".join(current))
            current = []

        current.append(line)

    if current:
        segments.append("\n".join(current))

    results = []

    for segment in segments:
        segment = segment.strip()

        if not segment:
            continue

        first, _, output = segment.partition("\n")
        command = first.removeprefix("$ ")
        exit_code = 0
        prefix, marker, suffix = command.rpartition(" [exit ")

        if marker and suffix.endswith("]"):
            try:
                exit_code = int(suffix[:-1])
                command = prefix
            except ValueError:
                pass

        words = command.split(maxsplit=1)
        name = "shell"

        if words and words[0] in {
            "shell",
            "read",
            "grep",
            "patch_file",
            "create_file",
            "docx",
            "pptx",
            "poll",
            "skill",
            "subagent",
            "web_search",
            "web_fetch",
            "image_search",
            "expand_tool_result",
            "memory",
            "lsp_references",
        }:
            name = words[0]

        status = "ok"

        if exit_code:
            status = "error"

        results.append(
            ToolResult(
                name=name,
                status=status,
                output=output.strip("\n"),
                command=command,
                exit_code=exit_code,
            )
        )

    return results


def pair_tool_results(
    *, pending_calls: list[ToolCall], results: list[ToolResult]
) -> list[tuple[ToolCall, ToolResult]]:
    """Match results by source identity before legacy order"""
    pairs = []

    for result in results:
        call = None

        if result.source_call_id:
            for index, candidate in enumerate(pending_calls):
                if candidate.id == result.source_call_id:
                    call = pending_calls.pop(index)
                    break

        elif pending_calls:
            call = pending_calls.pop(0)

        if call is None:
            call = ToolCall(
                id=result.source_call_id,
                command=result.command or result.name,
                tool_name=result.name,
            )

        pairs.append((call, result))

    return pairs
