use crate::{
    application::planning::service::PlanService,
    infrastructure::persistence::plans::MarkdownPlanRepository,
};
use std::{path::PathBuf, sync::Arc};

/// Build Markdown persistence for a run-owned plan.
pub fn create_plan_service(directory: impl Into<PathBuf>) -> PlanService {
    PlanService::new(Arc::new(MarkdownPlanRepository::new(directory)))
}
