from typing import Protocol

from necli.core.models.desktop import DesktopScreenshot


class DesktopControl(Protocol):
    """Expose screenshot and input operations to frontend consumers"""

    def capture(self) -> DesktopScreenshot:
        """Capture the desktop as a PNG screenshot"""

    def locate_mark(
        self, *, original: DesktopScreenshot, marked_png: bytes
    ) -> tuple[int, int] | None:
        """Find the marked location in the original screenshot coordinates"""

    def click(self, *, x: int, y: int, button: int) -> None:
        """Click at the specified desktop coordinates"""

    def press_keys(self, *, text: str) -> None:
        """Press the supplied key combination"""

    def type_text(self, *, text: str) -> None:
        """Type the supplied text"""

    def close(self) -> None:
        """Release desktop resources"""
