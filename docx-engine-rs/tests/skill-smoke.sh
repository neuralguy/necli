#!/usr/bin/env bash
# End-to-end test of the documented Rust-only DOCX backend workflow.
# Python's *standard library* only assembles JSON and checks output; it never
# imports or calls the original Python DOCX engine.
set -euo pipefail
DOCX_ENGINE="${1:-$(cd "$(dirname "$0")/.." && pwd)/target/debug/docx-engine}"
test -x "$DOCX_ENGINE"
DOCX_ENGINE="$(realpath "$DOCX_ENGINE")" python3 - <<'PY'
import base64
import json
import os
import pathlib
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

engine = os.environ['DOCX_ENGINE']


def invoke(payload):
    completed = subprocess.run([engine], input=json.dumps(payload, ensure_ascii=False) + '\n',
                               text=True, capture_output=True, check=True)
    result = json.loads(completed.stdout)
    assert result.get('ok') is True, (payload['cmd'], result)
    return result


with tempfile.TemporaryDirectory(prefix='rust-docx-skill-smoke-') as directory:
    work = pathlib.Path(directory)
    blank, report, final = (work / n for n in ['blank.docx', 'report.docx', 'edited.docx'])
    invoke({'cmd': 'new', 'out': str(blank)})
    original = blank.read_bytes()
    parsed_blank = invoke({'cmd': 'parse', 'path': str(blank)})
    assert parsed_blank['blocks'][-1]['hidden'] is True
    math = invoke({'cmd': 'latex2omml', 'latex': r'\frac{a}{b}'})['omml']
    assert '<m:f>' in math
    png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/vFsAAAAASUVORK5CYII='
    blocks = [
        {'kind': 'generated', 'block': {'type': 'heading', 'level': 1, 'text': 'DOCX Rust report'}},
        {'kind': 'generated', 'block': {'type': 'paragraph', 'runs': [
            {'text': 'Result: ', 'bold': True, 'sizeHalfPoints': 28},
            {'text': '42', 'color': '1765A6'}, {'math': {'omml': math}}],
            'format': {'align': 'left', 'spaceAfter': 120}}},
        {'kind': 'generated', 'block': {'type': 'table', 'table': {'rows': [
            [{'text': 'Name', 'bold': True}, {'text': 'Value', 'bold': True}],
            [{'text': 'Rust'}, {'text': '42'}]], 'colWidthsPct': [45, 55]}}},
        {'kind': 'image', 'image': {'mime': 'image/png', 'base64': png,
                                  'widthPx': 100, 'heightPx': 100, 'align': 'center', 'wrap': 'inline'}},
        {'kind': 'chart', 'chart': {'kind': 'bar', 'title': 'Revenue', 'categories': ['A', 'B'],
                                  'series': [{'name': 'Sales', 'values': [10, 20]}]}},
        {'kind': 'generated', 'block': {'type': 'listItem',
            'list': {'numId': '1', 'ilvl': 0}, 'text': 'A bullet'}}
    ]
    invoke({'cmd': 'save', 'path': str(blank), 'out': str(report), 'blocks': blocks,
            'options': {'footer': {'pageNumber': True}}})
    assert blank.read_bytes() == original, 'Original file unexpectedly modified'
    parsed = invoke({'cmd': 'parse', 'path': str(report)})
    visible = [b for b in parsed['blocks'] if not b.get('hidden')]
    assert len(visible) == len(blocks), [(b.get('type'), b.get('text')) for b in visible]
    assert any(b['type'] == 'table' for b in visible)
    assert any(b['type'] == 'image' for b in visible)
    assert any(b.get('label') == 'Chart' for b in visible)
    assert parsed['footerHasPageNumber'] is True
    assert '<w:p' in invoke({'cmd': 'blockXml', 'path': str(report),
                             'index': visible[1]['docxIndex']})['xml']
    final_blocks = []
    for block in visible:
        if block['docxIndex'] == visible[1]['docxIndex']:
            final_blocks.append({'kind': 'generated', 'block': {
                'type': 'paragraph', 'text': 'Updated second paragraph'}})
        else:
            final_blocks.append({'kind': 'original', 'docxIndex': block['docxIndex']})
    invoke({'cmd': 'save', 'path': str(report), 'out': str(final), 'blocks': final_blocks})
    assert invoke({'cmd': 'parse', 'path': str(final)})['blocks'][1]['text'] == 'Updated second paragraph'
    assert report.read_bytes() != final.read_bytes()
    with zipfile.ZipFile(final) as package:
        assert package.testzip() is None
        for part in package.namelist():
            if part.endswith(('.xml', '.rels')):
                ET.fromstring(package.read(part))
        assert 'word/charts/chart1.xml' in package.namelist()
        assert any(p.startswith('word/media/') for p in package.namelist())
    print('PASS: Rust CLI new, parse, save, preserve originals, rich runs, OMML, tables, image, chart, list, footer, ZIP/XML')
PY
