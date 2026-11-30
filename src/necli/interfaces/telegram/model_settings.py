from functools import partial

from necli.application.autoprune_policy import AutoprunePolicy
from necli.application.frontend.dependencies import FrontendServices
from necli.application.model_routes import ModelRouteResolver
from necli.interfaces.shared.settings_catalog import AUTOPRUNE_FEATURES, HELPER_ACTIONS
from necli.interfaces.telegram.models_menu import collect_models
from necli.interfaces.telegram.settings_panel import Action, Button, SettingsPanel


async def choose_model(*, panel: SettingsPanel, services: FrontendServices, title: str, select, back: Action, default: str = "", page: int = 0, query: str = "") -> None:
    """Choose a provider and model without replacing the active model"""
    buttons: list[Button] = []

    async def search() -> None:
        """Filter both model names and providers"""
        value = await panel.ask(prompt=panel.t(key="tgm.filter_btn"))

        if value is not None:
            await choose_model(panel=panel, services=services, title=title, select=select, back=back, default=default, query=value)

    buttons.append((panel.t(key="tgm.filter_btn"), search))

    if default:
        buttons.append((f"↺ {default}", partial(select, provider_id=None, model_id=None)))

    for provider_id, model in collect_models(services=services):
        label = f"{provider_id}/{model.display_name}"

        if query.casefold() in f"{label} {model.model_id}".casefold():
            buttons.append((f"🤖 {label}", partial(select, provider_id=provider_id, model_id=model.model_id)))

    await panel.show(title=title, buttons=buttons, back=back, page=page)


async def show_helpers(*, panel: SettingsPanel, services: FrontendServices) -> None:
    """Expose helper routes and voice transcription settings"""
    resolver = ModelRouteResolver(settings=services.settings, providers=services.providers)
    t = panel.t
    back = partial(show_helpers, panel=panel, services=services)

    async def select_route(*, kind: str, provider_id: str, model_id: str) -> None:
        """Save the chosen explicit model route"""
        resolver.set_route(kind=kind, provider_id=provider_id, model_id=model_id)
        await back()

    async def set_option(*, key: str, value: str | bool) -> None:
        """Persist a helper routing option and return to the overview"""
        services.settings.set_value(key=key, value=value)
        await back()

    async def image_mode() -> None:
        """Offer the two image routing modes used by the runtime"""
        buttons = [(f"🖼 {t(key=f'helpers.image_{mode}')}", partial(set_option, key="image_model_mode", value=mode)) for mode in ("fallback", "all")]
        await panel.show(title=t(key="helpers.image_mode"), buttons=buttons, back=back)

    async def action_route(*, action: str) -> None:
        """Choose the main or helper model for a single action"""
        buttons: list[Button] = [
            (f"🤖 {t(key='helpers.use_agent')}", partial(set_option, key=f"helper_{action}", value=False)),
            (f"🧠 {t(key='helpers.use_helper')}", partial(set_option, key=f"helper_{action}", value=True)),
        ]
        await panel.show(title=t(key=f"helpers.action_{action}"), buttons=buttons, back=back)

    async def transcription_key() -> None:
        """Set or clear the Groq credential without displaying it"""
        value = await panel.ask(prompt=t(key="tgm.transcription_key_prompt"), secret=True)

        if value is None:
            return

        if value.casefold() == "off":
            value = ""

        await set_option(key="groq_transcription_api_key", value=value)

    buttons: list[Button] = []

    for kind in ("helper", "image"):
        selected = resolver.route_label(kind=kind) or t(key="helpers.not_selected")
        label = t(key=f"helpers.{kind}_model")
        buttons.append((f"🤖 {label}: {selected}", partial(choose_model, panel=panel, services=services, title=label, select=partial(select_route, kind=kind), back=back)))

    mode = t(key=f"helpers.image_{resolver.image_mode()}")
    buttons.append((f"🖼 {t(key='helpers.image_mode')}: {mode}", image_mode))

    for action in HELPER_ACTIONS:
        route = "agent"

        if resolver.action_uses_helper(action=action):
            route = "helper"

        buttons.append((f"⚙ {t(key=f'helpers.action_{action}')}: {t(key=f'helpers.{route}_short')}", partial(action_route, action=action)))

    transcription_enabled = bool(services.settings.get(key="groq_transcription_api_key", default=""))
    buttons.append((f"🎙 {t(key='tgm.transcription_helper')}: {panel.status(enabled=transcription_enabled)}", transcription_key))
    await panel.show(title=t(key="helpers.title"), detail=t(key="tgm.helpers_guide"), buttons=buttons, back="menu:settings")


async def show_autoprune(*, panel: SettingsPanel, services: FrontendServices) -> None:
    """Manage the master switch and each context-cleanup feature"""
    policy = AutoprunePolicy(settings=services.settings)
    t = panel.t
    back = partial(show_autoprune, panel=panel, services=services)

    async def toggle() -> None:
        """Persist the master switch"""
        services.settings.set_value(key="autoprune_enabled", value=not policy.enabled())
        await back()

    buttons: list[Button] = [(f"⚙ {t(key='autoprune.master')}: {panel.status(enabled=policy.enabled())}", toggle)]

    for index, (key, label, _, _) in enumerate(AUTOPRUNE_FEATURES):
        enabled = bool(policy.profile_get(profile=policy.feature_profile(key=key), key=key, default=True))
        buttons.append((f"✂ {t(key=label)}: {panel.status(enabled=enabled)}", partial(_autoprune_feature, panel=panel, services=services, index=index)))

    await panel.show(title=t(key="autoprune.title"), detail=t(key="tgm.autoprune_guide"), buttons=buttons, back="menu:settings")


async def _autoprune_feature(*, panel: SettingsPanel, services: FrontendServices, index: int) -> None:
    """Edit profile-scoped switches and positive integer parameters"""
    key, label, hint, parameters = AUTOPRUNE_FEATURES[index]
    settings = services.settings
    policy = AutoprunePolicy(settings=settings)
    profile = policy.feature_profile(key=key)
    enabled = bool(policy.profile_get(profile=profile, key=key, default=True))
    t = panel.t
    render = partial(_autoprune_feature, panel=panel, services=services, index=index)

    def persist(*, target: str, field: str, value: object) -> None:
        """Write one preference for the selected profile"""
        settings.set_value(key=f"autoprune_{target}_{field.removeprefix('autoprune_')}", value=value)

    async def toggle() -> None:
        """Toggle the current profile's feature"""
        persist(target=profile, field=key, value=not enabled)
        await render()

    async def switch_profile() -> None:
        """Carry the feature settings over to the other provider profile"""
        target = "all"

        if profile == "all":
            target = "no_cache"

        persist(target=target, field=key, value=enabled)

        for field, _, _, default, _ in parameters:
            persist(target=target, field=field, value=policy.profile_get(profile=profile, key=field, default=default))

        settings.set_value(key=f"{key}_mode", value=target)
        await render()

    async def edit(*, field: str, title: str, current: object, maximum: int | None) -> None:
        """Validate and persist a numeric value from the chat"""
        prompt = f"{t(key='autoprune.enter_value', name=title)} ({current})"

        while True:
            value = await panel.ask(prompt=prompt)

            if value is None:
                return

            try:
                number = int(value)
            except ValueError:
                number = 0

            if number <= 0:
                prompt = t(key="autoprune.invalid_int")
            elif maximum is not None and number > maximum:
                prompt = t(key="autoprune.invalid_percent")
            else:
                persist(target=profile, field=field, value=number)
                await render()
                return

    toggle_label = t(key="autoprune.enable")

    if enabled:
        toggle_label = t(key="autoprune.disable")

    buttons: list[Button] = [(f"⚙ {toggle_label}", toggle), (f"🔄 {t(key=f'autoprune.mode_{profile}')}", switch_profile)]

    for field, field_label, _, default, maximum in parameters:
        current = policy.profile_get(profile=profile, key=field, default=default)
        title = t(key=field_label)
        buttons.append((f"🔢 {title}: {current}", partial(edit, field=field, title=title, current=current, maximum=maximum)))

    await panel.show(title=t(key=label), detail=t(key=hint), buttons=buttons, back=partial(show_autoprune, panel=panel, services=services))
