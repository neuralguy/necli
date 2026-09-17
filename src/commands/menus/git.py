"""Render and handle interactive Git worktree, diff, commit, stash, and reset workflows

Constants:
    _ACTIONS - Defines the selectable Git worktree actions

Classes:
    _TreeNode - Represents one directory or file in the rendered worktree
    GitAction - Describes an action returned by the Git overlay
    GitOverlay - Presents worktree, diff, commit, and reset interactions
        __init__ - Initializes repository view, selection, and action state
        _selected_files - Returns concrete files selected in the current worktree view
        _selected_stats - Aggregates line statistics for the current selection
        _header - Renders action tabs and selection summary
        _commit_header - Renders historical commit metadata
        _visible_rows - Returns currently visible worktree nodes
        _current_node - Returns the active worktree node when present
        _row_file - Resolves a worktree row to its first concrete file
        _decorate_row - Applies selection styling to a rendered worktree row
        _is_current - Reports whether a row is the active worktree row
        _dir_checkbox - Renders directory selection state
        _dir_line - Renders one directory row
        _file_line - Renders one file row
        _diff_lines - Renders the diff for the selected worktree row
        _load_diff_page - Loads the next bounded page of the selected file diff
        _main_body - Renders the main worktree and diff body
        _commits_body - Renders historical commits
        _reset_method_body - Renders reset-method choices
        render - Renders the active Git overlay mode
        hint - Returns keyboard hints for the active Git mode
        version - Returns the render-cache key for current Git state
        _toggle_collapse - Toggles collapse state for the current directory
        _toggle_row_selection - Toggles selection for the current worktree row
        _move_file - Moves the active worktree row
        _run_action - Runs the selected Git action and records its result
        handle_key - Handles keyboard input for the Git overlay

Functions:
    _sort_nodes - Sorts worktree nodes with directories before files
    _build_tree - Builds the hierarchical worktree representation
    _join_panes - Joins two terminal panes at fixed widths
    _safe_terminal - Escapes terminal control characters in repository text
    _stats_text - Formats line-change statistics for one file or directory
    _ratio_text - Formats selected-to-total line-change statistics
    _status_badge - Formats one Git status badge
    _lexer_for - Selects syntax highlighting from a file path
    _highlight_code - Highlights one diff source line
    _render_diff - Renders a unified diff into terminal rows
    _load_view - Loads the current worktree snapshot and commits
    _open_commit - Opens one historical commit in the Git overlay
    git_interactive - Runs the interactive Git workflow
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path

from rich.console import Console
from rich.syntax import Syntax
from rich.text import Text

from commands.git_ops import (
    GitCommit,
    GitError,
    GitFile,
    GitSnapshot,
    LineStats,
    commit_changes,
    commit_files,
    file_diff,
    list_commits,
    load_snapshot,
    reset_to_commit,
    stash_files,
)
from config.i18n import t as tr
from config.logger import logger
from config.themes import t
from ui.overlay import Overlay
from ui.overlays import (
    BOLD,
    DIM,
    RESET,
    cell_width,
    clip,
    confirm,
    input_line,
    key_hints,
    more_note,
    pad,
    paint,
    role_bg,
    role_fg,
    scroll_window,
    title_lines,
)
from ui.rendering import RichBridge
from ui.shell import get_shell
from ui.syntax import EXT_LEXER_MAP

_ACTIONS = ("commit", "stash", "show")


@dataclass
class _TreeNode:
    """Represent one directory or file in the rendered worktree"""

    name: str
    path: str
    is_dir: bool
    children: list[_TreeNode] = field(default_factory=list)
    file: GitFile | None = None
    stats: LineStats = field(default_factory=LineStats)
    paths: tuple[str, ...] = ()


def _sort_nodes(nodes: list[_TreeNode]) -> None:
    """Sort worktree nodes with directories before files"""
    nodes.sort(key=lambda node: (not node.is_dir, node.name.lower()))

    for node in nodes:
        if node.is_dir:
            _sort_nodes(nodes=node.children)


def _build_tree(files: list[GitFile]) -> list[_TreeNode]:
    """Build the hierarchical worktree representation"""
    dirs: dict[str, _TreeNode] = {}
    roots: list[_TreeNode] = []

    def dir_node(path: str) -> _TreeNode:
        """Return or create one directory node"""
        node = dirs.get(path)

        if node is not None:
            return node

        parent, _, name = path.rpartition("/")
        node = _TreeNode(name=f"{name}/", path=path, is_dir=True)
        dirs[path] = node

        if parent:
            dir_node(path=parent).children.append(node)
        else:
            roots.append(node)

        return node

    for file in files:
        parent, _, name = file.path.rpartition("/")
        node = _TreeNode(name=name, path=file.path, is_dir=False, file=file)

        if parent:
            dir_node(path=parent).children.append(node)
        else:
            roots.append(node)

    _sort_nodes(nodes=roots)

    def fill(node: _TreeNode) -> LineStats:
        """Aggregate descendant paths and line statistics into a node"""

        if not node.is_dir:
            node.paths = (node.path,)

            if node.file is not None:
                return node.file.stats

            return node.stats

        total = LineStats()
        paths: list[str] = []

        for child in node.children:
            total += fill(node=child)
            paths.extend(child.paths)

        node.stats = total
        node.paths = tuple(paths)
        return total

    for node in roots:
        fill(node=node)

    return roots


@dataclass(frozen=True)
class GitAction:
    """Describe an action returned by the Git overlay"""

    name: str
    files: tuple[GitFile, ...] = ()
    sha: str = ""
    message: str = ""
    reset_mode: str = ""


def _join_panes(left: str, right: str, left_width: int, right_width: int) -> str:
    """Join two terminal panes at fixed widths"""
    return (
        pad(s=clip(s=left, width=left_width), width=left_width)
        + "  "
        + clip(s=right, width=right_width)
    )


def _safe_terminal(text: str) -> str:
    """Escape terminal control characters in repository text"""
    return text.replace("\x1b", "␛").replace("\r", "\\r").replace("\t", "    ")


def _stats_text(stats: LineStats) -> str:
    """Format line-change statistics for one file or directory"""
    return " ".join(
        (
            paint(text=f"~{stats.modified}", role="warning"),
            paint(text=f"+{stats.added}", role="success"),
            paint(text=f"-{stats.deleted}", role="error"),
        )
    )


def _ratio_text(selected: LineStats, total: LineStats) -> str:
    """Format selected-to-total line-change statistics"""
    return " ".join(
        (
            paint(text=f"~{selected.modified}/{total.modified}", role="warning", bold=True),
            paint(text=f"+{selected.added}/{total.added}", role="success", bold=True),
            paint(text=f"-{selected.deleted}/{total.deleted}", role="error", bold=True),
        )
    )


def _status_badge(status: str) -> str:
    """Format one Git status badge"""
    role = "warning"

    if status == "D":
        role = "error"
    elif status in ("?", "A"):
        role = "success"
    elif status in ("R", "C"):
        role = "info"

    return paint(text=status, role=role, bold=True)


def _lexer_for(path: str) -> str:
    """Select syntax highlighting from a file path"""
    name = Path(path).name.lower()

    if name == "dockerfile":
        return "docker"

    suffix = Path(name).suffix.removeprefix(".")
    return EXT_LEXER_MAP.get(suffix, "text")


def _highlight_code(code: str, lexer: str) -> Text:
    """Highlight one diff source line"""

    try:
        rendered = Syntax(
            code or " ",
            lexer,
            theme="monokai",
            line_numbers=False,
            padding=(0, 0),
            background_color="default",
            word_wrap=False,
        ).highlight(code or " ")

        if rendered.plain.endswith("\n"):
            rendered.right_crop(1)

        return rendered
    except Exception as exc:
        logger.debug(f"Git syntax highlighting failed: {exc}")
        return Text(code)


def _render_diff(raw: str, path: str, bridge: RichBridge, width: int) -> list[str]:
    """Render a unified diff into terminal rows"""
    lines = raw.splitlines()
    numbered: list[tuple[str, int | None, int | None, str]] = []
    old_line: int | None = None
    new_line: int | None = None
    max_number = 1

    for unsafe in lines:
        line = _safe_terminal(text=unsafe)
        # Matches unified-diff hunk headers and captures old and new starting line numbers
        match = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)

        if match:
            old_line, new_line = int(match.group(1)), int(match.group(2))
            numbered.append((line, None, None, "hunk"))
            max_number = max(max_number, old_line, new_line)
        elif old_line is not None and new_line is not None and line.startswith("+"):
            numbered.append((line[1:], None, new_line, "add"))
            max_number = max(max_number, new_line)
            new_line += 1
        elif old_line is not None and new_line is not None and line.startswith("-"):
            numbered.append((line[1:], old_line, None, "delete"))
            max_number = max(max_number, old_line)
            old_line += 1
        elif old_line is not None and new_line is not None and line.startswith(" "):
            numbered.append((line[1:], old_line, new_line, "context"))
            max_number = max(max_number, old_line, new_line)
            old_line += 1
            new_line += 1
        else:
            numbered.append((line, None, None, "meta"))

    number_width = len(str(max_number))
    lexer = _lexer_for(path=path)
    output: list[str] = []

    for content, old_number, new_number, kind in numbered:
        old_text = ""
        new_text = ""

        if old_number is not None:
            old_text = str(old_number)

        if new_number is not None:
            new_text = str(new_number)

        gutter = Text(
            f"{old_text:>{number_width}} {new_text:>{number_width}}  ",
            style=t(role="dim_text"),
        )

        if kind == "hunk":
            body = Text(content, style=f"bold {t(role='warning')}")
        elif kind == "meta":
            role = "info"

            if content.startswith(("Binary files", "new file mode")):
                role = "purple"

            body = Text(content, style=t(role=role))
        else:
            marker = " "
            marker_role = "dim_alt"

            if kind == "add":
                marker = "+"
                marker_role = "success"
            elif kind == "delete":
                marker = "-"
                marker_role = "error"

            body = Text(f"{marker} ", style=f"bold {t(role=marker_role)}")
            body.append_text(_highlight_code(code=content, lexer=lexer))

        body_width = max(1, width - gutter.cell_len)
        body.truncate(
            body_width,
            overflow="ellipsis",
            pad=kind in ("add", "delete"),
        )

        if kind in ("add", "delete"):
            background_role = "diff_del_bg"

            if kind == "add":
                background_role = "diff_add_bg"

            bg_color = t(role=background_role)
            body.stylize(f"on {bg_color}")

        row = gutter + body
        row.no_wrap = True
        output.append(bridge.to_ansi(row, max(8, width + 1)).rstrip("\n"))

    return output


class GitOverlay(Overlay):
    """Present worktree, diff, commit, and reset interactions"""

    expand_height = True
    restore_input_to_bottom = True

    def __init__(
        self,
        snapshot: GitSnapshot,
        commits: list[GitCommit],
        *,
        diffs: dict[str, str] | None = None,
        notice: str = "",
        error: str = "",
        commit: GitCommit | None = None,
    ) -> None:
        """Initialize the Git overlay state"""
        super().__init__()
        self.snapshot = snapshot
        self.diffs = diffs
        self.commits = commits
        self.commit = commit
        self.notice = notice
        self.error = error
        self.action = 0
        self.focus = "files"
        self.file_index = 0
        self._roots = _build_tree(files=list(snapshot.files))
        self.collapsed: set[str] = set()
        self.selected_paths = {file.path for file in snapshot.files}
        self.diff_top = 0
        self.commit_index = 0
        self.commit_page = 1
        self.reset_method = 0
        self.reset_sha = ""
        self.mode = "main"
        self.wants_text = False
        self._body_rows = 1
        self._bridge = RichBridge()
        self._diff_cache: dict[tuple[str, int], list[str]] = {}
        self._diff_pages: dict[str, str] = {}
        self._diff_complete: set[str] = set()

    def _selected_files(self) -> list[GitFile]:
        """Return files selected for the active Git action"""
        return [file for file in self.snapshot.files if file.path in self.selected_paths]

    def _selected_stats(self) -> LineStats:
        """Aggregate line statistics for selected files"""
        stats = LineStats()

        for file in self._selected_files():
            stats += file.stats

        return stats

    def _header(self, width: int) -> str:
        """Render the main Git overlay header"""
        counts = _ratio_text(selected=self._selected_stats(), total=self.snapshot.total)
        tabs = []

        for index, action in enumerate(_ACTIONS):
            label = tr(key=f"git.action.{action}")

            if index == self.action:
                prefix = role_bg(role="bg_select")

                if self.focus == "header":
                    prefix += BOLD + role_fg(role="accent")
                else:
                    prefix += BOLD

                tabs.append(f"{prefix} {label} {RESET}")
            else:
                tabs.append(f"{DIM} {label} {RESET}")

        if self.commit is not None:
            return self._commit_header(width=width, counts=counts)

        title = paint(text=f"Git · {self.snapshot.branch}", role="accent", bold=True)
        left = f"  {counts}  {title}"
        right = "  ".join(tabs)
        room = width - cell_width(s=left) - 2

        if room >= cell_width(s=right):
            return left + " " * (width - cell_width(s=left) - cell_width(s=right) - 1) + right

        return clip(s=f"{left}   {right}", width=max(1, width - 1))

    def _commit_header(self, width: int, counts: str) -> str:
        """Render the header for a historical commit view"""
        commit = self.commit
        title = paint(text=commit.short_sha, role="warning", bold=True)
        meta = paint(text=commit.date, role="dim_alt", dim=True)

        if commit.author:
            meta += "  " + paint(text=_safe_terminal(text=commit.author), role="info")

        left = f"  {title}  {meta}"
        right = counts
        room = width - cell_width(s=left) - 2

        if room >= cell_width(s=right) + 4:
            left += "  " + clip(
                s=_safe_terminal(text=commit.subject), width=max(0, room - cell_width(s=right) - 6)
            )
        elif room >= cell_width(s=right):
            left += " " * (room - cell_width(s=right) - 1) + right
            return clip(s=left, width=max(1, width - 1))
        else:
            return clip(s=left, width=max(1, width - 1))

        return left + " " * max(1, width - cell_width(s=left) - cell_width(s=right) - 1) + right

    def _visible_rows(self) -> list[_TreeNode]:
        """Return worktree nodes visible after directory collapsing"""
        rows: list[_TreeNode] = []

        def walk(nodes: list[_TreeNode]) -> None:
            """Append visible nodes recursively"""

            for node in nodes:
                rows.append(node)

                if node.is_dir and node.path not in self.collapsed:
                    walk(nodes=node.children)

        walk(nodes=self._roots)
        return rows

    def _current_node(self) -> _TreeNode | None:
        """Return the currently selected visible worktree node"""
        rows = self._visible_rows()

        if not rows:
            return None

        self.file_index = max(0, min(self.file_index, len(rows) - 1))
        return rows[self.file_index]

    def _row_file(self, node: _TreeNode | None) -> GitFile | None:
        """Resolve a worktree row to its first concrete file"""

        while node is not None:
            if not node.is_dir:
                return node.file

            if node.children:
                node = node.children[0]
            else:
                node = None

        return None

    def _decorate_row(self, body: str, current: bool, width: int) -> str:
        """Apply selection styling to a worktree row"""

        if current:
            selected_bg = role_bg(role="bg_select")
            body = body.replace(RESET, RESET + selected_bg)
            body = selected_bg + BOLD + body
            body += " " * max(0, width - cell_width(s=body)) + RESET

        return clip(s=body, width=width)

    def _is_current(self, node: _TreeNode) -> bool:
        """Return whether a node is the active file selection"""
        return self.focus == "files" and self._current_node() is node

    def _dir_checkbox(self, node: _TreeNode) -> str:
        """Render directory selection state"""
        chosen = sum(1 for path in node.paths if path in self.selected_paths)

        if chosen == 0:
            return paint(text="○", role="dim_alt", dim=True)

        if chosen == len(node.paths):
            return paint(text="●", role="success")

        return paint(text="◐", role="warning")

    def _dir_line(self, node: _TreeNode, depth: int, width: int) -> str:
        """Render one directory row"""
        current = self._is_current(node=node)
        cursor = " "
        checkbox = ""
        arrow_role = "dim_alt"
        arrow_symbol = "▶"
        gap = "  "

        if current:
            cursor = paint(text="❯", role="accent", bold=True)

        if self.commit is None:
            checkbox = self._dir_checkbox(node=node)

        if node.path not in self.collapsed:
            arrow_role = "accent"
            arrow_symbol = "▼"

        arrow = paint(text=arrow_symbol, role=arrow_role)

        if checkbox:
            gap = f" {checkbox} "

        prefix = f" {cursor} {gap} " + "  " * depth + f"{arrow} "
        label = _safe_terminal(text=node.name).replace("\n", "\\n")
        stats = _stats_text(stats=node.stats)
        label_width = max(4, width - cell_width(s=prefix) - cell_width(s=stats) - 2)
        body = prefix + pad(s=clip(s=label, width=label_width), width=label_width) + " " + stats
        return self._decorate_row(body=body, current=current, width=width)

    def _file_line(self, file: GitFile, depth: int, width: int) -> str:
        """Render one file row"""
        current = False
        node = self._current_node()

        if self.focus == "files" and node is not None and not node.is_dir:
            current = node.path == file.path

        checked = file.path in self.selected_paths
        cursor = " "
        checkbox = ""

        if current:
            cursor = paint(text="❯", role="accent", bold=True)

        if self.commit is None:
            checkbox = paint(text="○", role="dim_alt", dim=True)

            if checked:
                checkbox = paint(text="●", role="success")

        status = _status_badge(status=file.status)
        _, _, name = file.path.rpartition("/")
        name = _safe_terminal(text=name).replace("\n", "\\n")
        gap = " "
        checkbox_spacing = ""

        if checkbox:
            gap = f"{checkbox} "
            checkbox_spacing = " "

        prefix = f" {cursor} {gap}" + checkbox_spacing + "  " * depth + f"{status} "
        stats = _stats_text(stats=file.stats)
        path_width = max(4, width - cell_width(s=prefix) - cell_width(s=stats) - 2)
        body = prefix + pad(s=clip(s=name, width=path_width), width=path_width) + " " + stats
        return self._decorate_row(body=body, current=current, width=width)

    def _diff_lines(self, width: int) -> list[str]:
        """Render the diff for the selected worktree row"""

        if not self.snapshot.files:
            return [paint(text=tr(key="git.clean"), role="success")]

        file = self._row_file(node=self._current_node())

        if file is None:
            return [paint(text=tr(key="git.diff_empty"), role="dim_alt", dim=True)]

        if self.diffs is not None:
            raw = self.diffs.get(file.path, "")
        else:
            raw = self._diff_pages.get(file.path, "")

            if not raw and file.path not in self._diff_complete:
                self._load_diff_page(file=file)
                raw = self._diff_pages.get(file.path, "")

        if not raw:
            return [paint(text=tr(key="git.diff_empty"), role="dim_alt", dim=True)]

        key = (file.path, width)

        if key not in self._diff_cache:
            self._diff_cache[key] = _render_diff(
                raw=raw, path=file.path, bridge=self._bridge, width=width
            )

        return self._diff_cache[key]

    def _load_diff_page(self, file: GitFile) -> None:
        """Load the next bounded page of one file diff"""
        raw = self._diff_pages.get(file.path, "")
        page = file_diff(
            workdir=self.snapshot.root,
            file=file,
            offset=len(raw.splitlines()),
        )

        if len(page.splitlines()) < 500:
            self._diff_complete.add(file.path)

        if page:
            self._diff_pages[file.path] = raw + page
            self._diff_cache.clear()

    def _main_body(self, width: int, budget: int) -> list[str]:
        """Render the worktree and diff panes"""
        body_rows = max(1, budget - 2)

        if self.notice or self.error:
            body_rows -= 1

        self._body_rows = max(1, body_rows)
        wide = width >= 78
        rows = self._visible_rows()

        if rows:
            self.file_index = max(0, min(self.file_index, len(rows) - 1))
        else:
            self.file_index = 0

        if not wide and self.focus == "diff":
            diff = self._diff_lines(width=max(1, width - 2))
            file = self._row_file(node=self._current_node())

            if (
                self.diffs is None
                and self.diff_top + self._body_rows >= len(diff)
                and file is not None
            ):
                self._load_diff_page(file=file)
                diff = self._diff_lines(width=max(1, width - 2))

            max_top = max(0, len(diff) - self._body_rows)
            self.diff_top = max(0, min(self.diff_top, max_top))
            return [
                clip(s=line, width=width - 2)
                for line in diff[self.diff_top : self.diff_top + self._body_rows]
            ]

        file_width = width - 2

        if wide:
            file_width = max(30, min(46, width * 2 // 5))

        right_width = max(1, width - file_width - 3)
        file_budget = self._body_rows
        rows = self._visible_rows()
        start, end, above, below = scroll_window(
            total=len(rows), selected=self.file_index, budget=file_budget
        )
        file_rows: list[str] = []

        if above:
            file_rows.append(more_note(n=above, up=True, indent=2))

        for i in range(start, end):
            node = rows[i]
            depth = node.path.count("/")

            if node.is_dir:
                rendered = self._dir_line(node=node, depth=depth, width=file_width)
            else:
                assert node.file is not None
                rendered = self._file_line(file=node.file, depth=depth, width=file_width)

            file_rows.append(rendered)

        if below:
            file_rows.append(more_note(n=below, up=False, indent=2))

        if not rows:
            file_rows.append("  " + paint(text=tr(key="git.clean"), role="success"))

        if not wide:
            return file_rows[: self._body_rows]

        diff = self._diff_lines(width=right_width)
        file = self._row_file(node=self._current_node())

        if (
            self.diffs is None
            and self.diff_top + self._body_rows >= len(diff)
            and file is not None
        ):
            self._load_diff_page(file=file)
            diff = self._diff_lines(width=right_width)

        max_top = max(0, len(diff) - self._body_rows)
        self.diff_top = max(0, min(self.diff_top, max_top))
        diff_rows = diff[self.diff_top : self.diff_top + self._body_rows]
        output = []

        for row_index in range(self._body_rows):
            left = ""
            right = ""

            if row_index < len(file_rows):
                left = file_rows[row_index]

            if row_index < len(diff_rows):
                right = diff_rows[row_index]

            output.append(
                _join_panes(
                    left=left,
                    right=right,
                    left_width=file_width,
                    right_width=right_width,
                )
            )

        return output

    def _commits_body(self, width: int, budget: int) -> list[str]:
        """Render the commit browser"""
        rows = max(1, budget - 2)
        self.commit_page = max(1, rows - 1)

        if not self.commits:
            return ["  " + paint(text=tr(key="git.no_commits"), role="dim_alt", dim=True)]

        self.commit_index = max(0, min(self.commit_index, len(self.commits) - 1))
        start, end, above, below = scroll_window(
            total=len(self.commits), selected=self.commit_index, budget=rows
        )
        output = []

        if above:
            output.append(more_note(n=above, up=True))

        for index in range(start, end):
            commit = self.commits[index]
            selected = index == self.commit_index
            prefix = "   "
            author = ""

            if selected:
                prefix = " ❯ "

            if commit.author:
                author = paint(text=_safe_terminal(text=commit.author), role="info")

            author_text = ""

            if author:
                author_text = "  " + author

            line = (
                prefix
                + paint(text=commit.short_sha, role="warning", bold=True)
                + "  "
                + paint(text=commit.date, role="dim_alt", dim=not selected)
                + author_text
                + "  "
                + _safe_terminal(text=commit.subject).replace("\n", " ")
            )

            if selected:
                line = role_bg(role="bg_select") + BOLD + line
                line += " " * max(0, width - cell_width(s=line) - 1) + RESET

            output.append(clip(s=line, width=width - 1))

        if below:
            output.append(more_note(n=below, up=False))

        return output[:rows]

    def _reset_method_body(self, width: int) -> list[str]:
        """Render the reset-method picker"""
        output = [
            "  " + paint(text=tr(key="git.reset.method_title"), role="accent", bold=True),
            "  "
            + paint(
                text=tr(key="git.reset.target", sha=self.reset_sha[:8]), role="dim_alt", dim=True
            ),
            "",
        ]
        methods = (
            ("mixed", "warning"),
            ("hard", "error"),
        )

        for index, (method, role) in enumerate(methods):
            selected = index == self.reset_method
            cursor = " "

            if selected:
                cursor = paint(text="❯", role="accent", bold=True)

            line = (
                f" {cursor} "
                + paint(text=tr(key=f"git.reset.{method}.title"), role=role, bold=True)
                + "  "
                + tr(key=f"git.reset.{method}.description")
            )

            if selected:
                selected_bg = role_bg(role="bg_select")
                line = line.replace(RESET, RESET + selected_bg)
                line = selected_bg + BOLD + line
                line += " " * max(0, width - cell_width(s=line) - 1) + RESET

            output.append(clip(s=line, width=width - 1))

        output.extend(
            (
                "",
                "  " + paint(text=tr(key="git.reset.mixed.detail"), role="warning"),
                "  " + paint(text=tr(key="git.reset.hard.detail"), role="error", bold=True),
            )
        )
        return output

    def render(self, width: int) -> str:
        """Render the current Git overlay state"""
        budget = 20

        if self.shell is not None:
            budget = self.shell.overlay_budget()

        output = [self._header(width=width)]
        message_visible = self.focus == "message" or bool(self.text)

        if message_visible:
            cursor = len(self.text)

            if self.shell is not None:
                cursor = self.shell.overlay_buffer.cursor_position

            output.extend(title_lines(title=tr(key="git.commit_message"), width=width))
            output.append(
                input_line(
                    value=self.text,
                    width=width,
                    cursor=cursor,
                    icon="❯",
                    focused=self.focus == "message",
                )
            )

        output.append("")
        content_budget = budget

        if message_visible:
            content_budget -= 2

        if self.mode == "commits":
            output.extend(self._commits_body(width=width, budget=content_budget))
        elif self.mode == "reset_method":
            output.extend(self._reset_method_body(width=width))
        else:
            output.extend(self._main_body(width=width, budget=content_budget))

        if self.error:
            output.append(
                "  " + paint(text=_safe_terminal(text=self.error), role="error", bold=True)
            )
        elif self.notice:
            output.append(
                "  " + paint(text=_safe_terminal(text=self.notice), role="success", bold=True)
            )

        return "\n".join(output[:budget])

    def hint(self) -> str:
        """Render keyboard hints for the active Git overlay mode"""

        if self.commit is not None:
            if self.focus == "diff":
                return key_hints(
                    ("↑↓/pg", tr(key="git.hint.scroll")),
                    ("tab", tr(key="git.hint.files")),
                    ("esc", tr(key="git.hint.back")),
                )

            return key_hints(
                ("↑↓", tr(key="git.hint.file")),
                ("enter", tr(key="git.hint.expand")),
                ("→", tr(key="git.hint.diff")),
                ("tab", tr(key="git.hint.scroll")),
                ("esc", tr(key="git.hint.back")),
            )

        if self.mode == "reset_method":
            return key_hints(
                ("↑↓", tr(key="git.reset.hint_method")),
                ("enter", tr(key="git.hint.run")),
                ("esc", tr(key="git.hint.back")),
            )

        if self.mode == "commits":
            return key_hints(
                ("↑↓", tr(key="git.hint.commit")),
                ("enter", tr(key="git.hint.show")),
                ("R", tr(key="git.hint.reset")),
                ("←/esc", tr(key="git.hint.back")),
            )

        if self.focus == "message":
            return key_hints(
                ("enter", tr(key="git.hint.commit_now")),
                ("tab", tr(key="git.hint.review")),
                ("esc", tr(key="git.hint.cancel_message")),
            )

        if self.focus == "diff":
            return key_hints(
                ("↑↓/pg", tr(key="git.hint.scroll")),
                ("←", tr(key="git.hint.files")),
                ("tab", tr(key="git.hint.header")),
                ("esc", tr(key="git.hint.close")),
            )

        if self.focus == "header":
            return key_hints(
                ("←→", tr(key="git.hint.action")),
                ("enter", tr(key="git.hint.run")),
                ("tab", tr(key="git.hint.files")),
                ("esc", tr(key="git.hint.close")),
            )

        return key_hints(
            ("↑↓", tr(key="git.hint.file")),
            ("enter", tr(key="git.hint.expand")),
            ("space", tr(key="git.hint.toggle")),
            ("→", tr(key="git.hint.diff")),
            ("tab", tr(key="git.hint.header")),
            ("esc", tr(key="git.hint.close")),
        )

    def version(self):
        """Return state used to invalidate Git overlay rendering"""
        cursor = 0
        commit_sha = ""

        if self.shell is not None:
            cursor = self.shell.overlay_buffer.cursor_position

        if self.commit is not None:
            commit_sha = self.commit.sha

        return (
            self.mode,
            self.focus,
            self.action,
            self.file_index,
            tuple(sorted(self.selected_paths)),
            self.diff_top,
            self.commit_index,
            self.reset_method,
            self.reset_sha,
            commit_sha,
            tuple(sorted(self.collapsed)),
            self.notice,
            self.error,
            self.text,
            cursor,
        )

    def _toggle_collapse(self) -> None:
        """Toggle the current directory expansion state"""
        node = self._current_node()

        if node is None or not node.is_dir:
            return

        if node.path in self.collapsed:
            self.collapsed.discard(node.path)
        else:
            self.collapsed.add(node.path)

        self.diff_top = 0

    def _toggle_row_selection(self) -> None:
        """Toggle selection for the current file or directory"""
        node = self._current_node()

        if node is None:
            return

        if node.is_dir:
            if all(path in self.selected_paths for path in node.paths):
                self.selected_paths.difference_update(node.paths)
            else:
                self.selected_paths.update(node.paths)

            return

        assert node.file is not None
        path = node.file.path

        if path in self.selected_paths:
            self.selected_paths.remove(path)
        else:
            self.selected_paths.add(path)

    def _move_file(self, delta: int) -> None:
        """Move the active worktree row selection"""
        total = len(self._visible_rows())

        if not total:
            return

        self.file_index = max(0, min(total - 1, self.file_index + delta))
        self.diff_top = 0

    def _run_action(self) -> None:
        """Run the currently selected header action"""
        action = _ACTIONS[self.action]

        if action == "show":
            self.mode = "commits"
            self.commit_index = 0
            return

        if action == "commit":
            if not self._selected_files():
                self.error = tr(key="git.error.no_files")
                return

            self.focus = "message"
            self.wants_text = True
            self.error = ""
            return

        self.finish(GitAction(name=action, files=tuple(self._selected_files())))

    def handle_key(self, key: str, event) -> bool:
        """Handle keyboard input for the Git overlay"""

        if self.mode == "reset_method":
            if key in ("escape", "left", "h"):
                self.mode = "commits"
            elif key in ("c-c", "q", "Q"):
                self.finish(None)
            elif key in ("up", "k", "down", "j"):
                self.reset_method = 1 - self.reset_method
            elif key == "home":
                self.reset_method = 0
            elif key == "end":
                self.reset_method = 1
            elif key == "enter":
                method = ("mixed", "hard")[self.reset_method]
                self.finish(GitAction("reset", sha=self.reset_sha, reset_mode=method))

            return True

        if self.focus == "message":
            if key == "enter":
                message = self.text.strip()

                if not message:
                    self.error = tr(key="git.error.empty_message")
                    return True

                self.finish(
                    GitAction(
                        "commit",
                        tuple(self._selected_files()),
                        message=message,
                    )
                )
            elif key == "tab":
                self.focus = "files"
                self.wants_text = False
                self.error = ""
            elif key in ("escape", "c-c"):
                self.focus = "header"
                self.wants_text = False
                self.error = ""
            elif self.edit_text_key(key):
                self.error = ""
            elif len(key) == 1 and key.isprintable():
                self.shell.overlay_buffer.insert_text(key)
                self.error = ""

            return True

        if self.mode == "commits":
            if key in ("escape", "left", "h"):
                self.mode = "main"
            elif key in ("c-c", "q", "Q"):
                self.finish(None)
            elif key in ("up", "k"):
                self.commit_index -= 1
            elif key in ("down", "j"):
                self.commit_index += 1
            elif key == "pageup":
                self.commit_index -= self.commit_page
            elif key == "pagedown":
                self.commit_index += self.commit_page
            elif key == "home":
                self.commit_index = 0
            elif key == "end":
                self.commit_index = len(self.commits) - 1
            elif key == "enter" and self.commits:
                self.finish(GitAction("show", sha=self.commits[self.commit_index].sha))
            elif key in ("r", "R") and self.commits:
                self.reset_sha = self.commits[self.commit_index].sha
                self.reset_method = 0
                self.mode = "reset_method"

            return True

        if self.commit is not None:
            if key in ("escape", "q", "Q", "c-c"):
                self.finish(None)
            elif key in ("r", "R"):
                self.finish(GitAction("reset_pick", sha=self.commit.sha))
            elif key in ("left", "h") and self.focus == "diff":
                self.focus = "files"
                self.diff_top = 0
            elif key in ("right", "l") and self.focus == "files" and self.snapshot.files:
                self.focus = "diff"
            elif key == "tab":
                if self.focus == "files":
                    self.focus = "diff"
                else:
                    self.focus = "files"

                self.diff_top = 0
            elif self.focus == "diff":
                if key in ("up", "k"):
                    self.diff_top -= 1
                elif key in ("down", "j"):
                    self.diff_top += 1
                elif key == "pageup":
                    self.diff_top -= self._body_rows
                elif key == "pagedown":
                    self.diff_top += self._body_rows
                elif key == "home":
                    self.diff_top = 0
                elif key == "end":
                    self.diff_top = 10**9
            else:
                if key in ("up", "k"):
                    self._move_file(delta=-1)
                elif key in ("down", "j"):
                    self._move_file(delta=1)
                elif key == "pageup":
                    self._move_file(delta=-self._body_rows)
                elif key == "pagedown":
                    self._move_file(delta=self._body_rows)
                elif key == "home":
                    self.file_index = 0
                    self.diff_top = 0
                elif key == "end":
                    rows = self._visible_rows()

                    if rows:
                        self.file_index = len(rows) - 1
                        self.diff_top = 0
                elif key == "enter":
                    self._toggle_collapse()

            return True

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key == "tab":
            if self.focus == "header":
                self.focus = "files"
            else:
                self.focus = "header"
        elif self.focus == "header":
            if key in ("left", "h"):
                self.action = (self.action - 1) % len(_ACTIONS)
            elif key in ("right", "l"):
                self.action = (self.action + 1) % len(_ACTIONS)
            elif key == "enter":
                self._run_action()
        elif self.focus == "files":
            if key in ("up", "k"):
                self._move_file(delta=-1)
            elif key in ("down", "j"):
                self._move_file(delta=1)
            elif key == "pageup":
                self._move_file(delta=-self._body_rows)
            elif key == "pagedown":
                self._move_file(delta=self._body_rows)
            elif key == "home":
                self.file_index = 0
                self.diff_top = 0
            elif key == "end":
                rows = self._visible_rows()

                if rows:
                    self.file_index = len(rows) - 1
                    self.diff_top = 0
            elif key == "enter":
                self._toggle_collapse()
            elif key == "space":
                self._toggle_row_selection()
            elif key in ("right", "l") and self.snapshot.files:
                self.focus = "diff"
        elif self.focus == "diff":
            if key in ("left", "h"):
                self.focus = "files"
            elif key in ("up", "k"):
                self.diff_top -= 1
            elif key in ("down", "j"):
                self.diff_top += 1
            elif key == "pageup":
                self.diff_top -= self._body_rows
            elif key == "pagedown":
                self.diff_top += self._body_rows
            elif key == "home":
                self.diff_top = 0
            elif key == "end":
                self.diff_top = 10**9

        return True


async def _load_view(workdir: str) -> tuple[GitSnapshot, list[GitCommit]]:
    """Load the current worktree snapshot and commit metadata"""
    snapshot = await asyncio.to_thread(load_snapshot, workdir=workdir)
    commits = await asyncio.to_thread(list_commits, workdir=snapshot.root)
    return snapshot, commits


async def _open_commit(
    shell,
    root: str,
    chosen: GitCommit,
    commits: list[GitCommit],
) -> GitAction | None:
    """Open one historical commit in the Git overlay"""
    files, diffs = await asyncio.to_thread(
        commit_changes,
        workdir=root,
        sha=chosen.sha,
    )
    snapshot = GitSnapshot(root=root, branch=chosen.short_sha, files=list(files))
    overlay = GitOverlay(
        snapshot=snapshot,
        commits=commits,
        diffs=diffs,
        commit=chosen,
    )
    return await shell.run_overlay(overlay=overlay)


async def git_interactive(workdir: str) -> None:
    """Run the interactive Git workflow"""
    shell = get_shell()
    notice = ""
    error = ""
    ran = False
    reopen: tuple[str, int] | None = None

    while True:
        try:
            snapshot, commits = await _load_view(workdir=workdir)
        except GitError as exc:
            if shell is None:
                Console().print(Text(str(exc), style="red"))
                return

            empty = GitSnapshot(root=workdir, branch="—", files=[])
            result = await shell.run_overlay(
                overlay=GitOverlay(
                    snapshot=empty,
                    commits=[],
                    error=str(exc),
                )
            )

            if result is None:
                return

            continue

        if shell is None:
            summary = Text(f"Git · {snapshot.branch}\n", style="bold")

            for file in snapshot.files:
                summary.append(f"{file.status} {file.path}  ")
                summary.append_text(Text.from_ansi(_stats_text(stats=file.stats)))
                summary.append("\n")

            if not snapshot.files:
                summary.append(tr(key="git.clean"))

            Console().print(summary)
            return

        if ran and not snapshot.files:
            for line in (notice, error):
                if line:
                    style = "green"

                    if line is error:
                        style = "red"

                    Console().print(Text(line, style=style))

            return

        overlay = GitOverlay(
            snapshot=snapshot,
            commits=commits,
            notice=notice,
            error=error,
        )

        if reopen is not None:
            overlay.mode, overlay.commit_index = reopen
            reopen = None

        action = await shell.run_overlay(overlay=overlay)
        notice = ""
        error = ""

        if action is None:
            return

        try:
            if action.name == "commit":
                if not action.files:
                    raise GitError(tr(key="git.error.no_files"))

                await asyncio.to_thread(
                    commit_files,
                    workdir=snapshot.root,
                    files=list(action.files),
                    message=action.message,
                )
            elif action.name == "stash":
                if not action.files:
                    raise GitError(tr(key="git.error.no_files"))

                await asyncio.to_thread(
                    stash_files,
                    workdir=snapshot.root,
                    files=list(action.files),
                )
            elif action.name == "show":
                chosen = next((item for item in commits if item.sha == action.sha), None)

                if chosen is None:
                    raise GitError(tr(key="git.error.commit_missing"))

                followup = await _open_commit(
                    shell=shell,
                    root=snapshot.root,
                    chosen=chosen,
                    commits=commits,
                )

                if isinstance(followup, GitAction) and followup.name == "reset_pick":
                    action = followup
                else:
                    reopen = ("commits", commits.index(chosen))
                    continue

            if action.name == "reset_pick":
                chosen = next((item for item in commits if item.sha == action.sha), None)

                if chosen is None:
                    raise GitError(tr(key="git.error.commit_missing"))

                picker = GitOverlay(snapshot=snapshot, commits=commits)
                picker.reset_sha = action.sha
                picker.reset_method = 0
                picker.mode = "reset_method"
                picked = await shell.run_overlay(overlay=picker)

                if not isinstance(picked, GitAction) or picked.name != "reset":
                    continue

                action = picked

            if action.name == "reset":
                chosen = next((item for item in commits if item.sha == action.sha), None)
                label = action.sha[:8]

                if chosen is not None:
                    label = chosen.short_sha

                approved = await confirm(
                    question=tr(key=f"git.reset_confirm.{action.reset_mode}", sha=label),
                    danger=True,
                )

                if not approved:
                    continue

                sha = await asyncio.to_thread(
                    reset_to_commit,
                    workdir=snapshot.root,
                    sha=action.sha,
                    mode=action.reset_mode,
                )
                notice = tr(key=f"git.done.reset.{action.reset_mode}", sha=sha)
        except GitError as exc:
            error = str(exc)
        else:
            ran = True
