"""Parse PPTX package XML into the editable presentation object model

Functions
- parse_theme: Resolves the presentation colour scheme from theme XML when a theme part exists
- _fragment: Wraps an OOXML source fragment with namespaces required for ElementTree parsing
- _find_xfrm: Reads DrawingML transform geometry from a presentation element
- _parse_fill: Converts supported DrawingML fill XML into the model fill representation
- _parse_stroke: Converts supported DrawingML line XML into the model stroke representation
- _parse_run: Converts one DrawingML text run, field, or break into a TextRun model
- _parse_paragraph: Converts one DrawingML paragraph into a Paragraph model
- _parse_text: Converts one DrawingML text body into a TextBody model
- _non_visual: Reads required identity and optional metadata from drawing non-visual properties
- _parse_shape: Converts one shape XML element into an editable shape or text model element
- _parse_picture: Converts one picture XML element into an editable picture model element
- _parse_table: Converts one table graphic frame into an editable table model element
- _parse_chart: Extracts basic chart metadata and cached series values from chart XML
- _parse_group: Converts one grouped shape XML element and its children into a group model element
- _parse_node: Dispatches one supported slide drawing XML element to its model parser
- _parse_background: Extracts the slide background fill from source XML
- parse_slide: Parses one slide XML part while preserving source ranges needed for round-trip serialization
- _placeholder_transforms: Extracts inherited placeholder geometry from layout or master XML
- _apply_placeholder_geometry: Applies layout or master geometry to zero-sized slide placeholders
- parse_deck: Parses presentation metadata, slides, relationships, theme, and placeholder inheritance from an archive
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any
from xml.etree import ElementTree as ET

from pptx_engine.archive import PackageArchive, resolve_target
from pptx_engine.constants import A_NS, C_NS, NS, R_NS
from pptx_engine.models import (
    ByteAnchor,
    Deck,
    Element,
    EmuRect,
    Paragraph,
    Slide,
    TextBody,
    TextRun,
    Transform,
)
from pptx_engine.xmlutil import (
    attr_float,
    attr_int,
    colour_from_node,
    local,
    parse_xml,
    qn,
    tag_ranges,
)


def parse_theme(xml: str | None) -> dict[str, str]:
    """Resolve the presentation colour scheme when a theme part exists"""

    if xml is None:
        return {}

    root = parse_xml(xml=xml)

    out: dict[str, str] = {}
    scheme = root.find(path=".//a:clrScheme", namespaces=NS)
    if scheme is None:
        return out

    for node in scheme:
        name = local(tag=node.tag)
        out[name] = colour_from_node(
            node=node,
            theme=out,
            default="000000",
        ).lstrip("#")[:6]

    return out


def _fragment(xml: str) -> ET.Element:
    """Wrap an OOXML source fragment with namespaces required for parsing"""

    return parse_xml(
        xml=(
            f'<root xmlns:p="{NS["p"]}" xmlns:a="{A_NS}" '
            f'xmlns:r="{R_NS}" xmlns:c="{C_NS}">{xml}</root>'
        )
    )


def _find_xfrm(node: ET.Element) -> Transform:
    """Read DrawingML transform geometry from a presentation element"""

    xfrm = node.find(path=".//a:xfrm", namespaces=NS)
    if xfrm is None:
        xfrm = node.find(path=".//p:xfrm", namespaces=NS)

    if xfrm is None:
        return Transform()

    off = xfrm.find(path="a:off", namespaces=NS)
    ext = xfrm.find(path="a:ext", namespaces=NS)
    return Transform(
        offset=EmuRect(
            x=attr_int(element=off, key="x"),
            y=attr_int(element=off, key="y"),
            cx=attr_int(element=ext, key="cx"),
            cy=attr_int(element=ext, key="cy"),
        ),
        rot=attr_int(element=xfrm, key="rot"),
        flip_h=xfrm.get(key="flipH") in {"1", "true"},
        flip_v=xfrm.get(key="flipV") in {"1", "true"},
    )


def _parse_fill(parent: ET.Element | None, theme: dict[str, str]) -> dict[str, Any] | None:
    """Convert supported DrawingML fill XML into the model fill representation"""

    if parent is None:
        return None

    no_fill = parent.find(path="a:noFill", namespaces=NS)
    if no_fill is not None:
        return {"type": "none"}

    solid = parent.find(path="a:solidFill", namespaces=NS)
    if solid is not None:
        return {
            "type": "solid",
            "color": colour_from_node(node=solid, theme=theme),
        }

    grad = parent.find(path="a:gradFill", namespaces=NS)
    if grad is not None:
        stops: list[dict[str, Any]] = []
        for gs in grad.findall(path=".//a:gs", namespaces=NS):
            stops.append(
                {
                    "pos": attr_float(element=gs, key="pos") / 100000.0,
                    "color": colour_from_node(node=gs, theme=theme),
                }
            )

        lin = grad.find(path="a:lin", namespaces=NS)
        path = grad.find(path="a:path", namespaces=NS)
        angle = 0.0
        if lin is not None:
            angle = attr_float(element=lin, key="ang") / 60000.0

        path_name = None
        if path is not None:
            path_name = path.get(key="path")

        return {
            "type": "gradient",
            "stops": stops,
            "angle": angle,
            "path": path_name,
        }

    blip = parent.find(path="a:blipFill", namespaces=NS)
    if blip is not None:
        embedded = blip.find(path="a:blip", namespaces=NS)
        rel_id = None
        if embedded is not None:
            rel_id = embedded.get(key=qn(prefix="r", local="embed"))

        return {"type": "image", "rel_id": rel_id}

    patt = parent.find(path="a:pattFill", namespaces=NS)
    if patt is not None:
        return {
            "type": "pattern",
            "preset": patt.get(key="prst", default="pct5"),
            "fg": colour_from_node(
                node=patt.find(path="a:fgClr", namespaces=NS),
                theme=theme,
            ),
            "bg": colour_from_node(
                node=patt.find(path="a:bgClr", namespaces=NS),
                theme=theme,
            ),
        }

    return None


def _parse_stroke(parent: ET.Element | None, theme: dict[str, str]) -> dict[str, Any] | None:
    """Convert supported DrawingML line XML into the model stroke representation"""

    if parent is None:
        return None

    line = parent.find(path="a:ln", namespaces=NS)
    if line is None:
        return None

    fill = _parse_fill(parent=line, theme=theme) or {"type": "none"}
    stroke: dict[str, Any] = {
        "fill": fill,
        "width": attr_int(element=line, key="w", default=12700),
        "dash": None,
        "cap": line.get(key="cap"),
    }
    dash = line.find(path="a:prstDash", namespaces=NS)
    if dash is not None:
        stroke["dash"] = dash.get(key="val")

    for source, key in (("a:headEnd", "head_end"), ("a:tailEnd", "tail_end")):
        end = line.find(path=source, namespaces=NS)
        if end is None:
            continue

        end_type = end.get(key="type")
        if end_type not in {None, "none"}:
            stroke[key] = {
                "type": end_type,
                "w": end.get(key="w"),
                "len": end.get(key="len"),
            }

    return stroke


def _parse_run(node: ET.Element, theme: dict[str, str]) -> TextRun:
    """Convert one DrawingML text run, field, or break into a TextRun model"""

    rpr = node.find(path="a:rPr", namespaces=NS)
    text_node = node.find(path="a:t", namespaces=NS)

    text = ""
    if text_node is not None:
        text = text_node.text or ""
    elif local(tag=node.tag) == "br":
        text = "\n"

    bold = None
    italic = None
    underline = None
    strike = None
    font_size = None
    font_family = None
    color = None
    hyperlink = None
    baseline = None
    letter_spacing = None

    if rpr is not None:
        bold_value = rpr.get(key="b")
        if bold_value is not None:
            bold = bold_value in {"1", "true"}

        italic_value = rpr.get(key="i")
        if italic_value is not None:
            italic = italic_value in {"1", "true"}

        underline = rpr.get(key="u") not in {None, "none"}
        strike = rpr.get(key="strike") not in {None, "noStrike"}

        if rpr.get(key="sz") is not None:
            font_size = attr_float(element=rpr, key="sz") / 100.0

        latin = rpr.find(path="a:latin", namespaces=NS)
        if latin is not None:
            font_family = latin.get(key="typeface")

        color_fill = rpr.find(path="a:solidFill", namespaces=NS)
        if color_fill is not None:
            color = colour_from_node(node=color_fill, theme=theme)

        hlink = rpr.find(path="a:hlinkClick", namespaces=NS)
        if hlink is not None:
            hyperlink = hlink.get(key=qn(prefix="r", local="id")) or hlink.get(key="action")

        if rpr.get(key="baseline") is not None:
            baseline = attr_float(element=rpr, key="baseline") / 1000.0

        if rpr.get(key="spc") is not None:
            letter_spacing = attr_float(element=rpr, key="spc") / 100.0

    field = None
    if local(tag=node.tag) == "fld":
        field = node.get(key="type")

    return TextRun(
        text=text,
        bold=bold,
        italic=italic,
        underline=underline,
        strike=strike,
        font_size=font_size,
        font_family=font_family,
        color=color,
        hyperlink=hyperlink,
        baseline=baseline,
        letter_spacing=letter_spacing,
        field=field,
    )


def _parse_paragraph(node: ET.Element, theme: dict[str, str]) -> Paragraph:
    """Convert one DrawingML paragraph into a Paragraph model"""

    ppr = node.find(path="a:pPr", namespaces=NS)
    align_map = {"l": "left", "ctr": "center", "r": "right", "just": "justify"}

    align = None
    level = None
    mar_l = None
    indent = None
    if ppr is not None:
        align = align_map.get(ppr.get(key="algn"))
        if ppr.get(key="lvl") is not None:
            level = attr_int(element=ppr, key="lvl")

        if ppr.get(key="marL") is not None:
            mar_l = attr_int(element=ppr, key="marL")

        if ppr.get(key="indent") is not None:
            indent = attr_int(element=ppr, key="indent")

    paragraph = Paragraph(
        align=align,
        level=level,
        mar_l=mar_l,
        indent=indent,
    )

    if ppr is not None:
        line = ppr.find(path="a:lnSpc/a:spcPct", namespaces=NS)
        exact = ppr.find(path="a:lnSpc/a:spcPts", namespaces=NS)
        before = ppr.find(path="a:spcBef/a:spcPts", namespaces=NS)
        after = ppr.find(path="a:spcAft/a:spcPts", namespaces=NS)
        if line is not None:
            paragraph.line_height = attr_float(element=line, key="val") / 1000.0

        if exact is not None:
            paragraph.line_exact = attr_float(element=exact, key="val") / 100.0

        if before is not None:
            paragraph.space_before = attr_float(element=before, key="val") / 100.0

        if after is not None:
            paragraph.space_after = attr_float(element=after, key="val") / 100.0

        bu_none, bu_char, bu_num = (
            ppr.find(path="a:buNone", namespaces=NS),
            ppr.find(path="a:buChar", namespaces=NS),
            ppr.find(path="a:buAutoNum", namespaces=NS),
        )
        if bu_none is not None:
            paragraph.bullet = {"type": "none"}
        elif bu_char is not None:
            paragraph.bullet = {
                "type": "char",
                "char": bu_char.get(key="char", default="•"),
            }
        elif bu_num is not None:
            paragraph.bullet = {
                "type": "number",
                "num_type": bu_num.get(key="type", default="arabicPeriod"),
            }

    for child in node:
        if local(tag=child.tag) in {"r", "fld", "br"}:
            paragraph.runs.append(_parse_run(node=child, theme=theme))

    if not paragraph.runs:
        paragraph.runs.append(TextRun(text=""))

    return paragraph


def _parse_text(node: ET.Element, theme: dict[str, str]) -> TextBody | None:
    """Convert one DrawingML text body into a TextBody model"""

    tx_body = node.find(path="p:txBody", namespaces=NS)
    if tx_body is None:
        tx_body = node.find(path="a:txBody", namespaces=NS)

    if tx_body is None:
        return None

    body_pr = tx_body.find(path="a:bodyPr", namespaces=NS)
    anchor = None
    insets = None
    if body_pr is not None:
        anchor = {"t": "top", "ctr": "middle", "b": "bottom"}.get(body_pr.get(key="anchor"))
        insets = {
            "l": attr_int(element=body_pr, key="lIns", default=91440),
            "t": attr_int(element=body_pr, key="tIns", default=45720),
            "r": attr_int(element=body_pr, key="rIns", default=91440),
            "b": attr_int(element=body_pr, key="bIns", default=45720),
        }

    autofit = "none"
    font_scale = None
    if body_pr is not None:
        normal_autofit = body_pr.find(path="a:normAutofit", namespaces=NS)
        if normal_autofit is not None:
            autofit = "shrink"
            font_scale = (
                attr_float(
                    element=normal_autofit,
                    key="fontScale",
                    default=100000,
                )
                / 100000.0
            )
        elif body_pr.find(path="a:spAutoFit", namespaces=NS) is not None:
            autofit = "resize"

    wrap = True
    if body_pr is not None:
        wrap = body_pr.get(key="wrap") != "none"

    return TextBody(
        paragraphs=[
            _parse_paragraph(node=paragraph, theme=theme)
            for paragraph in tx_body.findall(path="a:p", namespaces=NS)
        ],
        anchor=anchor,
        insets=insets,
        autofit=autofit,
        wrap=wrap,
        font_scale=font_scale,
    )


def _non_visual(node: ET.Element) -> tuple[str, str | None, str | None]:
    """Read required identity and optional metadata from drawing non-visual properties"""

    c_nv = node.find(path=".//p:cNvPr", namespaces=NS)
    if c_nv is None:
        raise ET.ParseError("drawing element cNvPr is missing")

    identifier = c_nv.get(key="id")
    if identifier is None:
        raise ET.ParseError("drawing element id is missing")

    return identifier, c_nv.get(key="name"), c_nv.get(key="descr")


def _parse_shape(
    node: ET.Element,
    anchor: ByteAnchor,
    theme: dict[str, str],
) -> Element:
    """Convert one shape XML element into an editable shape or text model element"""

    identifier, name, descr = _non_visual(node=node)
    sp_pr = node.find(path="p:spPr", namespaces=NS)
    preset = None
    adjust: dict[str, int] = {}
    if sp_pr is not None:
        geometry = sp_pr.find(path="a:prstGeom", namespaces=NS)
        if geometry is not None:
            preset = geometry.get(key="prst")
            for guide in geometry.findall(path=".//a:gd", namespaces=NS):
                adjust[guide.get(key="name", default="adj")] = int(
                    guide.get(key="fmla", default="val 0").split()[-1]
                )

    placeholder_node = node.find(path=".//p:ph", namespaces=NS)
    element_type = "shape"
    text_box = node.find(path="p:nvSpPr/p:cNvSpPr", namespaces=NS)
    if text_box is not None and text_box.get(key="txBox") in {"1", "true"}:
        element_type = "text"

    placeholder = None
    if placeholder_node is not None:
        placeholder = placeholder_node.get(key="type", default="body")

    transform_node = node
    if sp_pr is not None:
        transform_node = sp_pr

    return Element(
        id=identifier,
        type=element_type,
        anchor=anchor,
        transform=_find_xfrm(node=transform_node),
        name=name,
        descr=descr,
        placeholder=placeholder,
        preset_geometry=preset,
        adjust=adjust,
        fill=_parse_fill(parent=sp_pr, theme=theme),
        stroke=_parse_stroke(parent=sp_pr, theme=theme),
        text=_parse_text(node=node, theme=theme),
    )


def _parse_picture(
    node: ET.Element,
    anchor: ByteAnchor,
    theme: dict[str, str],
    relations: dict[str, str],
) -> Element:
    """Convert one picture XML element into an editable picture model element"""

    identifier, name, descr = _non_visual(node=node)
    blip_fill = node.find(path="p:blipFill", namespaces=NS)
    blip = None
    src = None
    if blip_fill is not None:
        blip = blip_fill.find(path="a:blip", namespaces=NS)
        src = blip_fill.find(path="a:srcRect", namespaces=NS)

    r_id = None
    if blip is not None:
        r_id = blip.get(key=qn(prefix="r", local="embed"))

    media_ref = None
    if r_id is not None:
        media_ref = relations.get(r_id)

    src_rect = None
    if src is not None:
        src_rect = {
            key: attr_float(element=src, key=key) / 100000.0 for key in ("l", "t", "r", "b")
        }

    opacity = None
    alpha = None
    if blip is not None:
        alpha = blip.find(path="a:alphaModFix", namespaces=NS)

    if alpha is not None:
        opacity = attr_float(element=alpha, key="amt", default=100000) / 100000.0

    sp_pr = node.find(path="p:spPr", namespaces=NS)
    transform_node = node
    if sp_pr is not None:
        transform_node = sp_pr

    preset_geometry = None
    if sp_pr is not None:
        geometry = sp_pr.find(path="a:prstGeom", namespaces=NS)
        if geometry is not None:
            preset_geometry = geometry.get(key="prst")

    return Element(
        id=identifier,
        type="picture",
        anchor=anchor,
        transform=_find_xfrm(node=transform_node),
        name=name,
        descr=descr,
        preset_geometry=preset_geometry,
        fill=_parse_fill(parent=sp_pr, theme=theme),
        stroke=_parse_stroke(parent=sp_pr, theme=theme),
        media_ref=media_ref,
        media_r_id=r_id,
        src_rect=src_rect,
        opacity=opacity,
    )


def _parse_table(
    node: ET.Element,
    table: ET.Element,
    anchor: ByteAnchor,
    theme: dict[str, str],
) -> Element:
    """Convert one table graphic frame into an editable table model element"""

    identifier, name, descr = _non_visual(node=node)
    widths = [
        attr_int(element=column, key="w")
        for column in table.findall(path="a:tblGrid/a:gridCol", namespaces=NS)
    ]
    heights: list[int] = []
    rows: list[list[dict[str, Any]]] = []
    for tr in table.findall(path="a:tr", namespaces=NS):
        heights.append(attr_int(element=tr, key="h"))
        parsed_row: list[dict[str, Any]] = []
        for tc in tr.findall(path="a:tc", namespaces=NS):
            cell_body = _parse_text(node=tc, theme=theme)
            tcpr = tc.find(path="a:tcPr", namespaces=NS)
            parsed_row.append(
                {
                    "text": cell_body,
                    "fill": _parse_fill(parent=tcpr, theme=theme),
                    "grid_span": attr_int(element=tc, key="gridSpan", default=1),
                    "row_span": attr_int(element=tc, key="rowSpan", default=1),
                    "merged": tc.get(key="hMerge") in {"1", "true"}
                    or tc.get(key="vMerge") in {"1", "true"},
                }
            )

        rows.append(parsed_row)

    return Element(
        id=identifier,
        type="table",
        anchor=anchor,
        transform=_find_xfrm(node=node),
        name=name,
        descr=descr,
        col_widths=widths,
        row_heights=heights,
        rows=rows,
    )


def _parse_chart(chart_xml: str | None) -> dict[str, Any]:
    """Extract basic chart metadata and cached series values from chart XML"""

    result: dict[str, Any] = {"kind": "unknown", "series": [], "title": None}
    if chart_xml is None:
        return result

    root = parse_xml(xml=chart_xml)

    title = root.find(path=".//c:title//a:t", namespaces=NS)
    if title is not None:
        result["title"] = title.text

    plot = root.find(path=".//c:plotArea", namespaces=NS)
    if plot is None:
        return result

    for chart in plot:
        name = local(tag=chart.tag)
        if name.endswith("Chart"):
            result["kind"] = name[:-5]
            for ser in chart.findall(path="c:ser", namespaces=NS):
                series: dict[str, Any] = {"name": None, "categories": [], "values": []}
                tx = ser.find(path=".//c:tx//c:v", namespaces=NS)
                if tx is not None:
                    series["name"] = tx.text

                series["categories"] = [
                    (n.text or "") for n in ser.findall(path=".//c:cat//c:pt//c:v", namespaces=NS)
                ]
                values: list[float | str] = []
                for n in ser.findall(path=".//c:val//c:pt//c:v", namespaces=NS):
                    text = n.text or ""
                    if not text:
                        values.append(0.0)
                        continue

                    try:
                        values.append(float(text))
                    except ValueError:
                        values.append(text)

                series["values"] = values
                result["series"].append(series)

            break

    return result


def _parse_group(
    node: ET.Element,
    anchor: ByteAnchor,
    theme: dict[str, str],
    relations: dict[str, str],
    archive: PackageArchive,
) -> Element:
    """Convert one grouped shape XML element and its children into a group model element"""

    identifier, name, descr = _non_visual(node=node)
    group_pr = node.find(path="p:grpSpPr", namespaces=NS)
    children: list[Element] = []
    for child in node:
        kind = local(tag=child.tag)
        if kind in {"nvGrpSpPr", "grpSpPr"}:
            continue

        raw = ET.tostring(element=child, encoding="unicode")
        child_anchor = ByteAnchor(
            original_xml=raw,
        )
        parsed = _parse_node(
            node=child,
            anchor=child_anchor,
            theme=theme,
            relations=relations,
            archive=archive,
        )
        if parsed:
            children.append(parsed)

    child_offset = None
    if group_pr is not None:
        group_transform = group_pr.find(path="a:xfrm", namespaces=NS)
        if group_transform is not None:
            child_off = group_transform.find(path="a:chOff", namespaces=NS)
            child_ext = group_transform.find(path="a:chExt", namespaces=NS)
            if child_off is not None and child_ext is not None:
                child_offset = EmuRect(
                    x=attr_int(element=child_off, key="x"),
                    y=attr_int(element=child_off, key="y"),
                    cx=attr_int(element=child_ext, key="cx"),
                    cy=attr_int(element=child_ext, key="cy"),
                )

    transform_node = node
    if group_pr is not None:
        transform_node = group_pr

    return Element(
        id=identifier,
        type="group",
        anchor=anchor,
        transform=_find_xfrm(node=transform_node),
        name=name,
        descr=descr,
        children=children,
        child_offset=child_offset,
    )


def _parse_node(
    node: ET.Element,
    anchor: ByteAnchor,
    theme: dict[str, str],
    relations: dict[str, str],
    archive: PackageArchive,
) -> Element | None:
    """Dispatch one supported slide drawing XML element to its model parser"""

    kind = local(tag=node.tag)
    if kind == "sp":
        return _parse_shape(node=node, anchor=anchor, theme=theme)

    if kind == "pic":
        return _parse_picture(
            node=node,
            anchor=anchor,
            theme=theme,
            relations=relations,
        )

    if kind == "grpSp":
        return _parse_group(
            node=node,
            anchor=anchor,
            theme=theme,
            relations=relations,
            archive=archive,
        )

    if kind == "graphicFrame":
        table = node.find(path=".//a:tbl", namespaces=NS)
        if table is not None:
            return _parse_table(
                node=node,
                table=table,
                anchor=anchor,
                theme=theme,
            )

        identifier, name, descr = _non_visual(node=node)
        chart_node = node.find(path=".//c:chart", namespaces=NS)
        if chart_node is not None:
            r_id = chart_node.get(key=qn(prefix="r", local="id"))
            chart_xml = None
            if r_id is not None:
                chart_path = relations.get(r_id)
                if chart_path is not None:
                    chart_xml = archive.read_text(path=chart_path)

            return Element(
                id=identifier,
                type="chart",
                anchor=anchor,
                transform=_find_xfrm(node=node),
                name=name,
                descr=descr,
                chart=_parse_chart(chart_xml=chart_xml),
            )

        return Element(
            id=identifier,
            type="passthrough",
            anchor=anchor,
            transform=_find_xfrm(node=node),
            name=name,
            descr=descr,
            kind="smartart",
        )

    if kind == "cxnSp":
        identifier, name, descr = _non_visual(node=node)
        return Element(
            id=identifier,
            type="passthrough",
            anchor=anchor,
            transform=_find_xfrm(node=node),
            name=name,
            descr=descr,
            kind="connector",
        )

    return None


def _parse_background(xml: str, theme: dict[str, str]) -> dict[str, Any] | None:
    """Extract the slide background fill from source XML"""

    # Matches a complete p:bg element including its nested background properties
    bg = re.search(
        pattern=r"<p:bg\b[^>]*>.*?</p:bg>",
        string=xml,
        flags=re.DOTALL,
    )
    if not bg:
        return None

    node = _fragment(xml=bg.group(0))

    bg_pr = node.find(path=".//p:bgPr", namespaces=NS)
    if bg_pr is None:
        return None

    return _parse_fill(parent=bg_pr, theme=theme)


def parse_slide(
    xml: str,
    path: str,
    theme: dict[str, str],
    relations: dict[str, str],
    archive: PackageArchive,
) -> Slide:
    """Parse one slide while preserving source ranges required for round-trip serialization"""

    background = _parse_background(xml=xml, theme=theme)
    # Matches the opening p:spTree tag that owns slide drawing elements
    sp_tree_match = re.search(pattern=r"<p:spTree\b[^>]*>", string=xml)
    if not sp_tree_match:
        return Slide(
            path=path,
            body_prefix=xml,
            body_suffix="",
            elements=[],
            background=background,
        )

    close = xml.find("</p:spTree>", sp_tree_match.end())
    if close < 0:
        return Slide(
            path=path,
            body_prefix=xml,
            body_suffix="",
            elements=[],
            background=background,
        )

    direct = tag_ranges(
        xml=xml,
        tag_names=("p:sp", "p:pic", "p:grpSp", "p:graphicFrame", "p:cxnSp"),
        start=sp_tree_match.end(),
        end=close,
    )
    if not direct:
        return Slide(
            path=path,
            body_prefix=xml[:close],
            body_suffix=xml[close:],
            elements=[],
            background=background,
        )

    elements: list[Element] = []
    for i, (_, start, end) in enumerate(direct):
        raw = xml[start:end]
        next_start = close
        if i + 1 < len(direct):
            next_start = direct[i + 1][1]

        gap_after = xml[end:next_start]

        parsed = _parse_node(
            node=_fragment(xml=raw)[0],
            anchor=ByteAnchor(
                original_xml=raw,
                gap_after=gap_after,
            ),
            theme=theme,
            relations=relations,
            archive=archive,
        )

        if parsed:
            elements.append(parsed)

    return Slide(
        path=path,
        body_prefix=xml[: direct[0][1]],
        body_suffix=xml[close:],
        elements=elements,
        background=background,
    )


def _placeholder_transforms(xml: str | None) -> dict[str, Transform]:
    """Extract geometry declared by a layout or master placeholder"""

    if xml is None:
        return {}

    root = parse_xml(xml=xml)

    result: dict[str, Transform] = {}
    for shape in root.findall(path=".//p:sp", namespaces=NS):
        ph = shape.find(path=".//p:ph", namespaces=NS)
        if ph is None:
            continue

        kind = ph.get(key="type", default="body")
        sp_pr = shape.find(path="p:spPr", namespaces=NS)
        transform_node = shape
        if sp_pr is not None:
            transform_node = sp_pr

        transform = _find_xfrm(node=transform_node)
        if transform.offset.cx or transform.offset.cy:
            result.setdefault(kind, transform)

    return result


def _apply_placeholder_geometry(
    slide: Slide, layout_xml: str | None, master_xml: str | None
) -> None:
    """Apply layout or master geometry to zero-sized slide placeholders"""

    layout = _placeholder_transforms(xml=layout_xml)
    master = _placeholder_transforms(xml=master_xml)
    for element in slide.elements:
        if not element.placeholder or element.transform.offset.cx or element.transform.offset.cy:
            continue

        inherited = layout.get(element.placeholder) or master.get(element.placeholder)
        if inherited:
            element.transform = replace(
                inherited,
                offset=replace(inherited.offset),
            )


def parse_deck(archive: PackageArchive) -> Deck:
    """Parse presentation metadata, slides, theme, relationships, and placeholder inheritance"""

    size, paths = archive.read_presentation()
    theme_xml = None
    if paths:
        first_chain = archive.resolve_slide_chain(slide_path=paths[0])
        theme_path = first_chain.get("theme_path")
        if theme_path is not None:
            theme_xml = archive.read_text(path=theme_path)

    theme = parse_theme(xml=theme_xml)
    slides: list[Slide] = []
    for path in paths:
        xml = archive.read_text(path=path)
        if xml is None:
            raise ValueError(f"{path} is missing")

        chain = archive.resolve_slide_chain(slide_path=path)
        relations: dict[str, str] = {}
        for relation in archive.read_rels(part_path=path).values():
            target = relation.target
            if relation.target_mode != "External":
                target = resolve_target(base_part=path, target=relation.target)

            relations[relation.id] = target

        slide = parse_slide(
            xml=xml,
            path=path,
            theme=theme,
            relations=relations,
            archive=archive,
        )
        layout_xml = None
        layout_path = chain.get("layout_path")
        if layout_path is not None:
            layout_xml = archive.read_text(path=layout_path)

        master_xml = None
        master_path = chain.get("master_path")
        if master_path is not None:
            master_xml = archive.read_text(path=master_path)

        _apply_placeholder_geometry(
            slide=slide,
            layout_xml=layout_xml,
            master_xml=master_xml,
        )
        slides.append(slide)

    return Deck(
        slides=slides,
        size=size,
        theme=theme,
    )
