use super::super::commands::helpers::WelcomeMetadata;
use super::{
    buffer_editing::BufferWidget,
    clipboard::{normalize_clipboard_text, ClipboardIo},
    completer::{combined_completions, Completion},
    configuration::{legacy_read::use_ui_settings, themes::terminal_class},
    dependencies::UiDependencies,
    dictation::{Dictation, DictationEvent},
    focus::{disable_focus_reporting, enable_focus_reporting, filter_focus_event},
    keybindings::KeyboardBindings,
    overlay::Overlay,
    prompt::{prompt_display_buffer, visible_command, ExpandedDraft, InputPrompt},
    rendering::Renderable,
    shell_contracts::{Buffer, ShellBufferHost},
    shell_layout::FixedLayout,
    shell_output::{DynamicValue, MascotResponse, MascotUpdate, ShellOutput},
    submissions::{AttachedDraft, SUBMIT_ATTACHED, SUBMIT_EOF, SUBMIT_SLASH, SUBMIT_USER},
    terminal::{console_background, term_size, TerminalApplication, TerminalBackground},
};
use crate::core::{models::primitives::JsonMap, ports::diagnostics::DiagnosticSink};
#[cfg(test)]
use crate::interfaces::shared::localization::Localization;
use chrono::Local;
#[cfg(test)]
use crossterm::event::KeyEvent;
use crossterm::{
    event::{
        DisableBracketedPaste, EnableBracketedPaste, Event, EventStream, KeyCode, KeyEventKind,
        KeyModifiers,
    },
    execute, terminal,
};
use futures::{FutureExt, StreamExt};
use indexmap::IndexMap;
use ratatui::{
    layout::Rect,
    style::{Color, Style},
    text::{Line, Span, Text},
    widgets::{Block, Paragraph, Wrap},
};
use serde_json::{json, Value};
#[cfg(test)]
use std::fs;
use std::{
    io::{self, IsTerminal},
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::sync::mpsc;
type NewSessionWelcome = Arc<dyn Fn(&WelcomeMetadata) + Send + Sync>;
type WelcomeRefresh = Arc<dyn Fn(&WelcomeMetadata) -> Option<Vec<Line<'static>>> + Send + Sync>;

mod history;
mod keyboard;
pub use history::{prune_history_file, CollapsibleFileHistory, MAX_HISTORY_DISPLAY_CHARS};

pub type HistoryTransform = Arc<dyn Fn(&str) -> (String, IndexMap<String, String>) + Send + Sync>;
pub type SubmissionTransform = Arc<dyn Fn(&str) -> String + Send + Sync>;
pub type Submission = (&'static str, String);

fn dynamic_paragraph(text: Text<'_>, width: u16) -> Paragraph<'_> {
    // Rewrapping an already formatted, full-width blank row turns the
    // padding around fenced code into two rows. The extra scroll survives
    // the switch to static history.
    let needs_wrap = text
        .lines
        .iter()
        .any(|line| line.width() > usize::from(width));
    let paragraph = Paragraph::new(text);
    if needs_wrap {
        paragraph.wrap(Wrap { trim: false })
    } else {
        paragraph
    }
}

struct ClipboardCapture {
    directory: PathBuf,
    image: Option<PathBuf>,
    image_identity: Option<crate::interfaces::shared::clipboard_images::ClipboardIdentity>,
    text: Option<String>,
}
type ClipboardJob = tokio::task::JoinHandle<ClipboardCapture>;

async fn receive_capture(job: &mut Option<ClipboardJob>) -> Option<ClipboardCapture> {
    // Keep ownership in the shell if another select! branch wins.
    let result = job.as_mut()?.await;
    *job = None;
    result.ok()
}

struct EditorDraft {
    buffer: Buffer,
    prompt: InputPrompt,
}

pub struct Shell {
    pub working_directory: PathBuf,
    pub ui: UiDependencies,
    pub input_buffer: Buffer,
    pub overlay_buffer: Buffer,
    pub overlay: Option<Box<dyn Overlay>>,
    menu_chain: Option<tokio::sync::watch::Receiver<()>>,
    catalog_handoff: Option<tokio::sync::watch::Receiver<()>>,
    overlay_render_cache: super::shell_layout::OverlayRenderCache,
    pub output: ShellOutput,
    pub on_edit_queued: Option<Arc<dyn Fn() -> Option<String> + Send + Sync>>,
    pub(crate) on_new_session_welcome: Option<NewSessionWelcome>,
    pub(crate) on_welcome_refresh: Option<WelcomeRefresh>,
    pub status_refresh: Arc<tokio::sync::Notify>,
    recalled_drafts: Vec<Option<EditorDraft>>,
    queue_status: String,

    pub submissions: mpsc::UnboundedSender<Submission>,
    pub history: CollapsibleFileHistory,
    pub submission_history_transform: Option<HistoryTransform>,
    pub submission_text_transform: Option<SubmissionTransform>,
    pub slash_commands: Vec<(String, String)>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    keybindings: KeyboardBindings,
    completions: Vec<Completion>,
    completion_cursor: Option<usize>,
    completion_start: Option<usize>,
    completion_scroll: usize,
    dictation: Dictation,
    dictation_sender: mpsc::UnboundedSender<DictationEvent>,
    dictation_receiver: mpsc::UnboundedReceiver<DictationEvent>,
    clipboard_job: Option<ClipboardJob>,
    clipboard_io: ClipboardIo,
    pub attachment_directory: Option<PathBuf>,
    pub focused: Arc<std::sync::atomic::AtomicBool>,
    pub prompt: InputPrompt,
    mode: String,
    confirm_exit_until: Option<Instant>,
    projection_lines: Vec<ratatui::text::Line<'static>>,
    redraw: bool,
    stopped: bool,
    notice_text: String,
    mascot_hint: String,
    mascot_response: MascotResponse,
    mascot_scrollbar: Option<Rect>,
    frame: i64,
}

impl ShellBufferHost for Shell {
    fn input_buffer(&mut self) -> &mut Buffer {
        &mut self.input_buffer
    }
    fn overlay_buffer(&mut self) -> &mut Buffer {
        &mut self.overlay_buffer
    }
    fn invalidate(&mut self) {
        self.redraw = true;
    }
}

impl Shell {
    pub fn new(
        working_directory: PathBuf,
        ui: UiDependencies,
        slash_commands: Vec<(String, String)>,
        history_path: PathBuf,
        diagnostics: Arc<dyn DiagnosticSink>,
    ) -> (Self, mpsc::UnboundedReceiver<Submission>) {
        let (submissions, receiver) = mpsc::unbounded_channel();
        let (dictation_sender, dictation_receiver) = mpsc::unbounded_channel();
        let mut shell = Self {
            working_directory,
            ui,
            input_buffer: Buffer::default(),
            overlay_buffer: Buffer::default(),
            overlay: None,
            menu_chain: None,
            catalog_handoff: None,
            overlay_render_cache: Default::default(),
            output: ShellOutput::default(),
            on_edit_queued: None,
            on_new_session_welcome: None,
            on_welcome_refresh: None,
            status_refresh: Arc::new(tokio::sync::Notify::new()),
            recalled_drafts: Vec::new(),
            queue_status: String::new(),

            submissions,
            history: CollapsibleFileHistory::new(history_path),
            submission_history_transform: None,
            submission_text_transform: None,
            slash_commands,
            diagnostics: diagnostics.clone(),
            keybindings: KeyboardBindings::default(),
            completions: Vec::new(),
            completion_cursor: None,
            completion_start: None,
            completion_scroll: 0,
            dictation: Dictation::default(),
            dictation_sender,
            dictation_receiver,
            clipboard_job: None,
            clipboard_io: ClipboardIo::with_diagnostics(diagnostics),
            attachment_directory: None,
            focused: Arc::new(std::sync::atomic::AtomicBool::new(true)),
            prompt: InputPrompt::default(),
            mode: "agent".into(),
            confirm_exit_until: None,
            projection_lines: Vec::new(),
            redraw: true,
            stopped: false,
            notice_text: String::new(),
            mascot_hint: String::new(),
            mascot_response: MascotResponse::default(),
            mascot_scrollbar: None,
            frame: 0,
        };
        shell.refresh_history();
        (shell, receiver)
    }

    fn restore_recalled_draft(&mut self) {
        if let Some(Some(draft)) = self.recalled_drafts.pop() {
            self.input_buffer = draft.buffer;
            self.prompt = draft.prompt;
        }
    }

    fn recall_queued(&mut self, text: String) {
        self.cancel_clipboard_capture();
        let buffer = std::mem::replace(&mut self.input_buffer, Buffer::from_text(text));
        let prompt = std::mem::take(&mut self.prompt);
        self.recalled_drafts
            .push((!buffer.text().is_empty()).then_some(EditorDraft { buffer, prompt }));
    }

    fn refresh_history(&mut self) {
        let ui = &self.ui;
        let diagnostics = &self.diagnostics;
        if let Ok(mut entries) = self.history.load_entries(&ui.localization(), |message| {
            diagnostics.record(
                "warning",
                "history.display_metadata",
                message,
                &JsonMap::new(),
            );
        }) {
            entries.reverse();
            self.input_buffer.set_marked_history(entries);
        }
    }

    fn restart_completion(&mut self, select_first: bool) {
        self.completion_start = None;
        self.completion_scroll = 0;
        self.completions = combined_completions(
            &self.slash_commands,
            &self.working_directory,
            self.input_buffer.text(),
            self.input_buffer.cursor_position(),
            &self.ui.localization(),
        );
        // Prompt-toolkit drops a unique completion that replaces the very
        // same prefix. Keeping it would both show an extra row and intercept
        // the next history key after typing an exact command such as /api.
        if let [only] = self.completions.as_slice() {
            let cursor = self.input_buffer.cursor_byte();
            let prefix = &self.input_buffer.text()[..cursor];
            if only.start_position == -(only.text.chars().count() as isize)
                && prefix.ends_with(&only.text)
            {
                self.completions.clear();
            }
        }
        self.completion_cursor = (select_first && !self.completions.is_empty()).then_some(0);
    }
    /// Drop candidates without touching the draft (complete_state = None).
    pub fn clear_completion(&mut self) {
        self.completions.clear();
        self.completion_cursor = None;
        self.completion_start = None;
        self.completion_scroll = 0;
    }

    /// Select an existing candidate without applying it to the document.
    /// This is distinct from cycling, which previews the choice immediately.
    pub fn select_completion(&mut self, index: usize) {
        if self.completions.is_empty() {
            self.completions = combined_completions(
                &self.slash_commands,
                &self.working_directory,
                self.input_buffer.text(),
                self.input_buffer.cursor_position(),
                &self.ui.localization(),
            );
        }
        self.completion_cursor = (index < self.completions.len()).then_some(index);
        self.invalidate();
    }
    fn cycle_completion(&mut self, previous: bool) {
        let count = self.completions.len();
        if count == 0 {
            return;
        }
        let index = match self.completion_cursor {
            Some(i) if previous => (i + count - 1) % count,
            Some(i) => (i + 1) % count,
            None if previous => count - 1,
            _ => 0,
        };
        self.select_completion(index);
        let item = &self.completions[index];
        let end = self.input_buffer.cursor_byte();
        let offset = self.completion_start.unwrap_or_else(|| {
            let start = self
                .input_buffer
                .cursor_position()
                .saturating_sub(item.start_position.unsigned_abs());
            self.input_buffer
                .text()
                .char_indices()
                .nth(start)
                .map_or(end, |(i, _)| i)
        });
        // All candidates replace the original typed prefix, not merely
        // the last start_position characters of the previous candidate.
        self.input_buffer.replace_range(offset..end, &item.text);
        self.completion_start = Some(offset);
    }
    fn accept_completion(&mut self) -> bool {
        let Some(item) = self.completion_cursor.and_then(|i| self.completions.get(i)) else {
            return false;
        };
        let text = self.input_buffer.text();
        if text.starts_with('/') && text.trim() == item.text {
            return false;
        }
        if self.completion_start.is_some() {
            self.clear_completion();
            return true;
        }
        let cursor = self.input_buffer.cursor_position();
        let start = cursor.saturating_sub(item.start_position.unsigned_abs());
        let offset = text
            .char_indices()
            .nth(start)
            .map_or(text.len(), |(i, _)| i);
        let end = self.input_buffer.cursor_byte();
        self.input_buffer.replace_range(offset..end, &item.text);
        self.clear_completion();
        true
    }

    pub fn submit_text(&mut self, text: &str) {
        self.try_submit_text(text);
    }

    fn try_submit_text(&mut self, text: &str) -> bool {
        let cleaned = if text.starts_with('!') {
            text
        } else {
            text.trim()
        };
        if cleaned.is_empty() {
            self.prompt.retain_pastes(&self.input_buffer);
            return false;
        }
        let kind = if cleaned.starts_with('/') {
            SUBMIT_SLASH
        } else {
            SUBMIT_USER
        };
        let ExpandedDraft {
            text: mut submitted,
            history: mut history_text,
            mut blocks,
            mut clipboard_markers,
        } = self.prompt.draft(&self.input_buffer, cleaned);
        if let Some(f) = &self.submission_text_transform {
            let transformed = f(&submitted);
            if transformed != submitted {
                clipboard_markers.clear();
            }
            submitted = transformed;
        }
        if (cleaned.starts_with('!') || submitted.starts_with('!'))
            && (self.input_buffer.markers().next().is_some()
                || (!self.input_buffer.text().is_empty() && self.input_buffer.text() != text)
                || !visible_command(text, &submitted))
        {
            self.localized_notice("prompt.command_requires_visible_text");
            return false;
        }
        let images = if kind == SUBMIT_USER && self.input_buffer.text() == text {
            self.prompt.draft_images(&self.input_buffer)
        } else {
            Vec::new()
        };
        let message = if images.is_empty() {
            (kind, submitted.clone())
        } else {
            let Ok(payload) = serde_json::to_string(&AttachedDraft {
                text: &submitted,
                paths: images,
                clipboard_markers,
            }) else {
                self.localized_notice("prompt.attachment_failed");
                return false;
            };
            (SUBMIT_ATTACHED, payload)
        };
        // Consume the draft only after the queue has actually accepted it.
        if self.submissions.send(message).is_err() {
            self.localized_notice("prompt.submission_failed");
            return false;
        }
        self.cancel_clipboard_capture();
        self.prompt.discard_draft();
        self.notice_text.clear();
        self.clear_completion();
        self.dictation.draft_submitted();
        if let Some(f) = &self.submission_history_transform {
            let (transformed, extra) = f(&history_text);
            blocks.extend(extra);
            history_text = transformed;
        }
        if kind == SUBMIT_USER {
            self.mascot_hint.clear();
            if self.mascot_response.complete() {
                self.mascot_response.clear();
            }
        }
        if kind == SUBMIT_USER && !submitted.is_empty() && !self.history.ends_with_entry(&submitted)
        {
            if let Err(e) = self.history.store_entry(&submitted, &history_text, blocks) {
                self.diagnostics.record(
                    "debug",
                    "history.append_failed",
                    &e.to_string(),
                    &JsonMap::new(),
                );
                // Dispatch succeeded. Keep the text available via Up, not as
                // a pending draft, and never prune after a failed append.
                self.input_buffer.finish_unsaved_submission(submitted);
                self.invalidate();
                return true;
            }
        }
        if let Err(e) = prune_history_file(&self.history.path, Local::now(), |message| {
            self.diagnostics.record(
                "debug",
                "history.invalid_timestamp",
                message,
                &JsonMap::new(),
            );
        }) {
            self.diagnostics.record(
                "debug",
                "history.prune_failed",
                &e.to_string(),
                &JsonMap::new(),
            );
        }
        self.input_buffer = Buffer::default();
        self.refresh_history();
        self.invalidate();
        true
    }

    pub fn handle_event(&mut self, event: Event) {
        match event {
            Event::FocusGained => self
                .focused
                .store(true, std::sync::atomic::Ordering::Relaxed),
            Event::FocusLost => self
                .focused
                .store(false, std::sync::atomic::Ordering::Relaxed),
            _ => {}
        }
        let Some(event) = filter_focus_event(event) else {
            return;
        };
        match event {
            Event::Key(key) if key.kind != KeyEventKind::Release => self.handle_key(key),
            Event::Paste(text) => {
                if text.is_empty() {
                    return;
                }
                if let Some(overlay) = self.overlay.as_ref() {
                    if overlay.properties().wants_text {
                        self.insert_overlay_clipboard_text(&text);
                    }
                } else {
                    self.insert_prompt_clipboard_text(&text);
                    self.restart_completion(false);
                }
                self.invalidate();
            }
            Event::Mouse(event) => {
                if let Some(track) = self.mascot_scrollbar_track() {
                    if event.column == track.x
                        && (track.y..track.bottom()).contains(&event.row)
                        && self.mascot_response.scroll_from_mouse(
                            event.kind,
                            usize::from(event.row - track.y),
                            usize::from(track.height),
                        )
                    {
                        self.invalidate();
                    }
                }
            }
            Event::Resize(_, _) => {
                self.mascot_scrollbar = None;
                self.invalidate();
            }
            _ => {}
        }
    }

    /// The currently drawn mascot rail is the shell's only mouse target.
    pub fn mascot_scrollbar_track(&self) -> Option<Rect> {
        if self.overlay.is_none()
            && self.input_buffer.text().is_empty()
            && !self.mascot_response.question().is_empty()
            && self.mascot_response.has_overflow()
            && self.focused.load(std::sync::atomic::Ordering::Relaxed)
        {
            self.mascot_scrollbar
        } else {
            None
        }
    }

    pub fn update_mascot(&mut self, update: MascotUpdate, now: Instant) {
        let redraw = &mut self.redraw;
        self.mascot_response.update(update, now, |_| *redraw = true);
    }

    #[doc(hidden)]
    pub fn set_clipboard_io(&mut self, io: ClipboardIo) {
        self.clipboard_io = io;
    }

    fn insert_prompt_clipboard_text(&mut self, text: &str) {
        if !text.is_empty() {
            self.prompt.insert_pasted_text(
                &mut self.input_buffer,
                &normalize_clipboard_text(text),
                &self.ui.localization(),
            );
        }
    }

    fn insert_overlay_clipboard_text(&mut self, text: &str) {
        if !text.is_empty() {
            self.overlay_buffer
                .insert_text(&normalize_clipboard_text(text).replace('\n', " "));
            self.notify_overlay_text();
        }
    }

    fn cut_clipboard_text(&mut self, overlay: bool) {
        let text = if overlay {
            self.overlay_buffer.text().to_owned()
        } else {
            self.prompt
                .draft(&self.input_buffer, self.input_buffer.text())
                .text
        };
        if text.is_empty() {
            return;
        }
        if let Some(error) = (self.clipboard_io.copy_text)(&text) {
            let message = format!("Clipboard copy failed: {error}");
            self.diagnostics.record(
                "warning",
                "prompt.clipboard_copy_failed",
                "Clipboard copy failed",
                &JsonMap::new(),
            );
            self.output.show_notice(
                DynamicValue::Static(Renderable::Styled(message.into())),
                Instant::now(),
            );
        } else if overlay {
            self.overlay_buffer = Buffer::default();
        } else {
            self.cancel_clipboard_capture();
            self.input_buffer = Buffer::default();
            self.prompt.clear_images();
            self.refresh_history();
        }
    }

    fn cancel_clipboard_capture(&mut self) {
        if let Some(job) = self.clipboard_job.take() {
            // Blocking I/O already underway may finish, but no future draft
            // can receive that result, even if the same session reopens.
            job.abort();
        }
    }

    fn start_clipboard_capture(&mut self, fallback_to_text: bool) {
        let Some(directory) = self.attachment_directory.clone() else {
            if fallback_to_text {
                let text = (self.clipboard_io.read_text)();
                self.insert_prompt_clipboard_text(&text);
            }
            return;
        };
        if self.clipboard_job.is_some() {
            return;
        }
        let reader = self.ui.clipboard_image_reader.clone();
        let capture_image = self.clipboard_io.capture_image.clone();
        let read_text = self.clipboard_io.read_text.clone();
        self.clipboard_job = Some(tokio::task::spawn_blocking(move || {
            let image = if let Some(capture) = capture_image {
                capture(&directory)
            } else {
                super::clipboard::grab_image_from_clipboard(
                    &directory,
                    reader
                        .as_deref()
                        .map(|r| r as &dyn Fn(&Path) -> Result<Option<PathBuf>, String>),
                )
            };
            let image_identity = image.as_deref().and_then(|path| {
                crate::interfaces::shared::clipboard_images::ClipboardIdentity::read(
                    &directory, path,
                )
            });
            let text = (image.is_none() && fallback_to_text).then(|| read_text());
            ClipboardCapture {
                directory,
                image,
                image_identity,
                text,
            }
        }));
    }

    fn apply_clipboard_capture(&mut self, capture: ClipboardCapture) {
        // Do not insert captured data in a screen or session that opened
        // while the native clipboard was being read.
        if self.overlay.is_some() || self.attachment_directory.as_ref() != Some(&capture.directory)
        {
            return;
        }
        if let Some(path) = capture
            .image
            .filter(|path| path.starts_with(&capture.directory))
        {
            self.prompt
                .insert_captured_image(&mut self.input_buffer, path, capture.image_identity);
        } else if let Some(text) = capture.text {
            self.insert_prompt_clipboard_text(&text);
        }
        self.restart_completion(false);
        self.invalidate();
    }

    #[doc(hidden)]
    pub async fn complete_clipboard_paste(&mut self) -> bool {
        if let Some(capture) = receive_capture(&mut self.clipboard_job).await {
            self.apply_clipboard_capture(capture);
            true
        } else {
            false
        }
    }

    fn notify_overlay_text(&mut self) {
        if let Some(overlay) = self.overlay.as_mut() {
            overlay.on_text_changed(self.overlay_buffer.text());
        }
    }

    pub fn render(&mut self, terminal: &mut TerminalApplication<io::Stdout>) -> io::Result<()> {
        if !self.redraw || (self.overlay.is_none() && self.catalog_handoff.is_some()) {
            return Ok(());
        }
        let catalog = self
            .overlay
            .as_ref()
            .is_some_and(|overlay| overlay.properties().restore_input_to_bottom);
        terminal.defer_transcript(self.overlay.is_some());
        terminal.clear_surface_on_drop();
        self.redraw = false;
        let managed = terminal.manages_terminal_colors();
        terminal.redraw_shell(catalog, io::stdout, |frame, tail| {
            let layout = self.paint_frame(frame, managed, tail);
            if managed {
                super::terminal::adapt_prompt_colors(
                    frame.buffer_mut(),
                    super::terminal::detect_color_depth(),
                );
            }
            layout
        })?;
        if let Some(track) = self.mascot_scrollbar.as_mut() {
            track.y = track.y.saturating_add(terminal.shell_origin());
        }
        Ok(())
    }

    /// Draw this Shell into its current native viewport independently of the
    /// output transport. Terminals and headless Ratatui backends share layout.
    pub fn draw_frame(&mut self, frame: &mut ratatui::Frame<'_>) {
        let (_, cursor) = self.paint_frame(frame, false, &mut None);
        if let Some(cursor) = cursor {
            frame.set_cursor_position(cursor);
        }
    }

    fn prompt_prefix(&self, width: usize) -> Line<'static> {
        use super::text_layout::visible_width;
        let settings = self.ui.settings.as_ref();
        let symbol = |key: &str, fallback: &str| {
            settings
                .get(key, fallback.into())
                .as_str()
                .unwrap_or(fallback)
                .to_owned()
        };
        let mode = match self.mode.as_str() {
            "planning" => symbol("symbols.mode_planning", "◈ plan"),
            "swarm" => symbol("symbols.mode_swarm", "◊ swarm"),
            _ => symbol("symbols.mode_agent", "⇢ agent"),
        };
        let arrow = symbol("symbols.prompt", "❯");
        if visible_width(&mode) + visible_width(&arrow) + 2 >= width {
            return Line::default();
        }
        let styles = settings.get("terminal_styles", Value::Null);
        let mut spans = vec![
            Span::styled(
                format!("{mode} "),
                terminal_class(&styles, "mode", Style::default()),
            ),
            Span::styled(
                format!("{arrow} "),
                terminal_class(&styles, "arrow", Style::default()),
            ),
        ];
        spans.extend(
            self.output
                .queue_edit_hint(settings, self.input_buffer.text(), &self.mode, width)
                .spans,
        );
        Line::from(spans)
    }

    fn paint_frame(
        &mut self,
        frame: &mut ratatui::Frame<'_>,
        managed: bool,
        tail: &mut Option<(u16, u16)>,
    ) -> (u16, Option<(u16, u16)>) {
        self.mascot_scrollbar = None;
        self.frame += 1;
        let frame_id = self.frame;
        let settings = self.ui.settings.clone();
        use_ui_settings(settings, || {
            let area = frame.area();
            if area.is_empty() {
                return (0, None);
            }
            // In the live shell unstyled cells inherit the terminal's
            // background. Painting an inline rectangle leaves a visible
            // block on terminals which decline OSC queries.
            if !managed || (cfg!(windows) && !super::terminal::windows_terminal()) {
                let rgb = crate::infrastructure::configuration::ui::rgb;
                let overlay_bg = self
                    .overlay
                    .as_ref()
                    .and_then(|overlay| overlay.background_color())
                    .and_then(rgb);
                let base_bg = || {
                    self.ui
                        .settings
                        .get("colors.bg_output", Value::Null)
                        .as_str()
                        .and_then(rgb)
                };
                if let Some([r, g, b]) = overlay_bg.or_else(base_bg) {
                    frame.render_widget(
                        Block::default().style(Style::new().bg(Color::Rgb(r, g, b))),
                        area,
                    );
                }
            }
            self.output.overlay = self.overlay.is_some();
            if let Some(overlay) = self.overlay.as_ref() {
                let properties = overlay.properties();
                let follow_hint = overlay.hint_follows_body();
                let full_height = overlay.fills_available_height();
                let has_text = properties.wants_text && !overlay.inline_text();
                let style = super::shell_layout::input_style(self.ui.settings.as_ref());
                let styles = self.ui.settings.get("terminal_styles", Value::Null);
                let top = if follow_hint {
                    0
                } else {
                    (properties
                        .top_margin_rows
                        .min(usize::from(area.height.saturating_sub(1)))) as u16
                };
                let status = properties.show_status.then(|| {
                    let line = super::shell_layout::status_preview_line(
                        properties
                            .status_text
                            .as_deref()
                            .unwrap_or(&self.output.status),
                        area.width.into(),
                        self.ui.settings.as_ref(),
                    );
                    Paragraph::new(Text::from(super::text_layout::physical_lines(
                        line,
                        area.width.into(),
                    )))
                });
                let status_height = status.as_ref().map_or(0, |preview| {
                    preview
                        .line_count(area.width)
                        .min(usize::from(area.height.saturating_sub(top + 3)))
                        as u16
                });
                if let Some(preview) = status.filter(|_| status_height != 0) {
                    frame.render_widget(
                        preview,
                        Rect::new(area.x, area.y + top, area.width, status_height),
                    );
                }
                let overlay_rows = area.height.saturating_sub(top + status_height);
                let overlay_top = area.y + top + status_height;
                let hint = overlay.hint();
                let hint_height = u16::from(!hint.is_empty() && overlay_rows > 1);
                let input_height = u16::from(has_text && overlay_rows > hint_height + 1);
                let hint_margin = if hint_height > 0 {
                    (properties.hint_margin_rows.min(usize::from(
                        overlay_rows.saturating_sub(hint_height + input_height + 1),
                    ))) as u16
                } else {
                    0
                };
                let available =
                    overlay_rows.saturating_sub(hint_height + input_height + hint_margin);
                let budget = if follow_hint {
                    // Specialized catalogs already render and paginate
                    // their own geometry, including the input and hint.
                    overlay
                        .set_viewport(overlay_rows.into(), self.overlay_buffer.cursor_position());
                    available
                } else {
                    let limit = available.saturating_sub(2);
                    let budget = if full_height {
                        available
                    } else if properties.expand_height {
                        limit
                    } else {
                        limit.min(
                            area.height
                                .div_ceil(2)
                                .saturating_sub(hint_height + hint_margin + 1),
                        )
                    }
                    .max(3)
                    .min(available);
                    overlay.set_viewport(budget.into(), self.overlay_buffer.cursor_position());
                    budget
                };
                let mut text = self.overlay_render_cache.render(
                    overlay.as_ref(),
                    &self.output.bridge,
                    self.ui.settings.as_ref(),
                    area.width,
                    budget,
                    self.overlay_buffer.cursor_position(),
                    frame_id,
                );
                if !follow_hint && text.lines.len() > usize::from(budget) && budget > 0 {
                    let keep = usize::from(budget - 1);
                    let hidden = text.lines.len() - keep;
                    text.lines.truncate(keep);
                    let localized = self
                        .ui
                        .localization()
                        .t("shell.more_lines", json!({"n":hidden}).as_object().unwrap())
                        .unwrap_or_else(|_| format!("{hidden} more lines"));
                    let indent = self
                        .ui
                        .settings
                        .get("spacing.menu_indent", 2.into())
                        .as_u64()
                        .unwrap_or(2);
                    let secondary = self.ui.settings.get("styles.secondary", Value::Null);
                    text.lines.push(Line::styled(
                        format!("{}{localized}", " ".repeat(indent as usize)),
                        super::configuration::themes::terminal_style(
                            secondary.as_str().unwrap_or_default(),
                        ),
                    ));
                }
                let (body, body_height) = if follow_hint {
                    let body = Paragraph::new(text).style(style).wrap(Wrap { trim: false });
                    let height = body.line_count(area.width).min(usize::from(budget)) as u16;
                    (body, height)
                } else {
                    let height = text.lines.len().min(usize::from(budget)) as u16;
                    (Paragraph::new(text).style(style), height)
                };
                frame.render_widget(
                    body,
                    Rect::new(area.x, overlay_top, area.width, body_height),
                );
                let mut overlay_cursor = None;
                if input_height > 0 {
                    let mut masked;
                    let buffer = if properties.password {
                        let mask = self.ui.settings.get("symbols.password", "•".into());
                        let mask = mask.as_str().unwrap_or("•");
                        masked = Buffer::from_text(
                            mask.repeat(self.overlay_buffer.text().chars().count()),
                        );
                        masked.set_cursor_position(
                            self.overlay_buffer
                                .cursor_position()
                                .saturating_mul(mask.chars().count()),
                        );
                        &masked
                    } else {
                        &self.overlay_buffer
                    };
                    let widget = BufferWidget { buffer, style };
                    let input =
                        Rect::new(area.x, overlay_top + body_height, area.width, input_height);
                    overlay_cursor = widget.render_with_cursor(input, frame.buffer_mut());
                }
                if hint_height > 0 {
                    let (hint, ink) = if follow_hint {
                        (
                            hint.to_owned(),
                            super::overlays::color_role(self.ui.settings.as_ref(), "dim_text"),
                        )
                    } else {
                        (format!("  {hint}"), terminal_class(&styles, "hint", style))
                    };
                    frame.render_widget(
                        Paragraph::new(hint).style(ink),
                        Rect::new(
                            area.x,
                            overlay_top + body_height + input_height + hint_margin,
                            area.width,
                            hint_height,
                        ),
                    );
                }
                let trail = u16::from(!follow_hint && !full_height);
                let height = (top
                    + status_height
                    + body_height
                    + input_height
                    + hint_margin
                    + hint_height
                    + trail)
                    .min(area.height);
                if properties.restore_input_to_bottom && follow_hint && height < area.height {
                    // Full-screen catalogs retain the root foreground on
                    // the blank lines below the footer, including on resize.
                    let tail = Rect::new(area.x, area.y + height, area.width, area.height - height);
                    frame.buffer_mut().set_style(tail, style);
                }
                return (height, overlay_cursor);
            }
            self.output.overlay = false;
            use super::shell_layout::{input_style, recalled_status_fragments, status_fragments};
            use super::text_layout::{clip_visible, input_rows, visible_width, word_wrapped_rows};
            let settings = self.ui.settings.as_ref();
            let styles = settings.get("terminal_styles", Value::Null);
            let paint = |name| terminal_class(&styles, name, input_style(settings));
            let term_rows = usize::from(area.height);
            let term_cols = usize::from(area.width);
            let prompt = self.prompt_prefix(term_cols);
            let prompt_width = prompt.width().min(term_cols.saturating_sub(1));
            let input_width = term_cols - prompt_width;
            let visible_prompt = prompt_display_buffer(&self.input_buffer);
            let source = visible_prompt.as_ref().unwrap_or(&self.input_buffer);
            let question_or_hint = if self.mascot_response.question().is_empty() {
                self.mascot_hint.clone()
            } else {
                self.mascot_response.question().to_owned()
            };
            let show_mascot = source.text().is_empty();
            let queue_visible = !self.output.queued_messages().is_empty();
            let hint = if show_mascot && !queue_visible {
                question_or_hint.as_str()
            } else {
                ""
            };
            let display = if hint.is_empty() { source.text() } else { hint };
            let logical_rows = display.split('\n').count();
            let requested = display
                .split('\n')
                .map(|line| word_wrapped_rows(line, input_width))
                .sum::<usize>()
                .clamp(1, 10);
            let gap = if self.output.has_dynamic() || !self.projection_lines.is_empty() {
                settings
                    .get("spacing.dynamic_gap_rows", 1.into())
                    .as_u64()
                    .unwrap_or(1) as usize
            } else {
                0
            };
            let exit_hint = self.exit_confirmation();
            let mut activity = self.output.activity.render(term_cols);
            if let Some(hint) = exit_hint {
                activity.splice(0..0, [Line::default(), Line::styled(hint, paint("hint"))]);
            }
            let queued_capacity =
                ShellOutput::queued_capacity(term_rows, requested, activity.len());
            let queued = self
                .output
                .queued_rows(settings, term_cols, queued_capacity);
            // Small terminals give up shrinkable rows before the focused input.
            let mut fixed_room = term_rows.saturating_sub(1);
            let mut reserve = |n: usize| {
                let h = fixed_room.min(n);
                fixed_room -= h;
                h
            };
            let status_height = reserve(1);
            let frame_height = reserve(1);
            let activity_height = reserve(activity.len());
            let queue_height = reserve(queued.len());
            let spacer = reserve(1);
            let top_gap = reserve(gap);
            let input_height = requested.min(fixed_room + 1);
            let remaining = (fixed_room + 1).saturating_sub(input_height);
            let mut mascot_width = input_width;
            let now = Instant::now();
            let mut mascot_lines = if show_mascot {
                self.mascot_response.render(mascot_width, now, settings)
            } else {
                Arc::from([])
            };
            let mascot_height = remaining.min(mascot_lines.len());
            let mascot_overflow = mascot_height > 0 && mascot_lines.len() > mascot_height;
            if mascot_overflow && mascot_width > 1 {
                mascot_width -= 1;
                mascot_lines = self.mascot_response.render(mascot_width, now, settings);
            }
            let mascot_height = mascot_height.min(mascot_lines.len());
            let mascot_top = self
                .mascot_response
                .viewport(mascot_lines.len(), mascot_height);
            let fixed = FixedLayout {
                top_gap,
                mascot_answer: mascot_height,
                below: activity_height,
                queued: queue_height,
                input: input_height,
                frame: frame_height,
                status: status_height,
                ..Default::default()
            };
            let completion_height_limit = if self.completions.is_empty() {
                0
            } else {
                fixed.completion_height_limit(term_rows, term_cols)
            };
            let budget =
                fixed.dynamic_row_budget(term_rows, term_cols, completion_height_limit != 0, false);
            let body = self
                .output
                .dynamic_ansi(Some(frame_id), area.width, area.height, budget)
                .unwrap_or_default();
            let mut dynamic = self.projection_lines.clone();
            while dynamic.first().is_some_and(|r| r.spans.is_empty()) {
                dynamic.remove(0);
            }
            if !dynamic.is_empty() && !self.output.static_tail_blank {
                dynamic.insert(0, Line::default());
            }
            dynamic.extend(super::agent::tool_view::ansi_rows_for_panel(&body));
            let mut dynamic_rows = 0;
            if !dynamic.is_empty() {
                // Rich formats blocks to the viewport before displaying
                // them. Retain the colors and explicit blank lines of both
                // the typed projection and ANSI-backed notices.
                let text = Text::from(dynamic);
                let paragraph = dynamic_paragraph(text, area.width).style(input_style(settings));
                let rows = paragraph.line_count(area.width);
                let dynamic_height = rows.min(budget);
                if dynamic_height > 0 {
                    let mut offset = 0;
                    let mut first = area.y;
                    let mut height = dynamic_height;
                    if rows > dynamic_height {
                        let show_summary = dynamic_height >= 2 && !self.projection_lines.is_empty();
                        height -= usize::from(show_summary);
                        offset = rows - height;
                        if show_summary {
                            let args = json!({"n":offset});
                            let notice = self
                                .ui
                                .localization()
                                .t("shell.more_lines", args.as_object().unwrap())
                                .unwrap_or_else(|_| format!("{offset} more lines"));
                            let secondary = settings.get("styles.secondary", Value::Null);
                            let ink = super::configuration::themes::terminal_style(
                                secondary.as_str().unwrap_or_default(),
                            );
                            frame.render_widget(
                                Paragraph::new(notice).style(ink),
                                Rect::new(area.x, first, area.width, 1),
                            );
                            first += 1;
                        }
                    }
                    frame.render_widget(
                        paragraph.scroll((u16::try_from(offset).unwrap_or(u16::MAX), 0)),
                        Rect::new(area.x, first, area.width, height as u16),
                    );
                }
                dynamic_rows = dynamic_height;
            }
            let mut y = area.y + (dynamic_rows + top_gap) as u16;
            if queue_height > 0 {
                let rows = queued.as_ref();
                frame.render_widget(
                    Paragraph::new(Text::from(rows[rows.len() - queue_height..].to_vec())),
                    Rect::new(area.x, y, area.width, queue_height as u16),
                );
                y += queue_height as u16;
            }
            if status_height > 0 {
                let mut status = if self.notice_text.is_empty() {
                    self.output.status.clone()
                } else {
                    clip_visible(&self.notice_text, term_cols.saturating_sub(6).max(1), "…")
                };
                let upper_frame = if !self.recalled_drafts.is_empty() {
                    status = self
                        .ui
                        .localization()
                        .t(
                            "queue.recalled",
                            json!({"n":self.recalled_drafts.len()}).as_object().unwrap(),
                        )
                        .unwrap_or_default();
                    recalled_status_fragments(&status, term_cols, settings)
                } else if queue_visible {
                    status_fragments("", term_cols, settings)
                } else {
                    status_fragments(&status, term_cols, settings)
                };
                frame.render_widget(
                    Paragraph::new(upper_frame),
                    Rect::new(area.x, y, area.width, 1),
                );
                y += 1;
            }
            if prompt_width != 0 {
                frame.render_widget(
                    Paragraph::new(prompt),
                    Rect::new(area.x, y, prompt_width as u16, 1),
                );
            }
            let input_rect = Rect::new(
                area.x + prompt_width as u16,
                y,
                input_width as u16,
                input_height as u16,
            );
            let suggestion = self
                .input_buffer
                .suggestion
                .as_deref()
                .filter(|_| source.cursor_byte() == source.text().len())
                .map(|s| (s, paint("auto-suggestion")));
            let (shown, cursor) = if hint.is_empty() {
                let input =
                    self.prompt
                        .highlight_images(display, settings, self.diagnostics.as_ref());
                input_rows(
                    input,
                    logical_rows,
                    Some(source.cursor_position()),
                    suggestion,
                    input_width,
                    input_height,
                )
            } else {
                let (rows, _) = input_rows(
                    Text::raw(hint).style(paint("mascot.hint")),
                    logical_rows,
                    None,
                    None,
                    input_width,
                    input_height,
                );
                (rows, Some((0, 0)))
            };
            if managed && source.text().contains('\n') && shown.len() > 1 {
                let row = shown.len() - 2;
                let x = shown[row].width().saturating_add(1);
                if x < usize::from(input_rect.width) && row < usize::from(input_rect.height) {
                    *tail = Some((input_rect.x + x as u16, input_rect.y + row as u16));
                }
            }
            frame.render_widget(
                Paragraph::new(Text::from(shown)).style(input_style(settings)),
                input_rect,
            );
            let cursor = cursor.map(|(x, y)| {
                if x >= input_rect.width {
                    // PTK falls back to the window origin when its trailing
                    // virtual cursor is outside the visible input area.
                    (area.x, area.y)
                } else {
                    (input_rect.x + x, input_rect.y + y)
                }
            });
            y += input_height as u16;
            if mascot_height > 0 {
                let visible = &mascot_lines[mascot_top..mascot_top + mascot_height];
                let reply = Rect::new(input_rect.x, y, mascot_width as u16, mascot_height as u16);
                frame.render_widget(Paragraph::new(Text::from(visible.to_vec())), reply);
                if mascot_overflow {
                    use ratatui::widgets::{Scrollbar, ScrollbarOrientation, ScrollbarState};
                    let mut position = ScrollbarState::new(mascot_lines.len() - mascot_height + 1)
                        .position(mascot_top);
                    let track =
                        Rect::new(area.right().saturating_sub(1), y, 1, mascot_height as u16);
                    self.mascot_scrollbar = Some(track);
                    frame.render_stateful_widget(
                        Scrollbar::new(ScrollbarOrientation::VerticalRight)
                            .begin_symbol(None)
                            .end_symbol(None),
                        track,
                        &mut position,
                    );
                }
                y += mascot_height as u16;
            }
            if frame_height > 0 {
                let mut lower = self.dictation.status(&self.ui);
                if lower.is_empty() && !queue_visible && self.recalled_drafts.is_empty() {
                    if let Some((distance, total)) = self.input_buffer.history_position() {
                        lower = format!("{distance}/{total}");
                    }
                }
                let lower = status_fragments(&lower, term_cols, settings);
                frame.render_widget(Paragraph::new(lower), Rect::new(area.x, y, area.width, 1));
                y += 1;
            }
            let menu_height = self.completions.len().min(completion_height_limit).min(
                term_rows.saturating_sub(usize::from(y - area.y) + activity_height + spacer + 1),
            );
            if menu_height > 0 {
                let selection = self.completion_cursor.unwrap_or(0);
                let start = super::shell_layout::completion_scroll(
                    self.completion_scroll,
                    selection,
                    self.completions.len(),
                    menu_height,
                );
                self.completion_scroll = start;
                let name_width = self
                    .completions
                    .iter()
                    .map(|c| visible_width(&c.display))
                    .max()
                    .unwrap_or(0)
                    .saturating_add(2)
                    .max(7)
                    .min(term_cols - 1);
                let meta_width = self
                    .completions
                    .iter()
                    .take(200)
                    .map(|c| visible_width(&c.display_meta))
                    .max()
                    .filter(|n| *n != 0)
                    .map_or(0, |n| (n + 2).min(term_cols - 1 - name_width));
                let cell = |text, w: usize, class| {
                    if w < 2 {
                        return Span::styled(" ".repeat(w), paint(class));
                    }
                    let clipped = clip_visible(text, w - 2, "...");
                    let pad = w.saturating_sub(1 + visible_width(&clipped));
                    Span::styled(format!(" {clipped}{}", " ".repeat(pad)), paint(class))
                };
                // The single-cell margin is still a button on a list
                // that fits entirely, not an empty scrollbar track.
                let thumb = menu_height * start / self.completions.len();
                let thumb_end = thumb + (menu_height * menu_height / self.completions.len()).max(1);
                let rows = self
                    .completions
                    .iter()
                    .enumerate()
                    .skip(start)
                    .take(menu_height)
                    .map(|(i, item)| {
                        let current = self.completion_cursor == Some(i);
                        let name_style = if current {
                            "completion-menu.completion.current"
                        } else {
                            "completion-menu.completion"
                        };
                        let meta_style = if current {
                            "completion-menu.meta.completion.current"
                        } else {
                            "completion-menu.meta.completion"
                        };
                        let track = if (thumb..=thumb_end).contains(&(i - start)) {
                            "scrollbar.button"
                        } else {
                            "scrollbar.background"
                        };
                        Line::from(vec![
                            cell(&item.display, name_width, name_style),
                            cell(&item.display_meta, meta_width, meta_style),
                            Span::styled(" ", paint(track)),
                        ])
                    })
                    .collect::<Vec<_>>();
                frame.render_widget(
                    Paragraph::new(rows),
                    Rect::new(area.x, y, area.width, menu_height as u16),
                );
                y += menu_height as u16;
            }
            if activity_height > 0 {
                activity.truncate(activity_height);
                frame.render_widget(
                    Paragraph::new(Text::from(activity)),
                    Rect::new(area.x, y, area.width, activity_height as u16),
                );
                y += activity_height as u16;
            }
            (y - area.y + spacer as u16, cursor)
        })
    }

    fn exit_confirmation(&self) -> Option<String> {
        self.confirm_exit_until
            .filter(|deadline| *deadline >= Instant::now())?;
        let bindings = self.ui.settings.get("keybinds", json!({}));
        let shortcut = bindings
            .get("exit")
            .and_then(Value::as_str)
            .unwrap_or("ctrl+d");
        self.ui
            .localization()
            .t(
                "keybinds.exit_confirm",
                json!({"shortcut":shortcut}).as_object().unwrap(),
            )
            .ok()
    }

    pub fn set_stream(&mut self, text: String) {
        let text = self.present_math(text);
        if text.is_empty() {
            self.output.clear_dynamic("working");
        } else {
            self.output.set_dynamic(
                "working",
                Some(DynamicValue::Static(Renderable::Styled(text.into()))),
            );
        }
        self.invalidate();
    }

    fn localized_notice(&mut self, key: &str) {
        let text = self
            .ui
            .localization()
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into());
        self.output.show_notice(
            DynamicValue::Static(Renderable::Styled(text.into())),
            Instant::now(),
        );
        self.invalidate();
    }

    fn present_math(&self, text: String) -> String {
        if let Some(converter) = &self.ui.latex_converter {
            super::formatting::latex_to_unicode(&text, Some(converter.as_ref()), false)
                .unwrap_or(text)
        } else {
            text
        }
    }

    /// Poll active indicators promptly, and reduce idle wakeups when the
    /// terminal is displaying a stable overlay or has no mascot.
    pub fn tick_interval(&self) -> Duration {
        let visible = self.overlay.is_none();
        let mascot = visible && self.ui.settings.get("mascot.enabled", false.into()) == true;
        let active = self.confirm_exit_until.is_some()
            || self.dictation.recording()
            || mascot
            || (visible
                && (self.output.animating(self.output.activity.animated())
                    || (!self.mascot_response.question().is_empty()
                        && !self.mascot_response.complete())));
        Duration::from_millis(if active { 100 } else { 250 })
    }

    fn show_choice(&mut self, request: super::overlays::ChoiceRequest) {
        self.overlay_buffer = Buffer::default();
        self.overlay = Some(Box::new(super::overlays::ChoiceOverlay::new(request)));
        self.overlay_render_cache.clear();
        self.invalidate();
    }

    fn show_idle_choice(&mut self, pending: &mut Option<super::overlays::ChoiceRequest>) {
        if self.overlay.is_some()
            || self
                .menu_chain
                .as_ref()
                .is_some_and(|chain| chain.has_changed().is_ok())
            || !self.input_buffer.text().is_empty()
            || !self.prompt.pending_images().is_empty()
            || self.clipboard_job.is_some()
            || self.dictation.recording()
            || self.confirm_exit_until.is_some()
            || !self.projection_lines.is_empty()
            || !self.output.queued_messages().is_empty()
            || self.output.has_dynamic()
        {
            return;
        }

        if let Some(request) = pending
            .take()
            .filter(|request| !request.response.is_closed())
        {
            self.show_choice(request);
        }
    }

    fn dismiss_overlay(&mut self) {
        self.catalog_handoff = self
            .menu_chain
            .clone()
            .or_else(|| self.overlay.as_mut()?.take_catalog_handoff());
        self.overlay = None;
        self.overlay_render_cache.clear();
        self.overlay_buffer = Buffer::default();
    }

    /// Advance the native Shell's viewport timers without owning a key reader.
    pub fn tick(&mut self, now: Instant) {
        if let Some(deadline) = self.confirm_exit_until {
            if deadline <= now {
                self.confirm_exit_until = None;
            }
            self.invalidate();
        }
        let mut overlay_changed = self
            .overlay
            .as_mut()
            .is_some_and(|overlay| overlay.tick(now));
        if self
            .overlay
            .as_mut()
            .is_some_and(|overlay| overlay.take_reset_text())
        {
            self.overlay_buffer = Buffer::default();
            self.notify_overlay_text();
            overlay_changed = true;
        }
        if self
            .overlay
            .as_ref()
            .is_some_and(|overlay| overlay.is_finished())
        {
            self.dismiss_overlay();
            overlay_changed = true;
        }
        let mascot_animation = self.overlay.is_none()
            && self.input_buffer.text().is_empty()
            && self.mascot_response.animation_changed(now);
        if overlay_changed
            || mascot_animation
            || self.dictation.recording()
            || self.output.expire_notice(now)
            || self.output.animating(self.output.activity.animated())
        {
            self.invalidate();
        }
    }

    /// Only write validated colors, never unchecked configuration text.
    fn update_terminal_colors(
        &self,
        colors: &mut Option<TerminalBackground<io::Stdout>>,
    ) -> io::Result<()> {
        let Some(colors) = colors else { return Ok(()) };
        let terminal_color = |color: &str| {
            if color.trim().eq_ignore_ascii_case("default") {
                return Some("default".into());
            }
            crate::infrastructure::configuration::ui::rgb(color)
                .map(|[r, g, b]| format!("#{r:02x}{g:02x}{b:02x}"))
        };
        let setting = |name| {
            self.ui
                .settings
                .get(name, Value::Null)
                .as_str()
                .and_then(terminal_color)
        };
        let background = self
            .overlay
            .as_ref()
            .and_then(|overlay| overlay.background_color())
            .and_then(terminal_color)
            .or_else(|| setting("colors.bg_output"));
        if let Some(background) = background {
            colors.update(&background, setting("colors.fg_primary").as_deref())?;
        }
        Ok(())
    }

    fn redraw_interval(&self) -> io::Result<Duration> {
        let fps = self.ui.settings.get("animation.max_fps", Value::Null);
        fps.as_u64()
            .and_then(|fps| Duration::from_secs(1).checked_div(fps as u32))
            .ok_or_else(|| io::Error::other("Invalid animation.max_fps"))
    }

    pub async fn run(
        &mut self,
        updates: &mut mpsc::UnboundedReceiver<ShellUpdate>,
    ) -> io::Result<()> {
        #[cfg(unix)]
        let result = {
            use tokio::signal::unix::{signal, SignalKind};
            let mut terminate = signal(SignalKind::terminate())?;
            tokio::select! {
                result = self.run_inner(updates) => result,
                _ = terminate.recv() => Ok(()),
            }
        };
        #[cfg(not(unix))]
        let result = self.run_inner(updates).await;
        self.output.cancel_notice();
        self.dictation.close().await;
        result
    }
    async fn run_inner(
        &mut self,
        updates: &mut mpsc::UnboundedReceiver<ShellUpdate>,
    ) -> io::Result<()> {
        let stdout = io::stdout();
        if !stdout.is_terminal() {
            return Err(io::Error::other("Interactive terminal requires a TTY"));
        }
        let diagnostics = self.diagnostics.clone();
        let mut raw = Some(RawTerminal::enter(diagnostics.clone())?);
        let mut terminal = TerminalApplication::with_shell(stdout, true)?;
        // Perform the initial cursor query before connecting the sole VT
        // reader. The Windows Crossterm backend reads native console events,
        // not a VT byte stream, and cannot reliably capture OSC responses.
        let mut input = EventStream::new();
        let mut colors = console_background();
        self.update_terminal_colors(&mut colors)?;
        let mut next_tick = tokio::time::Instant::now();
        let mut pending_updates = 0usize;
        let mut history_batch_ready = false;
        let mut drain_handoff = false;
        let mut idle_choice = None;
        let mut menu_loading = false;
        let mut painted_menu_spinner = false;
        let mut redraw_interval = self.redraw_interval()?;
        let mut next_redraw = Instant::now();
        let mut next_shimmer = next_redraw;
        let mut shimmer: Option<(usize, super::agent::working_view::WorkingShimmer)> = None;
        let mut welcome_meta = WelcomeMetadata::default();
        let mut welcome_tail = None::<(u16, u16)>;
        while !self.stopped {
            if self.overlay.is_some() {
                self.catalog_handoff = None;
            }
            if self.overlay.is_some() || updates.is_empty() {
                drain_handoff = false;
            }
            let handing_off_catalog = self.catalog_handoff.is_some() || drain_handoff;
            if idle_choice.is_some() && !handing_off_catalog && updates.is_empty() {
                self.show_idle_choice(&mut idle_choice);
            }
            if self.mascot_scrollbar_track().is_none() {
                // A draft/overlay/ownership change disables the old rail
                // before presenting the replacement viewport.
                if let Some(raw) = raw.as_mut() {
                    raw.set_mouse_capture(false)?;
                }
            }
            // The provider's 100 ms ticker owns the expensive preview. Sample
            // just the projected Working label at the existing paint cadence.
            // Use wall-independent elapsed time, not a backlog of timer ticks.
            let animate = shimmer.is_some()
                && self.overlay.is_none()
                && !handing_off_catalog
                && updates.is_empty();
            if animate && Instant::now() >= next_shimmer.max(next_redraw) {
                next_shimmer = Instant::now() + redraw_interval;
                match shimmer
                    .as_ref()
                    .and_then(|(row, wave)| wave.advance(self.projection_lines.get_mut(*row)?))
                {
                    Some(changed) => self.redraw |= changed,
                    None => shimmer = None,
                }
            }
            // The publisher may enqueue a completed transcript block and its
            // updated live tail back-to-back. Render their latest state once.
            // Keep the last complete view while the command decides what is
            // next. Never interleave a prompt or its scrollback with menus.
            let paint_due = !handing_off_catalog
                && self.redraw
                && (history_batch_ready || updates.is_empty() || pending_updates >= 128);
            // A real I/O wait can show progress. Its completed menu must not
            // leave that transient frame on screen for another full interval.
            let replaces_spinner = painted_menu_spinner && self.overlay.is_some();
            if paint_due
                && (history_batch_ready || replaces_spinner || Instant::now() >= next_redraw)
            {
                history_batch_ready = false;
                next_redraw = Instant::now() + redraw_interval;
                self.render(&mut terminal)?;
                painted_menu_spinner = menu_loading && self.overlay.is_none();
                pending_updates = 0;
            }
            if let Some(raw) = raw.as_mut() {
                raw.set_mouse_capture(self.mascot_scrollbar_track().is_some())?;
            }
            let key_deadline = colors.as_ref().and_then(TerminalBackground::key_deadline);
            tokio::select! {
                _ = tokio::time::sleep_until(next_shimmer.max(next_redraw).into()), if animate && !self.redraw => {},
                // A final solitary update must still repaint at its deadline,
                // even if there is no more input or output to wake the loop.
                _ = tokio::time::sleep_until(next_redraw.into()), if paint_due && self.redraw => {},
                _ = async {
                    if let Some(lease) = self.catalog_handoff.as_mut() {
                        let _ = lease.changed().await;
                    }
                }, if self.catalog_handoff.is_some() => {
                    self.catalog_handoff = None;
                    if self.menu_chain.as_ref().is_some_and(|chain| chain.has_changed().is_err()) {
                        self.menu_chain = None;
                    }
                    drain_handoff = true;
                    self.invalidate();
                },
                // Input stays queued on the TTY during a catalog handoff. A
                // following key must reach the parent, not the ordinary prompt.
                // Also preserve input ordering during clipboard capture.
                event=input.next(), if self.clipboard_job.is_none() && !handing_off_catalog=>match event{
                    Some(Ok(event))=>{
                        // Process printable keys already buffered by the
                        // terminal before painting. Drawing "/" on its own for a
                        // single "/help" write needlessly scrolls away the
                        // welcome panel to make room for a full menu.
                        let mut event = event;
                        for n in 0..128 {
                            if let Event::Resize(width, _) = event {
                                #[cfg(unix)]
                                terminal.reanchor_shell()?;
                                self.status_refresh.notify_one();
                                if let Some((old_width, previous)) = welcome_tail {
                                    if let Some(lines) = self.on_welcome_refresh.as_ref().and_then(|render| render(&welcome_meta)) {
                                        let columns = width.max(1);
                                        let reflowed = previous.saturating_sub(2).saturating_mul(old_width.div_ceil(columns).saturating_sub(1));
                                        let painted = lines.iter().map(Line::width).max().unwrap_or_default() as u16;
                                        welcome_tail = Some((painted, lines.len() as u16));
                                        terminal.refresh_welcome(previous.saturating_add(reflowed), lines);
                                    }
                                }
                            }
                            let printable = matches!(&event, Event::Key(k)
                                if matches!(k.code, KeyCode::Char(_))
                                    && !k.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT));
                            match colors.as_mut() {
                                Some(guard) => guard.filter_event(event, |key| self.handle_event(key)),
                                None => self.handle_event(event),
                            }
                            if !printable || n == 127 || self.clipboard_job.is_some() || self.stopped || self.overlay.is_some() || self.catalog_handoff.is_some() {
                                break;
                            }
                            match input.next().now_or_never() {
                                Some(Some(Ok(next))) => event = next,
                                Some(Some(Err(e))) => return Err(e),
                                _ => break,
                            }
                        }
                    },
                    Some(Err(error))=>return Err(error),
                    None=>{let _=self.submissions.send((SUBMIT_EOF,String::new()));break;}
                },
                _=tokio::time::sleep_until(key_deadline.unwrap_or_else(Instant::now).into()),
                    if key_deadline.is_some() && self.clipboard_job.is_none() && !handing_off_catalog => {
                        if let Some(guard) = colors.as_mut() {
                            guard.flush_keys(|event| self.handle_event(event));
                        }
                    },
                event=self.dictation_receiver.recv()=>if let Some(event)=event{
                    let (key,error)=self.dictation.event(event,&self.ui,&mut self.input_buffer,self.overlay.is_some());
                    if let Some(error)=error{self.diagnostics.record("warning","terminal.dictation.capture_failed",&error,&JsonMap::new());}
                    if let Some(key)=key{self.localized_notice(key);}
                    self.invalidate();
                },
                capture=receive_capture(&mut self.clipboard_job), if self.clipboard_job.is_some()=>{
                    if let Some(capture)=capture { self.apply_clipboard_capture(capture); }
                },
                update=updates.recv()=>{pending_updates+=1;match update{
                    Some(ShellUpdate::MenuChain(receiver)) => {
                        self.menu_chain = Some(receiver);
                    },
                    Some(ShellUpdate::Queued(messages, status))=>{
                        if self.output.set_queued_messages(messages) || self.queue_status!=status {
                            self.queue_status=status;
                            self.invalidate();
                        }
                    },
                    Some(ShellUpdate::DynamicLine(key, value))=>{
                        if key == "menu-wait" {
                            menu_loading = value.is_some();
                        }
                        let value = value.map(|text| {
                            let settings = self.ui.settings.clone();
                            if key == "menu-wait" {
                                DynamicValue::Dynamic(Box::new(move || {
                                    let tick = crate::infrastructure::tools::runtime::background::monotonic() * 10.;
                                    let frame = super::super::commands::menus::_style::spinner_frame(
                                        &text, settings.as_ref(), tick as usize,
                                    );
                                    Renderable::Styled(frame)
                                }))
                            } else if key == "busy" {
                                let started = Instant::now();
                                DynamicValue::Dynamic(Box::new(move || {
                                    let frame = super::super::commands::activity_display::busy_frame(
                                        &text, settings.as_ref(), started.elapsed(),
                                    );
                                    Renderable::Styled(frame)
                                }))
                            } else {
                                let secondary = settings.get("styles.secondary", Value::Null);
                                let ink = super::configuration::themes::terminal_style(secondary.as_str().unwrap_or_default());
                                DynamicValue::Static(Renderable::Styled(Text::styled(text, ink)))
                            }
                        });
                        if self.output.set_dynamic(&key,value){self.invalidate();}
                    },
                    Some(ShellUpdate::Stream(text))=>self.set_stream(text),
                    Some(ShellUpdate::StaticLines(lines))=>{
                        if let Some(last)=lines.last(){self.output.static_tail_blank=last.spans.iter().all(|span|span.content.trim().is_empty());}
                        welcome_tail = None;
                        terminal.insert_lines(lines)?;
                        self.invalidate();
                    },
                    Some(ShellUpdate::Welcome(lines, metadata))=>{
                        welcome_meta = metadata;
                        let painted = lines.iter().map(Line::width).max().unwrap_or_default() as u16;
                        welcome_tail = Some((painted, lines.len() as u16));
                        // The original welcome already lives above the Shell
                        // when its first top-level output arrives.
                        terminal.insert_lines(lines)?;
                        self.output.static_tail_blank=false;
                        self.invalidate();
                    },
                    Some(ShellUpdate::StartupReady(counts, telegram))=>{
                        if let Some((lsp, mcp)) = counts {
                            welcome_meta.lsp = lsp;
                            welcome_meta.mcp = mcp;
                        }
                        if let Some(info) = telegram {
                            welcome_meta.telegram = info;
                        }
                        if let Some((_, previous)) = welcome_tail {
                            if let Some(lines) = self.on_welcome_refresh.as_ref().and_then(|render| render(&welcome_meta)) {
                                let painted = lines.iter().map(Line::width).max().unwrap_or_default() as u16;
                                welcome_tail = Some((painted, lines.len() as u16));
                                terminal.refresh_welcome(previous, lines);
                                self.invalidate();
                            }
                        }
                    },
                    Some(ShellUpdate::LinkedEcho(mut block))=>{
                        if !self.output.static_tail_blank {
                            block.prepend_blank();
                        }
                        welcome_tail = None;
                        terminal.insert_transcript_block(block)?;
                        self.output.static_tail_blank=true;
                        self.invalidate();
                    },
                    Some(ShellUpdate::Echo(mut text))=>{
                        if !self.output.static_tail_blank {
                            text.insert(0, '\n');
                        }
                        welcome_tail = None;
                        terminal.insert_text(&text)?;
                        self.output.static_tail_blank=true;
                        self.invalidate();
                    },
                    Some(ShellUpdate::EnsureStaticBlank)=>{
                        if !self.output.static_tail_blank{
                            welcome_tail = None;
                            terminal.insert_lines(vec![ratatui::text::Line::default()])?;
                            self.output.static_tail_blank=true;
                            self.invalidate();
                        }
                    },
                    Some(ShellUpdate::MentorRefresh)=>self.invalidate(),
                    Some(ShellUpdate::MascotHint(text))=>{
                        self.mascot_hint=text;
                        self.invalidate();
                    },
                    Some(ShellUpdate::Mascot(update))=>self.update_mascot(update, Instant::now()),
                    Some(ShellUpdate::MascotClear)=>{
                        self.mascot_response.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::MentorRow(text,open,status))=>{
                        let action = open.map(|callback| Box::new(move || callback()) as Box<dyn Fn()>);
                        self.output.activity.set_mentor(&text,action,&status);
                        self.invalidate();
                    },
                    Some(ShellUpdate::ActivityRows(specs))=>{
                        self.output.activity.replace_rows(specs);
                        self.invalidate();
                    },
                    Some(ShellUpdate::AttachActivityRow(spec))=>{
                        self.output.activity.attach_rows(spec.key.clone(),spec.into_group(),None);
                        self.invalidate();
                    },
                    Some(ShellUpdate::DetachActivityRow(key))=>{
                        self.output.activity.detach_rows(&key);
                        self.invalidate();
                    },
                    Some(ShellUpdate::DirectShellOutput(call,result))=>{
                        let width=term_size().0 as usize;
                        let rows=use_ui_settings(self.ui.settings.clone(),|| {
                            crate::interfaces::cli::commands::shell_command::render_direct_shell_output(&call,&result,width)
                        });
                        self.output.static_tail_blank=true;
                        welcome_tail = None;
                        terminal.insert_lines(rows)?;
                        self.invalidate();
                    },
                    Some(ShellUpdate::ActivityOverlay(view))=>{
                        if self.overlay.is_none() && !handing_off_catalog && !view.is_finished(){
                            self.overlay_buffer=Buffer::default();
                            self.overlay=Some(view);
                            self.overlay_render_cache.clear();
                            self.invalidate();
                        }
                    },
                    Some(ShellUpdate::WorkingShimmer(row, wave)) => {
                        shimmer = Some((row, wave));
                    },
                    Some(ShellUpdate::PresentationFrame{lines,transcript})=>{
                        shimmer = None;
                        self.projection_lines=lines;
                        for PresentationBlock{mut lines,separator,mut link} in transcript {
                            let blank = |r: &Line<'_>| {
                                r.spans.iter().all(|span| {
                                    span.content.trim().is_empty()
                                        && r.style.patch(span.style).bg.is_none()
                                })
                            };
                            if separator && !self.output.static_tail_blank && lines.first().is_some_and(|r| !blank(r)) {
                                lines.insert(0, Line::default());
                                if let Some(link) = &mut link {
                                    link.row += 1;
                                }
                            }
                            self.output.static_tail_blank = lines.last().is_none_or(|line| {
                                line.spans.iter().all(|span| span.content.trim().is_empty())
                            });
                            welcome_tail = None;
                            terminal.insert_linked_lines(lines, link)?;
                        }
                        self.invalidate();
                    },
                    Some(ShellUpdate::ProjectedLines(lines))=>{
                        shimmer = None;
                        // Stream callbacks may publish a whole series of identical
                        // samples. Do not send synchronized cursor-only frames for
                        // them. Activity rows and dynamic renderers are closures:
                        // their labels can change without altering these lines.
                        let changed = lines != self.projection_lines
                            || !self.output.activity.rows.is_empty()
                            || self.output.activity.mentor_row.is_some()
                            || self.output.has_dynamic();
                        self.projection_lines = lines;
                        // Modal overlays own the entire surface. Keep their
                        // hidden tail current without a repaint on each tick.
                        if changed && self.overlay.is_none() {
                            self.invalidate();
                        }
                    },
                    Some(ShellUpdate::Notice(text))=>{
                        self.output.show_notice(DynamicValue::Static(Renderable::Styled(text.into())),Instant::now());
                        self.invalidate();
                    },
                    Some(ShellUpdate::AgentError(error))=>{
                        // Failed turns are permanent transcript blocks, not
                        // three-second command notices.
                        let ink = super::overlays::color_role(self.ui.settings.as_ref(), "error");
                        let mut lines = Vec::new();
                        if !self.output.static_tail_blank {
                            lines.push(Line::default());
                        }
                        let label = self.ui.localization().t("status.agent_error", &Default::default()).map_err(io::Error::other)?;
                        let error = crate::infrastructure::configuration::logger::_redact_sensitive_text(&error);
                        lines.push(Line::styled(format!("{label}: {error}"), ink));
                        lines.push(Line::default());
                        welcome_tail = None;
                        terminal.insert_lines(lines)?;
                        self.output.static_tail_blank = true;
                        self.mascot_hint.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::SecondaryNotice(text))=>{
                        let secondary = self.ui.settings.get("styles.secondary", Value::Null);
                        let style = super::configuration::themes::terminal_style(secondary.as_str().unwrap_or_default());
                        self.output.show_notice(
                            DynamicValue::Static(Renderable::Styled(Text::styled(text, style))),
                            Instant::now(),
                        );
                        self.invalidate();
                    },
                    Some(ShellUpdate::ClipboardDirectoryRenamed { previous, current })=>{
                        // A late rename must not retarget a different live/queued session.
                        if self.attachment_directory.as_ref() == Some(&previous) {
                            self.cancel_clipboard_capture();
                            self.prompt.relocate_clipboard_paths(&previous, &current);
                            for draft in self.recalled_drafts.iter_mut().flatten() {
                                draft.prompt.relocate_clipboard_paths(&previous, &current);
                            }
                            self.attachment_directory=Some(current);
                            self.invalidate();
                        }
                    },
                    Some(ShellUpdate::SessionChanged(path))=>{
                        self.cancel_clipboard_capture();
                        self.attachment_directory=Some(path);
                        self.input_buffer.detach_payloads();
                        self.prompt.discard_draft();
                        for draft in self.recalled_drafts.iter_mut().flatten() {
                            draft.buffer.detach_payloads();
                            draft.prompt.discard_draft();
                        }
                        self.dictation.draft_submitted();
                        self.invalidate();
                    },
                    Some(ShellUpdate::HistoryBatchReady)=>history_batch_ready=true,
                    Some(ShellUpdate::LinkedReplaceTranscript(blocks))=>{
                        welcome_tail = None;
                        self.output.static_tail_blank = blocks.last().is_none_or(|block| {
                            block.text.lines().last().is_none_or(|line| line.trim().is_empty())
                        });
                        terminal.clear_transcript()?;
                        for block in blocks {
                            terminal.insert_transcript_block(block)?;
                        }
                        self.invalidate();
                    },
                    Some(ShellUpdate::ReplaceTranscript(blocks))=>{
                        welcome_tail = None;
                        terminal.replace_transcript(&blocks)?;
                        self.output.static_tail_blank=blocks.last().is_none_or(|text|text.lines().last().is_none_or(|line|line.trim().is_empty()));
                        self.invalidate();
                    },
                    Some(ShellUpdate::Clear)=>{
                        welcome_tail = None;
                        terminal.clear_transcript()?;
                        self.mascot_response.clear();
                        self.output.static_tail_blank = true;
                        self.invalidate();
                    },
                    Some(ShellUpdate::Mode(mode))=>{
                        if self.mode != mode { self.mode = mode; self.invalidate(); }
                    },
                    Some(ShellUpdate::Status(text))=>{
                        if self.output.status != text {
                            self.output.status = text;
                            if self.overlay.as_ref().is_none_or(|o| o.properties().show_status) {
                                self.invalidate();
                            }
                        }
                    },
                    Some(ShellUpdate::Reply(text))=>{
                        let text=self.present_math(text);
                        self.output.static_tail_blank=text.lines().last().is_none_or(|line|line.trim().is_empty());
                        welcome_tail = None;
                        terminal.insert_text(&text)?;
                        self.invalidate();
                    },
                    Some(ShellUpdate::LinkedAppend(block))=>{
                        self.output.static_tail_blank=block.text.lines().last().is_none_or(|line|line.trim().is_empty());
                        welcome_tail = None;
                        terminal.insert_transcript_block(block)?;
                        self.invalidate();
                    },
                    Some(ShellUpdate::Append(text))=>{
                        self.output.static_tail_blank=text.lines().last().is_none_or(|line|line.trim().is_empty());
                        welcome_tail = None;
                        terminal.insert_text(&text)?;
                        self.invalidate();
                    },
                    Some(ShellUpdate::OpenEditor(path, response))=>{
                        self.mascot_scrollbar = None;
                        drop(raw.take());
                        let result = crate::interfaces::cli::commands::menus::_editor::open_in_editor(&path).await;
                        raw = Some(RawTerminal::enter(diagnostics.clone())?);
                        terminal.resume_after_editor();
                        let _ = response.send(result);
                        self.invalidate();
                    },
                    Some(ShellUpdate::Stats(request))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(request);
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::Git(request))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(request);
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::Tasks(session))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(Box::new(super::agent::subagent_overlays::TasksOverlay::from_session(session)));
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::Poll(request))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(Box::new(super::poll::PollOverlay::new(request,self.ui.settings.clone())));
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::ReplaceCatalog{title,subtitle,items,remap})=>{
                        if self.overlay.as_mut().is_some_and(|overlay|overlay.replace_catalog(&title,subtitle,items,remap)){self.invalidate();}
                    },
                    Some(ShellUpdate::ReplaceChoices(items))=>{
                        if self.overlay.as_mut().is_some_and(|overlay|overlay.replace_menu_items(items)){self.invalidate();}
                    },
                    Some(ShellUpdate::MarkedChoice(request))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(Box::new(super::overlays::ChoiceOverlay::with_marks(request)));
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::PassivePreview(overlay))=>{
                        // A read-only shortcut must never displace a pending
                        // tool decision or an existing interactive command.
                        if self.overlay.is_none() && self.catalog_handoff.is_none() {
                            self.overlay_buffer=Buffer::default();
                            self.overlay=Some(overlay);
                            self.overlay_render_cache.clear();
                            self.invalidate();
                        }
                    },
                    Some(ShellUpdate::Sessions(selector))=>{
                        self.overlay_buffer=Buffer::from_text(&selector.navigation.query);
                        self.overlay_buffer.set_cursor_position(selector.navigation.query.chars().count());
                        self.overlay=Some(selector);
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::Models(selector))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(selector);
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::Themes(selector))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(selector);
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(change @ (ShellUpdate::ThemeChanged | ShellUpdate::NewSessionWelcome))=>{
                        self.overlay_render_cache.clear();
                        // The meter glyphs are part of the theme. Rebuild them
                        // without blocking the renderer on status collection.
                        self.status_refresh.notify_one();
                        if matches!(change, ShellUpdate::NewSessionWelcome) {
                            if let Some(welcome) = &self.on_new_session_welcome {
                                welcome(&welcome_meta);
                            }
                        }
                        self.invalidate();
                    },
                    Some(ShellUpdate::PluginCatalog(menu))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(menu);
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::ToolsCatalog(menu))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(menu);
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::CompactChoice(request))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(Box::new(super::overlays::ChoiceOverlay::new_compact(request)));
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::CompactStatusChoice(request, status))=>{
                        // The settings menu is rebuilt after a status toggle.
                        self.status_refresh.notify_one();
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(Box::new(super::overlays::ChoiceOverlay::with_status_preview(request, status)));
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::CompactMarkedChoice(request))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(Box::new(super::overlays::ChoiceOverlay::with_compact_marks(request)));
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::MenuOverlay(overlay))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(overlay);
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::IdleChoice(request))=>idle_choice=Some(request),
                    Some(ShellUpdate::Choice(request))=>self.show_choice(request),
                    Some(ShellUpdate::Text(request))=>{
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(Box::new(super::overlays::TextOverlay::with_settings(request,self.ui.settings.clone())));
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::Permission(prompt))=>{
                        use crate::interfaces::cli::commands::permission_prompt::PermissionOverlay;
                        let mut permission = PermissionOverlay::new(prompt,self.ui.settings.clone());
                        if self.overlay.as_ref().is_some_and(|overlay| overlay.is_passive_preview()) {
                            permission = permission.after_passive_preview();
                        }
                        self.overlay_buffer=Buffer::default();
                        self.overlay=Some(Box::new(permission));
                        self.overlay_render_cache.clear();
                        self.invalidate();
                    },
                    Some(ShellUpdate::Stop)|None=>self.stopped=true,
                }},
                _=tokio::time::sleep_until(next_tick)=>{
                    let delay = self.tick_interval();
                    self.tick(Instant::now());
                    if self.catalog_handoff.is_none() && !drain_handoff {
                        self.update_terminal_colors(&mut colors)?;
                        redraw_interval = self.redraw_interval()?;
                    }
                    next_tick = tokio::time::Instant::now() + delay;
                },

            }
        }
        if let Some(raw) = raw.as_mut() {
            let _ = raw.set_mouse_capture(false);
        }
        terminal.finish_pending(io::stdout)?;
        Ok(())
    }
}

pub struct PresentationBlock {
    pub lines: Vec<Line<'static>>,
    pub separator: bool,
    #[doc(hidden)]
    pub link: Option<super::transcript_links::TranscriptLink>,
}

pub async fn with_menu_chain<T>(
    updates: &tokio::sync::mpsc::UnboundedSender<ShellUpdate>,
    command: impl std::future::Future<Output = T>,
) -> T {
    let (_owner, receiver) = tokio::sync::watch::channel(());
    let _ = updates.send(ShellUpdate::MenuChain(receiver));
    command.await
}

pub enum ShellUpdate {
    MenuChain(tokio::sync::watch::Receiver<()>),
    Queued(Vec<String>, String),
    HistoryBatchReady,
    ReplaceTranscript(Vec<String>),
    #[doc(hidden)]
    LinkedReplaceTranscript(Vec<super::transcript_links::TranscriptBlock>),
    MentorRow(
        String,
        Option<super::agent::subagent_read_model::ChangeCallback>,
        String,
    ),
    MentorRefresh,
    MascotHint(String),
    Mascot(MascotUpdate),
    MascotClear,
    ActivityRows(Vec<super::rows::ActivityRowSpec>),
    AttachActivityRow(super::rows::ActivityRowSpec),
    DetachActivityRow(String),
    DirectShellOutput(
        crate::core::models::tools::ToolCall,
        Box<crate::core::models::tools::ToolResult>,
    ),
    ActivityOverlay(Box<dyn Overlay + Send>),
    EnsureStaticBlank,
    DynamicLine(String, Option<String>),
    Themes(Box<crate::interfaces::cli::commands::menus::themes::ThemeSelector>),
    ThemeChanged,
    NewSessionWelcome,
    OpenEditor(PathBuf, tokio::sync::oneshot::Sender<Result<(), String>>),
    StaticLines(Vec<ratatui::text::Line<'static>>),
    Welcome(Vec<ratatui::text::Line<'static>>, WelcomeMetadata),
    StartupReady(Option<(i64, i64)>, Option<String>),
    Echo(String),
    #[doc(hidden)]
    LinkedEcho(super::transcript_links::TranscriptBlock),
    ProjectedLines(Vec<ratatui::text::Line<'static>>),
    WorkingShimmer(usize, super::agent::working_view::WorkingShimmer),
    PresentationFrame {
        lines: Vec<Line<'static>>,
        transcript: Vec<PresentationBlock>,
    },
    Git(Box<crate::interfaces::cli::commands::menus::git::GitOverlay>),
    Stats(Box<crate::interfaces::cli::commands::menus::stats::StatsOverlay>),
    Tasks(crate::application::sessions::service::SharedSession),
    ReplaceCatalog {
        title: String,
        subtitle: String,
        items: Vec<crate::interfaces::cli::commands::definitions::contracts::MenuItem>,
        remap: Vec<Option<usize>>,
    },
    ReplaceChoices(Vec<crate::interfaces::cli::commands::definitions::contracts::MenuItem>),
    SessionChanged(PathBuf),
    ClipboardDirectoryRenamed {
        previous: PathBuf,
        current: PathBuf,
    },
    Poll(super::poll::PollOverlayRequest),
    Notice(String),
    AgentError(String),
    SecondaryNotice(String),
    Clear,
    PassivePreview(Box<dyn Overlay + Send>),
    Sessions(Box<super::menu::SessionSelector>),
    Models(Box<super::menu::ModelSelector>),
    Choice(super::overlays::ChoiceRequest),
    IdleChoice(super::overlays::ChoiceRequest),
    MenuOverlay(Box<dyn super::overlay::Overlay + Send>),
    ToolsCatalog(Box<crate::interfaces::cli::commands::menus::tools::ToolsMenu>),
    PluginCatalog(Box<crate::interfaces::cli::commands::menus::plugins::PluginCatalog>),
    CompactChoice(super::overlays::ChoiceRequest),
    CompactStatusChoice(super::overlays::ChoiceRequest, String),
    CompactMarkedChoice(super::overlays::MarkedChoiceRequest),
    MarkedChoice(super::overlays::MarkedChoiceRequest),
    Text(super::overlays::TextRequest),
    Permission(crate::interfaces::cli::commands::permission_prompt::PermissionPrompt),
    Stream(String),
    Reply(String),
    Status(String),
    Mode(String),
    Append(String),
    #[doc(hidden)]
    LinkedAppend(super::transcript_links::TranscriptBlock),
    Stop,
}

impl ShellUpdate {
    pub(crate) fn replace_history(blocks: Vec<super::transcript_links::TranscriptBlock>) -> Self {
        if blocks.iter().any(|block| block.has_links()) {
            Self::LinkedReplaceTranscript(blocks)
        } else {
            Self::ReplaceTranscript(blocks.into_iter().map(|block| block.text).collect())
        }
    }

    pub(crate) fn append_history_block(block: super::transcript_links::TranscriptBlock) -> Self {
        if block.has_links() {
            Self::LinkedAppend(block)
        } else {
            Self::Append(block.text)
        }
    }
}

/// Button and drag tracking plus SGR coordinates are sufficient; do not
/// turn every pointer movement into input while the mascot is visible.
struct MascotMouseCapture(bool);

impl crossterm::Command for MascotMouseCapture {
    fn write_ansi(&self, f: &mut impl std::fmt::Write) -> std::fmt::Result {
        f.write_str(if self.0 {
            "\x1b[?1002h\x1b[?1006h"
        } else {
            "\x1b[?1006l\x1b[?1002l"
        })
    }

    #[cfg(windows)]
    fn execute_winapi(&self) -> io::Result<()> {
        if self.0 {
            crossterm::Command::execute_winapi(&crossterm::event::EnableMouseCapture)
        } else {
            crossterm::Command::execute_winapi(&crossterm::event::DisableMouseCapture)
        }
    }

    #[cfg(windows)]
    fn is_ansi_code_supported(&self) -> bool {
        false
    }
}

struct RawTerminal {
    diagnostics: Arc<dyn DiagnosticSink>,
    mouse_captured: bool,
}

impl RawTerminal {
    fn enter(diagnostics: Arc<dyn DiagnosticSink>) -> io::Result<Self> {
        terminal::enable_raw_mode()?;
        let guard = Self {
            diagnostics,
            mouse_captured: false,
        };
        execute!(io::stdout(), EnableBracketedPaste)?;
        enable_focus_reporting(guard.diagnostics.as_ref());
        Ok(guard)
    }

    fn set_mouse_capture(&mut self, enabled: bool) -> io::Result<()> {
        if self.mouse_captured == enabled {
            return Ok(());
        }
        // Remember partial writes so teardown still attempts to disable it.
        if enabled {
            self.mouse_captured = true;
        }
        execute!(io::stdout(), MascotMouseCapture(enabled))?;
        self.mouse_captured = enabled;
        Ok(())
    }
}

impl Drop for RawTerminal {
    fn drop(&mut self) {
        let _ = self.set_mouse_capture(false);
        disable_focus_reporting(self.diagnostics.as_ref());
        let _ = execute!(io::stdout(), DisableBracketedPaste, crossterm::cursor::Show);
        let _ = terminal::disable_raw_mode();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::ports::settings::SettingsPort;

    #[test]
    fn menu_handoff_survives_pending_io_until_completion_or_cancellation() {
        use std::{future::Future, task::Context};
        use tokio::sync::{mpsc, oneshot};
        let (updates, mut queue) = mpsc::unbounded_channel();
        let (choose, response) = oneshot::channel::<()>();
        let (finish, io) = oneshot::channel::<()>();
        let mut command = Box::pin(with_menu_chain(&updates, async {
            response.await.unwrap();
            io.await.unwrap();
            updates.send(ShellUpdate::Notice("next".into())).unwrap();
            std::future::pending::<()>().await;
        }));
        let mut cx = Context::from_waker(futures::task::noop_waker_ref());
        assert!(command.as_mut().poll(&mut cx).is_pending());
        let ShellUpdate::MenuChain(receiver) = queue.try_recv().unwrap() else {
            panic!("missing menu chain");
        };
        choose.send(()).unwrap();
        assert!(!receiver.has_changed().unwrap());
        assert!(command.as_mut().poll(&mut cx).is_pending());
        assert!(!receiver.has_changed().unwrap());
        finish.send(()).unwrap();
        assert!(command.as_mut().poll(&mut cx).is_pending());
        assert!(!receiver.has_changed().unwrap());
        assert!(matches!(queue.try_recv(), Ok(ShellUpdate::Notice(s)) if s == "next"));
        drop(command);
        assert!(
            receiver.has_changed().is_err(),
            "cancellation must release the shell"
        );
        futures::executor::block_on(with_menu_chain(&updates, async {}));
        let ShellUpdate::MenuChain(receiver) = queue.try_recv().unwrap() else {
            panic!("missing menu chain");
        };
        assert!(receiver.has_changed().is_err());
    }

    #[test]
    fn live_fenced_code_does_not_scroll_past_static_history() {
        for width in [80, 96, 120] {
            let padding =
                Line::styled(" ".repeat(usize::from(width)), Style::new().bg(Color::Blue));
            let code = Text::from(vec![padding.clone(), Line::from("print(1)"), padding]);
            assert_eq!(dynamic_paragraph(code, width).line_count(width), 3);
            let long = Text::from("x".repeat(usize::from(width) + 1));
            assert_eq!(dynamic_paragraph(long, width).line_count(width), 2);
        }
    }

    struct MemoryDefaults;
    impl SettingsPort for MemoryDefaults {
        fn get(&self, _: &str, default: Value) -> Value {
            default
        }
        fn set_value(&self, _: &str, _: Value) -> Result<(), String> {
            Ok(())
        }
        fn set_values(&self, _: JsonMap) -> Result<(), String> {
            Ok(())
        }
    }

    struct TestLocale(&'static str);
    impl SettingsPort for TestLocale {
        fn get(&self, key: &str, default: Value) -> Value {
            if key == "language" {
                self.0.into()
            } else {
                default
            }
        }
        fn set_value(&self, _: &str, _: Value) -> Result<(), String> {
            Ok(())
        }
        fn set_values(&self, _: JsonMap) -> Result<(), String> {
            Ok(())
        }
    }

    #[test]
    fn escape_without_overlay_keeps_slash_completions_and_draft() {
        use crate::{
            application::diagnostics::NullDiagnosticSink,
            infrastructure::configuration::frontend::DisplaySettingsAdapter,
        };
        for language in ["en", "ru"] {
            let dir = tempfile::tempdir().unwrap();
            let settings = Arc::new(TestLocale(language));
            let ui = UiDependencies {
                settings: settings.clone(),
                display: Arc::new(DisplaySettingsAdapter::new(settings)),
                clipboard_image_reader: None,
                latex_converter: None,
                record_audio: None,
                transcribe_audio: None,
            };
            let commands = ["/api", "/agents", "/autoprune", "/models"]
                .map(|name| (name.to_owned(), "common.cancel".to_owned()))
                .to_vec();
            let (mut shell, mut submissions) = Shell::new(
                dir.path().to_path_buf(),
                ui,
                commands,
                dir.path().join("history"),
                Arc::new(NullDiagnosticSink),
            );
            for (draft, count) in [("/model", 1), ("/a", 3)] {
                shell.input_buffer = Buffer::from_text(draft);
                shell.input_buffer.set_cursor_position(draft.len());
                shell.restart_completion(false);
                let completions = shell.completions.clone();
                assert_eq!(completions.len(), count, "{language} {draft}");
                shell.handle_event(Event::Key(KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE)));
                assert_eq!(shell.completions, completions, "{language} {draft}");
                assert_eq!(shell.input_buffer.text(), draft);
                assert_eq!(shell.input_buffer.cursor_position(), draft.len());
                assert!(submissions.try_recv().is_err(), "{language} {draft}");
            }
        }
    }

    #[test]
    fn history_markers_restore_edited_unicode_prompts_and_keep_live_records() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("history");
        fs::write(&path, "# 2000-01-01 10:00:00\n+old\n").unwrap();
        let mut history = CollapsibleFileHistory::new(path.clone());
        history
            .store_entry(
                "объясни длинный пример\nстрока",
                "объясни [паста]",
                IndexMap::from([("[паста]".into(), "длинный пример\nстрока".into())]),
            )
            .unwrap();
        assert!(prune_history_file(&path, Local::now(), |_| {}).unwrap());
        let mut reopened = CollapsibleFileHistory::new(path);
        assert_eq!(
            reopened
                .load_history_strings(&Localization::new(&MemoryDefaults), |_| {})
                .unwrap(),
            ["объясни [паста]"]
        );
        assert_eq!(
            reopened.resolve("теперь объясни [паста]"),
            "теперь объясни длинный пример\nстрока"
        );
    }
}
