//! Incremental native tool argument decoding and animated compact previews.
pub use super::super::configuration::legacy_read::is_block_full_for_render as is_block_full;
use super::{
    super::{
        configuration::legacy_read::{is_block_full_for_render, ui_for_render},
        formatting::latex_to_unicode,
        text_layout::clip_visible,
    },
    markdown::ThoughtMarkdown,
    think_view::{append_expand_hint, collapsed_thought_text, compact_thought_preview},
    tool_read_model::{format_path_for_title, tool_title_arg},
    working_view::{cfg, limit, strong, style},
};
use crate::core::model_mapper::value_text;
use ratatui::{
    style::{Color, Style},
    text::{Line, Span},
};
use serde_json::{json, Value};
use std::collections::HashMap;
fn skip_ws(body: &str, position: usize) -> usize {
    body.len() - body[position..].trim_start().len()
}
pub fn _json_argument_start(body: &str, key: &str) -> usize {
    let needle = format!("\"{key}\"");
    let mut pos = 0;
    while let Some(next) = body[pos..].find(&needle) {
        pos = skip_ws(body, pos + next + needle.len());
        if body.as_bytes().get(pos) == Some(&b':') {
            return skip_ws(body, pos + 1);
        }
    }
    body.len()
}
pub fn _partial_json_string(fragment: &str) -> String {
    let mut decoder = _JsonString::new(0);
    decoder.read(fragment).map(|(s, _)| s).unwrap_or_default()
}
#[derive(Default)]
pub struct _JsonString {
    pub position: usize,
    pub result: String,
    pub complete: bool,
    pub invalid: bool,
}
impl _JsonString {
    pub fn new(start: usize) -> Self {
        Self {
            position: start + 1,
            ..Default::default()
        }
    }
    pub fn read(&mut self, body: &str) -> Option<(String, usize)> {
        if self.invalid {
            return None;
        }
        let bytes = body.as_bytes();
        while !self.complete && self.position < body.len() {
            let rest = &body[self.position..];
            let n = rest
                .bytes()
                .position(|c| c < 32 || c == b'"' || c == b'\\')
                .unwrap_or(rest.len());
            self.result.push_str(&rest[..n]);
            self.position += n;
            let Some(&ch) = bytes.get(self.position) else {
                break;
            };
            if ch == b'"' {
                self.position += 1;
                self.complete = true;
                break;
            }
            if ch != b'\\' {
                self.invalid = true;
                return None;
            }
            let start = self.position;
            let Some(&escape) = bytes.get(start + 1) else {
                break;
            };
            let mut end = start + if escape == b'u' { 6 } else { 2 };
            if end > body.len() {
                break;
            }
            if escape == b'u' {
                let unit = body
                    .get(start + 2..end)
                    .and_then(|s| u16::from_str_radix(s, 16).ok());
                if unit.is_some_and(|c| (0xd800..=0xdbff).contains(&c)) {
                    let remaining = &body[end..];
                    if remaining.is_empty()
                        || remaining == "\\"
                        || (remaining.starts_with("\\u") && remaining.len() < 6)
                    {
                        break;
                    }
                    if remaining.starts_with("\\u") {
                        end += 6
                    }
                }
            }
            let Some(raw) = body.get(start..end) else {
                self.invalid = true;
                return None;
            };
            match serde_json::from_str::<String>(&format!("\"{raw}\"")) {
                Ok(s) => self.result.push_str(&s),
                Err(_) => {
                    self.invalid = true;
                    return None;
                }
            }
            self.position = end;
        }
        Some((self.result.clone(), self.position))
    }
}
#[derive(Default)]
pub struct ToolArgumentPreview {
    pub body: String,
    pub _positions: HashMap<String, usize>,
    pub _strings: HashMap<usize, _JsonString>,
}
impl ToolArgumentPreview {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn update(&mut self, body: &str) {
        if let Some(delta) = body.strip_prefix(self.body.as_str()) {
            self.body.push_str(delta);
        } else {
            self._positions.clear();
            self._strings.clear();
            body.clone_into(&mut self.body);
        }
    }
    pub fn position(&mut self, key: &str) -> usize {
        if let Some(&position) = self._positions.get(key) {
            return position;
        }
        let position = _json_argument_start(&self.body, key);
        if position < self.body.len() {
            self._positions.insert(key.into(), position);
        }
        position
    }
    pub fn string(&mut self, position: usize) -> Option<(String, usize, bool)> {
        let decoder = self
            ._strings
            .entry(position)
            .or_insert_with(|| _JsonString::new(position));
        let (text, end) = decoder.read(&self.body)?;
        Some((text, end, decoder.complete))
    }
}
pub fn _partial_json_argument(preview: &mut ToolArgumentPreview, key: &str) -> Value {
    let mut pos = preview.position(key);
    let array = preview.body.as_bytes().get(pos) == Some(&b'[');
    if array {
        pos += 1;
    }
    let mut values = vec![];
    while values.len() < 3 {
        pos = skip_ws(&preview.body, pos);
        let Some(&byte) = preview.body.as_bytes().get(pos) else {
            break;
        };
        if matches!(byte, b']' | b'}' | b'{' | b'[') {
            break;
        }
        let parsed = if byte == b'"' {
            preview.string(pos)
        } else {
            None
        };
        let value = if let Some((value, end, complete)) = parsed {
            pos = end;
            if !complete {
                values.push(Value::String(value));
                break;
            }
            Value::String(value)
        } else {
            let mut stream =
                serde_json::Deserializer::from_str(&preview.body[pos..]).into_iter::<Value>();
            match stream.next() {
                Some(Ok(value)) => {
                    pos += stream.byte_offset();
                    value
                }
                _ => {
                    if byte == b'"' {
                        values.push(Value::String(_partial_json_string(&preview.body[pos..])))
                    }
                    break;
                }
            }
        };
        if !array {
            return value;
        }
        values.push(value);
        pos = skip_ws(&preview.body, pos);
        if preview.body.as_bytes().get(pos) != Some(&b',') {
            break;
        }
        pos += 1;
        if values.len() == 3 {
            pos = skip_ws(&preview.body, pos);
            if preview.body.as_bytes().get(pos).is_some_and(|b| *b != b']') {
                values.push(Value::Null)
            }
        }
    }
    if array {
        Value::Array(values)
    } else {
        values.into_iter().next().unwrap_or_default()
    }
}
pub fn extract_tool_argument(
    tool_name: &str,
    preview: &mut ToolArgumentPreview,
) -> Option<(String, String)> {
    let key = match tool_name {
        "shell" => Some("command"),
        "grep" => Some("pattern"),
        "create_file" | "patch_file" => Some("path"),
        _ => tool_title_arg(tool_name),
    };
    let candidates = key.map(|s| vec![s]).unwrap_or_else(|| {
        vec![
            "path", "pattern", "command", "query", "queries", "url", "urls", "name", "question",
            "action",
        ]
    });
    for candidate in candidates {
        let value = if tool_name == "shell" && !preview.body.trim_start().starts_with('{') {
            Value::String(preview.body.trim().replace("\\n", "\n"))
        } else {
            _partial_json_argument(preview, candidate)
        };
        let text = match value {
            Value::Null | Value::Object(_) => continue,
            Value::String(s) if s.is_empty() => continue,
            Value::Array(a) if a.is_empty() => continue,
            Value::Array(a) => {
                let mut s = a.iter().take(3).map(value_text).collect::<Vec<_>>().join(", ");
                if a.len() > 3 {
                    s.push_str(", …")
                }
                s
            }
            value => value_text(&value),
        };
        let text = text.trim();
        return Some((
            candidate.into(),
            if tool_name == "shell" {
                text.into()
            } else {
                text.replace('\n', " ")
            },
        ));
    }
    None
}

#[derive(Clone)]
pub struct PreparedToolPreview {
    pub header: Line<'static>,
    pub detail: Option<Line<'static>>,
    pub frames: Vec<String>,
    pub default_frame: String,
    pub heading_style: Style,
}
impl PreparedToolPreview {
    pub fn render(&self, elapsed: f64) -> Vec<Line<'static>> {
        let frame = self
            .frames
            .get((elapsed / 0.15) as usize % self.frames.len().max(1))
            .filter(|f| !f.is_empty())
            .unwrap_or(&self.default_frame);
        let mut header = Line::from(Span::styled(format!("{frame} "), self.heading_style));
        header.spans.extend(self.header.spans.clone());
        let mut lines = vec![header];
        lines.extend(self.detail.clone());
        lines
    }
}
pub fn prepare_tool_preview(
    body: &str,
    name: &str,
    primary: Option<&(String, String)>,
    workdir: &str,
    expanded: bool,
) -> PreparedToolPreview {
    let info = ui_for_render().tool(name, "").unwrap_or_default();
    let label = info.get("label").and_then(Value::as_str).unwrap_or(name);
    let emoji = info
        .get("emoji")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let role = info
        .get("color_role")
        .and_then(Value::as_str)
        .unwrap_or("accent");
    let mut paint = strong(role);
    if let Some(color) = info
        .get("color")
        .and_then(Value::as_str)
        .and_then(|s| s.parse::<Color>().ok())
    {
        paint = paint.fg(color)
    }
    // Strong display name and parentheses must not make the argument bold.
    let mut header = Line::from(Span::styled(
        format!("{emoji} {label}").trim().to_owned(),
        paint,
    ));
    if let Some((key, value)) = primary.filter(|(_, v)| !v.is_empty()) {
        let mut value = value.clone();
        if matches!(key.as_str(), "path" | "file" | "file_path") {
            value = format_path_for_title(&json!(value), workdir, |n, s, p| {
                if n == 1 {
                    s.into()
                } else {
                    p.into()
                }
            });
        }
        if name == "shell" && value.chars().any(char::is_control) {
            value = value.lines().collect::<Vec<_>>().join(" ")
        }
        header.push_span(Span::styled("(", paint));
        header.push_span(Span::styled(
            clip_visible(&value, limit("limits.tool_argument_width", 80), "…"),
            style("dim_text"),
        ));
        header.push_span(Span::styled(")", paint));
    }
    let detail = (expanded && !matches!(name, "shell" | "patch_file"))
        .then(|| Line::styled(body.to_owned(), style("dim_text")));
    let frames = ui_for_render()
        .get("spinner.frames", json!([]))
        .as_array()
        .into_iter()
        .flatten()
        .map(value_text)
        .collect();
    PreparedToolPreview {
        header,
        detail,
        frames,
        default_frame: cfg("symbols.active"),
        heading_style: paint,
    }
}
pub fn render_reasoning_panel(
    text: &str,
    width: usize,
    expanded_preview: bool,
) -> Vec<Line<'static>> {
    let converter = super::projection_context::latex_converter_for_render();
    render_reasoning_with(text, width, expanded_preview, converter.as_ref())
}
pub fn render_reasoning_with(
    text: &str,
    width: usize,
    expanded_preview: bool,
    converter: Option<&super::stream_blocks::LatexConverter>,
) -> Vec<Line<'static>> {
    if text.trim().is_empty() {
        return vec![Line::default()];
    }
    let expanded = is_block_full_for_render("reasoning", !expanded_preview);
    let convert = converter.map(|f| f.as_ref() as &dyn Fn(&str) -> Result<String, String>);
    let full =
        latex_to_unicode(text.trim(), convert, expanded).unwrap_or_else(|_| text.trim().into());
    let prefix = format!("{} ", cfg("symbols.thinking_emoji"));
    let available = width.saturating_sub(6).max(20);
    if !expanded {
        let formatted = collapsed_thought_text(&full);
        let (preview, hint) =
            compact_thought_preview(&formatted.to_string(), &prefix, width, available);
        let mut summary = Line::styled(prefix, style("dim_text"));
        let mut remaining = preview.chars().count();
        for span in formatted.spans {
            if remaining == 0 {
                break;
            }
            let piece = span.content.chars().take(remaining).collect::<String>();
            remaining -= piece.chars().count();
            summary.push_span(Span::styled(piece, span.style));
        }
        if let Some(hint) = hint {
            if !preview.is_empty() {
                summary.push_span(Span::raw(" "))
            }
            append_expand_hint(&mut summary, &hint)
        }
        return vec![summary];
    }
    let gutter = limit("limits.reasoning_gutter_width", 3);
    let mut lines = ThoughtMarkdown::new(&full).render(available);
    for (i, line) in lines.iter_mut().enumerate() {
        line.spans.insert(
            0,
            Span::styled(
                if i == 0 {
                    prefix.clone()
                } else {
                    " ".repeat(gutter)
                },
                style("dim_text"),
            ),
        );
    }
    lines
}
pub fn render_live_group(reasoning: &str, width: usize, expanded: bool) -> Vec<Line<'static>> {
    if reasoning.trim().is_empty() {
        vec![]
    } else {
        render_reasoning_panel(reasoning, width, expanded)
    }
}
