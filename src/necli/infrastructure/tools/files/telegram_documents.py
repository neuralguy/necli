import re
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from necli.core.models.telegram import IncomingDocument
from necli.infrastructure.tools.files.read import TOOL, read_path


def read_telegram_document(*, filename: str | None, data: bytes) -> IncomingDocument:
    """Extract an uploaded file with the shared reader without exposing local paths"""
    name = ""

    if filename:
        name = " ".join(Path(filename.replace("\\", "/")).name.splitlines())

    if name in {"", ".", ".."}:
        name = "attachment"

    suffix = Path(name).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
        suffix = ""

    with TemporaryDirectory() as directory:
        path = Path(directory) / f"attachment{suffix}"
        path.write_bytes(data=data)
        result = read_path(
            path=path, path_str=name, display_path=name, offset=0,
            limit=TOOL.descriptor.input_schema["properties"]["limit"]["default"], command="read",
        )

        if result.status != "ok":
            raise ValueError(result.output)

        if result.image_path is not None:
            with Image.open(fp=path) as image:
                suffix = f".{image.format.lower()}"

                if image.format in {"GIF", "JPEG", "PNG", "WEBP"}:
                    image.verify()
                else:
                    output = BytesIO()
                    image.convert(mode="RGBA").save(fp=output, format="PNG")
                    data = output.getvalue()
                    suffix = ".png"

            return IncomingDocument(name=name, image=data, image_suffix=suffix)

    header, _, body = result.output.partition("\n")

    if not result.full_content:
        body = f"{header}\n{body}"

    return IncomingDocument(name=name, text=body)
