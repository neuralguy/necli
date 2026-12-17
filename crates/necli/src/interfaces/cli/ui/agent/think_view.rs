use super::{
    super::text_layout::{clip_visible, visible_width},
    markdown::rich_style,
    working_view::{cfg, strong, style, tr_args},
};
use ratatui::text::{Line, Span};
use regex::Regex;
use serde_json::json;
use std::sync::LazyLock;
pub fn _collapsed_thought_source(text: &str) -> String {
    static PREFIX: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+|[-*_]{3,}\s*$)").unwrap()
    });
    static TASK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^\s*[-*+]\s+\[[ xX]\]\s+").unwrap());
    text.lines()
        .filter(|s| !s.trim_start().starts_with("```") && !s.trim_start().starts_with("~~~"))
        .map(|s| PREFIX.replace(&TASK.replace(s, ""), "").into_owned())
        .collect::<Vec<_>>()
        .join(" ")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}
pub fn collapsed_thought_text(text: &str) -> Line<'static> {
    let base = style("dim_text").patch(rich_style(&cfg("styles.thought")));
    super::super::text_styles::inline_markdown_text(&_collapsed_thought_source(text), base)
}
pub fn append_expand_hint(target: &mut Line<'static>, hint: &str) {
    let mut rest = hint;
    if let Some(start) = hint.find(|c: char| c.is_ascii_digit()) {
        let end = start + hint[start..].bytes().take_while(u8::is_ascii_digit).count();
        target.push_span(Span::styled(
            hint[..start].to_owned(),
            rich_style(&cfg("styles.thought")),
        ));
        target.push_span(Span::styled(
            hint[start..end].to_owned(),
            rich_style(&cfg("styles.thought")).patch(strong("info")),
        ));
        rest = &hint[end..];
    }
    target.push_span(Span::styled(
        rest.to_owned(),
        rich_style(&cfg("styles.thought")),
    ));
}
pub fn _wrapped_lines(text: &str, width: usize) -> usize {
    text.lines()
        .map(|s| s.chars().count().div_ceil(width.max(1)).max(1))
        .sum::<usize>()
        .max(1)
}
pub fn compact_thought_preview(
    text: &str,
    prefix: &str,
    terminal_width: usize,
    available: usize,
) -> (String, Option<String>) {
    let budget = terminal_width.saturating_sub(8 + visible_width(prefix));
    if visible_width(text) <= budget {
        return (text.into(), None);
    }
    let suffix = tr_args(
        "compact.reasoning_expand",
        json!({"n":_wrapped_lines(text,available)}),
    );
    let width = budget.saturating_sub(1 + visible_width(&suffix));
    (
        clip_visible(text, width, ""),
        Some(clip_visible(&suffix, budget, "")),
    )
}
