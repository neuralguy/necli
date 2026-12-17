//! Compact tool rendering primitives for Ratatui.
use super::{
    super::{
        configuration::legacy_read::ui_for_render,
        text_layout::{visible_width, word_wrap_padding},
        text_styles::styled_count_text,
    },
    working_view::{limit, style, tr_args},
};
use ratatui::{
    style::{Color, Style},
    text::{Line, Span},
};
use serde_json::json;
use unicode_segmentation::UnicodeSegmentation;
pub type Lines = Vec<Line<'static>>;
pub fn tool_summary_prefix(marker: &str, indent: usize, gap: usize) -> String {
    format!(
        "{}{}{}",
        " ".repeat(indent),
        marker.trim_end(),
        " ".repeat(gap)
    )
}
pub(super) fn configured_summary_prefix(gap: usize) -> String {
    let marker = ui_for_render().get("symbols.summary_prefix", "⎿".into());
    tool_summary_prefix(
        marker.as_str().unwrap_or("⎿"),
        limit("spacing.tool_summary_indent", 2),
        gap,
    )
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HiddenLines {
    pub count: usize,
}
impl HiddenLines {
    pub fn render(self) -> Line<'static> {
        // The ellipsis starts exactly one blank cell after the summary
        // marker, even if a custom marker spans several Unicode cells.
        let indent = " ".repeat(visible_width(&configured_summary_prefix(1)));
        styled_count_text(
            &tr_args("compact.more_lines", json!({"n":self.count})),
            self.count as i64,
            &indent,
            style("dim_text"),
            Some(style("info")),
        )
    }
}
#[derive(Clone, Debug)]
pub enum ToolRow {
    Line(Line<'static>),
    Hidden(HiddenLines),
}
impl From<Line<'static>> for ToolRow {
    fn from(line: Line<'static>) -> Self {
        Self::Line(line)
    }
}
impl ToolRow {
    pub fn render(self) -> Line<'static> {
        match self {
            Self::Line(line) => line,
            Self::Hidden(hidden) => hidden.render(),
        }
    }
}
pub fn render_rows(rows: Vec<ToolRow>) -> Lines {
    rows.into_iter().map(ToolRow::render).collect()
}
fn cluster_styles(line: &Line<'_>) -> Vec<(String, Style)> {
    let text = line.to_string();
    let mut ranges = line
        .spans
        .iter()
        .scan(0usize, |offset, span| {
            *offset += span.content.len();
            Some((*offset, line.style.patch(span.style)))
        })
        .peekable();
    text.grapheme_indices(true)
        .map(|(i, g)| {
            while ranges.peek().is_some_and(|(end, _)| i >= *end) {
                ranges.next();
            }
            (
                g.to_owned(),
                ranges.peek().map(|(_, style)| *style).unwrap_or(line.style),
            )
        })
        .collect()
}
pub fn push_styled(line: &mut Line<'static>, s: &str, paint: Style) {
    if let Some(tail) = line.spans.last_mut().filter(|span| span.style == paint) {
        tail.content.to_mut().push_str(s)
    } else {
        line.push_span(Span::styled(s.to_owned(), paint))
    }
}
pub fn normalize_grapheme_styles(line: &Line<'_>) -> Line<'static> {
    let mut output = Line::default();
    for (text, style) in cluster_styles(line) {
        push_styled(&mut output, &text, style)
    }
    output
}
/// Draw the background explicitly. Ratatui clears the rest of a region as part
/// of its buffer diff, rather than injecting an ANSI erase into untrusted text.
pub fn create_background_row(
    prefix: Line<'static>,
    text: &Line<'_>,
    width: usize,
    _erase_to_end: bool,
) -> Line<'static> {
    let mut row = prefix;
    let mut text = normalize_grapheme_styles(text);
    let color = style("bg_thinking").fg.unwrap_or(Color::Reset);
    let missing = width
        .max(1)
        .saturating_sub(visible_width(&text.to_string()));
    for span in &mut text.spans {
        span.style = span.style.bg(color)
    }
    row.spans.extend(text.spans);
    if missing > 0 {
        row.push_span(Span::styled(
            " ".repeat(missing),
            Style::default().bg(color),
        ))
    }
    row
}
pub fn wrap_styled_text(line: &Line<'_>, width: usize) -> Lines {
    let width = width.max(1);
    let plain = line.to_string();
    let padding = word_wrap_padding(&plain, width);
    let mut lines = vec![];
    let mut row = Line::default();
    let (mut col, mut position) = (0usize, 0usize);
    for (cluster, style) in cluster_styles(line) {
        let size = visible_width(&cluster);
        let newline = cluster == "\n" || cluster == "\r\n";
        if col == width && !newline && cluster.chars().all(char::is_whitespace) {
            position += cluster.chars().count();
            continue;
        }
        if newline || (col > 0 && (col + size > width || padding.contains_key(&position))) {
            lines.push(std::mem::take(&mut row));
            col = 0;
        }
        position += cluster.chars().count();
        if newline {
            continue;
        }
        push_styled(&mut row, &cluster, style);
        col += size;
    }
    lines.push(row);
    lines
}
/// Truncate by Unicode scalar values, but count omitted logical and wrapped rows.
pub fn limit_tool_output(rows: Vec<ToolRow>, max_chars: usize, width: usize) -> Vec<ToolRow> {
    let mut lines = vec![];
    let mut hidden = 0;
    for row in &rows {
        match row {
            ToolRow::Line(line) => lines.extend(wrap_styled_text(line, width)),
            ToolRow::Hidden(info) => hidden += info.count,
        }
    }
    let total = lines.len();
    let mut remaining = max_chars;
    let mut visible = Vec::new();
    for (i, line) in lines.into_iter().enumerate() {
        let len: usize = line.spans.iter().map(|s| s.content.chars().count()).sum();
        if len > remaining {
            if remaining > 0 {
                let mut short = Line::default();
                for span in line.spans {
                    let part = span.content.chars().take(remaining).collect::<String>();
                    remaining -= part.chars().count();
                    short.push_span(Span::styled(part, span.style));
                    if remaining == 0 {
                        break;
                    }
                }
                visible.push(ToolRow::Line(short))
            }
            visible.push(ToolRow::Hidden(HiddenLines {
                count: hidden + total - i,
            }));
            return visible;
        }
        visible.push(ToolRow::Line(line));
        remaining -= len;
    }
    rows
}
