from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from necli.application.workspace_context import get_working_dir, resolve_path
from necli.core.models.effects import ArtifactRef, ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.documents.pptx.api import (
    Element,
    PptxDocument,
    PptxError,
    apply_operations,
    build_render_slide,
    render_png,
    render_svg,
)
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def _pptx_operation_schema() -> dict[str, Any]:
    """Return the provider schema for every supported presentation operation"""
    transform = {
        "type": "object",
        "properties": {
            "x": {"type": "integer"},
            "y": {"type": "integer"},
            "cx": {"type": "integer"},
            "cy": {"type": "integer"},
            "rot": {"type": "integer"},
            "flip_h": {"type": "boolean"},
            "flip_v": {"type": "boolean"},
        },
    }
    fill = {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": ["none", "solid", "gradient", "pattern"]},
            "color": {"type": "string"},
            "angle": {"type": "number"},
            "path": {"type": "string"},
            "preset": {"type": "string"},
            "fg": {"type": "string"},
            "bg": {"type": "string"},
            "stops": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "pos": {"type": "number"},
                        "color": {"type": "string"},
                    },
                    "required": ["pos", "color"],
                },
            },
        },
    }
    stroke = {
        "type": "object",
        "properties": {
            "width": {"type": "integer"},
            "fill": fill,
            "cap": {"type": "string"},
            "dash": {"type": "string"},
            "head_end": {
                "type": "object",
                "properties": {
                    "type": {"type": "string"},
                    "w": {"type": "string"},
                    "len": {"type": "string"},
                },
            },
            "tail_end": {
                "type": "object",
                "properties": {
                    "type": {"type": "string"},
                    "w": {"type": "string"},
                    "len": {"type": "string"},
                },
            },
        },
    }
    font_patch = {
        "type": "object",
        "properties": {
            "font_size": {"type": "number"},
            "font_family": {"type": "string"},
            "color": {"type": "string"},
            "bold": {"type": "boolean"},
            "italic": {"type": "boolean"},
            "underline": {"type": "boolean"},
            "strike": {"type": "boolean"},
            "align": {"type": "string", "enum": ["left", "center", "right", "justify"]},
        },
    }
    paragraph_patch = {
        "type": "object",
        "properties": {
            "align": {"type": "string", "enum": ["left", "center", "right", "justify"]},
            "level": {"type": "integer"},
            "line_height": {"type": "number"},
            "line_exact": {"type": "number"},
            "space_before": {"type": "number"},
            "space_after": {"type": "number"},
            "mar_l": {"type": "integer"},
            "indent": {"type": "integer"},
        },
    }
    patch = {
        "type": "object",
        "properties": {
            **transform["properties"],
            **font_patch["properties"],
            **paragraph_patch["properties"],
        },
        "description": "Transform, font, or paragraph fields appropriate for op.",
    }
    return {
        "type": "object",
        "properties": {
            "op": {
                "type": "string",
                "enum": [
                    "add_shape",
                    "add_text",
                    "add_picture",
                    "add_table",
                    "set_text",
                    "replace_all",
                    "transform",
                    "set_transform",
                    "set_fill",
                    "set_stroke",
                    "set_font",
                    "set_paragraph_format",
                    "edit_table_cell",
                    "delete_element",
                    "group",
                    "ungroup",
                    "set_picture_crop",
                    "set_picture_opacity",
                    "set_slide_background",
                    "set_slide_hidden",
                    "duplicate_slide",
                    "insert_blank_slide",
                    "delete_slide",
                    "move_slide",
                    "set_slide_size",
                ],
                "description": "Operation name. Required fields: add_shape/add_text/add_picture/add_table: slide_index plus content; set_text/transform/set_fill/set_stroke/set_font/set_paragraph_format/delete_element: slide_index+element_id; edit_table_cell: slide_index+element_id+row+column; group: slide_index+element_ids; ungroup: slide_index+element_id; set_picture_crop/set_picture_opacity: slide_index+element_id+src_rect/opacity; set_slide_background/set_slide_hidden: slide_index+color/hidden; duplicate_slide/delete_slide: existing slide_index; insert_blank_slide: insertion slide_index in 0..slide_count, where slide_count appends; move_slide: from_index+to_index; set_slide_size: cx+cy; replace_all: search+replacement.",
            },
            "slide_index": {
                "type": "integer",
                "minimum": 0,
                "description": "Zero-based existing slide for element/slide operations. For insert_blank_slide only, this is the destination position in 0..current slide_count inclusive; use current slide_count to append.",
            },
            "element_id": {"type": "string", "description": "Stable id from read/inspect."},
            "element_ids": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 2,
                "description": "At least two top-level ids.",
            },
            "text": {"type": "string"},
            "name": {"type": "string"},
            "shape": {"type": "string"},
            "transform": transform,
            "patch": patch,
            "style": font_patch,
            "fill": fill,
            "stroke": stroke,
            "image_path": {"type": "string"},
            "data_base64": {"type": "string"},
            "extension": {"type": "string"},
            "rows": {
                "type": "array",
                "items": {
                    "type": "array",
                    "items": {"oneOf": [{"type": "string"}, {"type": "number"}]},
                },
            },
            "col_widths": {"type": "array", "items": {"type": "integer"}},
            "row_heights": {"type": "array", "items": {"type": "integer"}},
            "row": {"type": "integer", "minimum": 0},
            "column": {"type": "integer", "minimum": 0},
            "search": {"type": "string"},
            "replacement": {"type": "string"},
            "case_sensitive": {"type": "boolean"},
            "replace_all": {"type": "boolean"},
            "paragraph_indices": {"type": "array", "items": {"type": "integer", "minimum": 0}},
            "src_rect": {
                "type": "object",
                "properties": {
                    "l": {"type": "number"},
                    "t": {"type": "number"},
                    "r": {"type": "number"},
                    "b": {"type": "number"},
                },
            },
            "opacity": {"type": "number", "minimum": 0, "maximum": 1},
            "color": {"type": "string"},
            "hidden": {"type": "boolean"},
            "clear_text": {"type": "boolean"},
            "from_index": {
                "type": "integer",
                "minimum": 0,
                "description": "Source slide index for move_slide.",
            },
            "to_index": {
                "type": "integer",
                "minimum": 0,
                "description": "Destination slide index for move_slide.",
            },
            "cx": {"type": "integer"},
            "cy": {"type": "integer"},
        },
        "required": ["op"],
        "additionalProperties": False,
        "allOf": [
            {
                "if": {
                    "properties": {
                        "op": {
                            "enum": [
                                "add_shape",
                                "add_text",
                                "add_picture",
                                "add_table",
                                "set_text",
                                "transform",
                                "set_transform",
                                "set_fill",
                                "set_stroke",
                                "set_font",
                                "set_paragraph_format",
                                "edit_table_cell",
                                "delete_element",
                                "group",
                                "ungroup",
                                "set_picture_crop",
                                "set_picture_opacity",
                                "set_slide_background",
                                "set_slide_hidden",
                                "duplicate_slide",
                                "insert_blank_slide",
                                "delete_slide",
                            ]
                        }
                    },
                    "additionalProperties": True,
                },
                "then": {"required": ["slide_index"]},
            },
            {
                "if": {
                    "properties": {
                        "op": {
                            "enum": [
                                "set_text",
                                "transform",
                                "set_transform",
                                "set_fill",
                                "set_stroke",
                                "set_font",
                                "set_paragraph_format",
                                "edit_table_cell",
                                "delete_element",
                                "ungroup",
                                "set_picture_crop",
                                "set_picture_opacity",
                            ]
                        }
                    },
                    "additionalProperties": True,
                },
                "then": {"required": ["element_id"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "add_picture"}},
                    "additionalProperties": True,
                },
                "then": {"oneOf": [{"required": ["image_path"]}, {"required": ["data_base64"]}]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "replace_all"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["search"]},
            },
            {
                "if": {"properties": {"op": {"const": "set_fill"}}, "additionalProperties": True},
                "then": {"required": ["fill"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "edit_table_cell"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["row", "column"]},
            },
            {
                "if": {"properties": {"op": {"const": "group"}}, "additionalProperties": True},
                "then": {"required": ["element_ids"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_picture_crop"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["src_rect"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_picture_opacity"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["opacity"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_slide_background"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["color"]},
            },
            {
                "if": {"properties": {"op": {"const": "move_slide"}}, "additionalProperties": True},
                "then": {"required": ["from_index", "to_index"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_slide_size"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["cx", "cy"]},
            },
        ],
    }


def _element_text(element: Element) -> str:
    """Combine all paragraph runs contained in an element"""
    if element.text is None:
        return ""

    return " / ".join(
        "".join(run.text for run in paragraph.runs) for paragraph in element.text.paragraphs
    )


def _one_line(value: Any, limit: int = 280) -> str:
    """Convert a value into a normalized preview with a maximum length"""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text

    return f"{text[: limit - 1]}…"


def _walk_elements(
    elements: list[Element], parent_id: str | None = None
) -> Iterator[tuple[Element, str | None]]:
    """Yield every element and its parent identifier from a presentation tree"""
    for element in elements:
        yield element, parent_id
        yield from _walk_elements(elements=element.children, parent_id=element.id)


def _element_json(
    element: Element,
    parent_id: str | None = None,
    include_xml: bool = False,
) -> list[dict[str, Any]]:
    """Convert one element and its descendants into inspection records"""
    rect = element.transform.offset
    item: dict[str, Any] = {
        "id": element.id,
        "type": element.type,
        "name": element.name,
        "parentId": parent_id,
        "text": _element_text(element) or None,
        "transform": {
            "x": rect.x,
            "y": rect.y,
            "cx": rect.cx,
            "cy": rect.cy,
            "rot": element.transform.rot,
            "flipH": element.transform.flip_h,
            "flipV": element.transform.flip_v,
        },
        "fill": element.fill,
        "stroke": element.stroke,
        "mediaRef": element.media_ref,
    }
    if include_xml:
        item["originalXml"] = element.anchor.original_xml

    result = [item]
    for child in element.children:
        result.extend(
            _element_json(
                element=child,
                parent_id=element.id,
                include_xml=include_xml,
            )
        )

    return result


def _inspect(
    document: PptxDocument,
    slide_index: int | None,
    include_xml: bool,
) -> dict[str, Any]:
    """Build a structured inspection payload for one or all slides"""
    if slide_index is None:
        indexed_slides = list(enumerate(document.deck.slides))
    else:
        indexed_slides = [(slide_index, document.slide(index=slide_index))]

    slides: list[dict[str, Any]] = []
    for index, slide in indexed_slides:
        elements: list[dict[str, Any]] = []
        for element in slide.elements:
            elements.extend(_element_json(element=element, include_xml=include_xml))
        slides.append(
            {
                "index": index,
                "path": slide.path,
                "background": slide.background,
                "elements": elements,
            }
        )

    return {
        "slideCount": len(document.deck.slides),
        "slideSizeEmu": {
            "cx": document.deck.size.cx,
            "cy": document.deck.size.cy,
        },
        "slides": slides,
    }


def _help_text() -> str:
    """Return the supported PPTX actions and operation guidance"""
    return (
        "PPTX actions:\n"
        "create: {action,path,width?,height?,operations?}\n"
        "edit: {action,path,out?,operations:[...],atomic?}\n"
        "inspect: {action,path,slide?,includeXml?,fullModel?}\n"
        "render: {action,path,slide,format:'svg'|'png'|'json',out?,width?}\n"
        "validate: {action,path}\n"
        "Operations: add_shape, add_text, add_picture, add_table, set_text, replace_all, "
        "transform, set_fill, set_stroke, set_font, set_paragraph_format, edit_table_cell, "
        "delete_element, group, ungroup, set_picture_crop, set_picture_opacity, "
        "set_slide_background, set_slide_hidden, duplicate_slide, insert_blank_slide, "
        "delete_slide, move_slide, set_slide_size. Coordinates and sizes are EMU\n"
        "Slide index rules: element edits, duplicate_slide, and delete_slide require an existing "
        "zero-based slide_index in 0..slide_count-1. insert_blank_slide uses a destination position "
        "in 0..slide_count inclusive. move_slide requires existing from_index and to_index values "
        "in 0..slide_count-1\n"
        "Creation recipe for N slides: create starts with slide 0. First insert blank slides at "
        "slide_index 1 through N-1. Then add content to slides 0 through N-1 in the same atomic batch"
    )


def _result(call: ToolCall, output: str, *, effects=(), artifacts=(), data=None) -> ToolResult:
    """Build a successful PPTX tool result"""
    return ToolResult(
        name="pptx",
        status="ok",
        output=output,
        exit_code=0,
        command=call.command,
        result_kind="office",
        data=data or {},
        effects=tuple(effects),
        artifacts=tuple(artifacts),
    )


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Assess filesystem risk for a requested presentation operation"""
    action = call.args.get("action", "")
    paths = tuple(str(call.args[key]) for key in ("path", "out") if call.args.get(key))
    risk = "read_only"
    facts = [f"PPTX action: {action}"]

    if action in ("create", "edit", "render"):
        risk = "tool"
        working_dir = os.path.realpath(get_working_dir())

        for raw_path in paths:
            full_path = os.path.realpath(str(resolve_path(path=raw_path)))

            if (
                any(
                    full_path == directory or full_path.startswith(f"{directory}{os.sep}")
                    for directory in (
                        "/etc",
                        "/usr",
                        "/bin",
                        "/sbin",
                        "/boot",
                        "/lib",
                        "/var/lib",
                        "/System",
                        "/Library",
                        "/Windows",
                    )
                )
                or (full_path != working_dir and not full_path.startswith(f"{working_dir}{os.sep}"))
                or f"{os.sep}.ssh{os.sep}" in full_path
                or full_path.endswith("/.env")
            ):
                risk = "destructive"
                facts.append("The target is outside the workspace or in a protected location")
                break

    return PermissionRequest(
        risk=RiskAssessment(level=risk, facts=tuple(facts)),
        operation="pptx",
        resources=paths,
        parameters={"action": action},
    )


def read_pptx_compact(path: Path) -> str:
    """Return a low-token, line-addressable presentation overview"""
    document = PptxDocument.open_bytes(data=path.read_bytes())
    size = document.deck.size
    lines = [
        (
            f"[PPTX slides: {len(document.deck.slides)}; size={size.cx}x{size.cy} EMU; "
            'edit with pptx(action="edit") using slide_index and element_id]'
        )
    ]
    for slide_index, slide in enumerate(document.deck.slides):
        flat = list(_walk_elements(elements=slide.elements))
        lines.append(f"slide {slide_index} | {len(flat)} elements")
        for element, parent_id in flat:
            rect = element.transform.offset
            parent = ""
            if parent_id:
                parent = f" parent={parent_id}"
            text = _one_line(value=_element_text(element) or element.name or "")
            lines.append(
                f"  {element.id} {element.type}{parent} "
                f"@{rect.x},{rect.y} {rect.cx}x{rect.cy} | {text}"
            )

    return "\n".join(lines)


def pptx(call: ToolCall) -> ToolResult:
    """Execute one PPTX tool call after centralized argument validation"""
    args = call.args
    action = args["action"]
    if action == "help":
        return _result(call=call, output=_help_text())

    try:
        path = resolve_path(path=args["path"], extensions=(".pptx",))
        if action == "create":
            if path.exists() and not args["overwrite"]:
                raise PptxError(f"file already exists: {path}")

            document = PptxDocument.create_blank(
                width_emu=args.get("width", 12_192_000),
                height_emu=args.get("height", 6_858_000),
            )
            operations = args.get("operations", [])
            results = apply_operations(
                document=document,
                operations=operations,
                atomic=True,
            )
            existed = path.exists()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(document.to_bytes())
            effect_kind = "create"

            if existed:
                effect_kind = "modify"

            return _result(
                call=call,
                output=(f"Created {path} ({len(document.deck.slides)} slides, {len(results)} ops)"),
                effects=(
                    ResourceEffect(
                        kind=effect_kind,
                        resource=args["path"],
                        metadata={"resource_type": "filesystem"},
                    ),
                ),
                artifacts=(ArtifactRef(kind="office", path=str(path)),),
                data={"path": str(path)},
            )

        document = PptxDocument.open_bytes(data=path.read_bytes())
        if action == "inspect":
            if args["fullModel"]:
                payload = document.to_model()
            else:
                payload = _inspect(
                    document=document,
                    slide_index=args.get("slide"),
                    include_xml=args["includeXml"],
                )
            return _result(
                call=call,
                output=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                effects=(
                    ResourceEffect(
                        kind="read", resource=args["path"], metadata={"resource_type": "filesystem"}
                    ),
                ),
                data={"path": str(path)},
            )

        if action == "validate":
            required_parts = [
                "[Content_Types].xml",
                "_rels/.rels",
                "ppt/presentation.xml",
            ]
            missing = [part for part in required_parts if part not in document.archive.entries]
            payload = {
                "ok": not missing,
                "missingParts": missing,
                "slideCount": len(document.deck.slides),
            }
            return _result(
                call=call,
                output=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                effects=(
                    ResourceEffect(
                        kind="read", resource=args["path"], metadata={"resource_type": "filesystem"}
                    ),
                ),
                data={"path": str(path)},
            )

        if action == "edit":
            results = apply_operations(
                document=document,
                operations=args["operations"],
                atomic=args["atomic"],
            )
            out = path
            if args.get("out"):
                out = resolve_path(path=args["out"], extensions=(".pptx",))
            existed = out.exists()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(document.to_bytes())
            effect_kind = "create"

            if existed:
                effect_kind = "modify"

            return _result(
                call=call,
                output=(f"Edited {out} ({len(document.deck.slides)} slides, {len(results)} ops)"),
                effects=(
                    ResourceEffect(
                        kind=effect_kind,
                        resource=args.get("out", args["path"]),
                        metadata={"resource_type": "filesystem"},
                    ),
                ),
                artifacts=(ArtifactRef(kind="office", path=str(out)),),
                data={"path": str(out)},
            )

        slide = args.get("slide", 0)
        output_format = args.get("format", "svg")
        width = args.get("width", 1280)
        if output_format == "json":
            tree = build_render_slide(
                document=document,
                slide_index=slide,
                fit_width_px=width,
            )
            if args.get("out"):
                out = resolve_path(path=args["out"], extensions=(".json",))
                existed = out.exists()
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(
                    json.dumps(tree, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                effect_kind = "create"

                if existed:
                    effect_kind = "modify"

                return _result(
                    call=call,
                    output=f"Rendered slide {slide} to {out}",
                    effects=(
                        ResourceEffect(
                            kind=effect_kind,
                            resource=args["out"],
                            metadata={"resource_type": "filesystem"},
                        ),
                    ),
                    artifacts=(ArtifactRef(kind="office", path=str(out)),),
                    data={"path": str(out)},
                )

            return _result(
                call=call,
                output=json.dumps(
                    tree,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )

        out = resolve_path(path=args["out"], extensions=(f".{output_format}",))
        existed = out.exists()
        out.parent.mkdir(parents=True, exist_ok=True)
        if output_format == "svg":
            out.write_text(
                render_svg(
                    document=document,
                    slide_index=slide,
                    fit_width_px=width,
                ),
                encoding="utf-8",
            )
        else:
            render_png(
                document=document,
                slide_index=slide,
                output_path=str(out),
                fit_width_px=width,
            )
        effect_kind = "create"

        if existed:
            effect_kind = "modify"

        return _result(
            call=call,
            output=f"Rendered slide {slide} to {out}",
            effects=(
                ResourceEffect(
                    kind=effect_kind, resource=args["out"], metadata={"resource_type": "filesystem"}
                ),
            ),
            artifacts=(ArtifactRef(kind="office", path=str(out)),),
            data={"path": str(out)},
        )
    except Exception as exc:
        logger.opt(exception=True).warning(f"pptx tool failed: {exc}")
        return ToolResult(
            name="pptx",
            status="error",
            output=f"PPTX error: {exc}",
            exit_code=1,
            command=call.command,
            result_kind="office",
        )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="pptx",
        description="Native PPTX tool. Use read/inspect for stable element ids",
        input_schema={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "edit", "inspect", "render", "validate", "help"],
                },
                "path": {"type": "string", "minLength": 1, "pattern": r"\S"},
                "out": {"type": "string", "minLength": 1, "pattern": r"\S"},
                "operations": {
                    "type": "array",
                    "items": _pptx_operation_schema(),
                    "minItems": 1,
                    "description": "Each operation requires op",
                },
                "slide": {"type": "integer", "minimum": 0, "description": "Zero-based slide index"},
                "format": {
                    "type": "string",
                    "enum": ["svg", "png", "json"],
                    "description": "Render format",
                },
                "width": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "EMU for create, pixels for render",
                },
                "height": {"type": "integer", "minimum": 1, "description": "Create height in EMU"},
                "atomic": {"type": "boolean", "description": "Atomic by default", "default": True},
                "includeXml": {
                    "type": "boolean",
                    "description": "Expensive raw OOXML inspection",
                    "default": False,
                },
                "fullModel": {
                    "type": "boolean",
                    "description": "Expensive complete model inspection",
                    "default": False,
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "Overwrite by default",
                    "default": True,
                },
            },
            "required": ["action"],
            "anyOf": [
                {
                    "properties": {"action": {"const": "help"}},
                    "required": ["action"],
                    "additionalProperties": True,
                },
                {
                    "properties": {"action": {"const": "create"}},
                    "required": ["action", "path"],
                    "additionalProperties": True,
                },
                {
                    "properties": {"action": {"const": "edit"}},
                    "required": ["action", "path", "operations"],
                    "additionalProperties": True,
                },
                {
                    "properties": {"action": {"const": "inspect"}},
                    "required": ["action", "path"],
                    "additionalProperties": True,
                },
                {
                    "properties": {"action": {"const": "validate"}},
                    "required": ["action", "path"],
                    "additionalProperties": True,
                },
                {
                    "properties": {"action": {"const": "render", "format": {"const": "json"}}},
                    "required": ["action", "path", "format"],
                    "additionalProperties": True,
                },
                {
                    "properties": {
                        "action": {"const": "render", "format": {"enum": ["svg", "png"]}}
                    },
                    "required": ["action", "path", "format", "out"],
                    "additionalProperties": True,
                },
            ],
        },
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT}),
            scheduling="serial",
            stream_phase="inline",
            allowed_roles=frozenset({"implementer"}),
            streamed_write_capable=True,
        ),
        category="files",
        result_kind="office",
    ),
    handler=pptx,
    permission_assessor=assess_permission,
)
