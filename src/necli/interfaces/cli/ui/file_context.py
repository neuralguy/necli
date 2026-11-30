import os
import re
from pathlib import Path

from necli.interfaces.cli.ui._filters import should_ignore as _should_ignore

_MAX_FILE_SIZE = 100 * 1024  # Maximum referenced file size in bytes


def _read_file_content(path, *, diagnostics, max_size=_MAX_FILE_SIZE):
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
        diagnostics.record(level="debug", event_name='ui.file_read_failed', message=f"Referenced file read failed for {path}", values={})
        return None, False


def _collect_dir_files(dir_path, *, diagnostics, max_files=30):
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
        diagnostics.record(level="debug", event_name='ui.directory_reference_scan_failed', message=f"Directory reference scan failed for {dir_path}", values={})

    return files


def _build_tree(dir_path, *, diagnostics, max_depth=3):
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
            diagnostics.record(level="debug", event_name='ui.directory_tree_scan_failed', message=f"Directory tree scan failed for {path}", values={})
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

    # Match whitespace-delimited at-references with a quoted path or an unquoted non-whitespace path
    matches = re.finditer(
        pattern=r"""(?:^|(?<=\s))@(?:"([^"\n]+)"|'([^'\n]+)'|([^\s"'<>]+))""",
        string=text,
    )

    for m in matches:
        path_str = next(group for group in m.groups() if group is not None)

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

        resolved = (base / Path(path_str).expanduser()).resolve()
        raw = m.group()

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


def _file_context_heading(*, path: str, truncated: bool) -> str:
    """Label included file content and indicate when another read is useful"""
    if truncated:
        return f"--- Partial contents of {path} (read only if more is needed) ---"

    return f"--- Contents of {path} (no need to reread) ---"


def expand_at_references(text, working_dir, *, diagnostics):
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
            tree = _build_tree(dir_path=ref.resolved_path, diagnostics=diagnostics)
            dir_files = _collect_dir_files(dir_path=ref.resolved_path, diagnostics=diagnostics)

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

                content, truncated = _read_file_content(path=fpath, diagnostics=diagnostics, max_size=_MAX_FILE_SIZE)

                if content is not None:
                    parts.append(_file_context_heading(path=(Path(ref.path_str) / rel_name).as_posix(), truncated=truncated))
                    parts.append(content)
                    parts.append("")
                    total_size += len(content)

            parts.append(f"--- end @{ref.path_str} ---")
            ref.content = "\n".join(parts)
            context_parts.append(ref.content)
        else:
            content, truncated = _read_file_content(path=ref.resolved_path, diagnostics=diagnostics)

            if content is not None:
                heading = _file_context_heading(path=ref.path_str, truncated=truncated)
                block = f"{heading}\n{content}\n--- end @{ref.path_str} ---"
                ref.content = block
                context_parts.append(block)
                total_size += len(content)
            else:
                ref.error = f"cannot read: {ref.path_str}"

    if not context_parts:
        return text, "", refs

    context_block = "\n\n".join(context_parts)

    return expanded_text, context_block, refs
