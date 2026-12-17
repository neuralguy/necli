use crate::{
    application::providers::service::ProviderService,
    core::{
        model_mapper::truthy,
        models::providers::ProviderCommand,
        ports::{onboarding::OnboardingUi, settings::SettingsPort},
    },
    interfaces::{
        cli::ui::{
            agent::{shell_scope::get_shell, theme_preview::render_theme_preview},
            configuration::themes::{get_active_theme_name, set_theme, style_prefix},
            text_layout::{clip_visible, rich_line_ranges, visible_width},
        },
        shared::localization::{Localization, LANG_DISPLAY, SUPPORTED_LANGS},
    },
};
use serde_json::{json, Value};
use std::sync::Arc;

pub fn needs_onboarding(settings: &dyn SettingsPort) -> bool {
    !truthy(&settings.get("onboarded", false.into()))
}
pub fn mark_onboarded(settings: &dyn SettingsPort) -> Result<(), String> {
    settings.set_value("onboarded", true.into())
}

pub fn activate_provider(
    provider_id: &str,
    providers: &ProviderService,
    settings: &dyn SettingsPort,
) -> Result<(), String> {
    let Some(provider) = providers.get_provider(provider_id) else {
        return Ok(());
    };
    let model = if provider.default_model.is_empty() {
        provider
            .models
            .first()
            .map(|model| model.model_id.as_str())
            .unwrap_or_default()
    } else {
        &provider.default_model
    };
    if !model.is_empty() {
        settings.set_values(
            json!({"active_api":provider_id,"active_api_model":model})
                .as_object()
                .unwrap()
                .clone(),
        )?;
    }
    Ok(())
}
pub fn ensure_default_provider(
    providers: &ProviderService,
    settings: &dyn SettingsPort,
) -> Result<(), String> {
    let configured = providers.list_providers();
    if let Some(first) = configured.first() {
        if settings
            .get("active_api", "".into())
            .as_str()
            .unwrap_or_default()
            .is_empty()
        {
            activate_provider(&first.descriptor.id, providers, settings)?;
        }
        return Ok(());
    }
    // Preserve template ordering and never start an OAuth login in onboarding.
    let candidate = providers
        .templates()
        .into_iter()
        .filter(|t| t.onboarding_order.is_some() && t.capabilities.auth_kind != "oauth")
        .min_by_key(|t| t.onboarding_order)
        .ok_or("No default provider template")?;
    let provider_id = candidate.id;
    providers.execute(ProviderCommand {
        provider_id: provider_id.clone(),
        action: "template_create".into(),
        values: json!({"template_id":provider_id})
            .as_object()
            .unwrap()
            .clone(),
    })?;
    activate_provider(&provider_id, providers, settings)
}
const RESET: &str = "\x1b[0m";

fn text(settings: &dyn SettingsPort, key: &str, fallback: &str) -> String {
    settings
        .get(key, fallback.into())
        .as_str()
        .unwrap_or(fallback)
        .into()
}

fn number(settings: &dyn SettingsPort, key: &str, fallback: usize) -> usize {
    settings
        .get(key, json!(fallback))
        .as_u64()
        .unwrap_or(fallback as u64) as usize
}

fn terminal_size() -> (usize, usize) {
    let (width, height) = crossterm::terminal::size().unwrap_or((100, 24));
    let dimension = |name, fallback: u16| {
        std::env::var(name)
            .ok()
            .and_then(|v| v.parse::<u16>().ok())
            .filter(|&n| n > 0)
            .unwrap_or(fallback)
            .max(1) as usize
    };
    (dimension("COLUMNS", width), dimension("LINES", height))
}

/// The same border glyphs as the source Rich panels.
fn border(name: &str) -> [char; 8] {
    let chars = match name {
        "ASCII" | "ASCII2" | "ASCII_DOUBLE_HEAD" => "+-+||+-+",
        "SQUARE" | "SQUARE_DOUBLE_HEAD" => "┌─┐││└─┘",
        "MINIMAL"
        | "MINIMAL_HEAVY_HEAD"
        | "MINIMAL_DOUBLE_HEAD"
        | "SIMPLE"
        | "SIMPLE_HEAD"
        | "SIMPLE_HEAVY" => "        ",
        "HORIZONTALS" => " ─    ─ ",
        "HEAVY" | "HEAVY_EDGE" => "┏━┓┃┃┗━┛",
        "HEAVY_HEAD" => "┏━┓││└─┘",
        "DOUBLE" | "DOUBLE_EDGE" => "╔═╗║║╚═╝",
        "MARKDOWN" => "   ||   ",
        _ => "╭─╮││╰─╯",
    };
    let mut glyphs = [' '; 8];
    glyphs
        .iter_mut()
        .zip(chars.chars())
        .for_each(|(slot, ch)| *slot = ch);
    glyphs
}

fn padding(settings: &dyn SettingsPort, key: &str, default: [usize; 4]) -> [usize; 4] {
    let value = settings.get(key, Value::Null);
    let Some(items) = value.as_array() else {
        return default;
    };
    let side = |i: usize, fallback: usize| {
        items
            .get(i)
            .and_then(Value::as_u64)
            .map_or(fallback, |n| n.min(256) as usize)
    };
    match items.len() {
        1 => [side(0, default[0]); 4],
        2 => [
            side(0, default[0]),
            side(1, default[1]),
            side(0, default[2]),
            side(1, default[3]),
        ],
        4 => std::array::from_fn(|i| side(i, default[i])),
        _ => default,
    }
}

fn sgr(definition: &str) -> String {
    if std::env::var_os("NO_COLOR").is_none_or(|value| value.is_empty()) {
        return style_prefix(definition).unwrap_or_default();
    }
    // Rich disables colors, not the emphasis attributes. The raw direct
    // language selector intentionally retains its original ANSI palette.
    let mut definition = definition.split_whitespace();
    let mut modifiers = Vec::new();
    while let Some(word) = definition.next() {
        match word {
            "on" => {
                definition.next();
            }
            "link" | "not" => {
                if let Some(value) = definition.next() {
                    modifiers.extend([word, value]);
                }
            }
            "bold" | "b" | "dim" | "d" | "italic" | "i" | "underline" | "u" | "blink"
            | "blink2" | "reverse" | "r" | "conceal" | "c" | "strike" | "s" | "underline2"
            | "uu" | "frame" | "encircle" | "overline" | "o" => modifiers.push(word),
            _ => {}
        }
    }
    style_prefix(&modifiers.join(" ")).unwrap_or_default()
}

fn rule([left, fill, right]: [char; 3], width: usize, label: &str, align_right: bool) -> String {
    let width = width.saturating_sub(2);
    let repeat = |n| fill.to_string().repeat(n);
    if label.is_empty() || width < 4 {
        return format!("{left}{}{right}", repeat(width));
    }
    let label = clip_visible(label, width - 4, "…");
    let caption = format!(" {label} ");
    let rest = repeat(width - visible_width(&caption) - 1);
    if align_right {
        format!("{left}{rest}{caption}{fill}{right}")
    } else {
        format!("{left}{fill}{caption}{rest}{right}")
    }
}

fn hero(settings: &dyn SettingsPort, step: usize, title_key: &str) -> Result<String, String> {
    use crate::interfaces::cli::ui::configuration::themes::rich_style_prefix as sgr;
    let localization = Localization::new(settings);
    let tr = |key| localization.t(key, &Default::default());
    let prefix = localization.t(
        "onboarding.step",
        json!({"n":step,"total":2}).as_object().unwrap(),
    )?;
    let heading = tr("welcome.tagline")?;
    let status = format!("   {prefix}: {}", tr(title_key)?);
    let enabled = text(settings, "menu_icons.enabled", "●");
    let disabled = text(settings, "menu_icons.disabled", "○");
    let separator = format!(" {} ", text(settings, "symbols.horizontal", "─"));
    let accent = text(settings, "colors.accent", "");
    let success = text(settings, "colors.success", "");
    let muted = text(settings, "colors.muted", "");
    let strong = text(settings, "styles.strong", "bold");
    let border_style = sgr(&accent);
    let [tl, top, tr, l, r, bl, bottom, br] = border(&text(settings, "borders.welcome", "ROUNDED"));
    let [pad_top, pad_right, pad_bottom, pad_left] =
        padding(settings, "paddings.welcome", [1, 2, 1, 2]);
    let width = terminal_size().0.max(8);
    let inside = width - 2;
    let room = inside.saturating_sub(pad_left + pad_right);
    let mut lines = vec![format!(
        "{border_style}{}{RESET}",
        rule([tl, top, tr], width, "", false)
    )];
    let blank = format!(
        "{border_style}{l}{RESET}{}{border_style}{r}{RESET}",
        " ".repeat(inside)
    );
    lines.extend(std::iter::repeat_n(blank.clone(), pad_top));
    let frame = |segments: &[(&str, String)]| {
        let start = pad_left.min(inside);
        let plain = segments.iter().map(|(s, _)| *s).collect::<String>();
        rich_line_ranges(&plain, room)
            .into_iter()
            .map(|range| {
                let mut line = format!("{border_style}{l}{RESET}{}", " ".repeat(start));
                let mut offset = 0;
                for (contents, paint) in segments {
                    let from = range.start.max(offset);
                    offset += contents.len();
                    let to = range.end.min(offset);
                    if to > from && room > 0 {
                        line.push_str(&format!("{paint}{}{RESET}", &plain[from..to]));
                    }
                }
                let end = (inside - start).saturating_sub(visible_width(&plain[range]).min(room));
                line.push_str(&format!("{}{border_style}{r}{RESET}", " ".repeat(end)));
                line
            })
            .collect::<Vec<_>>()
    };
    lines.extend(frame(&[
        ("  ", String::new()),
        (&heading, sgr(&format!("{strong} {success}"))),
    ]));
    let marker_style = |index: usize| match index.cmp(&step) {
        std::cmp::Ordering::Less => sgr(&success),
        std::cmp::Ordering::Equal => sgr(&format!("{strong} {accent}")),
        std::cmp::Ordering::Greater => sgr(&muted),
    };
    lines.extend(frame(&[
        ("  ", String::new()),
        (&enabled, marker_style(1usize)),
        (&separator, sgr(&muted)),
        (
            if step >= 2 { &enabled } else { &disabled },
            marker_style(2usize),
        ),
        (&status, sgr(&text(settings, "styles.secondary", ""))),
    ]));
    lines.extend(std::iter::repeat_n(blank, pad_bottom));
    lines.push(format!(
        "{border_style}{}{RESET}",
        rule([bl, bottom, br], width, "", false)
    ));
    Ok(lines.join("\n"))
}

pub async fn _step_language(
    settings: &dyn SettingsPort,
    ui: &dyn OnboardingUi,
) -> Result<bool, String> {
    ui.show_hero(&hero(settings, 1, "onboarding.title_lang")?)?;
    let localization = Localization::new(settings);
    let current = localization.get_lang();
    let items = SUPPORTED_LANGS
        .iter()
        .map(|code| {
            let label = LANG_DISPLAY
                .iter()
                .find(|(lang, _)| lang == code)
                .map(|(_, label)| *label)
                .unwrap_or(code);
            json!({"label":label,"hint":code})
                .as_object()
                .unwrap()
                .clone()
        })
        .collect();
    let selected = SUPPORTED_LANGS
        .iter()
        .position(|code| *code == current)
        .unwrap_or_default();
    let title = localization.t("lang.subtitle", &Default::default())?;
    let Some(choice) = ui.select_menu(items, selected as i64, &title).await else {
        return Ok(false);
    };
    let code = SUPPORTED_LANGS
        .get(choice as usize)
        .ok_or("Invalid language selection")?;
    localization.set_lang(code)?;
    Ok(true)
}
fn theme_variants(settings: &dyn SettingsPort) -> Vec<(String, String, Value)> {
    let catalog = settings.get("ui.themes", Value::Null);
    let names = settings.get("ui.theme_names", Value::Null);
    if let Some(catalog) = catalog.as_object() {
        let ids = names
            .as_array()
            .cloned()
            .unwrap_or_else(|| catalog.keys().map(|k| k.as_str().into()).collect());
        return ids
            .iter()
            .filter_map(|id| {
                let name = id.as_str()?;
                let entry = catalog.get(name)?;
                let variant = entry.get("variants")?.as_array()?.first()?.as_str()?;
                Some((name.into(), variant.into(), entry.get(variant)?.clone()))
            })
            .collect();
    }
    Vec::new()
}
pub async fn _step_theme(
    settings: &dyn SettingsPort,
    ui: &dyn OnboardingUi,
) -> Result<bool, String> {
    ui.show_hero(&hero(settings, 2, "onboarding.title_theme")?)?;
    let catalog = Arc::new(theme_variants(settings));
    if catalog.is_empty() {
        return Err("Missing theme catalog".into());
    }
    let current = get_active_theme_name(settings).unwrap_or_default();
    let current_for_render = current.clone();
    let rows = catalog.clone();
    let (w, h) = terminal_size();
    let width = number(settings, "limits.theme_preview_width", 76)
        .min(w.saturating_sub(number(
            settings,
            "limits.theme_preview_horizontal_margin",
            6,
        )))
        .max(1);
    let list_width = width
        .saturating_add(number(settings, "limits.theme_list_extra_width", 4))
        .min(w)
        .max(8);
    let budget = h
        .saturating_sub(number(settings, "limits.onboarding_vertical_reserve", 5))
        .max(8);
    let cursor = text(settings, "menu_icons.cursor", "❯");
    let enabled = text(settings, "menu_icons.enabled", "●");
    let swatch = text(settings, "menu_icons.swatch", "█").repeat(2);
    let plain = sgr(&text(settings, "styles.plain", ""));
    let [tl, top, tr, l, r, bl, bottom, br] =
        border(&text(settings, "borders.onboarding", "ROUNDED"));
    let [pt, pr, pb, pl] = padding(settings, "paddings.onboarding", [0, 1, 0, 1]);
    let theme_title = Localization::new(settings).t("themes.title", &Default::default())?;
    let render = Arc::new(move |selected: i64| {
        let Some((_, _, config)) = rows.get(selected as usize) else {
            return String::new();
        };
        let Some(palette) = config["colors"].as_object() else {
            return String::new();
        };
        let color = |name| {
            palette
                .get(name)
                .and_then(Value::as_str)
                .unwrap_or_default()
        };
        let base = sgr(&format!(
            "{} on {}",
            color("fg_primary"),
            color("bg_output")
        ));
        let outer = format!(
            "{base}{}",
            sgr(config["styles"]["onboarding_border"]
                .as_str()
                .unwrap_or_default())
        );
        let inner = list_width - 2;
        let left_pad = pl.min(inner.saturating_sub(1) / 4);
        let right_pad = pr.min(inner.saturating_sub(1) / 4);
        let total_columns = inner - left_pad - right_pad - 1;
        let name_width = total_columns.div_ceil(3);
        let palette_width = total_columns - name_width;
        let spaces = |n| " ".repeat(n);
        let flanked = |body: &str| format!("{outer}{l}{RESET}{base}{body}{RESET}{outer}{r}{RESET}");
        let mut lines = vec![format!(
            "{outer}{}{RESET}",
            rule([tl, top, tr], list_width, &theme_title, false)
        )];
        let panel_blank = flanked(&spaces(inner));
        lines.extend(std::iter::repeat_n(panel_blank.clone(), pt));
        for (i, (name, _, item)) in rows.iter().enumerate() {
            let focused = i == selected as usize;
            let active = *name == current_for_render;
            let marker = if focused { cursor.as_str() } else { " " };
            let suffix = if active {
                format!(" {enabled}")
            } else {
                String::new()
            };
            // Both the panel and the table use the configured padding.
            let name_left = left_pad.min(name_width);
            let name_right = right_pad.min(name_width - name_left);
            let name_room = name_width - name_left - name_right;
            let name = clip_visible(&format!("{marker} {name}{suffix}"), name_room, "…");
            let name_pad = spaces(name_room - visible_width(&name));
            let select = if focused {
                sgr(&format!("on {}", color("bg_select")))
            } else {
                String::new()
            };
            let name_color = if active {
                color("success")
            } else {
                color("fg_primary")
            };
            let weight = if focused {
                config["styles"]["strong"].as_str().unwrap_or("bold")
            } else {
                ""
            };
            let name_style = sgr(&format!("{weight} {name_color}"));
            let swatch_styles = [
                "accent",
                "success",
                "warning",
                "error",
                "info",
                "subagent",
                "syntax_keyword",
            ];
            let swatch_left = left_pad.min(palette_width);
            let swatch_right = right_pad.min(palette_width - swatch_left);
            let swatch_room = palette_width - swatch_left - swatch_right;
            // Rich truncates the entire Text, not each colored run. Its
            // ellipsis inherits the style of the run being shortened.
            let clipped = swatch_room < swatch_styles.len() * (visible_width(&swatch) + 1);
            let mut spare = swatch_room;
            let mut swatches = String::new();
            for role in swatch_styles {
                if spare == 0 {
                    break;
                }
                let paint = sgr(item["colors"][role].as_str().unwrap_or_default());
                let content = if clipped && visible_width(&swatch) >= spare {
                    format!("{}…", clip_visible(&swatch, spare - 1, ""))
                } else {
                    swatch.clone()
                };
                spare -= visible_width(&content);
                swatches.push_str(&format!("{paint}{content}"));
                if spare > 0 {
                    let gap = if clipped && spare == 1 { '…' } else { ' ' };
                    swatches.push_str(&format!("{plain}{gap}"));
                    spare -= 1;
                }
            }
            let table_blank = format!(
                "{}{}{outer}│{RESET}{base}{}",
                spaces(left_pad),
                spaces(name_width),
                spaces(palette_width + right_pad)
            );
            lines.extend(std::iter::repeat_n(flanked(&table_blank), pt));
            let row = format!(
                "{}{select}{}{name_style}{name}{name_pad}{RESET}{base}{select}{}{RESET}{outer}│{RESET}{base}{select}{}{swatches}{RESET}{base}{select}{}{RESET}{base}{}",
                spaces(left_pad), spaces(name_left), spaces(name_right),
                spaces(swatch_left), spaces(spare + swatch_right), spaces(right_pad),
            );
            lines.push(flanked(&row));
            lines.extend(std::iter::repeat_n(flanked(&table_blank), pb));
        }
        lines.extend(std::iter::repeat_n(panel_blank, pb));
        lines.push(format!(
            "{outer}{}{RESET}",
            rule(
                [bl, bottom, br],
                list_width,
                &format!("{}/{}", selected + 1, rows.len()),
                true
            )
        ));
        lines.push(render_theme_preview(
            palette,
            width,
            config.as_object(),
            true,
        ));
        let output = lines.join("\n");
        if get_shell().is_some() {
            output
                .split('\n')
                .take(budget)
                .collect::<Vec<_>>()
                .join("\n")
        } else {
            output
        }
    });
    let background_catalog = catalog.clone();
    let background = Arc::new(move |selected: i64| {
        background_catalog
            .get(selected as usize)
            .and_then(|(_, _, variant)| variant["colors"]["bg_output"].as_str())
            .unwrap_or_default()
            .to_owned()
    });
    let localization = Localization::new(settings);
    let hint = localization.t("themes.hint_apply", &Default::default())?;
    let Some(choice) = ui
        .panel_menu(render, &hint, catalog.len() as i64, background, 0)
        .await
    else {
        return Ok(false);
    };
    let (name, variant, _) = catalog
        .get(choice as usize)
        .ok_or("Invalid theme selection")?;
    if *name != current {
        set_theme(name, variant, settings)?;
    }
    Ok(true)
}

pub async fn run_onboarding_async(
    providers: &ProviderService,
    settings: &dyn SettingsPort,
    ui: &dyn OnboardingUi,
) -> Result<bool, String> {
    let selected = async {
        if !_step_language(settings, ui).await? {
            return Ok(false);
        }
        _step_theme(settings, ui).await
    }
    .await;
    let cleared = ui.clear();
    if !selected? {
        cleared?;
        return Ok(false);
    }
    cleared?;
    ensure_default_provider(providers, settings)?;
    mark_onboarded(settings)?;
    Ok(true)
}
