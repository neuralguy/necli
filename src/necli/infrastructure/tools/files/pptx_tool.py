from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict
from functools import partial
from io import BytesIO
from pathlib import Path
from typing import Any

from necli.application.workspace_context import checked_path, get_working_dir, resolve_path
from necli.core.models.effects import ArtifactRef, ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import is_protected_path
from necli.infrastructure.documents.office_json import package_from_json
from necli.infrastructure.documents.pptx.api import (
    Element,
    PptxDocument,
    apply_operations,
    build_render_slide,
    render_png,
    render_svg,
)
from necli.infrastructure.documents.pptx.archive import PackageArchive, resolve_target
from necli.infrastructure.documents.pptx.notes import read_notes
from necli.infrastructure.documents.pptx.operation_schema import OPERATION_SCHEMA
from necli.infrastructure.documents.pptx.parser import parse_deck
from necli.infrastructure.documents.pptx.pdf import export_pdf
from necli.infrastructure.persistence.atomic import atomic_write_bytes
from necli.infrastructure.tools.files.office_json import (
    document_json_schema,
    export_document_json,
    load_document_json,
    resolve_json_asset,
)
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def _elements(elements: list[Element], parent_id: str | None = None) -> Iterator[tuple[Element, str | None]]:
    """Walk elements in drawing order with their enclosing group identifiers"""
    for element in elements:
        yield element, parent_id
        yield from _elements(elements=element.children, parent_id=element.id)


def _text(element: Element) -> str:
    """Extract a compact text preview for a drawing or table"""
    if element.text is not None:
        return " / ".join("".join(run.text for run in paragraph.runs) for paragraph in element.text.paragraphs)

    rows = []
    for row in element.rows:
        cells = []
        for cell in row:
            body = cell["text"]
            value = ""
            if body is not None:
                value = " ".join("".join(run.text for run in paragraph.runs) for paragraph in body.paragraphs)

            cells.append(value)

        rows.append(" | ".join(cells))

    return " / ".join(rows)


def read_pptx_compact(path: Path) -> str:
    """Return the paginatable slide outline and current editable element identifiers"""
    document = PptxDocument.open_bytes(data=path.read_bytes())
    size = document.deck.size
    lines = [f"[PPTX slides: {len(document.deck.slides)}; size={size.cx}x{size.cy} EMU]"]
    for index, slide in enumerate(document.deck.slides):
        elements = list(_elements(elements=slide.elements))
        visibility = ""
        if slide.hidden:
            visibility = " (hidden)"

        name = ""
        if slide.name:
            name = f" | {' '.join(slide.name.split())}"

        lines.append(f"slide {index}{visibility} | {len(elements)} elements{name}")
        for element, parent_id in elements:
            parent = ""
            if parent_id is not None:
                parent = f" parent={parent_id}"

            rect = element.transform.offset
            preview = " ".join((_text(element=element) or element.name or "").split())
            lines.append(f"  {element.id} {element.type}{parent} @{rect.x},{rect.y} {rect.cx}x{rect.cy} | {preview[:280]}")

    return "\n".join(lines)


def _inspection(document: PptxDocument, slide_index: int | None, include_raw: bool) -> dict[str, Any]:
    """Return presentation metadata or the structured content of a selected slide"""
    payload: dict[str, Any] = {"slideCount": len(document.deck.slides), "slideSizeEmu": asdict(obj=document.deck.size)}
    if slide_index is None:
        payload["layouts"] = document.archive.slide_layouts()
        return payload

    slide = document.slide(index=slide_index)
    relations = document.archive.read_rels(part_path=slide.path)
    slide_indices = {item.path: index for index, item in enumerate(document.deck.slides)}
    elements = []
    for element, parent_id in _elements(elements=slide.elements):
        item: dict[str, Any] = {
            "id": element.id, "type": element.type, "name": element.name, "parentId": parent_id,
            "transform": asdict(obj=element.transform), "fill": element.fill, "stroke": element.stroke,
        }
        if element.text is not None:
            item["text"] = asdict(obj=element.text)

        if element.type == "table":
            rows = []
            for row in element.rows:
                cells = []
                for cell in row:
                    body = cell["text"]
                    if body is not None:
                        body = asdict(obj=body)

                    cells.append({**cell, "text": body})

                rows.append(cells)

            item["table"] = {"col_widths": element.col_widths, "row_heights": element.row_heights, "rows": rows}
        elif element.type == "picture":
            item["picture"] = {"media_ref": element.media_ref, "src_rect": element.src_rect, "opacity": element.opacity}
        elif element.type == "chart":
            item["chart"] = element.chart
        elif element.type == "connector":
            item["connector"] = {"geometry": element.preset_geometry, **element.connections}
        elif element.preset_geometry:
            item["shape"] = element.preset_geometry

        if element.descr is not None:
            item["altText"] = element.descr

        link = relations.get(element.hyperlink_r_id)
        if link is not None:
            if link.target_mode == "External":
                item["hyperlink"] = {"url": link.target}
            elif link.type.endswith("/slide"):
                item["hyperlink"] = {"target_slide": slide_indices.get(resolve_target(base_part=slide.path, target=link.target))}

        if include_raw:
            item["originalXml"] = element.anchor.original_xml

        elements.append(item)

    payload["slide"] = {
        "index": slide_index, "hidden": slide.hidden, "background": slide.background, "elements": elements,
        "name": slide.name, "transition": slide.transition,
        "layout": document.archive.related_part(part_path=slide.path, kind="slideLayout"),
        "speakerNotes": read_notes(archive=document.archive, slide_path=slide.path),
    }
    return payload


def _file_path(path: str, suffix: str) -> Path:
    """Resolve an Office or preview path, adding its suffix if omitted"""
    target = resolve_path(path=path, extensions=(suffix,))
    if not Path(path).suffix and target.suffix.lower() != suffix:
        target = checked_path(path=target.with_suffix(suffix))

    return target


def _write_result(call: ToolCall, path: Path, data: bytes, message: str) -> ToolResult:
    """Publish a complete file and report its filesystem effect"""
    effect = "create"
    if path.exists():
        if not call.args.get("overwrite", True):
            raise ValueError(f"file already exists: {path}")

        effect = "modify"

    atomic_write_bytes(path=path.resolve(), data=data)
    return ToolResult(
        name="pptx", status="ok", output=message, exit_code=0, command=call.command,
        result_kind="office", data={"path": str(path)},
        effects=(ResourceEffect(kind=effect, resource=str(path), metadata={"resource_type": "filesystem"}),),
        artifacts=(ArtifactRef(kind="office", path=str(path)),),
    )


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Classify the resolved input, image and output paths before filesystem access"""
    args = call.args
    action = args["action"]
    path = _file_path(path=args["path"], suffix=".pptx")
    paths = [path]

    if "jsonPath" in args:
        source = resolve_path(path=args["jsonPath"], extensions=(".json",))
        paths.extend((source, source.resolve().parent))

    if action == "export_json":
        paths.append(checked_path(path=path.with_suffix(".json")))

    for operation in args.get("ops", []):
        if operation["op"] in {"add_picture", "replace_picture"} and "image_path" in operation:
            paths.append(resolve_path(path=operation["image_path"]))

    risk = "read_only"
    if "out" in args:
        suffix = ".pptx"
        if action == "render":
            suffix = f".{args['format']}"

        paths.append(_file_path(path=args["out"], suffix=suffix))

    if action in {"create", "edit", "export_json"} or (action == "render" and "out" in args):
        risk = "tool"
        workspace = Path(get_working_dir()).resolve()
        for path in paths:
            resolved = path.resolve()
            if not resolved.is_relative_to(workspace) or is_protected_path(path=str(resolved)):
                risk = "destructive"
                break

    return PermissionRequest(
        risk=RiskAssessment(level=risk, facts=(f"PPTX action: {action}",)),
        operation="pptx", resources=tuple(str(path) for path in paths), parameters={"action": action},
    )


def pptx(call: ToolCall) -> ToolResult:
    """Create, inspect, edit, render, validate or export one presentation"""
    args = call.args
    action = args["action"]
    resolve_image = resolve_path

    try:
        path = _file_path(path=args["path"], suffix=".pptx")
        if path.suffix.lower() != ".pptx":
            raise ValueError(f"Expected a .pptx path: {args['path']}")

        if action == "create":
            if "jsonPath" in args:
                source = resolve_path(path=args["jsonPath"], extensions=(".json",))
                args = load_document_json(source=source, destination=path, schema=_PPTX_JSON_SCHEMA)

                if "parts" in args:
                    data = package_from_json(parts=args["parts"])
                    document = PptxDocument.open_bytes(data=data)
                    return _write_result(
                        call=call, path=path, data=data, message=json.dumps(obj={
                            "path": str(path), "slideCount": len(document.deck.slides), "operations": [],
                        }, ensure_ascii=False),
                    )

                resolve_image = partial(resolve_json_asset, source=source)

            if "size" in args:
                document = PptxDocument.create_blank(width_emu=args["size"]["cx"], height_emu=args["size"]["cy"])
            else:
                document = PptxDocument.create_blank()
        elif action == "validate":
            archive = PackageArchive.open(data=path.read_bytes())
            missing = archive.missing_parts()
            count = 0
            if not missing:
                count = len(parse_deck(archive=archive).slides)
            elif "ppt/presentation.xml" not in missing and "ppt/_rels/presentation.xml.rels" not in missing:
                _, slides = archive.read_presentation()
                count = len(slides)

            theme_errors = archive.invalid_theme_styles()
            payload = {"ok": not missing and not theme_errors, "missingParts": missing, "slideCount": count}
            if theme_errors:
                payload["themeErrors"] = theme_errors
        elif action == "export_json":
            data = path.read_bytes()
            PptxDocument.open_bytes(data=data)
            return export_document_json(call=call, source=path, data=data)
        elif action == "render" and args["format"] == "pdf":
            out = _file_path(path=args["out"], suffix=".pdf")
            if out.suffix.lower() != ".pdf":
                raise ValueError(f"Expected a .pdf path: {args['out']}")

            if out.resolve() == path.resolve():
                raise ValueError("PDF output must not resolve to the source presentation")

            return _write_result(call=call, path=out, data=export_pdf(data=path.read_bytes()), message=f"Exported presentation to {out}")
        else:
            document = PptxDocument.open_bytes(data=path.read_bytes())

        if action in {"create", "edit"}:
            operations = apply_operations(
                document=document, operations=args.get("ops", []), atomic=False, resolve_image=resolve_image,
            )
            if "out" in args:
                path = _file_path(path=args["out"], suffix=".pptx")
                if path.suffix.lower() != ".pptx":
                    raise ValueError(f"Expected a .pptx path: {args['out']}")

            results = [{key: value for key, value in operation.items() if key != "path"} for operation in operations]
            return _write_result(
                call=call, path=path, data=document.to_bytes(),
                message=json.dumps(obj={"path": str(path), "slideCount": len(document.deck.slides), "operations": results}, ensure_ascii=False),
            )

        if action == "inspect":
            payload = _inspection(document=document, slide_index=args.get("slide"), include_raw=args["includeRaw"])
        elif action == "render":
            render_args = {"document": document, "slide_index": args.get("slide", 0), "fit_width_px": args["width"]}
            output_format = args["format"]
            if output_format == "json":
                payload = build_render_slide(**render_args)
            elif output_format == "svg":
                data = render_svg(**render_args).encode(encoding="utf-8")
            else:
                buffer = BytesIO()
                render_png(output_path=buffer, **render_args)
                data = buffer.getvalue()

            if "out" in args:
                out = _file_path(path=args["out"], suffix=f".{output_format}")
                if out.suffix.lower() != f".{output_format}":
                    raise ValueError(f"Expected a .{output_format} path: {args['out']}")

                if output_format == "json":
                    data = json.dumps(obj=payload, ensure_ascii=False).encode(encoding="utf-8")

                return _write_result(call=call, path=out, data=data, message=f"Rendered slide {render_args['slide_index']} to {out}")

        return ToolResult(
            name="pptx", status="ok", output=json.dumps(obj=payload, ensure_ascii=False), exit_code=0,
            command=call.command, result_kind="office", data={"path": str(path)},
            effects=(ResourceEffect(kind="read", resource=str(path), metadata={"resource_type": "filesystem"}),),
        )
    except Exception as error:
        logger.opt(exception=True).warning(f"pptx tool failed: {error}")
        return ToolResult(name="pptx", status="error", output=f"PPTX error: {error}", exit_code=1, command=call.command, result_kind="office")


_MODEL_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["create", "edit", "inspect", "render", "validate", "export_json"]},
        "path": {"type": "string"}, "out": {"type": "string"}, "jsonPath": {"type": "string"},
        "ops": {"type": "array", "items": {"type": "object"}},
        "slide": {"type": "integer"}, "size": {"type": "object"},
        "format": {"type": "string", "enum": ["svg", "png", "json", "pdf"], "default": "svg"},
        "width": {"type": "integer", "default": 1280},
        "includeRaw": {"type": "boolean", "default": False},
        "overwrite": {"type": "boolean"},
    },
    "required": ["action", "path"],
    "additionalProperties": False,
}

_PPTX_JSON_FIELDS = {
    "ops": {"type": "array", "items": OPERATION_SCHEMA},
    "size": {
        "type": "object", "required": ["cx", "cy"], "additionalProperties": False,
        "properties": {axis: {"type": "integer", "minimum": 1} for axis in ("cx", "cy")},
    },
}
_PPTX_JSON_SCHEMA = document_json_schema(format_name="pptx", recipe=_PPTX_JSON_FIELDS)

TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="pptx",
        description="Create, edit, inspect, render, validate, or export PPTX to JSON. Load the pptx-mastery skill for syntax and examples",
        model_input_schema=_MODEL_SCHEMA,
        input_schema={
            **_MODEL_SCHEMA,
            "properties": {
                **_MODEL_SCHEMA["properties"],
                **_PPTX_JSON_FIELDS,
                "slide": {"type": "integer", "minimum": 0},
                "width": {**_MODEL_SCHEMA["properties"]["width"], "minimum": 1, "maximum": 4096},
            },
            "allOf": [
                {"if": {"properties": {"action": {"const": "edit"}}}, "then": {"required": ["ops"], "properties": {"ops": {"minItems": 1}}}},
                {"if": {"properties": {"action": {"const": "render"}, "format": {"enum": ["svg", "png", "pdf"]}}}, "then": {"required": ["out"]}},
                {"if": {"required": ["format"], "properties": {"action": {"const": "render"}, "format": {"const": "pdf"}}}, "then": {"properties": {"slide": False}}},
                {"if": {"properties": {"action": {"enum": ["inspect", "render", "validate", "export_json"]}}}, "then": {"properties": {"ops": False}}},
                {"if": {"properties": {"action": {"enum": ["create", "inspect", "validate", "export_json"]}}}, "then": {"properties": {"out": False}}},
                {"if": {"required": ["jsonPath"]}, "then": {"properties": {
                    "action": {"const": "create"}, "ops": False, "size": False,
                }}},
            ],
        },
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM}), scheduling="serial", stream_phase="inline", allowed_roles=frozenset({"implement"}), streamed_write_capable=True),
        category="files", result_kind="office", nonblank_arguments=("path", "out", "jsonPath"),
    ),
    handler=pptx, permission_assessor=assess_permission,
)
