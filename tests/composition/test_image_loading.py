import base64

import pytest
from PIL import Image

from necli.infrastructure.filesystem.images import read_images
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.read import read


@pytest.mark.parametrize(argnames="suffix", argvalues=[".svg", ".SVG"])
def test_read_svg_returns_source(*, tmp_path, suffix):
    """Return SVG source text without creating an image attachment"""
    path = tmp_path / f"image{suffix}"
    content = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="12">\n'
        '<rect width="16" height="12" fill="red"/>\n</svg>'
    )
    path.write_text(data=content, encoding="utf-8")
    result = read(call=ToolCall(
        command="read", tool_name="read",
        args={"path": str(object=path), "offset": 0, "limit": 20},
    ))

    assert result.status == "ok"
    assert result.output.partition("\n")[2] == "\n".join(
        f"{number}: {line}" for number, line in enumerate(content.splitlines(), start=1)
    )
    assert result.full_content
    assert result.image_path is None
    assert not result.image_paths


def test_read_svg_respects_line_range(*, tmp_path):
    """Apply ordinary text pagination and filesystem effects to SVG source"""
    path = tmp_path / "image.svg"
    path.write_text(data='<svg>\n<text>Привет</text>\n</svg>', encoding="utf-8")
    result = read(call=ToolCall(
        command="read", tool_name="read",
        args={"path": str(object=path), "offset": 1, "limit": 1},
    ))

    assert result.status == "ok"
    assert result.output.split(sep="\n", maxsplit=1)[1] == "2: <text>Привет</text>"
    assert not result.full_content
    assert result.image_path is None
    assert not result.image_paths
    assert result.data["line_count"] == 1
    assert (result.effects[0].start, result.effects[0].end) == (2, 2)


def test_read_images_preserves_png_bytes(tmp_path):
    """Keep supported raster attachments unchanged"""
    path = tmp_path / "image.png"
    Image.new(mode="RGB", size=(2, 2), color="blue").save(fp=path)
    result = read(call=ToolCall(
        command="read", tool_name="read",
        args={"path": str(object=path), "offset": 1, "limit": 20},
    ))

    assert result.status == "ok"
    assert result.image_path == path
    images = read_images(image_paths=[result.image_path])
    header, encoded = images[0]["image_url"]["url"].split(sep=",", maxsplit=1)
    assert header == "data:image/png;base64"
    assert base64.b64decode(s=encoded) == path.read_bytes()


def test_read_images_rejects_unsupported_format(tmp_path):
    """Retain the explicit error for unsupported attachments"""
    with pytest.raises(expected_exception=ValueError, match="Unsupported image"):
        read_images(image_paths=[tmp_path / "image.txt"])


@pytest.mark.parametrize(
    argnames="content", argvalues=["not an SVG", "", '<svg xmlns="http://www.w3.org/2000/svg"><'],
)
def test_read_returns_invalid_svg_source(*, tmp_path, content):
    """Expose empty or malformed SVG source so the markup can be edited"""
    path = tmp_path / "invalid.svg"
    path.write_text(data=content, encoding="utf-8")
    result = read(call=ToolCall(
        command="read", tool_name="read",
        args={"path": str(object=path), "offset": 0, "limit": 20},
    ))

    assert result.status == "ok"
    assert result.exit_code == 0
    header, _, body = result.output.partition("\n")

    if content:
        assert body == f"1: {content}"
    else:
        assert header == f"Read file {path}, 0 lines:"
        assert body == ""

    assert result.full_content
    assert result.image_path is None
    assert not result.image_paths
