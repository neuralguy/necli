from necli.infrastructure.documents.docx.xml_utils import (
    attrs_of,
    children_of,
    escape_xml_attr,
    escape_xml_text,
    find_child,
    name_of,
    text_of,
)


def value(node: dict, tag: str) -> str | None:
    """Read an explicitly set chart property"""
    return attrs_of(find_child(node=node, name=f"c:{tag}") or {}).get("val")


def rich_text(node: dict) -> str:
    """Extract the visible text of a DrawingML title"""
    if name_of(node=node) == "a:t":
        return text_of(node=node)

    return "".join(rich_text(node=child) for child in children_of(node=node))


def title_xml(text: str) -> str:
    """Write a chart or axis title as editable text"""
    return (
        '<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r>'
        f'<a:t>{escape_xml_text(text=text)}</a:t></a:r></a:p></c:rich></c:tx>'
        '<c:layout/><c:overlay val="0"/></c:title>'
    )


def shape_xml(color: str, *, key: str = "spPr", outline: bool = True, line_width: float | None = None) -> str:
    """Write the series or data point fill and optional line"""
    fill = f'<a:solidFill><a:srgbClr val="{escape_xml_attr(text=color)}"/></a:solidFill>'
    line = ""

    if outline:
        width = ""

        if line_width is not None:
            width = f' w="{round(line_width * 12700)}"'

        line = f'<a:ln{width}>{fill}</a:ln>'

    return f'<c:{key}>{fill}{line}</c:{key}>'


def marker_xml(marker: dict) -> str:
    """Write a marker symbol and optional size and color"""
    symbol = marker.get("symbol", "circle")
    size = ""
    shape = ""

    if "size" in marker:
        size = f'<c:size val="{marker["size"]}"/>'

    if "color" in marker:
        shape = shape_xml(color=marker["color"])

    return f'<c:marker><c:symbol val="{symbol}"/>{size}{shape}</c:marker>'


def legend_xml(legend: dict | bool) -> str:
    """Write the legend unless it is hidden"""
    if legend is False:
        return ""

    if legend is True:
        legend = {}

    position = {"top": "t", "bottom": "b", "left": "l", "right": "r", "topRight": "tr"}[legend.get("position", "bottom")]
    return f'<c:legend><c:legendPos val="{position}"/><c:overlay val="{int(legend.get("overlay", False))}"/></c:legend>'


def labels_xml(labels: dict) -> str:
    """Write plot-wide visibility, position and number formatting for labels"""
    parts = []

    if "numberFormat" in labels:
        parts.append(f'<c:numFmt formatCode="{escape_xml_attr(text=labels["numberFormat"])}" sourceLinked="0"/>')

    if "position" in labels:
        positions = dict(center="ctr", insideEnd="inEnd", insideBase="inBase", outsideEnd="outEnd", bestFit="bestFit", top="t", bottom="b", left="l", right="r")
        parts.append(f'<c:dLblPos val="{positions[labels["position"]]}"/>')

    for key, tag in (("value", "showVal"), ("category", "showCatName"), ("series", "showSerName"), ("percent", "showPercent")):
        parts.append(f'<c:{tag} val="{int(labels.get(key, False))}"/>')

    return f'<c:dLbls>{"".join(parts)}</c:dLbls>'


def axis_xml(*, axis_id: int, cross_id: int, numeric: bool, position: str, spec: dict, secondary: bool = False, hidden: bool = False) -> str:
    """Write a value or category axis with its own scale and display settings"""
    scale = ['<c:orientation val="minMax"/>']

    for key in ("max", "min"):
        if key in spec:
            scale.append(f'<c:{key} val="{spec[key]}"/>')

    grid = ""

    if spec.get("gridlines"):
        grid = '<c:majorGridlines/>'

    title = ""

    if spec.get("title"):
        title = title_xml(text=spec["title"])

    number_format = ""

    if "numberFormat" in spec:
        number_format = f'<c:numFmt formatCode="{escape_xml_attr(text=spec["numberFormat"])}" sourceLinked="0"/>'

    crossing = "autoZero"

    if secondary:
        crossing = "max"

    tail = ""
    tag = "catAx"

    if numeric:
        tag = "valAx"
        tail = '<c:crossBetween val="between"/>'

        if "majorUnit" in spec:
            tail += f'<c:majorUnit val="{spec["majorUnit"]}"/>'
    else:
        tail = '<c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/>'

    return (
        f'<c:{tag}><c:axId val="{axis_id}"/><c:scaling>{"".join(scale)}</c:scaling>'
        f'<c:delete val="{int(hidden)}"/><c:axPos val="{position}"/>{grid}{title}{number_format}'
        f'<c:tickLblPos val="nextTo"/><c:crossAx val="{cross_id}"/><c:crosses val="{crossing}"/>{tail}</c:{tag}>'
    )


def _color(node: dict, *, line: bool = False) -> str | None:
    """Read a direct RGB color without resolving theme aliases"""
    shape = find_child(node=node, name="c:spPr") or {}

    if line:
        shape = find_child(node=shape, name="a:ln") or {}

    fill = find_child(node=shape, name="a:solidFill") or {}
    return attrs_of(find_child(node=fill, name="a:srgbClr") or {}).get("val")


def _numeric(value: str | None) -> float | None:
    """Read the numeric properties of a chart authored by an Office editor"""
    if value is not None:
        try:
            return float(value)
        except ValueError:
            return None

    return None


def series_format(node: dict) -> dict:
    """Read modeled line, fill and marker properties from a series"""
    properties = {}
    color = _color(node=node) or _color(node=node, line=True)

    if color:
        properties["color"] = color

    shape = find_child(node=node, name="c:spPr") or {}
    width = _numeric(value=attrs_of(find_child(node=shape, name="a:ln") or {}).get("w"))

    if width is not None:
        properties["lineWidth"] = width / 12700

    marker = find_child(node=node, name="c:marker")

    if marker is not None:
        spec = {}
        symbol = value(node=marker, tag="symbol")
        size = _numeric(value=value(node=marker, tag="size"))
        color = _color(node=marker)

        if symbol is not None:
            spec["symbol"] = symbol

        if size is not None:
            spec["size"] = int(size)

        if color:
            spec["color"] = color

        properties["marker"] = spec

    colors = {}

    for point in children_of(node=node):
        if name_of(node=point) == "c:dPt":
            index = value(node=point, tag="idx")
            color = _color(node=point)

            if index is not None and color:
                colors[index] = color

    if colors:
        properties["pointColors"] = colors

    return properties


def display_format(*, chart: dict, plot: dict, plot_area: dict) -> dict:
    """Read explicitly modeled chart and axis display preferences"""
    legend = find_child(node=chart, name="c:legend")
    result = {"legend": False}

    if legend is not None:
        positions = dict(t="top", b="bottom", l="left", r="right", tr="topRight")
        result["legend"] = {
            "position": positions.get(value(node=legend, tag="legendPos"), "bottom"),
            "overlay": value(node=legend, tag="overlay") in ("1", "true"),
        }

    blanks = value(node=chart, tag="dispBlanksAs")

    if blanks:
        result["blanks"] = blanks

    labels = find_child(node=plot, name="c:dLbls")

    if labels is not None:
        result["labels"] = label_format(labels=labels)

    bar_dir = value(node=plot, tag="barDir")

    if bar_dir:
        result["direction"] = {"bar": "horizontal", "col": "vertical"}.get(bar_dir, bar_dir)

    for key, tag in (("grouping", "grouping"), ("scatterStyle", "scatterStyle")):
        setting = value(node=plot, tag=tag)

        if setting:
            result[key] = setting

    for key, tag in (("holeSize", "holeSize"), ("firstSliceAngle", "firstSliceAng")):
        setting = _numeric(value=value(node=plot, tag=tag))

        if setting is not None:
            result[key] = int(setting)

    axes = {}
    primary = [attrs_of(node=node).get("val") for node in children_of(node=plot) if name_of(node=node) == "c:axId"]

    for axis in children_of(node=plot_area):
        if name_of(node=axis) not in ("c:catAx", "c:valAx", "c:dateAx"):
            continue

        position = value(node=axis, tag="axPos")
        axis_id = value(node=axis, tag="axId")
        key = "secondaryY"

        if primary and axis_id == primary[0]:
            key = "x"
        elif len(primary) > 1 and axis_id == primary[1]:
            key = "y"
        elif position in ("b", "t") or name_of(node=axis) != "c:valAx":
            continue

        properties = {"gridlines": find_child(node=axis, name="c:majorGridlines") is not None}
        title = find_child(node=axis, name="c:title")

        if title is not None:
            properties["title"] = rich_text(node=title)

        number_format = attrs_of(find_child(node=axis, name="c:numFmt") or {}).get("formatCode")

        if number_format is not None:
            properties["numberFormat"] = number_format

        scaling = find_child(node=axis, name="c:scaling") or {}

        for bound in ("min", "max", "majorUnit"):
            source = scaling

            if bound == "majorUnit":
                source = axis

            setting = _numeric(value=value(node=source, tag=bound))

            if setting is not None:
                properties[bound] = setting

        axes[key] = properties

    if axes:
        result["axes"] = axes

    return result


def label_format(*, labels: dict) -> dict:
    """Read explicitly specified data label settings"""
    spec = {}

    for key, tag in (("value", "showVal"), ("category", "showCatName"), ("series", "showSerName"), ("percent", "showPercent")):
        setting = value(node=labels, tag=tag)

        if setting is not None:
            spec[key] = setting in ("1", "true")

    position = value(node=labels, tag="dLblPos")
    positions = dict(ctr="center", inEnd="insideEnd", inBase="insideBase", outEnd="outsideEnd", bestFit="bestFit", t="top", b="bottom", l="left", r="right")

    if position in positions:
        spec["position"] = positions[position]

    number_format = attrs_of(find_child(node=labels, name="c:numFmt") or {}).get("formatCode")

    if number_format is not None:
        spec["numberFormat"] = number_format

    return spec
