use super::{
    bridge::{IncomingMessage, TelegramBridge},
    event_mirror::format_provider_status,
    keyboards::{build_inline_keyboard, Rows},
    projection::TelegramProjection,
    view_helpers::escape_html,
};
use crate::{
    application::frontend::runtime::FrontendRuntimeService,
    interfaces::shared::formatting::format_tokens,
};
use parking_lot::Mutex;
use serde_json::{json, Value};

pub fn _progress_bar(value: f64, limit: f64, width: usize) -> String {
    if limit <= 0. {
        return "—".repeat(width);
    }
    let n = ((value / limit).clamp(0., 1.) * width as f64).round_ties_even() as usize;
    format!("{}{}", "▰".repeat(n), "▱".repeat(width - n))
}
pub fn _token_line(cache: i64, input: i64, output: i64) -> String {
    format!(
        "♻{} · ⬆️ {} · ⬇️ {}",
        format_tokens(cache),
        format_tokens(input - cache),
        format_tokens(output)
    )
}
pub fn format_status(
    b: &TelegramBridge,
    projection: &Mutex<TelegramProjection>,
) -> Result<String, String> {
    let runtime = b.services.runtime()?;
    let Some(session) = runtime.session() else {
        return Ok(b.t("tgm.stop_none"));
    };
    let selection = runtime.agent_run().model();
    let providers = b
        .services
        .providers
        .as_ref()
        .ok_or("Missing provider service")?;
    let provider = providers.get_provider(&selection.provider_id);
    let limit = provider
        .as_ref()
        .and_then(|provider| {
            provider
                .models
                .iter()
                .find(|m| m.model_id == selection.model_id)
        })
        .map_or(0, |m| m.context_window);
    let (waiting, routed) = {
        let p = projection.lock();
        (
            p.working().is_some_and(|w| w.waiting),
            p.routed_provider(Some(&session), &selection.model_id)
                .to_string(),
        )
    };
    let key = if waiting {
        "tgm.st_waiting_bg"
    } else if b.agent_busy() {
        "tgm.st_working"
    } else {
        "tgm.st_idle"
    };
    let t = |key: &str| b.t(key);
    let mut lines = vec![format!("⌛ {}", t(key))];
    let status = format_provider_status(
        providers,
        provider.as_ref(),
        &selection,
        &b.localization(),
        &routed,
        true,
        true,
    )?;
    if !status.is_empty() {
        lines.push(status)
    }
    let context = session.lock().context_tokens()?;
    lines.extend([
        format!(
            "🧠 {}: <code>{}</code> {}/{}",
            t("tgm.st_context"),
            _progress_bar(context as f64, limit as f64, 10),
            format_tokens(context),
            if limit > 0 {
                format_tokens(limit)
            } else {
                "—".into()
            }
        ),
        String::new(),
        format!(
            "🚀 {}: <code>{}</code>",
            t("tgm.st_mode"),
            escape_html(runtime.mode())
        ),
        format!(
            "🤖 {}: <code>{}</code>",
            t("tgm.st_model"),
            escape_html(runtime.model_label())
        ),
        format!(
            "🔌 {}: <code>{}</code>",
            t("tgm.st_provider"),
            escape_html(if selection.provider_id.is_empty() {
                "—"
            } else {
                &selection.provider_id
            })
        ),
        format!(
            "📁 {}: <code>{}</code>",
            t("tgm.st_workdir"),
            escape_html(runtime.working_directory().display())
        ),
    ]);
    Ok(lines.join("\n"))
}
pub async fn show_status(
    b: &TelegramBridge,
    projection: &Mutex<TelegramProjection>,
    message_id: Option<i64>,
) -> Result<(), String> {
    let text = format_status(b, projection)?;
    let markup = build_inline_keyboard(&[vec![
        (b.t("tgm.btn_refresh_status"), "status:refresh".into()),
        (b.t("stats.title"), "status:stats:session:0:7".into()),
    ]]);
    if let Some(id) = message_id {
        b.edit_message_text_by_id(id, &text, markup, true).await;
    } else {
        b.send_immediate(&text, markup, true).await?;
    }
    Ok(())
}
pub fn mode_view(runtime: &FrontendRuntimeService, b: &TelegramBridge) -> (String, Rows) {
    let mut lines = vec![format!("🧩 <b>{}</b>", b.t("tgm.mode_title"))];
    let mut rows = vec![];
    for (mode, emoji) in [("agent", "🚀"), ("planning", "🧠"), ("swarm", "🔮")] {
        let mark = if mode == runtime.mode() { "● " } else { "" };
        lines.push(format!(
            "{emoji} <b>{mode}</b> — {}",
            escape_html(b.t(&format!("tgm.mode_desc_{mode}")))
        ));
        rows.push(vec![(
            format!("{emoji} {mark}{mode}"),
            format!("modeset:{mode}"),
        )])
    }
    (lines.join("\n"), rows)
}
pub async fn show_mode(cb: &Value, b: &TelegramBridge) -> Result<(), String> {
    let (text, rows) = mode_view(b.services.runtime()?, b);
    b.edit_inline_message(cb, &text, build_inline_keyboard(&rows))
        .await;
    Ok(())
}
pub async fn apply_mode(cb: &Value, new_mode: &str, b: &TelegramBridge) -> Result<(), String> {
    if !matches!(new_mode, "agent" | "planning" | "swarm") {
        b.answer_callback(cb, "Unknown mode", true).await;
        return Ok(());
    }
    b.services.runtime()?.set_mode(new_mode)?;
    b.answer_callback(
        cb,
        &b.translate("tgm.mode_switched", json!({"mode":new_mode})),
        false,
    )
    .await;
    show_mode(cb, b).await
}
pub fn _interrupt_run(runtime: &FrontendRuntimeService, b: &TelegramBridge) {
    runtime.hard_stop();
    let cancel = b.hooks.lock().cancel_active_turn.clone();
    if let Some(cancel) = cancel {
        cancel()
    }
}
pub async fn hard_stop(cb: &Value, b: &TelegramBridge) -> Result<(), String> {
    let runtime = b.services.runtime()?;
    let stop_background = {
        let ctx = runtime.agent_run().context();
        let ctx = ctx.lock();
        ctx.waiting_for_background || ctx.has_running_subagents()
    };
    _interrupt_run(runtime, b);
    if stop_background {
        queue_telegram_action("stop_background", None, b)?
    }
    b.answer_callback(cb, "", false).await;
    b.edit_inline_message(
        cb,
        &format!("■ <b>{}</b>", b.t("tgm.stop_hard")),
        Value::Null,
    )
    .await;
    Ok(())
}
pub fn soft_stop(runtime: &FrontendRuntimeService) -> bool {
    runtime.soft_stop()
}
pub fn queue_telegram_action(
    action: &str,
    placeholder: Option<i64>,
    b: &TelegramBridge,
) -> Result<(), String> {
    let (Some(queue), Some(chat_id), true) = (b.incoming_queue(), b.chat_id(), b.is_running())
    else {
        return Err("Telegram action queue is unavailable".into());
    };
    let mut text = format!("__tg_action__:{action}");
    if let Some(id) = placeholder {
        text.push_str(&format!(":{id}"))
    }
    queue.put_nowait(IncomingMessage {
        text,
        chat_id,
        ..Default::default()
    })
}
pub fn start_new_chat(runtime: &FrontendRuntimeService, b: &TelegramBridge) -> Result<(), String> {
    _interrupt_run(runtime, b);
    queue_telegram_action("new_chat", None, b)
}
