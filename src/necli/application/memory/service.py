import math
import re

from necli.core.models.memory import MemoryFile
from necli.core.ports.memory import MemoryRepository


class MemoryService:
    """Own memory ranking and formatting through the injected repository"""

    def __init__(self, *, repository: MemoryRepository) -> None:
        """Store the memory repository"""
        self.repository = repository

    def similar(
        self, *, query: str, working_dir: str | None = None, limit: int = 8
    ) -> list[MemoryFile]:
        """Rank memories by lexical similarity to a query across both scopes"""
        memories = self.repository.scan(working_dir=working_dir, scope="all")

        return find_similar_memories(memories=memories, query=query, limit=limit)

    def format_block(
        self,
        *,
        working_dir: str | None = None,
        query: str = "",
        max_chars: int = 6_000,
        relevant_limit: int = 8,
    ) -> str:
        """Format pinned and query-relevant memories within a character limit"""
        return format_memory_block(
            global_memories=self.repository.scan(working_dir=working_dir, scope="global"),
            project_memories=self.repository.scan(working_dir=working_dir, scope="project"),
            query=query,
            max_chars=max_chars,
            relevant_limit=relevant_limit,
        )

    def is_pinned(self, *, memory: MemoryFile) -> bool:
        """Report whether metadata marks a memory as pinned or high priority"""
        return is_pinned(memory=memory)


def is_pinned(memory: MemoryFile) -> bool:
    """Report whether metadata marks a memory as pinned or high priority"""
    pinned = memory.extra.get("pinned", "").strip().lower()
    priority = memory.extra.get("priority", "").strip().lower()

    return pinned in ("1", "true", "yes", "on") or priority in (
        "pinned",
        "high",
        "critical",
    )


def find_similar_memories(
    memories: list[MemoryFile],
    query: str,
    *,
    limit: int = 8,
) -> list[MemoryFile]:
    """Rank memories by lexical similarity to a query"""
    if limit < 0:
        raise ValueError(f"Memory result limit cannot be negative: {limit}")

    query_tokens = _tokens(text=query)

    if not query_tokens:
        return []

    document_frequency: dict[str, int] = {}
    token_sets: list[set[str]] = []

    for memory in memories:
        tokens = _tokens(text=f"{memory.path.stem} {memory.type} {memory.body}")
        token_sets.append(tokens)

        for token in tokens:
            document_frequency[token] = document_frequency.get(token, 0) + 1

    total = len(memories)
    ranked: list[tuple[float, MemoryFile]] = []

    for memory, tokens in zip(memories, token_sets, strict=True):
        overlap = query_tokens & tokens

        if not overlap:
            continue

        score = sum(
            math.log((total + 1) / (document_frequency[token] + 1)) + 1 for token in overlap
        )
        score /= math.sqrt(len(tokens))
        ranked.append((score, memory))

    ranked.sort(
        key=lambda item: (item[0], item[1].updated, item[1].path.name),
        reverse=True,
    )

    return [memory for _, memory in ranked[:limit]]


def format_memory_block(
    *,
    global_memories: list[MemoryFile],
    project_memories: list[MemoryFile],
    query: str = "",
    max_chars: int = 6_000,
    relevant_limit: int = 8,
) -> str:
    """Format pinned and query-relevant memories within a character limit"""
    if not global_memories and not project_memories:
        return ""

    entries: list[tuple[str, MemoryFile]] = [
        *[("global", memory) for memory in global_memories],
        *[("project", memory) for memory in project_memories],
    ]
    pinned_entries = [
        (scope_label, memory) for scope_label, memory in entries if is_pinned(memory=memory)
    ]
    relevant = find_similar_memories(
        memories=[*global_memories, *project_memories],
        query=query,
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
