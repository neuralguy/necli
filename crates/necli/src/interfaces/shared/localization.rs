use crate::core::{json_parser::parse_float, model_mapper::value_text, ports::settings::SettingsPort};
use crate::resources::bundle::locales::{EN, RU};
use regex::{Captures, Regex};
use serde_json::{Map, Value};
use std::{collections::HashMap, sync::LazyLock};

pub const DEFAULT_LANGUAGE: &str = "en";
pub const SUPPORTED_LANGS: &[&str] = &["en", "ru"];
pub const LANG_DISPLAY: &[(&str, &str)] = &[("en", "English"), ("ru", "Русский")];

static PLURAL_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\{(\w+)\|([^{}]*)\}").expect("plural expression"));
static COUNT_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"-?\d+(?:\.\d+)?").expect("count expression"));

fn count_of(value: &Value) -> i128 {
    match value {
        Value::Bool(v) => return i128::from(*v),
        Value::Number(v) => {
            if let Some(i) = v.as_i64() {
                return i128::from(i);
            }
            if let Some(i) = v.as_u64() {
                return i128::from(i);
            }
        }
        _ => {}
    }
    COUNT_RE
        .find(&value_text(value))
        .and_then(|m| parse_float(m.as_str()))
        .map_or(0, |n| n.trunc() as i128)
}

fn pick_form<'a>(n: i128, forms: &[&'a str], language: &str) -> &'a str {
    let n = n.unsigned_abs();
    let i = if language == "ru" {
        match (n % 10, n % 100) {
            (1, r) if r != 11 => 0,
            (2..=4, r) if !(12..=14).contains(&r) => 1,
            _ => 2,
        }
    } else {
        usize::from(n != 1)
    };
    forms[i.min(forms.len() - 1)]
}

pub fn plural<'a>(n: i128, forms: &[&'a str], language: &str) -> Result<&'a str, &'static str> {
    if forms.is_empty() {
        return Err("plural requires at least one word form");
    }
    Ok(pick_form(n, forms, language))
}

static EN_INDEX: LazyLock<HashMap<&'static str, &'static str>> =
    LazyLock::new(|| EN.iter().copied().collect());
static RU_INDEX: LazyLock<HashMap<&'static str, &'static str>> =
    LazyLock::new(|| RU.iter().copied().collect());

fn table_value<'a>(table: &'a [(&str, &str)], key: &str) -> Option<&'a str> {
    if std::ptr::eq(table, EN) {
        return EN_INDEX.get(key).copied();
    }
    if std::ptr::eq(table, RU) {
        return RU_INDEX.get(key).copied();
    }
    table
        .iter()
        .find(|(k, _)| *k == key)
        .map(|(_, value)| *value)
}

pub fn t(key: &str, language: &str, args: &Map<String, Value>) -> Result<String, String> {
    translate_with_tables(key, language, args, EN, RU)
}

/// Resolve a translation against explicit tables without altering their iteration order.
pub fn translate_with_tables(
    key: &str,
    language: &str,
    args: &Map<String, Value>,
    english: &[(&str, &str)],
    russian: &[(&str, &str)],
) -> Result<String, String> {
    translate_with_plural(key, language, args, english, russian, pick_form)
}

pub(crate) fn translate_with_plural(
    key: &str,
    language: &str,
    args: &Map<String, Value>,
    english: &[(&str, &str)],
    russian: &[(&str, &str)],
    pick: impl for<'a> Fn(i128, &[&'a str], &str) -> &'a str,
) -> Result<String, String> {
    let table = if language == "ru" { russian } else { english };
    let template = table_value(table, key)
        .or_else(|| table_value(english, key))
        .unwrap_or(key);
    if args.is_empty() {
        return Ok(template.into());
    }
    let template = PLURAL_RE.replace_all(template, |group: &Captures<'_>| {
        let Some(v) = args.get(&group[1]) else {
            return group[0].to_owned();
        };
        let forms = group[2].split('|').map(str::trim).collect::<Vec<_>>();
        let count = count_of(v);
        format!("{count} {}", pick(count, &forms, language))
    });
    let mut buffer = String::new();
    let mut chars = template.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '{' | '}' if chars.peek() == Some(&c) => {
                chars.next();
                buffer.push(c);
            }
            '{' => {
                let mut field = String::new();
                loop {
                    match chars.next() {
                        Some('}') => break,
                        Some('{') | None => return Err("unclosed formatting field".into()),
                        Some(c) => field.push(c),
                    }
                }
                let (name, spec) = field.split_once(':').unwrap_or((&field, ""));
                let v = args
                    .get(name)
                    .ok_or_else(|| format!("missing formatting field: {name}"))?;
                match spec {
                    "" => buffer.push_str(&value_text(v)),
                    ".2f" => {
                        let n = v
                            .as_f64()
                            .or_else(|| v.as_bool().map(|b| if b { 1.0 } else { 0.0 }))
                            .ok_or_else(|| format!("'{name}' is not a number"))?;
                        buffer.push_str(&format!("{n:.2}"));
                    }
                    _ => return Err(format!("unsupported formatting specifier: {spec}")),
                }
            }
            '}' => return Err("unmatched closing format brace".into()),
            _ => buffer.push(c),
        }
    }
    Ok(buffer)
}

pub fn format_duration(
    seconds: f64,
    language: &str,
    decimal_seconds: bool,
    milliseconds: bool,
) -> String {
    let value = if seconds.is_finite() {
        seconds.max(0.0)
    } else {
        0.0
    };
    let tr = |key| t(key, language, &Map::new()).expect("literal key has no interpolation");
    if milliseconds && (0.0..1.0).contains(&value) && value > 0.0 {
        return format!(
            "{}{}",
            (value * 1_000.0).round_ties_even(),
            tr("time.unit_ms")
        );
    }
    if decimal_seconds && value < 60.0 {
        let rounded = format!("{value:.1}");
        if !matches!(rounded.as_str(), "0.0" | "60.0") {
            return format!("{rounded}{}", tr("time.unit_s"));
        }
    }
    let total = value.round_ties_even() as u128;
    let (h, m, s) = (total / 3600, total % 3600 / 60, total % 60);
    let mut parts = Vec::new();
    if h != 0 {
        parts.push(format!("{h}{}", tr("time.unit_h")));
    }
    if m != 0 {
        parts.push(format!("{m}{}", tr("time.unit_m")));
    }
    if s != 0 || parts.is_empty() {
        parts.push(format!("{s}{}", tr("time.unit_s")));
    }
    parts.join(&tr("time.separator"))
}

/// Normalize dynamically typed input data.
pub fn format_duration_value(
    seconds: &Value,
    language: &str,
    decimal_seconds: bool,
    milliseconds: bool,
) -> String {
    let parsed = match seconds {
        Value::Bool(v) => Some(if *v { 1.0 } else { 0.0 }),
        Value::String(v) => parse_float(v),
        v => v.as_f64(),
    };
    format_duration(
        parsed.unwrap_or(0.0),
        language,
        decimal_seconds,
        milliseconds,
    )
}

/// Read the current interface language through composition-owned settings.
pub struct Localization<'a> {
    settings: &'a dyn SettingsPort,
}

impl<'a> Localization<'a> {
    pub fn new(settings: &'a dyn SettingsPort) -> Self {
        Self { settings }
    }

    pub fn get_lang(&self) -> String {
        match self.settings.get("language", DEFAULT_LANGUAGE.into()) {
            Value::String(s) if SUPPORTED_LANGS.contains(&s.as_str()) => s,
            _ => DEFAULT_LANGUAGE.into(),
        }
    }

    pub fn set_lang(&self, language: &str) -> Result<(), String> {
        let language = if SUPPORTED_LANGS.contains(&language) {
            language
        } else {
            DEFAULT_LANGUAGE
        };
        self.settings.set_value("language", language.into())
    }

    pub fn t(&self, key: &str, args: &Map<String, Value>) -> Result<String, String> {
        t(key, &self.get_lang(), args)
    }

    pub fn plural<'b>(&self, n: i128, forms: &[&'b str]) -> Result<&'b str, &'static str> {
        plural(n, forms, &self.get_lang())
    }

    pub fn format_duration(
        &self,
        seconds: f64,
        decimal_seconds: bool,
        milliseconds: bool,
    ) -> String {
        format_duration(seconds, &self.get_lang(), decimal_seconds, milliseconds)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn translation_tables_retain_equal_key_sets() {
        const EXPECTED_KEYS: usize = 1_700;
        assert_eq!(EN.len(), EXPECTED_KEYS);
        assert_eq!(RU.len(), EXPECTED_KEYS);
        assert_eq!(EN_INDEX.len(), EN.len());
        assert_eq!(RU_INDEX.len(), RU.len());
        assert!(EN_INDEX.keys().all(|key| RU_INDEX.contains_key(key)));
    }
    #[test]
    fn prompt_recovery_messages_are_available_without_locale_fallback() {
        for key in [
            "prompt.changed",
            "prompt.command_requires_visible_text",
            "prompt.attachment_failed",
            "prompt.submission_failed",
        ] {
            for (locale, index) in [("en", &*EN_INDEX), ("ru", &*RU_INDEX)] {
                let message = index
                    .get(key)
                    .unwrap_or_else(|| panic!("{locale}: missing {key}"));
                assert!(!message.trim().is_empty(), "{locale}: empty {key}");
            }
            assert_ne!(EN_INDEX[key], RU_INDEX[key], "untranslated {key}");
        }
    }

    #[test]
    fn selection_and_fallback() {
        assert_eq!(
            plural(-21, &["first", "second", "third"], "ru"),
            Ok("first")
        );
        assert_eq!(plural(14, &["first", "second", "third"], "ru"), Ok("third"));
        assert_eq!(
            plural(24, &["first", "second", "third"], "ru"),
            Ok("second")
        );
        assert_eq!(
            t("untranslated", "en", &Map::new()).unwrap(),
            "untranslated"
        );
        assert_eq!(
            t(
                "Hi {{name}} {name}",
                "en",
                &Map::from_iter([("name".into(), "Sarah".into())])
            )
            .unwrap(),
            "Hi {name} Sarah"
        );
        assert_eq!(format_duration(0.125, "en", false, true), "125ms");
    }

    #[test]
    fn translation_formats_compat_values_and_non_ascii_decimal_counts() {
        use serde_json::json;
        let args = json!({"value":["a",true,null],"n":"всего ٢٣ элемента"});
        assert_eq!(
            t(
                "{value} • {n|элемент|элемента|элементов}",
                "ru",
                args.as_object().unwrap()
            )
            .unwrap(),
            "['a', True, None] • 23 элемента"
        );
        assert_eq!(
            format_duration_value(&json!("١_٢.٥"), "en", true, false),
            "12.5s"
        );
    }
}
