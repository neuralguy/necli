"""Provide the pure-Python PPTX editing engine and OOXML serialization layer

Constants
- XML_DECL: Stores the XML declaration prepended to generated OOXML parts
- _BLANK_SP_TREE_XML: Stores the minimal shape tree inserted into generated blank slides

Classes
- PptxError: Reports explicit presentation editing and serialization failures
- PptxDocument: Owns an editable presentation archive and its parsed object model
  - __init__: Initializes a document from an archive and its parsed deck model
  - open_bytes: Opens PPTX bytes as an editable document
  - create_blank: Creates a one-slide blank presentation with the requested dimensions
  - to_model: Returns the current deck as JSON-compatible dataclass data
  - slide: Returns one slide by index or raises for an invalid index
  - require_element: Returns one element by identifier from a slide or raises when it is absent
  - _add_media: Adds image bytes and a slide relationship and returns their package identifiers
  - _next_slide_path: Finds the next unused numbered slide part path in the package
  - _register_slide: Adds a new slide part to presentation metadata and parses it into the deck
  - add_shape: Adds an editable shape element to a slide
  - add_text: Adds an editable text-box element to a slide
  - add_picture: Adds image media and an editable picture element to a slide
  - add_table: Adds an editable table element to a slide
  - set_text: Replaces text content in one editable element
  - replace_all: Replaces matching text across editable text bodies in the presentation
  - transform: Applies position, size, rotation, or flip changes to one element
  - set_fill: Replaces the fill properties of one element
  - set_stroke: Replaces or clears the stroke properties of one element
  - set_font: Applies character formatting changes across runs in one element
  - set_paragraph_format: Applies paragraph formatting changes to selected paragraphs in one element
  - edit_table_cell: Replaces text in one existing table cell
  - delete_element: Removes one element or nested group child from a slide
  - group: Replaces selected sibling elements with a new group while preserving their z-order
  - ungroup: Replaces one group with its child elements at the same z-order position
  - set_slide_background: Replaces or inserts a solid slide background fill
  - set_slide_hidden: Adds or removes the slide root show attribute used for hidden slides
  - move_slide: Reorders a slide in both the deck model and presentation slide list
  - duplicate_slide: Duplicates one slide and optionally clears editable text content
  - insert_blank_slide: Inserts a new blank slide at a requested deck position
  - delete_slide: Removes one slide and its presentation metadata and package parts
  - set_slide_size: Replaces presentation dimensions in metadata and the deck model
  - to_bytes: Serializes dirty slides and returns the complete PPTX package bytes

Functions
- _xfrm_xml: Serializes model transform geometry into DrawingML transform XML
- _colour_xml: Serializes an RGB or RGBA hex colour into DrawingML colour XML
- _fill_xml: Serializes model fill properties into DrawingML fill XML
- _stroke_xml: Serializes model stroke properties into DrawingML line XML
- _run_xml: Serializes one TextRun model into DrawingML run or field XML
- _paragraph_xml: Serializes one Paragraph model into DrawingML paragraph XML
- _text_xml: Serializes one TextBody model into PresentationML text-body XML
- _table_xml: Serializes one editable table element into PresentationML graphic-frame XML
- element_xml: Serializes one editable or anchored passthrough element into slide XML
- _slide_xml: Serializes one slide while preserving untouched anchored XML when possible
- _walk: Iterates elements recursively through nested groups
- _new_element: Creates a new dirty model element with normalized transform data and an available slide identifier
- _remove: Removes an element identifier recursively from a mutable element list
- _replace_text_body: Replaces regex matches across text runs and reports whether content changed
- _next_relationship_id: Finds the next unused numeric OOXML relationship identifier
- _blank_slide_xml: Builds the minimal XML for a generated blank slide
- _blank_entries: Builds the minimal PPTX package entries for a one-slide blank presentation
"""

from __future__ import annotations

import mimetypes
import re
from collections.abc import Iterable
from dataclasses import asdict
from typing import Any

from pptx_engine.archive import (
    PackageArchive,
    Relationship,
    relative_target,
    rels_path_for,
    resolve_target,
)
from pptx_engine.constants import A_NS, P_NS, R_NS
from pptx_engine.models import (
    ByteAnchor,
    Deck,
    Element,
    ElementType,
    EmuRect,
    Paragraph,
    Slide,
    SlideSize,
    TextBody,
    TextRun,
    Transform,
)
from pptx_engine.parser import parse_deck, parse_slide
from pptx_engine.xmlutil import xml_escape_attr, xml_escape_text

XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
_BLANK_SP_TREE_XML = '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree>'


class PptxError(RuntimeError):
    """Raised for explicit presentation errors"""


def _xfrm_xml(transform: Transform, child_offset: EmuRect | None = None) -> str:
    """Serialize model transform geometry into DrawingML transform XML"""

    attrs = ""
    if transform.rot:
        attrs += f' rot="{transform.rot}"'

    if transform.flip_h:
        attrs += ' flipH="1"'

    if transform.flip_v:
        attrs += ' flipV="1"'

    rect = transform.offset
    child = ""
    if child_offset is not None:
        child = (
            f'<a:chOff x="{child_offset.x}" y="{child_offset.y}"/>'
            f'<a:chExt cx="{child_offset.cx}" cy="{child_offset.cy}"/>'
        )

    return f'<a:xfrm{attrs}><a:off x="{rect.x}" y="{rect.y}"/><a:ext cx="{rect.cx}" cy="{rect.cy}"/>{child}</a:xfrm>'


def _colour_xml(color: str | None) -> str:
    """Serialize an RGB or RGBA hex colour into DrawingML colour XML"""

    value = (color or "#000000").lstrip("#")
    rgb = "000000"
    if len(value) >= 6:
        rgb = value[:6]

    escaped_rgb = xml_escape_attr(value=rgb.upper())
    if len(value) < 8:
        return f'<a:srgbClr val="{escaped_rgb}"/>'

    alpha = round(int(value[6:8], 16) * 100000 / 255)
    return f'<a:srgbClr val="{escaped_rgb}"><a:alpha val="{alpha}"/></a:srgbClr>'


def _fill_xml(fill: dict[str, Any] | None) -> str:
    """Serialize model fill properties into DrawingML fill XML"""

    if not fill:
        return "<a:noFill/>"

    fill_type = fill.get("type")
    if fill_type == "none":
        return "<a:noFill/>"

    if fill_type == "solid":
        return f"<a:solidFill>{_colour_xml(color=fill.get('color'))}</a:solidFill>"

    if fill_type == "gradient":
        stops = "".join(
            f'<a:gs pos="{round(float(stop.get("pos", 0)) * 100000)}">{_colour_xml(color=stop.get("color"))}</a:gs>'
            for stop in fill.get("stops", [])
        )
        angle = round(float(fill.get("angle", 0)) * 60000)
        path = fill.get("path")
        if path:
            extra = f'<a:path path="{xml_escape_attr(value=str(path))}"/>'
        else:
            extra = f'<a:lin ang="{angle}" scaled="1"/>'

        return f'<a:gradFill rotWithShape="1"><a:gsLst>{stops}</a:gsLst>{extra}</a:gradFill>'

    if fill_type == "pattern":
        return f'<a:pattFill prst="{xml_escape_attr(value=fill.get("preset", "pct5"))}"><a:fgClr>{_colour_xml(color=fill.get("fg"))}</a:fgClr><a:bgClr>{_colour_xml(color=fill.get("bg"))}</a:bgClr></a:pattFill>'

    if fill_type == "image":
        relation_id = fill.get("rel_id")
        if not relation_id:
            raise PptxError("image fill relationship is missing")

        relation_id = xml_escape_attr(value=str(relation_id))
        return f'<a:blipFill><a:blip r:embed="{relation_id}"/><a:stretch><a:fillRect/></a:stretch></a:blipFill>'

    raise PptxError(f"unsupported fill type: {fill_type}")


def _stroke_xml(stroke: dict[str, Any] | None) -> str:
    """Serialize model stroke properties into DrawingML line XML"""

    if not stroke:
        return "<a:ln><a:noFill/></a:ln>"

    width = stroke.get("width", 12700)
    cap = ""
    cap_value = stroke.get("cap")
    if cap_value:
        cap = f' cap="{xml_escape_attr(value=str(cap_value))}"'

    dash = ""
    dash_value = stroke.get("dash")
    if dash_value:
        dash = f'<a:prstDash val="{xml_escape_attr(value=str(dash_value))}"/>'

    ends = ""
    for source, tag in (("head_end", "headEnd"), ("tail_end", "tailEnd")):
        end = stroke.get(source)
        if end:
            end_attrs = f' type="{xml_escape_attr(value=str(end.get("type", "none")))}"'
            if end.get("w"):
                end_attrs += f' w="{xml_escape_attr(value=str(end["w"]))}"'

            if end.get("len"):
                end_attrs += f' len="{xml_escape_attr(value=str(end["len"]))}"'

            ends += f"<a:{tag}{end_attrs}/>"

    return f'<a:ln w="{width}"{cap}>{_fill_xml(fill=stroke.get("fill"))}{dash}{ends}</a:ln>'


def _run_xml(run: TextRun) -> str:
    """Serialize one TextRun model into DrawingML run or field XML"""

    attrs = ""
    if run.bold:
        attrs += ' b="1"'

    if run.italic:
        attrs += ' i="1"'

    if run.underline:
        attrs += ' u="sng"'

    if run.strike:
        attrs += ' strike="sngStrike"'

    if run.font_size is not None:
        attrs += f' sz="{round(run.font_size * 100)}"'

    if run.baseline is not None:
        attrs += f' baseline="{round(run.baseline * 1000)}"'

    if run.letter_spacing is not None:
        attrs += f' spc="{round(run.letter_spacing * 100)}"'

    props = ""
    if run.font_family:
        props += f'<a:latin typeface="{xml_escape_attr(value=run.font_family)}"/>'

    if run.color:
        props += f"<a:solidFill>{_colour_xml(color=run.color)}</a:solidFill>"

    if run.hyperlink:
        props += f'<a:hlinkClick r:id="{xml_escape_attr(value=run.hyperlink)}"/>'

    if attrs or props:
        run_properties = f"<a:rPr{attrs}>{props}</a:rPr>"
    else:
        run_properties = "<a:rPr/>"

    if run.field:
        return f'<a:fld type="{xml_escape_attr(value=run.field)}" id="{{00000000-0000-0000-0000-000000000000}}">{run_properties}<a:t>{xml_escape_text(value=run.text)}</a:t></a:fld>'

    return f"<a:r>{run_properties}<a:t>{xml_escape_text(value=run.text)}</a:t></a:r>"


def _paragraph_xml(paragraph: Paragraph) -> str:
    """Serialize one Paragraph model into DrawingML paragraph XML"""

    attrs = ""
    align_map = {"left": "l", "center": "ctr", "right": "r", "justify": "just"}
    if paragraph.align:
        attrs += f' algn="{align_map.get(paragraph.align, paragraph.align)}"'

    if paragraph.level is not None:
        attrs += f' lvl="{paragraph.level}"'

    if paragraph.mar_l is not None:
        attrs += f' marL="{paragraph.mar_l}"'

    if paragraph.indent is not None:
        attrs += f' indent="{paragraph.indent}"'

    extras = ""
    if paragraph.line_height is not None:
        extras += f'<a:lnSpc><a:spcPct val="{round(paragraph.line_height * 1000)}"/></a:lnSpc>'
    elif paragraph.line_exact is not None:
        extras += (
            f'<a:lnSpc><a:spcPts val="{round(paragraph.line_exact * 100)}"/></a:lnSpc>'
        )

    if paragraph.space_before is not None:
        extras += f'<a:spcBef><a:spcPts val="{round(paragraph.space_before * 100)}"/></a:spcBef>'

    if paragraph.space_after is not None:
        extras += f'<a:spcAft><a:spcPts val="{round(paragraph.space_after * 100)}"/></a:spcAft>'

    if paragraph.bullet:
        bullet_type = paragraph.bullet.get("type")
        if bullet_type == "none":
            extras += "<a:buNone/>"
        elif bullet_type == "number":
            extras += f'<a:buAutoNum type="{xml_escape_attr(value=paragraph.bullet.get("num_type", "arabicPeriod"))}"/>'
        else:
            extras += f'<a:buChar char="{xml_escape_attr(value=paragraph.bullet.get("char", "•"))}"/>'

    paragraph_properties = ""
    if attrs or extras:
        paragraph_properties = f"<a:pPr{attrs}>{extras}</a:pPr>"

    return f"<a:p>{paragraph_properties}{''.join(_run_xml(run=run) for run in paragraph.runs)}<a:endParaRPr/></a:p>"


def _text_xml(body: TextBody | None) -> str:
    """Serialize one TextBody model into PresentationML text-body XML"""

    if body is None:
        return ""

    insets = body.insets or {"l": 91440, "t": 45720, "r": 91440, "b": 45720}
    anchor = "t"
    if body.anchor == "middle":
        anchor = "ctr"
    elif body.anchor == "bottom":
        anchor = "b"

    wrap = "square"
    if body.wrap is False:
        wrap = "none"

    body_pr = f'<a:bodyPr lIns="{insets.get("l", 91440)}" tIns="{insets.get("t", 45720)}" rIns="{insets.get("r", 91440)}" bIns="{insets.get("b", 45720)}" anchor="{anchor}" wrap="{wrap}">'
    if body.autofit == "shrink":
        font_scale = 1.0
        if body.font_scale is not None:
            font_scale = body.font_scale

        body_pr += (
            f'<a:normAutofit fontScale="{round(font_scale * 100000)}"/>'
        )
    elif body.autofit == "resize":
        body_pr += "<a:spAutoFit/>"
    else:
        body_pr += "<a:noAutofit/>"

    body_pr += "</a:bodyPr>"
    paragraphs = body.paragraphs
    if not paragraphs:
        paragraphs = [Paragraph(runs=[TextRun(text="")])]

    return f"<p:txBody>{body_pr}<a:lstStyle/>{''.join(_paragraph_xml(paragraph=paragraph) for paragraph in paragraphs)}</p:txBody>"


def _table_xml(element: Element, numeric_id: int, name: str, descr: str) -> str:
    """Serialize one editable table element into PresentationML graphic-frame XML"""

    widths = element.col_widths or [max(1, element.transform.offset.cx)]
    heights = element.row_heights or [max(1, element.transform.offset.cy)]
    grid = "".join(f'<a:gridCol w="{max(1, width)}"/>' for width in widths)
    table_rows = ""
    for row_index, height in enumerate(heights):
        cells: list[dict[str, Any]] = []
        if row_index < len(element.rows):
            cells = element.rows[row_index]

        cells_xml = ""
        for column_index in range(len(widths)):
            cell: dict[str, Any] = {}
            if column_index < len(cells):
                cell = cells[column_index]

            attrs = ""
            if cell.get("grid_span", 1) > 1:
                attrs += f' gridSpan="{cell["grid_span"]}"'

            if cell.get("row_span", 1) > 1:
                attrs += f' rowSpan="{cell["row_span"]}"'

            if cell.get("merged"):
                attrs += ' hMerge="1"'

            fill = ""
            cell_fill = cell.get("fill")
            if cell_fill:
                fill = _fill_xml(fill=cell_fill)

            text = cell.get("text")
            if text is None:
                text = TextBody(paragraphs=[Paragraph(runs=[TextRun(text="")])])

            body = _text_xml(body=text)
            body = body.replace("<p:txBody>", "<a:txBody>").replace(
                "</p:txBody>", "</a:txBody>"
            )
            cells_xml += f"<a:tc{attrs}>{body}<a:tcPr>{fill}</a:tcPr></a:tc>"

        table_rows += f'<a:tr h="{max(1, height)}">{cells_xml}</a:tr>'

    xfrm = element.transform.offset
    frame_xfrm = f'<p:xfrm><a:off x="{xfrm.x}" y="{xfrm.y}"/><a:ext cx="{xfrm.cx}" cy="{xfrm.cy}"/></p:xfrm>'
    return f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{numeric_id}" name="{name}"{descr}/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>{frame_xfrm}<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid}</a:tblGrid>{table_rows}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'


def element_xml(element: Element) -> str:
    """Serialize one editable or anchored passthrough element into slide XML"""

    if not element.is_dirty and element.anchor.original_xml:
        return element.anchor.original_xml

    name = xml_escape_attr(value=element.name or element.type.title())
    descr = ""
    if element.descr:
        descr = f' descr="{xml_escape_attr(value=element.descr)}"'

    numeric_id = int(element.id)
    if element.type in {"shape", "text"}:
        geometry = element.preset_geometry or "rect"
        adjustments = "".join(
            f'<a:gd name="{xml_escape_attr(value=key)}" fmla="val {value}"/>'
            for key, value in element.adjust.items()
        )
        geometry_xml = f'<a:prstGeom prst="{xml_escape_attr(value=geometry)}"><a:avLst>{adjustments}</a:avLst></a:prstGeom>'
        shape_properties = f"<p:spPr>{_xfrm_xml(transform=element.transform)}{geometry_xml}{_fill_xml(fill=element.fill)}{_stroke_xml(stroke=element.stroke)}</p:spPr>"
        placeholder = ""
        if element.placeholder:
            placeholder = f'<p:ph type="{xml_escape_attr(value=element.placeholder)}"/>'

        text_box = 0
        if element.type == "text":
            text_box = 1

        return f'<p:sp><p:nvSpPr><p:cNvPr id="{numeric_id}" name="{name}"{descr}/><p:cNvSpPr txBox="{text_box}"/><p:nvPr>{placeholder}</p:nvPr></p:nvSpPr>{shape_properties}{_text_xml(body=element.text)}</p:sp>'

    if element.type == "picture":
        embed = ""
        if element.media_r_id:
            embed = f' r:embed="{xml_escape_attr(value=element.media_r_id)}"'

        source_rect = ""
        if element.src_rect:
            source_rect = (
                "<a:srcRect "
                + " ".join(
                    f'{key}="{round(float(value) * 100000)}"'
                    for key, value in element.src_rect.items()
                )
                + "/>"
            )

        alpha = ""
        if element.opacity is not None and element.opacity < 0.999:
            alpha = f'<a:alphaModFix amt="{round(max(0, min(1, element.opacity)) * 100000)}"/>'

        geometry = element.preset_geometry or "rect"
        return f'<p:pic><p:nvPicPr><p:cNvPr id="{numeric_id}" name="{name}"{descr}/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip{embed}>{alpha}</a:blip>{source_rect}<a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr>{_xfrm_xml(transform=element.transform)}<a:prstGeom prst="{xml_escape_attr(value=geometry)}"><a:avLst/></a:prstGeom>{_fill_xml(fill=element.fill)}{_stroke_xml(stroke=element.stroke)}</p:spPr></p:pic>'

    if element.type == "group":
        children = "".join(element_xml(element=child) for child in element.children)
        return f'<p:grpSp><p:nvGrpSpPr><p:cNvPr id="{numeric_id}" name="{name}"{descr}/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr>{_xfrm_xml(transform=element.transform, child_offset=element.child_offset)}</p:grpSpPr>{children}</p:grpSp>'

    if element.type == "table":
        return _table_xml(
            element=element,
            numeric_id=numeric_id,
            name=name,
            descr=descr,
        )

    if element.anchor.original_xml:
        return element.anchor.original_xml

    raise PptxError(f"element type {element.type} cannot be serialized")


def _slide_xml(slide: Slide) -> str:
    """Serialize one slide while preserving untouched anchored XML when possible"""

    parts = [slide.body_prefix]
    for element in slide.elements:
        parts.append(element_xml(element=element))
        parts.append(element.anchor.gap_after)

    parts.append(slide.body_suffix)
    return "".join(parts)


def _walk(elements: Iterable[Element]) -> Iterable[Element]:
    """Iterate elements recursively through nested groups"""

    for element in elements:
        yield element
        yield from _walk(elements=element.children)


def _new_element(
    slide: Slide,
    kind: ElementType,
    transform: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Element:
    """Create a dirty model element with normalized transform data and an available slide identifier"""

    number = (
        max(
            (
                int(element.id)
                for element in _walk(elements=slide.elements)
                if element.id.isdigit()
            ),
            default=1,
        )
        + 1
    )
    transform_data = transform or {}
    rect = EmuRect(
        x=transform_data.get("x", 0),
        y=transform_data.get("y", 0),
        cx=transform_data.get("cx", 0),
        cy=transform_data.get("cy", 0),
    )
    transform_model = Transform(
        offset=rect,
        rot=transform_data.get("rot", 0),
        flip_h=transform_data.get("flip_h", False),
        flip_v=transform_data.get("flip_v", False),
    )
    name = kwargs.pop("name", None)
    if name is None:
        name = f"{kind.title()} {number}"

    return Element(
        id=str(number),
        type=kind,
        anchor=ByteAnchor(
            original_xml="",
        ),
        transform=transform_model,
        name=name,
        dirty=True,
        **kwargs,
    )


def _remove(elements: list[Element], element_id: str) -> bool:
    """Remove an element identifier recursively from a mutable element list"""

    for index, element in enumerate(elements):
        if element.id == element_id:
            del elements[index]
            return True

        if _remove(elements=element.children, element_id=element_id):
            element.dirty = True
            return True

    return False


def _replace_text_body(
    body: TextBody,
    pattern: re.Pattern[str],
    replacement: str,
) -> int:
    """Replace regex matches across text runs and return the replacement count"""

    count = 0
    for paragraph in body.paragraphs:
        for run in paragraph.runs:
            run.text, changed = pattern.subn(
                repl=replacement,
                string=run.text,
            )
            count += changed

    return count


def _next_relationship_id(relationships: dict[str, Relationship]) -> str:
    """Find the next unused numeric OOXML relationship identifier"""

    used: list[int] = []
    for relation_id in relationships:
        if not relation_id.startswith("rId"):
            continue

        numeric_id = relation_id[3:]
        if numeric_id.isdigit():
            used.append(int(numeric_id))

    return f"rId{max(used, default=0) + 1}"


def _blank_slide_xml() -> str:
    """Build the minimal XML for a generated blank slide"""

    return (
        XML_DECL
        + f'<p:sld xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:cSld>{_BLANK_SP_TREE_XML}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
    )


def _blank_entries(width: int, height: int) -> dict[str, bytes]:
    """Build the minimal PPTX package entries for a one-slide blank presentation"""

    content = (
        XML_DECL
        + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
        + '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        + '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        + '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        + '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        + '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/></Types>'
    )
    root_rels = (
        XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/></Relationships>'
    )
    presentation = (
        XML_DECL
        + f'<p:presentation xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId2"/></p:sldIdLst><p:sldSz cx="{width}" cy="{height}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>'
    )
    presentation_rels = (
        XML_DECL
        + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/></Relationships>'
    )
    layout = (
        XML_DECL
        + f'<p:sldLayout xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}" type="blank"><p:cSld name="Blank">{_BLANK_SP_TREE_XML}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
    )
    master = (
        XML_DECL
        + f'<p:sldMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:cSld>{_BLANK_SP_TREE_XML}</p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst><p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles></p:sldMaster>'
    )
    theme = (
        XML_DECL
        + f'<a:theme xmlns:a="{A_NS}" name="Office"><a:themeElements><a:clrScheme name="Office"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1><a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="44546A"/></a:dk2><a:lt2><a:srgbClr val="E7E6E6"/></a:lt2><a:accent1><a:srgbClr val="4472C4"/></a:accent1><a:accent2><a:srgbClr val="ED7D31"/></a:accent2><a:accent3><a:srgbClr val="A5A5A5"/></a:accent3><a:accent4><a:srgbClr val="FFC000"/></a:accent4><a:accent5><a:srgbClr val="5B9BD5"/></a:accent5><a:accent6><a:srgbClr val="70AD47"/></a:accent6><a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme><a:fontScheme name="Office"><a:majorFont><a:latin typeface="Aptos Display"/></a:majorFont><a:minorFont><a:latin typeface="Aptos"/></a:minorFont></a:fontScheme><a:fmtScheme name="Office"><a:fillStyleLst/><a:lnStyleLst/><a:effectStyleLst/><a:bgFillStyleLst/></a:fmtScheme></a:themeElements></a:theme>'
    )
    return {
        "[Content_Types].xml": content.encode(),
        "_rels/.rels": root_rels.encode(),
        "ppt/presentation.xml": presentation.encode(),
        "ppt/_rels/presentation.xml.rels": presentation_rels.encode(),
        "ppt/slides/slide1.xml": _blank_slide_xml().encode(),
        "ppt/slides/_rels/slide1.xml.rels": (
            XML_DECL
            + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>'
        ).encode(),
        "ppt/slideLayouts/slideLayout1.xml": layout.encode(),
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": (
            XML_DECL
            + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/></Relationships>'
        ).encode(),
        "ppt/slideMasters/slideMaster1.xml": master.encode(),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": (
            XML_DECL
            + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/></Relationships>'
        ).encode(),
        "ppt/theme/theme1.xml": theme.encode(),
    }


class PptxDocument:
    """Own an editable presentation archive and its parsed object model"""

    def __init__(self, archive: PackageArchive, deck: Deck):
        """Initialize a document from an archive and its parsed deck model"""

        self.archive = archive
        self.deck = deck

    @classmethod
    def open_bytes(cls, data: bytes) -> PptxDocument:
        """Open PPTX bytes as an editable document"""

        archive = PackageArchive.open(data=data)
        return cls(
            archive=archive,
            deck=parse_deck(archive=archive),
        )

    @classmethod
    def create_blank(
        cls, width_emu: int = 12_192_000, height_emu: int = 6_858_000
    ) -> PptxDocument:
        """Create a one-slide blank presentation with the requested dimensions"""

        archive = PackageArchive(
            entries=_blank_entries(width=width_emu, height=height_emu),
        )
        return cls(
            archive=archive,
            deck=parse_deck(archive=archive),
        )

    def to_model(self) -> dict[str, Any]:
        """Return the current deck as JSON-compatible dataclass data"""

        return asdict(obj=self.deck)

    def slide(self, index: int) -> Slide:
        """Return one slide by index or raise for an invalid index"""

        if not 0 <= index < len(self.deck.slides):
            raise PptxError(
                f"slide_index {index} is outside [0, {len(self.deck.slides) - 1}]"
            )

        return self.deck.slides[index]

    def require_element(self, slide_index: int, element_id: str) -> Element:
        """Return one element by identifier from a slide or raise when absent"""

        slide = self.slide(index=slide_index)
        for element in _walk(elements=slide.elements):
            if element.id == element_id:
                return element

        raise PptxError(f"element {element_id} was not found on slide {slide_index}")

    def _add_media(self, slide: Slide, data: bytes, ext: str) -> tuple[str, str]:
        """Add image bytes and a slide relationship and return their package identifiers"""

        number = 1
        while f"ppt/media/image{number}.{ext}" in self.archive.entries:
            number += 1

        path = f"ppt/media/image{number}.{ext}"
        self.archive.entries[path] = data
        content_type = mimetypes.types_map.get(f".{ext}", f"image/{ext}")
        types = self.archive.read_text(path="[Content_Types].xml")
        if types is None:
            raise PptxError("[Content_Types].xml is missing")

        # Matches a Default content-type entry whose Extension equals the image extension
        if not re.search(
            pattern=rf'<Default\b[^>]*Extension="{re.escape(ext)}"',
            string=types,
            flags=re.IGNORECASE,
        ):
            types = types.replace(
                "</Types>",
                f'<Default Extension="{ext}" ContentType="{content_type}"/></Types>',
            )
            self.archive.write_text(path="[Content_Types].xml", content=types)

        relations = self.archive.read_rels(part_path=slide.path)
        r_id = _next_relationship_id(relationships=relations)
        relations[r_id] = Relationship(
            id=r_id,
            type=R_NS + "/image",
            target=relative_target(base_part=slide.path, target_part=path),
        )
        self.archive.write_rels(part_path=slide.path, relationships=relations)
        return path, r_id

    def _next_slide_path(self) -> str:
        """Find the next unused numbered slide part path in the package"""

        existing = []
        for path in self.archive.entries:
            # Matches a complete numbered PPT slide part path such as ppt/slides/slide12.xml
            match = re.match(
                pattern=r"ppt/slides/slide(\d+)\.xml$",
                string=path,
            )
            if match:
                existing.append(int(match.group(1)))

        return f"ppt/slides/slide{max(existing, default=0) + 1}.xml"

    def _register_slide(self, after_index: int, new_path: str) -> Slide:
        """Add a new slide part to presentation metadata and parse it into the deck"""

        pres_path = "ppt/presentation.xml"
        pres = self.archive.read_text(path=pres_path)
        if pres is None:
            raise PptxError("presentation.xml is missing")

        rels = self.archive.read_rels(part_path=pres_path)
        anchor_slide = self.slide(index=after_index)
        anchor_rel = next(
            (
                relation
                for relation in rels.values()
                if resolve_target(base_part=pres_path, target=relation.target)
                == anchor_slide.path
            ),
            None,
        )
        if anchor_rel is None:
            raise PptxError("anchor slide relationship is missing")

        r_id = _next_relationship_id(relationships=rels)
        rels[r_id] = Relationship(
            id=r_id,
            type=R_NS + "/slide",
            target=relative_target(base_part=pres_path, target_part=new_path),
        )
        self.archive.write_rels(part_path=pres_path, relationships=rels)
        ids = []
        # Matches numeric id attributes on p:sldId tags
        for value in re.findall(
            pattern=r'<p:sldId\b[^>]*\bid="(\d+)"',
            string=pres,
        ):
            ids.append(int(value))

        tag = f'<p:sldId id="{max(ids, default=255) + 1}" r:id="{r_id}"/>'
        # Matches the self-closing p:sldId tag whose r:id equals the anchor relationship id
        pres, replacements = re.subn(
            pattern=rf'(<p:sldId\b(?=[^>]*r:id="{re.escape(anchor_rel.id)}")[^>]*/>)',
            repl=rf"\1{tag}",
            string=pres,
            count=1,
        )
        if replacements != 1:
            raise PptxError("anchor slide id entry is missing")

        self.archive.write_text(path=pres_path, content=pres)
        content = self.archive.read_text(path="[Content_Types].xml")
        if content is None:
            raise PptxError("[Content_Types].xml is missing")

        if f'PartName="/{new_path}"' not in content:
            content = content.replace(
                "</Types>",
                f'<Override PartName="/{new_path}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/></Types>',
            )
            self.archive.write_text(path="[Content_Types].xml", content=content)

        relations = {}
        for relation in self.archive.read_rels(part_path=new_path).values():
            target = relation.target
            if relation.target_mode != "External":
                target = resolve_target(base_part=new_path, target=relation.target)

            relations[relation.id] = target

        slide_xml = self.archive.read_text(path=new_path)
        if slide_xml is None:
            raise PptxError(f"{new_path} is missing")

        new_slide = parse_slide(
            xml=slide_xml,
            path=new_path,
            theme=self.deck.theme,
            relations=relations,
            archive=self.archive,
        )
        self.deck.slides.insert(after_index + 1, new_slide)
        return new_slide

    def add_shape(
        self,
        slide_index: int,
        *,
        shape: str = "rect",
        transform: dict[str, Any] | None = None,
        fill: dict[str, Any] | None = None,
        stroke: dict[str, Any] | None = None,
        text: str | None = None,
        name: str | None = None,
    ) -> Element:
        """Add an editable shape element to a slide"""

        slide = self.slide(index=slide_index)
        body = None
        if text is not None:
            body = TextBody(paragraphs=[Paragraph(runs=[TextRun(text=text)])])

        if fill is None:
            fill = {"type": "solid", "color": "#FFFFFF"}

        element = _new_element(
            slide=slide,
            kind="shape",
            transform=transform,
            preset_geometry=shape,
            fill=fill,
            stroke=stroke,
            text=body,
            name=name,
        )
        slide.elements.append(element)
        slide.structure_dirty = True
        return element

    def add_text(
        self,
        slide_index: int,
        *,
        text: str,
        transform: dict[str, Any] | None = None,
        style: dict[str, Any] | None = None,
        name: str | None = None,
    ) -> Element:
        """Add an editable text-box element to a slide"""

        slide = self.slide(index=slide_index)
        text_style = style or {}
        run = TextRun(
            text=text,
            bold=text_style.get("bold"),
            italic=text_style.get("italic"),
            underline=text_style.get("underline"),
            strike=text_style.get("strike"),
            font_size=text_style.get("font_size"),
            font_family=text_style.get("font_family"),
            color=text_style.get("color"),
        )
        element = _new_element(
            slide=slide,
            kind="text",
            transform=transform,
            fill={"type": "none"},
            stroke=None,
            text=TextBody(
                paragraphs=[
                    Paragraph(
                        runs=[run],
                        align=text_style.get("align"),
                    )
                ]
            ),
            name=name,
        )
        slide.elements.append(element)
        slide.structure_dirty = True
        return element

    def add_picture(
        self,
        slide_index: int,
        image: bytes,
        extension: str,
        transform: dict[str, Any] | None = None,
        name: str | None = None,
    ) -> Element:
        """Add image media and an editable picture element to a slide"""

        slide = self.slide(index=slide_index)
        ext = extension.lower().lstrip(".") or "png"
        media_path, media_r_id = self._add_media(
            slide=slide,
            data=image,
            ext=ext,
        )
        element = _new_element(
            slide=slide,
            kind="picture",
            transform=transform,
            media_ref=media_path,
            media_r_id=media_r_id,
            fill={"type": "none"},
            name=name,
        )
        slide.elements.append(element)
        slide.structure_dirty = True
        return element

    def add_table(
        self,
        slide_index: int,
        rows: list[list[Any]],
        transform: dict[str, Any] | None = None,
        col_widths: list[int] | None = None,
        row_heights: list[int] | None = None,
        name: str | None = None,
    ) -> Element:
        """Add an editable table element to a slide"""

        slide = self.slide(index=slide_index)
        column_count = max((len(row) for row in rows), default=1)
        transform_data = transform or {}
        total_width = transform_data.get("cx", 5_000_000)
        total_height = transform_data.get("cy", 2_000_000)
        column_widths = col_widths or [total_width // column_count] * column_count
        heights = row_heights or [total_height // max(1, len(rows))] * max(1, len(rows))
        parsed_rows: list[list[dict[str, Any]]] = []
        for row in rows:
            parsed_rows.append(
                [
                    {
                        "text": TextBody(
                            paragraphs=[
                                Paragraph(runs=[TextRun(text=str(value))])
                            ]
                        )
                    }
                    for value in row
                ]
            )

        element = _new_element(
            slide=slide,
            kind="table",
            transform=transform,
            col_widths=column_widths,
            row_heights=heights,
            rows=parsed_rows,
            name=name,
        )
        slide.elements.append(element)
        slide.structure_dirty = True
        return element

    def set_text(
        self, slide_index: int, element_id: str, text: str, replace_all: bool = True
    ) -> Element:
        """Replace text content in one editable element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if not element.text:
            if element.type not in {"shape", "text"}:
                raise PptxError(f"element {element_id} does not carry editable text")

            element.text = TextBody(
                paragraphs=[Paragraph(runs=[TextRun(text="")])]
            )

        if replace_all:
            element.text.paragraphs = [Paragraph(runs=[TextRun(text=text)])]
        else:
            first_run = None
            if element.text.paragraphs and element.text.paragraphs[0].runs:
                first_run = element.text.paragraphs[0].runs[0]

            if first_run:
                first_run.text = text
            else:
                element.text.paragraphs = [Paragraph(runs=[TextRun(text=text)])]

        element.dirty = True
        return element

    def replace_all(
        self, search: str, replacement: str, *, case_sensitive: bool = True
    ) -> int:
        """Replace matching text across editable text bodies in the presentation"""

        if not search:
            raise PptxError("search must not be empty")

        flags = 0
        if not case_sensitive:
            flags = re.IGNORECASE

        # Matches the literal search text with optional case-insensitive matching
        pattern = re.compile(pattern=re.escape(search), flags=flags)
        count = 0
        for slide in self.deck.slides:
            for element in _walk(elements=slide.elements):
                if element.text:
                    changed = _replace_text_body(
                        body=element.text,
                        pattern=pattern,
                        replacement=replacement,
                    )
                    count += changed
                    if changed:
                        element.dirty = True

                for row in element.rows:
                    for cell in row:
                        body = cell.get("text")
                        if isinstance(body, TextBody):
                            changed = _replace_text_body(
                                body=body,
                                pattern=pattern,
                                replacement=replacement,
                            )
                            count += changed
                            if changed:
                                element.dirty = True

        return count

    def transform(
        self, slide_index: int, element_id: str, patch: dict[str, Any]
    ) -> Element:
        """Apply position, size, rotation, or flip changes to one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type not in {"shape", "text", "picture", "group", "table"}:
            raise PptxError(f"element {element_id} does not support transforms")

        for key in ("x", "y", "cx", "cy"):
            if key in patch:
                setattr(
                    element.transform.offset,
                    key,
                    patch[key],
                )

        if "rot" in patch:
            element.transform.rot = patch["rot"]

        if "flip_h" in patch:
            element.transform.flip_h = patch["flip_h"]

        if "flip_v" in patch:
            element.transform.flip_v = patch["flip_v"]

        element.dirty = True
        return element

    def set_fill(
        self, slide_index: int, element_id: str, fill: dict[str, Any]
    ) -> Element:
        """Replace the fill properties of one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type not in {"shape", "text", "picture"}:
            raise PptxError(f"element {element_id} does not support fill edits")

        element.fill = fill
        element.dirty = True
        return element

    def set_stroke(
        self, slide_index: int, element_id: str, stroke: dict[str, Any] | None
    ) -> Element:
        """Replace or clear the stroke properties of one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type not in {"shape", "text", "picture"}:
            raise PptxError(f"element {element_id} does not support stroke edits")

        element.stroke = stroke
        element.dirty = True
        return element

    def set_font(
        self, slide_index: int, element_id: str, patch: dict[str, Any]
    ) -> Element:
        """Apply character formatting changes across runs in one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if not element.text:
            raise PptxError(f"element {element_id} does not carry editable text")

        for paragraph in element.text.paragraphs:
            for run in paragraph.runs:
                for key in (
                    "font_size",
                    "font_family",
                    "color",
                    "bold",
                    "italic",
                    "underline",
                    "strike",
                ):
                    if key in patch:
                        setattr(run, key, patch[key])

        element.dirty = True
        return element

    def set_paragraph_format(
        self,
        slide_index: int,
        element_id: str,
        patch: dict[str, Any],
        paragraph_indices: list[int] | None = None,
    ) -> Element:
        """Apply paragraph formatting changes to selected paragraphs in one element"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if not element.text:
            raise PptxError(f"element {element_id} does not carry editable text")

        if paragraph_indices is None:
            indexes = list(range(len(element.text.paragraphs)))
        else:
            indexes = paragraph_indices

        attributes = {
            "align",
            "level",
            "line_height",
            "line_exact",
            "space_before",
            "space_after",
            "mar_l",
            "indent",
        }
        for index in indexes:
            if not 0 <= index < len(element.text.paragraphs):
                raise PptxError(f"paragraph index {index} is out of range")

            paragraph = element.text.paragraphs[index]
            for key, value in patch.items():
                if key in attributes:
                    setattr(paragraph, key, value)

        element.dirty = True
        return element

    def edit_table_cell(
        self, slide_index: int, element_id: str, row: int, column: int, text: str
    ) -> Element:
        """Replace text in one existing table cell"""

        element = self.require_element(
            slide_index=slide_index,
            element_id=element_id,
        )
        if element.type != "table":
            raise PptxError(f"element {element_id} is not a table")

        if not 0 <= row < len(element.row_heights):
            raise PptxError(f"table row {row} is out of range")

        if not 0 <= column < len(element.col_widths):
            raise PptxError(f"table column {column} is out of range")

        while len(element.rows) <= row:
            element.rows.append([])

        while len(element.rows[row]) <= column:
            element.rows[row].append(
                {
                    "text": TextBody(
                        paragraphs=[Paragraph(runs=[TextRun(text="")])]
                    )
                }
            )

        element.rows[row][column]["text"] = TextBody(
            paragraphs=[Paragraph(runs=[TextRun(text=text)])]
        )
        element.dirty = True
        return element

    def delete_element(self, slide_index: int, element_id: str) -> bool:
        """Remove one element or nested group child from a slide"""

        slide = self.slide(index=slide_index)
        found = _remove(
            elements=slide.elements,
            element_id=element_id,
        )
        if found:
            slide.structure_dirty = True

        return found

    def group(
        self, slide_index: int, element_ids: list[str], name: str | None = None
    ) -> Element:
        """Replace selected sibling elements with a new group while preserving z-order"""

        slide = self.slide(index=slide_index)
        member_ids = set(element_ids)
        if len(member_ids) != len(element_ids):
            raise PptxError("group element ids must be unique")

        members = [element for element in slide.elements if element.id in member_ids]
        if len(members) != len(member_ids):
            raise PptxError("group element was not found or is not top-level")

        if len(members) < 2:
            raise PptxError("group requires at least two top-level elements")

        x0 = min(element.transform.offset.x for element in members)
        y0 = min(element.transform.offset.y for element in members)
        x1 = max(
            element.transform.offset.x + element.transform.offset.cx
            for element in members
        )
        y1 = max(
            element.transform.offset.y + element.transform.offset.cy
            for element in members
        )
        group = _new_element(
            slide=slide,
            kind="group",
            transform={"x": x0, "y": y0, "cx": x1 - x0, "cy": y1 - y0},
            children=members,
            child_offset=EmuRect(x=x0, y=y0, cx=x1 - x0, cy=y1 - y0),
            name=name,
        )
        grouped_elements: list[Element] = []
        group_inserted = False
        for element in slide.elements:
            if element.id in member_ids:
                if not group_inserted:
                    grouped_elements.append(group)
                    group_inserted = True

                continue

            grouped_elements.append(element)

        slide.elements = grouped_elements
        slide.structure_dirty = True
        return group

    def ungroup(self, slide_index: int, group_id: str) -> list[Element]:
        """Replace one group with its child elements at the same z-order position"""

        slide = self.slide(index=slide_index)
        for index, element in enumerate(slide.elements):
            if element.id == group_id and element.type == "group":
                slide.elements[index : index + 1] = element.children
                slide.structure_dirty = True
                return element.children

        raise PptxError(f"group {group_id} was not found")

    def set_slide_background(self, slide_index: int, color: str) -> None:
        """Replace or insert a solid slide background fill"""

        slide = self.slide(index=slide_index)
        slide.background = {"type": "solid", "color": color}
        background = f"<p:bg><p:bgPr><a:solidFill>{_colour_xml(color=color)}</a:solidFill><a:effectLst/></p:bgPr></p:bg>"
        # Matches the opening p:bg tag with optional attributes
        if re.search(pattern=r"<p:bg\b", string=slide.body_prefix):
            # Matches a complete p:bg element with optional attributes and content across lines
            slide.body_prefix, replacements = re.subn(
                pattern=r"<p:bg\b[^>]*>.*?</p:bg>",
                repl=background,
                string=slide.body_prefix,
                flags=re.DOTALL,
            )
            if replacements != 1:
                raise PptxError("slide background entry is invalid")
        else:
            # Matches the opening p:cSld tag that owns the slide background
            c_sld = re.search(pattern=r"<p:cSld\b[^>]*>", string=slide.body_prefix)
            if c_sld is None:
                raise PptxError("slide cSld element is missing")

            c_sld_end = c_sld.end()
            slide.body_prefix = (
                slide.body_prefix[:c_sld_end]
                + background
                + slide.body_prefix[c_sld_end:]
            )

        slide.structure_dirty = True

    def set_slide_hidden(self, slide_index: int, hidden: bool) -> None:
        """Add or remove the slide root show attribute used for hidden slides"""

        slide = self.slide(index=slide_index)

        def repl(match: re.Match[str]) -> str:
            """Replace one slide root opening tag with the requested hidden state"""

            # Matches one show attribute using any OOXML boolean spelling accepted here
            opening_tag = re.sub(
                pattern=r'\s+show="(?:0|1|true|false)"',
                repl="",
                string=match.group(1),
            )
            if hidden:
                opening_tag += ' show="0"'

            return opening_tag + match.group(2)

        # Matches the opening p:sld root tag and captures its closing angle bracket
        slide.body_prefix, replacements = re.subn(
            pattern=r'(<p:sld\b[^>]*?)(>)',
            repl=repl,
            string=slide.body_prefix,
            count=1,
        )
        if replacements != 1:
            raise PptxError("slide root element is missing")

        slide.structure_dirty = True

    def move_slide(self, from_index: int, to_index: int) -> None:
        """Reorder a slide in both the deck model and presentation slide list"""

        if not 0 <= from_index < len(self.deck.slides):
            raise PptxError("source slide index is out of range")

        if not 0 <= to_index < len(self.deck.slides):
            raise PptxError("target slide index is out of range")

        pres_path = "ppt/presentation.xml"
        rels = self.archive.read_rels(part_path=pres_path)
        pres = self.archive.read_text(path=pres_path)
        if pres is None:
            raise PptxError("presentation.xml is missing")

        # Matches every self-closing p:sldId tag in the presentation slide list
        tags = re.findall(pattern=r"<p:sldId\b[^>]*/>", string=pres)
        mapped: dict[str, str] = {}
        for tag in tags:
            # Matches the quoted r:id attribute value inside one p:sldId tag
            rid = re.search(pattern=r'r:id="([^"]+)"', string=tag)
            if rid:
                rel = rels.get(rid.group(1))
                if rel:
                    mapped[
                        resolve_target(base_part=pres_path, target=rel.target)
                    ] = tag

        missing_paths = [
            slide.path for slide in self.deck.slides if slide.path not in mapped
        ]
        if missing_paths:
            raise PptxError("slide relationship is missing")

        slide = self.deck.slides.pop(from_index)
        self.deck.slides.insert(to_index, slide)
        ordered = "".join(mapped[slide.path] for slide in self.deck.slides)
        # Matches the complete contents between p:sldIdLst start and end tags
        pres, replacements = re.subn(
            pattern=r"(<p:sldIdLst>).*?(</p:sldIdLst>)",
            repl=rf"\1{ordered}\2",
            string=pres,
            flags=re.DOTALL,
        )
        if replacements != 1:
            raise PptxError("presentation slide list is missing")

        self.archive.write_text(path=pres_path, content=pres)

    def duplicate_slide(self, source_index: int, clear_text: bool = False) -> Slide:
        """Duplicate one slide and optionally clear editable text content"""

        source = self.slide(index=source_index)
        new_path = self._next_slide_path()
        self.archive.write_text(path=new_path, content=_slide_xml(slide=source))
        source_rels = self.archive.read_rels(part_path=source.path)
        self.archive.write_rels(
            part_path=new_path,
            relationships={
                relation_id: relation
                for relation_id, relation in source_rels.items()
                if not relation.type.endswith("/notesSlide")
            },
        )
        result = self._register_slide(after_index=source_index, new_path=new_path)
        if clear_text:
            for element in _walk(elements=result.elements):
                changed = False
                if element.text:
                    element.text.paragraphs = [
                        Paragraph(runs=[TextRun(text="")])
                    ]
                    changed = True

                for row in element.rows:
                    for cell in row:
                        body = cell.get("text")
                        if isinstance(body, TextBody):
                            body.paragraphs = [Paragraph(runs=[TextRun(text="")])]
                            changed = True

                if changed:
                    element.dirty = True

        return result

    def insert_blank_slide(self, insertion_index: int) -> Slide:
        """Insert a new blank slide at a requested deck position"""

        slide_count = len(self.deck.slides)
        if not 0 <= insertion_index <= slide_count:
            raise PptxError(
                f"insert_blank_slide slide_index {insertion_index} is outside "
                f"insertion range [0, {slide_count}] (use {slide_count} to append)"
            )

        source_index = max(0, insertion_index - 1)
        source = self.slide(index=source_index)
        new_path = self._next_slide_path()
        self.archive.write_text(path=new_path, content=_blank_slide_xml())
        layout = next(
            (
                relation
                for relation in self.archive.read_rels(part_path=source.path).values()
                if relation.type.endswith("/slideLayout")
            ),
            None,
        )
        rels: dict[str, Relationship] = {}
        if layout:
            rels["rId1"] = Relationship(
                id="rId1",
                type=layout.type,
                target=layout.target,
            )

        self.archive.write_rels(part_path=new_path, relationships=rels)
        result = self._register_slide(after_index=source_index, new_path=new_path)
        if insertion_index == 0:
            self.move_slide(from_index=1, to_index=0)

        return result

    def delete_slide(self, index: int) -> Slide:
        """Remove one slide and its presentation metadata and package parts"""

        if len(self.deck.slides) <= 1:
            raise PptxError("cannot delete the last slide")

        slide = self.slide(index=index)
        pres_path = "ppt/presentation.xml"
        rels = self.archive.read_rels(part_path=pres_path)
        relation = next(
            (
                relation
                for relation in rels.values()
                if resolve_target(base_part=pres_path, target=relation.target)
                == slide.path
            ),
            None,
        )
        if relation is None:
            raise PptxError("slide relationship is missing")

        xml = self.archive.read_text(path=pres_path)
        if xml is None:
            raise PptxError("presentation.xml is missing")

        # Matches the self-closing p:sldId tag whose r:id equals the removed slide relationship id
        xml, replacements = re.subn(
            pattern=rf'<p:sldId\b(?=[^>]*r:id="{re.escape(relation.id)}")[^>]*/>',
            repl="",
            string=xml,
        )
        if replacements != 1:
            raise PptxError("slide id entry is missing")

        self.archive.write_text(path=pres_path, content=xml)
        del rels[relation.id]
        self.archive.write_rels(part_path=pres_path, relationships=rels)

        content_types = self.archive.read_text(path="[Content_Types].xml")
        if content_types is None:
            raise PptxError("[Content_Types].xml is missing")

        # Matches the Override entry whose PartName equals the removed slide part
        content_types, replacements = re.subn(
            pattern=rf'<Override\b(?=[^>]*PartName="/{re.escape(slide.path)}")[^>]*/>',
            repl="",
            string=content_types,
        )
        if replacements != 1:
            raise PptxError("slide content type entry is missing")

        self.archive.write_text(path="[Content_Types].xml", content=content_types)

        del self.archive.entries[slide.path]
        relationship_path = rels_path_for(part_path=slide.path)
        if relationship_path in self.archive.entries:
            del self.archive.entries[relationship_path]

        self.deck.slides.pop(index)
        return slide

    def set_slide_size(self, cx: int, cy: int) -> None:
        """Replace presentation dimensions in metadata and the deck model"""

        xml = self.archive.read_text(path="ppt/presentation.xml")
        if xml is None:
            raise PptxError("presentation.xml is missing")

        # Matches the self-closing p:sldSz element that stores presentation dimensions
        xml, replacements = re.subn(
            pattern=r"<p:sldSz\b[^>]*/>",
            repl=f'<p:sldSz cx="{cx}" cy="{cy}"/>',
            string=xml,
        )
        if replacements != 1:
            raise PptxError("presentation slide size is missing")

        self.archive.write_text(path="ppt/presentation.xml", content=xml)
        self.deck.size = SlideSize(cx=cx, cy=cy)

    def to_bytes(self) -> bytes:
        """Serialize dirty slides and return the complete PPTX package bytes"""

        for slide in self.deck.slides:
            if slide.is_dirty:
                self.archive.write_text(
                    path=slide.path,
                    content=_slide_xml(slide=slide),
                )

        return self.archive.to_bytes()
