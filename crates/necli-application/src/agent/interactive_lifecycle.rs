use super::{
    context::SharedContext,
    lifecycle_operations::{
        emit_autoprune_statuses, prepare_interactive_system_prompt, refresh_agent_status,
        schedule_system_prompt_count,
    },
    loop_kernel::LoopResult,
    main_policies::{MainModelAdapter, ModelDelivery},
    requests::AgentRunRequest,
    stream_request::StreamRequestAdapter,
};
use crate::{
    application::{frontend::contracts::api_session, sessions::service::SharedSession},
    core::{models::request::ModelRequest, ports::model::ModelConversation},
};
use futures::future::BoxFuture;
use std::sync::Arc;

#[derive(Default)]
pub struct LiveDelivery;
impl ModelDelivery for LiveDelivery {
    fn create<'a>(
        &'a self,
        canonical_request: ModelRequest,
        request: &'a AgentRunRequest,
        context: SharedContext,
        conversation: Arc<dyn ModelConversation>,
        model: &'a str,
        session: Option<SharedSession>,
    ) -> BoxFuture<'a, LoopResult<Arc<dyn MainModelAdapter>>> {
        Box::pin(async move {
            let mut adapter = StreamRequestAdapter::new(
                canonical_request,
                conversation.clone(),
                model,
                context.clone(),
                session.clone(),
            );
            let ctx = context.clone();
            let hint = request.response_format_hint;
            adapter.on_prepare_request = Some(Arc::new(move || {
                let ctx = ctx.clone();
                Box::pin(async move {
                    let mut prompt = prepare_interactive_system_prompt(&ctx).await?;
                    if let Some(hint) = hint {
                        prompt.push_str("\n\n");
                        prompt.push_str(hint);
                    }
                    Ok(prompt)
                })
            }));
            let ctx = context.clone();
            let label = adapter.model.clone();
            adapter.on_system_prompt_count = Some(Arc::new(move |prompt| {
                schedule_system_prompt_count(Some(&ctx), session.as_ref(), prompt, &label.lock())
            }));
            let ctx = context.clone();
            adapter.on_autoprune = Some(Arc::new(move |result| {
                emit_autoprune_statuses(&ctx, result)
            }));
            adapter.on_status_refresh =
                Some(Arc::new(move || refresh_agent_status(Some(&context))));
            if api_session(conversation.as_ref()).is_ok() {
                adapter.live_model_label = Some(Arc::new(move || {
                    let selection = conversation.selection();
                    if selection.display_name.is_empty() {
                        selection.model_id
                    } else {
                        selection.display_name
                    }
                }));
            }
            Ok(Arc::new(adapter) as Arc<dyn MainModelAdapter>)
        })
    }
}
