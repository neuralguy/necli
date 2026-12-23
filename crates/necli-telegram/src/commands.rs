//! Commands and callbacks are registered only after the transport is running.
use super::{
    bridge::TelegramBridge,
    callbacks::route_callback,
    event_mirror::format_plan,
    input::{ask_value, document_listener, text_listener, AskOptions, InputAction},
    keyboards::{
        back_row, bot_commands, build_inline_keyboard, build_main_keyboard,
        build_settings_keyboard, reply_aliases, sessions_button_labels, topic_link, Rows,
    },
    menu_helpers::show_inline_menu,
    menu_state::TelegramMenuState,
    parameters::settings_text,
    poll::TelegramPollInteraction,
    projection::TelegramProjection,
    remote_control::TelegramRemoteControl,
    sessions_menu::show_sessions,
    status::{mode_view, show_status, soft_stop, start_new_chat},
    view_helpers::escape_html,
};
use crate::{
    application::frontend::dependencies::FrontendServices,
    core::{model_mapper::truthy, ports::user_prompts::UserPromptRepository},
    infrastructure::{
        configuration::{lsp::LspConfig, mcp::McpConfig},
        integrations::runtime::IntegrationRuntime,
    },
    interfaces::shared::localization::Localization,
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::sync::Arc;
pub type TelegramServices = FrontendServices<IntegrationRuntime, McpConfig, LspConfig>;
pub type MenuResult<T = ()> = Result<T, String>;
#[derive(Clone)]
pub struct TelegramMenu {
    pub bridge: TelegramBridge,
    pub state: TelegramMenuState,
    pub services: Arc<TelegramServices>,
    pub projection: Arc<Mutex<TelegramProjection>>,
    pub poll: Arc<TelegramPollInteraction>,
    pub remote: Option<Arc<TelegramRemoteControl>>,
    pub user_prompts: Arc<dyn UserPromptRepository>,
}
impl TelegramMenu {
    pub fn t(&self, key: &str) -> String {
        self.bridge.t(key)
    }
    pub fn tr(&self, key: &str, args: Value) -> String {
        self.bridge.translate(key, args)
    }
    pub fn l(&self) -> Localization<'_> {
        self.bridge.localization()
    }
    pub fn flag(&self, key: &str, default: bool) -> bool {
        truthy(&self.services.settings.get(key, default.into()))
    }
    pub fn get(&self, key: &str) -> Value {
        self.services.settings.get(key, Value::Null)
    }
    pub fn set(&self, key: &str, value: impl Into<Value>) -> MenuResult {
        self.services.settings.set_value(key, value.into())
    }
    pub fn back(&self, target: &str) -> Vec<(String, String)> {
        back_row(target, &self.l())
    }
    pub async fn show(&self, cb: Option<&Value>, text: &str, rows: &Rows) -> MenuResult {
        show_inline_menu(&self.bridge, cb, text, build_inline_keyboard(rows)).await
    }
    pub async fn ask(&self, hint: &str, opts: AskOptions) -> MenuResult<Option<String>> {
        Ok(ask_value(hint, &self.bridge, &self.state, &self.l(), opts)
            .await?
            .and_then(InputAction::text))
    }
    pub async fn stale(&self, cb: &Value) -> MenuResult {
        self.bridge
            .answer_callback(cb, &self.t("tgm.stale_menu"), true)
            .await;
        Ok(())
    }
    pub async fn cmd_stop(&self) -> MenuResult {
        if !self.bridge.agent_busy() {
            self.bridge
                .say(&format!("<i>{}</i>", self.t("tgm.stop_none")))
                .await;
            return Ok(());
        }
        let runtime = &self.services.runtime;
        let key = if runtime.agent_run().context().lock().waiting_for_background
            && !runtime.turn_active()
        {
            "tgm.stop_background"
        } else {
            soft_stop(runtime);
            "tgm.stop_soft"
        };
        let generation = self.bridge.state.lock().turn_generation;
        self.show(
            None,
            &self.t(key),
            &vec![vec![(
                self.t("tgm.stop_interrupt"),
                format!("stop:hard:{generation}"),
            )]],
        )
        .await
    }
    pub async fn show_main_controls(&self) -> MenuResult {
        let text = format!(
            "<b>{}</b>\n{}: <code>{}</code>\n\n{}",
            self.t("tgm.start_title"),
            self.t("tgm.st_model"),
            escape_html(self.services.runtime.model_label()),
            self.t("tgm.start_hint")
        );
        let keyboard = build_main_keyboard(
            &self.l(),
            self.remote.is_some(),
            self.bridge.topics().is_some(),
        );
        self.bridge.send_immediate(&text, keyboard, true).await?;
        Ok(())
    }
    pub async fn cmd_start(&self) -> MenuResult {
        if self.bridge.topics().is_some() {
            self.bridge.remove_reply_keyboard().await
        }
        self.show_main_controls().await
    }
    pub async fn cmd_help(&self) -> MenuResult {
        let mut text = format!(
            "{}\n\n{}\n\n{}",
            self.t("tgm.help_text"),
            self.t("tgm.rich_help"),
            self.t("chat.direct_file_help")
        );
        let threaded = self.bridge.topics().is_some();
        if threaded {
            text.push_str(&format!("\n\n{}", self.t("tgm.topic_help")))
        }
        let keyboard = build_main_keyboard(&self.l(), self.remote.is_some(), threaded);
        self.bridge.send_immediate(&text, keyboard, true).await?;
        Ok(())
    }
    pub async fn cmd_plan(&self) -> MenuResult {
        let ctx = self.services.runtime.agent_run().context();
        let (mut plan, service) = {
            let ctx = ctx.lock();
            (ctx.plan(), ctx.plan_service.clone())
        };
        if plan.is_none() {
            if let Some(service) = service {
                plan = service.lock().load()?
            }
        }
        let text = match plan.filter(|p| !p.steps.is_empty()) {
            Some(plan) => format_plan(&plan, &self.l()),
            None => format!("<i>{}</i>", self.t("tgm.empty")),
        };
        self.bridge.send_immediate(&text, Value::Null, true).await?;
        Ok(())
    }
    pub async fn cmd_settings(&self) -> MenuResult {
        self.bridge
            .send_immediate(
                &settings_text(&self.bridge),
                build_settings_keyboard(self.bridge.silent_mode(), &self.l()),
                true,
            )
            .await?;
        Ok(())
    }
    pub async fn cmd_menu(&self) -> MenuResult {
        if self.bridge.topics().is_none() {
            self.cmd_settings().await
        } else {
            self.show_main_controls().await
        }
    }
    pub async fn cmd_new(&self) -> MenuResult {
        if let Some(topics) = self.bridge.topics() {
            let url = topics.open(&self.t("tgm.topic_new"), None).await?;
            self.bridge
                .send_immediate(
                    &self.t("tgm.new_chat_done"),
                    topic_link(&url, &self.l()),
                    true,
                )
                .await?;
            return Ok(());
        }
        start_new_chat(&self.services.runtime, &self.bridge)?;
        {
            let mut d = self.state.data.lock();
            d.session_generation.clear();
            d.session_entries.clear()
        }
        self.projection.lock().reset_round();
        Ok(())
    }
    pub async fn cmd_mode(&self) -> MenuResult {
        let (text, rows) = mode_view(&self.services.runtime, &self.bridge);
        self.show(None, &text, &rows).await
    }
    pub async fn cmd_silent(&self) -> MenuResult {
        let enabled = !self.bridge.silent_mode();
        self.bridge.set_silent_mode(enabled).await?;
        let key = if enabled {
            "tgm.silent_enabled"
        } else {
            "tgm.silent_disabled"
        };
        self.bridge
            .send_immediate(&format!("<b>{}</b>", self.t(key)), Value::Null, true)
            .await?;
        Ok(())
    }
    pub async fn cmd_compress(&self) -> MenuResult {
        let keyboard = build_inline_keyboard(&[vec![
            (self.t("tgm.btn_compress"), "compress:confirm".into()),
            (self.t("tgm.cancel_btn"), "compress:cancel".into()),
        ]]);
        if let Some(id) = self
            .bridge
            .send_immediate(&self.t("tgm.compress_confirm"), keyboard, true)
            .await?
        {
            self.state.data.lock().compression_prompt_id = Some(id)
        }
        Ok(())
    }
    async fn command(&self, cmd: &str) -> MenuResult {
        match cmd {
            "/start" => self.cmd_start().await,
            "/help" => self.cmd_help().await,
            "/new" => self.cmd_new().await,
            "/status" => show_status(&self.bridge, &self.projection, None).await,
            "/plan" => self.cmd_plan().await,
            "/export" => self.bridge.export_session(None).await,
            "/stop" => self.cmd_stop().await,
            "/compress" => self.cmd_compress().await,
            "/settings" => self.cmd_settings().await,
            "/menu" => self.cmd_menu().await,
            "/mode" => self.cmd_mode().await,
            "/silent" => self.cmd_silent().await,
            _ => Err("Unknown Telegram command".into()),
        }
    }
    async fn on_text(&self, text: String, ids: Vec<i64>) -> MenuResult<bool> {
        let sessions = sessions_button_labels().contains(&text.to_lowercase());
        let handled = text_listener(
            &text,
            Arc::new(self.bridge.clone()),
            &self.state,
            &self.l(),
            sessions,
            &ids,
        )
        .await?;
        if sessions {
            if self.bridge.topics().is_none() {
                show_sessions(&self.bridge, &self.state).await?
            } else {
                self.bridge.remove_reply_keyboard().await
            }
            return Ok(true);
        }
        Ok(handled)
    }
    async fn on_callback(&self, data: String, cb: Value) -> MenuResult {
        let handled = [
            "sessions:",
            "compress:",
            "cfg:",
            "cfginput:",
            "mdlsel:m:",
            "poll:",
            "modeset:",
            "language:",
            "taskv:",
            "stop:hard:",
        ]
        .iter()
        .any(|prefix| data.starts_with(prefix))
            || data.starts_with("prda:") && data.ends_with(":activate");
        if !handled {
            let bridge = self.bridge.clone();
            let query = cb.clone();
            self.state.spawn(async move {
                bridge.answer_callback(&query, "", false).await;
                Ok(())
            })?;
        }
        let result = async {
            if data == "home:sessions" && self.bridge.topics().is_some() {
                text_listener(
                    "",
                    Arc::new(self.bridge.clone()),
                    &self.state,
                    &self.l(),
                    true,
                    &[],
                )
                .await?;
                return show_sessions(&self.bridge, &self.state).await;
            }
            route_callback(self, &data, &cb).await
        }
        .await;
        if let Err(error) = result {
            self.bridge.record(
                "WARNING",
                "telegram_callback_failed",
                &format!("Telegram callback failed for {data}: {error}"),
                json!({"exception":error}),
            );
            self.bridge
                .answer_callback(&cb, &format!("{}: {error}", self.t("common.error")), true)
                .await;
        }
        Ok(())
    }
}
pub fn register_tg_menu(menu: &Arc<TelegramMenu>) {
    let b = &menu.bridge;
    if !b.is_running() {
        return;
    }
    for cmd in [
        "/start",
        "/help",
        "/new",
        "/status",
        "/plan",
        "/export",
        "/stop",
        "/compress",
        "/settings",
        "/menu",
        "/mode",
        "/silent",
    ] {
        let weak = Arc::downgrade(menu);
        b.register_command(
            cmd,
            Arc::new(move |_, _| {
                let menu = weak.upgrade();
                Box::pin(async move { menu.ok_or("Telegram menu closed")?.command(cmd).await })
            }),
        );
    }
    b.register_button_aliases(&reply_aliases(menu.remote.is_some()));
    let weak = Arc::downgrade(menu);
    b.register_text_listener(Arc::new(move |text, ids| {
        let menu = weak.upgrade();
        Box::pin(async move { menu.ok_or("Telegram menu closed")?.on_text(text, ids).await })
    }));
    let weak = Arc::downgrade(menu);
    b.register_document_handler(Arc::new(move |doc| {
        let menu = weak.upgrade();
        Box::pin(async move {
            let m = menu.ok_or("Telegram menu closed")?;
            document_listener(&doc, &m.bridge, &m.state, &m.l()).await
        })
    }));
    if let Some(remote) = &menu.remote {
        remote.register()
    }
    let weak = Arc::downgrade(menu);
    b.register_callback_handler(Arc::new(move |data, cb| {
        let menu = weak.upgrade();
        Box::pin(async move {
            menu.ok_or("Telegram menu closed")?
                .on_callback(data, cb)
                .await
        })
    }));
    b.set_bot_commands_sync(bot_commands(&menu.l(), b.topics().is_some()))
}
