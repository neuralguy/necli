"""Configure automatic context pruning through hierarchical interactive menus

Constants:
    _FEATURES - Defines pruning features and the parameters owned by each feature

Functions:
    _profile_label - Returns the localized label for one provider scope
    _format_value - Formats one integer parameter for display
    _validate_positive_int - Validates positive integer text with an optional upper bound
    _state - Returns localized state text and its display style
    _set_profile_value - Persists one profile-scoped setting
    _set_feature_profile - Persists the provider profile for one feature
    _edit_parameter - Opens the integer editor for one feature parameter
    _feature_menu - Opens one feature switch, provider profile, and its parameters
    autoprune_interactive - Opens the autoprune overview and routes into each setting
"""

from __future__ import annotations

from functools import partial

import config
from commands.menus._style import card_menu
from config import t as tr
from config.autoprune import enabled, feature_profile, profile_get, profile_key
from config.logger import logger
from ui import overlays

_FEATURES = (
    (
        "autoprune_file_dedup",
        "autoprune.file_dedup",
        "autoprune.file_dedup_hint",
        (),
    ),
    (
        "autoprune_tool_folding",
        "autoprune.tool_folding",
        "autoprune.tool_folding_hint",
        (
            (
                "autoprune_tool_fold_rounds",
                "autoprune.tool_fold_rounds",
                "autoprune.tool_fold_rounds_hint",
                5,
                None,
            ),
        ),
    ),
    (
        "autoprune_context_compaction",
        "autoprune.context_compaction",
        "autoprune.context_compaction_hint",
        (
            (
                "autoprune_keep_recent_rounds",
                "autoprune.keep_recent_rounds",
                "autoprune.keep_recent_rounds_hint",
                10,
                None,
            ),
            (
                "autoprune_min_context_tokens",
                "autoprune.min_context_tokens",
                "autoprune.min_context_tokens_hint",
                100_000,
                None,
            ),
        ),
    ),
    (
        "autoprune_safety_compress",
        "autoprune.safety_compress",
        "autoprune.safety_compress_hint",
        (
            (
                "autoprune_compress_every_rounds",
                "autoprune.compress_every_rounds",
                "autoprune.compress_every_rounds_hint",
                10,
                None,
            ),
            (
                "autoprune_compress_at_tokens",
                "autoprune.compress_at_tokens",
                "autoprune.compress_at_tokens_hint",
                200_000,
                None,
            ),
            (
                "autoprune_safety_percent",
                "autoprune.safety_percent",
                "autoprune.safety_percent_hint",
                90,
                100,
            ),
        ),
    ),
)


def _profile_label(profile: str) -> str:
    """Return the localized label for one provider scope"""

    if profile == "no_cache":
        return tr(key="autoprune.mode_no_cache")

    return tr(key="autoprune.mode_all")


def _format_value(key: str, profile: str, default: int) -> str:
    """Format one integer parameter for display"""
    value = profile_get(profile=profile, key=key, default=default)

    if key in ("autoprune_compress_at_tokens", "autoprune_min_context_tokens"):
        return f"{value:,}".replace(",", " ")

    if key == "autoprune_safety_percent":
        return f"{value}%"

    return str(value)


def _validate_positive_int(raw: str, maximum: int | None = None) -> str | None:
    """Validate positive integer text with an optional upper bound"""

    if not raw:
        return None

    try:
        value = int(raw)
    except ValueError:
        return tr(key="autoprune.invalid_int")

    if value <= 0:
        return tr(key="autoprune.invalid_int")

    if maximum is not None and value > maximum:
        return tr(key="autoprune.invalid_percent")

    return None


def _state(active: bool) -> tuple[str, str]:
    """Return localized state text and its display style"""

    if active:
        return tr(key="autoprune.on"), "success"

    return tr(key="autoprune.off"), "muted"


def _set_profile_value(profile: str, key: str, value: bool | int) -> None:
    """Persist one profile-scoped setting"""
    setting_key = profile_key(profile=profile, key=key)
    config.set_value(key=setting_key, value=value)
    logger.info(f"autoprune profile setting: {setting_key} → {value}")


def _set_feature_profile(key: str, profile: str) -> None:
    """Persist the provider profile for one autoprune feature"""
    config.set_value(key=f"{key}_mode", value=profile)
    logger.info(f"autoprune feature profile: {key} → {profile}")


async def _edit_parameter(
    profile: str,
    key: str,
    label_key: str,
    default: int,
    maximum: int | None,
) -> None:
    """Open the integer editor for one feature parameter"""
    label = tr(key=label_key)
    current = _format_value(key=key, profile=profile, default=default)
    raw = await overlays.ask_text(
        label=f"{tr(key='autoprune.enter_value', name=label)}:",
        default=current.replace(" ", "").removesuffix("%"),
        validate=partial(_validate_positive_int, maximum=maximum),
    )

    if not raw:
        return

    _set_profile_value(profile=profile, key=key, value=int(raw))


async def _feature_menu(
    key: str,
    label_key: str,
    hint_key: str,
    parameters: tuple[tuple[str, str, str, int, int | None], ...],
) -> None:
    """Open one feature switch, provider profile, and its parameters"""
    cursor = 0

    while True:
        profile = feature_profile(key=key)
        current = bool(profile_get(profile=profile, key=key, default=True))
        status, status_style = _state(active=current)

        if current:
            toggle_label = tr(key="autoprune.disable")
        else:
            toggle_label = tr(key="autoprune.enable")

        items = [
            {
                "label": toggle_label,
                "hint": tr(key="autoprune.feature_toggle_hint"),
                "action": True,
            },
            {
                "label": _profile_label(profile=profile),
                "hint": tr(key=f"autoprune.mode_{profile}_hint"),
                "action": True,
            },
        ]

        for parameter_key, parameter_label, parameter_hint, default, _maximum in parameters:
            items.append(
                {
                    "label": tr(key=parameter_label),
                    "badge": _format_value(
                        key=parameter_key,
                        profile=profile,
                        default=default,
                    ),
                    "badge_style": "warning",
                    "hint": tr(key=parameter_hint),
                    "action": True,
                }
            )

        choice = await card_menu(
            items=items,
            title=tr(key=label_key),
            status=status,
            status_style=status_style,
            facts=[tr(key=hint_key)],
            current=cursor,
            wrap_facts=True,
        )

        if choice is None:
            return

        cursor = choice

        if choice == 0:
            _set_profile_value(profile=profile, key=key, value=not current)
            continue

        if choice == 1:
            if profile == "all":
                next_profile = "no_cache"
            else:
                next_profile = "all"

            _set_profile_value(
                profile=next_profile,
                key=key,
                value=current,
            )

            for parameter_key, _label, _hint, default, _maximum in parameters:
                _set_profile_value(
                    profile=next_profile,
                    key=parameter_key,
                    value=profile_get(
                        profile=profile,
                        key=parameter_key,
                        default=default,
                    ),
                )

            _set_feature_profile(key=key, profile=next_profile)
            continue

        parameter_key, parameter_label, _parameter_hint, default, maximum = parameters[
            choice - 2
        ]
        await _edit_parameter(
            profile=profile,
            key=parameter_key,
            label_key=parameter_label,
            default=default,
            maximum=maximum,
        )


async def autoprune_interactive() -> None:
    """Open the autoprune overview and route into each setting"""
    cursor = 0

    while True:
        master_enabled = enabled()
        master_badge, master_style = _state(active=master_enabled)
        items = [
            {
                "label": tr(key="autoprune.master"),
                "badge": master_badge,
                "badge_style": master_style,
                "hint": tr(key="autoprune.master_hint"),
                "action": True,
            },
        ]

        for feature_key, label_key, hint_key, _parameters in _FEATURES:
            profile = feature_profile(key=feature_key)
            feature_enabled = bool(
                profile_get(profile=profile, key=feature_key, default=True)
            )
            badge, badge_style = _state(active=feature_enabled)
            items.append(
                {
                    "label": tr(key=label_key),
                    "badge": badge,
                    "badge_style": badge_style,
                    "hint": tr(key=hint_key),
                    "action": True,
                }
            )

        status, status_style = _state(active=master_enabled)

        choice = await card_menu(
            items=items,
            title=tr(key="autoprune.title"),
            status=status,
            status_style=status_style,
            current=cursor,
        )

        if choice is None:
            return

        cursor = choice

        if choice == 0:
            config.set_value(key="autoprune_enabled", value=not master_enabled)
            logger.info(f"autoprune enabled: {not master_enabled}")
            continue

        feature_key, label_key, hint_key, parameters = _FEATURES[choice - 1]

        await _feature_menu(
            key=feature_key,
            label_key=label_key,
            hint_key=hint_key,
            parameters=parameters,
        )
