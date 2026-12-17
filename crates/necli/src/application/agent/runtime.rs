use super::telemetry::RunTelemetry;
use crate::core::ports::{
    background::BackgroundManager,
    decisions::DecisionService,
    diagnostics::DiagnosticSink,
    events::EventSink,
    model::ModelGateway,
    tools::{ToolCatalog, ToolExecutor},
};
use futures::{
    future::{BoxFuture, Shared},
    FutureExt,
};
use std::sync::{Arc, OnceLock};

pub struct AgentRuntime {
    pub model_gateway: Arc<dyn ModelGateway>,
    pub background: Arc<dyn BackgroundManager>,
    pub event_sink: Arc<dyn EventSink>,
    pub tool_catalog: Arc<dyn ToolCatalog>,
    pub tool_executor: Arc<dyn ToolExecutor>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub telemetry: RunTelemetry,
    pub decisions: Arc<dyn DecisionService>,
    closing: OnceLock<Shared<BoxFuture<'static, ()>>>,
}
impl AgentRuntime {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        model_gateway: Arc<dyn ModelGateway>,
        background: Arc<dyn BackgroundManager>,
        event_sink: Arc<dyn EventSink>,
        tool_catalog: Arc<dyn ToolCatalog>,
        tool_executor: Arc<dyn ToolExecutor>,
        diagnostics: Arc<dyn DiagnosticSink>,
        telemetry: RunTelemetry,
        decisions: Arc<dyn DecisionService>,
    ) -> Self {
        Self {
            model_gateway,
            background,
            event_sink,
            tool_catalog,
            tool_executor,
            diagnostics,
            telemetry,
            decisions,
            closing: OnceLock::new(),
        }
    }
    pub async fn close(&self) {
        // Share the actual operation, not a "started" flag. A second waiter
        // must not return before the gateway has drained, and can finish the
        // same future if the first waiter was cancelled.
        self.closing
            .get_or_init(|| {
                let background = self.background.clone();
                let gateway = self.model_gateway.clone();
                async move {
                    background.close();
                    gateway.close().await;
                }
                .boxed()
                .shared()
            })
            .clone()
            .await
    }
}
