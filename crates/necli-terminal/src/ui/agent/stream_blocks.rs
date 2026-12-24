//! Incrementally split complete Markdown blocks and keep a reversible live tail.
use super::{
    super::{
        configuration::legacy_read::current_ui_settings,
        formatting::{code_fence, escape_md_underscores, latex_to_unicode},
    },
    markdown::{inline_md, is_markdown_block, ResponseMarkdown},
    working_view::{cfg, strong},
};
use crate::core::ports::diagnostics::DiagnosticSink;
use crate::infrastructure::tools::runtime::background::monotonic;
use ratatui::text::{Line, Span};
use regex::Regex;
use serde_json::{json, Value};
use std::sync::{Arc, LazyLock};
pub const _BLOCK_ZONE: &str = "block";
static LIST: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\s*(?:[-*+]|\d+\.)\s+").unwrap());
static STANDALONE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?:#{1,6}\s|\s*(?:-{3,}|\*{3,}|_{3,})\s*$)").unwrap());
pub fn _ends_display(line: &str, delimiter: &str) -> bool {
    let mut position = 0;
    while let Some(found) = line[position..].find(delimiter) {
        let start = position + found;
        if line[..start]
            .bytes()
            .rev()
            .take_while(|b| *b == b'\\')
            .count()
            % 2
            == 0
        {
            return true;
        }
        position = start + 1;
    }
    false
}
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct _BlockSpan {
    pub start: usize,
    pub end: usize,
    pub origin: usize,
    pub first_list: bool,
    pub last_list: bool,
    pub previous: Option<Arc<_BlockSpan>>,
}
impl _BlockSpan {
    pub fn text(&self, source: &str) -> String {
        if self.previous.is_none() {
            return source[self.start..self.end].to_owned();
        }
        let mut parts = vec![];
        let mut span = Some(self);
        while let Some(current) = span {
            parts.push(&source[current.start..current.end]);
            span = current.previous.as_deref();
        }
        parts.reverse();
        parts.join("\n\n")
    }
}
#[derive(Default)]
pub struct _BlockParser {
    pub lines_read: usize,
    pub origin: usize,
    pub line_start: usize,
    pub fence_end: String,
    pub current: Option<_BlockSpan>,
    pub pending: Option<_BlockSpan>,
}
impl _BlockParser {
    pub fn _flush(&mut self, source: &str, closed: &mut Vec<_BlockSpan>) {
        let Some(mut current) = self.current.take() else {
            return;
        };
        if let Some(pending) = self.pending.take() {
            if pending.last_list && current.first_list {
                current.origin = pending.origin;
                current.first_list = false;
                if current.start == pending.end + 2 && &source[pending.end..current.start] == "\n\n"
                {
                    current.start = pending.start;
                    current.previous = pending.previous;
                } else {
                    current.previous = Some(Arc::new(pending));
                }
            } else {
                closed.push(pending)
            }
        }
        self.pending = Some(current);
    }
    pub fn _line(&mut self, source: &str, end: usize, closed: &mut Vec<_BlockSpan>) {
        self.lines_read += 1;
        let start = self.line_start;
        let line = &source[start..end];
        if let Some(current) = self.current.as_mut().filter(|_| !self.fence_end.is_empty()) {
            current.end = end;
            let marker = line.trim();
            let c = self.fence_end.chars().next().unwrap();
            let done = if matches!(c, '`' | '~') {
                marker.starts_with(&self.fence_end) && marker.trim_start_matches(c).is_empty()
            } else {
                _ends_display(marker, &self.fence_end)
            };
            if done {
                self.fence_end.clear();
                self._flush(source, closed);
            }
            return;
        }
        let fence = code_fence(line);
        let trimmed = line.trim_start_matches(' ');
        let display = match trimmed.get(..2) {
            Some("$$") if line.len() - trimmed.len() <= 3 => Some("$$"),
            Some(r"\[") if line.len() - trimmed.len() <= 3 => Some(r"\]"),
            _ => None,
        };
        if fence.is_some() || display.is_some() || STANDALONE.is_match(line) {
            self._flush(source, closed);
            self.current = Some(_BlockSpan {
                start,
                end,
                origin: start,
                ..Default::default()
            });
            if let Some((marker, _)) = fence {
                self.fence_end = marker.into();
            } else if let Some(closing) = display {
                if _ends_display(&trimmed[2..], closing) {
                    self._flush(source, closed)
                } else {
                    self.fence_end = closing.into()
                }
            } else {
                self._flush(source, closed)
            }
            return;
        }
        if line.trim().is_empty() {
            self._flush(source, closed);
            return;
        }
        let list_item = LIST.is_match(line);
        if let Some(current) = &mut self.current {
            current.end = end;
            current.last_list = list_item;
        } else {
            self.current = Some(_BlockSpan {
                start,
                end,
                origin: start,
                first_list: list_item,
                last_list: list_item,
                previous: None,
            });
        }
    }
    pub fn advance(&mut self, source: &str, from_offset: usize) -> Vec<_BlockSpan> {
        let mut closed = vec![];
        let mut from = from_offset;
        while let Some(offset) = source[from..].find('\n') {
            let end = from + offset;
            self._line(source, end, &mut closed);
            self.line_start = end + 1;
            from = self.line_start;
        }
        closed
    }
    pub fn preview(&mut self, source: &str, closed: &mut Vec<_BlockSpan>) -> Option<_BlockSpan> {
        let checkpoint = (
            self.current.clone(),
            self.pending.clone(),
            self.fence_end.clone(),
        );
        self._line(source, source.len(), closed);
        self._flush(source, closed);
        let active = self.pending.take();
        (self.current, self.pending, self.fence_end) = checkpoint;
        active
    }
    pub fn discard_before(&mut self, start: usize) {
        self.origin = start;
        if self.pending.as_ref().is_some_and(|s| s.origin < start) {
            self.pending = None;
        }
        if self.current.as_ref().is_some_and(|s| s.origin < start) {
            self.current = None;
            self.fence_end.clear();
        }
    }
}
type Lines = Vec<Line<'static>>;
pub type LatexConverter = Arc<dyn Fn(&str) -> Result<String, String> + Send + Sync>;
pub type Output = Arc<dyn Fn(Lines) + Send + Sync>;
#[derive(Default)]
pub struct BlockStreamer {
    pub diagnostics: Option<Arc<dyn DiagnosticSink>>,
    pub latex_converter: Option<LatexConverter>,
    pub output: Option<Output>,
    pub _printed_blocks: usize,
    pub _emitted_blocks: Vec<String>,
    pub _active: Option<_BlockSpan>,
    pub _live: bool,
    pub _done: bool,
    pub _emitted_any: bool,
    pub _source: String,
    pub _parser: _BlockParser,
    _live_cache: Option<(_BlockSpan, Value, Lines)>,
    pub _live_rendered_at: f64,
    pub rendered_frames: usize,
}
impl BlockStreamer {
    pub fn new(diagnostics: Option<Arc<dyn DiagnosticSink>>) -> Self {
        Self {
            diagnostics,
            ..Default::default()
        }
    }
    pub fn _print_block(&mut self, text: &str, first: bool, width: usize) {
        if text.trim().is_empty() {
            return;
        }
        let shell = super::shell_scope::get_shell();
        if let Some(output) = self
            .output
            .as_ref()
            .or_else(|| shell.as_ref().map(|s| &s.print_static))
        {
            let mut lines = self._make_renderable(text, first, width);
            // A Markdown block is not a blank Rich Text, even if its own
            // first or last painted row is empty (quote, table, rule).
            // Preserve a separate semantic gap between successive blocks.
            if self._emitted_any {
                lines.insert(0, Line::default())
            }
            output(lines);
        }
        self._emitted_any = true;
    }
    pub fn _make_renderable(&self, text: &str, first: bool, width: usize) -> Lines {
        if text.trim().is_empty() {
            return vec![Line::default()];
        }
        let converter = self
            .latex_converter
            .as_deref()
            .map(|f| f as &dyn Fn(&str) -> Result<String, String>);
        let body = latex_to_unicode(text, converter, true).unwrap_or_else(|e| {
            if let Some(diagnostics) = &self.diagnostics {
                diagnostics.record(
                    "debug",
                    "ui.stream.markdown_render_failed",
                    "Stream Markdown rendering failed",
                    json!({"error":e,"error_type":"ValueError"})
                        .as_object()
                        .unwrap(),
                );
            }
            text.into()
        });
        let md = |s: &str| ResponseMarkdown::new(&escape_md_underscores(s), false).render(width);
        if !first {
            return md(&body);
        }
        let stripped = body.trim_start_matches('\n').trim_end();
        let (head, rest) = stripped.split_once('\n').unwrap_or((stripped, ""));
        let rest = rest.trim_start_matches('\n');
        let mut header = Self::response_header();
        if !head.is_empty() && !is_markdown_block(head, rest) {
            header.spans.extend(inline_md(head).spans);
            let mut lines = vec![header];
            if !rest.is_empty() {
                lines.extend(md(rest))
            }
            lines
        } else {
            let mut lines = vec![header];
            lines.extend(md(&body));
            lines
        }
    }
    fn response_header() -> Line<'static> {
        Line::from(Span::styled(
            format!("{} ", cfg("symbols.active")),
            strong("success"),
        ))
    }
    pub fn _start_live(&mut self) {
        if self._active.is_some() {
            self._live = true
        }
    }
    pub fn _stop_live(&mut self) {
        self._live = false;
    }
    pub fn _live_renderable(&mut self, width: usize) -> Lines {
        let revision = current_ui_settings().get("appearance_revision", Value::Null);
        self.live_renderable_with(width, revision, monotonic)
    }
    /// Use a monotonic clock both before layout and after the actual render.
    pub fn live_renderable_with(
        &mut self,
        width: usize,
        revision: Value,
        clock: impl Fn() -> f64,
    ) -> Lines {
        let Some(active) = &self._active else {
            return vec![];
        };
        let settings = current_ui_settings();
        let now = clock();
        let key = json!([
            self._printed_blocks,
            self._emitted_any,
            width,
            Arc::as_ptr(&settings) as *const () as usize,
            revision
        ]);
        let source = &self._source[active.start..active.end];
        let report = super::infographic::closed(source);
        let mut visible = active.clone();
        if report == Some(false) {
            let Some(end) = source.rfind('>') else {
                return vec![];
            };
            visible.end = active.start + end + 1;
        }
        if !revision.is_null() {
            if let Some((span, prior, out)) = &self._live_cache {
                let throttled = report.is_none() && now - self._live_rendered_at < 0.15;
                if *prior == key && (*span == visible || throttled) {
                    return out.clone();
                }
            }
        }
        let first = self._printed_blocks == 0;
        let mut lines = if report == Some(false) {
            let body = &self._source[visible.start..visible.end];
            let Some(mut rows) = super::infographic::preview(body, width) else {
                return vec![];
            };
            if first {
                rows.insert(0, Self::response_header());
            }
            rows
        } else {
            self._make_renderable(&active.text(&self._source), first, width)
        };
        if self._emitted_any {
            lines.insert(0, Line::default())
        }
        self._live_cache = Some((visible, key, lines.clone()));
        self._live_rendered_at = clock();
        self.rendered_frames += 1;
        lines
    }
    pub fn update(&mut self, text: &str, width: usize) {
        if self._done {
            return;
        }
        let incremental = text.starts_with(&self._source);
        if incremental && text.len() == self._source.len() {
            return;
        }
        let from = if incremental {
            self._source.len()
        } else {
            self._parser = _BlockParser::default();
            self._live_cache = None;
            self._active = None;
            self._stop_live();
            self._source.clear();
            0
        };
        let mut closed = self._parser.advance(text, from);
        let active = self._parser.preview(text, &mut closed);
        self._source.push_str(&text[from..]);
        let Some(active) = active else { return };
        if !incremental || self._parser.origin == 0 {
            closed.drain(..self._emitted_blocks.len().min(closed.len()));
        }
        if active.origin > self._parser.origin {
            self._parser.discard_before(active.origin);
        }
        let has_closed = !closed.is_empty();
        if has_closed {
            self._stop_live();
            for span in closed {
                let block = span.text(text);
                self._print_block(&block, self._emitted_blocks.is_empty(), width);
                self._emitted_blocks.push(block);
            }
            self._printed_blocks = self._emitted_blocks.len();
        }
        if has_closed
            || !incremental
            || self
                ._active
                .as_ref()
                .is_none_or(|s| s.start != active.start || s.end != active.end)
        {
            self._active = Some(active);
            self._start_live();
        }
    }
    pub fn finalize(&mut self, width: usize) {
        if self._done {
            return;
        }
        self._stop_live();
        if let Some(active) = self._active.take() {
            self._print_block(
                &active.text(&self._source),
                self._printed_blocks == 0,
                width,
            );
        }
        self.reset();
        self._done = true;
    }
    pub fn reset(&mut self) {
        self._stop_live();
        self._active = None;
        self._printed_blocks = 0;
        self._emitted_blocks = vec![];
        self._source = String::new();
        self._parser = _BlockParser::default();
        self._live_cache = None;
        self._done = false;
        self._emitted_any = false;
    }
    pub fn has_active(&self) -> bool {
        self._active.is_some()
    }
}
