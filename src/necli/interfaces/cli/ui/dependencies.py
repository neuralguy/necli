from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from necli.core.ports.frontend_settings import DisplaySettings
from necli.core.ports.settings import SettingsPort
from necli.interfaces.shared.localization import Localization


@dataclass(frozen=True, kw_only=True)
class UiDependencies:
    """Carry explicit localization and settings dependencies without runtime services"""

    localization: Localization
    settings: SettingsPort
    display: DisplaySettings
    clipboard_image_reader: Callable[[Path], Path | None] | None = None
    latex_converter: Callable[[str], str] | None = None
    record_audio: Callable[..., Awaitable[bytes]] | None = None
    transcribe_audio: Callable[..., Awaitable[str]] | None = None
