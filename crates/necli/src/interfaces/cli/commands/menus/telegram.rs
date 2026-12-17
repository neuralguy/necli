//! Manage the shared Telegram bot pool and the current terminal's transport.
use super::{
    super::definitions::contracts::{CommandUi, MenuItem},
    _style::{confirm_delete, facts_line, list_card},
};
use crate::interfaces::cli::ui::{
    overlay::{Overlay, OverlayProperties},
    overlays::{CardDecoration, CardDetails, ChoiceOverlay, ChoiceRequest},
    rendering::Renderable,
};
use crate::{
    application::telegram_pool::TelegramPoolService,
    core::{
        models::telegram::{TelegramBot, TelegramPoolEntry},
        ports::{diagnostics::DiagnosticSink, settings::SettingsPort},
    },
    interfaces::{shared::localization::Localization, telegram::bridge::TelegramBridge},
};
use crossterm::event::Event;
use indexmap::IndexMap;
use std::{sync::Arc, time::Duration};

pub fn _mask_token(token: &str) -> String {
    let len = token.chars().count();
    if len <= 12 {
        return format!("{}…", token.chars().take(4).collect::<String>());
    }
    format!(
        "{}…{}",
        token.chars().take(6).collect::<String>(),
        token.chars().skip(len - 4).collect::<String>()
    )
}

// Keep the same framed settings card on live updates, rather than mounting a
// new overlay (which briefly exposes the input and loses search focus).
struct TelegramCatalog {
    bridge: TelegramBridge,
    view: ChoiceOverlay,
}

fn pool_card(bridge: &TelegramBridge, subtitle: &str, items: &[MenuItem]) -> CardDetails {
    let (status, facts) = subtitle.split_once('\n').unwrap_or((subtitle, ""));
    let other = bridge.t("tg.pool_other");
    let own = bridge.t("tg.pool_this");
    let free = bridge.t("tg.pool_free");
    let decorations = items
        .iter()
        .map(|row| CardDecoration {
            badge_role: if row.value == free {
                "success"
            } else if row.value.starts_with(&own) {
                "info"
            } else if row.value.starts_with(&other) {
                "warning"
            } else {
                "dim_text"
            },
            ..Default::default()
        })
        .collect();
    CardDetails {
        center_selection: false,
        status: status.into(),
        status_role: "muted",
        facts: (!facts.is_empty())
            .then(|| facts.into())
            .into_iter()
            .collect(),
        decorations,
    }
}

impl TelegramCatalog {
    fn new(bridge: TelegramBridge, mut request: ChoiceRequest) -> Self {
        let details = pool_card(&bridge, &request.subtitle, &request.items);
        request.subtitle.clear();
        let view = ChoiceOverlay::detailed_card(request, details);
        Self { bridge, view }
    }
}

impl Overlay for TelegramCatalog {
    fn render(&self, width: u16) -> Renderable<'_> {
        self.view.render(width)
    }
    fn properties(&self) -> OverlayProperties {
        self.view.properties()
    }
    fn inline_text(&self) -> bool {
        self.view.inline_text()
    }
    fn hint(&self) -> &str {
        self.view.hint()
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        self.view.handle_key(key, event)
    }
    fn on_text_changed(&mut self, text: &str) {
        self.view.on_text_changed(text);
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.view.set_viewport(rows, cursor);
    }
    fn take_reset_text(&mut self) -> bool {
        self.view.take_reset_text()
    }
    fn is_finished(&self) -> bool {
        self.view.is_finished()
    }
    fn version(&self) -> Option<serde_json::Value> {
        self.view.version()
    }
    fn replace_catalog(
        &mut self,
        title: &str,
        subtitle: String,
        items: Vec<MenuItem>,
        remap: Vec<Option<usize>>,
    ) -> bool {
        let details = pool_card(&self.bridge, &subtitle, &items);
        if !self
            .view
            .replace_catalog(title, String::new(), items, remap)
        {
            return false;
        }
        self.view.set_card_details(details);
        true
    }
}

fn chat(bot: &TelegramBot) -> String {
    bot.chat_id.map_or_else(|| "None".into(), |x| x.to_string())
}
pub fn _entry_item(entry: &TelegramPoolEntry, bridge: &TelegramBridge) -> MenuItem {
    let bot = &entry.bot;
    let mut badge = bridge.t("tg.pool_free");
    let mut hint = vec![format!("ID {}", bot.bot_id), format!("Chat {}", chat(bot))];
    if entry.occupied {
        badge = bridge.t("tg.pool_other");
        if let Some(owner) = &entry.owner {
            hint.extend([
                owner.instance_id.clone(),
                format!("PID {}", owner.pid),
                owner.workdir.clone(),
            ]);
            if bridge
                .pool
                .as_ref()
                .is_some_and(|p| p.instance_id == owner.instance_id)
            {
                badge = bridge.t("tg.pool_this")
            }
            badge = facts_line(
                &[&badge, &bridge.t(&format!("tg.pool_{}", owner.state))],
                bridge.services.settings.as_ref(),
            );
        }
    } else if bot.chat_id.is_none() {
        badge = bridge.t("tg.pool_unconfigured")
    }
    MenuItem {
        label: bot.name.clone(),
        hint: facts_line(
            &hint.iter().map(String::as_str).collect::<Vec<_>>(),
            bridge.services.settings.as_ref(),
        ),
        value: badge,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PoolChoice {
    Toggle,
    Claim,
    Add,
    Delivery,
    Bot(i64),
}

pub type PoolEnable = Arc<
    dyn Fn(
            TelegramBridge,
            bool,
        ) -> futures::future::BoxFuture<'static, Result<(bool, String), String>>
        + Send
        + Sync,
>;

pub struct TelegramPoolMenu {
    pub bridge: TelegramBridge,
    pub ui: Arc<dyn CommandUi>,
    pub items: Vec<MenuItem>,
    pub ids: Vec<PoolChoice>,
    pub status: String,
    pub facts: String,
    pub selected: usize,
    revision: usize,
}
impl TelegramPoolMenu {
    pub fn new(bridge: TelegramBridge, ui: Arc<dyn CommandUi>) -> Result<Self, String> {
        let pool = bridge
            .pool
            .as_ref()
            .ok_or_else(|| bridge.t("tg.pool_unavailable"))?;
        let facts = facts_line(
            &[
                &format!("{}: {}", bridge.t("tg.pool_instance"), pool.instance_id),
                &format!("PID {}", pool.pid),
                &pool.workdir,
            ],
            bridge.services.settings.as_ref(),
        );
        let mut result = Self {
            bridge,
            ui,
            items: vec![],
            ids: vec![],
            status: String::new(),
            facts,
            selected: 0,
            revision: 0,
        };
        (result.items, result.ids) = result._pool_items()?;
        result.status = result._set_status();
        Ok(result)
    }
    fn pool(&self) -> &TelegramPoolService {
        self.bridge
            .pool
            .as_deref()
            .expect("pool checked at construction")
    }
    fn _pool_items(&self) -> Result<(Vec<MenuItem>, Vec<PoolChoice>), String> {
        use PoolChoice::*;
        let toggle = if self.bridge.pool_state.lock().enabled {
            "tg.disable"
        } else {
            "tg.enable"
        };
        let mut items = vec![
            MenuItem {
                label: self.bridge.t(toggle),
                hint: self.bridge.t("tg.pool_toggle_hint"),
                ..Default::default()
            },
            MenuItem::label(self.bridge.t("tg.pool_claim")),
            MenuItem::label(self.bridge.t("tg.pool_add")),
            MenuItem::label(self.bridge.t("tg.pool_delivery")),
        ];
        let mut ids = vec![Toggle, Claim, Add, Delivery];
        for entry in self.pool().list_bots()? {
            items.push(_entry_item(&entry, &self.bridge));
            ids.push(Bot(entry.bot.bot_id));
        }
        Ok((items, ids))
    }
    fn _set_status(&self) -> String {
        let status = self.bridge.pool_state.lock().pool_status.clone();
        if status.starts_with("tg.") {
            self.bridge.t(&status)
        } else {
            status
        }
    }
    fn subtitle(&self) -> String {
        format!("{}\n{}", self.status, self.facts)
    }
    pub fn version(&self) -> usize {
        self.revision
    }
    pub fn refresh(&mut self) -> Result<bool, String> {
        let (items, ids) = self._pool_items()?;
        let status = self._set_status();
        if self.status == status
            && self.ids == ids
            && self
                .items
                .iter()
                .zip(&items)
                .all(|(a, b)| a.label == b.label && a.hint == b.hint && a.value == b.value)
        {
            return Ok(false);
        }
        let selected = self.ids.get(self.selected).copied();
        self.selected = ids
            .iter()
            .position(|&id| Some(id) == selected)
            .unwrap_or_default();
        let remap = self
            .ids
            .iter()
            .map(|old| ids.iter().position(|id| id == old))
            .collect();
        self.items = items;
        self.ids = ids;
        self.status = status;
        self.revision += 1;
        self.ui.replace_catalog(
            self.bridge.t("tg.pool_title"),
            self.subtitle(),
            self.items.clone(),
            remap,
        );
        Ok(true)
    }
    /// In-line selection cancels the timer on success, error, or task cancellation.
    pub async fn choose(&mut self) -> Result<Option<PoolChoice>, String> {
        let ui = self.ui.clone();
        let bridge = self.bridge.clone();
        let choose = ui.choose_local(
            self.bridge.t("tg.pool_title"),
            self.subtitle(),
            self.items.clone(),
            self.selected,
            false,
            Box::new(move |request| Box::new(TelegramCatalog::new(bridge, request))),
        );
        tokio::pin!(choose);
        loop {
            tokio::select! {
                choice=&mut choose=>return Ok(choice.and_then(|i|self.ids.get(i).copied())),
                _=tokio::time::sleep(Duration::from_secs(1))=>{self.refresh()?;}
            }
        }
    }
    pub async fn _discover_chat_id(&self, token: &str) -> Result<Option<i64>, String> {
        let mut chats = IndexMap::new();
        for update in self.bridge.recent_updates(token).await? {
            let Some(message) = ["message", "edited_message", "channel_post"]
                .iter()
                .find_map(|k| update.get(k).filter(|m| !m.is_null()))
            else {
                continue;
            };
            let chat = &message["chat"];
            let Some(id) = chat["id"].as_i64() else {
                continue;
            };
            let title = ["title", "username", "first_name"]
                .iter()
                .find_map(|k| chat[k].as_str().filter(|t| !t.is_empty()))
                .unwrap_or_default();
            chats.insert(id, title.to_string());
        }
        if chats.is_empty() {
            self.ui.notice(self.bridge.t("tg.no_updates"));
            return Ok(None);
        }
        let items = chats
            .iter()
            .map(|(id, title)| MenuItem {
                label: id.to_string(),
                hint: title.clone(),
                ..Default::default()
            })
            .collect();
        let choice = list_card(
            self.ui.as_ref(),
            self.bridge.t("tg.discovered"),
            items,
            0,
            CardDetails::default(),
            false,
        )
        .await;
        Ok(choice.and_then(|i| chats.get_index(i).map(|(&id, _)| id)))
    }
    pub async fn _edit_bot(&self, bot: Option<&TelegramBot>) -> Result<(), String> {
        let b = &self.bridge;
        let Some(token) = self
            .ui
            .ask_secret(b.t("tg.field_token"))
            .await
            .filter(|v| !v.is_empty())
            .or_else(|| bot.map(|v| v.token.clone()))
        else {
            return Ok(());
        };
        let id = token.split(':').next().unwrap_or_default();
        let name = self
            .ui
            .ask_text(b.t("tg.pool_name"), None)
            .await
            .filter(|v| !v.is_empty())
            .unwrap_or_else(|| bot.map_or_else(|| id.into(), |v| v.name.clone()));
        let chat_id = self
            .ui
            .ask_text(b.t("tg.field_chat"), None)
            .await
            .filter(|v| !v.is_empty())
            .or_else(|| bot.and_then(|v| v.chat_id.map(|n| n.to_string())))
            .unwrap_or_default();
        if bot.is_some_and(|v| id != v.bot_id.to_string()) {
            return Err(b.t("tg.pool_identity"));
        }
        self.pool().save(&token, &name, &chat_id)
    }
    pub async fn _bot_menu(&self, bot_id: i64) -> Result<(), String> {
        let b = &self.bridge;
        let Some(entry) = self
            .pool()
            .list_bots()?
            .into_iter()
            .find(|v| v.bot.bot_id == bot_id)
        else {
            return Ok(());
        };
        let bot = entry.bot;
        let facts = facts_line(
            &[
                &format!("ID {bot_id}"),
                &format!("Chat {}", chat(&bot)),
                &format!("{} {}", b.t("tg.token_label"), _mask_token(&bot.token)),
            ],
            b.services.settings.as_ref(),
        );
        let other = entry.occupied && Some(bot_id) != b.active_bot_id();
        let actions = [
            ("tg.pool_switch", other),
            ("tg.pool_edit", entry.occupied),
            ("tg.discover", entry.occupied),
            ("tg.test_send", other),
            ("tg.pool_delete", entry.occupied),
        ];
        let available = actions
            .iter()
            .enumerate()
            .filter(|(_, (_, skip))| !*skip)
            .map(|(i, _)| i)
            .collect::<Vec<_>>();
        let items = available
            .iter()
            .map(|&i| MenuItem::label(b.t(actions[i].0)))
            .collect();
        if available.is_empty() {
            self.ui.notice(b.t("tg.pool_other"));
            return Ok(());
        }
        let choice = list_card(
            self.ui.as_ref(),
            bot.name.clone(),
            items,
            0,
            CardDetails {
                facts: vec![facts],
                ..Default::default()
            },
            false,
        )
        .await
        .and_then(|i| available.get(i).copied());
        match choice {
            Some(0) => {
                let (started, info) = b.connect_pool(Some(bot_id)).await?;
                if !started {
                    return Err(info);
                }
                b.pool_state.lock().enabled = true;
                b.services
                    .settings
                    .set_value("telegram_enabled", true.into())?;
            }
            Some(1) => self._edit_bot(Some(&bot)).await?,
            Some(2) => {
                let lease = self
                    .pool()
                    .acquire(bot_id)?
                    .ok_or_else(|| b.t("tg.pool_other"))?;
                let result: Result<(), String> = async {
                    if let Some(id) = self._discover_chat_id(&lease.bot().token).await? {
                        lease.set_chat_id(id)?
                    }
                    Ok(())
                }
                .await;
                lease.release()?;
                result?;
            }
            Some(3) => {
                let lease = if b.active_bot_id() != Some(bot_id) {
                    Some(
                        self.pool()
                            .acquire(bot_id)?
                            .ok_or_else(|| b.t("tg.pool_other"))?,
                    )
                } else {
                    None
                };
                let identity = lease.as_ref().map_or(bot, |lease| lease.bot());
                let result: Result<(), String> = async {
                    let chat = identity
                        .chat_id
                        .ok_or_else(|| b.t("tg.token_and_chat_required"))?;
                    let (sent, info) = b
                        .test_send(&identity.token, chat, "<b>Connectivity test</b>")
                        .await;
                    if !sent {
                        return Err(info);
                    }
                    self.ui.notice(b.t("tg.sent"));
                    Ok(())
                }
                .await;
                if let Some(lease) = lease {
                    lease.release()?
                }
                result?;
            }
            Some(4)
                if confirm_delete(bot.name, b.services.settings.as_ref(), self.ui.as_ref())
                    .await =>
            {
                self.pool().delete(bot_id)?
            }
            _ => {}
        }
        Ok(())
    }
    pub async fn _delivery_menu(&self, settings: &dyn SettingsPort) -> Result<(), String> {
        let options = [
            ("silent_mode", false),
            ("show_thinking", false),
            ("tool_io", true),
            ("assistant_header", false),
            ("approve", false),
        ];
        let get = |name: &str, default: bool| {
            settings
                .get(&format!("telegram_{name}"), default.into())
                .as_bool()
                .unwrap_or(default)
        };
        let items = options
            .iter()
            .map(|&(name, default)| MenuItem {
                label: self.bridge.t(&format!("tg.{name}")),
                hint: self.bridge.t(&format!("tg.{name}_hint")),
                value: self.bridge.t(if get(name, default) {
                    "tg.on"
                } else {
                    "tg.off"
                }),
            })
            .collect();
        let selected = list_card(
            self.ui.as_ref(),
            self.bridge.t("tg.pool_delivery"),
            items,
            0,
            CardDetails::default(),
            false,
        )
        .await;
        if let Some(&(name, default)) = selected.and_then(|i| options.get(i)) {
            let enabled = !get(name, default);
            if name == "silent_mode" {
                self.bridge.set_silent_mode(enabled).await?
            } else {
                settings.set_value(&format!("telegram_{name}"), enabled.into())?
            }
        }
        Ok(())
    }
    async fn apply(
        &self,
        choice: PoolChoice,
        settings: &dyn SettingsPort,
        enable: &PoolEnable,
    ) -> Result<(), String> {
        match choice {
            PoolChoice::Toggle | PoolChoice::Claim => {
                let enabled = choice == PoolChoice::Claim || !self.bridge.pool_state.lock().enabled;
                let (started, info) = enable(self.bridge.clone(), enabled).await?;
                if !started {
                    self.ui.notice(info)
                }
            }
            PoolChoice::Add => self._edit_bot(None).await?,
            PoolChoice::Delivery => self._delivery_menu(settings).await?,
            PoolChoice::Bot(id) => self._bot_menu(id).await?,
        }
        Ok(())
    }
}
pub async fn telegram_interactive(
    bridge: Option<TelegramBridge>,
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
    diagnostics: Arc<dyn DiagnosticSink>,
) -> Result<(), String> {
    telegram_interactive_with_enabled(
        bridge,
        settings,
        ui,
        diagnostics,
        Arc::new(|bridge, enabled| Box::pin(async move { bridge.set_enabled(enabled).await })),
    )
    .await
}

pub async fn telegram_interactive_with_enabled(
    bridge: Option<TelegramBridge>,
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
    diagnostics: Arc<dyn DiagnosticSink>,
    enable: PoolEnable,
) -> Result<(), String> {
    let Some(bridge) = bridge.filter(|b| b.pool.is_some()) else {
        return Err(Localization::new(settings.as_ref())
            .t("tg.pool_unavailable", &Default::default())
            .unwrap_or_else(|_| "tg.pool_unavailable".into()));
    };
    let report = |error: String, kind: &str| {
        diagnostics.record(
            "warning",
            "telegram.pool.action_failed",
            kind,
            serde_json::json!({"error":error}).as_object().unwrap(),
        );
        format!("{}: {error}", bridge.t("tg.pool_error"))
    };
    let mut selected = None;
    let mut error: Option<String> = None;
    loop {
        let mut menu = TelegramPoolMenu::new(bridge.clone(), ui.clone())
            .map_err(|e| report(e, "RuntimeError"))?;
        if let Some(message) = error.take() {
            menu.facts.push('\n');
            menu.facts.push_str(&message);
        }
        menu.selected = menu
            .ids
            .iter()
            .position(|&id| Some(id) == selected)
            .unwrap_or_default();
        selected = match menu.choose().await {
            Ok(v) => v,
            Err(e) => {
                error = Some(report(e, "RuntimeError"));
                continue;
            }
        };
        let Some(choice) = selected else {
            return Ok(());
        };
        if let Err(e) = menu.apply(choice, settings.as_ref(), &enable).await {
            let kind = if matches!(choice, PoolChoice::Toggle | PoolChoice::Claim) {
                "ConnectionError"
            } else {
                "RuntimeError"
            };
            error = Some(report(e, kind));
        }
    }
}
