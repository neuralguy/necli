"""Differential editing of noncanonical PPTX packages and complex Python fixtures."""
import copy
import json
import os
import pathlib
import subprocess
import sys
import tempfile

from necli.infrastructure.documents.pptx.engine import PptxDocument
from necli.infrastructure.documents.pptx.operations import apply_operations
from necli.infrastructure.documents.pptx.render import render_svg


def sanitize(value):
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items()
                if k not in ('anchor', 'body_prefix', 'body_suffix', 'dirty', 'structure_dirty')}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    return value


def check_case(src, operations, binary, output):
    python_doc = PptxDocument.open_bytes(src.read_bytes())
    python_results = apply_operations(python_doc, copy.deepcopy(operations))
    python_doc = PptxDocument.open_bytes(python_doc.to_bytes())
    command = {'cmd': 'apply', 'path': str(src), 'out': str(output), 'operations': operations}
    process = subprocess.run([binary], input=json.dumps(command) + '\n', text=True,
                             capture_output=True, check=True)
    result = json.loads(process.stdout)
    assert result['ok'], (src.name, operations, result)
    assert result['results'] == python_results, (src.name, operations, result['results'], python_results)
    rust_doc = PptxDocument.open_bytes(output.read_bytes())
    assert sanitize(python_doc.to_model()) == sanitize(rust_doc.to_model()), (src.name, operations)
    # A visually identical slide with a broken or missing image/chart relation
    # is not actually a compatible PowerPoint document.
    for py_slide, rust_slide in zip(python_doc.deck.slides, rust_doc.deck.slides):
        py_rels = python_doc.archive.read_rels(part_path=py_slide.path)
        rust_rels = rust_doc.archive.read_rels(part_path=rust_slide.path)
        assert py_rels == rust_rels, (src.name, operations, py_slide.path, py_rels, rust_rels)
    for i in range(len(python_doc.deck.slides)):
        command = {'cmd': 'renderSvg', 'path': str(output), 'slideIndex': i, 'fitWidthPx': 960}
        process = subprocess.run([binary], input=json.dumps(command) + '\n', text=True,
                                 capture_output=True, check=True)
        svg = json.loads(process.stdout)
        assert svg['ok'], (src.name, operations, svg)
        assert svg['svg'] == render_svg(python_doc, i, 960), (src.name, operations, i)


with tempfile.TemporaryDirectory(prefix='pptx-complex-parity-') as path:
    root = pathlib.Path(path)
    subprocess.run([sys.executable, 'tests/fixtures-generator.py', str(root)], check=True)
    binary = os.environ.get('PPTX_RUST_BINARY', 'target/debug/pptx-engine')
    cases = {
        'layout_id9': [
            [{'op': 'insert_blank_slide', 'slide_index': 1}],
            [{'op': 'duplicate_slide', 'slide_index': 0}],
        ],
        'no_layout': [
            [{'op': 'insert_blank_slide', 'slide_index': 1}],
            [{'op': 'duplicate_slide', 'slide_index': 0}],
        ],
        'custom_slide_name': [
            [{'op': 'insert_blank_slide', 'slide_index': 0}],
            [{'op': 'insert_blank_slide', 'slide_index': 1}],
            [{'op': 'duplicate_slide', 'slide_index': 0}],
            [{'op': 'insert_blank_slide', 'slide_index': 1},
             {'op': 'add_text', 'slide_index': 1, 'text': 'second'},
             {'op': 'move_slide', 'from_index': 1, 'to_index': 0}],
        ],
        'relocated_theme': [
            [{'op': 'duplicate_slide', 'slide_index': 0}],
            [{'op': 'set_text', 'slide_index': 0, 'element_id': '2', 'text': 'Changed'}],
        ],
        'adjusted': [
            [{'op': 'set_fill', 'slide_index': 0, 'element_id': '2',
              'fill': {'type': 'solid', 'color': '#987654'}}],
            [{'op': 'transform', 'slide_index': 0, 'element_id': '2',
              'patch': {'rot': 2400000, 'x': 150000}}],
        ],
        'merged_table': [
            [{'op': 'edit_table_cell', 'slide_index': 0, 'element_id': '2',
              'row': 2, 'column': 2, 'text': 'Updated'}],
            [{'op': 'duplicate_slide', 'slide_index': 0, 'clear_text': True}],
        ],
        'nested_group': [
            [{'op':'set_text','slide_index':0,'element_id':'6','text':'Deep edit'}],
            [{'op':'set_fill','slide_index':0,'element_id':'3','fill':{'type':'solid','color':'#445566'}}],
            [{'op':'duplicate_slide','slide_index':0,'clear_text':True}],
            [{'op':'transform','slide_index':0,'element_id':'2','patch':{'rot':980000}}],
            [{'op':'delete_element','slide_index':0,'element_id':'6'}],
        ],
        'external_link': [
            [{'op':'set_text','slide_index':0,'element_id':'2','text':'Link changed','replace_all':False}],
            [{'op':'duplicate_slide','slide_index':0}],
        ],
        'background': [
            [{'op':'set_slide_background','slide_index':0,'color':'#102030'}],
            [{'op':'duplicate_slide','slide_index':0}],
        ],
        'rotated_picture': [
            [{'op':'set_picture_opacity','slide_index':0,'element_id':'2','opacity':0.4}],
            [{'op':'set_picture_crop','slide_index':0,'element_id':'2','src_rect':{'l':0.1,'r':0.15}}],
        ],
        'multi_slide': [
            [{'op':'insert_blank_slide','slide_index':2}, {'op':'set_slide_background','slide_index':2,'color':'#AABBCC'}],
            [{'op':'move_slide','from_index':3,'to_index':0}, {'op':'delete_slide','slide_index':2}],
        ],
        'chart': [
            [{'op':'duplicate_slide','slide_index':0}],
            [{'op':'add_text','slide_index':0,'text':'Supplementary'},
             {'op':'duplicate_slide','slide_index':0,'clear_text':True}],
        ],
        'picture': [
            [{'op':'duplicate_slide','slide_index':0}],
            [{'op':'set_picture_crop','slide_index':0,'element_id':'2',
              'src_rect':{'l':0.1,'r':0.1,'t':0.05,'b':0.05}},
             {'op':'duplicate_slide','slide_index':0}],
        ],
        'title': [
            [{'op': 'duplicate_slide', 'slide_index': 0, 'clear_text': True}],
            [{'op': 'set_text', 'slide_index': 0, 'element_id': '2', 'text': 'Edited title'}],
        ],
        'rich_text': [
            [{'op': 'set_font', 'slide_index': 0, 'element_id': '2',
              'patch': {'italic': True, 'color': '#ABCDEF'}}],
            [{'op': 'set_text', 'slide_index': 0, 'element_id': '2',
              'text': 'First', 'replace_all': False}],
            [{'op': 'set_paragraph_format', 'slide_index': 0, 'element_id': '2',
              'patch': {'align': 'center', 'space_after': 25}}],
        ],
    }
    count = 0
    for name, scenarios in cases.items():
        for ops in scenarios:
            check_case(root / f'{name}.pptx', ops, binary, root / 'result.pptx')
            count += 1
            print('PASS', name, json.dumps(ops, ensure_ascii=False))
    print('Validated', count, 'complex OOXML edit batches')
