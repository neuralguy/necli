from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from necli.core.ports.frontend_settings import DisplaySettings
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.audio_capture import record_microphone
from necli.infrastructure.clipboard import read_pillow_clipboard_image
from necli.infrastructure.latex import convert_latex_fragment
from necli.infrastructure.providers.groq_transcription import transcribe_audio
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.shared.localization import Localization


def bind_terminal_shell(
    *,
    settings: SettingsPort,
    display: DisplaySettings,
    slash_commands: Sequence[tuple[str, str]],
    history_path: Path,
    log_debug: Callable[..., None],
    log_warning: Callable[..., None],
    atomic_write: Callable[..., None],
    diagnostics=None,
) -> Callable[..., Shell]:
    """Create an owned Shell factory without module-level settings or shell globals."""
    ui = UiDependencies(
        settings=settings,
        display=display,
        localization=Localization(settings=settings),
        clipboard_image_reader=read_pillow_clipboard_image,
        latex_converter=convert_latex_fragment,
        record_audio=record_microphone,
        transcribe_audio=partial(transcribe_audio, settings=settings),
    )

    def make_shell(*, working_dir: str) -> Shell:
        return Shell(
            working_dir=working_dir,
            ui=ui,
            slash_commands=slash_commands,
            history_path=history_path,
            log_debug=log_debug,
            log_warning=log_warning,
            atomic_write=atomic_write,
            **({"diagnostics": diagnostics} if diagnostics is not None else {}),
        )

    return make_shell
