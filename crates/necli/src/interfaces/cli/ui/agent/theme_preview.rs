//! Preview the selected theme without changing the active theme, including
//! syntax colors, diff backgrounds, and spacing for the previewed variant.
use super::{
    super::{
        configuration::legacy_read::ui_for_render,
        rendering::RichBridge,
        text_layout::{clip_visible, visible_width},
    },
    renderer_primitives::{push_styled, tool_summary_prefix, Lines},
};
use crate::{core::models::primitives::JsonMap, infrastructure::configuration::ui::rgb};
use ratatui::{
    style::{Color, Modifier, Style},
    text::{Line, Span},
};
use serde_json::Value;

fn parse_color(v: &str) -> Option<Color> {
    rgb(v)
        .map(|[r, g, b]| Color::Rgb(r, g, b))
        .or_else(|| v.parse().ok())
}
fn style(v: &str) -> Style {
    let mut output = Style::default();
    let mut background = false;
    for word in v.split_whitespace() {
        match word {
            "on" => {
                background = true;
                continue;
            }
            "bold" => output = output.add_modifier(Modifier::BOLD),
            "italic" => output = output.add_modifier(Modifier::ITALIC),
            "underline" => output = output.add_modifier(Modifier::UNDERLINED),
            "dim" => output = output.add_modifier(Modifier::DIM),
            _ => {
                if let Some(c) = parse_color(word) {
                    output = if background {
                        output.bg(c)
                    } else {
                        output.fg(c)
                    };
                    background = false;
                }
            }
        }
    }
    output
}
fn field<'a>(object: &'a Value, key: &str) -> &'a str {
    object[key].as_str().unwrap_or_default()
}
fn fit(line: &Line<'_>, width: usize, paint: Style) -> Line<'static> {
    let mut result = Line::default();
    let mut left = width;
    for span in &line.spans {
        let text = clip_visible(&span.content, left, "");
        left = left.saturating_sub(visible_width(&text));
        push_styled(
            &mut result,
            &text,
            line.style.patch(span.style).patch(paint),
        );
        if text.len() != span.content.len() || left == 0 {
            break;
        }
    }
    if left > 0 {
        push_styled(&mut result, &" ".repeat(left), line.style.patch(paint))
    }
    result
}
pub fn render_theme_preview(
    colors: &JsonMap,
    width: usize,
    configuration: Option<&JsonMap>,
    paint_background: bool,
) -> String {
    let fallback: JsonMap;
    let conf = match configuration {
        Some(c) => c,
        None => {
            fallback = [
                "tools",
                "styles",
                "symbols",
                "syntax",
                "diff_colors",
                "spacing",
            ]
            .into_iter()
            .map(|key| (key.to_owned(), ui_for_render().get(key, Value::Null)))
            .collect();
            &fallback
        }
    };
    let gap = 3;
    let columns = if width >= 3 * 33 + 2 * gap {
        3
    } else if width >= 2 * 26 + gap {
        2
    } else {
        1
    };
    let mut cell = (width - gap * (columns - 1)) / columns;
    if columns > 1 {
        cell = cell.min(35)
    }
    let tools = conf.get("tools").unwrap_or(&Value::Null);
    let styles = conf.get("styles").unwrap_or(&Value::Null);
    let symbols = conf.get("symbols").unwrap_or(&Value::Null);
    let diffs = conf.get("diff_colors").unwrap_or(&Value::Null);
    let spacing = conf.get("spacing").unwrap_or(&Value::Null);
    let space = |key: &str| spacing[key].as_u64().unwrap_or_default() as usize;
    let sym = |key: &str| field(symbols, key);
    let role = |name: &str| style(colors.get(name).and_then(Value::as_str).unwrap_or_default());
    let bg = |name: &str| {
        role(name)
            .fg
            .map(|c| Style::default().bg(c))
            .unwrap_or_default()
    };
    let strong = style(field(styles, "strong"));
    let secondary = style(field(styles, "secondary"));
    let prefix = tool_summary_prefix(
        sym("summary_prefix"),
        space("tool_summary_indent"),
        space("tool_summary_gap"),
    );
    let gutter = " ".repeat(visible_width(&prefix));
    let number_gap = " ".repeat(space("file_preview_line_number_gap"));
    let sep = sym("separator");
    let preview_width = |i: usize| {
        if (i + 1).is_multiple_of(columns) {
            cell.saturating_sub(space("file_preview_right_margin"))
        } else {
            cell
        }
    };
    let header = |tool: &str, arg: &str| {
        let entry = &tools[tool];
        let title = format!("{} {}", field(entry, "emoji"), field(entry, "label"));
        let paint = strong.patch(role(field(entry, "color_role")));
        let mut line = Line::from(Span::styled(title.trim().to_owned(), paint));
        if !arg.is_empty() {
            line.push_span(Span::styled("(", paint));
            line.push_span(Span::styled(
                arg.to_owned(),
                role("dim_text").remove_modifier(Modifier::BOLD),
            ));
            line.push_span(Span::styled(")", paint));
        }
        line.push_span(Span::styled(
            format!("  {}", sym("done")),
            paint.patch(role("success")),
        ));
        line.style(paint)
    };
    let summary = |s: &str, r: &str| Line::styled(format!("{prefix}{s}"), role(r));
    let numbered = |n: usize, content: Line<'static>, width: usize, paint: Style| {
        let mut row = Line::from(Span::styled(
            format!("{gutter}{n}{number_gap}"),
            role("fg_primary"),
        ));
        let available = width.saturating_sub(visible_width(&row.to_string())).max(1);
        row.spans.extend(fit(&content, available, paint).spans);
        row
    };
    let mut read = vec![
        header("read", "4 files"),
        summary(&format!("test.py{sep}lines 1-3 of 8"), "info"),
    ];
    for (file, n) in [("apps.py", 9), ("main.py", 7), ("util.py", 6)] {
        read.push(Line::styled(
            format!("{gutter}{file}{sep}lines 1-3 of {n}"),
            role("info"),
        ));
    }
    let mut grep = vec![header("grep", "value"), summary("2 matches:", "info")];
    for s in ["test.py:", "  1: value = 42", "  2: value += 1"] {
        grep.push(Line::styled(format!("{gutter}{s}"), role("info")));
    }
    let mut create = vec![header("create_file", "app.py"), summary("3 lines", "info")];
    // Use the example's lexer token classes with the selected theme's styles.
    let tokens = &conf.get("syntax").unwrap_or(&Value::Null)["tokens"];
    let highlighted = |sample: &[(&str, &str)]| {
        Line::from(
            sample
                .iter()
                .map(|(text, t)| {
                    let paint = t
                        .match_indices('.')
                        .map(|(i, _)| &t[..i])
                        .chain(std::iter::once(*t))
                        .filter_map(|name| tokens[name].as_str())
                        .fold(Style::default(), |acc, def| acc.patch(style(def)));
                    Span::styled((*text).to_owned(), role("fg_primary").patch(paint))
                })
                .collect::<Vec<_>>(),
        )
        .style(role("fg_primary"))
    };
    for (index, sample) in [
        &[
            ("def", "Token.Keyword"),
            (" ", "Token.Text.Whitespace"),
            ("greet", "Token.Name.Function"),
            ("():", "Token.Punctuation"),
        ][..],
        &[
            ("    ", "Token.Text"),
            ("return", "Token.Keyword"),
            (" ", "Token.Text"),
            ("\"hello\"", "Token.Literal.String.Double"),
        ][..],
        &[("greet", "Token.Name"), ("()", "Token.Punctuation")][..],
    ]
    .into_iter()
    .enumerate()
    {
        create.push(numbered(
            index + 1,
            highlighted(sample),
            preview_width(2),
            bg("bg_thinking"),
        ));
    }
    let mut patch = vec![header("patch_file", "test.py"), summary("~2", "warning")];
    for (n, key, text, name) in [
        (1, "prefix_delete", "old = True", "del"),
        (2, "prefix_delete", "count = 1", "del"),
        (1, "prefix_add", "new = True", "add"),
        (2, "prefix_add", "count = 2", "add"),
    ] {
        let paint = role(&format!("diff_{name}_fg")).patch(bg(&format!("diff_{name}_bg")));
        patch.push(numbered(
            n,
            Line::raw(format!("{}{text}", field(diffs, key))),
            preview_width(3),
            paint,
        ));
    }
    let mut shell = vec![header("shell", "ls")];
    for (i, file) in ["app.py", "test.py", "config.toml", "README.md", "tests/"]
        .into_iter()
        .enumerate()
    {
        let lead = if i == 0 { &prefix } else { &gutter };
        shell.push(Line::styled(format!("{lead}{file}"), role("fg_primary")));
    }
    let mut thoughts = vec![];
    let emoji = format!("{} ", sym("thinking_emoji"));
    for (i, s) in [
        "Inspect the input",
        "Find the handler",
        "Check return values",
        "Update the code",
        "Run focused tests",
        "Review the changes",
    ]
    .into_iter()
    .enumerate()
    {
        let lead = if i == 0 {
            emoji.clone()
        } else {
            " ".repeat(visible_width(&emoji))
        };
        let end = " ".repeat(cell.saturating_sub(visible_width(&lead) + visible_width(s)));
        thoughts.push(
            Line::from(vec![
                Span::styled(lead, role("dim_text")),
                Span::styled(
                    format!("{s}{end}"),
                    style(field(styles, "thought"))
                        .patch(role("dim_text"))
                        .patch(bg("bg_thinking")),
                ),
            ])
            .style(role("dim_text")),
        );
    }
    let mut working = vec![Line::from(vec![
        Span::styled("Working", strong.patch(role("accent"))),
        Span::styled(" (model) 3s", secondary.remove_modifier(Modifier::BOLD)),
    ])
    .style(strong.patch(role("accent")))];
    for (key, label, requests, calls) in [
        ("summary_branch", "main", 2, 3),
        ("summary_last", "subagents", 1, 2),
    ] {
        let row = format!(
            "{label} {requests} {}{sep}{calls} {}{sep}{}0 {}64 {}8",
            sym("requests"),
            sym("calls"),
            sym("cache_tokens"),
            sym("input_tokens"),
            sym("output_tokens")
        );
        working.push(
            Line::from(vec![
                Span::styled(
                    sym(key).trim_start_matches(' ').to_owned(),
                    role("dim_text"),
                ),
                Span::styled(row, role("fg_primary")),
            ])
            .style(role("dim_text")),
        );
    }
    let indent = " ".repeat(space("plan_indent"));
    let plan = vec![
        Line::from(vec![
            Span::styled(
                format!("{} Plan [1/3]", field(&tools["plan"], "emoji")),
                strong.patch(role("info")),
            ),
            Span::styled("  Ctrl+O", secondary.remove_modifier(Modifier::BOLD)),
        ])
        .style(strong.patch(role("info"))),
        Line::styled(
            format!("{indent}1. {} Read", sym("plan_done")),
            role("success"),
        ),
        Line::styled(
            format!("{indent}2. {} Update", sym("plan_active")),
            strong.patch(role("info")),
        ),
        Line::styled(
            format!("{indent}3. {} Test", sym("plan_pending")),
            secondary,
        ),
    ];
    let samples = [read, grep, create, patch, shell, thoughts, plan, working];
    let middle = if columns == 3 {
        samples[1]
            .iter()
            .chain(samples[4].iter())
            .map(|line| visible_width(&line.to_string()))
            .max()
            .unwrap_or_default()
            .min(cell)
    } else {
        cell
    };
    let mut lines = Lines::new();
    for (band, row) in samples.chunks(columns).enumerate() {
        if band > 0 {
            lines.push(Line::default())
        }
        let height = row.iter().map(Vec::len).max().unwrap_or_default();
        for i in 0..height {
            let mut rendered = Line::default();
            for (column, group) in row.iter().enumerate() {
                if column > 0 {
                    rendered.push_span(Span::raw(" ".repeat(gap)))
                }
                let size = if column == 1 && row.len() == 3 {
                    middle
                } else {
                    cell
                };
                let content = group.get(i).cloned().unwrap_or_default();
                rendered
                    .spans
                    .extend(fit(&content, size, Style::default()).spans);
            }
            lines.push(rendered)
        }
    }
    if paint_background {
        let paint = role("fg_primary").patch(bg("bg_output"));
        for line in &mut lines {
            // Apply the preview palette to its grid, not the unused
            // terminal columns or the blank separator bands.
            if !line.spans.is_empty() {
                line.style = paint;
            }
        }
    }
    if std::env::var_os("NO_COLOR").is_some_and(|flag| !flag.is_empty()) {
        for line in &mut lines {
            line.style = line.style.fg(Color::Reset).bg(Color::Reset);
            for span in &mut line.spans {
                span.style = span.style.fg(Color::Reset).bg(Color::Reset);
            }
        }
    }
    let rendered = RichBridge::default().preformatted_ansi(&lines);
    format!("{rendered}\n")
}
