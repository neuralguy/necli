from __future__ import annotations

import base64
import copy
import json
import math
import mimetypes
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from PIL import Image

from necli.application.workspace_context import checked_path, get_working_dir, resolve_path
from necli.core.models.effects import ArtifactRef, ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import is_protected_path
from necli.infrastructure.documents.docx.api import (
    BLANK_BULLET_NUM_ID,
    BLANK_ORDERED_NUM_ID,
    build_blank_docx,
    generate_caption_xml,
    generate_toc_field_xml,
    latex_to_omml,
    parse_docx,
    read_section_settings,
    save_docx,
)
from necli.infrastructure.documents.docx.chart_edit import edit_chart_parts, patch_chart_drawing
from necli.infrastructure.documents.docx.mathml import math_paragraph_xml
from necli.infrastructure.documents.docx.models import Run
from necli.infrastructure.documents.docx.serialization import paragraph_format_to_json
from necli.infrastructure.documents.docx.text_patch import patch_paragraph_texts
from necli.infrastructure.documents.office_json import package_from_json
from necli.infrastructure.persistence.atomic import atomic_write_bytes
from necli.infrastructure.tools.files.docx_schema import (
    CELL_STYLE,
    CHART_CREATE_SCHEMA,
    CHART_PATCH_SCHEMA,
    NONNEGATIVE_TWIPS,
    POSITIVE_TWIPS,
    TABLE_CONFLICTS,
    TABLE_PROPERTIES,
    indexed_schema,
    object_schema,
    structure_schema,
)
from necli.infrastructure.tools.files.office_json import (
    document_json_schema,
    export_document_json,
    load_document_json,
    resolve_json_asset,
)
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def _one_line(value: Any | None, limit: int = 2000) -> str:
    """Collapse a value into a bounded single-line string"""
    text = " ".join(str(value or "").split())

    if len(text) <= limit:
        return text

    return text[: max(1, limit - 1)] + "…"


def _block_text(block) -> str:
    """Render text with explicit revision boundaries and inline page breaks"""
    if block.runs is None:
        return block.preview_text or ""

    parts = []

    for run in block.runs:
        text = run.text.replace("\f", " [page break] ")

        if run.del_ is not None:
            text = f"[del: {text}]"
        elif run.ins is not None:
            text = f"[ins: {text}]"

        parts.append(text)

    return "".join(parts)


def _table_preview(table: dict | None, max_rows: int = 3, max_cols: int = 6) -> str:
    """Render a compact preview of a parsed table"""

    if not table:
        return ""

    rows = table.get("rows") or []
    rendered: list[str] = []

    for row in rows[:max_rows]:
        vals = []

        for cell in row[:max_cols]:
            paras = []

            for paragraph in cell["paras"]:
                if isinstance(paragraph, dict):
                    paras.append(paragraph["text"])
                else:
                    paras.append(paragraph)

            vals.append(" / ".join(paras))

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
        f"[DOCX blocks: {len(visible)}]"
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

            if b.runs and all(run.text == "\f" and not run.ins and not run.del_ for run in b.runs):
                kind = "pageBreak"
                payload = ""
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
            payload = _one_line(value=c.get("title") or c["kind"])
        elif b.formula_display:
            kind = "math"
            payload = _one_line(
                value=b.preview_text or "".join((b.formula_display or {}).get("tokens") or [])
            )
        elif b.field_display and b.field_display["kind"] == "tocLine":
            kind = "toc"
            payload = _one_line(value=" | ".join(filter(None, (b.label, b.field_display["left"], b.field_display["right"]))))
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
        d["format"] = paragraph_format_to_json(formatting=b.format)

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


def _resolve_list_spec(*, list_spec, kind, fallback_ilvl, parsed, options: dict) -> dict:
    """Resolve a friendly or advanced list specification into the canonical numbering dict"""

    if isinstance(list_spec, dict):
        ls = dict(list_spec)
        list_kind = str(ls.get("kind") or "bullet")
        num_id = str(
            ls.get("numId") or _ensure_num_id(parsed=parsed, kind=list_kind, options=options)
        )
        ilvl = int(ls.get("ilvl", fallback_ilvl) or 0)
    elif list_spec is None or isinstance(list_spec, str):
        list_kind = str(list_spec or kind or "bullet")
        num_id = _ensure_num_id(parsed=parsed, kind=list_kind, options=options)
        ilvl = int(fallback_ilvl or 0)
    else:
        raise ValueError(
            "list must be a bullet or ordered string or a {kind, numId, ilvl} object, "
            f"got {type(list_spec).__name__}"
        )

    if list_kind in ("bullet", "unordered"):
        normalized_kind = "bullet"
    else:
        normalized_kind = "ordered"

    return {"kind": normalized_kind, "numId": num_id, "ilvl": max(0, min(8, ilvl))}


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

            if cell.get("vMerge") == "continue" and "paras" not in cell:
                cell["paras"] = [""]

            if "paras" not in cell:
                keys = ", ".join(sorted(cell)) or "empty object"
                raise ValueError(
                    "table cell requires 'text' or 'paras', got keys: "
                    f"({keys}). A bare {{'runs': [...]}} is NOT a valid cell, wrap it "
                    'as {"paras": [{"runs": [...]}]} (paras items may also be plain strings)'
                )

            cell["paras"] = [_normalize_cell_para(entry=paragraph) for paragraph in cell["paras"]]

            if not (spec.get("style") or spec.get("styleId")) and ri < spec.get("headerRows", int(header)):
                cell.setdefault("bold", True)
                cell.setdefault("fill", "D9EAF7")

            cells.append(cell)

        model_rows.append(cells)

    model: dict[str, Any] = {"rows": model_rows, "header": header}

    for key in ("colWidthsPct", "colWidthsTwips", "cellMargins", "cellSpacing", "width", "layout", "style", "styleId", "look", "align", "borders", "headerRows", "rowProperties"):
        if spec.get(key) is not None:
            model[key] = spec[key]

    return model


def _image_size(path: Path) -> tuple[int, int]:
    """Read image dimensions using supported image formats"""

    with Image.open(path) as image:
        size = int(image.width), int(image.height)

    return size


def _image_block(spec: dict, *, json_source: Path | None) -> dict:
    """Convert an image block specification to an engine block"""
    raw_path = spec.get("path", "")

    if not raw_path:
        raise ValueError("image block requires path")

    if json_source is None:
        p = resolve_path(path=raw_path)
    else:
        p = resolve_json_asset(source=json_source, asset=raw_path)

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


def _block_spec_to_final(spec: Any, parsed, options: dict, *, json_source: Path | None) -> list[dict]:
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
        block = {
            "type": "listItem",
            "runs": _runs_from_spec(spec=spec),
            "list": _resolve_list_spec(
                list_spec=spec.get("list"),
                kind=spec.get("kind"),
                fallback_ilvl=spec.get("level", 0),
                parsed=parsed,
                options=options,
            ),
        }

        if spec.get("format") is not None:
            block["format"] = spec["format"]

        return [{"kind": "generated", "block": block}]

    if low == "table":
        return [{"kind": "table", "table": _simple_table_model(spec=spec)}]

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
        return [_image_block(spec=spec, json_source=json_source)]

    if low == "chart":
        chart_value = spec.get("chart")

        if isinstance(chart_value, dict):
            chart = chart_value
        else:
            chart = {k: v for k, v in spec.items() if k != "type"}

        return [{"kind": "chart", "chart": chart}]

    if low in ("pagebreak", "page_break"):
        return [{"kind": "xml", "xml": '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'}]

    if low == "sectionbreak":
        settings = {**read_section_settings(parsed=parsed), **spec.get("section", {})}
        return [{"kind": "sectionBreak", "section": settings}]

    if low == "toc":
        entries = spec.get("entries", [])
        return [{"kind": "xml", "xml": x} for x in generate_toc_field_xml(entries=entries)]

    if low == "caption":
        formatting = _normalize_run(run={key: spec[key] for key in ("font", "color", "size") if key in spec})
        return [
            {
                "kind": "xml",
                "xml": generate_caption_xml(
                    label=str(spec.get("label") or "Figure"),
                    number=int(spec.get("number") or 1),
                    text=str(spec.get("text") or ""),
                    keep_next=spec.get("keepNext", False),
                    formatting=Run(
                        text="",
                        font=formatting.get("font"),
                        color=formatting.get("color"),
                        size_half_points=formatting.get("sizeHalfPoints"),
                    ),
                ),
            }
        ]

    raise ValueError(f"unsupported DOCX block type: {typ}")


def _blocks_to_final(blocks: Any | None, parsed, options: dict, *, json_source: Path | None = None) -> list[dict]:
    """Convert a block collection to engine blocks"""

    if blocks is None:
        return []

    if not isinstance(blocks, list):
        raise ValueError("blocks must be an array")

    out: list[dict] = []

    for block in blocks:
        out.extend(_block_spec_to_final(spec=block, parsed=parsed, options=options, json_source=json_source))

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
        "format": paragraph_format_to_json(formatting=block.format),
        "rawPPr": block.raw_p_pr,
        "bookmarks": block.bookmarks,
        "hiddenBookmarks": block.hidden_bookmarks,
        "commentStarts": block.comment_starts,
        "commentEnds": block.comment_ends,
    }

    if block.sdt_shell and "group" not in block.sdt_shell:
        model["sdtShell"] = block.sdt_shell

    for key, value in fields.items():
        if value is not None:
            if key == "list":
                value = copy.deepcopy(value)

            model[key] = value

    return model


def _apply_set(item: dict, op: dict, *, parsed, options: dict) -> None:
    """Apply a set operation to one editable item"""
    block = item.get("sourceBlock")

    if block is None or item.get("final", {}).get("kind") != "original":
        raise ValueError(
            "a block may be set only once per docx call. Combine desired changes in one set op"
        )

    if "chart" in op:
        if block.chart_display is None:
            raise ValueError("set.chart requires a supported chart target")

        changes = op["chart"]
        part = block.chart_display["partPath"]
        parts = options.setdefault("partXml", {})

        if part in parts:
            raise ValueError("the same chart part cannot be edited twice in one call")

        with ZipFile(file=BytesIO(parsed.internal["originalBytes"])) as package:
            xml, workbooks = edit_chart_parts(package=package, path=part, changes=changes)

        parts[part] = xml

        if workbooks:
            binaries = options.setdefault("partBinary", {})

            if binaries.keys() & workbooks.keys():
                raise ValueError("the same embedded chart workbook cannot be edited twice in one call")

            binaries.update(workbooks)

        item["final"] = {"kind": "xml", "xml": patch_chart_drawing(xml=block.original_xml, changes=changes)}
        return

    if "table" in op:
        if block.type != "table":
            raise ValueError("set.table requires a table target")

        table = op["table"]
        cells = []

        for cell in table.get("cells", []):
            if "paras" in cell:
                cell = {
                    **cell,
                    "paras": [_normalize_cell_para(entry=paragraph) for paragraph in cell["paras"]],
                }

            cells.append(cell)

        structure = []

        for change in table.get('structure', []):
            if 'cells' in change:
                contents = []

                for cell in change['cells']:
                    if cell is not None:
                        cell = _simple_table_model(spec={'rows': [[cell]]})['rows'][0][0]

                    contents.append(cell)

                change = {**change, 'cells': contents}

            structure.append(change)

        item["final"] = {"kind": "tablePatch", "xml": block.original_xml, "table": {**table, "cells": cells, "structure": structure}}
        return

    has_text = "text" in op
    has_runs = "runs" in op
    has_format = "format" in op

    if has_text and has_runs:
        raise ValueError("set accepts either text or runs, not both")

    if has_text:
        if not block.original_xml or block.type not in (
            "paragraph",
            "heading",
            "listItem",
        ):
            raise ValueError("text-only set requires a text paragraph. Use replace for this block")

        runs = block.runs or []

        if any(
            r.math or r.note_ref or r.link or r.ruby or r.ref_field or r.instr_field
            or r.xe_term or r.ins or r.del_ or "\f" in r.text
            for r in runs
        ):
            raise ValueError("set(text) is ambiguous for structured or revised runs. Use runs or replace")

        signatures = []

        for run in runs:
            model = _run_json(r=run, include_raw=True)
            model.pop("text", None)
            signatures.append(json.dumps(model, ensure_ascii=False, sort_keys=True, default=str))

        if len(set(signatures)) > 1:
            raise ValueError(
                "set(text) is ambiguous for mixed-format runs. Use runs or replace"
            )

        if not has_format and not any(key in op for key in ("styleId", "level", "list")):
            patched = patch_paragraph_texts(
                entry_xml=block.original_xml,
                new_text=str(op["text"]),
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

    for key in ("styleId", "level"):
        if key in op:
            model[key] = op[key]

    if "list" in op:
        model["list"] = _resolve_list_spec(
            list_spec=op["list"],
            kind=None,
            fallback_ilvl=(model.get("list") or {}).get("ilvl", 0),
            parsed=parsed,
            options=options,
        )

    item["final"] = {"kind": "generated", "block": model}
    return None


def _apply_edit_ops(parsed, ops: list[dict], options: dict) -> list[dict]:
    """Apply a sequence of document edit operations"""
    items = _original_items(parsed=parsed)

    for op in ops:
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
                indexes = _find_item_indexes(items=items, target=op.get("target"))

                if len(indexes) != 1:
                    raise ValueError("insert before or after targets exactly one block")

                idx = indexes[0]
                source = items[idx]["sourceBlock"]

                if source.sdt_shell and "group" in source.sdt_shell:
                    for item in new:
                        item["final"]["sdtAnchor"] = source.docx_index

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
            source = items[idx]["sourceBlock"]

            if source.sdt_shell and "group" in source.sdt_shell:
                for item in new:
                    item["final"]["sdtAnchor"] = source.docx_index

            if new:
                new[0]["final"]["sourceIndex"] = source.docx_index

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

            item = items[idxs[0]]
            _apply_set(item=item, op=op, parsed=parsed, options=options)
            item["final"]["sourceIndex"] = item["sourceBlock"].docx_index

        else:
            raise ValueError("edit op must be insert, replace, delete, or set")

    return [item["final"] for item in items]


def _merge_options(base: dict | None) -> dict:
    """Copy document options into a mutable dictionary"""

    if base is None:
        return {}

    return copy.deepcopy(base)


def _write_result(path: Path, data: bytes, command: str, *, changed: str, resource: str) -> ToolResult:
    """Write a DOCX and return a result with a fresh block summary"""
    parsed = parse_docx(data=data)
    existed = path.exists()
    atomic_write_bytes(path=path.resolve(), data=data)
    effect_kind = "create"

    if existed:
        effect_kind = "modify"

    visible = [b for b in parsed.blocks if not b.hidden]
    return ToolResult(
        name="docx",
        status="ok",
        exit_code=0,
        command=command,
        output=f"DOCX {changed}: {path} · {len(data)} bytes · {len(visible)} blocks. Re-read only if you need current block ids/content",
        result_kind="office",
        data={"path": str(path)},
        effects=(ResourceEffect(kind=effect_kind, resource=resource, metadata={"resource_type": "filesystem"}),),
        artifacts=(ArtifactRef(kind="office", path=str(path)),),
    )


def _document_path(*, path: str) -> Path:
    """Resolve the path used for both DOCX execution and permission checks"""
    target = resolve_path(path=path, extensions=(".docx",))

    if target.suffix.lower() != ".docx":
        target = checked_path(path=target.with_suffix(".docx"))

    return target


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Assess the filesystem risk of a requested DOCX operation"""
    args = call.args
    action = args["action"]
    path = _document_path(path=args["path"])
    paths = [path]

    if "jsonPath" in args:
        source = resolve_path(path=args["jsonPath"], extensions=(".json",))
        paths.extend((source, source.resolve().parent))

    if action == "export_json":
        paths.append(checked_path(path=path.with_suffix(".json")))

    risk = "read_only"

    if action in {"create", "edit", "export_json"}:
        risk = "tool"
        workspace = Path(get_working_dir()).resolve()

        for resource in paths:
            resolved = resource.resolve()

            if not resolved.is_relative_to(workspace) or is_protected_path(path=resolved):
                risk = "destructive"
                break

    return PermissionRequest(
        risk=RiskAssessment(level=risk, facts=(f"DOCX action: {action}",)),
        operation="docx",
        resources=tuple(str(resource) for resource in paths),
        parameters={"action": action},
    )


def docx(call: ToolCall) -> ToolResult:
    """Create, edit, inspect, or export a DOCX document"""
    args = call.args
    action = args["action"]
    path_str = args["path"]

    try:
        path = _document_path(path=path_str)

        if action == "create":
            if path.exists() and not args.get("overwrite", True):
                raise ValueError(f"file already exists: {path}")

            source = None

            if "jsonPath" in args:
                source = resolve_path(path=args["jsonPath"], extensions=(".json",))
                args = load_document_json(source=source, destination=path, schema=_DOCX_JSON_SCHEMA)

                if "parts" in args:
                    return _write_result(
                        path=path, data=package_from_json(parts=args["parts"]), command=call.command,
                        changed="created", resource=path_str,
                    )

            parsed = parse_docx(data=build_blank_docx(east_asia_font=args.get("eastAsiaFont")))
            options = _merge_options(base=args.get("options"))
            blocks = _blocks_to_final(
                blocks=args.get("blocks") or [], parsed=parsed, options=options, json_source=source,
            )

            if not blocks:
                blocks = [{"kind": "original", "docxIndex": 0}]

            data = save_docx(parsed=parsed, final_blocks=blocks, options=options)
            return _write_result(path=path, data=data, command=call.command, changed="created", resource=path_str)

        if not path.is_file():
            raise ValueError(f"DOCX file not found: {path_str}")

        data = path.read_bytes()
        parsed = parse_docx(data=data)

        if action == "export_json":
            return export_document_json(call=call, source=path, data=data)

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
                        raise ValueError(
                            f"DOCX target not found: {raw!r}. Re-read the document for current block ids"
                        )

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
                effects=(ResourceEffect(kind="read", resource=str(path), metadata={"resource_type": "filesystem"}),),
            )

        options = _merge_options(base=args.get("options"))
        final_blocks = _apply_edit_ops(parsed=parsed, ops=args["ops"], options=options)
        data = save_docx(parsed=parsed, final_blocks=final_blocks, options=options)
        return _write_result(path=path, data=data, command=call.command, changed="updated", resource=path_str)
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


_CELL_MARGINS_SCHEMA = {
    "type": "object",
    "properties": {side: NONNEGATIVE_TWIPS for side in ("top", "left", "bottom", "right")},
    "additionalProperties": False,
}
_CELL_FORMAT_SCHEMA = {
    "type": "object",
    "properties": {
        "align": {"type": "string", "enum": ["left", "center", "right", "justify", "both"]},
        "spaceBefore": NONNEGATIVE_TWIPS,
        "spaceAfter": NONNEGATIVE_TWIPS,
        "lineSpacing": {"type": "number", "exclusiveMinimum": 0},
        "lineRawTwips": {"type": "integer", "minimum": 1},
        "lineRule": {"type": "string", "enum": ["auto", "exact", "atLeast"]},
        **{key: {"type": "integer"} for key in ("indentLeft", "indentRight", "indentFirstLine")},
    },
    "additionalProperties": False,
    "if": {"required": ["lineRule"], "properties": {"lineRule": {"enum": ["exact", "atLeast"]}}},
    "then": {"required": ["lineRawTwips"]},
}
_CELL_PARAGRAPHS_SCHEMA = {
    "type": "array",
    "items": {
        "anyOf": [{"type": "object"}, {"type": "string"}],
        "properties": {
            "text": {"type": "string"},
            "runs": {"type": "array", "items": {"anyOf": [{"type": "object"}, {"type": "string"}]}},
            "format": _CELL_FORMAT_SCHEMA,
        },
        "if": {"type": "object"},
        "then": {"oneOf": [{"required": ["text"]}, {"required": ["runs"]}]},
    },
}
_TABLE_LAYOUT_PROPERTIES = {
    **TABLE_PROPERTIES,
    "cellMargins": _CELL_MARGINS_SCHEMA,
    "cellSpacing": NONNEGATIVE_TWIPS,
}
_CELL_FORMAT_PROPERTIES = {**CELL_STYLE, 'margins': _CELL_MARGINS_SCHEMA, 'format': _CELL_FORMAT_SCHEMA}
_CELL_CONTENT = {'text': {'type': 'string'}, 'paras': _CELL_PARAGRAPHS_SCHEMA}
_CELL_CREATE = {
    'anyOf': [
        {'type': 'string'},
        {'type': 'object', 'properties': {
            **_CELL_FORMAT_PROPERTIES, **_CELL_CONTENT, 'colSpan': POSITIVE_TWIPS,
            'vMerge': {'enum': ['restart', 'continue']},
        }, 'oneOf': [{'required': ['text']}, {'required': ['paras']}, {
            'required': ['vMerge'], 'properties': {'vMerge': {'const': 'continue'}},
            'not': {'anyOf': [{'required': ['text']}, {'required': ['paras']}]},
        }]},
    ],
}
_TABLE_PATCH = object_schema(properties={
    **_TABLE_LAYOUT_PROPERTIES,
    'rowFormats': indexed_schema(entry=object_schema(properties=_CELL_FORMAT_PROPERTIES)),
    'columnFormats': indexed_schema(entry=object_schema(properties=_CELL_FORMAT_PROPERTIES)),
    'structure': structure_schema(cell=_CELL_CREATE),
    'cells': {'type': 'array', 'items': object_schema(properties={
        'row': NONNEGATIVE_TWIPS, 'column': NONNEGATIVE_TWIPS, **_CELL_FORMAT_PROPERTIES, **_CELL_CONTENT,
    }, required=['row', 'column'], **{'not': {'required': ['text', 'paras']}})},
}, **TABLE_CONFLICTS)
_DOCX_BLOCKS = {"type": "array", "items": {"anyOf": [{"type": "object"}, {"type": "string"}]}}
_DOCX_EDIT_OPS = {
    "type": "array",
    "description": "Required for edit. Targets use current bN ids",
    "items": {
        "type": "object",
        "properties": {"blocks": _DOCX_BLOCKS, "table": {"type": "object"}, "chart": {"type": "object"}},
    },
}
_DOCX_MODEL_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["create", "edit", "inspect", "export_json"]},
        "path": {"type": "string"},
        "jsonPath": {"type": "string"},
        "blocks": {**_DOCX_BLOCKS, "description": "Strings are paragraphs"},
        "ops": _DOCX_EDIT_OPS,
        "target": {"description": "Block id/index or array; omit for metadata"},
        "options": {"type": "object", "description": "Document options"},
        "includeRaw": {"type": "boolean", "description": "Expensive raw OOXML inspection", "default": False},
        "includeMedia": {"type": "boolean", "description": "Expensive media inspection", "default": False},
        "includeMeta": {"type": "boolean", "description": "Include metadata"},
        "overwrite": {"type": "boolean"},
        "eastAsiaFont": {"type": "string"},
    },
    "required": ["action", "path"],
}
_DOCX_BLOCKS_SCHEMA = {
    **_DOCX_BLOCKS,
    'items': {
        **_DOCX_BLOCKS['items'],
        'properties': {'path': {'type': 'string'}},
        'allOf': [
            {'if': {'type': 'object', 'required': ['type'], 'properties': {'type': {'const': 'table'}}}, 'then': {
                'required': ['rows'], **TABLE_CONFLICTS,
                'properties': {
                    **_TABLE_LAYOUT_PROPERTIES, 'header': {'type': 'boolean'},
                    'rows': {'type': 'array', 'minItems': 1, 'items': {'type': 'array', 'minItems': 1, 'items': _CELL_CREATE}},
                },
            }},
            {'if': {'type': 'object', 'required': ['type'], 'properties': {'type': {'const': 'chart'}}}, 'then': CHART_CREATE_SCHEMA},
        ],
    },
}


_DOCX_JSON_SCHEMA = document_json_schema(format_name="docx", recipe={
    "blocks": _DOCX_BLOCKS_SCHEMA,
    "options": _DOCX_MODEL_SCHEMA["properties"]["options"],
    "eastAsiaFont": _DOCX_MODEL_SCHEMA["properties"]["eastAsiaFont"],
})

TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="docx",
        description="Create, edit, inspect, or export DOCX to JSON. Load the docx-mastery skill for syntax and examples",
        model_input_schema=_DOCX_MODEL_SCHEMA,
        input_schema={
            **_DOCX_MODEL_SCHEMA,
            "allOf": [
                {"if": {"properties": {"action": {"const": "edit"}}}, "then": {"required": ["ops"]}},
                {"if": {"required": ["jsonPath"]}, "then": {"properties": {
                    "action": {"const": "create"}, "blocks": False, "options": False, "eastAsiaFont": False, "ops": False,
                }}},
            ],
            "properties": {
                **_DOCX_MODEL_SCHEMA["properties"],
                "blocks": {**_DOCX_MODEL_SCHEMA["properties"]["blocks"], **_DOCX_BLOCKS_SCHEMA},
                "ops": {
                    **_DOCX_EDIT_OPS,
                    "items": {
                        **_DOCX_EDIT_OPS["items"],
                        "properties": {
                            "blocks": _DOCX_BLOCKS_SCHEMA,
                            'table': _TABLE_PATCH,
                            'chart': CHART_PATCH_SCHEMA,
                        },
                        'if': {'anyOf': [{'required': ['table']}, {'required': ['chart']}] },
                        "then": {
                            "properties": {"op": {"const": "set"}},
                            "required": ["op"],
                            'not': {'anyOf': [{'required': ['table', 'chart']}, *[{'required': [key]} for key in ('text', 'runs', 'format', 'styleId', 'level', 'list', 'blocks')]]},
                        },
                    },
                },
            },
        },
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM}), scheduling="serial", stream_phase="inline", allowed_roles=frozenset({"implement"}), streamed_write_capable=True),
        category="files",
        result_kind="office",
        nonblank_arguments=("path", "jsonPath"),
    ),
    handler=docx,
    permission_assessor=assess_permission,
)
