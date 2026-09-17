"""Parse prompt file references and build model context from their contents

Constants:
    _MAX_FILE_SIZE - Limits bytes read from each referenced file

Classes:
    FileReference - Stores one parsed reference, its resolved path, content, and error state
        __init__ - Initializes one parsed file or directory reference

Functions:
    _read_file_content - Reads one referenced file up to the configured byte limit
    _collect_dir_files - Collects readable non-ignored files beneath a referenced directory
    _build_tree - Builds a compact tree representation for a referenced directory
    parse_at_references - Resolves at-references against the active working directory
    expand_at_references - Reads resolved references and assembles the model context block
"""

import os
import re
from pathlib import Path

from config.logger import logger
from ui._filters import should_ignore as _should_ignore

_MAX_FILE_SIZE = 100 * 1024  # Maximum referenced file size in bytes


def _read_file_content(path, max_size=_MAX_FILE_SIZE):
    """Read one referenced file up to the configured byte limit"""

    try:
        size = path.stat().st_size

        if size > max_size:
            with open(path, encoding="utf-8", errors="replace") as f:
                content = f.read(max_size)

            return content + f"\n... [truncated, {size} bytes total]", True

        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(), False
    except (OSError, UnicodeDecodeError):
        logger.debug(f"Referenced file read failed for {path}", exc_info=True)
        return None, False


def _collect_dir_files(dir_path, max_files=30):
    """Collect readable non-ignored files beneath a referenced directory"""
    files = []

    try:
        for root, dirs, filenames in os.walk(dir_path):
            dirs[:] = [d for d in sorted(dirs) if not _should_ignore(name=d, is_dir=True)]

            for fname in sorted(filenames):
                if _should_ignore(name=fname, is_dir=False):
                    continue

                fpath = Path(root) / fname

                try:
                    rel = fpath.relative_to(dir_path)
                except ValueError:
                    continue

                files.append((str(rel), fpath))

                if len(files) >= max_files:
                    return files
    except (PermissionError, OSError):
        logger.debug(f"Directory reference scan failed for {dir_path}", exc_info=True)

    return files


def _build_tree(dir_path, max_depth=3):
    """Build a compact tree representation for a referenced directory"""
    result = []

    def _walk(path, prefix, depth):
        """Append visible descendants of one tree level to the result"""

        if depth > max_depth:
            return

        try:
            entries = sorted(
                path.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())
            )
        except (PermissionError, OSError):
            logger.debug(f"Directory tree scan failed for {path}", exc_info=True)
            return

        filtered = [e for e in entries if not _should_ignore(name=e.name, is_dir=e.is_dir())]

        for i, entry in enumerate(filtered):
            is_last = i == len(filtered) - 1

            if is_last:
                connector = "└── "
            else:
                connector = "├── "

            if entry.is_dir():
                result.append(f"{prefix}{connector}{entry.name}/")

                if is_last:
                    extension = "    "
                else:
                    extension = "│   "

                _walk(entry, prefix + extension, depth + 1)
            else:
                result.append(f"{prefix}{connector}{entry.name}")

    _walk(dir_path, "", 0)
    return "\n".join(result)


class FileReference:
    """Store one parsed reference, its resolved path, content, and error state"""

    def __init__(self, raw, path_str, resolved_path, is_dir=False):
        """Initialize one parsed file or directory reference"""
        self.raw = raw
        self.path_str = path_str
        self.resolved_path = resolved_path
        self.is_dir = is_dir
        self.content = None
        self.error = None


def parse_at_references(text, working_dir):
    """Resolve at-references against the active working directory"""
    refs = []
    seen_paths = set()
    base = Path(working_dir).resolve()

    # Match an at-reference after start or whitespace with the all-project keyword or a restricted path token
    matches = re.finditer(
        pattern=r"(?:^|(?<=\s))@(all|(?:[a-zA-Z0-9_.][a-zA-Z0-9_./-]*[a-zA-Z0-9_./])|(?:[a-zA-Z0-9_.]))",
        string=text,
    )

    for m in matches:
        path_str = m.group(1)

        if path_str in ("tool", "plan", "param"):
            continue

        if path_str == "all":
            resolved = Path(working_dir).resolve()

            if str(resolved) in seen_paths:
                continue

            seen_paths.add(str(resolved))
            ref = FileReference(raw="@all", path_str=".", resolved_path=resolved, is_dir=True)
            refs.append(ref)
            continue

        resolved = Path(working_dir) / path_str
        resolved = resolved.resolve()

        raw = "@" + path_str

        if not (resolved == base or resolved.is_relative_to(base)):
            ref = FileReference(raw=raw, path_str=path_str, resolved_path=resolved, is_dir=False)
            ref.error = f"outside working directory: {path_str}"
            refs.append(ref)
            continue

        if str(resolved) in seen_paths:
            continue

        seen_paths.add(str(resolved))

        is_dir = resolved.is_dir()

        if not resolved.exists():
            alt = Path(working_dir) / path_str.rstrip("/")
            alt = alt.resolve()

            if alt.exists() and (alt == base or alt.is_relative_to(base)):
                resolved = alt
                is_dir = alt.is_dir()
            else:
                ref = FileReference(raw=raw, path_str=path_str, resolved_path=resolved, is_dir=False)
                ref.error = f"not found: {path_str}"
                refs.append(ref)
                continue

        ref = FileReference(raw=raw, path_str=path_str, resolved_path=resolved, is_dir=is_dir)
        refs.append(ref)

    return refs


def expand_at_references(text, working_dir):
    """Read resolved references and assemble the model context block"""
    refs = parse_at_references(text=text, working_dir=working_dir)

    if not refs:
        return text, "", refs

    context_parts = []
    total_size = 0
    expanded_text = text

    for ref in refs:
        if ref.error:
            continue

        if ref.is_dir:
            tree = _build_tree(dir_path=ref.resolved_path)
            dir_files = _collect_dir_files(dir_path=ref.resolved_path)

            parts = [f"--- @{ref.path_str} (directory) ---"]
            parts.append(f"Tree:\n{tree}")
            parts.append("")

            for rel_name, fpath in dir_files:
                # Maximum combined directory-reference context size in bytes
                if total_size >= 300 * 1024:
                    parts.append(
                        f"… [context size limit reached, {total_size} bytes] …"
                    )
                    break

                content, _ = _read_file_content(path=fpath, max_size=_MAX_FILE_SIZE)

                if content is not None:
                    parts.append(f"--- {ref.path_str}/{rel_name} ---")
                    parts.append(content)
                    parts.append("")
                    total_size += len(content)

            parts.append(f"--- end @{ref.path_str} ---")
            ref.content = "\n".join(parts)
            context_parts.append(ref.content)
        else:
            content, _truncated = _read_file_content(path=ref.resolved_path)

            if content is not None:
                block = (
                    f"--- @{ref.path_str} ---\n{content}\n--- end @{ref.path_str} ---"
                )
                ref.content = block
                context_parts.append(block)
                total_size += len(content)
            else:
                ref.error = f"cannot read: {ref.path_str}"

    if not context_parts:
        return text, "", refs

    context_block = "\n\n".join(context_parts)

    logger.info(
        f"file_context: {len(refs)} refs, {len(context_block)} bytes injected "
        f"(working_dir={working_dir})"
    )
    return expanded_text, context_block, refs
