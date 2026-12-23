use super::{
    config::ApiConfiguration,
    custom::{create_custom_provider, CustomHttpProvider},
};
use crate::core::models::{primitives::JsonMap, provider_definitions::ApiProviderDefinition};
use std::sync::Arc;

pub fn create_openai_provider(
    definition: &ApiProviderDefinition,
    model_id: &str,
    configuration: Arc<ApiConfiguration>,
    kwargs: &JsonMap,
) -> Result<CustomHttpProvider, String> {
    if configuration.get_api_key(&definition.id).is_empty() && definition.requires_auth {
        return Err(format!(
            "ValueError: API key not set for provider '{}'. Use /api → provider → Set key.",
            definition.id
        ));
    }
    let provider = create_custom_provider(definition, model_id, configuration, kwargs)?;
    log::debug!(
        "Created OpenAI-compatible provider: {} / {model_id}",
        definition.name
    );
    Ok(provider)
}
