//! Compact standalone progress panels for older one-worker events.
pub use super::subagent_view::_w;
use super::{
    super::{configuration::i18n::format_duration, text_layout::clip_visible},
    projection::CliAgentProjection,
    subagent_overlays::panel_with_role,
    tool_view::print_static,
    working_view::{cfg, limit, strong, style},
};
use crate::core::models::subagents::SubagentResult;
use ratatui::{
    style::Modifier,
    text::{Line, Span},
};
pub fn show_subagent_start(
    projection: &CliAgentProjection,
    index: i64,
    total: i64,
    prompt: &str,
    label: &str,
) {
    let short = clip_visible(prompt, limit("limits.tool_argument_width", 100), "…");
    let mut header = Line::styled(
        format!(
            "  {} Subagent {}/{total}",
            cfg("subagent.header_emoji"),
            index + 1
        ),
        strong("subagent"),
    );
    if !label.is_empty() {
        header.push_span(Span::styled(
            format!("{}{label}", cfg("symbols.separator")),
            style("secondary"),
        ))
    }
    let rows = vec![
        header,
        Line::styled(format!("  {short}"), style("secondary")),
    ];
    print_static(
        projection,
        panel_with_role("", "", rows, _w(), 6, "subagent"),
    )
}
pub fn show_subagent_status(projection: &CliAgentProjection, index: i64, message: &str) {
    let line = Line::styled(
        format!(
            "  {} Subagent {}: {message}",
            cfg("subagent.header_emoji"),
            index + 1
        ),
        style("subagent").add_modifier(Modifier::DIM),
    );
    print_static(projection, vec![line])
}
pub fn show_subagent_done(
    projection: &CliAgentProjection,
    index: i64,
    result: Option<&SubagentResult>,
) {
    let Some(result) = result else { return };
    let width = limit("limits.subagent_response_width", 120);
    if let Some(err) = result.error.as_ref().filter(|s| !s.is_empty()) {
        let mut line = Line::styled(
            format!("  {} Subagent {} ", cfg("subagent.error_emoji"), index + 1),
            strong("error"),
        );
        line.push_span(Span::styled(
            format!("FAILED: {}", clip_visible(err, width, "…")),
            style("error"),
        ));
        print_static(
            projection,
            panel_with_role("", "", vec![line], _w(), 5, "error"),
        );
        return;
    }
    let mut stats = vec![];
    if result.iterations != 0 {
        stats.push(format!("{} iter", result.iterations))
    }
    if result.elapsed != 0. {
        stats.push(format_duration(result.elapsed, true, false))
    }
    let mut line = Line::styled(
        format!("  {} Subagent {} ", cfg("subagent.done_emoji"), index + 1),
        strong("success"),
    );
    if !result.model_label.is_empty() {
        line.push_span(Span::styled(
            format!("{}{}", cfg("symbols.separator"), result.model_label),
            style("secondary"),
        ))
    }
    if !stats.is_empty() {
        line.push_span(Span::styled(
            format!(" ({})", stats.join(", ")),
            style("secondary"),
        ))
    }
    let body = Line::raw(format!("  {}", clip_visible(&result.response, width, "…")));
    print_static(
        projection,
        panel_with_role("", "", vec![line, body], _w(), 6, "success"),
    );
}
