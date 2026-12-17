use ratatui::style::Style;
use std::{
    collections::{BTreeMap, VecDeque},
    sync::{Arc, LazyLock, Mutex},
};
use unicode_general_category::{get_general_category, GeneralCategory};
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

pub fn visible_width(text: &str) -> usize {
    if text.bytes().all(|b| (0x20..=0x7e).contains(&b)) {
        return text.len();
    }
    text.graphemes(true)
        .filter(|s| !s.chars().all(char::is_control))
        // Unicode 16 made trigrams and hexagrams wide. unicode-width
        // 0.2.0 still reports one; the wcwidth used by the source counts
        // two, including the plan icon in the theme and help menus.
        .map(|s| match s.chars().next() {
            Some('\u{2630}'..='\u{2637}' | '\u{4dc0}'..='\u{4dff}') => 2,
            _ => UnicodeWidthStr::width(s),
        })
        .sum()
}

pub fn clip_visible(text: &str, width: usize, tail: &str) -> String {
    if width == 0 {
        return String::new();
    }
    if visible_width(text) <= width {
        return text.into();
    }
    let Some(limit) = width.checked_sub(visible_width(tail)) else {
        return String::new();
    };
    let mut out = String::new();
    let mut used = 0;
    for g in text.graphemes(true) {
        let w = visible_width(g);
        if used + w > limit {
            break;
        }
        used += w;
        out.push_str(g);
    }
    out.push_str(tail);
    out
}

pub fn wrap_visible(text: &str, width: usize) -> Vec<String> {
    wrap_visible_groups(text, width, std::iter::empty())
}

pub(super) fn wrap_visible_groups(
    text: &str,
    width: usize,
    groups: impl Iterator<Item = (usize, usize)>,
) -> Vec<String> {
    let mut groups = groups.peekable();
    let width = width.max(1);
    let mut result = Vec::new();
    let mut current = String::new();
    let mut used = 0;
    for (offset, g) in text.grapheme_indices(true) {
        let w = visible_width(g);
        let needed = groups
            .next_if(|&(start, _)| start == offset)
            .map_or(w, |(_, cells)| cells.min(width));
        if !current.is_empty() && used + needed > width {
            result.push(std::mem::take(&mut current));
            used = 0;
        }
        current.push_str(g);
        used += w;
    }
    result.push(current);
    result
}

/// Prompt-toolkit wraps a status preview at the physical column, including
/// spaces at the beginning of a continuation. A paragraph word wrap would
/// discard that space or move the last whole word onto the next line.
pub(crate) fn physical_lines(
    line: ratatui::text::Line<'static>,
    width: usize,
) -> Vec<ratatui::text::Line<'static>> {
    use ratatui::text::{Line, Span};
    let mut row = Line::default().style(line.style);
    let mut used = 0;
    let mut output = Vec::new();
    for span in line.spans {
        let mut start = 0;
        for (offset, g) in span.content.grapheme_indices(true) {
            let cells = visible_width(g);
            if used > 0 && used + cells > width.max(1) {
                if offset > start {
                    row.push_span(Span::styled(
                        span.content[start..offset].to_owned(),
                        span.style,
                    ));
                }
                output.push(row);
                row = Line::default().style(line.style);
                start = offset;
                used = 0;
            }
            used += cells;
        }
        row.push_span(Span::styled(span.content[start..].to_owned(), span.style));
    }
    output.push(row);
    output
}

/// Rich's ordinary Text wraps whole words, unlike the editable prompt (which
/// inserts cursor padding) or no-wrap headings (which simply crop). Offsets
/// are UTF-8 byte ranges so that style spans can be split without re-styling.
pub(crate) fn rich_line_ranges(text: &str, width: usize) -> Vec<std::ops::Range<usize>> {
    let width = width.max(1);
    let mut breaks = vec![0];
    let mut used = 0;
    let mut pos = 0;
    while pos < text.len() {
        let rest = text[pos..].trim_start();
        if rest.is_empty() {
            break;
        }
        let end = rest.find(char::is_whitespace).unwrap_or(rest.len());
        let next = text.len() - rest[end..].trim_start().len();
        let word = &text[pos..next];
        let length = visible_width(word.trim_end());
        if length > width {
            // A word wider than an empty column, e.g. a long cwd, starts
            // on its own line and then folds across as many rows as needed.
            if pos > 0 {
                breaks.push(pos);
            }
            used = 0;
            for (offset, g) in word.grapheme_indices(true) {
                let cells = visible_width(g);
                if used > 0 && used + cells > width {
                    breaks.push(pos + offset);
                    used = 0;
                }
                used += cells;
            }
        } else {
            if used > 0 && used + length > width {
                breaks.push(pos);
                used = 0;
            }
            used += visible_width(word);
        }
        pos = next;
    }
    breaks.push(text.len());
    breaks
        .windows(2)
        .map(|p| {
            let line = &text[p[0]..p[1]];
            let length = if visible_width(line) > width {
                clip_visible(line, width, "").len()
            } else {
                line.len()
            };
            p[0]..p[0] + length
        })
        .collect()
}

pub(crate) fn rich_wrapped_line(
    line: &ratatui::text::Line<'_>,
    width: usize,
) -> Vec<ratatui::text::Line<'static>> {
    use ratatui::text::{Line, Span};
    let plain = line.to_string();
    // Ranges are monotonic. A long highlighted row can contain thousands
    // of tokens; don't rescan its entire prefix after every soft wrap.
    let mut spans = line.spans.iter().peekable();
    let mut offset = 0;
    rich_line_ranges(&plain, width)
        .into_iter()
        .map(|range| {
            let mut row = Line::default().style(line.style);
            while let Some(span) = spans.peek() {
                let start = offset.max(range.start);
                let next = offset + span.content.len();
                let end = next.min(range.end);
                if start < end {
                    row.push_span(Span::styled(plain[start..end].to_owned(), span.style));
                }
                if next > range.end {
                    break;
                }
                offset = next;
                spans.next();
            }
            row
        })
        .collect()
}

#[cfg(test)]
mod rich_wrap_tests {
    use super::*;
    use ratatui::{
        style::Stylize,
        text::{Line, Span},
    };

    #[test]
    fn wrapped_spans_cross_many_breaks_and_clipped_whitespace() {
        let row = Line::from(vec![
            Span::raw("ab").bold(),
            Span::raw("cdefgh     ").italic(),
            Span::raw("界").bold(),
            Span::raw("x").italic(),
        ]);
        let wrapped = rich_wrapped_line(&row, 4);
        let visible = wrapped
            .iter()
            .flat_map(|line| &line.spans)
            .flat_map(|span| {
                span.content
                    .chars()
                    .filter(|c| !c.is_whitespace())
                    .map(|c| (c, span.style))
            })
            .collect::<Vec<_>>();
        let original = row
            .spans
            .iter()
            .flat_map(|span| {
                span.content
                    .chars()
                    .filter(|c| !c.is_whitespace())
                    .map(|c| (c, span.style))
            })
            .collect::<Vec<_>>();
        assert_eq!(visible, original);
        assert!(wrapped.iter().all(|line| line.width() <= 4));
    }

    #[test]
    fn rich_wrap_preserves_leading_indent_and_spans_across_breaks() {
        let row = Line::from(vec![
            Span::raw("  Press "),
            Span::raw("ctrl+d").bold(),
            Span::raw(" to exit"),
        ]);
        let lines = rich_wrapped_line(&row, 14);
        assert_eq!(
            lines.iter().map(ToString::to_string).collect::<Vec<_>>(),
            ["  Press ctrl+d", "to exit"]
        );
        assert!(lines[0].spans[1]
            .style
            .add_modifier
            .contains(ratatui::style::Modifier::BOLD));
        let row = Line::raw("cwd  /abc/defghij");
        assert_eq!(
            rich_wrapped_line(&row, 6)
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>(),
            ["cwd  ", "/abc/d", "efghij"]
        );
    }
}

// Keep wrapped editing/navigation measurements bounded even during a long
// typing sequence. A hit borrows the text key and shares its width vector.
struct TextCache<T> {
    entries: VecDeque<(String, usize, T)>,
    limit: usize,
}
impl<T: Clone> TextCache<T> {
    fn new(limit: usize) -> Self {
        Self {
            entries: VecDeque::new(),
            limit,
        }
    }
    fn position(&self, text: &str, width: usize) -> Option<usize> {
        self.entries
            .iter()
            .position(|(stored, cols, _)| stored == text && *cols == width)
    }
    fn get(&mut self, text: &str, width: usize) -> Option<T> {
        let position = self.position(text, width)?;
        let entry = self.entries.remove(position)?;
        let value = entry.2.clone();
        self.entries.push_back(entry);
        Some(value)
    }
    fn remember(&mut self, text: &str, width: usize, value: T) {
        if let Some(position) = self.position(text, width) {
            self.entries.remove(position);
        } else if self.entries.len() == self.limit {
            self.entries.pop_front();
        }
        self.entries.push_back((text.into(), width, value));
    }
}
type WrapData = (BTreeMap<usize, usize>, Vec<usize>);
static WRAP_DATA: LazyLock<Mutex<TextCache<Arc<WrapData>>>> =
    LazyLock::new(|| Mutex::new(TextCache::new(32)));
static WRAP_ROWS: LazyLock<Mutex<TextCache<usize>>> =
    LazyLock::new(|| Mutex::new(TextCache::new(8)));
const MAX_CACHE_KEY_BYTES: usize = 32 * 1024;

#[doc(hidden)]
pub fn wrap_cache_sizes() -> (usize, usize) {
    (
        WRAP_DATA
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .entries
            .len(),
        WRAP_ROWS
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .entries
            .len(),
    )
}

pub fn codepoint_widths(text: &str) -> Vec<usize> {
    if text.bytes().all(|b| (0x20..=0x7e).contains(&b)) {
        return vec![1; text.len()];
    }
    let mut widths = Vec::new();
    for g in text.graphemes(true) {
        widths.push(visible_width(g));
        widths.extend(std::iter::repeat_n(0, g.chars().count() - 1));
    }
    widths
}

fn word_wrap_data(text: &str, width: usize) -> Arc<WrapData> {
    let width = width.max(1);
    if let Some(data) = WRAP_DATA
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .get(text, width)
    {
        return data;
    }
    let data = Arc::new(compute_word_wrap_data(text, width));
    if text.len() <= MAX_CACHE_KEY_BYTES {
        WRAP_DATA
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remember(text, width, data.clone());
    }
    data
}

fn compute_word_wrap_data(text: &str, width: usize) -> WrapData {
    let width = width.max(1);
    let mut pad = BTreeMap::new();
    let chars = text.chars().collect::<Vec<_>>();
    if text.bytes().all(|b| (0x20..=0x7e).contains(&b)) {
        let (mut occupied, mut last_end, mut end) = (0, 0, 0);
        while end < chars.len() {
            if chars[end].is_whitespace() {
                end += 1;
                continue;
            }
            let start = end;
            while end < chars.len() && !chars[end].is_whitespace() {
                end += 1;
            }
            occupied += start - last_end;
            let col = if occupied == 0 {
                0
            } else {
                (occupied - 1) % width + 1
            };
            let word = end - start;
            if col > 0 && word <= width && col + word > width && col < width {
                pad.insert(start, width - col);
                occupied += width - col;
            }
            occupied += word;
            last_end = end;
        }
        return (pad, vec![1; chars.len()]);
    }
    let widths = codepoint_widths(text);
    let mut col = 0;
    for (i, &c) in chars.iter().enumerate() {
        if !c.is_whitespace() && (i == 0 || chars[i - 1].is_whitespace()) {
            let word: String = chars[i..]
                .iter()
                .take_while(|c| !c.is_whitespace())
                .collect();
            let word_width = visible_width(&word);
            if col > 0 && word_width <= width && col + word_width > width {
                if width > col {
                    pad.insert(i, width - col);
                }
                col = width;
            }
        }
        let w = widths[i];
        if col + w > width {
            col = 0;
        }
        col += w;
    }
    (pad, widths)
}

pub fn word_wrap_padding(text: &str, width: usize) -> BTreeMap<usize, usize> {
    word_wrap_data(text, width).0.clone()
}

pub fn wrapped_cursor_position(
    text: &str,
    cursor_position: usize,
    width: usize,
    direction: isize,
) -> Option<usize> {
    let width = width.max(1);
    let (mut row, mut col, mut count) = (0usize, 0usize, 0usize);
    let total = text.chars().count();
    let mut pos = Vec::new();
    for line in text.split('\n') {
        let data = word_wrap_data(line, width);
        let (padding, widths) = data.as_ref();
        for (i, &w) in widths.iter().enumerate() {
            col += padding.get(&i).copied().unwrap_or(0);
            if col >= width {
                row += col / width;
                col %= width;
            }
            if col + w > width {
                row += 1;
                col = 0;
            }
            pos.push((row, col));
            col += w;
            count += 1;
        }
        if col >= width {
            row += col / width;
            col %= width;
        }
        pos.push((row, col));
        if count < total {
            count += 1;
            row += 1;
            col = 0;
        }
    }
    let &(row, col) = pos.get(cursor_position)?;
    let target = row.checked_add_signed(direction)?;
    pos.iter()
        .enumerate()
        .filter(|(_, (r, _))| *r == target)
        .min_by_key(|(i, (_, c))| (c.abs_diff(col), *i))
        .map(|(i, _)| i)
}

pub fn word_wrapped_rows(text: &str, width: usize) -> usize {
    let width = width.max(1);
    if let Some(rows) = WRAP_ROWS
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .get(text, width)
    {
        return rows;
    }
    let rows = compute_wrapped_rows(text, width);
    if text.len() <= MAX_CACHE_KEY_BYTES {
        WRAP_ROWS
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remember(text, width, rows);
    }
    rows
}

fn compute_wrapped_rows(text: &str, width: usize) -> usize {
    let data = word_wrap_data(text, width);
    let (padding, widths) = data.as_ref();
    if text.bytes().all(|b| (0x20..=0x7e).contains(&b)) {
        return (text.len() + padding.values().sum::<usize>())
            .div_ceil(width)
            .max(1);
    }
    let mut rows = 1;
    let mut col = 0;
    for (i, &w) in widths.iter().enumerate() {
        col += padding.get(&i).copied().unwrap_or(0);
        if col + w > width {
            rows += 1;
            col = 0;
        }
        col += w;
    }
    rows
}

/// Styled one-codepoint display fragment with positional maps back to the source.
pub type Fragment = (Style, char);

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Transformation {
    pub fragments: Vec<Fragment>,
    pub source_to_display: Vec<usize>,
    pub display_to_source: Vec<usize>,
}

pub struct StandaloneMarkProcessor;
impl StandaloneMarkProcessor {
    pub fn apply_transformation(&self, fragments: &[Fragment]) -> Transformation {
        let precede = fragments.first().is_some_and(|(_, ch)| {
            matches!(
                get_general_category(*ch),
                GeneralCategory::NonspacingMark
                    | GeneralCategory::EnclosingMark
                    | GeneralCategory::SpacingMark
            )
        });
        let d = usize::from(precede);
        let mut out = Vec::with_capacity(fragments.len() + d);
        if precede {
            out.push((fragments[0].0, '◌'));
        }
        out.extend_from_slice(fragments);
        Transformation {
            fragments: out,
            source_to_display: (d..=fragments.len() + d).collect(),
            display_to_source: (0..=fragments.len() + d)
                .map(|p| p.saturating_sub(d))
                .collect(),
        }
    }
}

pub struct WordWrapProcessor;
impl WordWrapProcessor {
    pub fn apply_transformation(&self, fragments: &[Fragment], width: usize) -> Transformation {
        let width = width.max(1);
        let text = fragments.iter().map(|(_, ch)| ch).collect::<String>();
        let data = word_wrap_data(&text, width);
        let (padding, widths) = data.as_ref();
        let mut result = Vec::new();
        let mut source_to_display = Vec::new();
        let mut display_to_source = Vec::new();
        let mut col = 0;
        for (index, &f) in fragments.iter().enumerate() {
            source_to_display.push(result.len());
            if let Some(&pad) = padding.get(&index) {
                result.extend(std::iter::repeat_n((f.0, ' '), pad));
                display_to_source.extend(std::iter::repeat_n(index, pad));
                col = width;
            }
            let w = widths[index];
            if col + w > width {
                col = 0;
            }
            result.push(f);
            display_to_source.push(index);
            col += w;
        }
        source_to_display.push(result.len());
        display_to_source.push(fragments.len());
        Transformation {
            fragments: result,
            source_to_display,
            display_to_source,
        }
    }
}

/// Layout editable fragments after applying the original standalone-mark and
/// display-only word padding processors. The source cursor counts codepoints,
/// whereas the returned x/y point is measured in terminal cells.
pub(super) fn input_rows(
    input: ratatui::text::Text<'_>,
    logical_rows: usize,
    source_cursor: Option<usize>,
    suggestion: Option<(&str, Style)>,
    width: usize,
    height: usize,
) -> (Vec<ratatui::text::Line<'static>>, Option<(u16, u16)>) {
    use ratatui::text::{Line, Span};
    let width = width.max(1);
    let mut rows = Vec::new();
    let mut cursor = None;
    let mut offset = 0;
    let mut lines = input.lines.into_iter();
    for logical in 0..logical_rows {
        let line = lines.next().unwrap_or_default();
        let base = input.style.patch(line.style);
        let tokens = line
            .spans
            .iter()
            .flat_map(|span| {
                let style = base.patch(span.style);
                span.content.chars().map(move |ch| (style, ch))
            })
            .collect::<Vec<_>>();
        let count = tokens.len();
        let normalized = StandaloneMarkProcessor.apply_transformation(&tokens);
        let mut wrapped = WordWrapProcessor.apply_transformation(&normalized.fragments, width);
        let index = source_cursor
            .and_then(|i| i.checked_sub(offset))
            .and_then(|i| normalized.source_to_display.get(i))
            .and_then(|&i| wrapped.source_to_display.get(i))
            .copied();
        if logical + 1 == logical_rows {
            if let Some((text, style)) = suggestion {
                wrapped.fragments.extend(text.chars().map(|ch| (style, ch)));
            }
        }
        let text = wrapped
            .fragments
            .iter()
            .map(|(_, ch)| ch)
            .collect::<String>();
        let mut col = 0;
        let mut span = Line::default();
        let mut pos = 0;
        for g in text.graphemes(true) {
            if index == Some(pos) && col < width {
                cursor = Some((col, rows.len()));
            }
            let cells = visible_width(g);
            if col + cells > width {
                if col != 0 {
                    rows.push(std::mem::take(&mut span));
                }
                col = 0;
                if index == Some(pos) && cursor.is_none() {
                    cursor = Some((col, rows.len()));
                }
            }
            let n = g.chars().count();
            if cells <= width {
                let style = wrapped.fragments[pos].0;
                if let Some(last) = span.spans.last_mut().filter(|last| last.style == style) {
                    last.content.to_mut().push_str(g);
                } else {
                    span.push_span(Span::styled(g.to_owned(), style));
                }
                if index.is_some_and(|i| pos < i && i < pos + n) {
                    cursor = Some(((col + cells).min(width - 1), rows.len()));
                }
                col += cells;
            }
            pos += n;
        }
        if index == Some(pos) {
            // The phantom end-of-buffer cell on an exact column boundary
            // does not occupy a new row in prompt-toolkit. Keep the final
            // physical line; the caller handles the off-viewport caret.
            cursor = Some((col, rows.len()));
        }
        rows.push(span);
        offset += count + 1;
    }
    let top = cursor.map_or(0, |(_, y)| (y + 1).saturating_sub(height));
    (
        rows.into_iter().skip(top).take(height).collect(),
        cursor
            .filter(|_| height > 0)
            .map(|(x, y)| (x as u16, (y - top) as u16)),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn clips_and_wraps_graphemes_not_bytes() {
        assert_eq!(visible_width("☷ Plan"), 7);
        let status = physical_lines(ratatui::text::Line::raw("AB界 x"), 4);
        assert_eq!(status[0].to_string(), "AB界");
        assert_eq!(status[1].to_string(), " x");
        assert_eq!(visible_width("a界e\u{301}"), 4);
        assert_eq!(clip_visible("a界e\u{301}", 3, "…"), "a…");
        assert_eq!(wrap_visible("a界e\u{301}", 2), ["a", "界", "e\u{301}"]);
    }
    #[test]
    fn editable_rows_match_padding_before_a_word_and_keep_the_cursor() {
        use ratatui::text::Text;
        let (rows, pos) = input_rows(Text::raw("one three\n界a"), 2, Some(12), None, 7, 3);
        assert_eq!(
            rows.iter().map(ToString::to_string).collect::<Vec<_>>(),
            ["one    ", "three", "界a"]
        );
        assert_eq!(pos, Some((3, 2)));
        let (rows, pos) = input_rows(Text::raw("12345"), 1, Some(5), None, 5, 1);
        assert_eq!(rows[0].to_string(), "12345");
        assert_eq!(pos, Some((5, 0)));
        let (rows, pos) = input_rows(Text::raw("\u{0301}x"), 1, Some(0), None, 5, 1);
        assert_eq!(rows[0].to_string(), "◌\u{0301}x");
        assert_eq!(pos, Some((1, 0)));
    }

    #[test]
    fn wrap_padding_and_cursor_stay_in_source_space() {
        assert_eq!(word_wrap_padding("ab cd", 4), BTreeMap::from([(3, 1)]));
        assert_eq!(word_wrapped_rows("ab cd", 4), 2);
        assert_eq!(wrapped_cursor_position("ab cd", 0, 4, 1), Some(3));
        let style = Style::default();
        let fragments = "ab cd".chars().map(|ch| (style, ch)).collect::<Vec<_>>();
        let output = WordWrapProcessor.apply_transformation(&fragments, 4);
        assert_eq!(
            output
                .fragments
                .iter()
                .map(|(_, ch)| ch)
                .collect::<String>(),
            "ab  cd"
        );
        let standalone = StandaloneMarkProcessor.apply_transformation(&[(style, '\u{301}')]);
        assert_eq!(standalone.source_to_display, [1, 2]);
        assert_eq!(standalone.display_to_source, [0, 0, 1]);
    }
}
