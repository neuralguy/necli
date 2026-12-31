use super::definitions::contracts::{localize, CommandUi};
use crate::{
    application::{
        frontend::session_service::FrontendSessionService, sessions::service::SharedSession,
    },
    core::{
        models::primitives::JsonMap,
        ports::{frontend_settings::PinnedSessions, settings::SettingsPort},
    },
};
use std::{collections::HashSet, path::PathBuf, sync::Arc};

pub trait SessionCatalogStore: Send + Sync {
    fn delete(&self, id: &str) -> Result<(), String>;
    fn rename(&self, id: &str, title: &str) -> Result<(), String>;
}
pub struct SavedSessionStore {
    pub service: Arc<FrontendSessionService>,
    pub current: Option<SharedSession>,
}
impl SessionCatalogStore for SavedSessionStore {
    fn delete(&self, id: &str) -> Result<(), String> {
        self.service.delete(id)
    }
    fn rename(&self, id: &str, title: &str) -> Result<(), String> {
        if let Some(current) = &self.current {
            let mut session = current.lock();
            if session.id == id {
                session.title = title.into();
                return self.service.save(&mut session);
            }
        }
        let mut session = self
            .service
            .load(id)?
            .ok_or_else(|| format!("Session not found: {id}"))?;
        session.title = title.into();
        self.service.save(&mut session)
    }
}

#[derive(Clone, Default)]
pub struct SessionMenuOptions {
    pub current_id: String,
    pub working_dir: PathBuf,
    pub pinned: Option<Arc<dyn PinnedSessions>>,
    pub service: Option<Arc<dyn SessionCatalogStore>>,
    pub now: Option<f64>,
}
#[derive(Clone, Default, Debug, PartialEq, Eq)]
pub struct SessionNavigation {
    pub show_all: bool,
    pub query: String,
    pub deleted: HashSet<String>,
    pub selected: usize,
}
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub enum SessionAction {
    #[default]
    Cancel,
    Open(usize),
    Rename(usize),
    DeleteCurrent,
    Failed(String),
}
pub type SessionResponse = (SessionAction, SessionNavigation);

pub struct SessionRequest {
    pub settings: Arc<dyn SettingsPort>,
    pub sessions: Vec<JsonMap>,
    pub options: SessionMenuOptions,
    pub navigation: Option<SessionNavigation>,
    pub browse_only: bool,
}

pub async fn select_session_menu(
    mut sessions: Vec<JsonMap>,
    options: SessionMenuOptions,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<Option<isize>, String> {
    if sessions.is_empty() {
        return Ok(None);
    }
    let mut navigation = None;
    loop {
        let (action, nav) = ui
            .choose_sessions(SessionRequest {
                settings: settings.clone(),
                sessions: sessions.clone(),
                options: options.clone(),
                navigation,
                browse_only: false,
            })
            .await;
        match action {
            SessionAction::Cancel => return Ok(None),
            SessionAction::DeleteCurrent => return Ok(Some(-1)),
            SessionAction::Open(index) => return Ok(Some(index as isize)),
            SessionAction::Failed(e) => return Err(e),
            SessionAction::Rename(index) => {
                let item = sessions
                    .get_mut(index)
                    .ok_or("Session index out of range")?;
                let initial = item
                    .get("title")
                    .and_then(|v| v.as_str())
                    .unwrap_or_default()
                    .to_owned();
                let title = ui
                    .ask_local_text(
                        localize(settings.as_ref(), "menu.sessions_rename_prompt"),
                        initial,
                        None,
                        settings.clone(),
                    )
                    .await;
                if let Some(title) = title {
                    let id = item
                        .get("id")
                        .and_then(|v| v.as_str())
                        .ok_or("Missing session ID")?
                        .to_owned();
                    let store = options
                        .service
                        .clone()
                        .ok_or("Session store is unavailable")?;
                    let name = title.clone();
                    tokio::task::spawn_blocking(move || store.rename(&id, &name))
                        .await
                        .map_err(|e| e.to_string())??;
                    item.insert("title".into(), title.into());
                }
                navigation = Some(nav);
            }
        }
    }
}
