from __future__ import annotations

import math

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.providers import ProviderCommand
from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import BUTTON_LABEL_LIMIT, PAGINATED_PAGE_SIZE
from necli.interfaces.telegram.input import ask_value, input_sequence
from necli.interfaces.telegram.keyboards import back_row, build_inline_keyboard
from necli.interfaces.telegram.menu_helpers import clamp_page
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.providers import refresh_active_session, show_providers
from necli.interfaces.telegram.view_helpers import clip, escape_html


def _parse_model_values(
    context: str,
    input_price: str,
    output_price: str,
    *,
    default_context: int,
    default_input_price: float,
    default_output_price: float,
) -> tuple[int, float, float]:
    """Parse editable numeric model values"""

    if context and context != "-":
        parsed_context = int(context)
    else:
        parsed_context = default_context

    if input_price and input_price != "-":
        parsed_input_price = float(input_price.replace(",", "."))
    else:
        parsed_input_price = default_input_price

    if output_price and output_price != "-":
        parsed_output_price = float(output_price.replace(",", "."))
    else:
        parsed_output_price = default_output_price

    if parsed_context <= 0 or not math.isfinite(parsed_input_price) or not math.isfinite(parsed_output_price) or parsed_input_price < 0 or parsed_output_price < 0:
        raise ValueError("Model context must be positive and prices cannot be negative")

    return parsed_context, parsed_input_price, parsed_output_price


async def show_provider_models(cb, provider_id: str, page: int = 0, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Display models configured for a provider"""
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is None:
        await show_providers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    total_pages = max(1, math.ceil(len(defn.models) / PAGINATED_PAGE_SIZE))
    page = clamp_page(page=page, total_pages=total_pages)
    chunk = defn.models[page * PAGINATED_PAGE_SIZE : (page + 1) * PAGINATED_PAGE_SIZE]
    rows = [
        [
            (
                clip(
                    text=f"🤖 {m.display_name} (${m.input_price:g}/${m.output_price:g})",
                    limit=BUTTON_LABEL_LIMIT + 6,
                ),
                f"prmsa:{provider_id}:{page * PAGINATED_PAGE_SIZE + i}",
            )
        ]
        for i, m in enumerate(chunk)
    ]
    arrows: list = []

    if page > 0:
        arrows.append((_(key="tgm.prev"), f"prms:{provider_id}:{page - 1}"))

    if page < total_pages - 1:
        arrows.append((_(key="tgm.next"), f"prms:{provider_id}:{page + 1}"))

    if arrows:
        rows.append(arrows)

    rows.append([(_(key="tgm.pmodel_add"), f"prmadd:{provider_id}")])
    rows.append(back_row(target=f"prdsel:{provider_id}", localization=localization))
    text = (
        f"🤖 <b>{_(key='tgm.pmodels_title', name=escape_html(value=defn.descriptor.name))}</b>\n"
        f"<i>{_(key='tgm.page', i=page + 1, n=total_pages)} · {len(defn.models)}</i>"
    )
    await bridge.edit_inline_message(
        callback_query=cb,
        text=text,
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def show_provider_model_actions(cb, provider_id: str, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Display actions for one provider model"""
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is None or not 0 <= index < len(defn.models):
        await show_provider_models(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    model = defn.models[index]
    lines = [
        f"🤖 <b>{escape_html(value=model.display_name)}</b>",
        f"<code>{escape_html(value=model.model_id)}</code>",
        (f"${model.input_price:g}/${model.output_price:g} · {model.context_window // 1000}K"),
    ]
    rows = [
        [(_(key="tgm.pm_edit"), f"prmedit:{provider_id}:{index}")],
        [(_(key="tgm.pm_remove"), f"prmdelask:{provider_id}:{index}")],
        back_row(target=f"prms:{provider_id}:{index // PAGINATED_PAGE_SIZE}", localization=localization),
    ]
    await bridge.edit_inline_message(
        callback_query=cb,
        text="\n".join(lines),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def delete_provider_model(cb, provider_id: str, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Delete one model from a provider"""
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is not None and 0 <= index < len(defn.models):
        services.providers.execute(
            command=ProviderCommand(
                provider_id=provider_id,
                action="model_remove",
                values={"model_id": defn.models[index].model_id},
            )
        )
        await refresh_active_session(services=services)

    await show_provider_models(cb=cb, provider_id=provider_id, page=index // PAGINATED_PAGE_SIZE, services=services, bridge=bridge, state=state, localization=localization)


async def _correct_model_values(*, answers, start, defaults, bridge, state, localization):
    """Re-prompt only invalid numeric fields, retaining the remaining answers"""
    hints = ("tgm.pm_ctx_hint", "tgm.pm_in_hint", "tgm.pm_out_hint")

    for offset, hint in enumerate(hints):
        while True:
            raw = answers[start + offset]

            try:
                value = defaults[offset]

                if raw and raw != "-":
                    if offset == 0:
                        value = int(raw)
                    else:
                        value = float(raw.replace(",", "."))

                if offset == 0:
                    if value <= 0:
                        raise ValueError
                elif not math.isfinite(value) or value < 0:
                    raise ValueError

                break
            except (ValueError, OverflowError):
                replacement = await ask_value(hint_html=f"{localization.t(key='params.invalid_number')}\n{localization.t(key=hint)}", bridge=bridge, state=state, localization=localization)

                if replacement is None:
                    return None

                answers[start + offset] = replacement

    return answers


async def add_provider_model_flow(cb, provider_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read and add a provider model"""
    _ = localization.t
    answers = await input_sequence(
        prompts=[
            f"➕ <b>{_(key='tgm.pmodel_add')}</b>\n{_(key='tgm.pm_id_hint')}",
            f"➕ <b>{_(key='tgm.pmodel_add')}</b>\n{_(key='tgm.pm_name_hint')}",
            f"➕ <b>{_(key='tgm.pmodel_add')}</b>\n{_(key='tgm.pm_ctx_hint')}",
            f"➕ <b>{_(key='tgm.pmodel_add')}</b>\n{_(key='tgm.pm_in_hint')}",
            f"➕ <b>{_(key='tgm.pmodel_add')}</b>\n{_(key='tgm.pm_out_hint')}",
        ],
        bridge=bridge,
        state=state,
        localization=localization,
    )

    if answers is None:
        await show_provider_models(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    answers = await _correct_model_values(answers=list(answers), start=2, defaults=(DEFAULT_CONTEXT_LIMIT, 0.0, 0.0), bridge=bridge, state=state, localization=localization)

    if answers is None:
        await show_provider_models(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    model_id, display, ctx_raw, price_in, price_out = answers

    if not model_id:
        await show_provider_models(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    try:
        context_window, input_price, output_price = _parse_model_values(
            context=ctx_raw,
            input_price=price_in,
            output_price=price_out,
            default_context=DEFAULT_CONTEXT_LIMIT,
            default_input_price=0.0,
            default_output_price=0.0,
        )
    except ValueError:
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="params.invalid_number"),
            show_alert=True,
        )
        await show_provider_models(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    model_name = model_id

    if display and display != "-":
        model_name = display

    services.providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="model_add",
            values={
                "model_id": model_id,
                "display_name": model_name,
                "context_window": context_window,
                "input_price": input_price,
                "output_price": output_price,
            },
        )
    )
    await refresh_active_session(services=services)
    await show_provider_models(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)


async def edit_provider_model_flow(cb, provider_id: str, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read and update one provider model"""
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is None or not 0 <= index < len(defn.models):
        await show_provider_models(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    model = defn.models[index]
    head = f"✏️ <code>{escape_html(value=model.model_id)}</code>\n"
    answers = await input_sequence(
        prompts=[
            head + _(key="tgm.pm_name_hint"),
            head + _(key="tgm.pm_ctx_hint"),
            head + _(key="tgm.pm_in_hint"),
            head + _(key="tgm.pm_out_hint"),
        ],
        bridge=bridge,
        state=state,
        localization=localization,
    )

    if answers is None:
        await show_provider_model_actions(cb=cb, provider_id=provider_id, index=index, services=services, bridge=bridge, state=state, localization=localization)
        return

    answers = await _correct_model_values(answers=list(answers), start=1, defaults=(model.context_window, model.input_price, model.output_price), bridge=bridge, state=state, localization=localization)

    if answers is None:
        await show_provider_model_actions(cb=cb, provider_id=provider_id, index=index, services=services, bridge=bridge, state=state, localization=localization)
        return

    display, ctx_raw, price_in, price_out = answers

    try:
        context_window, input_price, output_price = _parse_model_values(
            context=ctx_raw,
            input_price=price_in,
            output_price=price_out,
            default_context=model.context_window,
            default_input_price=model.input_price,
            default_output_price=model.output_price,
        )
    except ValueError:
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="params.invalid_number"),
            show_alert=True,
        )
        await show_provider_model_actions(cb=cb, provider_id=provider_id, index=index, services=services, bridge=bridge, state=state, localization=localization)
        return

    model_name = model.display_name

    if display and display != "-":
        model_name = display
    services.providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="model_add",
            values={
                "model_id": model.model_id,
                "display_name": model_name,
                "context_window": context_window,
                "input_price": input_price,
                "output_price": output_price,
            },
        )
    )
    await refresh_active_session(services=services)
    await show_provider_model_actions(cb=cb, provider_id=provider_id, index=index, services=services, bridge=bridge, state=state, localization=localization)
