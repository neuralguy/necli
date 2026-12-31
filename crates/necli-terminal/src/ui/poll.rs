use super::{
    overlay::{Overlay, OverlayProperties},
    overlays::{color_role, frame_lines, input_surface, menu_row, scroll_window, symbol},
    rendering::Renderable,
    shell::ShellUpdate,
    text_layout::{clip_visible, wrap_visible},
};
use crate::{
    core::{
        models::interaction::{PollAnswer, PollStep},
        ports::settings::SettingsPort,
    },
    interfaces::shared::localization::Localization,
};
use crossterm::event::Event;
use ratatui::{
    style::Stylize,
    text::{Line, Span, Text},
};
use serde_json::json;
use std::{
    collections::BTreeSet,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::sync::{mpsc, oneshot};

const CANCELLED: &str = "(отменено)";
const SKIPPED: &str = "(пропущено)";
const POLL_TIMEOUT: Duration = Duration::from_secs(30);

pub struct PollOverlayRequest {
    steps: Vec<PollStep>,
    response: oneshot::Sender<Vec<PollAnswer>>,
}

impl PollOverlayRequest {
    pub fn new(steps: Vec<PollStep>) -> (Self, oneshot::Receiver<Vec<PollAnswer>>) {
        let (response, receive) = oneshot::channel();
        (Self { steps, response }, receive)
    }
    pub fn steps(&self) -> &[PollStep] {
        &self.steps
    }
    pub fn answer(self, value: Vec<PollAnswer>) -> bool {
        self.response.send(value).is_ok()
    }
}

pub async fn run_poll(
    updates: &mpsc::UnboundedSender<ShellUpdate>,
    steps: Vec<PollStep>,
) -> Result<Vec<PollAnswer>, String> {
    if steps.is_empty() {
        return Ok(Vec::new());
    }
    let (request, receive) = PollOverlayRequest::new(steps);
    updates
        .send(ShellUpdate::Poll(request))
        .map_err(|_| "Terminal is closed")?;
    receive
        .await
        .map_err(|_| "Terminal poll closed before an answer".into())
}

struct StepState {
    step: PollStep,
    selected: usize,
    checked: BTreeSet<usize>,
    answer: Option<Vec<String>>,
}

pub struct PollOverlay {
    states: Vec<StepState>,
    current: usize,
    settings: Arc<dyn SettingsPort>,
    deadline: Option<Instant>,
    remaining: u64,
    custom: bool,
    input: String,
    clear_input: bool,
    response: Option<oneshot::Sender<Vec<PollAnswer>>>,
    hint_text: String,
    budget: std::cell::Cell<usize>,
    cursor: std::cell::Cell<usize>,
}

impl PollOverlay {
    pub fn new(request: PollOverlayRequest, settings: Arc<dyn SettingsPort>) -> Self {
        Self::starting_at(request, settings, Instant::now(), POLL_TIMEOUT)
    }
    fn starting_at(
        request: PollOverlayRequest,
        settings: Arc<dyn SettingsPort>,
        now: Instant,
        timeout: Duration,
    ) -> Self {
        let states = request
            .steps
            .into_iter()
            .map(|step| StepState {
                step,
                selected: 0,
                checked: BTreeSet::new(),
                answer: None,
            })
            .collect();
        let mut overlay = Self {
            states,
            current: 0,
            settings,
            deadline: now.checked_add(timeout),
            remaining: timeout.as_secs() + u64::from(timeout.subsec_nanos() != 0),
            custom: false,
            input: String::new(),
            clear_input: false,
            response: Some(request.response),
            hint_text: String::new(),
            budget: std::cell::Cell::new(0),
            cursor: std::cell::Cell::new(0),
        };
        overlay.refresh_hint();
        overlay
    }
    fn tr(&self, key: &str, values: serde_json::Value) -> String {
        let localization = Localization::new(self.settings.as_ref());
        localization
            .t(key, values.as_object().unwrap())
            .unwrap_or_else(|_| key.into())
    }
    fn refresh_hint(&mut self) {
        let separator = symbol(self.settings.as_ref(), "symbols.separator", " · ");
        if self.custom {
            self.hint_text = format!(
                "  {}{separator}{}",
                self.tr("menu.card_confirm", json!({})),
                self.tr("menu.card_cancel", json!({}))
            );
            return;
        }
        let multiple = self.states[self.current].step.multiple;
        let mut pairs = Vec::new();
        if self.states.len() > 1 {
            pairs.push(("←→", self.tr("poll.hint_questions", json!({}))));
        }
        pairs.push(("↑↓", self.tr("poll.hint_select", json!({}))));
        if multiple {
            pairs.push(("space", self.tr("poll.hint_mark", json!({}))));
        }
        pairs.push((
            "enter",
            self.tr(
                if multiple {
                    "poll.hint_next"
                } else {
                    "poll.hint_confirm"
                },
                json!({}),
            ),
        ));
        pairs.push(("esc", self.tr("poll.hint_cancel", json!({}))));
        self.hint_text = pairs
            .iter()
            .map(|(key, label)| format!("{key} {label}"))
            .collect::<Vec<_>>()
            .join(&separator);
        if self.remaining > 0 {
            self.hint_text.push_str(&format!(
                "{separator}{}{} {}",
                self.remaining,
                self.tr("time.unit_s", json!({})),
                self.tr("poll.hint_skip", json!({}))
            ));
        }
    }
    fn finish(&mut self, mut selections: Vec<String>, timed_out: bool) {
        if selections.is_empty() {
            selections.push(SKIPPED.into());
        }
        self.states[self.current].answer = Some(selections);
        let next = (self.current + 1..self.states.len())
            .chain(0..self.current)
            .find(|&i| self.states[i].answer.is_none());
        if let Some(next) = next.filter(|_| !timed_out) {
            self.current = next;
            self.refresh_hint();
            return;
        }
        if let Some(sender) = self.response.take() {
            let answers = self
                .states
                .iter_mut()
                .map(|s| PollAnswer {
                    question: s.step.question.clone(),
                    selections: s.answer.take().unwrap_or_else(|| vec![SKIPPED.into()]),
                })
                .collect();
            let _ = sender.send(answers);
        }
    }
    fn submit_custom(&mut self) {
        let text = self.input.trim().to_owned();
        self.input.clear();
        self.clear_input = true;
        self.custom = false;
        let state = &mut self.states[self.current];
        if state.step.multiple {
            if !text.is_empty() {
                state.checked.insert(state.step.options.len());
                state.step.options.push(text);
            }
            state.selected = state.step.options.len() + 1;
            self.refresh_hint();
        } else if text.is_empty() {
            self.finish(Vec::new(), false);
        } else {
            state.selected = state.step.options.len();
            state.step.options.push(text.clone());
            self.finish(vec![text], false);
        }
    }
}

impl Overlay for PollOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: self.custom,
            top_margin_rows: 1,
            ..Default::default()
        }
    }
    fn hint(&self) -> &str {
        &self.hint_text
    }
    fn is_finished(&self) -> bool {
        self.response.is_none()
    }
    fn tick(&mut self, now: Instant) -> bool {
        let Some(deadline) = self.deadline else {
            return false;
        };
        let remain = deadline.saturating_duration_since(now);
        let seconds = remain.as_secs() + u64::from(remain.subsec_nanos() != 0);
        if seconds == 0 {
            self.deadline = None;
            self.remaining = 0;
            self.finish(Vec::new(), true);
            return true;
        }
        if seconds != self.remaining {
            self.remaining = seconds;
            self.refresh_hint();
            true
        } else {
            false
        }
    }
    fn take_reset_text(&mut self) -> bool {
        std::mem::take(&mut self.clear_input)
    }
    fn inline_text(&self) -> bool {
        self.custom
    }
    fn hint_follows_body(&self) -> bool {
        self.custom
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.budget.set(rows);
        self.cursor.set(cursor);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        use crate::interfaces::cli::commands::menus::_style::more_note;
        let width = usize::from(width);
        let state = &self.states[self.current];
        let settings = self.settings.as_ref();
        let ink = |role| color_role(settings, role);
        if self.custom {
            // Keep the original poll state, replacing its surface until
            // submit or Esc.
            let icon = symbol(settings, "tools.poll.emoji", "?");
            let title = format!("{icon} {}", state.step.question);
            let mut rows = title
                .split('\n')
                .map(|s| {
                    let shown = clip_visible(s, width.saturating_sub(3), "…");
                    Line::styled(format!("  {shown}"), ink("accent").bold())
                })
                .collect::<Vec<_>>();
            rows.push(input_surface(
                &self.input,
                self.cursor.get(),
                "",
                width,
                &symbol(settings, "symbols.prompt", "❯"),
                settings,
            ));
            return Renderable::Styled(Text::from(rows));
        }
        let card = width.clamp(5, 76);
        let width = card - 4;
        let title = self.tr(
            "poll.question",
            json!({"progress":format!("{}/{}",self.current+1,self.states.len())}),
        );
        let mut lines = vec![Line::styled(title, ink("muted")), Line::default()];
        lines.extend(
            wrap_visible(&state.step.question, width)
                .into_iter()
                .map(|question| Line::styled(question, ink("accent").bold())),
        );
        if state.step.multiple {
            lines.push(Line::styled(
                self.tr("poll.multiple", json!({})),
                ink("muted"),
            ));
        }
        lines.push(Line::default());
        let n = state.step.options.len();
        let service = 1 + usize::from(state.step.multiple);
        let budget = self.budget.get();
        let body = if budget == 0 {
            n + service
        } else {
            // Reserve the service rows, their separator and the box edges
            // first. Compact the heading before paginating real choices.
            if budget < lines.len() + n + service + 3 {
                lines.retain(|line| line.width() > 0);
            }
            lines.truncate(budget.saturating_sub(service + 4).max(1));
            budget.saturating_sub(lines.len() + service + 3).max(1)
        };
        let (start, end, above, below) = scroll_window(n, state.selected.min(n), body);
        let indent = settings
            .get("spacing.menu_indent", 2.into())
            .as_u64()
            .unwrap_or(2)
            .min(width as u64) as usize;
        let gap = settings
            .get("spacing.menu_column_gap", 2.into())
            .as_u64()
            .unwrap_or(2)
            .min(width as u64) as usize;
        let row = |index: usize, label: String, mark: String, success: bool, hint: String| {
            let focus = state.selected == index;
            let dim = if focus {
                ink("fg_primary").not_bold()
            } else {
                ink("dim_text")
            };
            let mut cells = Vec::new();
            if !mark.is_empty() {
                let mark_ink = if success { ink("success") } else { dim };
                cells.push(Span::styled(format!("{mark} "), mark_ink));
            }
            cells.push(if index >= n {
                Span::styled(label, dim)
            } else {
                Span::raw(label)
            });
            if !hint.is_empty()
                && indent + 3 + gap + cells.iter().map(Span::width).sum::<usize>() < width
            {
                cells.push(Span::styled(format!("{}{hint}", " ".repeat(gap)), dim));
            }
            menu_row(cells, width, focus, indent, settings)
        };
        if above > 0 {
            lines.push(more_note(above, true, settings));
        }
        for i in start..end {
            let checked = state.checked.contains(&i);
            let mark = if !state.step.multiple {
                String::new()
            } else if checked {
                symbol(settings, "symbols.poll_checked", "[x]")
            } else {
                symbol(settings, "symbols.poll_unchecked", "[ ]")
            };
            lines.push(row(
                i,
                state.step.options[i].clone(),
                mark,
                checked,
                String::new(),
            ));
        }
        if below > 0 {
            lines.push(more_note(below, false, settings));
        }
        lines.push(Line::default());
        lines.push(row(
            n,
            self.tr("poll.custom", json!({})),
            symbol(settings, "menu_icons.add", "+"),
            false,
            String::new(),
        ));
        if state.step.multiple {
            let hint = if state.checked.is_empty() {
                self.tr("poll.none_selected", json!({}))
            } else {
                self.tr("poll.selected", json!({"n":state.checked.len()}))
            };
            lines.push(row(
                n + 1,
                self.tr("poll.done", json!({})),
                symbol(settings, "symbols.done", "✓"),
                !state.checked.is_empty(),
                hint,
            ));
        }
        Renderable::Styled(Text::from(frame_lines(
            None, "", &mut lines, card, None, settings,
        )))
    }
    fn handle_key(&mut self, key: &str, _: Option<&Event>) -> bool {
        if self.custom {
            match key {
                "enter" => self.submit_custom(),
                "escape" | "c-c" => {
                    self.custom = false;
                    self.input.clear();
                    self.clear_input = true;
                    self.refresh_hint();
                }
                _ => return false,
            }
            return true;
        }
        self.deadline = None;
        self.remaining = 0;
        if self.states.len() > 1 && matches!(key, "left" | "right") {
            self.current = if key == "left" {
                self.current.saturating_sub(1)
            } else {
                (self.current + 1).min(self.states.len() - 1)
            };
            self.refresh_hint();
            return true;
        }
        let state = &mut self.states[self.current];
        let n = state.step.options.len();
        let total = n + 1 + usize::from(state.step.multiple);
        match key {
            "up" | "k" => state.selected = (state.selected + total - 1) % total,
            "down" | "j" => state.selected = (state.selected + 1) % total,
            "escape" | "c-c" | "q" | "Q" => self.finish(vec![CANCELLED.into()], false),
            "enter" | "space" | " " if state.step.multiple && state.selected < n => {
                if !state.checked.insert(state.selected) {
                    state.checked.remove(&state.selected);
                }
            }
            "enter" if state.selected == n => {
                self.custom = true;
                self.clear_input = true;
            }
            "enter" if state.step.multiple && state.selected == n + 1 => {
                let selections = state
                    .checked
                    .iter()
                    .map(|&i| state.step.options[i].clone())
                    .collect();
                self.finish(selections, false);
            }
            "enter" => {
                let answer = state.step.options[state.selected].clone();
                self.finish(vec![answer], false);
            }
            _ => {}
        }
        self.refresh_hint();
        true
    }
    fn on_text_changed(&mut self, text: &str) {
        if self.custom {
            self.input = text.into();
        }
    }
}

/// Polling a standalone console is explicit: do not acquire its keyboard if
/// a mounted shell owns the terminal, or when a headless port rejects polls.
#[derive(Debug, PartialEq)]
pub struct StandalonePollResult {
    pub answers: Vec<PollAnswer>,
    pub timed_out: bool,
}

pub trait StandalonePollIo {
    fn now(&self) -> Instant {
        Instant::now()
    }
    fn wait_for_key(
        &mut self,
        timeout: Option<Duration>,
    ) -> std::io::Result<Option<crossterm::event::KeyEvent>>;
    fn draw(&mut self, overlay: &PollOverlay) -> std::io::Result<()>;
}

/// Transport-independent driver for native standalone console input. Assess the
/// first event in intervals of no more than one second; it ends the deadline
/// for the whole poll, including grouped question navigation.
pub fn drive_standalone_poll(
    steps: Vec<PollStep>,
    settings: Arc<dyn SettingsPort>,
    timeout: Duration,
    terminal: &mut dyn StandalonePollIo,
) -> std::io::Result<StandalonePollResult> {
    use super::{
        buffer_editing::{edit_buffer_key, editing_key},
        shell_contracts::Buffer,
    };
    use crossterm::event::{KeyCode, KeyModifiers};
    if steps.is_empty() {
        return Ok(StandalonePollResult {
            answers: vec![],
            timed_out: false,
        });
    }
    let (request, mut completed) = PollOverlayRequest::new(steps);
    let mut poll = PollOverlay::starting_at(request, settings, terminal.now(), timeout);
    let mut custom_draft = Buffer::default();
    let mut timed_out = false;
    terminal.draw(&poll)?;
    while !poll.is_finished() {
        let now = terminal.now();
        if poll.tick(now) {
            if poll.is_finished() {
                timed_out = true;
                break;
            }
            terminal.draw(&poll)?;
        }
        let wait = poll.deadline.map(|deadline| {
            deadline
                .saturating_duration_since(now)
                .min(Duration::from_secs(1))
        });
        let Some(key) = terminal.wait_for_key(wait)? else {
            continue;
        };
        let name = match key.code {
            KeyCode::Enter => "enter",
            KeyCode::Esc => "escape",
            KeyCode::Char('c' | 'd') if key.modifiers.contains(KeyModifiers::CONTROL) => "c-c",
            KeyCode::Char('\x03' | '\x04') => "c-c",
            KeyCode::Up => "up",
            KeyCode::Down => "down",
            KeyCode::Left => "left",
            KeyCode::Right => "right",
            KeyCode::Char(' ') => "space",
            KeyCode::Char('q') => "q",
            KeyCode::Char('Q') => "Q",
            KeyCode::Char('j') => "j",
            KeyCode::Char('k') => "k",
            _ => "",
        };
        if !poll.handle_key(name, Some(&Event::Key(key))) && poll.custom {
            if let Some(edit) = editing_key(key) {
                edit_buffer_key(&mut custom_draft, edit);
            } else if let KeyCode::Char(ch) = key.code {
                if !key
                    .modifiers
                    .intersects(KeyModifiers::CONTROL | KeyModifiers::ALT)
                    && !ch.is_control()
                {
                    custom_draft.insert_text(&ch.to_string());
                }
            }
            poll.on_text_changed(custom_draft.text());
        }
        if poll.take_reset_text() {
            custom_draft = Buffer::default();
        }
        if !poll.is_finished() {
            terminal.draw(&poll)?;
        }
    }
    let answers = completed.try_recv().map_err(std::io::Error::other)?;
    Ok(StandalonePollResult { answers, timed_out })
}

/// Run the original no-shell console path synchronously. A caller that owns
/// Tokio can dispatch it on a blocking thread; ordinary headless services
/// intentionally keep returning "unsupported" without acquiring stdin.
pub fn run_standalone_poll(
    steps: Vec<PollStep>,
    settings: Arc<dyn SettingsPort>,
) -> std::io::Result<StandalonePollResult> {
    use std::io::IsTerminal;
    if steps.is_empty() || !std::io::stdin().is_terminal() {
        return Ok(StandalonePollResult {
            answers: steps
                .into_iter()
                .map(|step| PollAnswer {
                    question: step.question,
                    selections: vec![SKIPPED.into()],
                })
                .collect(),
            timed_out: false,
        });
    }
    let raw = super::_keyreader::RawMode::enter()?;
    let stdout = std::io::stdout();
    let mut terminal = StandaloneTerminal {
        output: stdout.lock(),
        rows: 0,
        bridge: super::rendering::RichBridge::default(),
    };
    let result = drive_standalone_poll(steps, settings, POLL_TIMEOUT, &mut terminal);
    drop(terminal);
    drop(raw);
    result
}
struct StandaloneTerminal<W: std::io::Write> {
    output: W,
    rows: u16,
    bridge: super::rendering::RichBridge,
}
impl<W: std::io::Write> StandaloneTerminal<W> {
    fn clear(&mut self) -> std::io::Result<()> {
        use crossterm::{
            cursor::{MoveToColumn, MoveUp},
            terminal::{Clear, ClearType},
        };
        if self.rows != 0 {
            crossterm::queue!(
                self.output,
                MoveUp(self.rows),
                MoveToColumn(0),
                Clear(ClearType::FromCursorDown)
            )?;
            self.rows = 0;
        }
        Ok(())
    }
}
impl<W: std::io::Write> Drop for StandaloneTerminal<W> {
    fn drop(&mut self) {
        let _ = self.clear();
        let _ = self.output.flush();
    }
}
impl<W: std::io::Write> StandalonePollIo for StandaloneTerminal<W> {
    fn wait_for_key(
        &mut self,
        timeout: Option<Duration>,
    ) -> std::io::Result<Option<crossterm::event::KeyEvent>> {
        super::_keyreader::wait_for_key(timeout)
    }
    fn draw(&mut self, overlay: &PollOverlay) -> std::io::Result<()> {
        self.clear()?;
        let (width, height) = crossterm::terminal::size().unwrap_or((80, 24));
        let width = width.max(1);
        let Renderable::Styled(mut text) = overlay.render(width) else {
            return Ok(());
        };
        if overlay.custom {
            text.lines.push(Line::raw(format!("› {}", overlay.input)));
        }
        text.lines.push(Line::raw(overlay.hint().to_owned()));
        // Model-provided labels are cell text, never terminal control codes.
        for row in &mut text.lines {
            for span in &mut row.spans {
                if span.content.chars().any(char::is_control) {
                    span.content = span
                        .content
                        .chars()
                        .filter(|ch| !ch.is_control())
                        .collect::<String>()
                        .into();
                }
            }
        }
        let frame = self.bridge.to_ansi(&Renderable::Styled(text), width);
        for line in frame
            .lines()
            .take(usize::from(height.saturating_sub(1).max(1)))
        {
            write!(self.output, "\r{line}\r\n")?;
            self.rows += 1;
        }
        self.output.flush()
    }
}

#[cfg(test)]
mod poll_surface_tests {
    use super::*;
    use crate::interfaces::cli::ui::configuration::legacy_read::current_ui_settings;

    fn questions() -> PollOverlay {
        let steps = vec![
            PollStep {
                question: "Weather today?".into(),
                options: vec!["Sun".into(), "Rain".into(), "Fog".into()],
                multiple: false,
            },
            PollStep {
                question: "Select colors".into(),
                options: vec!["Blue".into(), "Red".into(), "White".into()],
                multiple: true,
            },
        ];
        let (request, _receiver) = PollOverlayRequest::new(steps);
        PollOverlay::new(request, current_ui_settings())
    }
    fn lines(poll: &PollOverlay, width: u16, height: usize) -> Vec<String> {
        poll.set_viewport(height, 0);
        let Renderable::Styled(text) = poll.render(width) else {
            panic!("poll has no surface")
        };
        text.lines.iter().map(|line| line.to_string()).collect()
    }
    #[test]
    fn card_reserves_service_rows_and_scrolls_choices() {
        let mut poll = questions();
        let card = lines(&poll, 80, 10);
        assert!(card
            .iter()
            .all(|line| super::super::text_layout::visible_width(line) == 76));
        assert_eq!(card[0], format!("╭{}╮", "─".repeat(74)));
        assert!(card[2].starts_with("│ Weather today?"));
        assert!(card[3].starts_with("│   ❯ Sun"));
        poll.handle_key("right", None);
        poll.handle_key("space", None);
        let card = lines(&poll, 80, 10);
        assert!(card[4].starts_with("│   ❯ [x] Blue"));
        assert!(card[5].starts_with("│     ↓"));
        assert!(card[7].starts_with("│     + "));
        assert!(card[8].starts_with("│     ✓ "));
        let card = lines(&poll, 41, 20);
        assert!(card
            .iter()
            .all(|line| super::super::text_layout::visible_width(line) == 41));
        assert!(card.iter().any(|row| row.contains("[ ] White")));
    }
    #[test]
    fn custom_answer_preserves_question_on_escape() {
        let mut poll = questions();
        poll.handle_key("up", None);
        poll.handle_key("enter", None);
        assert!(poll.inline_text() && poll.hint_follows_body());
        poll.on_text_changed("Test");
        let card = lines(&poll, 80, 24);
        assert_eq!(card[0], "  ? Weather today?");
        assert!(card[1].contains("▎ ❯ ▌Test"));
        poll.handle_key("escape", None);
        assert!(!poll.inline_text() && !poll.is_finished());
        assert!(lines(&poll, 80, 10).iter().any(|row| row.contains("❯ + ")));
    }
}
