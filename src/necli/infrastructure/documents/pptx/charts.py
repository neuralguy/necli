from collections.abc import Iterable
from io import BytesIO
from math import isfinite
from xml.etree import ElementTree as ET

from necli.infrastructure.documents.pptx.archive import (
    PackageArchive,
    Relationship,
    relative_target,
    resolve_target,
)
from necli.infrastructure.documents.pptx.constants import A_NS, C_NS, NS, R_NS
from necli.infrastructure.documents.pptx.xmlutil import local, parse_xml, qn, xml_escape_text

CHART_TYPES = {"column": "barChart", "bar": "barChart", "line": "lineChart", "area": "areaChart", "pie": "pieChart", "doughnut": "doughnutChart"}
CHART_PALETTE = ("4472C4", "C65319", "28816B", "7030A0", "C18913", "4F596C")


def _data(categories: list[str], series: list[dict]) -> bytes:
    """Create the embedded workbook and reject data that cannot round-trip as entered"""
    if any(len(item["values"]) != len(categories) for item in series):
        raise ValueError("each chart series must have one value per category")

    if len(series) > 16383 or len(categories) > 1048575:
        raise ValueError("chart data exceeds worksheet dimensions")

    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append([None, *(item["name"] for item in series)])
    for category, values in zip(categories, zip(*(item["values"] for item in series), strict=True), strict=True):
        if any(value is not None and not isfinite(value) for value in values):
            raise ValueError("chart values must be finite numbers or null")

        sheet.append([category, *values])

    for row in sheet.iter_rows():
        for cell in row:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    buffer = BytesIO()
    workbook.save(filename=buffer)
    return buffer.getvalue()


def _reference(field: str, formula: str, values: Iterable[str | float | int | None]) -> str:
    """Serialize a formula and its text or numeric cache"""
    kind = "str"
    format_code = ""
    if field == "val":
        kind = "num"
        format_code = "<c:formatCode>General</c:formatCode>"

    points = list(values)
    cache = "".join(f'<c:pt idx="{index}"><c:v>{xml_escape_text(value=str(value))}</c:v></c:pt>' for index, value in enumerate(points) if value is not None)
    return f'<c:{field}><c:{kind}Ref><c:f>{formula}</c:f><c:{kind}Cache>{format_code}<c:ptCount val="{len(points)}"/>{cache}</c:{kind}Cache></c:{kind}Ref></c:{field}>'


def _series_data(index: int, categories: list[str], series: dict) -> tuple[str, str, str]:
    """Build series name, category labels and values using the workbook grid"""
    from openpyxl.utils import get_column_letter

    column = get_column_letter(col_idx=index + 2)
    last = len(categories) + 1
    return (
        _reference(field="tx", formula=f"Data!${column}$1", values=[series["name"]]),
        _reference(field="cat", formula=f"Data!$A$2:$A${last}", values=categories),
        _reference(field="val", formula=f"Data!${column}$2:${column}${last}", values=series["values"]),
    )


def _axes_xml(kind: str) -> str:
    """Define the category and value axes in their native orientations"""
    category, value = "b", "l"
    if kind == "bar":
        category, value = "l", "b"

    return (
        f'<c:catAx><c:axId val="1"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:axPos val="{category}"/>'
        '<c:tickLblPos val="nextTo"/><c:crossAx val="2"/><c:crosses val="autoZero"/><c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/></c:catAx>'
        f'<c:valAx><c:axId val="2"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:axPos val="{value}"/>'
        '<c:majorGridlines/><c:numFmt formatCode="General" sourceLinked="1"/><c:tickLblPos val="nextTo"/>'
        '<c:crossAx val="1"/><c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx>'
    )


def _write_data(archive: PackageArchive, path: str, root: ET.Element, data: bytes) -> None:
    """Write the chart and its embedded editable data, isolating shared workbooks"""
    source = root.find(path="c:externalData", namespaces=NS)
    relationships = archive.read_rels(part_path=path)
    relationship = None
    workbook_path = None
    if source is not None:
        relationship = relationships.get(source.get(key=qn(prefix="r", local="id")))
        if relationship is not None and relationship.target_mode != "External" and relationship.type.endswith("/package"):
            workbook_path = resolve_target(base_part=path, target=relationship.target)

    if workbook_path is not None:
        for other in archive.entries:
            if other != path and other.startswith("ppt/charts/") and "/_rels/" not in other:
                if archive.related_part(part_path=other, kind="package") == workbook_path:
                    workbook_path = None
                    break

    if workbook_path is None or not workbook_path.lower().endswith(".xlsx"):
        workbook_path = archive.next_part(stem="ppt/embeddings/Workbook", extension="xlsx")
        archive.set_content_type(part_path=workbook_path, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    if relationship is not None:
        relation = Relationship(id=relationship.id, type=f"{R_NS}/package", target=relative_target(base_part=path, target_part=workbook_path))
        if relation != relationship:
            relationships[relation.id] = relation
            archive.write_rels(part_path=path, relationships=relationships)
    else:
        relation = archive.relate(part_path=path, kind="package", target=workbook_path)

    if source is None:
        source = ET.Element(qn(prefix="c", local="externalData"))
        following = {"printSettings", "userShapes", "extLst"}
        position = next((index for index, child in enumerate(root) if local(tag=child.tag) in following), len(root))
        root.insert(position, source)
        ET.SubElement(source, qn(prefix="c", local="autoUpdate"), {"val": "0"})

    source.set(qn(prefix="r", local="id"), relation.id)
    archive.entries[workbook_path] = data
    archive.write_text(path=path, content=ET.tostring(element=root, encoding="unicode"))


def _series_style(kind: str, index: int, category_count: int, series: dict, point_colors: list[str]) -> str:
    """Set native line or fill colors explicitly instead of relying on viewer defaults"""
    color = series.get("color", CHART_PALETTE[index % len(CHART_PALETTE)]).removeprefix("#")
    paint = f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
    if kind == "line":
        return f'<c:spPr><a:ln w="38100">{paint}</a:ln></c:spPr><c:marker><c:symbol val="none"/></c:marker>'

    if kind in {"column", "bar", "area"}:
        return f'<c:spPr>{paint}</c:spPr>'

    return "".join(
        f'<c:dPt><c:idx val="{point}"/><c:spPr><a:solidFill><a:srgbClr val="{color.removeprefix("#")}"/></a:solidFill></c:spPr></c:dPt>'
        for point, color in enumerate(point_colors or [CHART_PALETTE[i % len(CHART_PALETTE)] for i in range(category_count)])
    )


def create_chart(
    archive: PackageArchive, kind: str, categories: list[str], series: list[dict], title: str | None,
    point_colors: list[str] | None = None, legend: bool = True, data_labels: bool = False,
) -> str:
    """Create a native chart and its embedded workbook and return the chart part path"""
    if kind in {"pie", "doughnut"} and len(series) != 1:
        raise ValueError(f"{kind} charts require exactly one series")

    if point_colors is not None and (kind not in {"pie", "doughnut"} or len(point_colors) != len(categories)):
        raise ValueError("point_colors requires one color per pie or doughnut category")

    data = _data(categories=categories, series=series)
    title_xml = ""
    if title is not None:
        title_xml = f'<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{xml_escape_text(value=title)}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'

    options = '<c:varyColors val="1"/>'
    after = ""
    axes = ""
    if kind in {"column", "bar", "line", "area"}:
        options = '<c:grouping val="standard"/>'
        if kind in {"column", "bar"}:
            direction = {"column": "col", "bar": "bar"}[kind]
            options = f'<c:barDir val="{direction}"/><c:grouping val="clustered"/>'

        after = '<c:axId val="1"/><c:axId val="2"/>'
        if kind == "line":
            after = f'<c:marker val="0"/><c:smooth val="0"/>{after}'

        axes = _axes_xml(kind=kind)
    elif kind == "doughnut":
        after = '<c:holeSize val="50"/>'

    series_xml = []
    for index, item in enumerate(series):
        name, labels, numbers = _series_data(index=index, categories=categories, series=item)
        style = _series_style(kind=kind, index=index, category_count=len(categories), series=item, point_colors=point_colors or [])
        smooth = ""
        if kind == "line":
            smooth = '<c:smooth val="0"/>'

        series_xml.append(f'<c:ser><c:idx val="{index}"/><c:order val="{index}"/>{name}{style}{labels}{numbers}{smooth}</c:ser>')

    labels_xml = ""
    if data_labels:
        labels_xml = '<c:dLbls><c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/><c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'

    legend_xml = ""
    if legend:
        legend_xml = '<c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend>'

    chart_tag = CHART_TYPES[kind]
    root = parse_xml(xml=(
        f'<c:chartSpace xmlns:a="{A_NS}" xmlns:c="{C_NS}" xmlns:r="{R_NS}"><c:chart>{title_xml}<c:plotArea><c:layout/>'
        f'<c:{chart_tag}>{options}{"".join(series_xml)}{labels_xml}{after}</c:{chart_tag}>{axes}</c:plotArea>'
        f'{legend_xml}<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart></c:chartSpace>'
    ))
    path = archive.next_part(stem="ppt/charts/chart", extension="xml")
    archive.set_content_type(part_path=path, content_type="application/vnd.openxmlformats-officedocument.drawingml.chart+xml")
    _write_data(archive=archive, path=path, root=root, data=data)
    return path


def update_chart(archive: PackageArchive, slide_path: str, rel_id: str, categories: list[str], series: list[dict]) -> str:
    """Update a supported chart without losing formatting or changing other copies"""
    relation = archive.read_rels(part_path=slide_path)[rel_id]
    path = resolve_target(base_part=slide_path, target=relation.target)
    xml = archive.read_text(path=path)
    if xml is None:
        raise ValueError("chart part is missing")

    root = parse_xml(xml=xml)
    plots = root.findall(path="c:chart/c:plotArea/*", namespaces=NS)
    chart_types = [plot for plot in plots if local(tag=plot.tag).endswith("Chart")]
    if len(chart_types) != 1 or local(tag=chart_types[0].tag) not in CHART_TYPES.values():
        raise ValueError("data editing requires a single column, bar, line, area, pie or doughnut chart")

    chart = chart_types[0]
    existing = chart.findall(path="c:ser", namespaces=NS)
    kind = local(tag=chart.tag).removesuffix("Chart")
    bar_direction = chart.find(path="c:barDir", namespaces=NS)
    if kind == "bar" and bar_direction is not None and bar_direction.get("val") == "col":
        kind = "column"

    if kind in {"pie", "doughnut"} and len(series) != 1:
        raise ValueError(f"{kind} charts require exactly one series")

    fields = {qn(prefix="c", local=name) for name in ("tx", "cat", "val")}
    stale_formulas = {formula for item in existing for child in item if child.tag in fields for formula in child.iter(tag=qn(prefix="c", local="f"))}
    if set(root.iter(tag=qn(prefix="c", local="f"))) - stale_formulas:
        raise ValueError("chart contains additional workbook formulas that cannot be updated safely")

    data = _data(categories=categories, series=series)
    for index, (item, values) in enumerate(zip(existing, series, strict=False)):
        fragments = _series_data(index=index, categories=categories, series=values)
        updates = {node.tag: node for node in parse_xml(xml=f'<root xmlns:c="{C_NS}">{"".join(fragments)}</root>')}
        if not fields <= {child.tag for child in item}:
            raise ValueError("chart series is missing a name, category or value data source")

        for position, child in enumerate(list(item)):
            if child.tag in updates:
                item.remove(child)
                item.insert(position, updates[child.tag])

    if len(existing) < len(series):
        following = {"dLbls", "gapWidth", "overlap", "serLines", "dropLines", "hiLowLines", "upDownBars", "marker", "smooth", "axId", "extLst"}
        position = next((index for index, child in enumerate(chart) if local(tag=child.tag) in following), len(chart))
        next_index = len(existing)
        for item in existing:
            for field in ("idx", "order"):
                current = item.find(path=f"c:{field}", namespaces=NS)
                if current is not None:
                    next_index = max(next_index, int(current.get("val", "0")) + 1)

        for index in range(len(existing), len(series)):
            item = series[index]
            name, labels, numbers = _series_data(index=index, categories=categories, series=item)
            style = _series_style(kind=kind, index=index, category_count=len(categories), series=item, point_colors=[])
            chart.insert(position, parse_xml(xml=f'<c:ser xmlns:c="{C_NS}" xmlns:a="{A_NS}"><c:idx val="{next_index}"/><c:order val="{next_index}"/>{name}{style}{labels}{numbers}</c:ser>'))
            position += 1
            next_index += 1

    for item in existing[len(series):]:
        chart.remove(item)

    for other in archive.entries:
        if other == slide_path or not other.startswith("ppt/slides/") or "/_rels/" in other or not other.endswith(".xml"):
            continue

        if any(r.target_mode != "External" and resolve_target(base_part=other, target=r.target) == path for r in archive.read_rels(part_path=other).values()):
            copy_path = archive.next_part(stem="ppt/charts/chart", extension="xml")
            archive.set_content_type(part_path=copy_path, content_type="application/vnd.openxmlformats-officedocument.drawingml.chart+xml")
            archive.write_rels(part_path=copy_path, relationships=archive.read_rels(part_path=path))
            path = copy_path
            break

    relation = archive.relate(part_path=slide_path, kind="chart", target=path)
    _write_data(archive=archive, path=path, root=root, data=data)
    return relation.id
