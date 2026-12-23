use super::super::definitions::contracts::{CommandContext, MenuItem};
use std::sync::Arc;

pub fn validate_proxy(url: &str) -> bool {
    let lower = url.to_ascii_lowercase();
    ["http://", "https://", "socks://", "socks5://", "socks5h://"]
        .iter()
        .any(|prefix| lower.starts_with(prefix))
}

pub async fn proxy_interactive(context: &CommandContext) -> Result<(), String> {
    let mut cursor = 0;
    loop {
        let current = context
            .setting("proxy", "")
            .as_str()
            .unwrap_or_default()
            .to_owned();
        let items = vec![
            MenuItem {
                label: context.tr("proxy.set"),
                hint: context.tr("proxy.set_hint"),
                value: if current.is_empty() {
                    context.tr("proxy.none")
                } else {
                    current
                },
            },
            MenuItem {
                label: context.tr("proxy.clear"),
                hint: context.tr("proxy.clear_hint"),
                value: String::new(),
            },
        ];
        let Some(choice) = super::params::choose_settings(
            context.ui.as_ref(),
            context.settings.clone(),
            context.tr("proxy.title"),
            context.tr("proxy.header"),
            items,
            super::params::SettingsSelection {
                selected: cursor,
                destructive: Some(1),
                ..Default::default()
            },
        )
        .await
        else {
            return Ok(());
        };
        cursor = choice;
        if choice == 0 {
            let invalid = context.tr("proxy.invalid");
            let input = context
                .ui
                .ask_text(
                    format!("{} (http://… / socks5://…):", context.tr("proxy.enter")),
                    Some(Arc::new(move |raw| {
                        (!raw.is_empty() && !validate_proxy(raw)).then(|| invalid.clone())
                    })),
                )
                .await;
            if let Some(raw) = input.filter(|s| !s.is_empty()) {
                context.settings.set_value("proxy", raw.into())?;
                context.runtime.invalidate_model();
            }
        } else if choice == 1 {
            context.settings.set_value("proxy", "".into())?;
            context.runtime.invalidate_model();
        }
    }
}
