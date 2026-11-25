mod archive;
mod chart;
mod commands;
mod edit;
mod generate;
mod math;
mod notes;
mod parse;
mod parts;
mod sources;
mod styles;
mod symbols;
mod theme;
mod workbook;
mod xml;

pub use archive::{blank_docx, DocxArchive};
pub use commands::handle;
pub use parse::{parse_document, parse_docx};
