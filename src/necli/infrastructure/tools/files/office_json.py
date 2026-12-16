import json
from pathlib import Path

from necli.application.workspace_context import checked_path, resolve_path
from necli.core.models.effects import ArtifactRef, ResourceEffect
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.configuration.paths import is_protected_path
from necli.infrastructure.documents.office_json import package_to_json
from necli.infrastructure.persistence.atomic import atomic_write_json
from necli.infrastructure.tools.runtime.arg_validation import validate_json_value


def document_json_schema(*, format_name: str, recipe: dict) -> dict:
    """Allow either native creation arguments or the exported package format"""
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            **recipe,
            "format": {"const": format_name},
            "parts": {
                "type": "object",
                "minProperties": 1,
                "additionalProperties": {
                    "anyOf": [
                        {"type": "string"},
                        {
                            "type": "object",
                            "required": ["base64"],
                            "properties": {"base64": {"type": "string"}},
                            "additionalProperties": False,
                        },
                    ],
                },
            },
        },
        "if": {"anyOf": [{"required": ["format"]}, {"required": ["parts"]}]},
        "then": {"required": ["format", "parts"], "properties": dict.fromkeys(recipe, False)},
    }


def load_document_json(*, source: Path, destination: Path, schema: dict) -> dict:
    """Read and validate a creation recipe or package before touching the destination"""
    if source.resolve() == destination.resolve():
        raise ValueError("JSON input and document output must be different files")

    try:
        content = json.loads(s=source.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid JSON in {source}: {error}") from error

    validate_json_value(value=content, schema=schema, label="document JSON")
    return content


def resolve_json_asset(asset: str, *, source: Path) -> Path:
    """Resolve a recipe asset within the directory authorized for companion files"""
    directory = source.resolve().parent
    path = resolve_path(path=str(directory / Path(asset))).resolve()

    if not path.is_relative_to(directory) or is_protected_path(path=path):
        raise ValueError(f"JSON asset must be an unprotected file in {directory}: {asset}")

    return path


def export_document_json(*, call: ToolCall, source: Path, data: bytes) -> ToolResult:
    """Atomically publish a restorable package JSON next to its source document"""
    out = checked_path(path=source.with_suffix(".json"))

    if out.resolve() == source.resolve():
        raise ValueError("Document input and JSON output must be different files")

    effect = "create"

    if out.exists():
        if not call.args.get("overwrite", False):
            raise ValueError(f"file already exists: {out}")

        effect = "modify"

    name = call.tool_name
    atomic_write_json(path=out.resolve(), data=package_to_json(data=data, format_name=name))
    return ToolResult(
        name=name, status="ok", output=f"Exported {source} to {out}", exit_code=0, command=call.command,
        result_kind="office", data={"path": str(out)},
        effects=(
            ResourceEffect(kind="read", resource=str(source), metadata={"resource_type": "filesystem"}),
            ResourceEffect(kind=effect, resource=str(out), metadata={"resource_type": "filesystem"}),
        ),
        artifacts=(ArtifactRef(kind="file", path=str(out)),),
    )
