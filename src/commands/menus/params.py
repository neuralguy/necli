"""Configure model generation parameters and stream timeout through command menus

Constants:
    _TEMP_OFF: Lists user inputs that disable an explicit temperature value

Functions:
    _fmt_max_tokens: Formats the maximum token setting for display
    _fmt_temp: Formats an explicit or provider-default temperature for display
    _fmt_reasoning_effort: Formats the configured reasoning effort for display
    _fmt_timeout: Formats the stream idle timeout in seconds
    _validate_temp: Validates temperature input while allowing provider-default inputs
    _validate_max_tokens: Validates maximum token input
    _validate_timeout: Validates stream idle timeout input
    params_interactive: Opens generation parameter controls and persists selected changes
"""

import math

import config
from apis.agent_adapter import invalidate_api_llm
from commands.menus._style import card_menu, facts_line
from config import t as tr
from ui import overlays

_TEMP_OFF = ("off", "-", "none", "x")


def _fmt_max_tokens(value: int) -> str:
    """Format the maximum token setting for display"""

    if value > 0:
        return f"{value}"

    return tr(key="params.default_provider")


def _fmt_temp(value: object) -> str:
    """Format an explicit or provider-default temperature for display"""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return tr(key="params.default_provider")

    return f"{float(value):.2f}"


def _fmt_reasoning_effort(value: str) -> str:
    """Format the configured reasoning effort for display"""

    if value == "low":
        return tr(key="params.effort_low")

    if value == "medium":
        return tr(key="params.effort_medium")

    if value == "high":
        return tr(key="params.effort_high")

    if value == "xhigh":
        return tr(key="params.effort_xhigh")

    if value == "max":
        return tr(key="params.effort_max")

    return tr(key="params.default_provider")


def _fmt_timeout(value: int) -> str:
    """Format the stream idle timeout in seconds"""
    return f"{value}s"


def _validate_temp(raw: str) -> str | None:
    """Validate temperature input while allowing provider-default inputs"""

    if not raw or raw.lower() in _TEMP_OFF:
        return None

    try:
        value = float(raw)
    except ValueError:
        return tr(key="params.invalid_number")

    if not math.isfinite(value):
        return tr(key="params.invalid_number")

    if value < 0 or value > 2:
        return tr(key="params.out_of_range_temp")

    return None


def _validate_max_tokens(raw: str) -> str | None:
    """Validate maximum token input"""

    if not raw:
        return None

    try:
        value = int(raw)
    except ValueError:
        return tr(key="params.invalid_int")

    if value < 0 or value > 200000:
        return tr(key="params.out_of_range_max")

    return None


def _validate_timeout(raw: str) -> str | None:
    """Validate stream idle timeout input"""

    try:
        value = int(raw)
    except ValueError:
        return tr(key="params.invalid_int")

    if value < 1 or value > 3600:
        return tr(key="params.out_of_range_timeout")

    return None


async def params_interactive() -> None:
    """Open generation parameter controls and persist selected changes"""

    while True:
        temperature = config.get(key="temperature")
        max_tokens = int(config.get(key="max_tokens", default=0))
        idle_timeout = int(config.get(key="stream_idle_timeout", default=180))
        effort = str(config.get(key="reasoning_effort", default=""))
        choice = await card_menu(
            items=[
                {
                    "label": tr(key="params.temperature"),
                    "hint": tr(key="params.temp_hint"),
                    "badge": _fmt_temp(value=temperature),
                    "badge_style": "warning",
                    "action": True,
                },
                {
                    "label": tr(key="params.max_tokens"),
                    "hint": tr(key="params.max_tokens_hint"),
                    "badge": _fmt_max_tokens(value=max_tokens),
                    "badge_style": "warning",
                    "action": True,
                },
                {
                    "label": tr(key="params.stream_idle_timeout"),
                    "hint": tr(key="params.stream_idle_timeout_hint"),
                    "badge": _fmt_timeout(value=idle_timeout),
                    "badge_style": "warning",
                    "action": True,
                },
                {
                    "label": tr(key="params.reasoning_effort"),
                    "hint": tr(key="params.reasoning_effort_hint"),
                    "badge": _fmt_reasoning_effort(value=effort),
                    "badge_style": "warning",
                    "action": True,
                },
            ],
            title=tr(key="params.title"),
            facts=[
                facts_line(
                    tr(key="params.header"),
                    f"temperature={_fmt_temp(value=temperature)}",
                    f"max_tokens={_fmt_max_tokens(value=max_tokens)}",
                    f"idle_timeout={_fmt_timeout(value=idle_timeout)}",
                    f"effort={_fmt_reasoning_effort(value=effort)}",
                )
            ],
        )

        if choice is None:
            return

        if choice == 0:
            raw = await overlays.ask_text(
                label=(
                    f"{tr(key='params.new_temp')} ({_fmt_temp(value=temperature)}, "
                    f"off = {tr(key='params.default_provider')}):"
                ),
                validate=_validate_temp,
            )

            if not raw:
                continue

            if raw.lower() in _TEMP_OFF:
                config.set_value(key="temperature", value=None)
                invalidate_api_llm()
                continue

            config.set_value(key="temperature", value=float(raw))
            invalidate_api_llm()
            continue

        if choice == 1:
            raw = await overlays.ask_text(
                label=(
                    f"{tr(key='params.new_max_tokens')} "
                    f"({_fmt_max_tokens(value=max_tokens)}, "
                    f"0 = {tr(key='params.default_provider')}):"
                ),
                validate=_validate_max_tokens,
            )

            if not raw:
                continue

            config.set_value(key="max_tokens", value=int(raw))
            invalidate_api_llm()
            continue

        if choice == 2:
            raw = await overlays.ask_text(
                label=(
                    f"{tr(key='params.new_stream_idle_timeout')} "
                    f"({_fmt_timeout(value=idle_timeout)}):"
                ),
                validate=_validate_timeout,
            )

            if not raw:
                continue

            config.set_value(key="stream_idle_timeout", value=int(raw))
            invalidate_api_llm()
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
                        "label": tr(key="params.effort_default"),
                        "hint": tr(key="params.effort_default_hint"),
                        "active": effort == "",
                    },
                    {
                        "label": tr(key="params.effort_low"),
                        "hint": tr(key="params.effort_low_hint"),
                        "active": effort == "low",
                    },
                    {
                        "label": tr(key="params.effort_medium"),
                        "hint": tr(key="params.effort_medium_hint"),
                        "active": effort == "medium",
                    },
                    {
                        "label": tr(key="params.effort_high"),
                        "hint": tr(key="params.effort_high_hint"),
                        "active": effort == "high",
                    },
                    {
                        "label": tr(key="params.effort_xhigh"),
                        "hint": tr(key="params.effort_xhigh_hint"),
                        "active": effort == "xhigh",
                    },
                    {
                        "label": tr(key="params.effort_max"),
                        "hint": tr(key="params.effort_max_hint"),
                        "active": effort == "max",
                    },
                ],
                title=tr(key="params.reasoning_effort_title"),
                current=current,
            )

            if sub_choice is None:
                continue

            config.set_value(key="reasoning_effort", value=values[sub_choice])
            invalidate_api_llm()