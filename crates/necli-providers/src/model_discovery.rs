use super::{
    base::{duration, map},
    config::{number, ApiConfiguration},
    provider_plugins::ProviderPluginRegistry,
    registry::ProviderRegistry,
};
use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    future::Future,
    sync::{mpsc, Arc},
};
use tokio::runtime::{Builder, Handle};

pub async fn _discover_async<F>(id: &str, deadline: f64, fetch: F) -> Result<Vec<Value>, String>
where
    F: Future<Output = Result<Vec<Value>, String>>,
{
    tokio::time::timeout(duration(deadline), fetch)
        .await
        .map_err(|_| format!("Model discovery for '{id}' timed out after {deadline:?} seconds"))?
}
pub fn _run_discovery<F>(id: &str, deadline: f64, fetch: F) -> Result<Vec<Value>, String>
where
    F: Future<Output = Result<Vec<Value>, String>>,
{
    Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| e.to_string())?
        .block_on(_discover_async(id, deadline, fetch))
}
pub trait ModelDiscovery: Send + Sync {
    fn discover_models(&self, id: &str) -> Result<Vec<Value>, String>;
    fn sync_models(&self, id: &str, replace: bool) -> Result<JsonMap, String>;
}
#[derive(Clone)]
pub struct ModelDiscoveryService {
    configuration: Arc<ApiConfiguration>,
    registry: Arc<ProviderRegistry>,
    plugins: Arc<ProviderPluginRegistry>,
    pub sync_delay_seconds: f64,
}
impl ModelDiscoveryService {
    pub fn new(
        configuration: Arc<ApiConfiguration>,
        registry: Arc<ProviderRegistry>,
        plugins: Arc<ProviderPluginRegistry>,
    ) -> Self {
        Self {
            configuration,
            registry,
            plugins,
            sync_delay_seconds: 60.,
        }
    }
    pub fn reload_providers(&self) {
        self.registry.reload_providers();
    }
    pub async fn _fetch_provider_models(&self, id: &str) -> Result<Vec<Value>, String> {
        let definition = self
            .registry
            .get_definition(id)
            .ok_or_else(|| format!("Provider '{id}' not found"))?;
        let plugin = self.plugins.get(&definition)?;
        if !plugin.supports_discovery(&definition) {
            return Err(format!(
                "Provider '{id}' does not support model discovery. Add models manually"
            ));
        }
        let discovery = plugin.discovery.as_ref().expect("checked plugin discovery");
        discovery(definition).await
    }
    pub fn discover_models(&self, id: &str) -> Result<Vec<Value>, String> {
        if Handle::try_current().is_err() {
            return _run_discovery(id, 5., self._fetch_provider_models(id));
        }
        let (tx, rx) = mpsc::sync_channel(1);
        std::thread::scope(|scope| {
            scope.spawn(move || {
                let _ = tx.send(_run_discovery(id, 5., self._fetch_provider_models(id)));
            });
            rx.recv_timeout(duration(self.sync_delay_seconds))
                .map_err(|e| e.to_string())?
        })
    }
    pub fn sync_models(&self, id: &str, replace: bool) -> Result<JsonMap, String> {
        let definition = self
            .registry
            .get_definition(id)
            .ok_or_else(|| format!("Provider '{id}' not found"))?;
        let plugin = self.plugins.get(&definition)?;
        let discovered = self.discover_models(id)?;
        let ids = discovered
            .iter()
            .map(|m| m["id"].as_str().ok_or("Missing model id"))
            .collect::<Result<BTreeSet<_>, _>>()?;
        let existing: BTreeSet<_> = definition.models.iter().map(|m| m.id.as_str()).collect();
        let mut added = Vec::new();
        let mut kept = Vec::new();
        let mut removed = Vec::new();
        if replace {
            for old in existing.difference(&ids) {
                self.configuration.remove_model_from_provider(id, old)?;
                removed.push(*old);
            }
        }
        for model in &discovered {
            let model_id = model["id"].as_str().ok_or("Missing model id")?;
            if existing.contains(model_id) {
                if !replace {
                    kept.push(model_id);
                    continue;
                }
                self.configuration
                    .remove_model_from_provider(id, model_id)?;
            }
            let mut prices = (
                number(&model["input_price"]).ok_or("Missing input price")?,
                number(&model["output_price"]).ok_or("Missing output price")?,
            );
            if let Some(sync) = &plugin.sync_prices {
                prices = sync(&definition, model);
            }
            self.configuration.add_model_to_provider(
                id,
                model_id,
                model["display_name"].as_str().ok_or("Missing model name")?,
                model["context_window"]
                    .as_i64()
                    .ok_or("Missing context window")?,
                prices.0,
                prices.1,
            )?;
            added.push(model_id);
        }
        if let Some(hook) = &plugin.after_sync {
            hook(&definition, &discovered)?;
        }
        self.reload_providers();
        log::info!(
            "Model sync for {id}: added={}, kept={}, removed={}",
            added.len(),
            kept.len(),
            removed.len()
        );
        Ok(map(
            json!({"added":added,"kept":kept,"removed":removed,"total":ids.len()}),
        ))
    }
}
impl ModelDiscovery for ModelDiscoveryService {
    fn discover_models(&self, id: &str) -> Result<Vec<Value>, String> {
        self.discover_models(id)
    }
    fn sync_models(&self, id: &str, replace: bool) -> Result<JsonMap, String> {
        self.sync_models(id, replace)
    }
}
