use super::native_tool_stream::NativeToolStreamParser;
use super::{
    context::{get_current_context, use_agent_context_async},
    turn::{current_agent_turn, use_agent_turn},
};
use crate::application::workspace_context::{
    get_working_dir, sandbox_roots, use_sandbox_async, use_working_dir_async,
};
use std::{collections::HashSet, future::Future, sync::Arc};
use tokio::{
    sync::Mutex,
    task::{AbortHandle, JoinHandle},
};

#[derive(Default)]
pub struct ResponseAssembler {
    pub text: String,
    pub reasoning: String,
    pub native_parser: NativeToolStreamParser,
}
impl ResponseAssembler {
    pub fn new() -> Self {
        Self::default()
    }
}

pub struct ScheduledTool<T> {
    pub name: String,
    pub task: JoinHandle<T>,
    pub cancel: AbortHandle,
}

pub struct StreamingToolPipeline<T> {
    pub pending_tasks: Vec<ScheduledTool<T>>,
    pub scheduled_indexes: HashSet<i64>,
    pub executed_indexes: HashSet<i64>,
    pub execution_lock: Option<Arc<Mutex<()>>>,
}

impl<T> Default for StreamingToolPipeline<T> {
    fn default() -> Self {
        Self {
            pending_tasks: vec![],
            scheduled_indexes: HashSet::new(),
            executed_indexes: HashSet::new(),
            execution_lock: None,
        }
    }
}

impl<T: Send + 'static> StreamingToolPipeline<T> {
    pub fn schedule(
        &mut self,
        coroutine: impl Future<Output = T> + Send + 'static,
        index: i64,
        name: &str,
        is_final: bool,
    ) -> Option<AbortHandle> {
        if !self.scheduled_indexes.insert(index) {
            drop(coroutine);
            return None;
        }
        let prefix = if is_final { "spec-final" } else { "spec" };
        let inherited = use_sandbox_async(
            sandbox_roots(),
            use_working_dir_async(get_working_dir(), coroutine),
        );
        let ctx = get_current_context();
        let turn = current_agent_turn();
        let task = tokio::spawn(async move {
            let operation = async move {
                match ctx {
                    Some(ctx) => use_agent_context_async(ctx, inherited).await,
                    None => inherited.await,
                }
            };
            match turn {
                Some(turn) => use_agent_turn(&turn, operation).await,
                None => operation.await,
            }
        });
        let cancel = task.abort_handle();
        self.pending_tasks.push(ScheduledTool {
            name: format!("{prefix}-{index}-{name}"),
            task,
            cancel: cancel.clone(),
        });
        Some(cancel)
    }
    pub fn cancel(&mut self) {
        for pending in self.pending_tasks.drain(..) {
            if !pending.task.is_finished() {
                pending.cancel.abort();
            }
        }
    }
}
