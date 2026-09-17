"""Implement Telegram model selection menus

Functions:
    _collect_models: Collects enabled models in provider order
    _is_active_model: Checks whether a model is active
    _models_view: Refreshes model entries and pagination
    _models_text: Renders the model list heading
    models_keyboard: Builds model list controls
    show_models: Displays the model list
    select_model: Selects a model or route entry
    flow_model_filter: Reads and applies a model filter
"""

from __future__ import annotations

import math

import config
from apis.models import ApiModelInfo
from apis.registry import get_definitions
from config.i18n import t as _
from config.logger import logger
from telegram.bridge import get_bridge
from telegram.constants import BUTTON_LABEL_LIMIT, MODEL_PAGE_SIZE
from telegram.input import ask_value
from telegram.keyboards import build_inline_keyboard
from telegram.menu_helpers import clamp_page, filter_entries
from telegram.menu_state import MENU
from telegram.providers import activate_model_runtime
from telegram.view_helpers import clip, escape_html


def _collect_models() -> list[tuple[str, ApiModelInfo]]:
    """Collect enabled models in active-provider-first order"""
    active = config.get_active_api()
    definitions = get_definitions()
    ordered = []

    if active in definitions:
        ordered.append(active)
    ordered += [provider_id for provider_id in definitions if provider_id != active]
    entries: list[tuple[str, ApiModelInfo]] = []

    for provider_id in ordered:
        definition = definitions.get(provider_id)

        if definition is None or not getattr(definition, "enabled", True):
            continue

        for model in definition.models:
            entries.append((provider_id, model))

    return entries


def _is_active_model(provider_id: str, model_id: str) -> bool:
    """Return whether a provider model is currently active"""
    return config.get_active_api() == provider_id and config.get_active_api_model() == model_id


def _models_view(page: int):
    """Refresh filtered model entries and return the valid page and page count"""
    entries = filter_entries(
        entries=_collect_models(),
        query=MENU.model_filter,
        haystack_of=lambda item: f"{item[0]} {item[1].id} {getattr(item[1], 'display_name', '')}",
    )
    MENU.model_entries = entries
    total_pages = max(1, math.ceil(len(entries) / MODEL_PAGE_SIZE))
    return clamp_page(page=page, total_pages=total_pages), total_pages


def _models_text(page: int, total_pages: int, count: int) -> str:
    """Render the model list heading and filter state"""
    lines = [
        f"🤖 <b>{_(key='tgm.models_title')}</b>",
        f"<i>{_(key='tgm.page', i=page + 1, n=total_pages)} · {count}</i>",
    ]

    if MENU.model_filter:
        lines.append(
            f"<i>{_(key='tgm.filter_active', query=escape_html(value=MENU.model_filter))}</i>"
        )

    return "\n".join(lines)


def models_keyboard(page: int, total_pages: int):
    """Build controls for the model list"""
    filter_label = _(key="tgm.filter_btn")

    if MENU.model_filter:
        filter_label += f": {clip(text=MENU.model_filter, limit=12)}"

    if MENU.route_pick_for is not None:
        rows = [[(_(key="tgm.back"), "menu:settings")]]
    else:
        rows = [
            [
                (filter_label, "mdlfilter"),
                (_(key="tgm.routers_btn"), "menu:routers"),
            ]
        ]

    chunk = MENU.model_entries[page * MODEL_PAGE_SIZE : (page + 1) * MODEL_PAGE_SIZE]

    for row_start in range(0, len(chunk), 2):
        row = []

        for chunk_index in range(row_start, min(row_start + 2, len(chunk))):
            provider_id, model = chunk[chunk_index]
            index = page * MODEL_PAGE_SIZE + chunk_index
            mark = ""

            if _is_active_model(provider_id=provider_id, model_id=model.id):
                mark = "● "
            row.append(
                (
                    mark
                    + clip(
                        text=f"{provider_id}:{model.display_name}",
                        limit=BUTTON_LABEL_LIMIT - 2,
                    ),
                    f"mdlsel:{index}",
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


async def show_models(cb, page: int = 0) -> None:
    """Display a paginated model list"""
    page, total_pages = _models_view(page=page)
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=_models_text(
            page=page,
            total_pages=total_pages,
            count=len(MENU.model_entries),
        ),
        reply_markup=models_keyboard(page=page, total_pages=total_pages),
    )


async def select_model(cb, index: int) -> None:
    """Select a model or append it to the route currently being created"""
    if not 0 <= index < len(MENU.model_entries):
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_(key="tgm.no_models"),
            show_alert=True,
        )
        return

    provider_id, model = MENU.model_entries[index]

    try:
        await activate_model_runtime(
            provider_id=provider_id,
            model_id=model.id,
            display_name=model.display_name,
        )
    except Exception as error:
        logger.opt(exception=True).warning(f"Telegram model switch failed: {error}")
        await get_bridge().answer_callback(
            callback_query=cb,
            text=f"{_(key='common.error')}: {error}",
            show_alert=True,
        )
        return

    await get_bridge().answer_callback(
        callback_query=cb,
        text=_(key="tgm.model_chosen", name=model.display_name),
    )
    await show_models(cb=cb)


async def flow_model_filter(cb) -> None:
    """Read and apply a model filter from Telegram"""
    query = await ask_value(
        hint_html=f"🔍 <b>{_(key='tgm.filter_btn')}</b>\n{_(key='tgm.filter_hint')}",
    )

    if query is None:
        await show_models(cb=cb)
        return

    normalized_query = query.strip()

    if normalized_query.lower() in ("-", "off"):
        MENU.model_filter = ""
    else:
        MENU.model_filter = normalized_query

    await show_models(cb=cb, page=0)
