use super::{
    _editor::editor_command,
    _style::{confirm_delete, list_card},
};
use crate::interfaces::cli::ui::overlays::{CardDecoration, CardDetails};
use crate::{
    application::{
        agent::subagents::roles::ROLE_TOOLS, presets::service::AgentPresetService,
        providers::service::ProviderService, tools::service::ToolService,
    },
    core::{models::workspace::AgentPreset, ports::settings::SettingsPort},
    interfaces::{
        cli::commands::definitions::{
            contracts::{CommandUi, MenuItem, TextValidator},
            interactive::{choose_model_catalog, CatalogChoice},
        },
        shared::localization::Localization,
    },
};
use serde_json::json;
use std::sync::Arc;

fn label(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}

pub fn preset_labels(preset: &AgentPreset, settings: &dyn SettingsPort) -> (String, String) {
    if !preset.system {
        return (preset.name.clone(), preset.description.clone());
    }
    (
        format!(
            "{} ({})",
            label(settings, &format!("presets.role_{}", preset.name)),
            preset.name
        ),
        label(
            settings,
            &format!("presets.role_{}_description", preset.name),
        ),
    )
}

fn model_label(preset: &AgentPreset, settings: &dyn SettingsPort) -> String {
    match (&preset.provider, &preset.model) {
        (Some(provider), Some(model)) if !provider.is_empty() => format!("{provider}/{model}"),
        (_, Some(model)) => model.clone(),
        _ => label(settings, "presets.model_default"),
    }
}

fn item(label: impl Into<String>, hint: impl Into<String>) -> MenuItem {
    MenuItem {
        label: label.into(),
        hint: hint.into(),
        ..Default::default()
    }
}

pub async fn preset_create_interactive(
    service: Arc<AgentPresetService>,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let t = |key: &str| label(settings.as_ref(), key);
    let invalid = t("presets.invalid");
    let reserved = t("presets.name_reserved");
    let check = service.clone();
    let validator: TextValidator = Arc::new(move |value| {
        let name = value.trim();
        if name.is_empty()
            || matches!(name, "." | "..")
            || name.contains(['/', '\\', '\n', '\r', '\0'])
        {
            return Some(invalid.clone());
        }
        if ROLE_TOOLS.iter().any(|(role, _)| role == &name)
            || check.load(name).ok().flatten().is_some()
        {
            return Some(reserved.clone());
        }
        None
    });
    let Some(name) = ui.ask_text(t("presets.role_prompt"), Some(validator)).await else {
        return Ok(());
    };
    let bases = ["scout", "implement", "verify"];
    let items = bases
        .iter()
        .map(|base| MenuItem::label(format!("{} ({base})", t(&format!("presets.role_{base}")))))
        .collect();
    let Some(base) = list_card(
        ui,
        t("presets.base"),
        items,
        1,
        CardDetails::default(),
        false,
    )
    .await
    .and_then(|i| bases.get(i)) else {
        return Ok(());
    };
    let Some(description) = ui.ask_text(t("presets.description_prompt"), None).await else {
        return Ok(());
    };
    let preset = service.create(
        name.trim(),
        &description,
        "Describe the role instructions here",
        None,
        None,
        base,
        "default",
        None,
    )?;
    if let Some(path) = preset.path {
        ui.open_editor(path.join("AGENT.md")).await?;
    }
    Ok(())
}

pub async fn preset_detail_menu(
    mut preset: AgentPreset,
    service: &AgentPresetService,
    tools: &ToolService,
    providers: &ProviderService,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let t = |key: &str| label(settings.as_ref(), key);
    let mut cursor = 0;
    loop {
        let model = model_label(&preset, settings.as_ref());
        let mut items = vec![
            item(t("presets.model_prompt"), model),
            item(
                t("params.reasoning_effort_title"),
                t(&format!("params.effort_{}", preset.effort)),
            ),
            MenuItem::label(t("presets.tools")),
        ];
        for row in &mut items[..2] {
            row.value = std::mem::take(&mut row.hint);
        }
        if !preset.system {
            items.extend([
                item(t("presets.edit"), editor_command()),
                MenuItem::label(t("api.delete")),
            ]);
        }
        let (title, mut description) = preset_labels(&preset, settings.as_ref());
        if !preset.system {
            let preview: String = preset.body.chars().take(400).collect();
            for line in preview.lines().take(6) {
                description.push('\n');
                description.push_str(line);
            }
        }
        let mut details = CardDetails {
            facts: description.lines().map(str::to_owned).collect(),
            decorations: vec![CardDecoration::default(); items.len()],
            ..Default::default()
        };
        if !preset.system {
            details
                .decorations
                .last_mut()
                .expect("edit and delete appended above")
                .label_role = "action";
        }
        let Some(choice) = list_card(ui, title, items, cursor, details, false).await else {
            return Ok(());
        };
        cursor = choice;
        match choice {
            0 => {
                let active_provider = settings.get("active_api", "".into());
                let current = preset
                    .provider
                    .clone()
                    .zip(preset.model.clone())
                    .or_else(|| {
                        preset
                            .model
                            .as_deref()
                            .and_then(|model| providers.resolve_model(model))
                    })
                    .unwrap_or_default();
                let choice = choose_model_catalog(
                    providers,
                    settings.clone(),
                    ui,
                    active_provider.as_str().unwrap_or_default(),
                    current,
                    [("", t("presets.model_default"), "default")],
                )
                .await?;
                let (provider, model) = match choice {
                    Some(CatalogChoice::Model { provider, model }) => (Some(provider), Some(model)),
                    Some(CatalogChoice::Action(_)) => (None, None),
                    None => continue,
                };
                preset = service.configure(
                    &preset.name,
                    model.as_deref(),
                    &preset.effort,
                    preset.tools,
                    provider.as_deref(),
                )?;
            }
            1 => {
                let efforts = ["default", "low", "medium", "high", "xhigh", "max"];
                let active = efforts
                    .iter()
                    .position(|effort| *effort == preset.effort)
                    .unwrap_or(0);
                let options = efforts
                    .iter()
                    .map(|effort| MenuItem::label(t(&format!("params.effort_{effort}"))))
                    .collect();
                if let Some(effort) = list_card(
                    ui,
                    t("params.reasoning_effort_title"),
                    options,
                    active,
                    CardDetails::default(),
                    false,
                )
                .await
                .and_then(|i| efforts.get(i))
                {
                    preset = service.configure(
                        &preset.name,
                        preset.model.as_deref(),
                        effort,
                        preset.tools,
                        preset.provider.as_deref(),
                    )?;
                }
            }
            2 => {
                let mut available: Vec<_> = tools
                    .catalog
                    .all_descriptors()
                    .into_iter()
                    .filter(|d| {
                        !d.policy.allowed_roles.is_empty()
                            && !matches!(d.name.as_str(), "plan" | "poll" | "subagent")
                    })
                    .map(|d| d.name)
                    .collect();
                available.sort();
                let base = ROLE_TOOLS
                    .iter()
                    .find(|(role, _)| *role == preset.base)
                    .map_or(&[][..], |(_, list)| *list);
                let marked = available
                    .iter()
                    .enumerate()
                    .filter(|(_, name)| {
                        preset.tools.as_ref().map_or_else(
                            || base.contains(&name.as_str()),
                            |enabled| enabled.contains(name),
                        )
                    })
                    .map(|(i, _)| i)
                    .collect();
                let options = available
                    .iter()
                    .map(|name| MenuItem::label(name.clone()))
                    .collect();
                let (choice, marked) = ui
                    .choose_marked(
                        t("presets.tools"),
                        String::new(),
                        options,
                        0,
                        available.len(),
                        marked,
                    )
                    .await;
                if choice.is_some() {
                    let chosen = marked
                        .into_iter()
                        .filter_map(|i| available.get(i).cloned())
                        .collect();
                    preset = service.configure(
                        &preset.name,
                        preset.model.as_deref(),
                        &preset.effort,
                        Some(chosen),
                        preset.provider.as_deref(),
                    )?;
                }
            }
            3 if !preset.system => {
                if let Some(path) = preset.path.as_ref() {
                    ui.open_editor(path.join("AGENT.md")).await?;
                }
                let Some(fresh) = service.load(&preset.name)? else {
                    return Ok(());
                };
                preset = fresh;
            }
            4 if !preset.system => {
                let question = Localization::new(settings.as_ref())
                    .t(
                        "presets.delete_confirm",
                        json!({"name": preset.name}).as_object().unwrap(),
                    )
                    .unwrap_or_else(|_| preset.name.clone());
                if confirm_delete(question, settings.as_ref(), ui).await {
                    service.remove(&preset.name)?;
                    return Ok(());
                }
            }
            _ => return Ok(()),
        }
    }
}

pub async fn agents_interactive(
    service: Arc<AgentPresetService>,
    tools: &ToolService,
    providers: &ProviderService,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let t = |key: &str| label(settings.as_ref(), key);
    let mut group_cursor = 0;
    while let Some(group @ (0 | 1)) = ui
        .choose_compact(
            t("presets.title"),
            String::new(),
            vec![
                MenuItem::label(t("presets.system")),
                MenuItem::label(t("presets.user")),
            ],
            group_cursor,
            false,
        )
        .await
    {
        group_cursor = group;
        let mut cursor = 0;
        loop {
            let presets = service
                .list()?
                .into_iter()
                .filter(|preset| preset.system == (group == 0))
                .collect::<Vec<_>>();
            let mut items: Vec<_> = presets
                .iter()
                .map(|preset| {
                    let (name, description) = preset_labels(preset, settings.as_ref());
                    MenuItem {
                        label: name,
                        hint: description,
                        value: model_label(preset, settings.as_ref()),
                    }
                })
                .collect();
            if group == 1 {
                items.push(MenuItem::label(t("presets.create")));
            }
            let mut details = CardDetails {
                decorations: vec![CardDecoration::default(); items.len()],
                ..Default::default()
            };
            if group == 1 {
                if let Some(create) = details.decorations.last_mut() {
                    create.label_role = "action";
                }
            }
            let Some(choice) =
                list_card(ui, t("presets.title"), items, cursor, details, false).await
            else {
                break;
            };
            cursor = choice;
            if let Some(preset) = presets.get(choice) {
                preset_detail_menu(
                    preset.clone(),
                    service.as_ref(),
                    tools,
                    providers,
                    settings.clone(),
                    ui,
                )
                .await?;
            } else if group == 1 && choice == presets.len() {
                preset_create_interactive(service.clone(), settings.clone(), ui).await?;
            } else {
                break;
            }
        }
    }
    Ok(())
}
