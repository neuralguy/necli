"""Run first-start language, theme, and provider setup

Objects:
    _provider_presets: Describes built-in provider choices shown during first-start setup

Functions:
    needs_onboarding: Returns whether first-start setup has not been completed
    mark_onboarded: Persists completion of first-start setup
    _clear_screen: Clears the terminal before standalone onboarding steps
    _hero_panel: Builds the progress header shown above each onboarding step
    _show_hero: Clears standalone output and renders the current onboarding header
    _step_language: Lets the user choose the interface language
    _theme_list_panel: Renders the selectable theme list for the theme step
    _step_theme: Lets the user preview and choose the active theme
    _activate_provider: Selects a configured provider and one of its available models
    _step_provider: Creates the provider selected during onboarding and requests credentials when needed
    _ask_api_key: Requests and stores an optional provider API key
    _ask_chatgpt_login: Runs the browser-based ChatGPT authentication flow
    _ensure_default_provider: Ensures setup leaves one configured active provider when possible
    run_onboarding_async: Runs all onboarding steps with backward navigation
    run_onboarding: Runs the asynchronous onboarding flow from synchronous startup code
"""

from __future__ import annotations

import shutil
import sys
from io import StringIO

from rich.align import Align
from rich.console import Console
from rich.panel import Panel
from rich.style import Style as RichStyle
from rich.table import Table
from rich.text import Text

import config
from apis.chatgpt_auth import ChatGPTAuthError, login_chatgpt
from apis.config import add_api_config, list_api_configs, set_api_key
from apis.providers.chatgpt_provider import chatgpt_models
from apis.registry import get_definition, reload_providers
from config.i18n import LANG_DISPLAY, SUPPORTED_LANGS, set_lang
from config.i18n import t as tr
from config.themes import BUILTIN_THEMES, get_active_theme_name, list_themes, set_theme
from config.themes import t as theme_color
from ui import overlays
from ui.agent.theme_preview import render_theme_preview
from ui.menu import run_ui_sync
from ui.shell import get_shell, print_static

_provider_presets = (
    (
        "chatgpt",
        "ChatGPT OAuth",
        "chatgpt.com",
        "https://chatgpt.com/backend-api/codex",
        "chatgpt",
        "openai",
    ),
    (
        "openai",
        "OpenAI",
        "api.openai.com",
        "https://api.openai.com/v1",
        "openai_compatible",
        "openai",
    ),
    (
        "anthropic",
        "Anthropic",
        "api.anthropic.com",
        "https://api.anthropic.com",
        "anthropic",
        "anthropic",
    ),
    (
        "google",
        "Google Gemini",
        "generativelanguage.googleapis.com",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "openai_compatible",
        "openai",
    ),
    (
        "openrouter",
        "OpenRouter",
        "openrouter.ai",
        "https://openrouter.ai/api/v1",
        "openai_compatible",
        "openai",
    ),
    (
        "groq",
        "Groq",
        "api.groq.com",
        "https://api.groq.com/openai/v1",
        "openai_compatible",
        "openai",
    ),
    (
        "xai",
        "xAI Grok",
        "api.x.ai",
        "https://api.x.ai/v1",
        "openai_compatible",
        "openai",
    ),
    (
        "ollama",
        "Ollama 🏠",
        "localhost:11434",
        "http://localhost:11434/v1",
        "openai_compatible",
        "openai",
    ),
)


def needs_onboarding() -> bool:
    """Return whether first-start setup has not been completed"""
    return not bool(config.get("onboarded", False))


def mark_onboarded() -> None:
    """Persist completion of first-start setup"""
    config.set_value(key="onboarded", value=True)


def _clear_screen() -> None:
    """Clear the terminal when no interactive shell currently owns it"""

    if get_shell() is not None:
        return

    sys.stdout.write("\x1b[2J\x1b[H")
    sys.stdout.flush()


def _hero_panel(step: int, total: int, title_key: str) -> Panel:
    """Build the progress header shown above one onboarding step"""
    accent = theme_color(role="accent")
    success = theme_color(role="success")
    muted = theme_color(role="muted")
    first_line = Text()
    first_line.append("  ✦  ", style=f"bold {accent}")
    first_line.append(tr(key="welcome.tagline"), style=f"bold {success}")
    second_line = Text()
    second_line.append("  ", style="")

    for index in range(1, total + 1):
        marker = "○"
        marker_style = muted

        if index < step:
            marker = "●"
            marker_style = success
        elif index == step:
            marker = "●"
            marker_style = f"bold {accent}"

        second_line.append(marker, style=marker_style)

        if index < total:
            second_line.append(" ─ ", style=muted)

    second_line.append(
        f"   {tr(key='onboarding.step', n=step, total=total)}: {tr(key=title_key)}",
        style="dim",
    )
    body = Text("\n").join([first_line, second_line])
    return Panel(Align.left(body), border_style=accent, padding=(1, 2))


def _show_hero(step: int, total: int, title_key: str) -> None:
    """Clear standalone output and render the current onboarding header"""
    _clear_screen()
    print_static(renderable=_hero_panel(step=step, total=total, title_key=title_key))
    print_static(renderable="")


async def _step_language(start: int = 0) -> tuple[bool, int]:
    """Let the user choose the interface language"""
    _show_hero(step=1, total=3, title_key="onboarding.title_lang")
    current = config.get("language", "en")
    items = [
        {
            "label": LANG_DISPLAY.get(code, code),
            "hint": code,
            "active": code == current,
        }
        for code in SUPPORTED_LANGS
    ]
    choice = await overlays.select_menu(
        items=items,
        current=start,
        title=tr(key="lang.subtitle"),
        allow_forward=True,
    )

    if choice is None:
        return False, start

    if choice >= 0:
        set_lang(lang=SUPPORTED_LANGS[choice])

    return False, max(choice, 0)


def _theme_list_panel(
    names: list[str],
    selected: int,
    current: str,
    width: int,
) -> str:
    """Render the selectable theme list for the theme step"""
    background = theme_color(role="bg_select")
    table = Table(
        show_header=False,
        border_style="dim",
        padding=(0, 1),
        show_edge=False,
        show_lines=False,
        expand=True,
    )
    table.add_column("Name", no_wrap=True, ratio=1)
    table.add_column("Palette", no_wrap=True, ratio=2)

    for index, name in enumerate(names):
        colors = BUILTIN_THEMES[name]
        selected_item = index == selected
        current_item = name == current
        marker = "  "

        if selected_item:
            marker = "❯ "

        name_style = ""

        if current_item and selected_item:
            name_style = f"bold {theme_color(role='success')}"
        elif current_item:
            name_style = theme_color(role="success")
        elif selected_item:
            name_style = f"bold {theme_color(role='fg_primary')}"

        suffix = ""

        if current_item:
            suffix = " ●"

        name_cell = Text(f"{marker}{name}{suffix}", style=name_style)
        swatches = Text()

        for role in (
            "accent",
            "success",
            "warning",
            "error",
            "info",
            "magenta",
            "purple",
        ):
            swatches.append("██", style=colors[role])
            swatches.append(" ", style="default")

        row_style = RichStyle.null()

        if selected_item:
            row_style = RichStyle(bgcolor=background)

        table.add_row(name_cell, swatches, style=row_style)

    panel = Panel(
        table,
        title=tr(key="themes.title"),
        title_align="left",
        subtitle=f"{selected + 1}/{len(names)}",
        subtitle_align="right",
        border_style="dim",
        padding=(0, 1),
        width=width,
    )
    buffer = StringIO()
    Console(
        file=buffer,
        highlight=False,
        force_terminal=True,
        width=width,
        color_system="truecolor",
    ).print(panel)
    return buffer.getvalue()


async def _step_theme(start: int = 0) -> tuple[bool, int]:
    """Let the user preview and choose the active theme"""
    _show_hero(step=2, total=3, title_key="onboarding.title_theme")
    names = list_themes()
    current = get_active_theme_name()
    terminal = shutil.get_terminal_size(fallback=(100, 24))
    preview_width = min(76, terminal.columns - 6)
    list_width = min(terminal.columns, preview_width + 4)
    body_budget = max(8, terminal.lines - 5)

    def render_theme(selected: int) -> str:
        """Render the theme list and preview for one selected index"""
        output = _theme_list_panel(
            names=names,
            selected=selected,
            current=current,
            width=list_width,
        ) + render_theme_preview(
            colors=BUILTIN_THEMES[names[selected]],
            width=preview_width,
        )

        if get_shell() is None:
            return output

        return "\n".join(output.split("\n")[:body_budget])

    choice = await overlays.panel_menu(
        render_fn=render_theme,
        hint_text=tr(key="themes.hint_apply"),
        total=len(names),
        initial_selected=start,
        allow_back=True,
        allow_forward=True,
    )

    if choice is None:
        return False, start

    if choice >= 0:
        if names[choice] != current:
            set_theme(name=names[choice])

        return False, choice

    return True, -(choice + 2)


def _activate_provider(provider_id: str) -> None:
    """Select a configured provider and its default or first available model"""
    definition = get_definition(provider_id=provider_id)

    if definition is None:
        return

    model_id = definition.default_model

    if not model_id and definition.models:
        model_id = definition.models[0].id

    if not model_id:
        return

    config.set_active_api(provider_id=provider_id)
    config.set_active_api_model(model_id=model_id)


async def _step_provider(start: int = 0) -> tuple[bool, int]:
    """Create the selected provider and request credentials when needed"""
    _show_hero(step=3, total=3, title_key="onboarding.title_provider")
    items = [
        {"label": name, "hint": host}
        for _provider_id, name, host, *_rest in _provider_presets
    ]
    items.append(
        {
            "label": tr(key="onboarding.skip_provider"),
            "hint": tr(key="onboarding.skip_hint"),
        }
    )
    choice = await overlays.select_menu(
        items=items,
        current=start,
        title=tr(key="onboarding.pick_provider"),
        allow_back=True,
        allow_forward=True,
    )

    if choice is None:
        _ensure_default_provider()
        return False, start

    if choice == len(_provider_presets):
        _ensure_default_provider()
        return False, choice

    if choice <= -2:
        return True, -(choice + 2)

    provider_id, name, _host, base_url, provider_type, api_format = _provider_presets[
        choice
    ]
    models = None
    default_model = ""

    if provider_id == "chatgpt":
        models = chatgpt_models()
        default_model = "gpt-5.6-sol"

    add_api_config(
        provider_id=provider_id,
        name=name,
        base_url=base_url,
        provider_type=provider_type,
        api_format=api_format,
        models=models,
        default_model=default_model,
    )
    reload_providers()
    print_static(
        renderable=f"[{theme_color(role='success')}]✓[/{theme_color(role='success')}] "
        f"{tr(key='api.added', name=name)}"
    )

    if provider_id == "chatgpt":
        await _ask_chatgpt_login()
    elif provider_id != "ollama":
        await _ask_api_key(provider_id=provider_id, name=name)

    _activate_provider(provider_id=provider_id)

    if not list_api_configs():
        _ensure_default_provider()

    return False, choice


async def _ask_api_key(provider_id: str, name: str) -> None:
    """Request and store an optional provider API key"""
    print_static(renderable="")
    print_static(renderable=f"[dim]{tr(key='onboarding.key_prompt_hint')}[/dim]")
    key = await overlays.ask_text(
        label=f"{tr(key='api.field_api_key')} ({tr(key='onboarding.optional')}):",
        password=True,
    )

    if key is None:
        key = ""

    key = key.strip()

    if key:
        set_api_key(provider_id=provider_id, key=key)
        print_static(
            renderable=f"[{theme_color(role='success')}]✓[/{theme_color(role='success')}] "
            f"{tr(key='api.key_set')}"
        )
        return

    print_static(
        renderable=f"  [{theme_color(role='warning')}]⚠[/{theme_color(role='warning')}] "
        f"{tr(key='onboarding.key_skipped', name=name)}"
    )


async def _ask_chatgpt_login() -> None:
    """Run the browser-based ChatGPT authentication flow"""
    print_static(renderable="")
    print_static(renderable=f"[dim]{tr(key='onboarding.chatgpt_browser_hint')}[/dim]")

    try:
        await login_chatgpt()
    except ChatGPTAuthError as exc:
        print_static(renderable=f"[{theme_color(role='warning')}]⚠[/{theme_color(role='warning')}] {exc}")
    else:
        print_static(
            renderable=f"[{theme_color(role='success')}]✓[/{theme_color(role='success')}] "
            f"{tr(key='api.chatgpt_connected')}"
        )


def _ensure_default_provider() -> None:
    """Ensure setup leaves one configured active provider when possible"""
    providers = list_api_configs()

    if providers:
        if config.get_active_api():
            return

        provider_id = providers[0].get("id")

        if isinstance(provider_id, str) and provider_id:
            _activate_provider(provider_id=provider_id)

        return

    provider_id, name, _host, base_url, provider_type, api_format = next(
        preset for preset in _provider_presets if preset[0] == "openai"
    )
    add_api_config(
        provider_id=provider_id,
        name=name,
        base_url=base_url,
        provider_type=provider_type,
        api_format=api_format,
    )
    reload_providers()
    _activate_provider(provider_id=provider_id)


async def run_onboarding_async() -> None:
    """Run all onboarding steps with backward navigation"""
    steps = [_step_language, _step_theme, _step_provider]
    cursors = [0] * len(steps)
    index = 0

    try:
        while index < len(steps):
            go_back, cursor = await steps[index](start=cursors[index])
            cursors[index] = cursor

            if go_back and index > 0:
                index -= 1
            else:
                index += 1
    except (KeyboardInterrupt, EOFError):
        print_static(renderable="")
        _ensure_default_provider()
    finally:
        mark_onboarded()

    _clear_screen()


def run_onboarding() -> None:
    """Run the asynchronous onboarding flow from synchronous startup code"""
    run_ui_sync(coro=run_onboarding_async())