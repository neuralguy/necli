use super::{headless_root::RuntimeComposition, model_selection::default_model};
use crate::{
    application::{
        agent::{
            interactive_lifecycle::LiveDelivery, interactive_services::recorded_continuation,
            main_lifecycle::start_working_round, runner::AgentRun,
            subagent_api::MAX_SUBAGENT_CONCURRENCY,
        },
        conversation::SharedApiSession,
        frontend::contracts::{api_session, AgentRunOptions, FrontendAgentRun},
        history_mapper::restore_api_session_history,
        sessions::session::Session,
    },
    core::{
        model_mapper::value_text,
        models::providers::ProviderView,
        ports::{
            interaction::UserInteractionPort, onboarding::OnboardingUi,
            permission::PermissionPolicy, settings::SettingsPort,
        },
    },
    infrastructure::providers::model_catalog,
    interfaces::{
        cli::commands::{
            helpers::resolve_or_exit,
            interactive::InteractiveOptions,
            onboarding::{ensure_default_provider, needs_onboarding, run_onboarding_async},
        },
        shared::localization::Localization,
    },
};
use parking_lot::Mutex;
use serde_json::json;
use std::{path::PathBuf, sync::Arc};

#[derive(Clone, Debug)]
pub struct TerminalStartup {
    pub provider_id: String,
    pub model_id: String,
    pub model_label: String,
    pub working_directory: PathBuf,
}

pub(super) const TTY_REQUIRED: &str =
    "Interactive terminal requires a TTY. Use necli run for non-interactive use.";

/// Startup notices are printed before the fullscreen shell exists. Follow
/// Rich's normal stdout, wrapping and automatic highlighting for the few
/// kinds of spans found here: quoted names, paths, session ids and numbers.
fn print_notice(text: &str, style: &str) -> Result<(), String> {
    use crate::interfaces::cli::ui::{
        configuration::themes::rich_style_prefix, text_layout::rich_line_ranges,
    };
    use regex::Regex;
    use std::{
        io::{self, IsTerminal, Write},
        sync::LazyLock,
    };
    static HIGHLIGHTS: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(concat!(
            r#"'[^']*'|"[^"]*"|"#,
            r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b|",
            r"(?P<path>/[^\s]*)|(?P<constant>\b(?:None|True|False)\b)|",
            r"(?P<number>\b(?:0x[0-9a-fA-F]+|[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)\b)",
        ))
        .unwrap()
    });
    let mut output = io::stdout().lock();
    let terminal = output.is_terminal() || std::env::var_os("FORCE_COLOR").is_some();
    let columns = std::env::var("COLUMNS")
        .ok()
        .and_then(|v| v.parse().ok())
        .filter(|&n| n > 0)
        .or_else(|| {
            if terminal {
                crossterm::terminal::size().ok().map(|(w, _)| w as usize)
            } else {
                None
            }
        })
        .unwrap_or(80);
    let mut rendered = String::new();
    for line in text.split('\n') {
        for range in rich_line_ranges(line, columns) {
            let item = &line[range];
            let mut append = |text: &str, style: &str| {
                if text.is_empty() {
                    return;
                }
                let paint = if terminal {
                    rich_style_prefix(style)
                } else {
                    String::new()
                };
                if paint.is_empty() {
                    rendered.push_str(text);
                } else {
                    rendered.push_str(&paint);
                    rendered.push_str(text);
                    rendered.push_str("\x1b[0m");
                }
            };
            let mut at = 0;
            for matched in HIGHLIGHTS.captures_iter(item) {
                let token = matched.get(0).unwrap();
                let previous = &item[at..token.start()];
                let number = matched.name("number").is_some();
                let path = matched.name("path").is_some();
                if path && previous.ends_with(char::is_alphanumeric) {
                    continue;
                }
                let signed = number
                    && previous
                        .strip_suffix('-')
                        .is_some_and(|s| s.is_empty() || s.ends_with(char::is_whitespace));
                let start = token.start() - usize::from(signed);
                append(&item[at..start], style);
                let value = &item[start..token.end()];
                if number {
                    append(value, &format!("bold cyan {style}"));
                } else if matched.name("constant").is_some() {
                    append(value, &format!("italic {style}"));
                } else if path {
                    let (directory, file) = value.split_at(value.rfind('/').unwrap() + 1);
                    if style == "dim" {
                        append(directory, "dim magenta");
                        append(file, "dim bright_magenta");
                    } else {
                        append(directory, style);
                        append(file, style);
                    }
                } else {
                    append(value, style);
                }
                at = token.end();
            }
            append(&item[at..], style);
            rendered.push('\n');
        }
    }
    output
        .write_all(rendered.as_bytes())
        .map_err(|e| e.to_string())
}

fn startup_error(settings: &dyn SettingsPort, key: &str, name: &str) -> Result<(), String> {
    let notice = Localization::new(settings).t(key, json!({"name":name}).as_object().unwrap())?;
    let error = settings.get("colors.error", "".into());
    print_notice(&notice, error.as_str().unwrap_or_default())
}

fn startup_model<'a>(provider: &'a ProviderView, saved: &'a str) -> &'a str {
    if !saved.is_empty() && provider.models.iter().any(|m| m.model_id == saved) {
        saved
    } else if !provider.default_model.is_empty() {
        &provider.default_model
    } else {
        provider.models.first().map_or("", |m| &m.model_id)
    }
}

pub async fn resolve_startup(
    options: &InteractiveOptions,
    composition: &RuntimeComposition,
    onboarding: &dyn OnboardingUi,
) -> Result<Option<TerminalStartup>, String> {
    let settings = composition.settings.as_ref();
    let providers = &composition.provider_bundle.providers;
    composition.lifecycle.initialize_data()?;
    if let Some(api) = options.api_provider.as_deref().filter(|s| !s.is_empty()) {
        let Some(provider) = providers.get_provider(api) else {
            startup_error(settings, "boot.api_not_found", api)?;
            print_notice(
                &Localization::new(settings).t("boot.add_via_api", &Default::default())?,
                "dim",
            )?;
            return Ok(None);
        };
        // Select only from this provider. The interactive path never calls
        // the headless configuration routine or requires credentials here.
        let saved = if settings.get("active_api", "".into()) == api {
            settings.get("active_api_model", "".into())
        } else {
            "".into()
        };
        let model = startup_model(&provider, saved.as_str().unwrap_or_default());
        if model.is_empty() {
            startup_error(settings, "boot.no_models_for", api)?;
            return Ok(None);
        }
        settings.set_values(
            json!({"active_api":api, "active_api_model":model})
                .as_object()
                .unwrap()
                .clone(),
        )?;
    }
    if needs_onboarding(settings) {
        if !onboarding.available() {
            return Err(TTY_REQUIRED.into());
        }
        if !run_onboarding_async(providers, settings, onboarding).await? {
            return Ok(None);
        }
    } else if settings
        .get("active_api", "".into())
        .as_str()
        .unwrap_or_default()
        .is_empty()
    {
        ensure_default_provider(providers, settings)?;
    }
    // The catalog name is for presentation. A fresh profile can open the
    // terminal (and configure /api and /model) before saving a
    // callable provider/model. Do not resolve the displayed fallback to a
    // fictitious transport or apply the headless provider requirement here.
    let catalog_name = if let Some(name) = options.model.as_deref().filter(|s| !s.is_empty()) {
        match resolve_or_exit(
            name,
            settings,
            |query| model_catalog::resolve_model(query, &[]),
            || model_catalog::list_models(&[]),
        ) {
            Ok(model) => model,
            Err(notice) => {
                let error = settings.get("colors.error", "".into());
                let mut lines = notice.lines();
                if let Some(first) = lines.next() {
                    print_notice(first, error.as_str().unwrap_or_default())?;
                }
                for line in lines {
                    print_notice(line, "")?;
                }
                // _resolve_or_exit has already shown the diagnostic on stdout.
                // Propagate its nonzero status without adding a stderr prefix.
                return Err(String::new());
            }
        }
    } else {
        let fallback = default_model(settings);
        let saved = value_text(&settings.get("model", json!(fallback)));
        model_catalog::resolve_model(&saved, &[]).unwrap_or(fallback)
    };
    let provider = settings
        .get("active_api", "".into())
        .as_str()
        .unwrap_or_default()
        .to_owned();
    let model = settings
        .get("active_api_model", "".into())
        .as_str()
        .unwrap_or_default()
        .to_owned();
    // Unlike the run/serve commands, interactive takes a plain string.
    // Preserve relative paths, the spelling of symlinks, and an empty default.
    let directory = match options.workdir.as_deref().filter(|s| !s.is_empty()) {
        Some(workdir) => PathBuf::from(workdir),
        None => std::env::current_dir().map_err(|e| e.to_string())?,
    };
    let model_label = if model.is_empty() {
        catalog_name
    } else {
        providers
            .get_provider(&provider)
            .and_then(|p| p.models.into_iter().find(|m| m.model_id == model))
            .map_or_else(|| model.clone(), |m| m.display_name)
    };
    Ok(Some(TerminalStartup {
        provider_id: provider,
        model_id: model,
        model_label,
        working_directory: directory,
    }))
}

pub fn initialize_state(
    composition: &RuntimeComposition,
    startup: &TerminalStartup,
    resume: Option<&str>,
) -> Result<Option<(Session, SharedApiSession)>, String> {
    let sessions = &composition.container.session_service;
    let resume = resume.filter(|id| !id.is_empty());
    let session = match resume {
        Some(id) => match sessions.load(id)? {
            Some(session) => session,
            None => {
                startup_error(composition.settings.as_ref(), "boot.session_not_found", id)?;
                return Ok(None);
            }
        },
        None => sessions.create(&startup.working_directory.to_string_lossy())?,
    };
    let api = Arc::new(Mutex::new((composition.make_api_session)(
        &startup.provider_id,
        &startup.model_id,
    )));
    if resume.is_some() && session.message_count() > 0 {
        restore_api_session_history(&session, &mut api.lock())?;
    }
    Ok(Some((session, api)))
}

pub fn compose_agent_run(
    composition: &RuntimeComposition,
    startup: &TerminalStartup,
    session: Session,
    api: SharedApiSession,
    permissions: Arc<dyn PermissionPolicy>,
    interaction: Arc<dyn UserInteractionPort>,
) -> Result<Arc<AgentRun>, String> {
    composition.container.create_agent_run(AgentRunOptions {
        provider_id: startup.provider_id.clone(),
        model_id: startup.model_id.clone(),
        display_name: startup.model_label.clone(),
        working_directory: startup.working_directory.to_string_lossy().into_owned(),
        session: Some(Arc::new(Mutex::new(session))),
        api_session: Some(api),
        permission_policy: Some(permissions),
        interaction_port: Some(interaction),
        delivery: Some(Arc::new(LiveDelivery)),
        continuation: Some(Arc::new(recorded_continuation)),
        working_round: Some(Arc::new(start_working_round)),
        subagent_max_concurrency: composition
            .settings
            .get("subagent.max_concurrency", MAX_SUBAGENT_CONCURRENCY.into())
            .as_i64()
            .unwrap_or(MAX_SUBAGENT_CONCURRENCY),
        background: true,
        ..Default::default()
    })
}

pub type PokeRunner = Arc<
    dyn Fn(String, String) -> futures::future::BoxFuture<'static, Result<(String, String), String>>
        + Send
        + Sync,
>;
tokio::task_local! {
    static POKE_EVENTS: Arc<dyn crate::core::ports::events::EventSink>;
}

/// This event binding belongs only to the currently polled /poke request,
/// not another shell, the main agent turn, or a process-wide renderer.
pub fn active_poke_event_sink() -> Option<Arc<dyn crate::core::ports::events::EventSink>> {
    POKE_EVENTS.try_with(Arc::clone).ok()
}
pub(crate) async fn with_poke_events<F: std::future::Future>(
    events: Arc<dyn crate::core::ports::events::EventSink>,
    body: F,
) -> F::Output {
    POKE_EVENTS.scope(events, body).await
}

pub fn create_active_poke_runner(
    run: Arc<dyn FrontendAgentRun>,
    composition: &RuntimeComposition,
) -> PokeRunner {
    use crate::{
        core::{
            models::mode::AgentMode,
            ports::{cancellation::CancellationSource, events::NullEventSink},
        },
        infrastructure::tools::{
            catalog::RegistryToolCatalog,
            executor::{RegistryToolExecutor, WorkingDirectoryContext},
            runtime::catalog::ToolHandler,
            shell::ShellTool,
        },
    };
    let settings = composition.settings.clone();
    let make_api = composition.make_api_session.clone();
    let make_helpers = composition.make_helpers.clone();
    let registry = composition.registry.clone();
    let background = composition.background.clone();
    let hooks = composition.container.hooks.clone();
    let diagnostics = composition.container.runtime.diagnostics.clone();
    let cancellation_factory = composition.cancellation_factory.clone();
    // Keep only the initial selection for the last-resort fallback. Never
    // route a new question through the startup conversation itself.
    let initial = api_session(run.conversation().as_ref())
        .map(|session| session.lock().selection.clone())
        .unwrap_or_default();
    Arc::new(move |question, context| {
        let selected = run.model();
        let fallback = |value: String, key: &str, initial: &str| {
            if value.is_empty() {
                settings
                    .get(key, "".into())
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .unwrap_or(initial)
                    .to_owned()
            } else {
                value
            }
        };
        let provider = fallback(selected.provider_id, "active_api", &initial.provider_id);
        let model = fallback(selected.model_id, "active_api_model", &initial.model_id);
        if provider.is_empty() || model.is_empty() {
            return Box::pin(async { Err("No active API model is configured for /poke".into()) });
        }
        let make_api = make_api.clone();
        let make_helpers = make_helpers.clone();
        let workdir = run.working_directory();
        let permission_policy = run.context().lock().permission_policy.clone();
        let isolated = Arc::new(registry.copy());
        let cancellation: Arc<Mutex<Option<Arc<dyn CancellationSource>>>> =
            Arc::new(Mutex::new(None));
        if let Some(mut tool) = isolated.get("shell") {
            let cwd = workdir.clone();
            let slot = cancellation.clone();
            let timeout = settings
                .get("shell_foreground_timeout_seconds", 60.into())
                .as_f64()
                .unwrap_or(60.);
            let shell = ShellTool::new(background.clone(), timeout);
            tool.handler = ToolHandler::sync(move |call| {
                let request = slot.lock().clone();
                shell.execute(call, &cwd, request.as_deref())
            });
            isolated.register(tool);
        }
        let catalog = Arc::new(RegistryToolCatalog::new(
            isolated.clone(),
            settings.clone(),
            None,
        ));
        let executor = Arc::new(RegistryToolExecutor {
            registry: isolated,
            catalog: catalog.clone(),
            permission_policy,
            event_sink: Arc::new(NullEventSink),
            hooks: hooks.clone(),
            diagnostics: diagnostics.clone(),
            cancellation_factory: cancellation_factory.clone(),
            mode: AgentMode::Agent,
            handler_context: Arc::new(WorkingDirectoryContext),
            bind_cancellation: Arc::new(move |next| *cancellation.lock() = next),
            prepare_result: None,
            sandbox_workspace: None,
        });

        Box::pin(async move {
            let api = Arc::new(Mutex::new(make_api(&provider, &model)));
            let mut helper = make_helpers(api);
            helper.configure_poke_tools(catalog, executor, &workdir);
            helper
                .poke(&question, &context, active_poke_event_sink())
                .await
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::models::providers::ModelConfigurationView;

    #[test]
    fn startup_prefers_an_existing_choice_then_default_then_first_model() {
        let mut provider = ProviderView {
            default_model: "recommended".into(),
            models: ["first", "saved"]
                .map(|id| ModelConfigurationView {
                    model_id: id.into(),
                    ..Default::default()
                })
                .to_vec(),
            ..Default::default()
        };
        assert_eq!(startup_model(&provider, "saved"), "saved");
        assert_eq!(startup_model(&provider, "removed"), "recommended");
        assert_eq!(startup_model(&provider, ""), "recommended");
        provider.default_model.clear();
        assert_eq!(startup_model(&provider, "removed"), "first");
        provider.models.clear();
        assert!(startup_model(&provider, "saved").is_empty());
    }
}
