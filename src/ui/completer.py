"""Complete slash commands and filesystem references in prompt input

Constants:
    _MAX_RESULTS - Limits completion candidates returned for one prompt request

Classes:
    SlashCommandCompleter - Provides registry-backed slash-command completions
        get_completions - Yields slash-command matches for the current prompt prefix
    FileAtCompleter - Provides filesystem completions for active at-references
        __init__ - Stores the working directory used to resolve file candidates
        set_working_dir - Updates the directory used to resolve file candidates
        get_completions - Yields matching file and directory references for the current prompt

Functions:
    _scan_dir - Returns sorted filesystem completion candidates from one directory
    _find_at_reference - Extracts the active at-reference fragment before the cursor
    _slash_commands - Returns completable command metadata in registry category order
    make_combined_completer - Builds the merged slash-command and file-reference completer
"""

import os
from pathlib import Path

from prompt_toolkit.completion import Completer, Completion, merge_completers

from commands.registry import by_category
from config.i18n import t as _
from config.logger import logger
from ui._filters import should_ignore as _should_ignore
from ui.formatting import format_size as _format_size

_MAX_RESULTS = 50


def _scan_dir(base, prefix=""):
    """Return sorted filesystem completion candidates from one directory"""
    results = []

    try:
        entries = sorted(
            os.scandir(base),
            key=lambda e: (not e.is_dir(), e.name.lower()),
        )
    except (PermissionError, OSError):
        logger.debug(f"Completion directory scan failed for {base}", exc_info=True)
        return results

    for entry in entries:
        if _should_ignore(name=entry.name, is_dir=entry.is_dir()):
            continue

        if prefix:
            rel = f"{prefix}{entry.name}"
        else:
            rel = entry.name

        if entry.is_dir():
            results.append((rel + "/", True))
        else:
            results.append((rel, False))

        if len(results) >= _MAX_RESULTS * 3:
            break

    return results


def _find_at_reference(text, cursor_pos):
    """Extract the active at-reference fragment before the cursor"""

    if cursor_pos <= 0 or cursor_pos > len(text):
        return None

    left = text[:cursor_pos]
    at_pos = -1

    for i in range(len(left) - 1, -1, -1):
        ch = left[i]

        if ch == "@":
            if i == 0 or left[i - 1] in (" ", "\t", "\n"):
                at_pos = i
                break
            else:
                return None

        if ch in (" ", "\t", "\n"):
            return None

    if at_pos < 0:
        return None

    return left[at_pos + 1 :]


def _slash_commands():
    """Return completable command metadata in registry category order"""
    items = []

    for category_order, (_category, _label_key, commands) in enumerate(by_category()):
        for command in commands:
            if not command.completable:
                continue

            items.append(
                (
                    command.name,
                    command.desc_key,
                    command.args_hint,
                    command.action,
                    category_order,
                )
            )

    items.sort(key=lambda item: (item[4], item[0]))
    return items


class SlashCommandCompleter(Completer):
    """Provide registry-backed slash-command completions"""

    def get_completions(self, document, complete_event):
        """Yield slash-command matches for the current prompt prefix"""
        text = document.text_before_cursor

        if not text.startswith("/"):
            return

        if " " in text:
            return

        text_lower = text.lower()

        for name, desc_key, args_hint, _action, _order in _slash_commands():
            if not name.startswith(text_lower):
                continue

            if args_hint:
                suffix = f" {args_hint}"
            else:
                suffix = ""

            yield Completion(
                name,
                start_position=-len(text),
                display=name + suffix,
                display_meta=_(key=desc_key).rstrip().rstrip(".。!;"),
            )


def make_combined_completer(working_dir: str = "."):
    """Build the merged slash-command and file-reference completer"""
    file_completer = FileAtCompleter(working_dir=working_dir)
    slash_completer = SlashCommandCompleter()
    merged = merge_completers([slash_completer, file_completer])
    return merged, file_completer


class FileAtCompleter(Completer):
    """Provide filesystem completions for active at-references"""

    def __init__(self, working_dir="."):
        """Store the working directory used to resolve file candidates"""
        self.working_dir = working_dir

    def set_working_dir(self, path):
        """Update the directory used to resolve file candidates"""
        self.working_dir = path

    def get_completions(self, document, complete_event):
        """Yield matching file and directory references for the current prompt"""
        text = document.text
        cursor = document.cursor_position
        ref = _find_at_reference(text=text, cursor_pos=cursor)

        if ref is None:
            return

        if ref == "" or "all".startswith(ref.lower()):
            yield Completion(
                "all",
                start_position=-len(ref),
                display="all",
                display_meta=_(key="ac.entire_project"),
            )

        base_dir = Path(self.working_dir)

        if "/" in ref:
            dir_part, filter_part = ref.rsplit("/", 1)
            scan_dir = base_dir / dir_part
            prefix = dir_part + "/"
        else:
            filter_part = ref
            scan_dir = base_dir
            prefix = ""

        if not scan_dir.is_dir():
            return

        entries = _scan_dir(base=scan_dir, prefix=prefix)
        filter_lower = filter_part.lower()
        count = 0

        for rel_path, is_dir in entries:
            name_part = rel_path.rstrip("/")

            if "/" in name_part:
                name_part = name_part.rsplit("/", 1)[-1]

            if filter_lower and not name_part.lower().startswith(filter_lower):
                if filter_lower not in name_part.lower():
                    continue

            start_position = -len(ref)

            if is_dir:
                display_text = rel_path
                display_meta = _(key="ac.folder")
            else:
                display_text = rel_path

                try:
                    full_path = base_dir / rel_path
                    size = full_path.stat().st_size
                    display_meta = _format_size(size=size)
                except OSError:
                    logger.debug(
                        f"Completion file stat failed for {full_path}", exc_info=True
                    )
                    display_meta = _(key="ac.file")

            yield Completion(
                rel_path,
                start_position=start_position,
                display=display_text,
                display_meta=display_meta,
            )
            count += 1

            if count >= _MAX_RESULTS:
                break
