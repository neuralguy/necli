import io
import zipfile

import pytest

from necli.infrastructure.documents.docx import parse as parser
from necli.infrastructure.documents.docx.generate import generate_paragraph_xml
from necli.infrastructure.documents.docx.models import RevisionInfo
from necli.infrastructure.documents.docx.scan import scan_body
from necli.infrastructure.documents.docx.section import (
    apply_page_num_type,
    apply_section_settings,
    apply_section_start_type,
    section_settings_from_xml,
)
from necli.infrastructure.documents.docx.symbol_fonts import decode_symbol_text
from necli.infrastructure.documents.docx.text_patch import patch_paragraph_texts
from necli.infrastructure.documents.docx.xml_utils import unescape_xml_text


@pytest.mark.parametrize("body", ["<w:p><w:r></w:p></w:r>", "<w:p></w:body><w:p/>", "<w:p>", '<"w:p"/>'])
def test_scan_rejects_malformed_boundaries(body):
    with pytest.raises(ValueError):
        scan_body(document_xml=f"<w:body>{body}</w:body>")


def test_scan_preserves_valid_offsets():
    xml = '<w:body> <w:p a="x>y"><w:r/></w:p><w:tbl/> </w:body>'
    result = scan_body(document_xml=xml)
    assert [xml[item['start']:item['end']] for item in result['elements']] == ['<w:p a="x>y"><w:r/></w:p>', '<w:tbl/>']


def test_ruby_and_revision_survive_parsing_and_generation():
    ruby = '<w:ruby><w:rt><w:r><w:t>reading</w:t></w:r></w:rt><w:rubyBase><w:r><w:t>base</w:t></w:r></w:rubyBase></w:ruby>'
    xml = f'<w:p><w:r><w:t>A</w:t></w:r><w:ins w:id="2" w:author="A"><w:r><w:t>B</w:t></w:r></w:ins><w:r>{ruby}</w:r></w:p>'
    block = parser._build_text_paragraph(base={'id': 'p', 'docxIndex': 0}, xml=xml, ctx={'numFormats': {}, 'styles': {}, 'noteNumbers': {}, 'rels': {}})
    assert [run.text for run in block.runs] == ['A', 'B', 'base']
    assert block.runs[1].ins == RevisionInfo(author='A', id='2')
    assert block.runs[2].ruby == {'rt': 'reading', 'xml': ruby}
    assert ruby in generate_paragraph_xml(block=block)


def test_page_number_paired_form_is_updated_and_removed():
    xml = '<w:sectPr><w:pgNumType w:fmt="roman" w:other="keep"></w:pgNumType><w:cols/></w:sectPr>'
    updated = apply_page_num_type(sect_pr_xml=xml, fmt='decimal', start=3)
    assert updated == '<w:sectPr><w:pgNumType w:other="keep" w:fmt="decimal" w:start="3"></w:pgNumType><w:cols/></w:sectPr>'
    assert apply_page_num_type(sect_pr_xml=updated) == '<w:sectPr><w:cols/></w:sectPr>'


def test_section_self_closing_and_paired_alignment():
    assert section_settings_from_xml(xml='<w:sectPr><w:vAlign w:val="center"></w:vAlign></w:sectPr>')['vAlign'] == 'center'
    result = apply_section_settings(sect_pr_xml='<w:sectPr/>', s={'columns': 2})
    assert '<w:pgSz ' in result and '<w:cols w:num="2"' in result and result.endswith('</w:sectPr>')


def test_text_patch_handles_inline_controls():
    xml = '<w:p><w:r><w:t>A</w:t><w:tab/><w:t>B</w:t></w:r></w:p>'
    assert '<w:tab/>' in patch_paragraph_texts(entry_xml=xml, new_text='A\tC')
    assert '<w:tab/>' not in patch_paragraph_texts(entry_xml=xml, new_text='AB')
    assert patch_paragraph_texts(entry_xml='<w:p><w:r><w:t>AB</w:t></w:r></w:p>', new_text='AC') == '<w:p><w:r><w:t xml:space="preserve">AC</w:t></w:r></w:p>'


def test_section_start_follows_headers_and_removes_paired_type():
    xml = '<w:sectPr><w:headerReference/><w:type w:val="continuous"></w:type><w:cols/></w:sectPr>'
    assert apply_section_start_type(sect_pr_xml=xml, type_='oddPage') == '<w:sectPr><w:headerReference/><w:type w:val="oddPage"/><w:cols/></w:sectPr>'


def test_symbols_and_numeric_entities():
    assert decode_symbol_text(font='Symbol', text='AB') == 'ΑΒ'
    assert decode_symbol_text(font='Wingdings 2', text='A') is None
    assert unescape_xml_text(text='&#0; &amp;#65; &#65;') == '&#0; &#65; A'


def test_parse_errors_are_narrowed(monkeypatch):
    data = io.BytesIO()
    with zipfile.ZipFile(data, mode='w') as zf:
        zf.writestr('word/styles.xml', '<broken>')
    with zipfile.ZipFile(io.BytesIO(data.getvalue())) as zf:
        assert parser._parse_styles(zf=zf, theme=None) == ({}, None)
        def broken(xml):
            raise RuntimeError('bug')
        monkeypatch.setattr(parser, 'xml_parse', broken)
        with pytest.raises(RuntimeError, match='bug'):
            parser._parse_styles(zf=zf, theme=None)


def test_inline_visible_coordinates_and_textbox_preservation():
    from necli.infrastructure.documents.docx.text_patch import _decoded

    xml = '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>A</w:t><w:tab/><w:t>B</w:t><w:br/><w:t>C</w:t><w:noBreakHyphen/><w:sym w:font="Symbol" w:char="0041"/></w:r><w:r><w:drawing><w:txbxContent><w:p><w:r><w:t>BOX</w:t></w:r></w:p></w:txbxContent></w:drawing></w:r></w:p>'
    target = 'A\tChanged\nC‑Α'
    patched = patch_paragraph_texts(xml, target)
    assert patched is not None
    assert _decoded(patched) == target
    assert '<w:b/>' in patched and '<w:tab/>' in patched and '<w:br/>' in patched
    assert '<w:sym w:font="Symbol" w:char="0041"/>' in patched and 'BOX' in patched
    patched = patch_paragraph_texts(patched, 'A\tChanged!\nC‑Α')
    assert _decoded(patched) == 'A\tChanged!\nC‑Α'


def test_negative_spacing_through_package_parse():
    from necli.infrastructure.documents.docx.blank import build_blank_docx
    from necli.infrastructure.documents.docx.patch import save_docx

    parsed = parser.parse_docx(build_blank_docx())
    data = save_docx(parsed, [{'kind': 'xml', 'xml': '<w:p><w:pPr><w:spacing w:before="-100" w:after="-30"/></w:pPr><w:r><w:t>X</w:t></w:r></w:p>'}], {})
    block = next(block for block in parser.parse_docx(data).blocks if block.runs)
    assert block.format.space_before == -100 and block.format.space_after == -30
    assert 'w:before="-100"' in generate_paragraph_xml(block)
    with pytest.raises(ValueError, match='invalid ZIP'):
        parser.parse_docx(b'not a zip')


def test_deleted_text_patches_stay_in_deleted_text_nodes():
    xml = '<w:p><w:del w:id="5"><w:r><w:rPr><w:b/></w:rPr><w:delText>old</w:delText></w:r></w:del><w:r><w:t> tail</w:t></w:r></w:p>'
    patched = patch_paragraph_texts(xml, 'new tail')
    assert '<w:delText xml:space="preserve">new</w:delText>' in patched
    assert '<w:b/>' in patched and '<w:t> tail</w:t>' in patched


def test_content_control_self_closing_paragraph_and_colocated_field_text():
    ctx = {'numFormats': {}, 'styles': {}, 'noteNumbers': {}, 'rels': {}}
    xml = '<w:sdt><w:sdtContent><w:p/></w:sdtContent></w:sdt>'
    block = parser._build_block({'name': 'w:sdt'}, 0, xml, ctx)
    assert block.runs == [] and block.sdt_shell['closeXml'] == '</w:sdtContent></w:sdt>'
    xml = '<w:p><w:r><w:t>before</w:t><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="end"/><w:t>after</w:t></w:r></w:p>'
    block = parser._build_text_paragraph({'id': 'p', 'docxIndex': 0}, xml, ctx)
    assert block.runs[0].text == 'before' and block.runs[-1].text == 'after'
    assert any(run.instr_field == 'PAGE' for run in block.runs)
