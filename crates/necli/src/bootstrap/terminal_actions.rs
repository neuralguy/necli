use super::settings_menu::bind_command_menus;
use crate::{
    core::ports::{
        diagnostics::DiagnosticSink, frontend_settings::PermissionSettings, git::GitRepository,
        settings::SettingsPort,
    },
    interfaces::{
        cli::{
            commands::{
                definitions::contracts::{
                    CommandUi, FollowupAction, MenuAction, MenuItem, SlashResult, TextValidator,
                },
                menus::{git::git_interactive, settings::MenuDependencies},
                registry::by_category,
            },
            ui::{
                clipboard_copy::copy_to_clipboard,
                overlays::{
                    CardDetails, ChoiceOverlay, ChoiceRequest, MarkedChoiceRequest,
                    ProviderColumns, TextOverlay, TextRequest,
                },
                shell::ShellUpdate,
            },
        },
        shared::localization::Localization,
    },
};
use futures::future::BoxFuture;
use necli_presentation::commands::{
    definitions::contracts::{CommandContext, MenuPresentation},
    menus::{plugins::PluginCatalog, themes::ThemeSelector},
    models::ModelSelector,
    sessions::SessionRequest,
};
use necli_terminal::{commands::menus, ui::menu};
use std::sync::Arc;
use tokio::sync::{mpsc, oneshot};

pub struct ShellCommands {
    pub settings: Arc<dyn SettingsPort>,
    pub updates: mpsc::UnboundedSender<ShellUpdate>,
}
impl ShellCommands {
    fn request_choice(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        search: bool,
        present: fn(ChoiceRequest) -> ShellUpdate,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            self.updates
                .send(present(ChoiceRequest {
                    title,
                    subtitle,
                    items,
                    selected,
                    search,
                    response,
                }))
                .ok()?;
            receive.await.ok().flatten()
        })
    }
}
impl CommandUi for ShellCommands {
    fn local_view_only(&self) -> bool {
        necli_terminal::commands::command_dispatch::local_view_only()
    }
    fn status_preview(&self, settings: Arc<dyn SettingsPort>) -> String {
        menus::statusline::build_status_preview(settings)
    }
    fn keybinds(&self, settings: Arc<dyn SettingsPort>) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(menus::keybinds::keybinds_interactive(settings, self))
    }
    fn show_help<'a>(
        &'a self,
        context: &'a CommandContext,
    ) -> BoxFuture<'a, Result<SlashResult, String>> {
        use std::io::IsTerminal;
        Box::pin(async move {
            if std::io::stdin().is_terminal() && std::io::stderr().is_terminal() {
                return menus::help::interactive(context, &self.updates).await;
            }
            self.help(&context.localization()).await?;
            Ok(SlashResult::default())
        })
    }
    fn print_static(&self, text: String) {
        let _ = self.updates.send(ShellUpdate::Append(text));
    }
    fn dynamic_line(&self, key: &str, text: Option<String>) {
        let _ = self
            .updates
            .send(ShellUpdate::DynamicLine(key.to_owned(), text));
    }
    fn notice(&self, text: String) {
        let _ = self.updates.send(ShellUpdate::Notice(text));
    }
    fn secondary_notice(&self, text: String) {
        let _ = self.updates.send(ShellUpdate::SecondaryNotice(text));
    }
    fn choose(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        search: bool,
    ) -> BoxFuture<'_, Option<usize>> {
        self.request_choice(
            title,
            subtitle,
            items,
            selected,
            search,
            ShellUpdate::Choice,
        )
    }
    fn choose_when_idle(
        &self,
        title: String,
        items: Vec<MenuItem>,
    ) -> BoxFuture<'_, Option<usize>> {
        self.request_choice(
            title,
            String::new(),
            items,
            0,
            false,
            ShellUpdate::IdleChoice,
        )
    }
    fn choose_local(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        search: bool,
        presentation: MenuPresentation,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            let request = ChoiceRequest {
                title,
                subtitle,
                items,
                selected,
                search,
                response,
            };
            self.updates
                .send(ShellUpdate::MenuOverlay(menus::render_menu(
                    request,
                    presentation,
                    self.settings.clone(),
                )))
                .ok()?;
            receive.await.ok().flatten()
        })
    }
    fn provider_catalog(
        &self,
        title: String,
        _subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        columns: ProviderColumns,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            let request = ChoiceRequest {
                title,
                subtitle: String::new(),
                items,
                selected,
                search: true,
                response,
            };
            self.updates
                .send(ShellUpdate::MenuOverlay(Box::new(
                    ChoiceOverlay::provider_catalog(request, columns),
                )))
                .ok()?;
            receive.await.ok().flatten()
        })
    }
    fn detailed_card(
        &self,
        title: String,
        _subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        details: CardDetails,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            let request = ChoiceRequest {
                title,
                subtitle: String::new(),
                items,
                selected,
                search: false,
                response,
            };
            self.updates
                .send(ShellUpdate::MenuOverlay(Box::new(
                    ChoiceOverlay::detailed_card(request, details),
                )))
                .ok()?;
            receive.await.ok().flatten()
        })
    }
    fn open_plugin_catalog(
        &self,
        catalog: PluginCatalog,
    ) -> BoxFuture<'_, crate::interfaces::cli::commands::menus::plugins::PluginSelection> {
        use crate::interfaces::cli::commands::menus::plugins::PluginSelection;
        Box::pin(async move {
            let mut catalog = menus::plugins::PluginCatalog::from(catalog);
            let choice = catalog.attach();
            if self
                .updates
                .send(ShellUpdate::PluginCatalog(Box::new(catalog)))
                .is_err()
            {
                return PluginSelection::Cancel;
            }
            choice.await.unwrap_or(PluginSelection::Cancel)
        })
    }
    fn open_tools_catalog(
        &self,
        tools: crate::application::tools::service::ToolService,
    ) -> BoxFuture<'_, Option<Result<(), String>>> {
        Box::pin(async move {
            use crate::interfaces::cli::commands::menus::tools::ToolsMenu;
            let result = async {
                let (menu, closed) = ToolsMenu::new(tools, self.settings.clone())?;
                self.updates
                    .send(ShellUpdate::ToolsCatalog(Box::new(menu)))
                    .map_err(|error| error.to_string())?;
                closed
                    .await
                    .map_err(|_| "Tools menu interrupted".to_owned())?
            }
            .await;
            Some(result)
        })
    }
    fn choose_compact(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        search: bool,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            let request = ChoiceRequest {
                title,
                subtitle,
                items,
                selected,
                search,
                response,
            };
            let update = if crate::interfaces::cli::commands::command_dispatch::local_view_only() {
                ShellUpdate::PassivePreview(Box::new(
                    ChoiceOverlay::new_compact(request).passive_preview(),
                ))
            } else {
                ShellUpdate::CompactChoice(request)
            };
            self.updates.send(update).ok()?;
            receive.await.ok().flatten()
        })
    }
    fn choose_compact_status(
        &self,
        title: String,
        status: String,
        items: Vec<MenuItem>,
        selected: usize,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            self.updates
                .send(ShellUpdate::CompactStatusChoice(
                    ChoiceRequest {
                        title,
                        subtitle: String::new(),
                        items,
                        selected,
                        search: false,
                        response,
                    },
                    status,
                ))
                .ok()?;
            receive.await.ok().flatten()
        })
    }
    fn choose_detailed_marked(
        &self,
        title: String,
        footer: String,
        items: Vec<MenuItem>,
        selected: usize,
        checkable: usize,
        checked: std::collections::BTreeSet<usize>,
        details: CardDetails,
    ) -> BoxFuture<'_, (Option<usize>, std::collections::BTreeSet<usize>)> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            let request = MarkedChoiceRequest {
                title,
                subtitle: footer,
                items,
                selected,
                checkable,
                checked,
                response,
            };
            let overlay = ChoiceOverlay::with_detailed_marks(request, details);
            if self
                .updates
                .send(ShellUpdate::MenuOverlay(Box::new(overlay)))
                .is_err()
            {
                return (None, Default::default());
            }
            receive.await.unwrap_or_default()
        })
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
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            if self
                .updates
                .send(ShellUpdate::CompactMarkedChoice(MarkedChoiceRequest {
                    title,
                    subtitle,
                    items,
                    selected,
                    checkable,
                    checked,
                    response,
                }))
                .is_err()
            {
                return (None, Default::default());
            }
            receive.await.unwrap_or_default()
        })
    }
    fn ask_text(
        &self,
        label: String,
        validator: Option<TextValidator>,
    ) -> BoxFuture<'_, Option<String>> {
        self.ask_text_default(label, String::new(), validator)
    }
    fn ask_text_default(
        &self,
        label: String,
        initial: String,
        validator: Option<TextValidator>,
    ) -> BoxFuture<'_, Option<String>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            self.updates
                .send(ShellUpdate::Text(TextRequest {
                    label,
                    initial,
                    password: false,
                    validator,
                    response,
                }))
                .ok()?;
            receive.await.ok().flatten()
        })
    }
    fn ask_local_text(
        &self,
        label: String,
        initial: String,
        validator: Option<TextValidator>,
        settings: Arc<dyn SettingsPort>,
    ) -> BoxFuture<'_, Option<String>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            let request = TextRequest {
                label,
                initial,
                password: false,
                validator,
                response,
            };
            self.updates
                .send(ShellUpdate::MenuOverlay(Box::new(
                    TextOverlay::with_settings(request, settings),
                )))
                .ok()?;
            receive.await.ok().flatten()
        })
    }
    fn ask_secret(&self, label: String) -> BoxFuture<'_, Option<String>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            self.updates
                .send(ShellUpdate::Text(TextRequest {
                    label,
                    initial: String::new(),
                    password: true,
                    validator: None,
                    response,
                }))
                .ok()?;
            receive.await.ok().flatten()
        })
    }
    fn choose_sessions(&self, request: SessionRequest) -> BoxFuture<'_, menu::SessionResponse> {
        Box::pin(async move {
            let mut selector = menu::SessionSelector::from(request);
            let response = selector.attach();
            let selector = Box::new(selector);
            let update = if crate::interfaces::cli::commands::command_dispatch::local_view_only() {
                ShellUpdate::PassivePreview(selector)
            } else {
                ShellUpdate::Sessions(selector)
            };
            if self.updates.send(update).is_err() {
                return Default::default();
            }
            response.await.unwrap_or_default()
        })
    }
    fn choose_models(&self, selector: ModelSelector) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let mut selector = menu::ModelSelector::from(selector);
            let response = selector.attach();
            self.updates
                .send(ShellUpdate::Models(Box::new(selector)))
                .ok()?;
            response.await.ok().flatten()
        })
    }
    fn choose_theme(&self, selector: ThemeSelector) -> BoxFuture<'_, Option<(String, String)>> {
        Box::pin(async move {
            let mut selector = menus::themes::ThemeSelector::from(selector);
            let response = selector.attach();
            self.updates
                .send(ShellUpdate::Themes(Box::new(selector)))
                .ok()?;
            response.await.ok().flatten()
        })
    }
    fn on_theme_change(&self) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(async move {
            self.updates
                .send(ShellUpdate::ThemeChanged)
                .map_err(|e| e.to_string())
        })
    }
    fn choose_marked(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        checkable: usize,
        checked: std::collections::BTreeSet<usize>,
    ) -> BoxFuture<'_, (Option<usize>, std::collections::BTreeSet<usize>)> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            if self
                .updates
                .send(ShellUpdate::MarkedChoice(MarkedChoiceRequest {
                    title,
                    subtitle,
                    items,
                    selected,
                    checkable,
                    checked,
                    response,
                }))
                .is_err()
            {
                return (None, Default::default());
            }
            receive.await.unwrap_or_default()
        })
    }
    fn replace_choices(&self, items: Vec<MenuItem>) {
        let _ = self.updates.send(ShellUpdate::ReplaceChoices(items));
    }
    fn replace_catalog(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        remap: Vec<Option<usize>>,
    ) {
        let _ = self.updates.send(ShellUpdate::ReplaceCatalog {
            title,
            subtitle,
            items,
            remap,
        });
    }
    fn open_editor(&self, path: std::path::PathBuf) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(async move {
            let (response, receive) = oneshot::channel();
            self.updates
                .send(ShellUpdate::OpenEditor(path, response))
                .map_err(|_| "Terminal is closed")?;
            receive.await.map_err(|_| "Editor was interrupted")?
        })
    }
    fn help(&self, localization: &Localization<'_>) -> BoxFuture<'_, Result<(), String>> {
        let tr = |key| {
            localization
                .t(key, &Default::default())
                .unwrap_or_else(|_| key.into())
        };
        let lines = by_category()
            .into_iter()
            .flat_map(|(_, key, cmds)| {
                std::iter::once(tr(key))
                    .chain(cmds.into_iter().map(|cmd| {
                        let label =
                            crate::interfaces::cli::commands::registry::command_label(cmd.name);
                        format!("  {label}  {}", tr(cmd.desc_key))
                    }))
                    .collect::<Vec<_>>()
            })
            .collect::<Vec<_>>()
            .join("\n");
        Box::pin(async move {
            self.updates
                .send(ShellUpdate::Append(lines))
                .map_err(|_| "Terminal is closed".into())
        })
    }
    fn clipboard(&self, text: &str) -> Option<String> {
        copy_to_clipboard(text)
    }
}

pub struct TerminalActions {
    pub ui: Arc<ShellCommands>,
    pub settings_action: FollowupAction,
    pub menu_action: MenuAction,
}

pub fn bind_terminal_actions(
    updates: mpsc::UnboundedSender<ShellUpdate>,
    settings_menu: Arc<MenuDependencies<necli_tools::integrations::runtime::IntegrationRuntime>>,
    permissions: Arc<dyn PermissionSettings>,
    git: Arc<dyn GitRepository>,
    diagnostics: Arc<dyn DiagnosticSink>,
) -> TerminalActions {
    let ui = Arc::new(ShellCommands {
        settings: settings_menu.settings.clone(),
        updates,
    });
    let runtime = settings_menu.runtime.clone();
    let (settings_action, shared_menu) =
        bind_command_menus(settings_menu, ui.clone(), permissions, diagnostics.clone());
    let shell = ui.clone();
    let menu_action: MenuAction = Arc::new(move |name, rest| {
        if name != "git" {
            return shared_menu(name, rest);
        }
        let workdir = runtime.working_directory();
        let (ui, git, diagnostics) = (shell.clone(), git.clone(), diagnostics.clone());
        Box::pin(async move {
            git_interactive(
                &workdir.to_string_lossy(),
                git,
                Some(&ui.updates),
                diagnostics,
                ui.settings.clone(),
                ui.as_ref(),
            )
            .await?;
            Ok(SlashResult::default())
        })
    });
    TerminalActions {
        ui,
        settings_action,
        menu_action,
    }
}

/// Optional insight generation and saved-report navigation share one terminal's
/// settings and report directory, without retaining any other terminal instance.
#[derive(Clone)]
pub struct TerminalInsightActions {
    pub generate: Option<crate::interfaces::cli::commands::menus::insights::GenerateInsights>,
    pub open_reports: FollowupAction,
}
pub fn bind_terminal_insights(
    sessions: crate::application::sessions::service::SessionService,
    analyze: Option<super::insights::AnalyzeInsights>,
    directory: std::path::PathBuf,
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
) -> TerminalInsightActions {
    let generate = analyze.map(|analyze| {
        super::insights::bind_insights_generation(
            sessions,
            analyze,
            directory.clone(),
            settings.clone(),
        )
    });
    let open_reports = Arc::new(move |_| {
        Box::pin(super::insights::bind_insights_reports_menu(
            directory.clone(),
            settings.clone(),
            ui.clone(),
        )) as BoxFuture<'static, Result<(), String>>
    });
    TerminalInsightActions {
        generate,
        open_reports,
    }
}
