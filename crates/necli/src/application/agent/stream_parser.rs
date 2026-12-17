use crate::application::planning::service::strip_plan_progress;
use regex::Regex;
use std::sync::LazyLock;

pub fn _clean_display_text(text: &str) -> String {
    static BLANK_RUN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n{3,}").unwrap());
    let cleaned;
    let text = if text.contains("Plan [") {
        cleaned = strip_plan_progress(text);
        cleaned.as_str()
    } else {
        text
    };
    if text.contains("\n\n\n") {
        BLANK_RUN.replace_all(text, "\n\n").trim().to_owned()
    } else {
        text.trim().to_owned()
    }
}
