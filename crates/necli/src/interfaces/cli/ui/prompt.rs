use super::{
    configuration::themes::{ansi_24bit, ansi_style},
    shell_contracts::{Buffer, MarkerId, MarkerSource},
    text_layout::{visible_width, wrap_visible_groups},
    transcript_links::{ImageLink, TranscriptBlock},
};
use crate::{
    core::ports::{diagnostics::DiagnosticSink, settings::SettingsPort},
    interfaces::shared::{
        clipboard_images::{ClipboardIdentity, ClipboardMarker, ImageMarker},
        localization::Localization,
    },
};
use indexmap::IndexMap;
use ratatui::{
    style::{Color, Modifier, Style},
    text::{Line, Span, Text},
};
use regex::Regex;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    cell::Cell,
    collections::{BTreeSet, HashMap, HashSet},
    ops::Range,
    path::{Path, PathBuf},
    sync::LazyLock,
};

struct PastedText {
    label: String,
    text: String,
    compact_history: bool,
}

#[derive(Default)]
pub(super) struct ExpandedDraft {
    pub text: String,
    pub history: String,
    pub blocks: IndexMap<String, String>,
    pub clipboard_markers: Vec<ClipboardMarker>,
}

impl ExpandedDraft {
    /// Walk the original UTF-8 ranges once. Never search previously expanded
    /// content: a pasted document may itself contain a literal marker.
    fn project<'a>(
        raw: &str,
        spans: impl IntoIterator<Item = (Range<usize>, &'a str, bool)>,
    ) -> Self {
        let mut draft = Self::default();
        let mut start = 0;
        for (range, body, compact) in spans {
            let (Some(literal), Some(label)) =
                (raw.get(start..range.start), raw.get(range.clone()))
            else {
                continue;
            };
            draft.text.push_str(literal);
            draft.history.push_str(literal);
            draft.text.push_str(body);
            if compact {
                draft.history.push_str(label);
                draft.blocks.insert(label.to_owned(), body.to_owned());
            } else {
                draft.history.push_str(body);
            }
            start = range.end;
        }
        draft.text.push_str(&raw[start..]);
        draft.history.push_str(&raw[start..]);
        draft
    }
}

#[derive(Default)]
pub struct InputPrompt {
    pasted_texts: IndexMap<MarkerId, PastedText>,
    pending_images: Vec<PathBuf>,
    image_markers: Vec<MarkerId>,
    image_identities: HashMap<MarkerId, ClipboardIdentity>,
    image_highlighter_failed: Cell<bool>,
}
impl InputPrompt {
    pub fn insert_pasted_text(
        &mut self,
        buffer: &mut Buffer,
        text: &str,
        localize: &Localization<'_>,
    ) {
        self.retain_pastes(buffer);
        let count = text.chars().count();
        if count < 1000 {
            buffer.insert_text(text);
            return;
        }
        let mut marker = localize
            .t(
                "prompt.pasted_chars",
                json!({"n":count}).as_object().unwrap(),
            )
            .unwrap_or_else(|_| format!("[Pasted {count} characters]"));
        if count > 5000 {
            let checksum = format!("{:x}", Sha256::digest(text.as_bytes()));
            let unclosed = marker.strip_suffix(']').unwrap_or(&marker);
            marker = format!("{unclosed} #{}]", &checksum[..16]);
        }
        let before = buffer.text()[..buffer.cursor_byte()].chars().next_back();
        if before.is_some_and(|c| !c.is_whitespace()) {
            buffer.insert_text(" ");
        }
        let id = buffer.insert_marker(&marker);
        buffer.insert_text(" ");
        self.pasted_texts.insert(
            id,
            PastedText {
                label: marker,
                text: text.to_owned(),
                compact_history: count > 5000,
            },
        );
    }

    pub(super) fn draft(&self, buffer: &Buffer, text: &str) -> ExpandedDraft {
        let raw = buffer.text();
        let offset = if text == raw {
            0
        } else if text == raw.trim() {
            raw.len() - raw.trim_start().len()
        } else {
            // A direct submission unrelated to the live editor has no markers.
            return ExpandedDraft::project(text, []);
        };
        let spans: Vec<_> = buffer
            .markers()
            .filter_map(|(source, range)| {
                let (body, compact) = match source {
                    MarkerSource::Live(id) => {
                        let paste = self.pasted_texts.get(id)?;
                        (paste.text.as_str(), paste.compact_history)
                    }
                    MarkerSource::Recalled(body) => (body.as_ref(), true),
                };
                let start = range.start.checked_sub(offset)?;
                Some((start..start + range.len(), body, compact))
            })
            .collect();
        let mut draft = ExpandedDraft::project(text, spans.iter().cloned());
        if self.image_identities.is_empty() {
            return draft;
        }
        let body_sha256 = Sha256::digest(draft.text.as_bytes()).into();
        draft.clipboard_markers = buffer
            .markers()
            .filter_map(|(source, range)| {
                let MarkerSource::Live(id) = source else {
                    return None;
                };
                let identity = self.image_identities.get(id)?.clone();
                let index = self.image_markers.iter().position(|marker| marker == id)?;
                let absolute = range.start.checked_sub(offset)?;
                let end = absolute.checked_add(range.len())?;
                let label = text.get(absolute..end)?.to_owned();
                let mut start = absolute;
                for (paste, body, _) in &spans {
                    if paste.end <= absolute {
                        start = start.checked_add(body.len())?.checked_sub(paste.len())?;
                    } else if paste.start < end {
                        return None;
                    }
                }
                let marker = ImageMarker {
                    start,
                    label,
                    body_sha256,
                    identity,
                };
                marker.matches(&draft.text).then_some(ClipboardMarker {
                    path: self.pending_images.get(index)?.clone(),
                    marker,
                })
            })
            .collect();
        draft
    }

    pub(super) fn retain_pastes(&mut self, buffer: &Buffer) {
        if !self.pasted_texts.is_empty() {
            let active: HashSet<_> = buffer.live_markers().collect();
            self.pasted_texts.retain(|id, _| active.contains(id));
        }
    }

    pub(super) fn discard_draft(&mut self) {
        self.pasted_texts.clear();
        self.clear_images();
    }

    /// Detached text callers do not have edit ranges. Match equal labels in
    /// insertion order, but still expand only occurrences in the source.
    fn detached_draft(&self, raw: &str) -> ExpandedDraft {
        let mut positions = HashMap::new();
        let mut spans = Vec::new();
        for paste in self.pasted_texts.values() {
            let offset = positions.entry(&paste.label).or_insert(0);
            if let Some(index) = raw[*offset..].find(&paste.label) {
                let start = *offset + index;
                *offset = start + paste.label.len();
                spans.push((start..*offset, paste.text.as_str(), paste.compact_history));
            }
        }
        spans.sort_unstable_by_key(|(range, _, _)| range.start);
        ExpandedDraft::project(raw, spans)
    }
    pub fn history_submitted(&self, text: &str) -> (String, IndexMap<String, String>) {
        let draft = self.detached_draft(text);
        (draft.history, draft.blocks)
    }
    pub fn expand_pasted_text(&self, text: &str) -> String {
        self.detached_draft(text).text
    }
    pub fn expand_submitted(&mut self, text: &str) -> String {
        let expanded = self.expand_pasted_text(text);
        self.pasted_texts.clear();
        expanded
    }
    pub fn insert_image(&mut self, buffer: &mut Buffer, path: PathBuf) {
        self.insert_captured_image(buffer, path, None);
    }
    pub(super) fn insert_captured_image(
        &mut self,
        buffer: &mut Buffer,
        path: PathBuf,
        identity: Option<ClipboardIdentity>,
    ) {
        let label = format!("[image{}]", self.pending_images.len() + 1);
        let marker = buffer.insert_marker(&label);
        if let Some(identity) = identity {
            self.image_identities.insert(marker, identity);
        }
        self.image_markers.push(marker);
        self.pending_images.push(path);
    }
    pub fn pending_images(&self) -> &[PathBuf] {
        &self.pending_images
    }
    /// Rebase only previously captured direct children when the owner session
    /// itself was renamed. The in-progress draft and marker IDs stay intact.
    pub(super) fn relocate_clipboard_paths(&mut self, previous: &Path, current: &Path) {
        use crate::interfaces::shared::clipboard_images::owned_image;
        for path in &mut self.pending_images {
            if path.parent() == Some(previous) {
                if let Some(name) = path.file_name() {
                    let next = current.join(name);
                    if owned_image(current, &next).is_some() {
                        *path = next;
                    }
                }
            }
        }
    }

    pub fn clear_images(&mut self) {
        self.pending_images.clear();
        self.image_markers.clear();
        self.image_identities.clear();
    }
    pub fn get_and_clear_images(&mut self) -> Vec<PathBuf> {
        self.image_markers.clear();
        self.image_identities.clear();
        std::mem::take(&mut self.pending_images)
    }

    /// Only intact, originally inserted labels in this draft authorize
    /// attachment. Text copied from history or typed by hand is just text.
    pub(super) fn draft_images(&self, buffer: &Buffer) -> Vec<&Path> {
        if self.pending_images.is_empty() {
            return Vec::new();
        }
        let present: HashSet<_> = buffer
            .markers()
            .filter_map(|(source, _)| match source {
                MarkerSource::Live(id) => Some(*id),
                MarkerSource::Recalled(_) => None,
            })
            .collect();
        self.image_markers
            .iter()
            .zip(&self.pending_images)
            .filter_map(|(id, path)| present.contains(id).then_some(path.as_path()))
            .collect()
    }
    pub fn mode_prefix(settings: &dyn SettingsPort, mode: &str) -> String {
        let (role, fallback) = match mode {
            "planning" => ("symbols.mode_planning", "▸"),
            "swarm" => ("symbols.mode_swarm", "▸"),
            _ => ("symbols.mode_agent", "›"),
        };
        let prefix = settings.get(role, fallback.into());
        let suffix = settings.get("symbols.echo_suffix", " ".into());
        format!(
            "{}{}",
            prefix.as_str().unwrap_or(fallback),
            suffix.as_str().unwrap_or(" ")
        )
    }
    /// Render a submitted prompt once, followed by one unstyled separator row.
    pub fn echo_submitted(
        settings: &dyn SettingsPort,
        text: &str,
        time: &str,
        mode: &str,
        prefix: &str,
        width: usize,
    ) -> String {
        Self::echo_submitted_with_links(settings, text, time, mode, prefix, width, &[]).text
    }
    pub(crate) fn echo_submitted_with_links(
        settings: &dyn SettingsPort,
        text: &str,
        time: &str,
        mode: &str,
        prefix: &str,
        width: usize,
        links: &[ImageLink],
    ) -> TranscriptBlock {
        if text.trim().is_empty() {
            return TranscriptBlock::default();
        }
        let hidden = hidden_positions(text);
        // Hiding a pasted-text placeholder digest changes byte coordinates.
        let links = if hidden.is_empty() { links } else { &[] };
        let text = text
            .chars()
            .enumerate()
            .filter_map(|(index, ch)| (!hidden.contains(&index)).then_some(ch))
            .collect::<String>();
        let prefix = format!("{prefix}{}", Self::mode_prefix(settings, mode));
        let mut block =
            render_echo_block_with_links(settings, &text, time, &prefix, width, true, links);
        block.text.push('\n');
        block
    }

    /// Apply the original accent and underline attributes to valid image
    /// placeholders, leaving literal text and malformed markers untouched.
    pub fn highlight_images<'a>(
        &self,
        input: &'a str,
        settings: &dyn SettingsPort,
        diagnostics: &dyn DiagnosticSink,
    ) -> Text<'a> {
        static MARKER: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"\[image[1-9][0-9]*\]").unwrap());
        if !MARKER.is_match(input) {
            return Text::from(input);
        }
        let accent = super::configuration::themes::t("accent", Some(settings)).and_then(|color| {
            if color == "default" {
                Ok(Color::Reset)
            } else {
                crate::infrastructure::configuration::ui::rgb(&color)
                    .map(|[r, g, b]| Color::Rgb(r, g, b))
                    .ok_or_else(|| format!("invalid color: {color}"))
            }
        });
        let accent = match accent {
            Ok(accent) => {
                self.image_highlighter_failed.set(false);
                Style::default()
                    .fg(accent)
                    .add_modifier(Modifier::UNDERLINED)
            }
            Err(error) => {
                if !self.image_highlighter_failed.replace(true) {
                    diagnostics.record(
                        "debug",
                        "prompt.image_highlighter_failed",
                        "Terminal prompt operation failed",
                        json!({"error":error,"error_type":"InvalidStyle"})
                            .as_object()
                            .unwrap(),
                    );
                }
                return Text::from(input);
            }
        };
        Text::from(
            input
                .split('\n')
                .map(|row| {
                    let mut end = 0;
                    let mut spans = Vec::new();
                    for item in MARKER.find_iter(row) {
                        if end < item.start() {
                            spans.push(Span::raw(&row[end..item.start()]));
                        }
                        spans.push(Span::styled(item.as_str(), accent));
                        end = item.end();
                    }
                    if end < row.len() {
                        spans.push(Span::raw(&row[end..]));
                    }
                    Line::from(spans)
                })
                .collect::<Vec<_>>(),
        )
    }

    pub fn clipboard_image_path(session_location: &Path) -> PathBuf {
        session_location.join("clipboard_images")
    }
}

/// Input echo shares its color/padding with history; only live echo wraps
/// graphemes before output, as the original history renderer writes raw rows.
pub(super) fn render_echo_block(
    settings: &dyn SettingsPort,
    text: &str,
    time: &str,
    prefix: &str,
    width: usize,
    wrap: bool,
) -> String {
    render_echo_block_with_links(settings, text, time, prefix, width, wrap, &[]).text
}
pub(super) fn render_echo_block_with_links(
    settings: &dyn SettingsPort,
    text: &str,
    time: &str,
    prefix: &str,
    width: usize,
    wrap: bool,
    links: &[ImageLink],
) -> TranscriptBlock {
    let width = width.max(1);
    let color = |role| {
        settings
            .get(&format!("colors.{role}"), serde_json::Value::Null)
            .as_str()
            .unwrap_or_default()
            .to_owned()
    };
    let bg = color("bg_input");
    let background = (bg.starts_with('#') && bg.len() == 7)
        .then(|| ansi_24bit(&bg).ok().map(|s| s.replacen("38;", "48;", 1)))
        .flatten();
    let sgr = |role| {
        let mut codes = ansi_24bit(&color(role))
            .ok()
            .into_iter()
            .collect::<Vec<_>>();
        codes.extend(background.iter().cloned());
        if codes.is_empty() {
            String::new()
        } else {
            format!("\x1b[{}m", codes.join(";"))
        }
    };
    let safe = |s: &str| {
        s.replace('\x1b', "␛")
            .replace('\r', "\\r")
            .chars()
            .filter(|&ch| !ch.is_control() || ch == '\t')
            .collect::<String>()
    };
    let blank = " ".repeat(width);
    let mut out = background.as_ref().map_or_else(
        || format!("{blank}\n"),
        |bg| format!("\x1b[{bg}m{blank}\x1b[0m\n"),
    );
    let strong = ansi_style("strong", Some(settings)).unwrap_or_default();
    let fg = sgr("fg_primary");
    let mut block = TranscriptBlock::default();
    let mut source_start = 0;
    let mut row_number = 1; // Colored blank row before the prompt.
    for (index, line) in text.split('\n').enumerate() {
        let first = safe(if index == 0 { prefix } else { "" });
        let body = format!("{first}{}", safe(line));
        let here: Vec<_> = links
            .iter()
            .filter_map(|link| {
                let start = link.start.checked_sub(source_start)?;
                let end = start.checked_add(link.label.len())?;
                if line.get(start..end)? != link.label {
                    return None;
                }
                let at = first.len() + safe(line.get(..start)?).len();
                Some((at, link))
            })
            .collect();
        let rows = if wrap {
            wrap_visible_groups(
                &body,
                width,
                here.iter().map(|&(at, link)| (at, link.label.len())),
            )
        } else {
            vec![body]
        };
        let mut row_start = 0;
        for row in rows {
            out.push_str(&strong);
            out.push_str(&fg);
            let mut written = 0;
            for &(at, link) in &here {
                if let Some(at) = at.checked_sub(row_start) {
                    if row.get(at..at + link.label.len()) == Some(link.label.as_str()) {
                        let column = visible_width(&row[..at]);
                        block.link(row_number, column, &link.label, link.target.clone());
                        out.push_str(&row[written..at]);
                        out.push_str("\x1b[4m");
                        out.push_str(&link.label);
                        out.push_str("\x1b[24m");
                        written = at + link.label.len();
                    }
                }
            }
            row_start += row.len();
            row_number += 1;
            let pad = " ".repeat(width.saturating_sub(visible_width(&row)));
            out.push_str(&row[written..]);
            out.push_str(&pad);
            out.push_str("\x1b[0m\n");
        }
        source_start += line.len() + 1;
    }
    if !time.is_empty() {
        let time = safe(time);
        let pad = " ".repeat(width.saturating_sub(visible_width(&time)));
        out.push_str(&format!("{}{pad}{time}\x1b[0m\n", sgr("dim_alt")));
    }
    block.text = out;
    block
}

// Hide only the hash suffix generated by supported paste labels. A
// bracketed issue number or a literal code sample must remain visible.
static PASTE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\[(?:Pasted [0-9]+ (?:chars?|characters)|Вставлено [0-9]+ символ(?:а|ов)?) #[0-9a-f]{16}\]").unwrap()
});

/// Never derive a direct command from a collapsed or transformed draft.
/// Even a literal paste label hides its digest when rendered.
pub(super) fn visible_command(raw: &str, submitted: &str) -> bool {
    raw == submitted && !PASTE.is_match(raw) && !raw.chars().any(|ch| {
        (ch.is_control() && !matches!(ch, '\n' | '\t'))
            || matches!(ch, '\u{061c}' | '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
    })
}

pub fn hidden_positions(text: &str) -> BTreeSet<usize> {
    let mut hidden = BTreeSet::new();
    let mut previous = 0;
    let mut chars = 0;
    for label in PASTE.find_iter(text) {
        chars += text[previous..label.end()].chars().count();
        hidden.extend(chars - 19..chars - 1);
        previous = label.end();
    }
    hidden
}

/// Character (not byte) coordinates in the raw buffer and rendered marker.
pub struct PasteMarkerDisplay {
    pub text: String,
    source_to_display: Vec<usize>,
    display_to_source: Vec<usize>,
}

impl PasteMarkerDisplay {
    pub fn new(text: &str) -> Self {
        Self::with_hidden(text, &hidden_positions(text))
    }

    fn with_hidden(text: &str, hidden: &BTreeSet<usize>) -> Self {
        let mut shown = String::new();
        let mut source_to_display = Vec::new();
        let mut display_to_source = Vec::new();
        for (i, ch) in text.chars().enumerate() {
            source_to_display.push(display_to_source.len());
            if !hidden.contains(&i) {
                display_to_source.push(i);
                shown.push(ch);
            }
        }
        let raw_len = source_to_display.len();
        source_to_display.push(display_to_source.len());
        display_to_source.push(raw_len);
        Self {
            text: shown,
            source_to_display,
            display_to_source,
        }
    }

    pub fn source_to_display(&self, index: usize) -> usize {
        self.source_to_display[index]
    }

    pub fn display_to_source(&self, index: usize) -> usize {
        self.display_to_source[index]
    }
}

pub fn prompt_display_buffer(buffer: &Buffer) -> Option<Buffer> {
    let hidden = hidden_positions(buffer.text());
    if hidden.is_empty() {
        return None;
    }
    let shown = PasteMarkerDisplay::with_hidden(buffer.text(), &hidden);
    let cursor = shown.source_to_display(buffer.cursor_position());
    let mut out = Buffer::from_text(shown.text);
    out.set_cursor_position(cursor);
    out.suggestion = buffer.suggestion.clone();
    Some(out)
}
