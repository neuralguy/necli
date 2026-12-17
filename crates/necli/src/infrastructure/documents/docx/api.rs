//! Public WordprocessingML adapter used by the document tool and library.
pub use super::{
    blank::{abstract_num_xml, build_blank_docx, BLANK_BULLET_NUM_ID, BLANK_ORDERED_NUM_ID},
    chart::{parse_chart_part_xml, CHART_WORKBOOK_REL_TYPE},
    generate::{
        generate_caption_xml, generate_paragraph_xml, generate_table_model_xml, generate_table_xml,
        generate_toc_field_xml, inline_runs_xml, merge_p_pr_format, TABLE_HEADER_FILL,
    },
    ink::{
        anchored_ink_run_xml, find_ink_runs, inject_ink_runs_into_paragraph, strip_ink_runs,
        INK_NAME_PREFIX,
    },
    models::{
        Block, CommentInfo, GeneratedBlock, NoteInfo, ParaFormat, ParsedDoc, RevisionInfo, Run,
        SourceInfo, TOTAL_PAGES_MARK,
    },
    notes::parse_notes_xml,
    parse::parse_docx,
    patch::save_docx,
    protection::hash_protection_password,
    scan::scan_body,
    section::{
        apply_page_num_type, apply_section_settings, apply_section_start_type,
        read_section_settings, section_settings_from_xml,
    },
    sources::parse_sources_xml,
    symbol_fonts::{decode_symbol_char, decode_symbol_text, is_symbol_font},
    theme::{read_theme_colors, read_theme_fonts},
    watermark::read_watermark_text,
};
use std::sync::LazyLock;
pub static BLANK_NUMBERING_XML: LazyLock<String> = LazyLock::new(super::blank::blank_numbering_xml);
pub static DEFAULT_SECTION: LazyLock<crate::core::models::primitives::JsonMap> =
    LazyLock::new(super::section::default_section);
pub use super::chart::patch_chart_part_xml;
pub use super::chart::{build_chart_part_xml, build_chart_workbook_xlsx};
pub use super::generate::{
    apply_image_wrap, build_textbox_paragraph_xml, build_word_art_paragraph_xml, WORDART_PRESETS,
};
pub use super::mathml::{
    latex_to_omml, math_paragraph_xml, math_tokens_of, omml_fragments_of, omml_to_mathml,
};
