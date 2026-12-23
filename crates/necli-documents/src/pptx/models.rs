use crate::core::models::primitives::JsonMap;
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
pub type ElementType = String;
pub type Fill = JsonMap;
/// Store an OOXML rectangle in English Metric Units
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct EmuRect {
    pub x: i64,
    pub y: i64,
    pub cx: i64,
    pub cy: i64,
}
/// Store position, size, rotation, and flip state for an element
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Transform {
    pub offset: EmuRect,
    pub rot: i64,
    pub flip_h: bool,
    pub flip_v: bool,
}
/// Preserve original element XML and its following source gap
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ByteAnchor {
    pub original_xml: String,
    pub gap_after: String,
    pub namespaces: IndexMap<String, String>,
}
/// Store text and character-level formatting for one run
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TextRun {
    pub text: String,
    pub bold: Option<bool>,
    pub italic: Option<bool>,
    pub underline: Option<bool>,
    pub strike: Option<bool>,
    pub font_size: Option<f64>,
    pub font_family: Option<String>,
    pub color: Option<String>,
    pub hyperlink: Option<String>,
    pub hyperlink_action: Option<String>,
    pub baseline: Option<f64>,
    pub letter_spacing: Option<f64>,
    pub field: Option<String>,
}
/// Store runs and paragraph-level formatting for one paragraph
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Paragraph {
    pub runs: Vec<TextRun>,
    pub align: Option<String>,
    pub level: Option<i64>,
    pub line_height: Option<f64>,
    pub line_exact: Option<f64>,
    pub space_before: Option<f64>,
    pub space_after: Option<f64>,
    pub mar_l: Option<i64>,
    pub indent: Option<i64>,
    pub bullet: Option<JsonMap>,
}
/// Store paragraphs and text-frame formatting for an element
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TextBody {
    pub paragraphs: Vec<Paragraph>,
    pub anchor: Option<String>,
    pub insets: Option<IndexMap<String, i64>>,
    pub autofit: Option<String>,
    pub wrap: Option<bool>,
    pub font_scale: Option<f64>,
}
/// Store one editable or passthrough presentation element
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Element {
    pub id: String,
    pub r#type: ElementType,
    pub anchor: ByteAnchor,
    pub transform: Transform,
    pub name: Option<String>,
    pub descr: Option<String>,
    pub placeholder: Option<String>,
    pub preset_geometry: Option<String>,
    pub adjust: IndexMap<String, i64>,
    pub fill: Option<Fill>,
    pub stroke: Option<JsonMap>,
    pub text: Option<TextBody>,
    pub media_ref: Option<String>,
    pub media_r_id: Option<String>,
    pub src_rect: Option<IndexMap<String, f64>>,
    pub opacity: Option<f64>,
    pub children: Vec<Element>,
    pub child_offset: Option<EmuRect>,
    pub col_widths: Vec<i64>,
    pub row_heights: Vec<i64>,
    pub rows: Vec<Vec<JsonMap>>,
    pub chart: Option<JsonMap>,
    pub chart_r_id: Option<String>,
    pub connections: IndexMap<String, JsonMap>,
    pub hyperlink_r_id: Option<String>,
    pub kind: Option<String>,
    pub dirty: bool,
    pub changes: JsonMap,
}
/// Store one parsed slide and its surrounding source XML fragments
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Slide {
    pub path: String,
    pub body_prefix: String,
    pub body_suffix: String,
    pub elements: Vec<Element>,
    pub background: Option<Fill>,
    pub hidden: bool,
    pub name: Option<String>,
    pub transition: Option<IndexMap<String, String>>,
    pub structure_dirty: bool,
    pub inherited_drawings: Vec<(String, Vec<Element>)>,
}
/// Store presentation dimensions in English Metric Units
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct SlideSize {
    pub cx: i64,
    pub cy: i64,
}
/// Store parsed slides, presentation size, and resolved theme colours
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Deck {
    pub slides: Vec<Slide>,
    pub size: SlideSize,
    pub theme: IndexMap<String, String>,
}
impl Default for SlideSize {
    fn default() -> Self {
        Self {
            cx: 12_192_000,
            cy: 6_858_000,
        }
    }
}
impl Element {
    pub fn is_dirty(&self) -> bool {
        self.dirty || self.children.iter().any(Element::is_dirty)
    }
}
impl Slide {
    pub fn is_dirty(&self) -> bool {
        self.structure_dirty || self.elements.iter().any(Element::is_dirty)
    }
}
