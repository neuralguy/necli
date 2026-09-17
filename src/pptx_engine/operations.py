"""Apply validated declarative operations to an editable PPTX document

Functions
- apply_operation: Applies one validated operation and returns its structured result
- apply_operations: Applies an operation batch and restores the original document after an atomic failure
"""

from __future__ import annotations

from base64 import b64decode
from pathlib import Path
from typing import Any

from pptx_engine.engine import PptxDocument, PptxError


def apply_operation(document: PptxDocument, op: dict[str, Any]) -> dict[str, Any]:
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

    if name == "add_text":
        element = document.add_text(
            slide_index=op["slide_index"],
            text=op.get("text", ""),
            transform=op.get("transform"),
            style=op.get("style"),
            name=op.get("name"),
        )
        return {"op": name, "element_id": element.id}

    if name == "add_picture":
        if "image_path" in op:
            image_path = Path(op["image_path"])
            data = image_path.read_bytes()
            extension = image_path.suffix.lstrip(".") or op.get(
                "extension", "png"
            )
        else:
            data = b64decode(s=op["data_base64"])
            extension = op.get("extension", "png")

        element = document.add_picture(
            slide_index=op["slide_index"],
            image=data,
            extension=extension,
            transform=op.get("transform"),
            name=op.get("name"),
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
            text=op.get("text", ""),
        )
        return {"op": name, "element_id": element.id}

    if name == "delete_element":
        return {
            "op": name,
            "deleted": document.delete_element(
                slide_index=op["slide_index"],
                element_id=op["element_id"],
            ),
        }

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

        element.src_rect = op["src_rect"]
        element.dirty = True
        return {"op": name, "element_id": element.id}

    if name == "set_picture_opacity":
        element = document.require_element(
            slide_index=op["slide_index"],
            element_id=op["element_id"],
        )
        if element.type != "picture":
            raise PptxError("set_picture_opacity applies only to pictures")

        element.opacity = op["opacity"]
        element.dirty = True
        return {"op": name, "element_id": element.id}

    if name == "set_slide_background":
        document.set_slide_background(
            slide_index=op["slide_index"],
            color=op["color"],
        )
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
        )
        return {
            "op": name,
            "slide_index": document.deck.slides.index(slide),
            "path": slide.path,
        }

    if name == "insert_blank_slide":
        slide = document.insert_blank_slide(insertion_index=op["slide_index"])
        return {
            "op": name,
            "slide_index": document.deck.slides.index(slide),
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
    document: PptxDocument, operations: list[dict[str, Any]], atomic: bool = True
) -> list[dict[str, Any]]:
    """Apply a batch and restore the original document after an atomic failure"""
    before: PptxDocument | None = None
    if atomic:
        before = PptxDocument.open_bytes(data=document.to_bytes())

    results: list[dict[str, Any]] = []
    for index, operation in enumerate(operations):
        try:
            result = apply_operation(document=document, op=operation)
        except Exception as exc:
            if before is not None:
                document.archive = before.archive
                document.deck = before.deck

            raise PptxError(
                f"operation {index} ({operation['op']}) failed: {exc}"
            ) from exc

        result["index"] = index
        results.append(result)

    return results
