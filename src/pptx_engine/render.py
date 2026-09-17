"""Build render trees and produce SVG or PNG previews for PPTX slides

Functions
- emu_to_px: Converts English Metric Units to pixels at the requested render scale
- pt_to_px: Converts typographic points to pixels at the requested render scale
- _fill: Normalizes model fill data into renderer fill properties
- _stroke: Normalizes model stroke data into renderer stroke properties
- _text_layout: Lays out styled text runs into positioned render lines within an element box
- _data_uri: Loads a presentation media part and returns it as a MIME-aware data URI
- _node: Converts one presentation model element into a renderer node
- build_render_slide: Builds the complete renderer tree for one slide at a target preview width
- _svg_style: Converts renderer fill, stroke, and opacity properties into SVG attributes
- _svg_transform: Builds SVG transforms for rotation and flips around an element centre
- _text_svg: Serializes positioned text layout runs into SVG text elements
- _shape_svg: Serializes one shape renderer node into SVG geometry
- _crop_fractions: Converts OOXML crop percentages into normalized edge fractions
- _picture_svg: Serializes one picture renderer node into cropped SVG image geometry
- _table_svg: Serializes one table renderer node into SVG cells and text
- _chart_svg: Serializes one chart renderer node into a simple SVG preview
- _svg_node: Dispatches one renderer node to its SVG serializer and handles nested groups
- render_svg: Returns a complete SVG preview for one slide
- _font: Loads an available TrueType font for raster text or falls back to Pillow's default font
- _draw_text: Draws laid-out text runs onto a Pillow raster canvas
- _draw_node: Draws one renderer node and nested children onto a Pillow raster canvas
- render_png: Renders one slide to a PNG file at the requested preview width
"""

from __future__ import annotations

from base64 import b64decode, b64encode
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from pptx_engine.engine import PptxDocument, PptxError
from pptx_engine.models import Element, TextBody
from pptx_engine.xmlutil import hex_to_rgba


def emu_to_px(value: float, scale: float = 1.0) -> float:
    """Convert English Metric Units to pixels at the requested render scale"""

    return float(value) / 9525 * scale


def pt_to_px(value: float, scale: float = 1.0) -> float:
    """Convert typographic points to pixels at the requested render scale"""

    return float(value) * 96.0 / 72.0 * scale


def _fill(fill: dict[str, Any] | None) -> dict[str, Any]:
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
        return {"type": "image", "media_ref": fill.get("media_ref")}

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
        "width": max(
            0.5,
            emu_to_px(value=stroke.get("width", 12700), scale=scale),
        ),
        "dash": stroke.get("dash"),
        "cap": stroke.get("cap"),
        "head_end": stroke.get("head_end"),
        "tail_end": stroke.get("tail_end"),
    }


def _text_layout(
    body: TextBody | None, width: float, height: float, scale: float
) -> dict[str, Any] | None:
    """Lay out styled text runs into positioned render lines within an element box"""

    if body is None:
        return None

    inset = body.insets or {"l": 91440, "t": 45720, "r": 91440, "b": 45720}
    left = emu_to_px(value=inset.get("l", 0), scale=scale)
    top = emu_to_px(value=inset.get("t", 0), scale=scale)
    right = emu_to_px(value=inset.get("r", 0), scale=scale)
    bottom = emu_to_px(value=inset.get("b", 0), scale=scale)
    lines: list[dict[str, Any]] = []
    cursor = top
    available = max(1, width - left - right)

    for paragraph_index, paragraph in enumerate(body.paragraphs):
        runs: list[dict[str, Any]] = []
        default_size = 18.0 * scale
        for run in paragraph.runs:
            font_size = 18.0
            if run.font_size is not None:
                font_size = run.font_size

            size = pt_to_px(value=font_size, scale=scale)
            runs.append(
                {
                    "text": run.text,
                    "font_size": size,
                    "font_family": run.font_family or "Aptos, Calibri, sans-serif",
                    "color": run.color or "#000000",
                    "bold": bool(run.bold),
                    "italic": bool(run.italic),
                    "underline": bool(run.underline),
                    "letter_spacing": pt_to_px(
                        value=run.letter_spacing or 0,
                        scale=scale,
                    ),
                }
            )
            default_size = max(default_size, size)

        if paragraph.line_exact is not None:
            line_height = paragraph.line_exact * 96 / 72 * scale
        else:
            line_height_percent = 120.0
            if paragraph.line_height is not None:
                line_height_percent = paragraph.line_height

            line_height = default_size * (line_height_percent / 100)

        bullet = paragraph.bullet
        if bullet:
            bullet_type = bullet.get("type")
        else:
            bullet_type = None

        if bullet and bullet_type != "none":
            marker = "1."
            if bullet_type == "char":
                marker = bullet.get("char", "•")

            runs.insert(
                0,
                {
                    "text": marker + " ",
                    "font_size": default_size,
                    "font_family": "Arial, sans-serif",
                    "color": "#000000",
                    "bold": False,
                    "italic": False,
                    "underline": False,
                    "letter_spacing": 0,
                },
            )

        approximate_chars = max(1, int(available / max(4, default_size * 0.52)))
        if body.wrap is False:
            approximate_chars = sum(len(run["text"]) for run in runs) or 1

        wrapped_runs: list[list[dict[str, Any]]] = [[]]
        line_char_count = 0
        for run in runs:
            for segment_index, segment in enumerate(run["text"].split("\n")):
                if segment_index:
                    wrapped_runs.append([])
                    line_char_count = 0

                remaining = segment
                while remaining:
                    capacity = approximate_chars - line_char_count
                    if capacity <= 0:
                        wrapped_runs.append([])
                        line_char_count = 0
                        capacity = approximate_chars

                    piece = remaining[:capacity]
                    wrapped_runs[-1].append({**run, "text": piece})
                    line_char_count += len(piece)
                    remaining = remaining[len(piece) :]
                    if remaining:
                        wrapped_runs.append([])
                        line_char_count = 0

        for line_runs in wrapped_runs:
            lines.append(
                {
                    "x": left
                    + emu_to_px(value=paragraph.mar_l or 0, scale=scale),
                    "y": cursor + default_size,
                    "height": line_height,
                    "runs": line_runs,
                    "align": paragraph.align or "left",
                    "paragraph_index": paragraph_index,
                }
            )
            cursor += line_height

        cursor += pt_to_px(value=paragraph.space_after or 0, scale=scale)

    content_height = cursor - top
    if body.anchor == "middle":
        dy = max(0, (height - top - bottom - content_height) / 2)
        for line in lines:
            line["y"] += dy

    elif body.anchor == "bottom":
        dy = max(0, height - top - bottom - content_height)
        for line in lines:
            line["y"] += dy

    return {
        "insets": {"l": left, "t": top, "r": right, "b": bottom},
        "lines": lines,
        "height": content_height,
        "wrap": body.wrap is not False,
    }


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
    element: Element, viewport: dict[str, float], document: PptxDocument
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
        "fill": _fill(fill=element.fill),
        "stroke": _stroke(stroke=element.stroke, scale=scale),
        "opacity": opacity,
    }
    if element.type in {"shape", "text"}:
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
            _node(element=child, viewport=viewport, document=document)
            for child in element.children
        ]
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

                rendered_row.append(
                    {
                        "text": _text_layout(
                            body=cell.get("text"),
                            width=width,
                            height=height,
                            scale=scale,
                        ),
                        "fill": _fill(fill=cell.get("fill")),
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
    scale = fit_width_px / emu_to_px(value=document.deck.size.cx)
    viewport = {
        "scale": scale,
        "width": fit_width_px,
        "height": emu_to_px(value=document.deck.size.cy, scale=scale),
    }
    return {
        "slide_index": slide_index,
        "size": viewport,
        "background": _fill(
            fill=slide.background or {"type": "solid", "color": "#FFFFFF"}
        ),
        "nodes": [
            _node(element=element, viewport=viewport, document=document)
            for element in slide.elements
        ],
    }


def _svg_style(
    fill: dict[str, Any], stroke: dict[str, Any] | None, opacity: float
) -> str:
    """Convert renderer fill, stroke, and opacity properties into SVG attributes"""

    fill_type = fill.get("type")
    if fill_type == "solid":
        style = f'fill="{escape(s=fill.get("color", "#000000"))}"'
    elif fill_type == "none":
        style = 'fill="none"'
    else:
        style = f'fill="{escape(s=fill.get("bg", "#FFFFFF"))}"'

    if stroke:
        style += (
            f' stroke="{escape(s=stroke["color"])}" stroke-width="{stroke["width"]:.2f}"'
        )
        if stroke.get("dash"):
            dash = {"dash": "6 3", "dot": "2 3", "dashDot": "6 3 2 3"}.get(
                stroke["dash"], ""
            )
            if dash:
                style += f' stroke-dasharray="{dash}"'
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
            dx = x + width / 2
        elif align == "right":
            dx = x + width - layout["insets"]["r"]

        anchor = {"center": "middle", "right": "end"}.get(align, "start")
        run_xml = ""
        for run in line["runs"]:
            attrs = f'font-family="{escape(s=run["font_family"])}" font-size="{run["font_size"]:.2f}" fill="{escape(s=run["color"])}"'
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
            f'<text x="{dx:.3f}" y="{line["y"] + y:.3f}" text-anchor="{anchor}">{run_xml}</text>'
        )

    return "".join(output)


def _shape_svg(node: dict[str, Any], definitions: list[str]) -> str:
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

    style = _svg_style(fill=fill, stroke=stroke, opacity=opacity)
    if fill.get("type") == "gradient" and fill.get("stops"):
        gradient_id = f"g-{node['id']}"
        stops = "".join(
            f'<stop offset="{float(stop.get("pos", 0)) * 100:.1f}%" stop-color="{escape(s=stop.get("color", "#000000"))}"/>'
            for stop in fill["stops"]
        )
        definitions.append(
            f'<linearGradient id="{gradient_id}" gradientTransform="rotate({float(fill.get("angle", 0)):.2f})">{stops}</linearGradient>'
        )
        style = _svg_style(
            fill={"type": "solid", "color": f"url(#{gradient_id})"},
            stroke=stroke,
            opacity=opacity,
        )

    geometry = node.get("geometry", "rect")
    if geometry in {"ellipse", "arc", "pie", "chord"}:
        element = f'<ellipse cx="{x + width / 2:.3f}" cy="{y + height / 2:.3f}" rx="{width / 2:.3f}" ry="{height / 2:.3f}" {style}/>'
    elif geometry in {
        "roundRect",
        "round1Rect",
        "round2SameRect",
        "snip1Rect",
        "snip2SameRect",
    }:
        radius = min(width, height) * 0.12
        element = f'<rect x="{x:.3f}" y="{y:.3f}" width="{width:.3f}" height="{height:.3f}" rx="{radius:.3f}" {style}/>'
    elif geometry in {"triangle", "rtTriangle"}:
        element = f'<path d="M {x + width / 2:.3f} {y:.3f} L {x + width:.3f} {y + height:.3f} L {x:.3f} {y + height:.3f} Z" {style}/>'
    elif geometry in {"line", "straightConnector1"}:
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
    return f"<g{transform}>{element}{text}</g>"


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
        return f'<rect x="{box["x"]}" y="{box["y"]}" width="{box["width"]}" height="{box["height"]}" fill="#E5E7EB" stroke="#9CA3AF"/><text x="{box["x"] + 8}" y="{box["y"] + 20}" font-size="14" fill="#374151">Image unavailable</text>'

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
        clip_id = f"clip-{node['id']}"
        definitions.append(
            f'<clipPath id="{clip_id}"><rect x="{box["x"]:.3f}" y="{box["y"]:.3f}" width="{width:.3f}" height="{height:.3f}"/></clipPath>'
        )
        clip = f' clip-path="url(#{clip_id})"'

    transform = _svg_transform(node=node)
    return f'<g{transform}{clip}><image x="{x:.3f}" y="{y:.3f}" width="{render_width:.3f}" height="{render_height:.3f}" href="{uri}" preserveAspectRatio="xMidYMid slice" opacity="{opacity:.3f}"/></g>'


def _table_svg(node: dict[str, Any]) -> str:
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
                fill = cell.get("fill", {"type": "solid", "color": "#FFFFFF"})
                colour = "#FFFFFF"
                if fill.get("type") == "solid":
                    colour = fill.get("color", "#FFFFFF")

                output.append(
                    f'<rect x="{x:.3f}" y="{y:.3f}" width="{width:.3f}" height="{height:.3f}" fill="{escape(s=colour)}" stroke="#6B7280" stroke-width="0.8"/>'
                )
                output.append(
                    _text_svg(
                        layout=cell.get("text"),
                        x=x,
                        y=y,
                        width=width,
                    )
                )

            x += width

        y += height

    return "".join(output)


def _chart_svg(node: dict[str, Any]) -> str:
    """Serialize one chart renderer node into a simple SVG preview"""

    box = node["box"]
    chart = node.get("chart", {})
    series = chart.get("series", [])
    output = [
        f'<rect x="{box["x"]:.3f}" y="{box["y"]:.3f}" width="{box["width"]:.3f}" height="{box["height"]:.3f}" fill="#FFFFFF" stroke="#A0A0A0"/>'
    ]
    values = [
        v for s in series for v in s.get("values", []) if isinstance(v, (int, float))
    ]
    max_value = max(values, default=1)
    if max_value == 0:
        max_value = 1

    if chart.get("title"):
        output.append(
            f'<text x="{box["x"] + box["width"] / 2:.3f}" y="{box["y"] + 20:.3f}" text-anchor="middle" font-size="14" font-weight="700">{escape(s=str(chart["title"]))}</text>'
        )

    count = max(1, len(values))
    gap = box["width"] * 0.1 / count
    bar_width = max(2, (box["width"] * 0.8 / count) - gap)
    for index, value in enumerate(values):
        height = (float(value) / max_value) * (box["height"] * 0.72)
        x = box["x"] + box["width"] * 0.1 + index * (bar_width + gap)
        y = box["y"] + box["height"] * 0.88 - height
        output.append(
            f'<rect x="{x:.3f}" y="{y:.3f}" width="{bar_width:.3f}" height="{height:.3f}" fill="#4472C4"/>'
        )

    return "".join(output)


def _svg_node(node: dict[str, Any], definitions: list[str]) -> str:
    """Dispatch one renderer node to its SVG serializer and handle nested groups"""

    if node["type"] in {"shape", "text"}:
        return _shape_svg(node=node, definitions=definitions)

    if node["type"] == "picture":
        return _picture_svg(node=node, definitions=definitions)

    if node["type"] == "group":
        return "".join(
            _svg_node(node=child, definitions=definitions)
            for child in node.get("children", [])
        )

    if node["type"] == "table":
        return _table_svg(node=node)

    if node["type"] == "chart":
        return _chart_svg(node=node)

    box = node["box"]
    return f'<rect x="{box["x"]}" y="{box["y"]}" width="{box["width"]}" height="{box["height"]}" fill="#F3F4F6" stroke="#9CA3AF"/><text x="{box["x"] + 4}" y="{box["y"] + 16}" font-size="12" fill="#4B5563">{escape(s=node.get("kind", "unsupported"))}</text>'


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
    background = "#FFFFFF"
    if tree["background"].get("type") == "solid":
        background = tree["background"].get("color", "#FFFFFF")

    content: list[str] = [
        f'<rect width="100%" height="100%" fill="{escape(s=background)}"/>'
    ]
    for node in tree["nodes"]:
        content.append(_svg_node(node=node, definitions=definitions))

    definitions_xml = ""
    if definitions:
        definitions_xml = f"<defs>{''.join(definitions)}</defs>"

    return f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{tree["size"]["width"]:.0f}" height="{tree["size"]["height"]:.0f}" viewBox="0 0 {tree["size"]["width"]:.3f} {tree["size"]["height"]:.3f}">{definitions_xml}{"".join(content)}</svg>'


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    """Load an available TrueType font or fall back to Pillow's default font"""

    if bold:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        ]
    else:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        ]

    for candidate in candidates:
        if not Path(candidate).is_file():
            continue

        return ImageFont.truetype(font=candidate, size=max(1, size))

    return ImageFont.load_default()


def _draw_text(
    draw: ImageDraw.ImageDraw,
    layout: dict[str, Any] | None,
    origin_x: float,
    origin_y: float,
) -> None:
    """Draw laid-out text runs onto a Pillow raster canvas"""

    if not layout:
        return

    for line in layout.get("lines", []):
        x = line["x"] + origin_x
        y = line["y"] + origin_y
        for run in line["runs"]:
            font = _font(
                size=round(run["font_size"]),
                bold=run.get("bold", False),
            )
            text = run["text"]
            draw.text(
                xy=(round(x), round(y - run["font_size"])),
                text=text,
                fill=hex_to_rgba(color=run.get("color")),
                font=font,
            )
            x += draw.textlength(text=text, font=font)


def _draw_node(
    draw: ImageDraw.ImageDraw, canvas: Image.Image, node: dict[str, Any]
) -> None:
    """Draw one renderer node and nested children onto a Pillow raster canvas"""

    box = node["box"]
    geometry = node.get("geometry")
    opacity = node.get("opacity", 1)
    xy = (
        round(box["x"]),
        round(box["y"]),
        round(box["x"] + box["width"]),
        round(box["y"] + box["height"]),
    )
    if node["type"] in {"shape", "text"}:
        fill = node.get("fill", {})
        color = "#FFFFFF"
        if fill.get("type") == "solid":
            color = fill.get("color", "#FFFFFF")

        stroke = node.get("stroke")
        outline = None
        width = 1
        if stroke:
            outline = stroke.get("color")
            width = max(1, round(stroke.get("width", 1)))

        if geometry == "ellipse":
            draw.ellipse(
                xy=xy,
                fill=hex_to_rgba(
                    color=color,
                    opacity=opacity,
                ),
                outline=outline,
                width=width,
            )
        elif geometry == "triangle":
            draw.polygon(
                xy=[
                    (xy[0] + (xy[2] - xy[0]) // 2, xy[1]),
                    (xy[2], xy[3]),
                    (xy[0], xy[3]),
                ],
                fill=hex_to_rgba(
                    color=color,
                    opacity=opacity,
                ),
                outline=outline,
            )
        else:
            radius = 0
            if geometry == "roundRect":
                radius = round(min(box["width"], box["height"]) * 0.12)

            draw.rounded_rectangle(
                xy=xy,
                radius=radius,
                fill=hex_to_rgba(
                    color=color,
                    opacity=opacity,
                ),
                outline=outline,
                width=width,
            )

        _draw_text(
            draw=draw,
            layout=node.get("text"),
            origin_x=box["x"],
            origin_y=box["y"],
        )
    elif node["type"] == "picture":
        uri = node.get("data_uri")
        raster_prefixes = (
            "data:image/jpeg;base64,",
            "data:image/png;base64,",
            "data:image/gif;base64,",
            "data:image/webp;base64,",
        )
        if uri and uri.startswith(raster_prefixes):
            encoded = uri.partition(",")[2]
            image = Image.open(
                fp=BytesIO(initial_bytes=b64decode(s=encoded))
            ).convert(mode="RGBA")
            crop = node.get("src_rect")
            if crop:
                left, top, right, bottom = _crop_fractions(crop=crop)
                crop_box = (
                    round(image.width * left),
                    round(image.height * top),
                    round(image.width * (1.0 - right)),
                    round(image.height * (1.0 - bottom)),
                )
                if crop_box[2] > crop_box[0] and crop_box[3] > crop_box[1]:
                    image = image.crop(box=crop_box)

            image = ImageOps.fit(
                image=image,
                size=(max(1, xy[2] - xy[0]), max(1, xy[3] - xy[1])),
                method=Image.Resampling.LANCZOS,
            )
            if node.get("flip_h"):
                image = ImageOps.mirror(image=image)

            if node.get("flip_v"):
                image = ImageOps.flip(image=image)

            if opacity < 0.999:
                alpha = image.getchannel(channel="A")
                alpha = alpha.point(lut=lambda value: round(value * opacity))
                image.putalpha(alpha=alpha)

            paste_x = xy[0]
            paste_y = xy[1]
            if node.get("rotation"):
                image = image.rotate(
                    angle=-float(node["rotation"]),
                    resample=Image.Resampling.BICUBIC,
                    expand=True,
                )
                paste_x = round(box["x"] + box["width"] / 2 - image.width / 2)
                paste_y = round(box["y"] + box["height"] / 2 - image.height / 2)

            canvas.paste(im=image, box=(paste_x, paste_y), mask=image)
        else:
            draw.rectangle(
                xy=xy,
                fill=(229, 231, 235, 255),
                outline=(156, 163, 175, 255),
            )
            draw.text(
                xy=(xy[0] + 6, xy[1] + 6),
                text="Image unavailable",
                fill=(55, 65, 81, 255),
                font=_font(size=14),
            )
    elif node["type"] == "table":
        columns = node.get("columns", [])
        rows = node.get("rows", [])
        cells = node.get("cells", [])
        y = box["y"]
        for row_index, height in enumerate(rows):
            x = box["x"]
            for column_index, width in enumerate(columns):
                cell: dict[str, Any] = {}
                if row_index < len(cells) and column_index < len(cells[row_index]):
                    cell = cells[row_index][column_index]

                draw.rectangle(
                    xy=(round(x), round(y), round(x + width), round(y + height)),
                    fill=hex_to_rgba(
                        color=cell.get("fill", {}).get("color", "#FFFFFF")
                    ),
                    outline=(107, 114, 128, 255),
                )
                _draw_text(
                    draw=draw,
                    layout=cell.get("text"),
                    origin_x=x,
                    origin_y=y,
                )
                x += width

            y += height
    elif node["type"] == "chart":
        draw.rectangle(
            xy=xy,
            fill=(255, 255, 255, 255),
            outline=(160, 160, 160, 255),
        )
    elif node["type"] == "group":
        for child in node.get("children", []):
            _draw_node(draw=draw, canvas=canvas, node=child)


def render_png(
    document: PptxDocument, slide_index: int, output_path: str, fit_width_px: int = 1280
) -> None:
    """Render one slide to a PNG file at the requested preview width"""

    tree = build_render_slide(
        document=document,
        slide_index=slide_index,
        fit_width_px=fit_width_px,
    )
    background = "#FFFFFF"
    if tree["background"].get("type") == "solid":
        background = tree["background"].get("color", "#FFFFFF")

    canvas = Image.new(
        mode="RGBA",
        size=(round(tree["size"]["width"]), round(tree["size"]["height"])),
        color=hex_to_rgba(color=background),
    )
    draw = ImageDraw.Draw(im=canvas, mode="RGBA")
    for node in tree["nodes"]:
        _draw_node(draw=draw, canvas=canvas, node=node)

    canvas.convert(mode="RGB").save(fp=output_path, format="PNG")
