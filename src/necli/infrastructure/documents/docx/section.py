from __future__ import annotations

import re

from .xml_utils import escape_xml_attr

DEFAULT_SECTION = {
    "pageWidth": 11906,
    "pageHeight": 16838,
    "orientation": "portrait",
    "marginTop": 1440,
    "marginRight": 1440,
    "marginBottom": 1440,
    "marginLeft": 1440,
    "pageBorder": False,
    "columns": 1,
    "colSpace": 720,
    "headerDist": 720,
    "footerDist": 720,
}


def _int_attr(tag, name, fallback):
    m = re.search(rf'{re.escape(name)}="(-?\d+)"', tag)
    try:
        return int(m.group(1)) if m else fallback
    except ValueError:
        return fallback


def _v_align(xml):
    m = re.search(r'<w:vAlign\b[^>]*w:val="(center|both|bottom)"[^>]*>', xml)
    return m.group(1) if m else None


def _has_visible_page_border(xml):
    m = re.search(r"<w:pgBorders[^>]*/>|<w:pgBorders[\s\S]*?</w:pgBorders>", xml)
    if not m:
        return False
    sides = re.findall(r"<w:(?:top|left|bottom|right)\b[^>]*/?>", m.group(0))
    for s in sides:
        val = re.search(r'w:val="([^"]*)"', s)
        if val and val.group(1) not in ("none", "nil"):
            return True
    return False


def section_settings_from_xml(xml: str) -> dict:
    pg_sz = re.search(r"<w:pgSz[^>]*/?>", xml)
    pg_sz = pg_sz.group(0) if pg_sz else ""
    pg_mar = re.search(r"<w:pgMar[^>]*/?>", xml)
    pg_mar = pg_mar.group(0) if pg_mar else ""
    cols = re.search(r"<w:cols[^>]*/?>", xml)
    cols = cols.group(0) if cols else ""
    doc_grid = None
    dg = re.search(r"<w:docGrid[^>]*/?>", xml)
    if dg:
        tag = dg.group(0)
        t = re.search(r'w:type="([^"]+)"', tag)
        lp = re.search(r'w:linePitch="(\d+)"', tag)
        cs = re.search(r'w:charSpace="(-?\d+)"', tag)
        grid_type = t.group(1) if t else "default"
        if grid_type not in ("default", "lines", "linesAndChars", "snapToChars"):
            grid_type = "default"
        doc_grid = {"type": grid_type}
        if lp:
            doc_grid["linePitch"] = int(lp.group(1))
        if cs:
            doc_grid["charSpace"] = int(cs.group(1))
    out = {
        "pageWidth": _int_attr(pg_sz, "w:w", DEFAULT_SECTION["pageWidth"]),
        "pageHeight": _int_attr(pg_sz, "w:h", DEFAULT_SECTION["pageHeight"]),
        "orientation": "landscape" if 'w:orient="landscape"' in pg_sz else "portrait",
        "marginTop": _int_attr(pg_mar, "w:top", 1440),
        "marginRight": _int_attr(pg_mar, "w:right", 1440),
        "marginBottom": _int_attr(pg_mar, "w:bottom", 1440),
        "marginLeft": _int_attr(pg_mar, "w:left", 1440),
        "headerDist": _int_attr(pg_mar, "w:header", 720),
        "footerDist": _int_attr(pg_mar, "w:footer", 720),
        "pageBorder": _has_visible_page_border(xml),
        "gutter": _int_attr(pg_mar, "w:gutter", 0),
        "columns": _int_attr(cols, "w:num", 1),
        "colSpace": _int_attr(cols, "w:space", 720),
    }
    va = _v_align(xml)
    if va:
        out["vAlign"] = va
    if doc_grid:
        out["docGrid"] = doc_grid
    td = re.search(r'<w:textDirection[^>]*w:val="([^"]+)"', xml)
    if td and td.group(1) != "lrTb":
        out["textDirection"] = td.group(1)
    return out


def read_section_settings(parsed) -> dict:
    sect = next(
        (
            b
            for b in parsed.blocks
            if b.hidden and b.original_xml and "<w:sectPr" in b.original_xml
        ),
        None,
    )
    return section_settings_from_xml(sect.original_xml if sect else "")


def section_text_width(*, xml: str) -> int:
    """Return the available text width of an equal-width section column in twips"""
    settings = section_settings_from_xml(xml=xml)
    columns = max(1, settings['columns'])
    available = settings['pageWidth'] - settings['marginLeft'] - settings['marginRight'] - settings['gutter']
    return (available - (columns - 1) * settings['colSpace']) // columns


def apply_page_num_type(sect_pr_xml, fmt=None, start=None):
    xml = sect_pr_xml
    pattern = r"<w:pgNumType\b[^>]*(?:/>|>[\s\S]*?</w:pgNumType>)"
    if fmt is None and start is None:
        return re.sub(pattern=pattern, repl="", string=xml)
    existing = re.search(pattern=pattern, string=xml)
    tag = "<w:pgNumType/>"
    if existing:
        tag = existing.group(0)

    def set_attr(src, name, value):
        src = re.sub(rf'\s{re.escape(name)}="[^"]*"', "", src)
        if value is None:
            return src
        end = src.index(">")
        if src[end - 1] == "/":
            end -= 1
        return src[:end] + f' {name}="{escape_xml_attr(text=str(value))}"' + src[end:]

    if fmt is not None:
        tag = set_attr(tag, "w:fmt", fmt)
    if start is not None:
        try:
            start = int(start)
        except (TypeError, ValueError) as exc:
            raise ValueError("page number start must be an integer") from exc
        if start < 0:
            raise ValueError("page number start must be non-negative")
        tag = set_attr(tag, "w:start", start)
    if existing:
        return xml[: existing.start()] + tag + xml[existing.end() :]
    if re.search(r"<w:cols[\s/>]", xml):
        return re.sub(r"(<w:cols[\s/>])", tag + r"\1", xml, count=1)
    if "<w:docGrid" in xml:
        return xml.replace("<w:docGrid", tag + "<w:docGrid", 1)
    return xml.replace("</w:sectPr>", tag + "</w:sectPr>", 1)


def apply_section_settings(sect_pr_xml: str, s: dict) -> str:
    xml = (
        sect_pr_xml
        or '<w:sectPr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"></w:sectPr>'
    )
    xml = re.sub(r"(<w:sectPr\b[^>]*?)/>", r"\1></w:sectPr>", xml, count=1)
    cur = section_settings_from_xml(xml)
    cfg = {**cur, **{k: v for k, v in (s or {}).items() if v is not None}}

    def as_int(key, minimum=None):
        try:
            v = int(cfg[key])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid section setting {key}") from exc
        if minimum is not None and v < minimum:
            raise ValueError(f"section setting {key} must be >= {minimum}")
        return v

    width, height = as_int("pageWidth", 1), as_int("pageHeight", 1)
    orientation = cfg.get("orientation", "portrait")
    if orientation not in ("portrait", "landscape"):
        raise ValueError("orientation must be portrait or landscape")
    # In Word, w:orient alone does not rotate the physical page dimensions.
    # Keep dimensions consistent with the requested orientation.
    if (orientation == "landscape" and width < height) or (
        orientation == "portrait" and width > height
    ):
        width, height = height, width
    orient = ' w:orient="landscape"' if orientation == "landscape" else ""
    pg_sz = f'<w:pgSz w:w="{width}" w:h="{height}"{orient}/>'
    if re.search(r"<w:pgSz[^>]*/?>", xml):
        xml = re.sub(r"<w:pgSz[^>]*/?>", pg_sz, xml, count=1)
    else:
        xml = re.sub(r"(<w:sectPr[^>]*>)", r"\1" + pg_sz, xml, count=1)

    m = re.search(r"<w:pgMar[^>]*/>", xml)
    gutter = as_int("gutter", 0)
    pg_mar = (
        f'<w:pgMar w:top="{as_int("marginTop")}" w:right="{as_int("marginRight")}" '
        f'w:bottom="{as_int("marginBottom")}" w:left="{as_int("marginLeft")}" '
        f'w:header="{as_int("headerDist", 0)}" w:footer="{as_int("footerDist", 0)}" w:gutter="{gutter}"/>'
    )
    if m:
        xml = xml[: m.start()] + pg_mar + xml[m.end() :]
    else:
        anchor = re.search(
            r"<w:pgBorders\b|<w:lnNumType\b|<w:pgNumType\b|<w:cols\b|</w:sectPr>", xml
        )
        pos = anchor.start() if anchor else len(xml)
        xml = xml[:pos] + pg_mar + xml[pos:]
    xml = re.sub(r"<w:pgBorders[^>]*/>|<w:pgBorders[\s\S]*?</w:pgBorders>", "", xml)
    if cfg.get("pageBorder"):

        def side(n):
            return f'<w:{n} w:val="single" w:sz="4" w:space="24" w:color="auto"/>'

        borders = (
            '<w:pgBorders w:offsetFrom="page">'
            + side("top")
            + side("left")
            + side("bottom")
            + side("right")
            + "</w:pgBorders>"
        )
        xml = re.sub(r"(<w:pgMar[^>]*/>)", r"\1" + borders, xml, count=1)
    columns = as_int("columns", 1)
    col_space = as_int("colSpace", 0)
    num_attr = f' w:num="{columns}"' if columns > 1 else ""
    cm = re.search(r"<w:cols[^>]*/>|<w:cols[^>]*>[\s\S]*?</w:cols>", xml)
    if cm:
        open_tag = re.match(r"<w:cols[^>]*>", cm.group(0))
        open_tag = open_tag.group(0) if open_tag else cm.group(0)
        cur = re.search(r' w:num="(\d+)"', open_tag)
        cur = cur.group(1) if cur else "1"
        if not cm.group(0).endswith("/>") and cur == str(columns):
            tag = re.sub(r'\sw:space="-?\d+"', "", open_tag)
            tag = tag[:-1] + f' w:space="{col_space}">'
            if columns > 1 and not re.search(r'\sw:num="', tag):
                tag = tag[:-1] + f' w:num="{columns}">'
            xml = (
                xml[: cm.start()] + tag + cm.group(0)[len(open_tag) :] + xml[cm.end() :]
            )
        else:
            tag = f'<w:cols{num_attr} w:space="{col_space}"/>'
            xml = xml[: cm.start()] + tag + xml[cm.end() :]
    else:
        anchor = re.search(r"<w:(?:formProt|vAlign|noEndnote|titlePg|textDirection|bidi|rtlGutter|docGrid)\b|</w:sectPr>", xml)
        cols = f'<w:cols{num_attr} w:space="{col_space}"/>'
        if anchor:
            xml = xml[: anchor.start()] + cols + xml[anchor.start() :]

    def replace_optional(tag_name, replacement, anchors=()):
        nonlocal xml
        xml = re.sub(
            rf"<w:{tag_name}\b[^>]*/>|<w:{tag_name}\b[^>]*>[\s\S]*?</w:{tag_name}>",
            "",
            xml,
        )
        if not replacement:
            return
        for anchor_name in anchors:
            m = re.search(rf"<w:{anchor_name}\b", xml)
            if m:
                xml = xml[: m.start()] + replacement + xml[m.start() :]
                return
        xml = xml.replace("</w:sectPr>", replacement + "</w:sectPr>", 1)

    if "vAlign" in s:
        va = s.get("vAlign")
        if va is not None and va not in ("top", "center", "both", "bottom"):
            raise ValueError("invalid vAlign")
        # OOXML's default/top is represented by absence.
        replace_optional(
            "vAlign",
            None if va in (None, "top") else f'<w:vAlign w:val="{va}"/>',
            ("titlePg", "textDirection", "docGrid"),
        )
    if "textDirection" in s:
        td = s.get("textDirection")
        replace_optional(
            "textDirection",
            None
            if td in (None, "lrTb")
            else f'<w:textDirection w:val="{escape_xml_attr(str(td))}"/>',
            ("docGrid",),
        )
    if "docGrid" in s:
        dg = s.get("docGrid")
        replacement = None
        if dg:
            typ = dg.get("type", "default")
            if typ not in ("default", "lines", "linesAndChars", "snapToChars"):
                raise ValueError("invalid docGrid type")
            attrs = [] if typ == "default" else [f'w:type="{typ}"']
            if dg.get("linePitch") is not None:
                attrs.append(f'w:linePitch="{int(dg["linePitch"])}"')
            if dg.get("charSpace") is not None:
                attrs.append(f'w:charSpace="{int(dg["charSpace"])}"')
            replacement = f"<w:docGrid{' ' if attrs else ''}{' '.join(attrs)}/>"
        replace_optional("docGrid", replacement)
    return xml


def apply_section_start_type(sect_pr_xml, type_):
    if type_ not in ("nextPage", "continuous", "evenPage", "oddPage", "nextColumn"):
        raise ValueError("invalid section start type")
    xml = re.sub(r"<w:type\b[^>]*(?:/>|>[\s\S]*?</w:type>)", "", sect_pr_xml)
    if type_ == "nextPage":
        return xml
    tag = f'<w:type w:val="{type_}"/>'
    anchor = re.search(r"<w:(?:type|pgSz|pgMar|paperSrc|pgBorders|lnNumType|pgNumType|cols|formProt|vAlign|noEndnote|titlePg|textDirection|bidi|rtlGutter|docGrid)\b|</w:sectPr>", xml)
    if anchor:
        return xml[:anchor.start()] + tag + xml[anchor.start():]
    return xml
