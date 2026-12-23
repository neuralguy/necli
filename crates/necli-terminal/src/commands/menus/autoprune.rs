use super::super::definitions::contracts::{CommandUi, MenuItem, TextValidator};
use crate::interfaces::cli::ui::overlays::{CardDecoration, CardDetails};
use crate::{
    application::{autoprune_policy::AutoprunePolicy, diagnostics::emit},
    core::{
        model_mapper::truthy,
        ports::{diagnostics::DiagnosticSink, settings::SettingsPort},
    },
    interfaces::shared::{
        localization::Localization,
        settings_catalog::{AutoPruneFeature, AutoPruneOption, AUTOPRUNE_FEATURES},
    },
};
use serde_json::{json, Value};
use std::sync::Arc;

fn tr(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}
fn state(on: bool, settings: &dyn SettingsPort) -> String {
    tr(settings, if on { "autoprune.on" } else { "autoprune.off" })
}
fn format_value(
    policy: &AutoprunePolicy,
    profile: &str,
    key: &str,
    default: i64,
) -> Result<String, String> {
    let value = policy
        .profile_get(profile, key, default.into())?
        .as_i64()
        .unwrap_or(default);
    if matches!(
        key,
        "autoprune_compress_at_tokens" | "autoprune_min_context_tokens"
    ) {
        let raw = value.unsigned_abs().to_string();
        let n = raw.len();
        let mut pretty = String::new();
        if value < 0 {
            pretty.push('-');
        }
        for (i, ch) in raw.chars().enumerate() {
            if i != 0 && (n - i) % 3 == 0 {
                pretty.push(' ');
            }
            pretty.push(ch);
        }
        Ok(pretty)
    } else if key == "autoprune_safety_percent" {
        Ok(format!("{value}%"))
    } else {
        Ok(value.to_string())
    }
}
pub fn validate_positive_int(
    raw: &str,
    maximum: Option<i64>,
    settings: &dyn SettingsPort,
) -> Option<String> {
    if raw.is_empty() {
        return None;
    }
    let Ok(n) = raw.parse::<i64>() else {
        return Some(tr(settings, "autoprune.invalid_int"));
    };
    if n <= 0 {
        return Some(tr(settings, "autoprune.invalid_int"));
    }
    maximum
        .filter(|maximum| n > *maximum)
        .map(|_| tr(settings, "autoprune.invalid_percent"))
}
pub fn set_profile_value(
    profile: &str,
    key: &str,
    value: Value,
    settings: &dyn SettingsPort,
    diagnostics: &dyn DiagnosticSink,
) -> Result<(), String> {
    if !AutoprunePolicy::PROFILES.contains(&profile) {
        return Err(format!("unknown autoprune profile: {profile}"));
    }
    let name = format!(
        "autoprune_{profile}_{}",
        key.strip_prefix("autoprune_").unwrap_or(key)
    );
    settings.set_value(&name, value.clone())?;
    emit(
        diagnostics,
        "info",
        "cli.autoprune.setting_changed",
        "",
        json!({"key":name,"value":value}).as_object(),
    );
    Ok(())
}
pub fn set_feature_profile(
    key: &str,
    profile: &str,
    settings: &dyn SettingsPort,
    diagnostics: &dyn DiagnosticSink,
) -> Result<(), String> {
    settings.set_value(&format!("{key}_mode"), profile.into())?;
    emit(
        diagnostics,
        "info",
        "cli.autoprune.profile_changed",
        "",
        json!({"feature":key,"profile":profile}).as_object(),
    );
    Ok(())
}
pub async fn edit_parameter(
    profile: &str,
    (key, label, _, default, maximum): AutoPruneOption,
    policy: &AutoprunePolicy,
    settings: Arc<dyn SettingsPort>,
    diagnostics: &dyn DiagnosticSink,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let localization = Localization::new(settings.as_ref());
    let label = tr(settings.as_ref(), label);
    let caption = localization.t(
        "autoprune.enter_value",
        json!({"name":label}).as_object().unwrap(),
    )?;
    let initial = format_value(policy, profile, key, default)?
        .replace(' ', "")
        .trim_end_matches('%')
        .to_owned();
    let owner = settings.clone();
    let validate: TextValidator =
        Arc::new(move |raw| validate_positive_int(raw, maximum, owner.as_ref()));
    if let Some(value) = ui
        .ask_text_default(format!("{caption}:"), initial, Some(validate))
        .await
        .filter(|s| !s.is_empty())
    {
        let numeric = value
            .parse::<i64>()
            .map_err(|_| tr(settings.as_ref(), "autoprune.invalid_int"))?;
        set_profile_value(profile, key, numeric.into(), settings.as_ref(), diagnostics)?;
    }
    Ok(())
}

async fn feature_menu(
    (key, label, hint, parameters): AutoPruneFeature,
    policy: &AutoprunePolicy,
    settings: Arc<dyn SettingsPort>,
    diagnostics: &dyn DiagnosticSink,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let tr = |key: &str| tr(settings.as_ref(), key);
    let mut cursor = 0;
    loop {
        let profile = policy.feature_profile(key);
        let current = truthy(&policy.profile_get(&profile, key, true.into())?);
        let mut items = vec![
            MenuItem {
                label: tr(if current {
                    "autoprune.disable"
                } else {
                    "autoprune.enable"
                }),
                hint: tr("autoprune.feature_toggle_hint"),
                value: String::new(),
            },
            MenuItem {
                label: tr(&format!("autoprune.mode_{profile}")),
                hint: tr(&format!("autoprune.mode_{profile}_hint")),
                value: String::new(),
            },
        ];
        for &(parameter, label, hint, default, _) in parameters {
            items.push(MenuItem {
                label: tr(label),
                hint: tr(hint),
                value: format_value(policy, &profile, parameter, default)?,
            });
        }
        let details = CardDetails {
            center_selection: false,
            status: state(current, settings.as_ref()),
            status_role: if current { "success" } else { "muted" },
            facts: vec![tr(hint)],
            decorations: items
                .iter()
                .map(|_| CardDecoration {
                    label_role: "action",
                    badge_role: "warning",
                    ..Default::default()
                })
                .collect(),
        };
        let Some(choice) =
            super::_style::list_card(ui, tr(label), items, cursor, details, true).await
        else {
            return Ok(());
        };
        cursor = choice;
        match choice {
            0 => set_profile_value(
                &profile,
                key,
                (!current).into(),
                settings.as_ref(),
                diagnostics,
            )?,
            1 => {
                let next = if profile == "all" { "no_cache" } else { "all" };
                set_profile_value(next, key, current.into(), settings.as_ref(), diagnostics)?;
                for &(parameter, _, _, default, _) in parameters {
                    let value = policy.profile_get(&profile, parameter, default.into())?;
                    set_profile_value(next, parameter, value, settings.as_ref(), diagnostics)?;
                }
                set_feature_profile(key, next, settings.as_ref(), diagnostics)?;
            }
            choice => {
                if let Some(&parameter) = parameters.get(choice - 2) {
                    edit_parameter(
                        &profile,
                        parameter,
                        policy,
                        settings.clone(),
                        diagnostics,
                        ui,
                    )
                    .await?;
                }
            }
        }
    }
}

pub async fn autoprune_interactive(
    settings: Arc<dyn SettingsPort>,
    diagnostics: &dyn DiagnosticSink,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let policy = AutoprunePolicy::new(settings.clone());
    let tr = |key: &str| tr(settings.as_ref(), key);
    let mut cursor = 0;
    loop {
        let master = policy.enabled();
        let role = |active| if active { "success" } else { "muted" };
        let badge = |active| CardDecoration {
            badge_role: role(active),
            ..Default::default()
        };
        let mut decorations = vec![badge(master)];
        let mut items = vec![MenuItem {
            label: tr("autoprune.master"),
            hint: tr("autoprune.master_hint"),
            value: state(master, settings.as_ref()),
        }];
        for &(key, label, hint, _) in AUTOPRUNE_FEATURES {
            let profile = policy.feature_profile(key);
            let feature = truthy(&policy.profile_get(&profile, key, true.into())?);
            decorations.push(badge(feature));
            items.push(MenuItem {
                label: tr(label),
                hint: tr(hint),
                value: state(feature, settings.as_ref()),
            });
        }
        let Some(choice) = ui
            .detailed_card(
                tr("autoprune.title"),
                state(master, settings.as_ref()),
                items,
                cursor,
                CardDetails {
                    status: state(master, settings.as_ref()),
                    status_role: role(master),
                    decorations,
                    ..Default::default()
                },
            )
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        if choice == 0 {
            settings.set_value("autoprune_enabled", (!master).into())?;
            emit(
                diagnostics,
                "info",
                "cli.autoprune.master_changed",
                "",
                json!({"enabled":!master}).as_object(),
            );
        } else if let Some(&feature) = AUTOPRUNE_FEATURES.get(choice - 1) {
            feature_menu(feature, &policy, settings.clone(), diagnostics, ui).await?;
        }
    }
}
