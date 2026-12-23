#![deny(unsafe_code)]
//! Native NeCLI application, adapters, and process entry points.
//! Shared models and reusable contracts are defined in the `necli-core` crate.

mod legacy_exports;
pub use legacy_exports::{core, necli};

pub use necli_application as application;
pub mod bootstrap;
pub mod cli;
pub mod infrastructure {
    pub use necli_documents as documents;
    pub use necli_infra::*;
    pub use necli_providers as providers;
    pub use necli_tools::{integrations, tools};
}
pub mod interfaces;
pub use necli_resources as resources;
pub mod runtime;
pub use necli_tools::workflow;
