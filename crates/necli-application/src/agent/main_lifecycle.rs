use super::{
    context::SharedContext,
    engine::{AgentEngineServices, Preparation, PreparedAgentTurn},
    loop_kernel::{LoopOutcome, LoopResult, RunBudget, ToolCatalogView},
    main_policies::{Continuation, ContinuationFactory, ExecuteBatch, ModelDelivery},
    messages::build_first_message,
    requests::AgentRunRequest,
    turn::mark_background_wait,
    working::{begin_working_round, continue_working_round, finish_working_round},
};
use crate::{
    application::{
        frontend::contracts::WorkingRoundCallback,
        prompts::{context::format_conversation_context, runtime_events::format_runtime_event},
        sessions::service::{SessionService, SharedSession},
    },
    core::{
        models::{
            agent::{TurnResult, TurnState},
            agent_events::{PlanUpdated, RoundProgressEvent},
            messages::ModelMessage,
            request::{ImageInput, ModelRequest},
        },
        ports::{background::BackgroundManager, hooks::HookPort, model::ModelConversation},
    },
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use serde_json::json;
use std::sync::Arc;

pub fn start_working_round(
    ctx: &SharedContext,
    model: &str,
    background_resume: bool,
) -> LoopResult<()> {
    if background_resume {
        mark_background_wait()?;
        continue_working_round(ctx, model, 1)
    } else {
        begin_working_round(ctx, model, 1)
    }
    Ok(())
}
pub type PromptHooks =
    Arc<dyn Fn(&str, &SharedContext, &dyn HookPort) -> Result<String, String> + Send + Sync>;
pub struct MainLifecycle {
    pub context: SharedContext,
    pub conversation: Arc<dyn ModelConversation>,
    pub model: String,
    pub session: Option<SharedSession>,
    pub delivery: Arc<dyn ModelDelivery>,
    pub continuation: ContinuationFactory,
    pub prompt_hooks: PromptHooks,
    pub execute_batch: ExecuteBatch,
    pub hooks: Arc<dyn HookPort>,
    pub background: Arc<dyn BackgroundManager>,
    pub working_round: Option<WorkingRoundCallback>,
    pub services: Mutex<Option<Arc<dyn Continuation>>>,
    pub session_service: Option<SessionService>,
}
impl AgentEngineServices for MainLifecycle {
    fn prepare<'a>(
        &'a self,
        request: &'a AgentRunRequest,
    ) -> BoxFuture<'a, LoopResult<Preparation>> {
        Box::pin(async move {
            let ctx = &self.context;
            if request.background_resume && ctx.lock().has_running_subagents() {
                mark_background_wait()?;
                let sink = {
                    let mut ctx = ctx.lock();
                    ctx.waiting_for_background = true;
                    ctx.event_handler.clone()
                };
                sink.emit(
                    &RoundProgressEvent {
                        kind: "waiting".into(),
                        ..Default::default()
                    }
                    .into(),
                );
                return Ok(Preparation::Finished(TurnResult {
                    state: TurnState::WAITING_BACKGROUND,
                    ..Default::default()
                }));
            }
            {
                let mut ctx = ctx.lock();
                ctx.conversation = Some(self.conversation.clone());
                ctx.background_manager = Some(self.background.clone());
                ctx.waiting_for_background = false;
                if let Some(session) = &self.session {
                    let session = session.lock();
                    let location = self
                        .session_service
                        .as_ref()
                        .ok_or("Session service not configured")?
                        .location(&session, true)?;
                    if !ctx.session_id.is_empty() && ctx.session_id != session.id {
                        if let Some(service) = &ctx.plan_service {
                            service.lock().relocate(&location)
                        }
                    }
                    ctx.plan_dir = location.to_string_lossy().into_owned();
                    ctx.session_id = session.id.clone();
                }
                ctx.reset_interrupt();
            }
            let user = &request.request.text;
            let mut events = request.runtime_events.clone();
            if !request.background_resume {
                let extra = match (self.prompt_hooks)(user, ctx, self.hooks.as_ref()) {
                    Ok(extra) => extra,
                    Err(reason) => {
                        let mut result = TurnResult {
                            state: TurnState::COMPLETED,
                            ..Default::default()
                        };
                        if self.session.is_none() {
                            result.state = TurnState::FAILED;
                            result.text = reason;
                        }
                        return Ok(Preparation::Finished(result));
                    }
                };
                if !extra.is_empty() {
                    events.push(format_runtime_event("user_prompt_hook", &extra)?)
                }
            }
            if ctx.lock().has_running_subagents() {
                events.push(format_runtime_event(
                    "subagents_working",
                    concat!(
                        "Delegated work is still running. Respond to the user's new message ",
                        "without duplicating their work. Prefer one direct answer. The tasks tool ",
                        "can inspect progress. After answering, wait for their results"
                    ),
                )?)
            }
            let service = {
                let ctx = ctx.lock();
                ctx.plan_service.clone().filter(|_| ctx.plan().is_none())
            };
            if let Some(service) = service {
                let plan = service.lock().load()?;
                if let Some(plan) = plan.filter(|p| !p.is_complete()) {
                    ctx.lock().set_plan(Some(plan.clone()))?;
                    let sink = ctx.lock().event_handler.clone();
                    sink.emit(
                        &PlanUpdated {
                            plan,
                            ..Default::default()
                        }
                        .into(),
                    );
                }
            }
            if let Some(history) = request.history.as_ref().filter(|h| !h.is_empty()) {
                events.push(format_conversation_context(&json!(history))?)
            }
            let mut message = if request.is_continuation {
                user.clone()
            } else {
                let dir = if let Some(session) = &self.session {
                    Some(
                        self.session_service
                            .as_ref()
                            .ok_or("Session service not configured")?
                            .location(&session.lock(), false)?
                            .to_string_lossy()
                            .into_owned(),
                    )
                } else {
                    None
                };
                build_first_message(user, None, dir.as_deref(), ctx, format_conversation_context)
                    .await?
            };
            if request.user_initiated && !request.background_resume {
                let interruptions = self.background.consume_interruptions();
                if !interruptions.is_empty() {
                    let notice = interruptions.join("\n\n");
                    message = format!("{notice}\n\n{message}");
                    if let Some(session) = &self.session {
                        session.lock().add_runtime_event(
                            &format_runtime_event("tasks_interrupted", &notice)?,
                            &self.model,
                        )?;
                    }
                }
            }
            if !request.is_continuation && !request.background_resume {
                if let Some(skills) = &ctx.lock().skills {
                    events.extend(skills.consume_messages())
                }
            }
            if let Some(session) = &self.session {
                for event in &events {
                    session.lock().add_runtime_event(event, &self.model)?;
                }
            }
            if let Some(round) = &self.working_round {
                round(ctx, &self.model, request.background_resume)?
            }
            events.push(message);
            let canonical_request = {
                let ctx = ctx.lock();
                ModelRequest {
                    messages: events
                        .into_iter()
                        .map(|message| ModelMessage {
                            role: "user".into(),
                            content: message.into(),
                            ..Default::default()
                        })
                        .collect(),
                    system_prompt: String::new(),
                    images: request
                        .request
                        .images
                        .iter()
                        .map(|path| ImageInput {
                            path: path.to_string_lossy().into_owned(),
                        })
                        .collect(),
                    background_notifications: request
                        .background_notifications
                        .iter()
                        .flatten()
                        .map(|n| json!(n))
                        .collect(),
                    result_cache: ctx.result_cache.clone(),
                    routing_state: Some(ctx.routing_state.clone()),
                    ..Default::default()
                }
            };
            let adapter = self
                .delivery
                .create(
                    canonical_request,
                    request,
                    ctx.clone(),
                    self.conversation.clone(),
                    &self.model,
                    self.session.clone(),
                )
                .await?;
            let services = (self.continuation)(
                adapter,
                ctx.clone(),
                self.conversation.clone(),
                self.execute_batch.clone(),
                self.hooks.clone(),
                self.background.clone(),
            )?;
            *self.services.lock() = Some(services.clone());
            Ok(Preparation::Prepared(PreparedAgentTurn {
                profile: services.clone().profile(),
                catalog: ToolCatalogView {
                    get_schemas: Arc::new(move || services.get_schemas()),
                },
                budget: RunBudget {
                    max_iterations: None,
                },
            }))
        })
    }
    fn finish(&self, request: &AgentRunRequest, outcome: LoopOutcome) -> LoopResult<TurnResult> {
        let services = self
            .services
            .lock()
            .clone()
            .ok_or("Agent turn has not been prepared")?;
        let result = services.finish(request, outcome)?;
        let should_finish = {
            let c = self.context.lock();
            c.has_running_subagents() && !c.waiting_for_background
        };
        if should_finish {
            finish_working_round(Some(&self.context), false, None)
        }
        Ok(result)
    }
    fn cancel(&self) -> LoopResult<TurnResult> {
        let services = self
            .services
            .lock()
            .clone()
            .ok_or("Agent turn has not been prepared")?;
        services.cancel()
    }
}
