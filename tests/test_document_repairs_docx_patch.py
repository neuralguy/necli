import base64
import io
import re
import xml.etree.ElementTree as ET
import zipfile

import pytest

from necli.infrastructure.documents.docx.blank import build_blank_docx
from necli.infrastructure.documents.docx.parse import parse_docx
from necli.infrastructure.documents.docx.patch import (
    _apply_even_odd,
    _apply_page_color,
    _apply_protection,
    _apply_title_pg,
    _build_comments_xml,
    _header_footer_part_xml,
    _patch_header_watermark,
    save_docx,
)
from necli.infrastructure.documents.docx.watermark import (
    read_watermark_text,
    watermark_paragraph_xml,
)


def test_paired_settings_and_background():
    assert _apply_page_color(document_xml='<w:document><w:background><v:background/></w:background></w:document>', color='ABCDEF').count('<w:background') == 1
    assert _apply_protection(xml='<w:settings><w:documentProtection></w:documentProtection></w:settings>', protection={'edit': 'forms'}).count('<w:documentProtection') == 1
    assert _apply_even_odd(xml='<w:settings><w:evenAndOddHeaders></w:evenAndOddHeaders></w:settings>', on=True).count('<w:evenAndOddHeaders') == 1
    assert '<w:titlePg/>' in _apply_title_pg(sect_pr_xml='<w:sectPr/>', on=True)


def test_watermark_identity_and_header_content():
    decoration = '<w:p><w:r><w:pict><v:shape id="other"><v:textpath string="decoration"/></v:shape></w:pict></w:r></w:p>'
    foreign = '<w:p><v:shape id="PowerPlusWaterMarkObject15"><v:textpath string="foreign"/></v:shape></w:p>'
    original = '<w:hdr>' + decoration + foreign + watermark_paragraph_xml(text='old') + '<w:tbl/></w:hdr>'
    assert read_watermark_text(header_xml='<w:hdr>' + decoration + foreign + '</w:hdr>') == 'foreign'
    result = _patch_header_watermark(original_xml=original, watermark='new')
    assert decoration in result and foreign in result and '<w:tbl/>' in result
    assert 'string="old"' not in result and 'string="new"' in result
    result = _header_footer_part_xml(kind='header', hf={'text': 'added'}, original_xml=original)
    assert decoration in result and foreign in result and '<w:tbl/>' in result


def test_rich_placeholder_retains_math():
    result = _header_footer_part_xml(kind='header', hf={'pageNumber': True, 'paras': [{'runs': [{'text': 'Page #', 'math': {'omml': '<m:oMath/>'}}]}]})
    assert '<m:oMath/>' in result
    assert ' PAGE ' in result


def test_comment_count_preserves_format():
    original = '<w:comments><w:comment w:id="1" w:author="a"><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>old</w:t></w:r></w:p></w:comment></w:comments>'
    result = _build_comments_xml(comments=[{'id': '1', 'author': 'a', 'text': 'new\nnext'}], original_xml=original)
    assert result.count('<w:b/>') == 2
    assert 'new' in result and 'next' in result


def test_save_new_parts_core_and_revision():
    parsed = parse_docx(data=build_blank_docx())
    blocks = [{'kind': 'original', 'docxIndex': b.docx_index} for b in parsed.blocks if not b.hidden]
    blocks.append({'kind': 'xml', 'xml': '<w:p><w:r><w:t>x</w:t></w:r></w:p>', 'revision': {'kind': 'ins', 'author': 'a'}})
    result = save_docx(parsed=parsed, final_blocks=blocks, options={'savedAt': '2024-01-02T00:00:00Z', 'partXml': {'custom/a.xml': '<a/>'}, 'partBinary': {'custom/a.bin': base64.b64encode(b'abc').decode()}})
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        assert archive.read('custom/a.xml') == b'<a/>'
        assert archive.read('custom/a.bin') == b'abc'
        assert b'2024-01-02T00:00:00Z' in archive.read('docProps/core.xml')
        xml = archive.read('word/document.xml').decode()
        assert re.search(r'<w:p><w:ins[^>]*><w:r>', xml)


def test_hidden_block_stays_between_originals():
    original = build_blank_docx()
    source = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original)) as inp, zipfile.ZipFile(source, 'w') as out:
        for name in inp.namelist():
            data = inp.read(name)
            if name == 'word/document.xml':
                data = data.replace(b'<w:sectPr', b'<w:p><w:r><w:t>first</w:t></w:r></w:p><w:customXml><w:p><w:r><w:t>hidden</w:t></w:r></w:p></w:customXml><w:p><w:r><w:t>last</w:t></w:r></w:p><w:sectPr', 1)
            out.writestr(name, data)
    parsed = parse_docx(data=source.getvalue())
    blocks = [{'kind': 'original', 'docxIndex': b.docx_index} for b in parsed.blocks if not b.hidden]
    result = save_docx(parsed=parsed, final_blocks=blocks, options={'pageColor': 'ABCDEF'})
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        xml = archive.read('word/document.xml').decode()
        assert xml.index('first') < xml.index('hidden') < xml.index('last')


def test_drawing_ids_and_number_restart():
    parsed = parse_docx(data=build_blank_docx())
    image = {'mime': 'image/png', 'widthPx': 1, 'heightPx': 1, 'base64': 'YQ=='}
    blocks = [{'kind': 'xml', 'xml': '<w:p><w:r><w:drawing><wp:docPr id="1"/></w:drawing></w:r></w:p>'}, {'kind': 'image', 'image': image}, {'kind': 'image', 'image': image}]
    result = save_docx(parsed=parsed, final_blocks=blocks, options={'numbering': {'restartNums': [{'numId': 1, 'abstractNumId': 0, 'startOverrides': {'0': 2}}]}})
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        ids = re.findall(r'<wp:docPr id="(\d+)"', archive.read('word/document.xml').decode())
        assert len(ids) == len(set(ids))
        numbering = archive.read('word/numbering.xml').decode()
        assert len(re.findall(r'<w:num\b[^>]*w:numId="1"', numbering)) == 1


def _replace_parts(data, replacements):
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(output, 'w') as target:
        for name in source.namelist():
            value = replacements.pop(name, source.read(name))
            target.writestr(name, value)
        for name, value in replacements.items():
            target.writestr(name, value)
    return output.getvalue()


def _original_blocks(parsed):
    return [{'kind': 'original', 'docxIndex': block.docx_index} for block in parsed.blocks if not block.hidden]


def test_package_header_footer_edits_preserve_fields_images_and_tables():
    parsed = parse_docx(build_blank_docx())
    data = save_docx(parsed, _original_blocks(parsed), {'header': {'text': 'Old'}, 'footer': {'text': 'Page #', 'pageNumber': True}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        header = archive.read('word/header1.xml').decode()
        footer = archive.read('word/footer1.xml').decode()
    decoration = '<w:p><w:r><w:drawing><x:image xmlns:x="urn:test"/></w:drawing></w:r></w:p>'
    table = '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>KEEP TABLE</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    header = header.replace('</w:hdr>', decoration + table + '</w:hdr>')
    footer = footer.replace('</w:ftr>', table + '</w:ftr>')
    data = _replace_parts(data, {'word/header1.xml': header, 'word/footer1.xml': footer})
    parsed = parse_docx(data)
    data = save_docx(parsed, _original_blocks(parsed), {'header': {'text': 'New'}, 'footer': {'text': 'Sheet #', 'pageNumber': True}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        actual_header = archive.read('word/header1.xml').decode()
        actual_footer = archive.read('word/footer1.xml').decode()
        ET.fromstring(actual_header)
        ET.fromstring(actual_footer)
        assert decoration in actual_header and table in actual_header and table in actual_footer
        assert 'Old' not in actual_header and actual_header.count('New') == 1
        assert 'Page ' not in actual_footer and actual_footer.count('Sheet ') == 1
        assert actual_footer.count(' PAGE ') == 1
    assert parse_docx(data).header_text == 'NewKEEP TABLE'
    parsed = parse_docx(data)
    repeated = save_docx(parsed, _original_blocks(parsed), {'footer': {'text': 'Sheet #', 'pageNumber': True}})
    with zipfile.ZipFile(io.BytesIO(repeated)) as archive:
        footer = archive.read('word/footer1.xml').decode()
        assert footer.count(' PAGE ') == 1 and table in footer
    parsed = parse_docx(repeated)
    rich = save_docx(parsed, _original_blocks(parsed), {'footer': {'pageNumber': True, 'paras': [{'runs': [{'text': 'Sheet ', 'bold': True}, {'text': '#'}]}]}})
    with zipfile.ZipFile(io.BytesIO(rich)) as archive:
        footer = archive.read('word/footer1.xml').decode()
        assert footer.count(' PAGE ') == 1 and '<w:b/>' in footer and table in footer


def test_existing_header_rich_run_formatting_is_updated():
    parsed = parse_docx(build_blank_docx())
    data = save_docx(parsed, _original_blocks(parsed), {'header': {'text': 'Old'}})
    parsed = parse_docx(data)
    data = save_docx(parsed, _original_blocks(parsed), {'header': {'paras': [{'runs': [{'text': 'N', 'bold': True}, {'text': 'ew', 'italic': True}]}]}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/header1.xml').decode()
        assert '<w:b/>' in xml and '<w:i/>' in xml
        assert 'Old' not in xml
        assert '<w:t xml:space="preserve">N</w:t>' in xml
        assert '<w:t xml:space="preserve">ew</w:t>' in xml


def test_package_revision_numbering_and_content_type_cycle():
    parsed = parse_docx(build_blank_docx())
    source = save_docx(parsed, [{'kind': 'xml', 'xml': '<w:p><w:ins w:id="9001" w:author="X"><w:r><w:t>old</w:t></w:r></w:ins></w:p>'}], {})
    parsed = parse_docx(source)
    blocks = _original_blocks(parsed)
    blocks.extend([
        {'kind': 'generated', 'block': {'type': 'paragraph', 'runs': [{'text': 'new', 'ins': {'author': 'Y'}}]}},
        {'kind': 'xml', 'xml': '<w:p><w:r><w:t>deleted</w:t></w:r></w:p>', 'revision': {'kind': 'del', 'author': 'Z'}},
    ])
    data = save_docx(parsed, blocks, {'partXml': {'custom/extra.xml': '<a/>'}, 'partBinary': {'custom/data.necliunknown': 'YQ=='}, 'numbering': {'newDefs': [{'numId': 9, 'kind': 'ordered'}], 'restartNums': [{'numId': 9, 'abstractNumId': 2, 'startOverrides': {'0': 7}}]}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/document.xml').decode()
        ids = re.findall(r'<w:(?:ins|del)\b[^>]*w:id="(\d+)"', xml)
        assert len(ids) == len(set(ids)) == 3
        assert '<w:delText>deleted</w:delText>' in xml
        numbering = archive.read('word/numbering.xml').decode()
        assert len(re.findall(r'<w:num\b[^>]*w:numId="9"', numbering)) == 1
        assert 'w:startOverride w:val="7"' in numbering
        types = archive.read('[Content_Types].xml').decode()
        assert 'PartName="/custom/data.necliunknown"' in types and 'application/octet-stream' in types
        assert b'<a/>' == archive.read('custom/extra.xml')
    assert parse_docx(data)
    with pytest.raises(ValueError, match='already exists'):
        save_docx(parse_docx(data), _original_blocks(parse_docx(data)), {'numbering': {'newDefs': [{'numId': 9}]}})


def test_numbering_restart_preserves_existing_level_override():
    base = build_blank_docx()
    with zipfile.ZipFile(io.BytesIO(base)) as archive:
        xml = archive.read('word/numbering.xml').decode()
    xml = xml.replace('</w:num>', '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="2"/><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl></w:lvlOverride></w:num>', 1)
    base = _replace_parts(base, {'word/numbering.xml': xml})
    parsed = parse_docx(base)
    data = save_docx(parsed, _original_blocks(parsed), {'numbering': {'restartNums': [{'numId': 1, 'abstractNumId': 0, 'startOverrides': {'0': 5}}]}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/numbering.xml').decode()
        assert '<w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl>' in xml
        assert 'w:startOverride w:val="5"' in xml


def test_comment_package_edit_preserves_thread_identity_and_properties():
    parsed = parse_docx(build_blank_docx())
    data = save_docx(parsed, _original_blocks(parsed), {'comments': [{'id': '3', 'author': 'Old', 'text': 'one', 'paraId': '12345678', 'done': True}]})
    parsed = parse_docx(data)
    assert parsed.comments[0].done and parsed.comments[0].para_id == '12345678'
    data = save_docx(parsed, _original_blocks(parsed), {'comments': [{'id': '3', 'author': 'New', 'text': 'one\ntwo', 'paraId': '12345678', 'done': True}]})
    result = parse_docx(data).comments[0]
    assert result.author == 'New' and result.text == 'one\ntwo' and result.done
    assert result.para_id == '12345678'
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/comments.xml').decode()
        assert xml.count('w14:paraId="12345678"') == 1


def test_self_closed_section_gets_valid_header_reference():
    data = build_blank_docx()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/document.xml').decode()
    xml = re.sub(r'<w:sectPr\b[^>]*>[\s\S]*?</w:sectPr>', '<w:sectPr/>', xml)
    parsed = parse_docx(_replace_parts(data, {'word/document.xml': xml}))
    result = save_docx(parsed, _original_blocks(parsed), {'header': {'text': 'Hello'}})
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        xml = archive.read('word/document.xml').decode()
        ET.fromstring(xml)
        assert '<w:headerReference ' in xml and '</w:sectPr>' in xml
    assert parse_docx(result).header_text == 'Hello'


def test_header_footer_complex_field_preservation_and_shared_refs():
    parsed = parse_docx(build_blank_docx())
    data = save_docx(parsed, _original_blocks(parsed), {'header': {'text': 'Old'}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        original = archive.read('word/header1.xml').decode()
    field = '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> REF item </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>result</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
    original = original.replace('</w:p>', field + '</w:p>', 1)
    data = _replace_parts(data, {'word/header1.xml': original})
    parsed = parse_docx(data)
    data = save_docx(parsed, _original_blocks(parsed), {'header': {'text': 'Newresult'}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/header1.xml').decode()
        assert field in xml and 'Old' not in xml
    parsed = parse_docx(data)
    data = save_docx(parsed=parsed, final_blocks=_original_blocks(parsed), options={'header': {'text': 'Newother'}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/header1.xml').decode()
        assert ' REF item ' in xml and 'other' in xml and 'result' not in xml
        assert xml.count('w:fldCharType="begin"') == 1
        assert xml.count('w:fldCharType="end"') == 1


def test_generated_revision_ids_share_context_with_headers_and_later_explicit_ids():
    parsed = parse_docx(build_blank_docx())
    blocks = [{'kind': 'generated', 'block': {'type': 'paragraph', 'runs': [{'text': 'a', 'ins': {'author': 'A'}}]}}, {'kind': 'generated', 'block': {'type': 'paragraph', 'runs': [{'text': 'b', 'ins': {'author': 'B', 'id': '9001'}}]}}]
    options = {'header': {'paras': [{'runs': [{'text': 'header', 'ins': {'author': 'H'}}]}]}}
    data = save_docx(parsed, blocks, options)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/document.xml').decode() + archive.read('word/header1.xml').decode()
        ids = re.findall(r'<w:ins\b[^>]*w:id="(\d+)"', xml)
        assert len(ids) == len(set(ids)) == 3


def test_explicit_revision_collisions_are_remapped_without_changing_existing_ids():
    """Keep existing and requested identities unique across document parts"""
    parsed = parse_docx(data=build_blank_docx())
    data = save_docx(
        parsed=parsed,
        final_blocks=[{'kind': 'xml', 'xml': '<w:p><w:ins w:id="7" w:author="old"><w:r><w:t>old</w:t></w:r></w:ins></w:p>'}],
        options={'header': {'paras': [{'runs': [{'text': 'header', 'ins': {'id': '8', 'author': 'H'}}]}]}},
    )
    parsed = parse_docx(data=data)
    blocks = _original_blocks(parsed)
    blocks.extend([
        {'kind': 'generated', 'block': {'type': 'paragraph', 'runs': [{'text': 'a', 'ins': {'id': '7', 'author': 'A'}}, {'text': 'b', 'ins': {'id': '7', 'author': 'A'}}]}},
        {'kind': 'generated', 'block': {'type': 'paragraph', 'runs': [{'text': 'c', 'ins': {'id': '8', 'author': 'B'}}]}},
        {'kind': 'generated', 'block': {'type': 'paragraph', 'runs': [{'text': 'd', 'ins': {'author': 'C'}}, {'text': 'e', 'ins': {'id': '9001', 'author': 'D'}}]}},
        {'kind': 'xml', 'xml': '<w:p><w:r><w:t>f</w:t></w:r></w:p>', 'revision': {'kind': 'del', 'id': '7', 'author': 'E'}},
    ])
    data = save_docx(parsed=parsed, final_blocks=blocks, options={})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document = archive.read('word/document.xml').decode()
        header = archive.read('word/header1.xml').decode()
        ids = re.findall(r'<w:(?:ins|del)\b[^>]*w:id="(\d+)"', document + header)
        assert len(ids) == len(set(ids)) == 7
        assert '<w:ins w:id="7" w:author="old">' in document
        assert '<w:ins w:id="8" w:author="H">' in header
        assert '<w:ins w:id="9001" w:author="D">' in document
        assert document.count('w:author="A"') == 1


def test_replacing_revision_block_retains_its_identity():
    """Allow a regenerated block to retain the id of the block it replaces"""
    parsed = parse_docx(data=build_blank_docx())
    data = save_docx(parsed=parsed, final_blocks=[{'kind': 'xml', 'xml': '<w:p><w:ins w:id="42" w:author="A"><w:r><w:t>old</w:t></w:r></w:ins></w:p>'}], options={})
    parsed = parse_docx(data=data)
    data = save_docx(parsed=parsed, final_blocks=[{'kind': 'generated', 'block': {'type': 'paragraph', 'runs': [{'text': 'new', 'ins': {'id': '42', 'author': 'A'}}]}}], options={})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/document.xml').decode()
        assert '<w:ins w:id="42" w:author="A">' in xml
        assert xml.count('w:id="42"') == 1


def test_rich_header_edits_preserve_hyperlinks_revisions_fields_and_objects():
    """Restyle nested text and preserve raw relationships and inline objects"""
    parsed = parse_docx(data=build_blank_docx())
    data = save_docx(parsed=parsed, final_blocks=_original_blocks(parsed), options={'header': {'text': 'seed'}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        header = archive.read('word/header1.xml').decode()

    drawing = '<w:drawing><x:image xmlns:x="urn:test" x:id="kept"/></w:drawing>'
    field = '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> DATE \\@ &quot;yyyy&quot; </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>2024</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
    paragraph = '<w:p><w:pPr><w:keepNext/></w:pPr><w:bookmarkStart w:id="3" w:name="keep"/><w:hyperlink r:id="rId9" w:tooltip="tip"><w:r w:rsidR="123"><w:rPr><w:lang w:val="en-US"/></w:rPr><w:t>Old</w:t>' + drawing + '</w:r></w:hyperlink><w:ins w:id="12" w:author="A"><w:r><w:t>track</w:t></w:r></w:ins>' + field + '<w:bookmarkEnd w:id="3"/></w:p>'
    header = re.sub(r'<w:p>[\s\S]*?</w:p>', lambda match: paragraph, header, count=1)
    rels = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.org" TargetMode="External"/></Relationships>'
    data = _replace_parts(data, {'word/header1.xml': header, 'word/_rels/header1.xml.rels': rels})
    parsed = parse_docx(data=data)
    options = {'header': {'paras': [{'align': 'right', 'runs': [{'text': 'New', 'bold': True, 'link': {'href': 'https://example.org', 'rId': 'rId9'}}, {'text': 'changed', 'italic': True, 'ins': {'id': '12', 'author': 'A'}}, {'text': '2025', 'underline': True, 'instrField': 'DATE'}]}]}}
    data = save_docx(parsed=parsed, final_blocks=_original_blocks(parsed), options=options)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/header1.xml').decode()
        ET.fromstring(xml)
        assert archive.read('word/_rels/header1.xml.rels').decode() == rels
        assert '<w:hyperlink r:id="rId9" w:tooltip="tip">' in xml
        assert '<w:ins w:id="12" w:author="A">' in xml
        assert xml.count(drawing) == 1 and '<w:lang w:val="en-US"/>' in xml
        assert '<w:bookmarkStart w:id="3" w:name="keep"/>' in xml and '<w:bookmarkEnd w:id="3"/>' in xml
        assert ' DATE \\@ &quot;yyyy&quot; ' in xml and '2025' in xml and '2024' not in xml
        assert '<w:b/>' in xml and '<w:i/>' in xml and '<w:u w:val="single"/>' in xml
        assert '<w:jc w:val="right"/>' in xml


def test_rich_header_retains_math_ruby_and_note_anchors():
    """Keep modeled non-text fragments unchanged during surrounding edits"""
    math = '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><m:r><m:t>x</m:t></m:r></m:oMath>'
    ruby = '<w:ruby><w:rt><w:r><w:t>reading</w:t></w:r></w:rt><w:rubyBase><w:r><w:t>base</w:t></w:r></w:rubyBase></w:ruby>'
    note = '<w:r><w:footnoteReference w:id="4"/></w:r>'
    original = '<w:hdr><w:p><w:r><w:t>Before</w:t></w:r>' + math + '<w:r>' + ruby + '</w:r>' + note + '<w:r><w:t>After</w:t></w:r></w:p></w:hdr>'
    runs = [{'text': 'New', 'bold': True}, {'text': 'x', 'math': {'omml': math}}, {'text': 'base', 'ruby': {'xml': ruby, 'rt': 'reading'}}, {'text': '1', 'noteRef': {'kind': 'footnote', 'id': '4'}}, {'text': 'End', 'italic': True}]
    result = _header_footer_part_xml(kind='header', hf={'paras': [{'runs': runs}]}, original_xml=original)
    assert result.count(math) == 1 and result.count(ruby) == 1 and result.count(note) == 1
    assert '<w:b/>' in result and '<w:i/>' in result and 'Before' not in result and 'After' not in result


def test_rich_header_styles_math_ruby_and_note_runs():
    """Apply character properties within rich objects without rebuilding them"""
    math = '<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>'
    ruby = '<w:ruby><w:rt><w:r><w:t>reading</w:t></w:r></w:rt><w:rubyBase><w:r><w:t>base</w:t></w:r></w:rubyBase></w:ruby>'
    note = '<w:r><w:footnoteReference w:id="4"/></w:r>'
    original = '<w:hdr><w:p>' + math + '<w:r>' + ruby + '</w:r>' + note + '</w:p></w:hdr>'
    runs = [{'text': 'x', 'bold': True, 'math': {'omml': math}}, {'text': 'base', 'italic': True, 'ruby': {'xml': ruby}}, {'text': '1', 'underline': True, 'noteRef': {'kind': 'footnote', 'id': '4'}}]
    result = _header_footer_part_xml(kind='header', hf={'paras': [{'runs': runs}]}, original_xml=original)
    assert '<m:r><w:rPr><w:b/></w:rPr><m:t>x</m:t></m:r>' in result
    assert '<w:rubyBase><w:r><w:rPr><w:i/></w:rPr><w:t>base</w:t></w:r></w:rubyBase>' in result
    assert '<w:r><w:rPr><w:u w:val="single"/></w:rPr><w:footnoteReference w:id="4"/></w:r>' in result
    assert result.count('<m:oMath>') == result.count('<w:ruby>') == result.count('<w:footnoteReference') == 1


def test_watermark_preserves_legacy_and_colocated_content():
    """Keep legacy shapes and unrelated content while managing the new identity"""
    legacy = '<w:p><w:r><w:pict><v:shapetype id="_x0000_t136"/><v:shape id="PowerPlusWaterMarkObject1" o:spid="_x0000_s2049"><v:textpath string="legacy"/></v:shape></w:pict></w:r></w:p>'
    owned = watermark_paragraph_xml(text='old').replace('</w:p>', '<w:r><w:t>keep</w:t></w:r></w:p>')
    original = '<w:hdr>' + legacy + owned + '</w:hdr>'
    result = _patch_header_watermark(original_xml=original, watermark='new')
    assert legacy in result and '<w:t>keep</w:t>' in result
    assert 'string="old"' not in result and read_watermark_text(header_xml=result) == 'new'
    assert 'id="NecliWatermark" o:spid="_x0000_s2050" type="#_x0000_t137"' in result
    result = _patch_header_watermark(original_xml=result, watermark='')
    assert legacy in result and '<w:t>keep</w:t>' in result and 'id="NecliWatermark"' not in result
    assert read_watermark_text(header_xml=result) == 'legacy'


def test_repeated_watermark_updates_do_not_accumulate_generated_shapes():
    """Replace fully owned watermark paragraphs without accumulating remnants"""
    original = '<w:hdr><w:p><w:r><w:t>header</w:t></w:r></w:p></w:hdr>'
    for text in ('one', 'two', 'three'):
        original = _patch_header_watermark(original_xml=original, watermark=text)
        assert original.count('<w:p>') == 2
        assert original.count('<v:shapetype ') == 1
        assert original.count('id="NecliWatermark"') == 1
        assert read_watermark_text(header_xml=original) == text

    original = _patch_header_watermark(original_xml=original, watermark='')
    assert original.count('<w:p>') == 1 and '<v:shapetype ' not in original


def test_styling_page_field_preserves_literal_hash_and_field():
    """Apply the modeled style to a page field without converting later hashes"""
    original = '<w:ftr><w:p><w:r><w:t>Page </w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>9</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t> #literal</w:t></w:r></w:p></w:ftr>'
    result = _header_footer_part_xml(kind='footer', hf={'pageNumber': True, 'paras': [{'runs': [{'text': 'Page '}, {'text': '#', 'bold': True}, {'text': ' #literal', 'italic': True}]}]}, original_xml=original)
    assert result.count(' PAGE ') == 1 and result.count('w:fldCharType="begin"') == 1
    assert '<w:b/>' in result and '<w:t>9</w:t>' in result and '#literal' in result


def test_note_reference_between_text_in_the_same_run_is_styled_without_duplication():
    """Preserve and restyle a note anchor embedded between ordinary text"""
    note = '<w:footnoteReference w:id="4"/>'
    original = '<w:hdr><w:p><w:r><w:t>Before</w:t>' + note + '<w:t>After</w:t></w:r></w:p></w:hdr>'
    runs = [{'text': 'New', 'bold': True}, {'text': '1', 'underline': True, 'noteRef': {'kind': 'footnote', 'id': '4'}}, {'text': 'End', 'italic': True}]
    result = _header_footer_part_xml(kind='header', hf={'paras': [{'runs': runs}]}, original_xml=original)
    assert result.count(note) == 1 and '<w:b/>' in result and '<w:i/>' in result
    assert '<w:r><w:rPr><w:u w:val="single"/></w:rPr>' + note + '</w:r>' in result
    assert 'Before' not in result and 'After' not in result


def test_ruby_between_text_in_the_same_run_is_edited_without_duplication():
    """Preserve a ruby object and style adjacent text within its original run"""
    ruby = '<w:ruby><w:rt><w:r><w:t>read</w:t></w:r></w:rt><w:rubyBase><w:r><w:t>base</w:t></w:r></w:rubyBase></w:ruby>'
    original = '<w:hdr><w:p><w:r><w:t>Before</w:t>' + ruby + '<w:t>After</w:t></w:r></w:p></w:hdr>'
    runs = [{'text': 'New', 'bold': True}, {'text': 'base', 'ruby': {'xml': ruby}}, {'text': 'End', 'italic': True}]
    result = _header_footer_part_xml(kind='header', hf={'paras': [{'runs': runs}]}, original_xml=original)
    assert result.count(ruby) == 1 and '<w:b/>' in result and '<w:i/>' in result
    assert 'Before' not in result and 'After' not in result


def test_rich_field_edit_rejects_splitting_a_run_with_field_boundaries():
    """Avoid duplicating field boundaries when modeled styles split a run"""
    original = '<w:hdr><w:p><w:r><w:fldChar w:fldCharType="begin"/><w:instrText>DATE</w:instrText><w:fldChar w:fldCharType="separate"/><w:t>1234</w:t><w:fldChar w:fldCharType="end"/></w:r></w:p></w:hdr>'
    runs = [{'text': '12', 'bold': True}, {'text': '34', 'italic': True}]
    result = _header_footer_part_xml(kind='header', hf={'paras': [{'runs': runs}]}, original_xml=original)
    assert result.count('w:fldCharType="begin"') == 1
    assert result.count('w:fldCharType="separate"') == 1
    assert result.count('w:fldCharType="end"') == 1
    assert '<w:b/>' in result and '<w:i/>' in result


def test_page_field_is_not_duplicated_for_rich_header_placeholders():
    """Add a missing page field exactly once across rich paragraphs"""
    original = '<w:ftr><w:p><w:pPr/><w:r><w:t>Old</w:t></w:r></w:p></w:ftr>'
    rich = {'pageNumber': True, 'paras': [{'align': 'right', 'runs': [{'text': 'Page #', 'bold': True}]}]}
    result = _header_footer_part_xml(kind='footer', hf=rich, original_xml=original)
    assert result.count(' PAGE ') == 1 and result.count('<w:p>') == 1
    assert '<w:pPr><w:jc w:val="right"/></w:pPr>' in result


def test_added_rich_paragraph_does_not_add_extra_page_field():
    """Do not generate another page field when appending rich paragraphs"""
    original = '<w:ftr><w:p><w:r><w:t>Old</w:t></w:r></w:p></w:ftr>'
    rich = {'pageNumber': True, 'paras': [{'runs': [{'text': 'Page #'}]}, {'runs': [{'text': 'More', 'italic': True}]}]}
    result = _header_footer_part_xml(kind='footer', hf=rich, original_xml=original)
    assert result.count(' PAGE ') == 1 and result.count('<w:p>') == 2
    assert '<w:i/>' in result and 'More' in result


def test_ruby_is_not_modified_when_adding_page_field():
    """Preserve rich fragments while converting modeled page placeholders"""
    ruby = '<w:ruby><w:rt><w:r><w:t>reading</w:t></w:r></w:rt><w:rubyBase><w:r><w:t>#</w:t></w:r></w:rubyBase></w:ruby>'
    original = '<w:ftr><w:p><w:r>' + ruby + '</w:r><w:r><w:t>Page</w:t></w:r></w:p></w:ftr>'
    rich = {'pageNumber': True, 'paras': [{'runs': [{'text': '#', 'ruby': {'xml': ruby}}, {'text': 'Page #'}]}]}
    result = _header_footer_part_xml(kind='footer', hf=rich, original_xml=original)
    assert result.count(ruby) == 1 and result.count(' PAGE ') == 1


def test_revision_allocation_reserves_direct_part_and_raw_property_ids():
    """Keep revision ids present in injected parts and raw properties reserved"""
    parsed = parse_docx(data=build_blank_docx())
    blocks = [{'kind': 'generated', 'block': {'type': 'paragraph', 'rawPPr': '<w:pPr><w:pPrChange w:id="9002" w:author="A"><w:pPr/></w:pPrChange></w:pPr>', 'runs': [{'text': 'x', 'ins': {'author': 'A'}}]}}]
    data = save_docx(parsed=parsed, final_blocks=blocks, options={'partXml': {'word/extra.xml': '<w:comments><w:ins w:id="9001"/></w:comments>'}})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read('word/document.xml').decode()
        assert '<w:ins w:id="9003" w:author="A">' in xml
        assert '<w:pPrChange w:id="9002"' in xml
