use crate::core::{
    model_mapper::{value_text, truthy},
    ports::{providers::ProviderAdminPort, settings::SettingsPort},
};
use crate::{
    application::providers::service::ProviderService, core::models::providers::ProviderView,
};
use std::sync::Arc;
type Lookup = Arc<dyn Fn(&str) -> Option<ProviderView> + Send + Sync>;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ModelRoute {
    pub provider_id: String,
    pub model_id: String,
}
impl ModelRoute {
    pub fn new(provider_id: &str, model_id: &str) -> Self {
        Self {
            provider_id: provider_id.into(),
            model_id: model_id.into(),
        }
    }
}

#[derive(Clone)]
pub struct ModelRouteResolver {
    settings: Arc<dyn SettingsPort>,
    get_provider: Lookup,
}
impl ModelRouteResolver {
    pub fn new(settings: Arc<dyn SettingsPort>, providers: Arc<dyn ProviderAdminPort>) -> Self {
        Self {
            settings,
            get_provider: Arc::new(move |id| providers.get_provider(id)),
        }
    }
    /// Menus receive a read-only provider service rather than the admin backend.
    pub fn from_service(settings: Arc<dyn SettingsPort>, providers: Arc<ProviderService>) -> Self {
        Self {
            settings,
            get_provider: Arc::new(move |id| providers.get_provider(id)),
        }
    }
    pub fn configured_route(&self, kind: &str) -> Option<ModelRoute> {
        let read = |key| {
            let value = self.settings.get(&format!("{kind}_{key}"), "".into());
            if truthy(&value) {
                value_text(&value).trim().to_owned()
            } else {
                String::new()
            }
        };
        let provider_id = read("provider");
        let model_id = read("model");
        if provider_id.is_empty() || model_id.is_empty() {
            return None;
        }
        let provider = (self.get_provider)(&provider_id)?;
        if !provider.enabled || !provider.models.iter().any(|m| m.model_id == model_id) {
            return None;
        }
        Some(ModelRoute {
            provider_id,
            model_id,
        })
    }
    pub fn effective_route(&self, kind: &str, main_provider: &str, main_model: &str) -> ModelRoute {
        self.configured_route(kind)
            .unwrap_or_else(|| ModelRoute::new(main_provider, main_model))
    }
    pub fn action_uses_helper(&self, action: &str) -> bool {
        truthy(&self.settings.get(&format!("helper_{action}"), false.into()))
    }
    pub fn effective_action_route(
        &self,
        action: &str,
        main_provider: &str,
        main_model: &str,
    ) -> ModelRoute {
        if self.action_uses_helper(action) {
            self.effective_route("helper", main_provider, main_model)
        } else {
            ModelRoute::new(main_provider, main_model)
        }
    }
    pub fn image_mode(&self) -> String {
        value_text(&self.settings.get("image_model_mode", "fallback".into()))
    }
    pub fn set_route(&self, kind: &str, provider_id: &str, model_id: &str) -> Result<(), String> {
        self.settings.set_values(
            [
                (format!("{kind}_provider"), provider_id.into()),
                (format!("{kind}_model"), model_id.into()),
            ]
            .into_iter()
            .collect(),
        )
    }
    pub fn clear_route(&self, kind: &str) -> Result<(), String> {
        self.set_route(kind, "", "")
    }
    pub fn route_label(&self, kind: &str) -> String {
        let Some(route) = self.configured_route(kind) else {
            return String::new();
        };
        let Some(provider) = (self.get_provider)(&route.provider_id) else {
            return String::new();
        };
        let name = provider
            .models
            .iter()
            .find(|m| m.model_id == route.model_id)
            .map(|m| m.display_name.as_str())
            .unwrap_or(&route.model_id);
        format!("{} / {name}", provider.descriptor.name)
    }
}
