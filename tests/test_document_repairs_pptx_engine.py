import xml.etree.ElementTree as ET

import pytest

from necli.infrastructure.documents.pptx.archive import Relationship, rels_path_for
from necli.infrastructure.documents.pptx.constants import NS, R_NS
from necli.infrastructure.documents.pptx.engine import PptxDocument, PptxError
from necli.infrastructure.documents.pptx.models import EmuRect
from necli.infrastructure.documents.pptx.operations import apply_operation

pytestmark = pytest.mark.unit


def test_literal_replacement_and_roundtrip():
    doc = PptxDocument.create_blank()
    doc.add_text(slide_index=0, text="hello")
    assert doc.replace_all(search="hello", replacement=r"\1\new") == 1
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    assert reopened.slide(index=0).elements[0].text.paragraphs[0].runs[0].text == r"\1\new"


def test_media_dedup_and_validation():
    doc = PptxDocument.create_blank()
    first = doc.add_picture(slide_index=0, image=b"image", extension="png")
    second = doc.add_picture(slide_index=0, image=b"image", extension="png")
    assert first.media_ref == second.media_ref
    with pytest.raises(PptxError):
        doc.add_picture(slide_index=0, image=b"x", extension='png"/><evil')
    with pytest.raises(PptxError):
        doc.set_slide_background(slide_index=0, color="GGGGGG")
    assert doc.slide(index=0).background is None


def test_hide_existing_show_and_table_format():
    doc = PptxDocument.create_blank()
    slide = doc.slide(index=0)
    slide.body_prefix = slide.body_prefix.replace("<p:sld ", "<p:sld show='True' ", 1)
    doc.set_slide_hidden(slide_index=0, hidden=True)
    table = doc.add_table(slide_index=0, rows=[["before"]])
    run = table.rows[0][0]["text"].paragraphs[0].runs[0]
    run.bold = True
    doc.edit_table_cell(slide_index=0, element_id=table.id, row=0, column=0, text="after")
    assert run.bold and run.text == "after"
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    assert reopened.slide(index=0).elements[0].rows[0][0]["text"].paragraphs[0].runs[0].bold
    ET.fromstring(doc.archive.read_text(path=slide.path))


def test_ungroup_maps_coordinates_and_gap():
    doc = PptxDocument.create_blank()
    a = doc.add_shape(slide_index=0, transform={"x": 100, "y": 100, "cx": 10, "cy": 10})
    b = doc.add_shape(slide_index=0, transform={"x": 120, "y": 100, "cx": 10, "cy": 10})
    group = doc.group(slide_index=0, element_ids=[a.id, b.id])
    group.child_offset = EmuRect(x=0, y=0, cx=30, cy=10)
    group.anchor.gap_after = "\n  "
    doc.ungroup(slide_index=0, group_id=group.id)
    assert a.transform.offset.x == 200
    assert b.anchor.gap_after == "\n  "


def test_invalid_dimensions_and_table_widths():
    doc = PptxDocument.create_blank()
    with pytest.raises(PptxError):
        doc.set_slide_size(cx=0, cy=1)
    with pytest.raises(PptxError):
        doc.add_table(slide_index=0, rows=[[1, 2]], col_widths=[10])


def _source_slide(content):
    """Open a generated package containing the supplied slide drawing XML"""

    doc = PptxDocument.create_blank()
    path = doc.slide(index=0).path
    xml = doc.archive.read_text(path=path)
    doc.archive.write_text(path=path, content=xml.replace("</p:spTree>", content + "</p:spTree>"))
    return PptxDocument.open_bytes(data=doc.archive.to_bytes())


def test_dirty_shapes_and_picture_preserve_unmodeled_xml_after_save():
    """Keep custom geometry, effects, fill attributes, links, and image effects"""

    shape = '''<p:sp><p:nvSpPr><p:cNvPr id="4" name="custom"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="1" y="2"/><a:ext cx="3" cy="4"/></a:xfrm><a:custGeom><a:avLst/><a:pathLst/></a:custGeom><a:gradFill flip="xy" rotWithShape="0"><a:gsLst/></a:gradFill><a:effectLst><a:blur rad="3"/></a:effectLst></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr b="1"/></a:pPr><a:r><a:rPr baseline="30000"><a:hlinkClick action="ppaction://nextslide"/></a:rPr><a:t>old</a:t></a:r><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'''
    picture = '''<p:pic><p:nvPicPr><p:cNvPr id="5"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill dpi="96"><a:blip r:link="rId7"><a:grayscl/><a:alphaModFix amt="50000"/></a:blip><a:tile/></p:blipFill><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="4" cy="4"/></a:xfrm><a:custGeom><a:avLst/><a:pathLst/></a:custGeom><a:effectLst><a:blur rad="8"/></a:effectLst></p:spPr></p:pic>'''
    doc = _source_slide(content=shape + picture)
    doc.set_text(slide_index=0, element_id="4", text="changed", replace_all=False)
    doc.transform(slide_index=0, element_id="4", patch={"x": 42})
    doc.transform(slide_index=0, element_id="5", patch={"x": 99})
    apply_operation(document=doc, op={"op": "set_picture_opacity", "slide_index": 0, "element_id": "5", "opacity": 0.75})
    saved = doc.to_bytes()
    reopened = PptxDocument.open_bytes(data=saved)
    root = ET.fromstring(reopened.archive.read_text(path=reopened.slide(index=0).path))
    shapes = root.findall(".//p:sp", NS)
    assert shapes[0].find("p:spPr/a:custGeom", NS) is not None
    assert shapes[0].find("p:spPr/a:gradFill", NS).attrib == {"flip": "xy", "rotWithShape": "0"}
    assert shapes[0].find("p:spPr/a:effectLst/a:blur", NS).get("rad") == "3"
    run = reopened.slide(index=0).elements[0].text.paragraphs[0].runs[0]
    assert (run.text, run.baseline, run.hyperlink, run.hyperlink_action) == ("changed", 0.3, None, "ppaction://nextslide")
    pic = root.find(".//p:pic", NS)
    assert pic.find("p:blipFill/a:blip", NS).get(f"{{{R_NS}}}link") == "rId7"
    assert pic.find("p:blipFill/a:blip/a:grayscl", NS) is not None
    assert pic.find("p:blipFill/a:tile", NS) is not None
    assert pic.find("p:blipFill/a:blip/a:alphaModFix", NS).get("amt") == "75000"
    assert pic.find("p:spPr/a:custGeom", NS) is not None
    assert pic.find("p:spPr/a:effectLst/a:blur", NS).get("rad") == "8"


def test_merged_table_cell_edit_preserves_both_merge_directions():
    """Retain horizontal and vertical continuation attributes during a cell edit"""

    doc = PptxDocument.create_blank()
    table = doc.add_table(slide_index=0, rows=[["a", "b"], ["c", "d"]])
    table.rows[0][0]["row_span"] = 2
    table.rows[0][0]["grid_span"] = 2
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    cells = reopened.slide(index=0).elements[0].rows
    assert (cells[0][1]["h_merge"], cells[1][0]["v_merge"], cells[1][1]["h_merge"], cells[1][1]["v_merge"]) == (True, True, True, True)
    reopened.edit_table_cell(slide_index=0, element_id=table.id, row=0, column=0, text="new")
    saved = PptxDocument.open_bytes(data=reopened.to_bytes())
    cells = saved.slide(index=0).elements[0].rows
    assert cells[0][0]["text"].paragraphs[0].runs[0].text == "new"
    assert (cells[0][0]["row_span"], cells[0][0]["grid_span"], cells[0][1]["h_merge"], cells[1][0]["v_merge"], cells[1][1]["h_merge"], cells[1][1]["v_merge"]) == (2, 2, True, True, True, True)


def test_group_gap_and_dirty_slide_duplication_roundtrip():
    """Preserve group source gaps and duplicate unsaved child modifications"""

    child = '<p:sp><p:nvSpPr><p:cNvPr id="8"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1" cy="1"/></a:xfrm><a:custGeom><a:avLst/><a:pathLst/></a:custGeom></p:spPr></p:sp>'
    group = '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="7"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="10" cy="10"/><a:chOff x="0" y="0"/><a:chExt cx="10" cy="10"/></a:xfrm></p:grpSpPr>' + child + '<!--kept-gap--><p:extLst/></p:grpSp>'
    doc = _source_slide(content=group)
    doc.transform(slide_index=0, element_id="8", patch={"x": 6})
    doc.duplicate_slide(source_index=0)
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    for slide in reopened.deck.slides:
        xml = reopened.archive.read_text(path=slide.path)
        assert '<!--kept-gap--><p:extLst/>' in xml
        assert slide.elements[0].children[0].transform.offset.x == 6
        assert ET.fromstring(xml).find(".//a:custGeom", NS) is not None


def test_delete_slide_removes_only_unreferenced_notes_media_and_overrides():
    """Remove orphaned package parts and preserve media shared with another slide"""

    doc = PptxDocument.create_blank()
    own = doc.add_picture(slide_index=0, image=b"own", extension="png")
    shared = doc.add_picture(slide_index=0, image=b"shared", extension="png")
    doc.duplicate_slide(source_index=0)
    second = doc.slide(index=1)
    rels = doc.archive.read_rels(part_path=second.path)
    for key, rel in list(rels.items()):
        if rel.target.endswith("image1.png"):
            del rels[key]
    doc.archive.write_rels(part_path=second.path, relationships=rels)
    first = doc.slide(index=0)
    rels = doc.archive.read_rels(part_path=first.path)
    rels["rId99"] = Relationship(id="rId99", type=R_NS + "/notesSlide", target="../notesSlides/notesSlide1.xml")
    doc.archive.write_rels(part_path=first.path, relationships=rels)
    note = "ppt/notesSlides/notesSlide1.xml"
    doc.archive.write_text(path=note, content='<notes xmlns="urn:notes"/>')
    doc.archive.write_rels(part_path=note, relationships={"rId1": Relationship(id="rId1", type=R_NS + "/slide", target="../slides/slide1.xml")})
    types = doc.archive.read_text(path="[Content_Types].xml").replace("</Types>", f'<Override PartName="/{note}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/></Types>')
    doc.archive.write_text(path="[Content_Types].xml", content=types)
    doc.delete_slide(index=0)
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    assert own.media_ref not in reopened.archive.entries
    assert shared.media_ref in reopened.archive.entries
    assert note not in reopened.archive.entries
    assert rels_path_for(part_path=note) not in reopened.archive.entries
    assert note not in reopened.archive.read_text(path="[Content_Types].xml")


def test_alternative_prefixes_and_expanded_slide_ids_support_real_edits():
    """Edit and reorder a package using nonstandard namespace prefixes"""

    doc = PptxDocument.create_blank()
    shape = doc.add_shape(slide_index=0, text="before")
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    for path in ("ppt/presentation.xml", "ppt/slides/slide1.xml"):
        xml = doc.archive.read_text(path=path)
        xml = xml.replace("xmlns:p=", "xmlns:q=").replace("<p:", "<q:").replace("</p:", "</q:").replace("xmlns:r=", "xmlns:z=").replace("r:id=", "z:id=")
        if path.endswith("presentation.xml"):
            xml = xml.replace('id="256" z:id="rId2"/>', 'id="256" z:id="rId2"></q:sldId>')
        doc.archive.write_text(path=path, content=xml)
    doc = PptxDocument.open_bytes(data=doc.archive.to_bytes())
    doc.set_text(slide_index=0, element_id=shape.id, text="after", replace_all=False)
    doc.set_slide_hidden(slide_index=0, hidden=True)
    doc.set_slide_background(slide_index=0, color="123456")
    doc.set_slide_size(cx=100, cy=200)
    doc.duplicate_slide(source_index=0)
    doc.move_slide(from_index=0, to_index=1)
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    assert len(reopened.deck.slides) == 2
    assert (reopened.deck.size.cx, reopened.deck.size.cy) == (100, 200)
    assert [slide.elements[0].text.paragraphs[0].runs[0].text for slide in reopened.deck.slides] == ["after", "after"]
    assert all(ET.fromstring(reopened.archive.read_text(path=slide.path)).get("show") == "0" for slide in reopened.deck.slides)
    reopened.delete_slide(index=0)
    assert len(PptxDocument.open_bytes(data=reopened.to_bytes()).deck.slides) == 1


def test_self_closing_properties_survive_combined_edits():
    """Apply multiple edits to self-closing XML properties without losing any"""

    shape = '<p:sp><p:nvSpPr><p:cNvPr id="4"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/></p:sp>'
    picture = '<p:pic><p:nvPicPr><p:cNvPr id="5"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rId4"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr/></p:pic>'
    doc = _source_slide(content=shape + picture)
    doc.transform(slide_index=0, element_id="4", patch={"x": 25})
    doc.set_fill(slide_index=0, element_id="4", fill={"type": "solid", "color": "#ABCDEF"})
    doc.transform(slide_index=0, element_id="5", patch={"x": 50})
    apply_operation(document=doc, op={"op": "set_picture_opacity", "slide_index": 0, "element_id": "5", "opacity": 0.5})
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    assert reopened.slide(index=0).elements[0].transform.offset.x == 25
    assert reopened.slide(index=0).elements[0].fill == {"type": "solid", "color": "#ABCDEF"}
    assert reopened.slide(index=0).elements[1].transform.offset.x == 50
    assert reopened.slide(index=0).elements[1].opacity == 0.5


def test_rotated_flipped_group_ungroups_with_saved_positions():
    """Compose group rotation and reflection with child transforms before saving"""

    doc = PptxDocument.create_blank()
    a = doc.add_shape(slide_index=0, transform={"x": 0, "y": 0, "cx": 20, "cy": 20})
    b = doc.add_shape(slide_index=0, transform={"x": 80, "y": 0, "cx": 20, "cy": 20})
    group = doc.group(slide_index=0, element_ids=[a.id, b.id])
    doc.transform(slide_index=0, element_id=group.id, patch={"rot": 5400000, "flip_h": True})
    doc.ungroup(slide_index=0, group_id=group.id)
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    first, second = reopened.slide(index=0).elements
    assert (first.transform.offset.x, first.transform.offset.y, first.transform.rot, first.transform.flip_h) == (40, 40, 5400000, True)
    assert (second.transform.offset.x, second.transform.offset.y, second.transform.rot, second.transform.flip_h) == (40, -40, 5400000, True)


def test_spacing_and_font_edits_preserve_run_properties():
    """Serialize formatting edits without discarding unmodeled run properties"""

    doc = PptxDocument.create_blank()
    element = doc.add_text(slide_index=0, text="formatted")
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    doc.set_font(slide_index=0, element_id=element.id, patch={"bold": False, "font_family": "Example", "color": "#ABCDEF"})
    doc.set_paragraph_format(slide_index=0, element_id=element.id, patch={"line_height": 125, "space_before": 6})
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    paragraph = reopened.slide(index=0).elements[0].text.paragraphs[0]
    assert (paragraph.line_height, paragraph.space_before) == (125, 6)
    assert (paragraph.runs[0].bold, paragraph.runs[0].font_family, paragraph.runs[0].color) == (False, "Example", "#ABCDEF")


def test_table_rowspan_continuations_and_missing_text_body():
    """Synthesize missing vertical continuations and create an absent cell text body"""

    doc = PptxDocument.create_blank()
    table = doc.add_table(slide_index=0, rows=[["origin"], ["continued"]])
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    path = doc.slide(index=0).path
    xml = doc.archive.read_text(path=path)
    xml = xml.replace('<a:tc>', '<a:tc rowSpan="2">', 1)
    root = ET.fromstring(xml)
    cells = root.findall('.//a:tc', NS)
    second_body = cells[1].find('a:txBody', NS)
    cells[1].remove(second_body)
    doc.archive.write_text(path=path, content=ET.tostring(root, encoding='unicode'))
    doc = PptxDocument.open_bytes(data=doc.archive.to_bytes())
    assert doc.slide(index=0).elements[0].rows[1][0]['v_merge'] is True
    doc.edit_table_cell(slide_index=0, element_id=table.id, row=1, column=0, text='added')
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    cells = reopened.slide(index=0).elements[0].rows
    assert cells[1][0]['v_merge'] is True
    assert cells[1][0]['text'].paragraphs[0].runs[0].text == 'added'
    root = ET.fromstring(reopened.archive.read_text(path=path))
    assert root.findall('.//a:tc', NS)[1].get('vMerge') == '1'


def test_generated_drawings_and_media_with_alternative_namespaces():
    """Add generated shapes and media to a slide with unrelated source prefixes"""

    doc = PptxDocument.create_blank()
    path = doc.slide(index=0).path
    xml = doc.archive.read_text(path=path).replace('xmlns:p=', 'xmlns:q=').replace('<p:', '<q:').replace('</p:', '</q:')
    types = doc.archive.read_text(path='[Content_Types].xml')
    types = types.replace('xmlns="http://schemas.openxmlformats.org/package/2006/content-types"', 'xmlns:ct="http://schemas.openxmlformats.org/package/2006/content-types"')
    types = types.replace('<Types', '<ct:Types').replace('</Types', '</ct:Types').replace('<Default', '<ct:Default').replace('<Override', '<ct:Override')
    doc.archive.write_text(path=path, content=xml)
    doc.archive.write_text(path='[Content_Types].xml', content=types)
    doc = PptxDocument.open_bytes(data=doc.archive.to_bytes())
    doc.add_text(slide_index=0, text='generated')
    doc.add_picture(slide_index=0, image=b'PNG', extension='png')
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    assert [element.type for element in reopened.slide(index=0).elements] == ['text', 'picture']
    assert reopened.slide(index=0).elements[0].text.paragraphs[0].runs[0].text == 'generated'
    assert reopened.archive.read_bytes(path=reopened.slide(index=0).elements[1].media_ref) == b'PNG'
    content = ET.fromstring(reopened.archive.read_text(path='[Content_Types].xml'))
    assert sum(child.get('Extension') == 'png' for child in content) == 1


def test_group_and_ungroup_preserve_root_declared_namespaces():
    """Move a shape with inherited namespace prefixes across group boundaries"""

    doc = PptxDocument.create_blank()
    path = doc.slide(index=0).path
    xml = doc.archive.read_text(path=path).replace('<p:sld ', '<p:sld xmlns:custom="urn:custom" ')
    child = '<p:sp><p:nvSpPr><p:cNvPr id="5"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/><p:extLst><p:ext uri="x"><custom:data/></p:ext></p:extLst></p:sp>'
    group = '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="4"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="10" cy="10"/><a:chOff x="0" y="0"/><a:chExt cx="10" cy="10"/></a:xfrm></p:grpSpPr>' + child + '</p:grpSp>'
    xml = xml.replace('</p:spTree>', group + '</p:spTree>')
    doc.archive.write_text(path=path, content=xml)
    doc = PptxDocument.open_bytes(data=doc.archive.to_bytes())
    doc.ungroup(slide_index=0, group_id='4')
    doc.add_shape(slide_index=0)
    doc.group(slide_index=0, element_ids=['5', '6'])
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    root = ET.fromstring(reopened.archive.read_text(path=path))
    assert root.find('.//{urn:custom}data') is not None
    assert reopened.slide(index=0).elements[0].children[0].id == '5'


def test_gradient_edit_keeps_unmodeled_gradient_attributes():
    """Retain gradient flip and rotation flags when changing gradient stops"""

    shape = '<p:sp><p:nvSpPr><p:cNvPr id="4"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:gradFill flip="xy" rotWithShape="0"><a:gsLst/></a:gradFill></p:spPr></p:sp>'
    doc = _source_slide(content=shape)
    doc.set_fill(slide_index=0, element_id='4', fill={'type': 'gradient', 'angle': 45, 'stops': [{'pos': 0, 'color': '#000000'}, {'pos': 1, 'color': '#FFFFFF'}]})
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    gradient = ET.fromstring(reopened.archive.read_text(path=reopened.slide(index=0).path)).find('.//a:gradFill', NS)
    assert gradient.attrib == {'flip': 'xy', 'rotWithShape': '0'}
    assert len(gradient.findall('a:gsLst/a:gs', NS)) == 2


def test_clear_text_retains_empty_paragraph_and_field_properties():
    """Clear duplicated text without rewriting paragraph properties or fields"""

    shape = '''<p:sp><p:nvSpPr><p:cNvPr id="4"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr algn="ctr"/><a:endParaRPr lang="fr-FR"/></a:p><a:p><a:fld id="{12345678-0000-0000-0000-000000000000}" type="slidenum"><a:rPr/><a:t>42</a:t></a:fld><a:br/><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'''
    doc = _source_slide(content=shape)
    doc.duplicate_slide(source_index=0, clear_text=True)
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    root = ET.fromstring(reopened.archive.read_text(path=reopened.slide(index=1).path))
    paragraphs = root.findall('.//p:txBody/a:p', NS)
    assert paragraphs[0].find('a:pPr', NS).get('algn') == 'ctr'
    assert paragraphs[0].find('a:endParaRPr', NS).get('lang') == 'fr-FR'
    assert paragraphs[1].find('a:fld', NS).get('id') == '{12345678-0000-0000-0000-000000000000}'
    assert paragraphs[1].find('a:fld/a:t', NS).text is None
    assert paragraphs[1].find('a:br', NS) is None
    assert paragraphs[1].find('a:endParaRPr', NS).get('lang') == 'en-US'


def test_transform_retains_unmodeled_transform_children_and_attributes():
    """Preserve vendor transform metadata while changing coordinates"""

    shape = '<p:sp><p:nvSpPr><p:cNvPr id="4"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm custom="keep"><a:off x="1" y="2" custom="offset"/><a:ext cx="3" cy="4"/><a:extLst><a:ext uri="keep"/></a:extLst></a:xfrm></p:spPr></p:sp>'
    doc = _source_slide(content=shape)
    doc.transform(slide_index=0, element_id='4', patch={'x': 42})
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    xfrm = ET.fromstring(reopened.archive.read_text(path=reopened.slide(index=0).path)).find('.//p:sp/p:spPr/a:xfrm', NS)
    assert xfrm.get('custom') == 'keep'
    assert xfrm.find('a:off', NS).attrib == {'x': '42', 'y': '2', 'custom': 'offset'}
    assert xfrm.find('a:extLst/a:ext', NS).get('uri') == 'keep'


def test_ungroup_nonuniform_scale_with_quarter_turn_child():
    """Scale rotated child dimensions along their transformed axes"""

    doc = PptxDocument.create_blank()
    first = doc.add_shape(slide_index=0, transform={'x': 0, 'y': 0, 'cx': 20, 'cy': 10, 'rot': 5400000})
    second = doc.add_shape(slide_index=0, transform={'x': 40, 'y': 0, 'cx': 20, 'cy': 10})
    group = doc.group(slide_index=0, element_ids=[first.id, second.id])
    doc.transform(slide_index=0, element_id=group.id, patch={'cx': 120, 'cy': 10})
    doc.ungroup(slide_index=0, group_id=group.id)
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    first = reopened.slide(index=0).elements[0]
    assert (first.transform.offset.cx, first.transform.offset.cy, first.transform.rot) == (20, 20, 5400000)


def _repair_shape(identifier):
    return f'<p:sp><p:nvSpPr><p:cNvPr id="{identifier}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:sp>'


def _slide_root(doc):
    return ET.fromstring(doc.archive.read_text(path=doc.slide(index=0).path))


def test_delete_sole_shape_retains_trailing_xml_and_allows_later_insertion():
    doc = _source_slide(content=_repair_shape(4) + '<!--sole-gap--><p:extLst><p:ext uri="slide"/></p:extLst>')
    assert doc.delete_element(slide_index=0, element_id='4')
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    assert not doc.slide(index=0).elements
    xml = doc.archive.read_text(path=doc.slide(index=0).path)
    assert '<!--sole-gap--><p:extLst>' in xml
    assert _slide_root(doc).find('./p:cSld/p:spTree/p:extLst/p:ext', NS).get('uri') == 'slide'

    doc.add_shape(slide_index=0)
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    tree = _slide_root(doc).find('./p:cSld/p:spTree', NS)
    assert [child.tag for child in tree][-2:] == [f"{{{NS['p']}}}sp", f"{{{NS['p']}}}extLst"]
    assert tree.find('p:extLst/p:ext', NS).get('uri') == 'slide'


def test_deleting_first_element_keeps_gap_before_next_sibling():
    doc = _source_slide(content=_repair_shape(4) + '<!--between-shapes-->' + _repair_shape(5) + '<!--last-gap--><p:extLst><p:ext uri="slide"/></p:extLst>')
    assert doc.delete_element(slide_index=0, element_id='4')
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    xml = doc.archive.read_text(path=doc.slide(index=0).path)
    assert xml.index('<!--between-shapes-->') < xml.index('<p:sp>')
    assert [element.id for element in doc.slide(index=0).elements] == ['5']
    assert doc.delete_element(slide_index=0, element_id='5')
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    xml = doc.archive.read_text(path=doc.slide(index=0).path)
    assert '<!--between-shapes-->' in xml and '<!--last-gap-->' in xml
    assert _slide_root(doc).find('./p:cSld/p:spTree/p:extLst/p:ext', NS).get('uri') == 'slide'


def test_nested_child_deletion_keeps_gaps_in_the_original_group():
    group = '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="3"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>' + _repair_shape(4) + '<!--inside-between-->' + _repair_shape(5) + '<!--inside-last--><p:extLst><p:ext uri="group"/></p:extLst></p:grpSp>'
    doc = _source_slide(content=group + '<!--outside--><p:extLst><p:ext uri="slide"/></p:extLst>')
    assert doc.delete_element(slide_index=0, element_id='4')
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    xml = doc.archive.read_text(path=doc.slide(index=0).path)
    assert xml.index('<!--inside-between-->') < xml.index('<p:sp>')
    group_node = _slide_root(doc).find('./p:cSld/p:spTree/p:grpSp', NS)
    assert group_node.find('p:extLst/p:ext', NS).get('uri') == 'group'
    assert doc.delete_element(slide_index=0, element_id='5')
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    doc.transform(slide_index=0, element_id='3', patch={'x': 10})
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    tree = _slide_root(doc).find('./p:cSld/p:spTree', NS)
    assert tree.find('p:grpSp/p:extLst/p:ext', NS).get('uri') == 'group'
    assert tree.find('p:extLst/p:ext', NS).get('uri') == 'slide'
    xml = doc.archive.read_text(path=doc.slide(index=0).path)
    assert '<!--inside-between-->' in xml and '<!--inside-last-->' in xml


def test_grouping_preserves_container_gaps_and_trailing_extensions():
    content = _repair_shape(4) + '<!--outside-before-->' + _repair_shape(5) + '<!--between-members-->' + _repair_shape(6) + '<!--outside-after--><p:extLst><p:ext uri="slide"/></p:extLst>'
    doc = _source_slide(content=content)
    group = doc.group(slide_index=0, element_ids=['6', '5'])
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    assert [element.id for element in doc.slide(index=0).elements] == ['4', group.id]
    assert [element.id for element in doc.slide(index=0).elements[1].children] == ['5', '6']
    tree = _slide_root(doc).find('./p:cSld/p:spTree', NS)
    assert tree.find('p:extLst/p:ext', NS).get('uri') == 'slide'
    assert tree.find('p:grpSp/p:extLst', NS) is None
    xml = doc.archive.read_text(path=doc.slide(index=0).path)
    assert xml.index('</p:grpSp>') < xml.index('<!--between-members-->') < xml.index('<!--outside-after-->')
    doc.transform(slide_index=0, element_id='5', patch={'x': 55})
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    assert _slide_root(doc).find('./p:cSld/p:spTree/p:extLst/p:ext', NS).get('uri') == 'slide'


def test_grouping_a_dirty_group_keeps_its_source_gaps_once():
    inner = '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="3"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>' + _repair_shape(4) + '<!--nested-gap-->' + _repair_shape(5) + '<p:extLst><p:ext uri="inner"/></p:extLst></p:grpSp>'
    doc = _source_slide(content=inner + _repair_shape(6) + '<p:extLst><p:ext uri="slide"/></p:extLst>')
    assert doc.delete_element(slide_index=0, element_id='4')
    doc.group(slide_index=0, element_ids=['3', '6'])
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    xml = doc.archive.read_text(path=doc.slide(index=0).path)
    assert xml.count('<!--nested-gap-->') == 1
    tree = _slide_root(doc).find('./p:cSld/p:spTree', NS)
    assert tree.find('p:extLst/p:ext', NS).get('uri') == 'slide'
    assert tree.find('p:grpSp/p:grpSp/p:extLst/p:ext', NS).get('uri') == 'inner'
    doc.transform(slide_index=0, element_id='5', patch={'x': 77})
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    assert doc.archive.read_text(path=doc.slide(index=0).path).count('<!--nested-gap-->') == 1
    assert doc.slide(index=0).elements[0].children[0].children[0].transform.offset.x == 77


def test_ungroup_keeps_namespace_declared_only_on_original_group():
    child = '<p:sp><p:nvSpPr><p:cNvPr id="5"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/><p:extLst><p:ext uri="x"><vendor:data/></p:ext></p:extLst></p:sp>'
    group = '<p:grpSp xmlns:vendor="urn:vendor"><p:nvGrpSpPr><p:cNvPr id="4"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>' + child + '</p:grpSp>'
    doc = _source_slide(content=group)
    doc.transform(slide_index=0, element_id='5', patch={'x': 14})
    doc.ungroup(slide_index=0, group_id='4')
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    assert _slide_root(doc).find('.//{urn:vendor}data') is not None
    assert doc.slide(index=0).elements[0].transform.offset.x == 14


def test_noncontiguous_grouping_is_rejected_without_mutating_the_slide():
    doc = _source_slide(content=_repair_shape(4) + _repair_shape(5) + _repair_shape(6))
    before = doc.archive.read_text(path=doc.slide(index=0).path)
    anchors = [(element.anchor.original_xml, element.anchor.gap_after) for element in doc.slide(index=0).elements]
    with pytest.raises(PptxError, match='contiguous'):
        doc.group(slide_index=0, element_ids=['6', '4'])
    assert [(element.anchor.original_xml, element.anchor.gap_after) for element in doc.slide(index=0).elements] == anchors
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    assert [element.id for element in doc.slide(index=0).elements] == ['4', '5', '6']
    assert doc.archive.read_text(path=doc.slide(index=0).path) == before


def test_grouping_across_an_opaque_drawing_is_rejected_without_mutation():
    opaque = '<p:contentPart r:id="rId99"/>'
    doc = _source_slide(content=_repair_shape(4) + opaque + _repair_shape(5))
    with pytest.raises(PptxError, match='opaque'):
        doc.group(slide_index=0, element_ids=['4', '5'])
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    xml = doc.archive.read_text(path=doc.slide(index=0).path)
    assert xml.index('id="4"') < xml.index(opaque) < xml.index('id="5"')
    assert [element.id for element in doc.slide(index=0).elements] == ['4', '5']


def test_missing_transforms_are_inserted_in_schema_order_after_save():
    shape = '<p:sp><p:nvSpPr><p:cNvPr id="4"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:extLst><a:ext uri="shape"/></a:extLst></p:spPr></p:sp>'
    picture = '<p:pic><p:nvPicPr><p:cNvPr id="5"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:extLst/></p:spPr></p:pic>'
    group = '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="6"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:noFill/><a:extLst/></p:grpSpPr></p:grpSp>'
    table = '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="7"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr/><a:tblGrid/></a:tbl></a:graphicData></a:graphic><p:extLst/></p:graphicFrame>'
    doc = _source_slide(content=shape + picture + group + table)
    for identifier in ('4', '5', '6', '7'):
        doc.transform(slide_index=0, element_id=identifier, patch={'x': 42})
    doc.set_fill(slide_index=0, element_id='4', fill={'type': 'solid', 'color': '#ABCDEF'})
    doc.set_stroke(slide_index=0, element_id='4', stroke={'color': '#123456', 'width': 10})
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    root = _slide_root(doc)
    shape_pr = root.find('.//p:sp/p:spPr', NS)
    assert [child.tag.rsplit('}', 1)[-1] for child in shape_pr] == ['xfrm', 'prstGeom', 'solidFill', 'ln', 'extLst']
    assert shape_pr.find('a:extLst/a:ext', NS).get('uri') == 'shape'
    picture_pr = root.find('.//p:pic/p:spPr', NS)
    assert [child.tag.rsplit('}', 1)[-1] for child in picture_pr] == ['xfrm', 'prstGeom', 'extLst']
    group_pr = root.find('.//p:grpSp/p:grpSpPr', NS)
    assert [child.tag.rsplit('}', 1)[-1] for child in group_pr] == ['xfrm', 'noFill', 'extLst']
    frame = root.find('.//p:graphicFrame', NS)
    assert [child.tag.rsplit('}', 1)[-1] for child in frame] == ['nvGraphicFramePr', 'xfrm', 'graphic', 'extLst']
    assert frame.find('p:xfrm/a:off', NS).get('x') == '42'
    assert [element.transform.offset.x for element in doc.slide(index=0).elements] == [42, 42, 42, 42]


def test_missing_transform_coordinates_precede_extensions():
    shape = '<p:sp><p:nvSpPr><p:cNvPr id="4"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:ext cx="3" cy="4"/><a:extLst><a:ext uri="keep"/></a:extLst></a:xfrm></p:spPr></p:sp>'
    doc = _source_slide(content=shape)
    doc.transform(slide_index=0, element_id='4', patch={'x': 42})
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    xfrm = _slide_root(doc).find('.//p:sp/p:spPr/a:xfrm', NS)
    assert [child.tag.rsplit('}', 1)[-1] for child in xfrm] == ['off', 'ext', 'extLst']
    assert xfrm.find('a:off', NS).get('x') == '42'
    assert xfrm.find('a:extLst/a:ext', NS).get('uri') == 'keep'


@pytest.mark.parametrize('kind', ['shape', 'text', 'picture', 'table'])
def test_new_elements_are_inserted_before_a_surviving_tree_extension(kind):
    doc = _source_slide(content=_repair_shape(4) + '<!--end--><p:extLst><p:ext uri="slide"/></p:extLst>')
    if kind == 'shape':
        doc.add_shape(slide_index=0)
    elif kind == 'text':
        doc.add_text(slide_index=0, text='new')
    elif kind == 'picture':
        doc.add_picture(slide_index=0, image=b'png', extension='png')
    else:
        doc.add_table(slide_index=0, rows=[['new']])
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    tree = _slide_root(doc).find('./p:cSld/p:spTree', NS)
    assert len(doc.slide(index=0).elements) == 2
    assert tree[-1].tag == f"{{{NS['p']}}}extLst"
    assert tree[-1].find('p:ext', NS).get('uri') == 'slide'
    assert '<!--end-->' in doc.archive.read_text(path=doc.slide(index=0).path)


def test_deleting_slides_cleans_chart_dependency_graph_but_keeps_shared_parts():
    doc = PptxDocument.create_blank()
    doc.insert_blank_slide(insertion_index=1)
    doc.insert_blank_slide(insertion_index=2)
    first, second = doc.slide(index=0).path, doc.slide(index=1).path
    chart1, chart2, chart3 = (f'ppt/charts/chart{i}.xml' for i in (1, 2, 3))
    workbook1, workbook2 = (f'ppt/embeddings/book{i}.xlsx' for i in (1, 2))
    chart_frame = '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="4"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="0" y="0"/><a:ext cx="1" cy="1"/></p:xfrm><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="rId10"/></a:graphicData></a:graphic></p:graphicFrame>'
    for slide_path, chart in ((first, chart1), (second, chart2)):
        xml = doc.archive.read_text(path=slide_path).replace('</p:spTree>', chart_frame + '</p:spTree>')
        doc.archive.write_text(path=slide_path, content=xml)
        rels = doc.archive.read_rels(part_path=slide_path)
        rels['rId10'] = Relationship(id='rId10', type=R_NS + '/chart', target='../charts/' + chart.rsplit('/', 1)[-1])
        if slide_path == first:
            rels['rId11'] = Relationship(id='rId11', type=R_NS + '/chart', target='../charts/chart2.xml')
        doc.archive.write_rels(part_path=slide_path, relationships=rels)
    for chart in (chart1, chart2, chart3):
        doc.archive.write_text(path=chart, content='<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart><c:plotArea/></c:chart></c:chartSpace>')
    doc.archive.entries[workbook1] = b'first workbook'
    doc.archive.entries[workbook2] = b'shared workbook'
    doc.archive.write_rels(part_path=chart1, relationships={
        'rId1': Relationship(id='rId1', type=R_NS + '/package', target='../embeddings/book1.xlsx'),
        'rId2': Relationship(id='rId2', type=R_NS + '/package', target='../embeddings/book2.xlsx'),
        'rId3': Relationship(id='rId3', type=R_NS + '/chart', target='chart3.xml'),
    })
    doc.archive.write_rels(part_path=chart2, relationships={
        'rId1': Relationship(id='rId1', type=R_NS + '/package', target='../embeddings/book2.xlsx'),
        'rId2': Relationship(id='rId2', type=R_NS + '/hyperlink', target='../embeddings/book1.xlsx', target_mode='External'),
    })
    doc.archive.write_rels(part_path=chart3, relationships={
        'rId1': Relationship(id='rId1', type=R_NS + '/chart', target='chart1.xml'),
    })
    overrides = ''.join(f'<Override PartName="/{path}" ContentType="application/octet-stream"/>' for path in (chart1, chart2, chart3, workbook1, workbook2))
    types = doc.archive.read_text(path='[Content_Types].xml').replace('</Types>', overrides + '</Types>')
    doc.archive.write_text(path='[Content_Types].xml', content=types)
    doc = PptxDocument.open_bytes(data=doc.archive.to_bytes())
    assert doc.slide(index=0).elements[0].type == 'chart'
    assert doc.slide(index=1).elements[0].type == 'chart'
    doc.delete_slide(index=0)
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    for part in (chart1, chart3, workbook1):
        assert part not in doc.archive.entries
        assert rels_path_for(part_path=part) not in doc.archive.entries
        assert '/' + part not in doc.archive.read_text(path='[Content_Types].xml')
    for part in (chart2, workbook2, 'ppt/slideLayouts/slideLayout1.xml', 'ppt/slideMasters/slideMaster1.xml', 'ppt/theme/theme1.xml'):
        assert part in doc.archive.entries
    assert rels_path_for(part_path=chart2) in doc.archive.entries
    assert doc.slide(index=0).elements[0].type == 'chart'
    doc.delete_slide(index=0)
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    for part in (chart2, workbook2):
        assert part not in doc.archive.entries
        assert rels_path_for(part_path=part) not in doc.archive.entries
        assert '/' + part not in doc.archive.read_text(path='[Content_Types].xml')
    assert len(doc.deck.slides) == 1


def test_chart_referenced_by_package_relationship_is_not_removed():
    doc = PptxDocument.create_blank()
    doc.insert_blank_slide(insertion_index=1)
    slide_path = doc.slide(index=0).path
    chart = 'ppt/charts/chart1.xml'
    doc.archive.write_text(path=chart, content='<chart/>')
    slide_rels = doc.archive.read_rels(part_path=slide_path)
    slide_rels['rId10'] = Relationship(id='rId10', type=R_NS + '/chart', target='../charts/chart1.xml')
    doc.archive.write_rels(part_path=slide_path, relationships=slide_rels)
    root_rels = doc.archive.read_rels(part_path='/')
    root_rels['rId10'] = Relationship(id='rId10', type=R_NS + '/chart', target='ppt/charts/chart1.xml')
    doc.archive.write_rels(part_path='/', relationships=root_rels)
    types = doc.archive.read_text(path='[Content_Types].xml').replace('</Types>', f'<Override PartName="/{chart}" ContentType="application/xml"/></Types>')
    doc.archive.write_text(path='[Content_Types].xml', content=types)
    doc = PptxDocument.open_bytes(data=doc.archive.to_bytes())
    doc.delete_slide(index=0)
    doc = PptxDocument.open_bytes(data=doc.to_bytes())
    assert chart in doc.archive.entries
    assert '/' + chart in doc.archive.read_text(path='[Content_Types].xml')
    assert doc.archive.read_rels(part_path='/')['rId10'].target == chart
