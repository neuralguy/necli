use super::super::definitions::contracts::{CommandUi, MenuItem};
use crate::{
    core::ports::settings::SettingsPort,
    interfaces::{
        cli::ui::{
            configuration::legacy_read::use_ui_settings,
            formatting::{format_tokens, progress_bar},
        },
        shared::{formatting::format_cost, localization::Localization},
    },
};
use serde_json::{json, Value};
use std::sync::Arc;

fn enabled(settings: &dyn SettingsPort, key: &str) -> bool {
    settings
        .get(key, false.into())
        .as_bool()
        .unwrap_or_default()
}
fn text(settings: &dyn SettingsPort, key: &str, default: &str) -> String {
    settings
        .get(key, default.into())
        .as_str()
        .unwrap_or(default)
        .into()
}

pub fn build_status_preview(settings: Arc<dyn SettingsPort>) -> String {
    if !enabled(settings.as_ref(), "statusline.enabled") {
        return String::new();
    }
    let label = |key: &str, default: &str| text(settings.as_ref(), key, default);
    let separator = label("symbols.separator", " · ");
    let cache = label("symbols.cache_tokens", "♻");
    let input = label("symbols.input_tokens", "↑");
    let output = label("symbols.output_tokens", "↓");
    let estimate = label("symbols.estimate", "≈");
    let bars =
        use_ui_settings(settings.clone(), || progress_bar(32000, 128000, None)).unwrap_or_default();
    let queue = Localization::new(settings.as_ref())
        .t("queue.waiting", json!({"n":2}).as_object().unwrap())
        .unwrap_or_default();
    let groups = [
        vec![
            ("provider", "demo-provider".into()),
            ("model", "demo-model".into()),
            ("balance", "42.50$".into()),
        ],
        vec![
            ("messages", "🗩 12".into()),
            (
                "main_usage",
                format!(
                    "main {cache}{} {input}{} {output}{} {estimate}{}",
                    format_tokens(24000),
                    format_tokens(8000),
                    format_tokens(3000),
                    format_cost(0.15)
                ),
            ),
            (
                "subagent_usage",
                format!(
                    "sub {cache}{} {input}{} {output}{} {estimate}{}",
                    format_tokens(6000),
                    format_tokens(2000),
                    format_tokens(1000),
                    format_cost(0.04)
                ),
            ),
            (
                "context",
                format!("{bars} {}/{}", format_tokens(32000), format_tokens(128000)),
            ),
        ],
        vec![("git", "demo-branch +10 ~3 -2".into())],
        vec![("queue", queue)],
    ];
    groups
        .into_iter()
        .filter_map(|group| {
            let values = group
                .into_iter()
                .filter_map(|(name, value)| {
                    enabled(settings.as_ref(), &format!("statusline.{name}")).then_some(value)
                })
                .collect::<Vec<_>>();
            (!values.is_empty()).then(|| format!("[{}]", values.join(&separator)))
        })
        .collect::<Vec<_>>()
        .join(&separator)
}

pub async fn statusline_interactive(
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let localization = Localization::new(settings.as_ref());
    let tr = |key: &str| {
        localization
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    };
    let selected = settings.get("statusline", Value::Null);
    let entries = selected
        .as_object()
        .map(|keys| keys.keys().cloned().collect::<Vec<_>>())
        .unwrap_or_else(|| {
            [
                "enabled",
                "provider",
                "model",
                "balance",
                "messages",
                "main_usage",
                "subagent_usage",
                "context",
                "git",
                "queue",
            ]
            .map(str::to_owned)
            .to_vec()
        });
    let mut cursor = 0;
    loop {
        let items = entries
            .iter()
            .map(|key| {
                let name = format!("statusline.{key}");
                let on = enabled(settings.as_ref(), &name);
                MenuItem {
                    label: tr(&name),
                    value: text(
                        settings.as_ref(),
                        if on {
                            "menu_icons.enabled"
                        } else {
                            "menu_icons.disabled"
                        },
                        if on { "●" } else { "○" },
                    ),
                    ..Default::default()
                }
            })
            .collect();
        let preview = build_status_preview(settings.clone());
        let Some(choice) = ui
            .choose_compact_status(tr("statusline.title"), preview, items, cursor)
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        let Some(key) = entries.get(choice) else {
            return Ok(());
        };
        let name = format!("statusline.{key}");
        settings.set_value(&name, (!enabled(settings.as_ref(), &name)).into())?;
    }
}
