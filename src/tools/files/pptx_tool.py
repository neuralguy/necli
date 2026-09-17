"""Provide the semantic PPTX tool and the compact presentation reader


Functions:
    _element_text - Combines the text runs contained in an element
    _one_line - Converts a value into a compact single-line preview
    _walk_elements - Yields an element tree with parent identifiers
    _element_json - Converts an element tree into inspection records
    _inspect - Builds a structured inspection payload for selected slides
    _help_text - Returns the supported PPTX actions and operation guidance
    _result - Builds a successful PPTX tool result
    read_pptx_compact - Returns a low-token presentation overview for the read tool
    pptx - Executes one validated PPTX tool call
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agent.workspace import resolve_path
from config.logger import logger
from pptx_engine import (
    Element,
    PptxDocument,
    PptxError,
    apply_operations,
    build_render_slide,
    render_png,
    render_svg,
)
from tools.runtime.models import ToolCall, ToolResult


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


def _result(call: ToolCall, output: str) -> ToolResult:
    """Build a successful PPTX tool result"""
    return ToolResult(
        name="pptx",
        status="ok",
        output=output,
        exit_code=0,
        command=call.command,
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
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(document.to_bytes())
            return _result(
                call=call,
                output=(f"Created {path} ({len(document.deck.slides)} slides, {len(results)} ops)"),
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
                output=json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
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
                output=json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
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
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(document.to_bytes())
            return _result(
                call=call,
                output=(f"Edited {out} ({len(document.deck.slides)} slides, {len(results)} ops)"),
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
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(
                    json.dumps(tree, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                return _result(
                    call=call,
                    output=f"Rendered slide {slide} to {out}",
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
        return _result(call=call, output=f"Rendered slide {slide} to {out}")
    except Exception as exc:
        logger.opt(exception=True).warning(f"pptx tool failed: {exc}")
        return ToolResult(
            name="pptx",
            status="error",
            output=f"PPTX error: {exc}",
            exit_code=1,
            command=call.command,
        )
