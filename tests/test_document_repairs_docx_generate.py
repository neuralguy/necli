import pytest

from necli.infrastructure.documents.docx.generate import (
    apply_image_wrap,
    build_word_art_paragraph_xml,
    generate_caption_xml,
    generate_paragraph_xml,
    generate_table_model_xml,
    merge_p_pr_format,
    merge_r_pr_model,
    split_xml_children,
)
from necli.infrastructure.documents.docx.models import GeneratedBlock, ParaFormat, RevisionInfo, Run


def test_paragraph_preserves_unmodeled_children_and_optional_values():
    raw = '<w:pPr\nw:rsid="a>b"><!-- <w:tabs/> --><w:jc w:val="thaiDistribute"/><w:numPr/></w:pPr>'
    result = merge_p_pr_format(raw_p_pr=raw, fmt=ParaFormat())
    assert '<!-- <w:tabs/> -->' in result
    assert '<w:jc w:val="thaiDistribute"/>' in result
    assert '<w:numPr/>' in result
    assert 'w:rsid="a>b"' in result


@pytest.mark.parametrize('fragment', ['</w:x>', '<w:x>', '<w:x></w:y>'])
def test_split_rejects_unbalanced_xml(fragment):
    with pytest.raises(ValueError):
        split_xml_children(xml=fragment)


def test_spacing_and_font_slots():
    result = merge_p_pr_format(raw_p_pr='<w:pPr></w:pPr>', fmt=ParaFormat(space_before=-40, line_raw_twips=240))
    assert 'w:before="-40"' in result
    assert 'w:line="240"' in result
    result = merge_p_pr_format(raw_p_pr='<w:pPr><w:spacing w:before="-100" w:after="20"/></w:pPr>', fmt=ParaFormat(space_after=30))
    assert 'w:before="-100"' in result
    assert 'w:after="30"' in result
    result = merge_r_pr_model(raw_r_pr='<w:rPr><w:rFonts w:ascii="A" w:cs="B"/></w:rPr>', run=Run(text='x', font='A'), inside_link=False)
    assert 'w:cs="A"' in result
    assert 'w:hAnsi="A"' in result


@pytest.mark.parametrize('field', ['ref_field', 'instr_field'])
def test_deleted_field_result(field):
    run = Run(text='result', del_=RevisionInfo(author='A'), **{field: 'Ref'})
    xml = generate_paragraph_xml(block=GeneratedBlock(type='paragraph', runs=[run]))
    assert '<w:delText xml:space="preserve">result</w:delText>' in xml


def test_revision_sequence_is_scoped_to_context():
    block = GeneratedBlock(type='paragraph', runs=[Run(text='a', ins=RevisionInfo(author='A'))])
    ctx = {}
    first = generate_paragraph_xml(block=block, ctx=ctx)
    second = generate_paragraph_xml(block=block, ctx=ctx)
    other = generate_paragraph_xml(block=block, ctx={})
    assert 'w:id="9001"' in first
    assert 'w:id="9002"' in second
    assert first == other


def test_explicit_revision_ids_do_not_collide_in_shared_generation_context():
    """Reserve later explicit identifiers and remap duplicate requests"""
    block = GeneratedBlock(type='paragraph', runs=[Run(text='a', ins=RevisionInfo(author='A')), Run(text='b', ins=RevisionInfo(author='B', id='9001')), Run(text='c', ins=RevisionInfo(author='C', id='9001'))])
    xml = generate_paragraph_xml(block=block, ctx={})
    assert 'w:id="9002" w:author="A"' in xml
    assert 'w:id="9001" w:author="B"' in xml
    assert 'w:id="9003" w:author="C"' in xml


def test_table_and_multiple_drawings():
    assert generate_table_model_xml(model={'rows': [[{'text': 'x'}]]}).endswith('</w:tbl><w:p/>')
    source = '<wp:anchor><wp:docPr/></wp:anchor><wp:anchor><wp:docPr/></wp:anchor>'
    assert apply_image_wrap(xml=source, wrap=None).count('<wp:inline ') == 2
    wrapped = apply_image_wrap(xml=source, wrap='square-left')
    assert wrapped.count('<wp:positionH ') == 2
    assert wrapped.count('<wp:wrapSquare ') == 2


def test_caption_and_wordart_validation():
    assert ' SEQ Figure ' in generate_caption_xml(label='Figure', number=1, text='test')
    with pytest.raises(ValueError):
        generate_caption_xml(label='Figure bad', number=1, text='')
    with pytest.raises(ValueError):
        build_word_art_paragraph_xml(word_art_id='unknown')
    xml = build_word_art_paragraph_xml(word_art_id='wordArt-3')
    assert '<a:noFill/><a:ln><a:solidFill>' in xml


@pytest.mark.parametrize('block', [GeneratedBlock(type='listItem', list={}), GeneratedBlock(type='paragraph', runs=[Run(text='x', link={'tooltip': 'x'})]), GeneratedBlock(type='paragraph', runs=[Run(text='x', link={'href': 'https://example.org'})])])
def test_invalid_list_and_link_fail_loudly(block):
    with pytest.raises(ValueError):
        generate_paragraph_xml(block=block)


def test_invalid_table_run_and_alignment_values():
    for cell in ({'paras': [{'runs': [{'math': {'omml': 123}}]}]}, {'text': 'x', 'vAlign': 'middle'}, {'text': 'x', 'align': 'centre'}, {'text': None}):
        with pytest.raises(ValueError):
            generate_table_model_xml({'rows': [[cell]]})
