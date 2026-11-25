from __future__ import annotations

import math
import secrets

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import BUTTON_LABEL_LIMIT, MODEL_PAGE_SIZE
from necli.interfaces.telegram.input import ask_value
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.menu_helpers import clamp_page, filter_entries
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.providers import activate_model_runtime
from necli.interfaces.telegram.view_helpers import clip, escape_html


def collect_models(*, services: FrontendServices):
    """Collect enabled models in active-provider-first order"""
    active = services.settings.get(key="active_api")
    providers = services.providers.list_providers()
    ordered = sorted(
        (provider for provider in providers if provider.enabled),
        key=lambda provider: provider.descriptor.id != active,
    )
    return [
        (provider.descriptor.id, model)
        for provider in ordered
        for model in provider.models
    ]


def _is_active_model(provider_id: str, model_id: str, *, services: FrontendServices) -> bool:
    """Return whether a provider model is currently active"""
    return services.settings.get(key="active_api") == provider_id and services.settings.get(key="active_api_model") == model_id


def _models_view(page: int, *, services: FrontendServices, state: TelegramMenuState):
    """Refresh filtered model entries and return the valid page and page count"""
    entries = filter_entries(
        entries=collect_models(services=services),
        query=state.model_filter,
        haystack_of=lambda item: f"{item[0]} {item[1].model_id} {item[1].display_name}",
    )
    state.model_entries = entries
    state.model_generation = secrets.token_hex(8)
    state.model_purpose = "m"

    if state.route_pick_for is not None:
        state.model_purpose = "r"

    total_pages = max(1, math.ceil(len(entries) / MODEL_PAGE_SIZE))
    return clamp_page(page=page, total_pages=total_pages), total_pages


def _models_text(page: int, total_pages: int, count: int, *, state: TelegramMenuState, localization: Localization) -> str:
    """Render the model list heading and filter state"""
    _ = localization.t
    lines = [
        f"🤖 <b>{_(key='tgm.models_title')}</b>",
        f"<i>{_(key='tgm.page', i=page + 1, n=total_pages)} · {count}</i>",
    ]

    if state.model_filter:
        lines.append(
            f"<i>{_(key='tgm.filter_active', query=escape_html(value=state.model_filter))}</i>"
        )

    guide = "tgm.models_guide"

    if state.route_pick_for is not None:
        guide = "tgm.route_model_guide"

    lines.extend(["", escape_html(value=_(key=guide))])
    return "\n".join(lines)


def models_keyboard(page: int, total_pages: int, *, services: FrontendServices, state: TelegramMenuState, localization: Localization):
    """Build controls for the model list"""
    _ = localization.t
    filter_label = _(key="tgm.filter_btn")

    if state.model_filter:
        filter_label += f": {clip(text=state.model_filter, limit=12)}"

    if state.route_pick_for is not None:
        rows = [[(_(key="tgm.back"), "mdlback")]]
    else:
        rows = [
            [
                (filter_label, "mdlfilter"),
                (_(key="tgm.routers_btn"), "menu:routers"),
            ]
        ]

    chunk = state.model_entries[page * MODEL_PAGE_SIZE : (page + 1) * MODEL_PAGE_SIZE]

    for row_start in range(0, len(chunk), 2):
        row = []

        for chunk_index in range(row_start, min(row_start + 2, len(chunk))):
            provider_id, model = chunk[chunk_index]
            index = page * MODEL_PAGE_SIZE + chunk_index
            mark = "🤖 "

            if _is_active_model(provider_id=provider_id, model_id=model.model_id, services=services):
                mark = "✅ "
            row.append(
                (
                    mark
                    + clip(
                        text=f"{provider_id}:{model.display_name}",
                        limit=BUTTON_LABEL_LIMIT - 2,
                    ),
                    f"mdlsel:{state.model_purpose}:{state.model_generation}:{index}",
                )
            )

        rows.append(row)

    arrows: list = []

    if page > 0:
        arrows.append((_(key="tgm.prev"), f"mdl:{page - 1}"))

    if page < total_pages - 1:
        arrows.append((_(key="tgm.next"), f"mdl:{page + 1}"))

    if arrows:
        rows.append(arrows)

    return build_inline_keyboard(rows=rows)


async def show_models(cb, page: int = 0, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Display a paginated model list"""
    page, total_pages = _models_view(page=page, services=services, state=state)
    await bridge.edit_inline_message(
        callback_query=cb,
        text=_models_text(
            page=page,
            total_pages=total_pages,
            count=len(state.model_entries),
            state=state,
            localization=localization,
        ),
        reply_markup=models_keyboard(page=page, total_pages=total_pages, services=services, state=state, localization=localization),
    )


async def select_model(cb, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Select a model or append it to the route currently being created"""
    _ = localization.t
    if not 0 <= index < len(state.model_entries):
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="tgm.no_models"),
            show_alert=True,
        )
        return

    provider_id, model = state.model_entries[index]

    try:
        await activate_model_runtime(
            provider_id=provider_id,
            model_id=model.model_id,
            display_name=model.display_name,
            services=services,
        )
    except Exception as error:
        state.diagnostics.record(level="warning", event_name="telegram_model_switch_failed", message=f"Telegram model switch failed: {error}", values={"exception": error})
        await bridge.answer_callback(
            callback_query=cb,
            text=f"{_(key='common.error')}: {error}",
            show_alert=True,
        )
        return

    await bridge.answer_callback(
        callback_query=cb,
        text=_(key="tgm.model_chosen", name=model.display_name),
    )
    await show_models(cb=cb, services=services, bridge=bridge, state=state, localization=localization)


async def flow_model_filter(cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read and apply a model filter from Telegram"""
    _ = localization.t
    query = await ask_value(
        hint_html=f"🔍 <b>{_(key='tgm.filter_btn')}</b>\n{_(key='tgm.filter_hint')}",
        bridge=bridge,
        state=state,
        localization=localization,
    )

    if query is None:
        await show_models(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    normalized_query = query.strip()

    if normalized_query.lower() in ("-", "off"):
        state.model_filter = ""
    else:
        state.model_filter = normalized_query

    await show_models(cb=cb, page=0, services=services, bridge=bridge, state=state, localization=localization)
