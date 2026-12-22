mod browse;
mod catalog;
mod render;
mod scenes;

use self::catalog::{Catalog, Group, Tab, Target, Topic};
use super::super::permission_prompt::PERMISSION_CHOICES;
use crate::{
    application::providers::service::ProviderService,
    core::ports::settings::SettingsPort,
    interfaces::cli::{
        commands::{
            command_dispatch::local_view_only,
            definitions::contracts::{CommandContext, MenuItem, SlashResult},
            slash,
        },
        ui::{
            overlay::{Overlay, OverlayProperties},
            overlays::localize,
            rendering::Renderable,
        },
    },
};
use crossterm::event::Event;
use std::{
    cell::Cell,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::sync::oneshot;

const MENUS: &[&str] = &[
    "/api",
    "/models",
    "/tools",
    "/permissions",
    "/sandbox",
    "/params",
    "/prompts",
    "/ui",
    "/keybinds",
    "/statusline",
    "/lang",
    "/web",
    "/proxy",
    "/helpers",
    "/agents",
    "/autoprune",
    "/mcp",
    "/lsp",
    "/tg",
    "/stats",
    "/git",
    "/skills",
];

#[derive(Default)]
enum Screen {
    #[default]
    Home,
    Index(Group),
    Lesson(Topic),
    Reference(Tab),
    Search(String),
}

#[derive(Default)]
struct View {
    screen: Screen,
    selected: usize,
    step: usize,
    offset: Cell<usize>,
}

#[derive(Default)]
struct Navigation {
    view: View,
    history: Vec<View>,
}

enum Probe {
    Idle,
    Pending(oneshot::Receiver<Result<usize, String>>),
    Complete(Result<usize, String>),
}

struct Guide {
    settings: Arc<dyn SettingsPort>,
    providers: Arc<ProviderService>,
    probe: Probe,
    catalog: Catalog,
    nav: Navigation,
    error: Option<String>,
    preview: bool,
    rows: Cell<usize>,
    cursor: Cell<usize>,
    page: Cell<usize>,
    maximum: Cell<usize>,
    replacement: Option<String>,
    animation: Option<Instant>,
    response: Option<oneshot::Sender<Option<usize>>>,
    resume: Option<oneshot::Sender<Navigation>>,
}

pub(in crate::interfaces::cli::commands) async fn interactive(
    context: &CommandContext,
) -> Result<SlashResult, String> {
    let mut nav = Navigation::default();
    let mut error = None;
    loop {
        let settings = context.settings.clone();
        let providers = context.providers.clone();
        let catalog = Catalog::new(settings.as_ref(), &providers.list_providers());
        let preview = local_view_only();
        let (resume, saved) = oneshot::channel();
        let choice = context
            .ui
            .choose_local(
                context.tr("help.overview_title"),
                context.tr("help.overview_hint"),
                MENUS.iter().map(|name| MenuItem::label(*name)).collect(),
                0,
                false,
                Box::new(move |request| {
                    Box::new(Guide {
                        settings,
                        providers,
                        probe: Probe::Idle,
                        catalog,
                        nav,
                        error,
                        preview,
                        rows: Cell::default(),
                        cursor: Cell::default(),
                        page: Cell::default(),
                        maximum: Cell::default(),
                        replacement: None,
                        animation: None,
                        response: Some(request.response),
                        resume: Some(resume),
                    })
                }),
            )
            .await;
        let Some(index) = choice else {
            return Ok(SlashResult::default());
        };
        nav = saved.await.map_err(|_| "Help navigation was interrupted")?;
        match slash::dispatch(MENUS[index], context.clone(), true).await {
            Ok(result) if result.switch_api.is_some() => return Ok(result),
            Ok(_) => error = None,
            Err(message) => error = Some(message),
        }
    }
}

impl Guide {
    fn current(&self) -> Option<Target> {
        let view = &self.nav.view;
        match view.screen {
            Screen::Home => Some(Target::Group(Group::ALL[view.selected])),
            Screen::Index(group) => Some(Target::Lesson(group.topics()[view.selected])),
            Screen::Lesson(topic) => Some(Target::Lesson(topic)),
            Screen::Reference(tab) => Some(Target::Entry(tab, view.selected)),
            Screen::Search(_) => self.catalog.matches.get(view.selected).copied(),
        }
    }

    fn open(&mut self, screen: Screen, selected: usize) {
        if let Screen::Search(query) = &screen {
            self.catalog.search(query);
        } else if matches!(self.nav.view.screen, Screen::Search(_)) {
            self.replacement = Some(String::new());
        }
        if self.animation.take().is_some() {
            self.nav.view.step = 0;
        }
        let previous = std::mem::replace(
            &mut self.nav.view,
            View {
                screen,
                selected,
                ..View::default()
            },
        );
        self.nav.history.push(previous);
    }

    fn back(&mut self) {
        self.animation = None;
        if let Some(mut view) = self.nav.history.pop() {
            match (&view.screen, &self.nav.view.screen) {
                (Screen::Index(_), Screen::Lesson(topic)) => view.selected = topic.position(),
                (Screen::Search(query), _) => {
                    self.replacement = Some(query.clone());
                    self.catalog.search(query);
                    view.selected = view
                        .selected
                        .min(self.catalog.matches.len().saturating_sub(1));
                }
                (_, Screen::Search(_)) => self.replacement = Some(String::new()),
                _ => {}
            }
            self.nav.view = view;
        } else if let Some(tx) = self.response.take() {
            let _ = tx.send(None);
        }
    }

    fn visit(&mut self, target: Target) {
        match target {
            Target::Group(Group::Reference) => self.open(Screen::Reference(Tab::Commands), 0),
            Target::Group(group @ (Group::Start | Group::Map)) => {
                self.open(Screen::Lesson(group.topics()[0]), 0)
            }
            Target::Group(group) => self.open(Screen::Index(group), 0),
            Target::Lesson(topic) => self.open(Screen::Lesson(topic), 0),
            Target::Entry(tab, i) => self.open(Screen::Reference(tab), i),
        }
    }

    fn destination(&self) -> Option<&'static str> {
        let view = &self.nav.view;
        match view.screen {
            Screen::Lesson(Topic::Connect) => Some(if view.step == 0 { "/api" } else { "/models" }),
            Screen::Lesson(topic) => topic.menu(view.selected),
            Screen::Reference(tab) => self.catalog.entries(tab)[view.selected].menu,
            _ => None,
        }
    }

    fn launch(&mut self) {
        let Some(index) = self
            .destination()
            .and_then(|name| MENUS.iter().position(|&menu| menu == name))
        else {
            return;
        };
        if self.preview {
            self.error = Some(localize(
                self.settings.as_ref(),
                "menu.available_after_turn",
            ));
            return;
        }
        if let (Some(resume), Some(tx)) = (self.resume.take(), self.response.take()) {
            let _ = resume.send(std::mem::take(&mut self.nav));
            let _ = tx.send(Some(index));
        }
    }

    fn move_by(&mut self, key: &str, count: usize) {
        let last = count.saturating_sub(1);
        let view = &mut self.nav.view;
        let n = self.page.get().max(1);
        view.selected = match key {
            "up" | "left" if view.selected == 0 => last,
            "up" | "left" => view.selected - 1,
            "down" | "right" | "tab" if view.selected >= last => 0,
            "down" | "right" | "tab" => view.selected + 1,
            "home" => 0,
            "end" => last,
            "pageup" => view.selected.saturating_sub(n),
            "pagedown" => (view.selected + n).min(last),
            _ => return,
        };
        view.offset
            .set(if matches!(view.screen, Screen::Lesson(_)) {
                usize::MAX
            } else {
                0
            });
        view.step = 0;
        self.animation = None;
    }

    fn scroll(&self, key: &str) {
        let offset = &self.nav.view.offset;
        let max = self.maximum.get();
        let n = self.page.get().max(1);
        offset.set(match key {
            "up" => offset.get().saturating_sub(1),
            "down" => offset.get().saturating_add(1).min(max),
            "pageup" => offset.get().saturating_sub(n),
            "pagedown" => offset.get().saturating_add(n).min(max),
            "home" => 0,
            "end" => max,
            _ => offset.get(),
        });
    }

    fn turn(&mut self, topic: Topic, forward: bool) {
        let topics = topic.group().topics();
        let pos = topic.position();
        let next = if forward {
            pos + 1
        } else {
            pos.saturating_sub(1)
        };
        if let Some(&next) = topics.get(next) {
            self.animation = None;
            let selected = match (topic, next) {
                (Topic::Consent, Topic::Review) | (Topic::Review, Topic::Consent) => {
                    self.nav.view.selected
                }
                _ => 0,
            };
            self.nav.view = View {
                screen: Screen::Lesson(next),
                selected,
                ..View::default()
            };
        }
    }

    fn options(&self, topic: Topic) -> usize {
        use Topic::*;
        match topic {
            Connect => 2,
            Consent => PERMISSION_CHOICES.len(),
            Files => scenes::FILES.len(),
            Mode | Routing | Sources => self.catalog.topic(topic).steps.len(),
            Documents | Automation => 2,
            _ => topic.actions().len(),
        }
    }

    fn check_catalog(&mut self) {
        let Some(id) = self.catalog.discovery_id.clone() else {
            return;
        };
        if self.preview || matches!(self.probe, Probe::Pending(_)) {
            return;
        }
        let providers = self.providers.clone();
        let (send, receive) = oneshot::channel();
        self.probe = Probe::Pending(receive);
        self.nav.view.offset.set(usize::MAX);
        tokio::task::spawn_blocking(move || {
            let result = providers.discover_models(&id).map(|models| models.len());
            let _ = send.send(result);
        });
    }

    fn lesson_key(&mut self, topic: Topic, key: &str) {
        use Topic::*;
        let options = self.options(topic);
        match key {
            "right" | "left" => self.turn(topic, key == "right"),
            "o" | "O" | "о" | "О" | "щ" | "Щ" if self.animation.is_none() => self.launch(),
            "t" | "T" | "е" | "Е" if matches!(topic, Silent | Missing | Network) => {
                self.check_catalog()
            }
            "tab" | "up" | "down" if options > 0 => self.move_by(key, options),
            "enter" => match topic {
                Welcome | Connect | Task | Consent | Review | Files | Images | Web | Project
                | Documents | Branch | Compress | Agents | Automation | Routing | Sources => {
                    self.nav.view.offset.set(usize::MAX);
                    if self.animation.take().is_some() {
                        self.nav.view.step = self.last_step(topic);
                    } else if self.nav.view.step > 0 && topic.group() == Group::Start {
                        if topic == Review {
                            if let Some(tx) = self.response.take() {
                                let _ = tx.send(None);
                            }
                        } else {
                            self.turn(topic, true);
                        }
                    } else if self.nav.view.step > 0 && self.last_step(topic) == 1 {
                        self.nav.view.step = 0;
                        self.nav.view.offset.set(0);
                    } else {
                        self.nav.view.step = 1;
                        if self.last_step(topic) > 1 {
                            self.animation = Some(Instant::now());
                        }
                    }
                }
                Mode => self.move_by("tab", options),
                Queue => self.back(),
                _ if topic.group() == Group::Map => self.turn(topic, true),
                _ if options > 0 => self.launch(),
                _ => self.back(),
            },
            _ => self.scroll(key),
        }
    }

    fn last_step(&self, topic: Topic) -> usize {
        match topic {
            Topic::Welcome | Topic::Task | Topic::Web | Topic::Agents => {
                self.catalog.topic(topic).steps.len() - 1
            }
            Topic::Routing | Topic::Review | Topic::Project => 2,
            _ => 1,
        }
    }
}

impl Overlay for Guide {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: !matches!(self.nav.view.screen, Screen::Lesson(_)),
            expand_height: true,
            restore_input_to_bottom: true,
            ..Default::default()
        }
    }

    fn fills_available_height(&self) -> bool {
        true
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.rows.set(rows);
        self.cursor.set(cursor);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(self.frame(width.into()))
    }
    fn is_finished(&self) -> bool {
        self.response
            .as_ref()
            .is_none_or(oneshot::Sender::is_closed)
    }
    fn take_replacement_text(&mut self) -> Option<String> {
        self.replacement.take()
    }
    fn on_text_changed(&mut self, text: &str) {
        match &mut self.nav.view.screen {
            Screen::Search(query) if query != text => {
                text.clone_into(query);
                self.catalog.search(query);
                self.nav.view.selected = 0;
            }
            Screen::Home | Screen::Index(_) | Screen::Reference(_) if !text.is_empty() => {
                self.open(Screen::Search(text.into()), 0);
            }
            _ => {}
        }
    }
    fn tick(&mut self, now: Instant) -> bool {
        let mut changed = false;
        if let Probe::Pending(receiver) = &mut self.probe {
            use oneshot::error::TryRecvError;
            match receiver.try_recv() {
                Err(TryRecvError::Empty) => {}
                outcome => {
                    self.probe =
                        Probe::Complete(outcome.unwrap_or_else(|error| Err(error.to_string())));
                    changed = true;
                }
            }
        }
        let (Some(start), Screen::Lesson(topic)) = (self.animation, &self.nav.view.screen) else {
            return changed;
        };
        let interval = self
            .settings
            .get("limits.help_step_ms", serde_json::Value::Null)
            .as_u64()
            .unwrap_or_default();
        if now.duration_since(start) < Duration::from_millis(interval) {
            return changed;
        }
        self.nav.view.step += 1;
        self.nav.view.offset.set(usize::MAX);
        self.animation = (self.nav.view.step < self.last_step(*topic)).then_some(now);
        true
    }
    fn handle_key(&mut self, key: &str, _: Option<&Event>) -> bool {
        self.error = None;
        if key == "escape" {
            if self.animation.take().is_some() {
                self.nav.view.step = 0;
                self.nav.view.offset.set(0);
            } else {
                self.back();
            }
            return true;
        }
        if matches!(self.nav.view.screen, Screen::Search(_)) {
            match key {
                "enter" => {
                    if let Some(target) = self.current() {
                        self.visit(target);
                    }
                }
                "up" | "down" | "pageup" | "pagedown" => {
                    self.move_by(key, self.catalog.matches.len())
                }
                _ => return false,
            }
            return true;
        }
        if key == "/" {
            self.open(Screen::Search(String::new()), 0);
            return true;
        }
        match self.nav.view.screen {
            Screen::Home if key == "tab" => self.visit(Target::Group(Group::Reference)),
            Screen::Home | Screen::Index(_) => {
                let count = if let Screen::Index(group) = self.nav.view.screen {
                    group.topics().len()
                } else {
                    Group::ALL.len()
                };
                if let Some(n) = key
                    .parse::<usize>()
                    .ok()
                    .filter(|n| (1..=count).contains(n))
                {
                    self.nav.view.selected = n - 1;
                    self.visit(self.current().unwrap());
                } else if key == "enter" || key == "right" {
                    self.visit(self.current().unwrap());
                } else if key == "left" {
                    self.back();
                } else if key.chars().count() == 1 {
                    return false;
                } else {
                    self.move_by(key, count);
                }
            }
            Screen::Lesson(topic) => self.lesson_key(topic, key),
            Screen::Reference(tab) => match key {
                "tab" | "right" | "left" => {
                    let count = Tab::ALL.len();
                    let index = (tab as usize + if key == "left" { count - 1 } else { 1 }) % count;
                    self.nav.view = View {
                        screen: Screen::Reference(Tab::ALL[index]),
                        ..View::default()
                    };
                }
                "pageup" | "pagedown" if self.maximum.get() > 0 => self.scroll(key),
                "enter" => self.launch(),
                _ if key.chars().count() == 1 => return false,
                _ => self.move_by(key, self.catalog.entries(tab).len()),
            },
            Screen::Search(_) => unreachable!(),
        }
        true
    }
}
