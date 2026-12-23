use super::context::SharedContext;
use crate::core::{
    models::agent::ModelSelection,
    ports::{
        interaction::{FileDeliveryPort, UserInteractionPort},
        tools::{ToolCatalog, ToolExecutor},
    },
};
use std::sync::Arc;

#[derive(Clone)]
pub struct RunToolServices {
    pub catalog: Arc<dyn ToolCatalog>,
    pub executor: Arc<dyn ToolExecutor>,
}
pub type RunToolServicesFactory = Arc<
    dyn Fn(
            SharedContext,
            ModelSelection,
            Option<Arc<dyn UserInteractionPort>>,
            bool,
            Option<Arc<dyn FileDeliveryPort>>,
        ) -> RunToolServices
        + Send
        + Sync,
>;
