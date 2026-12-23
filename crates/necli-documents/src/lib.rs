#![deny(unsafe_code)]

use necli_application as application;
use necli_core as core;
use necli_infra as infrastructure;
use resvg::usvg::fontdb;
use std::sync::{Arc, LazyLock};

pub mod docx;
pub mod office_json;
pub mod pdf;
pub mod pptx;

static FONTS: LazyLock<Arc<fontdb::Database>> = LazyLock::new(|| {
    let mut fonts = fontdb::Database::new();
    fonts.load_system_fonts();
    let choices = [
        "Aptos",
        "Calibri",
        "Carlito",
        "Liberation Sans",
        "DejaVu Sans",
        "Arial",
    ];
    if let Some(name) = choices.iter().find(|name| {
        fonts
            .faces()
            .any(|f| f.families.iter().any(|(s, _)| s == **name))
    }) {
        fonts.set_sans_serif_family(*name)
    }
    Arc::new(fonts)
});

pub fn rows_to_markdown(rows: impl IntoIterator<Item = Vec<String>>) -> String {
    let mut out = Vec::new();
    for (i, row) in rows.into_iter().enumerate() {
        out.push(format!(
            "| {} |",
            row.iter().map(|s| s.trim()).collect::<Vec<_>>().join(" | ")
        ));
        if i == 0 {
            out.push(format!("| {} |", vec!["---"; row.len()].join(" | ")));
        }
    }
    out.join("\n")
}
