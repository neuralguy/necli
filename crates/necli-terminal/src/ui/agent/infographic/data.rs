use super::{scalar, strings, strong, style, text, Lines, Node};
use crate::infrastructure::latex::convert_latex_fragment;
use ratatui::text::{Line, Span};
use serde_json::Value;
use unicode_width::UnicodeWidthStr;

fn tree(items: &[Value], prefix: &str, rows: &mut Lines, depth: usize) -> Option<()> {
    if depth > 12 {
        return None;
    }
    for (index, item) in items.iter().enumerate() {
        let last = index + 1 == items.len();
        let (arm, indent) = if last {
            ("╰─ ", "   ")
        } else {
            ("├─ ", "│  ")
        };
        let (label, children) = match item.as_array().map(Vec::as_slice) {
            Some([Value::String(label), Value::Array(children)]) => {
                (label.as_str(), Some(children))
            }
            None => (item.as_str()?, None),
            _ => return None,
        };
        rows.push(Line::from(vec![
            Span::styled(format!("{prefix}{arm}"), style("muted")),
            Span::styled(
                label.to_owned(),
                if children.is_some() {
                    strong("info")
                } else {
                    style("fg_primary")
                },
            ),
        ]));
        if let Some(children) = children {
            tree(children, &format!("{prefix}{indent}"), rows, depth + 1)?;
        }
    }
    Some(())
}

fn matrix(node: &Node<'_>, width: usize) -> Option<Lines> {
    let mut rows: Vec<Vec<String>> = Vec::new();
    let data = node.array("rows")?;
    if data.is_empty() || data.len() > 256 {
        return None;
    }
    for row in data {
        let cells = strings(row.as_array()?)?;
        if cells.is_empty()
            || cells.len() > 64
            || rows.first().is_some_and(|r| r.len() != cells.len())
        {
            return None;
        }
        rows.push(cells);
    }
    let cols = rows.first()?.len();
    let mut lengths = vec![0; cols];
    for row in &rows {
        for (size, cell) in lengths.iter_mut().zip(row) {
            *size = (*size).max(cell.width());
        }
    }
    let mut lines = Vec::new();
    for (i, row) in rows.iter().enumerate() {
        let (left, right) = match (i == 0, i + 1 == rows.len()) {
            (true, true) => ("[", "]"),
            (true, false) => ("⎡", "⎤"),
            (false, true) => ("⎣", "⎦"),
            _ => ("⎢", "⎥"),
        };
        let mut line = String::from(left);
        for (cell, size) in row.iter().zip(&lengths) {
            line.push_str(&" ".repeat(1 + (*size).min(width).saturating_sub(cell.width())));
            line.push_str(cell);
        }
        lines.push(Line::styled(format!("{line} {right}"), style("fg_primary")));
    }
    Some(lines)
}

fn list(node: &Node<'_>) -> Option<Lines> {
    let mut rows = Vec::new();
    let items = node.array("items")?;
    if items.is_empty() {
        return None;
    }
    if node.name == "Tree" {
        tree(items, "", &mut rows, 0)?;
        return Some(rows);
    }
    for (i, item) in items.iter().enumerate() {
        let (mark, tone, label) = match node.name {
            "Timeline" => {
                let [time, label] = item.as_array()?.as_slice() else {
                    return None;
                };
                if i > 0 {
                    rows.push(Line::styled("│", style("muted")));
                }
                (format!("● {}  ", scalar(time)?), "info", label.as_str()?)
            }
            "Checklist" => {
                let [done, label] = item.as_array()?.as_slice() else {
                    return None;
                };
                if done.as_bool()? {
                    ("[x] ".into(), "success", label.as_str()?)
                } else {
                    ("[ ] ".into(), "dim_text", label.as_str()?)
                }
            }
            _ => return None,
        };
        rows.push(Line::from(vec![
            Span::styled(mark, strong(tone)),
            Span::styled(label.to_owned(), style("fg_primary")),
        ]));
    }
    Some(rows)
}

fn report(node: &Node<'_>) -> Option<Lines> {
    let mut summary = Line::default();
    let mut total = 0u64;
    for (name, role) in [
        ("passed", "success"),
        ("failed", "error"),
        ("skipped", "dim_text"),
    ] {
        if let Some(value) = node.props.get(name) {
            let count = value.as_u64()?;
            total = total.checked_add(count)?;
            if !summary.spans.is_empty() {
                summary.push_span("   ");
            }
            summary.push_span(Span::styled(format!("{count} {name}"), strong(role)));
        }
    }
    if summary.spans.is_empty() {
        return None;
    }
    let mut rows = vec![summary];
    if total > 0 {
        if let Some(passed) = node.props.get("passed") {
            rows.push(Line::styled(
                format!("{:.1}%", passed.as_f64()? * 100.0 / total as f64),
                style("success"),
            ));
        }
    }
    if let Some(failures) = node.array("failures") {
        for failure in failures {
            rows.push(Line::styled(
                format!("✗ {}", failure.as_str()?),
                style("error"),
            ));
        }
    }
    Some(rows)
}

pub(super) fn render(node: &Node<'_>, width: usize) -> Option<Lines> {
    let body = node.text;
    let plain = style("fg_primary");
    let dim = style("dim_text");
    let accent = strong("accent");
    let rows = match node.name {
        "Title" => text(body, accent, width),
        "Text" => text(body, plain, width),
        "Caption" => text(body, dim, width),
        "Highlight" => text(body, strong("warning"), width),
        "Kbd" => text(
            &format!("[{}]", node.string("keys").unwrap_or(body)),
            accent,
            width,
        ),
        "Icon" => {
            let (icon, role) = match node.string("name")? {
                "check" => ("✓", "success"),
                "error" => ("✗", "error"),
                "info" => ("ⓘ", "info"),
                "warning" => ("!", "warning"),
                "terminal" => (">_", "accent"),
                "file" => ("▤", "fg_primary"),
                "folder" => ("▸", "warning"),
                "git" => ("⑂", "subagent"),
                _ => return None,
            };
            text(icon, strong(role), width)
        }
        "Badge" => text(&format!("[{body}]"), strong(node.tone()?), width),
        "Quote" => text(&format!("│ {body}"), dim, width),
        "Status" | "Alert" | "Callout" => {
            let tone = node.tone()?;
            let mark = match tone {
                "error" => "✗",
                "warning" => "!",
                "success" => "✓",
                _ => "●",
            };
            vec![Line::from(vec![
                Span::styled(format!("{mark} "), strong(tone)),
                Span::styled(body.to_owned(), style(tone)),
            ])]
        }
        "Metric" | "Stat" | "KeyValue" => {
            let label = node.string("label")?;
            let mut line = Line::default();
            if node.name == "KeyValue" {
                line.push_span(Span::styled(format!("{label}: "), dim));
            }
            line.push_span(Span::styled(scalar(node.props.get("value")?)?, accent));
            if let Some(delta) = node.props.get("delta") {
                line.push_span(Span::styled(
                    format!("  {}", scalar(delta)?),
                    strong(node.tone()?),
                ));
            }
            let mut rows = vec![line];
            if node.name != "KeyValue" {
                rows.push(Line::styled(label.to_owned(), dim));
            }
            rows
        }
        "Log" | "Diff" => body
            .lines()
            .map(|line| {
                let paint = match (node.name, line.as_bytes().first()) {
                    ("Diff", Some(b'+')) => style("diff_add_fg"),
                    ("Diff", Some(b'-')) => style("diff_del_fg"),
                    ("Diff", Some(b'@')) => style("diff_meta"),
                    _ => plain,
                };
                Line::styled(line.replace('\t', "    "), paint)
            })
            .collect(),
        "Math" => text(&convert_latex_fragment(body), style("diff_meta"), width),
        "Matrix" => matrix(node, width)?,
        "Tree" | "Timeline" | "Checklist" => list(node)?,
        "TestReport" => report(node)?,
        _ => return None,
    };
    Some(rows)
}
