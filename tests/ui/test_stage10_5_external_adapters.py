import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.infrastructure import clipboard as pillow_adapter
from necli.infrastructure import latex as latex_adapter
from necli.interfaces.cli.ui import clipboard, formatting
from necli.interfaces.cli.ui.agent.projection_context import (
    latex_converter_for_render,
    use_cli_projection,
)


def test_clipboard_fallback_uses_only_explicit_reader(monkeypatch, tmp_path):
    """Different sessions never share their clipboard reader or output folder."""
    monkeypatch.setattr(clipboard, "_has_cmd", lambda *, cmd: False)
    calls = []

    def reader_for(owner):
        def read(dest: Path):
            calls.append((owner, dest))
            dest.write_bytes(owner.encode() * 120)
            return dest

        return read

    one = clipboard.grab_image_from_clipboard(
        dest_dir=tmp_path / "one", pillow_reader=reader_for("one")
    )
    two = clipboard.grab_image_from_clipboard(
        dest_dir=tmp_path / "two", pillow_reader=reader_for("two")
    )
    assert one is not None and two is not None
    assert one.parent == tmp_path / "one" and two.parent == tmp_path / "two"
    assert one.read_bytes() == b"one" * 120
    assert two.read_bytes() == b"two" * 120
    assert [name for name, _ in calls] == ["one", "two"]
    assert clipboard.grab_image_from_clipboard(dest_dir=tmp_path / "none") is None


def test_pillow_reader_handles_unsupported_and_valid_images(monkeypatch, tmp_path):
    """The infrastructure adapter owns Pillow errors and successful conversion."""
    dest = tmp_path / "clipboard.png"
    monkeypatch.setattr(pillow_adapter, "ImageGrab", None)
    assert pillow_adapter.read_pillow_clipboard_image(dest) is None

    class FakeImage:
        def save(self, filename, format):
            assert format == "PNG"
            Path(filename).write_bytes(b"image" * 30)

    monkeypatch.setattr(
        pillow_adapter, "ImageGrab", SimpleNamespace(grabclipboard=lambda: FakeImage())
    )
    assert pillow_adapter.read_pillow_clipboard_image(dest) == dest
    assert dest.stat().st_size == 150

    def broken():
        raise OSError("clipboard unavailable")

    monkeypatch.setattr(pillow_adapter, "ImageGrab", SimpleNamespace(grabclipboard=broken))
    assert pillow_adapter.read_pillow_clipboard_image(dest) is None
    assert not dest.exists()


def test_latex_converter_supplied_by_infrastructure(monkeypatch):
    """Formatting never needs to import a third-party parser itself."""
    seen = []

    class Parser:
        def latex_to_text(self, text):
            seen.append(text)
            return "math"

    monkeypatch.setattr(latex_adapter, "LatexNodes2Text", Parser)
    assert (
        formatting.latex_to_unicode(
            "value: \\(\\alpha\\)", convert_fragment=latex_adapter.convert_latex_fragment
        )
        == "value: math"
    )
    assert seen == [r"\alpha"]


@pytest.mark.asyncio
async def test_parallel_projection_math_readers_do_not_leak():
    """Task-local projection contexts isolate math parsers across awaits."""

    async def run(name):
        projection = SimpleNamespace(latex_converter=lambda value: name + ":" + value)
        with use_cli_projection(projection):
            await asyncio.sleep(0)
            return formatting.latex_to_unicode(
                "\\(a\\)", convert_fragment=latex_converter_for_render()
            )

    assert await asyncio.gather(run("first"), run("second")) == ["first:a", "second:a"]
    assert latex_converter_for_render() is None
