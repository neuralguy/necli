use crate::interfaces::shared::localization::{t, Localization, SUPPORTED_LANGS};
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::collections::HashSet;

pub type Button = (String, String);
pub type Rows = Vec<Vec<Button>>;
type Layout = Vec<Vec<(&'static str, Option<&'static str>)>>;
const SESSIONS_BUTTON_KEY: &str = "tgm.btn_sessions";
fn _control_buttons() -> Layout {
    vec![
        vec![("tgm.btn_screen", Some("/screen"))],
        vec![
            ("tgm.btn_lclick", Some("/lclick")),
            ("tgm.btn_rclick", Some("/rclick")),
        ],
        vec![
            ("tgm.btn_lclick2", Some("/lclick2")),
            ("tgm.btn_type", Some("/type")),
        ],
        vec![("tgm.back", Some("/control_back"))],
    ]
}
pub fn _capitalize_label(text: &str) -> String {
    for (offset, c) in text.char_indices() {
        if c.is_alphabetic() {
            return format!(
                "{}{}{}",
                &text[..offset],
                c.to_uppercase(),
                &text[offset + c.len_utf8()..]
            );
        }
    }
    text.into()
}
pub fn build_inline_keyboard(rows: &[Vec<Button>]) -> Value {
    let keyboard = rows
        .iter()
        .map(|row| {
            row.iter()
                .map(|(text, data)| json!({"text":_capitalize_label(text),"callback_data":data}))
                .collect::<Vec<_>>()
        })
        .collect::<Vec<_>>();
    json!({"inline_keyboard":keyboard})
}
pub(crate) fn label(localization: &Localization<'_>, key: &str) -> String {
    localization
        .t(key, &Default::default())
        .expect("literal key has no interpolation")
}
pub fn topic_link(url: &str, l: &Localization<'_>) -> Value {
    json!({"inline_keyboard":[[{"text":label(l,"tgm.topic_open"),"url":url}]]})
}
pub fn build_settings_keyboard(silent_enabled: bool, l: &Localization<'_>) -> Value {
    let labels = [
        [
            ("", "tgm.btn_models", "menu:models"),
            ("", "tgm.btn_providers", "menu:providers"),
        ],
        [
            ("", "tgm.btn_params", "menu:params"),
            ("", "tgm.btn_role", "menu:role"),
        ],
        [
            ("", "tgm.btn_helpers", "menu:helpers"),
            ("", "tgm.btn_autoprune", "menu:autoprune"),
        ],
        [
            ("🛠 ", "tools.title", "menu:tools"),
            ("", "tgm.btn_permissions", "menu:permissions"),
        ],
        [
            ("", "tgm.btn_skills", "menu:skills"),
            ("🧩 ", "plugin.title", "menu:plugins"),
        ],
        [
            ("🔌 ", "mcp.title", "menu:mcp"),
            ("📝 ", "lsp.title", "menu:lsp"),
        ],
        [
            ("", "tgm.btn_agents", "menu:agents"),
            ("🌐 ", "lang.title", "menu:language"),
        ],
    ];
    let mut rows: Rows = labels
        .into_iter()
        .map(|row| {
            row.into_iter()
                .map(|(prefix, key, target)| (format!("{prefix}{}", label(l, key)), target.into()))
                .collect()
        })
        .collect();
    let status = if silent_enabled {
        "tgm.enabled"
    } else {
        "tgm.disabled"
    };
    rows.push(vec![(
        format!("{}: {}", label(l, "tgm.btn_silent"), label(l, status)),
        "settings:silent".into(),
    )]);
    build_inline_keyboard(&rows)
}
pub fn bot_commands(l: &Localization<'_>, threaded: bool) -> Vec<Button> {
    let mut commands = vec!["start", "help", "export"];
    if threaded {
        commands.insert(1, "menu");
    }
    commands
        .into_iter()
        .map(|name| (name.into(), label(l, &format!("tgm.cmd_{name}"))))
        .collect()
}
pub fn back_row(target: &str, l: &Localization<'_>) -> Vec<Button> {
    vec![(label(l, "tgm.back"), target.into())]
}
fn _labels(rows: &Layout, l: &Localization<'_>) -> IndexMap<&'static str, String> {
    rows.iter()
        .flatten()
        .map(|(key, _)| (*key, _capitalize_label(&label(l, key))))
        .collect()
}
fn _localized_labels(key: &str) -> HashSet<String> {
    SUPPORTED_LANGS
        .iter()
        .map(|lang| {
            _capitalize_label(&t(key, lang, &Default::default()).expect("literal button label"))
        })
        .collect()
}
fn _aliases(rows: &Layout) -> IndexMap<String, String> {
    let mut values = IndexMap::new();
    for (key, command) in rows.iter().flatten() {
        if let Some(cmd) = command {
            for text in _localized_labels(key) {
                values.insert(text, (*cmd).into());
            }
        }
    }
    values
}
fn _markup(rows: &Layout, l: &Localization<'_>) -> Value {
    let labels = _labels(rows, l);
    let keyboard = rows
        .iter()
        .map(|row| {
            row.iter()
                .map(|(key, _)| json!({"text":labels[*key]}))
                .collect::<Vec<_>>()
        })
        .collect::<Vec<_>>();
    json!({"keyboard":keyboard,"resize_keyboard":true,"one_time_keyboard":true})
}
fn _reply_rows(desktop_control: bool) -> Layout {
    let mut last = vec![(SESSIONS_BUTTON_KEY, None)];
    if desktop_control {
        last.push(("tgm.btn_control", Some("/control")));
    }
    vec![
        vec![("tgm.btn_new", Some("/new"))],
        vec![
            ("tgm.btn_settings", Some("/settings")),
            ("tgm.btn_status", Some("/status")),
        ],
        vec![
            ("tgm.btn_mode", Some("/mode")),
            ("tgm.btn_compress", Some("/compress")),
        ],
        last,
    ]
}
pub fn reply_aliases(desktop_control: bool) -> IndexMap<String, String> {
    _aliases(&_reply_rows(desktop_control))
}
pub fn control_aliases() -> IndexMap<String, String> {
    _aliases(&_control_buttons())
}
pub fn sessions_button_labels() -> HashSet<String> {
    _localized_labels(SESSIONS_BUTTON_KEY)
        .into_iter()
        .map(|label| label.to_lowercase())
        .collect()
}
pub fn build_reply_keyboard(l: &Localization<'_>, desktop_control: bool) -> Value {
    _markup(&_reply_rows(desktop_control), l)
}
fn _inline_controls(rows: &Layout, l: &Localization<'_>) -> Value {
    let buttons: Rows = rows
        .iter()
        .map(|row| {
            row.iter()
                .map(|(key, command)| {
                    let callback = command
                        .map(|s| format!("cmd:{s}"))
                        .unwrap_or_else(|| "home:sessions".into());
                    (label(l, key), callback)
                })
                .collect()
        })
        .collect();
    build_inline_keyboard(&buttons)
}
pub fn build_main_keyboard(l: &Localization<'_>, desktop_control: bool, threaded: bool) -> Value {
    if threaded {
        _inline_controls(&_reply_rows(desktop_control), l)
    } else {
        build_reply_keyboard(l, desktop_control)
    }
}
pub fn build_control_keyboard(l: &Localization<'_>, threaded: bool) -> Value {
    if threaded {
        _inline_controls(&_control_buttons(), l)
    } else {
        _markup(&_control_buttons(), l)
    }
}
