use super::{
    context::SharedContext,
    executor::execute_and_show_async,
    loop_kernel::{LoopError, LoopResult},
    native_tool_stream::{merge_argument_fragment, CallState, NativeCall, NativeToolStreamParser},
    sanitizer::sanitize_response,
    stream_execution::StreamExecutionState,
    streaming::{ResponseAssembler, StreamingToolPipeline},
};
use crate::{
    application::tools::tool_calls::{native_tool_calls_to_calls, tool_call_identity},
    core::{
        model_mapper::{json_dumps, value_text, truthy},
        models::{
            agent_events::{
                NativeToolProgress, RoundProgressEvent, StreamChunkReceived, StreamLifecycleEvent,
            },
            primitives::JsonMap,
            tools::ToolCall,
        },
        ports::events::EventSink,
    },
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::{BTreeSet, HashSet},
    sync::Arc,
    time::Instant,
};

#[derive(Debug, Clone, Copy)]
pub struct StreamEarlyAbort;
impl std::fmt::Display for StreamEarlyAbort {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("StreamEarlyAbort")
    }
}
impl std::error::Error for StreamEarlyAbort {}

#[derive(Default, Clone)]
pub struct NativeChunk {
    pub name: String,
    pub args: String,
}
pub struct StreamState {
    pub _assembler: ResponseAssembler,
    pub _tool_pipeline: StreamingToolPipeline<LoopResult<()>>,
    pub _reasoning_started_at: Option<Instant>,
    pub start_time: Instant,
    pub _first_chunk_time: Option<f64>,
    pub _ttfb: Option<f64>,
    pub execution: StreamExecutionState,
    pub _native_tool_chunks: IndexMap<i64, NativeChunk>,
    pub _native_tools_started: bool,
}
impl Default for StreamState {
    fn default() -> Self {
        Self {
            _assembler: ResponseAssembler::new(),
            _tool_pipeline: Default::default(),
            _reasoning_started_at: None,
            start_time: Instant::now(),
            _first_chunk_time: None,
            _ttfb: None,
            execution: Default::default(),
            _native_tool_chunks: IndexMap::new(),
            _native_tools_started: false,
        }
    }
}
#[derive(Clone)]
pub struct LiveStream {
    pub model: String,
    pub ctx: SharedContext,
    pub message_num: i64,
    pub state: Arc<Mutex<StreamState>>,
}
impl LiveStream {
    pub fn new(model: impl Into<String>, ctx: SharedContext, message_num: i64) -> Self {
        Self {
            model: model.into(),
            ctx,
            message_num,
            state: Arc::new(Mutex::new(StreamState::default())),
        }
    }
    fn sink(&self) -> Arc<dyn EventSink> {
        self.ctx.lock().event_handler.clone()
    }
    pub fn buffer(&self) -> String {
        self.state.lock()._assembler.text.clone()
    }
    pub fn set_buffer(&self, text: &str) {
        self.state.lock()._assembler.text = text.into()
    }
    pub fn reasoning_buffer(&self) -> String {
        self.state.lock()._assembler.reasoning.clone()
    }
    pub fn set_reasoning_buffer(&self, text: &str) {
        self.state.lock()._assembler.reasoning = text.into()
    }
    pub fn execution_state(&self) -> StreamExecutionState {
        self.state.lock().execution.clone()
    }
    pub fn start(&self) {
        let diagnostics = {
            let mut ctx = self.ctx.lock();
            ctx.step_tracker.reset();
            ctx.diagnostics.clone()
        };
        {
            let mut state = self.state.lock();
            *state = StreamState::default();
            state._assembler.native_parser = NativeToolStreamParser::new(diagnostics);
        }
        self.sink().emit(
            &RoundProgressEvent {
                kind: "continue".into(),
                model: self.model.clone(),
                index: self.message_num,
                ..Default::default()
            }
            .into(),
        );
        self.lifecycle("started", "", "", true, false);
    }
    fn lifecycle(
        &self,
        kind: &str,
        text: &str,
        reasoning: &str,
        show_final: bool,
        cancelled: bool,
    ) {
        self.sink().emit(
            &StreamLifecycleEvent {
                kind: kind.into(),
                model: self.model.clone(),
                index: self.message_num,
                text: text.into(),
                reasoning: reasoning.into(),
                show_final,
                cancelled,
            }
            .into(),
        );
    }
    pub fn on_reasoning_update(&self, text: &str) {
        {
            let mut state = self.state.lock();
            if state._assembler.reasoning == text {
                return;
            }
            if state._reasoning_started_at.is_none() && !text.trim().is_empty() {
                state._reasoning_started_at = Some(Instant::now())
            }
            state._assembler.reasoning = text.into();
        }
        self._update_working_round(text);
        self.sink().emit(
            &StreamChunkReceived {
                text: text.into(),
                kind: "reasoning".into(),
                ..Default::default()
            }
            .into(),
        )
    }
    pub fn _freeze_reasoning_before_native_tools(&self) {
        {
            let mut state = self.state.lock();
            if state._native_tools_started {
                return;
            }
            state._native_tools_started = true
        }
        self.lifecycle("native_tools", "", &self.reasoning_buffer(), true, false)
    }
    pub fn _refresh_after_native_tool(&self, index: i64) {
        {
            let mut state = self.state.lock();
            state._tool_pipeline.executed_indexes.insert(index);
            state._native_tool_chunks.shift_remove(&index);
        }
        self.sink().emit(
            &NativeToolProgress {
                index,
                finished: true,
                ..Default::default()
            }
            .into(),
        );
    }
    pub fn _schedule_native_call(&self, call: NativeCall) {
        let (catalog, diagnostics) = {
            let ctx = self.ctx.lock();
            (ctx.tool_catalog.clone(), ctx.diagnostics.clone())
        };
        if catalog
            .and_then(|c| c.get(&call.name))
            .is_some_and(|d| d.policy.stream_phase == "after_stream")
        {
            return;
        }
        if self
            .state
            .lock()
            ._tool_pipeline
            .scheduled_indexes
            .contains(&call.index)
            || call.parsed_args().is_none()
        {
            return;
        }
        let (index, name, stream) = (call.index, call.name.clone(), self.clone());
        let task = self.state.lock()._tool_pipeline.schedule(
            async move { stream._exec_sealed_call(call).await },
            index,
            &name,
            false,
        );
        if task.is_none() {
            if let Some(d) = diagnostics {
                d.record(
                    "DEBUG",
                    "stream.schedule.skipped",
                    "Native stream execution was not scheduled",
                    &JsonMap::new(),
                )
            }
        }
    }
    pub fn on_native_tool_update(&self, chunks: &[JsonMap]) {
        let (catalog, diagnostics) = {
            let ctx = self.ctx.lock();
            (ctx.tool_catalog.clone(), ctx.diagnostics.clone())
        };
        if chunks.iter().any(|c| c.get("reset").is_some_and(truthy)) {
            let indexes = {
                let mut state = self.state.lock();
                state._assembler.native_parser = NativeToolStreamParser::new(diagnostics);
                std::mem::take(&mut state._native_tool_chunks)
            };
            for index in indexes.into_keys() {
                self.sink().emit(
                    &NativeToolProgress {
                        index,
                        finished: true,
                        ..Default::default()
                    }
                    .into(),
                );
            }
            if chunks
                .iter()
                .any(|c| c.get("name").is_some_and(|v| v == "finish"))
            {
                self.lifecycle("preview_reset", "", "", true, false)
            }
        }
        let mut real = false;
        let mut updated = BTreeSet::new();
        let index = |c: &JsonMap| {
            c.get("index")
                .and_then(|v| v.as_i64().or_else(|| v.as_bool().map(i64::from)))
                .unwrap_or(0)
        };
        {
            let mut state = self.state.lock();
            for chunk in chunks {
                let i = index(chunk);
                if state._tool_pipeline.executed_indexes.contains(&i) {
                    continue;
                }
                let current = state._native_tool_chunks.entry(i).or_default();
                updated.insert(i);
                if let Some(name) = chunk
                    .get("name")
                    .filter(|v| truthy(v) && current.name.is_empty())
                {
                    current.name = value_text(name)
                }
                match chunk.get("args") {
                    Some(Value::String(args)) if !args.is_empty() => {
                        current.args = merge_argument_fragment(&current.args, args)
                    }
                    Some(args @ Value::Object(_)) => {
                        current.args =
                            merge_argument_fragment(&current.args, &json_dumps(args, false))
                    }
                    _ => {}
                }
                real |= !current.name.is_empty();
            }
        }
        if real {
            self._freeze_reasoning_before_native_tools()
        }
        for i in updated {
            let Some(current) = self.state.lock()._native_tool_chunks.get(&i).cloned() else {
                continue;
            };
            if catalog
                .as_ref()
                .and_then(|c| c.get(&current.name))
                .is_some_and(|d| d.category == "control")
            {
                continue;
            }
            self.sink().emit(
                &NativeToolProgress {
                    index: i,
                    name: current.name.clone(),
                    arguments: current.args.clone(),
                    ..Default::default()
                }
                .into(),
            );
            self.sink().emit(
                &RoundProgressEvent {
                    kind: "stream".into(),
                    index: i + 1,
                    call: current.name,
                    detail: current.args,
                    ..Default::default()
                }
                .into(),
            );
        }
        let confirmed: HashSet<_> = chunks
            .iter()
            .filter(|c| c.get("confirmed").is_some_and(truthy))
            .map(index)
            .collect();
        let (preview, calls) = {
            let mut state = self.state.lock();
            let parser = &mut state._assembler.native_parser;
            parser.feed(chunks);
            let preview = parser
                .calls_mut()
                .find(|call| call.name == "finish")
                .map(|call| call.preview_text());
            let calls = parser
                .calls()
                .into_iter()
                .filter(|c| confirmed.contains(&c.index))
                .cloned()
                .collect::<Vec<_>>();
            (preview, calls)
        };
        if let Some(text) = preview.filter(|t| !t.is_empty()) {
            self._init_first_chunk();
            self.sink().emit(
                &StreamChunkReceived {
                    text,
                    kind: "finish".into(),
                    ..Default::default()
                }
                .into(),
            );
        }
        for call in calls {
            self._schedule_native_call(call)
        }
    }
    pub async fn _execute_native_calls(
        &self,
        pending: Vec<(NativeCall, ToolCall)>,
    ) -> LoopResult<()> {
        if pending.is_empty() {
            return Ok(());
        }
        let (native, calls): (Vec<_>, Vec<_>) = pending.into_iter().unzip();
        let keys = calls.iter().map(tool_call_identity).collect::<Vec<_>>();
        let results = execute_and_show_async(calls.clone(), self.sink(), self.ctx.clone()).await?;
        let fatal = results.iter().any(|r| r.fatal);
        {
            let mut state = self.state.lock();
            state.execution.inline_results.extend(results);
            state.execution.inline_calls.extend(calls);
            state.execution.inline_call_keys.extend(keys);
            for call in native {
                if let Some(c) = state
                    ._assembler
                    .native_parser
                    .call_mut(call.index)
                    .filter(|c| c.id == call.id)
                {
                    c.state = CallState::EXECUTED;
                }
            }
        }
        if fatal {
            self.ctx.lock().interrupted = true
        }
        Ok(())
    }
    pub async fn _exec_sealed_call(&self, call: NativeCall) -> LoopResult<()> {
        let Some(args) = call.parsed_args() else {
            return Ok(());
        };
        let native = json!({"name":call.name,"args":args,"id":call.id})
            .as_object()
            .unwrap()
            .clone();
        let Some(tool_call) = native_tool_calls_to_calls(&[native])?.into_iter().next() else {
            return Ok(());
        };
        let index = call.index;
        let lock = self
            .state
            .lock()
            ._tool_pipeline
            .execution_lock
            .get_or_insert_with(Default::default)
            .clone();
        {
            let _guard = lock.lock().await;
            self._freeze_reasoning_before_native_tools();
            tokio::task::yield_now().await;
            self._execute_native_calls(vec![(call, tool_call)]).await?;
        }
        self._refresh_after_native_tool(index);
        Ok(())
    }
    pub async fn drain_pending_executions(&self) -> LoopResult<()> {
        let tasks = {
            let mut s = self.state.lock();
            s._assembler.native_parser.finish();
            std::mem::take(&mut s._tool_pipeline.pending_tasks)
        };
        struct Cancellation(Vec<tokio::task::AbortHandle>);
        impl Drop for Cancellation {
            fn drop(&mut self) {
                for handle in &self.0 {
                    if !handle.is_finished() {
                        handle.abort()
                    }
                }
            }
        }
        let _cancel = Cancellation(tasks.iter().map(|t| t.cancel.clone()).collect());
        let completed = futures::future::join_all(tasks.into_iter().map(|task| task.task)).await;
        for result in completed {
            result.map_err(|e| {
                if e.is_cancelled() {
                    LoopError::Cancelled
                } else {
                    LoopError::Failed(e.to_string())
                }
            })??;
        }
        Ok(())
    }
    pub async fn cancel_and_drain_pending_executions(&self) {
        let tasks = std::mem::take(&mut self.state.lock()._tool_pipeline.pending_tasks);
        for task in &tasks {
            if !task.task.is_finished() {
                task.cancel.abort()
            }
        }
        futures::future::join_all(tasks.into_iter().map(|t| t.task)).await;
    }
    pub fn cancel_pending_executions(&self) {
        self.state.lock()._tool_pipeline.cancel()
    }
    pub async fn on_text_update(&self, text: &str) {
        self._init_first_chunk();
        self.set_buffer(text);
        self._update_working_round(text);
        self._emit_stream_chunk(text)
    }
    pub async fn on_text_complete(&self, text: &str) {
        if text != self.buffer() {
            self.on_text_update(text).await
        }
    }
    pub fn _init_first_chunk(&self) {
        let ttfb = {
            let mut state = self.state.lock();
            if state._first_chunk_time.is_some() {
                return;
            }
            let t = state.start_time.elapsed().as_secs_f64();
            state._first_chunk_time = Some(t);
            state._ttfb = Some(t);
            t
        };
        let d = self.ctx.lock().diagnostics.clone();
        if let Some(d) = d {
            d.record(
                "INFO",
                "api.stream.first",
                "First response chunk",
                json!({"ttfb":ttfb}).as_object().unwrap(),
            )
        }
    }
    pub fn _update_working_round(&self, text: &str) {
        self.sink().emit(
            &RoundProgressEvent {
                kind: "stream".into(),
                text: text.into(),
                index: self.message_num,
                ..Default::default()
            }
            .into(),
        )
    }
    pub fn _emit_stream_chunk(&self, text: &str) {
        self.sink().emit(
            &StreamChunkReceived {
                text: text.into(),
                kind: "text".into(),
                ..Default::default()
            }
            .into(),
        )
    }
    pub fn stop(&self, show_final: bool, cancelled: bool) {
        let text = self.buffer();
        self.lifecycle(
            "finished",
            &text,
            &self.reasoning_buffer(),
            show_final,
            cancelled,
        );
        self.set_buffer(&sanitize_response(&text));
    }
}
impl From<StreamEarlyAbort> for LoopError {
    fn from(_: StreamEarlyAbort) -> Self {
        Self::StreamEarlyAbort
    }
}
