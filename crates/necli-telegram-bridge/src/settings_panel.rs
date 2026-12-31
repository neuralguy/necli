//! Inline actions are random, screen-scoped handles. A callback owns its
//! triggering message so simultaneous dialogs never edit one another's replies.
use super::{
    commands::{MenuResult, TelegramMenu},
    input::AskOptions,
    menu_state::{SettingsAction, TelegramMenuState},
    view_helpers::{clip, escape_html},
};
use futures::future::BoxFuture;
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::future::Future;
use std::sync::Arc;

#[derive(Clone)]
pub enum Action {
    Link(String),
    Task(Arc<dyn Fn(SettingsPanel) -> BoxFuture<'static, MenuResult> + Send + Sync>),
}
impl From<&str> for Action {
    fn from(link: &str) -> Self {
        Self::Link(link.into())
    }
}
pub type Button = (String, Action);
pub type Layout = Arc<dyn Fn(SettingsPanel, usize) -> BoxFuture<'static, MenuResult> + Send + Sync>;
pub fn action<F>(f: impl FnOnce(SettingsPanel) -> F + Clone + Send + Sync + 'static) -> Action
where
    F: Future<Output = MenuResult> + Send + 'static,
{
    Action::Task(Arc::new(move |p| Box::pin(f.clone()(p))))
}
pub fn layout<F>(
    f: impl FnOnce(SettingsPanel, usize) -> F + Clone + Send + Sync + 'static,
) -> Layout
where
    F: Future<Output = MenuResult> + Send + 'static,
{
    Arc::new(move |p, page| Box::pin(f.clone()(p, page)))
}
impl Action {
    pub fn run(&self, p: SettingsPanel) -> BoxFuture<'static, MenuResult> {
        match self {
            Action::Task(f) => f(p),
            Action::Link(_) => Box::pin(async { Err("Expected a bound settings action".into()) }),
        }
    }
}
struct Running(String, TelegramMenuState);
impl Drop for Running {
    fn drop(&mut self) {
        self.1.data.lock().settings_running.remove(&self.0);
    }
}
pub async fn run_settings_action(
    key: String,
    action: SettingsAction,
    cb: Value,
    menu: TelegramMenu,
) -> MenuResult {
    let _guard = Running(key, menu.state.clone());
    if let Err(error) = action(cb).await {
        menu.state.diagnostics.record(
            "WARNING",
            "telegram_settings_action_failed",
            &error,
            json!({"exception":error}).as_object().unwrap(),
        );
        menu.bridge
            .say(&escape_html(format!("{}: {error}", menu.t("common.error"))))
            .await;
    }
    Ok(())
}
#[derive(Clone)]
pub struct SettingsPanel {
    pub menu: TelegramMenu,
    cb: Option<Value>,
    owner: u64,
}
impl std::ops::Deref for SettingsPanel {
    type Target = TelegramMenu;
    fn deref(&self) -> &Self::Target {
        &self.menu
    }
}
impl SettingsPanel {
    pub fn new(menu: &TelegramMenu, cb: &Value) -> Self {
        let owner = rand::random::<u64>();
        let mut d = menu.state.data.lock();
        d.settings_generation = owner;
        d.settings_actions = Default::default();
        Self {
            menu: menu.clone(),
            cb: Some(cb.clone()),
            owner,
        }
    }
    pub fn active(&self) -> bool {
        self.state.data.lock().settings_generation == self.owner
    }
    pub fn status(&self, enabled: bool) -> String {
        self.t(if enabled { "tgm.on" } else { "tgm.off" })
    }
    pub fn show(
        &self,
        title: String,
        buttons: Vec<Button>,
        back: Action,
        detail: String,
        page: usize,
        render: Option<Layout>,
    ) -> BoxFuture<'static, MenuResult> {
        let panel = self.clone();
        Box::pin(async move {
            if !panel.active() {
                return Ok(());
            }
            let generation = rand::random::<u64>();
            let mut callbacks = IndexMap::<String, SettingsAction>::new();
            let mut bind = |(label, action): Button| {
                let key = match action {
                    Action::Link(key) => key,
                    Action::Task(f) => {
                        let key = format!("cfg:{generation:016x}:{}", callbacks.len());
                        let original = panel.clone();
                        callbacks.insert(
                            key.clone(),
                            Arc::new(move |cb| {
                                let mut p = original.clone();
                                p.cb = Some(cb);
                                f(p)
                            }),
                        );
                        key
                    }
                };
                (clip(&label, 64), key)
            };
            let pages = buttons.len().div_ceil(10).max(1);
            let page = page.min(pages - 1);
            let mut rows = buttons
                .iter()
                .skip(10 * page)
                .take(10)
                .cloned()
                .map(|b| vec![bind(b)])
                .collect::<Vec<_>>();
            let mut caption = format!("<b>{}</b>", escape_html(&title));
            if !detail.is_empty() {
                caption.push_str(&format!("\n\n{}", escape_html(clip(&detail, 3000))));
            }
            if pages > 1 {
                let render = render.unwrap_or_else(|| {
                    let back = back.clone();
                    layout(move |p, page| p.show(title, buttons, back, detail, page, None))
                });
                let mut nav = vec![];
                if page > 0 {
                    let render = render.clone();
                    nav.push(bind((
                        panel.t("tgm.prev"),
                        action(move |p| render(p, page - 1)),
                    )));
                }
                if page + 1 < pages {
                    nav.push(bind((
                        panel.t("tgm.next"),
                        action(move |p| render(p, page + 1)),
                    )));
                }
                rows.push(nav);
                caption.push_str(&format!(
                    "\n\n{}",
                    panel.tr("tgm.page", json!({"i":page+1,"n":pages}))
                ));
            }
            rows.push(vec![bind((panel.t("tgm.back"), back))]);
            {
                let mut d = panel.state.data.lock();
                if d.settings_generation != panel.owner {
                    return Ok(());
                }
                d.settings_actions = Arc::new(callbacks);
            }
            panel.menu.show(panel.cb.as_ref(), &caption, &rows).await
        })
    }
    pub fn view(
        &self,
        title: String,
        buttons: Vec<Button>,
        back: Action,
    ) -> BoxFuture<'static, MenuResult> {
        self.show(title, buttons, back, String::new(), 0, None)
    }
    pub fn confirm(
        &self,
        title: String,
        action: Action,
        back: Action,
    ) -> BoxFuture<'static, MenuResult> {
        self.view(
            title,
            vec![(format!("✓ {}", self.t("common.yes")), action)],
            back,
        )
    }
    pub async fn ask(
        &mut self,
        prompt: &str,
        optional: bool,
        secret: bool,
    ) -> MenuResult<Option<String>> {
        if !self.active() {
            return Ok(None);
        }
        let value = self
            .menu
            .ask(
                &escape_html(prompt),
                AskOptions {
                    inline: true,
                    optional,
                    delete_reply: secret,
                    ..Default::default()
                },
            )
            .await?;
        if value.is_some() {
            self.cb = None;
        }
        Ok(value)
    }
}
