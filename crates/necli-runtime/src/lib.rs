#![deny(unsafe_code)]

use necli_application as application;
use necli_core as core;

mod infrastructure {
    pub use necli_infra::*;
    pub use necli_providers as providers;
    pub use necli_tools::{integrations, tools};
}

pub mod composition;
pub mod container;
pub mod context_pruning;
pub mod frontend;
pub mod integrations;
pub mod interactive;
pub mod lifecycle;
pub mod mentor;
pub mod model_invocation;
pub mod model_routes;
pub mod model_selection;
pub mod observability;
pub mod planning;
pub mod presets;
pub mod process;
pub mod prompts;
pub mod providers;
pub mod resources;
pub mod run_tools;
pub mod session;
pub mod skills;
pub mod subagents;
pub mod tool_registry;
pub mod workspace;
