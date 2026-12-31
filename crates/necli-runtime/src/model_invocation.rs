use crate::{
    application::{
        conversation::{ApiSession, ImageReader, SharedApiSession},
        model_helpers::ModelHelperService,
        model_routes::ModelRouteResolver,
        prompts::helpers::{build_poke_prompt, build_recap_prompt, IMAGE_DESCRIPTION_PROMPT},
    },
    core::ports::{diagnostics::DiagnosticSink, model::ModelGateway},
};
use std::sync::Arc;

pub fn build_api_session(
    provider_id: &str,
    model_id: &str,
    gateway: Arc<dyn ModelGateway>,
    read_images: Option<ImageReader>,
) -> ApiSession {
    ApiSession::new(provider_id, model_id, gateway, read_images)
}

pub fn create_model_helpers(
    session: SharedApiSession,
    routes: Arc<ModelRouteResolver>,
    diagnostics: Arc<dyn DiagnosticSink>,
    read_images: ImageReader,
) -> ModelHelperService {
    ModelHelperService::new(
        session,
        routes,
        diagnostics,
        read_images,
        Arc::new(build_poke_prompt),
        Arc::new(build_recap_prompt),
        IMAGE_DESCRIPTION_PROMPT,
    )
}
