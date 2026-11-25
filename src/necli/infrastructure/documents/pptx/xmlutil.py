from __future__ import annotations

import colorsys
import re
from collections.abc import Iterable
from dataclasses import dataclass
from html import escape
from xml.etree import ElementTree as ET
from xml.parsers import expat

from PIL import ImageColor

from necli.infrastructure.documents.pptx.constants import NS

for prefix, uri in NS.items():
    ET.register_namespace(prefix=prefix, uri=uri)


def qn(prefix: str, local: str) -> str:
    """Build a namespace-qualified XML name from a registered prefix"""

    return f"{{{NS[prefix]}}}{local}"


def local(tag: str) -> str:
    """Return the local name from a namespace-qualified XML tag"""

    return tag.rsplit("}", 1)[-1]


def _xml_characters(value: str) -> str:
    """Remove characters forbidden in XML 1.0 content."""

    return "".join(c for c in value if c in "\t\n\r" or 0x20 <= ord(c) <= 0xD7FF or 0xE000 <= ord(c) <= 0xFFFD or 0x10000 <= ord(c) <= 0x10FFFF)


def xml_escape_text(value: str) -> str:
    """Escape text for safe XML character content"""

    return escape(s=_xml_characters(value=value), quote=False)


def xml_escape_attr(value: str) -> str:
    """Escape text for safe XML attribute content"""

    return escape(s=_xml_characters(value=value), quote=True)


def parse_xml(xml: str) -> ET.Element:
    """Parse an OOXML fragment while rejecting DTD and entity declarations"""
    # Matches XML DTD or entity declarations after the opening angle bracket
    if re.search(
        pattern=r"<!\s*(?:DOCTYPE|ENTITY)\b",
        string=xml,
        flags=re.IGNORECASE,
    ):
        raise ET.ParseError("DTD and entity declarations are not allowed in OOXML")

    return ET.fromstring(text=xml.encode(encoding="utf-8"))


def attr_int(element: ET.Element | None, key: str, default: int = 0) -> int:
    """Read an integer XML attribute or return the supplied default when absent"""

    if element is None:
        return default

    try:
        return int(element.get(key=key, default=str(default)))
    except ValueError:
        return default


def attr_float(element: ET.Element | None, key: str, default: float = 0.0) -> float:
    """Read a floating-point XML attribute or return the supplied default when absent"""

    if element is None:
        return default

    try:
        return float(element.get(key=key, default=str(default)))
    except ValueError:
        return default


@dataclass(slots=True)
class XmlSpan:
    """Store source positions and namespace bindings for an XML element"""

    name: str
    start: int
    open_end: int
    close_start: int
    end: int
    depth: int
    namespaces: dict[str, str]


def xml_spans(xml: str, namespaces: dict[str, str] | None = None) -> list[XmlSpan]:
    """Locate namespace-qualified elements without rewriting their source XML"""

    bindings = dict(NS)
    if namespaces:
        bindings.update(namespaces)

    declarations = "".join(
        f' xmlns:{prefix}="{xml_escape_attr(value=uri)}"'
        for prefix, uri in bindings.items()
        if prefix and prefix != "xml"
    )
    if "" in bindings:
        declarations += f' xmlns="{xml_escape_attr(value=bindings[""])}"'

    wrapper = f"<root{declarations}>".encode()
    source = xml.encode()
    if source.lstrip().startswith(b"<?xml"):
        begin = source.index(b"<?xml")
        end = source.index(b"?>", begin) + 2
        source = source[:begin] + b" " * (end - begin) + source[end:]

    data = wrapper + source + b"</root>"
    parser = expat.ParserCreate(namespace_separator="}")
    spans: list[XmlSpan] = []
    stack: list[XmlSpan] = []
    pending: dict[str, str] = {}

    def tag_end(index: int) -> int:
        """Find the end of an XML tag while respecting quoted attributes"""

        quote = 0
        for position in range(index, len(data)):
            char = data[position]
            if quote:
                if char == quote:
                    quote = 0
            elif char in (34, 39):
                quote = char
            elif char == 62:
                return position + 1

        raise ValueError("unterminated XML tag")

    def namespace(prefix: str | None, uri: str | None) -> None:
        """Record namespace declarations entering the next element"""

        pending[prefix or ""] = uri or ""

    def start(name: str, attrs: dict[str, str]) -> None:
        """Record an opening tag and its in-scope namespace bindings"""

        inherited = dict(bindings)
        if stack:
            inherited = dict(stack[-1].namespaces)

        inherited.update(pending)
        pending.clear()
        at = parser.CurrentByteIndex
        opening_end = tag_end(index=at)
        span = XmlSpan(name=name, start=at, open_end=opening_end, close_start=0, end=0, depth=len(stack) - 1, namespaces=inherited)
        stack.append(span)
        if len(stack) > 1:
            spans.append(span)

    def finish(name: str) -> None:
        """Record the closing tag or the end of a self-closing element"""

        span = stack.pop()
        if data[span.start:span.open_end].rstrip().endswith(b"/>"):
            span.close_start = span.open_end
            span.end = span.open_end
        else:
            span.close_start = parser.CurrentByteIndex
            span.end = tag_end(index=span.close_start)

    def forbidden(*args: object) -> None:
        """Reject declarations that can define entities or external resources"""

        raise ValueError("DTD and entity declarations are not allowed in OOXML")

    parser.StartNamespaceDeclHandler = namespace
    parser.StartElementHandler = start
    parser.EndElementHandler = finish
    parser.StartDoctypeDeclHandler = forbidden
    parser.EntityDeclHandler = forbidden
    parser.Parse(data, True)
    offsets = sorted({position for span in spans for position in (span.start, span.open_end, span.close_start, span.end)})
    positions: dict[int, int] = {}
    previous = len(wrapper)
    characters = 0
    for position in offsets:
        characters += len(data[previous:position].decode())
        positions[position] = characters
        previous = position

    for span in spans:
        span.start = positions[span.start]
        span.open_end = positions[span.open_end]
        span.close_start = positions[span.close_start]
        span.end = positions[span.end]

    return spans


def tag_ranges(
    xml: str, tag_names: Iterable[str], start: int = 0, end: int | None = None
) -> list[tuple[str, int, int]]:
    """Return top-level ranges for named prefixed XML tags"""
    wanted = set(tag_names)
    limit = end
    if limit is None:
        limit = len(xml)

    result: list[tuple[str, int, int]] = []
    stack: list[tuple[str, int]] = []
    # Matches XML comments, processing instructions, CDATA blocks, and tags
    for match in re.finditer(
        pattern=r'''<!--.*?-->|<\?.*?\?>|<!\[CDATA\[.*?\]\]>|<(?:[^>"']|"[^"]*"|'[^']*')+>''',
        string=xml,
        flags=re.DOTALL,
    ):
        if match.start() < start:
            continue

        if match.start() >= limit:
            break

        token = match.group(0)
        if token.startswith(("<!--", "<?", "<!")):
            continue

        closing = token.startswith("</")
        # Matches the element name at the start of an opening or closing XML tag
        name_m = re.match(
            pattern=r"</?\s*([\w.-]+:[\w.-]+|[\w.-]+)",
            string=token,
        )
        if not name_m:
            continue

        name = name_m.group(1)
        self_closing = token.rstrip().endswith("/>")
        if closing:
            if stack:
                open_name, open_at = stack.pop()
                if open_name == name and name in wanted and not stack:
                    result.append((name, open_at, match.end()))

            continue

        if name in wanted and not stack:
            if self_closing:
                result.append((name, match.start(), match.end()))
            else:
                stack.append((name, match.start()))
        elif stack and not self_closing:
            stack.append((name, match.start()))

    return result


def colour_from_node(
    node: ET.Element | None, theme: dict[str, str], default: str = "000000"
) -> str:
    """Resolve common DrawingML colour nodes to #RRGGBB[AA]"""
    if node is None:
        return f"#{default.upper()}"

    color = None
    color_node = None
    for child in node.iter():
        name = local(tag=child.tag)
        value = child.get(key="val")
        if name == "srgbClr":
            color = value
        elif name == "sysClr":
            color = child.get(key="lastClr") or value
        elif name == "schemeClr":
            aliases = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}
            color = theme.get(value or "") or theme.get(aliases.get(value or "", ""), default)
        elif name == "prstClr" and value:
            try:
                color = "".join(f"{channel:02X}" for channel in ImageColor.getrgb(color=value.lower())[:3])
            except ValueError:
                color = default

        if color:
            color_node = child
            break

    if not color:
        return f"#{default.upper()}"

    color = color.lstrip("#")
    if not re.fullmatch(pattern=r"[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", string=color):
        color = default.lstrip("#")

    rgb = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    alpha = 1.0
    if len(color) == 8:
        alpha = int(color[6:8], 16) / 255

    for child in color_node:
        name = local(tag=child.tag)
        if name not in {"alpha", "alphaMod", "alphaOff", "lumMod", "lumOff", "tint", "shade"}:
            continue

        value = child.get(key="val", default="0")
        try:
            ratio = float(value.rstrip("%"))
            if value.endswith("%"):
                ratio /= 100
            else:
                ratio /= 100000
        except ValueError:
            continue

        if name == "alpha":
            alpha = ratio
        elif name == "alphaMod":
            alpha *= ratio
        elif name == "alphaOff":
            alpha += ratio
        elif name in {"lumMod", "lumOff"}:
            hue, lightness, saturation = colorsys.rgb_to_hls(*rgb)
            if name == "lumMod":
                lightness *= ratio
            else:
                lightness += ratio
            rgb = list(colorsys.hls_to_rgb(hue, max(0.0, min(1.0, lightness)), saturation))
        elif name == "tint":
            rgb = [channel * ratio + 1 - ratio for channel in rgb]
        elif name == "shade":
            rgb = [channel * ratio for channel in rgb]

    color = "".join(f"{round(max(0.0, min(1.0, channel)) * 255):02X}" for channel in rgb)

    alpha = max(0.0, min(1.0, alpha))
    suffix = ""
    if alpha < 1.0:
        suffix = f"{round(alpha * 255):02X}"

    return f"#{color.upper()}{suffix}"


def hex_to_rgba(color: str | None, opacity: float = 1.0) -> tuple[int, int, int, int]:
    """Convert a hex colour and opacity into an RGBA tuple for raster rendering"""

    value = (color or "#000000").lstrip("#")
    if value.lower() == "none":
        return 0, 0, 0, 0

    if len(value) == 3:
        value = "".join(c * 2 for c in value)

    if len(value) not in {6, 8} or not re.fullmatch(pattern=r"[0-9a-fA-F]+", string=value):
        value = "000000"

    explicit_alpha = len(value) == 8

    r = int(value[:2], 16)
    g = int(value[2:4], 16)
    b = int(value[4:6], 16)
    a = 255
    if explicit_alpha:
        a = int(value[6:8], 16)

    return r, g, b, round(a * max(0.0, min(1.0, opacity)))
