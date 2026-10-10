from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class MemoryFile:
    """Store one memory file with its metadata and body"""

    path: Path
    type: str = "project"
    created: str = ""
    updated: str = ""
    body: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    def render(self) -> str:
        """Serialize the memory file as Markdown with frontmatter"""
        meta_lines = [f"type: {self.type}"]

        if self.created:
            meta_lines.append(f"created: {self.created}")

        if self.updated:
            meta_lines.append(f"updated: {self.updated}")

        for key, value in self.extra.items():
            meta_lines.append(f"{key}: {value}")

        meta = "\n".join(meta_lines)

        return f"---\n{meta}\n---\n{self.body.strip()}\n"
