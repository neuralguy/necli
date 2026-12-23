#![deny(unsafe_code)]

include!(concat!(env!("OUT_DIR"), "/necli_bundle.rs"));

pub const BUNDLE_DIR: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/src/bundle");

pub mod bundle;
pub mod prompts;
