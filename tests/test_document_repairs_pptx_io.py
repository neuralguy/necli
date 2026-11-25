import struct
import warnings
import zipfile
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.workspace_context import use_working_dir
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision
from necli.core.models.tools import ToolCall
from necli.infrastructure.documents.pptx import archive as archive_module
from necli.infrastructure.documents.pptx.archive import PackageArchive, Relationship
from necli.infrastructure.documents.pptx.engine import PptxDocument, PptxError
from necli.infrastructure.documents.pptx.operations import apply_operations
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.files.pptx_tool import TOOL
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.catalog import ToolRegistry


def make_zip(data=b"hello", name="part.bin"):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        info = zipfile.ZipInfo(name, (2020, 5, 4, 3, 2, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        output.writestr(info, data)
    return buffer.getvalue()


def test_archive_metadata_and_duplicates():
    data = make_zip()
    result = PackageArchive.open(data=data).to_bytes()
    with zipfile.ZipFile(BytesIO(result)) as output:
        info = output.getinfo("part.bin")
        assert info.compress_type == zipfile.ZIP_DEFLATED
        assert info.date_time == (2020, 5, 4, 3, 2, 0)
        assert output.read(info) == b"hello"
    buffer = BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buffer, "w") as output:
            output.writestr("part", b"one")
            output.writestr("part", b"two")
    with pytest.raises(ValueError, match="Duplicate"):
        PackageArchive.open(data=buffer.getvalue())


def test_forged_size_and_actual_limits(monkeypatch):
    monkeypatch.setattr(archive_module, "_MAX_PART_UNCOMPRESSED_BYTES", 1024)
    data = bytearray(make_zip(data=b"a" * 100_000))
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<I", data, central + 24, 20)
    struct.pack_into("<I", data, 22, 20)
    with pytest.raises(ValueError):
        PackageArchive.open(data=bytes(data))
    monkeypatch.setattr(archive_module, "_MAX_ARCHIVE_UNCOMPRESSED_BYTES", 3)
    with pytest.raises(ValueError, match="limit"):
        PackageArchive.open(data=make_zip())


def test_corrupt_and_encrypted_members():
    data = bytearray(make_zip())
    data[38:43] = b"\xff" * 5
    with pytest.raises(ValueError, match="valid PPTX"):
        PackageArchive.open(data=bytes(data))
    data = bytearray(make_zip())
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<H", data, 6, 1)
    struct.pack_into("<H", data, central + 8, 1)
    with pytest.raises(ValueError, match="valid PPTX"):
        PackageArchive.open(data=bytes(data))


def test_relationship_errors_and_external_filtering():
    package = PackageArchive(entries={})
    package.write_text(path="ppt/_rels/a.xml.rels", content="<broken")
    with pytest.raises(ValueError, match="Malformed relationships"):
        package.read_rels(part_path="ppt/a.xml")
    package.write_text(path="ppt/_rels/a.xml.rels", content='<Relationships><Relationship Id="r"/></Relationships>')
    with pytest.raises(ValueError, match="missing Type"):
        package.read_rels(part_path="ppt/a.xml")
    package.write_rels(part_path="ppt/a.xml", relationships={"r": Relationship(id="r", type="x/slideLayout", target="https://example.com", target_mode="External")})
    assert package.resolve_slide_chain(slide_path="ppt/a.xml")["layout_path"] is None
    package.write_text(path="ppt/presentation.xml", content='<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldIdLst><p:sldId r:id="r"/></p:sldIdLst></p:presentation>')
    package.write_rels(part_path="ppt/presentation.xml", relationships={"r": Relationship(id="r", type="x/slide", target="https://example.com", target_mode="External")})
    with pytest.raises(ValueError, match="external"):
        package.read_presentation()


@pytest.mark.parametrize("field,value", [
    ("src_rect", {"l": -0.1}),
    ("src_rect", {"r": 1.1}),
    ("src_rect", {"left": 0.1}),
    ("src_rect", {"t": True}),
    ("opacity", -0.1),
    ("opacity", 1.1),
    ("opacity", True),
])
def test_picture_schema_rejects_invalid_tool_and_direct_operations(field, value):
    """Reject picture argument schema violations at both public boundaries"""
    document = PptxDocument.create_blank()
    picture = document.add_picture(slide_index=0, image=b"image", extension="png")
    name = "set_picture_crop"
    if field == "opacity":
        name = "set_picture_opacity"
    operation = {"op": name, "slide_index": 0, "element_id": picture.id, field: value}
    _, error = validate_and_normalize(tool_name="pptx", args={"action": "edit", "path": "a.pptx", "operations": [operation]}, descriptor=TOOL.descriptor)
    assert error is not None
    assert "Invalid arguments" in error
    before = document.to_bytes()
    with pytest.raises(PptxError, match="Invalid arguments"):
        apply_operations(document=document, operations=[operation], atomic=False)
    assert document.to_bytes() == before


@pytest.mark.asyncio
async def test_public_tool_rejects_schema_and_crop_sum_without_writing(tmp_path):
    """Exercise executor validation and semantic failure through the registered tool"""
    document = PptxDocument.create_blank()
    picture = document.add_picture(slide_index=0, image=b"image", extension="png")
    path = tmp_path / "deck.pptx"
    before = document.to_bytes()
    path.write_bytes(data=before)
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    settings = Mock()
    settings.get.side_effect = lambda *, key, default=None: default
    hooks = Mock()
    hooks.run.return_value = {}
    executor = RegistryToolExecutor(
        registry=registry,
        catalog=RegistryToolCatalog(registry=registry, settings=settings),
        permission_policy=SimpleNamespace(decide=AsyncMock(return_value=PermissionDecision(allowed=True))),
        event_sink=Mock(), hooks=hooks, diagnostics=Mock(), cancellation_factory=Mock(),
        mode=AgentMode.AGENT, handler_context=lambda **kwargs: use_working_dir(path=str(tmp_path)),
        bind_cancellation=Mock(),
    )
    for crop, expected in [({"l": 2}, "Invalid arguments"), ({"l": 0.5, "r": 0.5}, "opposing crop")]:
        operation = {"op": "set_picture_crop", "slide_index": 0, "element_id": picture.id, "src_rect": crop}
        result = await executor.execute(call=ToolCall(command="pptx", tool_name="pptx", args={"action": "edit", "path": "deck.pptx", "operations": [operation]}), working_directory=tmp_path)
        assert result.status == "error"
        assert expected in result.output
        assert path.read_bytes() == before

    operation = {"op": "set_picture_crop", "slide_index": 0, "element_id": picture.id, "src_rect": {"l": 0.2}}
    result = await executor.execute(call=ToolCall(command="pptx", tool_name="pptx", args={"action": "edit", "path": "deck.pptx", "operations": [operation]}), working_directory=tmp_path)
    assert result.status == "ok"
    reopened = PptxDocument.open_bytes(data=path.read_bytes())
    assert reopened.require_element(slide_index=0, element_id=picture.id).src_rect["l"] == pytest.approx(0.2)


def test_operation_failures_do_not_mutate():
    document = PptxDocument.create_blank()
    picture = document.add_picture(slide_index=0, image=b"image", extension="png")
    before = document.to_bytes()
    operations = [
        {},
        {"op": "delete_element", "slide_index": 0, "element_id": "missing"},
        {"op": "add_picture", "slide_index": 0, "data_base64": "!!"},
        {"op": "set_picture_crop", "slide_index": 0, "element_id": picture.id, "src_rect": {"l": 1}},
        {"op": "set_picture_opacity", "slide_index": 0, "element_id": picture.id, "opacity": float("nan")},
    ]
    for operation in operations:
        with pytest.raises(PptxError, match="operation 0"):
            apply_operations(document=document, operations=[operation], atomic=False)
        assert document.to_bytes() == before
    with pytest.raises(PptxError, match="operation 1"):
        apply_operations(document=document, operations=[{"op": "set_picture_opacity", "slide_index": 0, "element_id": picture.id, "opacity": 0.2}, {}])
    assert document.to_bytes() == before
    apply_operations(document=document, operations=[{"op": "set_picture_crop", "slide_index": 0, "element_id": picture.id, "src_rect": {"l": 0.2}}, {"op": "set_picture_opacity", "slide_index": 0, "element_id": picture.id, "opacity": 0.5}])
    reopened = PptxDocument.open_bytes(data=document.to_bytes())
    element = reopened.require_element(slide_index=0, element_id=picture.id)
    assert element.src_rect["l"] == pytest.approx(0.2)
    assert element.opacity == pytest.approx(0.5)
