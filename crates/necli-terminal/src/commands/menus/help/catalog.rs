use super::MENUS;
use crate::{
    application::sandbox::SandboxSettings,
    core::{models::providers::ProviderView, ports::settings::SettingsPort},
    interfaces::cli::{
        commands::{
            menus::keybinds::shortcut_items,
            registry::{command_label, COMMANDS},
        },
        ui::{keybindings::DEFAULT_KEYBINDS, overlays::localize},
    },
};
use serde_json::Value;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Group {
    Start,
    Map,
    Skills,
    Settings,
    Reference,
    Faq,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Hash)]
pub(super) enum Topic {
    Welcome,
    Connect,
    Task,
    Consent,
    Review,
    Input,
    Mode,
    Chat,
    Tools,
    Model,
    Context,
    Cost,
    Git,
    Queue,
    Project,
    Files,
    Images,
    Web,
    Documents,
    Branch,
    Compress,
    Agents,
    Automation,
    Routing,
    Access,
    Appearance,
    Generation,
    Sources,
    Integration,
    Silent,
    Missing,
    Write,
    Prompts,
    Full,
    Network,
    Resume,
}

impl Group {
    pub const ALL: [Self; 6] = [
        Self::Start,
        Self::Map,
        Self::Skills,
        Self::Settings,
        Self::Reference,
        Self::Faq,
    ];

    pub fn topics(self) -> &'static [Topic] {
        use Topic::*;
        match self {
            Self::Start => &[Welcome, Connect, Task, Consent, Review],
            Self::Map => &[Input, Mode, Chat, Tools, Model, Context, Cost, Git, Queue],
            Self::Skills => &[
                Project, Files, Images, Web, Documents, Branch, Compress, Agents, Automation,
            ],
            Self::Settings => &[
                Routing,
                Access,
                Appearance,
                Generation,
                Sources,
                Integration,
            ],
            Self::Reference => &[],
            Self::Faq => &[Silent, Missing, Write, Prompts, Full, Network, Resume],
        }
    }
}

impl Topic {
    pub fn group(self) -> Group {
        Group::ALL
            .into_iter()
            .find(|g| g.topics().contains(&self))
            .unwrap()
    }

    pub fn position(self) -> usize {
        self.group()
            .topics()
            .iter()
            .position(|&t| t == self)
            .unwrap()
    }

    pub fn practice(self) -> bool {
        self.actions().is_empty() && self.group() != Group::Faq
    }

    pub fn actions(self) -> &'static [&'static str] {
        use Topic::*;
        match self {
            Silent | Missing => &["/api", "/models"],
            Access | Write | Prompts => &["/tools", "/permissions", "/sandbox"],
            Appearance => &["/statusline", "/ui", "/lang", "/keybinds"],
            Generation => &["/params", "/prompts", "/helpers"],
            Integration => &["/mcp", "/lsp", "/skills", "/tg"],
            Network => &["/proxy", "/api", "/web"],
            Full => &["/autoprune", "/stats"],
            _ => &[],
        }
    }

    pub fn menu(self, selected: usize) -> Option<&'static str> {
        use Topic::*;
        match self {
            Model | Routing => Some("/models"),
            Review | Git => Some("/git"),
            Mode | Input => Some("/keybinds"),
            Cost => Some("/stats"),
            Tools => Some("/tools"),
            Context | Compress => Some("/autoprune"),
            Web | Sources => Some("/web"),
            Images => Some("/helpers"),
            Agents => Some("/agents"),
            Consent => Some("/permissions"),
            _ => self.actions().get(selected).copied(),
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Tab {
    Commands,
    Keys,
    Terms,
}

impl Tab {
    pub const ALL: [Self; 3] = [Self::Commands, Self::Keys, Self::Terms];
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Target {
    Group(Group),
    Lesson(Topic),
    Entry(Tab, usize),
}

pub(super) struct Entry {
    pub title: String,
    pub body: String,
    pub menu: Option<&'static str>,
}

pub(super) struct Card {
    pub title: String,
    pub body: String,
    pub steps: Vec<String>,
}

impl Card {
    fn localized(settings: &dyn SettingsPort, key: &str) -> Self {
        let text = localize(settings, key);
        let mut lines = text.lines();
        Self {
            title: lines.next().unwrap_or_default().into(),
            body: lines.next().unwrap_or_default().into(),
            steps: lines.map(String::from).collect(),
        }
    }
}

pub(super) struct Catalog {
    groups: Vec<Card>,
    topics: std::collections::HashMap<Topic, Card>,
    commands: Vec<Entry>,
    keys: Vec<Entry>,
    terms: Vec<Entry>,
    pub matches: Vec<Target>,
    pub checks: Vec<(&'static str, bool)>,
    pub discovery_id: Option<String>,
    pub scope: String,
    pub proxy: bool,
    pub disabled: Vec<String>,
    aliases: [String; 2],
}

impl Catalog {
    pub fn new(settings: &dyn SettingsPort, providers: &[ProviderView]) -> Self {
        let tr = |key: &str| localize(settings, key);
        let groups = Group::ALL
            .map(|group| Card::localized(settings, &format!("tour.{group:?}")))
            .into();
        let topics = Group::ALL
            .into_iter()
            .flat_map(Group::topics)
            .map(|&topic| (topic, Card::localized(settings, &format!("tour.{topic:?}"))))
            .collect();
        let mut commands = COMMANDS
            .iter()
            .map(|command| {
                let name = command.name;
                let key = format!("help.guide.{}", &name[1..]);
                let guide = tr(&key);
                let body = if guide == key {
                    tr(command.desc_key)
                } else {
                    guide
                };
                Entry {
                    title: command_label(name),
                    body,
                    menu: MENUS.contains(&name).then_some(name),
                }
            })
            .collect::<Vec<_>>();
        commands.sort_by(|a, b| a.title.cmp(&b.title));
        let overrides = settings.get("keybinds", Value::Null);
        let keys = shortcut_items(
            settings,
            overrides.as_object().unwrap_or(&Default::default()),
        )
        .into_iter()
        .map(|item| Entry {
            title: item.value,
            body: item.label,
            menu: Some("/keybinds"),
        })
        .collect();
        let terms = tr("tour.glossary")
            .lines()
            .filter_map(|line| line.split_once(" | "))
            .map(|(title, body)| Entry {
                title: title.into(),
                body: body.into(),
                menu: None,
            })
            .collect();
        let api = settings.get("active_api", Value::Null);
        let model = settings.get("active_api_model", Value::Null);
        let provider = providers
            .iter()
            .find(|p| Some(p.descriptor.id.as_str()) == api.as_str());
        let mut checks = vec![
            ("tour.provider", provider.is_some_and(|p| p.enabled)),
            ("tour.model", model.as_str().is_some_and(|m| !m.is_empty())),
            (
                "tour.catalog",
                providers.iter().any(|p| p.enabled && !p.models.is_empty()),
            ),
        ];
        if let Some(p) = provider {
            if p.descriptor.capabilities.auth_kind != "none" {
                checks.push(("tour.credentials", p.authenticated));
            }
        }
        let scope = match SandboxSettings::load(settings) {
            Ok(sandbox) => tr(&format!("sandbox.mode.{}", sandbox.mode.value())),
            Err(error) => error,
        };
        let proxy = settings
            .get("proxy", Value::Null)
            .as_str()
            .is_some_and(|s| !s.is_empty());
        let disabled = settings
            .get("disabled_tools", Value::Null)
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|v| v.as_str().map(String::from))
            .collect();
        Self {
            groups,
            topics,
            commands,
            keys,
            terms,
            matches: vec![],
            checks,
            discovery_id: provider
                .filter(|p| p.enabled && p.descriptor.capabilities.model_discovery)
                .map(|p| p.descriptor.id.clone()),
            scope,
            proxy,
            disabled,
            aliases: [tr("tour.cost_alias"), tr("tour.access_alias")],
        }
    }

    pub fn group(&self, group: Group) -> &Card {
        &self.groups[group as usize]
    }
    pub fn topic(&self, topic: Topic) -> &Card {
        &self.topics[&topic]
    }

    pub fn shortcut(&self, action: &str) -> &str {
        let index = DEFAULT_KEYBINDS
            .iter()
            .position(|&(name, _)| name == action)
            .unwrap();
        &self.keys[index].title
    }

    pub fn entries(&self, tab: Tab) -> &[Entry] {
        match tab {
            Tab::Commands => &self.commands,
            Tab::Keys => &self.keys,
            Tab::Terms => &self.terms,
        }
    }

    pub fn label(&self, target: Target) -> &str {
        match target {
            Target::Group(g) => &self.group(g).title,
            Target::Lesson(t) => &self.topic(t).title,
            Target::Entry(tab, i) => &self.entries(tab)[i].title,
        }
    }

    pub fn summary(&self, target: Target) -> &str {
        match target {
            Target::Group(group) => &self.group(group).body,
            Target::Lesson(topic) => &self.topic(topic).body,
            Target::Entry(tab, i) => self.entries(tab)[i]
                .body
                .lines()
                .find(|line| !line.starts_with('@'))
                .unwrap_or_default(),
        }
    }

    pub fn search(&mut self, query: &str) {
        let normalize = |s: &str| s.to_lowercase().replace('ё', "е");
        let query = normalize(query.trim());
        if query.is_empty() {
            self.matches = (0..self.commands.len())
                .map(|index| Target::Entry(Tab::Commands, index))
                .collect();
            return;
        }
        let needle = query.trim_start_matches('/');
        let mut results = Vec::new();
        let mut consider = |target, text: &str, extra: &[String]| {
            let title = normalize(self.label(target));
            let name = title
                .trim_start_matches('/')
                .split_whitespace()
                .next()
                .unwrap_or_default();
            let aliases = match (target, name) {
                (Target::Lesson(Topic::Cost), _) | (_, "stats") => self.aliases[0].as_str(),
                (Target::Lesson(Topic::Access), _) | (_, "permissions" | "sandbox" | "tools") => {
                    self.aliases[1].as_str()
                }
                _ => "",
            };
            let rank = if !needle.is_empty()
                && matches!(target, Target::Entry(Tab::Commands, _))
                && name == needle
            {
                0
            } else if title == query || (!name.is_empty() && name == needle) {
                1
            } else if title.starts_with(&query) || !needle.is_empty() && name.starts_with(needle) {
                2
            } else if title.contains(&query) {
                3
            } else {
                let content = text
                    .lines()
                    .filter(|s| !s.starts_with('@'))
                    .collect::<Vec<_>>()
                    .join(" ");
                let body = normalize(&format!("{title} {content} {aliases} {}", extra.join(" ")));
                if !query.split_whitespace().all(|word| body.contains(word)) {
                    return;
                }
                4
            };
            results.push((rank, target));
        };
        for group in Group::ALL {
            consider(Target::Group(group), &self.group(group).body, &[]);
            for &topic in group.topics() {
                let card = self.topic(topic);
                consider(Target::Lesson(topic), &card.body, &card.steps);
            }
        }
        for tab in Tab::ALL {
            for (i, entry) in self.entries(tab).iter().enumerate() {
                consider(Target::Entry(tab, i), &entry.body, &[]);
            }
        }
        results.sort_by_key(|r| r.0);
        self.matches = results.into_iter().map(|(_, target)| target).collect();
    }
}
