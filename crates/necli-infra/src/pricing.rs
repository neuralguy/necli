use super::model_catalog::_find_model_definition;
use crate::core::{
    models::{constants::DEFAULT_CONTEXT_LIMIT, providers::ModelConfigurationView},
    ports::{
        pricing::{ModelStatisticsCatalog, PricingCatalog},
        providers::ProviderAdminPort,
        settings::SettingsPort,
    },
};
use std::sync::Arc;
use unicode_casefold::UnicodeCaseFold;

#[derive(Debug, Clone, Copy, Default)]
pub struct ModelPricingCatalog;
impl PricingCatalog for ModelPricingCatalog {
    fn get_pricing(&self, model: &str) -> (f64, f64) {
        self.known_pricing(model).unwrap_or_default()
    }

    fn known_pricing(&self, model: &str) -> Option<(f64, f64)> {
        let pricing = _find_model_definition(model)?.pricing;
        Some((pricing.input_price, pricing.output_price))
    }
}

pub struct FrontendModelStatistics {
    providers: Arc<dyn ProviderAdminPort>,
    settings: Arc<dyn SettingsPort>,
}
impl FrontendModelStatistics {
    pub fn new(providers: Arc<dyn ProviderAdminPort>, settings: Arc<dyn SettingsPort>) -> Self {
        Self {
            providers,
            settings,
        }
    }
    fn _find(&self, model: &str) -> Option<ModelConfigurationView> {
        let active = self.settings.get("active_api", "".into());
        let mut known = self.providers.list_providers();
        known.sort_by_key(|provider| active != provider.descriptor.id);
        known.into_iter().flat_map(|p| p.models).find(|item| {
            model.case_fold().eq(item.model_id.as_str().case_fold())
                || model.case_fold().eq(item.display_name.as_str().case_fold())
        })
    }
}
fn configured_pricing(model: &ModelConfigurationView) -> Option<(f64, f64)> {
    if (model.input_price, model.output_price) == (0.0, 0.0) {
        return ModelPricingCatalog.known_pricing(&model.model_id);
    }
    Some((model.input_price, model.output_price))
}

impl PricingCatalog for FrontendModelStatistics {
    fn get_pricing(&self, model: &str) -> (f64, f64) {
        self.known_pricing(model).unwrap_or_default()
    }

    fn known_pricing(&self, model: &str) -> Option<(f64, f64)> {
        if let Some(item) = self._find(model) {
            return configured_pricing(&item);
        }
        ModelPricingCatalog.known_pricing(model)
    }

    fn request_pricing(&self, provider_id: &str, model: &str) -> Option<(f64, f64)> {
        let provider = self.providers.get_provider(provider_id)?;
        if provider.descriptor.capabilities.composite {
            return None;
        }
        match provider.models.iter().find(|item| item.model_id == model) {
            Some(item) => configured_pricing(item),
            None => ModelPricingCatalog.known_pricing(model),
        }
    }
}
impl ModelStatisticsCatalog for FrontendModelStatistics {
    fn get_context_limit(&self, model: &str) -> i64 {
        self._find(model)
            .map(|m| m.context_window)
            .filter(|n| *n > 0)
            .unwrap_or(DEFAULT_CONTEXT_LIMIT)
    }
}
