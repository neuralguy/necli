use crate::{
    application::{
        frontend::{runtime::FrontendRuntimeService, session_service::FrontendSessionService},
        providers::service::ProviderService,
        sessions::service::SharedSession,
        skills::service::SkillService,
    },
    commands::{
        menus::plugins::{PluginCatalog, PluginSelection},
        sessions::{SessionRequest, SessionResponse},
    },
    core::ports::{
        diagnostics::DiagnosticSink, frontend_settings::PinnedSessions, settings::SettingsPort,
    },
    localization::Localization,
};
use futures::future::BoxFuture;
use serde_json::Value;
use std::sync::Arc;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct SlashResult {
    pub skill_prompt: Option<String>,
    pub do_new: bool,
    pub delete_current: bool,
    pub do_branch: bool,
    pub do_reflect: bool,
    pub mentor: Option<crate::commands::mentor::Mentor>,
    pub mentor_action: Option<String>,
    pub mentor_text: String,
    pub switch_session: Option<String>,
    pub do_compress: bool,
    pub poke_question: Option<String>,
    pub switch_api: Option<String>,
    pub switch_api_model: Option<String>,
}

pub type CommandAction =
    for<'a> fn(&'a CommandContext) -> BoxFuture<'a, Result<SlashResult, String>>;
pub type ActionLookup = fn(&str) -> Option<CommandAction>;
pub type FollowupAction =
    Arc<dyn Fn(String) -> BoxFuture<'static, Result<(), String>> + Send + Sync>;
pub type MenuAction =
    Arc<dyn Fn(String, String) -> BoxFuture<'static, Result<SlashResult, String>> + Send + Sync>;
pub type TextValidator = Arc<dyn Fn(&str) -> Option<String> + Send + Sync>;

pub fn symbol(settings: &dyn SettingsPort, key: &str, fallback: &str) -> String {
    settings
        .get(key, fallback.into())
        .as_str()
        .unwrap_or(fallback)
        .to_owned()
}

pub fn localize(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}

#[derive(Clone)]
pub struct ProviderColumns {
    pub headers: [String; 4],
    pub values: Arc<dyn Fn() -> Vec<[String; 4]> + Send + Sync>,
    pub active: Option<usize>,
}
#[derive(Clone, Default)]
pub struct CardDecoration {
    pub icon: String,
    pub icon_role: &'static str,
    pub label_role: &'static str,
    pub badge_role: &'static str,
}
#[derive(Clone, Default)]
pub struct CardDetails {
    pub center_selection: bool,
    pub status: String,
    pub status_role: &'static str,
    pub facts: Vec<String>,
    pub decorations: Vec<CardDecoration>,
}

pub type LiveCard = Arc<dyn Fn(&str, &[MenuItem]) -> CardDetails + Send + Sync>;

pub enum MenuPresentation {
    Settings {
        active: Option<usize>,
        destructive: Option<usize>,
    },
    Permissions {
        state: String,
    },
    Skills(CardDetails),
    Live(LiveCard),
    List {
        details: CardDetails,
        wrap_facts: bool,
    },
    ExpandedList(CardDetails),
    Form(CardDetails),
    Marketplace(tokio::sync::watch::Receiver<()>),
    Secondary(CardDetails),
    Danger,
    Direct,
}

#[derive(Clone, Debug, Default)]
pub struct MenuItem {
    pub label: String,
    pub hint: String,
    pub value: String,
}
impl MenuItem {
    pub fn separator() -> Self {
        Self {
            value: "\0menu-separator".into(),
            ..Default::default()
        }
    }
    pub fn is_separator(&self) -> bool {
        self.label.is_empty() && matches!(self.value.as_str(), "\0menu-separator" | "\0menu-spacer")
    }
    pub fn spacer() -> Self {
        Self {
            value: "\0menu-spacer".into(),
            ..Default::default()
        }
    }
    pub fn is_spacer(&self) -> bool {
        self.label.is_empty() && self.value == "\0menu-spacer"
    }
    pub fn label(label: impl Into<String>) -> Self {
        Self {
            label: label.into(),
            ..Default::default()
        }
    }
}

pub trait CommandUi: Send + Sync {
    fn local_view_only(&self) -> bool {
        false
    }
    fn status_preview(&self, settings: Arc<dyn SettingsPort>) -> String {
        crate::commands::menus::statusline::build_status_preview(settings.as_ref(), "25%")
    }
    fn show_help<'a>(
        &'a self,
        context: &'a CommandContext,
    ) -> BoxFuture<'a, Result<SlashResult, String>> {
        Box::pin(async move {
            self.help(&context.localization()).await?;
            Ok(SlashResult::default())
        })
    }
    fn keybinds(&self, _settings: Arc<dyn SettingsPort>) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(async { Err("Keyboard settings are unavailable".into()) })
    }
    fn print_static(&self, text: String) {
        self.notice(text);
    }
    fn dynamic_line(&self, _key: &str, _text: Option<String>) {}
    fn notice(&self, text: String);
    fn secondary_notice(&self, text: String) {
        self.notice(text);
    }
    fn choose(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        search: bool,
    ) -> BoxFuture<'_, Option<usize>>;
    fn choose_when_idle(
        &self,
        title: String,
        items: Vec<MenuItem>,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose(title, String::new(), items, 0, false)
    }
    /// Let a command mount its native presentation without changing the
    /// testing and non-terminal menu contract.
    fn choose_local(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        search: bool,
        _presentation: MenuPresentation,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose(title, subtitle, items, selected, search)
    }
    fn provider_catalog(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        _columns: ProviderColumns,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose(title, subtitle, items, selected, true)
    }
    fn detailed_card(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        _details: CardDetails,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose(title, subtitle, items, selected, false)
    }
    fn open_plugin_catalog(&self, catalog: PluginCatalog) -> BoxFuture<'_, PluginSelection> {
        let (title, items, cursor) = catalog.fallback_menu();
        let choice = self.choose(title, String::new(), items, cursor, true);
        Box::pin(async move {
            let selected = choice.await;
            catalog.fallback_selection(selected)
        })
    }
    fn open_tools_catalog(
        &self,
        _tools: crate::application::tools::service::ToolService,
    ) -> BoxFuture<'_, Option<Result<(), String>>> {
        Box::pin(async { None })
    }
    fn choose_compact(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        search: bool,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose(title, subtitle, items, selected, search)
    }
    fn choose_compact_status(
        &self,
        title: String,
        status: String,
        items: Vec<MenuItem>,
        selected: usize,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose_compact(title, status, items, selected, false)
    }
    fn choose_compact_marked(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        checkable: usize,
        checked: std::collections::BTreeSet<usize>,
    ) -> BoxFuture<'_, (Option<usize>, std::collections::BTreeSet<usize>)> {
        self.choose_marked(title, subtitle, items, selected, checkable, checked)
    }
    #[allow(clippy::too_many_arguments)]
    fn choose_detailed_marked(
        &self,
        title: String,
        footer: String,
        items: Vec<MenuItem>,
        selected: usize,
        checkable: usize,
        checked: std::collections::BTreeSet<usize>,
        _details: CardDetails,
    ) -> BoxFuture<'_, (Option<usize>, std::collections::BTreeSet<usize>)> {
        self.choose_compact_marked(title, footer, items, selected, checkable, checked)
    }
    fn ask_text(
        &self,
        label: String,
        validator: Option<TextValidator>,
    ) -> BoxFuture<'_, Option<String>>;
    fn ask_text_default(
        &self,
        label: String,
        _initial: String,
        validator: Option<TextValidator>,
    ) -> BoxFuture<'_, Option<String>> {
        self.ask_text(label, validator)
    }
    fn ask_local_text(
        &self,
        label: String,
        initial: String,
        validator: Option<TextValidator>,
        _settings: Arc<dyn SettingsPort>,
    ) -> BoxFuture<'_, Option<String>> {
        self.ask_text_default(label, initial, validator)
    }
    fn ask_secret(&self, label: String) -> BoxFuture<'_, Option<String>> {
        self.ask_text(label, None)
    }
    fn choose_sessions(&self, request: SessionRequest) -> BoxFuture<'_, SessionResponse> {
        let items = request
            .sessions
            .iter()
            .map(|row| {
                MenuItem::label(row.get("title").and_then(Value::as_str).unwrap_or_default())
            })
            .collect();
        let navigation = request.navigation.unwrap_or_default();
        let choice = self.choose(
            localize(request.settings.as_ref(), "menu.sessions_title"),
            String::new(),
            items,
            navigation.selected,
            true,
        );
        Box::pin(async move {
            (
                choice
                    .await
                    .map(crate::commands::sessions::SessionAction::Open)
                    .unwrap_or_default(),
                navigation,
            )
        })
    }
    fn choose_models(
        &self,
        selector: crate::commands::models::ModelSelector,
    ) -> BoxFuture<'_, Option<usize>> {
        let choice = self.choose(
            selector.title(),
            String::new(),
            selector.items(),
            selector.selected,
            true,
        );
        Box::pin(async move { choice.await.and_then(|i| selector.original(i)) })
    }
    fn choose_theme(
        &self,
        selector: super::super::menus::themes::ThemeSelector,
    ) -> BoxFuture<'_, Option<(String, String)>> {
        let choice = self.choose(
            selector.title.clone(),
            String::new(),
            selector.items(),
            selector.selected,
            true,
        );
        Box::pin(async move { choice.await.and_then(|i| selector.choice_at(i)) })
    }
    fn on_theme_change(&self) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(async { Ok(()) })
    }
    fn on_language_change(&self, _language: &str) -> Result<(), String> {
        Ok(())
    }
    fn choose_marked(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        _checkable: usize,
        checked: std::collections::BTreeSet<usize>,
    ) -> BoxFuture<'_, (Option<usize>, std::collections::BTreeSet<usize>)> {
        Box::pin(async move {
            (
                self.choose(title, subtitle, items, selected, false).await,
                checked,
            )
        })
    }
    fn replace_choices(&self, _items: Vec<MenuItem>) {}
    /// Update a changing catalog, preserving selection by identity rather than position.
    fn replace_catalog(
        &self,
        _title: String,
        _subtitle: String,
        items: Vec<MenuItem>,
        _remap: Vec<Option<usize>>,
    ) {
        self.replace_choices(items)
    }
    fn open_editor(&self, path: std::path::PathBuf) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(async move { super::super::menus::_editor::open_in_editor(&path).await })
    }
    fn help(&self, localization: &Localization<'_>) -> BoxFuture<'_, Result<(), String>>;
    fn clipboard(&self, text: &str) -> Option<String>;
}

#[derive(Clone)]
pub struct CommandContext {
    pub command_name: String,
    pub model: String,
    pub session: SharedSession,
    pub skills: Option<Arc<SkillService>>,
    pub rest: String,
    pub sessions: Arc<FrontendSessionService>,
    pub providers: Arc<ProviderService>,
    pub pinned: Option<Arc<dyn PinnedSessions>>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub settings: Arc<dyn SettingsPort>,
    pub runtime: Arc<FrontendRuntimeService>,
    pub ui: Arc<dyn CommandUi>,
    pub actions: ActionLookup,
    pub settings_action: Option<FollowupAction>,
    pub menu_action: Option<MenuAction>,
}
impl CommandContext {
    pub fn localization(&self) -> Localization<'_> {
        Localization::new(self.settings.as_ref())
    }
    pub fn tr(&self, key: &str) -> String {
        self.localization()
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    }
    pub fn setting(&self, key: &str, default: impl Into<Value>) -> Value {
        self.settings.get(key, default.into())
    }
}

#[derive(Clone, Copy)]
pub struct CommandDefinition {
    pub name: &'static str,
    pub category: &'static str,
    pub desc_key: &'static str,
    pub handler: CommandAction,
    pub args_hint: &'static str,
    pub completable: bool,
    pub action: bool,
    pub immediate: bool,
}
