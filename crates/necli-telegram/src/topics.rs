use super::{
    bridge::{AsyncCallback, BridgeServices, TelegramApi},
    rich_delivery::TelegramError,
};
use crate::{
    application::{sessions::service::SharedSession, telegram_pool::TelegramPoolService},
    core::ports::telegram_pool::TelegramPoolRepository,
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::json;
use std::{cell::Cell, future::Future, sync::Arc};
use tokio::sync::Mutex as AsyncMutex;
tokio::task_local! { static THREAD: Cell<(u64,i64)>; }
pub fn inherit<T>(future: impl Future<Output = T>) -> impl Future<Output = T> {
    let current = THREAD.try_with(Cell::get).unwrap_or_default();
    THREAD.scope(Cell::new(current), future)
}
pub struct TelegramTopics {
    pub bot: Arc<dyn TelegramApi>,
    pub username: String,
    pub chat_id: i64,
    pub services: BridgeServices,
    pub repository: Arc<dyn TelegramPoolRepository>,
    pub workdir: String,
    identity: u64,
    pub lock: AsyncMutex<()>,
    pub uploads: Mutex<IndexMap<i64, SharedSession>>,
}
fn title(name: &str) -> String {
    name.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(128)
        .collect()
}
fn missing_topic(error: &TelegramError) -> bool {
    let message = error.description().to_lowercase();
    matches!(error, TelegramError::BadRequest(_))
        && (message.contains("thread not found") || message.contains("topic_id_invalid"))
}
impl TelegramTopics {
    pub fn new(
        pool: &TelegramPoolService,
        bot: Arc<dyn TelegramApi>,
        username: String,
        chat_id: i64,
        services: BridgeServices,
    ) -> Result<Self, String> {
        let directory = services.runtime()?.working_directory();
        let workdir = directory
            .canonicalize()
            .or_else(|_| std::path::absolute(directory))
            .map_err(|e| e.to_string())?
            .to_string_lossy()
            .into_owned();
        Ok(Self {
            bot,
            username,
            chat_id,
            services,
            repository: pool.repository.clone(),
            workdir,
            identity: rand::random(),
            lock: Default::default(),
            uploads: Default::default(),
        })
    }
    pub fn thread(&self) -> i64 {
        THREAD
            .try_with(Cell::get)
            .ok()
            .filter(|(id, _)| *id == self.identity)
            .map_or(0, |(_, thread)| thread)
    }
    pub fn set_thread(&self, thread: i64) {
        let _ = THREAD.try_with(|v| v.set((self.identity, thread)));
    }
    pub async fn scope<T>(&self, thread: i64, future: impl Future<Output = T>) -> T {
        THREAD
            .scope(Cell::new((self.identity, thread)), future)
            .await
    }
    pub fn bindings(&self) -> Result<IndexMap<i64, (String, bool)>, String> {
        self.repository
            .topics(self.bot.id(), self.chat_id, &self.workdir)
    }
    pub fn bind(
        &self,
        thread: i64,
        session_id: Option<&str>,
        automatic: bool,
    ) -> Result<(), String> {
        self.repository.bind_topic(
            self.bot.id(),
            self.chat_id,
            &self.workdir,
            thread,
            session_id,
            automatic,
        )
    }
    pub fn find(&self, session_id: &str) -> Result<Option<i64>, String> {
        Ok(self
            .bindings()?
            .into_iter()
            .find_map(|(id, (saved, _))| (saved == session_id).then_some(id)))
    }
    pub fn prepare(
        &self,
        thread: i64,
        preview: &str,
        mut automatic: bool,
        upload: bool,
    ) -> Result<SharedSession, String> {
        let sessions = self.services.sessions()?;
        let binding = self.bindings()?.shift_remove(&thread);
        let mut session = self.uploads.lock().shift_remove(&thread);
        if let Some((saved, auto)) = &binding {
            automatic = *auto;
            if session.is_none() {
                session = self.services.runtime()?.session();
                if session.as_ref().is_none_or(|s| s.lock().id != *saved) {
                    session = sessions.load(saved)?.map(|s| Arc::new(Mutex::new(s)))
                }
            }
        }
        let session = match session {
            Some(session) => session,
            None => Arc::new(Mutex::new(sessions.create(&self.workdir)?)),
        };
        {
            let mut s = session.lock();
            if !preview.is_empty() && s.message_count() == 0 {
                sessions.rename(&mut s, preview)?
            }
            if binding.as_ref().is_none_or(|(id, _)| id != &s.id) {
                self.bind(thread, Some(&s.id), automatic)?
            }
            if upload && s.message_count() == 0 {
                self.uploads.lock().insert(thread, session.clone());
            }
        }
        Ok(session)
    }
    pub async fn name_first_turn(
        &self,
        thread: i64,
        session: &SharedSession,
        preview: &str,
    ) -> Result<(), String> {
        let (id, name) = {
            let s = session.lock();
            (
                s.id.clone(),
                title(if s.title.is_empty() {
                    preview
                } else {
                    &s.title
                }),
            )
        };
        if thread == 0 || self.bindings()?.get(&thread) != Some(&(id.clone(), true)) {
            return Ok(());
        }
        if let Err(error) = self
            .bot
            .call(
                "editForumTopic",
                json!({"chat_id":self.chat_id,"message_thread_id":thread,"name":name}),
                vec![],
            )
            .await
        {
            self.services.diagnostics.record(
                "warning",
                "telegram.topic.rename_failed",
                "Не удалось назвать тему",
                json!({"exception":error.to_string()}).as_object().unwrap(),
            );
        }
        self.bind(thread, Some(&id), false)
    }
    pub async fn delete(
        &self,
        session_id: &str,
        thread: i64,
        busy: impl Fn() -> bool,
        reset_active: Option<AsyncCallback>,
    ) -> Result<bool, String> {
        let _lock = self.lock.lock().await;
        if busy() || thread == 0 || self.find(session_id)? != Some(thread) {
            return Ok(false);
        }
        if let Err(error) = self
            .bot
            .call(
                "deleteForumTopic",
                json!({"chat_id":self.chat_id,"message_thread_id":thread}),
                vec![],
            )
            .await
        {
            if !missing_topic(&error) {
                return Err(error.into());
            }
        }
        let runtime = self.services.runtime()?;
        let sessions = self.services.sessions()?;
        if runtime.session().is_some_and(|s| s.lock().id == session_id) {
            if let Some(reset) = reset_active {
                reset().await?
            } else {
                let run = runtime.agent_run();
                sessions.new_chat(&*run, &self.workdir).await?;
                if let Some(permissions) = &self.services.permissions {
                    permissions.reset_session()?
                }
                let skills = run.context().lock().skills.clone();
                if let Some(skills) = skills {
                    skills.reset()
                }
            }
        }
        sessions.delete(session_id)?;
        self.bind(thread, None, false)?;
        self.uploads.lock().shift_remove(&thread);
        if let Some(pinned) = self
            .services
            .pinned
            .as_ref()
            .filter(|p| p.get_pinned().contains(session_id))
        {
            pinned.toggle(session_id)?;
        }
        Ok(true)
    }
    async fn _create(&self, name: &str, session_id: Option<&str>) -> Result<i64, String> {
        let topic = self
            .bot
            .call(
                "createForumTopic",
                json!({"chat_id":self.chat_id,"name":title(name)}),
                vec![],
            )
            .await?;
        let thread = topic["message_thread_id"]
            .as_i64()
            .ok_or("missing topic thread")?;
        if let Some(id) = session_id {
            self.bind(thread, Some(id), false)?
        } else {
            self.prepare(thread, "", true, false)?;
        }
        Ok(thread)
    }
    pub async fn ensure_thread(&self, title: &str, session_id: &str) -> Result<(), String> {
        let _lock = self.lock.lock().await;
        if self.find(session_id)?.is_none() {
            self._create(title, Some(session_id)).await?;
        }
        Ok(())
    }
    pub async fn open(&self, title: &str, session_id: Option<&str>) -> Result<String, String> {
        let _lock = self.lock.lock().await;
        let base = format!("https://t.me/{}", self.username);
        if let Some(id) = session_id {
            if self.services.sessions()?.load(id)?.is_none() {
                return Err("Session not found".into());
            }
            if let Some(thread) = self.find(id)? {
                if thread == 0 {
                    return Ok(base);
                }
                match self.bot.call("sendChatAction",json!({"chat_id":self.chat_id,"message_thread_id":thread,"action":"typing"}),vec![]).await{
                    Ok(_)=>return Ok(format!("{base}/{thread}")),Err(e) if missing_topic(&e)=>{},Err(e)=>return Err(e.into())
                }
            }
        }
        let thread = self._create(title, session_id).await?;
        Ok(format!("{base}/{thread}"))
    }
}
