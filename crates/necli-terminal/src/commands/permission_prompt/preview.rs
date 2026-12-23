use super::{color_role, localize, PermissionRequest, SettingsPort};
use crate::{
    application::workspace_context::resolve_path,
    interfaces::cli::ui::text_layout::{clip_visible, wrap_visible},
};
use ratatui::{style::Stylize, text::Line};
use serde_json::{json, Value};
use std::{
    cell::{Cell, RefCell},
    fs,
    io::{ErrorKind, Read},
};

pub(super) enum Previous {
    New,
    Text(String),
    Unreadable,
    Unknown,
}

impl Previous {
    pub(super) fn capture(request: &PermissionRequest) -> Self {
        if request.operation != "create_file" {
            return Self::Unknown;
        }
        let Some(path) = request.parameters.get("path").and_then(Value::as_str) else {
            return Self::Unknown;
        };
        let Ok(path) = resolve_path(path, None) else {
            return Self::Unknown;
        };
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(e) if e.kind() == ErrorKind::NotFound => return Self::New,
            Err(_) => return Self::Unknown,
        };
        const MAX_PREVIOUS_BYTES: u64 = 1024 * 1024;
        if !meta.is_file() || meta.len() > MAX_PREVIOUS_BYTES {
            return Self::Unreadable;
        }
        let mut text = String::new();
        match fs::File::open(path)
            .and_then(|file| file.take(MAX_PREVIOUS_BYTES + 1).read_to_string(&mut text))
        {
            Ok(size) if size as u64 <= MAX_PREVIOUS_BYTES && !text.contains('\0') => {
                Self::Text(text)
            }
            _ => Self::Unreadable,
        }
    }
}

fn printable(text: &str) -> String {
    let mut out = String::new();
    for c in text.chars() {
        if c.is_control() || matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}') {
            out.extend(c.escape_debug());
        } else {
            out.push(c);
        }
    }
    out
}

#[derive(Default)]
struct Body(Vec<(&'static str, String)>);

impl Body {
    fn add(&mut self, role: &'static str, prefix: &str, text: &str) {
        self.0.extend(
            text.split('\n')
                .map(|line| (role, format!("{prefix}{}", printable(line)))),
        );
    }

    fn change(&mut self, old: &str, new: &str, settings: &dyn SettingsPort) {
        let old: Vec<_> = old.split_inclusive('\n').collect();
        let new: Vec<_> = new.split_inclusive('\n').collect();
        let same = old.iter().zip(&new).take_while(|(a, b)| a == b).count();
        let tail = old[same..]
            .iter()
            .rev()
            .zip(new[same..].iter().rev())
            .take_while(|(a, b)| a == b)
            .count();
        for (role, prefix, lines) in [
            ("fg_primary", "  ", &new[..same]),
            ("error", "- ", &old[same..old.len() - tail]),
            ("success", "+ ", &new[same..new.len() - tail]),
            ("fg_primary", "  ", &new[new.len() - tail..]),
        ] {
            for line in lines {
                if let Some(text) = line.strip_suffix('\n') {
                    self.add(role, prefix, text);
                } else {
                    self.add(role, prefix, line);
                    if old.last().is_some_and(|s| s.ends_with('\n'))
                        != new.last().is_some_and(|s| s.ends_with('\n'))
                    {
                        self.add("dim_text", "", &localize(settings, "perm.no_newline"));
                    }
                }
            }
        }
    }
}

pub(super) struct Preview {
    title: String,
    body: Body,
    wrapped: RefCell<(usize, Vec<(&'static str, String)>)>,
    offset: Cell<usize>,
    page: Cell<usize>,
    pub(super) expanded: bool,
}

impl Preview {
    pub(super) fn new(
        request: PermissionRequest,
        previous: Previous,
        settings: &dyn SettingsPort,
    ) -> Self {
        let t = |key| localize(settings, key);
        let mut title = printable(&request.operation);
        let mut body = Body::default();
        let args = request.parameters;
        let command = args.get("command").and_then(Value::as_str);
        for resource in &request.resources {
            if request.operation != "shell" || command != Some(resource) {
                body.add("accent", "", resource);
            }
        }
        if request.resources.is_empty()
            && matches!(request.operation.as_str(), "create_file" | "patch_file")
        {
            if let Some(path) = args.get("path").and_then(Value::as_str) {
                body.add("accent", "", path);
            }
        }
        for fact in request.risk.facts {
            body.add("warning", "", &fact);
        }
        match (
            request.operation.as_str(),
            args.get("content"),
            args.get("patches"),
            command,
        ) {
            ("create_file", Some(Value::String(content)), _, _) => {
                let action = match &previous {
                    Previous::New => "perm.create",
                    Previous::Text(_) | Previous::Unreadable => "perm.overwrite",
                    Previous::Unknown => "perm.unknown_target",
                };
                title = format!("{} · {title}", t(action));
                if matches!(previous, Previous::Unreadable) {
                    body.add("warning", "", &t("perm.no_comparison"));
                }
                if content.is_empty() {
                    body.add("warning", "", &t("perm.empty_file"));
                }
                if let Previous::Text(old) = previous {
                    body.change(&old, content, settings);
                } else if !content.is_empty() {
                    body.add("success", "+ ", content);
                }
            }
            ("patch_file", _, Some(Value::Array(patches)), _) => {
                for (i, patch) in patches.iter().enumerate() {
                    body.add(
                        "accent",
                        "",
                        &format!("{} {}/{}", t("perm.patch"), i + 1, patches.len()),
                    );
                    body.change(
                        patch["find"].as_str().unwrap_or_default(),
                        patch["replace"].as_str().unwrap_or_default(),
                        settings,
                    );
                }
            }
            ("shell", _, _, Some(command)) => {
                if args.get("background") == Some(&Value::Bool(true)) {
                    title.push_str(&format!(" · {}", t("perm.background")));
                }
                body.add("fg_primary", "", command);
            }
            _ => {
                for (name, value) in args {
                    if value
                        .as_str()
                        .is_some_and(|s| request.resources.iter().any(|r| r == s))
                        && name == "path"
                    {
                        continue;
                    }
                    let text = match value {
                        Value::String(s) => s,
                        other => other.to_string(),
                    };
                    body.add("fg_primary", "", &format!("{name}: {text}"));
                }
            }
        }
        Self {
            title,
            body,
            wrapped: RefCell::default(),
            offset: Cell::new(0),
            page: Cell::new(0),
            expanded: false,
        }
    }

    pub(super) fn render(
        &self,
        width: usize,
        rows: usize,
        settings: &dyn SettingsPort,
    ) -> Vec<Line<'static>> {
        let mut wrapped = self.wrapped.borrow_mut();
        let width = width.max(1);
        if wrapped.0 != width {
            let mut rows = Vec::new();
            if crate::interfaces::cli::ui::text_layout::visible_width(&self.title) > width {
                rows.extend(
                    wrap_visible(&self.title, width)
                        .into_iter()
                        .map(|line| ("accent", line)),
                );
            }
            for (role, text) in &self.body.0 {
                rows.extend(
                    wrap_visible(text, width)
                        .into_iter()
                        .map(|line| (*role, line)),
                );
            }
            *wrapped = (width, rows);
        }
        let body = &wrapped.1;
        let room = if self.expanded {
            rows
        } else {
            rows.saturating_sub(5).max(rows.min(4).saturating_sub(1))
        };
        let mut lines = Vec::new();
        let fg = |key| color_role(settings, key);
        if room > 0 {
            lines.push(Line::styled(
                clip_visible(&self.title, width, "…"),
                fg("accent").bold(),
            ));
        }
        let footer = room >= 3 && !body.is_empty();
        let page = room.saturating_sub(1 + usize::from(footer));
        self.page.set(page);
        let start = self.offset.get().min(body.len().saturating_sub(page));
        self.offset.set(start);
        let end = (start + page).min(body.len());
        for (role, text) in &body[start..end] {
            lines.push(Line::styled(text.clone(), fg(role)));
        }
        if footer {
            let key = if self.expanded {
                "perm.collapse"
            } else {
                "perm.expand"
            };
            let hint = format!(
                "{}–{end}/{}  PgUp/PgDn · Tab {}",
                start + 1,
                body.len(),
                localize(settings, key)
            );
            lines.push(Line::styled(clip_visible(&hint, width, ""), fg("dim_text")));
        }
        lines
    }

    pub(super) fn handle_key(&mut self, key: &str) -> bool {
        match key {
            "tab" if !self.body.0.is_empty() => self.expanded = !self.expanded,
            "escape" if self.expanded => self.expanded = false,
            "pageup" => self
                .offset
                .set(self.offset.get().saturating_sub(self.page.get())),
            "pagedown" => self
                .offset
                .set(self.offset.get().saturating_add(self.page.get())),
            "up" | "k" if self.expanded => self.offset.set(self.offset.get().saturating_sub(1)),
            "down" | "j" if self.expanded => self.offset.set(self.offset.get().saturating_add(1)),
            "home" if self.expanded => self.offset.set(0),
            "end" if self.expanded => self.offset.set(usize::MAX),
            _ => return self.expanded && key != "c-c",
        }
        true
    }

    pub(super) fn version(&self, selected: usize) -> Value {
        if !self.expanded && self.offset.get() == 0 {
            selected.into()
        } else {
            json!([selected, self.offset.get(), self.expanded])
        }
    }
}
