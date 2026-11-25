import base64
from io import BytesIO

import pymupdf
import pytest
from PIL import Image

from necli.bootstrap.terminal_root import _read_images
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.read import read


def test_read_svg_produces_png_attachment(tmp_path):
    """Exercise the read tool and image loader with an SVG attachment"""
    path = tmp_path / "image.svg"
    path.write_text(
        data='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="12">'
        '<rect width="16" height="12" fill="red"/></svg>',
        encoding="utf-8",
    )
    result = read(call=ToolCall(command="read", tool_name="read", args={"path": str(object=path), "offset": 1, "limit": 20}))

    assert result.status == "ok"
    assert result.image_path == path
    images = _read_images(image_paths=[result.image_path])
    header, encoded = images[0]["image_url"]["url"].split(sep=",", maxsplit=1)
    assert header == "data:image/png;base64"

    with Image.open(fp=BytesIO(base64.b64decode(s=encoded))) as image:
        assert image.size == (16, 12)
        assert image.convert(mode="RGB").getpixel(xy=(8, 6)) == (255, 0, 0)


def test_read_images_preserves_png_bytes(tmp_path):
    """Keep supported raster attachments unchanged"""
    path = tmp_path / "image.png"
    Image.new(mode="RGB", size=(2, 2), color="blue").save(fp=path)
    images = _read_images(image_paths=[path])
    header, encoded = images[0]["image_url"]["url"].split(sep=",", maxsplit=1)
    assert header == "data:image/png;base64"
    assert base64.b64decode(s=encoded) == path.read_bytes()


def test_read_images_rejects_unsupported_format(tmp_path):
    """Retain the explicit error for unsupported attachments"""
    with pytest.raises(expected_exception=ValueError, match="Unsupported image"):
        _read_images(image_paths=[tmp_path / "image.txt"])


def test_read_images_reports_invalid_svg(tmp_path):
    """Propagate SVG parsing failures instead of returning a broken attachment"""
    path = tmp_path / "invalid.svg"
    path.write_text(data="not an SVG", encoding="utf-8")

    with pytest.raises(expected_exception=pymupdf.FileDataError):
        _read_images(image_paths=[path])
