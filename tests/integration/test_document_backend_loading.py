import base64

import pymupdf

from necli.infrastructure.filesystem.images import read_images
from necli.infrastructure.tools.files.read import _read_pdf


def test_pdf_backend_extracts_text_after_deferred_loading(*, tmp_path):
    """Exercise the actual document parsers after their deferred import boundary"""
    path = tmp_path / "document.pdf"

    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text(point=(72, 72), text="PDF source contents")
        document.save(filename=path)

    output = _read_pdf(path=path)
    assert output == "[PDF · pages: 1]\n\n## Page 1\n\nPDF source contents"


def test_svg_backend_preserves_provider_png_attachment(*, tmp_path):
    """Rasterize vector input on demand without changing the image protocol"""
    path = tmp_path / "image.svg"
    path.write_text(data='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="12"><rect width="16" height="12" fill="red"/></svg>', encoding="utf-8")
    attachments = read_images(image_paths=[path])
    header, encoded = attachments[0]["image_url"]["url"].split(sep=",", maxsplit=1)
    assert header == "data:image/png;base64"
    assert base64.b64decode(s=encoded).startswith(b"\x89PNG\r\n\x1a\n")
