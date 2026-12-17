use super::{
    commands::MenuResult,
    models_menu::collect_models,
    settings_panel::{action, Action, SettingsPanel},
};
use crate::{
    application::{autoprune_policy::AutoprunePolicy, model_routes::ModelRouteResolver},
    core::model_mapper::truthy,
    interfaces::shared::settings_catalog::{AUTOPRUNE_FEATURES, HELPER_ACTIONS},
};
use futures::future::BoxFuture;
use serde_json::{json, Value};
use std::sync::Arc;
use unicode_casefold::UnicodeCaseFold;
pub type Screen = BoxFuture<'static, MenuResult>;
pub type ModelSelection =
    Arc<dyn Fn(SettingsPanel, Option<String>, Option<String>) -> Screen + Send + Sync>;

pub fn choose_model(
    p: SettingsPanel,
    title: String,
    select: ModelSelection,
    back: Action,
    default: String,
    page: usize,
    query: String,
) -> Screen {
    let filter = {
        let (title, select, back, default) =
            (title.clone(), select.clone(), back.clone(), default.clone());
        action(move |mut p| async move {
            let Some(query) = p.ask(&p.t("tgm.filter_btn"), false, false).await? else {
                return Ok(());
            };
            choose_model(p, title, select, back, default, 0, query).await
        })
    };
    let mut buttons = vec![(p.t("tgm.filter_btn"), filter)];
    if !default.is_empty() {
        let select = select.clone();
        buttons.push((
            format!("↺ {default}"),
            action(move |p| select(p, None, None)),
        ));
    }
    let folded = query.as_str().case_fold().collect::<String>();
    for (provider, model) in collect_models(&p.services) {
        let label = format!("{provider}/{}", model.display_name);
        let haystack = format!("{label} {}", model.model_id);
        if haystack
            .as_str()
            .case_fold()
            .collect::<String>()
            .contains(&folded)
        {
            let select = select.clone();
            buttons.push((
                format!("🤖 {label}"),
                action(move |p| select(p, Some(provider), Some(model.model_id))),
            ));
        }
    }
    p.show(title, buttons, back, String::new(), page, None)
}
fn resolver(p: &SettingsPanel) -> ModelRouteResolver {
    ModelRouteResolver::from_service(p.services.settings.clone(), p.services.providers.clone())
}
fn set_option(key: String, value: Value) -> Action {
    action(move |p| async move {
        p.set(&key, value)?;
        show_helpers(p).await
    })
}
pub fn show_helpers(p: SettingsPanel) -> Screen {
    let r = resolver(&p);
    let mut buttons = vec![];
    for kind in ["helper", "image"] {
        let mut selected = r.route_label(kind);
        if selected.is_empty() {
            selected = p.t("helpers.not_selected");
        }
        let label = p.t(&format!("helpers.{kind}_model"));
        let select: ModelSelection = Arc::new(move |p, provider, model| {
            Box::pin(async move {
                resolver(&p).set_route(
                    kind,
                    provider.as_deref().unwrap_or_default(),
                    model.as_deref().unwrap_or_default(),
                )?;
                show_helpers(p).await
            })
        });
        buttons.push((
            format!("🤖 {label}: {selected}"),
            action(move |p| {
                choose_model(
                    p,
                    label,
                    select,
                    action(show_helpers),
                    String::new(),
                    0,
                    String::new(),
                )
            }),
        ));
    }
    let mode = p.t(&format!("helpers.image_{}", r.image_mode()));
    buttons.push((
        format!("🖼 {}: {mode}", p.t("helpers.image_mode")),
        action(|p| {
            let buttons = ["fallback", "all"]
                .into_iter()
                .map(|mode| {
                    (
                        format!("🖼 {}", p.t(&format!("helpers.image_{mode}"))),
                        set_option("image_model_mode".into(), mode.into()),
                    )
                })
                .collect();
            p.view(p.t("helpers.image_mode"), buttons, action(show_helpers))
        }),
    ));
    for &kind in HELPER_ACTIONS {
        let route = if r.action_uses_helper(kind) {
            "helper"
        } else {
            "agent"
        };
        let label = p.t(&format!("helpers.action_{kind}"));
        let menu = action(move |p| {
            let buttons = vec![
                (
                    format!("🤖 {}", p.t("helpers.use_agent")),
                    set_option(format!("helper_{kind}"), false.into()),
                ),
                (
                    format!("🧠 {}", p.t("helpers.use_helper")),
                    set_option(format!("helper_{kind}"), true.into()),
                ),
            ];
            p.view(
                p.t(&format!("helpers.action_{kind}")),
                buttons,
                action(show_helpers),
            )
        });
        buttons.push((
            format!("⚙ {label}: {}", p.t(&format!("helpers.{route}_short"))),
            menu,
        ));
    }
    let enabled = p.flag("groq_transcription_api_key", false);
    buttons.push((
        format!(
            "🎙 {}: {}",
            p.t("tgm.transcription_helper"),
            p.status(enabled)
        ),
        action(|mut p| async move {
            let Some(mut value) = p
                .ask(&p.t("tgm.transcription_key_prompt"), false, true)
                .await?
            else {
                return Ok(());
            };
            if value.eq_ignore_ascii_case("off") {
                value.clear();
            }
            p.set("groq_transcription_api_key", value)?;
            show_helpers(p).await
        }),
    ));
    p.show(
        p.t("helpers.title"),
        buttons,
        "menu:settings".into(),
        p.t("tgm.helpers_guide"),
        0,
        None,
    )
}
pub fn show_autoprune(p: SettingsPanel) -> Screen {
    Box::pin(async move {
        let policy = AutoprunePolicy::new(p.services.settings.clone());
        let mut buttons = vec![(
            format!(
                "⚙ {}: {}",
                p.t("autoprune.master"),
                p.status(policy.enabled())
            ),
            action(|p| async move {
                p.set(
                    "autoprune_enabled",
                    !AutoprunePolicy::new(p.services.settings.clone()).enabled(),
                )?;
                show_autoprune(p).await
            }),
        )];
        for (index, &(key, label, _, _)) in AUTOPRUNE_FEATURES.iter().enumerate() {
            let enabled =
                truthy(&policy.profile_get(&policy.feature_profile(key), key, true.into())?);
            buttons.push((
                format!("✂ {}: {}", p.t(label), p.status(enabled)),
                action(move |p| _autoprune_feature(p, index)),
            ));
        }
        p.show(
            p.t("autoprune.title"),
            buttons,
            "menu:settings".into(),
            p.t("tgm.autoprune_guide"),
            0,
            None,
        )
        .await
    })
}
fn persist(p: &SettingsPanel, profile: &str, key: &str, value: Value) -> MenuResult {
    p.set(
        &format!(
            "autoprune_{profile}_{}",
            key.strip_prefix("autoprune_").unwrap_or(key)
        ),
        value,
    )
}
pub fn _autoprune_feature(p: SettingsPanel, index: usize) -> Screen {
    Box::pin(async move {
        let &(key, label, hint, parameters) = AUTOPRUNE_FEATURES
            .get(index)
            .ok_or("Unknown cleanup feature")?;
        let policy = AutoprunePolicy::new(p.services.settings.clone());
        let profile = policy.feature_profile(key);
        let enabled = truthy(&policy.profile_get(&profile, key, true.into())?);
        let toggle_label = if enabled {
            "autoprune.disable"
        } else {
            "autoprune.enable"
        };
        let target = profile.clone();
        let toggle = action(move |p| async move {
            persist(&p, &target, key, (!enabled).into())?;
            _autoprune_feature(p, index).await
        });
        let source = profile.clone();
        let switch = action(move |p| async move {
            let policy = AutoprunePolicy::new(p.services.settings.clone());
            let target = if source == "all" { "no_cache" } else { "all" };
            persist(&p, target, key, enabled.into())?;
            for &(field, _, _, default, _) in parameters {
                persist(
                    &p,
                    target,
                    field,
                    policy.profile_get(&source, field, default.into())?,
                )?;
            }
            p.set(&format!("{key}_mode"), target)?;
            _autoprune_feature(p, index).await
        });
        let mut buttons = vec![
            (format!("⚙ {}", p.t(toggle_label)), toggle),
            (
                format!("🔄 {}", p.t(&format!("autoprune.mode_{profile}"))),
                switch,
            ),
        ];
        for &(field, field_label, _, default, maximum) in parameters {
            let current = policy.profile_get(&profile, field, default.into())?;
            let title = p.t(field_label);
            let target = profile.clone();
            buttons.push((
                format!("🔢 {title}: {current}"),
                action(move |mut p| async move {
                    let mut prompt = format!(
                        "{} ({current})",
                        p.tr("autoprune.enter_value", json!({"name":title}))
                    );
                    while let Some(value) = p.ask(&prompt, false, false).await? {
                        let n = value.trim().parse::<i64>().unwrap_or_default();
                        if n <= 0 {
                            prompt = p.t("autoprune.invalid_int");
                        } else if maximum.is_some_and(|max| n > max) {
                            prompt = p.t("autoprune.invalid_percent");
                        } else {
                            persist(&p, &target, field, n.into())?;
                            return _autoprune_feature(p, index).await;
                        }
                    }
                    Ok(())
                }),
            ));
        }
        p.show(
            p.t(label),
            buttons,
            action(show_autoprune),
            p.t(hint),
            0,
            None,
        )
        .await
    })
}
