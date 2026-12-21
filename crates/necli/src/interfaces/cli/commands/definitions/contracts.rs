use crate::{
    application::{
        frontend::{runtime::FrontendRuntimeService, session_service::FrontendSessionService},
        providers::service::ProviderService,
        sessions::service::SharedSession,
        skills::service::SkillService,
    },
    core::ports::{
        diagnostics::DiagnosticSink, frontend_settings::PinnedSessions, settings::SettingsPort,
    },
    interfaces::shared::localization::Localization,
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
    pub mentor: Option<crate::interfaces::cli::commands::mentor::Mentor>,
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
pub type LocalTextRenderer = Box<
    dyn FnOnce(
            crate::interfaces::cli::ui::overlays::TextRequest,
        ) -> Box<dyn crate::interfaces::cli::ui::overlay::Overlay + Send>
        + Send,
>;
pub type LocalMenuRenderer = Box<
    dyn FnOnce(
            crate::interfaces::cli::ui::overlays::ChoiceRequest,
        ) -> Box<dyn crate::interfaces::cli::ui::overlay::Overlay + Send>
        + Send,
>;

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
    pub(crate) fn is_spacer(&self) -> bool {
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
        _render: LocalMenuRenderer,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose(title, subtitle, items, selected, search)
    }
    fn provider_catalog(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        _columns: crate::interfaces::cli::ui::overlays::ProviderColumns,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose(title, subtitle, items, selected, true)
    }
    fn detailed_card(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        _details: crate::interfaces::cli::ui::overlays::CardDetails,
    ) -> BoxFuture<'_, Option<usize>> {
        self.choose(title, subtitle, items, selected, false)
    }
    fn open_plugin_catalog(
        &self,
        catalog: crate::interfaces::cli::commands::menus::plugins::PluginCatalog,
    ) -> BoxFuture<'_, crate::interfaces::cli::commands::menus::plugins::PluginSelection> {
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
        _details: crate::interfaces::cli::ui::overlays::CardDetails,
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
        _render: LocalTextRenderer,
    ) -> BoxFuture<'_, Option<String>> {
        self.ask_text_default(label, initial, validator)
    }
    fn ask_secret(&self, label: String) -> BoxFuture<'_, Option<String>> {
        self.ask_text(label, None)
    }
    fn choose_sessions(
        &self,
        selector: crate::interfaces::cli::ui::menu::SessionSelector,
    ) -> BoxFuture<'_, crate::interfaces::cli::ui::menu::SessionResponse> {
        let choice = self.choose(
            selector.title(),
            String::new(),
            selector.items(),
            selector.navigation.selected,
            true,
        );
        Box::pin(async move {
            use crate::interfaces::cli::ui::menu::SessionAction;
            let action = choice
                .await
                .and_then(|i| selector.order.get(i).copied())
                .map(SessionAction::Open)
                .unwrap_or_default();
            (action, selector.navigation)
        })
    }
    fn choose_models(
        &self,
        selector: crate::interfaces::cli::ui::menu::ModelSelector,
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
            selector.title(),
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
