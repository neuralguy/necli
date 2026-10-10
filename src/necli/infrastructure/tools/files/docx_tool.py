from __future__ import annotations

import base64
import copy
import json
import math
import mimetypes
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from PIL import Image

from necli.application.workspace_context import get_working_dir, resolve_path
from necli.core.models.effects import ArtifactRef, ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.documents.docx.api import (
    BLANK_BULLET_NUM_ID,
    BLANK_ORDERED_NUM_ID,
    build_blank_docx,
    generate_caption_xml,
    generate_table_model_xml,
    generate_toc_field_xml,
    latex_to_omml,
    parse_docx,
    read_section_settings,
    save_docx,
)
from necli.infrastructure.documents.docx.mathml import math_paragraph_xml
from necli.infrastructure.documents.docx.text_patch import patch_paragraph_texts
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def _one_line(value: Any | None, limit: int = 2000) -> str:
    """Collapse a value into a bounded single-line string"""
    text = " ".join(str(value or "").split())

    if len(text) <= limit:
        return text

    return text[: max(1, limit - 1)] + "…"


def _block_text(block) -> str:
    """Return the visible text of a parsed block"""

    if block.runs is not None:
        return "".join(r.text for r in block.runs)

    return block.preview_text or ""


def _table_preview(table: dict | None, max_rows: int = 3, max_cols: int = 6) -> str:
    """Render a compact preview of a parsed table"""

    if not table:
        return ""

    rows = table.get("rows") or []
    rendered: list[str] = []

    for row in rows[:max_rows]:
        vals = []

        for cell in row[:max_cols]:
            vals.append(" / ".join(str(x) for x in (cell.get("paras") or [""])))

        if len(row) > max_cols:
            vals.append("…")

        rendered.append(" | ".join(vals))

    if len(rows) > max_rows:
        rendered.append("…")

    return _one_line(value=" / ".join(rendered))


def _format_flags(block) -> str:
    """Render non-default formatting flags for a parsed block"""
    flags: list[str] = []
    fmt = block.format

    if fmt:
        if fmt.align and fmt.align != "left":
            flags.append(f"align={fmt.align}")

        if fmt.page_break_before:
            flags.append("pageBreak")

        if fmt.keep_next:
            flags.append("keepNext")

    runs = block.runs or []

    if runs:
        if any(r.bold for r in runs):
            flags.append("bold")

        if any(r.italic for r in runs):
            flags.append("italic")

        if any(r.underline for r in runs):
            flags.append("underline")

        if any(r.link for r in runs):
            flags.append("link")

        if any(r.note_ref for r in runs):
            flags.append("note")

        if any(r.comment_ids for r in runs):
            flags.append("comment")

        if any(r.math for r in runs):
            flags.append("math")

    if flags:
        return " " + "{" + ",".join(flags) + "}"

    return ""


def read_docx_compact(path: Path) -> str:
    """Return a low-token representation for the generic read tool"""
    parsed = parse_docx(path.read_bytes())
    visible = [b for b in parsed.blocks if not b.hidden]
    lines = [
        "[DOCX blocks: "
        + str(len(visible))
        + ', edit with docx(action="edit") using current bN ids, '
        'use docx(action="inspect") only when exact formatting/details are needed]'
    ]

    for b in visible:
        if b.type == "heading":
            kind = f"h{b.level or 1}"
            payload = _one_line(value=_block_text(block=b))
        elif b.type == "listItem":
            list_kind = (b.list or {}).get("kind") or "list"
            ilvl = (b.list or {}).get("ilvl", 0)
            kind = f"li:{list_kind}:{ilvl}"
            payload = _one_line(value=_block_text(block=b))
        elif b.type == "paragraph":
            kind = "p"
            payload = _one_line(value=_block_text(block=b))
        elif b.type == "table":
            rows = len((b.table or {}).get("rows") or [])
            cols = max((len(r) for r in ((b.table or {}).get("rows") or [])), default=0)
            kind = f"table:{rows}x{cols}"
            payload = _table_preview(table=b.table)
        elif b.type == "image":
            kind = "image"
            dims = ""

            if b.image_width_px and b.image_height_px:
                dims = f" {round(b.image_width_px)}x{round(b.image_height_px)}px"

            payload = (
                f"{dims} align={b.image_align or 'left'} wrap={b.image_wrap or 'inline'}".strip()
            )
        elif b.chart_display:
            c = b.chart_display or {}
            kind = "chart"
            payload = _one_line(value=c.get("title") or c.get("type") or "chart")
        elif b.formula_display:
            kind = "math"
            payload = _one_line(
                value=b.preview_text or "".join((b.formula_display or {}).get("tokens") or [])
            )
        else:
            kind = b.type or "object"
            payload = _one_line(value=b.label or b.preview_text or "")

        lines.append(f"{b.id} {kind}{_format_flags(block=b)} | {payload}")

    meta: list[str] = []

    if parsed.header_text:
        meta.append("header")

    if parsed.footer_text:
        meta.append("footer")

    if parsed.comments:
        meta.append(f"comments={len(parsed.comments)}")

    if parsed.footnotes:
        meta.append(f"footnotes={len(parsed.footnotes)}")

    if parsed.endnotes:
        meta.append(f"endnotes={len(parsed.endnotes)}")

    if parsed.watermark_text:
        meta.append("watermark")

    if parsed.protection:
        meta.append("protected")

    if meta:
        lines.append("meta | " + ", ".join(meta))

    return "\n".join(lines)


def _revision_json(v):
    """Convert a revision object to JSON-compatible data"""

    if v is None:
        return None

    return {
        k: val
        for k, val in {"author": v.author, "date": v.date, "id": v.id}.items()
        if val is not None
    }


def _format_json(f) -> dict | None:
    """Convert paragraph formatting to the public JSON representation"""

    if f is None:
        return None

    mapping = {
        "align": "align",
        "line_spacing": "lineSpacing",
        "line_rule": "lineRule",
        "line_raw_twips": "lineRawTwips",
        "indent_left": "indentLeft",
        "indent_right": "indentRight",
        "indent_first_line": "indentFirstLine",
        "space_before": "spaceBefore",
        "space_after": "spaceAfter",
        "page_break_before": "pageBreakBefore",
        "keep_next": "keepNext",
        "keep_lines": "keepLines",
        "widow_control": "widowControl",
        "contextual_spacing": "contextualSpacing",
        "shading_fill": "shadingFill",
        "borders": "borders",
        "tab_stops": "tabStops",
        "drop_cap": "dropCap",
        "bidi": "bidi",
    }
    out = {}

    for attr, key in mapping.items():
        value = getattr(f, attr)

        if value is not None:
            out[key] = value

    return out


def _run_json(r, *, include_raw: bool = False) -> dict:
    """Convert a parsed run to the public JSON representation"""
    d: dict[str, Any] = {"text": r.text}
    fields = (
        ("style_id", "styleId"),
        ("bold", "bold"),
        ("italic", "italic"),
        ("underline", "underline"),
        ("strike", "strike"),
        ("color", "color"),
        ("size_half_points", "sizeHalfPoints"),
        ("font", "font"),
        ("char_spacing_twips", "charSpacingTwips"),
        ("char_scale_pct", "charScalePct"),
        ("highlight", "highlight"),
        ("vert_align", "vertAlign"),
        ("em", "em"),
        ("link", "link"),
        ("comment_ids", "commentIds"),
        ("note_ref", "noteRef"),
        ("xe_term", "xeTerm"),
        ("ref_field", "refField"),
        ("instr_field", "instrField"),
        ("r_pr_change", "rPrChange"),
        ("math", "math"),
        ("ruby", "ruby"),
    )

    for attr, key in fields:
        value = getattr(r, attr)

        if value is not None and value is not False:
            d[key] = value

    if include_raw and r.raw_r_pr is not None:
        d["rawRPr"] = r.raw_r_pr

    if r.ins is not None:
        d["ins"] = _revision_json(v=r.ins)

    if r.del_ is not None:
        d["del"] = _revision_json(v=r.del_)

    return d


def _block_json(b, *, include_raw: bool = False, include_media: bool = False) -> dict:
    """Convert a parsed block to the public JSON representation"""
    d: dict[str, Any] = {"id": b.id, "type": b.type, "docxIndex": b.docx_index}

    for attr, key in (
        ("level", "level"),
        ("style_id", "styleId"),
        ("list", "list"),
        ("label", "label"),
        ("preview_text", "previewText"),
        ("image_width_px", "imageWidthPx"),
        ("image_height_px", "imageHeightPx"),
        ("image_align", "imageAlign"),
        ("image_wrap", "imageWrap"),
        ("table", "table"),
        ("field_display", "fieldDisplay"),
        ("bookmarks", "bookmarks"),
        ("hidden_bookmarks", "hiddenBookmarks"),
        ("comment_starts", "commentStarts"),
        ("comment_ends", "commentEnds"),
        ("move_revision", "moveRevision"),
        ("p_pr_change_info", "pPrChangeInfo"),
        ("block_revision", "blockRevision"),
        ("chart_display", "chartDisplay"),
        ("formula_display", "formulaDisplay"),
    ):
        value = getattr(b, attr)

        if value is not None:
            d[key] = value

    if b.format is not None:
        d["format"] = _format_json(f=b.format)

    if b.runs is not None:
        d["text"] = "".join(r.text for r in b.runs)
        d["runs"] = [_run_json(r=r, include_raw=include_raw) for r in b.runs]

    if include_raw:
        d["rawPPr"] = b.raw_p_pr
        d["originalXml"] = b.original_xml

    if include_media and b.image_data_url:
        d["imageDataUrl"] = b.image_data_url

    return d


def _doc_meta_json(parsed) -> dict:
    """Convert parsed document metadata to the public JSON representation"""
    return {
        "headerText": parsed.header_text,
        "footerText": parsed.footer_text,
        "footerHasPageNumber": parsed.footer_has_page_number,
        "watermarkText": parsed.watermark_text,
        "titlePg": parsed.title_pg,
        "evenAndOddHeaders": parsed.even_and_odd_headers,
        "comments": [asdict(x) for x in parsed.comments],
        "footnotes": [asdict(x) for x in parsed.footnotes],
        "endnotes": [asdict(x) for x in parsed.endnotes],
        "sources": [asdict(x) for x in parsed.sources],
        "protection": parsed.protection,
        "themeFonts": parsed.theme_fonts,
        "themeColors": parsed.theme_colors,
        "section": read_section_settings(parsed=parsed),
        "inkCount": len(parsed.inks or []),
    }


def _normalize_run(run: Any) -> dict:
    """Normalize one friendly run specification"""

    if isinstance(run, str):
        return {"text": run}

    if not isinstance(run, dict):
        raise ValueError("run must be a string or object")

    out = dict(run)

    if "size" in out and "sizeHalfPoints" not in out and "size_half_points" not in out:
        try:
            size = float(out.pop("size"))
        except (TypeError, ValueError) as exc:
            raise ValueError("run.size must be numeric points") from exc

        if not math.isfinite(size) or size <= 0:
            raise ValueError("run.size must be a finite positive number")

        out["sizeHalfPoints"] = max(1, round(size * 2))

    if "superscript" in out and out.pop("superscript"):
        out["vertAlign"] = "superscript"

    if "subscript" in out and out.pop("subscript"):
        out["vertAlign"] = "subscript"

    link = out.get("link")

    if isinstance(link, str):
        out["link"] = {"href": link}

    if "latex" in out:
        latex = str(out.pop("latex"))
        out["text"] = ""
        out["math"] = {"omml": f"<m:oMath>{latex_to_omml(latex)}</m:oMath>"}

    out.setdefault("text", "")
    return out


def _runs_from_spec(spec: dict) -> list[dict]:
    """Convert a block text or runs specification into normalized runs"""

    if spec.get("runs") is not None:
        runs = spec["runs"]

        if not isinstance(runs, list):
            raise ValueError("block.runs must be an array")

        return [_normalize_run(run=r) for r in runs]

    return [{"text": str(spec.get("text", ""))}]


def _num_kind(parsed, num_id: str) -> str | None:
    """Determine whether a numbering definition is ordered or bulleted"""
    info = (parsed.numbering or {}).get(str(num_id)) or {}
    levels = info.get("levels") or {}
    fmts = {str(v.get("numFmt", "")) for v in levels.values()}

    if "bullet" in fmts:
        return "bullet"

    if fmts:
        return "ordered"

    return None


def _ensure_num_id(parsed, kind: str, options: dict) -> str:
    """Find or create a numbering definition of the requested kind"""

    if kind in ("bullet", "unordered"):
        kind = "bullet"
    else:
        kind = "ordered"

    for num_id in parsed.numbering or {}:
        if _num_kind(parsed=parsed, num_id=str(num_id)) == kind:
            return str(num_id)

    if kind == "bullet":
        preferred = str(BLANK_BULLET_NUM_ID)
    else:
        preferred = str(BLANK_ORDERED_NUM_ID)

    used = {int(x) for x in (parsed.numbering or {}) if str(x).isdigit()}
    num_id = int(preferred)

    if num_id in used:
        num_id = max(used | {0}) + 1

    numbering = options.setdefault("numbering", {})
    defs = numbering.setdefault("newDefs", [])

    if not any(str(d.get("numId")) == str(num_id) for d in defs):
        defs.append({"numId": num_id, "kind": kind})

    return str(num_id)


def _normalize_cell_para(entry):
    """Normalize one table cell paragraph specification"""

    if isinstance(entry, str):
        return entry

    if not isinstance(entry, dict):
        raise ValueError(
            "table cell paragraph must be a string or {'text': str} / {'runs': [runs]}, "
            f"got {type(entry).__name__}: {entry!r}"
        )

    if "runs" not in entry and "text" not in entry:
        raise ValueError(
            f'table cell paragraph object requires "text" or "runs". Got keys: {sorted(entry)}'
        )

    if "runs" in entry:
        runs = entry["runs"]

        if not isinstance(runs, list):
            raise ValueError(
                f"table cell paragraph.runs must be an array, got {type(runs).__name__}: {runs!r}"
            )

        out = dict(entry)
        out["runs"] = [_normalize_run(run=r) for r in runs]
        return out

    return entry


def _simple_table_model(spec: dict) -> dict:
    """Convert a friendly table specification to an engine model"""
    rows = spec.get("rows") or []

    if not isinstance(rows, list) or not rows:
        raise ValueError("table.rows must be a non-empty array")

    header = bool(spec.get("header", spec.get("headerRow", False)))
    model_rows: list[list[dict[str, Any]]] = []

    for ri, row in enumerate(rows):
        if not isinstance(row, list):
            raise ValueError("each table row must be an array")

        cells: list[dict[str, Any]] = []

        for raw in row:
            cell: dict[str, Any]

            if isinstance(raw, dict):
                cell = dict(raw)

                if "text" in cell and "paras" not in cell:
                    cell["paras"] = [str(cell.pop("text"))]

            else:
                cell = {"paras": [str(raw)]}

            if "paras" not in cell:
                keys = ", ".join(sorted(cell)) or "empty object"
                raise ValueError(
                    "table cell requires 'text' or 'paras', got keys: "
                    f"({keys}). A bare {{'runs': [...]}} is NOT a valid cell, wrap it "
                    'as {"paras": [{"runs": [...]}]} (paras items may also be plain strings)'
                )

            cell["paras"] = [_normalize_cell_para(entry=paragraph) for paragraph in cell["paras"]]

            if header and ri == 0:
                cell.setdefault("bold", True)
                cell.setdefault("fill", "D9EAF7")

            cells.append(cell)

        model_rows.append(cells)

    model: dict[str, Any] = {"rows": model_rows}

    if spec.get("colWidthsPct") is not None:
        model["colWidthsPct"] = spec["colWidthsPct"]

    if spec.get("colWidthsTwips") is not None:
        model["colWidthsTwips"] = spec["colWidthsTwips"]

    return model


def _image_size(path: Path) -> tuple[int, int]:
    """Read image dimensions using supported image formats"""

    with Image.open(path) as image:
        size = int(image.width), int(image.height)

    return size


def _image_block(spec: dict) -> dict:
    """Convert an image block specification to an engine block"""
    raw_path = spec.get("path", "")

    if not raw_path:
        raise ValueError("image block requires path")

    p = resolve_path(path=raw_path)

    if not p.is_file():
        raise ValueError(f"image file not found: {raw_path}")

    data = p.read_bytes()
    mime = str(spec.get("mime") or mimetypes.guess_type(p.name)[0] or "").lower()

    if mime == "image/svg":
        mime = "image/svg+xml"

    if not mime.startswith("image/"):
        raise ValueError(f"cannot determine image MIME type: {p.name}")

    width = spec.get("widthPx")
    height = spec.get("heightPx")

    try:
        if width is not None:
            width = float(width)

        if height is not None:
            height = float(height)
    except (TypeError, ValueError) as exc:
        raise ValueError("image widthPx/heightPx must be numeric") from exc

    if width is None or height is None:
        iw, ih = _image_size(path=p)

        if width is None and height is None:
            scale = min(1.0, 640.0 / max(iw, 1))
            width, height = iw * scale, ih * scale
        elif width is None:
            assert height is not None
            width = iw * height / max(ih, 1)
        else:
            height = ih * width / max(iw, 1)

    image = {
        "mime": mime,
        "base64": base64.b64encode(data).decode("ascii"),
        "widthPx": width,
        "heightPx": height,
    }

    if spec.get("align"):
        image["align"] = spec["align"]

    if spec.get("wrap"):
        image["wrap"] = spec["wrap"]

    return {"kind": "image", "image": image}


def _block_spec_to_final(spec: Any, parsed, options: dict) -> list[dict]:
    """Convert one friendly block specification to an engine block"""

    if isinstance(spec, str):
        spec = {"type": "p", "text": spec}

    if not isinstance(spec, dict):
        raise ValueError("block must be a string or object")

    typ = str(spec.get("type", "p")).strip()
    low = typ.lower()

    if low in ("p", "paragraph"):
        block = {
            "type": "paragraph",
            "runs": _runs_from_spec(spec=spec),
        }

        if spec.get("styleId"):
            block["styleId"] = spec["styleId"]

        if spec.get("format") is not None:
            block["format"] = spec["format"]

        return [
            {
                "kind": "generated",
                "block": block,
            }
        ]

    if low in ("h", "heading") or (low.startswith("h") and low[1:].isdigit()):
        level_value = spec.get("level")

        if level_value is None:
            if low.startswith("h") and low[1:].isdigit():
                level_value = low[1:]
            else:
                level_value = 1

        level = int(level_value)
        block = {
            "type": "heading",
            "level": level,
            "runs": _runs_from_spec(spec=spec),
        }

        if spec.get("styleId"):
            block["styleId"] = spec["styleId"]

        if spec.get("format") is not None:
            block["format"] = spec["format"]

        return [
            {
                "kind": "generated",
                "block": block,
            }
        ]

    if low in ("li", "list", "listitem"):
        list_spec = spec.get("list")

        if isinstance(list_spec, dict):
            ls = dict(list_spec)
            list_kind = str(ls.get("kind") or "bullet")
            num_id = str(
                ls.get("numId") or _ensure_num_id(parsed=parsed, kind=list_kind, options=options)
            )
            ilvl = int(ls.get("ilvl", spec.get("level", 0)) or 0)
        else:
            list_kind = str(list_spec or spec.get("kind") or "bullet")
            num_id = _ensure_num_id(parsed=parsed, kind=list_kind, options=options)
            ilvl = int(spec.get("level", 0) or 0)

        if list_kind in ("bullet", "unordered"):
            normalized_kind = "bullet"
        else:
            normalized_kind = "ordered"

        block = {
            "type": "listItem",
            "runs": _runs_from_spec(spec=spec),
            "list": {
                "kind": normalized_kind,
                "numId": num_id,
                "ilvl": max(0, min(8, ilvl)),
            },
        }

        if spec.get("format") is not None:
            block["format"] = spec["format"]

        return [{"kind": "generated", "block": block}]

    if low == "table":
        model = _simple_table_model(spec=spec)
        return [{"kind": "xml", "xml": generate_table_model_xml(model=model)}]

    if low in ("math", "equation"):
        latex = str(spec.get("latex", ""))

        if not latex:
            raise ValueError("math block requires latex")

        return [
            {
                "kind": "xml",
                "xml": math_paragraph_xml(
                    omml=latex_to_omml(latex=latex),
                    align=str(spec.get("align") or "center"),
                ),
            }
        ]

    if low == "image":
        return [_image_block(spec=spec)]

    if low == "chart":
        chart_value = spec.get("chart")

        if isinstance(chart_value, dict):
            chart = chart_value
        else:
            chart = {k: v for k, v in spec.items() if k != "type"}

        if not chart.get("categories") or not chart.get("series"):
            raise ValueError("chart requires categories and series")

        return [{"kind": "chart", "chart": chart}]

    if low in ("pagebreak", "page_break"):
        return [{"kind": "xml", "xml": '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'}]

    if low == "toc":
        entries = spec.get("entries") or []
        return [{"kind": "xml", "xml": x} for x in generate_toc_field_xml(entries=entries)]

    if low == "caption":
        return [
            {
                "kind": "xml",
                "xml": generate_caption_xml(
                    label=str(spec.get("label") or "Figure"),
                    number=int(spec.get("number") or 1),
                    text=str(spec.get("text") or ""),
                ),
            }
        ]

    raise ValueError(f"unsupported DOCX block type: {typ}")


def _blocks_to_final(blocks: Any | None, parsed, options: dict) -> list[dict]:
    """Convert a block collection to engine blocks"""

    if blocks is None:
        return []

    if not isinstance(blocks, list):
        raise ValueError("blocks must be an array")

    out: list[dict] = []

    for block in blocks:
        out.extend(_block_spec_to_final(spec=block, parsed=parsed, options=options))

    return out


def _original_items(parsed) -> list[dict]:
    """Convert visible parsed blocks to editable items"""
    return [
        {
            "sourceId": b.id,
            "sourceBlock": b,
            "final": {"kind": "original", "docxIndex": b.docx_index},
        }
        for b in parsed.blocks
        if not b.hidden and b.docx_index is not None
    ]


def _target_token(raw: Any) -> str:
    """Normalize a target reference to an identifier token"""

    if isinstance(raw, dict):
        for key in ("id", "sourceId", "docxIndex", "index"):
            if raw.get(key) is not None:
                raw = raw[key]
                break
        else:
            raise ValueError(f"DOCX target object must contain id/index, got {raw!r}")

    if isinstance(raw, bool):
        raise ValueError(f"DOCX target not found: {raw!r}")

    if isinstance(raw, int):
        return str(raw)

    if isinstance(raw, float) and raw.is_integer():
        return str(int(raw))

    return str(raw).strip()


def _find_item_indexes(items: list[dict], target: Any) -> list[int]:
    """Resolve target references to editable item indexes"""

    if isinstance(target, list):
        targets = target
    else:
        targets = [target]

    indexes: list[int] = []

    for raw in targets:
        token = _target_token(raw=raw)
        found = None

        for i, item in enumerate(items):
            if item.get("sourceId") == token:
                found = i
                break

            block = item.get("sourceBlock")

            if block is not None and token.isdigit() and block.docx_index == int(token):
                found = i
                break

        if found is None:
            raise ValueError(
                f"DOCX target not found: {raw!r}. Re-read the document for current block ids"
            )

        if found not in indexes:
            indexes.append(found)

    return indexes


def _generated_from_source(block) -> dict:
    """Convert a parsed text block to a generated block model"""

    if block.type not in ("paragraph", "heading", "listItem"):
        raise ValueError(
            f"set is supported only for text blocks, got {block.type}. Use replace instead"
        )

    model = {
        "type": block.type,
        "runs": [_run_json(r=r, include_raw=True) for r in (block.runs or [])],
    }
    fields = {
        "level": block.level,
        "styleId": block.style_id,
        "list": block.list,
        "format": _format_json(f=block.format),
        "rawPPr": block.raw_p_pr,
        "bookmarks": block.bookmarks,
        "hiddenBookmarks": block.hidden_bookmarks,
        "commentStarts": block.comment_starts,
        "commentEnds": block.comment_ends,
        "sdtShell": block.sdt_shell,
    }

    for key, value in fields.items():
        if value is not None:
            if key == "list":
                value = copy.deepcopy(value)

            model[key] = value

    return model


def _apply_set(item: dict, op: dict) -> None:
    """Apply a set operation to one editable item"""
    block = item.get("sourceBlock")

    if block is None or item.get("final", {}).get("kind") != "original":
        raise ValueError(
            "a block may be set only once per docx call. Combine desired changes in one set op"
        )

    has_text = "text" in op
    has_runs = "runs" in op
    has_format = "format" in op

    if has_text and has_runs:
        raise ValueError("set accepts either text or runs, not both")

    if has_text and not has_format:
        if not block.original_xml or block.type not in (
            "paragraph",
            "heading",
            "listItem",
        ):
            raise ValueError("text-only set requires a text paragraph. Use replace for this block")

        runs = block.runs or []

        if any(r.math or r.note_ref for r in runs):
            raise ValueError(
                "text-only set is ambiguous for paragraphs with math/notes. Use runs or replace"
            )

        signatures = []

        for run in runs:
            model = _run_json(r=run, include_raw=True)
            model.pop("text", None)
            signatures.append(json.dumps(model, ensure_ascii=False, sort_keys=True, default=str))

        if len(set(signatures)) > 1:
            raise ValueError(
                "text-only set is ambiguous for mixed-format runs. Use runs or replace"
            )

        patched = patch_paragraph_texts(
            entry_xml=block.original_xml,
            new_text=str(op.get("text", "")),
        )

        if patched is None:
            raise ValueError(
                "cannot preserve this paragraph with a surgical text patch. Use replace with runs"
            )

        item["final"] = {"kind": "xml", "xml": patched}
        return

    model = _generated_from_source(block=block)

    if has_runs:
        model["runs"] = [_normalize_run(run=r) for r in (op.get("runs") or [])]
    elif has_text:
        old_runs = model.get("runs") or [{"text": ""}]
        first = dict(old_runs[0])
        first["text"] = str(op.get("text", ""))
        model["runs"] = [first]

    if has_format:
        incoming = op.get("format") or {}

        if not isinstance(incoming, dict):
            raise ValueError("set.format must be an object")

        merged = dict(model.get("format") or {})
        merged.update(incoming)
        model["format"] = merged

    for key in ("styleId", "level", "list"):
        if key in op:
            model[key] = op[key]

    item["final"] = {"kind": "generated", "block": model}
    return None


def _apply_edit_ops(parsed, ops: list[dict], options: dict) -> list[dict]:
    """Apply a sequence of document edit operations"""
    items = _original_items(parsed=parsed)

    for op in ops:
        if not isinstance(op, dict):
            raise ValueError("each edit op must be an object")

        kind = str(op.get("op", "")).lower()

        if kind == "insert":
            where = str(op.get("where") or "after").lower()
            new = [
                {"sourceId": None, "sourceBlock": None, "final": fb}
                for fb in _blocks_to_final(blocks=op.get("blocks"), parsed=parsed, options=options)
            ]

            if where in ("start", "begin"):
                pos = 0
            elif where in ("end", "append"):
                pos = len(items)
            elif where in ("before", "after"):
                idx = _find_item_indexes(items=items, target=op.get("target"))[0]

                if where == "before":
                    pos = idx
                else:
                    pos = idx + 1
            else:
                raise ValueError("insert.where must be start, end, before, or after")

            items[pos:pos] = new
        elif kind == "replace":
            idxs = _find_item_indexes(items=items, target=op.get("target"))

            if len(idxs) != 1:
                raise ValueError("replace targets exactly one block")

            idx = idxs[0]
            new = [
                {"sourceId": None, "sourceBlock": None, "final": fb}
                for fb in _blocks_to_final(blocks=op.get("blocks"), parsed=parsed, options=options)
            ]
            items[idx : idx + 1] = new

        elif kind == "delete":
            for idx in sorted(
                _find_item_indexes(items=items, target=op.get("target")), reverse=True
            ):
                del items[idx]

        elif kind == "set":
            idxs = _find_item_indexes(items=items, target=op.get("target"))

            if len(idxs) != 1:
                raise ValueError("set targets exactly one block")

            _apply_set(item=items[idxs[0]], op=op)

        else:
            raise ValueError("edit op must be insert, replace, delete, or set")

    return [item["final"] for item in items]


def _merge_options(base: dict | None) -> dict:
    """Copy document options into a mutable dictionary"""

    if base is None:
        return {}

    return copy.deepcopy(base)


def _write_result(
    path: Path, data: bytes, command: str, *, changed: str, resource: str
) -> ToolResult:
    """Write a DOCX and return a result with a fresh block summary"""
    existed = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    effect_kind = "create"

    if existed:
        effect_kind = "modify"

    parsed = parse_docx(data)
    visible = [b for b in parsed.blocks if not b.hidden]
    return ToolResult(
        name="docx",
        status="ok",
        exit_code=0,
        command=command,
        output=f"DOCX {changed}: {path} · {len(data)} bytes · {len(visible)} blocks. Re-read only if you need current block ids/content",
        result_kind="office",
        data={"path": str(path)},
        effects=(
            ResourceEffect(
                kind=effect_kind, resource=resource, metadata={"resource_type": "filesystem"}
            ),
        ),
        artifacts=(ArtifactRef(kind="office", path=str(path)),),
    )


def _help_text(topic: str) -> str:
    """Return help text for a DOCX topic"""
    topic = (topic or "blocks").lower()
    docs = {
        "blocks": (
            "DOCX blocks: p {text|runs,format?}, h1..h9 or heading {level,text|runs}, "
            "li {list:'bullet'|'ordered',level?,text|runs}, "
            "table {rows:[[cell,...]],header?}, cell = str | {text} | {paras:['str' | {text} | {runs:[…]}, latex allowed in runs]}, "
            "math {latex,align?}, image {path,widthPx?,heightPx?,align?,wrap?}, "
            "chart {kind,title?,categories,series}, pageBreak, toc {entries} (updateFields is set so Word fills page numbers on open), caption {label,number,text}. "
            "Plain strings are paragraph shorthand. Raw OOXML is intentionally not accepted"
        ),
        "runs": (
            "Run fields: text,bold,italic,underline,strike,color,font,size(points),highlight,vertAlign,link,latex, "
            "noteRef:{kind:'footnote'|'endnote',id} anchors a note from options.footnotes/endnotes, bare kind/id on the run also work, "
            "(string/partial values are rejected, never silently dropped), commentIds:[ids] attach comments from options.comments, "
            "advanced pass-through fields: styleId,charSpacingTwips,charScalePct,em,rPrChange, "
            "ins/del:{author,date?,id?} mark the run as tracked inserted/deleted text, "
            "ruby is preservation-only from parsing ({rt,xml} with a raw <w:ruby> fragment) — do not hand-build, "
            "Paragraph format uses camelCase: align,lineSpacing,lineRule,indentLeft,indentRight,indentFirstLine,spaceBefore,spaceAfter,"
            "pageBreakBefore,keepNext,keepLines,widowControl,contextualSpacing,shadingFill,borders,bidi, "
            "tabStops:[{pos:twips,val,leader?}] (leader skipped when 'none'), dropCap:{type:'drop'|'inMargin'|'bar'|'none',lines:int}"
        ),
        "edit": (
            "Edit uses ids from the current read version. Batch independent ops: "
            "insert {where:'start'|'end'|'before'|'after',target?,blocks}. Replace {target,blocks}. "
            "delete {target:id|[ids]}, set {target,text? OR runs?,format?,styleId?,level?,list?}, "
            "Targets accept 'bN' ids, numeric indexes, arrays of them, or {id}/{docxIndex} objects. "
            "set(text) is for uniform text runs. Use runs/replace for mixed formatting, links, math, or notes. "
            "Structural edits can shift bN ids, re-read only before a later call that needs fresh ids"
        ),
        "options": (
            "Document options are the native engine options object. Common: "
            "header:{text|paras}, footer:{text|paras,pageNumber?}, watermark:'TEXT', section:{orientation,pageWidth,pageHeight,marginTop,marginRight,marginBottom,marginLeft,...}, "
            "comments:[{id,author,text,initials?,date?}], footnotes/endnotes:[{id,text}], sources:[...], themeFonts/themeColors, protection, numbering, savedAt, "
            "Use inspect without target for current document metadata, prefer semantic fields, includeRaw/includeMedia only for diagnosis"
        ),
    }

    if topic not in docs:
        raise ValueError("help topic must be blocks, runs, edit, or options")

    return docs[topic]


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Assess the filesystem risk of a requested DOCX operation"""
    action = call.args.get("action", "")
    risk = "read_only"

    paths = ()

    if call.args.get("path"):
        paths = (call.args["path"],)

    if action in ("create", "edit"):
        risk = "tool"
        working_dir = os.path.realpath(get_working_dir())
        full_path = os.path.realpath(str(resolve_path(path=paths[0])))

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

    return PermissionRequest(
        risk=RiskAssessment(level=risk, facts=(f"DOCX action: {action}",)),
        operation="docx",
        resources=paths,
        parameters={"action": action},
    )


def docx(call: ToolCall) -> ToolResult:
    """Create, edit, inspect, or explain native DOCX operations"""
    args = call.args
    action = args["action"].lower()

    if action == "help":
        return ToolResult(
            name="docx",
            status="ok",
            output=_help_text(topic=args["topic"]),
            exit_code=0,
            command=call.command,
            result_kind="office",
        )

    path_str = args.get("path", "")

    if not path_str:
        return ToolResult(
            name="docx",
            status="error",
            output="path is required for create/edit/inspect",
            exit_code=1,
            command=call.command,
        )

    path = resolve_path(path=path_str, extensions=(".docx",))

    if path.suffix.lower() != ".docx":
        path = path.with_suffix(".docx")

    try:
        if action == "create":
            if path.exists() and args["overwrite"] is False:
                raise ValueError(f"file already exists: {path}")

            parsed = parse_docx(build_blank_docx(east_asia_font=args.get("eastAsiaFont")))
            options = _merge_options(base=args.get("options"))
            blocks = _blocks_to_final(
                blocks=args.get("blocks") or [], parsed=parsed, options=options
            )

            if not blocks:
                blocks = [{"kind": "original", "docxIndex": 0}]

            data = save_docx(parsed=parsed, final_blocks=blocks, options=options)
            return _write_result(
                path=path, data=data, command=call.command, changed="created", resource=path_str
            )

        if not path.is_file():
            raise ValueError(f"DOCX file not found: {path_str}")

        parsed = parse_docx(path.read_bytes())

        if action == "inspect":
            target = args.get("target")

            if target is None:
                target = args.get("targets")

            include_raw = args["includeRaw"]
            include_media = args["includeMedia"]
            visible = [b for b in parsed.blocks if not b.hidden]
            payload: dict[str, Any] = {}

            if target is not None:
                if isinstance(target, list):
                    wanted = target
                else:
                    wanted = [target]

                selected = []

                for raw in wanted:
                    tok = _target_token(raw=raw)
                    b = next(
                        (
                            x
                            for x in visible
                            if x.id == tok or (tok.isdigit() and x.docx_index == int(tok))
                        ),
                        None,
                    )

                    if b is None:
                        raise ValueError(f"DOCX target not found: {raw!r}")

                    selected.append(b)

                payload["blocks"] = [
                    _block_json(b=b, include_raw=include_raw, include_media=include_media)
                    for b in selected
                ]

            include_meta = args.get("includeMeta")

            if include_meta is None:
                include_meta = target is None

            if include_meta:
                payload["meta"] = _doc_meta_json(parsed=parsed)

            if not payload:
                payload["blocks"] = []

            return ToolResult(
                name="docx",
                status="ok",
                output=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                exit_code=0,
                command=call.command,
                result_kind="office",
                data={"path": str(path)},
                effects=(
                    ResourceEffect(
                        kind="read", resource=str(path), metadata={"resource_type": "filesystem"}
                    ),
                ),
            )

        if action == "edit":
            ops = args["ops"]
            options = _merge_options(base=args.get("options"))
            final_blocks = _apply_edit_ops(parsed=parsed, ops=ops, options=options)
            data = save_docx(parsed=parsed, final_blocks=final_blocks, options=options)
            return _write_result(
                path=path, data=data, command=call.command, changed="updated", resource=path_str
            )

        raise ValueError("action must be create, edit, inspect, or help")
    except Exception as exc:
        logger.opt(exception=True).warning(f"docx tool failed: {exc}")
        return ToolResult(
            name="docx",
            status="error",
            output=f"DOCX error: {exc}",
            exit_code=1,
            command=call.command,
            result_kind="office",
        )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="docx",
        description="Native DOCX tool. Use help for uncommon syntax",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "edit", "inspect", "help"]},
                "path": {"type": "string", "minLength": 1, "pattern": r"\S"},
                "topic": {
                    "type": "string",
                    "enum": ["blocks", "runs", "edit", "options"],
                    "description": "help only.",
                    "default": "blocks",
                },
                "blocks": {
                    "type": "array",
                    "items": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                    "description": "Strings are paragraphs",
                },
                "ops": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Targets use current bN ids.",
                },
                "target": {"description": "Block id/index or array; omit for metadata"},
                "options": {"type": "object", "description": "Document options"},
                "includeRaw": {
                    "type": "boolean",
                    "description": "Expensive raw OOXML inspection",
                    "default": False,
                },
                "includeMedia": {
                    "type": "boolean",
                    "description": "Expensive media inspection",
                    "default": False,
                },
                "includeMeta": {"type": "boolean", "description": "Include metadata"},
                "overwrite": {"type": "boolean", "default": True},
                "eastAsiaFont": {"type": "string"},
            },
            "required": ["action"],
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
    handler=docx,
    permission_assessor=assess_permission,
)
