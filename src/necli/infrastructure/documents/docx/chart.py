from __future__ import annotations

import base64
import io
import math
import re
import zipfile
from itertools import chain

from necli.infrastructure.documents.docx.chart_format import (
    axis_xml,
    display_format,
    label_format,
    labels_xml,
    legend_xml,
    marker_xml,
    series_format,
    shape_xml,
    title_xml,
    value,
)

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
    "c:doughnutChart": "doughnut",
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
    categories = []
    indexed = []
    primary_axis_ids = {attrs_of(node).get("val") for node in find_children(plots[0], "c:axId")}

    for plot in plots:
        plot_kind = CHART_KINDS.get(name_of(plot) or "", "other")
        axis_ids = {attrs_of(node).get("val") for node in find_children(plot, "c:axId")}
        plot_labels = find_child(plot, "c:dLbls")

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
            if cat and not categories and plot_kind != "scatter":
                categories = [v or "" for v in _cache_points(cat)]
            name = _series_name(ser)
            s = {"values": values, **series_format(node=ser)}

            if plot_kind == "scatter" and cat:
                s["xValues"] = []

                for coordinate in _cache_points(cat):
                    numeric = _num_text(coordinate)

                    if numeric is not None:
                        s["xValues"].append(float(numeric))
                    else:
                        s["xValues"].append(None)

            if len(plots) > 1:
                s["kind"] = plot_kind

                if axis_ids and axis_ids.isdisjoint(primary_axis_ids):
                    s["axis"] = "secondary"

                if plot_labels is not None:
                    s["labels"] = label_format(labels=plot_labels)
            if name is not None:
                s["name"] = name
            index = value(node=ser, tag="idx")
            indexed.append((index, s))

    if indexed and all(index is not None and index.isdigit() for index, _ in indexed):
        indexed.sort(key=lambda pair: int(pair[0]))

    series = [item for _, item in indexed]

    if not series:
        return None

    title = _chart_title(chart)
    out = {
        "partPath": part_path,
        "kind": kind,
        "categories": categories,
        "series": series,
        **display_format(chart=chart, plot=plots[0], plot_area=plot_area),
    }

    if len(plots) > 1 and all(CHART_KINDS.get(name_of(plot) or "") in ("bar", "line") for plot in plots):
        out["kind"] = "combo"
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


# Standard Office accent palette. Explicit fills are needed: some renderers
# (e.g. LibreOffice) leave bars/slices without fill when colors are missing.
ACCENT_COLORS = ["4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5", "70AD47"]


def _point_colors(*, series: dict, palette: list, circular: bool) -> str:
    """Write explicit point fills, including fallback colors for circular charts"""
    explicit = series.get("pointColors", {})
    points = []

    for index, cell in enumerate(series["values"]):
        color = explicit.get(str(index))

        if color is None and circular:
            color = palette[index % len(palette)]

        if cell is not None and color is not None:
            points.append(f'<c:dPt><c:idx val="{index}"/>{shape_xml(color=color)}</c:dPt>')

    return "".join(points)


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


def chart_data_columns(*, chart: dict) -> list:
    """Validate relationships between data arrays and map them to workbook columns"""
    kind = chart.get("kind", "line")
    series = chart.get("series", [])
    categories = chart.get("categories", [])

    if kind not in ("bar", "line", "pie", "area", "doughnut", "scatter", "combo"):
        raise ValueError(f"unsupported chart kind: {kind}")

    if not series or (kind != "scatter" and not categories):
        raise ValueError("chart requires series and, except for scatter charts, categories")

    if kind == "scatter" and categories:
        raise ValueError("scatter charts use numeric xValues instead of categories")

    if kind in ("pie", "doughnut") and len(series) != 1:
        raise ValueError("pie and doughnut charts require exactly one series")

    if kind == "combo":
        if {item.get("kind") for item in series} != {"bar", "line"}:
            raise ValueError("combo charts require bar and line series")

        if chart.get("direction") == "horizontal" or not any(item.get("axis") != "secondary" for item in series):
            raise ValueError("combo charts require vertical bars and at least one primary series")

    axes = chart.get("axes", {})

    if axes and kind in ('pie', 'doughnut'):
        raise ValueError('pie and doughnut charts do not have axes')

    if 'secondaryY' in axes and not any(item.get('axis') == 'secondary' for item in series):
        raise ValueError('secondaryY requires a series on the secondary axis')

    for key, spec in axes.items():
        if key == "x" and kind != "scatter" and spec.keys() & {"min", "max", "majorUnit"}:
            raise ValueError("numeric x-axis bounds and units require a scatter chart")

        if any(_num_text(spec[field]) is None for field in ('min', 'max', 'majorUnit') if field in spec):
            raise ValueError(f'chart axis {key} must have finite bounds and step')

        if "min" in spec and "max" in spec and spec["min"] >= spec["max"]:
            raise ValueError(f"chart axis {key} min must be less than max")

    columns = []

    if kind != "scatter":
        columns.append(("", categories, False))

    for index, item in enumerate(series):
        values = item.get("values", [])
        name = item.get("name", f"Series {index + 1}")
        reference = categories

        if kind == "scatter":
            reference = item.get("xValues", [])
            columns.append((f"{name} X", reference, True))
        elif "xValues" in item:
            raise ValueError("xValues are only supported on scatter charts")

        if 'marker' in item and kind not in ('line', 'scatter') and not (kind == 'combo' and item.get('kind') == 'line'):
            raise ValueError('markers require line or scatter series')

        if item.get("axis") == "secondary" and kind != "combo":
            raise ValueError("secondary series require a combo chart")

        if not reference or len(values) != len(reference):
            raise ValueError(f"chart series {index + 1} must have as many values as {'xValues' if kind == 'scatter' else 'categories'}, using null for gaps")

        numeric = iter(values)

        if kind == 'scatter':
            numeric = chain(values, reference)

        if any(cell is not None and _num_text(cell) is None for cell in numeric):
            raise ValueError(f'chart series {index + 1} must contain finite values or null')

        if any(int(point) >= len(values) for point in item.get("pointColors", {})):
            raise ValueError(f"point color index exceeds the length of series {index + 1}")

        columns.append((name, values, True))

    if len(columns) > MAX_XLSX_COLS or max(len(values) for _, values, _ in columns) >= MAX_XLSX_ROWS:
        raise ValueError("chart data exceeds the dimensions of an XLSX worksheet")

    return columns


def _series_xml(*, kind: str, categories: list, index: int, series: dict, palette: list) -> str:
    """Write one series and its cached references to the embedded workbook"""
    values = series["values"]
    end_row = len(values) + 1
    name = series.get("name", f"Series {index + 1}")
    color = series.get("color", palette[index % len(palette)])
    col = _xlsx_col(index + 1)
    marker = ""

    if kind in ("line", "scatter") and "marker" in series:
        marker = marker_xml(marker=series["marker"])

    if kind == "scatter":
        x_col, col = _xlsx_col(2 * index), _xlsx_col(2 * index + 1)
        coordinates = (
            f'<c:xVal>{_num_cache_xml(series["xValues"], f"Sheet1!${x_col}$2:${x_col}${end_row}")}</c:xVal>'
            f'<c:yVal>{_num_cache_xml(values, f"Sheet1!${col}$2:${col}${end_row}")}</c:yVal>'
        )
    else:
        coordinates = (
            f'<c:cat>{_str_cache_xml(categories, f"Sheet1!$A$2:$A${end_row}")}</c:cat>'
            f'<c:val>{_num_cache_xml(values, f"Sheet1!${col}$2:${col}${end_row}")}</c:val>'
        )

    points = _point_colors(series=series, palette=palette, circular=kind in ("pie", "doughnut"))
    return (
        f'<c:ser><c:idx val="{index}"/><c:order val="{index}"/>'
        f'<c:tx>{_str_cache_xml([name], f"Sheet1!${col}$1")}</c:tx>'
        f'{shape_xml(color=color, line_width=series.get("lineWidth"))}{marker}{points}{coordinates}</c:ser>'
    )


def _plot_xml(*, chart: dict, kind: str, secondary: bool, series: list) -> str:
    """Write one plot group within a standalone or combination chart"""
    palette = chart.get("palette", ACCENT_COLORS)
    data = "".join(_series_xml(kind=kind, categories=chart.get("categories", []), index=i, series=item, palette=palette) for i, item in series)
    labels = series[0][1].get("labels", chart.get("labels"))
    data_labels = ""

    if labels is not None:
        data_labels = labels_xml(labels=labels)

    if kind in ("pie", "doughnut"):
        hole = ""

        if kind == "doughnut":
            hole = f'<c:holeSize val="{chart.get("holeSize", 50)}"/>'

        return f'<c:{kind}Chart><c:varyColors val="1"/>{data}{data_labels}<c:firstSliceAng val="{chart.get("firstSliceAngle", 0)}"/>{hole}</c:{kind}Chart>'

    ids = [(1, 2), (3, 4)][secondary]
    axis_refs = "".join(f'<c:axId val="{axis_id}"/>' for axis_id in ids)
    tail = ""
    grouping = chart.get("grouping", "standard")

    if kind == "bar":
        grouping = chart.get("grouping", "clustered")

        if grouping == "standard":
            grouping = "clustered"

        direction = {"horizontal": "bar", "vertical": "col"}[chart.get("direction", "vertical")]
        head = f'<c:barDir val="{direction}"/><c:grouping val="{grouping}"/>'

        if grouping in ("stacked", "percentStacked"):
            tail = '<c:overlap val="100"/>'
    elif kind == "scatter":
        head = f'<c:scatterStyle val="{chart.get("scatterStyle", "marker")}"/>'
    else:
        if grouping == "clustered":
            grouping = "standard"

        head = f'<c:grouping val="{grouping}"/>'

        if kind == "line":
            tail = '<c:marker val="1"/>'

    return f'<c:{kind}Chart>{head}<c:varyColors val="0"/>{data}{data_labels}{tail}{axis_refs}</c:{kind}Chart>'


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
    chart_data_columns(chart=chart)
    plots = {}

    for index, series in enumerate(chart["series"]):
        plot_kind = kind

        if kind == "combo":
            plot_kind = series["kind"]

        plots.setdefault((plot_kind, series.get("axis", "primary")), []).append((index, series))

    primary = [key for key in plots if key[1] == "primary"]
    plot = "".join(
        _plot_xml(chart=chart, kind=key[0], secondary=key[1] == "secondary", series=plots[key])
        for key in sorted(plots, key=lambda key: key[1] == "secondary")
    )

    if kind not in ("pie", "doughnut"):
        axes = chart.get("axes", {})
        horizontal = chart.get("direction") == "horizontal"
        x_position, y_position = "b", "l"

        if horizontal:
            x_position, y_position = "l", "b"

        if primary:
            plot += axis_xml(axis_id=1, cross_id=2, numeric=kind == "scatter", position=x_position, spec=axes.get("x", {}))
            plot += axis_xml(axis_id=2, cross_id=1, numeric=True, position=y_position, spec=axes.get("y", {}))

        if len(primary) < len(plots):
            plot += axis_xml(axis_id=3, cross_id=4, numeric=False, position="t", spec={}, hidden=True)
            plot += axis_xml(axis_id=4, cross_id=3, numeric=True, position="r", spec=axes.get("secondaryY", {}), secondary=True)

    title = '<c:autoTitleDeleted val="1"/>'

    if chart.get("title"):
        title = f'{title_xml(text=chart["title"])}<c:autoTitleDeleted val="0"/>'

    legend = legend_xml(legend=chart.get("legend", True))
    blanks = chart.get("blanks", "gap")
    return (
        XML_DECL
        + '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<c:chart>{title}<c:plotArea><c:layout/>{plot}</c:plotArea>"
        f'{legend}<c:plotVisOnly val="1"/><c:dispBlanksAs val="{blanks}"/></c:chart>'
        + (
            f'<c:externalData r:id="{escape_xml_attr(external_data_r_id)}"><c:autoUpdate val="0"/></c:externalData>'
            if external_data_r_id
            else ""
        )
        + "</c:chartSpace>"
    )


def build_chart_workbook_xlsx(categories, series, *, kind: str = "line") -> str:
    """Build the embedded workbook with the same coordinates as the chart caches"""
    columns = chart_data_columns(chart={"kind": kind, "categories": categories, "series": series})
    rows = max(len(values) for _, values, _ in columns)
    strings = {}

    def si(s):
        """Allocate a shared string index"""
        return strings.setdefault(str(s), len(strings))

    header = [f'<c r="{_xlsx_col(j)}1" t="s"><v>{si(name)}</v></c>' for j, (name, _, _) in enumerate(columns)]
    data_rows = []

    for i in range(rows):
        rn = i + 2
        cells = []

        for j, (_, values, numeric) in enumerate(columns):
            if i >= len(values) or values[i] is None:
                continue

            ref = f'{_xlsx_col(j)}{rn}'

            if numeric:
                cells.append(f'<c r="{ref}"><v>{escape_xml_text(_num_text(values[i]))}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="s"><v>{si(values[i])}</v></c>')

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
        for field, tags, values, numeric in (("values", ("c:val", "c:yVal"), sp.get("values"), True), ("categories", ("c:cat",), patch.get("categories"), False), ("xValues", ("c:xVal",), sp.get("xValues"), True)):
            if values is None:
                continue
            containers = [n for n in nodes if n["name"] in tags and n["parent"] is ser]
            if not containers:
                raise ValueError(f"series has no {field} cache")
            cache_edit(containers[0], values, numeric)

            if patch.get("resizeReferences") and len(values) != len(_cache_points(xml_parse(xml[containers[0]['start']:containers[0]['end']])[0])):
                formulas = descendants(containers[0], "c:f")

                if formulas:
                    formula = formulas[0]
                    raw = xml[formula["open"]:formula["close"]]
                    # Match an absolute one-column Excel range ending in an absolute row number
                    match = re.fullmatch(r"(.+!\$[A-Z]+\$)([1-9]\d*)(:\$[A-Z]+\$)([1-9]\d*)", raw)

                    if match is None:
                        raise ValueError("cannot resize a nonstandard chart reference")

                    prefix, first, end, _ = match.groups()
                    edits.append((formula["open"], formula["close"], f"{prefix}{first}{end}{int(first) + len(values) - 1}"))

    out = xml
    for start, end, text in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        out = out[:start] + text + out[end:]
    return out
