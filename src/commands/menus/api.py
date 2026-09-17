"""Manage API provider settings, credentials, OAuth connections, and models

Functions:
    _shorten_url - Formats a provider URL for compact menu display
    _ctx_short - Formats a context-window size for compact display
    _validate_int - Validates an optional integer text field
    _validate_float - Validates an optional floating-point text field
    _provider_rows - Builds provider rows for the provider selector
    _provider_menu - Opens the searchable provider selector
    api_interactive - Runs the top-level provider management workflow
    _api_model_add - Adds one model to a provider
    _api_model_edit - Edits one configured provider model
    _api_format_choice - Lets the user pick the provider API family
    _confirm_provider_url - Confirms the base URL after an API family switch
    _api_provider_edit - Edits one provider configuration
    _mask_api_key - Masks a credential for menu display
    _key_badge - Formats a credential status badge
    _refresh_active_api_session - Recreates the active provider session after configuration changes
    _prompt_cache_enabled - Returns whether provider prompt caching is enabled
    _api_keys_menu - Manages provider credentials
    _api_provider_detail - Manages one provider and its actions
    _api_add_menu - Adds a custom provider
    _connect_chatgpt - Runs the ChatGPT OAuth connection flow
    _ensure_chatgpt_provider - Ensures the ChatGPT provider configuration exists
    _sync_all_models - Refreshes provider catalogs concurrently and collects their outcomes
    api_sync_models - Prompts for a synchronization mode for one or all providers
    _api_models_menu - Manages configured provider models
"""

import re
from concurrent.futures import ThreadPoolExecutor
from functools import partial

import config
from apis.agent_adapter import create_api_session, get_api_session
from apis.chatgpt_auth import (
    ChatGPTAuthError,
    chatgpt_auth_status,
    clear_chatgpt_auth,
    login_chatgpt,
)
from apis.chatgpt_usage import (
    clear_chatgpt_usage_cache,
    format_chatgpt_usage,
    get_cached_chatgpt_usage,
    refresh_chatgpt_usage,
    schedule_connected_chatgpt_usage_refresh,
    subscribe_chatgpt_usage,
)
from apis.config import (
    add_api_config,
    add_api_credential,
    add_model_to_provider,
    get_api_credentials,
    get_provider_balance,
    list_api_configs,
    remove_api_config,
    remove_api_credential,
    remove_model_from_provider,
    set_api_credential_balance,
    set_api_credential_name,
    set_api_credential_rpm,
    set_main_api_credential,
    set_provider_prompt_cache,
    update_api_credential_proxy,
)
from apis.model_discovery import sync_models
from apis.models import API_FORMAT_WIRING, SUPPORTED_API_FORMATS
from apis.providers.chatgpt_provider import chatgpt_models
from apis.registry import get_definition, list_providers, reload_providers
from commands.menus._style import (
    card_menu,
    confirm_delete,
    facts_line,
    with_spinner,
)
from config.constants import DEFAULT_CONTEXT_LIMIT
from config.i18n import t as _
from ui import overlays
from ui.menu import (
    ROW_INDENT,
    Palette,
    _normalize_panel_key,
    _run_panel,
    cell,
    cell_width,
    more_note,
    overlay_rows,
    render_width,
    row_line,
    scroll_window,
    search_line,
    section_line,
)
from ui.overlays import key_hints, refresh_active_panel


def _shorten_url(url: str, max_len: int = 36) -> str:
    """Format a provider URL for compact menu display"""

    if not url:
        return "—"

    u = url.replace("https://", "").replace("http://", "")

    if len(u) <= max_len:
        return u

    return u[: max_len - 1] + "…"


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


def _provider_rows(providers: list, active_api: str) -> list[dict]:
    """Build provider rows for the provider selector"""
    rows = []

    for p in providers:
        models_count = len(p["models"])

        if p["id"] == active_api:
            badge, style = "● " + _(key="common.active"), "success"
        elif p["has_key"] and models_count:
            badge, style = _(key="common.ready"), "dim"
        elif not p["has_key"]:
            badge, style = _(key="api.status_no_key"), "error"
        else:
            badge, style = _(key="api.status_no_models"), "warning"

        balance = get_provider_balance(provider_id=p["id"])

        if p.get("type") == "chatgpt":
            balance_label = format_chatgpt_usage(usage=p.get("weekly_usage"))
        else:
            balance_label = "—"

            if balance:
                balance_label = f"{balance:g}$"

        model_count_label = "—"

        if models_count:
            model_count_label = str(models_count)

        rows.append(
            {
                "label": p["name"],
                "hint": _shorten_url(url=p.get("base_url") or ""),
                "models": model_count_label,
                "balance": balance_label,
                "badge": badge,
                "badge_style": style,
                "haystack": f"{p['name']} {p.get('base_url', '')}".casefold(),
            }
        )

    return rows


async def _provider_menu(
    providers: list,
    active_api: str,
    *,
    chatgpt_connected: bool = False,
    chatgpt_weekly_label: str = "",
) -> int | None:
    """Open the searchable provider selector"""
    visible_indices = [
        i for i, provider in enumerate(providers) if provider.get("type") != "chatgpt"
    ]
    visible_providers = [providers[i] for i in visible_indices]
    rows = _provider_rows(providers=visible_providers, active_api=active_api)
    total_providers = len(rows)
    query = ""

    order: list[int] = list(range(total_providers))
    version = 0
    layout_cache: dict = {}

    def _refilter(keep: int):
        """Filter provider rows and preserve a valid selection"""
        nonlocal order, version
        tokens = query.casefold().split()
        order = [
            i
            for i in range(total_providers)
            if not tokens or all(token in rows[i]["haystack"] for token in tokens)
        ]
        version += 1
        total = len(order) + 2
        return (True, min(keep, max(0, total - 1)), total)

    def _layout(width: int) -> tuple[int, int, int, int, int]:
        """Calculate provider-table column widths"""
        key = (width, version)
        cached = layout_cache.get(key)

        if cached is not None:
            return cached

        label_w = hint_w = 0
        models_w = cell_width(_(key="api.col_models"))
        balance_w = cell_width(_(key="api.col_balance"))
        badge_w = 0

        for i in order:
            r = rows[i]
            label_w = max(label_w, cell_width(r["label"]))
            hint_w = max(hint_w, cell_width(r["hint"]))
            models_w = max(models_w, cell_width(r["models"]))
            balance_w = max(balance_w, cell_width(r["balance"]))
            badge_w = max(badge_w, cell_width(r["badge"]))

        label_w = min(max(label_w, 1), 24)
        badge_space = 0

        if badge_w:
            badge_space = badge_w + 2

        free = width - ROW_INDENT - 1 - badge_space
        hint_w = max(0, min(hint_w, free - label_w - models_w - balance_w - 16))

        if hint_w < 8:
            hint_w = 0

        res = (label_w, hint_w, models_w, balance_w, badge_w)
        layout_cache[key] = res
        return res

    def render_fn(sel: int) -> str:
        """Render the provider selector"""
        pal = Palette()
        width = render_width()
        label_w, hint_w, models_w, balance_w, badge_w = _layout(width=width)
        total = len(order) + 2
        budget = max(3, overlay_rows(reserve=3))
        start, end, above, below = scroll_window(total, sel, budget)

        position_label = ""

        if total:
            position_label = f"{sel + 1}/{total}"

        lines = [
            section_line(
                text=_(key="api.title"),
                width=width,
                bold=True,
                right=position_label,
            ),
            search_line(query=query, width=width, placeholder=_(key="api.search_hint")),
        ]
        headings = [("  " + cell(value=_(key="api.col_name"), width=label_w), pal.dim)]

        if hint_w:
            headings.append(("  " + cell(value=_(key="api.col_url"), width=hint_w), pal.dim))

        headings.extend(
            [
                (
                    "  " + cell(value=_(key="api.col_models"), width=models_w, align="right"),
                    pal.dim,
                ),
                (
                    "  " + cell(value=_(key="api.col_balance"), width=balance_w, align="right"),
                    pal.dim,
                ),
            ]
        )

        if badge_w:
            headings.append(
                ("  " + cell(value=_(key="api.col_status"), width=badge_w, align="right"), pal.dim)
            )

        lines.append(row_line(cells=headings, width=width))

        if above:
            lines.append(more_note(above, up=True))

        for pos in range(start, end):
            if pos == 0:
                oauth_label = _(key="api.chatgpt_connect")
                oauth_hint = _(key="api.chatgpt_connect_hint")
                current_weekly_label = chatgpt_weekly_label

                if chatgpt_connected:
                    oauth_label = _(key="api.chatgpt_provider")
                    oauth_hint = _(key="api.chatgpt_manage_hint")

                if callable(chatgpt_weekly_label):
                    current_weekly_label = chatgpt_weekly_label()

                if chatgpt_connected and current_weekly_label:
                    oauth_hint = f"{oauth_hint} · {current_weekly_label}"

                lines.append(
                    row_line(
                        cells=[
                            ("◉ " + oauth_label, pal.success),
                            ("  " + oauth_hint, pal.dim),
                        ],
                        width=width,
                        selected=pos == sel,
                    )
                )
                continue

            if pos == len(order) + 1:
                lines.append(
                    row_line(
                        cells=[
                            ("+ " + _(key="api.add_provider"), pal.accent),
                            ("  " + _(key="api.add_hint"), pal.dim),
                        ],
                        width=width,
                        selected=pos == sel,
                    )
                )
                continue

            orig = order[pos - 1]
            r = rows[orig]
            is_active = orig < total_providers and visible_providers[orig]["id"] == active_api
            active_icon = "  "
            active_style = ""

            if is_active:
                active_icon = "● "
                active_style = pal.success

            cells = [
                (active_icon, pal.success),
                (cell(value=r["label"], width=label_w), active_style),
            ]

            if hint_w:
                cells.append(("  " + cell(value=r["hint"], width=hint_w), pal.dim))

            cells.append(
                ("  " + cell(value=r["models"], width=models_w, align="right"), pal.accent)
            )
            balance_style = pal.dim

            if r["balance"] != "—":
                balance_style = pal.warning

            cells.append(
                ("  " + cell(value=r["balance"], width=balance_w, align="right"), balance_style)
            )

            if badge_w:
                cells.append(
                    (
                        "  " + cell(value=r["badge"], width=badge_w, align="right"),
                        getattr(pal, r["badge_style"], pal.dim),
                    )
                )

            lines.append(row_line(cells=cells, width=width, selected=pos == sel))

        if below:
            lines.append(more_note(below, up=False))

        return "\n".join(lines)

    def on_key(key: str, sel: int):
        """Handle search text and escape behavior for the selector"""
        nonlocal query
        key = _normalize_panel_key(key=key)

        if key == "backspace":
            if query:
                query = query[:-1]

            return _refilter(sel)

        if key == "escape":
            if query:
                query = ""
                return _refilter(sel)

            return (False, sel, len(order) + 2)

        if len(key) == 1 and key.isprintable():
            query += key
            return _refilter(0)

        return None

    total = len(order) + 2
    initial_pos = 0

    for pos, orig in enumerate(order):
        if orig < total_providers and visible_providers[orig]["id"] == active_api:
            initial_pos = pos + 1
            break

    result_pos = await _run_panel(
        render_fn=render_fn,
        hint_text=key_hints(
            ("type", "to search"), ("↑↓", "move"), ("enter", "open"), ("esc", "close")
        ),
        total=total,
        initial_selected=initial_pos,
        on_key=on_key,
    )

    if result_pos is None:
        return None

    if result_pos == 0:
        return -1

    if result_pos >= len(order) + 1:
        return len(providers)

    return visible_indices[order[result_pos - 1]]


async def api_interactive():
    """Run the top-level provider management workflow"""
    from commands.slash import SlashResult

    r = SlashResult()

    while True:
        active_api = config.get("active_api", "")
        oauth_status = chatgpt_auth_status()
        weekly_state = {"label": ""}
        unsubscribe_usage = None

        if oauth_status.get("authenticated"):
            weekly_state["label"] = format_chatgpt_usage(usage=get_cached_chatgpt_usage())

            def _update_usage(usage: dict, _state: dict = weekly_state) -> None:
                """Update the provider selector after usage refresh"""
                _state["label"] = format_chatgpt_usage(usage=usage)
                refresh_active_panel()

            unsubscribe_usage = subscribe_chatgpt_usage(listener=_update_usage)
            schedule_connected_chatgpt_usage_refresh()

        providers = list_providers()

        try:
            choice = await _provider_menu(
                providers=providers,
                active_api=active_api,
                chatgpt_connected=bool(oauth_status.get("authenticated")),
                chatgpt_weekly_label=partial(weekly_state.__getitem__, "label"),
            )
        finally:
            if unsubscribe_usage is not None:
                unsubscribe_usage()

        if choice is None:
            return r

        if choice == -1:
            if not oauth_status.get("authenticated"):
                await _connect_chatgpt()
                reload_providers()
                continue

            _ensure_chatgpt_provider()
            reload_providers()
            providers = list_providers()
            chatgpt = next((p for p in providers if p.get("type") == "chatgpt"), None)

            if chatgpt is None:
                continue

            defn = get_definition(provider_id=chatgpt["id"])
            proxy = ""

            if defn is not None:
                proxy = defn.proxy

            await refresh_chatgpt_usage(force=True, proxy=proxy)
            chatgpt = next((p for p in list_providers() if p.get("type") == "chatgpt"), chatgpt)
            result = await _api_provider_detail(
                provider=chatgpt,
                active_api=active_api,
            )

            if result is not None:
                return result

            continue

        if choice == len(providers):
            await _api_add_menu()
            reload_providers()
            continue

        provider = providers[choice]

        if provider.get("type") == "chatgpt" and provider.get("has_key"):
            defn = get_definition(provider_id=provider["id"])
            proxy = ""

            if defn is not None:
                proxy = defn.proxy

            await refresh_chatgpt_usage(force=True, proxy=proxy)
            providers = list_providers()
            provider = next((p for p in providers if p["id"] == provider["id"]), provider)

        result = await _api_provider_detail(
            provider=provider,
            active_api=active_api,
        )

        if result is not None:
            return result


async def _api_model_add(provider_id: str):
    """Add one text model to a provider"""

    model_id = await overlays.ask_text(f"{_(key='api.field_model_id')}:")

    if not model_id:
        return

    display_name = await overlays.ask_text(f"{_(key='api.field_display_name')}:")

    if display_name is None:
        return

    ctx_str = await overlays.ask_text(
        f"{_(key='api.field_context_window')}:",
        default=str(DEFAULT_CONTEXT_LIMIT),
        validate=_validate_int,
    )

    if ctx_str is None:
        return

    in_str = await overlays.ask_text(
        f"{_(key='api.field_input_price')}:",
        default="0",
        validate=_validate_float,
    )

    if in_str is None:
        return

    out_str = await overlays.ask_text(
        f"{_(key='api.field_output_price')}:",
        default="0",
        validate=_validate_float,
    )

    if out_str is None:
        return

    add_model_to_provider(
        provider_id=provider_id,
        model_id=model_id,
        display_name=display_name or model_id,
        context_window=int(ctx_str),
        input_price=float(in_str),
        output_price=float(out_str),
    )


async def _api_model_edit(provider_id: str, model):
    """Edit one configured provider model"""

    head = f"{model.display_name} · "
    display_name = await overlays.ask_text(
        f"{head}{_(key='api.field_display_name')}:",
        default=model.display_name,
    )

    if display_name is None:
        return

    ctx_str = await overlays.ask_text(
        f"{head}{_(key='api.field_context_window')}:",
        default=str(model.context_window),
        validate=_validate_int,
    )

    if ctx_str is None:
        return

    in_str = await overlays.ask_text(
        f"{head}{_(key='api.field_input_price')}:",
        default=str(model.input_price),
        validate=_validate_float,
    )

    if in_str is None:
        return

    out_str = await overlays.ask_text(
        f"{head}{_(key='api.field_output_price')}:",
        default=str(model.output_price),
        validate=_validate_float,
    )

    if out_str is None:
        return

    add_model_to_provider(
        provider_id=provider_id,
        model_id=model.id,
        display_name=display_name or model.display_name,
        context_window=int(ctx_str),
        input_price=float(in_str),
        output_price=float(out_str),
    )


async def _api_format_choice(current: str = "openai") -> str | None:
    """Let the user pick the provider API family"""
    label_keys = {
        "openai": ("api.type_openai", "api.type_openai_hint"),
        "anthropic": ("api.type_anthropic", "api.type_anthropic_hint"),
    }
    formats = [fmt for fmt in SUPPORTED_API_FORMATS if fmt in label_keys]
    items = []

    for fmt in formats:
        label_key, hint_key = label_keys[fmt]
        items.append({"label": _(key=label_key), "hint": _(key=hint_key)})

    preselect = 0

    if current in formats:
        preselect = formats.index(current)

    choice = await card_menu(
        items=items,
        title=_(key="api.select_type"),
        current=preselect,
    )

    if choice is None:
        return None

    return formats[choice]


async def _confirm_provider_url(base_url: str, suggested_url: str) -> str | None:
    """Confirm the base URL after an API family switch"""
    items = [{"label": _(key="api.keep_url"), "hint": base_url}]

    if suggested_url and suggested_url != base_url:
        items.append({"label": _(key="api.use_default_url"), "hint": suggested_url})

    choice = await card_menu(
        items=items,
        title=_(key="api.type_switch_title"),
        facts=[_(key="api.type_switch_url_warn")],
    )

    if choice is None:
        return None

    if choice == 1:
        return suggested_url

    return base_url


async def _api_provider_edit(provider_id: str):
    """Edit one provider configuration"""

    defn = get_definition(provider_id=provider_id)

    if not defn:
        return

    head = f"{defn.name} · "
    name = await overlays.ask_text(
        f"{head}{_(key='api.field_name')}:",
        default=defn.name,
    )

    if name is None:
        return

    current_format = (defn.api_format or "openai").strip().lower()

    if current_format not in API_FORMAT_WIRING:
        current_format = "openai"

    new_format = current_format

    if defn.type not in ("chatgpt", "router"):
        picked = await _api_format_choice(current=current_format)

        if picked is None:
            return

        new_format = picked

    suggested_url = API_FORMAT_WIRING[new_format]["base_url"]
    url_label = f"{head}{_(key='api.field_base_url')}:"

    if suggested_url:
        url_label = f"{head}{_(key='api.field_base_url')} ({suggested_url}):"

    base_url = await overlays.ask_text(
        url_label,
        default=defn.base_url,
    )

    if base_url is None:
        return

    if not base_url:
        base_url = defn.base_url

    if new_format != current_format:
        confirmed = await _confirm_provider_url(base_url=base_url, suggested_url=suggested_url)

        if confirmed is None:
            return

        base_url = confirmed

    add_api_config(
        provider_id=provider_id,
        name=name or defn.name,
        base_url=base_url or defn.base_url,
        provider_type=API_FORMAT_WIRING[new_format]["type"],
        api_format=new_format,
        models=[
            {
                "id": m.id,
                "display_name": m.display_name,
                "context_window": m.context_window,
                "input_price": m.input_price,
                "output_price": m.output_price,
            }
            for m in defn.models
        ],
        default_model=defn.default_model or "",
        default_headers=dict(getattr(defn, "default_headers", None) or {}),
        requires_auth=getattr(defn, "requires_auth", True),
        auth_header=getattr(defn, "auth_header", "Authorization"),
        auth_prefix=getattr(defn, "auth_prefix", "Bearer"),
        max_retries=getattr(defn, "max_retries", 3),
        timeout=getattr(defn, "timeout", 120),
        proxy=getattr(defn, "proxy", ""),
        extra=dict(getattr(defn, "extra", None) or {}),
    )
    reload_providers()
    _refresh_active_api_session(
        pid=provider_id,
        active_api=config.get_active_api(),
    )


def _mask_api_key(api_key: str) -> str:
    """Mask a credential for menu display"""

    if len(api_key) <= 10:
        return "•" * len(api_key)

    return f"{api_key[:6]}…{api_key[-4:]}"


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

    return " · ".join(parts)


def _refresh_active_api_session(pid: str, active_api: str) -> None:
    """Recreate the active provider session after configuration changes"""

    if pid != active_api:
        return

    existing = get_api_session()

    if existing:
        create_api_session(provider_id=pid, model_id=existing.model_id)


def _prompt_cache_enabled(defn) -> bool:
    """Return whether prompt caching is enabled for one provider"""

    extra = getattr(defn, "extra", None) or {}
    enabled = extra.get("prompt_cache", getattr(defn, "type", "") == "anthropic")

    if not isinstance(enabled, bool):
        raise ValueError(f"Invalid prompt_cache value: {enabled!r}")

    return enabled


async def _api_keys_menu(provider_id: str, active_api: str) -> None:
    """Manage credentials for one provider"""

    while True:
        credentials = get_api_credentials(provider_id=provider_id)
        items = []

        for item in credentials:
            if item.get("main"):
                icon = "★"
            else:
                icon = " "

            if item.get("name"):
                label = item["name"]
                hint = _mask_api_key(api_key=item["key"])
            else:
                label = _mask_api_key(api_key=item["key"])
                hint = ""

            items.append(
                {
                    "icon": icon,
                    "icon_style": "warning",
                    "label": label,
                    "hint": hint,
                    "badge": _key_badge(item=item),
                    "badge_style": "dim",
                }
            )

        items.append(
            {
                "icon": "+",
                "icon_style": "accent",
                "role": "accent",
                "label": _(key="api.add_key"),
                "hint": _(key="api.add_key_hint"),
                "action": True,
            }
        )
        choice = await card_menu(
            items=items,
            title=_(key="api.keys_title", name=provider_id),
            facts=[_(key="api.keys_count", n=len(credentials))],
        )

        if choice is None:
            return

        if choice == len(credentials):
            api_key = await overlays.ask_text(
                label=f"{_(key='api.field_api_key')}:",
                password=True,
            )

            if not api_key:
                continue

            name = await overlays.ask_text(label=_(key="api.key_name_optional"))

            if name is None:
                continue

            proxy = await overlays.ask_text(label=_(key="api.key_proxy_optional"))

            if proxy is None:
                continue

            add_api_credential(
                provider_id=provider_id,
                api_key=api_key,
                proxy=proxy,
                name=name,
            )
            reload_providers()
            _refresh_active_api_session(pid=provider_id, active_api=active_api)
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
                "icon": "✎",
                "icon_style": "accent",
                "action": True,
                "label": _(key="api.key_rename"),
                "hint": name_hint,
            },
            {
                "icon": "⇄",
                "icon_style": "info",
                "action": True,
                "label": _(key="api.key_change_proxy"),
                "hint": proxy_hint,
            },
            {
                "icon": "★",
                "icon_style": "warning",
                "action": True,
                "label": _(key="api.key_make_primary"),
                "hint": _(key="api.key_primary_hint"),
            },
            {
                "icon": "$",
                "icon_style": "success",
                "action": True,
                "label": _(key="api.key_balance"),
                "hint": _key_badge(item=current),
            },
            {
                "icon": "#",
                "icon_style": "purple",
                "action": True,
                "label": _(key="api.key_rpm"),
                "hint": rpm_hint,
            },
            {
                "icon": "◉",
                "icon_style": "warning",
                "action": True,
                "label": _(key="api.key_show"),
                "hint": _(key="api.key_show_hint"),
            },
            {
                "icon": "×",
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
            title=current["name"] or _mask_api_key(api_key=current["key"]),
            status=status,
            status_style="warning",
            facts=[
                facts_line(
                    _mask_api_key(api_key=current["key"]),
                    _key_badge(item=current),
                )
            ],
        )

        if action is None:
            continue

        if action == 0:
            name = await overlays.ask_text(
                label=_(key="api.key_rename_prompt", current=name_hint)
            )

            if not name:
                continue

            if name == "-":
                name = ""

            set_api_credential_name(
                provider_id=provider_id,
                index=choice,
                name=name,
            )
            reload_providers()
            continue

        if action == 1:
            proxy = await overlays.ask_text(
                label=_(key="api.key_proxy_prompt", current=proxy_hint)
            )

            if not proxy:
                continue

            if proxy == "-":
                proxy = ""

            update_api_credential_proxy(
                provider_id=provider_id,
                index=choice,
                proxy=proxy,
            )
            reload_providers()
            _refresh_active_api_session(pid=provider_id, active_api=active_api)
            continue

        if action == 2:
            set_main_api_credential(provider_id=provider_id, index=choice)
            reload_providers()
            _refresh_active_api_session(pid=provider_id, active_api=active_api)
            continue

        if action == 3:
            bal = await overlays.ask_text(
                label=_(
                    key="api.key_balance_prompt",
                    current=_key_badge(item=current),
                )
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

            set_api_credential_balance(
                provider_id=provider_id,
                index=choice,
                balance=value,
            )
            reload_providers()
            continue

        if action == 4:
            if rpm:
                rpm_prompt = _(
                    key="api.key_rpm_current_prompt",
                    current=f"{rpm:g}",
                )
            else:
                rpm_prompt = _(key="api.key_rpm_prompt")

            raw = await overlays.ask_text(label=rpm_prompt)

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

            set_api_credential_rpm(
                provider_id=provider_id,
                index=choice,
                rpm=value,
            )
            reload_providers()
            _refresh_active_api_session(pid=provider_id, active_api=active_api)
            continue

        if action == 5:
            await card_menu(
                items=[{"label": _(key="api.key_back"), "action": True}],
                title=_(key="api.key_title"),
                facts=[current["key"]],
                allow_back=True,
            )
            continue

        if action == 6:
            confirmed = await confirm_delete(
                question=_(
                    key="api.key_delete_q",
                    key_value=_mask_api_key(api_key=current["key"]),
                )
            )

            if confirmed:
                remove_api_credential(provider_id=provider_id, index=choice)
                reload_providers()
                _refresh_active_api_session(pid=provider_id, active_api=active_api)


async def _api_provider_detail(provider: dict, active_api: str):
    """Manage one provider and return any requested provider switch"""

    from commands.slash import SlashResult

    r = SlashResult()
    pid = provider["id"]

    while True:
        defn = get_definition(provider_id=pid)

        if not defn:
            return None

        is_active = pid == active_api
        credentials = get_api_credentials(provider_id=pid)
        is_chatgpt = defn.type == "chatgpt"
        auth_status = {}

        if is_chatgpt:
            auth_status = chatgpt_auth_status()

            if auth_status.get("authenticated"):
                weekly_usage = get_cached_chatgpt_usage()
            else:
                weekly_usage = None
        else:
            weekly_usage = None

        if is_chatgpt:
            has_key = bool(auth_status.get("authenticated"))
        else:
            has_key = bool(credentials)

        cache_enabled = _prompt_cache_enabled(defn=defn)

        if cache_enabled:
            cache_status = _(key="api.prompt_cache_on")
            cache_style = "success"
        else:
            cache_status = _(key="api.prompt_cache_off")
            cache_style = "muted"

        if is_chatgpt:
            if has_key:
                key_status = auth_status.get("email") or _(key="api.chatgpt_connected")
            else:
                key_status = _(key="api.chatgpt_not_connected")
        else:
            if has_key:
                key_status = f"{len(credentials)} key(s)"
            else:
                key_status = f"API key: {_(key='common.not_set')}"

        if is_chatgpt and has_key:
            balance_status = format_chatgpt_usage(usage=weekly_usage)
        else:
            if any(credential.get("balance") for credential in credentials):
                balance_status = (
                    f"{sum(float(credential.get('balance') or 0) for credential in credentials):g}$"
                )
            else:
                balance_status = "no balance"

        model_names = ", ".join(m.display_name for m in defn.models) or _(key="common.none")

        default_model = defn.default_model

        if not default_model and defn.models:
            default_model = defn.models[0].id

        if default_model:
            hint = f"{_(key='menu.col_model').lower()}: {default_model}"
        else:
            hint = _(key="api.status_no_models")

        if is_active:
            use_label = _(key="api.switch_model")
            status = f"● {_(key='common.active')}"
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
            "icon": "●",
            "icon_style": "success",
            "role": "success",
            "action": True,
            "label": use_label,
            "hint": hint,
        }
        models_action = {
            "icon": "▦",
            "icon_style": "info",
            "action": True,
            "label": _(key="api.manage_models"),
            "hint": f"{len(defn.models)} {_(key='api.col_models').lower()}",
        }
        provider_actions = [
            use_action,
            {
                "icon": "◆",
                "icon_style": key_style,
                "action": True,
                "label": "Manage keys",
                "hint": f"{len(credentials)} key(s) · balance: {balance_status}",
            },
            {
                "icon": "✎",
                "icon_style": "accent",
                "action": True,
                "label": _(key="api.edit_provider"),
                "hint": _(key="api.edit_provider_hint"),
            },
            models_action,
            {
                "icon": "◉",
                "icon_style": cache_style,
                "action": True,
                "label": _(key="api.prompt_cache"),
                "hint": cache_status,
            },
            {
                "icon": "↻",
                "icon_style": "info",
                "action": True,
                "label": _(key="api.refresh_models"),
                "hint": _(key="api.refresh_hint"),
            },
            {
                "icon": "×",
                "icon_style": "error",
                "role": "error",
                "action": True,
                "label": _(key="api.delete"),
                "hint": _(key="api.delete_permanent"),
            },
        ]

        if is_chatgpt:
            actions = [
                use_action,
                models_action,
                {
                    "icon": "×",
                    "icon_style": "error",
                    "role": "error",
                    "action": True,
                    "label": _(key="api.chatgpt_disconnect"),
                    "hint": key_status,
                },
            ]
            title = _(key="api.chatgpt_provider")
        else:
            actions = provider_actions
            title = defn.name

        choice = await card_menu(
            items=actions,
            title=title,
            status=status,
            status_style=status_style,
            facts=[
                facts_line(f"id: {pid}", f"type: {defn.type}", defn.base_url),
                facts_line(key_status, f"balance: {balance_status}"),
                facts_line(
                    f"{_(key='api.prompt_cache')}: {cache_status}",
                    f"{_(key='api.col_models')}: {model_names}",
                ),
            ],
        )

        if choice is None:
            return None

        if choice == 0:
            if not has_key and defn.requires_auth:
                continue

            model_id = defn.default_model

            if not model_id and defn.models:
                model_id = defn.models[0].id

            if not model_id:
                continue

            config.set_active_api(provider_id=pid)
            config.set_active_api_model(model_id=model_id)
            r.switch_api = pid
            r.switch_api_model = model_id
            return r

        if is_chatgpt:
            if choice == 1:
                await _api_models_menu(provider_id=pid)
                reload_providers()
                continue

            if choice == 2:
                if await confirm_delete(question=_(key="api.chatgpt_disconnect_q")):
                    clear_chatgpt_auth()
                    clear_chatgpt_usage_cache()
                    _refresh_active_api_session(pid=pid, active_api=active_api)

                    if is_active:
                        config.set_active_api(provider_id="")
                        config.set_active_api_model(model_id="")
                        r.switch_api = ""
                        return r

                    return None

                continue

        if choice == 1:
            await _api_keys_menu(provider_id=pid, active_api=active_api)
            reload_providers()
            continue

        if choice == 2:
            await _api_provider_edit(provider_id=pid)
            reload_providers()
            continue

        if choice == 3:
            await _api_models_menu(provider_id=pid)
            reload_providers()
            continue

        if choice == 4:
            if set_provider_prompt_cache(provider_id=pid, enabled=not cache_enabled):
                reload_providers()
                _refresh_active_api_session(pid=pid, active_api=active_api)

            continue

        if choice == 5:
            await api_sync_models(provider_id=pid)
            reload_providers()
            continue

        if choice == 6:
            if await confirm_delete(question=_(key="api.delete_provider_q", name=pid)):
                if is_active:
                    config.set_active_api(provider_id="")
                    config.set_active_api_model(model_id="")
                    r.switch_api = ""

                remove_api_config(provider_id=pid)
                reload_providers()

                if r.switch_api is not None:
                    return r

            return None


async def _api_add_menu():
    """Add a custom provider with an explicit API family choice"""

    name = await overlays.ask_text(label=f"{_(key='api.field_name')}:")

    if not name:
        return

    api_format = await _api_format_choice()

    if api_format is None:
        return

    suggested_url = API_FORMAT_WIRING[api_format]["base_url"]
    url_label = f"{_(key='api.field_base_url')}:"

    if suggested_url:
        url_label = f"{_(key='api.field_base_url')} ({suggested_url}):"

    base_url = await overlays.ask_text(label=url_label)

    if base_url is None:
        return

    if not base_url:
        return

    # Match characters outside the lowercase provider identifier alphabet
    pid = re.sub(r"[^a-z0-9_-]", "", name.lower().replace(" ", "_"))

    if not pid:
        pid = "custom"

    add_api_config(
        provider_id=pid,
        name=name,
        base_url=base_url,
        provider_type=API_FORMAT_WIRING[api_format]["type"],
        api_format=api_format,
    )


async def _connect_chatgpt() -> None:
    """Run the ChatGPT OAuth connection flow"""

    _ensure_chatgpt_provider()

    try:
        await login_chatgpt()
    except ChatGPTAuthError as exc:
        await card_menu(
            items=[],
            title=_(key="api.chatgpt_login_failed"),
            facts=[str(exc)],
        )


def _ensure_chatgpt_provider() -> None:
    """Ensure the ChatGPT provider configuration exists"""

    models = chatgpt_models()
    existing = next(
        (provider for provider in list_api_configs() if provider.get("id") == "chatgpt"),
        None,
    )

    if existing is not None:
        reload_providers()
        return

    add_api_config(
        provider_id="chatgpt",
        name="ChatGPT OAuth",
        base_url="https://chatgpt.com/backend-api/codex",
        provider_type="chatgpt",
        api_format="openai",
        models=models,
        default_model="gpt-5.6-sol",
    )
    reload_providers()


def _sync_all_models(replace: bool) -> list[str]:
    """Refresh configured API providers concurrently and report each outcome"""
    providers = [provider for provider in list_providers() if provider["type"] != "chatgpt"]
    outcomes = []

    with ThreadPoolExecutor(max_workers=max(1, len(providers))) as pool:
        futures = [
            (provider["name"], pool.submit(sync_models, provider_id=provider["id"], replace=replace))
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


async def api_sync_models(provider_id: str | None = None):
    """Choose a synchronization mode and refresh one or all API providers"""

    choice = await card_menu(
        items=[
            {
                "icon": "+",
                "icon_style": "accent",
                "label": _(key="api.refresh_add_only"),
                "hint": _(key="api.refresh_add_only_hint"),
            },
            {
                "icon": "↻",
                "icon_style": "info",
                "label": _(key="api.refresh_replace"),
                "hint": _(key="api.refresh_replace_hint"),
            },
        ],
        title=_(key="api.refresh_models"),
    )

    if choice is None:
        return

    if provider_id is not None:
        await with_spinner(
            label=_(key="api.fetching", provider=provider_id),
            fn=partial(sync_models, provider_id=provider_id, replace=choice == 1),
        )
        return

    outcomes = await with_spinner(
        label=_(key="api.refresh_models"),
        fn=partial(_sync_all_models, replace=choice == 1),
    )
    await card_menu(items=[], title=_(key="api.refresh_models"), facts=outcomes)


async def _api_models_menu(provider_id: str):
    """Manage configured models for one provider"""

    while True:
        reload_providers()
        defn = get_definition(provider_id=provider_id)

        if not defn:
            return

        items = [
            {
                "label": m.display_name,
                "hint": m.id,
                "cols": [
                    f"${m.input_price:.2f}",
                    f"${m.output_price:.2f}",
                    _ctx_short(n=m.context_window),
                ],
            }
            for m in defn.models
        ]
        items.append(
            {
                "icon": "+",
                "icon_style": "accent",
                "role": "accent",
                "label": _(key="api.add_model"),
                "hint": _(key="api.add_model_hint"),
                "action": True,
            }
        )
        items.append(
            {
                "icon": "×",
                "icon_style": "error",
                "role": "error",
                "label": _(key="api.delete_selected"),
                "hint": _(key="api.delete_selected_hint"),
                "action": True,
            }
        )

        choice, checked = await card_menu(
            items=items,
            title=_(key="api.models_title", name=defn.name),
            facts=[f"{len(defn.models)} · {_(key='menu.model_subtitle')}"],
            multi=True,
        )

        if choice is None:
            return

        if choice == len(defn.models):
            await _api_model_add(provider_id=provider_id)
            continue

        if choice == len(defn.models) + 1:
            if checked and await confirm_delete(
                question=_(key="api.delete_selected_q", n=len(checked))
            ):
                for idx in sorted(checked, reverse=True):
                    remove_model_from_provider(
                        provider_id=provider_id,
                        model_id=defn.models[idx].id,
                    )

            continue

        model = defn.models[choice]
        actions = [
            {"label": _(key="api.edit"), "hint": _(key="api.edit_hint"), "action": True},
            {"label": _(key="api.delete"), "hint": _(key="api.delete_remove"), "action": True},
        ]
        a = await card_menu(
            items=actions,
            title=model.display_name,
            facts=[
                facts_line(
                    model.id,
                    f"${model.input_price:.2f}/${model.output_price:.2f}",
                    _ctx_short(n=model.context_window),
                )
            ],
        )

        if a == 0:
            await _api_model_edit(provider_id=provider_id, model=model)
        elif a == 1 and await confirm_delete(
            question=_(key="api.delete_model_q", name=model.display_name)
        ):
            remove_model_from_provider(provider_id=provider_id, model_id=model.id)

        continue
