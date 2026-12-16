from __future__ import annotations

import math
import os
import shutil
import subprocess
from base64 import b64decode, b64encode
from collections.abc import Iterator
from copy import deepcopy
from functools import lru_cache
from html import escape
from io import BytesIO
from itertools import cycle, groupby
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from necli.infrastructure.documents.pptx.archive import resolve_target
from necli.infrastructure.documents.pptx.charts import CHART_PALETTE
from necli.infrastructure.documents.pptx.engine import PptxDocument, PptxError
from necli.infrastructure.documents.pptx.models import Element, TextBody
from necli.infrastructure.documents.pptx.xmlutil import hex_to_rgba


def emu_to_px(value: float, scale: float = 1.0) -> float:
    """Convert English Metric Units to pixels at the requested render scale"""

    return float(value) / 9525 * scale


def pt_to_px(value: float, scale: float = 1.0) -> float:
    """Convert typographic points to pixels at the requested render scale"""

    return float(value) * 96.0 / 72.0 * scale


def _fill(fill: dict[str, Any] | None, scale: float = 1.0) -> dict[str, Any]:
    """Normalize model fill data into renderer fill properties"""

    if not fill:
        return {"type": "none"}

    fill_type = fill.get("type")
    if fill_type == "none":
        return {"type": "none"}

    if fill_type == "solid":
        return {"type": "solid", "color": fill.get("color", "#000000")}

    if fill_type == "gradient":
        return {
            "type": "gradient",
            "stops": fill.get("stops", []),
            "angle": fill.get("angle", 0),
            "path": fill.get("path"),
        }

    if fill_type == "pattern":
        return {
            "type": "pattern",
            "fg": fill.get("fg", "#000000"),
            "bg": fill.get("bg", "#FFFFFF"),
            "preset": fill.get("preset", "pct5"),
        }

    if fill_type == "image":
        image = {"type": "image", "media_ref": fill.get("media_ref"), "rel_id": fill.get("rel_id")}
        if "tile" in fill:
            tile = fill["tile"]
            image["tile"] = {
                **tile,
                "tx": emu_to_px(value=tile["tx"], scale=scale),
                "ty": emu_to_px(value=tile["ty"], scale=scale),
                "sx": tile["sx"] * scale,
                "sy": tile["sy"] * scale,
            }

        return image

    raise PptxError(f"unsupported fill type: {fill_type}")


def _stroke(stroke: dict[str, Any] | None, scale: float) -> dict[str, Any] | None:
    """Normalize model stroke data into renderer stroke properties"""

    if not stroke:
        return None

    fill = stroke.get("fill", {})
    if fill.get("type") == "none":
        return None

    color = fill.get("color", "#000000")
    return {
        "color": color,
        "fill": _fill(fill=fill),
        "width": max(
            0.5,
            emu_to_px(value=stroke.get("width", 12700), scale=scale),
        ),
        "dash": stroke.get("dash"),
        "cap": stroke.get("cap"),
        "head_end": stroke.get("head_end"),
        "tail_end": stroke.get("tail_end"),
    }


@lru_cache(maxsize=256)
def _font(size: int, family: str, bold: bool = False, italic: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Resolve the requested font family and style for text measurement and raster output"""

    family = family.split(",")[0].strip().strip("'\"")
    candidates = []
    matcher = shutil.which(cmd="fc-match")
    if matcher:
        style = "Regular"
        if bold and italic:
            style = "Bold Italic"
        elif bold:
            style = "Bold"
        elif italic:
            style = "Italic"

        result = subprocess.run(
            args=[matcher, "-f", "%{file}", f"{family}:style={style}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout:
            candidates.append(result.stdout)

    font_directory = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates.append(str(font_directory / f"{family}.ttf"))
    windows_name = {"arial": "arial", "consolas": "consola"}.get(family.lower())
    if windows_name:
        suffix = ""
        if bold and italic:
            suffix = "bi"
        elif bold:
            suffix = "bd"
            if windows_name == "consola":
                suffix = "b"
        elif italic:
            suffix = "i"

        candidates.append(str(font_directory / f"{windows_name}{suffix}.ttf"))

    candidates.extend([family, "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"])
    for candidate in candidates:
        try:
            return ImageFont.truetype(font=candidate, size=max(1, size))
        except OSError:
            continue

    return ImageFont.load_default(size=max(1, size))


@lru_cache(maxsize=4096)
def _glyph_font(font: ImageFont.FreeTypeFont | ImageFont.ImageFont, character: str) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Use a symbol-capable font when the requested font returns its missing glyph"""
    if ord(character) >= 128 and isinstance(font, ImageFont.FreeTypeFont):
        if bytes(font.getmask(text=character)) == bytes(font.getmask(text="\U0010ffff")):
            return _font(size=font.size, family="DejaVu Sans")

    return font


def _font_segments(run: dict[str, Any], text: str) -> Iterator[tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, str]]:
    """Resolve contiguous glyphs that can be drawn together with the same font"""
    font = _font(
        size=max(1, round(run["font_size"])), family=run["font_family"], bold=run["bold"], italic=run["italic"],
    )
    for selected, characters in groupby(iterable=text, key=lambda character: _glyph_font(font=font, character=character)):
        yield selected, "".join(characters)


def _run_width(run: dict[str, Any], text: str) -> float:
    """Measure a styled run using the same glyph fonts used by the raster output"""
    return sum(font.getlength(text=segment) for font, segment in _font_segments(run=run, text=text)) + max(0, len(text) - 1) * run["letter_spacing"]


def _number_marker(number: int, kind: str) -> str:
    """Format common DrawingML automatic numbering styles"""

    value = str(number)
    if kind.startswith("alpha"):
        value = ""
        while number > 0:
            number -= 1
            value = chr(ord("a") + number % 26) + value
            number //= 26

        if kind.startswith("alphaUc"):
            value = value.upper()
    elif kind.startswith("roman"):
        value = ""
        for amount, numeral in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
            while number >= amount:
                value += numeral
                number -= amount

        if kind.startswith("romanUc"):
            value = value.upper()

    if kind.endswith("ParenBoth"):
        return f"({value})"
    if kind.endswith("ParenR"):
        return f"{value})"
    if kind.endswith("Plain"):
        return value

    return f"{value}."


def _text_layout_at_scale(
    body: TextBody, width: float, height: float, scale: float, font_scale: float
) -> dict[str, Any]:
    """Measure and wrap styled text runs at a specified font scale"""

    inset = body.insets or {"l": 91440, "t": 45720, "r": 91440, "b": 45720}
    left = emu_to_px(value=inset.get("l", 0), scale=scale)
    top = emu_to_px(value=inset.get("t", 0), scale=scale)
    right = emu_to_px(value=inset.get("r", 0), scale=scale)
    bottom = emu_to_px(value=inset.get("b", 0), scale=scale)
    lines: list[dict[str, Any]] = []
    cursor = top
    counters: dict[int, int] = {}
    max_width = 0.0
    for paragraph_index, paragraph in enumerate(body.paragraphs):
        cursor += pt_to_px(value=paragraph.space_before or 0, scale=scale)
        runs: list[dict[str, Any]] = []
        for run in paragraph.runs:
            font_size = run.font_size
            if font_size is None:
                font_size = 18.0

            runs.append({
                "text": run.text,
                "font_size": pt_to_px(value=font_size, scale=scale) * font_scale,
                "font_family": run.font_family or "Aptos, Calibri, sans-serif",
                "color": run.color or "#000000",
                "bold": bool(run.bold),
                "italic": bool(run.italic),
                "underline": bool(run.underline),
                "letter_spacing": pt_to_px(value=run.letter_spacing or 0, scale=scale) * font_scale,
            })

        bullet = paragraph.bullet
        if bullet and bullet.get("type") != "none":
            marker = bullet.get("char", "•")
            if bullet.get("type") == "number":
                level = paragraph.level or 0
                counters[level] = counters.get(level, bullet.get("start_at", 1) - 1) + 1
                for deeper in list(counters):
                    if deeper > level:
                        del counters[deeper]

                marker = _number_marker(number=counters[level], kind=bullet.get("num_type", "arabicPeriod"))

            marker_run = {
                "font_size": pt_to_px(value=18.0, scale=scale) * font_scale,
                "font_family": "Aptos, Calibri, sans-serif",
                "color": "#000000",
                "bold": False,
                "italic": False,
                "underline": False,
                "letter_spacing": 0.0,
            }
            if runs:
                marker_run.update(runs[0])

            marker_run["text"] = marker + " "
            runs.insert(0, marker_run)

        margin = emu_to_px(value=paragraph.mar_l or 0, scale=scale)
        indent = emu_to_px(value=paragraph.indent or 0, scale=scale)
        wrapped: list[list[dict[str, Any]]] = [[]]
        widths = [0.0]
        for run in runs:
            for character in run["text"].replace("\x0b", "\n"):
                if character == "\n":
                    wrapped.append([])
                    widths.append(0.0)
                    continue

                current = wrapped[-1]
                previous_width = 0.0
                if current and all(current[-1][key] == run[key] for key in ("font_size", "font_family", "color", "bold", "italic", "underline", "letter_spacing")):
                    previous_width = _run_width(run=current[-1], text=current[-1]["text"])
                    combined = current[-1]["text"] + character
                else:
                    combined = character

                addition = _run_width(run=run, text=combined) - previous_width
                line_indent = 0.0
                if len(wrapped) == 1:
                    line_indent = indent

                capacity = max(1.0, width - right - left - margin - line_indent)
                if body.wrap is not False and current and widths[-1] + addition > capacity:
                    split = -1
                    for index, piece in enumerate(current):
                        if " " in piece["text"]:
                            split = index

                    if split >= 0 and not character.isspace():
                        piece = current[split]
                        prefix, _, suffix = piece["text"].rpartition(" ")
                        moved = []
                        if suffix:
                            moved.append({**piece, "text": suffix})

                        moved.extend(current[split + 1:])
                        current[split:] = []
                        if prefix:
                            current.append({**piece, "text": prefix})

                        wrapped.append(moved)
                        widths[-1] = sum(_run_width(run=part, text=part["text"]) for part in current)
                        widths.append(sum(_run_width(run=part, text=part["text"]) for part in moved))
                    else:
                        wrapped.append([])
                        widths.append(0.0)

                    current = wrapped[-1]
                    previous_width = 0.0
                    combined = character
                    if current and all(current[-1][key] == run[key] for key in ("font_size", "font_family", "color", "bold", "italic", "underline", "letter_spacing")):
                        previous_width = _run_width(run=current[-1], text=current[-1]["text"])
                        combined = current[-1]["text"] + character

                    addition = _run_width(run=run, text=combined) - previous_width
                    if character.isspace() and not current:
                        continue

                if previous_width:
                    current[-1]["text"] = combined
                else:
                    current.append({**run, "text": character})

                widths[-1] += addition

        for index, line_runs in enumerate(wrapped):
            default_size = pt_to_px(value=18.0, scale=scale) * font_scale
            if line_runs:
                default_size = max(run["font_size"] for run in line_runs)

            ascent = 0.0
            for run in line_runs:
                font = _font(size=max(1, round(run["font_size"])), family=run["font_family"], bold=run["bold"], italic=run["italic"])
                ascent = max(ascent, font.getmetrics()[0])

            if not ascent:
                ascent = default_size

            line_height = default_size * (paragraph.line_height or 120.0) / 100
            if paragraph.line_exact is not None:
                line_height = pt_to_px(value=paragraph.line_exact, scale=scale) * font_scale

            line_x = left + margin
            if index == 0:
                line_x += indent

            lines.append({
                "x": line_x,
                "y": cursor + ascent,
                "height": line_height,
                "width": widths[index],
                "runs": line_runs,
                "align": paragraph.align or "left",
                "paragraph_index": paragraph_index,
            })
            max_width = max(max_width, line_x + widths[index] + right)
            cursor += line_height

        if paragraph_index + 1 < len(body.paragraphs):
            cursor += pt_to_px(value=paragraph.space_after or 0, scale=scale)

    content_height = cursor - top
    dy = 0.0
    if body.anchor == "middle":
        dy = max(0.0, (height - top - bottom - content_height) / 2)
    elif body.anchor == "bottom":
        dy = max(0.0, height - top - bottom - content_height)

    for line in lines:
        line["y"] += dy

    return {
        "insets": {"l": left, "t": top, "r": right, "b": bottom},
        "lines": lines,
        "height": content_height,
        "width": max_width,
        "wrap": body.wrap is not False,
    }


def _text_layout(
    body: TextBody | None, width: float, height: float, scale: float
) -> dict[str, Any] | None:
    """Lay out styled text runs into positioned render lines within an element box"""

    if body is None:
        return None

    font_scale = 1.0
    if body.font_scale is not None:
        font_scale = max(0.01, body.font_scale)

    layout = _text_layout_at_scale(body=body, width=width, height=height, scale=scale, font_scale=font_scale)
    if body.autofit == "shrink" and (layout["height"] + layout["insets"]["t"] + layout["insets"]["b"] > height or layout["width"] > width):
        low = 0.01
        high = font_scale
        for _ in range(12):
            middle = (low + high) / 2
            trial = _text_layout_at_scale(body=body, width=width, height=height, scale=scale, font_scale=middle)
            if trial["height"] + trial["insets"]["t"] + trial["insets"]["b"] <= height and trial["width"] <= width:
                low = middle
                layout = trial
            else:
                high = middle

    return layout


def _data_uri(document: PptxDocument, media_ref: str | None) -> str | None:
    """Load a presentation media part and return it as a MIME-aware data URI"""

    if not media_ref:
        return None

    data = document.archive.read_bytes(path=media_ref)
    if not data:
        return None

    ext = media_ref.rsplit(".", 1)[-1].lower()
    mime = {
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "png": "image/png",
        "gif": "image/gif",
        "svg": "image/svg+xml",
        "webp": "image/webp",
    }.get(ext, "application/octet-stream")
    return f"data:{mime};base64,{b64encode(s=data).decode(encoding='ascii')}"


def _node(
    element: Element, viewport: dict[str, float], document: PptxDocument,
    relations: dict[str, str],
) -> dict[str, Any]:
    """Convert one presentation model element into a renderer node"""

    scale = viewport["scale"]
    rect = element.transform.offset
    box = {
        "x": emu_to_px(value=rect.x, scale=scale),
        "y": emu_to_px(value=rect.y, scale=scale),
        "width": emu_to_px(value=rect.cx, scale=scale),
        "height": emu_to_px(value=rect.cy, scale=scale),
    }
    opacity = 1.0
    if element.opacity is not None:
        opacity = element.opacity

    node: dict[str, Any] = {
        "id": element.id,
        "type": element.type,
        "name": element.name,
        "box": box,
        "rotation": float(element.transform.rot) / 60000.0,
        "flip_h": element.transform.flip_h,
        "flip_v": element.transform.flip_v,
        "fill": _fill(fill=element.fill, scale=scale),
        "stroke": _stroke(stroke=element.stroke, scale=scale),
        "opacity": opacity,
        "scale": scale,
    }
    if node["fill"].get("type") == "image":
        media_ref = relations.get(node["fill"].get("rel_id")) or node["fill"].get("media_ref")
        node["fill"]["data_uri"] = _data_uri(document=document, media_ref=media_ref)

    if node["stroke"] and node["stroke"]["fill"].get("type") == "image":
        stroke_fill = node["stroke"]["fill"]
        media_ref = relations.get(stroke_fill.get("rel_id")) or stroke_fill.get("media_ref")
        stroke_fill["data_uri"] = _data_uri(document=document, media_ref=media_ref)

    if element.type in {"shape", "text", "connector"}:
        node.update(
            {
                "geometry": element.preset_geometry or "rect",
                "adjust": element.adjust,
                "text": _text_layout(
                    body=element.text,
                    width=box["width"],
                    height=box["height"],
                    scale=scale,
                ),
            }
        )
    elif element.type == "picture":
        node.update(
            {
                "media_ref": element.media_ref,
                "data_uri": _data_uri(
                    document=document,
                    media_ref=element.media_ref,
                ),
                "src_rect": element.src_rect,
            }
        )
    elif element.type == "group":
        node["children"] = [
            _node(element=child, viewport=viewport, document=document, relations=relations)
            for child in element.children
        ]
        if element.child_offset and element.child_offset.cx and element.child_offset.cy:
            child = element.child_offset
            node["child_box"] = {
                "x": emu_to_px(value=child.x, scale=scale),
                "y": emu_to_px(value=child.y, scale=scale),
                "width": emu_to_px(value=child.cx, scale=scale),
                "height": emu_to_px(value=child.cy, scale=scale),
            }
    elif element.type == "table":
        node["columns"] = [
            emu_to_px(value=value, scale=scale) for value in element.col_widths
        ]
        node["rows"] = [
            emu_to_px(value=value, scale=scale) for value in element.row_heights
        ]
        cells: list[list[dict[str, Any]]] = []
        for row_index, row in enumerate(element.rows):
            rendered_row: list[dict[str, Any]] = []
            for column_index, cell in enumerate(row):
                width = 0
                if column_index < len(node["columns"]):
                    width = node["columns"][column_index]

                height = 0
                if row_index < len(node["rows"]):
                    height = node["rows"][row_index]

                width = sum(node["columns"][column_index:column_index + cell.get("grid_span", 1)])
                height = sum(node["rows"][row_index:row_index + cell.get("row_span", 1)])
                cell_fill = _fill(fill=cell.get("fill"))
                if cell_fill.get("type") == "image":
                    media_ref = relations.get(cell_fill.get("rel_id")) or cell_fill.get("media_ref")
                    cell_fill["data_uri"] = _data_uri(document=document, media_ref=media_ref)

                rendered_row.append(
                    {
                        "text": _text_layout(
                            body=cell.get("text"),
                            width=width,
                            height=height,
                            scale=scale,
                        ),
                        "fill": cell_fill,
                        "merged": bool(cell.get("merged")),
                        "grid_span": cell.get("grid_span", 1),
                        "row_span": cell.get("row_span", 1),
                    }
                )

            cells.append(rendered_row)

        node["cells"] = cells
    elif element.type == "chart":
        node["chart"] = element.chart or {}
    else:
        node["kind"] = element.kind or "unknown"

    return node


def build_render_slide(
    document: PptxDocument, slide_index: int, fit_width_px: int = 1280
) -> dict[str, Any]:
    """Build the complete renderer tree for one slide at a target preview width"""

    slide = document.slide(index=slide_index)
    if document.deck.size.cx <= 0 or document.deck.size.cy <= 0:
        raise PptxError("slide dimensions must be positive")

    if fit_width_px <= 0:
        raise PptxError("preview width must be positive")

    scale = fit_width_px / emu_to_px(value=document.deck.size.cx)
    viewport = {
        "scale": scale,
        "width": fit_width_px,
        "height": emu_to_px(value=document.deck.size.cy, scale=scale),
    }
    background = _fill(fill=slide.background or {"type": "solid", "color": "#FFFFFF"}, scale=scale)
    nodes = []
    for path, elements in (*slide.inherited_drawings, (slide.path, slide.elements)):
        relations = {
            key: resolve_target(base_part=path, target=relation.target)
            for key, relation in document.archive.read_rels(part_path=path).items()
            if relation.target_mode != "External"
        }
        if path == slide.path and background.get("type") == "image":
            media_ref = background.get("media_ref") or relations.get(background.get("rel_id"))
            background["data_uri"] = _data_uri(document=document, media_ref=media_ref)

        nodes.extend(
            _node(element=element, viewport=viewport, document=document, relations=relations)
            for element in elements
        )

    return {"slide_index": slide_index, "size": viewport, "background": background, "nodes": nodes}


def _svg_color(color: str) -> tuple[str, float]:
    """Separate an RGBA hex colour into portable SVG colour and opacity attributes"""

    if color.startswith("#") and len(color) == 9:
        rgba = hex_to_rgba(color=color)
        return color[:7], rgba[3] / 255

    return color, 1.0


def _stroke_dashes(stroke: dict[str, Any]) -> tuple[float, ...]:
    """Scale DrawingML preset dash lengths by the width of the line"""
    pattern = {
        "dash": (4, 3), "dot": (1, 3), "dashDot": (4, 3, 1, 3),
        "lgDash": (8, 3), "lgDashDot": (8, 3, 1, 3), "lgDashDotDot": (8, 3, 1, 3, 1, 3),
        "sysDash": (3, 1), "sysDot": (1, 1), "sysDashDot": (3, 1, 1, 1), "sysDashDotDot": (3, 1, 1, 1, 1, 1),
    }.get(stroke.get("dash"), ())
    return tuple(part * max(0.1, stroke["width"]) for part in pattern)


def _svg_style(
    fill: dict[str, Any], stroke: dict[str, Any] | None, opacity: float
) -> str:
    """Convert renderer fill, stroke, and opacity properties into SVG attributes"""

    fill_type = fill.get("type")
    if fill_type == "solid":
        color, alpha = _svg_color(color=fill.get("color", "#000000"))
        style = f'fill="{escape(s=color)}" fill-opacity="{alpha:.3f}"'
    elif fill_type == "none":
        style = 'fill="none"'
    else:
        style = f'fill="{escape(s=fill.get("bg", "#FFFFFF"))}"'

    if stroke:
        color, alpha = _svg_color(color=stroke["color"])
        style += f' stroke="{escape(s=color)}" stroke-opacity="{alpha:.3f}" stroke-width="{stroke["width"]:.2f}"'
        cap = {"flat": "butt", "rnd": "round", "sq": "square"}.get(stroke.get("cap"), "butt")
        style += f' stroke-linecap="{cap}"'
        dashes = _stroke_dashes(stroke=stroke)
        if dashes:
            style += f' stroke-dasharray="{" ".join(map(str, dashes))}"'
    else:
        style += ' stroke="none"'

    if opacity < 0.999:
        style += f' opacity="{max(0, min(1, opacity)):.3f}"'

    return style


def _svg_transform(node: dict[str, Any]) -> str:
    """Build SVG transforms for rotation and flips around an element centre"""

    rotation = node.get("rotation")
    flip_h = node.get("flip_h")
    flip_v = node.get("flip_v")
    if not rotation and not flip_h and not flip_v:
        return ""

    box = node["box"]
    x = box["x"]
    y = box["y"]
    width = box["width"]
    height = box["height"]
    transforms: list[str] = []
    if rotation:
        transforms.append(
            f"rotate({node['rotation']:.3f} {x + width / 2:.3f} {y + height / 2:.3f})"
        )

    if flip_h:
        transforms.append(f"translate({2 * x + width:.3f} 0) scale(-1 1)")

    if flip_v:
        transforms.append(f"translate(0 {2 * y + height:.3f}) scale(1 -1)")

    return f' transform="{" ".join(transforms)}"'


def _text_svg(layout: dict[str, Any] | None, x: float, y: float, width: float) -> str:
    """Serialize positioned text layout runs into SVG text elements"""

    if not layout:
        return ""

    output: list[str] = []
    for line in layout.get("lines", []):
        dx = x + line["x"]
        align = line.get("align")
        if align == "center":
            dx = x + (line["x"] + width - layout["insets"]["r"]) / 2
        elif align == "right":
            dx = x + width - layout["insets"]["r"]

        anchor = {"center": "middle", "right": "end"}.get(align, "start")
        run_xml = ""
        for run in line["runs"]:
            color, color_opacity = _svg_color(color=run["color"])
            attrs = f'font-family="{escape(s=run["font_family"])}" font-size="{run["font_size"]:.2f}" fill="{escape(s=color)}" fill-opacity="{color_opacity:.3f}"'
            if run.get("bold"):
                attrs += ' font-weight="700"'

            if run.get("italic"):
                attrs += ' font-style="italic"'

            if run.get("letter_spacing"):
                attrs += f' letter-spacing="{run["letter_spacing"]:.2f}"'

            decoration = ""
            if run.get("underline"):
                decoration = ' text-decoration="underline"'

            run_xml += f"<tspan {attrs}{decoration}>{escape(s=run['text'])}</tspan>"

        output.append(
            f'<text xml:space="preserve" x="{dx:.3f}" y="{line["y"] + y:.3f}" text-anchor="{anchor}">{run_xml}</text>'
        )

    return "".join(output)


def _tile_box(tile: dict[str, Any], box: dict[str, float], size: tuple[int, int]) -> tuple[float, float, int, int]:
    """Return the positioned tile rectangle in the fill's coordinate space"""

    alignment = {
        "tl": (0, 0), "t": (0.5, 0), "tr": (1, 0),
        "l": (0, 0.5), "ctr": (0.5, 0.5), "r": (1, 0.5),
        "bl": (0, 1), "b": (0.5, 1), "br": (1, 1),
    }
    ax, ay = alignment.get(tile["algn"], (0, 0))
    width = max(1, round(size[0] * tile["sx"]))
    height = max(1, round(size[1] * tile["sy"]))
    x = box["x"] + (box["width"] - width) * ax + tile["tx"]
    y = box["y"] + (box["height"] - height) * ay + tile["ty"]
    return x, y, width, height


def _paint_svg(fill: dict[str, Any], box: dict[str, float], definitions: list[str], name: str) -> str:
    """Serialize a model fill as an SVG paint and append its definitions"""

    kind = fill.get("type")
    if kind == "solid":
        return fill.get("color", "#000000")
    if kind == "none":
        return "none"

    identifier = f"{name}-{len(definitions) + 1}"
    if kind == "gradient" and fill.get("stops"):
        stops = ""
        for stop in sorted(fill["stops"], key=lambda stop: stop.get("pos", 0)):
            color, alpha = _svg_color(color=stop.get("color", "#000000"))
            position = max(0.0, min(1.0, float(stop.get("pos", 0)))) * 100
            stops += f'<stop offset="{position:.3f}%" stop-color="{escape(s=color)}" stop-opacity="{alpha:.3f}"/>'
        if fill.get("path"):
            definitions.append(f'<radialGradient id="{identifier}" cx="50%" cy="50%" r="50%">{stops}</radialGradient>')
        else:
            angle = math.radians(float(fill.get("angle", 0)))
            dx = math.cos(angle)
            dy = math.sin(angle)
            distance = (abs(dx) * box["width"] + abs(dy) * box["height"]) / 2
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            definitions.append(f'<linearGradient id="{identifier}" gradientUnits="userSpaceOnUse" x1="{cx - dx * distance}" y1="{cy - dy * distance}" x2="{cx + dx * distance}" y2="{cy + dy * distance}">{stops}</linearGradient>')

        return f"url(#{identifier})"

    if kind == "pattern":
        tile = _pattern_tile(fill=fill)
        data = BytesIO()
        tile.save(fp=data, format="PNG")
        uri = b64encode(s=data.getvalue()).decode(encoding="ascii")
        definitions.append(f'<pattern id="{identifier}" patternUnits="userSpaceOnUse" x="{box["x"]}" y="{box["y"]}" width="{tile.width}" height="{tile.height}"><image href="data:image/png;base64,{uri}" width="{tile.width}" height="{tile.height}"/></pattern>')
        return f"url(#{identifier})"

    if kind == "image" and fill.get("data_uri") and box["width"] > 0 and box["height"] > 0:
        uri = escape(s=fill["data_uri"])
        x, y, width, height = box["x"], box["y"], box["width"], box["height"]
        columns = rows = 1
        tile = fill.get("tile")
        if tile:
            x, y, width, height = _tile_box(tile=tile, box=box, size=_raster_data(uri=fill["data_uri"]).size)
            if tile["flip"] in {"x", "xy"}:
                columns = 2

            if tile["flip"] in {"y", "xy"}:
                rows = 2

        definitions.append(f'<image id="{identifier}-image" href="{uri}" width="{width}" height="{height}" preserveAspectRatio="none"/>')
        images = "".join(
            f'<use href="#{identifier}-image" xlink:href="#{identifier}-image" transform="translate({2 * column * width} {2 * row * height}) scale({(-1) ** column} {(-1) ** row})"/>'
            for row in range(rows) for column in range(columns)
        )
        definitions.append(f'<pattern id="{identifier}" patternUnits="userSpaceOnUse" x="{x}" y="{y}" width="{columns * width}" height="{rows * height}">{images}</pattern>')
        return f"url(#{identifier})"

    return "none"


def _dashed_line(x: float, y: float, width: float, height: float, dashes: tuple[float, ...]) -> str:
    """Construct explicit dash segments for SVG and its rasterizer"""
    length = math.hypot(width, height)
    fragments = []
    start = 0.0
    for index, step in enumerate(cycle(dashes)):
        if start >= length:
            break

        end = min(start + step, length)
        if index % 2 == 0:
            fragments.append(f'M {x + width * start / length:.3f} {y + height * start / length:.3f} L {x + width * end / length:.3f} {y + height * end / length:.3f}')

        start = end

    return " ".join(fragments)


def _corner_rect_path(*, box: dict[str, float], geometry: str, adjust: dict[str, int]) -> str:
    """Build the outline of a preset rectangle with individually shaped corners"""
    x, y = box["x"], box["y"]
    right, bottom = x + box["width"], y + box["height"]
    short_side = max(0, min(box["width"], box["height"]))
    first_default, second_default = 16667, 0
    if geometry == "snip2DiagRect":
        first_default, second_default = 0, 16667
    elif geometry == "snipRoundRect":
        second_default = 16667

    if geometry in {"roundRect", "round1Rect", "snip1Rect"}:
        first = adjust.get("adj", first_default)
    else:
        first = adjust.get("adj1", first_default)

    first = short_side * min(50000, max(0, first)) / 100000
    second = short_side * min(50000, max(0, adjust.get("adj2", second_default))) / 100000
    if geometry == "roundRect":
        top_left, top_right, bottom_right, bottom_left = (first,) * 4
    elif geometry in {"round1Rect", "snip1Rect"}:
        top_left, top_right, bottom_right, bottom_left = 0, first, 0, 0
    elif geometry in {"round2SameRect", "snip2SameRect"}:
        top_left, top_right, bottom_right, bottom_left = first, first, second, second
    elif geometry in {"round2DiagRect", "snip2DiagRect"}:
        top_left, top_right, bottom_right, bottom_left = first, second, first, second
    else:
        top_left, top_right, bottom_right, bottom_left = first, second, 0, 0

    round_all = geometry.startswith("round")
    path = [f"M {x + top_left:.3f} {y:.3f}"]
    for start, end, size, rounded in (
        ((right - top_right, y), (right, y + top_right), top_right, round_all),
        ((right, bottom - bottom_right), (right - bottom_right, bottom), bottom_right, round_all),
        ((x + bottom_left, bottom), (x, bottom - bottom_left), bottom_left, round_all),
        ((x, y + top_left), (x + top_left, y), top_left, round_all or geometry == "snipRoundRect"),
    ):
        path.append(f"L {start[0]:.3f} {start[1]:.3f}")
        if size and rounded:
            path.append(f"A {size:.3f} {size:.3f} 0 0 1 {end[0]:.3f} {end[1]:.3f}")
        elif size:
            path.append(f"L {end[0]:.3f} {end[1]:.3f}")

    return " ".join([*path, "Z"])


def _shape_svg(
    node: dict[str, Any], definitions: list[str], parent_flip_h: bool = False, parent_flip_v: bool = False
) -> str:
    """Serialize one shape renderer node into SVG geometry"""

    box = node["box"]
    fill = node["fill"]
    stroke = node.get("stroke")
    opacity = node.get("opacity", 1)
    x = box["x"]
    y = box["y"]
    width = max(0, box["width"])
    height = max(0, box["height"])
    transform = _svg_transform(node=node)

    name = "paint"
    if fill.get("type") == "image":
        name = "img"

    paint = _paint_svg(fill=fill, box=box, definitions=definitions, name=name)
    if stroke:
        stroke = dict(stroke)
        stroke["color"] = _paint_svg(fill=stroke.get("fill", {"type": "solid", "color": stroke["color"]}), box=box, definitions=definitions, name="stroke")

    style = _svg_style(fill={"type": "solid", "color": paint}, stroke=stroke, opacity=opacity)

    geometry = node.get("geometry", "rect")
    if geometry == "ellipse":
        element = f'<ellipse cx="{x + width / 2:.3f}" cy="{y + height / 2:.3f}" rx="{width / 2:.3f}" ry="{height / 2:.3f}" {style}/>'
    elif geometry in {"arc", "pie", "chord"}:
        adjust = node.get("adjust") or {}
        start = math.radians(adjust.get("adj1", 0) / 60000)
        end = math.radians(adjust.get("adj2", 16200000) / 60000)
        delta = (end - start) % (2 * math.pi)
        x1 = x + width / 2 * (1 + math.cos(start))
        y1 = y + height / 2 * (1 + math.sin(start))
        x2 = x + width / 2 * (1 + math.cos(end))
        y2 = y + height / 2 * (1 + math.sin(end))
        path = f'M {x1:.3f} {y1:.3f} A {width / 2:.3f} {height / 2:.3f} 0 {int(delta > math.pi)} 1 {x2:.3f} {y2:.3f}'
        if geometry == "pie":
            path += f' L {x + width / 2:.3f} {y + height / 2:.3f} Z'
        elif geometry == "chord":
            path += ' Z'
        element = f'<path d="{path}" {style}/>'
    elif geometry in {"roundRect", "round1Rect", "round2SameRect", "round2DiagRect", "snip1Rect", "snip2SameRect", "snip2DiagRect", "snipRoundRect"}:
        path = _corner_rect_path(box=box, geometry=geometry, adjust=node.get("adjust") or {})
        element = f'<path d="{path}" {style}/>'
    elif geometry in {"chevron", "rightArrow"}:
        adjust = node.get("adjust") or {}
        head_adjustment = "adj2"
        if geometry == "chevron":
            head_adjustment = "adj"

        head = min(width, min(width, height) * max(0, adjust.get(head_adjustment, 50000) / 100000))
        points = [(x + width - head, y), (x + width, y + height / 2), (x + width - head, y + height)]
        if geometry == "chevron":
            points = [(x, y), *points, (x, y + height), (x + head, y + height / 2)]
        else:
            shaft = height * max(0, min(1, adjust.get("adj1", 50000) / 100000))
            top = y + (height - shaft) / 2
            bottom = top + shaft
            points = [(x, top), (x + width - head, top), *points, (x + width - head, bottom), (x, bottom)]

        vertices = " ".join(f"{px:.3f},{py:.3f}" for px, py in points)
        element = f'<polygon points="{vertices}" {style}/>'
    elif geometry in {"triangle", "rtTriangle"}:
        apex = x + width / 2
        if geometry == "rtTriangle":
            apex = x
        element = f'<path d="M {apex:.3f} {y:.3f} L {x + width:.3f} {y + height:.3f} L {x:.3f} {y + height:.3f} Z" {style}/>'
    elif geometry == "parallelogram":
        offset = min(width, min(width, height) * max(0, (node.get("adjust") or {}).get("adj", 25000) / 100000))
        element = f'<path d="M {x + offset:.3f} {y:.3f} H {x + width:.3f} L {x + width - offset:.3f} {y + height:.3f} H {x:.3f} Z" {style}/>'
    elif geometry in {"line", "straightConnector1"} or node["type"] == "connector":
        dashes = ()
        if stroke:
            dashes = _stroke_dashes(stroke=stroke)

        if dashes:
            path = _dashed_line(x=x, y=y, width=width, height=height, dashes=dashes)
            style = _svg_style(fill={"type": "none"}, stroke={**stroke, "dash": None}, opacity=opacity)
            element = f'<path d="{path}" {style}/>'
        else:
            element = f'<line x1="{x:.3f}" y1="{y:.3f}" x2="{x + width:.3f}" y2="{y + height:.3f}" {style}/>'
    elif geometry == "diamond":
        element = f'<path d="M {x + width / 2:.3f} {y:.3f} L {x + width:.3f} {y + height / 2:.3f} L {x + width / 2:.3f} {y + height:.3f} L {x:.3f} {y + height / 2:.3f} Z" {style}/>'
    else:
        element = f'<rect x="{x:.3f}" y="{y:.3f}" width="{width:.3f}" height="{height:.3f}" {style}/>'

    text = _text_svg(
        layout=node.get("text"),
        x=x,
        y=y,
        width=width,
    )
    text_node = dict(node)
    text_node["flip_h"] = parent_flip_h
    text_node["flip_v"] = parent_flip_v
    text_transform = _svg_transform(node=text_node)
    return f'<g{transform}>{element}</g><g{text_transform} opacity="{opacity:.3f}">{text}</g>'


def _crop_fractions(crop: dict[str, Any]) -> tuple[float, float, float, float]:
    """Convert OOXML crop percentages into normalized edge fractions"""

    return (
        max(0.0, min(1.0, float(crop.get("l", 0)))),
        max(0.0, min(1.0, float(crop.get("t", 0)))),
        max(0.0, min(1.0, float(crop.get("r", 0)))),
        max(0.0, min(1.0, float(crop.get("b", 0)))),
    )


def _picture_svg(node: dict[str, Any], definitions: list[str]) -> str:
    """Serialize one picture renderer node into cropped SVG image geometry"""

    box = node["box"]
    uri = node.get("data_uri")
    if not uri:
        scale = node["scale"]
        return f'<g{_svg_transform(node=node)}><rect x="{box["x"]}" y="{box["y"]}" width="{box["width"]}" height="{box["height"]}" fill="#E5E7EB" stroke="#9CA3AF"/><text x="{box["x"] + 8 * scale}" y="{box["y"] + 20 * scale}" font-size="{14 * scale}" fill="#374151">Image unavailable</text></g>'

    opacity = node.get("opacity", 1)
    x = box["x"]
    y = box["y"]
    width = box["width"]
    height = box["height"]
    render_width = width
    render_height = height
    clip = ""
    crop = node.get("src_rect")
    if crop:
        left, top, right, bottom = _crop_fractions(crop=crop)
        visible_width = max(0.001, 1.0 - left - right)
        visible_height = max(0.001, 1.0 - top - bottom)
        render_width = width / visible_width
        render_height = height / visible_height
        x -= left * render_width
        y -= top * render_height
        clip_id = f"clip-{len(definitions) + 1}"
        definitions.append(
            f'<clipPath id="{clip_id}"><rect x="{box["x"]:.3f}" y="{box["y"]:.3f}" width="{width:.3f}" height="{height:.3f}"/></clipPath>'
        )
        clip = f' clip-path="url(#{clip_id})"'

    transform = _svg_transform(node=node)
    return f'<g{transform}{clip}><image x="{x:.3f}" y="{y:.3f}" width="{render_width:.3f}" height="{render_height:.3f}" href="{uri}" preserveAspectRatio="none" opacity="{opacity:.3f}"/></g>'


def _table_svg(node: dict[str, Any], definitions: list[str]) -> str:
    """Serialize one table renderer node into SVG cells and text"""

    box = node["box"]
    columns = node.get("columns", [])
    heights = node.get("rows", [])
    cells = node.get("cells", [])
    output: list[str] = []
    y = box["y"]
    for row_index, height in enumerate(heights):
        x = box["x"]
        for column_index, width in enumerate(columns):
            cell: dict[str, Any] = {}
            if row_index < len(cells) and column_index < len(cells[row_index]):
                cell = cells[row_index][column_index]

            if not cell.get("merged"):
                cell_width = sum(columns[column_index:column_index + cell.get("grid_span", 1)])
                cell_height = sum(heights[row_index:row_index + cell.get("row_span", 1)])
                fill = cell.get("fill", {"type": "solid", "color": "#FFFFFF"})
                colour = _paint_svg(fill=fill, box={"x": x, "y": y, "width": cell_width, "height": cell_height}, definitions=definitions, name="cell")

                color, alpha = _svg_color(color=colour)
                output.append(
                    f'<rect x="{x:.3f}" y="{y:.3f}" width="{cell_width:.3f}" height="{cell_height:.3f}" fill="{escape(s=color)}" fill-opacity="{alpha:.3f}" stroke="#6B7280" stroke-width="0.8"/>'
                )
                output.append(
                    _text_svg(
                        layout=cell.get("text"),
                        x=x,
                        y=y,
                        width=cell_width,
                    )
                )

            x += width

        y += height

    return f'<g{_svg_transform(node=node)} opacity="{node.get("opacity", 1)}">{"".join(output)}</g>'


def _chart_svg(node: dict[str, Any]) -> str:
    """Serialize one chart renderer node into a simple SVG preview"""

    box = node["box"]
    chart = node.get("chart", {})
    series = chart.get("series", [])
    output = [
        f'<rect x="{box["x"]:.3f}" y="{box["y"]:.3f}" width="{box["width"]:.3f}" height="{box["height"]:.3f}" fill="#FFFFFF" stroke="#A0A0A0"/>'
    ]
    values = [
        v for s in series for v in s.get("values", [])
        if isinstance(v, (int, float)) and math.isfinite(v)
    ]
    maximum = max([0.0, *values])
    minimum = min([0.0, *values])
    span = maximum - minimum or 1
    baseline = box["y"] + box["height"] * (0.16 + 0.72 * maximum / span)

    if chart.get("title"):
        output.append(
            f'<text x="{box["x"] + box["width"] / 2:.3f}" y="{box["y"] + 20:.3f}" text-anchor="middle" font-size="14" font-weight="700">{escape(s=str(chart["title"]))}</text>'
        )

    kind = chart.get("kind", "unknown")
    line_kinds = {"line", "line3D", "scatter", "area", "area3D"}
    bar_kinds = {"bar", "bar3D", "unknown", "column"}
    palette = [f"#{color}" for color in CHART_PALETTE]
    colors = [item.get("color", palette[index % len(palette)]) for index, item in enumerate(series)]
    is_bar = any(item.get("kind", kind) in bar_kinds for item in series)
    category_count = max(1, max((len(item.get("values", [])) for item in series), default=0))
    chart_x = box["x"] + box["width"] * 0.1
    plot_width = box["width"] * 0.8
    category_width = plot_width / category_count
    if kind == "bar" and all(item.get("kind", kind) == "bar" for item in series) and series:
        row_height = box["height"] * 0.72 / category_count
        thickness = row_height * 0.8 / len(series)
        origin = box["x"] + box["width"] * 0.24
        horizontal_span = box["width"] * 0.70
        zero = origin - minimum / span * horizontal_span
        top = box["y"] + box["height"] * 0.16
        label_size = min(12, row_height * 0.6)
        for index, label in enumerate(series[0].get("categories", [])):
            y = top + (index + 0.5) * row_height
            output.append(f'<text x="{origin - 4}" y="{y}" text-anchor="end" font-size="{label_size}">{escape(s=label)}</text>')

        for series_index, item in enumerate(series):
            color = colors[series_index]
            for index, value in enumerate(item.get("values", [])):
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    continue

                end = zero + value / span * horizontal_span
                y = top + (index + 0.1) * row_height + series_index * thickness
                output.append(f'<rect x="{min(zero, end)}" y="{y}" width="{abs(end - zero)}" height="{thickness}" fill="{color}"/>')
                if chart.get("data_labels"):
                    output.append(f'<text x="{end}" y="{y + thickness * 0.8}" font-size="{min(10, thickness)}">{value:g}</text>')

            if chart.get("legend") and item.get("name"):
                x = origin + (series_index + 0.5) * horizontal_span / len(series)
                output.append(f'<text x="{x}" y="{box["y"] + box["height"] - 3}" fill="{color}" text-anchor="middle" font-size="{label_size}">{escape(s=item["name"])}</text>')

        output.append(f'<line x1="{zero}" x2="{zero}" y1="{top}" y2="{top + category_count * row_height}" stroke="#A0A0A0"/>')
        return "".join(output)

    if kind in line_kinds | bar_kinds and series:
        labels = series[0].get("categories", [])
        bottom = box["y"] + box["height"] * 0.88
        legend = [str(item["name"]) for item in series if item.get("name")]
        label_size = max(5, min(12, category_width / 4, box["height"] / 14))
        for index, label in enumerate(labels):
            if is_bar:
                x = chart_x + (index + 0.5) * category_width
            else:
                x = chart_x + index / max(1, len(labels) - 1) * plot_width

            output.append(f'<text x="{x:.3f}" y="{bottom + label_size:.3f}" text-anchor="middle" font-size="{label_size:.2f}">{escape(s=str(label))}</text>')

        if chart.get("legend") and legend and box["height"] >= 130:
            legend_size = max(5, min(12, plot_width / max(1, max(map(len, legend)) * len(legend)) * 1.4))
            for index, item in enumerate(series):
                if item.get("name"):
                    x = chart_x + (index + 0.5) * plot_width / len(series)
                    color = colors[index % len(colors)]
                    output.append(f'<text x="{x:.3f}" y="{box["y"] + box["height"] - 3:.3f}" fill="{color}" text-anchor="middle" font-size="{legend_size:.2f}">{escape(s=str(item["name"]))}</text>')

        output.append(f'<line x1="{chart_x:.3f}" x2="{chart_x + plot_width:.3f}" y1="{baseline:.3f}" y2="{baseline:.3f}" stroke="#A0A0A0"/>')

    line_start = len(output)
    if any(item.get("kind", kind) in line_kinds for item in series) and values:
        finite_x = [x for item in series if item.get("kind", kind) == "scatter" for index, x in enumerate(item.get("x_values", [])) if isinstance(x, (int, float)) and math.isfinite(x) and index < len(item.get("values", [])) and isinstance(item["values"][index], (int, float)) and math.isfinite(item["values"][index])]
        for series_index, item in enumerate(series):
            item_kind = item.get("kind", kind)
            if item_kind not in line_kinds:
                continue
            numbers = item.get("values", [])
            segments: list[list[str]] = [[]]
            x_values = item.get("x_values", [])
            for index, value in enumerate(numbers):
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    if segments[-1]:
                        segments.append([])

                    continue

                fraction = index / max(1, len(numbers) - 1)
                if item_kind == "scatter" and "x_values" in item:
                    if index >= len(x_values) or not isinstance(x_values[index], (int, float)) or not math.isfinite(x_values[index]):
                        continue
                    x_span = max(finite_x) - min(finite_x)
                    if x_span:
                        fraction = (x_values[index] - min(finite_x)) / x_span
                    else:
                        fraction = 0.5

                px = box["x"] + box["width"] * (0.1 + 0.8 * fraction)
                py = baseline - float(value) / span * box["height"] * 0.72
                segments[-1].append(f"{px:.3f},{py:.3f}")
                if chart.get("data_labels"):
                    output.append(f'<text x="{px:.3f}" y="{py - 5:.3f}" text-anchor="middle" font-size="10">{value:g}</text>')

            color = colors[series_index % len(colors)]
            for points in segments:
                if not points:
                    continue

                if item_kind.startswith("area"):
                    first_x = points[0].split(",")[0]
                    last_x = points[-1].split(",")[0]
                    output.append(f'<polygon points="{first_x},{baseline:.3f} {" ".join(points)} {last_x},{baseline:.3f}" fill="{color}" fill-opacity="0.5"/>')

                output.append(f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" stroke-width="2"/>')

    if kind in {"pie", "pie3D", "doughnut"} and values:
        item = series[0]
        points = [(index, value) for index, value in enumerate(item["values"]) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0]
        total = sum(value for _, value in points) or 1
        cx = box["x"] + box["width"] / 2
        cy = box["y"] + box["height"] / 2
        radius = min(box["width"], box["height"]) * 0.35
        angle = -math.pi / 2
        for index, value in points:
            sweep = abs(value) / total * 2 * math.pi
            if sweep >= 2 * math.pi:
                sweep = 2 * math.pi - 0.00001
            x1 = cx + radius * math.cos(angle)
            y1 = cy + radius * math.sin(angle)
            middle = angle + sweep / 2
            angle += sweep
            x2 = cx + radius * math.cos(angle)
            y2 = cy + radius * math.sin(angle)
            color = item.get("point_colors", {}).get(index, palette[index % len(palette)])
            output.append(f'<path d="M {cx} {cy} L {x1} {y1} A {radius} {radius} 0 {int(sweep > math.pi)} 1 {x2} {y2} Z" fill="{color}"/>')
            if chart.get("data_labels"):
                x = cx + radius * 0.75 * math.cos(middle)
                y = cy + radius * 0.75 * math.sin(middle)
                output.append(f'<text x="{x}" y="{y}" text-anchor="middle" font-size="{min(12, radius / 5)}" fill="white">{value:g}</text>')
        if kind == "doughnut":
            output.append(f'<circle cx="{cx}" cy="{cy}" r="{radius * 0.5}" fill="white"/>')
        if chart.get("legend") and item["categories"]:
            labels = item["categories"]
            width = box["width"] * 0.94 / len(labels)
            font_size = min(12, box["height"] * 0.08, width / max(1, max(map(len, labels))) * 1.4)
            for index, label in enumerate(labels):
                x = box["x"] + box["width"] * 0.03 + index * width
                y = box["y"] + box["height"] - 3
                color = item.get("point_colors", {}).get(index, palette[index % len(palette)])
                output.append(f'<rect x="{x}" y="{y - font_size}" width="{font_size * 0.65}" height="{font_size * 0.65}" fill="{color}"/><text x="{x + font_size}" y="{y - font_size * 0.2}" font-size="{font_size}">{escape(s=label)}</text>')

        return "".join(output)

    if not any(item.get("kind", kind) in bar_kinds for item in series):
        if kind not in line_kinds:
            output.append(f'<text x="{box["x"] + 8}" y="{box["y"] + 40}" font-size="14">{escape(s=str(kind))} chart</text>')
        return "".join(output)

    lines = output[line_start:]
    del output[line_start:]
    gap = category_width / 8
    bar_width = max(0.5, (category_width - gap) / max(1, len(series)))
    for series_index, item in enumerate(series):
        if item.get("kind", kind) not in bar_kinds:
            continue
        for index, value in enumerate(item.get("values", [])):
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                continue

            height = abs(float(value)) / span * (box["height"] * 0.72)
            x = chart_x + index * category_width + gap / 2 + series_index * bar_width
            y = baseline
            if value >= 0:
                y -= height

            output.append(f'<rect x="{x:.3f}" y="{y:.3f}" width="{bar_width:.3f}" height="{height:.3f}" fill="{colors[series_index % len(colors)]}"/>')
            if chart.get("data_labels"):
                output.append(f'<text x="{x + bar_width / 2:.3f}" y="{y - 4:.3f}" text-anchor="middle" font-size="{min(10, bar_width / 2):.2f}">{value:g}</text>')

    output.extend(lines)
    return "".join(output)


def _svg_node(
    node: dict[str, Any], definitions: list[str], parent_flip_h: bool = False, parent_flip_v: bool = False
) -> str:
    """Dispatch one renderer node to its SVG serializer and handle nested groups"""

    if node["type"] in {"shape", "text", "connector"}:
        return _shape_svg(node=node, definitions=definitions, parent_flip_h=parent_flip_h, parent_flip_v=parent_flip_v)

    if node["type"] == "picture":
        return _picture_svg(node=node, definitions=definitions)

    if node["type"] == "group":
        content = "".join(
            _svg_node(node=child, definitions=definitions, parent_flip_h=parent_flip_h ^ node["flip_h"], parent_flip_v=parent_flip_v ^ node["flip_v"])
            for child in node.get("children", [])
        )
        child_box = node.get("child_box")
        mapping = ""
        if child_box:
            box = node["box"]
            mapping = f' transform="translate({box["x"]} {box["y"]}) scale({box["width"] / child_box["width"]} {box["height"] / child_box["height"]}) translate({-child_box["x"]} {-child_box["y"]})"'
        return f'<g{_svg_transform(node=node)} opacity="{node.get("opacity", 1)}"><g{mapping}>{content}</g></g>'

    if node["type"] == "table":
        return _table_svg(node=node, definitions=definitions)

    if node["type"] == "chart":
        return f'<g{_svg_transform(node=node)} opacity="{node.get("opacity", 1)}">{_chart_svg(node=node)}</g>'

    box = node["box"]
    scale = node["scale"]
    return f'<g{_svg_transform(node=node)}><rect x="{box["x"]}" y="{box["y"]}" width="{box["width"]}" height="{box["height"]}" fill="#F3F4F6" stroke="#9CA3AF"/><text x="{box["x"] + 4 * scale}" y="{box["y"] + 16 * scale}" font-size="{12 * scale}" fill="#4B5563">{escape(s=node.get("kind", "unsupported"))}</text></g>'


def render_svg(
    document: PptxDocument, slide_index: int, fit_width_px: int = 1280
) -> str:
    """Return a complete SVG preview for one slide"""

    tree = build_render_slide(
        document=document,
        slide_index=slide_index,
        fit_width_px=fit_width_px,
    )
    definitions: list[str] = []
    background = _paint_svg(fill=tree["background"], box={"x": 0.0, "y": 0.0, "width": tree["size"]["width"], "height": tree["size"]["height"]}, definitions=definitions, name="background")

    content: list[str] = [
        f'<rect width="100%" height="100%" {_svg_style(fill={"type": "solid", "color": background}, stroke=None, opacity=1)}/>'
    ]
    for node in tree["nodes"]:
        content.append(_svg_node(node=node, definitions=definitions))

    definitions_xml = ""
    if definitions:
        definitions_xml = f"<defs>{''.join(definitions)}</defs>"

    return f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{tree["size"]["width"]:.0f}" height="{max(1, round(tree["size"]["height"]))}" viewBox="0 0 {tree["size"]["width"]} {tree["size"]["height"]}">{definitions_xml}{"".join(content)}</svg>'


def _pattern_tile(fill: dict[str, Any]) -> Image.Image:
    """Draw a repeating DrawingML pattern tile"""

    tile = Image.new(mode="RGBA", size=(8, 8), color=hex_to_rgba(color=fill.get("bg", "#FFFFFF")))
    draw = ImageDraw.Draw(im=tile)
    foreground = hex_to_rgba(color=fill.get("fg", "#000000"))
    preset = fill.get("preset", "pct5")
    if preset.startswith("pct"):
        density = {"pct5": 3, "pct10": 6, "pct20": 13, "pct25": 16, "pct30": 19, "pct40": 26, "pct50": 32, "pct60": 38, "pct70": 45, "pct75": 48, "pct80": 51, "pct90": 58}.get(preset, 3)
        for y in range(8):
            for x in range(8):
                rank = 0
                for bit in range(3):
                    xb = (x >> bit) & 1
                    yb = (y >> bit) & 1
                    rank |= ((xb ^ yb) << (2 * bit + 1)) | (yb << (2 * bit))

                if rank < density:
                    draw.point(xy=(x, y), fill=foreground)

    elif preset in {"horz", "ltHorz", "dkHorz", "narHorz", "dashHorz", "cross", "smGrid", "lgGrid"}:
        draw.line(xy=(0, 0, 7, 0), fill=foreground, width=1)
        if preset in {"cross", "smGrid", "lgGrid"}:
            draw.line(xy=(0, 0, 0, 7), fill=foreground, width=1)
    elif preset in {"vert", "ltVert", "dkVert", "narVert", "dashVert"}:
        draw.line(xy=(0, 0, 0, 7), fill=foreground, width=1)
    elif preset in {"dnDiag", "ltDnDiag", "dkDnDiag", "wdDnDiag", "dashDnDiag", "diagCross", "trellis"}:
        draw.line(xy=(0, 0, 7, 7), fill=foreground, width=1)
        if preset in {"diagCross", "trellis"}:
            draw.line(xy=(0, 7, 7, 0), fill=foreground, width=1)
    else:
        draw.line(xy=(0, 7, 7, 0), fill=foreground, width=1)

    return tile


def _raster_svg(*, data: bytes) -> Image.Image:
    """Render SVG bytes to an RGBA image"""
    import pymupdf

    with pymupdf.open(stream=data, filetype="svg") as source:
        pixmap = source[0].get_pixmap(alpha=True)
        return Image.frombytes(mode="RGBa", size=(pixmap.width, pixmap.height), data=pixmap.samples).convert(mode="RGBA")


def _raster_data(uri: str) -> Image.Image:
    """Decode a raster or SVG image using declared rendering dependencies"""

    data = b64decode(s=uri.partition(",")[2])
    if uri.startswith("data:image/svg+xml;"):
        return _raster_svg(data=data)

    with Image.open(fp=BytesIO(initial_bytes=data)) as source:
        return source.convert(mode="RGBA")


def _raster_fill(fill: dict[str, Any], box: dict[str, float], size: tuple[int, int]) -> Image.Image:
    """Rasterize a fill in the local coordinate space of its geometry"""

    kind = fill.get("type")
    image = Image.new(mode="RGBA", size=size, color=(0, 0, 0, 0))
    if kind == "solid":
        image.paste(im=hex_to_rgba(color=fill.get("color")), box=(0, 0, *size))
    elif kind == "pattern":
        tile = _pattern_tile(fill=fill)
        for y in range(0, size[1], tile.height):
            for x in range(0, size[0], tile.width):
                image.paste(im=tile, box=(x, y))
    elif kind == "image" and fill.get("data_uri"):
        source = _raster_data(uri=fill["data_uri"])
        tile = fill.get("tile")
        if not tile:
            return source.resize(size=size, resample=Image.Resampling.LANCZOS)

        x, y, width, height = _tile_box(tile=tile, box=box, size=source.size)
        shift_x, shift_y = round(x - box["x"]), round(y - box["y"])
        source = source.resize(size=(width, height), resample=Image.Resampling.LANCZOS)
        variants = {(False, False): source}
        for row in range(-shift_y // height, math.ceil((size[1] - shift_y) / height)):
            flip_y = bool(row % 2) and tile["flip"] in {"y", "xy"}
            for column in range(-shift_x // width, math.ceil((size[0] - shift_x) / width)):
                flip_x = bool(column % 2) and tile["flip"] in {"x", "xy"}
                key = (flip_x, flip_y)
                if key not in variants:
                    variant = source
                    if flip_x:
                        variant = variant.transpose(method=Image.Transpose.FLIP_LEFT_RIGHT)

                    if flip_y:
                        variant = variant.transpose(method=Image.Transpose.FLIP_TOP_BOTTOM)

                    variants[key] = variant

                image.paste(im=variants[key], box=(shift_x + column * width, shift_y + row * height))
    elif kind == "gradient" and fill.get("stops"):
        stops = sorted(fill["stops"], key=lambda stop: stop.get("pos", 0))
        angle = math.radians(float(fill.get("angle", 0)))
        dx = math.cos(angle)
        dy = math.sin(angle)
        half_extent = (abs(dx) * box["width"] + abs(dy) * box["height"]) / 2
        pixels = image.load()
        for y in range(size[1]):
            for x in range(size[0]):
                local_x = (x + 0.5) * box["width"] / size[0] - box["width"] / 2
                local_y = (y + 0.5) * box["height"] / size[1] - box["height"] / 2
                position = 0.5
                if fill.get("path"):
                    position = math.hypot(local_x / max(0.001, box["width"] / 2), local_y / max(0.001, box["height"] / 2))
                elif half_extent:
                    position += (local_x * dx + local_y * dy) / (2 * half_extent)

                before = stops[0]
                after = stops[-1]
                for stop in stops:
                    if float(stop.get("pos", 0)) <= position:
                        before = stop
                    if float(stop.get("pos", 0)) >= position:
                        after = stop
                        break

                lower = float(before.get("pos", 0))
                upper = float(after.get("pos", 0))
                ratio = 0.0
                if upper > lower:
                    ratio = max(0.0, min(1.0, (position - lower) / (upper - lower)))

                first = hex_to_rgba(color=before.get("color"))
                last = hex_to_rgba(color=after.get("color"))
                pixels[x, y] = tuple(round(first[channel] + (last[channel] - first[channel]) * ratio) for channel in range(4))

    return image


def _masked_fill(canvas: Image.Image, mask: Image.Image, fill: dict[str, Any], box: dict[str, float]) -> None:
    """Composite a box-relative fill through a geometry mask"""

    stroke_box = mask.getbbox()
    if stroke_box is None:
        return

    expanded = {
        "x": min(box["x"], stroke_box[0]),
        "y": min(box["y"], stroke_box[1]),
        "width": max(box["x"] + box["width"], stroke_box[2]) - min(box["x"], stroke_box[0]),
        "height": max(box["y"] + box["height"], stroke_box[3]) - min(box["y"], stroke_box[1]),
    }
    width = max(1, round(expanded["width"]))
    height = max(1, round(expanded["height"]))
    paint = _raster_fill(fill=fill, box=expanded, size=(width, height))
    layer = Image.new(mode="RGBA", size=canvas.size)
    layer.paste(im=paint, box=(round(expanded["x"]), round(expanded["y"])))
    layer.putalpha(alpha=Image.composite(image1=layer.getchannel(channel="A"), image2=Image.new(mode="L", size=canvas.size), mask=mask))
    canvas.alpha_composite(im=layer)


def _raster_geometry(node: dict[str, Any], size: tuple[int, int]) -> Image.Image:
    """Rasterize SVG geometry without depending on unsupported SVG paints or clips"""

    plain = dict(node)
    plain["fill"] = {"type": "solid", "color": "#FFFFFF"}
    plain["stroke"] = None
    plain["text"] = None
    plain["rotation"] = 0
    plain["flip_h"] = False
    plain["flip_v"] = False
    plain["opacity"] = 1
    definitions: list[str] = []
    geometry = _shape_svg(node=plain, definitions=definitions)
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{size[0]}" height="{size[1]}">{geometry}</svg>'
    return _raster_svg(data=svg.encode(encoding="utf-8")).getchannel(channel="A")


def _raster_transform(image: Image.Image, node: dict[str, Any]) -> Image.Image:
    """Apply element flips and rotation around the model box centre"""

    box = node["box"]
    if node.get("flip_h"):
        image = image.transform(size=image.size, method=Image.Transform.AFFINE, data=(-1, 0, 2 * box["x"] + box["width"], 0, 1, 0), resample=Image.Resampling.BICUBIC)
    if node.get("flip_v"):
        image = image.transform(size=image.size, method=Image.Transform.AFFINE, data=(1, 0, 0, 0, -1, 2 * box["y"] + box["height"]), resample=Image.Resampling.BICUBIC)
    if node.get("rotation"):
        image = image.rotate(angle=-node["rotation"], resample=Image.Resampling.BICUBIC, center=(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2))

    return image


def _raster_text(layout: dict[str, Any] | None, box: dict[str, float], size: tuple[int, int]) -> Image.Image:
    """Draw measured text runs with the resolved font family and paragraph alignment"""

    layer = Image.new(mode="RGBA", size=size)
    if not layout:
        return layer

    draw = ImageDraw.Draw(im=layer)
    for line in layout["lines"]:
        x = box["x"] + line["x"]
        if line["align"] == "center":
            x = box["x"] + (line["x"] + box["width"] - layout["insets"]["r"] - line["width"]) / 2
        elif line["align"] == "right":
            x = box["x"] + box["width"] - layout["insets"]["r"] - line["width"]

        y = box["y"] + line["y"]
        for run in line["runs"]:
            color = hex_to_rgba(color=run["color"])
            start = x
            for font, segment in _font_segments(run=run, text=run["text"]):
                if run["letter_spacing"]:
                    for character in segment:
                        draw.text(xy=(x, y), text=character, font=font, fill=color, anchor="ls")
                        x += font.getlength(text=character) + run["letter_spacing"]
                else:
                    draw.text(xy=(x, y), text=segment, font=font, fill=color, anchor="ls")
                    x += font.getlength(text=segment)

            if run["underline"]:
                draw.line(xy=(start, y + 1, x, y + 1), fill=color, width=max(1, round(run["font_size"] / 16)))

    return layer


def _offset_node(node: dict[str, Any], dx: float, dy: float) -> None:
    """Translate a node and its nested coordinate spaces in place"""

    node["box"]["x"] += dx
    node["box"]["y"] += dy
    if node.get("child_box"):
        node["child_box"]["x"] += dx
        node["child_box"]["y"] += dy

    for child in node.get("children", []):
        _offset_node(node=child, dx=dx, dy=dy)


def _raster_node(
    node: dict[str, Any], size: tuple[int, int], parent_flip_h: bool = False, parent_flip_v: bool = False
) -> Image.Image:
    """Render a model node and its nested transforms to an RGBA canvas"""

    layer = Image.new(mode="RGBA", size=size)
    box = node["box"]
    kind = node["type"]
    if kind in {"shape", "text", "connector"}:
        mask = _raster_geometry(node=node, size=size)
        _masked_fill(canvas=layer, mask=mask, fill=node["fill"], box=box)
        stroke = node.get("stroke")
        if stroke:
            plain = dict(node)
            plain["fill"] = {"type": "none"}
            plain["stroke"] = {**stroke, "color": "#FFFFFF", "fill": {"type": "solid", "color": "#FFFFFF"}}
            plain["text"] = None
            plain["rotation"] = 0
            plain["flip_h"] = False
            plain["flip_v"] = False
            plain["opacity"] = 1
            svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{size[0]}" height="{size[1]}">{_shape_svg(node=plain, definitions=[])}</svg>'
            stroke_mask = _raster_svg(data=svg.encode(encoding="utf-8")).getchannel(channel="A")

            _masked_fill(canvas=layer, mask=stroke_mask, fill=stroke["fill"], box=box)

        layer = _raster_transform(image=layer, node=node)
        text = _raster_text(layout=node.get("text"), box=box, size=size)
        text_node = {**node, "flip_h": parent_flip_h, "flip_v": parent_flip_v}
        layer.alpha_composite(im=_raster_transform(image=text, node=text_node))
    elif kind == "picture":
        uri = node.get("data_uri")
        if uri:
            image = _raster_data(uri=uri)
            if node.get("src_rect"):
                left, top, right, bottom = _crop_fractions(crop=node["src_rect"])
                crop = (round(image.width * left), round(image.height * top), round(image.width * (1 - right)), round(image.height * (1 - bottom)))
                if crop[2] > crop[0] and crop[3] > crop[1]:
                    image = image.crop(box=crop)

            image = image.resize(size=(max(1, round(box["width"])), max(1, round(box["height"]))), resample=Image.Resampling.LANCZOS)
            layer.paste(im=image, box=(round(box["x"]), round(box["y"])))
        else:
            draw = ImageDraw.Draw(im=layer)
            draw.rectangle(xy=(box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"]), fill="#E5E7EB", outline="#9CA3AF")
            draw.text(xy=(box["x"] + 6 * node["scale"], box["y"] + 6 * node["scale"]), text="Image unavailable", font=_font(size=max(1, round(14 * node["scale"])), family="sans-serif"), fill="#374151")

        layer = _raster_transform(image=layer, node=node)
    elif kind == "group":
        child_box = node.get("child_box")
        if child_box:
            left = child_box["x"]
            top = child_box["y"]
            right = left + child_box["width"]
            bottom = top + child_box["height"]
            for child in node.get("children", []):
                child_rect = child["box"]
                radius = 0.0
                if child.get("rotation"):
                    radius = math.hypot(child_rect["width"], child_rect["height"]) / 2

                left = min(left, child_rect["x"] - radius)
                top = min(top, child_rect["y"] - radius)
                right = max(right, child_rect["x"] + child_rect["width"] + radius)
                bottom = max(bottom, child_rect["y"] + child_rect["height"] + radius)

            local_size = (max(1, math.ceil(right - left)), max(1, math.ceil(bottom - top)))
            local = Image.new(mode="RGBA", size=local_size)
            for child in node.get("children", []):
                translated = deepcopy(x=child)
                _offset_node(node=translated, dx=-left, dy=-top)
                local.alpha_composite(im=_raster_node(node=translated, size=local_size, parent_flip_h=parent_flip_h ^ node["flip_h"], parent_flip_v=parent_flip_v ^ node["flip_v"]))

            sx = box["width"] / child_box["width"]
            sy = box["height"] / child_box["height"]
            if sx > 0 and sy > 0:
                local = local.resize(size=(max(1, round(local.width * sx)), max(1, round(local.height * sy))), resample=Image.Resampling.BICUBIC)
                layer.paste(im=local, box=(round(box["x"] + (left - child_box["x"]) * sx), round(box["y"] + (top - child_box["y"]) * sy)))
        else:
            for child in node.get("children", []):
                layer.alpha_composite(im=_raster_node(node=child, size=size, parent_flip_h=parent_flip_h ^ node["flip_h"], parent_flip_v=parent_flip_v ^ node["flip_v"]))

        layer = _raster_transform(image=layer, node=node)
    elif kind == "table":
        y = box["y"]
        for row_index, height in enumerate(node.get("rows", [])):
            x = box["x"]
            for column_index, width in enumerate(node.get("columns", [])):
                cell: dict[str, Any] = {"fill": {"type": "none"}}
                if row_index < len(node["cells"]) and column_index < len(node["cells"][row_index]):
                    cell = node["cells"][row_index][column_index]

                if not cell.get("merged"):
                    cell_box = {"x": x, "y": y, "width": sum(node["columns"][column_index:column_index + cell.get("grid_span", 1)]), "height": sum(node["rows"][row_index:row_index + cell.get("row_span", 1)])}
                    mask = Image.new(mode="L", size=size)
                    ImageDraw.Draw(im=mask).rectangle(xy=(x, y, x + cell_box["width"], y + cell_box["height"]), fill=255)
                    _masked_fill(canvas=layer, mask=mask, fill=cell["fill"], box=cell_box)
                    ImageDraw.Draw(im=layer).rectangle(xy=(x, y, x + cell_box["width"], y + cell_box["height"]), outline="#6B7280")
                    layer.alpha_composite(im=_raster_text(layout=cell.get("text"), box=cell_box, size=size))

                x += width

            y += height

        layer = _raster_transform(image=layer, node=node)
    elif kind == "chart":
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{size[0]}" height="{size[1]}">{_chart_svg(node=node)}</svg>'
        layer = _raster_svg(data=svg.encode(encoding="utf-8"))

        layer = _raster_transform(image=layer, node=node)
    else:
        draw = ImageDraw.Draw(im=layer)
        draw.rectangle(xy=(box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"]), fill="#F3F4F6", outline="#9CA3AF")
        draw.text(xy=(box["x"] + 4 * node["scale"], box["y"] + 4 * node["scale"]), text=node.get("kind", "unsupported"), font=_font(size=max(1, round(12 * node["scale"])), family="sans-serif"), fill="#4B5563")
        layer = _raster_transform(image=layer, node=node)

    opacity = max(0.0, min(1.0, node.get("opacity", 1)))
    if opacity < 1:
        layer.putalpha(alpha=layer.getchannel(channel="A").point(lut=lambda value: round(value * opacity)))

    return layer


def render_png(
    document: PptxDocument, slide_index: int, output_path: str | BytesIO, fit_width_px: int = 1280
) -> None:
    """Render one slide to a PNG file at the requested preview width"""

    tree = build_render_slide(document=document, slide_index=slide_index, fit_width_px=fit_width_px)
    size = (round(tree["size"]["width"]), max(1, round(tree["size"]["height"])))
    if max(size) > 8192 or size[0] * size[1] > 16_777_216:
        raise PptxError("PNG preview is too large; request a smaller width")

    box = {"x": 0.0, "y": 0.0, "width": size[0], "height": size[1]}
    canvas = Image.new(mode="RGBA", size=size, color="white")
    canvas.alpha_composite(im=_raster_fill(fill=tree["background"], box=box, size=size))
    for node in tree["nodes"]:
        canvas.alpha_composite(im=_raster_node(node=node, size=size))

    canvas.convert(mode="RGB").save(fp=output_path, format="PNG")
