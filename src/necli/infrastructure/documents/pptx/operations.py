from __future__ import annotations

from base64 import b64decode
from collections.abc import Callable
from copy import deepcopy
from math import isfinite
from pathlib import Path
from typing import Any

from necli.application.workspace_context import resolve_path
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.documents.pptx.engine import PptxDocument, PptxError
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize

PICTURE_ARGUMENTS = {
    "src_rect": {
        "type": "object",
        "properties": {
            edge: {"type": "number", "minimum": 0, "maximum": 1}
            for edge in ("l", "t", "r", "b")
        },
        "additionalProperties": False,
        "description": "Crop fractions from each edge. Left plus right and top plus bottom must each be less than 1",
    },
    "opacity": {"type": "number", "minimum": 0, "maximum": 1},
}

PICTURE_ARGUMENT_DESCRIPTOR = ToolDescriptor(
    name="pptx operation",
    description="Picture operation arguments",
    input_schema={"type": "object", "properties": PICTURE_ARGUMENTS},
    policy=ToolPolicy(allowed_modes=frozenset(), scheduling="serial", stream_phase="inline"),
    category="files",
)


def apply_operation(
    document: PptxDocument, op: dict[str, Any], *, resolve_image: Callable[[str], Path] = resolve_path,
) -> dict[str, Any]:
    """Apply one validated PPTX operation and return its result"""
    name = op["op"]

    if name == "add_shape":
        element = document.add_shape(
            slide_index=op["slide_index"],
            shape=op.get("shape", "rect"),
            transform=op.get("transform"),
            fill=op.get("fill"),
            stroke=op.get("stroke"),
            text=op.get("text"),
            name=op.get("name"),
        )
        return {"op": name, "element_id": element.id}

    if name == "add_connector":
        element = document.add_connector(
            slide_index=op["slide_index"], transform=op["transform"],
            connections={endpoint: op[endpoint] for endpoint in ("start", "end") if endpoint in op},
            stroke=op.get("stroke"), name=op.get("name"),
        )
        return {"op": name, "element_id": element.id}

    if name == "add_text":
        element = document.add_text(
            slide_index=op["slide_index"],
            text=op.get("text", ""),
            transform=op.get("transform"),
            style=op.get("style"),
            name=op.get("name"),
            paragraphs=op.get("paragraphs"),
        )
        return {"op": name, "element_id": element.id}

    if name in {"add_picture", "replace_picture"}:
        if "image_path" in op:
            image_path = resolve_image(op["image_path"])
            data = image_path.read_bytes()
            extension = image_path.suffix.lstrip(".") or op.get(
                "extension", "png"
            )
        else:
            data = b64decode(s=op["data_base64"], validate=True)
            extension = op.get("extension", "png")

        if name == "replace_picture":
            element = document.replace_picture(slide_index=op["slide_index"], element_id=op["element_id"], image=data, extension=extension)
        else:
            element = document.add_picture(
                slide_index=op["slide_index"], image=data, extension=extension,
                transform=op.get("transform"), name=op.get("name"),
            )

        return {"op": name, "element_id": element.id, "media_ref": element.media_ref}

    if name == "add_table":
        element = document.add_table(
            slide_index=op["slide_index"],
            rows=op.get("rows", []),
            transform=op.get("transform"),
            col_widths=op.get("col_widths"),
            row_heights=op.get("row_heights"),
            name=op.get("name"),
        )
        return {"op": name, "element_id": element.id}

    if name == "add_chart":
        element = document.add_chart(
            slide_index=op["slide_index"], kind=op["kind"], categories=op["categories"], series=op["series"],
            title=op.get("title"), transform=op.get("transform"), name=op.get("name"),
            point_colors=op.get("point_colors"), legend=op.get("legend", True), data_labels=op.get("data_labels", False),
        )
        return {"op": name, "element_id": element.id}

    if name == "set_chart_data":
        element = document.set_chart_data(slide_index=op["slide_index"], element_id=op["element_id"], categories=op["categories"], series=op["series"])
        return {"op": name, "element_id": element.id}

    if name == "set_speaker_notes":
        document.set_speaker_notes(slide_index=op["slide_index"], text=op["text"])
        return {"op": name, "slide_index": op["slide_index"]}

    if name == "set_hyperlink":
        element = document.set_hyperlink(slide_index=op["slide_index"], element_id=op["element_id"], url=op.get("url"), target_slide=op.get("target_slide"))
        return {"op": name, "element_id": element.id}

    if name == "set_alt_text":
        element = document.set_alt_text(slide_index=op["slide_index"], element_id=op["element_id"], text=op["text"])
        return {"op": name, "element_id": element.id}

    if name == "set_text":
        element = document.set_text(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
            text=op.get("text", ""),
            replace_all=op.get("replace_all", True),
        )
        return {"op": name, "element_id": element.id}

    if name == "replace_all":
        count = document.replace_all(
            search=op["search"],
            replacement=op.get("replacement", ""),
            case_sensitive=op.get("case_sensitive", True),
        )
        return {"op": name, "replacements": count}

    if name in {"transform", "set_transform"}:
        element = document.transform(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
            patch=op.get("patch", {}),
        )
        return {"op": name, "element_id": element.id}

    if name == "set_fill":
        element = document.set_fill(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
            fill=op["fill"],
        )
        return {"op": name, "element_id": element.id}

    if name == "set_stroke":
        element = document.set_stroke(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
            stroke=op.get("stroke"),
        )
        return {"op": name, "element_id": element.id}

    if name == "set_font":
        element = document.set_font(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
            patch=op.get("patch", {}),
        )
        return {"op": name, "element_id": element.id}

    if name == "set_text_frame":
        element = document.set_text_frame(slide_index=op["slide_index"], element_id=op["element_id"], patch=op["patch"])
        return {"op": name, "element_id": element.id}

    if name == "set_paragraph_format":
        element = document.set_paragraph_format(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
            patch=op.get("patch", {}),
            paragraph_indices=op.get("paragraph_indices"),
        )
        return {"op": name, "element_id": element.id}

    if name == "edit_table_cell":
        element = document.edit_table_cell(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
            row=op["row"],
            column=op["column"],
            text=op.get("text"), font=op.get("font"), fill=op.get("fill"),
        )
        return {"op": name, "element_id": element.id}

    if name in {"insert_table_band", "delete_table_band"}:
        element = document.change_table_grid(
            slide_index=op["slide_index"], element_id=op["element_id"], axis=op["axis"], index=op["index"], size=op.get("size"),
        )
        return {"op": name, "element_id": element.id}

    if name == "set_table_dimensions":
        element = document.set_table_dimensions(
            slide_index=op["slide_index"], element_id=op["element_id"],
            col_widths=op.get("col_widths"), row_heights=op.get("row_heights"),
        )
        return {"op": name, "element_id": element.id}

    if name in {"merge_table_cells", "unmerge_table_cells"}:
        element = document.merge_table_cells(
            slide_index=op["slide_index"], element_id=op["element_id"], row=op["row"], column=op["column"],
            row_span=op.get("row_span", 1), col_span=op.get("col_span", 1), unmerge=name == "unmerge_table_cells",
        )
        return {"op": name, "element_id": element.id}

    if name == "delete_element":
        deleted = document.delete_element(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
        )
        if not deleted:
            raise PptxError(f"element not found: {op['element_id']}")
        return {"op": name, "deleted": True}

    if name == "reorder_element":
        element = document.reorder_element(
            slide_index=op["slide_index"], element_id=op["element_id"], to_index=op["to_index"],
        )
        return {"op": name, "element_id": element.id}

    if name in {"align_elements", "distribute_elements"}:
        elements = document.arrange_elements(
            slide_index=op["slide_index"], element_ids=op["element_ids"], mode=op["mode"], reference=op.get("reference", "selection"),
        )
        return {"op": name, "element_ids": [element.id for element in elements]}

    if name == "group":
        element = document.group(
            slide_index=op["slide_index"],
            element_ids=op["element_ids"],
            name=op.get("name"),
        )
        return {
            "op": name,
            "element_id": element.id,
            "children": [x.id for x in element.children],
        }

    if name == "ungroup":
        children = document.ungroup(
            slide_index=op["slide_index"],
            group_id=op["element_id"],
        )
        return {"op": name, "element_ids": [child.id for child in children]}

    if name == "set_picture_crop":
        element = document.require_element(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
        )
        if element.type != "picture":
            raise PptxError("set_picture_crop applies only to pictures")

        crop = op["src_rect"]
        if not all(isfinite(value) for value in crop.values()):
            raise PptxError("crop values must be finite numbers")
        if crop.get("l", 0) + crop.get("r", 0) >= 1 or crop.get("t", 0) + crop.get("b", 0) >= 1:
            raise PptxError("opposing crop values must sum to less than 1")
        element.src_rect = dict(crop)
        element.dirty = True
        return {"op": name, "element_id": element.id}

    if name == "set_picture_opacity":
        element = document.require_element(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
        )
        if element.type != "picture":
            raise PptxError("set_picture_opacity applies only to pictures")

        opacity = op["opacity"]
        if not isfinite(opacity):
            raise PptxError("opacity must be a finite number")
        element.opacity = opacity
        element.dirty = True
        return {"op": name, "element_id": element.id}

    if name == "set_slide_background":
        document.set_slide_background(
            slide_index=op["slide_index"],
            color=op.get("color"), fill=op.get("fill"),
        )
        return {"op": name, "slide_index": op["slide_index"]}

    if name == "set_slide_layout":
        document.set_slide_layout(slide_index=op["slide_index"], layout=op["layout"])
        return {"op": name, "slide_index": op["slide_index"]}

    if name == "set_slide_name":
        document.set_slide_name(slide_index=op["slide_index"], name=op["name"])
        return {"op": name, "slide_index": op["slide_index"]}

    if name == "set_slide_transition":
        document.set_slide_transition(slide_index=op["slide_index"], effect=op["effect"], speed=op.get("speed", "fast"), direction=op.get("direction"))
        return {"op": name, "slide_index": op["slide_index"]}

    if name == "set_slide_hidden":
        document.set_slide_hidden(
            slide_index=op["slide_index"],
            hidden=op.get("hidden", True),
        )
        return {"op": name, "slide_index": op["slide_index"]}

    if name == "duplicate_slide":
        slide = document.duplicate_slide(
            source_index=op["slide_index"],
            clear_text=op.get("clear_text", False),
            copy_notes=op.get("copy_notes", False),
        )
        return {
            "op": name,
            "slide_index": next(index for index, item in enumerate(document.deck.slides) if item is slide),
            "path": slide.path,
        }

    if name == "insert_blank_slide":
        slide = document.insert_blank_slide(insertion_index=op["slide_index"])
        return {
            "op": name,
            "slide_index": next(index for index, item in enumerate(document.deck.slides) if item is slide),
            "path": slide.path,
        }

    if name == "delete_slide":
        slide = document.delete_slide(index=op["slide_index"])
        return {"op": name, "path": slide.path}

    if name == "move_slide":
        document.move_slide(
            from_index=op["from_index"],
            to_index=op["to_index"],
        )
        return {
            "op": name,
            "from_index": op["from_index"],
            "to_index": op["to_index"],
        }

    if name == "set_slide_size":
        document.set_slide_size(cx=op["cx"], cy=op["cy"])
        return {"op": name, "cx": op["cx"], "cy": op["cy"]}

    raise PptxError(f"unsupported operation: {name}")


def apply_operations(
    document: PptxDocument, operations: list[dict[str, Any]], atomic: bool = True,
    *, resolve_image: Callable[[str], Path] = resolve_path,
) -> list[dict[str, Any]]:
    """Apply a batch and restore the original document after an atomic failure"""
    before = None
    if atomic:
        before = deepcopy((document.archive, document.deck))

    results: list[dict[str, Any]] = []
    for index, operation in enumerate(operations):
        try:
            normalized, error = validate_and_normalize(
                tool_name="pptx operation", args=operation, descriptor=PICTURE_ARGUMENT_DESCRIPTOR
            )
            if error:
                raise PptxError(error)

            result = apply_operation(document=document, op=normalized, resolve_image=resolve_image)
        except Exception as exc:
            if before is not None:
                document.archive, document.deck = before

            raise PptxError(
                f"operation {index} ({operation.get('op', '<unknown>')}) failed: {exc}"
            ) from exc

        result["index"] = index
        results.append(result)

    return results
