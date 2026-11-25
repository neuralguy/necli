from xml.etree import ElementTree as ET

from necli.infrastructure.documents.pptx import parser, xmlutil
from necli.infrastructure.documents.pptx.constants import NS
from necli.infrastructure.documents.pptx.engine import PptxDocument, _run_xml
from necli.infrastructure.documents.pptx.models import SlideSize, TextRun


def fragment(xml):
    return parser._fragment(xml=xml)[0]


def test_xml_utility_boundaries():
    xml = '<p:sp descr="x/> and >"/><p:sp descr="ok"/>'
    ranges = xmlutil.tag_ranges(xml=xml, tag_names=['p:sp'])
    assert [xml[a:b] for _, a, b in ranges] == ['<p:sp descr="x/> and >"/>', '<p:sp descr="ok"/>']
    assert xmlutil.attr_int(element=ET.fromstring('<x n="1.2"/>'), key='n', default=7) == 7
    assert xmlutil.hex_to_rgba(color='#12345') == (0, 0, 0, 255)
    ET.fromstring('<x a="' + xmlutil.xml_escape_attr(value='a\x01&') + '">' + xmlutil.xml_escape_text(value='b\x0b') + '</x>')


def test_colors():
    node = fragment('<a:solidFill><a:schemeClr val="bg1"><a:lumMod val="50000"/><a:alpha val="50%"/></a:schemeClr></a:solidFill>')
    assert xmlutil.colour_from_node(node=node, theme={'lt1': 'FFFFFF'}) == '#80808080'
    assert xmlutil.colour_from_node(node=fragment('<a:prstClr val="red"/>'), theme={}) == '#FF0000'


def test_chart_combo_and_title():
    xml = f'''<c:chartSpace xmlns:c="{NS['c']}" xmlns:a="{NS['a']}"><c:chart><c:title><a:t>one</a:t><a:t>two</a:t></c:title><c:plotArea><c:barChart><c:ser><c:val><c:pt><c:v>1</c:v></c:pt></c:val></c:ser></c:barChart><c:lineChart><c:ser><c:val><c:pt><c:v>2</c:v></c:pt></c:val></c:ser></c:lineChart></c:plotArea></c:chart></c:chartSpace>'''
    result = parser._parse_chart(chart_xml=xml)
    assert result['title'] == 'onetwo'
    assert [s['values'] for s in result['series']] == [[1.0], [2.0]]
    assert [s['kind'] for s in result['series']] == ['bar', 'line']


def test_slide_bad_shape_and_guides():
    xml = '<p:spTree><p:sp/><p:sp><p:nvSpPr><p:cNvPr id="2"/></p:nvSpPr><p:spPr><a:prstGeom><a:avLst><a:gd name="bad" fmla="*/ a 2 3"/><a:gd name="ok" fmla="val 42"/></a:avLst></a:prstGeom></p:spPr></p:sp></p:spTree>'
    slide = parser.parse_slide(xml=xml, path='s', theme={}, relations={}, archive=None)
    assert slide.elements[0].type == 'passthrough'
    assert slide.elements[0].anchor.original_xml == '<p:sp/>'
    assert slide.elements[1].adjust == {'ok': 42}


def test_placeholder_indices():
    def shape(idx, size=''):
        return f'<p:sp><p:nvSpPr><p:cNvPr id="{idx}"/><p:nvPr><p:ph type="body" idx="{idx}"/></p:nvPr></p:nvSpPr><p:spPr>{size}</p:spPr></p:sp>'
    slide = parser.parse_slide(xml='<p:spTree>' + shape('2') + '</p:spTree>', path='s', theme={}, relations={}, archive=None)
    layout = f'<p:sldLayout xmlns:p="{NS["p"]}" xmlns:a="{NS["a"]}">' + shape('1', '<a:xfrm><a:ext cx="10" cy="10"/></a:xfrm>') + shape('2', '<a:xfrm><a:ext cx="20" cy="20"/></a:xfrm>') + '</p:sldLayout>'
    parser._apply_placeholder_geometry(slide=slide, layout_xml=layout, master_xml=None)
    assert slide.elements[0].transform.offset.cx == 20


def test_group_child_raw():
    child1 = '<p:sp><p:nvSpPr><p:cNvPr id="1"/></p:nvSpPr></p:sp>'
    child2 = '<p:sp><p:nvSpPr><p:cNvPr id="2"/></p:nvSpPr></p:sp>'
    group = '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="3"/></p:nvGrpSpPr><p:grpSpPr/>' + child1 + '<!-- gap -->' + child2 + '</p:grpSp>'
    slide = parser.parse_slide(xml='<p:spTree>' + group + '</p:spTree>', path='s', theme={}, relations={}, archive=None)
    assert slide.elements[0].children[0].anchor.original_xml == child1
    assert slide.elements[0].children[0].anchor.gap_after == '<!-- gap -->'
    assert slide.elements[0].children[1].anchor.original_xml == child2


def test_per_slide_themes():
    class Archive:
        def read_presentation(self):
            return SlideSize(), ['one', 'two']
        def resolve_slide_chain(self, slide_path):
            return {'theme_path': slide_path + '-theme'}
        def read_rels(self, part_path):
            return {}
        def read_text(self, path):
            if path.endswith('-theme'):
                color = 'FF0000'
                if path.startswith('two'):
                    color = '0000FF'
                return f'<a:theme xmlns:a="{NS["a"]}"><a:clrScheme><a:accent1><a:srgbClr val="{color}"/></a:accent1></a:clrScheme></a:theme>'
            return '<p:spTree><p:sp><p:nvSpPr><p:cNvPr id="1"/></p:nvSpPr><p:spPr><a:solidFill><a:schemeClr val="accent1"/></a:solidFill></p:spPr></p:sp></p:spTree>'
    deck = parser.parse_deck(archive=Archive())
    assert [s.elements[0].fill['color'] for s in deck.slides] == ['#FF0000', '#0000FF']


def test_placeholder_defaults_and_theme_fonts_through_save_reparse():
    """Resolve inherited run defaults and theme fonts using placeholder indices"""

    doc = PptxDocument.create_blank()
    slide_path = doc.slide(index=0).path
    shape = '''<p:sp><p:nvSpPr><p:cNvPr id="9"/><p:cNvSpPr/><p:nvPr><p:ph idx="5"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr i="1"/><a:t>hello</a:t></a:r><a:endParaRPr/></a:p></p:txBody></p:sp>'''
    slide_xml = doc.archive.read_text(path=slide_path).replace('</p:spTree>', shape + '</p:spTree>')
    doc.archive.write_text(path=slide_path, content=slide_xml)
    layout_path = 'ppt/slideLayouts/slideLayout1.xml'
    layout_shape = '''<p:sp><p:nvSpPr><p:cNvPr id="3"/><p:cNvSpPr/><p:nvPr><p:ph type="title" idx="5"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="12" y="14"/><a:ext cx="100" cy="80"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle><a:lvl1pPr algn="ctr"><a:defRPr b="1" sz="2400"><a:latin typeface="+mj-lt"/></a:defRPr></a:lvl1pPr></a:lstStyle><a:p/></p:txBody></p:sp>'''
    layout_xml = doc.archive.read_text(path=layout_path).replace('</p:spTree>', layout_shape + '</p:spTree>')
    doc.archive.write_text(path=layout_path, content=layout_xml)
    doc = PptxDocument.open_bytes(data=doc.archive.to_bytes())
    element = doc.slide(index=0).elements[0]
    run = element.text.paragraphs[0].runs[0]
    assert (element.transform.offset.x, element.transform.offset.cx) == (12, 100)
    assert (run.bold, run.italic, run.font_size, run.font_family) == (True, True, 24, 'Aptos Display')
    assert element.text.paragraphs[0].align == 'center'
    doc.set_text(slide_index=0, element_id='9', text='updated', replace_all=False)
    saved = PptxDocument.open_bytes(data=doc.to_bytes())
    run = saved.slide(index=0).elements[0].text.paragraphs[0].runs[0]
    assert (run.text, run.bold, run.italic, run.font_family) == ('updated', True, True, 'Aptos Display')


def test_baseline_and_hyperlink_roundtrip_units_and_attributes():
    """Keep DrawingML baseline fractions and relationship and action hyperlinks distinct"""

    run = TextRun(text='x', baseline=0.5, hyperlink='rId4', hyperlink_action='ppaction://hlinkshowjump?jump=nextslide')
    xml = _run_xml(run=run)
    assert 'baseline="50000"' in xml
    parsed = parser._parse_run(node=fragment(xml), theme={})
    assert (parsed.baseline, parsed.hyperlink, parsed.hyperlink_action) == (0.5, 'rId4', 'ppaction://hlinkshowjump?jump=nextslide')
    run.hyperlink = None
    xml = _run_xml(run=run)
    parsed = parser._parse_run(node=fragment(xml), theme={})
    assert (parsed.hyperlink, parsed.hyperlink_action) == (None, run.hyperlink_action)


def test_default_list_style_and_shape_theme_font():
    """Resolve list defaults and a shape theme font in parsed text runs"""

    doc = PptxDocument.create_blank()
    path = doc.slide(index=0).path
    shape = '''<p:sp><p:nvSpPr><p:cNvPr id="9"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/><p:style><a:fontRef idx="minor"><a:schemeClr val="dk1"/></a:fontRef></p:style><p:txBody><a:bodyPr/><a:lstStyle><a:defPPr><a:defRPr sz="1800"/></a:defPPr></a:lstStyle><a:p><a:r><a:t>sample</a:t></a:r></a:p></p:txBody></p:sp>'''
    xml = doc.archive.read_text(path=path).replace('</p:spTree>', shape + '</p:spTree>')
    doc.archive.write_text(path=path, content=xml)
    doc = PptxDocument.open_bytes(data=doc.archive.to_bytes())
    run = doc.slide(index=0).elements[0].text.paragraphs[0].runs[0]
    assert (run.font_size, run.font_family) == (18, 'Aptos')
    doc.set_text(slide_index=0, element_id='9', text='edited', replace_all=False)
    reopened = PptxDocument.open_bytes(data=doc.to_bytes())
    run = reopened.slide(index=0).elements[0].text.paragraphs[0].runs[0]
    assert (run.text, run.font_size, run.font_family) == ('edited', 18, 'Aptos')
