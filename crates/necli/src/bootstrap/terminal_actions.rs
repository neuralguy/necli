use super::settings_menu::bind_settings_menu;
use crate::{
    application::frontend::runtime::FrontendRuntimeService,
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
                menus::{
                    api::{api_interactive, api_sync_models, ProviderMenu},
                    autoprune::autoprune_interactive,
                    git::git_interactive,
                    help::{help_sections, HelpPagesRequest, HelpSectionsOverlay},
                    helpers::helpers_interactive,
                    permissions::permissions_interactive,
                    routers::routers_interactive,
                    settings::MenuDependencies,
                    tools::tools_interactive,
                },
                registry::by_category,
            },
            ui::{
                clipboard_copy::copy_to_clipboard,
                overlays::{
                    CardDetails, ChoiceOverlay, ChoiceRequest, MarkedChoiceRequest,
                    ProviderColumns, TextRequest,
                },
                shell::ShellUpdate,
            },
        },
        shared::localization::Localization,
    },
};
use futures::future::BoxFuture;
use serde_json::json;
use std::{io::IsTerminal, sync::Arc};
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
        render: crate::interfaces::cli::commands::definitions::contracts::LocalMenuRenderer,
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
                .send(ShellUpdate::MenuOverlay(render(request)))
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
        mut catalog: crate::interfaces::cli::commands::menus::plugins::PluginCatalog,
    ) -> BoxFuture<'_, crate::interfaces::cli::commands::menus::plugins::PluginSelection> {
        use crate::interfaces::cli::commands::menus::plugins::PluginSelection;
        Box::pin(async move {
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
        render: crate::interfaces::cli::commands::definitions::contracts::LocalTextRenderer,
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
                .send(ShellUpdate::MenuOverlay(render(request)))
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
    fn choose_sessions(
        &self,
        mut selector: crate::interfaces::cli::ui::menu::SessionSelector,
    ) -> BoxFuture<'_, crate::interfaces::cli::ui::menu::SessionResponse> {
        Box::pin(async move {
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
    fn choose_models(
        &self,
        mut selector: crate::interfaces::cli::ui::menu::ModelSelector,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let response = selector.attach();
            self.updates
                .send(ShellUpdate::Models(Box::new(selector)))
                .ok()?;
            response.await.ok().flatten()
        })
    }
    fn choose_theme(
        &self,
        mut selector: crate::interfaces::cli::commands::menus::themes::ThemeSelector,
    ) -> BoxFuture<'_, Option<(String, String)>> {
        Box::pin(async move {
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
        if !std::io::stdin().is_terminal() || !std::io::stderr().is_terminal() {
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
            let _ = self.updates.send(ShellUpdate::Append(lines));
            return Box::pin(async { Ok(()) });
        }
        let sections = Arc::new(help_sections(localization, self.settings.as_ref()));
        let page_number = localization
            .t(
                "help.page_number",
                json!({"current":"{current}","total":"{total}"})
                    .as_object()
                    .unwrap(),
            )
            .unwrap_or_else(|_| "{current}/{total}".into());
        let hint = crate::interfaces::cli::ui::overlays::menu_hints(
            self.settings.as_ref(),
            &[
                ("←→", "help.navigate_pages"),
                ("Esc", "help.sections"),
                ("Home", "help.first_page"),
                ("End", "help.last_page"),
            ],
        )
        .trim_start()
        .to_owned();
        Box::pin(async move {
            let mut cursor = 0;
            loop {
                let (response, receive) = oneshot::channel();
                let overlay = HelpSectionsOverlay::new(
                    sections.clone(),
                    self.settings.clone(),
                    cursor,
                    response,
                );
                self.updates
                    .send(ShellUpdate::MenuOverlay(Box::new(overlay)))
                    .map_err(|_| "Terminal is closed")?;
                let Some(index) = receive.await.ok().flatten() else {
                    break;
                };
                let Some(section) = sections.get(index) else {
                    break;
                };
                cursor = index;
                let (response, receive) = oneshot::channel();
                self.updates
                    .send(ShellUpdate::Help(HelpPagesRequest {
                        section: section.clone(),
                        page_number: page_number.clone(),
                        hint: hint.clone(),
                        settings: self.settings.clone(),
                        response,
                    }))
                    .map_err(|_| "Terminal is closed")?;
                let _ = receive.await;
            }
            Ok(())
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
    settings: Arc<dyn SettingsPort>,
    updates: mpsc::UnboundedSender<ShellUpdate>,
    providers: Arc<crate::application::providers::service::ProviderService>,
    runtime: Arc<FrontendRuntimeService>,
    settings_menu: Arc<MenuDependencies>,
    permissions: Arc<dyn PermissionSettings>,
    git: Arc<dyn GitRepository>,
    diagnostics: Arc<dyn DiagnosticSink>,
) -> TerminalActions {
    let ui = Arc::new(ShellCommands {
        settings: settings.clone(),
        updates,
    });
    let tools = settings_menu.tools.clone();
    let settings_action = bind_settings_menu(settings_menu, ui.clone());
    let menu_ui = ui.clone();
    let menu_action: MenuAction = Arc::new(move |name, rest| {
        let providers = providers.clone();
        let runtime = runtime.clone();
        let (tools, settings, ui, permissions) = (
            tools.clone(),
            settings.clone(),
            menu_ui.clone(),
            permissions.clone(),
        );
        let (git, diagnostics) = (git.clone(), diagnostics.clone());
        Box::pin(async move {
            match name.as_str() {
                "autoprune" => {
                    autoprune_interactive(settings, diagnostics.as_ref(), ui.as_ref()).await?;
                    Ok(SlashResult::default())
                }
                "tools" => {
                    tools_interactive(tools.as_ref(), settings.as_ref(), ui.as_ref()).await?;
                    Ok(SlashResult::default())
                }
                "permissions" => {
                    permissions_interactive(
                        permissions.as_ref(),
                        tools.as_ref(),
                        settings.as_ref(),
                        ui.as_ref(),
                    )
                    .await?;
                    Ok(SlashResult::default())
                }
                "git" => {
                    let workdir = runtime.working_directory();
                    git_interactive(
                        &workdir.to_string_lossy(),
                        git,
                        Some(&ui.updates),
                        diagnostics,
                        settings,
                        ui.as_ref(),
                    )
                    .await?;
                    Ok(SlashResult::default())
                }
                "api" => {
                    api_interactive(&ProviderMenu::new(providers, runtime, settings, ui.clone()))
                        .await
                }
                "api_sync_models" => {
                    let id = (!rest.trim().is_empty()).then(|| rest.trim());
                    api_sync_models(
                        id,
                        &ProviderMenu::new(providers, runtime, settings, ui.clone()),
                    )
                    .await?;
                    Ok(SlashResult::default())
                }
                "routers" => {
                    routers_interactive(&ProviderMenu::new(
                        providers,
                        runtime,
                        settings,
                        ui.clone(),
                    ))
                    .await?;
                    Ok(SlashResult::default())
                }
                "helpers" => {
                    helpers_interactive(&ProviderMenu::new(
                        providers,
                        runtime,
                        settings,
                        ui.clone(),
                    ))
                    .await?;
                    Ok(SlashResult::default())
                }
                _ => Err(format!("Menu is not yet available: {name}")),
            }
        })
    });
    let helper_menu = menu_action.clone();
    let settings_action: FollowupAction = Arc::new(move |section| {
        if section == "helpers" {
            let open = helper_menu.clone();
            Box::pin(async move { open(section, String::new()).await.map(|_| ()) })
        } else {
            settings_action(section)
        }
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
