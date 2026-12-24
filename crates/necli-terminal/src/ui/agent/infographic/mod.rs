mod charts;
mod data;
mod diagrams;
mod parser;

use super::{
    super::{configuration::legacy_read::ui_for_render, formatting::code_fence},
    markdown::code_rows,
    renderer_primitives::wrap_styled_text,
    working_view::{strong, style},
};
use parser::Node;
use ratatui::{
    style::Style,
    text::{Line, Span},
};
use serde_json::Value;
use unicode_width::UnicodeWidthStr;

type Lines = Vec<Line<'static>>;

pub(super) fn closed(source: &str) -> Option<bool> {
    let mut lines = source.lines();
    let (marker, info) = code_fence(lines.next()?)?;
    if info.trim() != "necli-ui" {
        return None;
    }
    Some(
        lines
            .next_back()
            .and_then(code_fence)
            .is_some_and(|(end, tail)| end.starts_with(marker) && tail.trim().is_empty()),
    )
}

pub(super) fn render(source: &str, body: &str, syntax: &Value, width: usize) -> Option<Lines> {
    if !closed(source)? {
        return None;
    }
    layout(body, syntax, width, false)
}

pub(super) fn preview(source: &str, width: usize) -> Option<Lines> {
    let (_, body) = source.split_once('\n')?;
    let syntax = ui_for_render().get("syntax", Value::Null);
    layout(body, &syntax, width, true)
}

fn layout(body: &str, syntax: &Value, width: usize, preview: bool) -> Option<Lines> {
    if width == 0 {
        return None;
    }
    let width = width.min(1024);
    let nodes = parser::parse(body, preview)?;
    let config = ui_for_render().get("infographic", Value::Null);
    let setting = |name: &str| config[name].as_u64().map(|n| n as usize);
    let layout = Layout {
        syntax,
        max_width: setting("max_width")?.clamp(1, width),
        chart_width: setting("chart_width")?.clamp(1, width),
        bar_width: setting("bar_width")?.clamp(1, width),
        gap: setting("column_gap")?.min(width),
        row_gap: setting("row_gap")?.min(32),
        min_column: setting("min_column")?.max(1),
        chart_rows: setting("chart_rows")?.clamp(1, 32),
        card_padding: setting("card_padding")?.min(width),
    };
    layout.column(&nodes, width, 0)
}

struct Layout<'a> {
    syntax: &'a Value,
    max_width: usize,
    chart_width: usize,
    bar_width: usize,
    gap: usize,
    row_gap: usize,
    min_column: usize,
    chart_rows: usize,
    card_padding: usize,
}

fn scalar(value: &Value) -> Option<String> {
    match value {
        Value::String(s) => Some(s.clone()),
        Value::Number(_) | Value::Bool(_) => Some(value.to_string()),
        _ => None,
    }
}

fn strings(values: &[Value]) -> Option<Vec<String>> {
    values.iter().map(scalar).collect()
}

impl Node<'_> {
    fn string(&self, key: &str) -> Option<&str> {
        self.props.get(key)?.as_str()
    }

    fn array(&self, key: &str) -> Option<&[Value]> {
        self.props.get(key)?.as_array().map(Vec::as_slice)
    }

    fn tone(&self) -> Option<&'static str> {
        match self.string("type").unwrap_or("info") {
            "success" => Some("success"),
            "warning" => Some("warning"),
            "error" => Some("error"),
            "info" => Some("info"),
            _ => None,
        }
    }
}

fn append(line: &mut Line<'static>, part: &mut Line<'static>) {
    for span in &mut part.spans {
        span.style = part.style.patch(span.style);
    }
    line.spans.append(&mut part.spans);
}

fn fit(line: Line<'static>, width: usize) -> Lines {
    if line.width() <= width && !line.spans.iter().any(|s| s.content.contains('\n')) {
        return vec![line];
    }
    wrap_styled_text(&line, width)
        .into_iter()
        .map(|row| {
            if row.width() > width {
                Line::from("…")
            } else {
                row
            }
        })
        .collect()
}

fn text(value: &str, paint: Style, width: usize) -> Lines {
    value
        .split('\n')
        .flat_map(|s| fit(Line::styled(s.replace('\t', "    "), paint), width))
        .collect()
}

fn pad(line: &mut Line<'static>, width: usize) {
    let spaces = width.saturating_sub(line.width());
    if spaces > 0 {
        line.push_span(" ".repeat(spaces));
    }
}

impl Layout<'_> {
    fn append_block(&self, rows: &mut Lines, block: &mut Lines) {
        if !rows.is_empty() && !block.is_empty() {
            let blank =
                |line: &&Line<'_>| line.spans.iter().all(|span| span.content.trim().is_empty());
            let existing = rows.iter().rev().take_while(blank).count()
                + block.iter().take_while(blank).count();
            rows.extend((existing..self.row_gap).map(|_| Line::default()));
        }
        rows.append(block);
    }

    fn column(&self, nodes: &[Node<'_>], width: usize, minimum: usize) -> Option<Lines> {
        let mut rows = Vec::new();
        let mut dividers = Vec::new();
        for node in nodes {
            self.append_block(&mut rows, &mut self.component(node, width)?);
            if node.name == "Divider" && !node.props.contains_key("width") {
                dividers.push(rows.len() - 1);
            }
            if rows.len() > 4096 || rows.len() * width > 1_048_576 {
                return None;
            }
        }
        if !dividers.is_empty() {
            for &i in &dividers {
                rows[i] = Line::default();
            }
            let mut size = rows.iter().map(Line::width).fold(minimum, usize::max);
            if size == 0 {
                size = width.min(self.chart_width);
            }
            let divider = Line::styled("─".repeat(size), style("muted"));
            for i in dividers {
                rows[i] = divider.clone();
            }
        }
        Some(rows)
    }

    fn grid(&self, node: &Node<'_>, width: usize) -> Option<Lines> {
        let requested = match node.props.get("columns") {
            Some(n) => usize::try_from(n.as_u64()?).ok()?,
            None => node.children.len(),
        };
        let capacity = (width + self.gap) / self.min_column.saturating_add(self.gap);
        let cols = requested.min(node.children.len()).min(capacity.max(1));
        if cols == 0 {
            return None;
        }
        if cols == 1 {
            return self.column(&node.children, width, 0);
        }
        let space = width - self.gap * (cols - 1);
        let mut sizes = vec![0; cols];
        let mut cells = Vec::new();
        for (index, child) in node.children.iter().enumerate() {
            let col = index % cols;
            let available = space / cols + usize::from(col < space % cols);
            let lines = self.component(child, available)?;
            let used = lines.iter().map(Line::width).max().unwrap_or_default();
            sizes[col] = sizes[col].max(used);
            cells.push(lines);
        }
        let mut rows = Vec::new();
        let mut band = Lines::new();
        let mut offset = 0;
        for (i, lines) in cells.into_iter().enumerate() {
            let col = i % cols;
            if col == 0 {
                self.append_block(&mut rows, &mut band);
                offset = 0;
            }
            band.resize_with(band.len().max(lines.len()), Line::default);
            for (line, mut part) in band.iter_mut().zip(lines) {
                pad(line, offset);
                append(line, &mut part);
            }
            offset += sizes[col] + self.gap;
        }
        self.append_block(&mut rows, &mut band);
        Some(rows)
    }

    fn card(&self, node: &Node<'_>, width: usize) -> Option<Lines> {
        let inset = self.card_padding + 1;
        let title = node.string("title").unwrap_or_default();
        if width <= 2 * inset {
            let mut rows = Vec::new();
            if !title.is_empty() {
                rows.extend(text(title, strong("accent"), width));
            }
            rows.extend(self.column(&node.children, width, 0)?);
            return Some(rows);
        }
        let inner = width - 2 * inset;
        let minimum = if node.props.contains_key("width") {
            inner
        } else {
            (title.width() + 6)
                .saturating_sub(2 * inset)
                .clamp(1, inner)
        };
        let children = self.column(&node.children, inner, minimum)?;
        let width = children.iter().map(Line::width).fold(minimum, usize::max) + 2 * inset;
        let border = style("muted");
        let mut top = Line::styled(format!("╭{}╮", "─".repeat(width - 2)), border);
        let mut body = Vec::new();
        if !title.is_empty() {
            let label = Span::styled(format!(" {title} "), strong("accent"));
            if label.width() + 4 <= width && !title.contains('\n') {
                let tail = width - label.width() - 3;
                top = Line::from(vec![
                    Span::styled("╭─", border),
                    label,
                    Span::styled(format!("{}╮", "─".repeat(tail)), border),
                ]);
            } else {
                body.extend(text(title, strong("accent"), inner));
            }
        }
        body.extend(children);
        let mut rows = vec![top];
        for mut line in body {
            let mut row = Line::from(Span::styled(
                format!("│{}", " ".repeat(self.card_padding)),
                border,
            ));
            append(&mut row, &mut line);
            pad(&mut row, width - 1);
            row.push_span(Span::styled("│", border));
            rows.push(row);
        }
        rows.push(Line::styled(format!("╰{}╯", "─".repeat(width - 2)), border));
        Some(rows)
    }

    fn component(&self, node: &Node<'_>, width: usize) -> Option<Lines> {
        let container = matches!(node.name, "Card" | "Row" | "Grid" | "Column" | "Comparison");
        if (container && !node.text.is_empty()) || (!container && !node.children.is_empty()) {
            return None;
        }
        let width = match node.props.get("width") {
            Some(n) => usize::try_from(n.as_u64()?)
                .ok()
                .filter(|&n| n > 0)?
                .min(width),
            None => match node.name {
                "Chart" | "BarChart" | "Gantt" => width.min(self.chart_width),
                _ => width.min(self.max_width),
            },
        };
        let mut rows = Vec::new();
        if node.name != "Card" {
            if let Some(title) = node.string("title") {
                rows.extend(text(title, strong("accent"), width));
            }
        }
        let body = match node.name {
            "Card" => self.card(node, width)?,
            "Column" => self.column(&node.children, width, 0)?,
            "Row" | "Grid" | "Comparison" => self.grid(node, width)?,
            "Divider" => vec![Line::styled("─".repeat(width), style("muted"))],
            "Spacer" => vec![Line::default()],
            "Code" => {
                if node.text.lines().count() > 512 {
                    return None;
                }
                let content = node
                    .text
                    .lines()
                    .map(|line| line.width() + 4 * line.matches('\t').count())
                    .max()
                    .unwrap_or_default();
                code_rows(
                    node.text,
                    node.string("language").unwrap_or("text"),
                    self.syntax,
                    width.min(content + 2),
                )
            }
            "Chart" | "Progress" | "BarChart" => self.chart(node, width)?,
            "Flowchart" | "Sequence" | "Gantt" => self.diagram(node, width)?,
            _ => data::render(node, width)?,
        };
        let limit = 4096.min(1_048_576 / width);
        for line in body {
            rows.extend(fit(line, width));
            if rows.len() > limit {
                return None;
            }
        }
        Some(rows)
    }
}
