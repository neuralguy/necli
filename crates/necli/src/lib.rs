#![deny(unsafe_code)]
//! Native NeCLI application, adapters, and process entry points.
//! Shared models and reusable contracts are defined in the `necli-core` crate.

mod legacy_exports;
pub use legacy_exports::{core, necli};

pub mod application;
pub mod bootstrap;
pub mod cli;
pub mod infrastructure;
pub mod interfaces;
pub mod resources;
pub mod runtime;
pub mod workflow;
