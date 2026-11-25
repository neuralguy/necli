from dataclasses import dataclass


class DesktopOperationError(Exception):
    """Represent a failed desktop operation independently of the backend."""



@dataclass(frozen=True, slots=True)
class DesktopScreenshot:
    """Store PNG screenshot bytes and pixel dimensions"""

    png: bytes
    width: int
    height: int
