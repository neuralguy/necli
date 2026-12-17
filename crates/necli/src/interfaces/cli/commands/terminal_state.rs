use super::{definitions::contracts::CommandContext, slash_handler::SlashState};
use crate::{
    application::frontend::runtime::FrontendRuntimeService,
    core::ports::{
        background::{BackgroundManager, BackgroundProcessControl},
        diagnostics::DiagnosticSink,
        settings::SettingsPort,
    },
};
use std::sync::Arc;

/// Save before replacing a conversation. A failed write must not detach the
/// old run, clear its plan or replace the only in-memory copy of its messages.
pub(super) fn save_session(context: &CommandContext, state: &SlashState) -> bool {
    use super::super::ui::{
        overlays::{color_role, symbol},
        shell::ShellUpdate,
    };
    use ratatui::{
        style::{Modifier, Style},
        text::{Line, Span},
    };
    let saved = context.sessions.save(&mut context.session.lock());
    let Err(error) = saved else { return true };
    context.diagnostics.record(
        "warning",
        "terminal.session_save_failed",
        "Terminal session could not be saved",
        serde_json::json!({"error":error}).as_object().unwrap(),
    );
    let settings = context.settings.as_ref();
    let warning = symbol(settings, "symbols.warning", "⚠");
    let mut row = Line::from(vec![
        Span::raw("  "),
        Span::styled(warning.clone(), color_role(settings, "warning")),
        Span::raw(" "),
    ]);
    let dim = Style::default().add_modifier(Modifier::DIM);
    let text = format!("Save error: {error}");
    let mut rows = vec![];
    for (i, part) in text.lines().enumerate() {
        if i > 0 {
            rows.push(std::mem::take(&mut row));
        }
        row.push_span(Span::styled(part.to_owned(), dim));
    }
    rows.push(row);
    if state.updates.send(ShellUpdate::StaticLines(rows)).is_err() {
        context.ui.print_static(format!("  {warning} {text}"));
    }
    false
}

/// Keep frontend state and ports bound to this invocation rather than the process.
pub struct InteractiveState {
    pub interrupt_controller: Arc<super::helpers::InterruptController>,
    pub slash_state: Arc<SlashState>,
    pub runtime: Arc<FrontendRuntimeService>,
    pub background: Arc<dyn BackgroundManager>,
    pub processes: Arc<dyn BackgroundProcessControl>,
    pub settings: Arc<dyn SettingsPort>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
}
impl InteractiveState {
    /// On-demand replays inherit the running session's tokenizer and diagnostics.
    /// The initial, historical replay intentionally has no active projection.
    pub fn preview_replay(
        &self,
        store: &super::super::ui::agent::render_store::RenderStore,
        expanded: bool,
        width: usize,
    ) -> Result<Vec<String>, String> {
        use super::super::ui::agent::{
            projection::CliAgentProjection, projection_context::use_cli_projection,
        };
        let mut projection = CliAgentProjection::new(None, Some(self.diagnostics.clone()));
        projection.context = Some(self.slash_state.run.context());
        projection.session = self.slash_state.run.session();
        use_cli_projection(Arc::new(parking_lot::Mutex::new(projection)), || {
            super::activity_display::preview_replay(store, self.settings.clone(), expanded, width)
        })
    }

    pub(crate) fn preview_replay_owned(
        &self,
        store: &super::super::ui::agent::render_store::RenderStore,
        expanded: bool,
        width: usize,
    ) -> Vec<super::super::ui::transcript_links::TranscriptBlock> {
        use super::super::ui::{
            agent::{projection::CliAgentProjection, projection_context::use_cli_projection},
            transcript_links::session_clipboard_dir,
        };
        let mut projection = CliAgentProjection::new(None, Some(self.diagnostics.clone()));
        projection.context = Some(self.slash_state.run.context());
        projection.session = self.slash_state.run.session();
        let directory = projection
            .session
            .as_ref()
            .and_then(|session| session_clipboard_dir(&session.lock().id));
        use_cli_projection(Arc::new(parking_lot::Mutex::new(projection)), || {
            super::activity_display::preview_replay_owned(
                store,
                self.settings.clone(),
                expanded,
                width,
                directory.as_deref(),
            )
        })
    }

    pub fn interrupt(&self) {
        if self.interrupt_controller.escalate() != 0 {
            return;
        }
        let context = self.slash_state.run.context();
        let mut context = context.lock();
        context.interrupted = true;
        context.interrupt_level = 1;
    }
}
