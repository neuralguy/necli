"""Provide stdlib-only XML helpers used throughout the PPTX engine

Functions
- qn: Builds a namespace-qualified XML tag or attribute name from a registered prefix
- local: Returns the local name from a namespace-qualified XML tag
- xml_escape_text: Escapes text for safe XML character content
- xml_escape_attr: Escapes text for safe XML attribute content
- parse_xml: Parses OOXML while rejecting DTD and entity declarations
- attr_int: Reads an integer XML attribute or returns the supplied default when the element or attribute is absent
- attr_float: Reads a floating-point XML attribute or returns the supplied default when the element or attribute is absent
- tag_ranges: Finds top-level source ranges for selected prefixed XML tags
- colour_from_node: Resolves common DrawingML colour nodes to an RGB or RGBA hex string
- hex_to_rgba: Converts a hex colour and opacity into an RGBA tuple for raster rendering
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from html import escape
from xml.etree import ElementTree as ET

from pptx_engine.constants import NS

for prefix, uri in NS.items():
    ET.register_namespace(prefix=prefix, uri=uri)


def qn(prefix: str, local: str) -> str:
    """Build a namespace-qualified XML name from a registered prefix"""

    return f"{{{NS[prefix]}}}{local}"


def local(tag: str) -> str:
    """Return the local name from a namespace-qualified XML tag"""

    return tag.rsplit("}", 1)[-1]


def xml_escape_text(value: str) -> str:
    """Escape text for safe XML character content"""

    return escape(s=value, quote=False)


def xml_escape_attr(value: str) -> str:
    """Escape text for safe XML attribute content"""

    return escape(s=value, quote=True)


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

    return int(element.get(key=key, default=str(default)))


def attr_float(element: ET.Element | None, key: str, default: float = 0.0) -> float:
    """Read a floating-point XML attribute or return the supplied default when absent"""

    if element is None:
        return default

    return float(element.get(key=key, default=str(default)))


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
        pattern=r"<!--.*?-->|<\?.*?\?>|<!\[CDATA\[.*?\]\]>|<[^>]+>",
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
    for child in node.iter():
        name = local(tag=child.tag)
        value = child.get(key="val")
        if name == "srgbClr":
            color = value
        elif name == "sysClr":
            color = child.get(key="lastClr") or value
        elif name == "schemeClr":
            color = theme.get(value or "", default)
        elif name == "prstClr":
            color = value

        if color:
            break

    if not color:
        return f"#{default.upper()}"

    color = color.lstrip("#")
    alpha = 1.0
    for child in node.iter():
        name = local(tag=child.tag)
        if name not in {"alpha", "alphaMod", "alphaOff"}:
            continue

        value = child.get(key="val")
        if value is None:
            raise ValueError(f"{name} colour modifier is missing val")

        ratio = int(value) / 100000
        if name == "alpha":
            alpha = ratio
        elif name == "alphaMod":
            alpha *= ratio
        elif name == "alphaOff":
            alpha += ratio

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

    explicit_alpha = len(value) >= 8
    if explicit_alpha:
        value = value[:8]
    else:
        value = value[:6]

    r = int(value[:2], 16)
    g = int(value[2:4], 16)
    b = int(value[4:6], 16)
    a = 255
    if explicit_alpha:
        a = int(value[6:8], 16)

    return r, g, b, round(a * max(0.0, min(1.0, opacity)))
