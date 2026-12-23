pub const COMPLETION_MIN_COLUMNS: usize = 8;

/// Keep a one-row margin when scrolling the completion list
pub(super) fn completion_scroll(
    previous: usize,
    selected: usize,
    count: usize,
    height: usize,
) -> usize {
    if height == 0 || count <= height {
        return 0;
    }
    let selected = selected.min(count - 1);
    let margin = 1.min(height / 2);
    let above = selected.saturating_sub(margin);
    let below = (selected + 1 + margin.min(count - 1 - selected)).saturating_sub(height);
    // Prefer the bottom margin when both margins cannot fit
    previous.min(count - height).min(above).max(below)
}

/// Fixed rows requested by the shell controls at the current viewport size.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct FixedLayout {
    pub top_gap: usize,
    pub queued: usize,
    pub frame: usize,
    pub status: usize,
    pub input: usize,
    pub mascot_answer: usize,
    pub overlay: usize,
    pub below: usize,
}
impl FixedLayout {
    pub fn surrounding_height(&self) -> usize {
        self.top_gap + self.queued + self.status + self.frame + self.below + 1
    }
    pub fn fixed_layout_rows(&self) -> usize {
        self.surrounding_height() + self.input + self.mascot_answer + self.overlay
    }
    pub fn completion_height_limit(&self, rows: usize, columns: usize) -> usize {
        if columns < COMPLETION_MIN_COLUMNS {
            return 0;
        }
        let lift = rows
            .div_ceil(2)
            .saturating_sub(self.input + 1 + self.below + 1);
        lift.min(rows.saturating_sub(self.fixed_layout_rows() + 1))
    }
    pub fn dynamic_row_budget(
        &self,
        rows: usize,
        columns: usize,
        has_completions: bool,
        is_done: bool,
    ) -> usize {
        let mut available = rows.saturating_sub(self.fixed_layout_rows());
        if has_completions && !is_done {
            let height = self.completion_height_limit(rows, columns);
            if height != 0 {
                available = available.saturating_sub(height + 1);
            }
        }
        available
    }
}

use super::{
    agent::tool_view::ansi_rows_for_panel,
    configuration::themes::terminal_class,
    constants::{BAR_EMPTY_END, BAR_EMPTY_START, BAR_FILLED_END, BAR_FILLED_START},
    overlay::Overlay,
    rendering::{strip_sgr, Renderable, RichBridge},
    text_layout::{clip_visible, visible_width},
};
use crate::{core::ports::settings::SettingsPort, infrastructure::configuration::ui::rgb};
use ratatui::{
    style::{Color, Style},
    text::{Line, Span, Text},
};
#[derive(PartialEq)]
struct OverlayFrameKey {
    overlay: usize,
    version: Option<serde_json::Value>,
    frame: Option<i64>,
    width: u16,
    budget: u16,
    cursor: usize,
    theme: serde_json::Value,
    language: serde_json::Value,
}

/// Reuse stable overlay presentation until its owner, viewport, version, or
/// theme changes. Volatile overlays can reuse only within one frame.
#[derive(Default)]
pub struct OverlayRenderCache(Option<(OverlayFrameKey, Text<'static>)>);

impl OverlayRenderCache {
    pub fn clear(&mut self) {
        self.0 = None;
    }

    #[allow(clippy::too_many_arguments)]
    pub fn render(
        &mut self,
        overlay: &dyn Overlay,
        bridge: &RichBridge,
        settings: &dyn SettingsPort,
        width: u16,
        budget: u16,
        cursor: usize,
        frame: i64,
    ) -> Text<'static> {
        let version = overlay.version();
        let key = OverlayFrameKey {
            overlay: overlay as *const dyn Overlay as *const () as usize,
            frame: version.is_none().then_some(frame),
            version,
            width,
            budget,
            cursor,
            theme: settings.get("appearance_revision", serde_json::Value::Null),
            language: settings.get("language", serde_json::Value::Null),
        };
        if let Some((previous, cached)) = &self.0 {
            if *previous == key {
                return cached.clone();
            }
        }
        let text = match overlay.render(width) {
            Renderable::Styled(text) => Text {
                style: text.style,
                alignment: text.alignment,
                lines: text
                    .lines
                    .into_iter()
                    .map(|row| Line {
                        style: row.style,
                        alignment: row.alignment,
                        spans: row
                            .spans
                            .into_iter()
                            .map(|span| Span::styled(span.content.into_owned(), span.style))
                            .collect(),
                    })
                    .collect(),
            },
            rendering => Text::from(ansi_rows_for_panel(&bridge.to_ansi(&rendering, width))),
        };
        self.0 = Some((key, text.clone()));
        text
    }
}

/// The active theme owns input ink; leave terminal background inheritance intact.
pub fn input_style(settings: &dyn SettingsPort) -> Style {
    settings
        .get("colors.fg_primary", serde_json::Value::Null)
        .as_str()
        .and_then(rgb)
        .map(|[r, g, b]| Style::default().fg(Color::Rgb(r, g, b)))
        .unwrap_or_default()
}

/// Keep the status frame width in terminal columns, not encoded bytes.
/// Color only the in-band progress bar; presentation markers never reach the tty.
pub fn status_fragments(text: &str, width: usize, settings: &dyn SettingsPort) -> Line<'static> {
    status_line(text, width, settings, false, false)
}

/// A recalled queue count replaces the status while the earlier draft is edited.
pub fn recalled_status_fragments(
    text: &str,
    width: usize,
    settings: &dyn SettingsPort,
) -> Line<'static> {
    status_line(text, width, settings, false, true)
}

/// A status-preview overlay retains all enabled groups, including on narrow screens.
pub fn status_preview_line(text: &str, width: usize, settings: &dyn SettingsPort) -> Line<'static> {
    status_line(text, width, settings, true, false)
}

fn status_line(
    text: &str,
    width: usize,
    settings: &dyn SettingsPort,
    wraps: bool,
    recalled: bool,
) -> Line<'static> {
    let get = |key: &str, default: &str| {
        settings
            .get(key, default.into())
            .as_str()
            .unwrap_or(default)
            .to_owned()
    };
    let themed = |key: &str, fallback: Color| {
        rgb(&get(key, "")).map_or(fallback, |[r, g, b]| Color::Rgb(r, g, b))
    };
    let horizontal = get("symbols.horizontal", "─");
    let styles = settings.get("terminal_styles", serde_json::Value::Null);
    let frame = terminal_class(
        &styles,
        "frame",
        Style::default().fg(themed("colors.muted", Color::DarkGray)),
    );
    let status = if recalled {
        terminal_class(&styles, "queue.summary", input_style(settings))
    } else {
        terminal_class(&styles, "status", input_style(settings))
    };
    if text.is_empty() {
        return Line::styled(horizontal.repeat(width), frame);
    }
    let head = get("symbols.status_prefix", "─ ");
    let mut parts = vec![Span::styled(head, frame)];
    let split = || -> Option<(&str, &str, &str, &str)> {
        let (before, rest) = text.split_once(BAR_FILLED_START)?;
        let (fill, rest) = rest.split_once(BAR_FILLED_END)?;
        let (_, rest) = rest.split_once(BAR_EMPTY_START)?;
        let (empty, after) = rest.split_once(BAR_EMPTY_END)?;
        Some((before, fill, empty, after))
    };
    if let Some((before, fill, empty, after)) = split() {
        let fill_color = fill
            .strip_prefix("\x1b[38;2;")
            .and_then(|s| s.split_once('m'))
            .and_then(|(rgb, _)| {
                let rgb = rgb
                    .split(';')
                    .map(str::parse::<u8>)
                    .collect::<Result<Vec<_>, _>>()
                    .ok()?;
                match rgb.as_slice() {
                    [r, g, b] => Some(Color::Rgb(*r, *g, *b)),
                    _ => None,
                }
            })
            .unwrap_or_else(|| themed("colors.success", Color::Green));
        let filled = terminal_class(&styles, "bar-filled", status).fg(fill_color);
        let empty_style = terminal_class(&styles, "bar-empty", frame);
        parts.extend([
            Span::styled(strip_sgr(before), status),
            Span::styled(strip_sgr(fill), filled),
            Span::styled(strip_sgr(empty), empty_style),
            Span::styled(strip_sgr(after), status),
        ]);
    } else {
        let plain = strip_sgr(text);
        let take = width.saturating_sub(visible_width(&parts[0].content));
        let text = if wraps {
            plain
        } else {
            clip_visible(&plain, take, &get("symbols.ellipsis", "…"))
        };
        parts.push(Span::styled(text, status));
    }
    let taken = parts.iter().map(|p| p.width()).sum::<usize>() + 1;
    parts.push(Span::styled(
        format!(" {}", horizontal.repeat(width.saturating_sub(taken))),
        frame,
    ));
    Line::from(parts)
}
