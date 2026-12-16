from __future__ import annotations

import zipfile
import zlib
from copy import copy
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from necli.infrastructure.documents.pptx.constants import NS, R_NS
from necli.infrastructure.documents.pptx.models import SlideSize
from necli.infrastructure.documents.pptx.xmlutil import (
    attr_int,
    local,
    parse_xml,
    qn,
    xml_escape_attr,
    xml_spans,
)

REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_MAX_ARCHIVE_PARTS = 10_000
_MAX_PART_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 256 * 1024 * 1024


@dataclass(slots=True, frozen=True)
class Relationship:
    """Store one OOXML relationship entry"""

    id: str
    type: str
    target: str
    target_mode: str | None = None


def rels_path_for(part_path: str) -> str:
    """Return the relationship part path associated with an OOXML part"""

    if part_path in {"", "/"}:
        return "_rels/.rels"

    path = PurePosixPath(part_path)
    return str(path.parent / "_rels" / f"{path.name}.rels")


def resolve_target(base_part: str, target: str) -> str:
    """Resolve a relationship target against its owning package part"""

    if target.startswith("/"):
        return target.lstrip("/")

    parts: list[str] = list(PurePosixPath(base_part).parent.parts)
    for piece in target.split("/"):
        if piece in {"", "."}:
            continue

        if piece == "..":
            if parts:
                parts.pop()
        else:
            parts.append(piece)

    return "/".join(parts)


def relative_target(base_part: str, target_part: str) -> str:
    """Return a relative OOXML relationship target"""
    base = list(PurePosixPath(base_part).parent.parts)
    target = list(PurePosixPath(target_part).parts)
    while base and target and base[0] == target[0]:
        base.pop(0)
        target.pop(0)

    return "/".join([".."] * len(base) + target)


class PackageArchive:
    """Store PPTX package parts in memory and provide relationship-aware operations"""

    def __init__(self, entries: dict[str, bytes]):
        """Initialize the archive from an existing mapping of package parts"""

        self.entries = entries
        self._entry_info: dict[str, zipfile.ZipInfo] = {}

    @classmethod
    def open(cls, data: bytes) -> PackageArchive:
        """Validate and load PPTX bytes into an in-memory archive"""

        try:
            with zipfile.ZipFile(file=BytesIO(initial_bytes=data), mode="r") as package:
                parts = [info for info in package.infolist() if not info.is_dir()]
                if len(parts) > _MAX_ARCHIVE_PARTS:
                    raise ValueError(
                        f"PPTX contains too many parts (>{_MAX_ARCHIVE_PARTS})"
                    )

                entries: dict[str, bytes] = {}
                total_size = 0
                metadata: dict[str, zipfile.ZipInfo] = {}
                for info in parts:
                    if info.filename in entries:
                        raise ValueError(f"Duplicate PPTX part: {info.filename}")
                    if info.file_size > _MAX_PART_UNCOMPRESSED_BYTES:
                        raise ValueError(
                            f"PPTX part '{info.filename}' exceeds the {_MAX_PART_UNCOMPRESSED_BYTES // (1024 * 1024)}MB limit"
                        )

                    remaining = _MAX_ARCHIVE_UNCOMPRESSED_BYTES - total_size
                    if info.file_size > remaining:
                        raise ValueError("PPTX exceeds the uncompressed archive limit")

                    limit = min(_MAX_PART_UNCOMPRESSED_BYTES, remaining)
                    chunks: list[bytes] = []
                    size = 0
                    with package.open(name=info) as stream:
                        stream._left = limit + 1
                        while True:
                            chunk = stream.read(n=min(64 * 1024, limit + 1 - size))
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > limit:
                                raise ValueError(f"PPTX part '{info.filename}' exceeds uncompressed limits")
                            chunks.append(chunk)
                    if size != info.file_size:
                        raise ValueError(f"PPTX part '{info.filename}' has an incorrect uncompressed size")
                    total_size += size
                    entries[info.filename] = b"".join(chunks)
                    metadata[info.filename] = info
        except (zipfile.BadZipFile, zlib.error, RuntimeError, EOFError, NotImplementedError) as exc:
            raise ValueError("Input is not a valid PPTX/ZIP package") from exc

        archive = cls(entries=entries)
        archive._entry_info = metadata
        return archive

    def read_bytes(self, path: str) -> bytes | None:
        """Return raw bytes for one package part when it exists"""

        return self.entries.get(path)

    def read_text(self, path: str) -> str | None:
        """Decode one package part as UTF-8 text when it exists"""

        data = self.read_bytes(path=path)
        if data is None:
            return None

        return data.decode(encoding="utf-8")

    def write_text(self, path: str, content: str) -> None:
        """Replace or create one UTF-8 text package part"""

        self.entries[path] = content.encode(encoding="utf-8")

    def read_rels(self, part_path: str) -> dict[str, Relationship]:
        """Parse relationships associated with one package part"""

        xml = self.read_text(path=rels_path_for(part_path=part_path))
        if xml is None:
            return {}

        try:
            root = parse_xml(xml=xml)
        except ET.ParseError as exc:
            raise ValueError(f"Malformed relationships for {part_path}") from exc
        relationships: dict[str, Relationship] = {}
        for child in root:
            if local(tag=child.tag) != "Relationship":
                continue

            try:
                relation = Relationship(
                    id=child.attrib["Id"],
                    type=child.attrib["Type"],
                    target=child.attrib["Target"],
                    target_mode=child.get(key="TargetMode"),
                )
            except KeyError as exc:
                raise ValueError(f"Malformed relationships for {part_path}: missing {exc.args[0]}") from exc
            relationships[relation.id] = relation

        return relationships

    def write_rels(
        self, part_path: str, relationships: dict[str, Relationship]
    ) -> None:
        """Serialize relationships associated with one package part"""

        root = ET.Element(f"{{{REL_NS}}}Relationships")
        for relation in relationships.values():
            attrs = {
                "Id": relation.id,
                "Type": relation.type,
                "Target": relation.target,
            }
            if relation.target_mode:
                attrs["TargetMode"] = relation.target_mode

            ET.SubElement(root, f"{{{REL_NS}}}Relationship", attrs)

        xml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + ET.tostring(
            element=root,
            encoding="unicode",
        )
        self.write_text(path=rels_path_for(part_path=part_path), content=xml)

    def relate(self, part_path: str, kind: str, target: str, *, external: bool = False) -> Relationship:
        """Reuse or add a relationship from a package part"""
        relationships = self.read_rels(part_path=part_path)
        relationship_type = f"{R_NS}/{kind}"
        mode = None

        if external:
            mode = "External"
        else:
            target = relative_target(base_part=part_path, target_part=target)

        for relation in relationships.values():
            if (relation.type, relation.target, relation.target_mode) == (relationship_type, target, mode):
                return relation

        number = 1
        while f"rId{number}" in relationships:
            number += 1

        relation = Relationship(id=f"rId{number}", type=relationship_type, target=target, target_mode=mode)
        relationships[relation.id] = relation
        self.write_rels(part_path=part_path, relationships=relationships)
        return relation

    def related_part(self, part_path: str, kind: str) -> str | None:
        """Find an internal package part related to the owner by type"""
        for relation in self.read_rels(part_path=part_path).values():
            if relation.target_mode != "External" and relation.type.endswith(f"/{kind}"):
                return resolve_target(base_part=part_path, target=relation.target)

        return None

    def next_part(self, stem: str, extension: str) -> str:
        """Allocate a numbered part path outside current package entries"""
        number = 1
        while f"{stem}{number}.{extension}" in self.entries:
            number += 1

        return f"{stem}{number}.{extension}"

    def set_content_type(self, part_path: str, content_type: str) -> None:
        """Register a content type for an individual package part"""
        path = "[Content_Types].xml"
        xml = self.read_text(path=path)
        if xml is None:
            raise ValueError(f"{path} is missing")

        root = parse_xml(xml=xml)
        name = f"/{part_path}"
        if any(child.get(key="PartName") == name for child in root):
            return

        span = xml_spans(xml=xml)[0]
        declaration = f'<Override xmlns="http://schemas.openxmlformats.org/package/2006/content-types" PartName="{xml_escape_attr(value=name)}" ContentType="{content_type}"/>'
        self.write_text(path=path, content=xml[:span.close_start] + declaration + xml[span.close_start:])

    def invalid_theme_styles(self) -> list[str]:
        """Find theme format schemes missing required style entries"""
        invalid = []
        for path, data in self.entries.items():
            if not (path.startswith("ppt/theme/") and path.endswith(".xml")):
                continue

            root = parse_xml(xml=data.decode(encoding="utf-8-sig"))
            if local(tag=root.tag) != "theme":
                continue

            for name in ("fillStyleLst", "lnStyleLst", "effectStyleLst", "bgFillStyleLst"):
                styles = root.find(path=f"a:themeElements/a:fmtScheme/a:{name}", namespaces=NS)
                if styles is None or len(styles) < 3:
                    invalid.append(f"{path}: {name} requires at least three styles")

        return invalid

    def missing_parts(self) -> list[str]:
        """List absent package parts and targets of live internal relationships"""
        missing = {"[Content_Types].xml", "_rels/.rels", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"} - self.entries.keys()
        for path in self.entries:
            part = PurePosixPath(path)
            if part.parent.name != "_rels" or not part.name.endswith(".rels"):
                continue

            owner = ""
            if path != "_rels/.rels":
                owner = str(part.parent.parent / part.name.removesuffix(".rels"))
                if owner not in self.entries:
                    missing.add(owner)
                    continue

            for relation in self.read_rels(part_path=owner).values():
                if relation.target_mode == "External":
                    continue

                target = resolve_target(base_part=owner, target=relation.target.split("#", 1)[0])
                if target not in self.entries:
                    missing.add(target)

        return sorted(missing)

    def read_presentation(self) -> tuple[SlideSize, list[str]]:
        """Read presentation dimensions and ordered slide part paths"""

        xml = self.read_text(path="ppt/presentation.xml")
        if xml is None:
            raise ValueError("ppt/presentation.xml is missing")

        try:
            root = parse_xml(xml=xml)
        except ET.ParseError as exc:
            raise ValueError("ppt/presentation.xml is malformed") from exc

        size_node = root.find(path=qn(prefix="p", local="sldSz"))
        size = SlideSize(
            cx=attr_int(element=size_node, key="cx", default=9_144_000),
            cy=attr_int(element=size_node, key="cy", default=6_858_000),
        )
        relationships = self.read_rels(part_path="ppt/presentation.xml")
        slide_paths: list[str] = []
        listing = root.find(path=qn(prefix="p", local="sldIdLst"))
        if listing is not None:
            for item in listing:
                relation_id = item.get(key=qn(prefix="r", local="id"))
                if relation_id not in relationships:
                    raise ValueError("presentation slide relationship is missing")

                if relationships[relation_id].target_mode == "External":
                    raise ValueError("presentation slide relationship is external")

                slide_paths.append(
                    resolve_target(
                        base_part="ppt/presentation.xml",
                        target=relationships[relation_id].target,
                    )
                )

        return size, slide_paths

    def slide_layouts(self) -> dict[str, str | None]:
        """List layouts linked by presentation masters with their display names"""
        layouts = {}
        presentation = "ppt/presentation.xml"
        for master in self.read_rels(part_path=presentation).values():
            if master.target_mode == "External" or not master.type.endswith("/slideMaster"):
                continue

            master_path = resolve_target(base_part=presentation, target=master.target)
            for layout in self.read_rels(part_path=master_path).values():
                if layout.target_mode == "External" or not layout.type.endswith("/slideLayout"):
                    continue

                path = resolve_target(base_part=master_path, target=layout.target)
                xml = self.read_text(path=path)
                if xml is not None:
                    common = parse_xml(xml=xml).find(path="p:cSld", namespaces=NS)
                    layouts[path] = None
                    if common is not None:
                        layouts[path] = common.get("name")

        return layouts

    def resolve_slide_chain(self, slide_path: str) -> dict[str, str | None]:
        """Resolve the layout, master, and theme parts inherited by one slide"""

        layout_path = None
        master_path = None
        theme_path = None
        for relation in self.read_rels(part_path=slide_path).values():
            if relation.target_mode != "External" and relation.type.endswith("/slideLayout"):
                layout_path = resolve_target(
                    base_part=slide_path,
                    target=relation.target,
                )
                break

        if layout_path:
            for relation in self.read_rels(part_path=layout_path).values():
                if relation.target_mode != "External" and relation.type.endswith("/slideMaster"):
                    master_path = resolve_target(
                        base_part=layout_path,
                        target=relation.target,
                    )
                    break

        if master_path:
            for relation in self.read_rels(part_path=master_path).values():
                if relation.target_mode != "External" and relation.type.endswith("/theme"):
                    theme_path = resolve_target(
                        base_part=master_path,
                        target=relation.target,
                    )
                    break

        return {
            "layout_path": layout_path,
            "master_path": master_path,
            "theme_path": theme_path,
        }

    def to_bytes(self) -> bytes:
        """Serialize all current package parts to PPTX ZIP bytes"""

        buffer = BytesIO(initial_bytes=b"")
        with zipfile.ZipFile(file=buffer, mode="w") as output:
            for path, data in self.entries.items():
                extension = ""
                if "." in path:
                    extension = path.rsplit(".", 1)[-1].lower()

                if path in self._entry_info:
                    info = copy(self._entry_info[path])
                else:
                    info = zipfile.ZipInfo(filename=path)
                    if extension in {"xml", "rels"}:
                        info.compress_type = zipfile.ZIP_DEFLATED
                    else:
                        info.compress_type = zipfile.ZIP_STORED

                output.writestr(zinfo_or_arcname=info, data=data)

        return buffer.getvalue()
