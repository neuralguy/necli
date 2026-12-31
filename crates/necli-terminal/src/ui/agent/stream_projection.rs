//! Render and persist a model response stream without retaining duplicate live payloads.
use super::{
    super::configuration::{i18n::get_lang, legacy_read::current_ui_settings},
    render_store::RenderStore,
    stream_blocks::BlockStreamer,
    stream_view::{
        extract_tool_argument, prepare_tool_preview, render_reasoning_with, PreparedToolPreview,
        ToolArgumentPreview,
    },
};
use crate::{
    application::{agent::stream_parser::_clean_display_text, workspace_context::get_working_dir},
    core::{
        models::{agent_events::NativeToolProgress, events::AgentEvent},
        ports::diagnostics::DiagnosticSink,
    },
    infrastructure::tools::runtime::background::monotonic,
};
use indexmap::IndexMap;
use ratatui::text::Line;
use serde_json::{json, Value};
use std::sync::Arc;
type Lines = Vec<Line<'static>>;
pub struct StreamProjection {
    pub block_streamer: BlockStreamer,
    pub text: String,
    pub reasoning: String,
    pub native_tools: IndexMap<i64, NativeToolProgress>,
    pub cancelled: bool,
    pub show_final: bool,
    pub started_at: f64,
    pub reasoning_printed: bool,
    pub reasoning_item: Option<usize>,
    pub stored_text_end: usize,
    pub dynamic: bool,
    pub _message_index: i64,
    pub completion_preview: bool,
    pub silent_console: bool,
    pub expanded_preview: bool,
    pub width: usize,
    _reasoning_cache: Option<(Value, Lines)>,
    _tool_cache: Option<(Value, PreparedToolPreview)>,
    pub _argument_preview: ToolArgumentPreview,
    pub _argument_event: Option<NativeToolProgress>,
    pub _argument: Option<(String, String)>,
    pub argument_decodes: usize,
    pub tool_preparations: usize,
}
impl Default for StreamProjection {
    fn default() -> Self {
        Self::new(None)
    }
}
impl StreamProjection {
    pub fn new(diagnostics: Option<Arc<dyn DiagnosticSink>>) -> Self {
        Self {
            block_streamer: BlockStreamer::new(diagnostics),
            text: String::new(),
            reasoning: String::new(),
            native_tools: IndexMap::new(),
            cancelled: false,
            show_final: true,
            started_at: monotonic(),
            reasoning_printed: false,
            reasoning_item: None,
            stored_text_end: 0,
            dynamic: false,
            _message_index: 1,
            completion_preview: false,
            silent_console: false,
            expanded_preview: false,
            width: 80,
            _reasoning_cache: None,
            _tool_cache: None,
            _argument_preview: ToolArgumentPreview::new(),
            _argument_event: None,
            _argument: None,
            argument_decodes: 0,
            tool_preparations: 0,
        }
    }
    pub fn emit(&mut self, event: &AgentEvent, store: &mut RenderStore) -> Result<(), String> {
        match event {
            AgentEvent::StreamLifecycleEvent(event) => match event.kind.as_str() {
                "started" | "restarted" => {
                    self._start(false);
                    self._message_index = event.index;
                }
                "preview_reset" if self.completion_preview => self._start(true),
                "native_tools" => {
                    if self.block_streamer.has_active() {
                        self.block_streamer.finalize(self.width);
                    }
                    self._stop_live();
                    self._flush_reasoning(store)?;
                    self._store_text(store)?;
                }
                "completed" => {
                    if self.completion_preview
                        && _clean_display_text(&self.text) == _clean_display_text(&event.text)
                    {
                        return Ok(());
                    }
                    self._message_index = event.index;
                    self._start(false);
                    self.text = event.text.clone();
                    self._stop(store)?;
                }
                "finished" => {
                    if !self.completion_preview {
                        self.text = event.text.clone();
                    }
                    self.reasoning = event.reasoning.clone();
                    self.cancelled = event.cancelled;
                    self.show_final = event.show_final;
                    self._stop(store)?;
                }
                _ => {}
            },
            AgentEvent::StreamChunkReceived(event) => {
                if event.kind == "tool_prefix" && self.completion_preview {
                    return Ok(());
                }
                if event.kind == "reasoning" {
                    if self.reasoning != event.text {
                        self.reasoning = event.text.clone();
                        self._store_reasoning(store)?;
                        self._render_live();
                    }
                } else {
                    if event.kind == "finish" && !self.completion_preview {
                        self._stop(store)?;
                        self.block_streamer.reset();
                        self.stored_text_end = 0;
                        self.completion_preview = true;
                    }
                    self.text = event.text.clone();
                    self._render(store)?;
                }
            }
            AgentEvent::NativeToolProgress(event) => {
                self.native_tools.shift_remove(&event.index);
                if event.finished {
                    if self
                        ._argument_event
                        .as_ref()
                        .is_some_and(|e| e.index == event.index)
                    {
                        self._clear_tool_preview();
                    }
                } else {
                    self.native_tools.insert(event.index, event.clone());
                }
                self._render_live();
            }
            _ => {}
        }
        Ok(())
    }
    pub fn snapshot_history(&self, store: &RenderStore) -> Result<RenderStore, String> {
        let mut result = RenderStore::default();
        result.items.extend(
            store
                .items
                .iter()
                .enumerate()
                .filter(|(i, _)| self.reasoning_item != Some(*i) || self.reasoning_printed)
                .map(|(_, item)| item.clone()),
        );
        if !self.block_streamer._emitted_blocks.is_empty() {
            result.add_assistant_block(
                &self.block_streamer._emitted_blocks.join("\n\n"),
                "",
                self._message_index,
            )?;
        }
        Ok(result)
    }
    pub fn _start(&mut self, preserve_reasoning: bool) {
        self._stop_live();
        self.text = String::new();
        self.completion_preview = false;
        self.native_tools.clear();
        self._clear_tool_preview();
        self._reasoning_cache = None;
        self.cancelled = false;
        self.show_final = true;
        self.started_at = monotonic();
        if !preserve_reasoning {
            self.reasoning = String::new();
            self.reasoning_printed = false;
            self.reasoning_item = None;
        }
        self.stored_text_end = 0;
        self.block_streamer.reset();
    }
    pub fn _render(&mut self, store: &mut RenderStore) -> Result<(), String> {
        if self.silent_console {
            return Ok(());
        }
        let display = _clean_display_text(&self.text);
        if !display.is_empty() {
            self._stop_live();
            self._flush_reasoning(store)?;
            self.block_streamer.update(&display, self.width)
        } else {
            self._render_live()
        }
        Ok(())
    }
    pub fn _render_live(&mut self) {
        if self.silent_console || self.block_streamer.has_active() {
            return;
        }
        self.dynamic = (!self.reasoning_printed && !self.reasoning.trim().is_empty())
            || self._active_tool().is_some();
    }
    pub fn _live_renderable(&mut self, width: usize) -> Lines {
        self.width = width;
        if self.block_streamer.has_active() {
            return self.block_streamer._live_renderable(width);
        }
        let settings = current_ui_settings();
        let revision = settings.get("appearance_revision", Value::Null);
        let layout = (!revision.is_null()).then(|| {
            json!([
                Arc::as_ptr(&settings) as *const () as usize,
                revision,
                width,
                self.expanded_preview,
                get_lang()
            ])
        });
        let mut rows = vec![Line::default()];
        if !self.reasoning_printed && !self.reasoning.trim().is_empty() {
            rows.extend(self._prepare_reasoning(layout.as_ref(), width));
        }
        if let Some(active) = self._active_tool().cloned() {
            if rows.len() > 1 {
                rows.push(Line::default());
            }
            rows.extend(
                self._prepare_tool(&active, layout.as_ref())
                    .render(self._elapsed()),
            );
        }
        rows
    }
    fn _prepare_reasoning(&mut self, layout: Option<&Value>, width: usize) -> Lines {
        let key = json!([
            layout,
            self.reasoning,
            self.block_streamer
                .latex_converter
                .as_ref()
                .map(|c| Arc::as_ptr(c) as *const () as usize)
        ]);
        if let Some((_, rows)) = self
            ._reasoning_cache
            .as_ref()
            .filter(|(k, _)| layout.is_some() && *k == key)
        {
            return rows.clone();
        }
        let rows = render_reasoning_with(
            &self.reasoning,
            width,
            self.expanded_preview,
            self.block_streamer.latex_converter.as_ref(),
        );
        self._reasoning_cache = layout.map(|_| (key, rows.clone()));
        rows
    }
    pub fn _clear_tool_preview(&mut self) {
        self._argument_preview = ToolArgumentPreview::new();
        self._argument_event = None;
        self._argument = None;
        self._tool_cache = None;
    }
    fn _prepare_tool(
        &mut self,
        active: &NativeToolProgress,
        layout: Option<&Value>,
    ) -> PreparedToolPreview {
        if self._argument_event.as_ref() != Some(active) {
            if self
                ._argument_event
                .as_ref()
                .is_some_and(|e| e.index != active.index || e.name != active.name)
            {
                self._clear_tool_preview()
            }
            self._argument_preview.update(&active.arguments);
            self._argument = extract_tool_argument(&active.name, &mut self._argument_preview);
            self._argument_event = Some(active.clone());
            self._tool_cache = None;
            self.argument_decodes += 1;
        }
        let workdir = get_working_dir();
        let key = json!([layout, workdir]);
        if let Some((_, preview)) = self
            ._tool_cache
            .as_ref()
            .filter(|(k, _)| layout.is_some() && *k == key)
        {
            return preview.clone();
        }
        self.tool_preparations += 1;
        let preview = prepare_tool_preview(
            &active.arguments,
            &active.name,
            self._argument.as_ref(),
            &workdir.to_string_lossy(),
            self.expanded_preview,
        );
        self._tool_cache = layout.map(|_| (key, preview.clone()));
        preview
    }
    pub fn _flush_reasoning(&mut self, store: &mut RenderStore) -> Result<(), String> {
        if self.reasoning_printed {
            return Ok(());
        }
        if self.reasoning.trim().is_empty() {
            self.reasoning_printed = true;
            return Ok(());
        }
        self._store_reasoning(store)?;
        if !self.silent_console {
            if let Some(output) = &self.block_streamer.output {
                output(render_reasoning_with(
                    &self.reasoning,
                    self.width,
                    self.expanded_preview,
                    self.block_streamer.latex_converter.as_ref(),
                ))
            }
        }
        self.reasoning_printed = true;
        self._reasoning_cache = None;
        Ok(())
    }
    pub fn _store_reasoning(&mut self, store: &mut RenderStore) -> Result<(), String> {
        if self.reasoning.trim().is_empty() {
            return Ok(());
        }
        if let Some(i) = self.reasoning_item {
            store.update_reasoning(i, &self.reasoning)?;
        } else {
            self.reasoning_item = Some(store.add_reasoning(&self.reasoning)?);
        }
        Ok(())
    }
    pub fn _store_text(&mut self, store: &mut RenderStore) -> Result<(), String> {
        let length = self.text.chars().count();
        if length <= self.stored_text_end {
            return Ok(());
        }
        let segment = self
            .text
            .chars()
            .skip(self.stored_text_end)
            .collect::<String>();
        if segment.trim().is_empty() {
            return Ok(());
        }
        self.stored_text_end = length;
        store.add_assistant_block(&_clean_display_text(&segment), "", self._message_index)?;
        Ok(())
    }
    pub fn _stop(&mut self, store: &mut RenderStore) -> Result<(), String> {
        if !self.silent_console && !_clean_display_text(&self.text).is_empty() {
            self._render(store)?;
            self.block_streamer.finalize(self.width);
        }
        self._stop_live();
        self._store_text(store)?;
        self._flush_reasoning(store)
    }
    pub fn _stop_live(&mut self) {
        self.dynamic = false;
    }
    pub fn _active_tool(&self) -> Option<&NativeToolProgress> {
        self.native_tools
            .values()
            .rev()
            .find(|t| !matches!(t.name.as_str(), "read" | "grep" | "compress_history"))
    }
    pub fn _elapsed(&self) -> f64 {
        monotonic() - self.started_at
    }
}
