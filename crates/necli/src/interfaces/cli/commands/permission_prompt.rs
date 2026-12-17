use crate::{
    core::{
        models::permission::{PermissionDecision, PermissionRequest},
        ports::{
            diagnostics::DiagnosticSink, frontend_settings::PermissionSettings,
            permission::PermissionPolicy, settings::SettingsPort,
        },
    },
    interfaces::cli::ui::{
        menu::cell,
        overlay::{Overlay, OverlayProperties},
        overlays::{color_role, localize, menu_row, scroll_window, symbol},
        rendering::Renderable,
        shell::ShellUpdate,
        text_layout::{clip_visible, visible_width},
    },
};
use crossterm::event::Event;
use futures::future::BoxFuture;
use ratatui::{
    style::Stylize,
    text::{Line, Span, Text},
};
use serde_json::{json, Value};
use std::{io::IsTerminal, sync::Arc};
use tokio::sync::{mpsc, oneshot};

pub struct PermissionPrompt {
    pub request: PermissionRequest,
    pub response: oneshot::Sender<Option<usize>>,
}

pub struct TerminalPermissionConfirmation {
    pub permissions: Arc<dyn PermissionSettings>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub shell: mpsc::UnboundedSender<ShellUpdate>,
}

fn is_headless() -> bool {
    std::env::var_os("AGENT_HEADLESS").is_some_and(|s| s == "1")
        || !std::io::stdin().is_terminal()
        || !std::io::stdout().is_terminal()
}
fn denied(reason: &str) -> PermissionDecision {
    PermissionDecision {
        allowed: false,
        reason: reason.into(),
    }
}

#[derive(Debug)]
struct MenuFailure {
    category: &'static str,
    error: String,
}

impl TerminalPermissionConfirmation {
    async fn ask(&self, request: PermissionRequest) -> Result<bool, MenuFailure> {
        let (response, choice) = oneshot::channel();
        let operation = request.operation.clone();
        self.shell
            .send(ShellUpdate::Permission(PermissionPrompt {
                request,
                response,
            }))
            .map_err(|_| MenuFailure {
                category: "ChannelError",
                error: "Permission menu unavailable".into(),
            })?;
        let choice = choice.await.map_err(|_| MenuFailure {
            category: "ChannelError",
            error: "Permission confirmation was closed".into(),
        })?;
        let scope = match choice {
            Some(0) => return Ok(true),
            Some(1) => "session",
            Some(2) => "process",
            Some(3) => "forever",
            _ => return Ok(false),
        };
        self.permissions
            .set_decision(&operation, "allow", scope)
            .map_err(|error| MenuFailure {
                category: "SettingsError",
                error,
            })?;
        Ok(true)
    }

    async fn decide_bound(
        &self,
        request: PermissionRequest,
        failure_event: &str,
    ) -> PermissionDecision {
        let operation = request.operation.clone();
        match self.ask(request).await {
            Ok(true) => PermissionDecision {
                allowed: true,
                reason: String::new(),
            },
            Ok(false) => denied("User denied permission"),
            Err(MenuFailure { category, error }) => {
                let traceback = format!("{error}\n{}", std::backtrace::Backtrace::capture());
                self.diagnostics.record(
                    "warning",
                    failure_event,
                    "Permission confirmation failed; tool execution denied",
                    json!({"operation":operation,"error":error,"error_type":category,"traceback":traceback})
                        .as_object().unwrap(),
                );
                denied("Permission confirmation failed")
            }
        }
    }

    /// The caller already owns an interactive shell and has checked TTY policy.
    pub async fn decide_in_terminal(&self, request: PermissionRequest) -> PermissionDecision {
        self.decide_bound(request, "cli.permission.confirmation_failed")
            .await
    }

    /// Blocking caller with an interactive shell serviced by a separate UI thread.
    pub fn confirm_bound_shell_sync(&self, request: PermissionRequest) -> bool {
        futures::executor::block_on(self.decide_bound(request, "cli.permission.menu_failed"))
            .allowed
    }
}

pub fn confirm_tool_call_sync(
    confirmation: &TerminalPermissionConfirmation,
    request: PermissionRequest,
) -> bool {
    !is_headless() && confirmation.confirm_bound_shell_sync(request)
}

impl PermissionPolicy for TerminalPermissionConfirmation {
    fn decide(&self, request: PermissionRequest) -> BoxFuture<'_, PermissionDecision> {
        Box::pin(async move {
            if is_headless() {
                return denied("Terminal confirmation requires an interactive TTY");
            }
            self.decide_in_terminal(request).await
        })
    }
}

/// A native permission menu with the same ordered scopes and destructive default.
pub struct PermissionOverlay {
    request: PermissionRequest,
    response: Option<oneshot::Sender<Option<usize>>>,
    settings: Arc<dyn SettingsPort>,
    selected: usize,
    waiting_for_first_paint: std::cell::Cell<bool>,
    budget: std::cell::Cell<usize>,
}
impl PermissionOverlay {
    pub fn new(prompt: PermissionPrompt, settings: Arc<dyn SettingsPort>) -> Self {
        let selected = if prompt.request.risk.level == "destructive" {
            4
        } else {
            0
        };
        Self {
            request: prompt.request,
            response: Some(prompt.response),
            settings,
            selected,
            waiting_for_first_paint: std::cell::Cell::new(false),
            budget: std::cell::Cell::new(16),
        }
    }
    /// Replacing a preview changes the meaning of its keys. An Enter intended
    /// for the preview cannot imply approval of an unseen tool request.
    pub(crate) fn after_passive_preview(mut self) -> Self {
        self.selected = 4;
        self.waiting_for_first_paint.set(true);
        self
    }
    fn finish(&mut self, result: Option<usize>) {
        if let Some(response) = self.response.take() {
            let _ = response.send(result);
        }
    }
}

impl Overlay for PermissionOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            top_margin_rows: 1,
            ..Default::default()
        }
    }
    fn set_viewport(&self, rows: usize, _cursor: usize) {
        self.budget.set(rows);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        use super::menus::_style::more_note;
        let settings = self.settings.as_ref();
        let width = usize::from(width);
        let fg = |role: &str| color_role(settings, role);
        let spacing = |key| {
            settings
                .get(key, 2.into())
                .as_u64()
                .unwrap_or(2)
                .min(width as u64) as usize
        };
        let indent = spacing("spacing.menu_indent");
        let gap = spacing("spacing.menu_column_gap");
        let secondary = super::super::ui::configuration::themes::terminal_style(&symbol(
            settings,
            "styles.secondary",
            "",
        ));
        let preview = self
            .request
            .resources
            .iter()
            .chain(&self.request.risk.facts)
            .cloned()
            .collect::<Vec<_>>()
            .join("  ");
        let head_width = width.saturating_sub(1).max(10);
        // Reset the active style before appending the ellipsis. Clip the
        // complete heading, not just the target span.
        let tail = symbol(settings, "symbols.ellipsis", "…");
        let preview = if preview.is_empty() {
            String::new()
        } else {
            format!("({preview})")
        };
        let full = visible_width(&self.request.operation)
            + usize::from(!preview.is_empty())
            + visible_width(&preview);
        let clipped = full > head_width;
        let available = if clipped {
            head_width.saturating_sub(visible_width(&tail))
        } else {
            head_width
        };
        let operation = clip_visible(&self.request.operation, available, "");
        let remaining = available.saturating_sub(visible_width(&operation));
        let mut title = Line::from(Span::styled(operation, fg("accent").bold()));
        if !preview.is_empty() && remaining > 0 {
            title.push_span(Span::raw(" "));
            title.push_span(Span::styled(
                clip_visible(&preview, remaining - 1, ""),
                secondary,
            ));
        }
        if clipped && visible_width(&tail) <= head_width {
            title.push_span(Span::raw(tail));
        }
        let choices = [
            ("perm.allow_once", "perm.allow_once_hint"),
            ("perm.allow_session", "perm.allow_session_hint"),
            ("perm.allow_process", "perm.allow_process_hint"),
            ("perm.allow_forever", "perm.allow_forever_hint"),
            ("perm.deny_once", ""),
        ]
        .map(|(label, hint)| {
            (
                localize(settings, label),
                if hint.is_empty() {
                    String::new()
                } else {
                    localize(settings, hint)
                },
            )
        });
        let label_width = choices
            .iter()
            .map(|(label, _)| visible_width(label))
            .max()
            .unwrap_or_default()
            .min(34);
        let total = choices.len();
        let budget = self.budget.get().saturating_sub(2).max(1);
        let (start, end, above, below) = scroll_window(total, self.selected, budget);
        let mut lines = vec![title, Line::default()];
        if above > 0 {
            lines.push(more_note(above, true, settings));
        }
        for (i, (label, hint)) in choices.iter().enumerate().take(end).skip(start) {
            let deny = i == total - 1;
            if deny && budget > total {
                lines.push(Line::default());
            }
            let selected = self.selected == i;
            let dim = if selected {
                fg("fg_primary").not_bold()
            } else {
                secondary
            };
            let mut cells = vec![
                Span::styled(format!("{} ", i + 1), dim),
                Span::styled(
                    cell(label, label_width, "left"),
                    fg(if deny { "error" } else { "success" }),
                ),
            ];
            let mut room = width.saturating_sub(indent + 5 + label_width);
            if !deny && room > gap {
                let active = symbol(settings, "menu_icons.enabled", "●").repeat(i + 1);
                let inactive = symbol(settings, "menu_icons.disabled", "○").repeat(3 - i);
                cells.push(Span::raw(" ".repeat(gap)));
                room = room.saturating_sub(gap + visible_width(&active) + visible_width(&inactive));
                cells.push(Span::styled(
                    active,
                    fg(if i == 3 { "warning" } else { "success" }),
                ));
                cells.push(Span::styled(inactive, fg("muted")));
            }
            if !hint.is_empty() && room > gap {
                cells.push(Span::styled(format!("{}{hint}", " ".repeat(gap)), dim));
            }
            lines.push(menu_row(cells, width, selected, indent, settings));
        }
        if below > 0 {
            lines.push(more_note(below, false, settings));
        }
        self.waiting_for_first_paint.set(false);
        Renderable::Styled(Text::from(lines))
    }
    fn handle_key(&mut self, key: &str, _event: Option<&Event>) -> bool {
        if self.waiting_for_first_paint.get() && !matches!(key, "escape" | "c-c") {
            return true;
        }
        match key {
            "up" | "k" => self.selected = (self.selected + 4) % 5,
            "down" | "j" => self.selected = (self.selected + 1) % 5,
            "home" => self.selected = 0,
            "end" => self.selected = 4,
            "enter" => self.finish(Some(self.selected)),
            "escape" | "c-c" => self.finish(None),
            "1" | "2" | "3" | "4" | "5" => self.selected = (key.as_bytes()[0] - b'1') as usize,
            _ => {}
        }
        true
    }
    fn version(&self) -> Option<Value> {
        Some(self.selected.into())
    }
    fn is_finished(&self) -> bool {
        self.response.is_none()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::interfaces::cli::ui::configuration::legacy_read::current_ui_settings;

    #[test]
    fn permission_replacing_passive_preview_waits_for_paint_and_defaults_to_deny() {
        let (response, mut received) = oneshot::channel();
        let request = PermissionRequest {
            operation: "read".to_owned(),
            ..Default::default()
        };
        let overlay = PermissionOverlay::new(
            PermissionPrompt { request, response },
            current_ui_settings(),
        );
        assert_eq!(overlay.selected, 0); // Keep the existing ordinary read prompt.
        let mut overlay = overlay.after_passive_preview();
        overlay.handle_key("enter", None);
        assert!(matches!(
            received.try_recv(),
            Err(oneshot::error::TryRecvError::Empty)
        ));
        let _ = overlay.render(100);
        assert_eq!(overlay.selected, 4);
        overlay.handle_key("enter", None);
        assert_eq!(received.try_recv().unwrap(), Some(4));
    }
}
