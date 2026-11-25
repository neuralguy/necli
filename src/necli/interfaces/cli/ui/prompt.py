import hashlib
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.processors import Processor, Transformation
from prompt_toolkit.layout.utils import explode_text_fragments

from necli.core.ports.diagnostics import DiagnosticSink
from necli.infrastructure.clipboard import read_windows_clipboard_text
from necli.interfaces.cli.ui.clipboard import grab_image_from_clipboard
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import ansi_24bit, ansi_style
from necli.interfaces.cli.ui.configuration.themes import t as theme_color
from necli.interfaces.cli.ui.constants import (
    BAR_EMPTY_END,
    BAR_EMPTY_START,
    BAR_FILLED_END,
    BAR_FILLED_START,
)
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.terminal_title import (
    set_activity_status as set_terminal_activity_status,
)
from necli.interfaces.cli.ui.terminal_title import set_session_terminal_title
from necli.interfaces.cli.ui.text_layout import visible_width, wrap_visible


def _record_prompt_error(*, diagnostics: DiagnosticSink | None, event_name: str, error: Exception) -> None:
    """Send a recoverable prompt failure only to its explicitly supplied run sink."""
    if diagnostics is not None:
        diagnostics.record(
            level="debug", event_name=event_name,
            message="Terminal prompt operation failed",
            values={"error": str(error), "error_type": type(error).__name__},
        )


def _get_clipboard_text(*, diagnostics: DiagnosticSink | None = None) -> str:
    """Read plain text from the system clipboard"""
    if sys.platform == "win32":
        return read_windows_clipboard_text()

    if sys.platform == "darwin":
        try:
            r = subprocess.run(
                args=["pbpaste"],
                capture_output=True,
                text=True,
                timeout=2,
            )

            if r.returncode == 0:
                return r.stdout

            return ""
        except OSError as exc:
            _record_prompt_error(diagnostics=diagnostics, event_name="prompt.clipboard_read_failed", error=exc)
            return ""

    for cmd in [
        ["xclip", "-selection", "clipboard", "-o"],
        ["xsel", "--clipboard", "--output"],
        ["wl-paste", "--no-newline"],
    ]:
        try:
            r = subprocess.run(
                args=cmd,
                capture_output=True,
                text=True,
                timeout=2,
            )

            if r.returncode == 0:
                return r.stdout
        except FileNotFoundError:
            continue
        except OSError as exc:
            _record_prompt_error(diagnostics=diagnostics, event_name="prompt.clipboard_read_failed", error=exc)
            continue

    return ""


def _get_term_width() -> int:
    """Return the current terminal width with a fallback"""
    try:
        return os.get_terminal_size().columns
    except OSError:
        return 80


def _vw(s: str) -> int:
    """Return visible terminal-cell width for text"""
    return visible_width(s=s)


def separator_fragments(status_text: str | None = None):
    """Build styled separator fragments for replay rendering"""
    width = _get_term_width()
    has_complete_bar = (
        status_text
        and BAR_FILLED_START in status_text
        and BAR_FILLED_END in status_text
        and BAR_EMPTY_START in status_text
        and BAR_EMPTY_END in status_text
    )

    if has_complete_bar:
        parts = []
        rest = status_text
        before, rest = rest.split(BAR_FILLED_START, 1)
        filled, rest = rest.split(BAR_FILLED_END, 1)
        _empty_part, rest = rest.split(BAR_EMPTY_START, 1)
        empty, after = rest.split(BAR_EMPTY_END, 1)
        prefix = current_ui_settings().get(key="symbols.status_prefix")
        suffix = " "
        visible_len = (
            _vw(s=prefix)
            + _vw(s=before)
            + _vw(s=filled)
            + _vw(s=empty)
            + _vw(s=after)
            + _vw(s=suffix)
        )
        remaining = max(0, width - visible_len)
        tail = current_ui_settings().get(key="symbols.horizontal") * remaining
        parts.append(("class:separator", prefix))
        parts.append(("class:status-text", before))
        parts.extend(to_formatted_text(value=ANSI(value=filled), style="class:bar-filled"))
        parts.append(("class:bar-empty", empty))
        parts.append(("class:status-text", after))
        parts.append(("class:separator", suffix + tail))
        return parts

    if status_text:
        prefix = current_ui_settings().get(key="symbols.status_prefix")
        suffix = " "
        inner_len = _vw(s=prefix) + _vw(s=status_text) + _vw(s=suffix)
        remaining = max(0, width - inner_len)
        tail = current_ui_settings().get(key="symbols.horizontal") * remaining
        return [
            ("class:separator", prefix),
            ("class:status-text", status_text),
            ("class:separator", suffix + tail),
        ]

    return [("class:separator", current_ui_settings().get(key="symbols.horizontal") * width)]


class _PasteMarkerDisplay(Processor):
    """Hide internal paste identifiers without changing buffer or history values"""

    @staticmethod
    def hidden_positions(*, text: str) -> set[int]:
        """Locate hash suffixes inside compact paste markers"""
        hidden: set[int] = set()
        start = text.find(" #")

        while start >= 0:
            end = start + 18
            opening = text.rfind("[", 0, start)

            if (
                opening >= 0
                and "]" not in text[opening:start]
                and "\n" not in text[opening:start]
                and text[end:end + 1] == "]"
                and all(char in "0123456789abcdef" for char in text[start + 2:end])
            ):
                hidden.update(range(start, end))

            start = text.find(" #", start + 2)

        return hidden

    def apply_transformation(self, ti):
        """Hide identifiers and preserve cursor coordinate mappings"""
        characters = explode_text_fragments(fragments=ti.fragments)
        hidden = self.hidden_positions(text="".join(item[1] for item in characters))
        fragments = []
        source_to_display = []
        display_to_source = []

        for index, fragment in enumerate(characters):
            source_to_display.append(len(fragments))

            if index not in hidden:
                display_to_source.append(index)
                fragments.append(fragment)

        source_to_display.append(len(fragments))
        display_to_source.append(len(characters))
        return Transformation(
            fragments=fragments,
            source_to_display=source_to_display.__getitem__,
            display_to_source=display_to_source.__getitem__,
        )


class _ImageHighlighter(Processor):
    """Highlight image placeholders inside the prompt buffer"""

    _PATTERN = re.compile(r"(\[image[1-9][0-9]*\])")

    def __init__(self, *, settings) -> None:
        """Bind theme settings used while highlighting prompt placeholders"""
        self._settings = settings

    def apply_transformation(self, ti):
        """Style image placeholder fragments in prompt-toolkit input"""
        fragments = []

        for style, text, *_rest in ti.fragments:
            parts = self._PATTERN.split(text)

            for i, part in enumerate(parts):
                if not part:
                    continue

                if i % 2 == 1:
                    fragments.append((f"{theme_color(role='accent', settings=self._settings)} underline", part))
                else:
                    fragments.append((style, part))

        return Transformation(fragments)


class InputPrompt:
    """Add clipboard, image, submission-expansion, and echo behavior to the shell"""

    def __init__(self, *, shell, ui: UiDependencies, diagnostics: DiagnosticSink, session_location: Callable[..., Path]):
        """Initialize prompt-specific state with required shell and UI dependencies"""
        self._settings = ui.settings
        self._localization = ui.localization
        self._diagnostics = diagnostics
        self._clipboard_image_reader = ui.clipboard_image_reader
        self._session_location = session_location
        self.pending_images: list[Path] = []
        self._image_counter = 0
        self._mode: str = "agent"
        self.session = None
        self._pasted_texts: dict[str, list[str]] = {}
        self._shell = None
        self.attach(shell=shell)

    @property
    def shell(self):
        """Return the attached shell"""
        return self._shell

    def attach(self, shell) -> None:
        """Bind prompt-specific processors and clipboard key handlers to a shell"""
        self._shell = shell
        shell.submission_history_transform = self.history_submitted
        shell.submission_text_transform = self.expand_submitted
        shell.clipboard_text_transform = self._expand_pasted_text

        self._bind_paste_keys(shell=shell)

        try:
            control = shell.input_window.content
            control.input_processors = [
                *(control.input_processors or []),
                _PasteMarkerDisplay(),
                _ImageHighlighter(settings=self._settings),
            ]
        except (AttributeError, TypeError) as exc:
            _record_prompt_error(diagnostics=self._diagnostics, event_name="prompt.image_highlighter_failed", error=exc)

    @property
    def mode(self) -> str:
        """Return the active input mode"""
        sh = self._shell

        if sh is not None:
            return sh.mode

        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        """Update the active input mode"""
        self._mode = value
        sh = self._shell

        if sh is not None:
            sh.mode = value
            sh.invalidate()

    def _overlay_owns_keys(self, key: str, event) -> bool:
        """Delegate a key to the active overlay when appropriate"""
        sh = self._shell

        if sh is None or sh.overlay is None:
            return False

        try:
            sh.overlay.handle_key(key=key, event=event)
        except (AttributeError, TypeError, ValueError) as exc:
            _record_prompt_error(diagnostics=self._diagnostics, event_name="prompt.overlay_key_failed", error=exc)

        sh.invalidate()
        return True

    def _bind_paste_keys(self, shell) -> None:
        """Register clipboard and bracketed-paste handlers"""
        kb = shell.kb

        def paste_into_overlay(text: str) -> bool:
            """Insert text into the active overlay text field when available"""
            sh = self._shell

            if sh is None or sh.overlay is None or not sh.overlay.wants_text:
                return False

            normalized = text.replace("\r\n", "\n").replace("\r", "\n")
            sh.overlay_buffer.insert_text(normalized.replace("\n", " "))
            sh.invalidate()
            return True

        @kb.action(name="paste")
        def _paste(event):
            """Paste an image first, then plain text, or delegate to an overlay"""
            sh = self._shell

            if sh is not None and sh.overlay is not None:
                if sh.overlay.wants_text:
                    text = _get_clipboard_text(diagnostics=self._diagnostics)

                    if text:
                        paste_into_overlay(text=text)
                    else:
                        sh.invalidate()
                else:
                    self._overlay_owns_keys(key="c-v", event=event)

                return

            if not self._insert_image(buf=shell.input_buffer):
                text = _get_clipboard_text(diagnostics=self._diagnostics)

                if text:
                    text = text.replace("\r\n", "\n").replace("\r", "\n")
                    self._insert_pasted_text(buf=shell.input_buffer, text=text)

            shell.invalidate()

        @kb.action(name="paste_image")
        def _paste_image(event):
            """Paste an image or delegate the key to the active overlay"""
            if self._overlay_owns_keys(key="c-p", event=event):
                return

            self._insert_image(buf=shell.input_buffer)
            shell.invalidate()

        @kb.add(Keys.BracketedPaste)
        def _bracketed_paste(event):
            """Insert bracketed-paste data into the overlay or prompt buffer"""
            data = (event.data or "").replace("\r\n", "\n").replace("\r", "\n")

            if not data:
                return

            sh = self._shell

            if sh is not None and sh.overlay is not None:
                if sh.overlay.wants_text:
                    paste_into_overlay(text=data)
                else:
                    sh.invalidate()

                return

            self._insert_pasted_text(buf=shell.input_buffer, text=data)
            shell.invalidate()

    def _session_images_dir(self) -> Path | None:
        """Return the current session clipboard-image directory"""
        if self.session is None:
            return None

        return self._session_location(session=self.session, create=True) / "clipboard_images"

    def _try_grab_image(self) -> Path | None:
        """Try to save an image from the system clipboard"""
        directory = self._session_images_dir()

        if directory is None:
            return None

        return grab_image_from_clipboard(
            dest_dir=directory, pillow_reader=self._clipboard_image_reader
        )

    def _insert_image(self, buf) -> bool:
        """Insert an image placeholder when clipboard image capture succeeds"""
        image_path = self._try_grab_image()

        if image_path is not None:
            self._image_counter += 1
            self.pending_images.append(image_path)
            placeholder = f"[image{self._image_counter}]"
            buf.insert_text(placeholder)
            return True

        return False

    def clear_images(self):
        """Clear pending clipboard images and reset placeholder numbering"""
        self.pending_images = []
        self._image_counter = 0

    def get_and_clear_images(self) -> list[Path]:
        """Return pending clipboard images and reset image state"""
        images = self.pending_images[:]
        self.pending_images = []
        self._image_counter = 0
        return images

    def _insert_pasted_text(self, buf, text: str) -> None:
        """Insert short text or a collapsible marker for long text"""
        if len(text) <= 500:
            buf.insert_text(text)
            return

        marker = self._localization.t(key="prompt.pasted_chars", n=len(text))

        if len(text) > 5000:
            marker = f"{marker[:-1]} #{hashlib.sha256(text.encode()).hexdigest()[:16]}]"

        pending = self._pasted_texts.setdefault(marker, [])

        if marker not in (getattr(buf, "text", "") or ""):
            pending.clear()

        pending.append(text)

        if buf.document.char_before_cursor.isspace() or not buf.document.char_before_cursor:
            buf.insert_text(f"{marker} ")
        else:
            buf.insert_text(f" {marker} ")

    def history_submitted(self, text: str) -> tuple[str, dict[str, str]]:
        """Keep large paste markers and their original text in prompt history"""
        blocks: dict[str, str] = {}

        for marker, pasted_texts in self._pasted_texts.items():
            for pasted_text in pasted_texts:
                if marker not in text:
                    break

                if len(pasted_text) <= 5000:
                    text = text.replace(marker, pasted_text, 1)
                else:
                    blocks[marker] = pasted_text

        return text, blocks

    def _expand_pasted_text(self, text: str) -> str:
        """Expand stored paste markers without consuming their original text"""
        for marker, pasted_texts in self._pasted_texts.items():
            for pasted_text in pasted_texts:
                if marker not in text:
                    break

                text = text.replace(marker, pasted_text, 1)

        return text

    def expand_submitted(self, text: str) -> str:
        """Expand long-paste markers before a submission is queued"""
        text = self._expand_pasted_text(text=text)
        self._pasted_texts.clear()
        return text

    def set_activity_status(self, status: str, session=None) -> None:
        """Update prompt session activity state and terminal title"""
        if status not in ("idle", "working", "poll", "done"):
            status = "idle"

        if session is not None:
            self.session = session

        set_terminal_activity_status(status=status)

        if self.session is not None:
            if self._diagnostics is not None:
                set_session_terminal_title(
                    session=self.session, status=status,
                    localization=self._localization, diagnostics=self._diagnostics,
                )

    def _mode_prefix(self) -> str:
        """Return the display prefix for the active input mode"""
        if self.mode == "planning":
            return self._settings.get(key="symbols.mode_planning") + self._settings.get(key="symbols.echo_suffix")

        if self.mode == "swarm":
            return self._settings.get(key="symbols.mode_swarm") + self._settings.get(key="symbols.echo_suffix")

        return self._settings.get(key="symbols.mode_agent") + self._settings.get(key="symbols.echo_suffix")

    def render_echo(
        self,
        text: str,
        time_str: str | None = None,
        prefix: str = "",
    ) -> str:
        """Build the full-width terminal echo for submitted text"""
        hidden = _PasteMarkerDisplay.hidden_positions(text=text)
        text = "".join(char for index, char in enumerate(text) if index not in hidden)
        w = _get_term_width()
        mode_prefix = prefix + self._mode_prefix()

        bg = theme_color(role="bg_input", settings=self._settings)
        bg_seq = ""

        if isinstance(bg, str) and bg.startswith("#") and len(bg) == 7:
            r, g, b = int(bg[1:3], 16), int(bg[3:5], 16), int(bg[5:7], 16)
            bg_seq = f"48;2;{r};{g};{b}"

        fg = ansi_24bit(color=theme_color(role="fg_primary", settings=self._settings))

        image_paths = {
            f"[image{idx}]": p for idx, p in enumerate(self.pending_images, start=1)
        }

        def _linkify(seg: str) -> str:
            """Wrap image placeholders in terminal file hyperlinks"""
            if not image_paths:
                return seg

            def _repl(m):
                """Replace one image placeholder with its file hyperlink"""
                ph = m.group(0)
                p = image_paths.get(ph)

                if p is None:
                    return ph

                uri = Path(p).resolve().as_uri()
                return f"\033]8;;{uri}\033\\\033[4m{ph}\033[24m\033]8;;\033\\"

            return _ImageHighlighter._PATTERN.sub(_repl, seg)

        out: list[str] = []

        if bg_seq:
            out.append(f"\033[{bg_seq}m{' ' * w}\033[0m\n")
        else:
            out.append(f"{' ' * w}\n")

        for i, ln in enumerate(text.split("\n")):
            if i == 0:
                prefix = mode_prefix
            else:
                prefix = ""

            for row in wrap_visible(text=prefix + ln, width=w):
                pad = max(0, w - _vw(s=row))
                body = _linkify(row) + " " * pad

                if bg_seq:
                    out.append(f"{ansi_style(name='strong', settings=self._settings)}\033[{fg};{bg_seq}m{body}\033[0m\n")
                else:
                    out.append(f"{ansi_style(name='strong', settings=self._settings)}\033[{fg}m{body}\033[0m\n")

        now = time_str or datetime.now().strftime("%H:%M:%S")
        timestamp_color = ansi_24bit(color=theme_color(role="dim_alt", settings=self._settings))

        if bg_seq:
            out.append(f"\033[{timestamp_color};{bg_seq}m{' ' * max(0, w - _vw(s=now))}{now}\033[0m\n")
        else:
            out.append(f"\033[{timestamp_color}m{' ' * max(0, w - _vw(s=now))}{now}\033[0m\n")

        return "".join(out)

    def echo_submitted(
        self,
        text: str,
        time_str: str | None = None,
        prefix: str | None = None,
    ) -> None:
        """Write a submitted-text echo to shell scrollback or stdout"""
        if not text.strip():
            return

        try:
            block = self.render_echo(text=text, time_str=time_str, prefix=prefix or "")
        except (OSError, TypeError, ValueError) as exc:
            _record_prompt_error(diagnostics=self._diagnostics, event_name="prompt.echo_render_failed", error=exc)
            return

        sh = self.shell

        if sh is not None:
            sh.print_block_raw(text=block)
            sh.ensure_static_blank()
            return

        try:
            sys.__stdout__.write(block)
            sys.__stdout__.flush()
        except OSError as exc:
            _record_prompt_error(diagnostics=self._diagnostics, event_name="prompt.echo_write_failed", error=exc)
