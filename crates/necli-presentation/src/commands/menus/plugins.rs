use crate::{
    application::skills::service::{format_skill_instructions, SkillService},
    commands::definitions::contracts::{
        CardDetails, CommandUi, MenuItem, MenuPresentation, SlashResult,
    },
    core::{
        models::primitives::JsonMap,
        ports::{plugins::PluginManager, settings::SettingsPort},
    },
    localization::Localization,
};
use std::sync::Arc;

pub type PluginReconnect = Arc<dyn Fn() -> Result<(), String> + Send + Sync>;
fn field<'a>(entry: &'a JsonMap, key: &str) -> &'a str {
    entry.get(key).and_then(|v| v.as_str()).unwrap_or_default()
}
fn enabled(entry: &JsonMap) -> bool {
    entry
        .get("enabled")
        .and_then(|v| v.as_bool())
        .unwrap_or(false)
}
fn item(label: impl Into<String>, hint: impl Into<String>) -> MenuItem {
    MenuItem {
        label: label.into(),
        hint: hint.into(),
        ..Default::default()
    }
}

pub fn repository_url(entry: &JsonMap, marketplace_source: &str) -> String {
    let explicit = ["repository", "homepage"]
        .into_iter()
        .map(|key| field(entry, key))
        .find(|value| !value.is_empty());
    let source = explicit.unwrap_or_else(|| {
        entry
            .get("source")
            .and_then(|value| value.as_object())
            .and_then(|value| {
                ["repo", "url"]
                    .into_iter()
                    .map(|key| field(value, key))
                    .find(|value| !value.is_empty())
            })
            .unwrap_or(marketplace_source)
    });
    let value = if let Some(slug) = source.strip_prefix("git@github.com:") {
        format!("https://github.com/{slug}")
    } else if !source.contains("://")
        && !source.starts_with(['/', '.', '~'])
        && source.matches('/').count() == 1
    {
        format!("https://github.com/{source}")
    } else {
        source.into()
    };
    value.strip_suffix(".git").unwrap_or(&value).into()
}

pub struct PluginMenu {
    pub manager: Arc<dyn PluginManager>,
    pub skills: Option<Arc<SkillService>>,
    pub settings: Arc<dyn SettingsPort>,
    pub ui: Arc<dyn CommandUi>,
    pub reconnect: PluginReconnect,
}
impl PluginMenu {
    fn t(&self, key: &str) -> String {
        Localization::new(self.settings.as_ref())
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    }
    fn status(&self, entry: &JsonMap) -> String {
        self.t(if enabled(entry) {
            "plugin.enabled"
        } else {
            "plugin.disabled"
        })
    }
    async fn run<T: Send + 'static>(
        &self,
        key: &str,
        operation: impl FnOnce(&dyn PluginManager) -> Result<T, String> + Send + 'static,
    ) -> Result<T, String> {
        let _spinner = super::_style::with_spinner(self.ui.as_ref(), self.t(key));
        let manager = self.manager.clone();
        tokio::task::spawn_blocking(move || operation(manager.as_ref()))
            .await
            .map_err(|error| error.to_string())?
    }
    pub async fn execute(&self, arguments: Vec<String>) -> Result<SlashResult, String> {
        let Some(action) = arguments.first().map(String::as_str) else {
            return Ok(SlashResult::default());
        };
        if action == "list" {
            for entry in self.manager.list()? {
                self.ui.print_static(format!(
                    "{} {} [{}] {}",
                    field(&entry, "name"),
                    field(&entry, "version"),
                    self.status(&entry),
                    field(&entry, "description")
                ));
            }
            return Ok(SlashResult::default());
        }
        if action == "run" && arguments.len() >= 2 {
            let name = &arguments[1];
            let skill = self
                .skills
                .as_ref()
                .map(|skills| skills.load(name))
                .transpose()?
                .flatten()
                .filter(|skill| skill.name.contains(':'))
                .ok_or_else(|| format!("Plugin instruction not found: {name}"))?;
            let rest = shlex::try_join(arguments[2..].iter().map(String::as_str))
                .map_err(|error| error.to_string())?;
            return Ok(SlashResult {
                skill_prompt: Some(format_skill_instructions(&skill, Some(&rest))?),
                ..Default::default()
            });
        }
        if action == "marketplace" {
            match arguments.as_slice() {
                [_, operation] if operation == "list" => {
                    for entry in self.manager.marketplaces()? {
                        self.ui.print_static(format!(
                            "{} — {}",
                            field(&entry, "name"),
                            field(&entry, "source")
                        ));
                    }
                }
                [_, operation, value] => {
                    let value = value.clone();
                    match operation.as_str() {
                        "add" => {
                            self.run("plugin.adding_marketplace", move |manager| {
                                manager.add_marketplace(&value)
                            })
                            .await?;
                        }
                        "remove" => {
                            self.run("plugin.marketplace_remove", move |manager| {
                                manager.remove_marketplace(&value)
                            })
                            .await?
                        }
                        "browse" => {
                            let source = value.clone();
                            for entry in self
                                .run("plugin.loading_marketplace", move |manager| {
                                    manager.discover(&source)
                                })
                                .await?
                            {
                                self.ui.print_static(format!(
                                    "{}@{value} — {}",
                                    field(&entry, "name"),
                                    field(&entry, "description")
                                ));
                            }
                        }
                        _ => return Err(format!("Unknown marketplace operation: {operation}")),
                    }
                }
                _ => {
                    return Err(
                        "Usage: /plugin marketplace add|remove|browse SOURCE_OR_NAME".into(),
                    )
                }
            }
            return Ok(SlashResult::default());
        }
        if arguments.len() != 2 {
            return Err("Usage: /plugin install SOURCE | enable|disable|update|remove NAME | run PLUGIN:SKILL [ARGS]".into());
        }
        let target = arguments[1].clone();
        let value = target.clone();
        match action {
            "install" => {
                self.run("plugin.installing", move |manager| manager.install(&value))
                    .await?;
            }
            "update" => {
                self.run("plugin.updating", move |manager| manager.update(&value))
                    .await?;
            }
            "remove" => {
                self.run("plugin.remove", move |manager| manager.remove(&value))
                    .await?
            }
            "enable" | "disable" => {
                let on = action == "enable";
                self.run(&format!("plugin.{action}"), move |manager| {
                    manager.set_enabled(&value, on)
                })
                .await?;
            }
            _ => return Err(format!("Unknown plugin operation: {action}")),
        }
        if matches!(action, "remove" | "disable" | "update") {
            if let Some(skills) = &self.skills {
                let prefix = format!("{target}:");
                let active: Vec<_> = skills
                    .state
                    .lock()
                    .active
                    .iter()
                    .filter(|name| name.starts_with(&prefix))
                    .cloned()
                    .collect();
                for name in active {
                    skills.deactivate(&name);
                }
            }
        }
        let reconnect = self.reconnect.clone();
        self.run("mcp.reconnecting", move |_| reconnect()).await?;
        Ok(SlashResult::default())
    }

    pub async fn interactive(&self, rest: &str) -> Result<SlashResult, String> {
        if !rest.trim().is_empty() {
            let arguments = shlex::split(rest).ok_or("Invalid quoted plugin arguments")?;
            return self.execute(arguments).await;
        }
        // The receive side is used only when a child catalog closes into
        // its parent. Dropping this lexical lease always releases a pending
        // handoff, including an error while loading the parent's entries.
        let (_catalog_owner, catalog_return) = tokio::sync::watch::channel(());
        let mut tab = 0;
        let mut cursors = [0, 0];
        loop {
            let installed = self.manager.list()?;
            let markets = self.manager.marketplaces()?;
            let installed_rows = installed
                .iter()
                .map(|entry| MenuItem {
                    label: field(entry, "name").into(),
                    hint: field(entry, "description").into(),
                    value: self.status(entry),
                })
                .collect();
            let marketplaces = installed
                .iter()
                .map(|entry| {
                    let source = field(entry, "source");
                    if !source.starts_with("git@") {
                        if let Some((_, marketplace)) = source.rsplit_once('@') {
                            return marketplace.to_owned();
                        }
                    }
                    self.t("plugin.direct_source")
                })
                .collect::<Vec<_>>();
            let search = installed
                .iter()
                .map(|entry| format!("{} {}", field(entry, "version"), field(entry, "source")))
                .collect::<Vec<_>>();
            let market_rows = markets
                .iter()
                .map(|entry| item(field(entry, "name"), field(entry, "source")))
                .collect();
            let current = PluginCatalog::new(
                tab,
                cursors,
                [installed_rows, market_rows],
                [self.t("plugin.title"), self.t("plugin.marketplaces")],
                [self.t("plugin.install"), self.t("plugin.marketplace_add")],
            )
            .with_installed_columns(marketplaces, search);
            let (selected_tab, choice) = match self.ui.open_plugin_catalog(current).await {
                PluginSelection::Cancel => return Ok(SlashResult::default()),
                PluginSelection::Tab(next) => {
                    tab = next;
                    continue;
                }
                PluginSelection::Add(active) => {
                    tab = active;
                    cursors[tab] = if tab == 0 {
                        installed.len()
                    } else {
                        markets.len()
                    } + 1;
                    if let Some(source) = self
                        .ui
                        .ask_text(self.t("plugin.source"), None)
                        .await
                        .filter(|value| !value.is_empty())
                    {
                        self.execute(if tab == 0 {
                            vec!["install".into(), source]
                        } else {
                            vec!["marketplace".into(), "add".into(), source]
                        })
                        .await?;
                    }
                    continue;
                }
                PluginSelection::Toggle(index) => {
                    tab = 0;
                    cursors[0] = index;
                    if let Some(entry) = installed.get(index) {
                        let action = if enabled(entry) { "disable" } else { "enable" };
                        self.execute(vec![action.into(), field(entry, "name").into()])
                            .await?;
                    }
                    continue;
                }
                PluginSelection::Pick(active, index) => (active, index),
            };
            tab = selected_tab;
            cursors[tab] = choice;
            let entries = if tab == 0 { &installed } else { &markets };
            let Some(entry) = entries.get(choice) else {
                continue;
            };
            let name = field(entry, "name");
            if tab == 1 {
                self.marketplace(entry, catalog_return.clone()).await?;
                continue;
            }
            let toggle = if enabled(entry) { "disable" } else { "enable" };
            let actions = ["run", toggle, "update", "remove"];
            let options = actions
                .iter()
                .map(|action| MenuItem::label(self.t(&format!("plugin.{action}"))))
                .collect();
            let details = CardDetails {
                facts: vec![
                    field(entry, "description").into(),
                    field(entry, "source").into(),
                ],
                ..Default::default()
            };
            let Some(action) =
                super::_style::list_card(self.ui.as_ref(), name.into(), options, 0, details, true)
                    .await
                    .and_then(|i| actions.get(i))
            else {
                continue;
            };
            if *action == "run" {
                let skills: Vec<_> = self
                    .skills
                    .as_ref()
                    .map(|s| s.list())
                    .transpose()?
                    .unwrap_or_default()
                    .into_iter()
                    .filter(|s| s.name.starts_with(&format!("{name}:")))
                    .collect();
                if skills.is_empty() {
                    continue;
                }
                let items = skills
                    .iter()
                    .map(|skill| item(&skill.name, &skill.description))
                    .collect();
                if let Some(skill) = self
                    .ui
                    .choose(name.into(), String::new(), items, 0, false)
                    .await
                    .and_then(|i| skills.get(i))
                {
                    return self.execute(vec!["run".into(), skill.name.clone()]).await;
                }
            } else {
                self.execute(vec![(*action).into(), name.into()]).await?;
            }
        }
    }
    async fn marketplace(
        &self,
        market: &JsonMap,
        catalog_return: tokio::sync::watch::Receiver<()>,
    ) -> Result<(), String> {
        let name = field(market, "name");
        let location = name.to_owned();
        let entries = self
            .run("plugin.loading_marketplace", move |manager| {
                manager.discover(&location)
            })
            .await?;
        let remove = entries.len();
        let mut items: Vec<_> = entries
            .iter()
            .map(|entry| item(field(entry, "name"), field(entry, "description")))
            .collect();
        items.push(MenuItem::label(self.t("plugin.marketplace_remove")));
        let mut cursor = 0;
        loop {
            let handoff = catalog_return.clone();
            let Some(choice) = self
                .ui
                .choose_local(
                    name.into(),
                    String::new(),
                    items.clone(),
                    cursor,
                    true,
                    MenuPresentation::Marketplace(handoff),
                )
                .await
            else {
                break;
            };
            cursor = choice;
            if choice == remove {
                self.execute(vec!["marketplace".into(), "remove".into(), name.into()])
                    .await?;
                break;
            }
            let Some(plugin) = entries.get(choice) else {
                break;
            };
            let mut facts = format!(
                "{}\n{}: {}",
                field(plugin, "description"),
                self.t("plugin.repository"),
                repository_url(plugin, field(market, "source"))
            );
            let version = field(plugin, "version");
            if !version.is_empty() {
                facts.push_str(&format!("\n{}: {version}", self.t("plugin.version")));
            }
            let plugin_name = field(plugin, "name");
            let details = CardDetails {
                facts: facts.lines().map(str::to_owned).collect(),
                ..Default::default()
            };
            if self
                .ui
                .choose_local(
                    plugin_name.into(),
                    facts,
                    vec![MenuItem::label(self.t("plugin.install"))],
                    0,
                    false,
                    MenuPresentation::Secondary(details),
                )
                .await
                == Some(0)
            {
                self.execute(vec!["install".into(), format!("{plugin_name}@{name}")])
                    .await?;
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PluginSelection {
    Cancel,
    Add(usize),
    Tab(usize),
    Pick(usize, usize),
    Toggle(usize),
}

pub struct PluginCatalog {
    pub tab: usize,
    pub entries: [Vec<MenuItem>; 2],
    pub titles: [String; 2],
    pub cursor: [usize; 2],
    pub markets: Vec<String>,
    pub search: Vec<String>,
}
impl PluginCatalog {
    pub fn new(
        tab: usize,
        cursor: [usize; 2],
        mut entries: [Vec<MenuItem>; 2],
        titles: [String; 2],
        actions: [String; 2],
    ) -> Self {
        for (index, items) in entries.iter_mut().enumerate() {
            items.push(MenuItem::separator());
            items.push(MenuItem::label(actions[index].clone()));
        }
        Self {
            tab: tab.min(1),
            entries,
            titles,
            cursor,
            markets: vec![],
            search: vec![],
        }
    }
    fn with_installed_columns(mut self, markets: Vec<String>, search: Vec<String>) -> Self {
        self.markets = markets;
        self.search = search;
        self
    }
    pub fn fallback_menu(&self) -> (String, Vec<MenuItem>, usize) {
        let mut items = self.entries[self.tab].clone();
        items.push(MenuItem::label(self.titles[1 - self.tab].clone()));
        (self.titles[self.tab].clone(), items, self.cursor[self.tab])
    }
    pub fn fallback_selection(&self, choice: Option<usize>) -> PluginSelection {
        match choice {
            None => PluginSelection::Cancel,
            Some(i) if i == self.entries[self.tab].len() => PluginSelection::Tab(1 - self.tab),
            Some(i) => self.select(i),
        }
    }
    pub fn select(&self, index: usize) -> PluginSelection {
        if index == self.entries[self.tab].len().saturating_sub(1) {
            PluginSelection::Add(self.tab)
        } else if index < self.entries[self.tab].len().saturating_sub(2) {
            PluginSelection::Pick(self.tab, index)
        } else {
            PluginSelection::Cancel
        }
    }
}
