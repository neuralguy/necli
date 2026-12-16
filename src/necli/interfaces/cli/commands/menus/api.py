from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.core.models.providers import ProviderCommand
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.commands.menus._style import (
    CardMenu,
    card_menu,
    confirm_delete,
    facts_line,
    with_spinner,
)
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.configuration.i18n import t as _
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import cell_width
from necli.interfaces.cli.ui.provider_usage import format_provider_usage

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _ctx_short(n: int) -> str:
    """Format a context-window size for compact display"""

    if n >= 1_000_000:
        return f"{n // 1_000_000}M"

    return f"{n // 1000}K"


def _validate_int(raw: str) -> str | None:
    """Validate an optional integer text field"""

    if not raw:
        return None

    try:
        int(raw)
    except ValueError:
        return _(key="params.invalid_int")

    return None


def _validate_float(raw: str) -> str | None:
    """Validate an optional floating-point text field"""

    if not raw:
        return None

    try:
        float(raw)
    except ValueError:
        return _(key="params.invalid_number")

    return None


def _provider_rows(providers, *, services: FrontendServices) -> list[dict]:
    """Build provider rows for the provider selector"""
    rows = []

    for provider in providers:
        models_count = len(provider.models)

        usage = services.providers.usage(provider_id=provider.descriptor.id)
        balance_label = "—"

        if provider.descriptor.capabilities.usage_reporting:
            balance_label = format_provider_usage(usage=usage.values)
        elif usage.values.get("balance"):
            balance_label = f"{usage.values['balance']:g}$"

        model_count_label = "—"

        if models_count:
            model_count_label = str(models_count)

        rows.append(
            {
                "label": provider.descriptor.name,
                "hint": provider.base_url,
                "keys": str(len(services.providers.credentials(provider_id=provider.descriptor.id))),
                "models": model_count_label,
                "balance": balance_label,
            }
        )

    return rows


class ProviderMenu(CardMenu):
    """Keep live subscription values in the shared card render cache key"""

    def version(self) -> tuple:
        """Invalidate rendered rows when a provider balance or limit changes"""
        return (*super().version(), tuple(tuple(item.get("cols", ())) for item in self._all_items))

    def _catalog_sizing_items(self) -> list[dict]:
        """Fit complete provider names and the widest value in each metadata column"""
        return [{
            "label": max((item.get("label", "") for item in self._all_items), key=lambda value: cell_width(s=value), default=""),
            "cols": [
                max([header, *(item["cols"][index] for item in self._all_items if "cols" in item)], key=lambda value: cell_width(s=value))
                for index, header in enumerate(self.column_headers)
            ],
        }]


async def _provider_menu(
    providers,
    active_api: str,
    *, services: FrontendServices, shell: "Shell", ui: UiDependencies,
    current: int | None = None,
) -> int | None:
    """Open the provider catalog with connection actions below the provider list"""
    rows = _provider_rows(providers=providers, services=services)
    items = []
    initial_pos = 0

    for index, row in enumerate(rows):
        items.append({
            "label": row["label"],
            "search": row["hint"],
            "cols": [row["hint"], row["keys"], row["models"], row["balance"]],
            "active": providers[index].descriptor.id == active_api,
        })

        if providers[index].descriptor.id == active_api:
            initial_pos = index

    items.append({"separator": True})
    items.append({
        "label": _(key="api.chatgpt_connect"),
        "search": _(key="api.chatgpt_connect_hint"),
        "action": True,
    })
    items.append({
        "icon": ui.settings.get(key="menu_icons.add"),
        "icon_style": "accent",
        "label": _(key="api.add_provider"),
        "search": _(key="api.add_hint"),
        "action": True,
    })

    if current == -1:
        initial_pos = len(providers) + 1
    elif current == len(providers):
        initial_pos = len(providers) + 2
    elif current is not None:
        initial_pos = current

    overlay = ProviderMenu(
        items=items, title=_(key="api.title"), current=initial_pos,
        catalog=True, column_headers=[_(key="api.field_base_url"), _(key="api.col_keys"), _(key="api.col_models"), _(key="api.col_balance")],
        shell=shell, ui=ui,
    )

    def update_usage(usage) -> None:
        """Update account limits without losing the current search or selection"""
        index = next(index for index, provider in enumerate(providers) if provider.descriptor.id == usage.provider_id)
        item = items[index]
        item["cols"][3] = format_provider_usage(usage=usage.values)
        overlay._search_values[index] = overlay._haystack(item=item)
        overlay._widths.clear()
        shell.invalidate()

    unsubscribers = []

    try:
        for provider in providers:
            if provider.descriptor.capabilities.usage_reporting and provider.authenticated:
                unsubscribers.append(services.providers.subscribe_usage(provider_id=provider.descriptor.id, listener=update_usage))
                services.providers.schedule_usage_refresh(provider_id=provider.descriptor.id)

        result_pos = await shell.run_overlay(overlay=overlay)
    finally:
        for unsubscribe in unsubscribers:
            unsubscribe()

    if result_pos is None:
        return None

    if result_pos == len(providers) + 1:
        return -1

    if result_pos == len(providers) + 2:
        return len(providers)

    return result_pos


async def api_interactive(*, services: FrontendServices, shell: "Shell", ui: UiDependencies):
    """Run the top-level provider management workflow"""
    r = SlashResult()
    cursor = None

    while True:
        active_api = services.settings.get(key="active_api", default="")
        provider_service = services.providers
        providers = [provider for provider in provider_service.list_providers() if provider.descriptor.id != "routers"]
        choice = await _provider_menu(
            providers=providers,
            active_api=active_api,
            current=cursor,
            services=services, shell=shell, ui=ui,
        )

        if choice is None:
            return r

        cursor = choice

        if choice == -1:
            await _connect_oauth_provider(provider_service=provider_service, shell=shell, ui=ui)
            continue

        if choice == len(providers):
            await _api_add_menu(services=services, shell=shell, ui=ui)
            provider_service.execute(command=ProviderCommand(provider_id="", action="reload"))
            continue

        provider = providers[choice]
        result = await _api_provider_detail(provider=provider, active_api=active_api, services=services, shell=shell, ui=ui)

        if result is not None:
            return result


async def _api_model_add(provider_id: str, *, services: FrontendServices, shell: "Shell", ui: UiDependencies):
    """Add one text model to a provider"""

    model_id = await overlays.ask_text(f"{_(key='api.field_model_id')}:", shell=shell, ui=ui)

    if not model_id:
        return

    display_name = await overlays.ask_text(f"{_(key='api.field_display_name')}:", shell=shell, ui=ui)

    if display_name is None:
        return

    ctx_str = await overlays.ask_text(
        f"{_(key='api.field_context_window')}:",
        default=str(DEFAULT_CONTEXT_LIMIT),
        validate=_validate_int,
        shell=shell,
        ui=ui,
    )

    if ctx_str is None:
        return

    in_str = await overlays.ask_text(
        f"{_(key='api.field_input_price')}:",
        default="0",
        validate=_validate_float,
        shell=shell,
        ui=ui,
    )

    if in_str is None:
        return

    out_str = await overlays.ask_text(
        f"{_(key='api.field_output_price')}:",
        default="0",
        validate=_validate_float,
        shell=shell,
        ui=ui,
    )

    if out_str is None:
        return

    services.providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="model_add",
            values={
                "model_id": model_id,
                "display_name": display_name or model_id,
                "context_window": int(ctx_str),
                "input_price": float(in_str),
                "output_price": float(out_str),
            },
        )
    )


async def _api_model_edit(provider_id: str, model, *, services: FrontendServices, shell: "Shell", ui: UiDependencies):
    """Edit one configured provider model"""

    head = f"{model.display_name}{current_ui_settings().get(key='symbols.separator')}"
    display_name = await overlays.ask_text(
        f"{head}{_(key='api.field_display_name')}:",
        default=model.display_name,
        shell=shell,
        ui=ui,
    )

    if display_name is None:
        return

    ctx_str = await overlays.ask_text(
        f"{head}{_(key='api.field_context_window')}:",
        default=str(model.context_window),
        validate=_validate_int,
        shell=shell,
        ui=ui,
    )

    if ctx_str is None:
        return

    in_str = await overlays.ask_text(
        f"{head}{_(key='api.field_input_price')}:",
        default=str(model.input_price),
        validate=_validate_float,
        shell=shell,
        ui=ui,
    )

    if in_str is None:
        return

    out_str = await overlays.ask_text(
        f"{head}{_(key='api.field_output_price')}:",
        default=str(model.output_price),
        validate=_validate_float,
        shell=shell,
        ui=ui,
    )

    if out_str is None:
        return

    services.providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="model_add",
            values={
                "model_id": model.model_id,
                "display_name": display_name or model.display_name,
                "context_window": int(ctx_str),
                "input_price": float(in_str),
                "output_price": float(out_str),
            },
        )
    )


async def _api_format_choice(current: str = "openai", *, services: FrontendServices, shell: "Shell", ui: UiDependencies) -> str | None:
    """Let the user pick the provider API family"""
    templates = [
        template
        for template in services.providers.templates()
        if template.format_label_key
    ]
    items = [
        {"label": _(key=template.format_label_key), "hint": _(key=template.format_hint_key)}
        for template in templates
    ]

    formats = [template.api_format for template in templates]

    preselect = 0

    if current in formats:
        preselect = formats.index(current)

    choice = await card_menu(
        items=items,
        title=_(key="api.select_type"),
        current=preselect,
        framed=True,
        shell=shell,
        ui=ui,
    )

    if choice is None:
        return None

    return formats[choice]


async def _confirm_provider_url(base_url: str, suggested_url: str, *, shell: "Shell", ui: UiDependencies) -> str | None:
    """Confirm the base URL after an API family switch"""
    items = [{"label": _(key="api.keep_url"), "badge": base_url}]

    if suggested_url and suggested_url != base_url:
        items.append({"label": _(key="api.use_default_url"), "badge": suggested_url})

    choice = await card_menu(
        items=items,
        title=_(key="api.type_switch_title"),
        facts=[_(key="api.type_switch_url_warn")],
        framed=True,
        shell=shell,
        ui=ui,
    )

    if choice is None:
        return None

    if choice == 1:
        return suggested_url

    return base_url


async def _api_provider_edit(provider_id: str, *, services: FrontendServices, shell: "Shell", ui: UiDependencies):
    """Edit one provider configuration"""

    service = services.providers
    view = service.get_provider(provider_id=provider_id)

    if view is None:
        return

    configuration = view.configuration
    head = f"{view.descriptor.name}{current_ui_settings().get(key='symbols.separator')}"
    name = await overlays.ask_text(
        f"{head}{_(key='api.field_name')}:",
        default=view.descriptor.name,
        shell=shell,
        ui=ui,
    )

    if name is None:
        return

    current_format = configuration.get("api_format", "openai")
    picked = await _api_format_choice(current=current_format, services=services, shell=shell, ui=ui)

    if picked is None:
        return

    new_format = picked
    template = next(
        template
        for template in service.templates()
        if template.format_label_key and template.api_format == new_format
    )
    suggested_url = template.base_url
    url_label = f"{head}{_(key='api.field_base_url')}:"

    if suggested_url:
        url_label = f"{head}{_(key='api.field_base_url')} ({suggested_url}):"

    base_url = await overlays.ask_text(
        url_label,
        default=view.base_url,
        shell=shell,
        ui=ui,
    )

    if base_url is None:
        return

    if not base_url:
        base_url = view.base_url

    if new_format != current_format:
        confirmed = await _confirm_provider_url(base_url=base_url, suggested_url=suggested_url, shell=shell, ui=ui)

        if confirmed is None:
            return

        base_url = confirmed

    values = dict(configuration)
    values.pop("id", None)
    values["name"] = name or view.descriptor.name
    values["base_url"] = base_url or view.base_url
    values["provider_type"] = template.provider_type
    values["api_format"] = new_format
    service.update_provider(
        command=ProviderCommand(provider_id=provider_id, values=values)
    )
    _refresh_active_api_session(
        pid=provider_id,
        active_api=services.settings.get(key="active_api", default=""),
    services=services)


def _mask_api_key(api_key: str, *, ui: UiDependencies) -> str:
    """Mask a credential for menu display"""

    if len(api_key) <= 10:
        return ui.settings.get(key="symbols.password") * len(api_key)

    return f"{api_key[:6]}{ui.settings.get(key='symbols.ellipsis')}{api_key[-4:]}"


def _key_badge(item: dict) -> str:
    """Format a credential status badge"""

    balance = float(item.get("balance") or 0)

    if balance:
        parts = [f"{balance:g}$"]
    else:
        parts = [_(key="api.key_no_balance")]

    rpm = float(item.get("rpm") or 0)

    if rpm:
        parts.append(f"{rpm:g} rpm")

    if item.get("proxy"):
        parts.append(item["proxy"])

    return current_ui_settings().get(key="symbols.separator").join(parts)


def _refresh_active_api_session(pid: str, active_api: str, *, services: FrontendServices) -> None:
    """Drop the cached provider instance after configuration changes"""

    if pid != active_api:
        return

    services.runtime.invalidate_model()


async def _api_keys_menu(provider_id: str, active_api: str, *, services: FrontendServices, shell: "Shell", ui: UiDependencies) -> None:
    """Manage credentials for one provider"""
    cursor = 0

    while True:
        credentials = services.providers.credentials(provider_id=provider_id)
        items = []

        for item in credentials:
            if item.get("main"):
                icon = ui.settings.get(key="menu_icons.favorite")
            else:
                icon = " "

            if item.get("name"):
                label = item["name"]
                hint = _mask_api_key(api_key=item["key"], ui=ui)
            else:
                label = _mask_api_key(api_key=item["key"], ui=ui)
                hint = ""

            items.append(
                {
                    "icon": icon,
                    "icon_style": "warning",
                    "label": label,
                    "hint": hint,
                    "badge": facts_line(hint, _key_badge(item=item), ui=ui),
                    "badge_style": "dim",
                }
            )

        items.append(
            {
                "icon": ui.settings.get(key="menu_icons.add"),
                "icon_style": "accent",
                "role": "accent",
                "label": _(key="api.add_key"),
                "hint": _(key="api.add_key_hint"),
                "action": True,
            }
        )
        choice = await card_menu(
            current=cursor,
            items=items,
            title=_(key="api.keys_title", name=provider_id),
            facts=[_(key="api.keys_count", n=len(credentials))],
            framed=True,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice

        if choice == len(credentials):
            api_key = await overlays.ask_text(
                label=f"{_(key='api.field_api_key')}:",
                password=True,
                shell=shell,
                ui=ui,
            )

            if not api_key:
                continue

            name = await overlays.ask_text(label=_(key="api.key_name_optional"), shell=shell, ui=ui)

            if name is None:
                continue

            proxy = await overlays.ask_text(label=_(key="api.key_proxy_optional"), shell=shell, ui=ui)

            if proxy is None:
                continue

            services.providers.execute(
                command=ProviderCommand(
                    provider_id=provider_id,
                    action="credential_add",
                    values={"api_key": api_key, "proxy": proxy, "name": name},
                )
            )
            _refresh_active_api_session(pid=provider_id, active_api=active_api, services=services)
            continue

        current = credentials[choice]
        rpm = float(current.get("rpm") or 0)

        if current.get("name"):
            name_hint = current["name"]
        else:
            name_hint = _(key="api.key_no_name")

        if current.get("proxy"):
            proxy_hint = current["proxy"]
        else:
            proxy_hint = _(key="api.key_no_proxy")

        if rpm:
            rpm_hint = f"{rpm:g} RPM"
        else:
            rpm_hint = _(key="api.key_no_limit")

        actions = [
            {
                "icon": ui.settings.get(key="menu_icons.edit"),
                "icon_style": "accent",
                "action": True,
                "label": _(key="api.key_rename"),
                "badge": name_hint,
            },
            {
                "icon": ui.settings.get(key="menu_icons.switch"),
                "icon_style": "info",
                "action": True,
                "label": _(key="api.key_change_proxy"),
                "badge": proxy_hint,
            },
            {
                "icon": ui.settings.get(key="menu_icons.favorite"),
                "icon_style": "warning",
                "action": True,
                "label": _(key="api.key_make_primary"),
                "hint": _(key="api.key_primary_hint"),
            },
            {
                "icon": ui.settings.get(key="menu_icons.balance"),
                "icon_style": "success",
                "action": True,
                "label": _(key="api.key_balance"),
                "badge": _key_badge(item=current),
            },
            {
                "icon": ui.settings.get(key="menu_icons.rate"),
                "icon_style": "info",
                "action": True,
                "label": _(key="api.key_rpm"),
                "badge": rpm_hint,
            },
            {
                "icon": ui.settings.get(key="menu_icons.provider"),
                "icon_style": "warning",
                "action": True,
                "label": _(key="api.key_show"),
                "hint": _(key="api.key_show_hint"),
            },
            {
                "icon": ui.settings.get(key="menu_icons.delete"),
                "icon_style": "error",
                "role": "error",
                "action": True,
                "label": _(key="api.key_delete"),
                "hint": _(key="api.key_delete_hint"),
            },
        ]

        if current.get("main"):
            status = _(key="api.key_primary")
        else:
            status = ""

        action = await card_menu(
            items=actions,
            title=current["name"] or _mask_api_key(api_key=current["key"], ui=ui),
            framed=True,
            status=status,
            status_style="warning",
            facts=[
                facts_line(
                    _mask_api_key(api_key=current["key"], ui=ui),
                    _key_badge(item=current),
                    ui=ui,
                )
            ],
            shell=shell,
            ui=ui,
        )

        if action is None:
            continue

        if action == 0:
            name = await overlays.ask_text(
                label=_(key="api.key_rename_prompt", current=name_hint),
                shell=shell,
                ui=ui,
            )

            if not name:
                continue

            if name == "-":
                name = ""

            services.providers.execute(
                command=ProviderCommand(
                    provider_id=provider_id,
                    action="credential_update",
                    values={"index": choice, "name": name},
                )
            )
            continue

        if action == 1:
            proxy = await overlays.ask_text(
                label=_(key="api.key_proxy_prompt", current=proxy_hint),
                shell=shell,
                ui=ui,
            )

            if not proxy:
                continue

            if proxy == "-":
                proxy = ""

            services.providers.execute(
                command=ProviderCommand(
                    provider_id=provider_id,
                    action="credential_update",
                    values={"index": choice, "proxy": proxy},
                )
            )
            _refresh_active_api_session(pid=provider_id, active_api=active_api, services=services)
            continue

        if action == 2:
            services.providers.execute(
                command=ProviderCommand(
                    provider_id=provider_id,
                    action="credential_main",
                    values={"index": choice},
                )
            )
            _refresh_active_api_session(pid=provider_id, active_api=active_api, services=services)
            continue

        if action == 3:
            bal = await overlays.ask_text(
                label=_(
                    key="api.key_balance_prompt",
                    current=_key_badge(item=current),
                ),
                shell=shell,
                ui=ui,
            )

            if not bal:
                continue

            if bal == ".":
                value = 0.0
            else:
                try:
                    value = float(bal.replace(",", "."))
                except ValueError:
                    continue

            services.providers.execute(
                command=ProviderCommand(
                    provider_id=provider_id,
                    action="credential_update",
                    values={"index": choice, "balance": value},
                )
            )
            continue

        if action == 4:
            if rpm:
                rpm_prompt = _(
                    key="api.key_rpm_current_prompt",
                    current=f"{rpm:g}",
                )
            else:
                rpm_prompt = _(key="api.key_rpm_prompt")

            raw = await overlays.ask_text(label=rpm_prompt, shell=shell, ui=ui)

            if not raw:
                continue

            if raw == "-":
                value = 0.0
            else:
                try:
                    value = float(raw.replace(",", "."))
                except ValueError:
                    continue

            if value < 0:
                continue

            services.providers.execute(
                command=ProviderCommand(
                    provider_id=provider_id,
                    action="credential_update",
                    values={"index": choice, "rpm": value},
                )
            )
            _refresh_active_api_session(pid=provider_id, active_api=active_api, services=services)
            continue

        if action == 5:
            await card_menu(
                items=[{"label": _(key="api.key_back"), "action": True}],
                title=_(key="api.key_title"),
                facts=[current["key"]],
                allow_back=True,
                shell=shell,
                ui=ui,
            )
            continue

        if action == 6:
            confirmed = await confirm_delete(
                question=_(
                    key="api.key_delete_q",
                    key_value=_mask_api_key(api_key=current["key"], ui=ui),
                ),
                shell=shell,
                ui=ui,
            )

            if confirmed:
                services.providers.execute(
                    command=ProviderCommand(
                        provider_id=provider_id,
                        action="credential_remove",
                        values={"index": choice},
                    )
                )
                _refresh_active_api_session(pid=provider_id, active_api=active_api, services=services)


async def _api_provider_detail(provider, active_api: str, *, services: FrontendServices, shell: "Shell", ui: UiDependencies):
    """Manage one provider and return any requested provider switch"""
    r = SlashResult()
    service = services.providers
    pid = provider.descriptor.id
    cursor = 0

    while True:
        provider = service.get_provider(provider_id=pid)

        if provider is None:
            return None

        is_active = pid == active_api
        credentials = service.credentials(provider_id=pid)
        is_oauth = provider.descriptor.capabilities.auth_kind == "oauth"
        auth_flow = service.get_auth_flow(provider_id=pid)
        has_key = auth_flow.authenticated or bool(credentials)
        cache_enabled = provider.prompt_cache and provider.descriptor.capabilities.prompt_cache.value != "none"

        if cache_enabled:
            cache_status = _(key="api.prompt_cache_on")
            cache_style = "success"
        else:
            cache_status = _(key="api.prompt_cache_off")
            cache_style = "muted"

        streaming_on = provider.streaming

        if streaming_on:
            streaming_status = _(key="api.streaming_on")
            streaming_style = "success"
        else:
            streaming_status = _(key="api.streaming_off")
            streaming_style = "muted"

        if is_oauth:
            if has_key:
                key_status = auth_flow.details.get("email") or _(key="api.chatgpt_connected")
            else:
                key_status = _(key="api.chatgpt_not_connected")
        elif has_key:
            key_status = _(key="api.credential_count", n=len(credentials))
        else:
            key_status = f"API key: {_(key='common.not_set')}"

        usage = service.usage(provider_id=pid).values
        balance_status = _(key="api.key_no_balance")

        if provider.descriptor.capabilities.usage_reporting:
            balance_status = format_provider_usage(usage=usage)
        elif usage.get("balance"):
            balance_status = f"{usage['balance']:g}$"

        default_model = provider.default_model

        if not default_model and provider.models:
            default_model = provider.models[0].model_id

        if default_model:
            hint = f"{_(key='menu.col_model').lower()}: {default_model}"
        else:
            hint = _(key="api.status_no_models")

        if is_active:
            use_label = _(key="api.switch_model")
            status = f"{ui.settings.get(key='menu_icons.enabled')} {_(key='common.active')}"
            status_style = "success"
        else:
            use_label = _(key="api.use")
            status = _(key="common.inactive")
            status_style = "muted"

        if has_key:
            key_style = "success"
        else:
            key_style = "warning"

        use_action = {
            "icon": ui.settings.get(key="menu_icons.enabled"),
            "icon_style": "success",
            "role": "success",
            "action": True,
            "label": use_label,
            "badge": hint,
        }
        models_action = {
            "icon": ui.settings.get(key="menu_icons.models"),
            "icon_style": "info",
            "action": True,
            "label": _(key="api.manage_models"),
            "badge": str(len(provider.models)),
        }
        provider_actions = [
            use_action,
            {
                "icon": ui.settings.get(key="menu_icons.router"),
                "icon_style": key_style,
                "action": True,
                "label": _(key="api.manage_keys"),
                "badge": key_status,
            },
            {
                "icon": ui.settings.get(key="menu_icons.edit"),
                "icon_style": "accent",
                "action": True,
                "label": _(key="api.edit_provider"),
                "hint": _(key="api.edit_provider_hint"),
            },
            models_action,
            {
                "icon": ui.settings.get(key="menu_icons.provider"),
                "icon_style": cache_style,
                "action": True,
                "label": _(key="api.prompt_cache"),
                "badge": cache_status,
                "badge_style": cache_style,
            },
            {
                "icon": ui.settings.get(key="menu_icons.limits"),
                "icon_style": streaming_style,
                "action": True,
                "label": _(key="api.streaming"),
                "badge": streaming_status,
                "badge_style": streaming_style,
            },
            {
                "icon": ui.settings.get(key="menu_icons.refresh"),
                "icon_style": "info",
                "action": True,
                "label": _(key="api.refresh_models"),
                "hint": _(key="api.refresh_hint"),
            },
            {
                "icon": ui.settings.get(key="menu_icons.delete"),
                "icon_style": "error",
                "role": "error",
                "action": True,
                "label": _(key="api.delete"),
                "hint": _(key="api.delete_permanent"),
            },
        ]

        if is_oauth:
            actions = [
                use_action,
                models_action,
                {
                    "icon": ui.settings.get(key="menu_icons.refresh"),
                    "icon_style": "info",
                    "action": True,
                    "label": _(key="api.refresh_models"),
                    "hint": _(key="api.refresh_hint"),
                },
                {
                    "icon": ui.settings.get(key="menu_icons.limits"),
                    "icon_style": streaming_style,
                    "action": True,
                    "label": _(key="api.streaming"),
                    "badge": streaming_status,
                    "badge_style": streaming_style,
                },
                {
                    "icon": ui.settings.get(key="menu_icons.delete"),
                    "icon_style": "error",
                    "role": "error",
                    "action": True,
                    "label": _(key="api.chatgpt_disconnect"),
                    "hint": key_status,
                },
            ]
            proxy_status = _(key="api.chatgpt_proxy_global")

            if provider.configuration.get("proxy"):
                proxy_status = _(key="api.chatgpt_proxy_custom")

            actions.append({
                "icon": ui.settings.get(key="menu_icons.edit"),
                "icon_style": "accent",
                "action": True,
                "label": _(key="api.chatgpt_proxy"),
                "badge": proxy_status,
            })
            title = provider.descriptor.name
        else:
            actions = provider_actions
            title = provider.descriptor.name

        facts = [provider.base_url, balance_status]

        if is_oauth:
            facts[1] = facts_line(key_status, balance_status, ui=ui)

        choice = await card_menu(
            current=cursor,
            items=actions,
            title=title,
            framed=True,
            status=status,
            status_style=status_style,
            facts=facts,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return None

        cursor = choice

        if choice == 0:
            if not has_key and provider.configuration.get("requires_auth", True):
                continue

            model_id = provider.default_model

            if not model_id and provider.models:
                model_id = provider.models[0].model_id

            if not model_id:
                continue

            r.switch_api = pid
            r.switch_api_model = model_id
            return r

        if is_oauth:
            if choice == 1:
                await _api_models_menu(provider_id=pid, services=services, shell=shell, ui=ui)
                continue

            if choice == 2:
                await api_sync_models(provider_id=pid, services=services, shell=shell, ui=ui)
                continue

            if choice == 3:
                if service.set_streaming(provider_id=pid, enabled=not streaming_on):
                    _refresh_active_api_session(pid=pid, active_api=active_api, services=services)

                continue

            if choice == 4:
                if await confirm_delete(question=_(key="api.chatgpt_disconnect_q"), shell=shell, ui=ui):
                    service.disconnect(provider_id=pid)
                    service.remove_provider(provider_id=pid)
                    _refresh_active_api_session(pid=pid, active_api=active_api, services=services)

                    if is_active:
                        services.settings.set_values(values={"active_api": "", "active_api_model": ""})
                        r.switch_api = ""
                        return r

                    return None

                continue

            if choice == 5:
                await _edit_oauth_proxy(provider_service=service, provider_id=pid, shell=shell, ui=ui)

                continue

        if choice == 1:
            await _api_keys_menu(provider_id=pid, active_api=active_api, services=services, shell=shell, ui=ui)
            continue

        if choice == 2:
            await _api_provider_edit(provider_id=pid, services=services, shell=shell, ui=ui)
            continue

        if choice == 3:
            await _api_models_menu(provider_id=pid, services=services, shell=shell, ui=ui)
            continue

        if choice == 4:
            if service.set_prompt_cache(provider_id=pid, enabled=not cache_enabled):
                if pid == active_api:
                    await services.runtime.refresh_active_model()

            continue

        if choice == 5:
            if service.set_streaming(provider_id=pid, enabled=not streaming_on):
                _refresh_active_api_session(pid=pid, active_api=active_api, services=services)

            continue

        if choice == 6:
            await api_sync_models(provider_id=pid, services=services, shell=shell, ui=ui)
            continue

        if choice == 7:
            if await confirm_delete(question=_(key="api.delete_provider_q", name=pid), shell=shell, ui=ui):
                if is_active:
                    services.settings.set_values(values={"active_api": "", "active_api_model": ""})
                    r.switch_api = ""

                service.execute(command=ProviderCommand(provider_id=pid, action="remove"))

                if r.switch_api is not None:
                    return r

            return None


async def _api_add_menu(*, services: FrontendServices, shell: "Shell", ui: UiDependencies) -> None:
    """Create a custom provider and import its available models"""

    name = await overlays.ask_text(label=f"{_(key='api.field_name')}:", shell=shell, ui=ui)

    if not name:
        return

    api_format = await _api_format_choice(services=services, shell=shell, ui=ui)

    if api_format is None:
        return

    service = services.providers
    template = next(
        template for template in service.templates()
        if template.format_label_key and template.api_format == api_format
    )
    suggested_url = template.base_url
    url_label = f"{_(key='api.field_base_url')}:"

    if suggested_url:
        url_label = f"{_(key='api.field_base_url')} ({suggested_url}):"

    base_url = await overlays.ask_text(label=url_label, shell=shell, ui=ui)

    if not base_url:
        return

    api_key = await overlays.ask_text(label=_(key="api.add_key_prompt"), password=True, shell=shell, ui=ui)

    if api_key is None:
        return

    provider = service.create_custom_provider(name=name, template_id=template.id, base_url=base_url, api_key=api_key)

    if not provider.descriptor.capabilities.model_discovery:
        return

    try:
        await with_spinner(
            label=_(key="api.fetching", provider=provider.descriptor.name),
            fn=partial(service.sync_models, provider_id=provider.descriptor.id),
            shell=shell,
            ui=ui,
        )
    except Exception as error:
        await card_menu(
            items=[{"label": _(key="common.ok")}],
            title=_(key="api.add_models_failed"),
            facts=[str(error)],
            wrap_facts=True,
            framed=True,
            shell=shell,
            ui=ui,
        )


async def _edit_oauth_proxy(*, provider_service, provider_id: str, shell: "Shell", ui: UiDependencies) -> None:
    """Save a masked proxy URL or return without changes on cancellation"""
    prompt = _(key="api.chatgpt_proxy_prompt")
    label = prompt

    while True:
        proxy = await overlays.ask_text(label=label, password=True, shell=shell, ui=ui)

        if proxy is None:
            return

        try:
            provider_service.update_provider(command=ProviderCommand(provider_id=provider_id, values={"proxy": proxy}))
        except ValueError:
            label = f"{_(key='proxy.invalid')}\n{prompt}"
        else:
            return


async def _connect_oauth_provider(provider_service, *, shell: "Shell", ui: UiDependencies) -> None:
    """Authenticate an OAuth provider and synchronize its model catalog"""
    template = next(
        template
        for template in provider_service.templates()
        if template.capabilities.auth_kind == "oauth"
    )
    provider_id = template.id
    suffix = 2

    while provider_service.get_provider(provider_id=provider_id) is not None:
        provider_id = f"{template.id}-{suffix}"
        suffix += 1

    provider_service.execute(command=ProviderCommand(
        provider_id=provider_id, action="template_create", values={"template_id": template.id, "name": provider_id},
    ))

    try:
        auth = await provider_service.authenticate(provider_id=provider_id)
    except RuntimeError as exc:
        provider_service.remove_provider(provider_id=provider_id)
        await card_menu(
            items=[],
            title=_(key="api.chatgpt_login_failed"),
            facts=[str(exc)],
            shell=shell,
            ui=ui,
        )
        return

    account_label = auth.details.get("email") or provider_id
    provider_service.update_provider(
        command=ProviderCommand(provider_id=provider_id, values={"name": f"{template.name} · {account_label}"})
    )

    try:
        await with_spinner(
            label=_(key="api.fetching", provider=template.name),
            fn=partial(provider_service.sync_models, provider_id=provider_id, replace=True),
            shell=shell,
            ui=ui,
        )
    except Exception as exc:
        await card_menu(
            items=[],
            title=_(key="api.refresh_models"),
            facts=[str(exc)],
            shell=shell,
            ui=ui,
        )


def _sync_all_models(replace: bool, *, services: FrontendServices) -> list[str]:
    """Refresh configured API providers concurrently and report each outcome"""
    service = services.providers
    providers = [provider for provider in service.list_providers() if provider.descriptor.capabilities.model_discovery]
    outcomes = []

    with ThreadPoolExecutor(max_workers=max(1, len(providers))) as pool:
        futures = [
            (
                provider.descriptor.name,
                pool.submit(
                    service.sync_models,
                    provider_id=provider.descriptor.id,
                    replace=replace,
                ),
            )
            for provider in providers
        ]

        for name, future in futures:
            try:
                result = future.result()
            except Exception as exc:
                outcomes.append(f"{name}: {exc}")
            else:
                outcomes.append(
                    f"{name}: +{len(result['added'])} / -{len(result['removed'])} / {result['total']}"
                )

    return outcomes


async def api_sync_models(provider_id: str | None = None, *, services: FrontendServices, shell: "Shell", ui: UiDependencies):
    """Choose a synchronization mode and refresh one or all API providers"""

    choice = await card_menu(
        items=[
            {
                "icon": ui.settings.get(key="menu_icons.add"),
                "icon_style": "accent",
                "label": _(key="api.refresh_add_only"),
                "hint": _(key="api.refresh_add_only_hint"),
            },
            {
                "icon": ui.settings.get(key="menu_icons.refresh"),
                "icon_style": "info",
                "label": _(key="api.refresh_replace"),
                "hint": _(key="api.refresh_replace_hint"),
            },
        ],
        title=_(key="api.refresh_models"),
        framed=True,
        shell=shell,
        ui=ui,
    )

    if choice is None:
        return

    if provider_id is not None:
        await with_spinner(
            label=_(key="api.fetching", provider=provider_id),
            fn=partial(
                services.providers.sync_models,
                provider_id=provider_id,
                replace=choice == 1,
            ),
            shell=shell,
            ui=ui,
        )
        return

    outcomes = await with_spinner(
        label=_(key="api.refresh_models"),
        fn=partial(_sync_all_models, services=services, replace=choice == 1),
        shell=shell,
        ui=ui,
    )
    await card_menu(items=[], title=_(key="api.refresh_models"), facts=outcomes, shell=shell, ui=ui)


async def _api_models_menu(provider_id: str, *, services: FrontendServices, shell: "Shell", ui: UiDependencies):
    """Manage configured models for one provider"""
    cursor = 0

    while True:
        provider = services.providers.get_provider(provider_id=provider_id)

        if provider is None:
            return

        items = [
            {
                "label": model.display_name,
                "hint": model.model_id,
                "badge": facts_line(
                    _ctx_short(n=model.context_window),
                    f"${model.input_price:.2f}/${model.output_price:.2f}", ui=ui,
                ),
                "checkable": True,
            }
            for model in provider.models
        ]
        items.append(
            {
                "icon": ui.settings.get(key="menu_icons.add"),
                "icon_style": "accent",
                "role": "accent",
                "label": _(key="api.add_model"),
                "checkable": False,
                "hint": _(key="api.add_model_hint"),
                "action": True,
                "divider_before": True,
            }
        )
        items.append(
            {
                "icon": ui.settings.get(key="menu_icons.delete"),
                "icon_style": "error",
                "role": "error",
                "label": _(key="api.delete_selected"),
                "checkable": False,
                "hint": _(key="api.delete_selected_hint"),
                "action": True,
            }
        )

        choice, checked = await card_menu(
            current=cursor,
            items=items,
            title=_(key="api.models_title", name=provider.descriptor.name),
            framed=True,
            facts=[f"{len(provider.models)}{current_ui_settings().get(key='symbols.separator')}{_(key='menu.model_subtitle')}"],
            multi=True,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice

        if choice == len(provider.models):
            await _api_model_add(provider_id=provider_id, services=services, shell=shell, ui=ui)
            continue

        if choice == len(provider.models) + 1:
            if checked and await confirm_delete(
                question=_(key="api.delete_selected_q", n=len(checked)),
                shell=shell,
                ui=ui,
            ):
                for idx in sorted(checked, reverse=True):
                    services.providers.execute(
                        command=ProviderCommand(
                            provider_id=provider_id,
                            action="model_remove",
                            values={"model_id": provider.models[idx].model_id},
                        )
                    )

            continue

        model = provider.models[choice]
        actions = [
            {"label": _(key="api.edit"), "hint": _(key="api.edit_hint"), "action": True},
            {"label": _(key="api.delete"), "hint": _(key="api.delete_remove"), "action": True},
        ]
        a = await card_menu(
            items=actions,
            title=model.display_name,
            framed=True,
            facts=[
                facts_line(
                    model.model_id,
                    f"${model.input_price:.2f}/${model.output_price:.2f}",
                    _ctx_short(n=model.context_window),
                    ui=ui,
                )
            ],
            shell=shell,
            ui=ui,
        )

        if a == 0:
            await _api_model_edit(provider_id=provider_id, model=model, services=services, shell=shell, ui=ui)
        elif a == 1 and await confirm_delete(
            question=_(key="api.delete_model_q", name=model.display_name),
            shell=shell,
            ui=ui,
        ):
            services.providers.execute(
                command=ProviderCommand(
                    provider_id=provider_id,
                    action="model_remove",
                    values={"model_id": model.model_id},
                )
            )

        continue
