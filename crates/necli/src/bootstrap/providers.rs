use crate::{
    application::providers::service::ProviderService,
    core::ports::settings::SettingsPort,
    infrastructure::providers::{
        config::ApiConfiguration,
        model_discovery::ModelDiscoveryService,
        provider_admin::ProviderAdminAdapter,
        provider_plugins::ProviderPluginRegistry,
        registry::{build_builtin_plugins, ProviderRegistry},
    },
};
use std::{path::PathBuf, sync::Arc};

/// Own the provider service and shared plugin and provider registries.
#[derive(Clone)]
pub struct ProviderServices {
    pub providers: Arc<ProviderService>,
    pub registry: Arc<ProviderRegistry>,
    pub plugins: Arc<ProviderPluginRegistry>,
    pub admin: Arc<ProviderAdminAdapter>,
}

pub fn create_provider_services(
    configuration: Arc<ApiConfiguration>,
    settings: Arc<dyn SettingsPort>,
    definitions_directory: impl Into<PathBuf>,
) -> ProviderServices {
    let plugins = Arc::new(ProviderPluginRegistry::new(vec![]));
    let registry = Arc::new(ProviderRegistry::new(
        configuration.clone(),
        plugins.clone(),
        settings,
        definitions_directory,
    ));
    let routes = Arc::downgrade(&registry);
    let decisions = Arc::downgrade(&registry);
    for plugin in build_builtin_plugins(
        configuration.clone(),
        Arc::new(move |id, model, options| {
            routes
                .upgrade()
                .ok_or("Provider registry has closed")?
                .resolve_child_provider(id, model, options)
        }),
        Arc::new(move |options| {
            decisions
                .upgrade()
                .ok_or("Provider registry has closed")?
                .resolve_router_decision(options)
        }),
    ) {
        plugins.register(plugin);
    }
    let discovery = Arc::new(ModelDiscoveryService::new(
        configuration.clone(),
        registry.clone(),
        plugins.clone(),
    ));
    let admin = Arc::new(ProviderAdminAdapter::new(
        configuration,
        registry.clone(),
        plugins.clone(),
        discovery,
    ));
    let providers = Arc::new(ProviderService::new(admin.clone()));
    ProviderServices {
        providers,
        registry,
        plugins,
        admin,
    }
}
