from __future__ import annotations

from io import StringIO
from pathlib import Path

import click
import tomlkit
from pygments.style import Style as SyntaxStyle
from pygments.token import string_to_tokentype
from rich.color import Color, ColorParseError
from rich.console import Console
from rich.style import Style
from rich.terminal_theme import DEFAULT_TERMINAL_THEME, TerminalTheme
from rich.text import Text

VARIANTS = ("dark", "light")
TEXT_ROLES = (
    "fg_primary", "dim_text", "dim_alt", "accent", "success", "warning", "error", "info",
    "subagent", "mentor", "mcp", "diff_meta",
)


class ContrastChecks:
    def __init__(self, colors: dict[str, str]) -> None:
        self.foreground = colors["fg_primary"]
        self.canvas = colors["bg_output"]
        self.luminances: dict[str, float] = {}
        self.issues: list[str] = []
        self.count = 0

    def luminance(self, color: str) -> float:
        """Measure the luminance of an explicit preview color"""
        from necli.infrastructure.configuration.ui import relative_luminance

        if color not in self.luminances:
            if Color.parse(color).is_default:
                raise ValueError("terminal default cannot be measured; use an explicit color")
            self.luminances[color] = relative_luminance(color=color)
        return self.luminances[color]

    def pair(self, name: str, fg: str, bg: str, minimum: float = 4.5) -> None:
        self.count += 1
        try:
            low, high = sorted((self.luminance(fg), self.luminance(bg)))
        except (ColorParseError, ValueError) as error:
            self.issues.append(f"{name}: {error} ({fg} on {bg})")
            return

        ratio = (high + 0.05) / (low + 0.05)
        if ratio < minimum:
            self.issues.append(f"{name}: {ratio:.3f}:1 < {minimum:g}:1 ({fg} on {bg})")

    def style(
        self, name: str, style: Style, surface: str, foreground: str,
    ) -> None:
        if style.conceal or style.dim:
            self.issues.append(f"{name}: avoid conceal or terminal-dependent dim on readable content")
        fg = style.color.name if style.color and not style.color.is_default else foreground
        bg = style.bgcolor.name if style.bgcolor and not style.bgcolor.is_default else surface
        self.pair(name, fg, bg)


def _check_roles(document: dict, checks: ContrastChecks) -> None:
    colors = document["colors"]
    role_surfaces = {
        **dict.fromkeys(TEXT_ROLES, ("bg_output", "bg_select")),
        "fg_primary": ("bg_output", "bg_select", "bg_code", "bg_input", "bg_thinking"),
        "dim_text": ("bg_output", "bg_select", "bg_code", "bg_input", "bg_thinking"),
        "dim_alt": ("bg_output", "bg_select", "bg_code", "bg_input", "bg_thinking"),
    }
    for role, surfaces in role_surfaces.items():
        for surface in surfaces:
            checks.pair(f"colors.{role} / colors.{surface}", colors[role], colors[surface])

    for role, surface in (("accent", "bg_code"), ("accent", "bg_input"), ("bar_filled", "bg_output")):
        checks.pair(f"colors.{role} / colors.{surface}", colors[role], colors[surface], 3)

    for kind in ("add", "del"):
        checks.pair(f"diff {kind} marker", colors[f"diff_{kind}_fg"], colors[f"diff_{kind}_bg"])

    for section in ("tools", "tool_categories"):
        for name, entry in document[section].items():
            role = entry.get("color_role", document["tools"]["_default"]["color_role"])
            checks.pair(f"{section}.{name} ({role})", colors[role], checks.canvas)
            if direct := (entry.get("color") or "").strip():
                checks.pair(f"{section}.{name}.color", direct, checks.canvas)

    for name, role in document["menu_permission_roles"].items():
        role = "dim_text" if role == "dim" else role
        if role not in colors:
            checks.issues.append(f"menu_permission_roles.{name}: unknown color role {role!r}")
        else:
            checks.pair(f"menu_permission_roles.{name} ({role})", colors[role], colors["bg_select"])


def _check_styles(document: dict, checks: ContrastChecks) -> None:
    colors = document["colors"]
    styles = {name: Style.parse(value) for name, value in document["styles"].items()}
    for name, style in styles.items():
        if name != "onboarding_border":
            checks.style(f"styles.{name}", style, checks.canvas, checks.foreground)

    for name, definition in document["markdown_styles"].items():
        if name not in {"hr", "table.border"}:
            checks.style(f"markdown_styles.{name}", styles["plain"] + Style.parse(definition), checks.canvas, checks.foreground)

    checks.style("styles.inline_code / bg_thinking", styles["thought"] + styles["inline_code"], colors["bg_thinking"], colors["dim_text"])
    checks.style("styles.thought / bg_thinking", styles["thought"], colors["bg_thinking"], colors["dim_text"])
    for surface in ("bg_select", "bg_code"):
        checks.style(f"styles.secondary / {surface}", styles["secondary"], colors[surface], checks.foreground)


def _terminal_color(value: str, default: str, palette: dict[str, str]) -> str:
    """Resolve a terminal style color against the preview palette"""
    if value in ("", "default", "ansidefault"):
        return default

    return palette.get(value, f"#{value}")


def _check_terminal_styles(document: dict, checks: ContrastChecks) -> None:
    """Check effective terminal styles without importing the renderer at CLI startup"""
    from prompt_toolkit.styles import Style as TerminalStyle
    from prompt_toolkit.styles.base import ANSI_COLOR_NAMES

    palette = {name: Color.from_ansi(index).name for index, name in enumerate(ANSI_COLOR_NAMES[1:])}
    terminal = TerminalStyle.from_dict(document["terminal_styles"])
    track = terminal.get_attrs_for_style_str("class:scrollbar.background").bgcolor
    thumb = terminal.get_attrs_for_style_str("class:scrollbar.button").bgcolor
    if any(color not in ("", "default", "ansidefault") for color in (track, thumb)):
        checks.pair(
            "terminal_styles.scrollbar.button / scrollbar.background",
            _terminal_color(value=thumb, default=checks.canvas, palette=palette),
            _terminal_color(value=track, default=checks.canvas, palette=palette), 3,
        )

    for name in document["terminal_styles"]:
        if name in {"frame", "bar-empty", "completion-menu", "scrollbar.background", "scrollbar.button"}:
            continue
        names = f"class:queue.card class:{name}" if name == "queue.number" else f"class:{name}"
        attrs = terminal.get_attrs_for_style_str(names)
        if attrs.hidden or attrs.dim:
            checks.issues.append(f"terminal_styles.{name}: avoid hidden or terminal-dependent dim on readable content")
        checks.pair(
            f"terminal_styles.{name}",
            _terminal_color(value=attrs.color, default=checks.foreground, palette=palette),
            _terminal_color(value=attrs.bgcolor, default=checks.canvas, palette=palette),
            3 if name == "bar-filled" else 4.5,
        )


def _check_syntax(document: dict, checks: ContrastChecks) -> None:
    colors = document["colors"]
    syntax = document["syntax"]
    tokens = {string_to_tokentype(name): style for name, style in syntax["tokens"].items()}
    style = type("CheckedSyntaxStyle", (SyntaxStyle,), {"styles": dict(tokens)})
    surfaces = {
        "syntax.background": syntax["background"], "syntax.highlight": syntax["highlight"],
        **{name: colors[name] for name in ("bg_thinking", "diff_add_bg", "diff_del_bg")},
    }
    for token in tokens:
        attributes = style.style_for_token(token)
        fg = f"#{attributes['color']}" if attributes["color"] else "#000000"
        for name, bg in surfaces.items():
            checks.pair(f"syntax.tokens.{token} / {name}", fg, bg)
        if attributes["bgcolor"]:
            checks.pair(f"syntax.tokens.{token} / token background", fg, f"#{attributes['bgcolor']}")


def _check_markers(document: dict, checks: ContrastChecks) -> None:
    for section, names in (
        ("symbols", ("done", "error", "active", "pending", "stopped", "waiting")),
        ("symbols", ("plan_done", "plan_pending", "plan_active", "plan_skipped")),
        ("symbols", ("poll_checked", "poll_unchecked")),
        ("menu_icons", ("theme_dark", "theme_light")),
        ("diff_colors", ("prefix_add", "prefix_delete")),
    ):
        values = {document[section][name].strip() for name in names}
        if "" in values or len(values) != len(names):
            checks.issues.append(f"{section}: use distinct nonblank markers for {', '.join(names)}")
    for name in ("prompt", "input_cursor", "progress_filled"):
        if not document["symbols"][name].strip():
            checks.issues.append(f"symbols.{name}: keep a visible indicator")


def _check_complete(raw: dict, expected_roles: dict, variant: str) -> list[str]:
    section = raw.get(variant, {}).get("colors", {})
    if not isinstance(section, dict):
        return [f"{variant}.colors must be a TOML table"]
    missing = sorted(expected_roles.keys() - section.keys())
    if not missing:
        return []
    return [f"{variant}.colors: declare every base role; missing {', '.join(missing)}"]


def _export_preview(document: dict, path: Path, width: int, title: str) -> None:
    """Export the themed sample grid to an SVG file"""
    from necli.interfaces.cli.ui.agent.theme_preview import render_theme_preview

    colors = document["colors"]
    console = Console(
        file=StringIO(), record=True, width=width, force_terminal=True, color_system="truecolor",
    )
    console.print(Text.from_ansi(render_theme_preview(colors=colors, width=width, configuration=document)))
    theme = TerminalTheme(
        background=Color.parse(colors["bg_output"]).get_truecolor(),
        foreground=Color.parse(colors["fg_primary"]).get_truecolor(),
        normal=[DEFAULT_TERMINAL_THEME.ansi_colors[index] for index in range(8)],
        bright=[DEFAULT_TERMINAL_THEME.ansi_colors[index] for index in range(8, 16)],
    )
    console.save_svg(str(path), title=title, theme=theme)


@click.command("theme-check")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--complete", is_flag=True, help="Require every base color role explicitly in both variants as #RRGGBB.")
@click.option("--preview", type=click.Path(file_okay=False, path_type=Path), help="Export both /ui sample grids as SVGs to this directory after checks pass.")
@click.option("--width", type=click.IntRange(32, 200), default=88, show_default=True, help="Preview width in terminal columns.")
def theme_check(file: Path, complete: bool, preview: Path | None, width: int) -> None:
    """Check both variants of a theme without applying it"""
    from necli.infrastructure.configuration.settings import SettingsAdapter
    from necli.infrastructure.configuration.ui import UiSettingsAdapter

    settings = UiSettingsAdapter(general=SettingsAdapter(), file=file)
    documents: dict[str, dict] = {}
    reports: dict[str, tuple[int, list[str]]] = {}
    if complete:
        try:
            raw = tomlkit.parse(file.read_text(encoding="utf-8")).unwrap()
            expected_roles = settings.get(key="ui.defaults")["colors"]
        except (OSError, ValueError) as error:
            raise click.ClickException(f"{file}: {error}") from error

    for variant in VARIANTS:
        try:
            document = settings.resolve_theme(variant=variant)
            colors = document["colors"]
            checks = ContrastChecks(colors)
            polarity = "light" if checks.luminance(checks.canvas) >= 0.5 else "dark"
            if polarity != variant:
                checks.issues.append(f"colors.bg_output is classified as {polarity}, not {variant}")
            if complete:
                checks.issues.extend(_check_complete(raw, expected_roles, variant))
            _check_roles(document, checks)
            _check_styles(document, checks)
            _check_terminal_styles(document, checks)
            _check_syntax(document, checks)
            _check_markers(document, checks)
            documents[variant] = document
            reports[variant] = (checks.count, checks.issues)
        except (OSError, ValueError, ColorParseError, AssertionError, KeyError) as error:
            reports[variant] = (0, [str(error) or "invalid theme configuration"])

    for variant, (count, issues) in reports.items():
        if issues:
            click.echo(f"{variant}: FAIL ({len(issues)} issues)", err=True)
            for issue in issues:
                click.echo(f"  {issue}", err=True)
        else:
            click.echo(f"{variant}: PASS ({count} contrast pairs)")
    if any(issues for _, issues in reports.values()):
        raise click.exceptions.Exit(1)

    if preview is not None:
        try:
            preview.mkdir(parents=True, exist_ok=True)
            for variant, document in documents.items():
                output = preview / f"{file.stem}-{variant}.svg"
                _export_preview(document, output, width, f"{file.stem} / {variant}")
                click.echo(f"Preview: {output}")
        except (OSError, ValueError, KeyError) as error:
            raise click.ClickException(f"Could not export theme preview: {error}") from error
