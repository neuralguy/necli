use crate::{
    application::sessions::service::SessionService,
    core::ports::{pricing::PricingCatalog, tokens::TokenCounter},
    infrastructure::persistence::sessions::JsonSessionRepository,
};
use std::{path::Path, sync::Arc};

/// Build the session boundary for the supplied repository root and collaborators.
pub fn create_session_service(
    root: &Path,
    pricing: Arc<dyn PricingCatalog>,
    token_counter: Arc<dyn TokenCounter>,
) -> SessionService {
    let repository = JsonSessionRepository::new(root.to_path_buf(), token_counter.clone());
    SessionService::new(Arc::new(repository), pricing, token_counter)
}
