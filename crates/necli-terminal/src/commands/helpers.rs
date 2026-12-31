use crate::{
    application::{
        agent::context::{get_current_context, SharedContext},
        frontend::session_service::FrontendSessionService,
        sessions::{service::SharedSession, session::Session},
    },
    core::ports::{diagnostics::DiagnosticSink, settings::SettingsPort},
    infrastructure::configuration::ui::rgb,
    interfaces::{
        cli::ui::{
            configuration::themes,
            formatting::format_tokens,
            keybindings::DEFAULT_KEYBINDS,
            shell::ShellUpdate,
            terminal_title::{session_title, set_activity_status, set_terminal_title},
            text_layout::{rich_wrapped_line, visible_width},
        },
        shared::localization::Localization,
    },
};
use futures::future::{AbortHandle, Abortable};
use parking_lot::Mutex;
use ratatui::{
    style::{Color, Style, Stylize},
    text::{Line, Span},
};
use serde_json::json;
#[cfg(unix)]
use std::io::IsTerminal;
use std::{future::Future, path::Path, sync::Arc, time::Instant};
use tokio::sync::mpsc::UnboundedSender;

pub fn diagnose(diagnostics: &dyn DiagnosticSink, event: &str, error: &str, level: &str) {
    diagnostics.record(
        level,
        event,
        error,
        json!({"error_type":"Error"}).as_object().unwrap(),
    );
}

pub struct TermiosSnapshot {
    #[cfg(unix)]
    initial: Option<libc::termios>,
}
#[allow(unsafe_code)]
pub fn save_termios(diagnostics: &dyn DiagnosticSink) -> TermiosSnapshot {
    #[cfg(unix)]
    {
        if std::io::stdin().is_terminal() {
            return save_termios_with(diagnostics, || {
                let mut place = std::mem::MaybeUninit::uninit();
                // The kernel initializes the out-parameter only after a successful read.
                if unsafe { libc::tcgetattr(libc::STDIN_FILENO, place.as_mut_ptr()) } == 0 {
                    Ok(unsafe { place.assume_init() })
                } else {
                    Err(std::io::Error::last_os_error())
                }
            });
        }
        TermiosSnapshot { initial: None }
    }
    #[cfg(not(unix))]
    {
        let _ = diagnostics;
        TermiosSnapshot {}
    }
}
/// Capture a native terminal snapshot at the run-owned diagnostic boundary.
#[cfg(unix)]
pub fn save_termios_with(
    diagnostics: &dyn DiagnosticSink,
    capture: impl FnOnce() -> std::io::Result<libc::termios>,
) -> TermiosSnapshot {
    let initial = match capture() {
        Ok(state) => Some(state),
        Err(error) => {
            diagnose(
                diagnostics,
                "terminal.termios_capture_failed",
                &error.to_string(),
                "debug",
            );
            None
        }
    };
    TermiosSnapshot { initial }
}

#[allow(unsafe_code)]
pub fn restore_termios(snapshot: &mut TermiosSnapshot, diagnostics: &dyn DiagnosticSink) {
    #[cfg(unix)]
    {
        if !std::io::stdin().is_terminal() {
            return;
        }
        if let Some(previous) = snapshot.initial.take() {
            if unsafe { libc::tcsetattr(libc::STDIN_FILENO, libc::TCSADRAIN, &previous) } == 0 {
                return;
            }
            diagnose(
                diagnostics,
                "terminal.termios_restore_failed",
                &std::io::Error::last_os_error().to_string(),
                "debug",
            );
        }
    }
    #[cfg(not(unix))]
    let _ = snapshot;
    if let Err(error) = crossterm::terminal::disable_raw_mode() {
        diagnose(
            diagnostics,
            "terminal.termios_sane_failed",
            &error.to_string(),
            "debug",
        );
    }
}

#[derive(Default)]
pub struct InterruptController {
    active: Mutex<InterruptState>,
}
#[derive(Default)]
struct InterruptState {
    epoch: u64,
    level: u8,
    context: Option<SharedContext>,
    abort: Option<AbortHandle>,
    invalidate: Option<Arc<dyn Fn() + Send + Sync>>,
}
struct EndInterrupt<'a> {
    controller: &'a InterruptController,
    epoch: u64,
}
impl Drop for EndInterrupt<'_> {
    fn drop(&mut self) {
        let mut state = self.controller.active.lock();
        if state.epoch == self.epoch {
            state.abort = None;
            state.context = None;
            state.invalidate = None;
        }
    }
}
impl InterruptController {
    pub fn active(&self) -> bool {
        self.active.lock().abort.is_some()
    }
    pub fn level(&self) -> u8 {
        self.active.lock().level
    }
    pub fn cancel_active_turn(&self) {
        let (abort, refresh, context) = {
            let mut state = self.active.lock();
            if state.level >= 2 || state.abort.is_none() {
                return;
            }
            state.level = 2;
            (
                state.abort.clone(),
                state.invalidate.clone(),
                state.context.clone(),
            )
        };
        if let Some(context) = context {
            let scope = {
                let mut state = context.lock();
                state.interrupted = true;
                state.hard_interrupted = true;
                state.interrupt_level = 2;
                state.tool_cancel_scope.clone()
            };
            if let Some(scope) = scope {
                scope.cancel();
            }
        }
        if let Some(refresh) = refresh {
            refresh();
        }
        if let Some(abort) = abort {
            abort.abort();
        }
    }
    pub fn escalate(&self) -> u8 {
        let (context, refresh, hard) = {
            let mut state = self.active.lock();
            if state.abort.is_none() {
                return 0;
            }
            if state.level >= 2 {
                return 2;
            }
            let hard = state.level == 1;
            if !hard {
                state.level = 1;
            }
            (state.context.clone(), state.invalidate.clone(), hard)
        };
        if hard {
            self.cancel_active_turn();
            return 2;
        }
        if let Some(context) = context.or_else(get_current_context) {
            let mut context = context.lock();
            context.interrupted = true;
            context.interrupt_level = 1;
        }
        if let Some(refresh) = refresh {
            refresh();
        }
        1
    }
}

pub async fn run_with_interrupt<T>(
    future: impl Future<Output = Result<T, String>>,
    session: SharedSession,
    context: Option<SharedContext>,
    sessions: Arc<FrontendSessionService>,
    controller: &InterruptController,
    invalidate: Option<Arc<dyn Fn() + Send + Sync>>,
) -> Result<(Option<T>, f64, bool), String> {
    let start = Instant::now();
    let (abort, registration) = AbortHandle::new_pair();
    let context = context.or_else(get_current_context);
    let epoch = {
        let mut state = controller.active.lock();
        state.epoch = state.epoch.wrapping_add(1);
        state.level = 0;
        state.abort = Some(abort);
        state.context = context.clone();
        state.invalidate = invalidate;
        state.epoch
    };
    let guard = EndInterrupt { controller, epoch };
    let result = Abortable::new(future, registration).await;
    let cancelled = controller.level() > 0;
    if let Some(owner) = context.as_ref().filter(|_| result.is_err()) {
        // Aborting a Rust future runs synchronous Drop handlers. A handler
        // can shield asynchronous persistence through the run's checkpoint
        // owner. Finish those writes before saving or admitting another turn,
        // and leave normal background jobs untouched.
        let checkpoints = std::mem::take(&mut owner.lock().background_checkpoints);
        futures::future::join_all(checkpoints.into_values()).await;
    }
    drop(guard);
    // A continuation can replace photos from earlier messages even when
    // its current input is text-only. Commit descriptions with this turn.
    let active_api = context.and_then(|context| {
        let owner = context.lock();
        owner
            .api_session
            .clone()
            .map(|api| (owner.session_id.clone(), api))
    });
    let descriptions = active_api.map(|(id, api)| {
        let descriptions = api.lock().image_description_cache.clone();
        (id, descriptions)
    });
    tokio::task::spawn_blocking(move || {
        let mut session = session.lock();
        if let Some((_, descriptions)) =
            descriptions.filter(|(id, descriptions)| id == &session.id && !descriptions.is_empty())
        {
            let start = session.active_start_index()?;
            crate::application::attachment_context::sync_image_descriptions(
                &mut session.messages[start..],
                &descriptions,
            )?;
        }
        sessions.save(&mut session)
    })
    .await
    .map_err(|e| e.to_string())??;
    let value = match result {
        Ok(Ok(value)) => Some(value),
        Ok(Err(error)) if !cancelled => return Err(error),
        _ => None,
    };
    Ok((value, start.elapsed().as_secs_f64(), cancelled))
}

pub fn resolve_or_exit<T>(
    name: &str,
    settings: &dyn SettingsPort,
    find: impl FnOnce(&str) -> Option<T>,
    list: impl FnOnce() -> Vec<String>,
) -> Result<T, String> {
    if let Some(resolved) = find(name) {
        return Ok(resolved);
    }
    let bullet = settings.get("symbols.bullet", "•".into());
    let mut output = format!("Model not found: {name}");
    for model in list() {
        output.push_str(&format!("\n  {} {model}", bullet.as_str().unwrap_or("•")));
    }
    Err(output)
}

const LOGO: &[&str] = &[
    "███╗   ██╗███████╗ ██████╗██╗     ██╗",
    "████╗  ██║██╔════╝██╔════╝██║     ██║",
    "██╔██╗ ██║█████╗  ██║     ██║     ██║",
    "██║╚██╗██║██╔══╝  ██║     ██║     ██║",
    "██║ ╚████║███████╗╚██████╗███████╗██║",
    "╚═╝  ╚═══╝╚══════╝ ╚═════╝╚══════╝╚═╝",
];
fn role(settings: &dyn SettingsPort, color: &str) -> Style {
    themes::t(color, Some(settings))
        .ok()
        .and_then(|color| rgb(&color))
        .map_or_else(Style::default, |[r, g, b]| {
            Style::default().fg(Color::Rgb(r, g, b))
        })
}
pub struct WelcomeContent {
    pub left: Vec<Line<'static>>,
    pub right: Vec<Line<'static>>,
    pub border: Style,
    pub title: Style,
    pub padding: usize,
    pub edges: [char; 8],
}

fn welcome_edges(name: &str) -> [char; 8] {
    // top-left, horizontal, top-right; body edges; bottom-left,
    // horizontal, bottom-right. Welcomes use the theme's Rich box contract.
    let glyphs = match name {
        "ASCII" | "ASCII2" | "ASCII_DOUBLE_HEAD" => "+-+||+-+",
        "SQUARE" | "SQUARE_DOUBLE_HEAD" => "┌─┐││└─┘",
        "HEAVY" | "HEAVY_EDGE" => "┏━┓┃┃┗━┛",
        "HEAVY_HEAD" => "┏━┓││└─┘",
        "DOUBLE" | "DOUBLE_EDGE" => "╔═╗║║╚═╝",
        "HORIZONTALS" => " ─    ─ ",
        "MINIMAL"
        | "MINIMAL_HEAVY_HEAD"
        | "MINIMAL_DOUBLE_HEAD"
        | "SIMPLE"
        | "SIMPLE_HEAD"
        | "SIMPLE_HEAVY" => "        ",
        "MARKDOWN" => "   ||   ",
        _ => "╭─╮││╰─╯",
    };
    let mut edges = [' '; 8];
    for (out, c) in edges.iter_mut().zip(glyphs.chars()) {
        *out = c;
    }
    edges
}

impl WelcomeContent {
    pub fn render(&self, width: usize, version: &str) -> Vec<Line<'static>> {
        self.render_in(width, usize::MAX, version)
    }

    fn render_in(&self, width: usize, height: usize, version: &str) -> Vec<Line<'static>> {
        use unicode_segmentation::UnicodeSegmentation;
        if height < 3 || width < 2 {
            return Vec::new();
        }
        let width = width.max(2);
        let unframed = width.saturating_sub(6);
        let w = |lines: &[Line<'_>]| lines.iter().map(Line::width).max().unwrap_or(0);
        let (left, right) = (w(&self.left), w(&self.right));
        // Panel reserves 2 columns on each side inside its edges. The
        // natural measurement is unchanged when the columns have to stack.
        let natural = left + right + 8;
        let columns = natural <= unframed;
        let width = (natural + 6).max(visible_width(version) + 6).min(width);
        let body_width = width.saturating_sub(6);
        let side_padding = width.saturating_sub(2 + body_width) / 2;
        let [tl, top, tr, l, r, bl, bottom, br] = self.edges;
        let inside = width.saturating_sub(2);
        let mut rows = vec![if inside < 3 {
            Line::styled(
                format!("{tl}{}{tr}", top.to_string().repeat(inside)),
                self.border,
            )
        } else {
            let title = crate::interfaces::cli::ui::text_layout::clip_visible(
                &format!(" {version} "),
                inside - 2,
                "",
            );
            let fill = inside.saturating_sub(visible_width(&title) + 1);
            Line::from(vec![
                Span::styled(format!("{tl}{top}"), self.border),
                Span::styled(title, self.title),
                Span::styled(format!("{}{tr}", top.to_string().repeat(fill)), self.border),
            ])
        }];
        let framed = |line: &Line<'static>| {
            let mut out = vec![
                Span::styled(l.to_string(), self.border),
                Span::raw(" ".repeat(side_padding)),
            ];
            let mut remaining = body_width;
            for span in &line.spans {
                let mut text = String::new();
                for g in span.content.graphemes(true) {
                    let cells = visible_width(g);
                    if cells > remaining {
                        break;
                    }
                    remaining -= cells;
                    text.push_str(g);
                }
                out.push(Span::styled(text, line.style.patch(span.style)));
                if remaining == 0 {
                    break;
                }
            }
            out.push(Span::raw(" ".repeat(
                remaining + inside.saturating_sub(side_padding + body_width),
            )));
            out.push(Span::styled(r.to_string(), self.border));
            Line::from(out)
        };
        rows.extend(std::iter::repeat_with(|| framed(&Line::default())).take(self.padding));
        if columns {
            for i in 0..self.left.len().max(self.right.len()) {
                let mut line = self.left.get(i).cloned().unwrap_or_default();
                // The logo is bold; the divider and right-hand column are
                // siblings, not descendants of the logo's text style.
                let inherited = std::mem::take(&mut line.style);
                for span in &mut line.spans {
                    span.style = inherited.patch(span.style);
                }
                line.spans
                    .push(Span::raw(" ".repeat(left.saturating_sub(line.width()) + 5)));
                line.spans.push(Span::styled("│", self.border));
                line.spans.push(Span::raw("  "));
                if let Some(extra) = self.right.get(i) {
                    line.spans
                        .extend(extra.spans.iter().cloned().map(|mut span| {
                            span.style = extra.style.patch(span.style);
                            span
                        }));
                }
                rows.push(framed(&line));
            }
        } else {
            // Only the logo is no_wrap=True, overflow="crop". The following
            // metadata and all tips are ordinary Rich Text and fold to fit.
            for (index, line) in self.left.iter().enumerate() {
                if index < LOGO.len() {
                    rows.push(framed(line));
                } else {
                    rows.extend(rich_wrapped_line(line, body_width).iter().map(framed));
                }
            }
            rows.push(framed(&Line::default()));
            for line in &self.right {
                rows.extend(rich_wrapped_line(line, body_width).iter().map(framed));
            }
        }
        rows.extend(std::iter::repeat_with(|| framed(&Line::default())).take(self.padding));
        if rows.len() >= height {
            rows.truncate(1);
            let metadata = self
                .left
                .iter()
                .skip(LOGO.len())
                .filter(|row| row.width() > 0);
            let mut body = Vec::new();
            for line in metadata {
                body.extend(rich_wrapped_line(line, body_width));
            }
            let tips = self.right.iter().filter(|row| row.width() > 0);
            if right <= body_width && body.len() + self.right.len() + 2 <= height {
                body.push(Line::default());
                body.extend(tips.cloned());
            } else {
                for tip in tips.skip(1) {
                    let wrapped = rich_wrapped_line(tip, body_width);
                    if body.len() + wrapped.len() + 2 > height {
                        break;
                    }
                    body.extend(wrapped);
                }
            }
            let padding = self.padding.min(height.saturating_sub(body.len() + 2) / 2);
            let blank = || framed(&Line::default());
            rows.extend(std::iter::repeat_with(blank).take(padding));
            rows.extend(body.iter().take(height - 2).map(framed));
            rows.extend(std::iter::repeat_with(blank).take(padding));
        }
        rows.push(Line::styled(
            format!("{bl}{}{br}", bottom.to_string().repeat(inside)),
            self.border,
        ));
        rows
    }
}

pub struct Welcome<'a> {
    pub model: &'a str,
    pub session: &'a Session,
    pub workdir: &'a Path,
    pub lsp: i64,
    pub mcp: i64,
    pub telegram: &'a str,
    pub active_api: &'a str,
}
#[derive(Default)]
pub struct WelcomeMetadata {
    pub lsp: i64,
    pub mcp: i64,
    pub telegram: String,
    pub model: String,
}
pub fn build_welcome_panel(input: &Welcome<'_>, settings: &dyn SettingsPort) -> WelcomeContent {
    let local = Localization::new(settings);
    let t = |key: &str| local.t(key, &Default::default()).unwrap_or_default();
    let count = |key: &str, n: i64| {
        local
            .t(key, json!({"n":n}).as_object().unwrap())
            .unwrap_or_default()
    };
    let style = |name: &str| role(settings, name);
    let named = |key: &str, fallback| {
        settings
            .get(key, serde_json::Value::Null)
            .as_str()
            .map(themes::terminal_style)
            .unwrap_or(fallback)
    };
    let strong = named("styles.strong", Style::default().bold());
    let accent = strong.patch(style("accent"));
    let secondary = named("styles.secondary", style("dim_text"));
    let positive = strong.patch(style("success"));
    let mut left: Vec<_> = LOGO
        .iter()
        .map(|line| Line::styled(*line, accent))
        .collect();
    left.extend([Line::default(), Line::default()]);
    let label = if input.model.is_empty() {
        t("status.no_model")
    } else {
        input.model.to_owned()
    };
    let mut model = vec![Span::styled(label, accent)];
    if !input.active_api.is_empty() {
        model.push(Span::styled(format!(" · {}", input.active_api), secondary));
    }
    left.push(Line::from(model));
    let home = std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
        .map(std::path::PathBuf::from);
    let directory = input.workdir.to_path_buf();
    let shown = home
        .and_then(|home| {
            directory.strip_prefix(home).ok().map(|relative| {
                if relative.as_os_str().is_empty() {
                    "~".into()
                } else {
                    format!("~{}{}", std::path::MAIN_SEPARATOR, relative.display())
                }
            })
        })
        .unwrap_or_else(|| directory.display().to_string());
    let info = |label: &'static str, value: String| {
        Line::from(vec![
            Span::styled(label, secondary),
            Span::styled(value, positive),
        ])
    };
    left.push(info("cwd  ", shown));
    if input.mcp > 0 {
        left.push(info("mcp  ", count("welcome.mcp_ready", input.mcp)));
    }
    if input.lsp > 0 {
        let mut row = info("lsp  ", count("welcome.lsp_ready", input.lsp));
        row.push_span(Span::styled(" (lazy)", secondary));
        left.push(row);
    }
    if !input.telegram.is_empty() {
        left.push(info("tg   ", input.telegram.into()));
    }
    let session = input.session;
    if session.message_count() > 0 {
        let get = |key: &str| {
            settings
                .get(key, "".into())
                .as_str()
                .unwrap_or_default()
                .to_owned()
        };
        let sep = get("symbols.metric_separator");
        let cache = session.cache_read_tokens();
        let summary = format!(
            "{}{} msg{}{}{} {}{} {}{}",
            sep,
            session.message_count(),
            sep,
            get("symbols.cache_tokens"),
            format_tokens(cache),
            get("symbols.input_tokens"),
            format_tokens(session.input_tokens().unwrap_or(0) - cache),
            get("symbols.output_tokens"),
            format_tokens(session.output_tokens())
        );
        left.push(Line::from(vec![
            Span::styled("sess ", secondary),
            Span::styled(session.id.chars().take(16).collect::<String>(), strong),
            Span::styled(summary, secondary),
        ]));
    }
    let mut right = vec![Line::styled(t("welcome.tips_title"), accent)];
    let tip = |instruction: &str, shortcut: &str, description: &str| {
        Line::from(vec![
            Span::styled(format!("  {} ", t(instruction)), secondary),
            Span::styled(shortcut.to_owned(), accent),
            Span::styled(format!(" {}", t(description)), secondary),
        ])
    };
    for (instruction, shortcut, description) in [
        ("welcome.tip_type", "/help", "welcome.tip_help"),
        ("welcome.tip_use", "@file", "welcome.tip_at"),
        ("welcome.tip_press", "\\+enter", "welcome.tip_newline"),
        ("welcome.tip_type", "!command", "welcome.tip_shell"),
    ] {
        right.push(tip(instruction, shortcut, description));
    }
    let keybinds = settings.get("keybinds", json!({}));
    for (action, description) in [
        ("mode", "welcome.tip_tab"),
        ("interrupt", "welcome.tip_ctrl_c"),
        ("dictation", "welcome.tip_dictation"),
        ("exit", "welcome.tip_ctrl_d"),
    ] {
        let shortcut = keybinds
            .get(action)
            .and_then(|k| k.as_str())
            .or_else(|| {
                DEFAULT_KEYBINDS
                    .iter()
                    .find(|(name, _)| *name == action)
                    .map(|(_, key)| *key)
            })
            .unwrap_or_default();
        if !shortcut.is_empty() && shortcut != "off" {
            right.push(tip("welcome.tip_press", shortcut, description));
        }
    }
    // The Rich tips Text ends in a newline, which occupies an empty row
    // when the groups are stacked.
    right.push(Line::default());
    let border = settings.get("borders.welcome", "ROUNDED".into());
    let padding = settings.get("paddings.welcome", json!([1, 2]));
    WelcomeContent {
        left,
        right,
        border: style("accent"),
        title: accent,
        padding: padding.get(0).and_then(|v| v.as_u64()).unwrap_or(1) as usize,
        edges: welcome_edges(border.as_str().unwrap_or("ROUNDED")),
    }
}

pub fn print_welcome(
    input: &Welcome<'_>,
    settings: &dyn SettingsPort,
    diagnostics: &dyn DiagnosticSink,
    updates: &UnboundedSender<ShellUpdate>,
) {
    let icons = settings.get("activity_icons", json!({}));
    if let Ok(title) = session_title(
        &input.session.title,
        Some(set_activity_status("idle")),
        &Localization::new(settings),
        icons.as_object().unwrap_or(&Default::default()),
        input.workdir,
    ) {
        set_terminal_title(&title, diagnostics);
    }
    send_welcome(input, settings, updates, true);
}

pub(super) fn send_welcome(
    input: &Welcome<'_>,
    settings: &dyn SettingsPort,
    updates: &UnboundedSender<ShellUpdate>,
    leading_blank: bool,
) {
    let panel = welcome_lines(input, settings, leading_blank);
    let _ = updates.send(ShellUpdate::Welcome(
        panel,
        WelcomeMetadata {
            lsp: input.lsp,
            mcp: input.mcp,
            telegram: input.telegram.into(),
            model: input.model.into(),
        },
    ));
}

pub(super) fn welcome_lines(
    input: &Welcome<'_>,
    settings: &dyn SettingsPort,
    leading_blank: bool,
) -> Vec<Line<'static>> {
    let (width, height) = crate::interfaces::cli::ui::terminal::term_size();
    let reserve = settings
        .get("limits.welcome_vertical_reserve", serde_json::Value::Null)
        .as_u64()
        .unwrap_or_default() as usize;
    let available = usize::from(height).saturating_sub(reserve + usize::from(leading_blank) + 1);
    let mut lines = build_welcome_panel(input, settings).render_in(
        usize::from(width),
        available,
        &format!("v{}", env!("CARGO_PKG_VERSION")),
    );
    if lines.is_empty() {
        return lines;
    }
    let console_depth = themes::rich_color_depth();
    for line in &mut lines {
        line.style = themes::rich_console_style(line.style, console_depth);
        for span in &mut line.spans {
            span.style = themes::rich_console_style(span.style, console_depth);
        }
    }
    let mut panel = if leading_blank {
        vec![Line::default()]
    } else {
        Vec::new()
    };
    panel.extend(lines);
    panel.push(Line::default());
    panel
}
pub fn print_response_separator(updates: &UnboundedSender<ShellUpdate>) {
    let _ = updates.send(ShellUpdate::EnsureStaticBlank);
}
