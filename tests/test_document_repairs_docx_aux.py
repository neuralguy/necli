import json
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from necli.infrastructure.documents.docx.blank import abstract_num_xml, build_blank_docx
from necli.infrastructure.documents.docx.chart import (
    build_chart_part_xml,
    build_chart_workbook_xlsx,
    parse_chart_part_xml,
    patch_chart_part_xml,
)
from necli.infrastructure.documents.docx.ink import (
    anchored_ink_run_xml,
    find_ink_runs,
    strip_ink_runs,
)
from necli.infrastructure.documents.docx.models import NoteInfo, SourceInfo
from necli.infrastructure.documents.docx.notes import build_notes_xml, parse_notes_xml
from necli.infrastructure.documents.docx.parse import parse_docx
from necli.infrastructure.documents.docx.patch import save_docx
from necli.infrastructure.documents.docx.protection import hash_protection_password
from necli.infrastructure.documents.docx.sources import (
    build_sources_item_props_xml,
    build_sources_xml,
    parse_sources_xml,
)
from necli.infrastructure.documents.docx.theme import (
    apply_theme_colors,
    apply_theme_fonts,
    build_theme_xml,
    read_theme_colors,
    read_theme_fonts,
)


def test_blank_and_package_roundtrip():
    assert '<w:lvl ' not in abstract_num_xml('1', 'bullet', [])
    assert '&#10;' in abstract_num_xml('1', 'ordered', [{'lvlText': 'x\ny'}])
    data = build_blank_docx('A\tB')
    parsed = parse_docx(data)
    saved = save_docx(parsed, [], {})
    assert parse_docx(saved)


def test_notes_self_closing_and_safety():
    xml = "<w:footnotes><w:footnote w:id='5'/><w:footnote w:id='6'><w:p><w:r><w:t> a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t></w:r></w:p></w:footnote></w:footnotes>"
    notes = parse_notes_xml(xml, 'footnote')
    assert [(n.id, n.text) for n in notes] == [('5', ''), ('6', ' a\tb\nc')]
    assert "w:id='5'" in build_notes_xml('footnote', notes, xml)
    changed_empty = build_notes_xml('footnote', [NoteInfo('5', 'created')], xml)
    assert parse_notes_xml(changed_empty, 'footnote')[0].text == 'created'
    edited = build_notes_xml('footnote', [NoteInfo('6', 'changed')], xml)
    assert parse_notes_xml(edited, 'footnote')[0].text == 'changed'
    with pytest.raises(ValueError):
        build_notes_xml('footnote', [NoteInfo('2', ''), NoteInfo('2', '')])


def test_sources_preserve_and_guid():
    xml = '<b:Sources xmlns:b="urn:x"/>'
    source = SourceInfo('X', 'Misc', 'A', 'T', '2020')
    ET.fromstring(build_sources_xml([source], xml))
    original = '<b:Sources><b:Source><b:Tag>X</b:Tag><b:SourceType>Misc</b:SourceType><b:Author><b:Author><b:Corporate>ACME, Inc.</b:Corporate></b:Author></b:Author><b:Title>T</b:Title></b:Source></b:Sources>'
    item = parse_sources_xml(original)[0]
    item.title = 'Changed'
    assert '<b:Corporate>ACME, Inc.</b:Corporate>' in build_sources_xml([item], original)
    assert build_sources_item_props_xml() != build_sources_item_props_xml()


def test_theme_roundtrip():
    fonts = {'major': '', 'minor': 'B', 'majorEastAsia': 'A', 'minorEastAsia': 'B', 'majorComplexScript': 'C'}
    colors = {'dk1': '123456', 'hlink': 'ABCDEF'}
    xml = build_theme_xml(fonts, colors)
    assert read_theme_colors(xml)['dk1'] == '123456'
    assert read_theme_colors(xml)['hlink'] == 'ABCDEF'
    read = read_theme_fonts(xml)
    assert all(read[k] == v for k, v in fonts.items())
    assert read_theme_fonts(apply_theme_fonts(xml, read))['majorEastAsia'] == 'A'
    sys_color = xml.replace('<a:accent1><a:srgbClr val="4472C4"/>', '<a:accent1><a:sysClr val="window" lastClr="4472C4"/>')
    assert read_theme_colors(apply_theme_colors(sys_color, {'accent1': '112233'}))['accent1'] == '112233'


def test_protection_and_ink():
    for password, spin in [(None, 1), ('x', 1.5), ('x', '1'), ('x', True)]:
        with pytest.raises(ValueError):
            hash_protection_password(password, spin)
    assert hash_protection_password('x', 0)['spinCount'] == 0
    run = anchored_ink_run_xml({'widthPx': 10, 'heightPx': 20}, 'rId1', 1).replace('<w:r><w:drawing>', '<w:r w:rsidR="1"><w:rPr/><w:drawing>\n')
    assert len(find_ink_runs(run)) == 1
    assert strip_ink_runs(run) == ''


def test_chart_caches_and_complex_roundtrip():
    xml = build_chart_part_xml({'kind': 'line', 'categories': ['a', 'b'], 'series': [{'name': 'S', 'values': [1, 2]}], 'title': 'Old'})
    xml = xml.replace('<c:pt idx="0">', "<c:pt x='a' idx='0'>")
    patched = patch_chart_part_xml(xml, {'categories': ['x', 'y', 'z'], 'series': [{'values': [None, 3, 4]}], 'title': 'New'})
    parsed = parse_chart_part_xml(patched, 'word/charts/chart1.xml')
    assert parsed['categories'] == ['x', 'y', 'z']
    assert parsed['series'][0]['values'] == [None, 3, 4]
    assert parsed['title'] == 'New'
    with pytest.raises(ValueError):
        build_chart_workbook_xlsx([], [{'values': [1]}])
    radar = xml.replace('c:lineChart', 'c:radarChart')
    complex_chart = parse_chart_part_xml(radar, 'c')
    assert build_chart_part_xml(complex_chart) == radar
    scatter = xml.replace('c:lineChart', 'c:scatterChart').replace('c:cat>', 'c:xVal>').replace('c:val>', 'c:yVal>')
    parsed_scatter = parse_chart_part_xml(scatter, 'c')
    assert parsed_scatter['series'][0]['values'] == [1.0, 2.0]
    assert build_chart_part_xml(parsed_scatter) == scatter
    plot = xml[xml.index('<c:lineChart>'):xml.index('</c:lineChart>') + len('</c:lineChart>')]
    multi = xml.replace(plot, plot + plot.replace('c:lineChart', 'c:barChart'))
    parsed_multi = parse_chart_part_xml(multi, 'c')
    assert len(parsed_multi['series']) == 2
    assert build_chart_part_xml(parsed_multi) == multi
    without_title = xml[:xml.index('<c:title>')] + '<c:title/>' + xml[xml.index('</c:title>') + len('</c:title>'):]
    assert parse_chart_part_xml(patch_chart_part_xml(without_title, {'title': 'new'}), 'c')['title'] == 'new'


def test_cli_subprocess(tmp_path):
    path = tmp_path / 'new.docx'
    saved = tmp_path / 'saved.docx'
    commands = ['{bad', '[]', json.dumps({'cmd': 'new', 'out': str(path)}), json.dumps({'cmd': 'parse', 'path': str(path)}), json.dumps({'cmd': 'blockXml', 'path': str(path), 'index': 999}), json.dumps({'cmd': 'toc', 'entries': []}), json.dumps({'cmd': 'hashPassword', 'password': None, 'spinCount': 0}), json.dumps({'cmd': 'save', 'path': str(path), 'out': str(saved)}), json.dumps({'cmd': 'parse', 'path': str(saved)})]
    result = subprocess.run([sys.executable, '-m', 'necli.infrastructure.documents.docx.cli'], input='\n'.join(commands) + '\n', text=True, capture_output=True, check=True)
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(rows) == len(commands)
    assert not rows[0]['ok'] and 'invalid JSON' in rows[0]['error']
    assert not rows[1]['ok'] and 'object' in rows[1]['error']
    assert rows[2]['ok'] and rows[3]['ok']
    assert not rows[4]['ok'] and 'not found' in rows[4]['error']
    assert isinstance(rows[5]['xml'], str)
    assert not rows[6]['ok'] and 'Traceback' not in rows[6]['error']
    assert rows[7]['ok'] and rows[8]['ok']


def test_notes_and_comments_paragraph_count_changes():
    from necli.infrastructure.documents.docx.patch import _build_comments_xml

    first = '<w:p><w:r><w:footnoteRef/></w:r><w:r><w:rPr><w:b/></w:rPr><w:t> one</w:t></w:r></w:p>'
    second = '<w:p><w:r><w:rPr><w:i/></w:rPr><w:t>two</w:t></w:r></w:p>'
    original = '<w:footnotes><w:footnote w:id="1">' + first + second + '</w:footnote></w:footnotes>'
    edited = build_notes_xml('footnote', [NoteInfo('1', 'first\nsecond\nthird')], original)
    assert parse_notes_xml(edited, 'footnote')[0].text == 'first\nsecond\nthird'
    assert edited.count('<w:footnoteRef/>') == 1 and '<w:b/>' in edited and edited.count('<w:i/>') == 2
    edited = build_notes_xml('footnote', [NoteInfo('1', 'one')], edited)
    assert parse_notes_xml(edited, 'footnote')[0].text == 'one' and '<w:b/>' in edited
    controls = '<w:footnotes><w:footnote w:id="1"><w:p><w:r><w:t>A</w:t><w:br w:type="page"/><w:noBreakHyphen/><w:sym w:font="Symbol" w:char="0041"/></w:r></w:p></w:footnote></w:footnotes>'
    assert parse_notes_xml(controls, 'footnote')[0].text == 'A\f‑Α'
    changed = build_notes_xml('footnote', [NoteInfo('1', 'B\f‑Α')], controls)
    assert parse_notes_xml(changed, 'footnote')[0].text == 'B\f‑Α'
    original = '<w:footnotes><w:footnote w:id="1"><w:p><w:r><w:t>A</w:t></w:r></w:p><w:p><w:r><w:drawing><x:object/></w:drawing><w:t>B</w:t></w:r></w:p></w:footnote></w:footnotes>'
    changed = build_notes_xml('footnote', [NoteInfo('1', 'C')], original)
    assert '<w:drawing><x:object/></w:drawing>' in changed
    original = '<w:comments><w:comment w:id="1" w:author="A">' + first + second + '</w:comment></w:comments>'
    edited = _build_comments_xml([{'id': '1', 'author': 'A', 'text': 'first\nsecond\nthird'}], original)
    assert '<w:b/>' in edited and edited.count('<w:i/>') == 2


def test_added_note_paragraph_does_not_duplicate_inline_objects_or_revision_ids():
    """Reuse formatting without copying anchors, drawings or tracked changes"""
    original = '<w:footnotes><w:footnote w:id="1"><w:p w14:paraId="ABC"><w:pPr><w:jc w:val="left"/></w:pPr><w:bookmarkStart w:id="2" w:name="anchor"/><w:ins w:id="3" w:author="A"><w:r><w:rPr><w:b/><w:rPrChange w:id="4" w:author="A"><w:rPr/></w:rPrChange></w:rPr><w:t>one</w:t><w:drawing><x:image/></w:drawing></w:r></w:ins><w:bookmarkEnd w:id="2"/></w:p></w:footnote></w:footnotes>'
    edited = build_notes_xml(kind='footnote', notes=[NoteInfo(id='1', text='one\ntwo')], original_xml=original)
    assert parse_notes_xml(xml=edited, kind='footnote')[0].text == 'one\ntwo'
    assert edited.count('<w:drawing>') == 1 and edited.count('<w:bookmarkStart') == 1
    assert edited.count('<w:ins ') == 1 and edited.count('<w:rPrChange ') == 1
    assert edited.count('<w:b/>') == 2 and edited.count('w14:paraId="ABC"') == 1


def test_note_and_comment_edits_preserve_existing_root_namespaces():
    """Keep namespace bindings used by retained note and comment XML"""
    from necli.infrastructure.documents.docx.patch import _build_comments_xml

    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:x="urn:test"'
    note = f'<w:footnotes {ns}><w:footnote w:id="1"><w:p><w:r><w:t>old</w:t><x:item/></w:r></w:p></w:footnote></w:footnotes>'
    result = build_notes_xml(kind='footnote', notes=[NoteInfo(id='1', text='new')], original_xml=note)
    assert ET.fromstring(result).find('.//{urn:test}item') is not None
    comment = f'<w:comments {ns}><w:comment w:id="1" w:author="A"><w:p><w:r><w:t>old</w:t><x:item/></w:r></w:p></w:comment></w:comments>'
    result = _build_comments_xml(comments=[{'id': '1', 'author': 'A', 'text': 'new', 'paraId': '12345678'}], original_xml=comment)
    assert ET.fromstring(result).find('.//{urn:test}item') is not None


def test_chart_title_creation_and_corporate_source_package():
    chart = build_chart_part_xml({'kind': 'line', 'categories': ['a'], 'series': [{'values': [1]}]})
    patched = patch_chart_part_xml(chart, {'title': 'Created & Co'})
    ET.fromstring(patched)
    assert parse_chart_part_xml(patched, 'c')['title'] == 'Created & Co'
    chart_with_empty_title = chart.replace('<c:plotArea>', '<c:title><c:layout><c:manualLayout/></c:layout><c:overlay val="1"/></c:title><c:plotArea>', 1)
    patched = patch_chart_part_xml(chart_with_empty_title, {'title': 'Created'})
    assert '<c:manualLayout/>' in patched and '<c:overlay val="1"/>' in patched
    assert parse_chart_part_xml(patched, 'c')['title'] == 'Created'
    parsed = parse_docx(build_blank_docx())
    blocks = [{'kind': 'original', 'docxIndex': block.docx_index} for block in parsed.blocks if not block.hidden]
    data = save_docx(parsed, blocks, {'sources': [{'tag': 'ACME', 'author': 'ACME, Inc.', 'corporateAuthor': True, 'title': 'Report', 'year': '2025'}]})
    source = parse_docx(data).sources[0]
    assert source.corporate_author and source.author == 'ACME, Inc.'
    source.author = 'Other Corp'
    xml = build_sources_xml([source])
    assert '<b:Corporate>Other Corp</b:Corporate>' in xml
