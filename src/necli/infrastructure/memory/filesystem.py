import re
from pathlib import Path

from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.memory import MEMORY_TYPES
from necli.infrastructure.configuration.paths import global_memory_dir, memory_dir_for
from necli.core.models.memory import MemoryFile
from necli.core.ports.memory import MemoryRepository


class FilesystemMemoryRepository(MemoryRepository):
    """Own memory persistence through filesystem CRUD"""

    def path(self, *, name: str, working_dir: str | None = None, scope: str = "project") -> Path:
        """Resolve a normalized memory name inside its selected scope"""
        if scope == "global":
            mdir = global_memory_dir()
        elif scope == "project":
            mdir = memory_dir_for(working_dir=working_dir)
        else:
            raise ValueError(f"Unsupported memory scope: {scope}")

        return mdir / _safe_filename(name=name)

    def scan(self, *, working_dir: str | None = None, scope: str = "project") -> list[MemoryFile]:
        """Read memories from the selected project, global, or combined scope"""
        if scope == "global":
            directories = [global_memory_dir()]
        elif scope == "project":
            directories = [memory_dir_for(working_dir=working_dir)]
        elif scope == "all":
            directories = [global_memory_dir(), memory_dir_for(working_dir=working_dir)]
        else:
            raise ValueError(f"Unsupported memory scope: {scope}")

        memories: list[MemoryFile] = []

        for directory in directories:
            for path in sorted(directory.glob("*.md")):
                memory = self.read(path=path)

                if memory is not None:
                    memories.append(memory)

        return memories

    def read(self, *, path: Path) -> MemoryFile | None:
        """Read and parse one memory file while reporting file access failures"""
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            logger.warning(f"memory: read failed {path}: {error}")

            return None

        meta, body = _parse_frontmatter(text=text)
        mtype = meta.pop("type")

        if mtype not in MEMORY_TYPES:
            raise ValueError(f"Unsupported memory type in {path}: {mtype}")

        created = meta.pop("created", "")
        updated = meta.pop("updated", "")

        return MemoryFile(
            path=path,
            type=mtype,
            created=created,
            updated=updated,
            body=body,
            extra=meta,
        )

    def write(
        self,
        *,
        name: str,
        body: str,
        mtype: str = "project",
        timestamp: str = "",
        working_dir: str | None = None,
        scope: str = "project",
    ) -> MemoryFile:
        """Create or replace one memory file while preserving its creation time"""
        if mtype not in MEMORY_TYPES:
            raise ValueError(f"Unsupported memory type: {mtype}")

        path = self.path(name=name, working_dir=working_dir, scope=scope)
        path.parent.mkdir(parents=True, exist_ok=True)
        created = timestamp
        existing = None

        if path.exists():
            existing = self.read(path=path)

        if existing is not None and existing.created:
            created = existing.created

        extra: dict[str, str] = {}

        if existing is not None:
            extra = dict(existing.extra)

        memory = MemoryFile(
            path=path,
            type=mtype,
            created=created,
            updated=timestamp,
            body=body.strip()[:8_000],
            extra=extra,
        )

        try:
            atomic_write_text(path=path, text=memory.render())
            logger.info(f"memory: wrote {path.name} (type={mtype})")
        except OSError as error:
            logger.error(f"memory: write failed {path}: {error}")
            raise

        return memory

    def delete(self, *, path: Path) -> MemoryFile | None:
        """Delete one memory file and return its last readable state"""
        if not path.is_file():
            return None

        existing = self.read(path=path)

        if existing is None:
            return None

        path.unlink()
        logger.info(f"memory: deleted {path.name}")

        return existing


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split memory text into frontmatter fields and body text"""
    # Match YAML-style delimiters around metadata and capture the remaining body
    m = re.match(
        pattern=r"^---\s*\n(.*?)\n---\s*\n?(.*)$",
        string=text,
        flags=re.DOTALL,
    )

    if not m:
        return {}, text.strip()

    raw_meta, body = m.group(1), m.group(2)
    meta: dict[str, str] = {}

    for line in raw_meta.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()

    return meta, body.strip()


def _safe_filename(name: str) -> str:
    """Normalize an untrusted memory name into a safe Markdown filename"""
    normalized = name.strip().lower().replace(" ", "-")
    # Match runs of characters outside lowercase letters, digits, dots, underscores, and hyphens
    normalized = re.sub(pattern=r"[^a-z0-9._-]+", repl="-", string=normalized).strip("-")

    if not normalized:
        normalized = "memory"

    if not normalized.endswith(".md"):
        normalized += ".md"

    return normalized
