import os
from collections.abc import Sequence
from pathlib import Path

from prompt_toolkit.completion import Completer, Completion, merge_completers

from necli.interfaces.cli.ui._filters import should_ignore as _should_ignore
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.formatting import format_size as _format_size
from necli.interfaces.shared.localization import Localization

_MAX_RESULTS = 50


def _scan_dir(base, prefix="", filter_part=""):
    """Return sorted filesystem completion candidates from one directory"""
    results = []

    try:
        # Filter by the typed filename *before* the result limit. Otherwise
        # "@2199" disappears when it is outside the first 150 sorted entries.
        needle = filter_part.casefold()
        with os.scandir(base) as listing:
            entries = []
            for entry in listing:
                if needle and needle not in entry.name.casefold():
                    continue
                try:
                    folder = entry.is_dir()
                except OSError:
                    continue
                if _should_ignore(name=entry.name, is_dir=folder):
                    continue
                entries.append((entry.name, folder))
        entries.sort(key=lambda item: (not item[1], item[0].lower()))
    except (PermissionError, OSError):
        return results

    for name, folder in entries[:_MAX_RESULTS * 3]:
        rel = f"{prefix}{name}"

        if folder:
            rel += "/"

        results.append((rel, folder))

    return results


def _find_at_reference(text, cursor_pos):
    """Extract the active at-reference fragment before the cursor"""

    if cursor_pos <= 0 or cursor_pos > len(text):
        return None

    left = text[:cursor_pos]

    for i in range(len(left) - 1, -1, -1):
        if left[i] != "@" or (i > 0 and not left[i - 1].isspace()):
            continue

        fragment = left[i + 1 :]

        if fragment.startswith(('"', "'")):
            quote = fragment[0]
            path = fragment[1:]

            if quote in path and (not path.endswith(quote) or quote in path[:-1]):
                return None

            return fragment

        if any(char.isspace() for char in fragment):
            return None

        return fragment

    return None


class SlashCommandCompleter(Completer):
    """Provide slash-command completions in the injected display order"""

    def __init__(
        self, *, slash_commands: Sequence[tuple[str, str]],
        localization: Localization | None = None,
    ) -> None:
        """Store the ordered command names and descriptions supplied by composition"""
        self.slash_commands = slash_commands
        self.localization = localization

    def get_completions(self, document, complete_event):
        """Yield slash-command matches for the current prompt prefix"""
        text = document.text_before_cursor

        if not text.startswith("/"):
            return

        if " " in text:
            return

        text_lower = text.lower()

        for name, description in self.slash_commands:
            if not name.startswith(text_lower):
                continue

            yield Completion(
                text=name,
                start_position=-len(text),
                display=name,
                display_meta=(self.localization.t(key=description)
                              if self.localization is not None else description),
            )


def make_combined_completer(
    *, working_dir: str, ui: UiDependencies, slash_commands: Sequence[tuple[str, str]]
):
    """Build the merged completer from explicit UI dependencies and command labels"""
    file_completer = FileAtCompleter(working_dir=working_dir, ui=ui)
    slash_completer = SlashCommandCompleter(
        slash_commands=slash_commands, localization=ui.localization,
    )
    merged = merge_completers(completers=[slash_completer, file_completer])
    return merged, file_completer


class FileAtCompleter(Completer):
    """Provide filesystem completions for active at-references"""

    def __init__(self, *, working_dir: str, ui: UiDependencies):
        """Store the working directory and localization owner for file candidates"""
        self.working_dir = working_dir
        self.ui = ui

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

        reference_length = len(ref)
        quote = ""

        if ref.startswith(('"', "'")):
            quote = ref[0]
            ref = ref[1:]

            if ref.endswith(quote):
                ref = ref[:-1]

        if not quote and (ref == "" or "all".startswith(ref.lower())):
            yield Completion(
                "all",
                start_position=-len(ref),
                display="all",
                display_meta=self.ui.localization.t(key="ac.entire_project"),
            )

        base_dir = Path(self.working_dir)

        normalized_ref = ref.replace("\\", "/")

        if "/" in normalized_ref:
            dir_part, filter_part = normalized_ref.rsplit("/", 1)
            scan_dir = base_dir / Path(f"{dir_part}/").expanduser()
            prefix = dir_part + "/"
        else:
            filter_part = ref
            scan_dir = base_dir
            prefix = ""

        if not scan_dir.is_dir():
            return

        entries = _scan_dir(base=scan_dir, prefix=prefix, filter_part=filter_part)
        filter_lower = filter_part.lower()
        count = 0

        for rel_path, is_dir in entries:
            name_part = rel_path.rstrip("/")

            if "/" in name_part:
                name_part = name_part.rsplit("/", 1)[-1]

            if filter_lower and not name_part.lower().startswith(filter_lower):
                if filter_lower not in name_part.lower():
                    continue

            start_position = -reference_length

            if is_dir:
                display_text = rel_path
                display_meta = self.ui.localization.t(key="ac.folder")
            else:
                display_text = rel_path

                try:
                    full_path = base_dir / Path(rel_path).expanduser()
                    size = full_path.stat().st_size
                    display_meta = _format_size(size=size)
                except OSError:
                    display_meta = self.ui.localization.t(key="ac.file")

            completion_text = rel_path
            path_quote = quote

            if not path_quote and any(char.isspace() for char in rel_path):
                path_quote = '"'

            if path_quote:
                completion_text = f"{path_quote}{rel_path}{path_quote}"

            yield Completion(
                text=completion_text,
                start_position=start_position,
                display=display_text,
                display_meta=display_meta,
            )
            count += 1

            if count >= _MAX_RESULTS:
                break
