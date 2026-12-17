//! NeCLI domain types and the ports implemented by the application and its adapters.
//! Shared serialization rules live here so a host can use the same wire formats
//! without depending on the terminal, providers, document engines or database.

#![deny(unsafe_code)]

pub mod json_parser;
pub mod model_mapper;
pub mod models;
pub mod ports;
