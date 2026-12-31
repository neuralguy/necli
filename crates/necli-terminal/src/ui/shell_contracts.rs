use std::{
    ops::Range,
    sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    },
};
use unicode_segmentation::GraphemeCursor;

/// One insertion rather than its spelling. Two identical labels in an editor
/// (or a label retyped after deletion) need not point at the same payload.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub(super) struct MarkerId(usize);

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) enum MarkerSource {
    Live(MarkerId),
    Recalled(Arc<str>),
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct Marker {
    source: MarkerSource,
    bytes: Range<usize>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(super) struct MarkedText {
    pub text: String,
    markers: Vec<Marker>,
}

impl MarkedText {
    pub fn plain(text: String) -> Self {
        Self {
            text,
            markers: Vec::new(),
        }
    }

    pub fn bind_history(&mut self, bytes: Range<usize>, original: Arc<str>) {
        self.markers.push(Marker {
            bytes,
            source: MarkerSource::Recalled(original),
        });
    }
}

/// Text editing state shared by input and overlays. The cursor is a byte offset at a grapheme boundary
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Buffer {
    draft: MarkedText,
    cursor: usize,
    pub suggestion: Option<String>,
    pub(crate) preferred_column: Option<usize>,
    history: Vec<MarkedText>,
    history_index: Option<usize>,
    saved_draft: Option<MarkedText>,
}

impl Buffer {
    pub fn from_text(text: impl Into<String>) -> Self {
        let text = text.into();
        let cursor = text.len();
        Self {
            draft: MarkedText::plain(text),
            cursor,
            ..Self::default()
        }
    }

    pub fn text(&self) -> &str {
        &self.draft.text
    }
    pub fn cursor_byte(&self) -> usize {
        self.cursor
    }
    pub fn cursor_position(&self) -> usize {
        self.text()[..self.cursor].chars().count()
    }

    pub fn set_cursor_position(&mut self, n: usize) {
        self.set_cursor_byte(
            self.text()
                .char_indices()
                .nth(n)
                .map_or(self.text().len(), |(i, _)| i),
        );
    }

    pub(crate) fn set_cursor_byte(&mut self, n: usize) {
        debug_assert!(self.text().is_char_boundary(n));
        let text = self.text();
        let mut cursor = GraphemeCursor::new(n, text.len(), true);
        self.cursor = if cursor.is_boundary(text, 0) == Ok(false) {
            cursor.next_boundary(text, 0).unwrap().unwrap_or(text.len())
        } else {
            n
        };
        self.preferred_column = None;
    }

    pub(crate) fn replace_range(&mut self, range: Range<usize>, value: &str) {
        let pos = range.start + value.len();
        self.draft.text.replace_range(range.clone(), value);
        if !range.is_empty() || !value.is_empty() {
            self.draft.markers.retain_mut(|marker| {
                if marker.bytes.end <= range.start {
                    return true;
                }
                if marker.bytes.start < range.end {
                    // Any edit inside the token permanently detaches it.
                    return false;
                }
                marker.bytes.start = marker.bytes.start - range.len() + value.len();
                marker.bytes.end = marker.bytes.end - range.len() + value.len();
                true
            });
        }
        self.set_cursor_byte(pos);
    }

    pub(super) fn insert_marker(&mut self, label: &str) -> MarkerId {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let id = MarkerId(NEXT.fetch_add(1, Ordering::Relaxed));
        let start = self.cursor;
        self.insert_text(label);
        let index = self
            .draft
            .markers
            .partition_point(|m| m.bytes.start < start);
        self.draft.markers.insert(
            index,
            Marker {
                source: MarkerSource::Live(id),
                bytes: start..start + label.len(),
            },
        );
        id
    }

    pub(super) fn markers(&self) -> impl Iterator<Item = (&MarkerSource, Range<usize>)> {
        self.draft
            .markers
            .iter()
            .map(|m| (&m.source, m.bytes.clone()))
    }

    /// Session changes keep the user's visible draft, but not any implicit
    /// payloads it used to own, including a draft saved while browsing history.
    pub(super) fn detach_payloads(&mut self) {
        self.draft.markers.clear();
        if let Some(saved) = &mut self.saved_draft {
            saved.markers.clear();
        }
    }

    pub(super) fn live_markers(&self) -> impl Iterator<Item = MarkerId> + '_ {
        self.draft
            .markers
            .iter()
            .chain(self.saved_draft.iter().flat_map(|draft| &draft.markers))
            .filter_map(|m| match m.source {
                MarkerSource::Live(id) => Some(id),
                MarkerSource::Recalled(_) => None,
            })
    }

    pub fn insert_text(&mut self, value: &str) {
        self.replace_range(self.cursor..self.cursor, value);
    }

    pub(crate) fn update_suggestion(&mut self) {
        let last = self.text().rsplit('\n').next().unwrap_or_default();
        self.suggestion = if last.trim().is_empty() {
            None
        } else {
            // Prompt-toolkit scans most recent history first, most recent
            // line of each multiline entry first.
            self.history
                .iter()
                .rev()
                .flat_map(|entry| entry.text.rsplit('\n'))
                .find_map(|line| line.strip_prefix(last).filter(|tail| !tail.is_empty()))
                .map(str::to_owned)
        };
    }

    pub fn set_history(&mut self, history: Vec<String>) {
        self.set_marked_history(history.into_iter().map(MarkedText::plain).collect());
    }

    pub(super) fn set_marked_history(&mut self, history: Vec<MarkedText>) {
        self.history = history;
        self.history_index = None;
        self.saved_draft = None;
    }

    pub(super) fn finish_unsaved_submission(&mut self, text: String) {
        self.history.push(MarkedText::plain(text));
        *self = Self {
            history: std::mem::take(&mut self.history),
            ..Self::default()
        };
    }

    /// Distance from the newest history entry, and the number of entries.
    pub fn history_position(&self) -> Option<(usize, usize)> {
        let index = self.history_index?;
        let total = self.history.len();
        (index < total).then(|| (total - index, total))
    }

    pub(crate) fn history_step(&mut self, forward: bool) {
        if forward {
            if let Some(i) = self.history_index {
                if i + 1 == self.history.len() {
                    self.draft = self.saved_draft.take().unwrap_or_default();
                    self.history_index = None;
                } else {
                    self.draft = self.history[i + 1].clone();
                    self.history_index = Some(i + 1);
                }
                self.set_cursor_byte(self.text().find('\n').unwrap_or(self.text().len()));
            }
        } else if let Some(i) = self
            .history_index
            .unwrap_or(self.history.len())
            .checked_sub(1)
        {
            if self.history_index.is_none() {
                self.saved_draft = Some(std::mem::take(&mut self.draft));
            }
            self.draft = self.history[i].clone();
            self.history_index = Some(i);
            self.set_cursor_byte(self.text().len());
        }
    }
}

/// Only the editing buffers and redraw request exposed to UI primitives.
pub trait ShellBufferHost {
    fn input_buffer(&mut self) -> &mut Buffer;
    fn overlay_buffer(&mut self) -> &mut Buffer;
    fn invalidate(&mut self);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detaching_payloads_keeps_the_visible_editor_and_saved_draft_only() {
        let mut buffer = Buffer::from_text("[paste]");
        buffer.draft.bind_history(0..7, Arc::from("old session"));
        buffer.set_marked_history(vec![buffer.draft.clone()]);
        buffer.history_step(false);
        assert_eq!(buffer.markers().count(), 1);
        buffer.detach_payloads();
        assert_eq!(buffer.markers().count(), 0);
        buffer.history_step(true);
        assert_eq!(buffer.markers().count(), 0);
        assert_eq!(buffer.text(), "[paste]");
    }
}
