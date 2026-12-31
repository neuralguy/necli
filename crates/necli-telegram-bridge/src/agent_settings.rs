use super::{
    commands::MenuResult,
    model_settings::{choose_model, ModelSelection, Screen},
    settings_panel::{action, layout, Action, SettingsPanel},
};
use crate::{
    application::{agent::subagents::roles::ROLE_TOOLS, presets::service::AgentPresetService},
    core::models::workspace::AgentPreset,
};
use serde_json::json;
use std::{collections::BTreeSet, sync::Arc};
fn service(p: &SettingsPanel) -> MenuResult<Arc<AgentPresetService>> {
    p.services
        .presets
        .clone()
        .ok_or_else(|| "Agent preset service is not configured".into())
}
fn _label(p: &SettingsPanel, preset: &AgentPreset) -> String {
    let name = &preset.name;
    if preset.system {
        format!("{} ({name})", p.t(&format!("presets.role_{name}")))
    } else {
        name.clone()
    }
}
fn tools(p: SettingsPanel, name: String, reopen: Action, back: Action, page: usize) -> Screen {
    Box::pin(async move {
        let Some(current) = service(&p)?.load(&name)? else {
            return back.run(p).await;
        };
        let enabled = match current.tools.as_ref() {
            Some(tools) => tools.iter().cloned().collect::<BTreeSet<_>>(),
            None => ROLE_TOOLS
                .iter()
                .find(|(role, _)| *role == current.base)
                .ok_or("Unknown preset base")?
                .1
                .iter()
                .map(|s| s.to_string())
                .collect(),
        };
        let render = {
            let (name, reopen) = (name.clone(), reopen.clone());
            layout(move |p, n| tools(p, name, reopen, back, n))
        };
        let update = |values: Option<Vec<String>>| {
            let (current, render) = (current.clone(), render.clone());
            action(move |p| async move {
                service(&p)?.configure(
                    &current.name,
                    current.model.as_deref(),
                    &current.effort,
                    values,
                    current.provider.as_deref(),
                )?;
                render(p, page).await
            })
        };
        let mut buttons = vec![(
            format!("↺ {}", p.t("tgm.settings_default_tools")),
            update(None),
        )];
        let mut descriptors = p.services.tools.catalog.all_descriptors();
        descriptors.sort_by(|a, b| a.name.cmp(&b.name));
        for descriptor in descriptors {
            let tool = descriptor.name;
            if descriptor.policy.allowed_roles.is_empty()
                || matches!(tool.as_str(), "plan" | "poll" | "subagent")
            {
                continue;
            }
            let mut selected = enabled.clone();
            if !selected.remove(&tool) {
                selected.insert(tool.clone());
            }
            buttons.push((
                format!("🛠 {tool}: {}", p.status(enabled.contains(&tool))),
                update(Some(selected.into_iter().collect())),
            ));
        }
        p.show(
            p.t("presets.tools"),
            buttons,
            reopen,
            String::new(),
            page,
            Some(render),
        )
        .await
    })
}
fn efforts(p: SettingsPanel, preset: AgentPreset, reopen: Action) -> Screen {
    let buttons = ["default", "low", "medium", "high", "xhigh", "max"]
        .into_iter()
        .map(|effort| {
            let (preset, reopen) = (preset.clone(), reopen.clone());
            (
                format!("🧠 {}", p.t(&format!("params.effort_{effort}"))),
                action(move |p| async move {
                    service(&p)?.configure(
                        &preset.name,
                        preset.model.as_deref(),
                        effort,
                        preset.tools,
                        preset.provider.as_deref(),
                    )?;
                    reopen.run(p).await
                }),
            )
        })
        .collect();
    p.view(p.t("params.reasoning_effort_title"), buttons, reopen)
}
async fn edit(mut p: SettingsPanel, name: String, reopen: Action) -> MenuResult {
    let Some(description) = p
        .ask(&p.t("presets.description_prompt"), false, false)
        .await?
    else {
        return Ok(());
    };
    let Some(body) = p
        .ask(&p.t("tgm.settings_instructions"), false, false)
        .await?
    else {
        return Ok(());
    };
    let service = service(&p)?;
    let Some(current) = service.load(&name)?.filter(|preset| !preset.system) else {
        return Err(name);
    };
    service.create(
        &name,
        &description,
        &body,
        current.model.as_deref(),
        current.provider.as_deref(),
        &current.base,
        &current.effort,
        current.tools,
    )?;
    reopen.run(p).await
}
pub fn _preset_detail(p: SettingsPanel, name: String, back: Action) -> Screen {
    Box::pin(async move {
        let Some(preset) = service(&p)?.load(&name)? else {
            return back.run(p).await;
        };
        let reopen = {
            let (name, back) = (name.clone(), back.clone());
            action(move |p| _preset_detail(p, name, back))
        };
        let model: ModelSelection = {
            let (preset, reopen) = (preset.clone(), reopen.clone());
            Arc::new(move |p, provider, model| {
                let (preset, reopen) = (preset.clone(), reopen.clone());
                Box::pin(async move {
                    service(&p)?.configure(
                        &preset.name,
                        model.as_deref(),
                        &preset.effort,
                        preset.tools,
                        provider.as_deref(),
                    )?;
                    reopen.run(p).await
                })
            })
        };
        let default = p.t("presets.model_default");
        let route = match (preset.provider.as_deref(), preset.model.as_deref()) {
            (Some(provider), Some(model)) if !provider.is_empty() && !model.is_empty() => {
                format!("{provider}/{model}")
            }
            (_, Some(model)) if !model.is_empty() => model.into(),
            _ => default.clone(),
        };
        let title = p.t("presets.model_prompt");
        let model_label = format!("🤖 {title} {route}");
        let choice = {
            let reopen = reopen.clone();
            action(move |p| choose_model(p, title, model, reopen, default, 0, String::new()))
        };
        let effort = {
            let (preset, reopen) = (preset.clone(), reopen.clone());
            action(move |p| efforts(p, preset, reopen))
        };
        let tool = {
            let (name, reopen, back) = (name.clone(), reopen.clone(), back.clone());
            action(move |p| tools(p, name, reopen, back, 0))
        };
        let mut buttons = vec![
            (model_label, choice),
            (
                format!(
                    "🧠 {}: {}",
                    p.t("params.reasoning_effort_title"),
                    p.t(&format!("params.effort_{}", preset.effort))
                ),
                effort,
            ),
            (format!("🛠 {}", p.t("presets.tools")), tool),
        ];
        let detail = if preset.system {
            p.t(&format!("presets.role_{name}_description"))
        } else {
            let edit = {
                let (name, reopen) = (name.clone(), reopen.clone());
                action(move |p| edit(p, name, reopen))
            };
            let remove = {
                let back = back.clone();
                action(move |p| {
                    let title = p.tr("presets.delete_confirm", json!({"name":name}));
                    p.confirm(
                        title,
                        action(move |p| async move {
                            service(&p)?.remove(&name)?;
                            back.run(p).await
                        }),
                        reopen,
                    )
                })
            };
            buttons.push((format!("✏ {}", p.t("presets.edit")), edit));
            buttons.push((format!("🗑 {}", p.t("api.delete")), remove));
            format!("{}\n\n{}", preset.description, preset.body)
        };
        p.show(_label(&p, &preset), buttons, back, detail, 0, None)
            .await
    })
}
async fn create(mut p: SettingsPanel, base: &str, catalog: Action) -> MenuResult {
    let s = service(&p)?;
    let Some(name) = p.ask(&p.t("presets.role_prompt"), false, false).await? else {
        return Ok(());
    };
    if ROLE_TOOLS.iter().any(|(role, _)| *role == name) || s.load(&name)?.is_some() {
        return Err(p.t("presets.name_reserved"));
    }
    let Some(description) = p
        .ask(&p.t("presets.description_prompt"), false, false)
        .await?
    else {
        return Ok(());
    };
    let Some(body) = p
        .ask(&p.t("tgm.settings_instructions"), false, false)
        .await?
    else {
        return Ok(());
    };
    if s.load(&name)?.is_some() {
        return Err(p.t("presets.name_reserved"));
    }
    let preset = s.create(
        &name,
        &description,
        &body,
        None,
        None,
        base,
        "default",
        None,
    )?;
    _preset_detail(p, preset.name, catalog).await
}
fn group(p: SettingsPanel, system: bool, page: usize) -> Screen {
    Box::pin(async move {
        let catalog = action(move |p| group(p, system, page));
        let mut buttons = vec![];
        let title = if system {
            p.t("presets.system")
        } else {
            let catalog = catalog.clone();
            buttons.push((
                format!("➕ {}", p.t("presets.create")),
                action(move |p| {
                    let buttons = ["scout", "implement", "verify"]
                        .into_iter()
                        .map(|base| {
                            let catalog = catalog.clone();
                            (
                                format!("🤖 {}", p.t(&format!("presets.role_{base}"))),
                                action(move |p| create(p, base, catalog)),
                            )
                        })
                        .collect();
                    p.view(p.t("presets.base"), buttons, catalog)
                }),
            ));
            p.t("presets.user")
        };
        for preset in service(&p)?
            .list()?
            .into_iter()
            .filter(|v| v.system == system)
        {
            let catalog = catalog.clone();
            buttons.push((
                format!("🤖 {}", _label(&p, &preset)),
                action(move |p| _preset_detail(p, preset.name, catalog)),
            ));
        }
        p.show(
            title,
            buttons,
            action(show_agents),
            String::new(),
            page,
            Some(layout(move |p, page| group(p, system, page))),
        )
        .await
    })
}
pub fn show_agents(p: SettingsPanel) -> Screen {
    Box::pin(async move {
        service(&p)?;
        let buttons = vec![
            (
                format!("🤖 {}", p.t("presets.system")),
                action(|p| group(p, true, 0)),
            ),
            (
                format!("👤 {}", p.t("presets.user")),
                action(|p| group(p, false, 0)),
            ),
        ];
        p.show(
            p.t("presets.title"),
            buttons,
            "menu:settings".into(),
            p.t("tgm.agents_guide"),
            0,
            None,
        )
        .await
    })
}
