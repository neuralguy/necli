//! Inline formatting shared by terminal surfaces.
use ratatui::{
    style::{Modifier, Style},
    text::{Line, Span},
};
use regex::Regex;
use std::sync::LazyLock;
pub fn styled_count_text(
    message: &str,
    n: i64,
    prefix: &str,
    base: Style,
    number: Option<Style>,
) -> Line<'static> {
    let marker = n.to_string();
    let mut line = Line::default();
    if let Some((head, tail)) = message.split_once(&marker) {
        line.push_span(Span::styled(format!("{prefix}{head}"), base));
        line.push_span(Span::styled(
            marker,
            base.patch(number.unwrap_or_else(|| Style::default().add_modifier(Modifier::BOLD))),
        ));
        line.push_span(Span::styled(tail.to_owned(), base));
    } else {
        line.push_span(Span::styled(format!("{prefix}{message}"), base))
    }
    line
}
pub fn inline_markdown_text(text: &str, base: Style) -> Line<'static> {
    static LINKS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"!?\[([^\]\n]+)\]\([^)]*\)").unwrap());
    static MARKS: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"\*\*([^*\n]+?)\*\*|~~([^~\n]+?)~~|\*([^*\n]+?)\*|`([^`\n]+?)`").unwrap()
    });
    let source = LINKS.replace_all(text, "$1");
    let mut output = Line::default();
    let mut cursor = 0;
    for captures in MARKS.captures_iter(&source) {
        let token = captures.get(0).unwrap();
        if captures.get(3).is_some()
            && (source[..token.start()].ends_with('*') || source[token.end()..].starts_with('*'))
        {
            continue;
        }
        if cursor < token.start() {
            output.push_span(Span::styled(source[cursor..token.start()].to_owned(), base));
        }
        for (idx, modifier) in [
            (1, Modifier::BOLD),
            (2, Modifier::CROSSED_OUT),
            (3, Modifier::ITALIC),
            (4, Modifier::empty()),
        ] {
            if let Some(body) = captures.get(idx) {
                let style = if idx == 4 {
                    let settings = super::configuration::legacy_read::current_ui_settings();
                    let definition = settings.get("styles.inline_code", serde_json::Value::Null);
                    base.patch(super::configuration::themes::terminal_style(
                        definition.as_str().unwrap_or_default(),
                    ))
                } else {
                    base.add_modifier(modifier)
                };
                output.push_span(Span::styled(body.as_str().to_owned(), style));
                break;
            }
        }
        cursor = token.end();
    }
    if cursor < source.len() {
        output.push_span(Span::styled(source[cursor..].to_owned(), base))
    }
    output
}
