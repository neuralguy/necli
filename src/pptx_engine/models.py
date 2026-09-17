"""Define the serialisable object model used by PPTX parsing, editing, and rendering

Objects
- ElementType: Restricts presentation elements to the supported model type names
- Fill: Represents fill properties as a JSON-compatible mapping

Classes
- EmuRect: Stores an OOXML rectangle in English Metric Units
- Transform: Stores position, size, rotation, and flip state for an element
- ByteAnchor: Preserves original element XML and the following source gap for round-trip serialization
- TextRun: Stores text and character-level formatting for one run
- Paragraph: Stores runs and paragraph-level formatting for one paragraph
- TextBody: Stores paragraphs and text-frame formatting for an element
- Element: Stores one editable or passthrough presentation element
  - is_dirty: Reports whether the element or any nested child requires regenerated XML
- Slide: Stores one parsed slide and the XML fragments around its editable elements
  - is_dirty: Reports whether the slide or any contained element requires serialization
- SlideSize: Stores presentation dimensions in English Metric Units
- Deck: Stores the parsed slides, presentation size, and resolved theme colours
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ElementType = Literal[
    "text", "shape", "picture", "group", "table", "chart", "passthrough"
]
Fill = dict[str, Any]


@dataclass(slots=True)
class EmuRect:
    """Store an OOXML rectangle in English Metric Units"""

    x: int = 0
    y: int = 0
    cx: int = 0
    cy: int = 0


@dataclass(slots=True)
class Transform:
    """Store position, size, rotation, and flip state for an element"""

    offset: EmuRect = field(default_factory=EmuRect)
    rot: int = 0
    flip_h: bool = False
    flip_v: bool = False


@dataclass(slots=True)
class ByteAnchor:
    """Preserve original element XML and its following source gap"""

    original_xml: str
    gap_after: str = ""


@dataclass(slots=True)
class TextRun:
    """Store text and character-level formatting for one run"""

    text: str
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    strike: bool | None = None
    font_size: float | None = None
    font_family: str | None = None
    color: str | None = None
    hyperlink: str | None = None
    baseline: float | None = None
    letter_spacing: float | None = None
    field: str | None = None


@dataclass(slots=True)
class Paragraph:
    """Store runs and paragraph-level formatting for one paragraph"""

    runs: list[TextRun] = field(default_factory=list)
    align: str | None = None
    level: int | None = None
    line_height: float | None = None
    line_exact: float | None = None
    space_before: float | None = None
    space_after: float | None = None
    mar_l: int | None = None
    indent: int | None = None
    bullet: dict[str, Any] | None = None


@dataclass(slots=True)
class TextBody:
    """Store paragraphs and text-frame formatting for an element"""

    paragraphs: list[Paragraph] = field(default_factory=list)
    anchor: Literal["top", "middle", "bottom"] | None = None
    insets: dict[str, int] | None = None
    autofit: str | None = None
    wrap: bool | None = None
    font_scale: float | None = None


@dataclass(slots=True)
class Element:
    """Store one editable or passthrough presentation element"""

    id: str
    type: ElementType
    anchor: ByteAnchor
    transform: Transform = field(default_factory=Transform)
    name: str | None = None
    descr: str | None = None
    placeholder: str | None = None
    preset_geometry: str | None = None
    adjust: dict[str, int] = field(default_factory=dict)
    fill: Fill | None = None
    stroke: dict[str, Any] | None = None
    text: TextBody | None = None
    media_ref: str | None = None
    media_r_id: str | None = None
    src_rect: dict[str, float] | None = None
    opacity: float | None = None
    children: list[Element] = field(default_factory=list)
    child_offset: EmuRect | None = None
    col_widths: list[int] = field(default_factory=list)
    row_heights: list[int] = field(default_factory=list)
    rows: list[list[dict[str, Any]]] = field(default_factory=list)
    chart: dict[str, Any] | None = None
    kind: str | None = None
    dirty: bool = False

    @property
    def is_dirty(self) -> bool:
        """Report whether this element or any nested child requires regenerated XML"""

        return self.dirty or any(child.is_dirty for child in self.children)


@dataclass(slots=True)
class Slide:
    """Store one parsed slide and its surrounding source XML fragments"""

    path: str
    body_prefix: str
    body_suffix: str
    elements: list[Element] = field(default_factory=list)
    background: Fill | None = None
    structure_dirty: bool = False

    @property
    def is_dirty(self) -> bool:
        """Report whether this slide or any contained element requires serialization"""

        return self.structure_dirty or any(e.is_dirty for e in self.elements)


@dataclass(slots=True)
class SlideSize:
    """Store presentation dimensions in English Metric Units"""

    cx: int = 12_192_000
    cy: int = 6_858_000


@dataclass(slots=True)
class Deck:
    """Store parsed slides, presentation size, and resolved theme colours"""

    slides: list[Slide]
    size: SlideSize
    theme: dict[str, str] = field(default_factory=dict)
