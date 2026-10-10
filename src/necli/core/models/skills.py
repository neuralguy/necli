from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class SkillSummary:
    """Describe a discoverable skill"""

    name: str
    description: str
    path: str


@dataclass(frozen=True, slots=True)
class SkillInfo:
    """Describe one parsed skill with its instruction body"""

    name: str
    description: str
    path: Path
    body: str
