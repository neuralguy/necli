"""Dispatch slash commands and return state transitions for the interactive loop

Objects:
    _console: Provides Rich output for non-overlay help rendering

Classes:
    SlashResult: Stores state transitions requested by one slash command

Functions:
    _print_help: Prints registry-derived help when an interactive overlay is unavailable
    _run_model_menu: Handles provider-aware model selection and live ChatGPT usage labels
    _copy_messages: Copies one or more recent assistant messages to the clipboard
    _handle_proxy: Applies inline proxy changes or opens the proxy editor
    _handle_slash: Dispatches one slash command and returns requested state transitions
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass

from rich.console import Console

import config
from apis.agent_adapter import invalidate_api_llm
from apis.chatgpt_usage import (
    format_chatgpt_usage,
    get_cached_chatgpt_usage,
    schedule_connected_chatgpt_usage_refresh,
    subscribe_chatgpt_usage,
)
from apis.config import get_provider_balance
from apis.models import ApiModelInfo
from apis.registry import get_definitions
from commands.goal import Goal, configure_goal
from commands.menus.agents import agents_interactive
from commands.menus.api import api_sync_models
from commands.menus.autoprune import autoprune_interactive
from commands.menus.git import git_interactive
from commands.menus.help import help_interactive
from commands.menus.insights import insights_interactive
from commands.menus.permissions import permissions_interactive
from commands.menus.proxy import _validate as validate_proxy
from commands.menus.proxy import proxy_interactive
from commands.menus.routers import routers_interactive
from commands.menus.settings import settings_interactive
from commands.menus.skills import skills_interactive
from commands.menus.stats import stats_interactive
from commands.menus.telegram import telegram_interactive
from commands.menus.themes import themes_interactive
from commands.menus.tools import tools_interactive
from commands.registry import by_category, command_label, lookup
from config.i18n import t as tr
from config.logger import logger
from config.themes import t as theme_color
from session import storage
from session.session import Session
from ui.agent.plan_view import toggle_plan
from ui.clipboard_copy import copy_to_clipboard
from ui.menu import select_api_model_menu, select_session_menu
from ui.overlays import refresh_active_panel

_console = Console()


@dataclass
class SlashResult:
    """Store state transitions requested by one slash command"""

    do_new: bool = False
    do_branch: bool = False
    do_reflect: bool = False
    goal: Goal | None = None
    switch_session: str | None = None
    do_compress: bool = False
    do_commit: bool = False
    commit_hint: str = ""
    poke_question: str | None = None
    switch_api: str | None = None
    switch_api_model: str | None = None
    tg_toggle: bool | None = None


def _print_help() -> None:
    """Print registry-derived help when an interactive overlay is unavailable"""
    groups = by_category()
    max_label = 0

    for _category, _label_key, commands in groups:
        for command in commands:
            label_length = len(
                command_label(name=command.name, include_action=False)
            )
            max_label = max(max_label, label_length)

    column_width = max_label + 4
    accent = theme_color(role="accent")
    _console.print()

    for _category, category_key, commands in groups:
        if not commands:
            continue

        _console.print(f"  [bold dim]── {tr(key=category_key)} ──[/bold dim]")

        for command in commands:
            label = command_label(name=command.name, include_action=False)
            padding = " " * (column_width - len(label))
            description = tr(key=command.desc_key).rstrip().rstrip(".。!;")
            _console.print(
                f"  [bold {accent}]{label}[/bold {accent}]"
                f"{padding}{description}"
            )

        _console.print()


async def _run_model_menu(result: SlashResult) -> SlashResult:
    """Handle provider-aware model selection and live ChatGPT usage labels"""
    active_api = config.get_active_api()
    definitions = get_definitions()
    ordered_ids: list[str] = []

    if active_api:
        ordered_ids.append(active_api)

    ordered_ids.extend(
        provider_id
        for provider_id, definition in definitions.items()
        if provider_id != active_api and definition.enabled
    )
    api_models: list[ApiModelInfo] = []
    model_providers: list[str] = []
    group_labels: list[str] = []
    chatgpt_group_names: dict[int, str] = {}

    for provider_id in ordered_ids:
        definition = definitions.get(provider_id)

        if definition is None or not definition.models:
            continue

        label = definition.name

        if definition.type == "chatgpt":
            usage = get_cached_chatgpt_usage()

            weekly = format_chatgpt_usage(usage=usage)

            label = f"{definition.name} · {weekly}"
        else:
            balance = get_provider_balance(provider_id=provider_id)

            if balance:
                label = f"{definition.name} · {balance:g}$"

        for model in definition.models:
            api_models.append(model)
            model_providers.append(provider_id)
            group_labels.append(label)

            if definition.type == "chatgpt":
                chatgpt_group_names[len(group_labels) - 1] = definition.name

    action_indices = (len(api_models), len(api_models) + 1)

    for action_id, label_key in (
        ("__refresh_models__", "api.refresh_models"),
        ("__router_manager__", "routers.manage"),
    ):
        api_models.append(
            ApiModelInfo(id=action_id, display_name=tr(key=label_key), context_window=0)
        )
        model_providers.append(action_id)
        group_labels.append("")

    unsubscribe_usage = None

    if chatgpt_group_names:
        def update_usage(usage: dict) -> None:
            """Refresh ChatGPT group labels after asynchronous usage updates"""
            weekly = format_chatgpt_usage(usage=usage)

            for index, provider_name in chatgpt_group_names.items():
                group_labels[index] = f"{provider_name} · {weekly}"

            refresh_active_panel()

        unsubscribe_usage = subscribe_chatgpt_usage(listener=update_usage)
        schedule_connected_chatgpt_usage_refresh()

    try:
        choice = await select_api_model_menu(
            api_models=api_models,
            current_id=config.get_active_api_model(),
            group_labels=group_labels,
            action_indices=action_indices,
        )
    finally:
        if unsubscribe_usage is not None:
            unsubscribe_usage()

    if choice is None:
        return result

    chosen_model = api_models[choice]
    chosen_provider = model_providers[choice]

    if chosen_provider == "__refresh_models__":
        await api_sync_models()
        return await _run_model_menu(result=result)

    if chosen_provider == "__router_manager__":
        await routers_interactive()
        return result

    current_model = config.get_active_api_model()

    if chosen_provider == active_api and chosen_model.id == current_model:
        return result

    if chosen_provider != active_api:
        config.set_active_api(provider_id=chosen_provider)

    config.set_active_api_model(model_id=chosen_model.id)
    result.switch_api = chosen_provider
    result.switch_api_model = chosen_model.id
    return result


def _copy_messages(session: Session, raw_count: str) -> None:
    """Copy one or more recent assistant messages to the clipboard"""
    count = 1

    if raw_count.isdigit():
        count = max(int(raw_count), 1)

    assistant_messages = [
        message for message in session.messages if message.role == "assistant"
    ]

    if not assistant_messages:
        return

    selected = assistant_messages[-count:]

    if len(selected) == 1:
        payload = selected[0].content or ""
    else:
        payload = "\n\n---\n\n".join(message.content or "" for message in selected)

    copy_to_clipboard(text=payload)


async def _handle_proxy(raw_value: str) -> None:
    """Apply an inline proxy change or open the proxy editor"""
    value = raw_value.strip()

    if not value:
        await proxy_interactive()
        return

    if value.lower() in ("off", "none", "clear", "-"):
        config.set_value(key="proxy", value="")
        invalidate_api_llm()
        return

    if validate_proxy(url=value):
        config.set_value(key="proxy", value=value)
        invalidate_api_llm()


async def _handle_slash(
    cmd: str,
    model: str,
    session: Session,
) -> SlashResult:
    """Dispatch one slash command and return requested state transitions"""
    logger.info(f"slash: {cmd[:80]!r} model={model}")
    result = SlashResult()
    parts = cmd.split(None, 1)
    head = parts[0]
    rest = ""

    if len(parts) > 1:
        rest = parts[1]

    registered = lookup(name=head)

    if registered is not None:
        head = registered.name

    if head == "/new":
        result.do_new = True
        return result

    if head == "/branch":
        if session.message_count == 0:
            return result

        result.do_branch = True
        return result

    if head == "/commit":
        result.do_commit = True
        result.commit_hint = rest.strip()
        return result

    if head == "/poke":
        result.poke_question = rest.strip()
        return result

    if head == "/git":
        workdir = session.working_dir or "."
        await git_interactive(workdir=workdir)
        return result

    if head == "/reflect":
        result.do_reflect = True
        return result

    if head == "/goal":
        result.goal = await configure_goal()
        return result

    if head == "/compress":
        if session.message_count == 0:
            return result

        result.do_compress = True
        return result

    if head == "/models":
        return await _run_model_menu(result=result)

    if head == "/sessions":
        sessions = await asyncio.to_thread(storage.list_sessions, limit=0, fast=True)

        if not sessions:
            return result

        choice = await select_session_menu(
            sessions=sessions,
            current_id=session.id,
        )

        if choice is not None:
            session_id = sessions[choice]["id"]

            if session_id != session.id:
                result.switch_session = session_id

        return result

    if head == "/stats":
        period_days = None

        if rest.strip().isdigit():
            period_days = int(rest)

        await stats_interactive(
            session=session,
            period=period_days,
            active_model=model,
        )
        return result

    if head == "/insights":
        await insights_interactive()
        return result

    if head == "/copy":
        _copy_messages(session=session, raw_count=rest.strip())
        return result

    if head == "/skills":
        await skills_interactive()
        return result

    if head == "/agents":
        await agents_interactive()
        return result

    if head == "/permissions":
        await permissions_interactive()
        return result

    if head == "/tools":
        await tools_interactive()
        return result

    if head == "/settings":
        await settings_interactive()
        return result

    if head == "/plan":
        toggle_plan()
        return result

    if head == "/help":
        if sys.stdin.isatty() and sys.stderr.isatty():
            await help_interactive()
        else:
            _print_help()

        return result

    if head == "/themes":
        await themes_interactive()
        return result

    if head == "/api":
        from commands.menus.api import api_interactive

        return await api_interactive()

    if head == "/tg":
        result.tg_toggle = await telegram_interactive()
        return result

    if head == "/autoprune":
        await autoprune_interactive()
        return result

    if head == "/proxy":
        await _handle_proxy(raw_value=rest)
        return result

    return result