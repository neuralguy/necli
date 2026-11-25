from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path

from rich.console import Console
from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text

from necli.core.models.git import GitCommit, GitError, GitFile, GitSnapshot, LineStats
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.git import GitRepository
from necli.interfaces.cli.ui.configuration.frame_cache import use_ui_frame_snapshot
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import ansi_style, t
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.overlays import (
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
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.syntax import EXT_LEXER_MAP, HtmlContextLexer, syntax_theme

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


def _highlight_code(code: str, lexer: str, *, diagnostics: DiagnosticSink) -> Text:
    """Highlight diff source while preserving embedded language context"""
    selected_lexer = lexer

    if lexer == "html":
        selected_lexer = HtmlContextLexer(stripnl=False, ensurenl=False)

    try:
        rendered = Syntax(
            code=code + "\n",
            lexer=selected_lexer,
            theme=syntax_theme(),
            line_numbers=False,
            padding=tuple(current_ui_settings().get(key="paddings.code")),
            background_color="default",
            word_wrap=False,
        ).highlight(code=code + "\n")

        if rendered.plain.endswith("\n"):
            rendered.right_crop(1)

        return rendered
    except Exception as exc:
        diagnostics.record(
            level="debug", event_name="cli.git.highlight_failed",
            message="Git syntax highlighting failed",
            values={"lexer": lexer, "error": str(exc), "error_type": type(exc).__name__},
        )
        return Text(code)


def _side_diff_cells(
    *,
    number: int | None,
    code: Text | None,
    kind: str,
    width: int,
    number_width: int,
    console: Console,
) -> list[Text]:
    """Wrap a numbered source line with blank gutters on continuation rows"""
    if number is None:
        return [Text(" " * width)]

    assert code is not None
    marker = " "
    style = ""
    background = ""

    if kind == "delete":
        marker = "-"
        style = t(role="diff_del_fg")
        background = f"on {t(role='diff_del_bg')}"
    elif kind == "add":
        marker = "+"
        style = t(role="diff_add_fg")
        background = f"on {t(role='diff_add_bg')}"

    prefix = Text(f"{number:>{number_width}} ", style=t(role="dim_text"))
    prefix.append(text=f"{marker} ", style=style)
    body_width = max(1, width - prefix.cell_len)
    rows = []

    for part in code.copy().wrap(console=console, width=body_width, overflow="fold", no_wrap=False):
        part.pad_right(count=body_width - part.cell_len)
        row = prefix + part

        if background:
            row.stylize(style=background)

        rows.append(row)
        prefix = Text(" " * prefix.cell_len)

    return rows


def _render_diff(raw: str, path: str, bridge: RichBridge, width: int, *, diagnostics: DiagnosticSink) -> list[str]:
    """Render a unified diff using the configured layout and available width"""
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
    highlighted: dict[tuple[int, str], Text] = {}
    console = Console(width=width)

    for side, excluded in (("old", "add"), ("new", "delete")):
        source = [
            (index, content)
            for index, (content, _, _, kind) in enumerate(numbered)
            if kind not in {"hunk", "meta", excluded}
        ]
        rendered = _highlight_code(
            code="\n".join(content for _, content in source),
            lexer=lexer,
            diagnostics=diagnostics,
        ).split(separator="\n", allow_blank=True)

        for (index, _), line in zip(source, rendered, strict=False):
            highlighted[index, side] = line

    pairs: list[tuple[int | None, int | None]] = []
    side_by_side = current_ui_settings().get(key="diff.mode") == "side_by_side" and width >= 72
    index = 0

    while index < len(numbered):
        if side_by_side and numbered[index][3] in ("delete", "add"):
            deleted = []
            added = []

            while index < len(numbered) and numbered[index][3] == "delete":
                deleted.append(index)
                index += 1

            while index < len(numbered) and numbered[index][3] == "add":
                added.append(index)
                index += 1

            for offset in range(max(len(deleted), len(added))):
                old_index = None
                new_index = None

                if offset < len(deleted):
                    old_index = deleted[offset]

                if offset < len(added):
                    new_index = added[offset]

                pairs.append((old_index, new_index))
        else:
            pairs.append((index, index))
            index += 1

    for old_index, new_index in pairs:
        index = old_index

        if index is None:
            index = new_index

        assert index is not None
        content, old_number, new_number, kind = numbered[index]

        if side_by_side and kind in ("context", "delete", "add"):
            separator = str(current_ui_settings().get(key="symbols.diff_separator"))
            left_width = (width - cell_width(s=separator)) // 2
            right_width = width - cell_width(s=separator) - left_width
            left = [Text(" " * left_width)]
            right = [Text(" " * right_width)]

            if old_index is not None:
                left = _side_diff_cells(
                    number=numbered[old_index][1], code=highlighted.get((old_index, "old")),
                    kind=numbered[old_index][3], width=left_width,
                    number_width=number_width, console=console,
                )

            if new_index is not None:
                right = _side_diff_cells(
                    number=numbered[new_index][2], code=highlighted.get((new_index, "new")),
                    kind=numbered[new_index][3], width=right_width,
                    number_width=number_width, console=console,
                )

            for row_index in range(max(len(left), len(right))):
                row = Text(" " * left_width)

                if row_index < len(left):
                    row = left[row_index].copy()

                row.append(text=separator, style=t(role="dim_text"))

                if row_index < len(right):
                    row.append_text(text=right[row_index])

                row.no_wrap = True
                output.append(bridge.to_ansi(renderable=row, width=max(8, width + 1)).rstrip("\n"))

            continue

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
            body = Text(content, style=f"{current_ui_settings().get(key='styles.strong')} {t(role='warning')}")
        elif kind == "meta":
            role = "info"

            if content.startswith(("Binary files", "new file mode")):
                role = "diff_meta"

            body = Text(content, style=t(role=role))
        else:
            marker = " "
            marker_role = "dim_alt"

            if kind == "add":
                marker = "+"
                marker_role = "diff_add_fg"
            elif kind == "delete":
                marker = "-"
                marker_role = "diff_del_fg"

            body = Text(f"{marker} ", style=f"{current_ui_settings().get(key='styles.strong')} {t(role=marker_role)}")
            side = "new"

            if kind == "delete":
                side = "old"

            body.append_text(highlighted[index, side])

        body_width = max(1, width - gutter.cell_len)
        wrapped = body.wrap(console=console, width=body_width, overflow="fold", no_wrap=False)

        if kind in ("add", "delete"):
            background_role = "diff_del_bg"

            if kind == "add":
                background_role = "diff_add_bg"

            bg_color = t(role=background_role)

            for part in wrapped:
                part.pad_right(count=body_width - part.cell_len)
                part.stylize(style=f"on {bg_color}")

        for part in wrapped:
            row = gutter + part
            row.no_wrap = True
            output.append(bridge.to_ansi(renderable=row, width=max(8, width + 1)).rstrip("\n"))
            gutter = Text(" " * gutter.cell_len)

    return output


class GitOverlay(Overlay):
    """Present worktree, diff, commit, and reset interactions"""

    hint_margin_rows = 1
    expand_height = True
    restore_input_to_bottom = True

    def __init__(
        self,
        snapshot: GitSnapshot,
        commits: list[GitCommit],
        *,
        git: GitRepository,
        diagnostics: DiagnosticSink,
        diffs: dict[str, str] | None = None,
        notice: str = "",
        error: str = "",
        commit: GitCommit | None = None,
    ) -> None:
        """Initialize the Git overlay state"""
        super().__init__()
        self.git = git
        self.diagnostics = diagnostics
        self.snapshot = snapshot
        self.diffs = diffs
        self.commits = commits
        self.commit = commit
        self.notice = notice
        self.error = error
        self.action = 0
        self.focus = "files"
        self.tree_visible = True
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
        self._diff_cache: dict[tuple[str, int, int], list[str]] = {}
        self._diff_task: asyncio.Task[None] | None = None
        self._action_task: asyncio.Task[None] | None = None
        self._diff_request: tuple[str, int, int] | None = None
        self._diff_revision = 0
        self._rows_cache: list[_TreeNode] | None = None
        self._rows_collapsed: frozenset[str] | None = None
        self._selection_revision = 0
        self._selected_stats_revision = -1
        self._selected_stats_value = LineStats()
        self._checked_counts_revision = -1
        self._checked_counts: dict[str, int] = {}
        self._diff_pages: dict[str, str] = {}
        self._diff_complete: set[str] = set()
        # Everything except the editable commit-message row is stable while typing.
        self._static_frame: tuple[tuple, list[str], list[str]] | None = None

    def _selected_files(self) -> list[GitFile]:
        """Return files selected for the active Git action"""
        return [file for file in self.snapshot.files if file.path in self.selected_paths]

    def _selected_stats(self) -> LineStats:
        """Aggregate line statistics for selected files"""
        if self._selected_stats_revision != self._selection_revision:
            stats = LineStats()
            for file in self.snapshot.files:
                if file.path in self.selected_paths:
                    stats += file.stats
            self._selected_stats_value = stats
            self._selected_stats_revision = self._selection_revision
        return self._selected_stats_value

    def _header(self, width: int) -> str:
        """Render the main Git overlay header"""
        counts = _ratio_text(selected=self._selected_stats(), total=self.snapshot.total)
        tabs = []

        for index, action in enumerate(_ACTIONS):
            label = tr(key=f"git.action.{action}")

            if index == self.action:
                prefix = role_bg(role="bg_select")

                if self.focus == "header":
                    prefix += ansi_style(name="strong") + role_fg(role="accent")
                else:
                    prefix += ansi_style(name="strong")

                tabs.append(f"{prefix} {label} {RESET}")
            else:
                tabs.append(f"{ansi_style(name='secondary')} {label} {RESET}")

        if self.commit is not None:
            return self._commit_header(width=width, counts=counts)

        title = paint(text=f"Git{current_ui_settings().get(key='symbols.separator')}{self.snapshot.branch}", role="accent", bold=True)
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
        collapsed = frozenset(self.collapsed)
        if self._rows_cache is not None and collapsed == self._rows_collapsed:
            return self._rows_cache
        rows: list[_TreeNode] = []

        def walk(nodes: list[_TreeNode]) -> None:
            """Append visible nodes recursively"""

            for node in nodes:
                rows.append(node)

                if node.is_dir and node.path not in self.collapsed:
                    walk(nodes=node.children)

        walk(nodes=self._roots)
        self._rows_collapsed = collapsed
        self._rows_cache = rows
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
            body = selected_bg + ansi_style(name="strong") + body
            body += " " * max(0, width - cell_width(s=body)) + RESET

        return clip(s=body, width=width)

    def _is_current(self, node: _TreeNode) -> bool:
        """Return whether a node is the active file selection"""
        return self.focus == "files" and self._current_node() is node

    def _dir_checkbox(self, node: _TreeNode) -> str:
        """Render directory selection state"""
        if self._checked_counts_revision != self._selection_revision:
            counts: dict[str, int] = {}
            for file in self.snapshot.files:
                if file.path not in self.selected_paths:
                    continue
                parent = file.path.rpartition("/")[0]
                while parent:
                    counts[parent] = counts.get(parent, 0) + 1
                    parent = parent.rpartition("/")[0]
            self._checked_counts = counts
            self._checked_counts_revision = self._selection_revision
        chosen = self._checked_counts.get(node.path, 0)

        if chosen == 0:
            return paint(text=current_ui_settings().get(key="menu_icons.disabled"), role="dim_alt", dim=True)

        if chosen == len(node.paths):
            return paint(text=current_ui_settings().get(key="menu_icons.enabled"), role="success")

        return paint(text=current_ui_settings().get(key="menu_icons.partial"), role="warning")

    def _dir_line(self, node: _TreeNode, depth: int, width: int) -> str:
        """Render one directory row"""
        current = self._is_current(node=node)
        cursor = " "
        checkbox = ""
        arrow_role = "dim_alt"
        arrow_symbol = current_ui_settings().get(key="menu_icons.collapsed")
        gap = "  "

        if current:
            cursor = paint(text=current_ui_settings().get(key="menu_icons.cursor"), role="accent", bold=True)

        if self.commit is None:
            checkbox = self._dir_checkbox(node=node)

        if node.path not in self.collapsed:
            arrow_role = "accent"
            arrow_symbol = current_ui_settings().get(key="menu_icons.expanded")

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
            cursor = paint(text=current_ui_settings().get(key="menu_icons.cursor"), role="accent", bold=True)

        if self.commit is None:
            checkbox = paint(text=current_ui_settings().get(key="menu_icons.disabled"), role="dim_alt", dim=True)

            if checked:
                checkbox = paint(text=current_ui_settings().get(key="menu_icons.enabled"), role="success")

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

    def _diff_key(self, path: str, width: int) -> tuple[str, int, int]:
        """Include appearance changes when reusing highlighted diff rows."""
        settings = current_ui_settings()
        revision = getattr(settings, "appearance_revision", None)
        theme = revision() if callable(revision) else id(settings)
        return path, width, theme

    def _remember_diff(self, key: tuple[str, int, int], lines: list[str]) -> None:
        self._diff_cache[key] = lines
        # Highlighted diff rows are large; retain only the most recent views.
        while len(self._diff_cache) > 12:
            del self._diff_cache[next(iter(self._diff_cache))]

    def _record_diff_page(self, *, file: GitFile, page: str) -> None:
        """Append one page and invalidate only this file's formatted rows."""
        if len(page.splitlines()) < 500:
            self._diff_complete.add(file.path)
        if page:
            self._diff_pages[file.path] = self._diff_pages.get(file.path, "") + page
            for key in tuple(self._diff_cache):
                if key[0] == file.path:
                    del self._diff_cache[key]

    def _load_diff_page(self, file: GitFile) -> None:
        """Synchronous fallback when no event loop owns the overlay."""
        if file.path in self._diff_complete:
            return
        raw = self._diff_pages.get(file.path, "")
        page = self.git.file_diff(
            workdir=self.snapshot.root, file=file, offset=len(raw.splitlines())
        )
        self._record_diff_page(file=file, page=page)

    def _schedule_diff(self, *, file: GitFile, width: int, more: bool = False) -> bool:
        """Fetch and highlight off the terminal event loop, discarding stale views."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False

        key = self._diff_key(path=file.path, width=width)
        if self._diff_task is not None and not self._diff_task.done():
            if self._diff_request == key:
                return True
            self._diff_task.cancel()

        raw = self.diffs.get(file.path, "") if self.diffs is not None else self._diff_pages.get(file.path, "")
        need_page = self.diffs is None and file.path not in self._diff_complete and (not raw or more)

        async def prepare() -> None:
            try:
                if need_page:
                    page = await asyncio.to_thread(
                        self.git.file_diff,
                        workdir=self.snapshot.root,
                        file=file,
                        offset=len(raw.splitlines()),
                    )
                    self._record_diff_page(file=file, page=page)
                latest = self.diffs.get(file.path, "") if self.diffs is not None else self._diff_pages.get(file.path, "")
                if latest:
                    formatted = await asyncio.to_thread(
                        _render_diff,
                        raw=latest,
                        path=file.path,
                        bridge=self._bridge,
                        width=width,
                        diagnostics=self.diagnostics,
                    )
                    self._remember_diff(key=key, lines=formatted)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error = str(exc)
                self._diff_complete.add(file.path)
                self.diagnostics.record(
                    level="debug",
                    event_name="cli.git.diff_preview_failed",
                    message="Git diff preview failed",
                    values={"path": file.path, "error": str(exc), "error_type": type(exc).__name__},
                )
            finally:
                if self._diff_task is asyncio.current_task():
                    self._diff_task = None
                    self._diff_request = None
                    self._diff_revision += 1
                    self.invalidate()

        self._diff_request = key
        self._diff_task = loop.create_task(prepare(), name="git-diff-preview")
        return True

    def _diff_lines(self, width: int) -> list[str]:
        """Reuse the selected diff, scheduling its expensive preparation off-thread."""
        if not self.snapshot.files:
            return [paint(text=tr(key="git.clean"), role="success")]

        file = self._row_file(node=self._current_node())
        if file is None:
            return [paint(text=tr(key="git.diff_empty"), role="dim_alt", dim=True)]

        key = self._diff_key(path=file.path, width=width)
        cached = self._diff_cache.get(key)
        if cached is not None:
            return cached

        raw = self.diffs.get(file.path, "") if self.diffs is not None else self._diff_pages.get(file.path, "")
        if not raw and (self.diffs is not None or file.path in self._diff_complete):
            return [paint(text=tr(key="git.diff_empty"), role="dim_alt", dim=True)]
        if self._schedule_diff(file=file, width=width):
            return [paint(text=tr(key="git.diff_loading"), role="dim_alt", dim=True)]

        if not raw and self.diffs is None:
            self._load_diff_page(file=file)
            raw = self._diff_pages.get(file.path, "")
        if not raw:
            return [paint(text=tr(key="git.diff_empty"), role="dim_alt", dim=True)]
        formatted = _render_diff(
            raw=raw, path=file.path, bridge=self._bridge, width=width, diagnostics=self.diagnostics
        )
        self._remember_diff(key=key, lines=formatted)
        return formatted

    def _request_more_diff(self, *, file: GitFile, width: int, rows: list[str]) -> list[str]:
        """Load the next page only when near the bottom and not already complete."""
        if (
            self.diffs is not None
            or file.path in self._diff_complete
            or self.diff_top + self._body_rows < len(rows)
        ):
            return rows
        if self._schedule_diff(file=file, width=width, more=True):
            return rows
        self._load_diff_page(file=file)
        return self._diff_lines(width=width)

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

        if not self.tree_visible or (not wide and self.focus == "diff"):
            diff = self._diff_lines(width=max(1, width - 2))
            file = self._row_file(node=self._current_node())

            if file is not None:
                diff = self._request_more_diff(file=file, width=max(1, width - 2), rows=diff)

            top = 0
            if file is not None and self._diff_key(path=file.path, width=max(1, width - 2)) in self._diff_cache:
                max_top = max(0, len(diff) - self._body_rows)
                self.diff_top = max(0, min(self.diff_top, max_top))
                top = self.diff_top
            return [
                clip(s=line, width=width - 2)
                for line in diff[top : top + self._body_rows]
            ]

        file_width = width - 2

        if wide:
            file_width = max(30, min(46, width * 2 // 5))

        right_width = max(1, width - file_width - 3)
        file_budget = self._body_rows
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

        if not wide or not rows:
            return file_rows[: self._body_rows]

        diff = self._diff_lines(width=right_width)
        file = self._row_file(node=self._current_node())

        if file is not None:
            diff = self._request_more_diff(file=file, width=right_width, rows=diff)

        top = 0
        if file is not None and self._diff_key(path=file.path, width=right_width) in self._diff_cache:
            max_top = max(0, len(diff) - self._body_rows)
            self.diff_top = max(0, min(self.diff_top, max_top))
            top = self.diff_top
        diff_rows = diff[top : top + self._body_rows]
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

            if selected:
                prefix = f" {current_ui_settings().get(key='menu_icons.cursor')} "

            line = Text(text=prefix)
            line.append(text=commit.short_sha, style=Style(color=t(role="warning"), bold=True))
            line.append(text="  ")
            line.append(
                text=commit.date,
                style=Style(color=t(role="dim_alt"), dim=not selected),
            )

            if commit.author:
                line.append(text="  ")
                line.append(
                    text=_safe_terminal(text=commit.author),
                    style=Style(color=t(role="info")),
                )

            line.append(text="  " + _safe_terminal(text=commit.subject).replace("\n", " "))
            line.truncate(max_width=max(0, width - 1), overflow="ellipsis")

            if selected:
                line.pad_right(count=max(0, width - 1 - line.cell_len))
                line.stylize_before(style=Style(bgcolor=t(role="bg_select"), bold=True))

            output.append(self._bridge.to_ansi(renderable=line, width=width))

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
                cursor = paint(text=current_ui_settings().get(key="menu_icons.cursor"), role="accent", bold=True)

            line = (
                f" {cursor} "
                + paint(text=tr(key=f"git.reset.{method}.title"), role=role, bold=True)
                + "  "
                + tr(key=f"git.reset.{method}.description")
            )

            if selected:
                selected_bg = role_bg(role="bg_select")
                line = line.replace(RESET, RESET + selected_bg)
                line = selected_bg + ansi_style(name="strong") + line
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
        """Render with per-frame memoized appearance lookups."""
        with use_ui_frame_snapshot():
            return self._render_frame(width=width)

    def _static_frame_key(self, *, width: int, budget: int, message_visible: bool) -> tuple:
        """Identify the Git chrome independently of message text and caret."""
        settings = current_ui_settings()
        owner = getattr(settings, "source", settings)
        revision = getattr(owner, "appearance_revision", None)
        appearance = revision() if callable(revision) else None
        return (
            width,
            budget,
            id(owner),
            appearance,
            message_visible,
            self.mode,
            self.focus,
            self.action,
            self.file_index,
            self._selection_revision,
            self.tree_visible,
            self.diff_top,
            self.commit_index,
            self.reset_method,
            self.reset_sha,
            self.commit.sha if self.commit is not None else "",
            frozenset(self.collapsed),
            self.notice,
            self.error,
            self._diff_revision,
        )

    def _render_frame(self, width: int) -> str:
        """Rebuild only the editable input row on each commit-message edit."""
        budget = self.shell.overlay_budget() if self.shell is not None else 20
        message = self.text
        message_visible = self.focus == "message" or bool(message)
        key = self._static_frame_key(width=width, budget=budget, message_visible=message_visible)
        cached = self._static_frame

        if cached is None or cached[0] != key:
            before = [self._header(width=width)]
            if message_visible:
                before.extend(title_lines(title=tr(key="git.commit_message"), width=width))

            after = [""]
            content_budget = budget - 2 if message_visible else budget
            if self.mode == "commits":
                after.extend(self._commits_body(width=width, budget=content_budget))
            elif self.mode == "reset_method":
                after.extend(self._reset_method_body(width=width))
            else:
                after.extend(self._main_body(width=width, budget=content_budget))

            if self.error:
                after.append("  " + paint(text=_safe_terminal(text=self.error), role="error", bold=True))
            elif self.notice:
                after.append("  " + paint(text=_safe_terminal(text=self.notice), role="success", bold=True))

            # _main_body may clamp selection/scroll position during rendering.
            key = self._static_frame_key(width=width, budget=budget, message_visible=message_visible)
            self._static_frame = (key, before, after)
        else:
            _, before, after = cached

        output = before.copy()
        if message_visible:
            cursor = len(message)
            if self.shell is not None:
                cursor = self.shell.overlay_buffer.cursor_position
            output.append(
                input_line(
                    value=message,
                    width=width,
                    cursor=cursor,
                    icon=current_ui_settings().get(key="menu_icons.cursor"),
                    focused=self.focus == "message",
                )
            )
        output.extend(after)
        return "\n".join(output[:budget])

    def hint(self) -> str:
        """Render keyboard hints for the active Git overlay mode"""

        if self.commit is not None:
            if self.focus == "diff":
                return key_hints(
                    ("↑↓/pg", tr(key="git.hint.scroll")),
                    ("ctrl+b", tr(key="git.hint.tree")),
                    ("esc", tr(key="git.hint.back")),
                )

            return key_hints(
                ("↑↓", tr(key="git.hint.file")),
                ("space", tr(key="git.hint.expand")),
                ("→", tr(key="git.hint.diff")),
                ("ctrl+b", tr(key="git.hint.tree")),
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
                ("ctrl+b", tr(key="git.hint.tree")),
                ("tab", tr(key="git.hint.review")),
                ("esc", tr(key="git.hint.cancel_message")),
            )

        if self.focus == "diff":
            return key_hints(
                ("↑↓/pg", tr(key="git.hint.scroll")),
                ("ctrl+b", tr(key="git.hint.tree")),
                ("tab", tr(key="git.hint.header")),
                ("esc", tr(key="git.hint.close")),
            )

        if self.focus == "header":
            return key_hints(
                ("←→", tr(key="git.hint.action")),
                ("enter", tr(key="git.hint.run")),
                ("ctrl+b", tr(key="git.hint.tree")),
                ("tab", tr(key="git.hint.files")),
                ("esc", tr(key="git.hint.close")),
            )

        return key_hints(
            ("↑↓", tr(key="git.hint.file")),
            ("enter", tr(key="git.hint.toggle")),
            ("space", tr(key="git.hint.expand")),
            ("ctrl+b", tr(key="git.hint.tree")),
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
            self.tree_visible,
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
            self._diff_revision,
        )

    async def _apply_worktree_action(self, *, action: GitAction) -> None:
        """Apply a worktree action and refresh the attached screen without closing it"""
        try:
            if not action.files:
                raise GitError(tr(key="git.error.no_files"))

            if action.name == "commit":
                await asyncio.to_thread(
                    self.git.commit_files,
                    workdir=self.snapshot.root,
                    files=list(action.files),
                    message=action.message,
                )
            else:
                await asyncio.to_thread(
                    self.git.stash_files,
                    workdir=self.snapshot.root,
                    files=list(action.files),
                )

            snapshot, commits = await _load_view(workdir=self.snapshot.root, git=self.git)

            if self._diff_task is not None and not self._diff_task.done():
                self._diff_task.cancel()

            self._diff_task = None
            self._diff_request = None
            self.snapshot = snapshot
            self.commits = commits
            self._roots = _build_tree(files=list(snapshot.files))
            self.selected_paths = {file.path for file in snapshot.files}
            self.collapsed.clear()
            self.file_index = 0
            self.diff_top = 0
            self._rows_cache = None
            self._rows_collapsed = None
            self._selection_revision += 1
            self._diff_cache.clear()
            self._diff_pages.clear()
            self._diff_complete.clear()
            self._diff_revision += 1
            self._static_frame = None
            self.focus = "files"
            self.wants_text = False
            self.text = ""
            self.notice = ""
            self.error = ""
        except GitError as exc:
            self.error = str(exc)
        except Exception as exc:
            if self.future is not None and not self.future.done():
                self.future.set_exception(exc)
            else:
                raise
        finally:
            self._action_task = None
            self.invalidate()

    def finish(self, result) -> None:
        """Keep worktree actions on screen and discard previews when leaving"""
        if self._action_task is not None:
            return

        if isinstance(result, GitAction) and result.name in ("commit", "stash"):
            self.error = ""
            self._action_task = asyncio.get_running_loop().create_task(
                coro=self._apply_worktree_action(action=result), name="git-worktree-action"
            )
            return

        if self._diff_task is not None and not self._diff_task.done():
            self._diff_task.cancel()

        super().finish(result)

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
            self._selection_revision += 1
            return

        assert node.file is not None
        path = node.file.path

        if path in self.selected_paths:
            self.selected_paths.remove(path)
        else:
            self.selected_paths.add(path)
        self._selection_revision += 1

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

        if self._action_task is not None:
            return True

        if key == "c-b" and self.mode == "main":
            self.tree_visible = not self.tree_visible

            if self.focus in ("files", "diff"):
                if self.tree_visible:
                    self.focus = "files"
                else:
                    self.focus = "diff"

            return True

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
                if self.tree_visible:
                    self.focus = "files"
                else:
                    self.focus = "diff"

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
            elif key in ("left", "h") and self.focus == "diff" and self.tree_visible:
                self.focus = "files"
                self.diff_top = 0
            elif key in ("right", "l") and self.focus == "files" and self.snapshot.files:
                self.focus = "diff"
            elif key == "tab":
                if self.focus == "files" or not self.tree_visible:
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
                elif key == "space":
                    self._toggle_collapse()

            return True

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key == "tab":
            if self.focus == "header":
                if self.tree_visible:
                    self.focus = "files"
                else:
                    self.focus = "diff"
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
                self._toggle_row_selection()
            elif key == "space":
                self._toggle_collapse()
            elif key in ("right", "l") and self.snapshot.files:
                self.focus = "diff"
        elif self.focus == "diff":
            if key in ("left", "h") and self.tree_visible:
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


async def _load_view(*, workdir: str, git: GitRepository) -> tuple[GitSnapshot, list[GitCommit]]:
    """Load the current worktree snapshot and commit metadata"""
    snapshot = await asyncio.to_thread(git.load_snapshot, workdir=workdir)
    commits = await asyncio.to_thread(git.list_commits, workdir=snapshot.root)
    return snapshot, commits


async def _open_commit(
    *,
    shell: Shell,
    git: GitRepository,
    diagnostics: DiagnosticSink,
    root: str,
    chosen: GitCommit,
    commits: list[GitCommit],
) -> GitAction | None:
    """Open one historical commit in the Git overlay"""
    files, diffs = await asyncio.to_thread(
        git.commit_changes,
        workdir=root,
        sha=chosen.sha,
    )
    snapshot = GitSnapshot(root=root, branch=chosen.short_sha, files=list(files))
    overlay = GitOverlay(
        snapshot=snapshot,
        commits=commits,
        diffs=diffs,
        commit=chosen,
        git=git, diagnostics=diagnostics,
    )
    return await shell.run_overlay(overlay=overlay)


async def git_interactive(*, workdir: str, git: GitRepository, shell: Shell | None, diagnostics: DiagnosticSink) -> None:
    """Run the interactive Git workflow"""
    notice = ""
    error = ""
    reopen: tuple[str, int] | None = None

    while True:
        try:
            snapshot, commits = await _load_view(workdir=workdir, git=git)
        except GitError as exc:
            if shell is None:
                Console().print(Text(str(exc), style=t(role="error")))
                return

            empty = GitSnapshot(root=workdir, branch="—", files=[])
            result = await shell.run_overlay(
                overlay=GitOverlay(
                    snapshot=empty,
                    commits=[],
                    git=git, diagnostics=diagnostics,
                    error=str(exc),
                )
            )

            if result is None:
                return

            continue

        if shell is None:
            summary = Text(f"Git{current_ui_settings().get(key='symbols.separator')}{snapshot.branch}\n", style=current_ui_settings().get(key="styles.strong"))

            for file in snapshot.files:
                summary.append(f"{file.status} {file.path}  ")
                summary.append_text(Text.from_ansi(_stats_text(stats=file.stats)))
                summary.append("\n")

            if not snapshot.files:
                summary.append(tr(key="git.clean"))

            Console().print(summary)
            return

        overlay = GitOverlay(
            snapshot=snapshot,
            commits=commits,
            git=git, diagnostics=diagnostics,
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
            snapshot = overlay.snapshot
            commits = overlay.commits

            if action.name == "show":
                chosen = next((item for item in commits if item.sha == action.sha), None)

                if chosen is None:
                    raise GitError(tr(key="git.error.commit_missing"))

                followup = await _open_commit(
                    shell=shell,
                    git=git, diagnostics=diagnostics,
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

                picker = GitOverlay(snapshot=snapshot, commits=commits, git=git, diagnostics=diagnostics)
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
                    danger=True, shell=shell, ui=shell.ui,
                )

                if not approved:
                    continue

                sha = await asyncio.to_thread(
                    git.reset_to_commit,
                    workdir=snapshot.root,
                    sha=action.sha,
                    mode=action.reset_mode,
                )
                notice = tr(key=f"git.done.reset.{action.reset_mode}", sha=sha)
        except GitError as exc:
            error = str(exc)
