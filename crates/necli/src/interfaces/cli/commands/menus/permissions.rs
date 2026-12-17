use super::super::definitions::contracts::{CommandUi, MenuItem};
use super::_style::{confirm_delete, facts_line};
use crate::{
    application::tools::service::ToolService,
    core::ports::{frontend_settings::PermissionSettings, settings::SettingsPort},
    interfaces::shared::localization::Localization,
};
use serde_json::{json, Value};

use crate::interfaces::cli::ui::{
    configuration::legacy_read::current_ui_settings,
    menu::{cell, row_avail},
    overlay::{Overlay, OverlayProperties},
    overlays::{
        catalog_frame, color_role, menu_item_divider, menu_row, scroll_window, search_surface,
        symbol, ChoiceOverlay, ChoiceRequest,
    },
    rendering::Renderable,
    text_layout::{clip_visible, visible_width},
};
use crossterm::event::Event;
use ratatui::{
    style::Stylize,
    text::{Line, Span, Text},
};
use std::cell::Cell;

fn tr(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}

struct PermissionMenu {
    select: ChoiceOverlay,
    title: String,
    facts: String,
    items: Vec<MenuItem>,
    catalog: bool,
    state: String,
    query: String,
    cursor: Cell<usize>,
    rows: Cell<usize>,
    footer: String,
    search_footer: String,
}
impl PermissionMenu {
    fn new(request: ChoiceRequest, state: String, footer: String, search_footer: String) -> Self {
        let catalog = request.search;
        let (title, facts, items) = (
            request.title.clone(),
            request.subtitle.clone(),
            request.items.clone(),
        );
        Self {
            select: ChoiceOverlay::new_compact(request),
            title,
            facts,
            items,
            catalog,
            state,
            query: String::new(),
            cursor: Cell::new(0),
            rows: Cell::new(22),
            footer,
            search_footer,
        }
    }

    fn columns<'a>(&'a self, index: usize, settings: &dyn SettingsPort) -> (String, &'a str) {
        let item = &self.items[index];
        if item.is_separator() || !self.catalog {
            return (String::new(), &item.label);
        }
        let icon = match item.value.as_str() {
            "allow" => symbol(settings, "menu_icons.allow", "✓"),
            "deny" => symbol(settings, "menu_icons.deny", "✗"),
            "ask" => symbol(settings, "menu_icons.unknown", "·"),
            _ => {
                let (icon, label) = item.label.split_once(' ').unwrap_or(("", &item.label));
                return (icon.into(), label);
            }
        };
        (icon, &item.label)
    }

    fn decision_tone(settings: &dyn SettingsPort, state: &str) -> &'static str {
        match settings
            .get(&format!("menu_permission_roles.{state}"), Value::Null)
            .as_str()
        {
            Some("success") => "success",
            Some("error") => "error",
            Some("accent") => "accent",
            Some("warning") => "warning",
            Some("muted") => "muted",
            Some("dim_text" | "dim") => "dim_text",
            _ => match state {
                "allow" => "success",
                "deny" => "error",
                _ => "dim_text",
            },
        }
    }

    fn render_menu(&self, width: usize, settings: &dyn SettingsPort) -> Vec<Line<'static>> {
        let outer = if self.catalog {
            let from_items = self
                .items
                .iter()
                .enumerate()
                .map(|(i, item)| {
                    let (icon, label) = self.columns(i, settings);
                    [
                        icon.as_str(),
                        label,
                        item.hint.as_str(),
                        item.value.as_str(),
                    ]
                    .into_iter()
                    .map(visible_width)
                    .sum::<usize>()
                        + 20
                })
                .max()
                .unwrap_or_default();
            width.min(from_items.max(visible_width(&self.title) + 8).max(32) + 8)
        } else {
            width
        }
        .max(4);
        let width = outer.saturating_sub(if self.catalog { 4 } else { 0 });
        let height = self.rows.get().saturating_sub(3).max(3);
        let dim = color_role(settings, "dim_text");
        let accent = color_role(settings, "accent");
        let indent = settings
            .get("spacing.menu_indent", 2.into())
            .as_u64()
            .unwrap_or(2) as usize;
        let indices = self.select.displayed_indices();
        let show_search = self.catalog || !self.query.is_empty();
        let mut lines = vec![];
        if !self.catalog {
            // Reserve the header until the clipped row count is known.
            lines.push(Line::default());
        }
        if !self.facts.is_empty() {
            lines.push(Line::styled(
                format!(
                    "  {}",
                    clip_visible(&self.facts, width.saturating_sub(5), "…")
                ),
                dim,
            ));
        }
        if !lines.is_empty() {
            lines.push(Line::default());
        }
        if show_search {
            lines.push(search_surface(
                &self.query,
                self.cursor.get(),
                &tr(settings, "menu.card_search"),
                width,
                settings,
            ));
            if self.catalog {
                lines.push(Line::default());
            }
        }
        if indices.is_empty() {
            lines.push(Line::styled(
                format!("  {}", tr(settings, "common.no_data")),
                dim,
            ));
        }
        let (mut icons, mut labels, mut badges) = (0, 1, 0);
        for &i in indices {
            if !self.items[i].is_separator() {
                let (icon, label) = self.columns(i, settings);
                icons = icons.max(visible_width(&icon));
                labels = labels.max(visible_width(label));
                badges = badges.max(visible_width(&self.items[i].value));
            }
        }
        let free = row_avail(width, &"x".repeat(icons), settings);
        let fixed = if badges > 0 { badges + 2 } else { 0 };
        let cap = (free / 2).max(24);
        let hint = free.saturating_sub(fixed + labels.min(cap) + 2);
        let hint = if hint >= 8 { hint } else { 0 };
        let labels = labels.min(
            free.saturating_sub(fixed + if hint > 0 { hint + 2 } else { 0 })
                .max(8),
        );
        let active = self.select.selected();
        let cursor = indices
            .iter()
            .position(|i| Some(*i) == active)
            .unwrap_or_default();
        let budget = if self.catalog {
            height.saturating_sub(2 + lines.len()).max(1)
        } else {
            let room = self.rows.get().max(4);
            if !self.facts.is_empty() && room.saturating_sub(lines.len()) < indices.len().min(5) {
                lines.remove(1);
            }
            room.saturating_sub(lines.len()).max(1)
        };
        let (first, last, above, below) = scroll_window(indices.len(), cursor, budget);
        if !self.catalog {
            let title = clip_visible(&self.title, width.saturating_sub(34).max(8), "…");
            let pickable = |i: &&usize| !self.items[**i].is_separator();
            let count = indices.iter().filter(pickable).count();
            let counter = if count >= 8 || above + below > 0 {
                let position = indices.iter().take(cursor + 1).filter(pickable).count();
                format!("{position}/{count}")
            } else {
                String::new()
            };
            let right = visible_width(&self.state)
                + counter.len()
                + 2 * usize::from(!self.state.is_empty() && !counter.is_empty());
            let of_title = indent + visible_width(&title);
            let fill = if right > 0 {
                width.saturating_sub(of_title + right + 1).max(2)
            } else {
                0
            };
            let mut header = Line::from(vec![
                Span::styled(format!("{}{title}", " ".repeat(indent)), accent.bold()),
                Span::raw(" ".repeat(fill)),
                Span::styled(
                    self.state.clone(),
                    color_role(
                        settings,
                        match Self::decision_tone(settings, &self.state) {
                            "error" => "muted",
                            role => role,
                        },
                    ),
                ),
            ]);
            if !counter.is_empty() {
                if !self.state.is_empty() {
                    header.push_span(Span::raw("  "));
                }
                header.push_span(Span::styled(counter, dim));
            }
            lines[0] = header;
        }
        let more = |n: usize, up: bool| {
            let glyph = symbol(
                settings,
                if up {
                    "symbols.input_tokens"
                } else {
                    "symbols.output_tokens"
                },
                if up { "↑" } else { "↓" },
            );
            let text = Localization::new(settings)
                .t("shell.more_lines", json!({"n":n}).as_object().unwrap())
                .unwrap_or_else(|_| format!("{n} more lines"));
            Line::styled(format!("    {glyph} {text}"), dim)
        };
        if above > 0 {
            lines.push(more(above, true));
        }
        for (pos, &i) in indices.iter().enumerate().take(last).skip(first) {
            let item = &self.items[i];
            if item.is_separator() {
                lines.push(menu_item_divider(item, pos, indices.len(), width, settings));
                continue;
            }
            let (icon, label) = self.columns(i, settings);
            let chosen = active == Some(i);
            let action = self.catalog && item.value.is_empty();
            let role = Self::decision_tone(settings, &item.value);
            let tone = color_role(settings, role);
            let mark_tone = if action && chosen {
                color_role(settings, "fg_primary")
            } else {
                tone
            };
            let badge_tone = if role == "error" { dim } else { tone };
            let mut cells = vec![];
            if icons > 0 {
                cells.push(Span::styled(
                    format!("{} ", cell(&icon, icons, "left")),
                    mark_tone,
                ));
            }
            cells.push(Span::styled(
                cell(label, labels, "left"),
                if action {
                    accent.bold()
                } else {
                    color_role(settings, "fg_primary")
                },
            ));
            if hint > 0 {
                cells.push(Span::styled(
                    format!("  {}", cell(&item.hint, hint, "left")),
                    dim,
                ));
            }
            if badges > 0 {
                cells.push(Span::styled(
                    format!("  {}", cell(&item.value, badges, "right")),
                    badge_tone,
                ));
            }
            lines.push(menu_row(cells, width, chosen, indent, settings));
        }
        if below > 0 {
            lines.push(more(below, false));
        }
        if self.catalog {
            catalog_frame(&self.title, "", lines, outer, height, settings)
        } else {
            lines
        }
    }
}
impl Overlay for PermissionMenu {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: true,
            expand_height: self.catalog,
            restore_input_to_bottom: self.catalog,
            ..OverlayProperties::default()
        }
    }
    fn hint_follows_body(&self) -> bool {
        self.catalog
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn hint(&self) -> &str {
        if self.catalog {
            &self.search_footer
        } else if !self.query.is_empty() {
            self.search_footer.trim_start()
        } else {
            self.footer.trim_start()
        }
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.rows.set(rows);
        self.cursor.set(cursor);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(Text::from(
            self.render_menu(width.into(), current_ui_settings().as_ref()),
        ))
    }
    fn is_finished(&self) -> bool {
        self.select.is_finished()
    }
    fn version(&self) -> Option<Value> {
        Some(json!([
            self.select.version(),
            self.rows.get(),
            self.cursor.get(),
            self.query
        ]))
    }
    fn take_reset_text(&mut self) -> bool {
        self.select.take_reset_text()
    }
    fn on_text_changed(&mut self, text: &str) {
        self.query = text.into();
        self.select.on_text_changed(text);
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        if key == "enter" && self.select.displayed_indices().is_empty() {
            return true;
        }
        self.select.handle_key(key, event)
    }
}

enum PermissionPage {
    Catalog { cursor: usize },
    Detail { state: String },
    Scope,
}

async fn choose_permission(
    ui: &dyn CommandUi,
    settings: &dyn SettingsPort,
    title: String,
    facts: String,
    items: Vec<MenuItem>,
    page: PermissionPage,
) -> Option<usize> {
    let (selected, catalog, state) = match page {
        PermissionPage::Catalog { cursor } => (cursor, true, String::new()),
        PermissionPage::Detail { state } => (0, false, state),
        PermissionPage::Scope => (0, false, String::new()),
    };
    let sep = symbol(settings, "symbols.separator", " · ");
    let hints =
        ["menu.card_select", "menu.card_confirm", "menu.card_cancel"].map(|s| tr(settings, s));
    let footer = format!("  {}", hints.join(&sep));
    let search = format!(
        "  {}{}{}",
        tr(settings, "menu.card_search"),
        sep,
        hints.join(&sep)
    );
    ui.choose_local(
        title,
        facts,
        items,
        selected,
        catalog,
        Box::new(move |request| Box::new(PermissionMenu::new(request, state, footer, search))),
    )
    .await
}

async fn tool_detail_menu(
    tool: &str,
    permissions: &dyn PermissionSettings,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let localization = Localization::new(settings);
    let tr = |key: &str| {
        localization
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    };
    let state = permissions.get_decision(tool);
    let scope = permissions
        .get_scope(tool)
        .map(|scope| tr(&format!("perms.scope.{scope}")))
        .unwrap_or_default();
    let entries = [
        (
            "perms.allow_session_long",
            "perms.allow_session_hint_short",
            "allow",
            "session",
        ),
        (
            "perms.allow_process_long",
            "perms.allow_process_hint_short",
            "allow",
            "process",
        ),
        (
            "perms.allow_forever_long",
            "perms.allow_forever_hint_short",
            "allow",
            "forever",
        ),
        ("perms.deny_session_long", "", "deny", "session"),
        ("perms.deny_forever_long", "", "deny", "forever"),
        ("perms.reset_one", "perms.reset_one_hint", "", ""),
    ];
    let items = entries
        .iter()
        .map(|(label, hint, _, _)| MenuItem {
            label: tr(label),
            hint: if hint.is_empty() {
                String::new()
            } else {
                tr(hint)
            },
            value: String::new(),
        })
        .collect();
    let text = localization.t(
        "perms.detail_title",
        json!({"name":tool}).as_object().unwrap(),
    )?;
    let subtitle = facts_line(&[&text, &scope], settings);
    let Some(choice) = choose_permission(
        ui,
        settings,
        tool.into(),
        subtitle,
        items,
        PermissionPage::Detail { state },
    )
    .await
    else {
        return Ok(());
    };
    if let Some((_, _, decision, scope)) = entries.get(choice) {
        if decision.is_empty() {
            permissions.reset_tool(tool)?;
        } else {
            permissions.set_decision(tool, decision, scope)?;
        }
    }
    Ok(())
}

pub async fn permissions_interactive(
    permissions: &dyn PermissionSettings,
    tools: &ToolService,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let localization = Localization::new(settings);
    let tr = |key: &str| {
        localization
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    };
    let mut cursor = 0;
    loop {
        let names = tools
            .list_tools(false)
            .iter()
            .filter_map(|tool| tool.get("name").and_then(Value::as_str).map(str::to_owned))
            .filter(|name| !matches!(name.as_str(), "finish" | "compress_history" | "poll"))
            .collect::<Vec<_>>();
        let mut counts = [0usize; 3];
        let mut items = names
            .iter()
            .map(|name| {
                let decision = permissions.get_decision(name);
                let scope = permissions
                    .get_scope(name)
                    .map(|scope| tr(&format!("perms.scope.{scope}")))
                    .unwrap_or_default();
                let index = match decision.as_str() {
                    "allow" => 0,
                    "deny" => 1,
                    _ => 2,
                };
                counts[index] += 1;
                MenuItem {
                    label: name.clone(),
                    hint: scope,
                    value: decision,
                }
            })
            .collect::<Vec<_>>();
        items.push(MenuItem::separator());
        items.extend(["allow_all", "reset_all"].map(|key| MenuItem {
            label: tr(&format!("perms.{key}")),
            hint: tr(&format!("perms.{key}_hint")),
            value: String::new(),
        }));
        let subtitle = facts_line(
            &[
                &format!("{} allow", counts[0]),
                &format!("{} deny", counts[1]),
                &format!("{} ask", counts[2]),
                &format!("{} tools", names.len()),
            ],
            settings,
        );
        let Some(choice) = choose_permission(
            ui,
            settings,
            tr("perms.title"),
            subtitle,
            items,
            PermissionPage::Catalog { cursor },
        )
        .await
        else {
            return Ok(());
        };
        cursor = choice;
        if choice == names.len() + 1 {
            let scopes = ["session", "process", "forever"];
            let entries = scopes
                .map(|scope| MenuItem {
                    label: tr(&format!("perms.scope_{scope}")),
                    hint: tr(&format!("perms.scope_{scope}_hint")),
                    value: String::new(),
                })
                .to_vec();
            if let Some(scope) = choose_permission(
                ui,
                settings,
                tr("perms.allow_all_title"),
                String::new(),
                entries,
                PermissionPage::Scope,
            )
            .await
            .and_then(|i| scopes.get(i))
            {
                permissions.set_decision("*", "allow", scope)?;
                for name in &names {
                    permissions.set_decision(name, "allow", scope)?;
                }
            }
        } else if choice == names.len() + 2 {
            if confirm_delete(tr("perms.reset_q"), settings, ui).await {
                permissions.reset_all()?;
            }
        } else if let Some(name) = names.get(choice) {
            tool_detail_menu(name, permissions, settings, ui).await?;
        }
    }
}

#[cfg(test)]
mod detail_tests {
    use super::*;

    #[test]
    fn permission_header_tracks_selection_when_scrolling() {
        let (response, _answer) = tokio::sync::oneshot::channel();
        let mut menu = PermissionMenu::new(
            ChoiceRequest {
                title: "read".into(),
                subtitle: "Settings: read".into(),
                items: (1..=6).map(|i| MenuItem::label(i.to_string())).collect(),
                selected: 0,
                search: false,
                response,
            },
            "ask".into(),
            String::new(),
            String::new(),
        );
        let settings = current_ui_settings();
        menu.set_viewport(7, 0);
        let header = || menu.render_menu(54, settings.as_ref())[0].to_string();
        assert_eq!(header(), format!("  read{}ask  1/6", " ".repeat(39)));
        assert!(menu.handle_key("down", None));
        assert!(menu.render_menu(54, settings.as_ref())[0]
            .to_string()
            .ends_with("ask  2/6"));
        menu.set_viewport(20, 0);
        assert!(menu.render_menu(54, settings.as_ref())[0]
            .to_string()
            .ends_with("ask"));
    }
}
