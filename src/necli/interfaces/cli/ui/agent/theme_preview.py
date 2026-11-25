from io import StringIO

from rich.console import Console, Group
from rich.text import Text

from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.i18n import t as _i18n
from necli.interfaces.cli.ui.text_layout import visible_width


def _darken(color: str, factor: float) -> str:
    """Scale one hexadecimal color for the preview animation frame"""
    raw = str(color).removeprefix("#")

    if len(raw) == 3:
        raw = "".join(char * 2 for char in raw)

    if len(raw) != 6:
        return color

    if not all(character in "0123456789abcdefABCDEF" for character in raw):
        return color

    channels = [int(raw[index : index + 2], 16) for index in (0, 2, 4)]

    return "#" + "".join(f"{round(channel * factor):02x}" for channel in channels)


def _tool_disp(tool: str) -> tuple[str, str]:
    """Return the configured display label and palette role for a tool"""
    info = ui_for_render().tool(name=tool)
    emoji = info["emoji"].strip()
    label = info["label"]
    role = info["color_role"]
    return f"{emoji} {label}".strip(), role


def _hdr(
    tool: str,
    arg: str,
    colors: dict,
    *,
    status: tuple[str, str] | None = None,
    status_color: str | None = None,
) -> Text:
    """Build one compact tool header for the preview"""
    name, role = _tool_disp(tool=tool)
    color = colors[role]
    txt = Text()
    txt.append(f"{name}(", style=f"{ui_for_render().get(path='styles.strong')} {color}")
    txt.append(arg, style=f"{ui_for_render().get(path='styles.strong')} {color}")
    txt.append(")", style=f"{ui_for_render().get(path='styles.strong')} {color}")

    if status:
        icon, elapsed = status
        txt.append("  ", style=ui_for_render().get(path="styles.plain"))
        txt.append(icon, style=status_color or colors.get("success"))

        if elapsed:
            txt.append(f" {elapsed}", style=ui_for_render().get(path="styles.secondary"))

    return txt


def render_theme_preview(colors: dict, width: int = 76) -> str:
    """Render representative compact terminal blocks with a supplied palette"""
    accent = colors["accent"]
    success = colors["success"]
    warning = colors["warning"]
    info = colors["info"]
    dim_text = colors["dim_text"]
    fg_primary = colors["fg_primary"]

    parts: list = []

    response = Text()
    response.append(ui_for_render().get(path="symbols.active") + " ", style=f"{ui_for_render().get(path='styles.strong')} {success}")
    response.append("Done: renamed old_handler → new_handler", style=ui_for_render().get(path="styles.plain"))
    parts.append(response)
    parts.append(Text(""))

    parts.append(_hdr(tool="read", arg="main.py", colors=colors))
    read_sum = Text()
    read_sum.append("  " + ui_for_render().get(path="symbols.summary_prefix"), style=info)
    read_sum.append("main.py lines 1-42", style=info)
    parts.append(read_sum)
    parts.append(Text(""))

    parts.append(_hdr(tool="shell", arg="ls -la src/", colors=colors, status=(ui_for_render().get(path="symbols.done"), "0.1s")))
    shell_line = Text("      1 ", style=colors["fg_primary"])
    shell_line.append("total 24", style=ui_for_render().get(path="styles.plain"))
    parts.append(shell_line)
    parts.append(
        Text(
            "        " + _i18n(key="compact.more_lines", n=7),
            style=f"{ui_for_render().get(path='styles.emphasis')} {dim_text}",
        )
    )
    parts.append(Text(""))

    parts.append(_hdr(tool="patch_file", arg="main.py", colors=colors, status=(ui_for_render().get(path="symbols.done"), "0.3s")))
    patch_sum = Text("  " + ui_for_render().get(path="symbols.summary_prefix"), style=warning)
    patch_sum.append("1 changed", style=warning)
    parts.append(patch_sum)

    bg_del = colors["diff_del_bg"]
    bg_add = colors["diff_add_bg"]
    fg_del = colors["diff_del_fg"]
    fg_add = colors["diff_add_fg"]
    pref_del = ui_for_render().get(path="diff_colors.prefix_delete")
    pref_add = ui_for_render().get(path="diff_colors.prefix_add")
    # Available diff-body width in terminal cells
    body_w = max(8, width - 6 - 1 - len(pref_del) - 2)

    def _diff_row(num: str, sign: str, text: str, fg: str, bg: str) -> Text:
        """Build one fixed-width diff row for the preview"""
        prefix = Text(f"      {num} ", style=colors["fg_primary"])
        sign_t = Text(sign, style=f"{ui_for_render().get(path='styles.strong')} {fg} on {bg}")
        body = Text(text, style=f"{fg} on {bg}")
        pad = body_w - visible_width(s=text)

        if pad > 0:
            body.append(" " * pad, style=f"on {bg}")

        return prefix + sign_t + body

    parts.append(_diff_row("12", pref_del, "return req.data", fg_del, bg_del))
    parts.append(_diff_row("12", pref_add, "return req.data.strip()", fg_add, bg_add))
    parts.append(Text(""))

    parts.append(
        _hdr(
            tool="create_file",
            arg="new_handler.py",
            colors=colors,
            status=(ui_for_render().get(path="symbols.done"), ""),
            status_color=success,
        )
    )
    parts.append(Text(""))

    parts.append(_hdr(tool="grep", arg="new_handler -> src/", colors=colors, status=(ui_for_render().get(path="symbols.done"), "0.1s")))
    grep_sum = Text("  " + ui_for_render().get(path="symbols.summary_prefix"), style=info)
    grep_sum.append("main.py:42: def new_handler(req):", style=info)
    parts.append(grep_sum)
    parts.append(Text(""))

    working_hdr = Text()
    factors = ui_for_render().get(path="animation.preview_brightness")

    for index, char in enumerate("Working"):
        factor = factors[index % len(factors)]
        color = _darken(color=accent, factor=factor)
        working_hdr.append(char, style=f"{ui_for_render().get(path='styles.strong')} {color}")

    working_hdr.append(" 3s", style=ui_for_render().get(path="styles.secondary"))
    parts.append(working_hdr)
    working_sum = Text("  " + ui_for_render().get(path="symbols.summary_prefix"), style=ui_for_render().get(path="styles.secondary"))
    working_sum.append(f"2 calls{ui_for_render().get(path='symbols.separator')}8.4k tokens", style=fg_primary)
    parts.append(working_sum)
    parts.append(Text(""))

    prompt = Text()
    prompt.append(ui_for_render().get(path="symbols.mode_agent") + " ", style=f"{ui_for_render().get(path='styles.strong')} {accent}")
    prompt.append(ui_for_render().get(path="symbols.prompt"), style=f"{ui_for_render().get(path='styles.strong')} {success}")
    parts.append(prompt)

    body = Group(*parts)

    buf = StringIO()
    render_console = Console(
        file=buf,
        highlight=False,
        force_terminal=True,
        width=width,
        color_system="truecolor",
    )
    render_console.print(body)
    return buf.getvalue()
