use super::super::definitions::contracts::{CommandContext, MenuItem};
use crate::application::tools::web_search::{Source, WebSearchConfig};
use crate::interfaces::cli::ui::overlays::{CardDecoration, CardDetails};
use serde_json::json;

fn source_name(context: &CommandContext, source: Source) -> String {
    match source {
        Source::Exa => "Exa".into(),
        Source::Tavily => "Tavily".into(),
        Source::Parser => context.tr("web.parser"),
    }
}

async fn edit_order(context: &CommandContext, mut order: [Source; 3]) -> Result<(), String> {
    let mut cursor = 0;
    loop {
        let items = order
            .iter()
            .enumerate()
            .map(|(index, source)| {
                let name = source_name(context, *source);
                MenuItem::label(format!("{}. {name}", index + 1))
            })
            .collect::<Vec<_>>();
        let Some(index) = context
            .ui
            .detailed_card(
                context.tr("web.order"),
                String::new(),
                items,
                cursor,
                CardDetails {
                    facts: vec![context.tr("web.choose_position")],
                    ..Default::default()
                },
            )
            .await
        else {
            return Ok(());
        };
        cursor = index;
        let actions = ["routers.move_up", "routers.move_down"]
            .into_iter()
            .map(|key| MenuItem::label(context.tr(key)))
            .collect();
        let target = match context
            .ui
            .detailed_card(
                source_name(context, order[index]),
                String::new(),
                actions,
                0,
                CardDetails::default(),
            )
            .await
        {
            Some(0) if index > 0 => index - 1,
            Some(1) if index + 1 < order.len() => index + 1,
            _ => continue,
        };
        order.swap(index, target);
        context
            .settings
            .set_value("web_search_order", json!(order))?;
        cursor = target;
    }
}

pub async fn web_interactive(context: &CommandContext) -> Result<(), String> {
    let mut selected = 0;
    loop {
        let config = WebSearchConfig::load(context.settings.as_ref());
        let items = vec![
            MenuItem {
                label: context.tr("web.order"),
                hint: context.tr("web.order_hint"),
                value: config
                    .order
                    .map(|source| source_name(context, source))
                    .join(" → "),
            },
            MenuItem {
                label: context.tr("web.exa_key"),
                value: context.tr(if config.exa_key.is_empty() {
                    "web.free"
                } else {
                    "web.key_set"
                }),
                ..Default::default()
            },
            MenuItem {
                label: context.tr("web.tavily_key"),
                value: context.tr(if config.tavily_key.is_empty() {
                    "web.no_key"
                } else {
                    "web.key_set"
                }),
                ..Default::default()
            },
        ];
        let Some(choice) = context
            .ui
            .detailed_card(
                context.tr("web.title"),
                String::new(),
                items,
                selected,
                CardDetails {
                    facts: vec![context.tr("web.header")],
                    ..Default::default()
                },
            )
            .await
        else {
            return Ok(());
        };
        selected = choice;
        if choice == 0 {
            edit_order(context, config.order).await?;
            continue;
        }
        let (key, title, prompt, configured) = if choice == 1 {
            (
                "web_exa_key",
                "web.exa_key",
                "web.exa_prompt",
                !config.exa_key.is_empty(),
            )
        } else {
            (
                "web_tavily_key",
                "web.tavily_key",
                "web.tavily_prompt",
                !config.tavily_key.is_empty(),
            )
        };
        if configured {
            let options = ["web.key_edit", "web.key_remove"]
                .into_iter()
                .map(|s| MenuItem::label(context.tr(s)))
                .collect();
            match context
                .ui
                .detailed_card(
                    context.tr(title),
                    String::new(),
                    options,
                    0,
                    CardDetails {
                        decorations: vec![
                            CardDecoration::default(),
                            CardDecoration {
                                label_role: "error",
                                ..Default::default()
                            },
                        ],
                        ..Default::default()
                    },
                )
                .await
            {
                Some(0) => {}
                Some(1) => {
                    context.settings.set_value(key, "".into())?;
                    continue;
                }
                _ => continue,
            }
        }
        if let Some(value) = context
            .ui
            .ask_secret(context.tr(prompt))
            .await
            .filter(|s| !s.trim().is_empty())
        {
            context.settings.set_value(key, value.trim().into())?;
        }
    }
}
