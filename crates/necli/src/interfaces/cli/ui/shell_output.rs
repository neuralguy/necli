use super::{
    configuration::{i18n, themes},
    rendering::{ansi_rows, clip_ansi_tail, Renderable, RichBridge},
    text_layout::{clip_visible, visible_width},
};
use crate::{core::ports::settings::SettingsPort, interfaces::shared::localization::Localization};
use indexmap::IndexMap;
use ratatui::{
    style::{Color, Modifier, Style},
    text::{Line, Span},
};
use serde_json::{json, Map};
use std::{
    sync::Arc,
    time::{Duration, Instant},
};

pub const ROW_WINDOW_SIZE: usize = 4;

pub enum DynamicValue {
    Static(Renderable<'static>),
    Dynamic(Box<dyn Fn() -> Renderable<'static>>),
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct DynamicKey {
    frame: i64,
    width: u16,
    term_rows: u16,
    version: u64,
    static_tail_blank: bool,
    budget: usize,
}

#[derive(PartialEq, Eq)]
struct QueueSkin {
    width: usize,
    capacity: usize,
    vertical: String,
    ellipsis: String,
    language: String,
    card: Style,
    number: Style,
    summary: Style,
}

pub struct ShellOutput {
    pub activity: ActivityRows,
    dynamic: IndexMap<String, DynamicValue>,
    dynamic_version: u64,
    dynamic_cache: Option<(DynamicKey, String)>,
    pub bridge: RichBridge,
    pub overlay: bool,
    pub static_tail_blank: bool,
    pub status: String,
    queued_messages: Vec<String>,
    queued_cache: Option<(QueueSkin, Arc<[Line<'static>]>)>,
    notice_until: Option<Instant>,
}

impl Default for ShellOutput {
    fn default() -> Self {
        Self {
            activity: ActivityRows::default(),
            dynamic: IndexMap::new(),
            dynamic_version: 0,
            dynamic_cache: None,
            bridge: RichBridge::default(),
            overlay: false,
            static_tail_blank: true,
            status: String::new(),
            queued_messages: Vec::new(),
            queued_cache: None,
            notice_until: None,
        }
    }
}

impl ShellOutput {
    pub fn set_dynamic(&mut self, key: &str, value: Option<DynamicValue>) -> bool {
        if let Some(value) = value {
            self.dynamic.insert(key.into(), value);
            self.dynamic_version += 1;
            !self.overlay
        } else {
            self.clear_dynamic(key)
        }
    }

    pub fn clear_dynamic(&mut self, key: &str) -> bool {
        if self.dynamic.shift_remove(key).is_some() {
            self.dynamic_version += 1;
            !self.overlay
        } else {
            false
        }
    }

    pub fn show_notice(&mut self, value: DynamicValue, now: Instant) -> bool {
        self.notice_until = Some(now + Duration::from_secs(3));
        self.set_dynamic("command_notice", Some(value))
    }

    pub fn expire_notice(&mut self, now: Instant) -> bool {
        if self.notice_until.is_some_and(|deadline| deadline <= now) {
            self.cancel_notice()
        } else {
            false
        }
    }

    pub fn cancel_notice(&mut self) -> bool {
        self.notice_until = None;
        self.clear_dynamic("command_notice")
    }

    pub fn has_dynamic(&self) -> bool {
        !self.dynamic.is_empty() && !self.overlay
    }

    pub fn animating(&self, visible_rows_animated: bool) -> bool {
        !self.overlay
            && (self.dynamic.contains_key("working")
                || self
                    .dynamic
                    .values()
                    .any(|v| matches!(v, DynamicValue::Dynamic(_)))
                || visible_rows_animated)
    }

    pub fn dynamic_ansi(
        &mut self,
        frame: Option<i64>,
        width: u16,
        term_rows: u16,
        budget: usize,
    ) -> Result<String, String> {
        if self.dynamic.is_empty() || self.overlay {
            return Ok(String::new());
        }
        let key = DynamicKey {
            frame: frame.unwrap_or(-1),
            width,
            term_rows,
            version: self.dynamic_version,
            static_tail_blank: self.static_tail_blank,
            budget,
        };
        let volatile = self
            .dynamic
            .values()
            .any(|v| matches!(v, DynamicValue::Dynamic(_)));
        if let Some((cached_key, value)) = &self.dynamic_cache {
            if cached_key == &key && (frame.is_some() || !volatile) {
                return Ok(value.clone());
            }
        }
        let mut ordered = self
            .dynamic
            .iter()
            .filter(|(k, _)| !matches!(k.as_str(), "working" | "plan"))
            .collect::<Vec<_>>();
        for special in ["working", "plan"] {
            if let Some(value) = self.dynamic.get_key_value(special) {
                ordered.push(value);
            }
        }
        let mut body = String::new();
        for (k, v) in ordered {
            let part = match v {
                DynamicValue::Static(v) => self.bridge.to_ansi(v, width),
                DynamicValue::Dynamic(f) => self.bridge.to_ansi(&f(), width),
            };
            if part.is_empty() {
                continue;
            }
            if !body.is_empty()
                && (k == "working" || k == "plan" && self.dynamic.contains_key("working"))
            {
                body.push('\n');
            }
            let newline = part.ends_with('\n');
            body.push_str(&part);
            if !newline {
                body.push('\n');
            }
        }
        let body = body.trim_end_matches('\n');
        let mut body = body.trim_start_matches('\n').to_owned();
        if !body.is_empty() && !self.static_tail_blank {
            body.insert(0, '\n');
        }
        let body = clip_dynamic_rows(&body, budget)?;
        self.dynamic_cache = Some((key, body.clone()));
        Ok(body)
    }

    pub fn queued_messages(&self) -> &[String] {
        &self.queued_messages
    }

    /// Replace only the editable display snapshot, not the agent's queue.
    pub fn set_queued_messages(&mut self, mut messages: Vec<String>) -> bool {
        messages.retain(|text| !text.trim().is_empty());
        if messages == self.queued_messages {
            return false;
        }
        let same_tail = self.queued_cache.as_ref().is_some_and(|(key, _)| {
            let total = self.queued_messages.len();
            let start = total.saturating_sub(key.capacity);
            messages.len() == total && messages[start..] == self.queued_messages[start..]
        });
        if !same_tail {
            self.queued_cache = None;
        }
        self.queued_messages = messages;
        true
    }

    pub fn queued_capacity(rows: usize, desired_input: usize, below: usize) -> usize {
        let reserved = desired_input
            .saturating_add(2)
            .saturating_add(below)
            .saturating_add(1);
        1 + (rows.div_ceil(2).saturating_sub(reserved) / 2).clamp(2, 3)
    }

    pub fn queued_height(&self, capacity: usize) -> usize {
        if self.overlay {
            return 0;
        }
        let count = self.queued_messages.len();
        count
            .min(capacity)
            .saturating_add(usize::from(count > capacity))
    }

    pub fn visible_queued_messages(&self, capacity: usize) -> Result<Vec<(String, bool)>, String> {
        self.visible_queue_with(capacity, |hidden| {
            i18n::t("queue.more", json!({"n":hidden}).as_object().unwrap())
        })
    }

    fn visible_queue_with(
        &self,
        capacity: usize,
        summary: impl FnOnce(usize) -> Result<String, String>,
    ) -> Result<Vec<(String, bool)>, String> {
        if self.overlay || self.queued_messages.is_empty() {
            return Ok(vec![]);
        }
        let hidden = self.queued_messages.len().saturating_sub(capacity);
        let mut visible = Vec::with_capacity(self.queued_height(capacity));
        if hidden > 0 {
            visible.push((summary(hidden)?, true));
        }
        visible.extend(
            self.queued_messages[hidden..]
                .iter()
                .cloned()
                .map(|message| (message, false)),
        );
        Ok(visible)
    }

    pub fn queued_rows(
        &mut self,
        settings: &dyn SettingsPort,
        width: usize,
        capacity: usize,
    ) -> Arc<[Line<'static>]> {
        let count = self.queued_height(capacity);
        if count == 0 {
            return Arc::from([]);
        }
        let localization = Localization::new(settings);
        let get = |key: &str, default: &str| {
            settings
                .get(key, default.into())
                .as_str()
                .unwrap_or(default)
                .to_owned()
        };
        let styles = settings.get("terminal_styles", serde_json::Value::Null);
        let style = |key: &str| themes::terminal_class(&styles, key, Style::default());
        let key = QueueSkin {
            width,
            capacity,
            vertical: get("symbols.vertical", "│"),
            ellipsis: get("symbols.ellipsis", "…"),
            language: localization.get_lang(),
            card: style("queue.card"),
            number: style("queue.number"),
            summary: style("queue.summary"),
        };
        if let Some((cached_key, rows)) = &self.queued_cache {
            if *cached_key == key {
                return rows.clone();
            }
        }
        let total = self.queued_messages.len();
        let hidden = total.saturating_sub(capacity);
        let indent_width = 2.min(width.saturating_sub(1));
        let indent = " ".repeat(indent_width);
        let card_width = width.saturating_sub(indent_width + 2);
        let mut rows = Vec::with_capacity(count);
        let clean = |s: &str| {
            s.split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .chars()
                .filter(|c| !c.is_control())
                .collect::<String>()
        };
        if hidden > 0 {
            let text = localization
                .t("queue.more", json!({"n":hidden}).as_object().unwrap())
                .unwrap_or_else(|_| "queue.more".to_owned());
            let text = clip_visible(
                &clean(&text),
                width.saturating_sub(indent_width),
                &key.ellipsis,
            );
            rows.push(Line::styled(format!("{indent}{text}"), key.summary));
        }
        let number_width = total.to_string().len();
        for (offset, message) in self.queued_messages[hidden..].iter().enumerate() {
            let n = hidden + offset + 1;
            let prefix = clip_visible(
                &format!("{} {n:>number_width$}  ", key.vertical),
                card_width,
                "",
            );
            let prefix_width = visible_width(&prefix);
            let preview = clip_visible(
                &clean(message),
                card_width.saturating_sub(prefix_width + 1),
                &key.ellipsis,
            );
            let padding =
                " ".repeat(card_width.saturating_sub(prefix_width + visible_width(&preview)));
            rows.push(Line::from(vec![
                Span::raw(indent.clone()),
                Span::styled(prefix, key.card.patch(key.number)),
                Span::styled(format!("{preview}{padding}"), key.card),
            ]));
        }
        let rows = Arc::<[Line<'static>]>::from(rows);
        self.queued_cache = Some((key, rows.clone()));
        rows
    }

    pub fn queue_edit_hint(
        &self,
        settings: &dyn SettingsPort,
        draft: &str,
        mode: &str,
        width: usize,
    ) -> Line<'static> {
        if self.overlay || !draft.is_empty() || self.queued_messages.is_empty() {
            return Line::default();
        }
        let mode = match mode {
            "planning" => "symbols.mode_planning",
            "swarm" => "symbols.mode_swarm",
            _ => "symbols.mode_agent",
        };
        let mode = settings.get(mode, "›".into());
        let arrow = settings.get("symbols.prompt", "❯".into());
        let unoccupied = width.saturating_sub(
            3 + visible_width(mode.as_str().unwrap_or_default())
                + visible_width(arrow.as_str().unwrap_or_default()),
        );
        let locale = Localization::new(settings);
        let hint = locale
            .t("queue.edit_hint", &Default::default())
            .unwrap_or_default();
        let ellipsis = settings.get("symbols.ellipsis", "…".into());
        let styles = settings.get("terminal_styles", serde_json::Value::Null);
        Line::styled(
            clip_visible(&hint, unoccupied, ellipsis.as_str().unwrap_or_default()),
            themes::terminal_class(&styles, "queue.hint", Style::default()),
        )
    }
}

pub fn clip_dynamic_rows(body: &str, budget: usize) -> Result<String, String> {
    if budget == 0 {
        return Ok(String::new());
    }
    if ansi_rows(body) <= budget {
        return Ok(body.into());
    }
    if budget == 1 {
        return Ok(clip_ansi_tail(body, 1).0);
    }
    let (tail, dropped) = clip_ansi_tail(body, budget - 1);
    let args = Map::from_iter([("n".into(), json!(dropped))]);
    let indicator = i18n::t("shell.more_lines", &args)?;
    let ansi = themes::ansi_style("secondary", None).unwrap_or_default();
    Ok(format!("{ansi}{indicator}\x1b[0m\n{tail}"))
}

/// The lower activity window is independent of scrollback. Its selection is
/// an absolute position; hidden rows and the persistent mentor stay focusable.
pub struct ActivityRows {
    pub rows: IndexMap<String, super::rows::RowGroup<'static>>,
    pub row_focus: isize,
    pub row_window_start: std::cell::Cell<usize>,
    pub mentor_row: Option<super::rows::RowGroup<'static>>,
    pub mentor_text: String,
    pub mentor_status: String,
}
impl Default for ActivityRows {
    fn default() -> Self {
        Self {
            rows: IndexMap::new(),
            row_focus: -1,
            row_window_start: Default::default(),
            mentor_row: None,
            mentor_text: String::new(),
            mentor_status: "idle".into(),
        }
    }
}
impl ActivityRows {
    pub fn set_mentor(&mut self, text: &str, open: Option<Box<dyn Fn()>>, status: &str) {
        self.mentor_text = text.split_whitespace().collect::<Vec<_>>().join(" ");
        self.mentor_status = status.to_owned();
        if self.mentor_text.is_empty() {
            if self.row_focus == self.rows.len() as isize {
                self.row_focus = -1
            }
            self.mentor_row = None;
        } else if let Some(open) = open {
            let label = self.mentor_text.clone();
            self.mentor_row = Some(super::rows::RowGroup::new(
                move || label.clone(),
                open,
                "mentor",
                1,
                false,
                None,
            ))
        }
    }
    pub fn attach_rows(
        &mut self,
        key: impl Into<String>,
        group: super::rows::RowGroup<'static>,
        before_key: Option<&str>,
    ) {
        let key = key.into();
        if self.rows.contains_key(&key) {
            self.rows.insert(key, group);
            return;
        }
        if let Some(index) = before_key.and_then(|s| self.rows.get_index_of(s)) {
            self.rows.shift_insert(index, key, group);
            if self.row_focus >= index as isize {
                self.row_focus += 1
            }
        } else {
            if self.mentor_row.is_some() && self.row_focus == self.rows.len() as isize {
                self.row_focus += 1
            }
            self.rows.insert(key, group);
        }
    }
    pub fn detach_rows(&mut self, key: &str) {
        let Some((index, _, _)) = self.rows.shift_remove_full(key) else {
            return;
        };
        if (index as isize) < self.row_focus {
            self.row_focus -= 1
        } else if index as isize == self.row_focus {
            self.row_focus = -1
        }
        self.row_focus = self.row_focus.min(self.focus_count() as isize - 1);
        self.row_window_start.set(
            self.row_window_start
                .get()
                .min(self.rows.len().saturating_sub(ROW_WINDOW_SIZE)),
        );
    }
    pub fn replace_rows(&mut self, specs: Vec<super::rows::ActivityRowSpec>) {
        let mentor = self.mentor_row.is_some() && self.row_focus == self.rows.len() as isize;
        let focus = self
            .rows
            .get_index(self.row_focus as usize)
            .map(|(k, _)| k.clone());
        // Model projection refreshes own its rows, not the independently
        // running direct shell commands.
        let shell_rows = std::mem::take(&mut self.rows)
            .into_iter()
            .filter(|(key, _)| key.starts_with("terminal-shell-"));
        self.rows = specs
            .into_iter()
            .map(|s| (s.key.clone(), s.into_group()))
            .chain(shell_rows)
            .collect();
        self.row_focus = if mentor {
            self.rows.len() as isize
        } else {
            focus
                .and_then(|s| self.rows.get_index_of(&s))
                .map_or(-1, |i| i as isize)
        };
        self.visible_range();
    }
    pub fn focus_count(&self) -> usize {
        self.rows.len() + usize::from(self.mentor_row.is_some())
    }
    pub fn focus_rows(&self) -> Vec<&super::rows::RowGroup<'static>> {
        self.rows.values().chain(self.mentor_row.iter()).collect()
    }
    pub fn focused(&self) -> Option<&super::rows::RowGroup<'static>> {
        let index = usize::try_from(self.row_focus).ok()?;
        if index == self.rows.len() {
            self.mentor_row.as_ref()
        } else {
            self.rows.get_index(index).map(|(_, row)| row)
        }
    }
    pub fn navigate(&mut self, direction: isize, input_empty: bool, has_completions: bool) -> bool {
        if self.row_focus >= 0 {
            self.row_focus =
                (self.row_focus + direction).clamp(-1, self.focus_count() as isize - 1);
        } else if direction > 0 && input_empty && !has_completions && self.focus_count() > 0 {
            self.row_focus = 0;
        } else {
            return false;
        }
        self.visible_range();
        true
    }
    fn visible_range(&self) -> std::ops::Range<usize> {
        let total = self.rows.len();
        let max_start = total.saturating_sub(ROW_WINDOW_SIZE);
        let mut start = self.row_window_start.get().min(max_start);
        if let Ok(focus) = usize::try_from(self.row_focus) {
            if focus < start {
                start = focus
            } else if focus >= start + ROW_WINDOW_SIZE {
                start = focus + 1 - ROW_WINDOW_SIZE
            }
        }
        start = start.min(max_start);
        self.row_window_start.set(start);
        start..(start + ROW_WINDOW_SIZE).min(total)
    }
    pub fn visible_row_entries(&self) -> Vec<(usize, &super::rows::RowGroup<'static>)> {
        self.visible_range()
            .filter_map(|i| self.rows.get_index(i).map(|(_, row)| (i, row)))
            .collect()
    }
    pub fn hidden_row_summary(&self) -> String {
        let visible = self.visible_range();
        let (mut agents, mut tasks, mut other) = (0, 0, 0);
        for (index, group) in self.rows.values().enumerate() {
            if visible.contains(&index) {
                continue;
            }
            match group.kind.as_str() {
                "agent" => agents += group.summary_count,
                "task" => tasks += group.summary_count,
                _ => other += group.summary_count,
            }
        }
        let (key, params) = if agents > 0 && tasks > 0 {
            ("rows.more_both", json!({"agents":agents,"tasks":tasks}))
        } else if agents > 0 {
            ("rows.more_agents", json!({"n":agents}))
        } else if tasks > 0 {
            ("rows.more_tasks", json!({"n":tasks}))
        } else if other > 0 {
            ("rows.more_items", json!({"n":other}))
        } else {
            return String::new();
        };
        i18n::t(key, params.as_object().unwrap()).unwrap_or_else(|_| key.into())
    }
    pub fn below_height(&self) -> usize {
        self.rows.len().min(ROW_WINDOW_SIZE)
            + usize::from(self.rows.len() > ROW_WINDOW_SIZE)
            + 2 * usize::from(!self.mentor_text.is_empty())
    }
    pub fn animated(&self) -> bool {
        self.visible_range()
            .any(|i| self.rows.get_index(i).is_some_and(|(_, row)| row.animated))
    }
    pub fn render(&self, width: usize) -> Vec<ratatui::text::Line<'static>> {
        use super::{configuration::legacy_read::ui_for_render, text_layout::clip_visible};
        use ratatui::{
            style::{Color, Style},
            text::{Line, Span},
        };
        let ui = ui_for_render();
        let get = |key: &str, default: &str| {
            ui.get(key, default.into())
                .as_str()
                .unwrap_or(default)
                .to_owned()
        };
        let prompt = format!("{} ", get("symbols.prompt", "›"));
        let marker = |index: usize| {
            if index as isize == self.row_focus {
                prompt.as_str()
            } else {
                "  "
            }
        };
        let styles = ui.get("terminal_styles", serde_json::Value::Null);
        let class = |name, fallback| themes::terminal_class(&styles, name, fallback);
        let accent = Color::Rgb(88, 201, 180);
        let mut lines = self
            .visible_row_entries()
            .into_iter()
            .map(|(i, row)| {
                let label = format!("{}{}", marker(i), row.label());
                let focused = i as isize == self.row_focus;
                Line::from(Span::styled(
                    clip_visible(&label, width, ""),
                    class(
                        if focused { "row.sel" } else { "row" },
                        Style::new().fg(accent),
                    ),
                ))
            })
            .collect::<Vec<_>>();
        let summary = self.hidden_row_summary();
        if !summary.is_empty() {
            let indent = ui
                .get("spacing.menu_indent", json!(2))
                .as_u64()
                .unwrap_or(2) as usize;
            let label = format!(
                "{}{} {summary}",
                " ".repeat(indent),
                get("symbols.ellipsis", "…")
            );
            lines.push(Line::from(Span::styled(
                clip_visible(&label, width, ""),
                class("row.summary", Style::new().fg(Color::DarkGray)),
            )));
        }
        if !self.mentor_text.is_empty() {
            lines.push(Line::default());
            let index = self.rows.len();
            let text = clip_visible(&self.mentor_text, width.saturating_sub(7), "...");
            let status = &self.mentor_status;
            let name = if index as isize == self.row_focus {
                format!("mentor.{status}.sel")
            } else {
                format!("mentor.{status}")
            };
            let label = format!("{}{} {text}", marker(index), get("symbols.mentor", ""));
            lines.push(Line::from(Span::styled(
                clip_visible(&label, width, ""),
                class(&name, Style::new().fg(Color::DarkGray)),
            )));
        }
        lines
    }
}

/// Send mentor changes independently of task/agent replacement messages.
/// The shell owns the receiver; a view kept by an overlay must not keep that
/// receiver alive after terminal shutdown.
pub struct TerminalMentorShell {
    updates: tokio::sync::mpsc::WeakUnboundedSender<super::shell::ShellUpdate>,
}
impl TerminalMentorShell {
    pub fn new(
        updates: tokio::sync::mpsc::UnboundedSender<super::shell::ShellUpdate>,
    ) -> std::sync::Arc<Self> {
        std::sync::Arc::new(Self {
            updates: updates.downgrade(),
        })
    }
    fn send(&self, update: super::shell::ShellUpdate) {
        if let Some(updates) = self.updates.upgrade() {
            let _ = updates.send(update);
        }
    }
    pub fn clear(&self) {
        self.send(super::shell::ShellUpdate::MentorRow(
            String::new(),
            None,
            String::new(),
        ))
    }
}
impl super::agent::mentor_view::MentorShell for TerminalMentorShell {
    fn invalidate(&self) {
        self.send(super::shell::ShellUpdate::MentorRefresh);
    }
    fn set_mentor(
        &self,
        text: &str,
        open: super::agent::subagent_read_model::ChangeCallback,
        status: &str,
    ) {
        self.send(super::shell::ShellUpdate::MentorRow(
            text.into(),
            Some(open),
            status.into(),
        ));
    }
    fn run_overlay(&self, overlay: super::agent::mentor_view::MentorOverlay) {
        self.send(super::shell::ShellUpdate::ActivityOverlay(Box::new(
            overlay,
        )));
    }
}

/// Identifies one replaceable /poke request, including two equal questions
/// asked consecutively while a previous provider result is still arriving.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MascotRequest {
    pub generation: u64,
    pub question: String,
}

#[derive(Clone, Debug)]
pub enum MascotUpdate {
    Started {
        request: MascotRequest,
        phrase: String,
    },
    Retry {
        request: MascotRequest,
        attempt: i64,
        total: i64,
        error: String,
    },
    Revealed {
        request: MascotRequest,
        text: String,
    },
}

enum MascotText {
    Thinking {
        phrase: String,
        retry: String,
        started: Instant,
        last_frame: u128,
        retry_frame: Option<u128>,
    },
    Complete(String),
}

fn mascot_frame(start: Instant, now: Instant) -> u128 {
    now.saturating_duration_since(start).as_millis() / 400
}

#[derive(PartialEq)]
struct MascotRenderKey {
    answer: String,
    width: usize,
    plain: Style,
    bold: Style,
    theme: serde_json::Value,
}

/// The answer is foreground presentation only. It never contributes a
/// transcript entry or model message, even during retries and replacement.
#[derive(Default)]
pub struct MascotResponse {
    current: Option<(MascotRequest, MascotText)>,
    cache: Option<(MascotRenderKey, Arc<[Line<'static>]>)>,
    scroll: Option<usize>,
    max_scroll: usize,
    page_rows: usize,
}

impl MascotResponse {
    pub fn clear(&mut self) {
        *self = Self::default();
    }

    pub fn question(&self) -> &str {
        self.current
            .as_ref()
            .map_or("", |(request, _)| request.question.as_str())
    }

    pub fn complete(&self) -> bool {
        matches!(self.current, Some((_, MascotText::Complete(_))))
    }

    pub fn text_at(&self, now: Instant) -> std::borrow::Cow<'_, str> {
        match self.current.as_ref().map(|(_, text)| text) {
            Some(MascotText::Thinking {
                phrase,
                retry,
                started,
                retry_frame,
                ..
            }) => {
                let frame = mascot_frame(*started, now);
                let dots = if *retry_frame == Some(frame) {
                    3
                } else {
                    (frame % 3 + 1) as usize
                };
                format!("{phrase}{retry}{}", ".".repeat(dots)).into()
            }
            Some(MascotText::Complete(text)) => text.into(),
            None => "".into(),
        }
    }

    /// Apply a whole response before invalidating exactly once, with no future
    /// or animation state between the text and its completion flag.
    pub fn update(&mut self, update: MascotUpdate, now: Instant, invalidate: impl FnOnce(&Self)) {
        match update {
            MascotUpdate::Started { request, phrase } => {
                self.clear();
                self.current = Some((
                    request,
                    MascotText::Thinking {
                        phrase: phrase.trim_end_matches(['.', '…']).to_owned(),
                        retry: String::new(),
                        started: now,
                        last_frame: 0,
                        retry_frame: None,
                    },
                ));
            }
            MascotUpdate::Retry {
                request,
                attempt,
                total,
                error,
            } => {
                let Some((
                    active,
                    MascotText::Thinking {
                        retry,
                        started,
                        retry_frame,
                        ..
                    },
                )) = &mut self.current
                else {
                    return;
                };
                if active != &request {
                    return;
                }
                *retry = format!(" ({attempt}/{total} {error})");
                *retry_frame = Some(mascot_frame(*started, now));
            }
            MascotUpdate::Revealed { request, text } => {
                let Some((active, displayed @ MascotText::Thinking { .. })) = &mut self.current
                else {
                    return;
                };
                if active != &request {
                    return;
                }
                static EMOTION: std::sync::LazyLock<regex::Regex> =
                    std::sync::LazyLock::new(|| {
                        regex::Regex::new(r"(?i)\[(?:happy|sad|surprised|wink|neutral)\]").unwrap()
                    });
                *displayed = MascotText::Complete(EMOTION.replace_all(&text, "").into_owned());
            }
        }
        self.cache = None;
        invalidate(self);
    }

    pub fn animation_changed(&mut self, now: Instant) -> bool {
        let Some((
            _,
            MascotText::Thinking {
                started,
                last_frame,
                ..
            },
        )) = &mut self.current
        else {
            return false;
        };
        let frame = mascot_frame(*started, now);
        let changed = *last_frame != frame;
        *last_frame = frame;
        changed
    }

    pub fn render(
        &mut self,
        width: usize,
        now: Instant,
        settings: &dyn SettingsPort,
    ) -> Arc<[Line<'static>]> {
        use super::agent::{markdown::ResponseMarkdown, renderer_primitives::wrap_styled_text};
        let answer = self.text_at(now);
        if answer.is_empty() {
            return Arc::from([]);
        }
        let styles = settings.get("styles", serde_json::Value::Null);
        let paint = |name: &str, default: Style| {
            styles
                .get(name)
                .and_then(serde_json::Value::as_str)
                .map_or(default, themes::terminal_style)
        };
        let key = MascotRenderKey {
            answer: answer.into_owned(),
            width,
            plain: paint("mascot.answer", Style::default().fg(Color::DarkGray)),
            bold: paint(
                "mascot.answer.bold",
                Style::default()
                    .fg(Color::Reset)
                    .add_modifier(Modifier::BOLD),
            ),
            theme: settings.get("appearance_revision", serde_json::Value::Null),
        };
        if !self.cache.as_ref().is_some_and(|(old, _)| old == &key) {
            let mut markdown = key.answer.clone();
            if markdown.matches("```").count() % 2 == 1 {
                markdown.push_str("\n```");
            }
            let mut lines = ResponseMarkdown::new(&markdown, false).render(width);
            for line in &mut lines {
                line.style = Style::default();
                for span in &mut line.spans {
                    let modifiers = span.style.add_modifier;
                    span.style = if modifiers.contains(Modifier::BOLD) {
                        key.bold
                    } else if modifiers.contains(Modifier::ITALIC) {
                        key.plain.add_modifier(Modifier::ITALIC)
                    } else if modifiers.contains(Modifier::UNDERLINED) {
                        key.plain.add_modifier(Modifier::UNDERLINED)
                    } else {
                        key.plain
                    };
                }
                while line
                    .spans
                    .last()
                    .is_some_and(|span| span.content.trim().is_empty())
                {
                    line.spans.pop();
                }
                if let Some(span) = line.spans.last_mut() {
                    span.content = span.content.trim_end().to_owned().into();
                }
            }
            let mut lines = lines
                .iter()
                .flat_map(|line| wrap_styled_text(line, width))
                .collect::<Vec<_>>();
            while lines.last().is_some_and(|line| line.spans.is_empty()) {
                lines.pop();
            }
            self.cache = Some((key, lines.into()));
        }
        self.cache.as_ref().unwrap().1.clone()
    }

    pub fn viewport(&mut self, full_rows: usize, visible_rows: usize) -> usize {
        self.max_scroll = full_rows.saturating_sub(visible_rows);
        self.page_rows = visible_rows.saturating_sub(2).max(1);
        self.scroll.unwrap_or(self.max_scroll).min(self.max_scroll)
    }

    pub fn has_overflow(&self) -> bool {
        self.max_scroll > 0
    }

    fn scroll_position(&self) -> usize {
        self.scroll.unwrap_or(self.max_scroll).min(self.max_scroll)
    }

    fn set_scroll(&mut self, value: usize) -> bool {
        if !self.has_overflow() {
            return false;
        }
        let clamped = value.min(self.max_scroll);
        // Reaching the end resumes following later content or size changes.
        self.scroll = (clamped < self.max_scroll).then_some(clamped);
        true
    }

    pub fn scroll_page(&mut self, backward: bool) -> bool {
        let current = self.scroll_position();
        self.set_scroll(if backward {
            current.saturating_sub(self.page_rows)
        } else {
            current.saturating_add(self.page_rows)
        })
    }

    /// Handle gestures on the visible vertical rail, not on the answer text.
    pub fn scroll_from_mouse(
        &mut self,
        kind: crossterm::event::MouseEventKind,
        relative_row: usize,
        visible_rows: usize,
    ) -> bool {
        use crossterm::event::{MouseButton, MouseEventKind};
        use MouseEventKind::{Down, Drag, ScrollDown, ScrollUp};
        if visible_rows == 0 || !self.has_overflow() {
            return false;
        }
        let position = match kind {
            ScrollUp => self.scroll_position().saturating_sub(3),
            ScrollDown => self.scroll_position().saturating_add(3),
            Down(MouseButton::Left) | Drag(MouseButton::Left) => {
                let last = visible_rows - 1;
                let span = last.max(1) as u128;
                let scaled = self.max_scroll as u128 * relative_row.min(last) as u128;
                let (offset, fraction) = (scaled / span, scaled % span);
                // Round to the nearest row, ties to even. Work in row space
                // without losing the exact endpoints to float rounding.
                (offset
                    + u128::from(2 * fraction > span || (2 * fraction == span && offset % 2 == 1)))
                    as usize
            }
            _ => return false,
        };
        self.set_scroll(position)
    }
}
