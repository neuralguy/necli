use crate::models::planning::Plan;
use std::path::Path;
use std::sync::Arc;

/// Persist the active plan
pub trait PlanRepository: Send + Sync {
    /// Create persistence for a replacement run location
    fn for_location(&self, directory: &Path) -> Arc<dyn PlanRepository>;
    /// Restore a plan
    fn load(&self) -> Result<Option<Plan>, String>;
    /// Store a plan
    fn save(&self, plan: &Plan) -> Result<(), String>;
    /// Remove the completed plan
    fn delete(&self) -> Result<(), String>;
}
