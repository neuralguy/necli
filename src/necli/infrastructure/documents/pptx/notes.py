from xml.etree import ElementTree as ET

from necli.infrastructure.documents.pptx.archive import (
    PackageArchive,
    Relationship,
    relative_target,
)
from necli.infrastructure.documents.pptx.constants import A_NS, NS, P_NS, R_NS
from necli.infrastructure.documents.pptx.xmlutil import parse_xml, qn, xml_spans


def _notes_body(root: ET.Element) -> ET.Element | None:
    """Find the speaker notes placeholder rather than headers or slide numbers"""
    for shape in root.findall(path="p:cSld/p:spTree/p:sp", namespaces=NS):
        placeholder = shape.find(path="p:nvSpPr/p:nvPr/p:ph", namespaces=NS)
        if placeholder is not None and placeholder.get(key="type") == "body":
            return shape

    return None


def read_notes(archive: PackageArchive, slide_path: str) -> str | None:
    """Read notes paragraphs and soft line breaks from the slide's notes part"""
    path = archive.related_part(part_path=slide_path, kind="notesSlide")
    if path is None:
        return None

    xml = archive.read_text(path=path)
    if xml is None:
        raise ValueError("speaker notes part is missing")

    shape = _notes_body(root=parse_xml(xml=xml))
    if shape is None:
        return ""

    paragraphs = []
    for paragraph in shape.findall(path="p:txBody/a:p", namespaces=NS):
        pieces = []
        for child in paragraph:
            if child.tag == qn(prefix="a", local="br"):
                pieces.append("\n")
            else:
                pieces.append(child.findtext(path="a:t", default="", namespaces=NS))

        paragraphs.append("".join(pieces))

    return "\n".join(paragraphs)


def _notes_shell(kind: str, presentation: ET.Element) -> ET.Element:
    """Lay out the slide thumbnail and text on the presentation's portrait notes page"""
    page = presentation.find(path="p:notesSz", namespaces=NS)
    slide = presentation.find(path="p:sldSz", namespaces=NS)
    width, height = int(page.attrib["cx"]), int(page.attrib["cy"])
    slide_width, slide_height = 4, 3
    if slide is not None:
        slide_width, slide_height = int(slide.attrib["cx"]), int(slide.attrib["cy"])

    margin = min(width, height) // 12
    thumbnail_width = min(width - 2 * margin, (height // 2 - margin) * slide_width // slide_height)
    thumbnail_height = thumbnail_width * slide_height // slide_width
    notes_top = margin * 2 + thumbnail_height
    tree = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
    placeholders = (
        (2, "sldImg", "Slide image", (width - thumbnail_width) // 2, margin, thumbnail_width, thumbnail_height),
        (3, "body", "Speaker notes", margin, notes_top, width - 2 * margin, height - notes_top - margin),
    )
    for identifier, placeholder, label, x, y, cx, cy in placeholders:
        geometry = f'<a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        text = ""
        if placeholder == "body":
            text = '<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody>'

        tree += f'<p:sp><p:nvSpPr><p:cNvPr id="{identifier}" name="{label}"/><p:cNvSpPr/><p:nvPr><p:ph type="{placeholder}" idx="{identifier}"/></p:nvPr></p:nvSpPr><p:spPr>{geometry}</p:spPr>{text}</p:sp>'

    color_map = '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
    if kind == "notesMaster":
        color_map = '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:notesStyle><a:lvl1pPr><a:defRPr sz="1400"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill></a:defRPr></a:lvl1pPr></p:notesStyle>'

    return parse_xml(xml=f'<p:{kind} xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree>{tree}</p:spTree></p:cSld>{color_map}</p:{kind}>')


def _notes_master(archive: PackageArchive, slide_path: str, xml: str, root: ET.Element) -> str:
    """Reuse the presentation notes master or register one with the slide's theme"""
    presentation = "ppt/presentation.xml"
    path = archive.related_part(part_path=presentation, kind="notesMaster")
    if path is not None:
        return path

    theme = archive.resolve_slide_chain(slide_path=slide_path)["theme_path"]
    if theme is None:
        raise ValueError("speaker notes require a presentation and theme")

    path = archive.next_part(stem="ppt/notesMasters/notesMaster", extension="xml")
    archive.set_content_type(part_path=path, content_type="application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml")
    archive.write_text(path=path, content=ET.tostring(element=_notes_shell(kind="notesMaster", presentation=root), encoding="unicode"))
    archive.relate(part_path=path, kind="theme", target=theme)
    relation = archive.relate(part_path=presentation, kind="notesMaster", target=path)
    spans = xml_spans(xml=xml)
    position = next((span.start for span in spans if span.depth == 1 and span.name in {f"{P_NS}}}{name}" for name in ("handoutMasterIdLst", "sldIdLst", "sldSz", "notesSz")}), spans[0].close_start)
    listing = f'<p:notesMasterIdLst xmlns:p="{P_NS}" xmlns:r="{R_NS}"><p:notesMasterId r:id="{relation.id}"/></p:notesMasterIdLst>'
    archive.write_text(path=presentation, content=xml[:position] + listing + xml[position:])
    return path


def write_notes(archive: PackageArchive, slide_path: str, text: str) -> None:
    """Replace only the speaker notes text and create the notes parts when absent"""
    path = archive.related_part(part_path=slide_path, kind="notesSlide")
    if path is None:
        presentation_xml = archive.read_text(path="ppt/presentation.xml")
        if presentation_xml is None:
            raise ValueError("speaker notes require a presentation")

        presentation = parse_xml(xml=presentation_xml)
        master_path = _notes_master(archive=archive, slide_path=slide_path, xml=presentation_xml, root=presentation)
        path = archive.next_part(stem="ppt/notesSlides/notesSlide", extension="xml")
        archive.set_content_type(part_path=path, content_type="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml")
        archive.relate(part_path=slide_path, kind="notesSlide", target=path)
        archive.relate(part_path=path, kind="notesMaster", target=master_path)
        archive.relate(part_path=path, kind="slide", target=slide_path)
        root = _notes_shell(kind="notes", presentation=presentation)
    else:
        xml = archive.read_text(path=path)
        if xml is None:
            raise ValueError("speaker notes part is missing")

        root = parse_xml(xml=xml)

    shape = _notes_body(root=root)
    if shape is None:
        raise ValueError("notes slide does not have a speaker notes placeholder")

    body = shape.find(path="p:txBody", namespaces=NS)
    if body is None:
        body = ET.SubElement(shape, qn(prefix="p", local="txBody"))
        ET.SubElement(body, qn(prefix="a", local="bodyPr"))

    for paragraph in body.findall(path="a:p", namespaces=NS):
        body.remove(paragraph)

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        paragraph = ET.SubElement(body, qn(prefix="a", local="p"))
        run = ET.SubElement(paragraph, qn(prefix="a", local="r"))
        ET.SubElement(run, qn(prefix="a", local="t")).text = line

    archive.write_text(path=path, content=ET.tostring(element=root, encoding="unicode"))


def duplicate_notes(archive: PackageArchive, source: str, destination: str) -> None:
    """Duplicate the notes part and retarget its backlink to the new slide"""
    path = archive.related_part(part_path=source, kind="notesSlide")
    if path is None:
        return

    new_path = archive.next_part(stem="ppt/notesSlides/notesSlide", extension="xml")
    archive.set_content_type(part_path=new_path, content_type="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml")
    archive.entries[new_path] = archive.entries[path]
    relationships = archive.read_rels(part_path=path)
    for r_id, relation in relationships.items():
        if relation.type.endswith("/slide") and relation.target_mode != "External":
            relationships[r_id] = Relationship(id=r_id, type=relation.type, target=relative_target(base_part=new_path, target_part=destination))

    archive.write_rels(part_path=new_path, relationships=relationships)
    archive.relate(part_path=destination, kind="notesSlide", target=new_path)
