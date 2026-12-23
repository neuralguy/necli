use super::legacy_read::current_ui_settings;
use crate::{
    interfaces::shared::localization::{self, translate_with_plural},
    resources::bundle::locales::{EN, RU},
};
use serde_json::{Map, Value};

pub use localization::{DEFAULT_LANGUAGE, LANG_DISPLAY, SUPPORTED_LANGS};

pub fn get_lang() -> String {
    match current_ui_settings().get("language", DEFAULT_LANGUAGE.into()) {
        Value::String(s) if SUPPORTED_LANGS.contains(&s.as_str()) => s,
        _ => DEFAULT_LANGUAGE.into(),
    }
}

pub fn set_lang(language: &str) -> Result<(), String> {
    let language = if SUPPORTED_LANGS.contains(&language) {
        language
    } else {
        DEFAULT_LANGUAGE
    };
    current_ui_settings().set_value("language", language.into())
}

fn pick_form<'a>(n: i128, forms: &[&'a str], lang: &str) -> &'a str {
    if lang == "ru" {
        localization::plural(n, forms, lang).expect("non-empty plural forms")
    } else if n.unsigned_abs() == 1 {
        forms[0]
    } else {
        forms[forms.len() - 1]
    }
}

pub fn plural<'a>(n: i128, forms: &[&'a str]) -> Result<&'a str, &'static str> {
    if forms.is_empty() {
        return Err("plural requires at least one word form");
    }
    Ok(pick_form(n, forms, &get_lang()))
}

pub fn t(key: &str, args: &Map<String, Value>) -> Result<String, String> {
    translate_with_plural(key, &get_lang(), args, EN, RU, pick_form)
}

pub fn format_duration(seconds: f64, decimal_seconds: bool, milliseconds: bool) -> String {
    let value = if seconds.is_finite() {
        seconds.max(0.0)
    } else {
        0.0
    };
    let unit = |key| t(key, &Map::new()).expect("literal key has no interpolation");
    if milliseconds && value < 1.0 {
        return format!(
            "{}{}",
            (value * 1000.0).round_ties_even(),
            unit("time.unit_ms")
        );
    }
    if decimal_seconds && value < 60.0 {
        let rounded = format!("{value:.1}");
        if rounded != "60.0" {
            return format!("{rounded}{}", unit("time.unit_s"));
        }
    }
    localization::format_duration(value, &get_lang(), false, false)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cli_zero_duration_and_plural_differ_from_shared_legacy_behavior() {
        assert_eq!(format_duration(0.0, true, true), "0ms");
        assert_eq!(format_duration(0.04, true, false), "0.0s");
        assert_eq!(plural(3, &["one", "different", "many"]), Ok("many"));
    }
}
