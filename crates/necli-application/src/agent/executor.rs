use super::{context::SharedContext, loop_kernel::LoopResult, turn::mark_tool_execution};
use crate::core::{
    model_mapper::truthy,
    models::{
        agent_events::{ToolBatchFinished, ToolBatchStarted, ToolCheckpoint},
        mode::AgentMode,
        tools::{ToolCall, ToolResult},
    },
    ports::events::EventSink,
};
use futures::future::BoxFuture;
use std::{
    collections::{HashMap, HashSet},
    path::Path,
    sync::Arc,
};

struct FinishBatch(Arc<dyn EventSink>);
impl Drop for FinishBatch {
    fn drop(&mut self) {
        self.0.emit(&ToolBatchFinished {}.into())
    }
}
pub fn execute_and_show_async(
    calls: Vec<ToolCall>,
    event_handler: Arc<dyn EventSink>,
    context: SharedContext,
) -> BoxFuture<'static, LoopResult<Vec<ToolResult>>> {
    Box::pin(async move {
        let mut results: Vec<ToolResult> = vec![];
        let (mode, catalog) = {
            let ctx = context.lock();
            (
                ctx.mode.parse::<AgentMode>()?,
                ctx.tool_catalog
                    .clone()
                    .ok_or("Tool catalog not configured")?,
            )
        };
        let descriptors: HashMap<_, _> = calls
            .iter()
            .map(|c| (c.tool_name.clone(), catalog.get(&c.tool_name)))
            .collect();
        let delegations: HashSet<_> = descriptors
            .iter()
            .filter(|(_, d)| {
                d.as_ref()
                    .is_some_and(|d| d.policy.delegation && d.policy.allowed_modes.contains(&mode))
            })
            .map(|(name, _)| name)
            .collect();
        event_handler.emit(
            &ToolBatchStarted {
                calls: calls.clone(),
            }
            .into(),
        );
        let _finish = FinishBatch(event_handler.clone());
        for call in calls {
            let descriptor = descriptors[&call.tool_name].as_ref();
            let inspecting_background = descriptor.is_some_and(|d| d.policy.background_inspection);
            if (!delegations.is_empty() && !delegations.contains(&call.tool_name))
                || (context.lock().has_running_subagents()
                    && !inspecting_background
                    && call.tool_name != "finish")
                || results.iter().any(|r| {
                    r.status == "ok" && r.data.get("wait_for_background").is_some_and(truthy)
                })
            {
                results.push(ToolResult{name:call.tool_name,status:"error".into(),exit_code:1,command:call.command,source_call_id:call.id,output:"Discarded because this response delegates to subagents or a delegated run is active".into(),..Default::default()});
                continue;
            }
            mark_tool_execution()?;
            event_handler.emit(
                &ToolCheckpoint {
                    call: call.clone(),
                    result: None,
                }
                .into(),
            );
            let (executor, dir) = {
                let ctx = context.lock();
                (
                    ctx.tool_executor
                        .clone()
                        .ok_or("Tool executor not configured")?,
                    ctx.working_dir.clone(),
                )
            };
            let mut result = executor.try_execute(call.clone(), Path::new(&dir)).await?;
            result.source_call_id = call.id.clone();
            event_handler.emit(
                &ToolCheckpoint {
                    call,
                    result: Some(result.clone()),
                }
                .into(),
            );
            let stats = {
                let mut ctx = context.lock();
                let file_state = ctx.file_state.clone();
                let working_dir = ctx.working_dir.clone();
                ctx.step_tracker
                    .try_record(&result, &working_dir, file_state.as_deref())?;
                ctx._turn_stats.clone()
            };
            let elapsed = result.elapsed;
            results.push(result);
            if let Some(stats) =
                stats.filter(|_| descriptor.is_none_or(|d| d.category != "control"))
            {
                stats.lock().add_tool_call(elapsed)
            }
        }
        Ok(results)
    })
}
