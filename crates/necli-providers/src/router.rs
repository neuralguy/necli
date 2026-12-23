use super::{
    base::array,
    config::{ApiConfiguration, DEFAULT_ROUND_DELAY_SECONDS},
    model_gateway::ProviderFactory,
    router_provider::{DecisionResolver, RouterProvider},
};
use crate::core::models::{primitives::JsonMap, provider_definitions::ApiProviderDefinition};
use std::sync::Arc;
pub fn create_router_provider(
    definition: &ApiProviderDefinition,
    model_id: &str,
    route_resolver: ProviderFactory,
    decision_resolver: DecisionResolver,
    configuration: Arc<ApiConfiguration>,
    kwargs: &JsonMap,
) -> Result<RouterProvider, String> {
    let router = configuration
        .get_router(model_id)
        .filter(|r| !array(&r["routes"]).is_empty())
        .ok_or_else(|| format!("Router '{model_id}' is not configured"))?;
    let mut provider =
        RouterProvider::new(model_id, array(&router["routes"]).to_vec(), route_resolver);
    provider.timeout_seconds = router["timeout_seconds"].as_f64();
    provider.mode = router["mode"].as_str().unwrap_or_default().into();
    provider.rounds = router["rounds"].as_u64().unwrap_or(1) as usize;
    provider.round_delay_seconds = router["round_delay_seconds"]
        .as_f64()
        .unwrap_or(DEFAULT_ROUND_DELAY_SECONDS);
    provider.decision_route = router
        .get("decision_route")
        .filter(|v| !v.is_null())
        .cloned();
    provider.routing_hint = router["routing_hint"].as_str().unwrap_or_default().into();
    provider.decision_resolver = Some(decision_resolver);
    provider.provider_kwargs = kwargs.clone();
    provider._proxy = definition.proxy.clone();
    Ok(provider)
}
