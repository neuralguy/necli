from __future__ import annotations

import asyncio
import textwrap
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell

from rich.text import Text

from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.configuration.themes import ansi_style
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.menu import (
    Palette,
    cell,
    columns,
    overlay_rows,
    row_avail,
    search_line,
)
from necli.interfaces.cli.ui.overlays import RESET, cell_width, clip, fg, more_note, scroll_window


def facts_line(*parts: str, ui: UiDependencies) -> str:
    """Join non-empty fact fragments with the configured separator"""
    return ui.settings.get(key="symbols.separator").join(p for p in parts if p)


async def with_spinner(
    label: str,
    fn,
    *args,
    shell: Shell,
    ui: UiDependencies,
):
    """Run a blocking callable in a worker thread while showing menu progress"""

    def frame() -> Text:
        """Render the current spinner frame"""
        frames = ui.settings.get(key="spinner.frames")
        i = int(time.monotonic() * 10) % len(frames)
        return Text(
            f"  {frames[i]} {label}",
            style=overlays.t(role="info", settings=ui.settings),
        )

    shell.set_dynamic(key="menu-wait", renderable=frame)

    try:
        return await asyncio.to_thread(fn, *args)
    finally:
        shell.clear_dynamic(key="menu-wait")


async def confirm_delete(question: str, *, shell: Shell, ui: UiDependencies) -> bool:
    """Request destructive-action confirmation with shared labels"""
    return await overlays.confirm(
        question=question,
        yes_label=ui.localization.t(key="common.yes_delete"),
        no_label=ui.localization.t(key="common.cancel"),
        danger=True,
        shell=shell,
        ui=ui,
    )


class CardMenu(overlays.SelectOverlay):
    """Extend the selectable overlay with card metadata, filtering, columns, and optional multi-selection"""

    wants_text = True

    def __init__(
        self,
        items: list[dict],
        *,
        shell: Shell,
        ui: UiDependencies,
        title: str = "",
        status: str = "",
        status_style: str = "muted",
        facts: Sequence[str] = (),
        facts_style: str | None = None,
        current: int = 0,
        hint_text: str | None = None,
        footer_fn: Callable[[int], str] | None = None,
        allow_back: bool = False,
        expand: bool = False,
        multi: bool = False,
        checked: set[int] | None = None,
        split_focus: bool = False,
        wrap_facts: bool = False,
        preview_fn: Callable[[int, int], str] | None = None,
        background_fn: Callable[[int], str] | None = None,
        on_key: Callable[[str, int, CardMenu], bool] | None = None,
        catalog: bool = False,
        catalog_padding: int = 0,
        column_headers: Sequence[str] = (),
        full_width: bool = False,
        framed: bool = False,
    ) -> None:
        """Initialize menu content, display metadata, filtering state, and selection state"""
        self.shell = shell
        self.ui = ui
        self._all_items = list(items)
        # Search strings are immutable until the menu is rebuilt, so computing
        # them on every keystroke serves no purpose.
        self._search_values = [self._haystack(item=item) for item in self._all_items]
        self._visible_indices = list(range(len(items)))
        super().__init__(
            list(items), current=current, title="", allow_back=allow_back, ui=ui
        )
        self.card_title = title
        self.status = status
        self.status_style = status_style
        self.facts = list(facts)
        self.facts_style = facts_style
        self.hint_text = hint_text
        self.footer_fn = footer_fn
        self.framed = framed
        self.catalog = catalog
        self.catalog_padding = catalog_padding
        self.column_headers = column_headers
        self.full_width = full_width
        self.expand_height = expand or catalog
        self.restore_input_to_bottom = catalog
        self.multi = multi
        self.checked: set[int] = set(checked or ())
        self.split_focus = split_focus
        self.wrap_facts = wrap_facts
        self.preview_fn = preview_fn
        self.hint_margin_rows = int(preview_fn is not None)
        self.background_fn = background_fn
        self.on_key = on_key
        self._mutation = 0
        self.search_focused = False
        self.wants_text = not split_focus
        self._widths: dict[int, tuple] = {}
        self._selectable_prefix: list[int] = []
        self._refresh_selectable_prefix()
        self._show_search = (
            catalog
            or split_focus
            or sum(not self._is_original_skipped(item=item) for item in self._all_items)
            >= 10
        )

    def _refresh_selectable_prefix(self) -> None:
        """Build a selection rank index once per filtering change."""
        prefix = [0]
        for index in range(len(self.items)):
            prefix.append(prefix[-1] + (not self._is_skipped(index)))
        self._selectable_prefix = prefix

    def background_color(self) -> str | None:
        """Resolve the highlighted item's temporary terminal background"""
        if self.background_fn is None or not self.items:
            return None

        return self.background_fn(self._original_index())

    def hint(self) -> str:
        """Return the keyboard hint for the current menu mode"""
        separator = self.ui.settings.get(key="symbols.separator")
        translate = self.ui.localization.t

        if self.split_focus:
            if self.search_focused:
                target = translate(key="menu.card_tab_models")
            else:
                target = translate(key="menu.card_tab_search")

            search = f"{target}{separator}"
        else:
            if self._show_search or self.text:
                search = f"{translate(key='menu.card_search')}{separator}"
            else:
                search = ""

        if self.hint_text is not None:
            return self.hint_text

        if self.multi:
            suffix = ""

            if not self.allow_back:
                suffix = f"{separator}{translate(key='menu.card_cancel')}"

            return f"{search}{translate(key='menu.card_select')}{separator}{translate(key='menu.card_toggle')}{separator}{translate(key='menu.card_confirm')}{suffix}"

        return f"{search}{translate(key='menu.card_select')}{separator}{translate(key='menu.card_confirm')}{separator}{translate(key='menu.card_cancel')}"

    def version(self) -> tuple:
        """Return the render-cache key for the current interactive state"""
        return (
            self.selected,
            len(self.items),
            frozenset(self.checked),
            self.text,
            self.search_focused,
            self._mutation,
        )

    def invalidate_layout(self) -> None:
        """Drop cached row widths after mutating item labels in place"""
        self._mutation += 1
        self._widths.clear()

    def _original_index(self, visible_index: int | None = None) -> int:
        """Map a visible filtered index to the original item index"""

        if visible_index is None:
            pos = self.selected
        else:
            pos = visible_index

        if 0 <= pos < len(self._visible_indices):
            return self._visible_indices[pos]

        return 0

    @staticmethod
    def _haystack(item: dict) -> str:
        """Build searchable text from one menu item"""
        values = [
            item.get("label", ""),
            item.get("hint", ""),
            item.get("badge", ""),
            item.get("search", ""),
            item.get("haystack", ""),
            *(item.get("cols", ()) or ()),
        ]
        return " ".join(str(value) for value in values if value).casefold()

    def on_text_changed(self, text: str) -> None:
        """Apply text filtering to the menu items"""
        tokens = text.casefold().split()

        if not tokens:
            indices = list(range(len(self._all_items)))
        else:
            indices = [
                index
                for index, item in enumerate(self._all_items)
                if not self._is_original_skipped(item=item)
                and all(token in self._search_values[index] for token in tokens)
            ]

        self._visible_indices = indices
        self.items = [self._all_items[index] for index in indices]
        self.selected = 0
        self._widths.clear()
        self._refresh_selectable_prefix()

    @staticmethod
    def _is_original_skipped(item: dict) -> bool:
        """Report whether an original item is not selectable"""
        return (
            bool(item.get("separator"))
            or bool(item.get("skip"))
            or overlays.is_divider(str(item.get("label", "")))
        )

    def handle_key(self, key: str, event) -> bool:
        """Handle filtering, selection, navigation, and multi-select keys"""

        if self.on_key is not None and self.on_key(key, self._original_index(), self):
            return True

        if self.split_focus and key == "tab":
            self.search_focused = not self.search_focused
            self.wants_text = self.search_focused
            return True

        if self.split_focus and self.search_focused and key in ("space", " "):
            if self.shell is not None:
                self.shell.overlay_buffer.insert_text(" ")

            return True

        if self.multi and key in ("space", " "):
            if not self.split_focus and self.text and self.shell is not None and not any("checkable" in item for item in self._all_items):
                self.shell.overlay_buffer.insert_text(" ")
                return True

            if self.items and not self._is_skipped(self.selected) and self.items[self.selected].get("checkable", True):
                original = self._original_index()

                if original in self.checked:
                    self.checked.discard(original)
                else:
                    self.checked.add(original)

            return True

        if not self.multi and key in ("space", " "):
            if self.shell is not None:
                self.shell.overlay_buffer.insert_text(" ")

            return True

        if key == "enter":
            if self.items and not self._is_skipped(self.selected):
                self.finish(self._original_index())

            return True

        if key == "escape" and self.text:
            self.text = ""
            return True

        if key == "left" and self.allow_back:
            self.finish(-(self._original_index() + 2))
            return True

        if key == "right" and self.allow_forward:
            self.finish(self._original_index())
            return True

        if key in (
            "backspace",
            "delete",
            "c-delete",
            "c-w",
            "c-u",
            "c-k",
            "left",
            "right",
            "home",
            "end",
            "c-left",
            "c-right",
            "c-a",
            "c-e",
        ):
            return self.edit_text_key(key)

        return super().handle_key(key, event)

    def _layout(self, width: int) -> tuple:
        """Compute and cache column widths for the current terminal width"""
        cached = self._widths.get(width)

        if cached is not None:
            return cached

        live = [it for i, it in enumerate(self.items) if not self._is_skipped(i)]

        if self.multi:
            icon_w = 3
        else:
            icon_w = max((cell_width(s=it.get("icon", "")) for it in live), default=0)

        label_w = max((cell_width(s=it.get("label", "")) for it in live), default=0)
        badge_w = max((cell_width(s=it.get("badge", "")) for it in live), default=0)
        swatch_w = max((len(it.get("swatch", ())) * 2 for it in live), default=0)
        n_cols = max(len(self.column_headers), max((len(it.get("cols", ())) for it in live), default=0))
        col_w = [
            max(
                [cell_width(s=header) for header in self.column_headers[i:i + 1]]
                + [cell_width(s=it["cols"][i]) for it in live if len(it.get("cols", ())) > i],
                default=0,
            )
            for i in range(n_cols)
        ]

        if icon_w:
            icon_marker = "x" * icon_w
        else:
            icon_marker = ""

        free = row_avail(width=width, mark=icon_marker)

        if any(it.get("active") for it in live):
            active_w = 3
        else:
            active_w = 0

        badge_space = 0

        if badge_w:
            badge_space = badge_w + 2

        swatch_space = 0

        if swatch_w:
            swatch_space = swatch_w + 2

        fixed = sum(w + 2 for w in col_w if w) + badge_space + swatch_space + active_w
        label_cap = max(24, int(free * 0.5))
        hint_w = max(0, free - fixed - min(label_w, label_cap) - 2)

        if hint_w < 8:
            hint_w = 0

        hint_space = 0

        if hint_w:
            hint_space = hint_w + 2

        label_w = min(
            max(label_w, 1),
            max(8, free - fixed - hint_space),
        )
        res = (icon_w, label_w, hint_w, badge_w, swatch_w, col_w)
        self._widths[width] = res
        return res

    def _head(
        self, width: int, pal, counter: str, facts: Sequence[str]
    ) -> list[str]:
        """Render the card header and fact rows"""
        lines: list[str] = []

        if self.card_title and not self.catalog:
            if self.status:
                colour = getattr(pal, self.status_style, pal.muted)
                right = f"{colour}{clip(s=self.status, width=28)}{RESET}"

                if counter:
                    right += f"  {ansi_style(name='secondary', settings=self.ui.settings)}{counter}{RESET}"

                lines.append(
                    overlays.two_column(
                        left=overlays.paint(
                            text=clip(s=self.card_title, width=max(8, width - 34)),
                            role="accent",
                            settings=self.ui.settings,
                            bold=True,
                        ),
                        right=right,
                        width=width,
                    )
                )
            else:
                right = ""

                if counter:
                    right = f"{ansi_style(name='secondary', settings=self.ui.settings)}{counter}{RESET}"

                lines.append(
                    overlays.two_column(
                        left=overlays.paint(
                            text=clip(s=self.card_title, width=max(8, width - 16)),
                            role="accent",
                            settings=self.ui.settings,
                            bold=True,
                        ),
                        right=right,
                        width=width,
                    )
                )

        if self.catalog and self.status:
            lines.append(overlays.paint(text=self.status, role=self.status_style, settings=self.ui.settings))

        for fact in facts:
            if self.wrap_facts:
                fact_lines = textwrap.wrap(
                    fact,
                    width=max(4, width - 5),
                    break_long_words=False,
                    break_on_hyphens=False,
                )
            else:
                fact_lines = [clip(s=fact, width=max(4, width - 5))]

            lines.extend(f"  {ansi_style(name='secondary', settings=self.ui.settings)}{line}{RESET}" for line in fact_lines)

        if lines:
            lines.append(overlays.spacer())

        return lines

    def _render_settings(self, *, width: int) -> list[str]:
        """Render compact setting rows and keep selection inside the line viewport"""
        lines = []

        for text, role in [(self.card_title, "accent"), (self.status, self.status_style), *((fact, "muted") for fact in self.facts)]:
            if text:
                for line in overlays.wrap_text(text=text, width=width):
                    if role == "muted" and self.facts_style is not None:
                        lines.append(f"{ansi_style(name=self.facts_style, settings=self.ui.settings)}{line}{RESET}")
                    else:
                        lines.append(overlays.paint(text=line, role=role, bold=role == "accent", settings=self.ui.settings))

        lines.append("")

        if self._show_search or self.text:
            lines.append(search_line(query=self.text, width=width, placeholder=self.ui.localization.t(key="menu.card_search"), focused=True, ui=self.ui))
            lines.append("")

        icon_width = max((cell_width(s=str(item.get("icon", ""))) for item in self._all_items), default=0)
        body = []
        selected_start = 0
        selected_end = 0

        for index, item in enumerate(self.items):
            if item.get("divider_before"):
                body.append(overlays.paint(text="─" * width, role="muted", settings=self.ui.settings))

            start = len(body)
            label = str(item.get("label", ""))

            if icon_width:
                icon = overlays.paint(text=overlays.pad(s=str(item.get("icon", "")), width=icon_width), role=item.get("icon_style", ""), settings=self.ui.settings)
                label = f"{icon} {label}"

            right = str(item.get("badge", ""))

            if self.multi:
                if "checkable" in item:
                    if item["checkable"] and self._visible_indices[index] in self.checked:
                        right = self.ui.settings.get(key="menu_icons.allow")
                elif self._visible_indices[index] in self.checked:
                    right = self.ui.settings.get(key="menu_icons.enabled")
                else:
                    right = self.ui.settings.get(key="menu_icons.disabled")

            if item.get("active"):
                right = f"{right} {self.ui.settings.get(key='menu_icons.back')}".strip()

            if cell_width(s=label) + cell_width(s=right) + 5 <= width:
                body.append(overlays.row(label=overlays.pad(s=label, width=max(1, width - cell_width(s=right) - 5)), right=right, right_role=item.get("badge_style", "dim_text"), role=item.get("role", ""), selected=index == self.selected, width=width, indent=0, gap=2, settings=self.ui.settings))
            else:
                for line in overlays.wrap_text(text=f"{overlays.strip_ansi(s=label)}  {right}".rstrip(), width=max(1, width - 3)):
                    body.append(overlays.row(label=line, role=item.get("role", ""), selected=index == self.selected, width=width, indent=0, settings=self.ui.settings))

            if index == self.selected:
                selected_start = start
                selected_end = len(body)

        if not body:
            body = overlays.wrap_text(text=self.ui.localization.t(key="common.no_data"), width=width)

        if self.footer_fn and self.items:
            body.extend(overlays.wrap_text(text=self.footer_fn(self._original_index()), width=width))

        room = overlay_rows(reserve=2, shell=self.shell)
        selected_start += len(lines)
        selected_end += len(lines)
        lines.extend(body)
        start = max(0, selected_end - room)
        start = min(start, selected_start)
        return lines[start:start + room]

    def _catalog_sizing_items(self) -> list[dict]:
        """Return the items that determine the catalog frame width"""
        return self._all_items

    def render(self, width: int) -> str:
        """Render the menu beside a selection-driven preview when configured"""
        if self.catalog:
            if not self.full_width:
                content_width = max(
                    (sum(cell_width(s=str(item.get(key, ""))) for key in ("icon", "label", "hint", "badge")) + sum(cell_width(s=str(value)) + 2 for value in item.get('cols', ())) + 16 for item in self._catalog_sizing_items()),
                    default=0,
                )
                width = min(width, max(content_width + 4, cell_width(s=self.card_title) + 8, 32) + self.catalog_padding)

            lines = self._render_list(width=width - 4).split("\n")
            return overlays.catalog_frame(title=self.card_title, lines=lines, width=width, height=overlay_rows(shell=self.shell), ui=self.ui)

        if self.framed:
            content_width = max(
                [cell_width(s=self.card_title) + cell_width(s=self.status) + 4,
                 *(cell_width(s=fact) for fact in self.facts),
                 *(sum(cell_width(s=str(item.get(key, ""))) for key in ("label", "badge")) + 5 for item in self._all_items)],
            )

            icon_width = max((cell_width(s=str(item.get("icon", ""))) for item in self._all_items), default=0)

            if icon_width:
                content_width += icon_width + 1

            if self.multi and any("checkable" in item for item in self._all_items):
                content_width += cell_width(s=self.ui.settings.get(key="menu_icons.allow")) + 2

            width = min(width, content_width + 4)
            lines = self._render_settings(width=max(1, width - 4))
            return overlays.settings_frame(lines=lines, width=width, ui=self.ui)

        if self.preview_fn is None or not self.items:
            return self._render_list(width=width)

        list_width = min(30, max(18, width // 4))
        gap = " " * 3
        preview_width = width - list_width - len(gap)

        if preview_width < 54:
            return self._render_list(width=width)

        left = self._render_list(width=list_width).splitlines()
        right = self.preview_fn(index=self._original_index(), width=preview_width).splitlines()
        lines = []

        for index in range(min(max(len(left), len(right)), overlay_rows(shell=self.shell))):
            left_line = ""
            right_line = ""

            if index < len(left):
                left_line = left[index]

            if index < len(right):
                right_line = right[index]

            lines.append(
                f"{cell(value=left_line, width=list_width)}{gap}"
                f"{clip(s=right_line, width=preview_width)}"
            )

        return "\n".join(lines)

    def _render_list(self, *, width: int) -> str:
        """Render the visible menu rows and optional footer"""
        pal = Palette(ui=self.ui)
        total = len(self.items)
        reserve = 0

        if self.catalog:
            reserve = 2

        budget = max(4, overlay_rows(reserve=reserve, shell=self.shell))

        if self.footer_fn and self.items:
            footer = self.footer_fn(self._original_index())
        else:
            footer = ""

        if footer:
            footer_lines = footer.rstrip("\n").split("\n")
        else:
            footer_lines = []

        facts = self.facts
        search_visible = self._show_search or bool(self.text)
        search_rows = int(search_visible)

        if self.catalog:
            search_rows += 1

        head_len = len(self._head(width=width, pal=pal, counter="", facts=facts)) + search_rows + bool(self.column_headers)
        min_rows = min(total, 3)
        rows_room = budget - head_len - len(footer_lines)

        if rows_room < min_rows:
            keep = budget - head_len - min_rows

            if keep < 2:
                footer_lines = []
                rows_room = budget - head_len
            else:
                footer_lines = footer_lines[:keep]
                rows_room = min_rows

        if rows_room < min(total, 5) and facts:
            facts = facts[: max(0, len(facts) - (min(total, 5) - rows_room))]
            head_len = len(self._head(width=width, pal=pal, counter="", facts=facts)) + search_rows + bool(self.column_headers)
            rows_room = budget - head_len - len(footer_lines)

        rows_room = max(1, rows_room)

        start, end, above, below = scroll_window(total=total, selected=self.selected, budget=rows_room)
        pickable = self._selectable_prefix[-1]
        position = self._selectable_prefix[min(total, self.selected + 1)]

        if pickable >= 8 or above or below:
            counter = f"{position}/{pickable}"
        else:
            counter = ""

        lines = self._head(width=width, pal=pal, counter=counter, facts=facts)

        if search_visible:
            lines.append(
                search_line(
                    query=self.text,
                    width=width,
                    placeholder=self.ui.localization.t(key="menu.card_search"),
                    focused=not self.split_focus or self.search_focused,
                    ui=self.ui,
                )
            )

        if self.catalog and search_visible:
            lines.append("")

        if not self.items:
            lines.append(f"  {pal.dim}{self.ui.localization.t(key='common.no_data')}{pal.reset}")
            lines.extend(footer_lines)
            return "\n".join(lines)

        icon_w, label_w, hint_w, badge_w, swatch_w, col_w = self._layout(width=width)

        if self.column_headers:
            headings = [(" " * label_w, "")]

            if hint_w:
                headings.append((" " * (hint_w + 2), ""))

            for header, column_width in zip(self.column_headers, col_w, strict=True):
                headings.append((f"  {cell(value=header, width=column_width, align='right')}", pal.dim))

            lines.append(overlays.row(label=columns(cells=headings), width=width, settings=self.ui.settings))

        if above:
            lines.append(more_note(n=above, up=True, localization=self.ui.localization))

        for i in range(start, end):
            item = self.items[i]

            if self._is_skipped(i):
                label = str(item.get("label", ""))

                if label and not overlays.is_divider(label):
                    rendered_label = overlays.section(title=clip(s=label, width=width - 5), width=width)
                else:
                    rendered_label = overlays.spacer()

                lines.append(rendered_label)
                continue

            selected = i == self.selected and not (
                self.split_focus and self.search_focused
            )

            if self.multi:
                checked = self._original_index(visible_index=i) in self.checked

                if checked:
                    mark = self.ui.settings.get(key="symbols.poll_checked")
                    mark_role = "success"
                else:
                    mark = self.ui.settings.get(key="symbols.poll_unchecked")
                    mark_role = ""
            else:
                mark = str(item.get("icon", ""))

                if not mark and icon_w and not item.get("action"):
                    mark = " "

                mark_role = str(item.get("icon_style", ""))

            label_style = getattr(pal, item.get("role", ""), "")

            if item.get("action") and not item.get("role"):
                label_style = pal.accent + pal.bold

            cells: list[tuple[str, str]] = [
                (cell(value=item.get("label", ""), width=label_w), label_style)
            ]

            if hint_w:
                cells.append(("  " + cell(value=item.get("hint", ""), width=hint_w), pal.dim))

            if swatch_w:
                swatch = item.get("swatch", ())
                cells.append(("  ", ""))
                cells.extend((self.ui.settings.get(key="menu_icons.swatch") + " ", fg(hex_color=colour)) for colour in swatch)
                cells.append((" " * (swatch_w - len(swatch) * 2), ""))

            for n, cw in enumerate(col_w):
                if not cw:
                    continue

                values = item.get("cols", ())

                if len(values) > n:
                    value = values[n]
                else:
                    value = ""

                cells.append(
                    (
                        "  " + cell(value=value, width=cw, align="right"),
                        pal.dim,
                    )
                )

            if badge_w:
                cells.append(
                    (
                        "  " + cell(value=item.get("badge", ""), width=badge_w, align="right"),
                        getattr(pal, item.get("badge_style", "dim"), pal.dim),
                    )
                )

            if item.get("active"):
                right = self.ui.settings.get(key="menu_icons.back")
            else:
                right = ""

            lines.append(
                overlays.row(
                    label=columns(cells=cells),
                    selected=selected,
                    width=width,
                    mark=mark,
                    mark_role=mark_role,
                    right=right,
                    right_role="success",
                    settings=self.ui.settings,
                )
            )

        if below:
            lines.append(more_note(n=below, up=False, localization=self.ui.localization))

        lines.extend(footer_lines)
        return "\n".join(lines)


async def card_menu(
    items: list[dict],
    *,
    shell: Shell,
    ui: UiDependencies,
    title: str = "",
    status: str = "",
    status_style: str = "muted",
    facts: Sequence[str] = (),
    facts_style: str | None = None,
    current: int = 0,
    hint_text: str | None = None,
    footer_fn: Callable[[int], str] | None = None,
    allow_back: bool = False,
    expand: bool = False,
    multi: bool = False,
    checked: set[int] | None = None,
    split_focus: bool = False,
    wrap_facts: bool = False,
    preview_fn: Callable[[int, int], str] | None = None,
    background_fn: Callable[[int], str] | None = None,
    on_key: Callable[[str, int, CardMenu], bool] | None = None,
    catalog: bool = False,
    catalog_padding: int = 0,
    full_width: bool = False,
    framed: bool = False,
) -> int | tuple[int | None, set[int]] | None:
    """Open a CardMenu through the supplied shell"""

    if not items:
        if multi:
            return None, set()

        return None

    overlay = CardMenu(
        items=items,
        shell=shell,
        ui=ui,
        title=title,
        status=status,
        status_style=status_style,
        facts=facts,
        facts_style=facts_style,
        current=current,
        hint_text=hint_text,
        footer_fn=footer_fn,
        allow_back=allow_back,
        expand=expand,
        multi=multi,
        checked=checked,
        split_focus=split_focus,
        wrap_facts=wrap_facts,
        preview_fn=preview_fn,
        background_fn=background_fn,
        on_key=on_key,
        catalog=catalog,
        catalog_padding=catalog_padding,
        full_width=full_width,
        framed=framed,
    )
    choice = await shell.run_overlay(overlay)

    if multi:
        return choice, overlay.checked

    return choice
