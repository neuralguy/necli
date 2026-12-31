use super::contracts::{CommandContext, CommandUi, MenuItem, SlashResult};
use crate::{
    application::providers::service::ProviderService,
    commands::{
        menus::proxy::{proxy_interactive, validate_proxy},
        models::{select_api_model_menu, ModelMenuOptions},
    },
    core::{models::providers::ModelConfigurationView, ports::settings::SettingsPort},
    provider_usage::format_provider_usage,
};
use futures::future::BoxFuture;
use serde_json::Value;
use std::sync::Arc;

type ResultFuture<'a> = BoxFuture<'a, Result<SlashResult, String>>;

async fn menu(context: &CommandContext, name: &str, rest: &str) -> Result<SlashResult, String> {
    let action = context
        .menu_action
        .as_ref()
        .ok_or_else(|| format!("{name} workflow is not composed for this run"))?;
    action(name.into(), rest.into()).await
}

#[derive(Default)]
struct UsageSubscriptions(Vec<Arc<dyn Fn() + Send + Sync>>);
impl Drop for UsageSubscriptions {
    fn drop(&mut self) {
        for unsubscribe in self.0.drain(..) {
            unsubscribe();
        }
    }
}

pub(in crate::commands) enum CatalogChoice {
    Model { provider: String, model: String },
    Action(&'static str),
}

pub(in crate::commands) async fn choose_model_catalog(
    service: &ProviderService,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
    active_provider: &str,
    current: (String, String),
    actions: impl IntoIterator<Item = (&'static str, String, &'static str)>,
) -> Result<Option<CatalogChoice>, String> {
    let mut providers = service.list_providers();
    providers.sort_by_key(|provider| provider.descriptor.id != active_provider);
    let mut catalog = Vec::new();
    let mut choices = Vec::new();
    let mut labels = Vec::new();
    let mut subscriptions = UsageSubscriptions::default();
    let mut usage_providers = Vec::new();
    for provider in providers {
        let id = &provider.descriptor.id;
        if !provider.enabled && id != active_provider {
            continue;
        }
        let mut label = provider.descriptor.name.clone();
        let usage = service.usage(id).values;
        if provider.descriptor.capabilities.usage_reporting {
            label.push_str(&format!(
                " [{}]",
                format_provider_usage(Some(&usage)).unwrap_or_default()
            ));
        } else if let Some(balance) = usage.get("balance").and_then(Value::as_f64) {
            label.push_str(&format!(" {balance:.2}$"));
        }
        let first = catalog.len();
        for mut model in provider.models {
            model.provider_id.clone_from(id);
            labels.push(label.clone());
            choices.push(CatalogChoice::Model {
                provider: id.clone(),
                model: model.model_id.clone(),
            });
            catalog.push(model);
        }
        if provider.descriptor.capabilities.usage_reporting && provider.authenticated {
            usage_providers.push((id.clone(), provider.descriptor.name, first..catalog.len()));
        }
    }
    let mut action_indices = Vec::new();
    for (id, label, action) in actions {
        action_indices.push(catalog.len());
        choices.push(CatalogChoice::Action(action));
        labels.push(label.clone());
        catalog.push(ModelConfigurationView {
            model_id: id.into(),
            display_name: label,
            ..Default::default()
        });
    }
    let live_labels = Arc::new(parking_lot::RwLock::new(labels.clone()));
    let has_usage = !usage_providers.is_empty();
    for (provider_id, name, indices) in usage_providers {
        let shared = live_labels.clone();
        subscriptions.0.push(service.subscribe_usage(
            &provider_id,
            Arc::new(move |snapshot| {
                let usage = format_provider_usage(Some(&snapshot.values)).unwrap_or_default();
                let label = format!("{name} [{usage}]");
                shared.write()[indices.clone()].fill(label);
            }),
        ));
        service.schedule_usage_refresh(&provider_id, false);
    }
    let choice = select_api_model_menu(
        catalog,
        ModelMenuOptions {
            current_provider_id: current.0,
            current_id: current.1,
            group_labels: Some(labels),
            live_group_labels: has_usage.then_some(live_labels),
            catalog: true,
            action_indices,
            ..Default::default()
        },
        settings,
        ui,
    )
    .await?;
    Ok(choice.map(|index| choices.swap_remove(index)))
}

pub async fn _run_model_menu(
    mut result: SlashResult,
    context: &CommandContext,
) -> Result<SlashResult, String> {
    loop {
        let active_provider = context.setting("active_api", "");
        let active_provider = active_provider.as_str().unwrap_or_default();
        let active_model = context.setting("active_api_model", "");
        let active_model = active_model.as_str().unwrap_or_default();
        let current = context.runtime.agent_run().model();
        let selection = if current.model_id.is_empty() {
            (active_provider.into(), active_model.into())
        } else {
            (current.provider_id.clone(), current.model_id.clone())
        };
        let choice = choose_model_catalog(
            &context.providers,
            context.settings.clone(),
            context.ui.as_ref(),
            active_provider,
            selection,
            [
                (
                    "__refresh_models__",
                    context.tr("api.refresh_models"),
                    "api_sync_models",
                ),
                ("__router_manager__", context.tr("routers.title"), "routers"),
            ],
        )
        .await?;
        match choice {
            Some(CatalogChoice::Action(action)) => {
                menu(context, action, "").await?;
            }
            Some(CatalogChoice::Model { provider, model }) => {
                if provider != active_provider
                    || model != active_model
                    || provider != current.provider_id
                    || model != current.model_id
                {
                    result.switch_api = Some(provider);
                    result.switch_api_model = Some(model);
                }
                return Ok(result);
            }
            None => return Ok(result),
        }
    }
}

pub fn models(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(_run_model_menu(SlashResult::default(), context))
}
pub fn stats(context: &CommandContext) -> ResultFuture<'_> {
    let period = context
        .rest
        .trim()
        .parse::<u64>()
        .ok()
        .map_or_else(String::new, |n| n.to_string());
    Box::pin(async move { menu(context, "stats", &period).await })
}
pub fn insights(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        let mut cursor = 0;
        loop {
            let items = vec![
                MenuItem::label(context.tr("insights.generate")),
                MenuItem::label(context.tr("insights.reports.title")),
            ];
            let preview = context.ui.local_view_only();
            let subtitle = if preview {
                context.tr("menu.turn_preview_only")
            } else {
                String::new()
            };
            let choice = context
                .ui
                .choose_compact(context.tr("insights.title"), subtitle, items, cursor, false)
                .await;
            if preview {
                if choice.is_some() {
                    context
                        .ui
                        .secondary_notice(context.tr("menu.available_after_turn"));
                }
                return Ok(SlashResult::default());
            }
            match choice {
                Some(0) => return menu(context, "insights_generate", "").await,
                Some(1) => {
                    let action = context
                        .settings_action
                        .as_ref()
                        .ok_or("Report management is not composed for this run")?;
                    action("insights_reports".into()).await?;
                    cursor = 1;
                }
                _ => return Ok(SlashResult::default()),
            }
        }
    })
}
pub fn settings(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        let action = context
            .settings_action
            .as_ref()
            .ok_or("Settings workflow is not composed for this run")?;
        action(context.command_name.trim_start_matches('/').into()).await?;
        Ok(SlashResult::default())
    })
}
pub fn help_command(context: &CommandContext) -> ResultFuture<'_> {
    context.ui.show_help(context)
}
pub fn web(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        crate::commands::menus::web::web_interactive(context).await?;
        Ok(SlashResult::default())
    })
}
pub fn proxy(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        let value = context.rest.trim();
        if value.is_empty() {
            proxy_interactive(context).await?;
        } else if matches!(
            value.to_ascii_lowercase().as_str(),
            "off" | "none" | "clear" | "-"
        ) {
            context.settings.set_value("proxy", "".into())?;
            context.runtime.invalidate_model();
        } else if validate_proxy(value) {
            context.settings.set_value("proxy", value.into())?;
            context.runtime.invalidate_model();
        }
        Ok(SlashResult::default())
    })
}
pub fn poke(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        Ok(SlashResult {
            poke_question: Some(context.rest.trim().into()),
            ..Default::default()
        })
    })
}
macro_rules! route {
    ($function:ident, $name:literal) => {
        pub fn $function(context: &CommandContext) -> ResultFuture<'_> {
            Box::pin(menu(context, $name, &context.rest))
        }
    };
}
route!(git, "git");
route!(tasks, "tasks");
route!(plugin, "plugin");
pub fn skills(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        if let Some(service) = &context.skills {
            super::super::menus::skills::skills_interactive(
                service,
                context.settings.as_ref(),
                context.ui.as_ref(),
            )
            .await?;
        }
        Ok(SlashResult::default())
    })
}
route!(agents, "agents");
route!(permissions, "permissions");
route!(tools, "tools");
route!(plan, "plan");
route!(api, "api");
route!(telegram, "telegram");
route!(autoprune, "autoprune");
route!(mentor, "mentor");
pub fn sandbox(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(crate::commands::menus::sandbox::sandbox_interactive(
        context,
    ))
}
