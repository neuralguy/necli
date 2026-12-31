use crate::{
    application::planning::service::PlanService,
    core::{models::planning::Plan, ports::plans::PlanRepository},
    infrastructure::persistence::plans::MarkdownPlanRepository,
};
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};

pub(super) struct TransientPlanRepository;

impl PlanRepository for TransientPlanRepository {
    fn for_location(&self, directory: &Path) -> Arc<dyn PlanRepository> {
        Arc::new(MarkdownPlanRepository::new(directory))
    }

    fn load(&self) -> Result<Option<Plan>, String> {
        Ok(None)
    }

    fn save(&self, _: &Plan) -> Result<(), String> {
        Ok(())
    }

    fn delete(&self) -> Result<(), String> {
        Ok(())
    }
}

/// Build Markdown persistence for a run-owned plan.
pub fn create_plan_service(directory: impl Into<PathBuf>) -> PlanService {
    PlanService::new(Arc::new(MarkdownPlanRepository::new(directory)))
}
