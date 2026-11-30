from __future__ import annotations

import base64
import io
import math
import re
import zipfile

from .scan import NAME_RE, TAG_RE
from .xml_utils import (
    attrs_of,
    children_of,
    escape_xml_attr,
    escape_xml_text,
    find_child,
    find_children,
    name_of,
    text_of,
)
from .xml_utils import parse as xml_parse

CHART_KINDS = {
    "c:barChart": "bar",
    "c:bar3DChart": "bar",
    "c:lineChart": "line",
    "c:line3DChart": "line",
    "c:pieChart": "pie",
    "c:pie3DChart": "pie",
    "c:doughnutChart": "pie",
    "c:areaChart": "area",
    "c:area3DChart": "area",
    "c:scatterChart": "scatter",
}
CHART_WORKBOOK_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/package"
)
XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
MAX_XLSX_ROWS = 1_048_576
MAX_XLSX_COLS = 16_384


def _cache_points(container):
    ref = find_child(container, "c:strRef") or find_child(container, "c:numRef")
    cache = (
        (find_child(ref, "c:strCache") or find_child(ref, "c:numCache"))
        if ref
        else (find_child(container, "c:strLit") or find_child(container, "c:numLit"))
    )
    if not cache:
        return []
    try:
        count = int(attrs_of(find_child(cache, "c:ptCount") or {}).get("val") or 0)
    except (TypeError, ValueError):
        count = 0
    count = max(0, min(count, MAX_XLSX_ROWS))
    points = {}
    for pt in find_children(cache, "c:pt"):
        try:
            idx = int(attrs_of(pt).get("idx", ""))
        except ValueError:
            continue
        if idx < 0:
            continue
        points[idx] = text_of(find_child(pt, "c:v") or {})
    length = min(MAX_XLSX_ROWS, max(count, (max(points) + 1) if points else 0))
    return [points.get(i) for i in range(length)]


def _series_name(ser):
    tx = find_child(ser, "c:tx")
    if not tx:
        return None
    lit = find_child(tx, "c:v")
    if lit:
        return text_of(lit)
    cached = _cache_points(tx)
    return cached[0] if cached else None


def _chart_title(chart):
    title = find_child(chart, "c:title")
    if not title:
        return None
    texts = []

    def walk(node):
        for c in children_of(node):
            if name_of(c) == "a:t":
                texts.append(text_of(c))
            else:
                walk(c)

    walk(title)
    return "".join(texts)


def parse_chart_part_xml(xml: str, part_path: str):
    parsed = xml_parse(xml)
    space = next((n for n in parsed if name_of(n) == "c:chartSpace"), None)
    chart = find_child(space, "c:chart") if space else None
    plot_area = find_child(chart, "c:plotArea") if chart else None
    if not chart or not plot_area:
        return None
    plots = [c for c in children_of(plot_area) if (name_of(c) or "").endswith("Chart")]
    if not plots:
        return None
    kind = CHART_KINDS.get(name_of(plots[0]) or "", "other")
    categories, series = [], []
    for plot in plots:
        plot_kind = CHART_KINDS.get(name_of(plot) or "", "other")
        for ser in find_children(plot, "c:ser"):
            val = find_child(ser, "c:val") or find_child(ser, "c:yVal")
            raw = _cache_points(val) if val else []
            values = []
            for v in raw:
                if v is None or str(v).strip() == "":
                    values.append(None)
                    continue
                try:
                    values.append(float(v))
                except ValueError:
                    values.append(None)
            cat = find_child(ser, "c:cat") or find_child(ser, "c:xVal")
            if cat and not categories:
                categories = [v or "" for v in _cache_points(cat)]
            name = _series_name(ser)
            s = {"values": values}
            if len(plots) > 1:
                s["kind"] = plot_kind
            if name is not None:
                s["name"] = name
            series.append(s)
    if not series:
        return None
    title = _chart_title(chart)
    out = {
        "partPath": part_path,
        "kind": kind,
        "categories": categories,
        "series": series,
    }
    if title is not None:
        out["title"] = title
    if kind in ("other", "scatter") or len(plots) > 1:
        out["originalXml"] = xml
    return out


def _xlsx_col(i):
    """Zero-based Excel column index -> A..XFD."""
    if not isinstance(i, int) or i < 0 or i >= MAX_XLSX_COLS:
        raise ValueError(f"Excel column index out of range: {i}")
    n = i + 1
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _col_letter(i):
    # Series start in worksheet column B (A contains categories).
    return _xlsx_col(i + 1)


# Standard Office accent palette. Explicit fills are needed: some renderers
# (e.g. LibreOffice) leave bars/slices without fill when colors are missing.
ACCENT_COLORS = ["4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5", "70AD47"]


def _series_sp_pr(i: int) -> str:
    color = ACCENT_COLORS[i % len(ACCENT_COLORS)]
    return (
        f'<c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
        f'<a:ln><a:solidFill><a:srgbClr val="{color}"/></a:solidFill></a:ln></c:spPr>'
    )


def _pie_data_points_xml(values) -> str:
    """Explicit per-slice fills for pie charts: varyColors alone is not enough
    for LibreOffice to color slices, so emit c:dPt entries per point."""
    dpts = []
    for i, v in enumerate(values):
        if v is None:
            continue
        color = ACCENT_COLORS[i % len(ACCENT_COLORS)]
        dpts.append(
            f'<c:dPt><c:idx val="{i}"/>'
            f'<c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
            f'<a:ln><a:solidFill><a:srgbClr val="{color}"/></a:solidFill></a:ln></c:spPr>'
            f"</c:dPt>"
        )
    return "".join(dpts)


def _str_cache_xml(values, f):
    return (
        f'<c:strRef><c:f>{escape_xml_text(f)}</c:f><c:strCache><c:ptCount val="{len(values)}"/>'
        + "".join(
            f'<c:pt idx="{i}"><c:v>{escape_xml_text(str(v))}</c:v></c:pt>'
            for i, v in enumerate(values) if v is not None
        )
        + "</c:strCache></c:strRef>"
    )


def _num_text(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(n):
        return None
    return str(n)


def _num_cache_xml(values, f):
    points = []
    for i, v in enumerate(values):
        text = _num_text(v)
        if text is not None:
            points.append(f'<c:pt idx="{i}"><c:v>{escape_xml_text(text)}</c:v></c:pt>')
    return (
        f"<c:numRef><c:f>{escape_xml_text(f)}</c:f><c:numCache><c:formatCode>General</c:formatCode>"
        f'<c:ptCount val="{len(values)}"/>'
        + "".join(points)
        + "</c:numCache></c:numRef>"
    )


def build_chart_part_xml(chart: dict, external_data_r_id=None) -> str:
    """Serialize a new editable chart with a visible legend or retain original XML"""
    original = chart.get("originalXml")
    if original:
        parsed = parse_chart_part_xml(original, chart.get("partPath", ""))
        if parsed is None or any(chart.get(key) != parsed.get(key) for key in ("kind", "categories", "series", "title")):
            raise ValueError("modified complex chart must be patched in place")
        if external_data_r_id is not None:
            raise ValueError("cannot replace workbook relationship on a complex chart")
        return original
    kind = chart.get("kind", "line")
    if kind not in ("bar", "line", "pie", "area"):
        raise ValueError(f"unsupported chart kind: {kind}")
    categories = list(chart.get("categories") or [])
    if len(categories) > MAX_XLSX_ROWS - 1:
        raise ValueError("too many chart categories for an XLSX worksheet")
    series = list(chart.get("series") or [])
    if len(series) > MAX_XLSX_COLS - 1:
        raise ValueError("too many chart series for an XLSX worksheet")
    if not categories:
        raise ValueError("chart categories must not be empty")
    if any(not isinstance(ser, dict) for ser in series):
        raise ValueError("chart series must contain objects")
    rows = len(categories)
    sers = []
    for i, ser in enumerate(series):
        col = _col_letter(i)
        name = ser.get("name") if isinstance(ser, dict) else None
        name = str(name) if name is not None else f"Series {i + 1}"
        values = list(ser.get("values") or [])[:rows]
        if len(values) < rows:
            values.extend([None] * (rows - len(values)))
        dpts = _pie_data_points_xml(values) if kind == "pie" else ""
        sers.append(
            f'<c:ser><c:idx val="{i}"/><c:order val="{i}"/>'
            f"<c:tx>{_str_cache_xml([name], f'Sheet1!${col}$1')}</c:tx>"
            f"{_series_sp_pr(i)}"
            f"{dpts}"
            f"<c:cat>{_str_cache_xml(categories, f'Sheet1!$A$2:$A${rows + 1}')}</c:cat>"
            f"<c:val>{_num_cache_xml(values, f'Sheet1!${col}$2:${col}${rows + 1}')}</c:val>"
            "</c:ser>"
        )
    sers_xml = "".join(sers)
    if kind == "pie":
        plot = f'<c:pieChart><c:varyColors val="1"/>{sers_xml}<c:firstSliceAng val="0"/></c:pieChart>'
    else:
        axes = (
            '<c:catAx><c:axId val="111111111"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
            '<c:delete val="0"/><c:axPos val="b"/><c:crossAx val="222222222"/></c:catAx>'
            '<c:valAx><c:axId val="222222222"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
            '<c:delete val="0"/><c:axPos val="l"/><c:crossAx val="111111111"/></c:valAx>'
        )
        if kind == "bar":
            inner = (
                f'<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/><c:varyColors val="0"/>{sers_xml}'
                '<c:axId val="111111111"/><c:axId val="222222222"/></c:barChart>'
            )
        elif kind == "area":
            inner = (
                f'<c:areaChart><c:grouping val="standard"/><c:varyColors val="0"/>{sers_xml}'
                '<c:axId val="111111111"/><c:axId val="222222222"/></c:areaChart>'
            )
        else:
            inner = (
                f'<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>{sers_xml}<c:marker val="1"/>'
                '<c:axId val="111111111"/><c:axId val="222222222"/></c:lineChart>'
            )
        plot = inner + axes
    title = (
        (
            "<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r>"
            f"<a:t>{escape_xml_text(chart['title'])}</a:t></a:r></a:p></c:rich></c:tx>"
            '<c:overlay val="0"/></c:title><c:autoTitleDeleted val="0"/>'
        )
        if chart.get("title")
        else ""
    )
    return (
        XML_DECL
        + '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<c:chart>{title}<c:plotArea><c:layout/>{plot}</c:plotArea>"
        '<c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend>'
        '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
        + (
            f'<c:externalData r:id="{escape_xml_attr(external_data_r_id)}"><c:autoUpdate val="0"/></c:externalData>'
            if external_data_r_id
            else ""
        )
        + "</c:chartSpace>"
    )


def build_chart_workbook_xlsx(categories, series) -> str:
    categories = list(categories or [])
    series = list(series or [])
    rows = len(categories)
    if not categories:
        raise ValueError("chart categories must not be empty")
    if any(not isinstance(ser, dict) for ser in series):
        raise ValueError("chart series must contain objects")
    if rows > MAX_XLSX_ROWS - 1:
        raise ValueError("too many chart categories for an XLSX worksheet")
    if len(series) > MAX_XLSX_COLS - 1:
        raise ValueError("too many chart series for an XLSX worksheet")
    strings = []

    def si(s):
        s = "" if s is None else str(s)
        if s not in strings:
            strings.append(s)
        return strings.index(s)

    header = [f'<c r="A1" t="s"><v>{si("")}</v></c>']
    for j, ser in enumerate(series):
        header.append(
            f'<c r="{_xlsx_col(j + 1)}1" t="s"><v>{si(ser.get("name", f"Series {j + 1}"))}</v></c>'
        )
    data_rows = []
    for i in range(rows):
        rn = i + 2
        cells = [f'<c r="A{rn}" t="s"><v>{si(categories[i])}</v></c>']
        for j, ser in enumerate(series):
            values = ser.get("values") or []
            v = values[i] if i < len(values) else None
            text = _num_text(v)
            if text is not None:
                cells.append(
                    f'<c r="{_xlsx_col(j + 1)}{rn}"><v>{escape_xml_text(text)}</v></c>'
                )
        data_rows.append(f'<row r="{rn}">{"".join(cells)}</row>')
    sheet = (
        XML_DECL
        + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData><row r="1">{"".join(header)}</row>{"".join(data_rows)}</sheetData></worksheet>'
    )
    sst = (
        XML_DECL
        + f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(strings)}" uniqueCount="{len(strings)}">'
        + "".join(f"<si><t>{escape_xml_text(s)}</t></si>" for s in strings)
        + "</sst>"
    )
    wb = (
        XML_DECL
        + '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        "</Relationships>"
    )
    top_rels = (
        XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    ct = (
        XML_DECL
        + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", top_rels)
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        z.writestr("xl/sharedStrings.xml", sst)
    return base64.b64encode(buf.getvalue()).decode()


def patch_chart_part_xml(xml: str, patch: dict) -> str:
    """Update chart caches without rewriting unrelated XML."""
    nodes = []
    stack = []
    for match in TAG_RE.finditer(xml):
        token = match.group()
        named = NAME_RE.match(token)
        if not named:
            continue
        name = named.group(1)
        if token.startswith("</"):
            if not stack or stack[-1]["name"] != name:
                raise ValueError("malformed chart XML")
            node = stack.pop()
            node["close"] = match.start()
            node["end"] = match.end()
        else:
            node = {"name": name, "start": match.start(), "open": match.end(), "end": match.end(), "close": match.end(), "parent": stack[-1] if stack else None, "self": token.rstrip().endswith("/>")}
            nodes.append(node)
            if not node["self"]:
                stack.append(node)
    if stack:
        raise ValueError("malformed chart XML")

    def descendants(node, name):
        return [n for n in nodes if n["name"] == name and n["start"] > node["start"] and n["end"] <= node["end"]]

    def text_edit(node, value):
        text = escape_xml_text(str(value))
        if node["self"]:
            opening = xml[node["start"]:node["open"]]
            edits.append((node["start"], node["end"], re.sub(r"/\s*>$", ">", opening) + text + f'</{node["name"]}>'))
        else:
            edits.append((node["open"], node["close"], text))

    def cache_edit(container, values, numeric):
        caches = [n for n in nodes if n["name"] in ("c:numCache", "c:strCache", "c:numLit", "c:strLit") and n["start"] > container["start"] and n["end"] <= container["end"]]
        if not caches or caches[0]["self"]:
            raise ValueError("chart cache is missing or empty")
        cache = caches[0]
        children = [n for n in nodes if n["parent"] is cache and n["name"] in ("c:pt", "c:ptCount")]
        points = [f'<c:ptCount val="{len(values)}"/>']
        for index, value in enumerate(values):
            if numeric:
                value = _num_text(value)
            if value is not None:
                points.append(f'<c:pt idx="{index}"><c:v>{escape_xml_text(str(value))}</c:v></c:pt>')
        position = cache["open"]
        if children:
            position = children[0]["start"]
        edits.append((position, position, "".join(points)))
        for child in children:
            edits.append((child["start"], child["end"], ""))

    edits = []
    if patch.get("title") is not None:
        charts = [n for n in nodes if n["name"] == "c:chart"]
        titles = [n for n in nodes if n["name"] == "c:title" and n["parent"] in charts]
        title_xml = ('<c:title xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                     '<c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>'
                     + escape_xml_text(str(patch["title"]))
                     + '</a:t></a:r></a:p></c:rich></c:tx><c:layout/></c:title>')
        if not charts:
            raise ValueError("chart has no chart element")
        if not titles:
            if charts[0]["self"]:
                raise ValueError("chart element is empty")
            edits.append((charts[0]["open"], charts[0]["open"], title_xml))
        else:
            texts = descendants(titles[0], "a:t")
            if not texts:
                title = titles[0]
                inner = title_xml[title_xml.index('>') + 1:title_xml.rfind('</c:title>')]
                if title["self"]:
                    opening = re.sub(r'/\s*>$', '>', xml[title["start"]:title["open"]])
                    if 'xmlns:a=' not in opening:
                        opening = opening[:-1] + ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    edits.append((title["start"], title["end"], opening + inner + '</c:title>'))
                else:
                    inner = inner.replace('<c:tx>', '<c:tx xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">', 1)
                    inner = inner.replace('<c:layout/>', '')
                    edits.append((title["open"], title["open"], inner))
            for i, node in enumerate(texts):
                value = ""
                if i == 0:
                    value = patch["title"]
                text_edit(node, value)
    series = [n for n in nodes if n["name"] == "c:ser" and not n["self"]]
    series_patches = patch.get("series") or []
    if len(series_patches) > len(series):
        raise ValueError("too many series patches")
    for i, ser in enumerate(series):
        sp = {}
        if i < len(series_patches):
            sp = series_patches[i] or {}
        if sp.get("name") is not None:
            tx = descendants(ser, "c:tx")
            texts = descendants(tx[0], "c:v") if tx else []
            if not texts:
                raise ValueError("series has no name cache")
            text_edit(texts[0], sp["name"])
        for field, tags, values, numeric in (("values", ("c:val", "c:yVal"), sp.get("values"), True), ("categories", ("c:cat", "c:xVal"), patch.get("categories"), False)):
            if values is None:
                continue
            containers = [n for n in nodes if n["name"] in tags and n["parent"] is ser]
            if not containers:
                raise ValueError(f"series has no {field} cache")
            cache_edit(containers[0], values, numeric)
    out = xml
    for start, end, text in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        out = out[:start] + text + out[end:]
    return out
