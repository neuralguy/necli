use super::{
    activity_display::set_activity_status,
    agent_presentation::TerminalPresentation,
    definitions::contracts::{CommandUi, SlashResult},
    helpers::{run_with_interrupt, InterruptController},
    mentor::{self, Mentor, MentorBuffer, MentorEvaluation, MentorSessionFactory},
    slash_handler::SlashState,
};
use crate::{
    application::agent::{requests::AgentRunRequest, subagents::control::SubagentControl},
    core::{
        models::{
            agent::UserRequest, effects::ResourceEffect, primitives::JsonMap, tools::ToolCall,
        },
        ports::{
            cancellation::SubagentControlPort,
            events::{CompositeEventSink, EventSink},
            interaction::FileDeliveryPort,
        },
    },
    ui::{
        agent::{
            mentor_view::{ControlFactory, MentorShell, MentorView},
            subagent_renderer::tool_activity,
            subagent_view::SharedBuffer,
        },
        shell::ShellUpdate,
    },
};
use futures::future::BoxFuture;
pub use necli_presentation::commands::mentor_review::*;
use necli_telegram_bridge::commands::TelegramServices as MessengerServices;
use parking_lot::Mutex;
use std::sync::Arc;

pub struct ReviewBufferAdapter(pub SharedBuffer);
impl MentorBuffer for ReviewBufferAdapter {
    fn control(&self) -> Option<Arc<dyn SubagentControlPort>> {
        self.0.lock().control.clone()
    }
    fn on_queued(&self) {
        self.0.lock().on_queued();
    }
    fn on_start(&self) {
        self.0.lock().on_start();
    }
    fn on_chunk(&self, text: &str) {
        self.0.lock().on_chunk(text);
    }
    fn on_iteration(&self, n: i64) {
        self.0.lock().on_iteration(n);
    }
    fn on_usage(&self, usage: Option<&JsonMap>) {
        self.0.lock().on_usage(usage);
    }
    fn tool_activity(&self, call: &ToolCall) -> (String, String) {
        tool_activity(call)
    }
    fn on_tool_start(&self, name: &str, command: &str, args: &JsonMap, _: &str) {
        self.0
            .lock()
            .on_tool_start(name, command, Some(args.clone()));
    }
    fn on_tool_done(&self, elapsed: f64, error: bool, output: &str, effects: &[ResourceEffect]) {
        self.0.lock().on_tool_done(elapsed, error, output, effects);
    }
    fn on_done(&self, response: &str) {
        self.0.lock().on_done(response);
    }
    fn on_error(&self, error: &str) {
        self.0.lock().on_error(error);
    }
}

pub struct TerminalMentor {
    review: Arc<MentorReview>,
    view: Mutex<Option<MentorView>>,
    identity: Mutex<Option<(String, Mentor)>>,
    factory: MentorSessionFactory,
    controls: ControlFactory,
    shell: Arc<dyn MentorShell>,
}
impl TerminalMentor {
    pub fn new(
        factory: MentorSessionFactory,
        controls: ControlFactory,
        shell: Arc<dyn MentorShell>,
    ) -> Arc<Self> {
        Arc::new(Self {
            review: Default::default(),
            view: Default::default(),
            identity: Default::default(),
            factory,
            controls,
            shell,
        })
    }
    pub fn clear(&self) {
        self.review.clear_mentor();
        *self.view.lock() = None;
        *self.identity.lock() = None;
        self.shell.set_mentor("", Arc::new(|| {}), "idle");
    }
    pub async fn menu(
        &self,
        services: &MessengerServices,
        ui: Arc<dyn CommandUi>,
    ) -> Result<SlashResult, String> {
        configure_review(services, ui, || self.clear()).await
    }
    pub fn before_turn(
        &self,
        state: &SlashState,
        services: &MessengerServices,
        text: &str,
    ) -> Result<(), String> {
        if text.is_empty()
            || !services
                .settings
                .get("mentor_enabled", false.into())
                .as_bool()
                .unwrap_or(false)
        {
            return Ok(());
        }
        let Some((provider_id, model_id, model_label)) = mentor::_resolve_saved_model(services)
        else {
            return Ok(());
        };
        let model = Mentor {
            provider_id,
            model_id,
            model_label,
        };
        let Some(session) = state.run.session() else {
            return Ok(());
        };
        let session_id = session.lock().id.clone();
        if !self
            .identity
            .lock()
            .as_ref()
            .is_some_and(|(id, old)| id == &session_id && old == &model)
        {
            self.clear();
            let context = state.run.context();
            let directory = state.run.working_directory();
            let service = state.maintenance.clone();
            let compress: mentor::CompressHistory = Arc::new(move |history, action| {
                let service = service.clone();
                Box::pin(async move { service.generate_compression(&history, &action).await })
            });
            let session = (self.factory)(
                model.clone(),
                &directory.to_string_lossy(),
                compress,
                &context,
            )?;
            self.review.bind(text.into(), session);
            let view = MentorView::new(
                text,
                model.model_label.clone(),
                Some(self.shell.clone()),
                self.controls.clone(),
            );
            *self.view.lock() = Some(view);
            *self.identity.lock() = Some((session_id, model));
        } else {
            let task = self.review.append_message(text);
            if let Some(view) = self.view.lock().as_ref() {
                view.set_task(task);
            }
        }
        Ok(())
    }
    pub async fn after_turn(
        &self,
        state: Arc<SlashState>,
        services: &MessengerServices,
        ui: Arc<dyn CommandUi>,
        controller: Arc<InterruptController>,
    ) -> Result<(), String> {
        let Some(session) = state.run.session() else {
            return Ok(());
        };
        let view = self.view.lock().clone();
        let buffer = {
            let view = view.clone();
            move || {
                view.as_ref().map(|view| {
                    Arc::new(ReviewBufferAdapter(view.begin_review())) as Arc<dyn MentorBuffer>
                })
            }
        };
        let verdict = move |result: &str| {
            if let Some(view) = &view {
                match result {
                    "cancelled" => view.set_error("Mentor review cancelled"),
                    "error" => view.set_error("Mentor review failed"),
                    _ => view.set_verdict(result),
                }
            }
        };
        let waits = || state.run.context().lock().waiting_for_background;
        let activity = |status: &str| {
            set_activity_status(
                state.run.as_ref(),
                status,
                services.settings.as_ref(),
                services.diagnostics.as_ref(),
            )
        };
        let continue_work = {
            let settings = services.settings.clone();
            let sessions = services.sessions.clone();
            let diagnostics = services.diagnostics.clone();
            let state = state.clone();
            let review = self.review.clone();
            let bridge = super::command_dispatch::current_telegram().map(|(front, _)| front);
            move |evaluation: MentorEvaluation| -> BoxFuture<'static, Result<bool, String>> {
                let (state, settings, sessions, diagnostics, controller, bridge) = (
                    state.clone(),
                    settings.clone(),
                    sessions.clone(),
                    diagnostics.clone(),
                    controller.clone(),
                    bridge.clone(),
                );
                let (task, model) = review.feedback_context();
                Box::pin(async move {
                    let notice = mentor_feedback(&task, &evaluation.report)?;
                    let session = state
                        .run
                        .session()
                        .ok_or("Terminal run has no active session")?;
                    session.lock().add_runtime_event(&notice, &model)?;
                    let presenter = Arc::new(TerminalPresentation::new(
                        session.clone(),
                        state.run.context(),
                        settings.clone(),
                        state.updates.clone(),
                        diagnostics,
                    ));
                    presenter.bind_processes(&state.processes);
                    let mut sinks: Vec<Arc<dyn EventSink>> = vec![presenter.clone()];
                    if let Some(frontend) =
                        bridge.as_ref().filter(|front| front.bridge.is_running())
                    {
                        frontend.bridge.begin_turn()?;
                        sinks.push(frontend.presenter.clone());
                    }
                    let file_delivery = bridge
                        .as_ref()
                        .map(|front| Arc::new(front.bridge.clone()) as Arc<dyn FileDeliveryPort>);
                    let run = state.run.execute(AgentRunRequest {
                        request: UserRequest {
                            text: notice,
                            images: Vec::new(),
                        },
                        is_continuation: true,
                        response_format_hint: super::agent_presentation::response_format_hint(
                            settings.as_ref(),
                        ),
                        user_initiated: false,
                        event_sink: Some(Arc::new(CompositeEventSink::new(sinks))),
                        file_delivery,
                        ..Default::default()
                    });
                    let outcome = run_with_interrupt(
                        async { run.await.map_err(|error| error.to_string()) },
                        session,
                        Some(state.run.context()),
                        sessions,
                        controller.as_ref(),
                        None,
                    )
                    .await;
                    presenter.clear_live();
                    if let Some(frontend) =
                        bridge.as_ref().filter(|front| front.bridge.is_running())
                    {
                        let waiting = state.run.context().lock().waiting_for_background;
                        frontend.bridge.end_turn(waiting).await;
                    }
                    let (result, _, cancelled) = outcome?;
                    if let Some(result) =
                        result.filter(|r| !r.text.is_empty() && !presenter.has_printed_response())
                    {
                        let _ = state.updates.send(ShellUpdate::Reply(result.text));
                    }
                    Ok(!cancelled)
                })
            }
        };
        self.review
            .evaluate_completed_mentor(
                &session,
                services.settings.as_ref(),
                services.diagnostics.as_ref(),
                ui.as_ref(),
                &waits,
                &buffer,
                &activity,
                &verdict,
                &|| {},
                &continue_work,
            )
            .await
    }
}

pub fn view_control_factory(
    cancellation: Arc<dyn crate::core::ports::cancellation::CancellationSourceFactory>,
) -> ControlFactory {
    Arc::new(move || Arc::new(SubagentControl::new(cancellation.as_ref(), None)))
}
