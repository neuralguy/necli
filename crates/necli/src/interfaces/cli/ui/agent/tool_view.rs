//! Compact transcript blocks and side-by-side diffs. Model arguments remain unmodified.
pub use super::plan_view::{print_block, print_static, render_store_for_output, show_plan_update};
use super::{
    super::{
        configuration::legacy_read::{is_block_full_for_render, ui_for_render},
        formatting::{escape_md_underscores, format_tokens, latex_to_unicode},
        syntax::{highlight_lines, EXT_LEXER_MAP},
        text_layout::visible_width,
        text_styles::styled_count_text,
        transcript_links::{LocalFileLink, TranscriptLink},
    },
    markdown::{inline_md, is_markdown_block, ResponseMarkdown},
    projection::CliAgentProjection,
    projection_context::get_cli_projection,
    renderer_primitives::{
        configured_summary_prefix, create_background_row, limit_tool_output, push_styled,
        render_rows, wrap_styled_text, HiddenLines, Lines, ToolRow,
    },
    stream_blocks::Output,
    tool_read_model::{prepare_display_args, relative_display_path},
    tool_renderer::{
        compact_summary_line, compact_title_text, format_elapsed, format_tool_tokens, tasks_preview,
    },
    working_view::{cfg, limit, strong, style, tr, tr_args},
};
use crate::{
    application::workspace_context::get_working_dir,
    core::{
        model_mapper::{value_text, truthy},
        models::{
            primitives::JsonMap,
            tools::{ToolCall, ToolResult},
        },
        ports::tokens::TokenCounter,
    },
};
use ratatui::{
    style::{Color, Modifier, Style},
    text::{Line, Span},
};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    sync::{Arc, LazyLock},
};

pub struct _RenderTokenCounter(pub Option<Arc<dyn TokenCounter>>);
impl TokenCounter for _RenderTokenCounter {
    fn count(&self, text: &str, model: &str) -> i64 {
        self.0.as_ref().map_or_else(
            || text.chars().count().div_ceil(4) as i64,
            |c| c.count(text, model),
        )
    }
}
pub fn _render_dependencies(projection: &CliAgentProjection) -> _RenderTokenCounter {
    _RenderTokenCounter(
        projection
            .context
            .as_ref()
            .and_then(|ctx| ctx.try_lock().and_then(|c| c.token_counter.clone())),
    )
}
pub fn set_replay_active(active: bool) {
    if let Some(p) = get_cli_projection() {
        p.lock().replay_active = active;
    }
}
pub fn set_static_capture(target: Option<Output>) {
    if let Some(p) = get_cli_projection() {
        p.lock().static_capture = target;
    }
}
pub fn get_static_capture() -> Option<Output> {
    get_cli_projection().and_then(|p| p.try_lock().and_then(|s| s.static_capture.clone()))
}
pub fn set_expanded_preview(active: bool) {
    if let Some(p) = get_cli_projection() {
        p.lock().expanded_preview = active;
    }
}
pub fn is_expanded_preview() -> bool {
    get_cli_projection().is_some_and(|p| p.try_lock().is_some_and(|s| s.expanded_preview))
}
pub fn is_block_expanded(name: &str) -> bool {
    is_block_full_for_render(name, !is_expanded_preview())
}
pub fn compact_head_lines() -> usize {
    limit("limits.compact_head_lines", 5)
}
pub fn compact_tail_lines() -> usize {
    limit("limits.compact_tail_lines", 5)
}
pub fn spinner_frames() -> Vec<String> {
    ui_for_render()
        .get("spinner.frames", json!([]))
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}
fn _resolve_color(entry: &JsonMap) -> Style {
    let direct = entry
        .get("color")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty());
    if let Some(color) = direct.and_then(|s| s.parse::<Color>().ok()) {
        return Style::default().fg(color);
    }
    style(
        entry
            .get("color_role")
            .and_then(Value::as_str)
            .unwrap_or("accent"),
    )
}
fn display_entry(entry: &JsonMap) -> (String, Style) {
    let arg = |k: &str| entry.get(k).and_then(Value::as_str).unwrap_or("");
    (
        format!("{} {}", arg("emoji"), arg("label")).trim().into(),
        _resolve_color(entry),
    )
}
pub fn _tool_display_entry(name: &str) -> Option<(String, Style)> {
    if !ui_for_render()
        .get(&format!("tools.{name}"), Value::Null)
        .is_object()
    {
        return None;
    }
    Some(display_entry(&ui_for_render().tool(name, "").ok()?))
}
pub fn _mcp_display_for(name: &str) -> Option<(String, Style)> {
    let (server, tool) = name.strip_prefix("mcp__")?.split_once("__")?;
    Some(display_entry(
        &ui_for_render().mcp_display(server, tool).ok()?,
    ))
}
pub fn tool_display(name: &str) -> (String, Style) {
    _tool_display_entry(name)
        .or_else(|| _mcp_display_for(name))
        .or_else(|| {
            ui_for_render()
                .tool(name, "")
                .ok()
                .map(|v| display_entry(&v))
        })
        .unwrap_or_else(|| (name.to_owned(), style("accent")))
}
pub fn _w() -> usize {
    limit("limits.max_width", 160).min(crossterm::terminal::size().map_or(80, |s| s.0 as usize))
}
fn live_tool_width(name: &str) -> usize {
    match name {
        // File rows span the transcript. Both diff columns share that
        // width; the file renderer still applies its right margin.
        "create_file" | "patch_file" => usize::from(super::super::terminal::term_size().0.max(1)),
        _ => _w(),
    }
}
pub fn _render_summary_prefix() -> String {
    configured_summary_prefix(limit("spacing.tool_summary_gap", 1))
}
fn _preview_limit(expanded: bool) -> Option<usize> {
    (!expanded).then(|| limit("limits.compact_preview_lines", 10))
}
fn workdir() -> String {
    get_working_dir().to_string_lossy().into_owned()
}
fn field<'a>(obj: &'a JsonMap, key: &str) -> &'a str {
    obj.get(key).and_then(Value::as_str).unwrap_or("")
}
fn lexer(path: &str) -> &'static str {
    path.rsplit_once('.')
        .and_then(|(_, e)| EXT_LEXER_MAP.get(e.to_lowercase().as_str()))
        .copied()
        .unwrap_or("text")
}
fn colored(lines: &[String], language: &str, prefix: &str, suffix: &str) -> Lines {
    highlight_lines(lines, language, prefix, suffix)
        .unwrap_or_else(|_| lines.iter().cloned().map(Line::raw).collect())
}
fn ansi_row(s: &str) -> Line<'static> {
    ansi_row_with(s, Style::default()).0
}
/// Decode terminal styling but never execute arbitrary control sequences.
pub(crate) fn ansi_rows_for_panel(text: &str) -> Lines {
    let mut current = Style::default();
    text.lines()
        .map(|s| {
            let (row, end) = ansi_row_with(s, current);
            current = end;
            row
        })
        .collect()
}
fn ansi_row_with(s: &str, mut paint: Style) -> (Line<'static>, Style) {
    // Interpret SGR only. Discard cursor movement, OSC and other controls.
    static ANSI: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"\x1b(?:\[([0-9;]*)([ -/]*[@-~])|\][^\x07\x1b]*(?:\x07|\x1b\\)|.)").unwrap()
    });
    let mut row = Line::default();
    let mut pos = 0;
    let append = |out: &mut Line<'static>, text: &str, style| {
        let safe = text
            .chars()
            .filter(|c| !c.is_control() || *c == '\t')
            .collect::<String>();
        if !safe.is_empty() {
            push_styled(out, &safe, style)
        }
    };
    for m in ANSI.captures_iter(s) {
        let hit = m.get(0).unwrap();
        append(&mut row, &s[pos..hit.start()], paint);
        pos = hit.end();
        if m.get(2).is_none_or(|k| k.as_str() != "m") {
            continue;
        }
        let mut codes = m[1].split(';').map(|n| n.parse::<u8>().unwrap_or(0));
        while let Some(code) = codes.next() {
            match code {
                0 => paint = Style::default(),
                1 => paint = paint.add_modifier(Modifier::BOLD),
                2 => paint = paint.add_modifier(Modifier::DIM),
                3 => paint = paint.add_modifier(Modifier::ITALIC),
                4 => paint = paint.add_modifier(Modifier::UNDERLINED),
                7 => paint = paint.add_modifier(Modifier::REVERSED),
                9 => paint = paint.add_modifier(Modifier::CROSSED_OUT),
                22 => paint = paint.remove_modifier(Modifier::BOLD | Modifier::DIM),
                23 => paint = paint.remove_modifier(Modifier::ITALIC),
                24 => paint = paint.remove_modifier(Modifier::UNDERLINED),
                27 => paint = paint.remove_modifier(Modifier::REVERSED),
                29 => paint = paint.remove_modifier(Modifier::CROSSED_OUT),
                30..=37 | 90..=97 => {
                    paint = paint.fg(Color::Indexed(if code < 90 {
                        code - 30
                    } else {
                        code - 82
                    }))
                }
                40..=47 | 100..=107 => {
                    paint = paint.bg(Color::Indexed(if code < 100 {
                        code - 40
                    } else {
                        code - 92
                    }))
                }
                39 => paint.fg = None,
                49 => paint.bg = None,
                38 | 48 => {
                    let color = match codes.next() {
                        Some(5) => codes.next().map(Color::Indexed),
                        Some(2) => codes
                            .next()
                            .zip(codes.next())
                            .zip(codes.next())
                            .map(|((r, g), b)| Color::Rgb(r, g, b)),
                        _ => None,
                    };
                    if code == 38 {
                        paint.fg = color
                    } else {
                        paint.bg = color
                    }
                }
                _ => {}
            }
        }
    }
    append(&mut row, &s[pos..], paint);
    (row, paint)
}
pub fn _compact_preview_content(
    name: &str,
    args: &JsonMap,
    result: Option<&ToolResult>,
    expanded_preview: bool,
    width: usize,
) -> Option<Vec<ToolRow>> {
    let expanded = is_block_full_for_render(name, !expanded_preview);
    if name == "subagent" {
        let phases = args
            .get("phases")
            .and_then(Value::as_array)
            .filter(|v| !v.is_empty())?;
        let mut rows = vec![];
        for (i, phase) in phases.iter().enumerate() {
            let tasks = phase
                .get("tasks")
                .and_then(Value::as_array)
                .map(Vec::as_slice)
                .unwrap_or_default();
            let count = |role: &str| tasks.iter().filter(|task| task["role"] == role).count();
            let scout = count("scout");
            let verify = count("verify");
            let implement = tasks.len() - scout - verify;
            let branch = if i + 1 == phases.len() { "└" } else { "├" };
            let label = phase
                .get("name")
                .and_then(Value::as_str)
                .map(|s| s.trim().to_owned())
                .unwrap_or_else(|| format!("Phase {}", i + 1));
            let mut parts = vec![format!("  {branch} {label}")];
            for (n, symbol) in [(scout, "⌕"), (implement, "⚒"), (verify, "✓")] {
                if n > 0 {
                    parts.push(format!("{n}{symbol}"))
                }
            }
            rows.push(ToolRow::Line(Line::styled(
                parts.join(&cfg("symbols.separator")),
                style("dim_text"),
            )));
        }
        return Some(rows);
    }
    if name == "patch_file" {
        let result = result?;
        if result.output.contains("No changes in") {
            return None;
        }
        if result.patch_changes.as_ref().is_some_and(|v| !v.is_empty()) {
            return Some(_compact_patch_preview(
                args,
                result,
                expanded_preview,
                width,
            ));
        }
    }
    let prefix = _render_summary_prefix();
    let indent = " ".repeat(visible_width(&prefix));
    if name == "create_file" {
        let content = args.get("content").and_then(Value::as_str)?;
        let lines = content
            .split_terminator('\n')
            .map(str::to_owned)
            .collect::<Vec<_>>();
        let n = lines.len();
        if n == 0 {
            return None;
        }
        let mut rows = vec![ToolRow::Line(Line::styled(
            format!("{prefix}{}", tr_args("compact.lines_n", json!({"n":n}))),
            style("info"),
        ))];
        let shown = if expanded {
            n
        } else {
            _preview_limit(expanded_preview).unwrap_or(n).min(n)
        };
        let digits = n.to_string().len();
        let gap = limit("spacing.file_preview_line_number_gap", 1);
        let text_width = width
            .saturating_sub(
                limit("spacing.file_preview_right_margin", 1) + indent.len() + digits + gap,
            )
            .max(1);
        for (index, line) in colored(&lines, lexer(field(args, "path")), "", "")
            .into_iter()
            .take(shown)
            .enumerate()
        {
            let number = format!("{indent}{:>digits$}{}", index + 1, " ".repeat(gap));
            for (j, part) in wrap_styled_text(&line, text_width).iter().enumerate() {
                let gutter = if j == 0 {
                    Line::styled(number.clone(), style("fg_primary"))
                } else {
                    Line::raw(" ".repeat(number.len()))
                };
                rows.push(create_background_row(gutter, part, text_width, false).into())
            }
        }
        if n > shown {
            rows.push(ToolRow::Hidden(HiddenLines { count: n - shown }))
        }
        return Some(rows);
    }
    let result = result?;
    match name {
        // The compression input is private session context. Only present
        // the tool's public result, even when its full block is enabled.
        "compress_history" if expanded && result.status == "ok" => Some(
            result
                .output
                .trim()
                .lines()
                .enumerate()
                .map(|(index, text)| {
                    let gutter = if index == 0 { &prefix } else { &indent };
                    Line::styled(format!("{gutter}{text}"), style("info")).into()
                })
                .collect(),
        ),
        "tasks" if result.status == "ok" => Some(
            tasks_preview(result, expanded)
                .into_iter()
                .map(Into::into)
                .collect(),
        ),
        "shell" => {
            let text = result.output.trim_end_matches('\n');
            if text.is_empty() {
                return None;
            }
            let lines = text.split('\n').collect::<Vec<_>>();
            let n = lines.len();
            let shown = if expanded {
                n
            } else {
                limit("limits.compact_preview_lines_shell", 8).min(n)
            };
            let offset = if result.status == "ok" { 0 } else { n - shown };
            let mut out = vec![];
            if offset > 0 {
                out.push(ToolRow::Hidden(HiddenLines { count: offset }))
            }
            for (i, text) in lines.iter().skip(offset).take(shown).enumerate() {
                let mut line = Line::styled(
                    if i + offset == 0 {
                        prefix.clone()
                    } else {
                        indent.clone()
                    },
                    style("fg_primary"),
                );
                line.spans.extend(ansi_row(text).spans);
                out.push(line.into())
            }
            if offset == 0 && shown < n {
                out.push(ToolRow::Hidden(HiddenLines { count: n - shown }))
            }
            Some(out)
        }
        "web_search" if result.status == "ok" => {
            let mut queries = args
                .get("queries")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .map(|q| value_text(q).trim().to_owned())
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>();
            if queries.is_empty() {
                static QUERY: LazyLock<Regex> =
                    LazyLock::new(|| Regex::new(r"(?m)^\[Query \d+: (.*)\]$").unwrap());
                queries = QUERY
                    .captures_iter(&result.output)
                    .map(|m| m[1].to_owned())
                    .collect()
            }
            if queries.len() < 2 {
                return None;
            }
            if !expanded {
                return Some(vec![styled_count_text(
                    &tr_args("compact.queries_n", json!({"n":queries.len()})),
                    queries.len() as i64,
                    &prefix,
                    style("dim_text"),
                    Some(strong("info")),
                )
                .into()]);
            }
            Some(
                queries
                    .iter()
                    .enumerate()
                    .map(|(i, q)| {
                        Line::styled(
                            format!("{}{q}", if i == 0 { &prefix } else { &indent }),
                            style("info"),
                        )
                        .into()
                    })
                    .collect(),
            )
        }
        "read" => _compact_read_preview(result, args, expanded),
        _ => None,
    }
}
pub fn _compact_read_preview(
    result: &ToolResult,
    args: &JsonMap,
    expanded: bool,
) -> Option<Vec<ToolRow>> {
    if !expanded
        || result.data.get("line_count").is_some_and(|v| !v.is_null())
        || result.output.trim().is_empty()
    {
        return None;
    }
    let prefix = _render_summary_prefix();
    let indent = " ".repeat(visible_width(&prefix));
    let root = workdir();
    // Only the compact title gets Rich's resolved file-link decoration.
    // Summary paths inherit the line (info for a single read, plain for
    // a scan group); the prefix and suffix each set their own color.
    let linked = |path: &str| Span::raw(relative_display_path(path, &root));
    let path = field(args, "path");
    if !path.is_empty() && !args.get("_combined_read_count").is_some_and(truthy) {
        let mut line = Line::styled(prefix, style("info"));
        line.push_span(linked(path));
        return Some(vec![line.into()]);
    }
    let mut rows = vec![];
    for info in result
        .output
        .lines()
        .map(str::trim)
        .filter_map(|s| s.strip_prefix('[')?.strip_suffix(']'))
        .filter(|s| s.contains('·') || s.contains("directory"))
    {
        let (path, suffix) = info
            .rsplit_once('·')
            .map_or((info, ""), |(a, b)| (a.trim(), b.trim()));
        let mut line = Line::from(Span::styled(
            if rows.is_empty() {
                prefix.clone()
            } else {
                indent.clone()
            },
            style("info"),
        ));
        if !path.is_empty() {
            line.push_span(linked(path))
        }
        if !suffix.is_empty() {
            line.push_span(Span::styled(
                format!("{}{suffix}", cfg("symbols.separator")),
                style("info"),
            ))
        }
        rows.push(line.into())
    }
    (!rows.is_empty()).then_some(rows)
}

pub fn _patch_line_tokens(line: &str) -> Vec<String> {
    let mut tokens = vec![];
    let mut word = String::new();
    for c in line.chars() {
        if c.is_alphanumeric() || c == '_' {
            word.push(c);
            continue;
        }
        if !word.is_empty() {
            tokens.push(std::mem::take(&mut word))
        }
        tokens.push(c.to_string());
    }
    if !word.is_empty() {
        tokens.push(word)
    }
    tokens
}

/// Match longest contiguous token blocks, preferring the earliest offsets in
/// the old and then the new line, as SequenceMatcher(autojunk=False) does.
fn matching_tokens(old: &[String], new: &[String]) -> (Vec<bool>, Vec<bool>) {
    let mut positions: HashMap<&str, Vec<usize>> = HashMap::new();
    for (j, t) in new.iter().enumerate() {
        positions.entry(t).or_default().push(j)
    }
    let mut oa = vec![false; old.len()];
    let mut nb = vec![false; new.len()];
    let mut ranges = vec![(0usize, old.len(), 0usize, new.len())];
    while let Some((a, b, c, d)) = ranges.pop() {
        let mut last = HashMap::<usize, usize>::new();
        let (mut oi, mut nj, mut length) = (a, c, 0usize);
        for (i, t) in old.iter().enumerate().take(b).skip(a) {
            let mut next = HashMap::new();
            if let Some(js) = positions.get(t.as_str()) {
                for j in js
                    .iter()
                    .copied()
                    .skip_while(|j| *j < c)
                    .take_while(|j| *j < d)
                {
                    let k = last.get(&j).copied().unwrap_or(0) + 1;
                    next.insert(j + 1, k);
                    if k > length {
                        oi = i + 1 - k;
                        nj = j + 1 - k;
                        length = k
                    }
                }
            }
            last = next;
        }
        if length == 0 {
            continue;
        }
        oa[oi..oi + length].fill(true);
        nb[nj..nj + length].fill(true);
        if oi > a && nj > c {
            ranges.push((a, oi, c, nj))
        }
        if oi + length < b && nj + length < d {
            ranges.push((oi + length, b, nj + length, d))
        }
    }
    (oa, nb)
}
pub fn _underline_patch_edits(old: &mut Line<'static>, new: &mut Line<'static>) {
    let left = _patch_line_tokens(&old.to_string());
    let right = _patch_line_tokens(&new.to_string());
    let (a, b) = matching_tokens(&left, &right);
    for (line, tokens, mask) in [(old, left, a), (new, right, b)] {
        let mut marked = Line::default();
        let mut flags = tokens
            .iter()
            .zip(mask)
            .flat_map(|(t, same)| std::iter::repeat_n(!same, t.chars().count()));
        for span in &line.spans {
            for c in span.content.chars() {
                let mut paint = line.style.patch(span.style);
                if flags.next().unwrap_or_default() {
                    paint = paint.add_modifier(Modifier::UNDERLINED)
                }
                push_styled(&mut marked, c.encode_utf8(&mut [0; 4]), paint);
            }
        }
        *line = marked
    }
}

struct Hunk {
    index: i64,
    failed: bool,
    connected: bool,
    old: usize,
    new: usize,
    before: [usize; 2],
    after: [usize; 2],
    lines: [Vec<String>; 4],
    prefix: [String; 2],
    suffix: [String; 2],
}
impl Hunk {
    fn from_change(change: &JsonMap) -> Self {
        let index = |k: &str| {
            change
                .get(k)
                .and_then(|n| n.as_i64().or_else(|| n.as_str()?.parse().ok()))
        };
        let start = |key: &str| index(key).unwrap_or(1).max(1) as usize;
        let lines = |key: &str| {
            change
                .get(key)
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .map(value_text)
                .collect::<Vec<_>>()
        };
        Self {
            index: index("patch_index").unwrap_or(0),
            failed: change.get("failed").is_some_and(truthy),
            connected: false,
            old: start("old_start"),
            new: index("new_start").map_or_else(|| start("old_start"), |v| v.max(1) as usize),
            before: [start("before_start"), start("before_new_start")],
            after: [start("after_old_start"), start("after_new_start")],
            lines: [
                lines("before_lines"),
                lines("old_lines"),
                lines("new_lines"),
                lines("after_lines"),
            ],
            prefix: [
                field(change, "old_prefix").into(),
                field(change, "new_prefix").into(),
            ],
            suffix: [
                field(change, "old_suffix").into(),
                field(change, "new_suffix").into(),
            ],
        }
    }
    fn connect(&mut self, prior: &Hunk) {
        let Some(overlap) = (prior.after[1] + prior.lines[3].len()).checked_sub(self.before[1])
        else {
            return;
        };
        if prior.index != self.index || prior.failed || self.failed {
            return;
        }
        self.connected = true;
        let n = overlap.min(self.lines[0].len());
        let prefix = self.lines[0]
            .drain(..n)
            .map(|s| format!("{s}\n"))
            .collect::<String>();
        for i in 0..2 {
            self.before[i] += overlap;
            self.prefix[i].push_str(&prefix)
        }
    }
    fn highest_line(&self) -> usize {
        [
            (self.old, 1),
            (self.new, 2),
            (self.before[1], 0),
            (self.after[0], 3),
            (self.after[1], 3),
        ]
        .iter()
        .map(|(start, i)| start + self.lines[*i].len().saturating_sub(1))
        .max()
        .unwrap_or(1)
    }
    fn styled(&self, side: usize, language: &str) -> [Lines; 3] {
        let code = [&self.lines[0], &self.lines[1 + side], &self.lines[3]]
            .into_iter()
            .flatten()
            .cloned()
            .collect::<Vec<_>>();
        let mut iter = colored(&code, language, &self.prefix[side], &self.suffix[side]).into_iter();
        [
            iter.by_ref().take(self.lines[0].len()).collect(),
            iter.by_ref().take(self.lines[1 + side].len()).collect(),
            iter.collect(),
        ]
    }
}
fn dedent_hunks(hunks: &mut [Hunk]) {
    let text = hunks
        .iter()
        .flat_map(|h| h.lines.iter().flatten().map(String::as_str))
        .collect::<Vec<_>>()
        .join("\n");
    let text = super::tool_read_model::dedent(&text);
    for (line, source) in hunks
        .iter_mut()
        .flat_map(|h| h.lines.iter_mut().flatten())
        .zip(text.split('\n'))
    {
        *line = source.to_owned()
    }
}

struct DiffLayout {
    width: usize,
    gutter: usize,
    digits: usize,
    gap: usize,
    signs: [String; 2],
    sign_width: [usize; 2],
    styles: [Style; 2],
    fills: [Style; 2],
    separator: String,
    side: bool,
    cell_width: [usize; 2],
    marker: String,
    underline: bool,
}
impl DiffLayout {
    fn new(width: usize, summary: &str, hunks: &[Hunk]) -> Self {
        use crate::core::ports::frontend_settings::DEFAULT_DIFF_MODE;
        let mode = ui_for_render().get("diff.mode", DEFAULT_DIFF_MODE.into());
        let side =
            mode == "side_by_side" && width >= limit("limits.patch_side_by_side_min_width", 72);
        let max = hunks.iter().map(Hunk::highest_line).max().unwrap_or(1);
        let digits = max.to_string().len();
        let gutter = visible_width(summary);
        let gap = limit("spacing.file_preview_line_number_gap", 1);
        let width = width.saturating_sub(limit("spacing.file_preview_right_margin", 1));
        let signs = [
            cfg("diff_colors.prefix_delete"),
            cfg("diff_colors.prefix_add"),
        ];
        let sign_width = [visible_width(&signs[0]), visible_width(&signs[1])];
        let separator = cfg("symbols.diff_separator");
        let fixed =
            gutter + 2 * (digits + gap) + sign_width[0] + sign_width[1] + visible_width(&separator);
        let room = width.saturating_sub(fixed).max(2);
        let cell_width = [room / 2, room - room / 2];
        let marker = cfg(if mode == "side_by_side" {
            "symbols.ellipsis"
        } else {
            "symbols.patch_hunk_separator"
        });
        let column = if side {
            (gutter + digits + gap + sign_width[0] + cell_width[0] + visible_width(&separator) / 2)
                .saturating_sub(visible_width(&marker) / 2)
        } else {
            gutter + digits + gap + sign_width[1]
        };
        let marker = format!("{}{marker}", " ".repeat(column));
        let fills = ["diff_del_bg", "diff_add_bg"]
            .map(|role| Style::default().bg(style(role).fg.unwrap_or(Color::Reset)));
        let styles = [
            strong("diff_del_fg").patch(fills[0]),
            strong("diff_add_fg").patch(fills[1]),
        ];
        let underline = ui_for_render()
            .get("diff.underline", Value::Bool(true))
            .as_bool()
            .unwrap_or(true);
        Self {
            width,
            gutter,
            digits,
            gap,
            signs,
            sign_width,
            styles,
            fills,
            separator,
            side,
            cell_width,
            marker,
            underline,
        }
    }
    fn number(&self, side: usize, n: usize) -> String {
        let gap = self.gap;
        let gutter = if !self.side || side == 0 {
            self.gutter
        } else {
            0
        };
        let digits = self.digits;
        format!("{}{:>digits$}{}", " ".repeat(gutter), n, " ".repeat(gap))
    }
    fn cell(&self, side: usize, entry: Option<(usize, &Line<'static>)>, unchanged: bool) -> Lines {
        let Some((n, body)) = entry else {
            return vec![];
        };
        let number = self.number(side, n);
        let sign_width = self.sign_width[side];
        let width = if self.side {
            self.cell_width[side]
        } else {
            self.width.saturating_sub(number.len() + sign_width).max(1)
        };
        let fill = if unchanged {
            Style::default()
        } else {
            self.fills[side]
        };
        let mut rows = vec![];
        for (i, mut part) in wrap_styled_text(body, width).into_iter().enumerate() {
            let mut row = Line::default();
            row.push_span(Span::styled(
                if i == 0 {
                    number.clone()
                } else {
                    " ".repeat(number.len())
                },
                style("fg_primary"),
            ));
            if i == 0 && !unchanged {
                row.push_span(Span::styled(self.signs[side].clone(), self.styles[side]))
            } else {
                row.push_span(Span::styled(" ".repeat(sign_width), fill))
            }
            let missing = width.saturating_sub(visible_width(&part.to_string()));
            for span in &mut part.spans {
                span.style = span.style.patch(fill)
            }
            row.spans.extend(part.spans);
            if missing > 0 && (self.side || !unchanged) {
                row.push_span(Span::styled(" ".repeat(missing), fill))
            }
            rows.push(row)
        }
        rows
    }
    fn pair(
        &self,
        old: Option<(usize, &Line<'static>)>,
        new: Option<(usize, &Line<'static>)>,
        unchanged: bool,
    ) -> Lines {
        if !self.side {
            return self.cell(1, new, unchanged);
        }
        let mut cells = [self.cell(0, old, unchanged), self.cell(1, new, unchanged)];
        let count = cells[0].len().max(cells[1].len());
        for (side, rows) in cells.iter_mut().enumerate() {
            let width = self.number(side, 1).len() + self.sign_width[side] + self.cell_width[side];
            rows.resize_with(count, || Line::raw(" ".repeat(width)));
        }
        let [left, right] = cells;
        left.into_iter()
            .zip(right)
            .map(|(mut a, b)| {
                a.push_span(Span::styled(self.separator.clone(), style("secondary")));
                a.spans.extend(b.spans);
                a
            })
            .collect()
    }
}
pub fn _compact_patch_preview(
    args: &JsonMap,
    result: &ToolResult,
    expanded_preview: bool,
    width: usize,
) -> Vec<ToolRow> {
    compact_patch_preview_with(
        args,
        result,
        expanded_preview,
        width,
        _underline_patch_edits,
    )
}
pub fn compact_patch_preview_with(
    args: &JsonMap,
    result: &ToolResult,
    expanded_preview: bool,
    width: usize,
    mut compare: impl FnMut(&mut Line<'static>, &mut Line<'static>),
) -> Vec<ToolRow> {
    let mut out = vec![];
    let summary = _render_summary_prefix();
    let parts = [
        ("+", "added_lines"),
        ("-", "removed_lines"),
        ("~", "changed_lines"),
    ]
    .into_iter()
    .filter_map(|(sign, key)| {
        result
            .data
            .get(key)
            .filter(|v| truthy(v))
            .map(|v| format!("{sign}{}", value_text(v)))
    })
    .collect::<Vec<_>>();
    let language = lexer(field(args, "path"));
    let mut hunks = Vec::<Hunk>::new();
    let mut start = 0;
    for change in result.patch_changes.iter().flatten() {
        let mut h = Hunk::from_change(change);
        if let Some(last) = hunks.last() {
            h.connect(last)
        }
        if !h.connected {
            dedent_hunks(&mut hunks[start..]);
            start = hunks.len()
        }
        hunks.push(h)
    }
    dedent_hunks(&mut hunks[start..]);
    let expanded = is_block_full_for_render("patch_file", !expanded_preview);
    let mut chars = if expanded {
        usize::MAX
    } else {
        limit("limits.compact_preview_chars", 1600)
    };
    let emit = |out: &mut Vec<ToolRow>, chars: &mut usize, rows: Lines| {
        for row in rows {
            *chars = chars.saturating_sub(row.to_string().chars().count());
            out.push(row.into())
        }
    };
    if !parts.is_empty() {
        emit(
            &mut out,
            &mut chars,
            vec![Line::styled(
                format!("{summary}{}", parts.join(" ")),
                style("warning"),
            )],
        )
    }
    if hunks.is_empty() {
        return out;
    }
    let total: usize = hunks
        .iter()
        .filter(|h| !h.failed)
        .map(|h| h.lines[1].len() + h.lines[2].len())
        .sum();
    let mut remaining = if expanded {
        total
    } else {
        _preview_limit(expanded_preview).unwrap_or(total)
    };
    let mut shown = 0;
    let mut rendered = 0;
    let layout = DiffLayout::new(width, &summary, &hunks);
    let offset = layout.gutter + layout.digits + layout.gap + layout.signs[0].chars().count();
    for h in hunks {
        if remaining == 0 && !h.failed {
            continue;
        }
        if rendered > 0 && !h.connected {
            emit(
                &mut out,
                &mut chars,
                vec![Line::styled(layout.marker.clone(), style("dim_text"))],
            )
        }
        rendered += 1;
        if h.failed {
            emit(
                &mut out,
                &mut chars,
                vec![Line::styled(
                    format!(
                        "{}{}",
                        " ".repeat(layout.gutter),
                        tr_args("patch.find_not_found", json!({"index":h.index}))
                    ),
                    style("error"),
                )],
            );
            continue;
        }
        let [before_old, mut old, after_old] = h.styled(0, language);
        let [before_new, mut new, after_new] = h.styled(1, language);
        let context = |out: &mut Vec<ToolRow>,
                       chars: &mut usize,
                       starts: [usize; 2],
                       left: Lines,
                       right: Lines| {
            for (i, (a, b)) in left.iter().zip(right.iter()).enumerate() {
                emit(
                    out,
                    chars,
                    layout.pair(Some((starts[0] + i, a)), Some((starts[1] + i, b)), true),
                )
            }
        };
        context(&mut out, &mut chars, h.before, before_old, before_new);
        if layout.side {
            for i in 0..old.len().max(new.len()) {
                let cost = usize::from(i < old.len()) + usize::from(i < new.len());
                if cost > remaining {
                    break;
                }
                if layout.underline && chars > offset {
                    if let Some((a, b)) = old.get_mut(i).zip(new.get_mut(i)) {
                        compare(a, b)
                    }
                }
                emit(
                    &mut out,
                    &mut chars,
                    layout.pair(
                        old.get(i).map(|v| (h.old + i, v)),
                        new.get(i).map(|v| (h.new + i, v)),
                        false,
                    ),
                );
                remaining -= cost;
                shown += cost
            }
        } else {
            for (i, line) in old.iter_mut().enumerate() {
                if remaining == 0 {
                    break;
                }
                if layout.underline && chars > offset {
                    if let Some(next) = new.get_mut(i) {
                        compare(line, next)
                    }
                }
                emit(
                    &mut out,
                    &mut chars,
                    layout.cell(0, Some((h.old + i, line)), false),
                );
                remaining -= 1;
                shown += 1
            }
            for (i, line) in new.iter().enumerate() {
                if remaining == 0 {
                    break;
                }
                emit(
                    &mut out,
                    &mut chars,
                    layout.cell(1, Some((h.new + i, line)), false),
                );
                remaining -= 1;
                shown += 1
            }
        }
        context(&mut out, &mut chars, h.after, after_old, after_new);
    }
    if total > shown {
        out.push(ToolRow::Hidden(HiddenLines {
            count: total - shown,
        }))
    }
    out
}

/// Build a compact panel without mutating the projection. Commands and scans
/// may also call this renderer during replay, when persistence must be skipped.
pub fn _show_tool_compact(
    projection: &CliAgentProjection,
    call: &ToolCall,
    result: Option<&ToolResult>,
    skipped: bool,
    lead: &str,
    width: usize,
) -> Lines {
    let name = call.tool_name.as_str();
    let expanded = is_block_full_for_render(name, !projection.expanded_preview);
    let args = prepare_display_args(
        &call.args,
        expanded,
        compact_head_lines(),
        compact_tail_lines(),
    );
    let root = workdir();
    let counter = _render_dependencies(projection);
    let mut status = String::new();
    let mut paint = style("success");
    if skipped {
        status = format!("{} skipped (interrupted)", cfg("symbols.stopped"));
        paint = style("warning");
    } else if let Some(result) = result {
        if result.output.starts_with("[permission denied]") {
            status = tr("tool.permission_denied");
            paint = style("warning")
        } else if result.status == "ok" {
            status = cfg("symbols.done")
        } else {
            status = cfg("symbols.error");
            paint = style("error");
            if result.exit_code != -1 {
                status.push_str(&format!(" exit {}", result.exit_code))
            }
        }
        if !status.is_empty() {
            status.push_str(&format_elapsed(result.elapsed));
            status.push_str(&format_tool_tokens(Some(call), result, &counter));
        }
    }
    let mut lines = vec![compact_title_text(
        name,
        &args,
        &root,
        tool_display(name),
        expanded,
        Some((&status, paint)),
        lead,
    )];
    let mut rows = if result.is_none_or(|r| r.status == "ok") || name == "patch_file" {
        _compact_preview_content(name, &call.args, result, projection.expanded_preview, width)
            .unwrap_or_default()
    } else {
        vec![]
    };
    if rows.is_empty() {
        let summary = compact_summary_line(name, &args, result, call.command.trim(), &root);
        if !summary.is_empty() {
            let paint = style(if result.is_some_and(|r| r.status != "ok") {
                "error"
            } else {
                "info"
            });
            let prefix = _render_summary_prefix();
            static NUMBER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\d+").unwrap());
            for text in summary.split('\n') {
                let count = text
                    .to_lowercase()
                    .contains("ctrl+o")
                    .then(|| NUMBER.find(text).and_then(|n| n.as_str().parse().ok()))
                    .flatten();
                let line = match count {
                    Some(n) => styled_count_text(text, n, &prefix, paint, Some(strong("info"))),
                    None => Line::styled(format!("{prefix}{text}"), paint),
                };
                rows.push(line.into())
            }
        }
    }
    if !expanded {
        rows = limit_tool_output(rows, limit("limits.compact_preview_chars", 1600), width)
    }
    lines.extend(render_rows(rows));
    lines
}

/// Only the verified native result supplies the destination. The existing
/// title spans supply a range to decorate, never a path to open.
pub(crate) fn tool_title_link(
    projection: &CliAgentProjection,
    call: &ToolCall,
    result: &ToolResult,
    title: &Line<'_>,
    width: usize,
    row: usize,
) -> Option<TranscriptLink> {
    use crate::infrastructure::tools::files::terminal_file::path_for_result;
    use std::path::Path;

    if !matches!(
        call.tool_name.as_str(),
        "read" | "create_file" | "patch_file"
    ) || result.status != "ok"
    {
        return None;
    }
    let (owner, workspace) = {
        let session = projection.session.as_ref()?.try_lock()?;
        (session.process_identity(), session.working_dir.clone())
    };
    let (path, stamp) = path_for_result(
        call,
        result,
        Path::new(&workspace),
        owner,
        projection.replay_active,
    )?;
    if title.width() > width
        || title
            .spans
            .iter()
            .any(|span| span.content.chars().any(char::is_control))
    {
        return None;
    }
    let label = relative_display_path(call.args.get("path")?.as_str()?, &workdir());
    let index = title.spans.windows(3).position(|spans| {
        spans[0].content.ends_with('(')
            && spans[1].content.as_ref() == label.as_str()
            && spans[2].content == ")"
    })? + 1;
    let column = title.spans[..index]
        .iter()
        .map(|span| visible_width(&span.content))
        .sum();
    TranscriptLink::new(
        row,
        column,
        &label,
        LocalFileLink::from_verified_snapshot(&path, stamp)?,
    )
}

pub fn _store_tool(
    projection: &mut CliAgentProjection,
    call: &ToolCall,
    result: Option<&ToolResult>,
    subtitle: &str,
) -> Result<(), String> {
    if let Some(store) = render_store_for_output(projection) {
        if let Some(result) = result {
            store.add_tool(call, Some(result), subtitle)?;
        } else {
            store.add_command_only(call, subtitle)?;
        }
    }
    Ok(())
}
pub fn show_command(
    projection: &mut CliAgentProjection,
    call: &ToolCall,
    subtitle: &str,
    skipped: bool,
) -> Result<(), String> {
    if call.tool_name == "plan" {
        return Ok(());
    }
    let mut command = call.clone();
    command.id.clear();
    _store_tool(projection, &command, None, subtitle)?;
    let rows = _show_tool_compact(
        projection,
        &command,
        None,
        skipped || subtitle.to_lowercase().contains("skipped"),
        "",
        live_tool_width(&command.tool_name),
    );
    print_block(projection, rows);
    Ok(())
}
pub(super) fn is_subagent_launch(call: &ToolCall, result: &ToolResult) -> bool {
    call.tool_name == "subagent"
        && result.status == "ok"
        && result.data.get("wait_for_background") == Some(&Value::Bool(true))
}

pub fn show_tool_combined(
    projection: &mut CliAgentProjection,
    call: &ToolCall,
    result: &ToolResult,
    subtitle: &str,
    lead: &str,
) -> Result<(), String> {
    if call.tool_name == "plan" || is_subagent_launch(call, result) {
        return Ok(());
    }
    _store_tool(projection, call, Some(result), subtitle)?;
    let width = live_tool_width(&call.tool_name);
    let rows = _show_tool_compact(projection, call, Some(result), false, lead, width);
    if let Some((capture, link)) = projection.tool_block_capture.as_ref().and_then(|capture| {
        let link = tool_title_link(projection, call, result, rows.first()?, width, 0)?;
        Some((capture, link))
    }) {
        projection.console_printed_any = true;
        capture(rows, link);
    } else {
        print_block(projection, rows);
    }
    Ok(())
}
pub fn _format_grep_info(call: &ToolCall, result: &ToolResult) -> (String, String) {
    let arg = |k: &str| call.args.get(k).filter(|s| truthy(s)).map(value_text);
    let path = arg("path").unwrap_or_else(|| ".".into());
    let pattern = arg("pattern")
        .or_else(|| arg("include"))
        .unwrap_or_default();
    let pattern = pattern.trim();
    let first = result
        .output
        .trim()
        .split('\n')
        .next()
        .unwrap_or_default()
        .trim_end_matches(':');
    let mut suffix = vec![];
    if !pattern.is_empty() {
        suffix.push(format!(
            "/{}/",
            pattern.chars().take(30).collect::<String>()
        ))
    }
    if !first.is_empty() {
        suffix.push(first.chars().take(80).collect())
    }
    (
        path,
        if suffix.is_empty() {
            "grep".into()
        } else {
            suffix.join(" ")
        },
    )
}
pub fn _format_read_info(call: &ToolCall, result: &ToolResult) -> Option<(String, String)> {
    let info = result
        .output
        .trim()
        .lines()
        .next()?
        .trim()
        .strip_prefix('[')?
        .strip_suffix(']')?;
    if info.is_empty() {
        return None;
    }
    let path = field(&call.args, "path").to_owned();
    if info.contains("directory") {
        return Some((path, "directory".into()));
    }
    static RANGE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"lines (\d+)-(\d+) of (\d+)").unwrap());
    if !info.contains("showing first") {
        let m = RANGE.captures(info)?;
        if m[1].parse::<usize>().ok() == Some(1)
            && m[2].parse::<usize>().ok() == m[3].parse::<usize>().ok()
        {
            return None;
        }
    }
    let sep = cfg("symbols.separator");
    let suffix = if let Some(index) = info.find("lines") {
        info[index..].trim()
    } else if !sep.trim().is_empty() {
        info.rsplit_once(sep.trim())
            .map_or(info, |(_, part)| part.trim())
    } else {
        info
    };
    Some((path, suffix.into()))
}
pub fn render_scan_combined(
    projection: &CliAgentProjection,
    pairs: &[(&ToolCall, &ToolResult)],
) -> Lines {
    let n = pairs.len();
    let all_ok = pairs.iter().all(|(_, result)| result.status == "ok");
    let all_read = n > 0 && pairs.iter().all(|(call, _)| call.tool_name == "read");
    let any_read = pairs.iter().any(|(call, _)| call.tool_name == "read");
    let name = if any_read { "read" } else { "grep" };
    let expanded = is_block_full_for_render(name, !projection.expanded_preview);
    let counter = _render_dependencies(projection);
    let total = pairs
        .iter()
        .map(|(_, r)| counter.count(&r.output, ""))
        .sum();
    let elapsed = pairs.iter().map(|(_, r)| r.elapsed).sum();
    let icon = cfg(if all_ok {
        "symbols.done"
    } else {
        "symbols.error"
    });
    let paint = style(if all_ok { "success" } else { "error" });
    let status = format!(
        "{icon}{} {}{}",
        format_elapsed(elapsed),
        cfg("symbols.input_tokens"),
        format_tokens(total)
    );
    let root = workdir();
    let title = if all_read {
        let args = json!({"_combined_read_count":n});
        compact_title_text(
            "read",
            args.as_object().unwrap(),
            &root,
            tool_display("read"),
            expanded,
            Some((&status, paint)),
            "",
        )
    } else {
        let (grep, color) = tool_display("grep");
        let (label, color) = if any_read {
            let (read, color) = tool_display("read");
            (format!("{read} + {grep}"), color)
        } else {
            (grep, color)
        };
        let mut line = Line::styled(label, color.add_modifier(Modifier::BOLD));
        line.push_span(Span::raw("  "));
        line.push_span(Span::styled(status, paint));
        line
    };
    let mut rows = vec![title];
    if n == 0 {
        return rows;
    }
    let prefix = _render_summary_prefix();
    if expanded {
        let indent = " ".repeat(visible_width(&prefix));
        // The original group formatter selects its separator from the final call.
        let sep = if pairs
            .last()
            .is_some_and(|(call, _)| call.tool_name == "grep")
        {
            " ".to_owned()
        } else {
            cfg("symbols.separator")
        };
        for (i, (call, result)) in pairs.iter().enumerate() {
            let (path, suffix) = if call.tool_name == "grep" {
                _format_grep_info(call, result)
            } else {
                _format_read_info(call, result)
                    .unwrap_or_else(|| (field(&call.args, "path").to_owned(), "read".to_owned()))
            };
            let mut row = Line::from(Span::styled(
                if i == 0 {
                    prefix.clone()
                } else {
                    indent.clone()
                },
                style("info"),
            ));
            row.push_span(Span::raw(relative_display_path(&path, &root)));
            row.push_span(Span::styled(format!("{sep}{suffix}"), style("info")));
            rows.push(row)
        }
    } else {
        let message = tr_args(
            if all_read {
                "compact.files_n"
            } else {
                "compact.scans_n"
            },
            json!({"n":n}),
        );
        rows.push(styled_count_text(
            &message,
            n as i64,
            &prefix,
            style("dim_text"),
            Some(strong("info")),
        ))
    }
    rows
}
pub fn show_scan_combined(
    projection: &mut CliAgentProjection,
    pairs: &[(&ToolCall, &ToolResult)],
) -> Result<(), String> {
    if pairs.is_empty() {
        return Ok(());
    }
    if let Some(store) = render_store_for_output(projection) {
        store.add_scan_group(pairs)?;
    }
    let rows = render_scan_combined(projection, pairs);
    print_block(projection, rows);
    Ok(())
}
pub fn render_md_panel(
    projection: &mut CliAgentProjection,
    text: &str,
    subtitle: &str,
    message_num: i64,
    width: usize,
) -> Result<Lines, String> {
    if let Some(store) = render_store_for_output(projection) {
        store.add_assistant_block(text, subtitle, message_num)?;
    }
    let converter = projection
        .latex_converter
        .as_deref()
        .map(|f| f as &dyn Fn(&str) -> Result<String, String>);
    let content = latex_to_unicode(text, converter, true)?;
    let stripped = content.trim_start_matches('\n').trim_end();
    let (first, rest) = stripped
        .split_once('\n')
        .map_or((stripped, ""), |(a, b)| (a, b.trim_start_matches('\n')));
    // Only the marker is strong. The remaining spans own their inline styles.
    let mut header = Line::from(Span::styled(
        format!("{} ", cfg("symbols.active")),
        strong("success"),
    ));
    let body = if !first.is_empty() && !is_markdown_block(first, rest) {
        header.spans.extend(inline_md(first).spans);
        rest
    } else {
        &content
    };
    let mut rows = vec![header];
    if !body.is_empty() {
        rows.extend(ResponseMarkdown::new(&escape_md_underscores(body), true).render(width))
    }
    Ok(rows)
}
