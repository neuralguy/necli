//! Markdown heading, emphasis, inline-code and table rendering for Ratatui.
use super::{
    super::{
        configuration::legacy_read::{current_ui_settings, ui_for_render},
        syntax::{markdown_highlight, EXT_LEXER_MAP},
        text_layout::{clip_visible, rich_wrapped_line},
    },
    working_view::{cfg, strong, style},
};
use crate::{core::ports::settings::SettingsPort, infrastructure::configuration::ui::rgb};
use pulldown_cmark::{CodeBlockKind, Event, Options, Parser, Tag, TagEnd};
use ratatui::{
    style::{Color, Modifier, Style},
    text::{Line, Span},
};
use regex::Regex;
use serde_json::Value;
use std::sync::{Arc, LazyLock, Weak};
fn terminal_color(text: &str) -> Option<Color> {
    text.parse()
        .ok()
        .or_else(|| rgb(text).map(|[r, g, b]| Color::Rgb(r, g, b)))
}

pub(super) fn rich_style(definition: &str) -> Style {
    let mut paint = Style::default();
    let mut background = false;
    let mut negate = false;
    for item in definition.split_whitespace() {
        let flag = match item {
            "bold" | "b" => Modifier::BOLD,
            "dim" | "d" => Modifier::DIM,
            "italic" | "i" => Modifier::ITALIC,
            "underline" | "u" => Modifier::UNDERLINED,
            "blink" => Modifier::SLOW_BLINK,
            "blink2" => Modifier::RAPID_BLINK,
            "reverse" | "r" => Modifier::REVERSED,
            "conceal" | "c" => Modifier::HIDDEN,
            "strike" | "s" => Modifier::CROSSED_OUT,
            "on" => {
                background = true;
                continue;
            }
            "not" => {
                negate = true;
                continue;
            }
            color => {
                if let Some(color) = color.strip_prefix("bg:").and_then(terminal_color) {
                    paint = paint.bg(color);
                } else if let Some(color) = terminal_color(color) {
                    paint = if background {
                        paint.bg(color)
                    } else {
                        paint.fg(color)
                    };
                }
                background = false;
                negate = false;
                continue;
            }
        };
        paint = if negate {
            paint.remove_modifier(flag)
        } else {
            paint.add_modifier(flag)
        };
        negate = false;
    }
    paint
}

fn appearance_style(path: &str, fallback: Style) -> Style {
    let definition = cfg(path);
    if definition.is_empty() {
        fallback
    } else {
        rich_style(&definition)
    }
}

fn plain_style() -> Style {
    appearance_style("styles.plain", style("fg_primary"))
}

fn inline_code_style() -> Style {
    appearance_style("styles.inline_code", style("accent"))
}

fn markdown_role(styles: &Value, key: &str, fallback: Style) -> Style {
    styles
        .get(key)
        .and_then(Value::as_str)
        .map(rich_style)
        .unwrap_or(fallback)
}

pub(super) fn code_rows(
    code: &str,
    lexer: &str,
    settings: &Value,
    width: usize,
) -> Vec<Line<'static>> {
    // Rich's CodeBlock strips trailing whitespace and delegates to Syntax with
    // word_wrap=True and one cell of background padding on all four sides.
    let source = code
        .trim_end()
        .split('\n')
        .map(expanded_tabs)
        .collect::<Vec<_>>();
    let lexer = EXT_LEXER_MAP.get(lexer).copied().unwrap_or(lexer);
    let background = settings["background"]
        .as_str()
        .and_then(terminal_color)
        .map_or_else(Style::default, |color| Style::default().bg(color));
    let body = settings["tokens"]["Token"]
        .as_str()
        .map(rich_style)
        .unwrap_or_default();
    let rows = markdown_highlight(&source, lexer, settings)
        .unwrap_or_else(|_| source.into_iter().map(Line::from).collect());
    let pad = usize::from(width > 2);
    let inner = width.saturating_sub(2 * pad).max(1);
    let edge = Line::styled(" ".repeat(width), background);
    let mut out = Vec::with_capacity(rows.len() + 2);
    out.push(edge.clone());
    let paint = background.patch(body);
    for row in rows {
        let mut emit = |mut part: Line<'static>| {
            let remaining = width.saturating_sub(pad + part.width());
            for span in &mut part.spans {
                span.style = paint.patch(span.style);
            }
            part.spans.reserve(2);
            part.spans
                .insert(0, Span::styled(" ".repeat(pad), background));
            part.push_span(Span::styled(" ".repeat(remaining), background));
            out.push(part);
        };
        // A fitting printable ASCII row has no grapheme or wrap boundaries
        // to resolve. Move its tokens directly into the padded output.
        if row
            .spans
            .iter()
            .all(|s| !s.content.is_empty() && s.content.bytes().all(|b| (0x20..=0x7e).contains(&b)))
            && row.width() <= inner
        {
            emit(row);
        } else {
            rich_wrapped_line(&row, inner).into_iter().for_each(emit);
        }
    }
    out.push(edge);
    out
}

pub fn starts_table(text: &str) -> bool {
    static RULE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+(?:\s*:?-{3,}:?\s*)?\|?\s*$").unwrap()
    });
    let mut lines = text.lines();
    lines.next().is_some_and(|s| s.contains('|')) && lines.next().is_some_and(|s| RULE.is_match(s))
}
pub fn is_markdown_block(first_line: &str, rest: &str) -> bool {
    static PREFIX: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^\s*(#{1,6}\s|[-*+]\s|\d+\.\s|>\s|```|~~~)").unwrap());
    PREFIX.is_match(first_line)
        || (first_line.contains('|')
            && starts_table(&format!(
                "{first_line}\n{}",
                rest.lines().next().unwrap_or_default()
            )))
}
pub fn _inline_prose(text: &str) -> Line<'static> {
    static EMPHASIS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\*\*([^*\n]+?)\*\*|\*([^*\n]+?)\*").unwrap());
    let mut out = Line::default();
    let mut offset = 0;
    for capture in EMPHASIS.captures_iter(text) {
        let item = capture.get(0).unwrap();
        if capture.get(2).is_some()
            && (text[..item.start()].ends_with('*') || text[item.end()..].starts_with('*'))
        {
            continue;
        }
        if item.start() > offset {
            out.push_span(Span::raw(text[offset..item.start()].to_owned()))
        }
        let (s, modifier) = if let Some(s) = capture.get(1) {
            (s, Modifier::BOLD)
        } else {
            (capture.get(2).unwrap(), Modifier::ITALIC)
        };
        out.push_span(Span::styled(
            s.as_str().to_owned(),
            Style::default().add_modifier(modifier),
        ));
        offset = item.end();
    }
    if offset < text.len() {
        out.push_span(Span::raw(text[offset..].to_owned()))
    }
    out
}
pub fn inline_md(text: &str) -> Line<'static> {
    static CODE: LazyLock<fancy_regex::Regex> =
        LazyLock::new(|| fancy_regex::Regex::new(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)").unwrap());
    let mut out = Line::default();
    let paint = plain_style();
    let code_style = inline_code_style();
    let mut offset = 0;
    for cap in CODE.captures_iter(text).flatten() {
        let m = cap.get(0).unwrap();
        out.spans
            .extend(_inline_prose(&text[offset..m.start()]).spans);
        out.push_span(Span::styled(cap[2].to_string(), code_style));
        offset = m.end();
    }
    out.spans.extend(_inline_prose(&text[offset..]).spans);
    for span in &mut out.spans {
        span.style = paint.patch(span.style);
    }
    out
}

// Each set describes the top, header, header rule, body, row rule and
// bottom. A four-glyph pattern gives the left, fill, join and right cells.
fn table_box(name: &str) -> [&'static str; 6] {
    match name {
        "ASCII" => ["+--+", "| ||", "|-+|", "| ||", "|-+|", "+--+"],
        "ASCII2" => ["+-++", "| ||", "+-++", "| ||", "+-++", "+-++"],
        "ASCII_DOUBLE_HEAD" => ["+-++", "| ||", "+=++", "| ||", "+-++", "+-++"],
        "SQUARE_DOUBLE_HEAD" => ["┌─┬┐", "│ ││", "╞═╪╡", "│ ││", "├─┼┤", "└─┴┘"],
        "MINIMAL" => ["  ╷ ", "  │ ", "╶─┼╴", "  │ ", "╶─┼╴", "  ╵ "],
        "MINIMAL_HEAVY_HEAD" => ["  ╷ ", "  │ ", "╺━┿╸", "  │ ", "╶─┼╴", "  ╵ "],
        "MINIMAL_DOUBLE_HEAD" => ["  ╷ ", "  │ ", " ═╪ ", "  │ ", " ─┼ ", "  ╵ "],
        "SIMPLE" | "SIMPLE_HEAD" => ["    ", "    ", " ── ", "    ", "    ", "    "],
        "SIMPLE_HEAVY" => ["    ", "    ", " ━━ ", "    ", "    ", "    "],
        "HORIZONTALS" => [" ── ", "    ", " ── ", "    ", " ── ", " ── "],
        "ROUNDED" => ["╭─┬╮", "│ ││", "├─┼┤", "│ ││", "├─┼┤", "╰─┴╯"],
        "HEAVY" => ["┏━┳┓", "┃ ┃┃", "┣━╋┫", "┃ ┃┃", "┣━╋┫", "┗━┻┛"],
        "HEAVY_EDGE" => ["┏━┯┓", "┃ │┃", "┠─┼┨", "┃ │┃", "┠─┼┨", "┗━┷┛"],
        "HEAVY_HEAD" => ["┏━┳┓", "┃ ┃┃", "┡━╇┩", "│ ││", "├─┼┤", "└─┴┘"],
        "DOUBLE" => ["╔═╦╗", "║ ║║", "╠═╬╣", "║ ║║", "╠═╬╣", "╚═╩╝"],
        "DOUBLE_EDGE" => ["╔═╤╗", "║ │║", "╟─┼╢", "║ │║", "╟─┼╢", "╚═╧╝"],
        "MARKDOWN" => ["    ", "| ||", "|-||", "| ||", "|-||", "    "],
        _ => ["┌─┬┐", "│ ││", "├─┼┤", "│ ││", "├─┼┤", "└─┴┘"],
    }
}

fn table_padding(width: usize) -> [usize; 4] {
    let source = ui_for_render().get("paddings.markdown_table", Value::Null);
    let values = source
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_u64)
        .map(|v| (v as usize).min(width))
        .collect::<Vec<_>>();
    match values.as_slice() {
        [all] => [*all; 4],
        [y, x] => [*y, *x, *y, *x],
        [a, b, c, d] => [*a, *b, *c, *d],
        _ => [0, 1, 0, 1],
    }
}

fn table_cell(cell: &Line<'_>, width: usize) -> Vec<Line<'static>> {
    if cell.width() <= width {
        return vec![Line::from(
            cell.spans
                .iter()
                .map(|span| Span::styled(span.content.to_string(), span.style))
                .collect::<Vec<_>>(),
        )];
    }
    // A table first wraps at spaces. A single token that still cannot
    // fit uses Rich's default ellipsis overflow rather than hard wrapping.
    let mut fitted = Line::default();
    for span in &cell.spans {
        for word in span.content.split_inclusive(char::is_whitespace) {
            let text = word.trim_end();
            let word = format!("{}{}", clip_visible(text, width, "…"), &word[text.len()..]);
            fitted.push_span(Span::styled(word, span.style));
        }
    }
    rich_wrapped_line(&fitted, width)
}

impl ResponseMarkdown {
    fn render_table(rows: &[Vec<Line<'static>>], width: usize) -> Vec<Line<'static>> {
        let n = rows.iter().map(Vec::len).max().unwrap_or_default();
        if n == 0 {
            return vec![];
        }
        let [top, right, bottom, left] = table_padding(width);
        let before = |i: usize| {
            if i == 0 {
                left
            } else {
                left.saturating_sub(right)
            }
        };
        let natural = (0..n)
            .map(|i| {
                let content = rows
                    .iter()
                    .filter_map(|row| row.get(i))
                    .map(Line::width)
                    .max()
                    .unwrap_or_default();
                content.max(1) + before(i) + right
            })
            .collect::<Vec<_>>();
        // Keep small columns at natural width and share any shortage
        // between the widest columns, including their collapsed padding.
        let available = width.saturating_sub(n + 1).max(n);
        let (mut low, mut high) = (1, available);
        while low < high {
            let mid = (low + high).div_ceil(2);
            if natural.iter().map(|w| (*w).min(mid)).sum::<usize>() <= available {
                low = mid;
            } else {
                high = mid - 1;
            }
        }
        let mut lengths = natural.iter().map(|w| (*w).min(low)).collect::<Vec<_>>();
        let mut spare = available.saturating_sub(lengths.iter().sum());
        for (budget, wanted) in lengths.iter_mut().zip(natural) {
            if spare > 0 && *budget < wanted {
                *budget += 1;
                spare -= 1;
            }
        }
        let roles = ui_for_render().get("markdown_styles", Value::Null);
        let border_style = markdown_role(&roles, "table.border", style("dim_text"));
        let header_style = markdown_role(&roles, "table.header", strong("fg_primary"));
        let pattern = table_box(&cfg("borders.markdown_table"));
        let border = |index: usize| {
            let glyphs = pattern[index].chars().collect::<Vec<_>>();
            let mut s = glyphs[0].to_string();
            for (i, len) in lengths.iter().enumerate() {
                if i > 0 {
                    s.push(glyphs[2]);
                }
                s.extend(std::iter::repeat_n(glyphs[1], *len));
            }
            s.push(glyphs[3]);
            Line::styled(s, border_style)
        };
        let mut out = vec![border(0)];
        for (index, row) in rows.iter().enumerate() {
            if index > 0 {
                out.push(border(if index == 1 { 2 } else { 4 }));
            }
            let paint = if index == 0 {
                header_style
            } else {
                Style::default()
            };
            let edges = pattern[if index == 0 { 1 } else { 3 }]
                .chars()
                .collect::<Vec<_>>();
            let cells = lengths
                .iter()
                .enumerate()
                .map(|(i, len)| {
                    let content = len.saturating_sub(before(i) + right).max(1);
                    row.get(i)
                        .map_or_else(Vec::new, |cell| table_cell(cell, content))
                })
                .collect::<Vec<_>>();
            let inset = if index == 0 {
                top
            } else {
                top.saturating_sub(bottom)
            };
            let lines = cells.iter().map(Vec::len).max().unwrap_or(1).max(1);
            for y in 0..inset + lines + bottom {
                let mut line = Line::from(Span::styled(edges[0].to_string(), border_style));
                for (i, len) in lengths.iter().enumerate() {
                    let pad = before(i).min(len.saturating_sub(1));
                    let mut used = pad;
                    line.push_span(Span::styled(" ".repeat(pad), paint));
                    if let Some(cell) = y.checked_sub(inset).and_then(|y| cells[i].get(y)) {
                        used += cell.width();
                        for span in &cell.spans {
                            line.push_span(Span::styled(
                                span.content.to_string(),
                                paint.patch(span.style),
                            ));
                        }
                    }
                    line.push_span(Span::styled(" ".repeat(len.saturating_sub(used)), paint));
                    line.push_span(Span::styled(
                        edges[if i + 1 == n { 3 } else { 2 }].to_string(),
                        border_style,
                    ));
                }
                out.push(line);
            }
        }
        out.push(border(5));
        out
    }
}

// Continuation lines in a quote repeat the rail, whereas list continuations
// keep the marker's width without repeating the marker.
#[derive(Default)]
struct Flow {
    bullet: Option<Span<'static>>,
    quote: Option<Style>,
    pictures: Vec<Line<'static>>,
}
impl Flow {
    // Rich emits an ImageItem immediately, before the enclosing paragraph.
    // The title is the raw alt text, or the final URL component. This is
    // presentation only: never load or open the linked resource.
    fn picture(&mut self, source: &str, destination: &str, paint: Style, width: usize) {
        let mut depth = 0;
        let mut escaped = false;
        let mut alt = "";
        for (index, c) in source.char_indices().skip(2) {
            if !escaped {
                match c {
                    ']' if depth == 0 => {
                        alt = &source[2..index];
                        break;
                    }
                    ']' => depth -= 1,
                    '[' => depth += 1,
                    _ => {}
                }
            }
            escaped = !escaped && c == '\\';
        }
        let title = if alt.is_empty() {
            // Markdown-it normalizes a non-ASCII URL before falling back to
            // the file name. Preserve existing escapes and URL punctuation.
            let mut title = String::new();
            for byte in destination
                .trim_matches('/')
                .rsplit('/')
                .next()
                .unwrap_or_default()
                .bytes()
            {
                if byte.is_ascii_graphic() {
                    title.push(char::from(byte));
                } else {
                    use std::fmt::Write;
                    let _ = write!(title, "%{byte:02X}");
                }
            }
            title
        } else {
            alt.to_owned()
        };
        // Rich creates a fresh Text for the file-name fallback; only an
        // explicit alt caption inherits the surrounding Markdown style.
        let caption = if alt.is_empty() {
            Span::raw(title)
        } else {
            Span::styled(title, paint)
        };
        let label = Line::from(vec![Span::raw("🌆 "), caption, Span::raw(" ")]);
        let mut rows = rich_wrapped_line(&label, width).into_iter();
        if let Some(first) = rows.next() {
            if let Some(last) = self.pictures.last_mut() {
                Self::append_clipped(last, first, width);
            } else {
                self.pictures.push(first);
            }
        }
        self.pictures.extend(rows);
    }

    fn append_clipped(row: &mut Line<'static>, other: Line<'static>, width: usize) {
        let mut left = width.saturating_sub(row.width());
        for mut span in other.spans {
            if left == 0 {
                break;
            }
            if span.width() > left {
                span.content = clip_visible(&span.content, left, "").into();
            }
            left = left.saturating_sub(span.width());
            row.push_span(span);
        }
    }

    fn flush(&mut self, out: &mut Vec<Line<'static>>, line: &mut Line<'static>, width: usize) {
        let has_pictures = !self.pictures.is_empty();
        let in_container = self.bullet.is_some() || self.quote.is_some();
        if has_pictures {
            if in_container && out.last().is_some_and(|row| row.spans.is_empty()) {
                out.pop();
            }
            out.append(&mut self.pictures);
        }
        if line.spans.is_empty() && !(has_pictures && in_container) {
            return;
        }
        let indent = self.bullet.as_ref().map_or(0, Span::width);
        let target = width
            .saturating_sub(indent + if self.quote.is_some() { 4 } else { 0 })
            .max(1);
        let line = std::mem::take(line);
        let rows = if line.width() <= target {
            vec![line]
        } else {
            rich_wrapped_line(&line, target)
        };
        for (index, mut row) in rows.into_iter().enumerate() {
            if has_pictures && !in_container && index == 0 {
                if let Some(last) = out.last_mut() {
                    Self::append_clipped(last, row, width);
                    continue;
                }
            }
            if let Some(bullet) = &mut self.bullet {
                row.spans.insert(0, bullet.clone());
                bullet.content = " ".repeat(indent).into();
            }
            if let Some(paint) = self.quote {
                row.spans.insert(0, Span::styled("▌ ", paint));
            }
            out.push(row);
        }
    }
}

// Rich reserves the width of the *next* number when aligning a whole list.
// Count direct children, not nested items, and skip the extra parse entirely
// when the source has no ordered lists.
type ParsedEvent = (Event<'static>, std::ops::Range<usize>);
fn list_widths<'a>(markup: &str, events: impl Iterator<Item = Event<'a>>) -> Vec<usize> {
    static NUMBERED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)^\s*\d+[.)]\s").unwrap());
    if !NUMBERED.is_match(markup) {
        return vec![];
    }
    let mut stack = Vec::new();
    let mut totals: Vec<Option<u64>> = Vec::new();
    for event in events {
        match event {
            Event::Start(Tag::List(start)) => {
                stack.push(totals.len());
                totals.push(start);
            }
            Event::Start(Tag::Item) => {
                if let Some(Some(n)) = stack.last().and_then(|i| totals.get_mut(*i)) {
                    *n = n.saturating_add(1);
                }
            }
            Event::End(TagEnd::List(_)) => {
                stack.pop();
            }
            _ => {}
        }
    }
    totals
        .into_iter()
        .map(|n| n.map_or(3, |last| last.to_string().len() + 2))
        .collect()
}

fn expanded_tabs(source: &str) -> String {
    if !source.contains('\t') {
        return source.to_owned();
    }
    let mut line = String::new();
    let mut column = 0;
    for c in source.chars() {
        if c == '\t' {
            let count = 4 - column % 4;
            line.extend(std::iter::repeat_n(' ', count));
            column += count;
        } else {
            line.push(c);
            column += 1;
        }
    }
    line
}

struct MarkdownFrame {
    markup: String,
    events: Vec<ParsedEvent>,
    widths: Vec<usize>,
    layout: Option<((usize, bool, bool, AppearanceKey), Vec<Line<'static>>)>,
}

struct AppearanceKey {
    owner: Weak<dyn SettingsPort>,
    value: Value,
}

impl PartialEq for AppearanceKey {
    fn eq(&self, other: &Self) -> bool {
        self.owner.ptr_eq(&other.owner) && self.value == other.value
    }
}

fn appearance_key() -> AppearanceKey {
    let settings = current_ui_settings();
    // A revision is local to one adapter. A weak identity guards against
    // allocator address reuse without retaining a completed session.
    let owner = Arc::downgrade(&settings);
    let revision = settings.get("appearance_revision", Value::Null);
    if revision.is_u64() {
        return AppearanceKey {
            owner,
            value: revision,
        };
    }
    // Unversioned providers must still invalidate on any style change.
    let value = Value::Array(
        [
            "appearance_revision",
            "markdown_styles",
            "syntax",
            "styles.plain",
            "styles.inline_code",
            "styles.strong",
            "colors.fg_primary",
            "colors.accent",
            "colors.dim_text",
            "paddings.markdown_table",
            "borders.markdown_table",
        ]
        .map(|key| settings.get(key, Value::Null))
        .into(),
    );
    AppearanceKey { owner, value }
}

pub struct ResponseMarkdown {
    pub markup: String,
    pub leading_list_space: bool,
    pub muted: bool,
}
impl ResponseMarkdown {
    pub fn new(markup: &str, leading_list_space: bool) -> Self {
        Self {
            markup: markup.into(),
            leading_list_space,
            muted: false,
        }
    }
    pub fn render(&self, width: usize) -> Vec<Line<'static>> {
        thread_local! { static FRAMES: std::cell::RefCell<std::collections::VecDeque<MarkdownFrame>> = const { std::cell::RefCell::new(std::collections::VecDeque::new()) }; }
        let options =
            Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS;
        let parse = || Parser::new_ext(&self.markup, options).into_offset_iter();
        if self.markup.len() > 32768 {
            let widths = list_widths(&self.markup, Parser::new_ext(&self.markup, options));
            return self.paint(width, parse(), &widths);
        }
        let mut frame = FRAMES
            .with_borrow_mut(|frames| {
                let i = frames.iter().position(|f| f.markup == self.markup)?;
                frames.remove(i)
            })
            .unwrap_or_else(|| {
                let events = parse()
                    .map(|(event, range)| (event.into_static(), range))
                    .collect::<Vec<_>>();
                let widths = list_widths(&self.markup, events.iter().map(|(e, _)| e.clone()));
                MarkdownFrame {
                    markup: self.markup.clone(),
                    events,
                    widths,
                    layout: None,
                }
            });
        let key = (width, self.leading_list_space, self.muted, appearance_key());
        let lines = if let Some((_, lines)) = frame.layout.as_ref().filter(|(k, _)| *k == key) {
            lines.clone()
        } else {
            let lines = self.paint(width, frame.events.iter().cloned(), &frame.widths);
            frame.layout = (width <= 512
                && lines.len() <= 1024
                && lines.iter().map(|line| line.spans.len()).sum::<usize>() <= 4096)
                .then(|| (key, lines.clone()));
            lines
        };
        if frame.events.len() <= 4096 {
            FRAMES.with_borrow_mut(|frames| {
                frames.push_front(frame);
                frames.truncate(4);
            });
        }
        lines
    }
    fn paint<'a>(
        &self,
        width: usize,
        events: impl IntoIterator<Item = (Event<'a>, std::ops::Range<usize>)>,
        widths: &[usize],
    ) -> Vec<Line<'static>> {
        let mut out = vec![];
        let mut line = Line::default();
        let mut paint = if self.muted {
            style("dim_text")
        } else {
            plain_style()
        };
        let appearance = ui_for_render();
        let roles = appearance.get("markdown_styles", Value::Null);
        let syntax = std::cell::OnceCell::new();
        let inline_code = inline_code_style();
        let mut code_block: Option<(String, String)> = None;
        let mut stack = vec![];
        let mut lists = vec![];
        let mut table = None::<Vec<Vec<Line<'static>>>>;
        let mut cell = Line::default();
        let mut flow = Flow::default();
        let mut widths = widths.iter().copied();
        let mut last_rule = false;
        let mut image_depth = 0;
        for (event, range) in events {
            if image_depth > 0 {
                match event {
                    Event::Start(Tag::Image { .. }) => image_depth += 1,
                    Event::End(TagEnd::Image) => image_depth -= 1,
                    _ => {}
                }
                continue;
            }
            last_rule = matches!(event, Event::Rule);
            match event {
                Event::Start(Tag::Image { dest_url, .. }) => {
                    let source = &self.markup[range];
                    let scheme = dest_url
                        .split_once(':')
                        .map(|(scheme, _)| scheme.to_ascii_lowercase());
                    let literal = match scheme.as_deref() {
                        Some("javascript" | "vbscript" | "file") => true,
                        Some("data") => !dest_url.split_once(';').is_some_and(|(mime, _)| {
                            matches!(
                                mime.to_ascii_lowercase().as_str(),
                                "data:image/png"
                                    | "data:image/jpeg"
                                    | "data:image/gif"
                                    | "data:image/webp"
                            )
                        }),
                        _ => false,
                    };
                    if literal {
                        let target = if table.is_some() {
                            &mut cell
                        } else {
                            &mut line
                        };
                        target.push_span(Span::styled(source.to_owned(), paint));
                    } else {
                        flow.picture(source, &dest_url, paint, width);
                    }
                    image_depth = 1;
                }
                Event::Start(tag) => {
                    // Rich inserts a separator between top-level blocks. In a
                    // list, quote or table the first child is also a block,
                    // hence a leading separator even before the first item.
                    if stack.is_empty()
                        && (!out.is_empty()
                            || matches!(tag, Tag::BlockQuote(_) | Tag::Table(_))
                            || (self.leading_list_space && matches!(tag, Tag::List(_))))
                    {
                        out.push(Line::default());
                    }
                    stack.push(paint);
                    match tag {
                        Tag::Heading { level, .. } => {
                            let role = level.to_string();
                            let fallback = paint.add_modifier(Modifier::BOLD);
                            paint = paint.patch(markdown_role(&roles, &role, fallback));
                        }
                        Tag::Strong => paint = paint.add_modifier(Modifier::BOLD),
                        Tag::Emphasis => paint = paint.add_modifier(Modifier::ITALIC),
                        Tag::Strikethrough => paint = paint.add_modifier(Modifier::CROSSED_OUT),
                        Tag::Link { .. } => {
                            let fallback = paint.add_modifier(Modifier::UNDERLINED);
                            paint = paint.patch(markdown_role(&roles, "link", fallback));
                        }
                        Tag::CodeBlock(kind) => {
                            flow.flush(&mut out, &mut line, width);
                            let lexer = match kind {
                                CodeBlockKind::Indented => "text".into(),
                                CodeBlockKind::Fenced(info) => {
                                    info.split_whitespace().next().unwrap_or("text").to_owned()
                                }
                            };
                            code_block = Some((lexer, String::new()));
                        }
                        Tag::BlockQuote(_) => {
                            paint = paint.patch(markdown_role(
                                &roles,
                                "block_quote",
                                style("dim_text"),
                            ));
                            flow.quote = Some(paint);
                        }
                        Tag::List(start) => {
                            lists.push((start, widths.next().unwrap_or(3)));
                        }
                        Tag::Item => {
                            flow.flush(&mut out, &mut line, width);
                            let pad = " ".repeat(lists.iter().rev().skip(1).map(|(_, w)| *w).sum());
                            let (bullet, role) =
                                if let Some((Some(next), reserved)) = lists.last_mut() {
                                    let text = format!("{next:>digits$} ", digits = *reserved - 1);
                                    *next = next.saturating_add(1);
                                    (text, "item.number")
                                } else {
                                    (" • ".into(), "item.bullet")
                                };
                            flow.bullet = Some(Span::styled(
                                format!("{pad}{bullet}"),
                                paint.patch(markdown_role(&roles, role, style("accent"))),
                            ));
                        }
                        Tag::Table(_) => {
                            flow.flush(&mut out, &mut line, width);
                            table = Some(vec![]);
                        }
                        Tag::TableHead | Tag::TableRow => {
                            if let Some(t) = &mut table {
                                t.push(vec![]);
                            }
                        }
                        Tag::TableCell => cell = Line::default(),
                        _ => {}
                    }
                }
                Event::End(tag) => {
                    paint = stack.pop().unwrap_or_default();
                    match tag {
                        TagEnd::TableCell => {
                            if let Some(row) = table.as_mut().and_then(|t| t.last_mut()) {
                                row.push(std::mem::take(&mut cell))
                            }
                        }
                        TagEnd::Table => {
                            out.append(&mut flow.pictures);
                            if let Some(t) = table.take() {
                                out.extend(Self::render_table(&t, width));
                            }
                        }
                        TagEnd::List(_) => {
                            lists.pop();
                        }
                        TagEnd::CodeBlock => {
                            if let Some((lexer, code)) = code_block.take() {
                                let syntax =
                                    syntax.get_or_init(|| appearance.get("syntax", Value::Null));
                                if !self.muted && lexer == "necli-ui" && stack.is_empty() {
                                    if let Some(rows) = super::infographic::render(
                                        &self.markup[range],
                                        &code,
                                        syntax,
                                        width,
                                    ) {
                                        out.extend(rows);
                                        continue;
                                    }
                                }
                                out.extend(code_rows(&code, &lexer, syntax, width));
                            }
                        }
                        TagEnd::Heading(pulldown_cmark::HeadingLevel::H1) => {
                            let indent = width.saturating_sub(line.width()) / 2;
                            line.spans.insert(0, Span::raw(" ".repeat(indent)));
                            flow.flush(&mut out, &mut line, width);
                        }
                        TagEnd::Item => {
                            flow.flush(&mut out, &mut line, width);
                            flow.bullet = None;
                        }
                        TagEnd::BlockQuote(_) => {
                            flow.quote = None;
                        }
                        TagEnd::Paragraph | TagEnd::Heading(_) => {
                            flow.flush(&mut out, &mut line, width);
                        }
                        _ => {}
                    }
                }
                Event::Text(ref text)
                | Event::Code(ref text)
                | Event::Html(ref text)
                | Event::InlineHtml(ref text) => {
                    if let Some((_, code)) = &mut code_block {
                        code.push_str(text);
                        continue;
                    }
                    let p = if matches!(event, Event::Code(_)) {
                        paint.patch(inline_code)
                    } else {
                        paint
                    };
                    if table.is_some() {
                        cell.push_span(Span::styled(text.to_string(), p));
                        continue;
                    }
                    for (i, item) in text.split('\n').enumerate() {
                        if i > 0 {
                            out.push(std::mem::take(&mut line));
                        }
                        if !item.is_empty() {
                            line.push_span(Span::styled(item.to_owned(), p));
                        }
                    }
                }
                Event::SoftBreak if !self.muted => line.push_span(Span::styled(" ", paint)),
                Event::SoftBreak | Event::HardBreak => flow.flush(&mut out, &mut line, width),
                Event::Rule => {
                    if !out.is_empty() {
                        out.push(Line::default());
                    }
                    out.push(Line::styled(
                        "-".repeat(width),
                        markdown_role(&roles, "hr", style("dim_text")),
                    ));
                }
                Event::TaskListMarker(value) => {
                    line.push_span(Span::raw(if value { "[x] " } else { "[ ] " }))
                }
                _ => {}
            }
        }
        flow.flush(&mut out, &mut line, width);
        if last_rule {
            out.push(Line::default());
        }
        out
    }
}
pub struct ThoughtMarkdown(pub ResponseMarkdown);
impl ThoughtMarkdown {
    pub fn new(markup: &str) -> Self {
        Self(ResponseMarkdown {
            markup: markup.into(),
            leading_list_space: true,
            muted: true,
        })
    }
    pub fn render(&self, width: usize) -> Vec<Line<'static>> {
        self.0.render(width)
    }
}
