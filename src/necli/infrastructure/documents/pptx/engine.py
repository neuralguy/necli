from __future__ import annotations

import math
import mimetypes
import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from necli.infrastructure.documents.pptx.archive import (
    PackageArchive,
    Relationship,
    relative_target,
    rels_path_for,
    resolve_target,
)
from necli.infrastructure.documents.pptx.charts import create_chart, update_chart
from necli.infrastructure.documents.pptx.constants import A_NS, C_NS, P_NS, R_NS
from necli.infrastructure.documents.pptx.models import (
    ByteAnchor,
    Deck,
    Element,
    ElementType,
    EmuRect,
    Paragraph,
    Slide,
    SlideSize,
    TextBody,
    TextRun,
    Transform,
)
from necli.infrastructure.documents.pptx.notes import duplicate_notes, write_notes
from necli.infrastructure.documents.pptx.parser import (
    _fragment,
    _parse_picture,
    parse_chart,
    parse_deck,
    parse_slide_part,
)
from necli.infrastructure.documents.pptx.xmlutil import (
    parse_xml,
    xml_escape_attr,
    xml_escape_text,
    xml_spans,
)

XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
_BLANK_SP_TREE_XML = '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree>'


class PptxError(RuntimeError):
    """Raised for explicit presentation errors"""


def _xfrm_xml(transform: Transform, child_offset: EmuRect | None = None) -> str:
    """Serialize model transform geometry into DrawingML transform XML"""

    attrs = ""
    if transform.rot:
        attrs += f' rot="{transform.rot}"'

    if transform.flip_h:
        attrs += ' flipH="1"'

    if transform.flip_v:
        attrs += ' flipV="1"'

    rect = transform.offset
    child = ""
    if child_offset is not None:
        child = (
            f'<a:chOff x="{child_offset.x}" y="{child_offset.y}"/>'
            f'<a:chExt cx="{child_offset.cx}" cy="{child_offset.cy}"/>'
        )

    return f'<a:xfrm{attrs}><a:off x="{rect.x}" y="{rect.y}"/><a:ext cx="{rect.cx}" cy="{rect.cy}"/>{child}</a:xfrm>'


def _colour_xml(color: str | None) -> str:
    """Serialize an RGB or RGBA hex colour into DrawingML colour XML"""

    value = (color or "#000000").removeprefix("#")
    if not re.fullmatch(pattern=r"(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", string=value):
        raise PptxError("color must be a six- or eight-digit hexadecimal value")

    rgb = value[:6]

    escaped_rgb = xml_escape_attr(value=rgb.upper())
    if len(value) < 8:
        return f'<a:srgbClr val="{escaped_rgb}"/>'

    alpha = round(int(value[6:8], 16) * 100000 / 255)
    return f'<a:srgbClr val="{escaped_rgb}"><a:alpha val="{alpha}"/></a:srgbClr>'


def _fill_xml(fill: dict[str, Any] | None) -> str:
    """Serialize model fill properties into DrawingML fill XML"""

    if not fill:
        return "<a:noFill/>"

    fill_type = fill.get("type")
    if fill_type == "none":
        return "<a:noFill/>"

    if fill_type == "solid":
        return f"<a:solidFill>{_colour_xml(color=fill.get('color'))}</a:solidFill>"

    if fill_type == "gradient":
        stops = "".join(
            f'<a:gs pos="{round(max(0.0, min(1.0, float(stop.get("pos", 0)))) * 100000)}">{_colour_xml(color=stop.get("color"))}</a:gs>'
            for stop in fill.get("stops", [])
        )
        angle = round(float(fill.get("angle", 0)) * 60000) % 21600000
        path = fill.get("path")
        if path:
            extra = f'<a:path path="{xml_escape_attr(value=str(path))}"><a:fillToRect/></a:path>'
        else:
            extra = f'<a:lin ang="{angle}" scaled="1"/>'

        return f'<a:gradFill rotWithShape="1"><a:gsLst>{stops}</a:gsLst>{extra}</a:gradFill>'

    if fill_type == "pattern":
        return f'<a:pattFill prst="{xml_escape_attr(value=fill.get("preset", "pct5"))}"><a:fgClr>{_colour_xml(color=fill.get("fg"))}</a:fgClr><a:bgClr>{_colour_xml(color=fill.get("bg"))}</a:bgClr></a:pattFill>'

    if fill_type == "image":
        relation_id = fill.get("rel_id")
        if not relation_id:
            raise PptxError("image fill relationship is missing")

        relation_id = xml_escape_attr(value=str(relation_id))
        return f'<a:blipFill><a:blip r:embed="{relation_id}"/><a:stretch><a:fillRect/></a:stretch></a:blipFill>'

    raise PptxError(f"unsupported fill type: {fill_type}")


def _stroke_xml(stroke: dict[str, Any] | None) -> str:
    """Serialize model stroke properties into DrawingML line XML"""

    if not stroke:
        return "<a:ln><a:noFill/></a:ln>"

    width = stroke.get("width", 12700)
    cap = ""
    cap_value = stroke.get("cap")
    if cap_value:
        cap = f' cap="{xml_escape_attr(value=str(cap_value))}"'

    dash = ""
    dash_value = stroke.get("dash")
    if dash_value:
        dash = f'<a:prstDash val="{xml_escape_attr(value=str(dash_value))}"/>'

    ends = ""
    for source, tag in (("head_end", "headEnd"), ("tail_end", "tailEnd")):
        end = stroke.get(source)
        if end:
            end_attrs = f' type="{xml_escape_attr(value=str(end.get("type", "none")))}"'
            if end.get("w"):
                end_attrs += f' w="{xml_escape_attr(value=str(end["w"]))}"'

            if end.get("len"):
                end_attrs += f' len="{xml_escape_attr(value=str(end["len"]))}"'

            ends += f"<a:{tag}{end_attrs}/>"

    return f'<a:ln w="{width}"{cap}>{_fill_xml(fill=stroke.get("fill"))}{dash}{ends}</a:ln>'


def _run_xml(run: TextRun) -> str:
    """Serialize one TextRun model into DrawingML run or field XML"""

    attrs = ""
    if run.bold is not None:
        attrs += f' b="{int(run.bold)}"'

    if run.italic is not None:
        attrs += f' i="{int(run.italic)}"'

    if run.underline is not None:
        underline = "none"
        if run.underline:
            underline = "sng"
        attrs += f' u="{underline}"'

    if run.strike is not None:
        strike = "noStrike"
        if run.strike:
            strike = "sngStrike"
        attrs += f' strike="{strike}"'

    if run.font_size is not None:
        attrs += f' sz="{round(run.font_size * 100)}"'

    if run.baseline is not None:
        attrs += f' baseline="{round(run.baseline * 100000)}"'

    if run.letter_spacing is not None:
        attrs += f' spc="{round(run.letter_spacing * 100)}"'

    props = ""
    if run.color:
        props += f"<a:solidFill>{_colour_xml(color=run.color)}</a:solidFill>"

    if run.font_family:
        props += f'<a:latin typeface="{xml_escape_attr(value=run.font_family)}"/>'

    if run.hyperlink or run.hyperlink_action:
        link_attrs = ""
        if run.hyperlink:
            link_attrs += f' r:id="{xml_escape_attr(value=run.hyperlink)}"'

        if run.hyperlink_action:
            link_attrs += f' action="{xml_escape_attr(value=run.hyperlink_action)}"'

        props += f"<a:hlinkClick{link_attrs}/>"

    if attrs or props:
        run_properties = f"<a:rPr{attrs}>{props}</a:rPr>"
    else:
        run_properties = "<a:rPr/>"

    if run.field:
        return f'<a:fld type="{xml_escape_attr(value=run.field)}" id="{{00000000-0000-0000-0000-000000000000}}">{run_properties}<a:t>{xml_escape_text(value=run.text)}</a:t></a:fld>'

    lines = run.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    fragments = [f'<a:r xmlns:a="{A_NS}">{run_properties}<a:t>{xml_escape_text(value=line)}</a:t></a:r>' for line in lines]
    return f'<a:br xmlns:a="{A_NS}">{run_properties}</a:br>'.join(fragments)


def _bullet_xml(bullet: dict[str, Any]) -> str:
    """Serialize the paragraph's explicit DrawingML list marker"""
    if bullet["type"] == "none":
        return "<a:buNone/>"

    if bullet["type"] == "number":
        return f'<a:buAutoNum type="{xml_escape_attr(value=bullet.get("num_type", "arabicPeriod"))}"/>'

    return f'<a:buChar char="{xml_escape_attr(value=bullet.get("char", "•"))}"/>'


def _paragraph_xml(paragraph: Paragraph) -> str:
    """Serialize one Paragraph model into DrawingML paragraph XML"""

    attrs = ""
    align_map = {"left": "l", "center": "ctr", "right": "r", "justify": "just"}
    if paragraph.align:
        attrs += f' algn="{align_map.get(paragraph.align, paragraph.align)}"'

    if paragraph.level is not None:
        attrs += f' lvl="{paragraph.level}"'

    if paragraph.mar_l is not None:
        attrs += f' marL="{paragraph.mar_l}"'

    if paragraph.indent is not None:
        attrs += f' indent="{paragraph.indent}"'

    extras = ""
    if paragraph.line_height is not None:
        extras += f'<a:lnSpc><a:spcPct val="{round(paragraph.line_height * 1000)}"/></a:lnSpc>'
    elif paragraph.line_exact is not None:
        extras += (
            f'<a:lnSpc><a:spcPts val="{round(paragraph.line_exact * 100)}"/></a:lnSpc>'
        )

    if paragraph.space_before is not None:
        extras += f'<a:spcBef><a:spcPts val="{round(paragraph.space_before * 100)}"/></a:spcBef>'

    if paragraph.space_after is not None:
        extras += f'<a:spcAft><a:spcPts val="{round(paragraph.space_after * 100)}"/></a:spcAft>'

    if paragraph.bullet:
        extras += _bullet_xml(bullet=paragraph.bullet)

    paragraph_properties = ""
    if attrs or extras:
        paragraph_properties = f"<a:pPr{attrs}>{extras}</a:pPr>"

    return f"<a:p>{paragraph_properties}{''.join(_run_xml(run=run) for run in paragraph.runs)}<a:endParaRPr/></a:p>"


def _text_xml(body: TextBody | None) -> str:
    """Serialize one TextBody model into PresentationML text-body XML"""

    if body is None:
        return ""

    insets = body.insets or {"l": 91440, "t": 45720, "r": 91440, "b": 45720}
    anchor = "t"
    if body.anchor == "middle":
        anchor = "ctr"
    elif body.anchor == "bottom":
        anchor = "b"

    wrap = "square"
    if body.wrap is False:
        wrap = "none"

    wrap_attr = ""
    if body.wrap is not None:
        wrap_attr = f' wrap="{wrap}"'
    body_pr = f'<a:bodyPr lIns="{insets.get("l", 91440)}" tIns="{insets.get("t", 45720)}" rIns="{insets.get("r", 91440)}" bIns="{insets.get("b", 45720)}" anchor="{anchor}"{wrap_attr}>'
    if body.autofit == "shrink":
        font_scale = 1.0
        if body.font_scale is not None:
            font_scale = body.font_scale

        body_pr += (
            f'<a:normAutofit fontScale="{round(font_scale * 100000)}"/>'
        )
    elif body.autofit == "resize":
        body_pr += "<a:spAutoFit/>"
    else:
        body_pr += "<a:noAutofit/>"

    body_pr += "</a:bodyPr>"
    paragraphs = body.paragraphs
    if not paragraphs:
        paragraphs = [Paragraph(runs=[TextRun(text="")])]

    return f"<p:txBody>{body_pr}<a:lstStyle/>{''.join(_paragraph_xml(paragraph=paragraph) for paragraph in paragraphs)}</p:txBody>"


def _table_xml(element: Element, nv_properties: str) -> str:
    """Serialize one editable table element into PresentationML graphic-frame XML"""

    widths = element.col_widths or [max(1, element.transform.offset.cx)]
    heights = element.row_heights or [max(1, element.transform.offset.cy)]
    grid = "".join(f'<a:gridCol w="{max(1, width)}"/>' for width in widths)
    continuations: dict[tuple[int, int], set[str]] = {}
    for row_index, row in enumerate(element.rows):
        for column_index, cell in enumerate(row):
            if cell.get("h_merge") or cell.get("v_merge"):
                continue
            for row_offset in range(cell.get("row_span", 1)):
                for column_offset in range(cell.get("grid_span", 1)):
                    if not row_offset and not column_offset:
                        continue
                    flags = continuations.setdefault((row_index + row_offset, column_index + column_offset), set())
                    if row_offset:
                        flags.add("v_merge")
                    if column_offset:
                        flags.add("h_merge")

    table_rows = ""
    for row_index, height in enumerate(heights):
        cells: list[dict[str, Any]] = []
        if row_index < len(element.rows):
            cells = element.rows[row_index]

        cells_xml = ""
        for column_index in range(len(widths)):
            cell: dict[str, Any] = {}
            if column_index < len(cells):
                cell = cells[column_index]

            attrs = ""
            if cell.get("grid_span", 1) > 1:
                attrs += f' gridSpan="{cell["grid_span"]}"'

            if cell.get("row_span", 1) > 1:
                attrs += f' rowSpan="{cell["row_span"]}"'

            continuation = continuations.get((row_index, column_index), set())
            if cell.get("h_merge") or "h_merge" in continuation:
                attrs += ' hMerge="1"'

            if cell.get("v_merge") or "v_merge" in continuation:
                attrs += ' vMerge="1"'

            fill = ""
            cell_fill = cell.get("fill")
            if cell_fill:
                fill = _fill_xml(fill=cell_fill)

            text = cell.get("text")
            if text is None:
                text = TextBody(paragraphs=[Paragraph(runs=[TextRun(text="")])])

            body = _text_xml(body=text)
            body = body.replace("<p:txBody>", "<a:txBody>").replace(
                "</p:txBody>", "</a:txBody>"
            )
            cells_xml += f"<a:tc{attrs}>{body}<a:tcPr>{fill}</a:tcPr></a:tc>"

        table_rows += f'<a:tr h="{max(1, height)}">{cells_xml}</a:tr>'

    xfrm = element.transform.offset
    frame_xfrm = f'<p:xfrm><a:off x="{xfrm.x}" y="{xfrm.y}"/><a:ext cx="{xfrm.cx}" cy="{xfrm.cy}"/></p:xfrm>'
    return f'<p:graphicFrame><p:nvGraphicFramePr>{nv_properties}<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>{frame_xfrm}<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr/><a:tblGrid>{grid}</a:tblGrid>{table_rows}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'


def _edits(xml: str, replacements: list[tuple[int, int, str]]) -> str:
    """Apply nonoverlapping source edits without disturbing surrounding XML"""

    ordered = sorted(enumerate(replacements), key=lambda item: (item[1][0], item[1][1], item[0]), reverse=True)
    for _, (start, end, value) in ordered:
        xml = xml[:start] + value + xml[end:]

    return xml


def _attributes(opening: str, values: dict[str, str | None]) -> str:
    """Update unqualified attributes on an existing XML opening tag"""

    for name, value in values.items():
        pattern = rf'''\s+{re.escape(name)}\s*=\s*(?:"[^"]*"|'[^']*')'''
        opening = re.sub(pattern=pattern, repl="", string=opening)
        if value is not None:
            end = opening.rfind(">")
            if opening[:end].rstrip().endswith("/"):
                end = opening.rfind("/", 0, end)

            opening = opening[:end] + f' {name}="{xml_escape_attr(value=value)}"' + opening[end:]

    return opening


def _with_namespaces(xml: str) -> str:
    """Declare the namespaces required by generated DrawingML fragments"""

    end = xml.index(">") + 1
    opening = _attributes(opening=xml[:end], values={"xmlns:p": P_NS, "xmlns:a": A_NS, "xmlns:r": R_NS})
    return opening + xml[end:]


def _anchor_namespaces(element: Element) -> str:
    """Add inherited bindings to the original XML without baking pending edits"""

    xml = element.anchor.original_xml
    end = xml.index(">") + 1
    opening = xml[:end]
    bindings = dict(element.anchor.namespaces)
    for prefix, uri in {"p": P_NS, "a": A_NS, "r": R_NS}.items():
        bindings.setdefault(prefix, uri)
    for prefix, uri in bindings.items():
        if prefix == "xml":
            continue
        name = "xmlns"
        if prefix:
            name = f"xmlns:{prefix}"
        pattern = rf'''\s+{re.escape(name)}\s*=\s*(?:"[^"]*"|'[^']*')'''
        if re.search(pattern=pattern, string=opening) is None:
            opening = _attributes(opening=opening, values={name: uri})
    return opening + xml[end:]


def _text_frame_patch(xml: str, namespaces: dict[str, str], patch: dict[str, Any]) -> str:
    """Edit text-frame attributes and autofit while leaving other properties intact"""
    spans = xml_spans(xml=xml, namespaces=namespaces)
    props = next(span for span in spans if span.depth == 1 and span.name == f"{A_NS}}}bodyPr")
    attrs = {f"{edge}Ins": str(value) for edge, value in patch.get("insets", {}).items()}
    if "anchor" in patch:
        attrs["anchor"] = {"top": "t", "middle": "ctr", "bottom": "b"}[patch["anchor"]]

    if "wrap" in patch:
        attrs["wrap"] = {True: "square", False: "none"}[patch["wrap"]]

    opening = _attributes(opening=xml[props.start:props.open_end], values=attrs)
    edits = [(props.start, props.open_end, opening)]
    if "autofit" in patch:
        tag = {"none": "noAutofit", "shrink": "normAutofit", "resize": "spAutoFit"}[patch["autofit"]]
        markup = f'<a:{tag} xmlns:a="{A_NS}"/>'
        children = [span for span in spans if span.depth == 2 and props.open_end <= span.start < props.close_start]
        current = next((span for span in children if span.name in {f"{A_NS}}}{name}" for name in ("noAutofit", "normAutofit", "spAutoFit")}), None)
        if current is not None:
            edits.append((current.start, current.end, markup))
        elif props.close_start == props.end:
            name = opening[1:].split()[0].rstrip("/>")
            edits[0] = (props.start, props.end, f"{opening[:-2]}>{markup}</{name}>")
        else:
            position = next((span.start for span in children if span.name != f"{A_NS}}}prstTxWarp"), props.close_start)
            edits.append((position, position, markup))

    return _edits(xml=xml, replacements=edits)


def _text_patch(xml: str, body: TextBody, namespaces: dict[str, str], font: dict[str, Any] | None = None, paragraphs: dict[int, dict[str, Any]] | None = None) -> str:
    """Patch text and selected formatting in a source text body"""

    spans = xml_spans(xml=xml, namespaces=namespaces)
    if paragraphs:
        for index in sorted(paragraphs, reverse=True):
            paragraph_spans = [span for span in spans if span.depth == 1 and span.name == f"{A_NS}}}p"]
            if index >= len(paragraph_spans):
                continue
            paragraph_span = paragraph_spans[index]
            patch = paragraphs[index]
            if not any(key in patch for key in ("line_height", "line_exact", "space_before", "space_after", "bullet")):
                continue
            ppr = next((span for span in spans if span.depth == 2 and span.name == f"{A_NS}}}pPr" and paragraph_span.open_end <= span.start < paragraph_span.close_start), None)
            if ppr is None:
                xml = xml[:paragraph_span.open_end] + f'<a:pPr xmlns:a="{A_NS}"></a:pPr>' + xml[paragraph_span.open_end:]
            elif ppr.close_start == ppr.end:
                opening = xml[ppr.start:ppr.open_end].rstrip()[:-2] + ">"
                tag = xml[ppr.start + 1:ppr.open_end].split()[0].rstrip("/>")
                xml = xml[:ppr.start] + opening + f"</{tag}>" + xml[ppr.end:]
            spans = xml_spans(xml=xml, namespaces=namespaces)
        spans = xml_spans(xml=xml, namespaces=namespaces)
    paragraph_spans = [span for span in spans if span.depth == 1 and span.name == f"{A_NS}}}p"]
    if len(paragraph_spans) != len(body.paragraphs):
        generated = _text_xml(body=body)
        if spans[0].name == f"{A_NS}}}txBody":
            generated = generated.replace("p:txBody", "a:txBody")

        return _with_namespaces(xml=generated)

    replacements: list[tuple[int, int, str]] = []
    for index, (span, paragraph) in enumerate(zip(paragraph_spans, body.paragraphs, strict=True)):
        raw = xml[span.start:span.end]
        parts = xml_spans(xml=raw, namespaces=span.namespaces)
        runs = [item for item in parts if item.depth == 1 and item.name in {f"{A_NS}}}r", f"{A_NS}}}fld", f"{A_NS}}}br"}]
        if not runs and len(paragraph.runs) == 1:
            end_properties = next((item for item in parts if item.depth == 1 and item.name == f"{A_NS}}}endParaRPr"), None)
            position = parts[0].close_start
            if end_properties is not None:
                position = end_properties.start
            generated = _with_namespaces(xml=_run_xml(run=paragraph.runs[0]))
            if parts[0].close_start == parts[0].end:
                opening = raw.rstrip()[:-2] + ">"
                tag = raw[1:].split()[0].rstrip("/>")
                generated = opening + generated + f"</{tag}>"
            else:
                generated = raw[:position] + generated + raw[position:]

            replacements.append((span.start, span.end, generated))
            continue
        if len(runs) != len(paragraph.runs):
            generated = _with_namespaces(xml=_paragraph_xml(paragraph=paragraph))
            replacements.append((span.start, span.end, generated))
            continue

        changes: list[tuple[int, int, str]] = []
        paragraph_patch = (paragraphs or {}).get(index, {})
        if paragraph_patch:
            ppr = next((item for item in parts if item.depth == 1 and item.name == f"{A_NS}}}pPr"), None)
            attrs: dict[str, str | None] = {}
            align = {"left": "l", "center": "ctr", "right": "r", "justify": "just"}
            for key, name in (("align", "algn"), ("level", "lvl"), ("mar_l", "marL"), ("indent", "indent")):
                if key in paragraph_patch:
                    value = paragraph_patch[key]
                    if key == "align" and value is not None:
                        value = align.get(value, value)
                    attrs[name] = None
                    if value is not None:
                        attrs[name] = str(value)

            if ppr is None:
                opening = _attributes(opening=f'<a:pPr xmlns:a="{A_NS}"/>', values=attrs)
                changes.append((parts[0].open_end, parts[0].open_end, opening))
            else:
                changes.append((ppr.start, ppr.open_end, _attributes(opening=raw[ppr.start:ppr.open_end], values=attrs)))
                spacing = (("line_height", "lnSpc", "spcPct", 1000), ("line_exact", "lnSpc", "spcPts", 100), ("space_before", "spcBef", "spcPts", 100), ("space_after", "spcAft", "spcPts", 100))
                handled: set[str] = set()
                for key, tag, child, factor in spacing:
                    if key not in paragraph_patch or tag in handled:
                        continue
                    handled.add(tag)
                    old = next((item for item in parts if item.depth == 2 and item.name == f"{A_NS}}}{tag}" and ppr.start < item.start < ppr.end), None)
                    value = paragraph_patch[key]
                    generated = ""
                    if value is not None:
                        generated = f'<a:{tag} xmlns:a="{A_NS}"><a:{child} val="{round(value * factor)}"/></a:{tag}>'
                    if old:
                        changes.append((old.start, old.end, generated))
                    elif generated and ppr.close_start < ppr.end:
                        order = ("lnSpc", "spcBef", "spcAft")
                        earlier = {f"{A_NS}}}{name}" for name in order[:order.index(tag) + 1]}
                        position = next((item.start for item in parts if item.depth == 2 and ppr.open_end <= item.start < ppr.close_start and item.name not in earlier), ppr.close_start)
                        changes.append((position, position, generated))

                if "bullet" in paragraph_patch:
                    children = [item for item in parts if item.depth == 2 and ppr.open_end <= item.start < ppr.close_start]
                    kinds = {f"{A_NS}}}{name}" for name in ("buNone", "buChar", "buAutoNum", "buBlip")}
                    current = next((item for item in children if item.name in kinds), None)
                    markup = _with_namespaces(xml=_bullet_xml(bullet=paragraph_patch["bullet"]))
                    if current is not None:
                        changes.append((current.start, current.end, markup))
                    else:
                        later = {f"{A_NS}}}{name}" for name in ("tabLst", "defRPr", "extLst")}
                        position = next((item.start for item in children if item.name in later), ppr.close_start)
                        changes.append((position, position, markup))

        for run_span, run in zip(runs, paragraph.runs, strict=True):
            if run_span.name == f"{A_NS}}}br" and run.text != "\n":
                generated = ""
                if run.text:
                    generated = _with_namespaces(xml=_run_xml(run=run))
                changes.append((run_span.start, run_span.end, generated))
                continue
            if run_span.name in {f"{A_NS}}}r", f"{A_NS}}}fld"} and ("\n" in run.text or "\r" in run.text):
                changes.append((run_span.start, run_span.end, _run_xml(run=run)))
                continue

            run_parts = [item for item in parts if run_span.open_end <= item.start < run_span.end]
            text_span = next((item for item in run_parts if item.depth == 2 and item.name == f"{A_NS}}}t"), None)
            if text_span is not None:
                text = xml_escape_text(value=run.text)
                if text_span.close_start == text_span.end:
                    opening = raw[text_span.start:text_span.open_end].rstrip()[:-2] + ">"
                    tag = raw[text_span.start + 1:text_span.open_end].split()[0].rstrip("/>")
                    changes.append((text_span.start, text_span.end, opening + text + f"</{tag}>"))
                else:
                    changes.append((text_span.open_end, text_span.close_start, text))

            if font:
                rpr = next((item for item in run_parts if item.depth == 2 and item.name == f"{A_NS}}}rPr"), None)
                values: dict[str, str | None] = {}
                for key, name in (("bold", "b"), ("italic", "i"), ("underline", "u"), ("strike", "strike"), ("font_size", "sz")):
                    if key not in font:
                        continue
                    value = font[key]
                    values[name] = None
                    if value is not None:
                        if key == "font_size":
                            values[name] = str(round(value * 100))
                        elif key == "underline":
                            values[name] = "none"
                            if value:
                                values[name] = "sng"
                        elif key == "strike":
                            values[name] = "noStrike"
                            if value:
                                values[name] = "sngStrike"
                        else:
                            values[name] = str(int(value))

                children: list[str] = []
                for key, name in (("font_family", "latin"), ("color", "solidFill")):
                    if key not in font:
                        continue
                    old = next((item for item in run_parts if item.depth == 3 and item.name == f"{A_NS}}}{name}"), None)
                    generated = ""
                    if font[key] is not None:
                        if key == "font_family":
                            generated = f'<a:latin xmlns:a="{A_NS}" typeface="{xml_escape_attr(value=str(font[key]))}"/>'
                        else:
                            generated = f'<a:solidFill xmlns:a="{A_NS}">{_colour_xml(color=font[key])}</a:solidFill>'
                    if old:
                        changes.append((old.start, old.end, generated))
                    else:
                        children.append(generated)

                if rpr is None:
                    opening = _attributes(opening=f'<a:rPr xmlns:a="{A_NS}">', values=values)
                    changes.append((run_span.open_end, run_span.open_end, opening + "".join(children) + "</a:rPr>"))
                elif rpr.close_start == rpr.end and any(children):
                    opening = _attributes(opening=raw[rpr.start:rpr.open_end], values=values)
                    opening = opening.rstrip()[:-2] + ">"
                    tag_name = raw[rpr.start + 1:rpr.open_end].split()[0].rstrip("/>")
                    changes.append((rpr.start, rpr.end, opening + "".join(children) + f"</{tag_name}>"))
                else:
                    changes.append((rpr.start, rpr.open_end, _attributes(opening=raw[rpr.start:rpr.open_end], values=values)))
                    if children:
                        changes.append((rpr.close_start, rpr.close_start, "".join(children)))

        replacements.append((span.start, span.end, _edits(xml=raw, replacements=changes)))

    return _edits(xml=xml, replacements=replacements)


def _patch_transform(xml: str, namespaces: dict[str, str], transform: Transform, child_offset: EmuRect | None) -> str:
    """Update transform geometry while preserving other source attributes and children"""

    spans = xml_spans(xml=xml, namespaces=namespaces)
    root = spans[0]
    if root.close_start == root.end:
        opening = xml[:root.open_end].rstrip()[:-2] + ">"
        tag = xml[1:root.open_end].split()[0].rstrip("/>")
        xml = opening + f"</{tag}>"
        spans = xml_spans(xml=xml, namespaces=namespaces)
        root = spans[0]
    rotation = None
    flip_h = None
    flip_v = None
    if transform.rot:
        rotation = str(transform.rot)
    if transform.flip_h:
        flip_h = "1"
    if transform.flip_v:
        flip_v = "1"
    replacements = [(root.start, root.open_end, _attributes(opening=xml[root.start:root.open_end], values={"rot": rotation, "flipH": flip_h, "flipV": flip_v}))]
    rect = transform.offset
    geometry = [("off", {"x": str(rect.x), "y": str(rect.y)}), ("ext", {"cx": str(rect.cx), "cy": str(rect.cy)})]
    if child_offset is not None:
        geometry.extend([("chOff", {"x": str(child_offset.x), "y": str(child_offset.y)}), ("chExt", {"cx": str(child_offset.cx), "cy": str(child_offset.cy)})])
    order = {name: index for index, name in enumerate(("off", "ext", "chOff", "chExt", "extLst"))}
    for name, values in geometry:
        existing = next((span for span in spans if span.depth == 1 and span.name == f"{A_NS}}}{name}"), None)
        if existing is None:
            following = next((span for span in spans if span.depth == 1 and span.name.startswith(f"{A_NS}}}") and order.get(span.name.rsplit("}", 1)[-1], len(order)) > order[name]), None)
            position = root.close_start
            if following:
                position = following.start
            value = _attributes(opening=f'<a:{name} xmlns:a="{A_NS}"/>', values=values)
            replacements.append((position, position, value))
        else:
            opening = _attributes(opening=xml[existing.start:existing.open_end], values=values)
            replacements.append((existing.start, existing.open_end, opening))
    return _edits(xml=xml, replacements=replacements)


def _patch_element(element: Element) -> str:
    """Patch the edited portions of an anchored element while retaining other OOXML"""

    xml = element.anchor.original_xml
    namespaces = element.anchor.namespaces
    spans = xml_spans(xml=xml, namespaces=namespaces)
    changes = element.changes
    for span in reversed(spans):
        if span.depth == 1 and span.name in {f"{P_NS}}}spPr", f"{P_NS}}}grpSpPr"} and span.close_start == span.end:
            if changes.get("transform") or "fill" in changes or "stroke" in changes:
                opening = xml[span.start:span.open_end].rstrip()[:-2] + ">"
                tag = xml[span.start + 1:span.open_end].split()[0].rstrip("/>")
                xml = xml[:span.start] + opening + f"</{tag}>" + xml[span.end:]
    spans = xml_spans(xml=xml, namespaces=namespaces)
    if element.type == "picture":
        original = _parse_picture(node=_fragment(xml=xml, namespaces=namespaces)[0], anchor=element.anchor, theme={}, relations={})
        for span in reversed(spans):
            if span.name == f"{A_NS}}}blip" and span.close_start == span.end and element.opacity != original.opacity and element.opacity is not None and element.opacity < 1:
                opening = xml[span.start:span.open_end].rstrip()[:-2] + ">"
                tag = xml[span.start + 1:span.open_end].split()[0].rstrip("/>")
                xml = xml[:span.start] + opening + f"</{tag}>" + xml[span.end:]
        spans = xml_spans(xml=xml, namespaces=namespaces)
    root = spans[0]
    replacements: list[tuple[int, int, str]] = []

    def replace_child(parent: Any, names: set[str], value: str, before: set[str] | None = None) -> None:
        """Replace a direct child or insert it before the specified later children"""

        children = [span for span in spans if span.depth == parent.depth + 1 and parent.open_end <= span.start < parent.close_start]
        old = next((span for span in children if span.name in names), None)
        if old:
            replacements.append((old.start, old.end, value))
        elif parent.close_start < parent.end:
            following = next((span for span in children if span.name in (before or set())), None)
            position = parent.close_start
            if following:
                position = following.start
            replacements.append((position, position, value))
        elif value:
            opening = xml[parent.start:parent.open_end].rstrip()[:-2] + ">"
            tag = xml[parent.start + 1:parent.open_end].split()[0].rstrip("/>")
            replacements.append((parent.start, parent.end, opening + value + f"</{tag}>"))

    if changes.get("transform"):
        parent_names = {f"{P_NS}}}spPr", f"{P_NS}}}grpSpPr"}
        parent = next((span for span in spans if span.depth == 1 and span.name in parent_names), root)
        existing = next((span for span in spans if span.depth == parent.depth + 1 and parent.open_end <= span.start < parent.close_start and span.name in {f"{A_NS}}}xfrm", f"{P_NS}}}xfrm"}), None)
        if existing is None:
            transform = _xfrm_xml(transform=element.transform, child_offset=element.child_offset)
            if element.type in {"table", "chart"}:
                transform = transform.replace("a:xfrm", "p:xfrm")
            transform = _with_namespaces(xml=transform)
        else:
            transform = _patch_transform(xml=xml[existing.start:existing.end], namespaces=existing.namespaces, transform=element.transform, child_offset=element.child_offset)
        if parent is root:
            before = {span.name for span in spans if span.depth == 1 and span.name != f"{P_NS}}}nvGraphicFramePr"}
        else:
            before = {span.name for span in spans if span.depth == parent.depth + 1 and parent.open_end <= span.start < parent.close_start}
        replace_child(parent=parent, names={f"{A_NS}}}xfrm", f"{P_NS}}}xfrm"}, value=transform, before=before)

    parent = next((span for span in spans if span.depth == 1 and span.name == f"{P_NS}}}spPr"), None)
    if "chart_relationship" in changes:
        chart = next(span for span in spans if span.name == f"{C_NS}}}chart")
        opening = xml[chart.start:chart.open_end]
        relation_name = next((f"{prefix}:id" for prefix, uri in chart.namespaces.items() if prefix and uri == R_NS and f"{prefix}:id=" in opening), "r:id")
        value = _attributes(opening=opening, values={f"xmlns:{relation_name.split(':')[0]}": R_NS, relation_name: element.chart_r_id})
        replacements.append((chart.start, chart.open_end, value))

    if "hyperlink" in changes or "alt_text" in changes:
        properties = next(span for span in spans if span.depth == 2 and span.name == f"{P_NS}}}cNvPr")
        if "hyperlink" in changes:
            replace_child(parent=properties, names={f"{A_NS}}}hlinkClick"}, value=_hyperlink_xml(element=element), before={f"{A_NS}}}{name}" for name in ("hlinkHover", "extLst")})

        if "alt_text" in changes:
            for index, (start, end, value) in enumerate(replacements):
                if (start, end) == (properties.start, properties.end):
                    opening, closing, children = value.partition(">")
                    replacements[index] = (start, end, _attributes(opening=opening + closing, values={"descr": element.descr}) + children)
                    break
            else:
                opening = _attributes(opening=xml[properties.start:properties.open_end], values={"descr": element.descr})
                replacements.append((properties.start, properties.open_end, opening))

    if parent is not None:
        if "fill" in changes:
            value = _with_namespaces(xml=_fill_xml(fill=element.fill))
            if element.fill and element.fill.get("type") == "gradient":
                old = next((span for span in spans if span.depth == parent.depth + 1 and span.name == f"{A_NS}}}gradFill" and parent.open_end <= span.start < parent.close_start), None)
                if old is not None:
                    old_node = _fragment(xml=xml[old.start:old.end], namespaces=old.namespaces)[0]
                    attrs = {name: old_node.get(name) for name in ("flip", "rotWithShape") if old_node.get(name) is not None}
                    end = value.index(">") + 1
                    value = _attributes(opening=value[:end], values=attrs) + value[end:]
            replace_child(parent=parent, names={f"{A_NS}}}{name}" for name in ("noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill")}, value=value, before={f"{A_NS}}}{name}" for name in ("ln", "effectLst", "effectDag", "scene3d", "sp3d", "extLst")})
        if "stroke" in changes:
            value = _with_namespaces(xml=_stroke_xml(stroke=element.stroke))
            replace_child(parent=parent, names={f"{A_NS}}}ln"}, value=value, before={f"{A_NS}}}{name}" for name in ("effectLst", "effectDag", "scene3d", "sp3d", "extLst")})

    if element.type in {"shape", "text"} and element.text and (changes.get("text") or "font" in changes or "paragraphs" in changes or "text_frame" in changes or not changes):
        body_span = next((span for span in spans if span.depth == 1 and span.name == f"{P_NS}}}txBody"), None)
        if body_span:
            body_xml = xml[body_span.start:body_span.end]
            patched = _text_patch(xml=body_xml, body=element.text, namespaces=body_span.namespaces, font=changes.get("font"), paragraphs=changes.get("paragraphs"))
            if "text_frame" in changes:
                patched = _text_frame_patch(xml=patched, namespaces=body_span.namespaces, patch=changes["text_frame"])

            replacements.append((body_span.start, body_span.end, patched))
        else:
            generated = _with_namespaces(xml=_text_xml(body=element.text))
            replacements.append((root.close_start, root.close_start, generated))

    if element.type == "table" and "table_dimensions" in changes:
        for tag, attr, dimensions in (("gridCol", "w", element.col_widths), ("tr", "h", element.row_heights)):
            entries = (span for span in spans if span.name == f"{A_NS}}}{tag}")
            for span, dimension in zip(entries, dimensions, strict=True):
                opening = _attributes(opening=xml[span.start:span.open_end], values={attr: str(dimension)})
                replacements.append((span.start, span.open_end, opening))

    if element.type == "table" and (changes.get("table_text") or "table_merges" in changes):
        row_spans = [span for span in spans if span.name == f"{A_NS}}}tr"]
        for row_span, row in zip(row_spans, element.rows, strict=False):
            cell_spans = [span for span in spans if span.depth == row_span.depth + 1 and span.name == f"{A_NS}}}tc" and row_span.open_end <= span.start < row_span.close_start]
            for cell_span, cell in zip(cell_spans, row, strict=False):
                attrs: dict[str, str | None] = {}
                node = _fragment(xml=xml[cell_span.start:cell_span.end], namespaces=cell_span.namespaces)[0]
                for key, attr in (("h_merge", "hMerge"), ("v_merge", "vMerge")):
                    if cell.get(key) and node.get(attr) not in {"1", "true", "on"}:
                        attrs[attr] = "1"
                    elif not cell.get(key) and node.get(attr) in {"1", "true", "on"}:
                        attrs[attr] = None

                for key, attr in (("grid_span", "gridSpan"), ("row_span", "rowSpan")):
                    value = cell.get(key, 1)
                    if value > 1 and node.get(attr) != str(value):
                        attrs[attr] = str(value)
                    elif value == 1 and node.get(attr) not in {None, "1"}:
                        attrs[attr] = None

                if attrs:
                    replacements.append((cell_span.start, cell_span.open_end, _attributes(opening=xml[cell_span.start:cell_span.open_end], values=attrs)))

    if element.type == "table" and changes.keys() & {"table_text", "font", "fill", "cells"}:
        spans_by_cell = [span for span in spans if span.name == f"{A_NS}}}tc"]
        grid = ((row, column, cell) for row, cells in enumerate(element.rows) for column, cell in enumerate(cells))
        for cell, (row, column, data) in zip(spans_by_cell, grid, strict=False):
            patch = changes.get("cells", {}).get((row, column), {})
            font = {**changes.get("font", {}), **patch.get("font", {})}
            if not (patch or changes.keys() & {"table_text", "font", "fill"}):
                continue

            children = {span.name: span for span in spans if span.depth == cell.depth + 1 and cell.open_end <= span.start < cell.close_start}
            if "fill" in changes or "fill" in patch:
                cell_properties = children.get(f"{A_NS}}}tcPr")
                value = _with_namespaces(xml=_fill_xml(fill=data["fill"]))
                if cell_properties is None:
                    replacements.append((cell.close_start, cell.close_start, f'<a:tcPr xmlns:a="{A_NS}">{value}</a:tcPr>'))
                else:
                    replace_child(parent=cell_properties, names={f"{A_NS}}}{name}" for name in ("noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill")}, value=value, before={f"{A_NS}}}extLst"})

            body = data["text"]
            if not isinstance(body, TextBody) or not (changes.get("table_text") or patch.get("text") or font):
                continue

            text_span = children.get(f"{A_NS}}}txBody")
            if text_span:
                raw = xml[text_span.start:text_span.end]
                replacements.append((text_span.start, text_span.end, _text_patch(xml=raw, body=body, namespaces=text_span.namespaces, font=font)))
            else:
                raw = _text_xml(body=body).replace("p:txBody", "a:txBody")
                replacements.append((cell.open_end, cell.open_end, _with_namespaces(xml=raw)))

    if element.type == "picture":
        original = _parse_picture(node=_fragment(xml=xml, namespaces=namespaces)[0], anchor=element.anchor, theme={}, relations={})
        blip_fill = next((span for span in spans if span.depth == 1 and span.name == f"{P_NS}}}blipFill"), None)
        if blip_fill and element.src_rect != original.src_rect:
            value = ""
            if element.src_rect is not None:
                attrs = " ".join(f'{key}="{round(value * 100000)}"' for key, value in element.src_rect.items())
                value = f'<a:srcRect xmlns:a="{A_NS}" {attrs}/>'
            replace_child(parent=blip_fill, names={f"{A_NS}}}srcRect"}, value=value, before={f"{A_NS}}}stretch", f"{A_NS}}}tile"})
        blip = next((span for span in spans if span.name == f"{A_NS}}}blip"), None)
        if blip and "picture_relationship" in changes:
            opening = xml[blip.start:blip.open_end]
            attrs = {f"{prefix}:{name}": None for prefix, uri in blip.namespaces.items() if prefix and uri == R_NS for name in ("embed", "link")}
            attrs.update({"xmlns:r": R_NS, "r:embed": element.media_r_id})
            replacements.append((blip.start, blip.open_end, _attributes(opening=opening, values=attrs)))

        if blip and element.opacity != original.opacity:
            value = ""
            if element.opacity is not None and element.opacity < 1:
                value = f'<a:alphaModFix xmlns:a="{A_NS}" amt="{round(element.opacity * 100000)}"/>'
            replace_child(parent=blip, names={f"{A_NS}}}alphaModFix"}, value=value)

    if element.type == "group" and (element.is_dirty or changes.get("children")):
        child_names = {f"{P_NS}}}{name}" for name in ("sp", "pic", "grpSp", "graphicFrame", "cxnSp")}
        original = [span for span in spans if span.depth == 1 and span.name in child_names]
        if original:
            children = element.changes.get("leading_gap", "") + "".join(element_xml(element=child) + child.anchor.gap_after for child in element.children)
            replacements.append((original[0].start, root.close_start, children))

    return _edits(xml=xml, replacements=replacements)


def _hyperlink_xml(element: Element) -> str:
    """Serialize a drawing's click action with its slide relationship"""
    if element.hyperlink_r_id is None:
        return ""

    action = ""
    if element.changes.get("hyperlink") == "slide":
        action = ' action="ppaction://hlinksldjump"'

    return f'<a:hlinkClick xmlns:a="{A_NS}" xmlns:r="{R_NS}" r:id="{element.hyperlink_r_id}"{action}/>'


def element_xml(element: Element) -> str:
    """Serialize one editable or anchored passthrough element into slide XML"""

    if not element.is_dirty and element.anchor.original_xml:
        return element.anchor.original_xml

    if element.anchor.original_xml:
        return _patch_element(element=element)

    name = xml_escape_attr(value=element.name or element.type.title())
    descr = ""
    if element.descr:
        descr = f' descr="{xml_escape_attr(value=element.descr)}"'

    if not element.id.isdigit():
        raise PptxError(f"invalid drawing element id: {element.id}")
    numeric_id = int(element.id)
    hyperlink = _hyperlink_xml(element=element)
    nv_properties = f'<p:cNvPr id="{numeric_id}" name="{name}"{descr}>{hyperlink}</p:cNvPr>'
    if element.type in {"shape", "text"}:
        geometry = element.preset_geometry or "rect"
        adjustments = "".join(
            f'<a:gd name="{xml_escape_attr(value=key)}" fmla="val {value}"/>'
            for key, value in element.adjust.items()
        )
        geometry_xml = f'<a:prstGeom prst="{xml_escape_attr(value=geometry)}"><a:avLst>{adjustments}</a:avLst></a:prstGeom>'
        shape_properties = f"<p:spPr>{_xfrm_xml(transform=element.transform)}{geometry_xml}{_fill_xml(fill=element.fill)}{_stroke_xml(stroke=element.stroke)}</p:spPr>"
        placeholder = ""
        if element.placeholder:
            placeholder = f'<p:ph type="{xml_escape_attr(value=element.placeholder)}"/>'

        text_box = 0
        if element.type == "text":
            text_box = 1

        return _with_namespaces(xml=f'<p:sp><p:nvSpPr>{nv_properties}<p:cNvSpPr txBox="{text_box}"/><p:nvPr>{placeholder}</p:nvPr></p:nvSpPr>{shape_properties}{_text_xml(body=element.text)}</p:sp>')

    if element.type == "connector":
        bindings = "".join(
            f'<a:{tag} id="{xml_escape_attr(value=element.connections[endpoint]["element_id"])}" idx="{element.connections[endpoint]["site"]}"/>'
            for endpoint, tag in (("start", "stCxn"), ("end", "endCxn")) if endpoint in element.connections
        )
        return _with_namespaces(xml=f'<p:cxnSp><p:nvCxnSpPr>{nv_properties}<p:cNvCxnSpPr>{bindings}</p:cNvCxnSpPr><p:nvPr/></p:nvCxnSpPr><p:spPr>{_xfrm_xml(transform=element.transform)}<a:prstGeom prst="straightConnector1"><a:avLst/></a:prstGeom>{_stroke_xml(stroke=element.stroke)}</p:spPr></p:cxnSp>')

    if element.type == "picture":
        if not element.media_r_id:
            raise PptxError("picture relationship is missing")
        embed = f' r:embed="{xml_escape_attr(value=element.media_r_id)}"'

        source_rect = ""
        if element.src_rect:
            source_rect = (
                "<a:srcRect "
                + " ".join(
                    f'{key}="{round(float(value) * 100000)}"'
                    for key, value in element.src_rect.items()
                )
                + "/>"
            )

        alpha = ""
        if element.opacity is not None and element.opacity < 1:
            alpha = f'<a:alphaModFix amt="{round(max(0, min(1, element.opacity)) * 100000)}"/>'

        geometry = element.preset_geometry or "rect"
        return _with_namespaces(xml=f'<p:pic><p:nvPicPr>{nv_properties}<p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip{embed}>{alpha}</a:blip>{source_rect}<a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr>{_xfrm_xml(transform=element.transform)}<a:prstGeom prst="{xml_escape_attr(value=geometry)}"><a:avLst/></a:prstGeom>{_fill_xml(fill=element.fill)}{_stroke_xml(stroke=element.stroke)}</p:spPr></p:pic>')

    if element.type == "group":
        children = element.changes.get("leading_gap", "") + "".join(element_xml(element=child) + child.anchor.gap_after for child in element.children)
        return _with_namespaces(xml=f'<p:grpSp><p:nvGrpSpPr>{nv_properties}<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr>{_xfrm_xml(transform=element.transform, child_offset=element.child_offset)}</p:grpSpPr>{children}</p:grpSp>')

    if element.type == "chart":
        transform = _xfrm_xml(transform=element.transform).replace("a:xfrm", "p:xfrm")
        return _with_namespaces(xml=f'<p:graphicFrame><p:nvGraphicFramePr>{nv_properties}<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>{transform}<a:graphic><a:graphicData uri="{C_NS}"><c:chart xmlns:c="{C_NS}" r:id="{element.chart_r_id}"/></a:graphicData></a:graphic></p:graphicFrame>')

    if element.type == "table":
        return _with_namespaces(xml=_table_xml(
            element=element,
            nv_properties=nv_properties,
        ))

    if element.anchor.original_xml:
        return element.anchor.original_xml

    raise PptxError(f"element type {element.type} cannot be serialized")


def _slide_xml(slide: Slide) -> str:
    """Serialize one slide while preserving untouched anchored XML when possible"""

    parts = [slide.body_prefix]
    for element in slide.elements:
        parts.append(element_xml(element=element))
        parts.append(element.anchor.gap_after)

    parts.append(slide.body_suffix)
    return "".join(parts)


def _append_element(slide: Slide, element: Element) -> None:
    """Append a drawing before any trailing shape-tree extension list"""

    trailing = slide.elements[-1].anchor.gap_after if slide.elements else slide.body_prefix
    if "extLst" in trailing:
        xml = _slide_xml(slide=slide)
        spans = xml_spans(xml=xml)
        tree = next((span for span in spans if span.name == f"{P_NS}}}spTree"), None)
        if tree:
            extension = next((span for span in spans if span.depth == tree.depth + 1 and tree.open_end <= span.start < tree.close_start and span.name == f"{P_NS}}}extLst"), None)
            if extension and slide.elements:
                start = len(xml) - len(slide.body_suffix) - len(trailing)
                if start <= extension.start < start + len(trailing):
                    offset = extension.start - start
                    slide.elements[-1].anchor.gap_after = trailing[:offset]
                    element.anchor.gap_after = trailing[offset:] + element.anchor.gap_after
            elif extension and extension.start < len(slide.body_prefix):
                slide.body_suffix = slide.body_prefix[extension.start:] + slide.body_suffix
                slide.body_prefix = slide.body_prefix[:extension.start]
    slide.elements.append(element)


def _walk(elements: Iterable[Element]) -> Iterable[Element]:
    """Iterate elements recursively through nested groups"""

    for element in elements:
        yield element
        yield from _walk(elements=element.children)


def _new_element(
    slide: Slide,
    kind: ElementType,
    transform: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Element:
    """Create a dirty model element with normalized transform data and an available slide identifier"""

    number = (
        max(
            (
                int(element.id)
                for element in _walk(elements=slide.elements)
                if element.id.isdigit()
            ),
            default=1,
        )
        + 1
    )
    transform_data = transform or {}
    rect = EmuRect(
        x=transform_data.get("x", 0),
        y=transform_data.get("y", 0),
        cx=transform_data.get("cx", 0),
        cy=transform_data.get("cy", 0),
    )
    transform_model = Transform(
        offset=rect,
        rot=transform_data.get("rot", 0),
        flip_h=transform_data.get("flip_h", False),
        flip_v=transform_data.get("flip_v", False),
    )
    name = kwargs.pop("name", None)
    if name is None:
        name = f"{kind.title()} {number}"

    return Element(
        id=str(number),
        type=kind,
        anchor=ByteAnchor(
            original_xml="",
        ),
        transform=transform_model,
        name=name,
        dirty=True,
        **kwargs,
    )


def _remove(elements: list[Element], element_id: str) -> tuple[bool, str]:
    """Remove an element and return any gap preceding the remaining siblings"""

    for index, element in enumerate(elements):
        if element.id == element_id:
            gap = element.anchor.gap_after
            if index:
                elements[index - 1].anchor.gap_after += gap
                gap = ""
            del elements[index]
            return True, gap

        found, gap = _remove(elements=element.children, element_id=element_id)
        if found:
            if gap:
                element.changes["leading_gap"] = element.changes.get("leading_gap", "") + gap
            element.dirty = True
            element.changes["children"] = True
            return True, ""

    return False, ""


def _replace_text_body(
    body: TextBody,
    pattern: re.Pattern[str],
    replacement: str,
) -> int:
    """Replace matches across runs within each paragraph using the first run's formatting"""

    count = 0
    for paragraph in body.paragraphs:
        ends = [0]
        for run in paragraph.runs:
            ends.append(ends[-1] + len(run.text))

        text = "".join(run.text for run in paragraph.runs)
        for match in reversed(list(pattern.finditer(string=text))):
            start, end = match.span()
            first = bisect_right(ends, start) - 1
            last = bisect_left(ends, end) - 1
            left = start - ends[first]
            right = end - ends[last]
            runs = paragraph.runs
            if first == last:
                runs[first].text = runs[first].text[:left] + replacement + runs[first].text[right:]
            else:
                runs[first].text = runs[first].text[:left] + replacement
                for run in runs[first + 1:last]:
                    run.text = ""

                runs[last].text = runs[last].text[right:]

            count += 1

    return count


def _next_relationship_id(relationships: dict[str, Relationship]) -> str:
    """Find the next unused numeric OOXML relationship identifier"""

    used: list[int] = []
    for relation_id in relationships:
        if not relation_id.startswith("rId"):
            continue

        numeric_id = relation_id[3:]
        if numeric_id.isdigit():
            used.append(int(numeric_id))

    return f"rId{max(used, default=0) + 1}"


def _presentation_ids(xml: str, relationships: dict[str, Relationship]) -> tuple[Any, list[tuple[Any, str, int]]]:
    """Locate presentation slide identifiers independently of namespace prefixes"""

    spans = xml_spans(xml=xml)
    listing = next((span for span in spans if span.name == f"{P_NS}}}sldIdLst"), None)
    if listing is None:
        raise PptxError("presentation slide list is missing")

    result: list[tuple[Any, str, int]] = []
    for span in spans:
        if span.depth != listing.depth + 1 or span.name != f"{P_NS}}}sldId" or not listing.open_end <= span.start < listing.close_start:
            continue
        node = _fragment(xml=xml[span.start:span.end], namespaces=span.namespaces)[0]
        relation_id = node.get(f"{{{R_NS}}}id")
        if relation_id not in relationships:
            raise PptxError("slide relationship is missing")
        result.append((span, relation_id, int(node.get("id", "0"))))

    return listing, result


def _orphan_parts(archive: PackageArchive, removed: str) -> set[str]:
    """Collect slide-owned dependencies not reachable from any surviving package part"""

    links: dict[str, set[str]] = {}
    for path in archive.entries:
        if not path.endswith(".rels"):
            continue
        rel_path = PurePosixPath(path)
        if rel_path.parent.name != "_rels":
            continue
        owner = str(rel_path.parent.parent / rel_path.name.removesuffix(".rels"))
        if path == "_rels/.rels":
            owner = ""
        elif owner not in archive.entries:
            continue
        relationship_owner = owner if owner else "/"
        links[owner] = {
            resolve_target(base_part=owner, target=relation.target)
            for relation in archive.read_rels(part_path=relationship_owner).values()
            if relation.target_mode != "External"
        }

    # Layouts, masters, themes and other slides are shared presentation structure,
    # not slide-owned assets, even when no other part happens to reference them.
    protected = ("ppt/slides/", "ppt/slideLayouts/", "ppt/slideMasters/", "ppt/notesMasters/", "ppt/handoutMasters/", "ppt/theme/")
    candidates: set[str] = set()
    pending = list(links.get(removed, ()))
    while pending:
        path = pending.pop()
        if path == removed or path == "ppt/presentation.xml" or path.startswith(protected) or path in candidates:
            continue
        candidates.add(path)
        pending.extend(links.get(path, ()))

    retained: set[str] = set()
    pending = [target for owner, targets in links.items() if owner != removed and owner not in candidates for target in targets if target in candidates]
    while pending:
        path = pending.pop()
        if path in retained:
            continue
        retained.add(path)
        pending.extend(target for target in links.get(path, ()) if target in candidates)

    return candidates - retained


def _blank_slide_xml() -> str:
    """Build the minimal XML for a generated blank slide"""

    return (
        XML_DECL
        + f'<p:sld xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:cSld>{_BLANK_SP_TREE_XML}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
    )


def _blank_entries(width: int, height: int) -> dict[str, bytes]:
    """Build the minimal PPTX package entries for a one-slide blank presentation"""

    content = (
        XML_DECL
        + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
        + '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        + '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        + '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        + '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        + '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/></Types>'
    )
    root_rels = (
        XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/></Relationships>'
    )
    presentation = (
        XML_DECL
        + f'<p:presentation xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId2"/></p:sldIdLst><p:sldSz cx="{width}" cy="{height}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>'
    )
    presentation_rels = (
        XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/></Relationships>'
    )
    layout = (
        XML_DECL
        + f'<p:sldLayout xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}" type="blank"><p:cSld name="Blank">{_BLANK_SP_TREE_XML}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
    )
    master = (
        XML_DECL
        + f'<p:sldMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:cSld>{_BLANK_SP_TREE_XML}</p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst><p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles></p:sldMaster>'
    )
    fill_styles = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    line_styles = "".join(f'<a:ln w="{width}">{fill_styles}<a:prstDash val="solid"/></a:ln>' for width in (6350, 12700, 19050))
    theme = (
        XML_DECL
        + f'<a:theme xmlns:a="{A_NS}" name="Office"><a:themeElements><a:clrScheme name="Office"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1><a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="44546A"/></a:dk2><a:lt2><a:srgbClr val="E7E6E6"/></a:lt2><a:accent1><a:srgbClr val="4472C4"/></a:accent1><a:accent2><a:srgbClr val="ED7D31"/></a:accent2><a:accent3><a:srgbClr val="A5A5A5"/></a:accent3><a:accent4><a:srgbClr val="FFC000"/></a:accent4><a:accent5><a:srgbClr val="5B9BD5"/></a:accent5><a:accent6><a:srgbClr val="70AD47"/></a:accent6><a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme><a:fontScheme name="Office"><a:majorFont><a:latin typeface="Aptos Display"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Aptos"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont></a:fontScheme><a:fmtScheme name="Office"><a:fillStyleLst>{fill_styles * 3}</a:fillStyleLst><a:lnStyleLst>{line_styles}</a:lnStyleLst><a:effectStyleLst>{"<a:effectStyle><a:effectLst/></a:effectStyle>" * 3}</a:effectStyleLst><a:bgFillStyleLst>{fill_styles * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>'
    )
    return {
        "[Content_Types].xml": content.encode(),
        "_rels/.rels": root_rels.encode(),
        "ppt/presentation.xml": presentation.encode(),
        "ppt/_rels/presentation.xml.rels": presentation_rels.encode(),
        "ppt/slides/slide1.xml": _blank_slide_xml().encode(),
        "ppt/slides/_rels/slide1.xml.rels": (
            XML_DECL
            + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>'
        ).encode(),
        "ppt/slideLayouts/slideLayout1.xml": layout.encode(),
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": (
            XML_DECL
            + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/></Relationships>'
        ).encode(),
        "ppt/slideMasters/slideMaster1.xml": master.encode(),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": (
            XML_DECL
            + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/></Relationships>'
        ).encode(),
        "ppt/theme/theme1.xml": theme.encode(),
    }


class PptxDocument:
    """Own an editable presentation archive and its parsed object model"""

    def __init__(self, archive: PackageArchive, deck: Deck):
        """Initialize a document from an archive and its parsed deck model"""

        self.archive = archive
        self.deck = deck

    @classmethod
    def open_bytes(cls, data: bytes) -> PptxDocument:
        """Open PPTX bytes as an editable document"""

        archive = PackageArchive.open(data=data)
        return cls(
            archive=archive,
            deck=parse_deck(archive=archive),
        )

    @classmethod
    def create_blank(
        cls, width_emu: int = 12_192_000, height_emu: int = 6_858_000
    ) -> PptxDocument:
        """Create a one-slide blank presentation with the requested dimensions"""

        archive = PackageArchive(
            entries=_blank_entries(width=width_emu, height=height_emu),
        )
        return cls(
            archive=archive,
            deck=parse_deck(archive=archive),
        )

    def to_model(self) -> dict[str, Any]:
        """Return the current deck as JSON-compatible dataclass data"""

        return asdict(obj=self.deck)

    def slide(self, index: int) -> Slide:
        """Return one slide by index or raise for an invalid index"""

        if not self.deck.slides:
            raise PptxError("presentation has no slides")

        if not 0 <= index < len(self.deck.slides):
            raise PptxError(
                f"slide_index {index} is outside [0, {len(self.deck.slides) - 1}]"
            )

        return self.deck.slides[index]

    def require_element(self, slide_index: int, element_id: str) -> Element:
        """Return one element by identifier from a slide or raise when absent"""

        slide = self.slide(index=slide_index)
        for element in _walk(elements=slide.elements):
            if element.id == element_id:
                return element

        raise PptxError(f"element {element_id} was not found on slide {slide_index}")

    def _add_media(self, slide: Slide, data: bytes, ext: str) -> tuple[str, str]:
        """Add image bytes and a slide relationship and return their package identifiers"""

        ext = ext.lower().removeprefix(".") or "png"
        if not ext.isascii() or not ext.isalnum():
            raise PptxError("invalid image extension")

        path = ""
        for existing_path, existing_data in self.archive.entries.items():
            if existing_path.startswith("ppt/media/") and existing_path.lower().endswith(f".{ext}") and existing_data == data:
                path = existing_path
                break

        if not path:
            number = 1
            while f"ppt/media/image{number}.{ext}" in self.archive.entries:
                number += 1

            path = f"ppt/media/image{number}.{ext}"
        content_type = mimetypes.types_map.get(f".{ext}", f"image/{ext}")
        types = self.archive.read_text(path="[Content_Types].xml")
        if types is None:
            raise PptxError("[Content_Types].xml is missing")

        type_root = parse_xml(xml=types)
        defaults = [child.get("Extension", "").lower() for child in type_root if child.tag.endswith("}Default")]
        if ext.lower() not in defaults:
            types, replacements = re.subn(
                pattern=r"</(?P<prefix>[\w.-]+:)?Types\s*>",
                repl=lambda match: f'<{match.group("prefix") or ""}Default Extension="{ext}" ContentType="{content_type}"/>' + match.group(),
                string=types,
                count=1,
            )
            if replacements != 1:
                raise PptxError("content types root is missing")

            self.archive.write_text(path="[Content_Types].xml", content=types)

        self.archive.entries[path] = data
        relations = self.archive.read_rels(part_path=slide.path)
        r_id = _next_relationship_id(relationships=relations)
        relations[r_id] = Relationship(
            id=r_id,
            type=R_NS + "/image",
            target=relative_target(base_part=slide.path, target_part=path),
        )
        self.archive.write_rels(part_path=slide.path, relationships=relations)
        return path, r_id

    def _next_slide_path(self) -> str:
        """Find the next unused numbered slide part path in the package"""

        existing = []
        for path in self.archive.entries:
            # Matches a complete numbered PPT slide part path such as ppt/slides/slide12.xml
            match = re.match(
                pattern=r"ppt/slides/slide(\d+)\.xml$",
                string=path,
            )
            if match:
                existing.append(int(match.group(1)))

        return f"ppt/slides/slide{max(existing, default=0) + 1}.xml"

    def _register_slide(self, after_index: int, new_path: str) -> Slide:
        """Add a new slide part to presentation metadata and parse it into the deck"""

        pres_path = "ppt/presentation.xml"
        pres = self.archive.read_text(path=pres_path)
        if pres is None:
            raise PptxError("presentation.xml is missing")

        rels = self.archive.read_rels(part_path=pres_path)
        anchor_slide = self.slide(index=after_index)
        anchor_rel = next(
            (
                relation
                for relation in rels.values()
                if resolve_target(base_part=pres_path, target=relation.target)
                == anchor_slide.path
            ),
            None,
        )
        if anchor_rel is None:
            raise PptxError("anchor slide relationship is missing")

        _, entries = _presentation_ids(xml=pres, relationships=rels)
        anchor_entry = next((span for span, relation_id, number in entries if relation_id == anchor_rel.id), None)
        if anchor_entry is None:
            raise PptxError("anchor slide id entry is missing")

        r_id = _next_relationship_id(relationships=rels)
        rels[r_id] = Relationship(
            id=r_id,
            type=R_NS + "/slide",
            target=relative_target(base_part=pres_path, target_part=new_path),
        )
        number = max((number for span, relation_id, number in entries), default=255) + 1
        tag = f'<p:sldId xmlns:p="{P_NS}" xmlns:r="{R_NS}" id="{number}" r:id="{r_id}"/>'
        pres = pres[:anchor_entry.end] + tag + pres[anchor_entry.end:]
        content = self.archive.read_text(path="[Content_Types].xml")
        if content is None:
            raise PptxError("[Content_Types].xml is missing")

        type_root = parse_xml(xml=content)
        parts = {child.get("PartName") for child in type_root if child.tag.endswith("}Override")}
        if f"/{new_path}" not in parts:
            content, replacements = re.subn(
                pattern=r"</(?P<prefix>[\w.-]+:)?Types\s*>",
                repl=lambda match: f'<{match.group("prefix") or ""}Override PartName="/{new_path}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>' + match.group(),
                string=content,
                count=1,
            )
            if replacements != 1:
                raise PptxError("content types root is missing")

        new_slide, _ = parse_slide_part(archive=self.archive, path=new_path)
        self.archive.write_text(path="[Content_Types].xml", content=content)
        self.archive.write_text(path=pres_path, content=pres)
        self.archive.write_rels(part_path=pres_path, relationships=rels)
        self.deck.slides.insert(after_index + 1, new_slide)
        return new_slide

    def add_shape(
        self,
        slide_index: int,
        *,
        shape: str = "rect",
        transform: dict[str, Any] | None = None,
        fill: dict[str, Any] | None = None,
        stroke: dict[str, Any] | None = None,
        text: str | None = None,
        name: str | None = None,
    ) -> Element:
        """Add an editable shape element to a slide"""

        slide = self.slide(index=slide_index)
        body = None
        if text is not None:
            body = TextBody(paragraphs=[Paragraph(runs=[TextRun(text=text)])])

        if fill is None:
            fill = {"type": "solid", "color": "#FFFFFF"}

        element = _new_element(
            slide=slide,
            kind="shape",
            transform={"cx": self.deck.size.cx // 4, "cy": self.deck.size.cy // 4, **(transform or {})},
            preset_geometry=shape,
            fill=fill,
            stroke=stroke,
            text=body,
            name=name,
        )
        _append_element(slide=slide, element=element)
        slide.structure_dirty = True
        return element

    def add_connector(
        self, *, slide_index: int, transform: dict[str, Any], connections: dict[str, dict[str, Any]],
        stroke: dict[str, Any] | None = None, name: str | None = None,
    ) -> Element:
        """Append a native straight connector with optional shape-site bindings"""
        slide = self.slide(index=slide_index)
        targets = {element.id for element in slide.elements if element.type in {"shape", "text", "picture"}}
        for binding in connections.values():
            if binding["element_id"] not in targets:
                raise PptxError(f"connector binding requires a top-level shape or picture: {binding['element_id']}")

        if stroke is None:
            stroke = {"width": 25400, "fill": {"type": "solid", "color": "#333333"}}

        element = _new_element(slide=slide, kind="connector", name=name, transform=transform,
                               preset_geometry="straightConnector1", connections=connections, stroke=stroke)
        _append_element(slide=slide, element=element)
        slide.structure_dirty = True
        return element

    def add_text(
        self,
        slide_index: int,
        *,
        text: str = "",
        transform: dict[str, Any] | None = None,
        style: dict[str, Any] | None = None,
        name: str | None = None,
        paragraphs: list[dict[str, Any]] | None = None,
    ) -> Element:
        """Add an editable text-box element to a slide"""

        slide = self.slide(index=slide_index)
        if paragraphs is None:
            text_style = dict(style or {})
            align = text_style.pop("align", None)
            body = TextBody(paragraphs=[Paragraph(runs=[TextRun(text=text, **text_style)], align=align)])
        else:
            body = TextBody(paragraphs=[
                Paragraph(**{**paragraph, "runs": [TextRun(**run) for run in paragraph["runs"]]})
                for paragraph in paragraphs
            ])
        element = _new_element(
            slide=slide,
            kind="text",
            transform={"cx": self.deck.size.cx // 2, "cy": self.deck.size.cy // 4, **(transform or {})},
            fill={"type": "none"},
            stroke=None,
            text=body,
            name=name,
        )
        _append_element(slide=slide, element=element)
        slide.structure_dirty = True
        return element

    def add_picture(
        self,
        slide_index: int,
        image: bytes,
        extension: str,
        transform: dict[str, Any] | None = None,
        name: str | None = None,
    ) -> Element:
        """Add image media and an editable picture element to a slide"""

        slide = self.slide(index=slide_index)
        media_path, media_r_id = self._add_media(
            slide=slide,
            data=image,
            ext=extension,
        )
        element = _new_element(
            slide=slide,
            kind="picture",
            transform={"cx": self.deck.size.cx // 4, "cy": self.deck.size.cy // 4, **(transform or {})},
            media_ref=media_path,
            media_r_id=media_r_id,
            fill={"type": "none"},
            name=name,
        )
        _append_element(slide=slide, element=element)
        slide.structure_dirty = True
        return element

    def replace_picture(self, slide_index: int, element_id: str, image: bytes, extension: str) -> Element:
        """Change a picture's media without replacing the drawing or its formatting"""
        element = self.require_element(slide_index=slide_index, element_id=element_id)
        if element.type != "picture":
            raise PptxError(f"element {element_id} is not a picture")

        element.media_ref, element.media_r_id = self._add_media(slide=self.slide(index=slide_index), data=image, ext=extension)
        element.changes["picture_relationship"] = True
        element.dirty = True
        return element

    def add_table(
        self,
        slide_index: int,
        rows: list[list[Any]],
        transform: dict[str, Any] | None = None,
        col_widths: list[int] | None = None,
        row_heights: list[int] | None = None,
        name: str | None = None,
    ) -> Element:
        """Add an editable table element to a slide"""

        slide = self.slide(index=slide_index)
        column_count = max(1, max((len(row) for row in rows), default=0))
        if any(len(row) != column_count for row in rows):
            raise PptxError("table rows must all contain the same number of columns")

        if col_widths is not None and len(col_widths) != column_count:
            raise PptxError("table column widths must match the number of columns")
        if row_heights is not None and len(row_heights) != len(rows):
            raise PptxError("table row heights must match the number of rows")

        transform_data = transform or {}
        total_width = transform_data.get("cx", self.deck.size.cx // 2)
        total_height = transform_data.get("cy", self.deck.size.cy // 4)
        column_widths = col_widths or [total_width // column_count] * column_count
        heights = row_heights or [total_height // max(1, len(rows))] * max(1, len(rows))
        parsed_rows: list[list[dict[str, Any]]] = []
        for row in rows:
            parsed_rows.append(
                [
                    {
                        "text": TextBody(
                            paragraphs=[
                                Paragraph(runs=[TextRun(text=str(value))])
                            ]
                        )
                    }
                    for value in row
                ]
            )

        element = _new_element(
            slide=slide,
            kind="table",
            transform={"cx": sum(column_widths), "cy": sum(heights), **transform_data},
            col_widths=column_widths,
            row_heights=heights,
            rows=parsed_rows,
            name=name,
        )
        _append_element(slide=slide, element=element)
        slide.structure_dirty = True
        return element

    def add_chart(
        self, slide_index: int, kind: str, categories: list[str], series: list[dict], title: str | None = None,
        transform: dict | None = None, name: str | None = None, point_colors: list[str] | None = None,
        legend: bool = True, data_labels: bool = False,
    ) -> Element:
        """Add an editable chart drawing with its embedded workbook"""
        slide = self.slide(index=slide_index)
        path = create_chart(
            archive=self.archive, kind=kind, categories=categories, series=series, title=title,
            point_colors=point_colors, legend=legend, data_labels=data_labels,
        )
        relation = self.archive.relate(part_path=slide.path, kind="chart", target=path)
        element = _new_element(slide=slide, kind="chart", transform={"cx": self.deck.size.cx // 2, "cy": self.deck.size.cy // 2, **(transform or {})}, name=name)
        element.chart_r_id = relation.id
        element.chart = parse_chart(chart_xml=self.archive.read_text(path=path))
        _append_element(slide=slide, element=element)
        slide.structure_dirty = True
        return element

    def set_chart_data(self, slide_index: int, element_id: str, categories: list[str], series: list[dict]) -> Element:
        """Change the chart's worksheet and caches without replacing the drawing"""
        slide = self.slide(index=slide_index)
        element = self.require_element(slide_index=slide_index, element_id=element_id)
        if element.type != "chart" or element.chart_r_id is None:
            raise PptxError(f"element {element_id} is not an editable chart")

        r_id = update_chart(archive=self.archive, slide_path=slide.path, rel_id=element.chart_r_id, categories=categories, series=series)
        if r_id != element.chart_r_id:
            element.chart_r_id = r_id
            element.changes["chart_relationship"] = True
            element.dirty = True

        relation = self.archive.read_rels(part_path=slide.path)[r_id]
        path = resolve_target(base_part=slide.path, target=relation.target)
        element.chart = parse_chart(chart_xml=self.archive.read_text(path=path))
        return element

    def set_speaker_notes(self, slide_index: int, text: str) -> None:
        """Write actual presenter notes without adding slide drawings"""
        write_notes(archive=self.archive, slide_path=self.slide(index=slide_index).path, text=text)

    def set_alt_text(self, slide_index: int, element_id: str, text: str) -> Element:
        """Set or clear the accessibility description of an editable drawing"""
        element = self.require_element(slide_index=slide_index, element_id=element_id)
        if element.type not in {"text", "shape", "picture", "table", "chart", "group"}:
            raise PptxError(f"element {element_id} cannot carry alternative text")

        element.descr = text or None
        element.dirty = True
        element.changes["alt_text"] = True
        return element

    def set_hyperlink(self, slide_index: int, element_id: str, url: str | None = None, target_slide: int | None = None) -> Element:
        """Assign or clear a drawing click target using a web URL or a stable slide part"""
        slide = self.slide(index=slide_index)
        element = self.require_element(slide_index=slide_index, element_id=element_id)
        if element.type not in {"shape", "text", "picture", "group", "chart", "table"}:
            raise PptxError(f"element {element_id} cannot carry a hyperlink")

        kind = "clear"
        relation = None
        if url is not None:
            parsed = urlsplit(url=url)
            if parsed.scheme not in {"http", "https", "mailto"} or not (parsed.netloc or (parsed.scheme == "mailto" and parsed.path)):
                raise PptxError("hyperlink must be a valid http, https or mailto URL")

            kind = "external"
            relation = self.archive.relate(part_path=slide.path, kind="hyperlink", target=url, external=True)
        elif target_slide is not None:
            kind = "slide"
            relation = self.archive.relate(part_path=slide.path, kind="slide", target=self.slide(index=target_slide).path)

        element.hyperlink_r_id = None
        if relation is not None:
            element.hyperlink_r_id = relation.id

        element.changes["hyperlink"] = kind
        element.dirty = True
        return element

    def set_text(
        self, slide_index: int, element_id: str, text: str, replace_all: bool = True
    ) -> Element:
        """Replace text content in one editable element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if not element.text:
            if element.type not in {"shape", "text"}:
                raise PptxError(f"element {element_id} does not carry editable text")

            element.text = TextBody(
                paragraphs=[Paragraph(runs=[TextRun(text="")])]
            )

        if not element.text.paragraphs:
            element.text.paragraphs.append(Paragraph())

        first_paragraph = element.text.paragraphs[0]
        if not first_paragraph.runs:
            first_paragraph.runs.append(TextRun(text=""))

        first_run = first_paragraph.runs[0]
        first_run.text = text
        if replace_all:
            for paragraph in element.text.paragraphs:
                for run in paragraph.runs:
                    if run is not first_run:
                        run.text = ""

        element.dirty = True
        element.changes["text"] = True
        return element

    def replace_all(
        self, search: str, replacement: str, *, case_sensitive: bool = True
    ) -> int:
        """Replace matching text across editable text bodies in the presentation"""

        if not search:
            raise PptxError("search must not be empty")

        flags = 0
        if not case_sensitive:
            flags = re.IGNORECASE

        # Matches the literal search text with optional case-insensitive matching
        pattern = re.compile(pattern=re.escape(search), flags=flags)
        count = 0
        for slide in self.deck.slides:
            for element in _walk(elements=slide.elements):
                if element.text:
                    changed = _replace_text_body(
                        body=element.text,
                        pattern=pattern,
                        replacement=replacement,
                    )
                    count += changed
                    if changed:
                        element.dirty = True
                        element.changes["text"] = True

                for row in element.rows:
                    for cell in row:
                        body = cell.get("text")
                        if isinstance(body, TextBody):
                            changed = _replace_text_body(
                                body=body,
                                pattern=pattern,
                                replacement=replacement,
                            )
                            count += changed
                            if changed:
                                element.dirty = True
                                element.changes["table_text"] = True

        return count

    def transform(
        self, slide_index: int, element_id: str, patch: dict[str, Any]
    ) -> Element:
        """Apply position, size, rotation, or flip changes to one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type not in {"shape", "text", "picture", "group", "table", "chart", "connector"}:
            raise PptxError(f"element {element_id} does not support transforms")

        unknown = set(patch) - {"x", "y", "cx", "cy", "rot", "flip_h", "flip_v"}
        if unknown:
            raise PptxError(f"unknown transform properties: {', '.join(sorted(unknown))}")

        for key in ("x", "y", "cx", "cy"):
            if key in patch:
                setattr(
                    element.transform.offset,
                    key,
                    patch[key],
                )

        if "rot" in patch:
            element.transform.rot = patch["rot"]

        if "flip_h" in patch:
            element.transform.flip_h = patch["flip_h"]

        if "flip_v" in patch:
            element.transform.flip_v = patch["flip_v"]

        element.dirty = True
        element.changes["transform"] = True
        return element

    def set_fill(
        self, slide_index: int, element_id: str, fill: dict[str, Any]
    ) -> Element:
        """Replace the fill properties of one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type == "table":
            for row in element.rows:
                for cell in row:
                    cell["fill"] = fill
        elif element.type in {"shape", "text", "picture"}:
            element.fill = fill
        else:
            raise PptxError(f"element {element_id} does not support fill edits")

        element.changes["fill"] = True
        element.dirty = True
        return element

    def set_stroke(
        self, slide_index: int, element_id: str, stroke: dict[str, Any] | None
    ) -> Element:
        """Replace or clear the stroke properties of one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type not in {"shape", "text", "picture", "connector"}:
            raise PptxError(f"element {element_id} does not support stroke edits")

        element.stroke = stroke
        element.changes["stroke"] = True
        element.dirty = True
        return element

    def set_font(
        self, slide_index: int, element_id: str, patch: dict[str, Any]
    ) -> Element:
        """Apply character formatting changes across runs in one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type == "table":
            bodies = [cell["text"] for row in element.rows for cell in row]
        elif element.text is not None:
            bodies = [element.text]
        else:
            raise PptxError(f"element {element_id} does not carry editable text")

        runs = [run for body in bodies if body is not None for paragraph in body.paragraphs for run in paragraph.runs]
        if not runs:
            raise PptxError(f"element {element_id} has no text runs")

        unknown = set(patch) - {"font_size", "font_family", "color", "bold", "italic", "underline", "strike"}
        if unknown:
            raise PptxError(f"unknown font properties: {', '.join(sorted(unknown))}")

        for run in runs:
            for key, value in patch.items():
                setattr(run, key, value)

        if element.type == "table":
            for cell_change in element.changes.get("cells", {}).values():
                for key in patch:
                    cell_change.get("font", {}).pop(key, None)

        element.dirty = True
        element.changes.setdefault("font", {}).update(patch)
        return element

    def set_text_frame(self, slide_index: int, element_id: str, patch: dict[str, Any]) -> Element:
        """Change text-frame layout without changing the text or its run properties"""
        element = self.require_element(slide_index=slide_index, element_id=element_id)
        body = element.text
        if body is None:
            raise PptxError(f"element {element_id} has no text frame")

        changes = element.changes.setdefault("text_frame", {})
        for key in ("anchor", "wrap", "autofit"):
            if key in patch:
                setattr(body, key, patch[key])
                changes[key] = patch[key]

        if "autofit" in patch:
            body.font_scale = None

        if "insets" in patch:
            body.insets = {**(body.insets or {}), **patch["insets"]}
            changes.setdefault("insets", {}).update(patch["insets"])

        element.dirty = True
        return element

    def set_paragraph_format(
        self,
        slide_index: int,
        element_id: str,
        patch: dict[str, Any],
        paragraph_indices: list[int] | None = None,
    ) -> Element:
        """Apply paragraph formatting changes to selected paragraphs in one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if not element.text:
            raise PptxError(f"element {element_id} does not carry editable text")

        if paragraph_indices is None:
            indexes = list(range(len(element.text.paragraphs)))
        else:
            indexes = paragraph_indices

        attributes = {
            "align",
            "level",
            "line_height",
            "line_exact",
            "space_before",
            "space_after",
            "mar_l",
            "indent",
            "bullet",
        }
        for index in indexes:
            if not 0 <= index < len(element.text.paragraphs):
                raise PptxError(f"paragraph index {index} is out of range")

        unknown = set(patch) - attributes
        if unknown:
            raise PptxError(f"unknown paragraph properties: {', '.join(sorted(unknown))}")
        if patch.get("line_height") is not None and patch.get("line_exact") is not None:
            raise PptxError("line height and exact line spacing are mutually exclusive")

        for index in indexes:
            paragraph = element.text.paragraphs[index]
            for key, value in patch.items():
                setattr(paragraph, key, value)
            if patch.get("line_height") is not None:
                paragraph.line_exact = None
            if patch.get("line_exact") is not None:
                paragraph.line_height = None

        element.dirty = True
        for index in indexes:
            recorded = element.changes.setdefault("paragraphs", {}).setdefault(index, {})
            if patch.get("line_height") is not None:
                recorded.pop("line_exact", None)
            if patch.get("line_exact") is not None:
                recorded.pop("line_height", None)
            recorded.update(patch)
        return element

    def edit_table_cell(
        self, slide_index: int, element_id: str, row: int, column: int, text: str | None = None,
        font: dict[str, Any] | None = None, fill: dict[str, Any] | None = None,
    ) -> Element:
        """Edit one table cell without rewriting neighboring cells"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type != "table":
            raise PptxError(f"element {element_id} is not a table")

        if not 0 <= row < len(element.row_heights):
            raise PptxError(f"table row {row} is out of range")

        if not 0 <= column < len(element.col_widths):
            raise PptxError(f"table column {column} is out of range")

        if row >= len(element.rows) or column >= len(element.rows[row]):
            raise PptxError("table cell is missing")

        cell = element.rows[row][column]
        if cell.get("merged"):
            raise PptxError("target the top-left cell of the merged range")

        patch = element.changes.setdefault("cells", {}).setdefault((row, column), {})
        body = cell.get("text")
        if text is not None:
            if isinstance(body, TextBody) and body.paragraphs and body.paragraphs[0].runs:
                first = body.paragraphs[0].runs[0]
                for paragraph in body.paragraphs:
                    for run in paragraph.runs:
                        run.text = ""

                first.text = text
            else:
                body = TextBody(paragraphs=[Paragraph(runs=[TextRun(text=text)])])
                cell["text"] = body

            patch["text"] = True

        if font:
            if body is None:
                body = TextBody(paragraphs=[Paragraph(runs=[TextRun(text="")])])
                cell["text"] = body

            for paragraph in body.paragraphs:
                for run in paragraph.runs:
                    for key, value in font.items():
                        setattr(run, key, value)

            patch.setdefault("font", {}).update(font)

        if fill is not None:
            cell["fill"] = fill
            patch["fill"] = True

        element.dirty = True
        return element

    def change_table_grid(
        self, *, slide_index: int, element_id: str, axis: str, index: int, size: int | None,
    ) -> Element:
        """Insert a blank grid band or delete a band without rebuilding retained cells"""
        element = self.require_element(slide_index=slide_index, element_id=element_id)
        if element.type != "table":
            raise PptxError(f"element {element_id} is not a table")

        dimensions = element.col_widths
        if axis == "row":
            dimensions = element.row_heights

        limit = len(dimensions)
        if size is None:
            if limit <= 1:
                raise PptxError(f"cannot delete the last table {axis}")

            limit -= 1

        if index > limit:
            raise PptxError(f"table {axis} {index} is out of range")

        for row_index, row in enumerate(element.rows):
            for column_index, cell in enumerate(row):
                start, span = column_index, cell.get("grid_span", 1)
                if axis == "row":
                    start, span = row_index, cell.get("row_span", 1)

                if span > 1 and start <= index < start + span and (size is None or index > start):
                    raise PptxError(f"table {axis} edit intersects a merged range")

        if any(len(row) != len(element.col_widths) for row in element.rows):
            raise PptxError("table grid is not rectangular")

        if element.anchor.original_xml:
            xml = element_xml(element=element)
            spans = xml_spans(xml=xml, namespaces=element.anchor.namespaces)
            table = next(span for span in spans if span.name == f"{A_NS}}}tbl")
            children = [span for span in spans if span.depth == table.depth + 1 and table.open_end <= span.start < table.close_start]
            rows = [span for span in children if span.name == f"{A_NS}}}tr"]
            replacements = []
            blank_cell = f'<a:tc xmlns:a="{A_NS}"><a:txBody><a:bodyPr/><a:lstStyle/><a:p/></a:txBody><a:tcPr/></a:tc>'
            if axis == "row":
                if size is None:
                    replacements.append((rows[index].start, rows[index].end, ""))
                else:
                    position = rows[-1].end
                    if index < len(rows):
                        position = rows[index].start

                    replacements.append((position, position, f'<a:tr xmlns:a="{A_NS}" h="{size}">{blank_cell * len(element.col_widths)}</a:tr>'))
            else:
                grid = next(span for span in children if span.name == f"{A_NS}}}tblGrid")
                parents = [(grid, "gridCol", f'<a:gridCol xmlns:a="{A_NS}" w="{size}"/>')]
                parents.extend((row, "tc", blank_cell) for row in rows)
                for parent, tag, insertion in parents:
                    entries = [span for span in spans if span.depth == parent.depth + 1 and span.name == f"{A_NS}}}{tag}" and parent.open_end <= span.start < parent.close_start]
                    if size is None:
                        replacements.append((entries[index].start, entries[index].end, ""))
                    else:
                        position = entries[-1].end
                        if index < len(entries):
                            position = entries[index].start

                        replacements.append((position, position, insertion))

            element.anchor.original_xml = _edits(xml=xml, replacements=replacements)
            element.changes.clear()

        if size is None:
            dimensions.pop(index)
            if axis == "row":
                element.rows.pop(index)
            else:
                for row in element.rows:
                    row.pop(index)
        else:
            dimensions.insert(index, size)
            if axis == "row":
                element.rows.insert(index, [{"text": None, "fill": None} for _ in element.col_widths])
            else:
                for row in element.rows:
                    row.insert(index, {"text": None, "fill": None})

        element.transform.offset.cx = sum(element.col_widths)
        element.transform.offset.cy = sum(element.row_heights)
        element.changes["transform"] = True
        element.dirty = True
        return element

    def set_table_dimensions(self, slide_index: int, element_id: str, *, col_widths: list[int] | None = None, row_heights: list[int] | None = None) -> Element:
        """Resize the table grid and drawing frame without rewriting cells"""
        element = self.require_element(slide_index=slide_index, element_id=element_id)
        if element.type != "table":
            raise PptxError(f"element {element_id} is not a table")

        if col_widths is not None and len(col_widths) != len(element.col_widths):
            raise PptxError("table column widths must match the number of columns")

        if row_heights is not None and len(row_heights) != len(element.row_heights):
            raise PptxError("table row heights must match the number of rows")

        if col_widths is not None:
            element.col_widths = list(col_widths)
            element.transform.offset.cx = sum(col_widths)

        if row_heights is not None:
            element.row_heights = list(row_heights)
            element.transform.offset.cy = sum(row_heights)

        element.changes.update(table_dimensions=True, transform=True)
        element.dirty = True
        return element

    def merge_table_cells(self, slide_index: int, element_id: str, row: int, column: int, row_span: int, col_span: int, *, unmerge: bool = False) -> Element:
        """Merge a rectangular grid region or split one merged region back into cells"""
        element = self.require_element(slide_index=slide_index, element_id=element_id)
        if element.type != "table" or row >= len(element.rows) or column >= len(element.rows[row]):
            raise PptxError("table cell is missing")

        anchor = element.rows[row][column]
        if anchor.get("merged"):
            raise PptxError("target the top-left cell of the merged range")

        if unmerge:
            row_span = anchor.get("row_span", 1)
            col_span = anchor.get("grid_span", 1)

        if row_span * col_span < 2:
            raise PptxError("merged range must cover at least two cells")

        area = element.rows[row:row + row_span]
        if len(area) != row_span or any(column + col_span > len(cells) for cells in area):
            raise PptxError("merged range exceeds the table grid")

        region = [cells[column:column + col_span] for cells in area]
        if not unmerge and any(cell.get("merged") or cell.get("row_span", 1) > 1 or cell.get("grid_span", 1) > 1 for cells in region for cell in cells):
            raise PptxError("merged range overlaps an existing merge")

        for dy, cells in enumerate(region):
            for dx, cell in enumerate(cells):
                if unmerge:
                    cell.update(grid_span=1, row_span=1, h_merge=False, v_merge=False, merged=False)
                else:
                    grid_span, height_span = 1, 1
                    if dx == 0:
                        grid_span = col_span

                    if dy == 0:
                        height_span = row_span

                    cell.update(grid_span=grid_span, row_span=height_span, h_merge=dx > 0, v_merge=dy > 0, merged=bool(dx or dy))

        element.changes["table_merges"] = True
        element.dirty = True
        return element

    def delete_element(self, slide_index: int, element_id: str) -> bool:
        """Remove one element or nested group child from a slide"""

        slide = self.slide(index=slide_index)
        found, gap = _remove(
            elements=slide.elements,
            element_id=element_id,
        )
        if found:
            if slide.elements:
                slide.body_prefix += gap
            else:
                slide.body_suffix = gap + slide.body_suffix
            slide.structure_dirty = True

        return found

    def reorder_element(self, slide_index: int, element_id: str, to_index: int) -> Element:
        """Move a drawing to a new stacking index among its siblings"""
        slide = self.slide(index=slide_index)
        candidates: list[tuple[list[Element], Element | None]] = [(slide.elements, None)]
        while candidates:
            siblings, parent = candidates.pop()
            for index, element in enumerate(siblings):
                if element.id != element_id:
                    if element.children:
                        candidates.append((element.children, element))

                    continue

                if not 0 <= to_index < len(siblings):
                    raise PptxError(f"stacking index out of range: {to_index}")

                if index != to_index:
                    gaps = [item.anchor.gap_after for item in siblings]
                    siblings.insert(to_index, siblings.pop(index))
                    for sibling, gap in zip(siblings, gaps, strict=True):
                        sibling.anchor.gap_after = gap

                    if parent is not None:
                        parent.dirty = True

                    slide.structure_dirty = True

                return element

        raise PptxError(f"element not found: {element_id}")

    def arrange_elements(
        self, *, slide_index: int, element_ids: list[str], mode: str, reference: str,
    ) -> list[Element]:
        """Align frame edges or distribute frame gaps in slide coordinates"""
        slide = self.slide(index=slide_index)
        top_level = {element.id: element for element in slide.elements}
        elements = []
        for element_id in element_ids:
            element = top_level.get(element_id)
            if element is None or element.type not in {"shape", "text", "picture", "group", "table", "chart", "connector"}:
                raise PptxError(f"arrangement requires an editable top-level element: {element_id}")

            elements.append(element)

        axis, extent = "x", "cx"
        if mode in {"top", "middle", "bottom", "vertical"}:
            axis, extent = "y", "cy"

        boxes = [(getattr(element.transform.offset, axis), getattr(element.transform.offset, extent), element) for element in elements]
        if reference == "slide":
            start, end = 0, getattr(self.deck.size, extent)
        else:
            start = min(position for position, _, _ in boxes)
            end = max(position + length for position, length, _ in boxes)

        if mode in {"horizontal", "vertical"}:
            boxes.sort(key=lambda box: box[:2])
            gap = (end - start - sum(length for _, length, _ in boxes)) / (len(boxes) - 1)
            position = start
            for _, length, element in boxes:
                self.transform(slide_index=slide_index, element_id=element.id, patch={axis: round(position)})
                position += length + gap
        else:
            for _, length, element in boxes:
                position = start
                if mode in {"right", "bottom"}:
                    position = end - length
                elif mode in {"center", "middle"}:
                    position = (start + end - length) // 2

                self.transform(slide_index=slide_index, element_id=element.id, patch={axis: position})

        return elements

    def group(
        self, slide_index: int, element_ids: list[str], name: str | None = None
    ) -> Element:
        """Replace selected sibling elements with a new group while preserving z-order"""

        slide = self.slide(index=slide_index)
        member_ids = set(element_ids)
        if len(member_ids) != len(element_ids):
            raise PptxError("group element ids must be unique")

        members = [element for element in slide.elements if element.id in member_ids]
        if len(members) != len(member_ids):
            raise PptxError("group element was not found or is not top-level")

        if len(members) < 2:
            raise PptxError("group requires at least two top-level elements")

        positions = [index for index, element in enumerate(slide.elements) if element.id in member_ids]
        if positions[-1] - positions[0] + 1 != len(positions):
            raise PptxError("group elements must be contiguous to preserve z-order")
        xml = _slide_xml(slide=slide)
        tree = next(span for span in xml_spans(xml=xml) if span.name == f"{P_NS}}}spTree")
        for member in members[:-1]:
            gap = member.anchor.gap_after
            if gap and any(span.depth == 1 for span in xml_spans(xml=f"<root>{gap}</root>", namespaces=tree.namespaces)):
                raise PptxError("cannot group across opaque container elements")

        x0 = min(element.transform.offset.x for element in members)
        y0 = min(element.transform.offset.y for element in members)
        x1 = max(
            element.transform.offset.x + element.transform.offset.cx
            for element in members
        )
        y1 = max(
            element.transform.offset.y + element.transform.offset.cy
            for element in members
        )
        group = _new_element(
            slide=slide,
            kind="group",
            transform={"x": x0, "y": y0, "cx": x1 - x0, "cy": y1 - y0},
            children=members,
            child_offset=EmuRect(x=x0, y=y0, cx=x1 - x0, cy=y1 - y0),
            name=name,
        )
        for member in members:
            if member.anchor.original_xml:
                member.anchor.original_xml = _anchor_namespaces(element=member)
        group.anchor.gap_after = "".join(member.anchor.gap_after for member in members)
        for member in members:
            member.anchor.gap_after = ""
        grouped_elements: list[Element] = []
        group_inserted = False
        for element in slide.elements:
            if element.id in member_ids:
                if not group_inserted:
                    grouped_elements.append(group)
                    group_inserted = True

                continue

            grouped_elements.append(element)

        slide.elements = grouped_elements
        slide.structure_dirty = True
        return group

    def ungroup(self, slide_index: int, group_id: str) -> list[Element]:
        """Replace one group with its child elements at the same z-order position"""

        slide = self.slide(index=slide_index)
        for index, element in enumerate(slide.elements):
            if element.id == group_id and element.type == "group":
                transform = element.transform
                child_space = element.child_offset
                if child_space and child_space.cx and child_space.cy:
                    scale_x = transform.offset.cx / child_space.cx
                    scale_y = transform.offset.cy / child_space.cy
                    if not math.isclose(scale_x, scale_y):
                        for child in element.children:
                            angle = child.transform.rot % 10800000
                            if angle not in {0, 5400000}:
                                raise PptxError("cannot ungroup a rotated child under nonuniform scaling")
                    angle = math.radians(transform.rot / 60000)
                    center_x = transform.offset.x + transform.offset.cx / 2
                    center_y = transform.offset.y + transform.offset.cy / 2
                    for child in element.children:
                        rect = child.transform.offset
                        x = transform.offset.x + (rect.x + rect.cx / 2 - child_space.x) * scale_x
                        y = transform.offset.y + (rect.y + rect.cy / 2 - child_space.y) * scale_y
                        dx = x - center_x
                        dy = y - center_y
                        if transform.flip_h:
                            dx = -dx
                        if transform.flip_v:
                            dy = -dy
                        x = center_x + dx * math.cos(angle) - dy * math.sin(angle)
                        y = center_y + dx * math.sin(angle) + dy * math.cos(angle)
                        if child.transform.rot % 10800000 == 5400000:
                            rect.cx = round(rect.cx * scale_y)
                            rect.cy = round(rect.cy * scale_x)
                        else:
                            rect.cx = round(rect.cx * scale_x)
                            rect.cy = round(rect.cy * scale_y)
                        rect.x = round(x - rect.cx / 2)
                        rect.y = round(y - rect.cy / 2)
                        if transform.flip_h != transform.flip_v:
                            child.transform.rot = -child.transform.rot
                        child.transform.rot = (child.transform.rot + transform.rot) % 21600000
                        child.transform.flip_h ^= transform.flip_h
                        child.transform.flip_v ^= transform.flip_v
                        child.dirty = True
                        child.changes["transform"] = True

                for child in element.children:
                    if child.anchor.original_xml:
                        child.anchor.original_xml = _anchor_namespaces(element=child)

                if element.changes.get("leading_gap"):
                    leading = element.changes.pop("leading_gap")
                    if index:
                        slide.elements[index - 1].anchor.gap_after += leading
                    else:
                        slide.body_prefix += leading
                if element.children:
                    element.children[-1].anchor.gap_after += element.anchor.gap_after
                elif index:
                    slide.elements[index - 1].anchor.gap_after += element.anchor.gap_after
                else:
                    slide.body_prefix += element.anchor.gap_after

                slide.elements[index : index + 1] = element.children
                slide.structure_dirty = True
                return element.children

        raise PptxError(f"group {group_id} was not found")

    def set_slide_background(self, slide_index: int, color: str | None = None, *, fill: dict[str, Any] | None = None) -> None:
        """Apply a slide background or restore the inherited background"""
        slide = self.slide(index=slide_index)
        if color is not None:
            fill = {"type": "solid", "color": color}

        background = ""
        if fill is not None:
            background = f'<p:bg xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:bgPr>{_fill_xml(fill=fill)}<a:effectLst/></p:bgPr></p:bg>'
        xml = _slide_xml(slide=slide)
        spans = xml_spans(xml=xml)
        c_sld = next((span for span in spans if span.name == f"{P_NS}}}cSld"), None)
        if c_sld is None or c_sld.open_end > len(slide.body_prefix):
            raise PptxError("slide cSld element is missing")
        bg = next((span for span in spans if span.depth == c_sld.depth + 1 and span.name == f"{P_NS}}}bg" and c_sld.open_end <= span.start < c_sld.close_start), None)
        if bg is None:
            slide.body_prefix = slide.body_prefix[:c_sld.open_end] + background + slide.body_prefix[c_sld.open_end:]
        else:
            slide.body_prefix = slide.body_prefix[:bg.start] + background + slide.body_prefix[bg.end:]

        if fill is None:
            self.archive.write_text(path=slide.path, content=_slide_xml(slide=slide))
            self.deck.slides[slide_index], _ = parse_slide_part(archive=self.archive, path=slide.path)
        else:
            slide.background = fill
            slide.structure_dirty = True

    def set_slide_layout(self, slide_index: int, layout: str) -> None:
        """Assign a layout already present in the presentation without replacing slide drawings"""
        slide = self.slide(index=slide_index)
        if layout not in self.archive.slide_layouts():
            raise PptxError(f"slide layout not found: {layout}")

        self.archive.write_text(path=slide.path, content=_slide_xml(slide=slide))
        relations = self.archive.read_rels(part_path=slide.path)
        current = next((item for item in relations.values() if item.type.endswith("/slideLayout")), None)
        if current is None:
            self.archive.relate(part_path=slide.path, kind="slideLayout", target=layout)
        else:
            relations[current.id] = Relationship(id=current.id, type=current.type, target=relative_target(base_part=slide.path, target_part=layout))
            self.archive.write_rels(part_path=slide.path, relationships=relations)

        self.deck.slides[slide_index], _ = parse_slide_part(archive=self.archive, path=slide.path)

    def set_slide_name(self, slide_index: int, name: str) -> None:
        """Name the slide for editor navigation and outline export"""
        slide = self.slide(index=slide_index)
        common = next(span for span in xml_spans(xml=_slide_xml(slide=slide)) if span.name == f"{P_NS}}}cSld")
        opening = _attributes(opening=slide.body_prefix[common.start:common.open_end], values={"name": name or None})
        slide.body_prefix = slide.body_prefix[:common.start] + opening + slide.body_prefix[common.open_end:]
        slide.name = name or None
        slide.structure_dirty = True

    def set_slide_transition(self, slide_index: int, effect: str, speed: str, direction: str | None = None) -> None:
        """Replace the slide transition without touching its drawing animation timeline"""
        slide = self.slide(index=slide_index)
        xml = _slide_xml(slide=slide)
        spans = xml_spans(xml=xml)
        current = next((span for span in spans if span.depth == 1 and span.name == f"{P_NS}}}transition"), None)
        transition = ""
        slide.transition = None
        if effect != "none":
            attributes = ""
            slide.transition = {"effect": effect, "speed": speed}
            if direction is not None:
                attributes = f' dir="{direction}"'
                slide.transition["direction"] = direction

            transition = f'<p:transition xmlns:p="{P_NS}" spd="{speed}"><p:{effect}{attributes}/></p:transition>'

        if current is None:
            start = next((span.start for span in spans if span.depth == 1 and span.name in {f"{P_NS}}}timing", f"{P_NS}}}extLst"}), spans[0].close_start)
            end = start
        else:
            start, end = current.start, current.end

        offset = len(xml) - len(slide.body_suffix)
        slide.body_suffix = slide.body_suffix[:start - offset] + transition + slide.body_suffix[end - offset:]
        slide.structure_dirty = True

    def set_slide_hidden(self, slide_index: int, hidden: bool) -> None:
        """Add or remove the slide root show attribute used for hidden slides"""

        slide = self.slide(index=slide_index)
        root = next((span for span in xml_spans(xml=_slide_xml(slide=slide)) if span.name == f"{P_NS}}}sld"), None)
        if root is None:
            raise PptxError("slide root element is missing")
        value = None
        if hidden:
            value = "0"

        opening = _attributes(opening=slide.body_prefix[root.start:root.open_end], values={"show": value})
        slide.body_prefix = slide.body_prefix[:root.start] + opening + slide.body_prefix[root.open_end:]
        slide.hidden = hidden
        slide.structure_dirty = True

    def move_slide(self, from_index: int, to_index: int) -> None:
        """Reorder a slide in both the deck model and presentation slide list"""

        if not 0 <= from_index < len(self.deck.slides):
            raise PptxError("source slide index is out of range")

        if not 0 <= to_index < len(self.deck.slides):
            raise PptxError("target slide index is out of range")

        pres_path = "ppt/presentation.xml"
        rels = self.archive.read_rels(part_path=pres_path)
        pres = self.archive.read_text(path=pres_path)
        if pres is None:
            raise PptxError("presentation.xml is missing")

        _, entries = _presentation_ids(xml=pres, relationships=rels)
        if len(entries) != len(self.deck.slides):
            raise PptxError("presentation slide list does not match the deck")

        ordered = list(entries)
        moved = ordered.pop(from_index)
        ordered.insert(to_index, moved)
        replacements = [(target.start, target.end, pres[source.start:source.end]) for (target, _, _), (source, _, _) in zip(entries, ordered, strict=True)]
        pres = _edits(xml=pres, replacements=replacements)
        slide = self.deck.slides.pop(from_index)
        self.deck.slides.insert(to_index, slide)
        self.archive.write_text(path=pres_path, content=pres)

    def duplicate_slide(self, source_index: int, clear_text: bool = False, copy_notes: bool = False) -> Slide:
        """Duplicate one slide and optionally clear editable text content"""

        source = self.slide(index=source_index)
        new_path = self._next_slide_path()
        self.archive.write_text(path=new_path, content=_slide_xml(slide=source))
        source_rels = self.archive.read_rels(part_path=source.path)
        self.archive.write_rels(
            part_path=new_path,
            relationships={
                relation_id: relation
                for relation_id, relation in source_rels.items()
                if not relation.type.endswith("/notesSlide")
            },
        )
        try:
            result = self._register_slide(after_index=source_index, new_path=new_path)
        except Exception:
            self.archive.entries.pop(new_path, None)
            self.archive.entries.pop(rels_path_for(part_path=new_path), None)
            raise
        if copy_notes:
            duplicate_notes(archive=self.archive, source=source.path, destination=new_path)

        if clear_text:
            for element in _walk(elements=result.elements):
                changed = False
                if element.text:
                    for paragraph in element.text.paragraphs:
                        for run in paragraph.runs:
                            run.text = ""
                    changed = True

                for row in element.rows:
                    for cell in row:
                        body = cell.get("text")
                        if isinstance(body, TextBody):
                            for paragraph in body.paragraphs:
                                for run in paragraph.runs:
                                    run.text = ""
                            changed = True

                if changed:
                    element.dirty = True
                    if element.text:
                        element.changes["text"] = True
                    if element.rows:
                        element.changes["table_text"] = True

        return result

    def insert_blank_slide(self, insertion_index: int) -> Slide:
        """Insert a new blank slide at a requested deck position"""

        slide_count = len(self.deck.slides)
        if not 0 <= insertion_index <= slide_count:
            raise PptxError(
                f"insert_blank_slide slide_index {insertion_index} is outside "
                f"insertion range [0, {slide_count}] (use {slide_count} to append)"
            )

        source_index = max(0, insertion_index - 1)
        source = self.slide(index=source_index)
        new_path = self._next_slide_path()
        self.archive.write_text(path=new_path, content=_blank_slide_xml())
        layout = next(
            (
                relation
                for relation in self.archive.read_rels(part_path=source.path).values()
                if relation.type.endswith("/slideLayout")
            ),
            None,
        )
        rels: dict[str, Relationship] = {}
        if layout:
            rels["rId1"] = Relationship(
                id="rId1",
                type=layout.type,
                target=layout.target,
            )

        self.archive.write_rels(part_path=new_path, relationships=rels)
        try:
            result = self._register_slide(after_index=source_index, new_path=new_path)
        except Exception:
            self.archive.entries.pop(new_path, None)
            self.archive.entries.pop(rels_path_for(part_path=new_path), None)
            raise
        if insertion_index == 0:
            self.move_slide(from_index=1, to_index=0)

        return result

    def delete_slide(self, index: int) -> Slide:
        """Remove one slide and its presentation metadata and package parts"""

        if len(self.deck.slides) <= 1:
            raise PptxError("cannot delete the last slide")

        slide = self.slide(index=index)
        pres_path = "ppt/presentation.xml"
        rels = self.archive.read_rels(part_path=pres_path)
        relation = next(
            (
                relation
                for relation in rels.values()
                if resolve_target(base_part=pres_path, target=relation.target)
                == slide.path
            ),
            None,
        )
        if relation is None:
            raise PptxError("slide relationship is missing")

        xml = self.archive.read_text(path=pres_path)
        if xml is None:
            raise PptxError("presentation.xml is missing")

        _, entries = _presentation_ids(xml=xml, relationships=rels)
        entry = next((span for span, relation_id, number in entries if relation_id == relation.id), None)
        if entry is None:
            raise PptxError("slide id entry is missing")
        xml = xml[:entry.start] + xml[entry.end:]
        orphans = _orphan_parts(archive=self.archive, removed=slide.path)
        content_types = self.archive.read_text(path="[Content_Types].xml")
        if content_types is None:
            raise PptxError("[Content_Types].xml is missing")

        removed = orphans | {slide.path}
        overrides: list[tuple[int, int, str]] = []
        found_slide = False
        for span in xml_spans(xml=content_types):
            if span.name != "http://schemas.openxmlformats.org/package/2006/content-types}Override":
                continue
            node = _fragment(xml=content_types[span.start:span.end], namespaces=span.namespaces)[0]
            part = node.get("PartName", "").lstrip("/")
            if part in removed:
                overrides.append((span.start, span.end, ""))
                if part == slide.path:
                    found_slide = True
        if not found_slide:
            raise PptxError("slide content type entry is missing")

        content_types = _edits(xml=content_types, replacements=overrides)
        del rels[relation.id]
        self.archive.write_text(path=pres_path, content=xml)
        self.archive.write_rels(part_path=pres_path, relationships=rels)
        self.archive.write_text(path="[Content_Types].xml", content=content_types)
        for remaining in self.deck.slides:
            if remaining is slide:
                continue

            relationships = self.archive.read_rels(part_path=remaining.path)
            links = {item.id for item in relationships.values() if item.target_mode != "External" and item.type.endswith("/slide") and resolve_target(base_part=remaining.path, target=item.target) == slide.path}
            if not links:
                continue

            for element in _walk(elements=remaining.elements):
                if element.hyperlink_r_id in links:
                    element.hyperlink_r_id = None
                    element.changes["hyperlink"] = "clear"
                    element.dirty = True

            for r_id in links:
                del relationships[r_id]

            self.archive.write_rels(part_path=remaining.path, relationships=relationships)

        for path in removed:
            self.archive.entries.pop(path, None)
            self.archive.entries.pop(rels_path_for(part_path=path), None)

        self.deck.slides.pop(index)
        return slide

    def set_slide_size(self, cx: int, cy: int) -> None:
        """Replace presentation dimensions in metadata and the deck model"""

        if cx <= 0 or cy <= 0:
            raise PptxError("slide dimensions must be positive")

        xml = self.archive.read_text(path="ppt/presentation.xml")
        if xml is None:
            raise PptxError("presentation.xml is missing")

        size = next((span for span in xml_spans(xml=xml) if span.name == f"{P_NS}}}sldSz"), None)
        if size is None:
            raise PptxError("presentation slide size is missing")
        opening = _attributes(opening=xml[size.start:size.open_end], values={"cx": str(cx), "cy": str(cy)})
        xml = xml[:size.start] + opening + xml[size.open_end:]

        self.archive.write_text(path="ppt/presentation.xml", content=xml)
        self.deck.size = SlideSize(cx=cx, cy=cy)

    def to_bytes(self) -> bytes:
        """Serialize dirty slides and return the complete PPTX package bytes"""

        for slide in self.deck.slides:
            if slide.is_dirty:
                self.archive.write_text(
                    path=slide.path,
                    content=_slide_xml(slide=slide),
                )

        return self.archive.to_bytes()
