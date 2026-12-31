use super::super::definitions::contracts::{
    symbol, CommandUi, MenuItem, MenuPresentation, TextValidator,
};
use crate::{
    application::frontend::runtime::FrontendRuntimeService, core::ports::settings::SettingsPort,
    localization::Localization,
};
use serde_json::Value;
use std::sync::Arc;

/// The focused row may differ from the saved choice. Only a designated
/// destructive row is tinted as such (e.g. Clear in the proxy menu).
#[derive(Default)]
pub(super) struct SettingsSelection {
    pub selected: usize,
    pub active: Option<usize>,
    pub destructive: Option<usize>,
}

pub(super) async fn choose_settings(
    ui: &dyn CommandUi,
    title: String,
    subtitle: String,
    items: Vec<MenuItem>,
    selection: SettingsSelection,
) -> Option<usize> {
    ui.choose_local(
        title,
        subtitle,
        items,
        selection.selected,
        false,
        MenuPresentation::Settings {
            active: selection.active,
            destructive: selection.destructive,
        },
    )
    .await
}

pub(crate) async fn ask_setting(
    ui: &dyn CommandUi,
    settings: Arc<dyn SettingsPort>,
    label: String,
    initial: String,
    validator: Option<TextValidator>,
) -> Option<String> {
    ui.ask_local_text(label, initial, validator, settings).await
}

const TEMP_OFF: &[&str] = &["off", "-", "none", "x"];
pub const EFFORTS: &[&str] = &["", "low", "medium", "high", "xhigh", "max", "persistent"];

fn tr(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}
pub fn fmt_max_tokens(value: i64, settings: &dyn SettingsPort) -> String {
    if value > 0 {
        value.to_string()
    } else {
        tr(settings, "params.default_provider")
    }
}
pub fn fmt_temperature(value: &Value, settings: &dyn SettingsPort) -> String {
    value.as_f64().map_or_else(
        || tr(settings, "params.default_provider"),
        |v| format!("{v:.2}"),
    )
}
pub fn fmt_reasoning_effort(value: &str, settings: &dyn SettingsPort) -> String {
    if !value.is_empty() && EFFORTS.contains(&value) {
        tr(settings, &format!("params.effort_{value}"))
    } else {
        tr(settings, "params.default_provider")
    }
}
pub fn fmt_timeout(value: i64) -> String {
    format!("{value}s")
}

fn decimal_float(raw: &str) -> Option<f64> {
    use crate::core::json_parser::parse_decimal_integer;
    use unicode_general_category::{get_general_category, GeneralCategory::DecimalNumber};
    let text = raw.trim();
    if text.is_ascii() && !text.contains('_') {
        return text.parse().ok();
    }
    let number = |ch: char| get_general_category(ch) == DecimalNumber;
    let mut chars = text.chars().peekable();
    let mut preceding_digit = false;
    let mut ascii = String::with_capacity(text.len());
    while let Some(ch) = chars.next() {
        if ch == '_' {
            if !preceding_digit || !chars.peek().copied().is_some_and(number) {
                return None;
            }
            preceding_digit = false;
            continue;
        }
        preceding_digit = number(ch);
        if ch.is_ascii() {
            ascii.push(ch);
        } else if preceding_digit {
            let digit = parse_decimal_integer(ch.encode_utf8(&mut [0; 4]))?.as_u64()?;
            ascii.push(char::from(b'0' + digit as u8));
        } else {
            return None;
        }
    }
    ascii.parse().ok()
}

fn parse_temperature(raw: &str) -> Result<Value, &'static str> {
    if raw.is_empty() || TEMP_OFF.contains(&raw.to_ascii_lowercase().as_str()) {
        return Ok(Value::Null);
    }
    let number = decimal_float(raw).ok_or("params.invalid_number")?;
    if !number.is_finite() {
        return Err("params.invalid_number");
    }
    if !(0.0..=2.0).contains(&number) {
        return Err("params.out_of_range_temp");
    }
    Ok(number.into())
}
fn parse_max_tokens(raw: &str) -> Result<Value, &'static str> {
    if raw.is_empty() {
        return Ok(0.into());
    }
    let value = crate::core::json_parser::parse_decimal_integer(raw).ok_or("params.invalid_int")?;
    if !value.as_i64().is_some_and(|v| (0..=200000).contains(&v)) {
        return Err("params.out_of_range_max");
    }
    Ok(value)
}
fn parse_timeout(raw: &str) -> Result<Value, &'static str> {
    let value = crate::core::json_parser::parse_decimal_integer(raw).ok_or("params.invalid_int")?;
    if !value.as_i64().is_some_and(|v| (1..=3600).contains(&v)) {
        return Err("params.out_of_range_timeout");
    }
    Ok(value)
}
pub fn validate_temperature(raw: &str, settings: &dyn SettingsPort) -> Option<String> {
    parse_temperature(raw).err().map(|key| tr(settings, key))
}
pub fn validate_max_tokens(raw: &str, settings: &dyn SettingsPort) -> Option<String> {
    parse_max_tokens(raw).err().map(|key| tr(settings, key))
}
pub fn validate_timeout(raw: &str, settings: &dyn SettingsPort) -> Option<String> {
    parse_timeout(raw).err().map(|key| tr(settings, key))
}

pub async fn params_interactive(
    settings: Arc<dyn SettingsPort>,
    runtime: &FrontendRuntimeService,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let translate = |key: &str| tr(settings.as_ref(), key);
    let mut cursor = 0;
    loop {
        let temperature =
            fmt_temperature(&settings.get("temperature", Value::Null), settings.as_ref());
        let max_tokens = fmt_max_tokens(
            settings.get("max_tokens", 0.into()).as_i64().unwrap_or(0),
            settings.as_ref(),
        );
        let timeout = fmt_timeout(
            settings
                .get("stream_idle_timeout", 180.into())
                .as_i64()
                .unwrap_or(180),
        );
        let effort = settings
            .get("reasoning_effort", "".into())
            .as_str()
            .unwrap_or_default()
            .to_owned();
        let pro = settings
            .get("pro", false.into())
            .as_bool()
            .unwrap_or_default();
        let fast = settings
            .get("fast", false.into())
            .as_bool()
            .unwrap_or_default();
        let entries = [
            (
                "params.temperature",
                "params.temp_hint",
                temperature.clone(),
            ),
            (
                "params.max_tokens",
                "params.max_tokens_hint",
                max_tokens.clone(),
            ),
            (
                "params.stream_idle_timeout",
                "params.stream_idle_timeout_hint",
                timeout.clone(),
            ),
            (
                "params.reasoning_effort",
                "params.reasoning_effort_hint",
                fmt_reasoning_effort(&effort, settings.as_ref()),
            ),
            (
                "params.pro",
                "params.pro_hint",
                translate(if pro {
                    "params.pro_on"
                } else {
                    "params.pro_off"
                }),
            ),
            (
                "params.fast",
                "params.fast_hint",
                translate(if fast {
                    "params.fast_on"
                } else {
                    "params.fast_off"
                }),
            ),
        ];
        let items = entries
            .into_iter()
            .map(|(label, hint, value)| MenuItem {
                label: translate(label),
                hint: translate(hint),
                value,
            })
            .collect();
        let Some(choice) = choose_settings(
            ui,
            translate("params.title"),
            translate("params.header"),
            items,
            SettingsSelection {
                selected: cursor,
                ..Default::default()
            },
        )
        .await
        else {
            return Ok(());
        };
        cursor = choice;
        let changed = match choice {
            0..=2 => {
                type Parse = fn(&str) -> Result<Value, &'static str>;
                let (key, label, parse): (_, _, Parse) = match choice {
                    0 => (
                        "temperature",
                        format!(
                            "{} ({temperature}, off = {}):",
                            translate("params.new_temp"),
                            translate("params.default_provider")
                        ),
                        parse_temperature,
                    ),
                    1 => (
                        "max_tokens",
                        format!(
                            "{} ({max_tokens}, 0 = {}):",
                            translate("params.new_max_tokens"),
                            translate("params.default_provider")
                        ),
                        parse_max_tokens,
                    ),
                    _ => (
                        "stream_idle_timeout",
                        format!(
                            "{} ({timeout}):",
                            translate("params.new_stream_idle_timeout")
                        ),
                        parse_timeout,
                    ),
                };
                let owner = settings.clone();
                let validate: TextValidator =
                    Arc::new(move |raw| parse(raw).err().map(|key| tr(owner.as_ref(), key)));
                let Some(raw) =
                    ask_setting(ui, settings.clone(), label, String::new(), Some(validate))
                        .await
                        .filter(|s| !s.is_empty())
                else {
                    continue;
                };
                (key, parse(&raw).map_err(&translate)?)
            }
            3 => {
                let items = EFFORTS
                    .iter()
                    .map(|value| {
                        let name = if value.is_empty() { "default" } else { value };
                        MenuItem {
                            label: translate(&format!("params.effort_{name}")),
                            hint: translate(&format!("params.effort_{name}_hint")),
                            value: if effort == *value {
                                symbol(settings.as_ref(), "menu_icons.back", "◄")
                            } else {
                                String::new()
                            },
                        }
                    })
                    .collect();
                let active = EFFORTS.iter().position(|v| *v == effort);
                let Some(value) = choose_settings(
                    ui,
                    translate("params.reasoning_effort_title"),
                    String::new(),
                    items,
                    SettingsSelection {
                        selected: active.unwrap_or_default(),
                        active,
                        ..Default::default()
                    },
                )
                .await
                .and_then(|i| EFFORTS.get(i)) else {
                    continue;
                };
                ("reasoning_effort", (*value).into())
            }
            4 => ("pro", (!pro).into()),
            5 => ("fast", (!fast).into()),
            _ => continue,
        };
        settings.set_value(changed.0, changed.1)?;
        runtime.invalidate_model();
    }
}
