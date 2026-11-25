"""Compare image media names, content-types, relationships, and models with Python."""
import base64
import json
import mimetypes
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from necli.infrastructure.documents.pptx.engine import PptxDocument
from necli.infrastructure.documents.pptx.operations import apply_operations

BINARY = os.getenv('PPTX_RUST_BINARY', 'target/debug/pptx-engine')
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg==')


def content_type(archive, extension):
    root = ET.fromstring(archive.read_bytes('[Content_Types].xml'))
    for child in root:
        if child.get('Extension', '').lower() == extension.lower():
            return child.get('ContentType')
    raise AssertionError('missing content type ' + extension)


with tempfile.TemporaryDirectory(prefix='pptx-rust-media-') as work:
    work = Path(work)
    dotted_directory = work / 'a.folder.with.periods'
    dotted_directory.mkdir()
    no_extension = dotted_directory / 'picture'
    no_extension.write_bytes(PNG)
    with_extension = work / 'picture.jfif'
    with_extension.write_bytes(PNG)
    cases = [
        ('png', {'data_base64': base64.b64encode(PNG).decode(), 'extension': 'png'}, 'png'),
        ('jpe', {'data_base64': base64.b64encode(PNG).decode(), 'extension': 'jpe'}, 'jpe'),
        ('jfif', {'data_base64': base64.b64encode(PNG).decode(), 'extension': 'jfif'}, 'jfif'),
        ('ico', {'data_base64': base64.b64encode(PNG).decode(), 'extension': 'ICO'}, 'ico'),
        ('avif', {'data_base64': base64.b64encode(PNG).decode(), 'extension': '.avif'}, 'avif'),
        ('emf', {'data_base64': base64.b64encode(PNG).decode(), 'extension': 'emf'}, 'emf'),
        ('bmp', {'data_base64': base64.b64encode(PNG).decode(), 'extension': 'bmp'}, 'bmp'),
        ('webp', {'data_base64': base64.b64encode(PNG).decode(), 'extension': 'webp'}, 'webp'),
        ('custom', {'data_base64': base64.b64encode(PNG).decode(), 'extension': 'custom'}, 'custom'),
        ('extensionless path in dotted dir', {'image_path': str(no_extension), 'extension': 'png'}, 'png'),
        ('path extension overrides fallback', {'image_path': str(with_extension), 'extension': 'png'}, 'jfif'),
    ]
    for name, source, ext in cases:
        base = PptxDocument.create_blank()
        original = work / 'blank.pptx'
        original.write_bytes(base.to_bytes())
        output = work / 'rust.pptx'
        op = {'op': 'add_picture', 'slide_index': 0, 'transform': {'x': 0, 'y': 0, 'cx': 900000, 'cy': 900000}, **source}
        expected = apply_operations(base, [op])
        original_py = PptxDocument.open_bytes(base.to_bytes())
        query = {'cmd': 'apply', 'path': str(original), 'out': str(output), 'operations': [op]}
        run = subprocess.run([BINARY], input=json.dumps(query)+'\n', text=True, capture_output=True, check=True)
        got = json.loads(run.stdout)
        assert got['ok'], (name, got)
        assert expected == got['results'], (name, expected, got['results'])
        rust = PptxDocument.open_bytes(output.read_bytes())
        assert rust.to_model()['slides'][0]['elements'][0]['media_ref'] == f'ppt/media/image1.{ext}'
        assert rust.to_model()['slides'][0]['elements'][0]['media_ref'] == original_py.to_model()['slides'][0]['elements'][0]['media_ref']
        assert rust.archive.read_rels('ppt/slides/slide1.xml') == original_py.archive.read_rels('ppt/slides/slide1.xml')
        expected_mime = mimetypes.types_map.get('.'+ext, f'image/{ext}')
        assert content_type(rust.archive, ext) == content_type(original_py.archive, ext) == expected_mime, (name, content_type(rust.archive, ext), expected_mime)
        # Python deflates XML and relationship parts; media stays STORED.
        with zipfile.ZipFile(output) as package:
            for member in package.infolist():
                expected_method = (zipfile.ZIP_DEFLATED if member.filename.lower().endswith(('.xml', '.rels'))
                                   else zipfile.ZIP_STORED)
                assert member.compress_type == expected_method, (name, member.filename,
                    member.compress_type, expected_method)
        print('PASS', name, ext, expected_mime)
    print('Validated', len(cases), 'image media parity cases')
