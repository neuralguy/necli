use crate::{
    application::model_routes::ModelRouteResolver,
    core::ports::{providers::ProviderAdminPort, settings::SettingsPort},
};
use std::sync::Arc;

pub fn create_model_route_resolver(
    settings: Arc<dyn SettingsPort>,
    providers: Arc<dyn ProviderAdminPort>,
) -> ModelRouteResolver {
    ModelRouteResolver::new(settings, providers)
}
