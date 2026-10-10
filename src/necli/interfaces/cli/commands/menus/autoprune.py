from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from necli.application.autoprune_policy import AutoprunePolicy
from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell
from necli.application.diagnostics import emit
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.cli.ui import overlays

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


def _profile_label(profile: str, *, ui: UiDependencies) -> str:
    """Return the localized label for one provider scope"""

    tr = ui.localization.t
    if profile == "no_cache":
        return tr(key="autoprune.mode_no_cache")

    return tr(key="autoprune.mode_all")


def _format_value(key: str, profile: str, default: int, *, policy: AutoprunePolicy) -> str:
    """Format one integer parameter for display"""
    value = policy.profile_get(profile=profile, key=key, default=default)

    if key in ("autoprune_compress_at_tokens", "autoprune_min_context_tokens"):
        return f"{value:,}".replace(",", " ")

    if key == "autoprune_safety_percent":
        return f"{value}%"

    return str(value)


def _validate_positive_int(
    raw: str, maximum: int | None = None, *, ui: UiDependencies
) -> str | None:
    """Validate positive integer text with an optional upper bound"""

    tr = ui.localization.t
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


def _state(active: bool, *, ui: UiDependencies) -> tuple[str, str]:
    """Return localized state text and its display style"""

    tr = ui.localization.t
    if active:
        return tr(key="autoprune.on"), "success"

    return tr(key="autoprune.off"), "muted"


def _set_profile_value(
    profile: str,
    key: str,
    value: bool | int,
    *,
    settings: SettingsPort,
    diagnostics: DiagnosticSink,
) -> None:
    """Persist one profile-scoped setting"""
    if profile not in AutoprunePolicy.PROFILES:
        raise ValueError(f"unknown autoprune profile: {profile}")
    setting_key = f"autoprune_{profile}_{key.removeprefix('autoprune_')}"
    settings.set_value(key=setting_key, value=value)
    emit(
        sink=diagnostics,
        level="info",
        event_name="cli.autoprune.setting_changed",
        values={"key": setting_key, "value": value},
    )


def _set_feature_profile(
    key: str, profile: str, *, settings: SettingsPort, diagnostics: DiagnosticSink
) -> None:
    """Persist the provider profile for one autoprune feature"""
    settings.set_value(key=f"{key}_mode", value=profile)
    emit(
        sink=diagnostics,
        level="info",
        event_name="cli.autoprune.profile_changed",
        values={"feature": key, "profile": profile},
    )


async def _edit_parameter(
    profile: str,
    key: str,
    label_key: str,
    default: int,
    maximum: int | None,
    *,
    policy: AutoprunePolicy,
    settings: SettingsPort,
    shell: Shell,
    ui: UiDependencies,
    diagnostics: DiagnosticSink,
) -> None:
    """Open the integer editor for one feature parameter"""
    tr = ui.localization.t
    label = tr(key=label_key)
    current = _format_value(key=key, profile=profile, default=default, policy=policy)
    raw = await overlays.ask_text(
        label=f"{tr(key='autoprune.enter_value', name=label)}:",
        default=current.replace(" ", "").removesuffix("%"),
        validate=partial(_validate_positive_int, maximum=maximum, ui=ui),
        shell=shell,
        ui=ui,
    )

    if not raw:
        return

    _set_profile_value(
        profile=profile, key=key, value=int(raw), settings=settings, diagnostics=diagnostics
    )


async def _feature_menu(
    key: str,
    label_key: str,
    hint_key: str,
    parameters: tuple[tuple[str, str, str, int, int | None], ...],
    *,
    policy: AutoprunePolicy,
    settings: SettingsPort,
    shell: Shell,
    ui: UiDependencies,
    diagnostics: DiagnosticSink,
) -> None:
    """Open one feature switch, provider profile, and its parameters"""
    cursor = 0
    tr = ui.localization.t

    while True:
        profile = policy.feature_profile(key)
        current = bool(policy.profile_get(profile=profile, key=key, default=True))
        status, status_style = _state(active=current, ui=ui)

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
                "label": _profile_label(profile=profile, ui=ui),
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
                        policy=policy,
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
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice

        if choice == 0:
            _set_profile_value(
                profile=profile,
                key=key,
                value=not current,
                settings=settings,
                diagnostics=diagnostics,
            )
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
                settings=settings,
                diagnostics=diagnostics,
            )

            for parameter_key, _label, _hint, default, _maximum in parameters:
                _set_profile_value(
                    profile=next_profile,
                    key=parameter_key,
                    value=policy.profile_get(
                        profile=profile,
                        key=parameter_key,
                        default=default,
                    ),
                    settings=settings,
                    diagnostics=diagnostics,
                )

            _set_feature_profile(
                key=key, profile=next_profile, settings=settings, diagnostics=diagnostics
            )
            continue

        parameter_key, parameter_label, _parameter_hint, default, maximum = parameters[choice - 2]
        await _edit_parameter(
            profile=profile,
            key=parameter_key,
            label_key=parameter_label,
            default=default,
            maximum=maximum,
            policy=policy,
            settings=settings,
            shell=shell,
            ui=ui,
            diagnostics=diagnostics,
        )


async def autoprune_interactive(
    *, settings: SettingsPort, shell: Shell, ui: UiDependencies, diagnostics: DiagnosticSink
) -> None:
    """Open the autoprune overview and route into each setting"""
    cursor = 0
    policy = AutoprunePolicy(settings=settings)
    tr = ui.localization.t

    while True:
        master_enabled = policy.enabled()
        master_badge, master_style = _state(active=master_enabled, ui=ui)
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
            profile = policy.feature_profile(feature_key)
            feature_enabled = bool(
                policy.profile_get(profile=profile, key=feature_key, default=True)
            )
            badge, badge_style = _state(active=feature_enabled, ui=ui)
            items.append(
                {
                    "label": tr(key=label_key),
                    "badge": badge,
                    "badge_style": badge_style,
                    "hint": tr(key=hint_key),
                    "action": True,
                }
            )

        status, status_style = _state(active=master_enabled, ui=ui)

        choice = await card_menu(
            items=items,
            title=tr(key="autoprune.title"),
            status=status,
            status_style=status_style,
            current=cursor,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice

        if choice == 0:
            settings.set_value(key="autoprune_enabled", value=not master_enabled)
            emit(
                sink=diagnostics,
                level="info",
                event_name="cli.autoprune.master_changed",
                values={"enabled": not master_enabled},
            )
            continue

        feature_key, label_key, hint_key, parameters = _FEATURES[choice - 1]

        await _feature_menu(
            key=feature_key,
            label_key=label_key,
            hint_key=hint_key,
            parameters=parameters,
            policy=policy,
            settings=settings,
            shell=shell,
            ui=ui,
            diagnostics=diagnostics,
        )
