use crossterm::{
    queue,
    style::{
        Attribute, Color as CtColor, Print, SetAttribute, SetBackgroundColor, SetForegroundColor,
    },
};
use ratatui::{
    buffer::Buffer,
    layout::{Alignment, Rect},
    style::{Color, Modifier, Style},
    text::{Line, Span, Text},
    widgets::{Paragraph, Widget, Wrap},
};
use regex::Regex;
use std::sync::LazyLock;
use unicode_width::UnicodeWidthStr;

pub enum Renderable<'a> {
    Raw(&'a str),
    Styled(Text<'a>),
    Group(Vec<Renderable<'a>>),
}

pub struct RichBridge {
    pub color_system: String,
}

impl Default for RichBridge {
    fn default() -> Self {
        Self::new("truecolor")
    }
}

impl RichBridge {
    pub fn new(color_system: &str) -> Self {
        Self {
            color_system: color_system.into(),
        }
    }

    pub fn to_ansi(&self, renderable: &Renderable<'_>, width: u16) -> String {
        match renderable {
            Renderable::Raw(text) => (*text).into(),
            Renderable::Group(group) => group
                .iter()
                .map(|x| self.to_ansi(x, width))
                .collect::<Vec<_>>()
                .join("\n"),
            Renderable::Styled(text) => self.styled_ansi(text, width.max(8)),
        }
    }

    /// Emit premeasured, non-wrapping text. Theme-preview grids already
    /// size and crop their cells; reflowing them would lose styled padding
    /// or wrap a full-width physical line a second time.
    pub(super) fn preformatted_ansi(&self, lines: &[Line<'_>]) -> String {
        let mut out = Vec::new();
        let normal = (Color::Reset, Color::Reset, Modifier::empty());
        let mut prev = normal;
        for (i, line) in lines.iter().enumerate() {
            if i != 0 {
                // Preview rows are also redrawn by a direct menu, which
                // clears the tail with EL. Do not extend the last span's
                // background across the unused part of the terminal.
                if prev != normal {
                    set_style(&mut out, normal);
                    prev = normal;
                }
                out.push(b'\n');
            }
            for span in &line.spans {
                let style = line.style.patch(span.style);
                let current = (
                    style.fg.unwrap_or(Color::Reset),
                    style.bg.unwrap_or(Color::Reset),
                    style.add_modifier,
                );
                if self.color_system != "none" && current != prev {
                    set_style(&mut out, current);
                    prev = current;
                }
                out.extend_from_slice(span.content.as_bytes());
            }
        }
        if prev != normal {
            set_style(&mut out, normal);
        }
        String::from_utf8(out).expect("Styled grid contains UTF-8")
    }

    fn styled_ansi(&self, text: &Text<'_>, width: u16) -> String {
        let mut out = Vec::new();
        let mut prev = (Color::Reset, Color::Reset, Modifier::empty());
        let mut row = 0;
        let mut last: Option<usize> = None;
        wrapped_pages(text, width, |height, paragraph| {
            let area = Rect::new(0, 0, width, height);
            let mut buf = Buffer::empty(area);
            paragraph.render(area, &mut buf);
            for y in 0..height {
                let right = (0..width)
                    .rfind(|&x| {
                        let cell = &buf[(x, y)];
                        cell.symbol() != " "
                            || cell.fg != Color::Reset
                            || cell.bg != Color::Reset
                            || !cell.modifier.is_empty()
                    })
                    .map_or(0, |x| x + 1);
                // Preserve declared blank lines and defer any additional
                // empty wrapped rows until a later visible row requires them.
                if right != 0 || row < text.lines.len() {
                    let gap = last.map_or(row, |last| row - last);
                    out.extend(std::iter::repeat_n(b'\n', gap));
                    last = Some(row);
                    let mut x = 0;
                    while x < right {
                        let cell = &buf[(x, y)];
                        let cur = (cell.fg, cell.bg, cell.modifier);
                        if self.color_system != "none" && cur != prev {
                            set_style(&mut out, cur);
                            prev = cur;
                        }
                        let symbol = cell.symbol();
                        queue!(out, Print(symbol)).unwrap();
                        x += symbol.width().max(1) as u16;
                    }
                }
                row += 1;
            }
            Ok::<_, std::convert::Infallible>(())
        })
        .unwrap();
        if prev != (Color::Reset, Color::Reset, Modifier::empty()) {
            queue!(out, SetAttribute(Attribute::Reset)).unwrap();
        }
        String::from_utf8(out).expect("Crossterm writes valid UTF-8")
    }
}

/// Count and render with the same Ratatui wrapper. A separate estimate can
/// underallocate by one row and silently drop the latest replayed message.
/// Page the physical rows so the backing buffer never spans a whole replay.
pub(super) fn wrapped_pages<'a, E>(
    text: &Text<'a>,
    width: u16,
    mut emit: impl FnMut(u16, Paragraph<'a>) -> Result<(), E>,
) -> Result<(), E> {
    for lines in text.lines.chunks(64) {
        wrap_batch(lines, text.style, text.alignment, width.max(1), &mut emit)?;
    }
    Ok(())
}

const PAGE_ROWS: usize = 256;

fn wrap_batch<'a, E>(
    lines: &[Line<'a>],
    style: Style,
    alignment: Option<Alignment>,
    width: u16,
    emit: &mut impl FnMut(u16, Paragraph<'a>) -> Result<(), E>,
) -> Result<(), E> {
    let mut text = Text::from(lines.to_vec()).style(style);
    text.alignment = alignment;
    let paragraph = Paragraph::new(text).wrap(Wrap { trim: false });
    let height = paragraph.line_count(width);
    if height > usize::from(u16::MAX) {
        if lines.len() > 1 {
            let (front, back) = lines.split_at(lines.len() / 2);
            wrap_batch(front, style, alignment, width, emit)?;
            return wrap_batch(back, style, alignment, width, emit);
        }
        return oversized_line(&lines[0], style, alignment, width, emit);
    }
    for offset in (0..height).step_by(PAGE_ROWS) {
        emit(
            (height - offset).min(PAGE_ROWS) as u16,
            paragraph.clone().scroll((offset as u16, 0)),
        )?;
    }
    Ok(())
}

/// With a tiny terminal, one logical line can exceed Ratatui's u16 scroll
/// range. Never truncate it: hard-wrap that exceptional case by grapheme.
fn oversized_line<'a, E>(
    line: &Line<'_>,
    style: Style,
    alignment: Option<Alignment>,
    width: u16,
    emit: &mut impl FnMut(u16, Paragraph<'a>) -> Result<(), E>,
) -> Result<(), E> {
    let row = || {
        let mut row = Line::default().style(style.patch(line.style));
        row.alignment = line.alignment.or(alignment);
        row
    };
    let mut rows = Vec::with_capacity(PAGE_ROWS);
    let mut current = row();
    let mut used = 0;
    for part in line.styled_graphemes(style) {
        let columns = part.symbol.width();
        if columns > usize::from(width) {
            continue;
        }
        if used + columns > usize::from(width) {
            rows.push(std::mem::replace(&mut current, row()));
            used = 0;
            if rows.len() == PAGE_ROWS {
                emit(
                    PAGE_ROWS as u16,
                    Paragraph::new(Text::from(std::mem::take(&mut rows))),
                )?;
            }
        }
        current.push_span(Span::styled(part.symbol.to_owned(), part.style));
        used += columns;
    }
    rows.push(current);
    emit(rows.len() as u16, Paragraph::new(Text::from(rows)))
}

fn ct(col: Color) -> CtColor {
    match col {
        Color::Reset => CtColor::Reset,
        Color::Black => CtColor::Black,
        Color::Red => CtColor::DarkRed,
        Color::Green => CtColor::DarkGreen,
        Color::Yellow => CtColor::DarkYellow,
        Color::Blue => CtColor::DarkBlue,
        Color::Magenta => CtColor::DarkMagenta,
        Color::Cyan => CtColor::DarkCyan,
        Color::Gray => CtColor::Grey,
        Color::DarkGray => CtColor::DarkGrey,
        Color::LightRed => CtColor::Red,
        Color::LightGreen => CtColor::Green,
        Color::LightYellow => CtColor::Yellow,
        Color::LightBlue => CtColor::Blue,
        Color::LightMagenta => CtColor::Magenta,
        Color::LightCyan => CtColor::Cyan,
        Color::White => CtColor::White,
        Color::Indexed(i) => CtColor::AnsiValue(i),
        Color::Rgb(r, g, b) => CtColor::Rgb { r, g, b },
    }
}

fn set_style(out: &mut Vec<u8>, (fg, bg, mods): (Color, Color, Modifier)) {
    queue!(out, SetAttribute(Attribute::Reset)).unwrap();
    if fg == Color::Reset && bg == Color::Reset && mods.is_empty() {
        return;
    }
    if fg != Color::Reset {
        queue!(out, SetForegroundColor(ct(fg))).unwrap();
    }
    if bg != Color::Reset {
        queue!(out, SetBackgroundColor(ct(bg))).unwrap();
    }
    for (flag, attr) in [
        (Modifier::BOLD, Attribute::Bold),
        (Modifier::DIM, Attribute::Dim),
        (Modifier::ITALIC, Attribute::Italic),
        (Modifier::UNDERLINED, Attribute::Underlined),
        (Modifier::SLOW_BLINK, Attribute::SlowBlink),
        (Modifier::RAPID_BLINK, Attribute::RapidBlink),
        (Modifier::REVERSED, Attribute::Reverse),
        (Modifier::HIDDEN, Attribute::Hidden),
        (Modifier::CROSSED_OUT, Attribute::CrossedOut),
    ] {
        if mods.contains(flag) {
            queue!(out, SetAttribute(attr)).unwrap();
        }
    }
}

pub fn ansi_rows(s: &str) -> usize {
    let s = s.trim_end_matches('\n');
    if s.is_empty() {
        0
    } else {
        s.bytes().filter(|&b| b == b'\n').count() + 1
    }
}

static SGR_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\x1b\[[0-9;]*m").expect("SGR expression"));

fn carry_sgr(s: &str) -> String {
    let mut active = Vec::new();
    for m in SGR_RE.find_iter(s) {
        let seq = m.as_str();
        let params = &seq[2..seq.len() - 1];
        if matches!(params, "" | "0") || params.starts_with("0;") {
            active.clear();
        } else {
            active.push(seq);
        }
    }
    active.join("")
}

pub fn clip_ansi_tail(s: &str, keep_rows: usize) -> (String, usize) {
    let rows = s.trim_end_matches('\n').split('\n').collect::<Vec<_>>();
    if rows.len() <= keep_rows {
        return (s.into(), 0);
    }
    let cut = rows.len() - keep_rows;
    let sgr = carry_sgr(&rows[..cut].join("\n"));
    (sgr + &rows[cut..].join("\n"), cut)
}

pub fn renderable_ends_blank(renderable: &Renderable<'_>) -> bool {
    match renderable {
        Renderable::Raw(s) => s.trim().is_empty(),
        Renderable::Styled(t) => t
            .lines
            .iter()
            .flat_map(|l| &l.spans)
            .all(|s| s.content.trim().is_empty()),
        Renderable::Group(g) => g.last().is_some_and(renderable_ends_blank),
    }
}

pub fn raw_ends_blank(text: &str) -> bool {
    text.strip_suffix('\n')
        .is_some_and(|s| s.rsplit('\n').next().unwrap_or("").trim().is_empty())
}

pub fn strip_sgr(s: &str) -> String {
    SGR_RE.replace_all(s, "").into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn native_styled_rendering_preserves_bare_text_and_color_state() {
        let bridge = RichBridge::default();
        assert_eq!(
            bridge.to_ansi(&Renderable::Styled(Text::raw("one\ntwo")), 80),
            "one\ntwo"
        );
        assert_eq!(
            clip_ansi_tail("\x1b[31mred\nplain", 1),
            ("\x1b[31mplain".into(), 1)
        );
        assert_eq!(
            clip_ansi_tail("\x1b[31mred\x1b[0m\nplain", 1),
            ("plain".into(), 1)
        );
    }

    #[test]
    fn native_styled_rendering_keeps_wide_text_and_latest_rows_across_pages() {
        let wide = format!("{}end-of-wide-row", "福😀 ".repeat(1024));
        let paint = Style::default()
            .fg(Color::Rgb(7, 15, 190))
            .add_modifier(Modifier::BOLD);
        let text = Text::from(vec![
            Line::styled(wide, paint),
            Line::default(),
            Line::raw("latest message"),
            Line::default(),
        ]);
        let ansi = RichBridge::default().to_ansi(&Renderable::Styled(text), 11);
        assert_eq!(ansi.matches('福').count(), 1024);
        assert_eq!(ansi.matches('😀').count(), 1024);
        assert_eq!(ansi.matches("latest").count(), 1);
        assert!(ansi.contains("\x1b[1m"));
        if std::env::var_os("NO_COLOR").is_none_or(|value| value.is_empty()) {
            assert!(ansi.contains("\x1b[38;2;7;15;190m"));
        }
        let display = strip_sgr(&ansi);
        assert!(display.contains("\n\nlatest"));
        assert!(display.ends_with("message"));
        let text = Text::from(vec![Line::raw("one"), Line::default(), Line::default()]);
        assert_eq!(
            RichBridge::default().to_ansi(&Renderable::Styled(text), 80),
            "one\n\n"
        );
    }
}
