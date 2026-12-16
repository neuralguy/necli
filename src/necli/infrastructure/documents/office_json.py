from base64 import b64decode, b64encode
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile

_MAX_PARTS = 10_000
_MAX_PACKAGE_BYTES = 268_435_456


def package_to_json(*, data: bytes, format_name: str) -> dict:
    """Represent every Office package part as UTF-8 XML or lossless base64 data"""
    parts: dict[str, str | dict[str, str]] = {}

    with ZipFile(file=BytesIO(initial_bytes=data)) as package:
        entries = [entry for entry in package.infolist() if not entry.is_dir()]

        if len(entries) > _MAX_PARTS or sum(entry.file_size for entry in entries) > _MAX_PACKAGE_BYTES:
            raise ValueError("Office package exceeds JSON export size limits")

        for entry in entries:
            if entry.filename in parts:
                raise ValueError(f"Duplicate package part: {entry.filename}")

            content = package.read(name=entry)

            if entry.filename.lower().endswith((".xml", ".rels")):
                try:
                    parts[entry.filename] = content.decode(encoding="utf-8")
                except UnicodeDecodeError:
                    pass
                else:
                    continue

            parts[entry.filename] = {"base64": b64encode(s=content).decode(encoding="ascii")}

    return {"format": format_name, "parts": parts}


def package_from_json(*, parts: dict[str, str | dict[str, str]]) -> bytes:
    """Build an Office package from its validated parts without accessing other files"""
    if len(parts) > _MAX_PARTS:
        raise ValueError("Office package exceeds JSON import size limits")

    buffer = BytesIO()
    size = 0

    with ZipFile(file=buffer, mode="w", compression=ZIP_DEFLATED) as package:
        for name, value in parts.items():
            path = PurePosixPath(name)

            if not path.parts or path.as_posix() != name or path.is_absolute() or ".." in path.parts or any(char in name for char in "\\:\0"):
                raise ValueError(f"Invalid package part path: {name!r}")

            if isinstance(value, str):
                content = value.encode(encoding="utf-8")
            else:
                try:
                    content = b64decode(s=value["base64"], validate=True)
                except ValueError as error:
                    raise ValueError(f"Invalid base64 in package part: {name}") from error

            size += len(content)

            if size > _MAX_PACKAGE_BYTES:
                raise ValueError("Office package exceeds JSON import size limits")

            package.writestr(zinfo_or_arcname=name, data=content)

    missing = {"[Content_Types].xml", "_rels/.rels"} - parts.keys()

    if missing:
        raise ValueError(f"Missing required Office package parts: {', '.join(sorted(missing))}")

    return buffer.getvalue()
