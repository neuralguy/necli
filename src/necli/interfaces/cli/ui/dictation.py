from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from rich.text import Text

from necli.interfaces.cli.ui.keybindings import DEFAULT_KEYBINDS

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


class Dictation:
    """Own the recording, transcription task, and any deferred insertion"""

    def __init__(self, *, shell: Shell) -> None:
        """Keep dictation scoped to one editor and its input buffer"""
        self._shell = shell
        self.current_session: Callable[[], object] = lambda: None
        self._task: asyncio.Task[None] | None = None
        self._stop: asyncio.Event | None = None
        self._cancelled = False
        self._started_at = 0.0
        self._draft_generation = 0
        self._pending = ""

    @property
    def recording(self) -> bool:
        """Report whether the recording timer needs redraws"""
        return self._stop is not None and not self._stop.is_set() and not self._cancelled

    def status(self) -> str:
        """Render the active operation or deferred insertion in the input frame"""
        if self._cancelled or (self._task is None and not self._pending):
            return ""

        tr = self._shell.localization.t
        shortcut = self._shell.ui.settings.get(key="keybinds", default={}).get("dictation", DEFAULT_KEYBINDS["dictation"])

        if self.recording:
            minutes, seconds = divmod(int(time.monotonic() - self._started_at), 60)
            return tr(key="dictation.recording", elapsed=f"{minutes:02d}:{seconds:02d}", shortcut=shortcut)

        if self._task is not None:
            return tr(key="dictation.transcribing")

        if self._pending:
            return tr(key="dictation.ready", shortcut=shortcut)

        return ""

    def draft_submitted(self) -> None:
        """Keep a late transcript out of the next draft"""
        self._draft_generation += 1

    def _insert(self, *, text: str) -> None:
        """Insert a transcript at the cursor and keep dictated commands inert"""
        buffer = self._shell.input_buffer
        before = buffer.document.text_before_cursor
        after = buffer.document.text_after_cursor

        if not before.strip() and text.startswith(("/", "!")):
            text = f"{self._shell.localization.t(key='dictation.transcript')}: {text}"

        if before and not before[-1].isspace() and text[0].isalnum():
            text = f" {text}"

        if after and not after[0].isspace() and text[-1].isalnum():
            text = f"{text} "

        self._shell._row_focus = -1
        buffer.insert_text(data=text)
        self._shell.invalidate()

    def _notice(self, *, key: str) -> None:
        """Present a localized dictation notice without touching the draft"""
        self._shell.show_notice(renderable=Text(self._shell.localization.t(key=key)))

    async def _run(
        self, *, stop: asyncio.Event, api_key: str, generation: int, session: object,
        record: Callable[..., Awaitable[bytes]], transcribe: Callable[..., Awaitable[str]],
    ) -> None:
        """Record and transcribe without blocking normal editing"""
        shell = self._shell

        try:
            audio = await record(stop=stop)
        except FileNotFoundError:
            self._notice(key="dictation.recorder_missing")
            return
        except NotImplementedError:
            self._notice(key="dictation.unsupported")
            return
        except Exception as error:
            shell._log_warning(f"Microphone capture failed: {error}")
            self._notice(key="dictation.capture_failed")
            return

        if not audio:
            self._notice(key="dictation.no_audio")
            return

        stop.set()
        shell.invalidate()

        try:
            text = await transcribe(api_key=api_key, filename="dictation.wav", audio=audio)
        except Exception as error:
            shell._log_warning(f"Groq transcription failed: {type(error).__name__}")
            self._notice(key="dictation.transcription_failed")
            return

        if not text:
            self._notice(key="dictation.no_speech")
            return

        if (
            generation != self._draft_generation or self.current_session() is not session
            or shell.overlay is not None or shell.input_buffer.text.lstrip().startswith(("/", "!"))
        ):
            self._pending = text
        else:
            self._insert(text=text)

    def _finished(self, task: asyncio.Task[None]) -> None:
        """Reset controls even if the recording was cancelled before its first await"""
        self._task = None
        self._stop = None
        self._cancelled = False
        self._shell.invalidate()

        if not task.cancelled():
            task.result()

    def toggle(self) -> None:
        """Start or finish a recording, or insert a deferred transcript"""
        if self._stop is not None:
            self._stop.set()
            self._shell.invalidate()
            return

        if self._pending:
            if self._shell.input_buffer.text.lstrip().startswith(("/", "!")):
                self._notice(key="dictation.command_draft")
                return

            text = self._pending
            self._pending = ""
            self._insert(text=text)
            return

        ui = self._shell.ui
        record, transcribe = ui.record_audio, ui.transcribe_audio

        if record is None or transcribe is None:
            return

        api_key = str(ui.settings.get(key="groq_transcription_api_key", default="")).strip()

        if not api_key:
            self._notice(key="dictation.no_key")
            return

        self._stop = asyncio.Event()
        self._started_at = time.monotonic()
        self._shell._row_focus = -1
        self._task = asyncio.create_task(coro=self._run(
            stop=self._stop, api_key=api_key, generation=self._draft_generation, session=self.current_session(),
            record=record, transcribe=transcribe,
        ), name="terminal-dictation")
        self._task.add_done_callback(self._finished)
        self._shell.invalidate()

    def cancel(self) -> None:
        """Cancel recording or transcription and discard any deferred text"""
        self._pending = ""

        if self._task is not None and not self._cancelled:
            self._cancelled = self._task.cancel()

            if self._cancelled and self._stop is not None:
                self._stop.set()

        self._shell.invalidate()

    async def close(self) -> None:
        """Wait for microphone cleanup before stopping the editor"""
        task = self._task
        self.cancel()

        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass
