use crate::core::models::primitives::JsonMap;
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use serde_json::Value;
pub const TOTAL_PAGES_MARK: &str = "\u{e000}";
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct RevisionInfo {
    pub author: String,
    pub date: Option<String>,
    pub id: Option<String>,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Run {
    pub text: String,
    pub raw_r_pr: Option<String>,
    pub hidden: bool,
    pub move_revision: Option<String>,
    pub style_id: Option<String>,
    pub bold: bool,
    pub italic: bool,
    pub underline: bool,
    pub strike: bool,
    pub color: Option<String>,
    pub size_half_points: Option<i64>,
    pub font: Option<String>,
    pub char_spacing_twips: Option<i64>,
    pub char_scale_pct: Option<i64>,
    pub highlight: Option<String>,
    pub vert_align: Option<String>,
    pub em: Option<String>,
    pub link: Option<JsonMap>,
    pub comment_ids: Option<Vec<String>>,
    pub ins: Option<RevisionInfo>,
    pub del_: Option<RevisionInfo>,
    pub note_ref: Option<JsonMap>,
    pub xe_term: Option<String>,
    pub ref_field: Option<String>,
    pub instr_field: Option<String>,
    pub r_pr_change: Option<JsonMap>,
    pub math: Option<JsonMap>,
    pub ruby: Option<JsonMap>,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ParaFormat {
    pub align: Option<String>,
    pub line_spacing: Option<f64>,
    pub line_rule: Option<String>,
    pub line_raw_twips: Option<i64>,
    pub indent_left: Option<i64>,
    pub indent_right: Option<i64>,
    pub indent_first_line: Option<i64>,
    pub space_before: Option<i64>,
    pub space_after: Option<i64>,
    pub page_break_before: bool,
    pub keep_next: bool,
    pub keep_lines: bool,
    pub widow_control: Option<bool>,
    pub contextual_spacing: bool,
    pub shading_fill: Option<String>,
    pub borders: Option<String>,
    pub tab_stops: Option<Vec<JsonMap>>,
    pub drop_cap: Option<JsonMap>,
    pub bidi: bool,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct CommentInfo {
    pub id: String,
    pub author: String,
    pub text: String,
    pub initials: Option<String>,
    pub date: Option<String>,
    pub parent_id: Option<String>,
    pub done: bool,
    pub para_id: Option<String>,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct NoteInfo {
    pub id: String,
    pub text: String,
    pub rich_paras: Option<Vec<Value>>,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SourceInfo {
    pub tag: String,
    pub r#type: String,
    pub author: String,
    pub title: String,
    pub year: String,
    pub publisher: Option<String>,
    pub url: Option<String>,
    pub corporate_author: bool,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct GeneratedBlock {
    pub r#type: String,
    pub runs: Vec<Run>,
    pub level: Option<i64>,
    pub style_id: Option<String>,
    pub list: Option<JsonMap>,
    pub format: Option<ParaFormat>,
    pub raw_p_pr: Option<String>,
    pub bookmarks: Option<Vec<String>>,
    pub hidden_bookmarks: Option<Vec<String>>,
    pub comment_starts: Option<Vec<String>>,
    pub comment_ends: Option<Vec<String>>,
    pub sdt_shell: Option<JsonMap>,
    pub p_pr_change: Option<String>,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Block {
    pub id: String,
    pub r#type: String,
    pub docx_index: Option<i64>,
    pub original_xml: Option<String>,
    pub level: Option<i64>,
    pub style_id: Option<String>,
    pub list: Option<JsonMap>,
    pub format: Option<ParaFormat>,
    pub raw_p_pr: Option<String>,
    pub runs: Option<Vec<Run>>,
    pub label: Option<String>,
    pub preview_text: Option<String>,
    pub drawing_count: Option<usize>,
    pub image_data_url: Option<String>,
    pub image_width_px: Option<i64>,
    pub image_height_px: Option<i64>,
    pub image_align: Option<String>,
    pub image_wrap: Option<String>,
    pub table: Option<Value>,
    pub field_display: Option<JsonMap>,
    pub hidden: bool,
    pub decorative: bool,
    pub sdt_shell: Option<JsonMap>,
    pub bookmarks: Option<Vec<String>>,
    pub hidden_bookmarks: Option<Vec<String>>,
    pub comment_starts: Option<Vec<String>>,
    pub comment_ends: Option<Vec<String>>,
    pub move_revision: Option<String>,
    pub p_pr_change_info: Option<JsonMap>,
    pub block_revision: Option<JsonMap>,
    pub chart_display: Option<JsonMap>,
    pub formula_display: Option<JsonMap>,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ParsedDoc {
    pub blocks: Vec<Block>,
    pub comments: Vec<CommentInfo>,
    pub footnotes: Vec<NoteInfo>,
    pub endnotes: Vec<NoteInfo>,
    pub sources: Vec<SourceInfo>,
    pub inks: Vec<JsonMap>,
    pub protection: Option<JsonMap>,
    pub styles: IndexMap<String, JsonMap>,
    pub doc_defaults: Option<JsonMap>,
    pub heading_style_ids: IndexMap<i64, String>,
    pub list_paragraph_style_id: Option<String>,
    pub numbering: IndexMap<String, JsonMap>,
    pub theme_fonts: Option<JsonMap>,
    pub theme_colors: Option<JsonMap>,
    pub watermark_text: Option<String>,
    pub header_text: Option<String>,
    pub footer_text: Option<String>,
    pub footer_has_page_number: bool,
    pub title_pg: bool,
    pub even_and_odd_headers: bool,
    pub internal: JsonMap,
    pub extras: JsonMap,
}

use crate::core::model_mapper::{truthy, value_repr, value_text};
pub fn normalize_note_ref(value: &Value) -> Result<Option<JsonMap>, String> {
    if value.is_null() {
        return Ok(None);
    }
    if !value.is_object() {
        let label = match value {
            Value::Array(_) => "list",
            Value::Bool(_) => "bool",
            Value::String(_) => "str",
            Value::Number(n) if n.is_f64() => "float",
            _ => "int",
        };
        return Err(format!("run.noteRef must be an object {{'kind': 'footnote'|'endnote', 'id': str}}, got {label}: {}",value_repr(value)));
    }
    if !matches!(value["kind"].as_str(), Some("footnote" | "endnote")) || !truthy(&value["id"]) {
        return Err(format!("run.noteRef requires kind='footnote'|'endnote' and a non-empty id; got {}. Use nested noteRef:{{kind, id}} or bare kind/id on the run",value_repr(value)));
    }
    Ok(Some(
        serde_json::json!({"kind":value["kind"],"id":value_text(&value["id"])})
            .as_object()
            .unwrap()
            .clone(),
    ))
}
