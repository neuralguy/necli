from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from typing import Any
from xml.etree import ElementTree as ET

from necli.infrastructure.documents.pptx.archive import PackageArchive, resolve_target
from necli.infrastructure.documents.pptx.constants import NS
from necli.infrastructure.documents.pptx.models import (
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
from necli.infrastructure.documents.pptx.xmlutil import (
    attr_float,
    attr_int,
    colour_from_node,
    local,
    parse_xml,
    qn,
    xml_escape_attr,
    xml_spans,
)


def parse_theme(xml: str | None) -> dict[str, str]:
    """Resolve the presentation colour scheme when a theme part exists"""

    if xml is None:
        return {}

    root = parse_xml(xml=xml)

    out: dict[str, str] = {}
    scheme = root.find(path=".//a:clrScheme", namespaces=NS)
    if scheme is not None:
        for node in scheme:
            name = local(tag=node.tag)
            out[name] = colour_from_node(
                node=node,
                theme=out,
                default="000000",
            ).lstrip("#")

    for family in ("major", "minor"):
        for script in ("latin", "ea", "cs"):
            font = root.find(path=f".//a:fontScheme/a:{family}Font/a:{script}", namespaces=NS)
            if font is not None and font.get("typeface"):
                family_code = {"major": "mj", "minor": "mn"}[family]
                script_code = {"latin": "lt", "ea": "ea", "cs": "cs"}[script]
                out[f"+{family_code}-{script_code}"] = font.get("typeface", "")

    return out


def _fragment(xml: str, namespaces: dict[str, str] | None = None) -> ET.Element:
    """Wrap an OOXML source fragment with its inherited namespace bindings"""

    bindings = dict(NS)
    if namespaces:
        bindings.update(namespaces)

    declarations = "".join(
        f' xmlns:{prefix}="{xml_escape_attr(value=uri)}"' for prefix, uri in bindings.items()
        if prefix and prefix != "xml"
    )
    if "" in bindings:
        declarations += f' xmlns="{xml_escape_attr(value=bindings[""])}"'

    return parse_xml(xml=f"<root{declarations}>{xml}</root>")


def _find_xfrm(node: ET.Element) -> Transform:
    """Read DrawingML transform geometry from a presentation element"""

    xfrm = None
    for path in ("a:xfrm", "p:spPr/a:xfrm", "p:grpSpPr/a:xfrm", "p:xfrm"):
        xfrm = node.find(path=path, namespaces=NS)
        if xfrm is not None:
            break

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
        flip_h=xfrm.get(key="flipH") in {"1", "true", "on"},
        flip_v=xfrm.get(key="flipV") in {"1", "true", "on"},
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
            rel_id = embedded.get(key=qn(prefix="r", local="embed")) or embedded.get(key=qn(prefix="r", local="link"))

        fill = {"type": "image", "rel_id": rel_id}
        tile = blip.find(path="a:tile", namespaces=NS)
        if tile is not None:
            fill["tile"] = {
                "sx": attr_int(element=tile, key="sx", default=100000) / 100000,
                "sy": attr_int(element=tile, key="sy", default=100000) / 100000,
                "tx": attr_int(element=tile, key="tx"),
                "ty": attr_int(element=tile, key="ty"),
                "algn": tile.get(key="algn", default="tl"),
                "flip": tile.get(key="flip", default="none"),
            }

        return fill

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
    hyperlink_action = None
    baseline = None
    letter_spacing = None

    if rpr is not None:
        bold_value = rpr.get(key="b")
        if bold_value is not None:
            bold = bold_value in {"1", "true", "on"}

        italic_value = rpr.get(key="i")
        if italic_value is not None:
            italic = italic_value in {"1", "true", "on"}

        if rpr.get(key="u") is not None:
            underline = rpr.get(key="u") != "none"

        if rpr.get(key="strike") is not None:
            strike = rpr.get(key="strike") != "noStrike"

        if rpr.get(key="sz") is not None:
            font_size = attr_float(element=rpr, key="sz") / 100.0

        latin = rpr.find(path="a:latin", namespaces=NS)
        if latin is not None:
            font_family = latin.get(key="typeface")
            if font_family:
                font_family = theme.get(font_family, font_family)

        color_fill = rpr.find(path="a:solidFill", namespaces=NS)
        if color_fill is not None:
            color = colour_from_node(node=color_fill, theme=theme)

        hlink = rpr.find(path="a:hlinkClick", namespaces=NS)
        if hlink is not None:
            hyperlink = hlink.get(key=qn(prefix="r", local="id"))
            hyperlink_action = hlink.get(key="action")

        if rpr.get(key="baseline") is not None:
            baseline = attr_float(element=rpr, key="baseline") / 100000.0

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
        hyperlink_action=hyperlink_action,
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
                formula = guide.get(key="fmla", default="").split()
                if len(formula) == 2 and formula[0] == "val":
                    try:
                        adjust[guide.get(key="name", default="adj")] = int(formula[1])
                    except ValueError:
                        continue

    placeholder_node = node.find(path=".//p:ph", namespaces=NS)
    element_type = "shape"
    text_box = node.find(path="p:nvSpPr/p:cNvSpPr", namespaces=NS)
    if text_box is not None and text_box.get(key="txBox") in {"1", "true", "on"}:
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
        r_id = blip.get(key=qn(prefix="r", local="embed")) or blip.get(key=qn(prefix="r", local="link"))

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
                    "h_merge": tc.get(key="hMerge") in {"1", "true", "on"},
                    "v_merge": tc.get(key="vMerge") in {"1", "true", "on"},
                    "merged": tc.get(key="hMerge") in {"1", "true", "on"}
                    or tc.get(key="vMerge") in {"1", "true", "on"},
                }
            )

        rows.append(parsed_row)

    for row_index, row in enumerate(rows):
        for column_index, cell in enumerate(row):
            if cell["h_merge"] or cell["v_merge"]:
                continue
            for row_offset in range(cell["row_span"]):
                for column_offset in range(cell["grid_span"]):
                    target_row = row_index + row_offset
                    target_column = column_index + column_offset
                    if target_row >= len(rows) or target_column >= len(rows[target_row]):
                        continue
                    continuation = rows[target_row][target_column]
                    if row_offset:
                        continuation["v_merge"] = True
                        continuation["merged"] = True
                    if column_offset:
                        continuation["h_merge"] = True
                        continuation["merged"] = True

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


def parse_chart(chart_xml: str | None) -> dict[str, Any]:
    """Extract basic chart metadata and cached series values from chart XML"""

    result: dict[str, Any] = {"kind": "unknown", "series": [], "title": None}
    if chart_xml is None:
        return result

    root = parse_xml(xml=chart_xml)
    result["legend"] = root.find(path="c:chart/c:legend", namespaces=NS) is not None

    title = root.find(path=".//c:chart/c:title", namespaces=NS)
    if title is not None:
        result["title"] = "".join(n.text or "" for n in title.findall(path=".//a:t", namespaces=NS))

    plot = root.find(path=".//c:plotArea", namespaces=NS)
    if plot is None:
        return result

    for chart in plot:
        name = local(tag=chart.tag)
        if name.endswith("Chart"):
            kind = name[:-5]
            direction = chart.find(path="c:barDir", namespaces=NS)
            if kind == "bar" and direction is not None and direction.get(key="val") == "col":
                kind = "column"

            if result["kind"] == "unknown":
                result["kind"] = kind

            labels = chart.find(path="c:dLbls/c:showVal", namespaces=NS)
            if labels is not None and labels.get(key="val", default="1") in {"1", "true"}:
                result["data_labels"] = True

            for ser in chart.findall(path="c:ser", namespaces=NS):
                series: dict[str, Any] = {"name": None, "categories": [], "values": [], "kind": kind}
                color = ser.find(path="c:spPr/a:solidFill/a:srgbClr", namespaces=NS)
                if color is None:
                    color = ser.find(path="c:spPr/a:ln/a:solidFill/a:srgbClr", namespaces=NS)

                if color is not None:
                    series["color"] = f'#{color.attrib["val"]}'

                colors = {}
                for point in ser.findall(path="c:dPt", namespaces=NS):
                    index = point.find(path="c:idx", namespaces=NS)
                    color = point.find(path="c:spPr/a:solidFill/a:srgbClr", namespaces=NS)
                    if index is not None and color is not None and index.get(key="val", default="").isdigit():
                        colors[int(index.attrib["val"])] = f'#{color.attrib["val"]}'

                if colors:
                    series["point_colors"] = colors

                tx = ser.find(path=".//c:tx//c:v", namespaces=NS)
                if tx is not None:
                    series["name"] = tx.text

                series["categories"] = [
                    (n.text or "") for n in ser.findall(path=".//c:cat//c:pt//c:v", namespaces=NS)
                ]
                for field, source in (("values", "yVal"), ("x_values", "xVal")):
                    if field == "values" and name != "scatterChart":
                        source = "val"
                    if field == "x_values" and name != "scatterChart":
                        continue
                    values: list[float | str | None] = []
                    for point in ser.findall(path=f".//c:{source}//c:pt", namespaces=NS):
                        index_text = point.get("idx")
                        index = len(values)
                        if index_text is not None:
                            try:
                                index = int(index_text)
                            except ValueError:
                                continue
                        if index < 0 or index > 100000:
                            continue
                        while len(values) <= index:
                            values.append(None)
                        value_node = point.find(path="c:v", namespaces=NS)
                        text = ""
                        if value_node is not None:
                            text = value_node.text or ""
                        if text:
                            try:
                                values[index] = float(text)
                            except ValueError:
                                values[index] = text
                    count = ser.find(path=f".//c:{source}//c:ptCount", namespaces=NS)
                    declared = attr_int(element=count, key="val", default=0)
                    if len(values) < declared <= 1048575:
                        values.extend([None] * (declared - len(values)))

                    series[field] = values
                result["series"].append(series)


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
    spans = xml_spans(xml=anchor.original_xml, namespaces=anchor.namespaces)
    group_span = spans[0]
    ranges = [span for span in spans if span.depth == 1 and span.name in {
        f"{NS['p']}}}{name}" for name in ("sp", "pic", "grpSp", "graphicFrame", "cxnSp")
    }]
    for index, span in enumerate(ranges):
        raw = anchor.original_xml[span.start:span.end]
        next_start = group_span.close_start
        if index + 1 < len(ranges):
            next_start = ranges[index + 1].start

        gap = anchor.original_xml[span.end:next_start]
        child_anchor = ByteAnchor(original_xml=raw, gap_after=gap, namespaces=span.namespaces)
        try:
            parsed = _parse_node(
                node=_fragment(xml=raw, namespaces=span.namespaces)[0],
                anchor=child_anchor,
                theme=theme,
                relations=relations,
                archive=archive,
            )
        except (ET.ParseError, ValueError, IndexError):
            parsed = Element(id=f"unparsed-{index}", type="passthrough", anchor=child_anchor)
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


def _parse_drawing(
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
                chart=parse_chart(chart_xml=chart_xml),
                chart_r_id=r_id,
            )

        return Element(
            id=identifier,
            type="passthrough",
            anchor=anchor,
            transform=_find_xfrm(node=node),
            name=name,
            descr=descr,
            kind="graphicFrame",
        )

    if kind == "cxnSp":
        identifier, name, descr = _non_visual(node=node)
        properties = node.find(path="p:spPr", namespaces=NS)
        geometry = node.find(path="p:spPr/a:prstGeom", namespaces=NS)
        preset = "straightConnector1"
        if geometry is not None:
            preset = geometry.get(key="prst", default=preset)

        connections = {}
        for endpoint, tag in (("start", "stCxn"), ("end", "endCxn")):
            binding = node.find(path=f"p:nvCxnSpPr/p:cNvCxnSpPr/a:{tag}", namespaces=NS)
            if binding is not None and "id" in binding.attrib:
                connections[endpoint] = {"element_id": binding.attrib["id"], "site": attr_int(element=binding, key="idx")}

        stroke = _parse_stroke(parent=properties, theme=theme)
        if stroke is None:
            stroke = {"fill": {"type": "solid", "color": theme.get("accent1", "#333333")}, "width": 12700}

        return Element(
            id=identifier, type="connector", anchor=anchor, transform=_find_xfrm(node=node),
            name=name, descr=descr, preset_geometry=preset, stroke=stroke, connections=connections,
        )

    return None


def _parse_node(node: ET.Element, anchor: ByteAnchor, theme: dict[str, str], relations: dict[str, str], archive: PackageArchive) -> Element | None:
    """Parse the drawing and its shared nonvisual click target"""
    drawing = _parse_drawing(node=node, anchor=anchor, theme=theme, relations=relations, archive=archive)
    if drawing is not None:
        link = node.find(path="./*/p:cNvPr/a:hlinkClick", namespaces=NS)
        if link is not None:
            drawing.hyperlink_r_id = link.get(key=qn(prefix="r", local="id"))

    return drawing


def _mapped_colors(sources: dict[str, ET.Element], theme: dict[str, str]) -> dict[str, str]:
    """Apply the closest color mapping to the theme palette"""

    mapping = None
    for level in ("slide", "layout_path", "master_path"):
        root = sources.get(level)
        if root is None:
            continue

        path = "p:clrMapOvr/a:overrideClrMapping"
        if level == "master_path":
            path = "p:clrMap"

        mapping = root.find(path=path, namespaces=NS)
        if mapping is not None:
            break

        if root.find(path="p:clrMapOvr/a:masterClrMapping", namespaces=NS) is not None:
            master = sources.get("master_path")
            if master is not None:
                mapping = master.find(path="p:clrMap", namespaces=NS)

            break

    colors = dict(theme)
    if mapping is not None:
        colors.update({name: theme[key] for name, key in mapping.attrib.items() if key in theme})

    return colors


def _background(
    archive: PackageArchive,
    sources: dict[str, ET.Element],
    paths: dict[str, str | None],
    colors: dict[str, str],
) -> dict[str, Any] | None:
    """Resolve the nearest slide background and any theme fill it references"""

    for level in ("slide", "layout_path", "master_path"):
        root = sources.get(level)
        if root is None:
            continue

        background = root.find(path="p:cSld/p:bg", namespaces=NS)
        if background is None:
            continue

        owner = paths[level]
        fill = _parse_fill(parent=background.find(path="p:bgPr", namespaces=NS), theme=colors)
        reference = background.find(path="p:bgRef", namespaces=NS)
        if reference is not None:
            index = attr_int(element=reference, key="idx")
            theme_root = sources.get("theme_path")
            if index in {0, 1000}:
                return {"type": "none"}

            if theme_root is None or index < 0:
                return None

            list_name = "fillStyleLst"
            if index > 1000:
                index -= 1000
                list_name = "bgFillStyleLst"

            styles = theme_root.find(path=f".//a:fmtScheme/a:{list_name}", namespaces=NS)
            if styles is None or index > len(styles):
                return None

            style = ET.Element("fill")
            style.append(styles[index - 1])
            placeholder_color = colour_from_node(node=reference, theme=colors)
            fill = _parse_fill(parent=style, theme={**colors, "phClr": placeholder_color})
            owner = paths["theme_path"]

        if fill and fill.get("type") == "image" and owner:
            relation = archive.read_rels(part_path=owner).get(fill.pop("rel_id"))
            if relation is not None and relation.target_mode != "External":
                fill["media_ref"] = resolve_target(base_part=owner, target=relation.target)

        return fill

    return None


def parse_slide(
    xml: str,
    path: str,
    theme: dict[str, str],
    relations: dict[str, str],
    archive: PackageArchive,
    background: dict[str, Any] | None = None,
) -> Slide:
    """Parse one slide while preserving source ranges required for round-trip serialization"""

    spans = xml_spans(xml=xml)
    tree = next((span for span in spans if span.name == f"{NS['p']}}}spTree"), None)
    if tree is None:
        return Slide(
            path=path,
            body_prefix=xml,
            body_suffix="",
            elements=[],
            background=background,
        )

    close = tree.close_start
    direct = [span for span in spans if span.depth == tree.depth + 1
              and tree.open_end <= span.start < close
              and span.name in {f"{NS['p']}}}{name}" for name in ("sp", "pic", "grpSp", "graphicFrame", "cxnSp")} ]
    if not direct:
        return Slide(
            path=path,
            body_prefix=xml[:close],
            body_suffix=xml[close:],
            elements=[],
            background=background,
        )

    elements: list[Element] = []
    for i, span in enumerate(direct):
        raw = xml[span.start:span.end]
        next_start = close
        if i + 1 < len(direct):
            next_start = direct[i + 1].start

        gap_after = xml[span.end:next_start]

        anchor = ByteAnchor(original_xml=raw, gap_after=gap_after, namespaces=span.namespaces)
        try:
            parsed = _parse_node(
                node=_fragment(xml=raw, namespaces=span.namespaces)[0],
                anchor=anchor,
                theme=theme,
                relations=relations,
                archive=archive,
            )
        except (ET.ParseError, ValueError, IndexError):
            parsed = Element(id=f"unparsed-{i}", type="passthrough", anchor=anchor)

        if parsed:
            elements.append(parsed)

    return Slide(
        path=path,
        body_prefix=xml[:direct[0].start],
        body_suffix=xml[close:],
        elements=elements,
        background=background,
    )


def _placeholder_transforms(xml: str | None) -> dict[tuple[str, str | None], Transform]:
    """Extract geometry declared by a layout or master placeholder"""

    if xml is None:
        return {}

    root = parse_xml(xml=xml)

    result: dict[tuple[str, str | None], Transform] = {}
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
            result.setdefault((kind, ph.get(key="idx")), transform)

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

        ph = _fragment(xml=element.anchor.original_xml, namespaces=element.anchor.namespaces).find(path=".//p:ph", namespaces=NS)
        idx = None
        if ph is not None:
            idx = ph.get(key="idx", default="0")
        inherited = layout.get((element.placeholder, idx))
        if inherited is None and idx is not None:
            inherited = next((value for (kind, number), value in layout.items() if number == idx), None)
        if inherited is None:
            inherited = layout.get((element.placeholder, None))
        master_kind = element.placeholder
        if layout_xml is not None:
            layout_shape = _placeholder_shape(root=parse_xml(xml=layout_xml), kind=element.placeholder, index=idx)
            if layout_shape is not None:
                layout_ph = layout_shape.find(path="p:nvSpPr/p:nvPr/p:ph", namespaces=NS)
                if layout_ph is not None:
                    master_kind = layout_ph.get("type", "body")
        if inherited is None:
            inherited = master.get((master_kind, idx))
        if inherited is None and idx is not None:
            inherited = next((value for (kind, number), value in master.items() if number == idx), None)
        if inherited is None:
            inherited = master.get((master_kind, None))
        if inherited:
            element.transform = replace(
                inherited,
                offset=replace(inherited.offset),
            )


def _placeholder_shape(root: ET.Element | None, kind: str, index: str | None) -> ET.Element | None:
    """Find a layout or master placeholder by index and then by type"""

    if root is None:
        return None

    candidates: list[tuple[ET.Element, str, str | None]] = []
    for shape in root.findall(path=".//p:sp", namespaces=NS):
        ph = shape.find(path="p:nvSpPr/p:nvPr/p:ph", namespaces=NS)
        if ph is not None:
            candidates.append((shape, ph.get("type", "body"), ph.get("idx", "0")))

    if index is not None:
        for shape, _shape_kind, shape_index in candidates:
            if shape_index == index:
                return shape

    for shape, shape_kind, _shape_index in candidates:
        if shape_kind == kind:
            return shape

    return None


def _merge_properties(target: ET.Element, source: ET.Element | None) -> None:
    """Merge inherited DrawingML attributes and child properties"""

    if source is None:
        return

    target.attrib.update(source.attrib)
    for child in source:
        for previous in list(target):
            if previous.tag == child.tag:
                target.remove(previous)
        target.append(deepcopy(child))


def _inherit_text(slide: Slide, layout_xml: str | None, master_xml: str | None, theme: dict[str, str]) -> None:
    """Resolve paragraph and run defaults through placeholder and list styles"""

    layout = None
    master = None
    if layout_xml is not None:
        layout = parse_xml(xml=layout_xml)
    if master_xml is not None:
        master = parse_xml(xml=master_xml)

    def apply(element: Element) -> None:
        """Apply inherited formatting to a shape and its nested children"""

        for child in element.children:
            apply(element=child)

        if element.text is None or not element.anchor.original_xml:
            return

        shape = _fragment(xml=element.anchor.original_xml, namespaces=element.anchor.namespaces)[0]
        body = shape.find(path="p:txBody", namespaces=NS)
        if body is None:
            return

        layout_shape = None
        master_shape = None
        master_style = None
        if element.placeholder:
            ph = shape.find(path="p:nvSpPr/p:nvPr/p:ph", namespaces=NS)
            index = None
            if ph is not None:
                index = ph.get("idx", "0")
            layout_shape = _placeholder_shape(root=layout, kind=element.placeholder, index=index)
            kind = element.placeholder
            if layout_shape is not None:
                layout_ph = layout_shape.find(path="p:nvSpPr/p:nvPr/p:ph", namespaces=NS)
                if layout_ph is not None:
                    kind = layout_ph.get("type", "body")
            master_shape = _placeholder_shape(root=master, kind=kind, index=None)
            if master is not None:
                style_name = "otherStyle"
                if kind in {"title", "ctrTitle"}:
                    style_name = "titleStyle"
                elif kind in {"body", "obj", "subTitle"}:
                    style_name = "bodyStyle"
                master_style = master.find(path=f"p:txStyles/p:{style_name}", namespaces=NS)

        style_ref = shape.find(path="p:style/a:fontRef", namespaces=NS)
        style_font = None
        if style_ref is not None:
            font_index = style_ref.get("idx")
            if font_index == "major":
                style_font = theme.get("+mj-lt")
            elif font_index == "minor":
                style_font = theme.get("+mn-lt")

        raw_paragraphs = body.findall(path="a:p", namespaces=NS)
        for paragraph, raw_paragraph in zip(element.text.paragraphs, raw_paragraphs, strict=False):
            level = paragraph.level or 0
            paragraph_defaults = ET.Element(qn(prefix="a", local="pPr"))
            run_defaults = ET.Element(qn(prefix="a", local="rPr"))
            sources: list[ET.Element] = []
            if master_style is not None:
                sources.append(master_style)
            for inherited in (master_shape, layout_shape, shape):
                if inherited is not None:
                    style = inherited.find(path="p:txBody/a:lstStyle", namespaces=NS)
                    if style is not None:
                        sources.append(style)
                    if inherited is not shape:
                        inherited_ppr = inherited.find(path="p:txBody/a:p/a:pPr", namespaces=NS)
                        if inherited_ppr is not None:
                            sources.append(inherited_ppr)
            for source in sources:
                if local(tag=source.tag) == "pPr":
                    levels = [source]
                else:
                    levels = [source.find(path="a:defPPr", namespaces=NS), source.find(path=f"a:lvl{level + 1}pPr", namespaces=NS)]
                for level_properties in levels:
                    _merge_properties(target=paragraph_defaults, source=level_properties)
                    if level_properties is not None:
                        _merge_properties(target=run_defaults, source=level_properties.find(path="a:defRPr", namespaces=NS))

            ppr = raw_paragraph.find(path="a:pPr", namespaces=NS)
            if ppr is not None:
                _merge_properties(target=run_defaults, source=ppr.find(path="a:defRPr", namespaces=NS))

            fake_paragraph = ET.Element(qn(prefix="a", local="p"))
            fake_paragraph.append(paragraph_defaults)
            defaults = _parse_paragraph(node=fake_paragraph, theme=theme)
            for key in ("align", "level", "line_height", "line_exact", "space_before", "space_after", "mar_l", "indent", "bullet"):
                if getattr(paragraph, key) is None:
                    setattr(paragraph, key, getattr(defaults, key))

            fake_run = ET.Element(qn(prefix="a", local="r"))
            fake_run.append(run_defaults)
            default_run = _parse_run(node=fake_run, theme=theme)
            for run in paragraph.runs:
                for key in ("bold", "italic", "underline", "strike", "font_size", "font_family", "color", "baseline", "letter_spacing"):
                    if getattr(run, key) is None:
                        setattr(run, key, getattr(default_run, key))
                if run.font_family is None:
                    run.font_family = style_font

    for element in slide.elements:
        apply(element=element)


def _internal_targets(archive: PackageArchive, path: str) -> dict[str, str]:
    """Resolve embedded part paths without following external relationships"""

    return {
        relation.id: resolve_target(base_part=path, target=relation.target)
        for relation in archive.read_rels(part_path=path).values()
        if relation.target_mode != "External"
    }


def _inherited_drawings(
    archive: PackageArchive,
    sources: dict[str, ET.Element],
    paths: dict[str, str | None],
    inherited: dict[str, str],
    colors: dict[str, str],
) -> list[tuple[str, list[Element]]]:
    """Collect visible decorative drawings without adding them to editable slide elements"""

    drawings = []
    slide_root = sources["slide"]
    layout_root = sources.get("layout_path")
    if slide_root.get("showMasterSp") in {"0", "false", "off"}:
        return drawings

    for level in ("master_path", "layout_path"):
        part_path = paths.get(level)
        if part_path is None or level not in inherited:
            continue

        if level == "master_path" and layout_root is not None and layout_root.get("showMasterSp") in {"0", "false", "off"}:
            continue

        source = parse_slide(
            xml=inherited[level], path=part_path, theme=colors,
            relations=_internal_targets(archive=archive, path=part_path), archive=archive,
        )
        elements = []
        for element in source.elements:
            node = _fragment(xml=element.anchor.original_xml, namespaces=element.anchor.namespaces)[0]
            if node.find(path="./*/p:nvPr/p:ph", namespaces=NS) is None:
                elements.append(element)

        if elements:
            drawings.append((part_path, elements))

    return drawings


def parse_slide_part(archive: PackageArchive, path: str) -> tuple[Slide, dict[str, str]]:
    """Parse a slide part with the context of its layout, master, theme, and relationships"""

    xml = archive.read_text(path=path)
    if xml is None:
        raise ValueError(f"{path} is missing")

    paths = {"slide": path, **archive.resolve_slide_chain(slide_path=path)}
    inherited = {}
    slide_markup = xml.lstrip("\ufeff \t\r\n")
    if slide_markup.startswith("<?xml "):
        slide_markup = slide_markup.partition("?>")[2]

    sources = {"slide": _fragment(xml=slide_markup)[0]}
    for level in ("layout_path", "master_path", "theme_path"):
        part_path = paths.get(level)
        if part_path is None:
            continue

        part_xml = archive.read_text(path=part_path)
        if part_xml is not None:
            inherited[level] = part_xml
            sources[level] = parse_xml(xml=part_xml)

    theme = parse_theme(xml=inherited.get("theme_path"))
    colors = _mapped_colors(sources=sources, theme=theme)
    slide = parse_slide(
        xml=xml,
        path=path,
        theme=colors,
        relations=_internal_targets(archive=archive, path=path),
        archive=archive,
        background=_background(archive=archive, sources=sources, paths=paths, colors=colors),
    )
    root = sources["slide"]
    slide.hidden = root.get("show") in {"0", "false", "off"}
    common = root.find("p:cSld", NS)
    if common is not None:
        slide.name = common.get("name")

    transition = root.find("p:transition", NS)
    if transition is not None:
        effect = next(iter(transition), None)
        if effect is not None and local(tag=effect.tag) not in {"sndAc", "extLst"}:
            slide.transition = {"effect": local(tag=effect.tag), "speed": transition.get("spd", "fast")}
            if "dir" in effect.attrib:
                slide.transition["direction"] = effect.attrib["dir"]

    layout_xml = inherited.get("layout_path")
    master_xml = inherited.get("master_path")
    _apply_placeholder_geometry(slide=slide, layout_xml=layout_xml, master_xml=master_xml)
    _inherit_text(slide=slide, layout_xml=layout_xml, master_xml=master_xml, theme=colors)
    slide.inherited_drawings = _inherited_drawings(archive=archive, sources=sources, paths=paths, inherited=inherited, colors=colors)
    return slide, theme


def parse_deck(archive: PackageArchive) -> Deck:
    """Parse presentation metadata and slides in presentation order"""

    size, paths = archive.read_presentation()
    theme: dict[str, str] = {}
    slides: list[Slide] = []
    for path in paths:
        slide, slide_theme = parse_slide_part(archive=archive, path=path)
        if not slides:
            theme = slide_theme

        slides.append(slide)

    return Deck(
        slides=slides,
        size=size,
        theme=theme,
    )
