use crate::{
    application::skills::service::SkillService,
    core::ports::{diagnostics::DiagnosticSink, skills::SkillRepository},
};
use necli_resources::prompts::skills::RuntimeSkillFormatter;
use std::sync::Arc;

/// Build the run-scoped skill service.
pub fn create_skill_service(
    repository: Arc<dyn SkillRepository>,
    diagnostics: Arc<dyn DiagnosticSink>,
) -> SkillService {
    SkillService::new(
        repository,
        Arc::new(RuntimeSkillFormatter),
        diagnostics,
        None,
    )
}
