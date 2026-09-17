"""Read, write, rank, and format persistent memory files

Classes:
    MemoryFile: Stores one memory file and its parsed metadata
        render: Serializes the memory file as Markdown with frontmatter

Functions:
    _parse_frontmatter: Splits memory text into frontmatter fields and body text
    _safe_filename: Normalizes an untrusted memory name into a safe Markdown filename
    memory_path: Resolves a normalized memory name inside its selected scope
    _scan_dir: Reads every Markdown memory file from one directory
    scan_memories: Reads memories from the selected project, global, or combined scope
    read_memory: Reads and parses one memory file while reporting file access failures
    write_memory: Creates or replaces one memory file while preserving its creation time
    delete_memory: Deletes one memory file and returns its last readable state
    is_pinned: Reports whether metadata marks a memory as pinned or high priority
    _tokens: Extracts normalized lexical tokens for memory ranking
    find_similar_memories: Ranks memories by lexical similarity to a query
    _time_suffix: Formats available pinning and timestamp metadata for display
    format_memory_block: Formats pinned and query-relevant memories within a character limit
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from config.atomic import atomic_write_text
from config.logger import logger
from config.paths import global_memory_dir, memory_dir_for
from memory.constants import MEMORY_TYPES


@dataclass
class MemoryFile:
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

        for k, v in self.extra.items():
            meta_lines.append(f"{k}: {v}")

        meta = "\n".join(meta_lines)
        return f"---\n{meta}\n---\n{self.body.strip()}\n"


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
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()

    return meta, body.strip()


def _safe_filename(name: str) -> str:
    """Normalize an untrusted memory name into a safe Markdown filename"""
    name = name.strip().lower().replace(" ", "-")
    # Match runs of characters outside lowercase letters, digits, dots, underscores, and hyphens
    name = re.sub(pattern=r"[^a-z0-9._-]+", repl="-", string=name).strip("-")

    if not name:
        name = "memory"

    if not name.endswith(".md"):
        name += ".md"

    return name


def memory_path(name: str, *, working_dir: str | None = None, scope: str = "project") -> Path:
    """Resolve a normalized memory name inside its selected scope"""
    if scope == "global":
        mdir = global_memory_dir()
    elif scope == "project":
        mdir = memory_dir_for(working_dir=working_dir)
    else:
        raise ValueError(f"Unsupported memory scope: {scope}")

    return mdir / _safe_filename(name=name)


def _scan_dir(mdir: Path) -> list[MemoryFile]:
    """Read every Markdown memory file from one directory"""
    memories: list[MemoryFile] = []

    for path in sorted(mdir.glob("*.md")):
        memory = read_memory(path=path)

        if memory is not None:
            memories.append(memory)

    return memories


def scan_memories(working_dir: str | None = None, *, scope: str = "project") -> list[MemoryFile]:
    """Read memories from the selected project, global, or combined scope"""
    if scope == "global":
        return _scan_dir(mdir=global_memory_dir())
    elif scope == "project":
        return _scan_dir(mdir=memory_dir_for(working_dir=working_dir))
    elif scope == "all":
        return _scan_dir(mdir=global_memory_dir()) + _scan_dir(
            mdir=memory_dir_for(working_dir=working_dir)
        )
    else:
        raise ValueError(f"Unsupported memory scope: {scope}")


def read_memory(path: Path) -> MemoryFile | None:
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


def write_memory(
    name: str,
    body: str,
    *,
    mtype: str = "project",
    timestamp: str = "",
    working_dir: str | None = None,
    scope: str = "project",
) -> MemoryFile:
    """Create or replace one memory file while preserving its creation time"""
    if mtype not in MEMORY_TYPES:
        raise ValueError(f"Unsupported memory type: {mtype}")

    path = memory_path(name=name, working_dir=working_dir, scope=scope)
    path.parent.mkdir(parents=True, exist_ok=True)

    created = timestamp
    existing = None

    if path.exists():
        existing = read_memory(path=path)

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


def delete_memory(
    name: str,
    *,
    working_dir: str | None = None,
    scope: str = "project",
) -> MemoryFile | None:
    """Delete one memory file and return its last readable state"""
    path = memory_path(name=name, working_dir=working_dir, scope=scope)

    if not path.is_file():
        return None

    existing = read_memory(path=path)

    if existing is None:
        return None

    path.unlink()
    logger.info(f"memory: deleted {path.name} (scope={scope})")
    return existing


def is_pinned(memory: MemoryFile) -> bool:
    """Report whether metadata marks a memory as pinned or high priority"""
    pinned = memory.extra.get("pinned", "").strip().lower()
    priority = memory.extra.get("priority", "").strip().lower()
    return pinned in ("1", "true", "yes", "on") or priority in (
        "pinned",
        "high",
        "critical",
    )


def _tokens(text: str) -> set[str]:
    """Extract normalized lexical tokens for memory ranking"""
    # Match Unicode word or hyphen sequences containing at least two characters
    return {
        word.lower()
        for word in re.findall(
            pattern=r"[\w-]{2,}",
            string=text,
            flags=re.UNICODE,
        )
    }


def find_similar_memories(
    query: str,
    working_dir: str | None = None,
    *,
    limit: int = 8,
) -> list[MemoryFile]:
    """Rank memories by lexical similarity to a query across both scopes"""
    if limit < 0:
        raise ValueError(f"Memory result limit cannot be negative: {limit}")

    files = scan_memories(working_dir=working_dir, scope="all")
    query_tokens = _tokens(text=query)

    if not query_tokens:
        return []

    document_frequency: dict[str, int] = {}
    token_sets: list[set[str]] = []

    for memory in files:
        tokens = _tokens(text=f"{memory.path.stem} {memory.type} {memory.body}")
        token_sets.append(tokens)

        for token in tokens:
            document_frequency[token] = document_frequency.get(token, 0) + 1

    total = len(files)
    ranked: list[tuple[float, MemoryFile]] = []

    for memory, tokens in zip(files, token_sets, strict=True):
        overlap = query_tokens & tokens
        if not overlap:
            continue

        score = sum(math.log((total + 1) / (document_frequency[t] + 1)) + 1 for t in overlap)
        score /= math.sqrt(len(tokens))
        ranked.append((score, memory))

    ranked.sort(
        key=lambda item: (item[0], item[1].updated, item[1].path.name),
        reverse=True,
    )

    return [memory for _, memory in ranked[:limit]]


def _time_suffix(memory: MemoryFile) -> str:
    """Format available pinning and timestamp metadata for display"""
    details: list[str] = []

    if is_pinned(memory=memory):
        details.append("pinned=true")

    if memory.created:
        details.append(f"created={memory.created}")

    if memory.updated:
        details.append(f"updated={memory.updated}")

    if details:
        return f" ({', '.join(details)})"

    return ""


def format_memory_block(
    working_dir: str | None = None,
    *,
    query: str = "",
    max_chars: int = 6_000,
    relevant_limit: int = 8,
) -> str:
    """Format pinned and query-relevant memories within a character limit"""
    global_files = scan_memories(working_dir=working_dir, scope="global")
    project_files = scan_memories(working_dir=working_dir, scope="project")

    if not global_files and not project_files:
        return ""

    entries: list[tuple[str, MemoryFile]] = [
        *[("global", memory) for memory in global_files],
        *[("project", memory) for memory in project_files],
    ]
    pinned_entries = [
        (scope_label, memory) for scope_label, memory in entries if is_pinned(memory=memory)
    ]
    relevant = find_similar_memories(
        query=query,
        working_dir=working_dir,
        limit=relevant_limit,
    )
    relevant_order = {memory.path: index for index, memory in enumerate(relevant)}
    regular_entries = [
        (scope_label, memory)
        for scope_label, memory in entries
        if not is_pinned(memory=memory) and memory.path in relevant_order
    ]
    regular_entries.sort(key=lambda item: relevant_order[item[1].path])

    output: list[str] = []
    used = 0
    truncated = False

    for scope_label, memory in [*pinned_entries, *regular_entries]:
        tag = memory.type

        if scope_label == "global":
            tag = f"{scope_label}/{memory.type}"

        chunk = f"### [{tag}] {memory.path.name}{_time_suffix(memory=memory)}\n{memory.body}"

        if used + len(chunk) > max_chars:
            truncated = True
            break

        output.append(chunk)
        used += len(chunk)

    if truncated:
        output.append("… (some selected memories did not fit the limit)")

    return "\n\n".join(output)
