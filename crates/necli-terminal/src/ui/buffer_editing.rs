use super::shell_contracts::{Buffer, ShellBufferHost};
use crossterm::event::{KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use ratatui::{
    buffer::Buffer as FrameBuffer,
    layout::Rect,
    style::Style,
    widgets::{Paragraph, Widget},
};
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

fn line_start(s: &str, at: usize) -> usize {
    s[..at].rfind('\n').map_or(0, |i| i + 1)
}
fn line_end(s: &str, at: usize) -> usize {
    s[at..].find('\n').map_or(s.len(), |i| i + at)
}

fn starts_of_words(s: &str) -> impl Iterator<Item = usize> + '_ {
    let mut previous_is_space = true;
    s.grapheme_indices(true).filter_map(move |(offset, g)| {
        let space = g.starts_with(char::is_whitespace);
        let start = previous_is_space && !space;
        previous_is_space = space;
        start.then_some(offset)
    })
}

pub fn edit_buffer_key(buf: &mut Buffer, key: &str) -> bool {
    let p = buf.cursor_byte();
    let text = buf.text();
    let begin = line_start(text, p);
    let end = line_end(text, p);
    let previous = || {
        text[..p]
            .grapheme_indices(true)
            .next_back()
            .map_or(p, |(i, _)| i)
    };
    let next = || text[p..].graphemes(true).next().map_or(p, |g| p + g.len());
    let previous_word = || starts_of_words(&text[..p]).last().unwrap_or(0);
    let next_word = || starts_of_words(text).find(|&i| i > p).unwrap_or(text.len());
    match key {
        "left" => buf.set_cursor_byte(previous().max(begin)),
        "right" => buf.set_cursor_byte(next().min(end)),
        "home" | "c-a" => buf.set_cursor_byte(begin),
        "end" | "c-e" => buf.set_cursor_byte(end),
        "c-left" => buf.set_cursor_byte(previous_word()),
        "c-right" => buf.set_cursor_byte(next_word()),
        "backspace" => buf.replace_range(previous()..p, ""),
        "delete" => buf.replace_range(p..next(), ""),
        "c-delete" => buf.replace_range(p..next_word(), ""),
        "a-backspace" | "c-backspace" => buf.replace_range(previous_word()..p, ""),
        "c-w" | "c-u" => buf.replace_range(begin..p, ""),
        "c-k" => buf.replace_range(p..end, ""),
        "space" => buf.insert_text(" "),
        "up" | "down" => {
            let going_down = key == "down";
            let column = buf.preferred_column.unwrap_or_else(|| {
                text[begin..p]
                    .graphemes(true)
                    .map(UnicodeWidthStr::width)
                    .sum()
            });
            let next_line = if going_down {
                (end < text.len()).then_some(end + 1)
            } else {
                begin.checked_sub(1).map(|bound| line_start(text, bound))
            };
            if let Some(start) = next_line {
                let new_end = line_end(text, start);
                let mut cells = 0;
                let mut dst = start;
                for g in text[start..new_end].graphemes(true) {
                    cells += g.width();
                    if cells > column {
                        break;
                    }
                    dst += g.len();
                }
                buf.set_cursor_byte(dst);
                buf.preferred_column = Some(column);
            } else {
                buf.history_step(going_down);
            }
        }
        _ => return false,
    }
    true
}

pub fn default_buffer_key(shell: &mut dyn ShellBufferHost, key: &str) {
    let buf = shell.input_buffer();
    if key == "right" && buf.cursor_byte() == buf.text().len() {
        if let Some(s) = buf.suggestion.clone().filter(|s| !s.is_empty()) {
            buf.insert_text(&s);
            return;
        }
    }
    edit_buffer_key(buf, key);
}

/// Map Crossterm's key events to the original normalized editing operations.
pub fn editing_key(event: KeyEvent) -> Option<&'static str> {
    if event.kind == KeyEventKind::Release {
        return None;
    }
    let ctrl = event.modifiers.contains(KeyModifiers::CONTROL);
    let alt = event.modifiers.contains(KeyModifiers::ALT);
    Some(match (event.code, ctrl, alt) {
        (KeyCode::Left, true, _) => "c-left",
        (KeyCode::Right, true, _) => "c-right",
        (KeyCode::Backspace, true, _) => "c-backspace",
        (KeyCode::Backspace, _, true) => "a-backspace",
        (KeyCode::Delete, true, _) => "c-delete",
        (KeyCode::Char('a'), true, _) => "c-a",
        (KeyCode::Char('e'), true, _) => "c-e",
        (KeyCode::Char('u'), true, _) => "c-u",
        (KeyCode::Char('w'), true, _) => "c-w",
        (KeyCode::Char('k'), true, _) => "c-k",
        (KeyCode::Left, _, _) => "left",
        (KeyCode::Right, _, _) => "right",
        (KeyCode::Up, _, _) => "up",
        (KeyCode::Down, _, _) => "down",
        (KeyCode::Home, _, _) => "home",
        (KeyCode::End, _, _) => "end",
        (KeyCode::Backspace, _, _) => "backspace",
        (KeyCode::Delete, _, _) => "delete",
        (KeyCode::Char(' '), false, false) => "space",
        _ => return None,
    })
}

/// Render the focused input in a native Ratatui buffer, keeping its cursor on-screen.
pub struct BufferWidget<'a> {
    pub buffer: &'a Buffer,
    pub style: Style,
}

/// Scroll by terminal cells, never by scalar values or bytes. When the left
/// edge cuts through a wide glyph, keep its final cell blank so the following
/// characters stay aligned with the caret.
fn push_scrolled_line(visible: &mut String, line: &str, offset: usize) {
    if offset == 0 {
        visible.push_str(line);
        return;
    }
    let mut skipped = 0;
    for (index, grapheme) in line.grapheme_indices(true) {
        skipped += grapheme.width();
        if skipped >= offset {
            visible.extend(std::iter::repeat_n(' ', skipped - offset));
            visible.push_str(&line[index + grapheme.len()..]);
            return;
        }
    }
}

impl BufferWidget<'_> {
    pub fn view(&self, area: Rect) -> (String, Option<(u16, u16)>) {
        if area.is_empty() {
            return (String::new(), None);
        }
        let offset = self.buffer.cursor_byte();
        let before = &self.buffer.text()[..offset];
        let row = before.bytes().filter(|&b| b == b'\n').count();
        let line = before.rsplit('\n').next().unwrap_or("");
        let col: usize = line.graphemes(true).map(UnicodeWidthStr::width).sum();
        let yoffset = (row + 1).saturating_sub(area.height as usize);
        let xoffset = (col + 1).saturating_sub(area.width as usize);
        let mut visible = String::new();
        for (index, line) in self
            .buffer
            .text()
            .split('\n')
            .skip(yoffset)
            .take(area.height as usize)
            .enumerate()
        {
            if index != 0 {
                visible.push('\n');
            }
            push_scrolled_line(&mut visible, line, xoffset);
        }
        let p = (
            area.x.saturating_add((col - xoffset) as u16),
            area.y.saturating_add((row - yoffset) as u16),
        );
        (visible, Some(p))
    }

    pub(super) fn render_with_cursor(
        self,
        area: Rect,
        buf: &mut FrameBuffer,
    ) -> Option<(u16, u16)> {
        let (visible, cursor) = self.view(area);
        Paragraph::new(visible).style(self.style).render(area, buf);
        cursor
    }
}

impl Widget for BufferWidget<'_> {
    fn render(self, area: Rect, buf: &mut FrameBuffer) {
        self.render_with_cursor(area, buf);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn horizontal_scroll_uses_complete_graphemes_and_preserves_caret_alignment() {
        for (text, width, expected) in [
            ("界X", 3, " X"),
            ("e\u{301}X", 2, "X"),
            ("👩‍💻X", 2, "X"),
            ("Ж界X", 3, " X"),
        ] {
            let buffer = Buffer::from_text(text);
            let widget = BufferWidget {
                buffer: &buffer,
                style: Style::default(),
            };
            let area = Rect::new(4, 6, width, 1);
            assert_eq!(
                widget.view(area),
                (expected.into(), Some((area.right() - 1, 6)))
            );
            let mut cells = FrameBuffer::empty(area);
            assert_eq!(
                widget.render_with_cursor(area, &mut cells),
                Some((area.right() - 1, 6))
            );
            assert_eq!(cells[(area.right() - 2, 6)].symbol(), "X");
        }
    }

    #[test]
    fn edits_whole_graphemes_and_preserves_cell_columns() {
        for g in ["e\u{301}", "👩‍💻", "🇦🇲", "نَ", "👍🏽"] {
            let mut b = Buffer::from_text(format!("A{g}"));
            edit_buffer_key(&mut b, "left");
            b.insert_text("X");
            assert_eq!(b.text(), format!("AX{g}"));
            edit_buffer_key(&mut b, "right");
            edit_buffer_key(&mut b, "backspace");
            assert_eq!(b.text(), "AX");
            b.insert_text(g);
            edit_buffer_key(&mut b, "left");
            edit_buffer_key(&mut b, "delete");
            assert_eq!(b.text(), "AX");
        }
        let mut b = Buffer::from_text("👩💻");
        edit_buffer_key(&mut b, "left");
        b.insert_text("\u{200d}");
        assert_eq!(b.cursor_byte(), b.text().len());
        edit_buffer_key(&mut b, "backspace");
        assert_eq!(b.text(), "");
    }

    #[test]
    fn edits_unicode_and_keeps_cursor_visible_when_resized() {
        let mut b = Buffer::from_text("один два\n字Z");
        edit_buffer_key(&mut b, "left");
        let a = Rect::new(0, 0, 1, 1);
        let widget = BufferWidget {
            buffer: &b,
            style: Style::default(),
        };
        assert_eq!(widget.view(a), ("Z".into(), Some((0, 0))));
        edit_buffer_key(&mut b, "up");
        assert_eq!(b.cursor_position(), 2);
        edit_buffer_key(&mut b, "c-right");
        assert_eq!(b.cursor_position(), 5);
        edit_buffer_key(&mut b, "c-delete");
        assert_eq!(b.text(), "один 字Z");
    }
}
