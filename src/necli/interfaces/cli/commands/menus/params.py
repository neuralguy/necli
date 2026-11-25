from __future__ import annotations

import math
from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu, facts_line
from necli.interfaces.shared.localization import Localization
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui import overlays

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell

_TEMP_OFF = ("off", "-", "none", "x")


def _fmt_max_tokens(value: int, *, localization: Localization) -> str:
    """Format the maximum token setting for display"""

    if value > 0:
        return f"{value}"

    return localization.t(key="params.default_provider")


def _fmt_temp(value: object, *, localization: Localization) -> str:
    """Format an explicit or provider-default temperature for display"""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return localization.t(key="params.default_provider")

    return f"{float(value):.2f}"


def _fmt_reasoning_effort(value: str, *, localization: Localization) -> str:
    """Format the configured reasoning effort for display"""

    if value == "low":
        return localization.t(key="params.effort_low")

    if value == "medium":
        return localization.t(key="params.effort_medium")

    if value == "high":
        return localization.t(key="params.effort_high")

    if value == "xhigh":
        return localization.t(key="params.effort_xhigh")

    if value == "max":
        return localization.t(key="params.effort_max")

    return localization.t(key="params.default_provider")


def _fmt_timeout(value: int) -> str:
    """Format the stream idle timeout in seconds"""
    return f"{value}s"


def _validate_temp(raw: str, *, localization: Localization) -> str | None:
    """Validate temperature input while allowing provider-default inputs"""

    if not raw or raw.lower() in _TEMP_OFF:
        return None

    try:
        value = float(raw)
    except ValueError:
        return localization.t(key="params.invalid_number")

    if not math.isfinite(value):
        return localization.t(key="params.invalid_number")

    if value < 0 or value > 2:
        return localization.t(key="params.out_of_range_temp")

    return None


def _validate_max_tokens(raw: str, *, localization: Localization) -> str | None:
    """Validate maximum token input"""

    if not raw:
        return None

    try:
        value = int(raw)
    except ValueError:
        return localization.t(key="params.invalid_int")

    if value < 0 or value > 200000:
        return localization.t(key="params.out_of_range_max")

    return None


def _validate_timeout(raw: str, *, localization: Localization) -> str | None:
    """Validate stream idle timeout input"""

    try:
        value = int(raw)
    except ValueError:
        return localization.t(key="params.invalid_int")

    if value < 1 or value > 3600:
        return localization.t(key="params.out_of_range_timeout")

    return None


async def params_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Open generation parameter controls and persist selected changes"""

    localization = ui.localization

    while True:
        temperature = services.settings.get(key="temperature")
        max_tokens = int(services.settings.get(key="max_tokens", default=0))
        idle_timeout = int(services.settings.get(key="stream_idle_timeout", default=180))
        effort = str(services.settings.get(key="reasoning_effort", default=""))
        pro = bool(services.settings.get(key="pro", default=False))
        fast = bool(services.settings.get(key="fast", default=False))

        if pro:
            pro_badge = localization.t(key="params.pro_on")
        else:
            pro_badge = localization.t(key="params.pro_off")

        if fast:
            fast_badge = localization.t(key="params.fast_on")
        else:
            fast_badge = localization.t(key="params.fast_off")

        choice = await card_menu(
            items=[
                {
                    "label": localization.t(key="params.temperature"),
                    "hint": localization.t(key="params.temp_hint"),
                    "badge": _fmt_temp(value=temperature, localization=localization),
                    "badge_style": "warning",
                    "action": True,
                },
                {
                    "label": localization.t(key="params.max_tokens"),
                    "hint": localization.t(key="params.max_tokens_hint"),
                    "badge": _fmt_max_tokens(value=max_tokens, localization=localization),
                    "badge_style": "warning",
                    "action": True,
                },
                {
                    "label": localization.t(key="params.stream_idle_timeout"),
                    "hint": localization.t(key="params.stream_idle_timeout_hint"),
                    "badge": _fmt_timeout(value=idle_timeout),
                    "badge_style": "warning",
                    "action": True,
                },
                {
                    "label": localization.t(key="params.reasoning_effort"),
                    "hint": localization.t(key="params.reasoning_effort_hint"),
                    "badge": _fmt_reasoning_effort(value=effort, localization=localization),
                    "badge_style": "warning",
                    "action": True,
                },
                {
                    "label": localization.t(key="params.pro"),
                    "hint": localization.t(key="params.pro_hint"),
                    "badge": pro_badge,
                    "badge_style": "warning",
                    "action": True,
                },
                {
                    "label": localization.t(key="params.fast"),
                    "hint": localization.t(key="params.fast_hint"),
                    "badge": fast_badge,
                    "badge_style": "warning",
                    "action": True,
                },
            ],
            shell=shell,
            ui=ui,
            title=localization.t(key="params.title"),
            facts=[
                facts_line(
                    localization.t(key="params.header"),
                    f"temperature={_fmt_temp(value=temperature, localization=localization)}",
                    f"max_tokens={_fmt_max_tokens(value=max_tokens, localization=localization)}",
                    f"idle_timeout={_fmt_timeout(value=idle_timeout)}",
                    f"effort={_fmt_reasoning_effort(value=effort, localization=localization)}",
                    ui=ui,
                )
            ],
        )

        if choice is None:
            return

        if choice == 0:
            raw = await overlays.ask_text(
                label=(
                    f"{localization.t(key='params.new_temp')} ({_fmt_temp(value=temperature, localization=localization)}, "
                    f"off = {localization.t(key='params.default_provider')}):"
                ),
                shell=shell,
                ui=ui,
                validate=lambda raw: _validate_temp(raw, localization=localization),
            )

            if not raw:
                continue

            if raw.lower() in _TEMP_OFF:
                services.settings.set_value(key="temperature", value=None)
                services.runtime.invalidate_model()
                continue

            services.settings.set_value(key="temperature", value=float(raw))
            services.runtime.invalidate_model()
            continue

        if choice == 1:
            raw = await overlays.ask_text(
                label=(
                    f"{localization.t(key='params.new_max_tokens')} "
                    f"({_fmt_max_tokens(value=max_tokens, localization=localization)}, "
                    f"0 = {localization.t(key='params.default_provider')}):"
                ),
                shell=shell,
                ui=ui,
                validate=lambda raw: _validate_max_tokens(raw, localization=localization),
            )

            if not raw:
                continue

            services.settings.set_value(key="max_tokens", value=int(raw))
            services.runtime.invalidate_model()
            continue

        if choice == 2:
            raw = await overlays.ask_text(
                label=(
                    f"{localization.t(key='params.new_stream_idle_timeout')} "
                    f"({_fmt_timeout(value=idle_timeout)}):"
                ),
                shell=shell,
                ui=ui,
                validate=lambda raw: _validate_timeout(raw, localization=localization),
            )

            if not raw:
                continue

            services.settings.set_value(key="stream_idle_timeout", value=int(raw))
            services.runtime.invalidate_model()
            continue

        if choice == 4:
            services.settings.set_value(key="pro", value=not pro)
            services.runtime.invalidate_model()
            continue

        if choice == 5:
            services.settings.set_value(key="fast", value=not fast)
            services.runtime.invalidate_model()
            continue

        if choice == 3:
            values = ["", "low", "medium", "high", "xhigh", "max"]

            if effort in values:
                current = values.index(effort)
            else:
                current = 0

            sub_choice = await card_menu(
                items=[
                    {
                        "label": localization.t(key="params.effort_default"),
                        "hint": localization.t(key="params.effort_default_hint"),
                        "active": effort == "",
                    },
                    {
                        "label": localization.t(key="params.effort_low"),
                        "hint": localization.t(key="params.effort_low_hint"),
                        "active": effort == "low",
                    },
                    {
                        "label": localization.t(key="params.effort_medium"),
                        "hint": localization.t(key="params.effort_medium_hint"),
                        "active": effort == "medium",
                    },
                    {
                        "label": localization.t(key="params.effort_high"),
                        "hint": localization.t(key="params.effort_high_hint"),
                        "active": effort == "high",
                    },
                    {
                        "label": localization.t(key="params.effort_xhigh"),
                        "hint": localization.t(key="params.effort_xhigh_hint"),
                        "active": effort == "xhigh",
                    },
                    {
                        "label": localization.t(key="params.effort_max"),
                        "hint": localization.t(key="params.effort_max_hint"),
                        "active": effort == "max",
                    },
                ],
                title=localization.t(key="params.reasoning_effort_title"),
                current=current,
                shell=shell,
                ui=ui,
            )

            if sub_choice is None:
                continue

            services.settings.set_value(key="reasoning_effort", value=values[sub_choice])
            services.runtime.invalidate_model()