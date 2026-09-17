"""Manage prompt-specific clipboard input, image placeholders, and echo rendering

Classes:
    _ImageHighlighter - Highlights image placeholders inside the prompt buffer
        apply_transformation - Styles image placeholder fragments in prompt-toolkit input
    InputPrompt - Adds clipboard, image, submission-expansion, and echo behavior to the shell
        __init__ - Initializes prompt-specific state and optionally attaches a shell
        shell - Returns the attached or active shell
        attach - Binds prompt-specific processors and clipboard key handlers to a shell
        mode - Returns the active input mode
        mode - Updates the active input mode
        _overlay_owns_keys - Delegates a key to the active overlay when appropriate
        _bind_paste_keys - Registers clipboard and bracketed-paste handlers
        _session_images_dir - Returns the current session clipboard-image directory
        _try_grab_image - Tries to save an image from the system clipboard
        _insert_image - Inserts an image placeholder when clipboard image capture succeeds
        clear_images - Clears pending clipboard images and resets placeholder numbering
        get_and_clear_images - Returns pending clipboard images and resets image state
        _insert_pasted_text - Inserts short text or a collapsible marker for long text
        history_submitted - Keeps large paste markers compact in prompt history
        _expand_pasted_text - Expands stored long-paste markers into their original text
        expand_submitted - Expands long-paste markers before a submission is queued
        set_activity_status - Updates prompt session activity state and terminal title
        _mode_prefix - Returns the display prefix for the active input mode
        render_echo - Builds the full-width terminal echo for submitted text
        echo_submitted - Writes a submitted-text echo to shell scrollback or stdout

Functions:
    _get_clipboard_text - Reads plain text from the system clipboard
    _get_term_width - Returns the current terminal width with a fallback
    _vw - Returns visible terminal-cell width for text
    separator_fragments - Builds styled separator fragments for replay rendering
"""

import hashlib
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.processors import Processor, Transformation

from config.constants import (
    BAR_EMPTY_END,
    BAR_EMPTY_START,
    BAR_FILLED_END,
    BAR_FILLED_START,
)
from config.i18n import t as _i18n
from config.logger import logger
from config.themes import ansi_24bit, t
from ui.clipboard import grab_image_from_clipboard
from ui.shell import get_shell
from ui.terminal_title import set_activity_status as set_terminal_activity_status
from ui.terminal_title import set_session_terminal_title
from ui.text_layout import visible_width


def _get_clipboard_text() -> str:
    """Read plain text from the system clipboard"""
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
            logger.debug(f"clipboard text read failed: {exc}")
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
            logger.debug(f"clipboard text read failed for {cmd[0]}: {exc}")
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
        prefix = "─── "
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
        tail = "─" * remaining
        parts.append(("class:separator", prefix))
        parts.append(("class:status-text", before))
        parts.append(("class:bar-filled", filled))
        parts.append(("class:bar-empty", empty))
        parts.append(("class:status-text", after))
        parts.append(("class:separator", suffix + tail))
        return parts

    if status_text:
        prefix = "─── "
        suffix = " "
        inner_len = _vw(s=prefix) + _vw(s=status_text) + _vw(s=suffix)
        remaining = max(0, width - inner_len)
        tail = "─" * remaining
        return [
            ("class:separator", prefix),
            ("class:status-text", status_text),
            ("class:separator", suffix + tail),
        ]

    return [("class:separator", "─" * width)]


class _ImageHighlighter(Processor):
    """Highlight image placeholders inside the prompt buffer"""

    # Match an image placeholder such as [image12]
    _PATTERN = re.compile(r"(\[image\d+\])")

    def apply_transformation(self, ti):
        """Style image placeholder fragments in prompt-toolkit input"""
        fragments = []

        for style, text, *_rest in ti.fragments:
            parts = self._PATTERN.split(text)

            for i, part in enumerate(parts):
                if not part:
                    continue

                if i % 2 == 1:
                    fragments.append((f"{t(role='accent')} underline", part))
                else:
                    fragments.append((style, part))

        return Transformation(fragments)


class InputPrompt:
    """Add clipboard, image, submission-expansion, and echo behavior to the shell"""

    def __init__(self, shell=None):
        """Initialize prompt-specific state and optionally attach a shell"""
        self.pending_images: list[Path] = []
        self._image_counter = 0
        self._mode: str = "agent"
        self.session = None
        self._pasted_texts: dict[str, list[str]] = {}
        self._shell = None

        if shell is not None:
            self.attach(shell=shell)

    @property
    def shell(self):
        """Return the attached or active shell"""
        return self._shell or get_shell()

    def attach(self, shell) -> None:
        """Bind prompt-specific processors and clipboard key handlers to a shell"""
        self._shell = shell
        shell.submission_history_transform = self.history_submitted
        shell.submission_text_transform = self.expand_submitted

        self._bind_paste_keys(shell=shell)

        try:
            control = shell.input_window.content
            control.input_processors = [
                *(control.input_processors or []),
                _ImageHighlighter(),
            ]
        except (AttributeError, TypeError) as exc:
            logger.debug(f"image highlighter attach failed: {exc}")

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
            logger.debug(f"overlay key handling failed: {exc}")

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

        @kb.add("c-v", eager=True)
        def _paste(event):
            """Paste an image first, then plain text, or delegate to an overlay"""
            sh = self._shell

            if sh is not None and sh.overlay is not None:
                if sh.overlay.wants_text:
                    text = _get_clipboard_text()

                    if text:
                        paste_into_overlay(text=text)
                    else:
                        sh.invalidate()
                else:
                    self._overlay_owns_keys(key="c-v", event=event)

                return

            if not self._insert_image(buf=shell.input_buffer):
                text = _get_clipboard_text()

                if text:
                    text = text.replace("\r\n", "\n").replace("\r", "\n")
                    self._insert_pasted_text(buf=shell.input_buffer, text=text)

            shell.invalidate()

        @kb.add("c-p", eager=True)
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
        sess = self.session

        if sess is not None:
            sess_dir = getattr(sess, "dir", None)
        else:
            sess_dir = None

        if sess_dir is None:
            return None

        return Path(sess_dir) / "clipboard_images"

    def _try_grab_image(self) -> Path | None:
        """Try to save an image from the system clipboard"""
        return grab_image_from_clipboard(dest_dir=self._session_images_dir())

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

        marker = _i18n(key="prompt.pasted_chars", n=len(text))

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
        """Expand stored long-paste markers into their original text"""
        for marker, pasted_texts in self._pasted_texts.items():
            while pasted_texts and marker in text:
                text = text.replace(marker, pasted_texts.pop(0), 1)

        self._pasted_texts.clear()
        return text

    def expand_submitted(self, text: str) -> str:
        """Expand long-paste markers before a submission is queued"""
        return self._expand_pasted_text(text=text)

    def set_activity_status(self, status: str, session=None) -> None:
        """Update prompt session activity state and terminal title"""
        if status not in ("idle", "working", "poll", "done"):
            status = "idle"

        if session is not None:
            self.session = session

        set_terminal_activity_status(status=status)

        if self.session is not None:
            set_session_terminal_title(session=self.session, status=status)

    def _mode_prefix(self) -> str:
        """Return the display prefix for the active input mode"""
        if self.mode == "planning":
            return "◈ plan > "

        if self.mode == "swarm":
            return "◊ swarm > "

        return "⇢ agent > "

    def render_echo(self, text: str, time_str: str | None = None) -> str:
        """Build the full-width terminal echo for submitted text"""
        w = _get_term_width()
        mode_prefix = self._mode_prefix()

        bg = t(role="bg_code")
        bg_seq = ""

        if isinstance(bg, str) and bg.startswith("#") and len(bg) == 7:
            r, g, b = int(bg[1:3], 16), int(bg[3:5], 16), int(bg[5:7], 16)
            bg_seq = f"48;2;{r};{g};{b}"

        fg = ansi_24bit(color=t(role="fg_primary"))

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

        for i, ln in enumerate(text.split("\n")):
            if i == 0:
                prefix = mode_prefix
            else:
                prefix = ""

            pad = max(0, w - _vw(s=prefix + ln))
            body = _linkify(prefix + ln) + " " * pad

            if bg_seq:
                out.append(f"\033[1;{fg};{bg_seq}m{body}\033[0m\n")
            else:
                out.append(f"\033[1;{fg}m{body}\033[0m\n")

        now = time_str or datetime.now().strftime("%H:%M:%S")
        out.append(f"\033[38;5;250m{' ' * max(0, w - _vw(s=now))}{now}\033[0m\n")
        return "".join(out)

    def echo_submitted(self, text: str, time_str: str | None = None) -> None:
        """Write a submitted-text echo to shell scrollback or stdout"""
        if not text.strip():
            return

        try:
            block = self.render_echo(text=text, time_str=time_str)
        except (OSError, TypeError, ValueError) as exc:
            logger.debug(f"submission echo rendering failed: {exc}")
            return

        sh = self.shell

        if sh is not None:
            sh.print_block_raw(block)
            return

        try:
            sys.__stdout__.write(block)
            sys.__stdout__.flush()
        except OSError as exc:
            logger.debug(f"submission echo write failed: {exc}")
