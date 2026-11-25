import base64
import mimetypes
from pathlib import Path


def read_images(*, image_paths: list) -> list[dict]:
    """Read approved images and load the SVG renderer only for vector input"""
    result = []

    for image_path in image_paths:
        path = Path(image_path)
        mime = mimetypes.guess_type(url=path.name)[0]

        if mime == "image/svg+xml":
            import pymupdf

            with pymupdf.open(filename=path) as document:
                image_data = document[0].get_pixmap(alpha=True).tobytes(output="png")

            mime = "image/png"
        elif mime in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
            image_data = path.read_bytes()
        else:
            raise ValueError(f"Unsupported image: {path}")

        encoded = base64.b64encode(s=image_data).decode(encoding="ascii")
        result.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})

    return result
