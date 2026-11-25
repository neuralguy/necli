from types import SimpleNamespace

import pytest
from PIL import Image
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.keys import Keys

from necli.infrastructure import clipboard as pillow_adapter
from necli.interfaces.cli.ui import clipboard, shell_keys
from necli.interfaces.cli.ui import prompt as prompt_module
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.keybindings import KeyboardBindings
from necli.interfaces.cli.ui.prompt import InputPrompt


@pytest.fixture
def paste_prompt(monkeypatch, tmp_path):
    """Build a prompt with real buffers and an isolated session location resolver"""
    monkeypatch.setattr(target=clipboard, name="_has_cmd", value=lambda *, cmd: False)
    locations = []

    def session_location(*, session, create):
        """Resolve the active session directory without a session dir attribute"""
        locations.append((session.id, create))
        return tmp_path / session.id

    shell = SimpleNamespace(
        input_buffer=Buffer(),
        overlay_buffer=Buffer(),
        overlay=None,
        _row_focus=-1,
        input_window=SimpleNamespace(content=SimpleNamespace(input_processors=[])),
        invalidate=lambda: None,
    )
    shell.kb = KeyboardBindings(overlay_active=lambda: shell.overlay is not None)
    ui = UiDependencies(
        settings=object(), localization=object(), display=object(),
        clipboard_image_reader=pillow_adapter.read_pillow_clipboard_image,
    )
    prompt = InputPrompt(
        shell=shell, ui=ui, diagnostics=SimpleNamespace(record=lambda **entry: None),
        session_location=session_location,
    )
    prompt.session = SimpleNamespace(id="first")
    return prompt, shell, locations


@pytest.mark.parametrize(argnames="key", argvalues=[Keys.ControlV, Keys.ControlP])
def test_image_paste_saves_png_in_active_session(paste_prompt, monkeypatch, key):
    """Exercise key handlers, image capture, session switching and attachment draining"""
    prompt, shell, locations = paste_prompt
    image = Image.new(mode="RGB", size=(100, 100), color="red")
    monkeypatch.setattr(target=pillow_adapter.ImageGrab, name="grabclipboard", value=lambda: image)
    handler = shell.kb.get_bindings_for_keys(keys=(key,))[-1].handler
    handler(SimpleNamespace())
    first_path = prompt.pending_images[0]
    assert first_path.parent.name == "clipboard_images"
    assert first_path.parent.parent.name == "first"
    assert shell.input_buffer.text == "[image1]"

    with Image.open(fp=first_path) as saved:
        assert saved.format == "PNG"
        assert saved.size == image.size

    prompt.session = SimpleNamespace(id="second")
    handler(SimpleNamespace())
    second_path = prompt.pending_images[1]
    assert second_path.parent.parent.name == "second"
    assert shell.input_buffer.text == "[image1][image2]"
    assert locations == [("first", True), ("second", True)]
    assert prompt.get_and_clear_images() == [first_path, second_path]
    assert prompt.pending_images == []


def test_ctrl_v_falls_back_to_text(paste_prompt, monkeypatch):
    """Keep text pasting available when the clipboard contains no image"""
    prompt, shell, locations = paste_prompt
    monkeypatch.setattr(target=pillow_adapter.ImageGrab, name="grabclipboard", value=lambda: None)
    monkeypatch.setattr(
        target=prompt_module, name="_get_clipboard_text", value=lambda **kwargs: "first\r\nsecond",
    )
    shell.kb.get_bindings_for_keys(keys=(Keys.ControlV,))[-1].handler(SimpleNamespace())
    assert shell.input_buffer.text == "first\nsecond"
    assert prompt.pending_images == []
    assert locations == [("first", True)]


def test_windows_clipboard_reader_uses_unicode_native_api(monkeypatch):
    """Decode CF_UNICODETEXT from the native Windows clipboard API"""
    class NativeFunction:
        """Mimic a ctypes function pointer, including assignable signatures"""
        def __init__(self, result):
            self.result = result

        def __call__(self, *_args):
            return self.result

    class NativeLibrary:
        """Provide Windows API function stubs for a portable regression test"""
        def __init__(self):
            self.OpenClipboard = NativeFunction(1)
            self.GetClipboardData = NativeFunction(123)
            self.CloseClipboard = NativeFunction(1)
            self.GlobalLock = NativeFunction(456)
            self.GlobalUnlock = NativeFunction(1)

    monkeypatch.setattr(pillow_adapter.sys, "platform", "win32", raising=False)
    monkeypatch.setattr(pillow_adapter.ctypes, "WinDLL", lambda *args, **kwargs: NativeLibrary(), raising=False)
    monkeypatch.setattr(pillow_adapter.ctypes, "wstring_at", lambda pointer: "Кириллица\nстрока")

    assert pillow_adapter.read_windows_clipboard_text() == "Кириллица\nстрока"


@pytest.mark.parametrize("overlay", [False, True])
def test_windows_unicode_clipboard_reaches_both_inputs(paste_prompt, monkeypatch, overlay):
    """Use the native Windows text reader for Unicode in prompt and overlay fields"""
    prompt, shell, _ = paste_prompt
    monkeypatch.setattr(prompt_module.sys, "platform", "win32")
    monkeypatch.setattr(prompt_module, "read_windows_clipboard_text", lambda: "Привет\r\nмир")
    monkeypatch.setattr(pillow_adapter.ImageGrab, "grabclipboard", lambda: None)

    if overlay:
        shell.overlay = SimpleNamespace(wants_text=True)

    shell.kb.get_bindings_for_keys(keys=(Keys.ControlV,))[-1].handler(SimpleNamespace())

    assert shell.input_buffer.text == ("" if overlay else "Привет\nмир")
    assert shell.overlay_buffer.text == ("Привет мир" if overlay else "")
    assert prompt.pending_images == []


def test_ctrl_v_overlay_does_not_capture_image(paste_prompt, monkeypatch):
    """Paste only text into an active overlay without creating image attachments"""
    prompt, shell, locations = paste_prompt
    shell.overlay = SimpleNamespace(wants_text=True)
    monkeypatch.setattr(
        target=prompt_module, name="_get_clipboard_text", value=lambda **kwargs: "first\nsecond",
    )
    shell.kb.get_bindings_for_keys(keys=(Keys.ControlV,))[-1].handler(SimpleNamespace())
    assert shell.overlay_buffer.text == "first second"
    assert shell.input_buffer.text == ""
    assert prompt.pending_images == []
    assert locations == []


@pytest.mark.parametrize(
    argnames="text",
    argvalues=[
        "[Вставлено 5200 символов #0123456789abcdef]",
        "[Pasted 5200 chars #fedcba9876543210]",
    ],
)
def test_paste_marker_hides_identifier_and_maps_cursor(text):
    """Hide internal identifiers while retaining editable cursor coordinates"""
    processor = prompt_module._PasteMarkerDisplay()
    transformation = processor.apply_transformation(
        ti=SimpleNamespace(fragments=[("", text[:12]), ("", text[12:])])
    )
    shown = "".join(fragment[1] for fragment in transformation.fragments)
    assert shown == text[:-19] + "]"
    assert transformation.source_to_display(len(text)) == len(shown)
    assert transformation.display_to_source(len(shown) - 1) == len(text) - 1
    assert transformation.display_to_source(len(shown)) == len(text)


def test_long_pastes_keep_distinct_identifiers_and_full_text(paste_prompt):
    """Keep equal-length pasted blocks distinct without exposing their identifiers"""
    prompt, shell, _ = paste_prompt
    prompt._localization = SimpleNamespace(t=lambda **kwargs: "[Pasted 5200 chars]")
    first = "a" * 5200
    second = "b" * 5200
    prompt._insert_pasted_text(buf=shell.input_buffer, text=first)
    prompt._insert_pasted_text(buf=shell.input_buffer, text=second)
    submitted = shell.input_buffer.text
    display, blocks = prompt.history_submitted(text=submitted)
    assert len(blocks) == 2
    processor = shell.input_window.content.input_processors[0]
    transformation = processor.apply_transformation(
        ti=SimpleNamespace(fragments=[("", display)])
    )
    assert "".join(fragment[1] for fragment in transformation.fragments) == (
        "[Pasted 5200 chars] [Pasted 5200 chars] "
    )
    assert prompt.expand_submitted(text=submitted) == f"{first} {second} "


@pytest.mark.parametrize(argnames="copy_error", argvalues=[None, "unavailable"])
def test_cut_expands_all_pasted_blocks(paste_prompt, monkeypatch, copy_error):
    """Copy every pasted block and retain expansion data after clipboard failures"""
    prompt, shell, _ = paste_prompt
    shell_keys.ShellKeyBindings(shell=shell).build()
    prompt._localization = SimpleNamespace(t=lambda **kwargs: f"[Pasted {kwargs['n']} chars]")
    shell.input_buffer.insert_text(data="prefix ")
    blocks = ["a" * 1200, "b" * 1200, "c" * 1200, "d" * 5200]

    for block in blocks:
        prompt._insert_pasted_text(buf=shell.input_buffer, text=block)

    original = shell.input_buffer.text
    copied = []

    def copy(*, text):
        """Capture the complete clipboard payload and simulate its result"""
        copied.append(text)
        return copy_error

    monkeypatch.setattr(target=shell_keys, name="copy_to_clipboard", value=copy)
    handler = shell.kb.get_bindings_for_keys(keys=(Keys.ControlX,))[-1].handler

    if copy_error is not None:
        with pytest.raises(expected_exception=RuntimeError, match="Clipboard copy failed"):
            handler(SimpleNamespace())

        assert shell.input_buffer.text == original
    else:
        handler(SimpleNamespace())
        assert shell.input_buffer.text == ""

    expected = f"prefix {' '.join(blocks)} "
    assert copied == [expected]
    assert prompt.expand_submitted(text=original) == expected


def test_paste_marker_preserves_ordinary_hash_text():
    """Leave hash-like text outside compact markers unchanged"""
    text = "code #0123456789abcdef and [not a marker #xyz]"
    processor = prompt_module._PasteMarkerDisplay()
    transformation = processor.apply_transformation(
        ti=SimpleNamespace(fragments=[("", text)])
    )
    assert "".join(fragment[1] for fragment in transformation.fragments) == text


def test_image_capture_without_session(paste_prompt):
    """Avoid image capture until an active session has been assigned"""
    prompt, shell, locations = paste_prompt
    prompt.session = None
    assert prompt._insert_image(buf=shell.input_buffer) is False
    assert locations == []
    assert prompt.pending_images == []
