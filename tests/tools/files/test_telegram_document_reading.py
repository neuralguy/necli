from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.docx_tool import docx

from necli.infrastructure.tools.files.telegram_documents import read_telegram_document


def test_read_telegram_docx_and_pdf_extracts_document_text(*, tmp_path):
    """Use the existing document extractors for Telegram uploads"""
    path = tmp_path / "notes.docx"
    result = docx(call=ToolCall(command="docx", tool_name="docx", args={
        "action": "create", "path": str(path), "blocks": ["Uploaded Word paragraph"],
    }))
    assert result.status == "ok"

    with pymupdf.open() as pdf:
        pdf.new_page().insert_text(point=(40, 60), text="Uploaded PDF paragraph")
        pdf_data = pdf.tobytes()

    assert "Uploaded Word paragraph" in read_telegram_document(filename="notes.docx", data=path.read_bytes()).text
    assert "Uploaded PDF paragraph" in read_telegram_document(filename="notes.pdf", data=pdf_data).text


@pytest.mark.parametrize(("filename", "image_format", "suffix"), [("photo.jpg", "JPEG", ".jpeg"), ("photo.bmp", "BMP", ".png")])
def test_read_telegram_raster_returns_model_ready_image(*, filename, image_format, suffix):
    """Preserve a supported raster format or convert it for model delivery"""
    buffer = BytesIO()
    Image.new(mode="RGB", size=(2, 2)).save(fp=buffer, format=image_format)
    document = read_telegram_document(filename=filename, data=buffer.getvalue())
    assert document.image_suffix == suffix

    with Image.open(fp=BytesIO(document.image)) as image:
        assert image.format == suffix[1:].upper()


@pytest.mark.parametrize("filename", [r"C:\Users\CON\..\report.py", "CON.py", "bad:name.py"])
def test_telegram_uses_safe_internal_path_for_windows_invalid_names(filename):
    """Read supported content without using unsafe upload basenames as local paths"""
    document = read_telegram_document(filename=filename, data=b"safe content\n")
    assert document.name == Path(filename.replace("\\", "/")).name
    assert "safe content" in document.text


def test_read_telegram_attachment_uses_shared_format_rules_and_limits():
    """Reject unsupported formats and retain the reader's truncation notice"""
    with pytest.raises(expected_exception=ValueError, match="Unknown file format: .zip"):
        read_telegram_document(filename="archive.zip", data=b"not read")

    document = read_telegram_document(filename="../$HOME.py", data=b"pass\n" * 1001)
    assert document.name == "$HOME.py"
    assert document.text.splitlines()[0] == "Read file $HOME.py, 1000 lines of 1001:"
    assert document.text.splitlines()[-1] == "1000: pass"
