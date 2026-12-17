use crate::models::primitives::JsonMap;

/// Manage installed instruction and integration packages
pub trait PluginManager: Send + Sync {
    /// Return installed plugin metadata and enabled state
    fn list(&self) -> Result<Vec<JsonMap>, String>;
    /// Install a local package, Git repository, or marketplace entry
    fn install(&self, source: &str) -> Result<JsonMap, String>;
    /// Reinstall a package from its recorded source
    fn update(&self, name: &str) -> Result<JsonMap, String>;
    /// Remove an installed package
    fn remove(&self, name: &str) -> Result<(), String>;
    /// Persist package enablement
    fn set_enabled(&self, name: &str, enabled: bool) -> Result<(), String>;
    /// Return registered marketplaces
    fn marketplaces(&self) -> Result<Vec<JsonMap>, String>;
    /// Register a marketplace from a local directory or Git repository
    fn add_marketplace(&self, source: &str) -> Result<JsonMap, String>;
    /// Remove a registered marketplace
    fn remove_marketplace(&self, name: &str) -> Result<(), String>;
    /// Read the current catalog of a registered marketplace
    fn discover(&self, name: &str) -> Result<Vec<JsonMap>, String>;
}
