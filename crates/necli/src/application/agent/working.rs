use super::{
    context::{AgentContext, SharedContext},
    turn::mark_background_wait,
};
use crate::core::{
    model_mapper::truthy,
    models::{
        agent_events::RoundProgressEvent, agent_exceptions::TurnStateError, tools::ToolResult,
    },
};

fn publish(ctx: &SharedContext, event: RoundProgressEvent) {
    let sink = ctx.lock().event_handler.clone();
    sink.emit(&event.into());
}
pub fn begin_working_round(ctx: &SharedContext, model: &str, message_num: i64) {
    publish(
        ctx,
        RoundProgressEvent {
            kind: "start".into(),
            model: model.into(),
            index: message_num,
            ..Default::default()
        },
    )
}
pub fn continue_working_round(ctx: &SharedContext, model: &str, message_num: i64) {
    publish(
        ctx,
        RoundProgressEvent {
            kind: "continue".into(),
            model: model.into(),
            index: message_num,
            ..Default::default()
        },
    )
}
pub fn background_work_pending(ctx: &AgentContext) -> bool {
    ctx.has_running_subagents() || ctx.background_manager.as_ref().is_some_and(|m| m.running())
}
pub fn begin_background_wait(ctx: &SharedContext, text: &str) -> Result<(), TurnStateError> {
    mark_background_wait()?;
    ctx.lock().waiting_for_background = true;
    publish(
        ctx,
        RoundProgressEvent {
            kind: "waiting".into(),
            text: text.into(),
            ..Default::default()
        },
    );
    Ok(())
}
pub fn wait_for_background(
    ctx: &SharedContext,
    results: &[ToolResult],
) -> Result<bool, TurnStateError> {
    if !results
        .iter()
        .any(|r| r.status == "ok" && r.data.get("wait_for_background").is_some_and(truthy))
    {
        return Ok(false);
    }
    begin_background_wait(ctx, "")?;
    Ok(true)
}
pub fn finish_working_round(ctx: Option<&SharedContext>, force: bool, outcome: Option<&str>) {
    let Some(ctx) = ctx else { return };
    let running = !force
        && ctx
            .lock()
            .background_manager
            .as_ref()
            .is_some_and(|m| m.running());
    ctx.lock().waiting_for_background = running;
    publish(
        ctx,
        RoundProgressEvent {
            kind: if running { "waiting" } else { "finish" }.into(),
            outcome: outcome.map(str::to_owned),
            ..Default::default()
        },
    )
}
