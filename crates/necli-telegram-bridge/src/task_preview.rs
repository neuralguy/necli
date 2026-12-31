use super::{
    background_views::BackgroundJobView,
    keyboards::{label, Rows},
    subagent_views::SubagentView,
};
use crate::{core::ports::settings::SettingsPort, interfaces::shared::localization::Localization};
use futures::future::BoxFuture;
use indexmap::IndexMap;
use parking_lot::Mutex;
use std::sync::Arc;
use tokio::sync::{Mutex as AsyncMutex, Notify};

#[derive(Clone)]
pub enum Entry {
    Subagent(SubagentView),
    Background(BackgroundJobView),
}
impl Entry {
    pub fn label(&self) -> String {
        match self {
            Self::Subagent(v) => v.label(),
            Self::Background(v) => v.label(),
        }
    }
    pub fn render(&self) -> Result<String, String> {
        match self {
            Self::Subagent(v) => v.render(),
            Self::Background(v) => Ok(v.render()),
        }
    }
}
impl From<SubagentView> for Entry {
    fn from(v: SubagentView) -> Self {
        Self::Subagent(v)
    }
}
impl From<BackgroundJobView> for Entry {
    fn from(v: BackgroundJobView) -> Self {
        Self::Background(v)
    }
}
pub type Edit =
    Arc<dyn Fn(i64, String, Rows, bool) -> BoxFuture<'static, Result<bool, String>> + Send + Sync>;
#[derive(Default)]
pub struct PreviewData {
    pub entries: IndexMap<usize, Entry>,
    _entry_ids: usize,
    pub summary: Option<String>,
    pub page: usize,
    pub selection: Option<usize>,
    pub plan: String,
    pub showing_plan: bool,
    pub has_log: bool,
    pub showing_log: bool,
    pub action: String,
    pub stream_status: String,
    pub stop_action: String,
    pub stopped: bool,
    _finished_selection: Option<Entry>,
    _last_render: Option<(String, Rows)>,
}
impl PreviewData {
    pub fn last_page(&self) -> usize {
        self.entries.len().saturating_sub(1) / TelegramTaskPreview::PAGE_SIZE
    }
    pub fn running(&self) -> bool {
        self.summary.is_none() || !self.entries.is_empty()
    }
}
pub struct TelegramTaskPreview {
    pub message_id: i64,
    pub settings: Arc<dyn SettingsPort>,
    pub edit: Edit,
    pub rich: bool,
    pub session_id: Option<String>,
    pub changed: Notify,
    pub data: Mutex<PreviewData>,
    _edit_lock: AsyncMutex<()>,
}
impl TelegramTaskPreview {
    pub const PAGE_SIZE: usize = 3;
    pub fn new(
        message_id: i64,
        settings: Arc<dyn SettingsPort>,
        edit: Edit,
        rich: bool,
        session_id: Option<String>,
    ) -> Self {
        Self {
            message_id,
            settings,
            edit,
            rich,
            session_id,
            changed: Notify::new(),
            data: Default::default(),
            _edit_lock: Default::default(),
        }
    }
    pub fn running(&self) -> bool {
        self.data.lock().running()
    }
    pub fn closed(&self) -> bool {
        let d = self.data.lock();
        !d.running()
            && d.selection.is_none()
            && d.plan.is_empty()
            && !d.has_log
            && self.session_id.is_none()
    }
    pub fn last_page(&self) -> usize {
        self.data.lock().last_page()
    }
    pub fn add(&self, entry: impl Into<Entry>) -> usize {
        let mut d = self.data.lock();
        let entry_id = d._entry_ids;
        d._entry_ids += 1;
        d.entries.insert(entry_id, entry.into());
        self.changed.notify_one();
        entry_id
    }
    pub fn finish_entry(&self, entry_id: usize) -> Result<(), String> {
        let mut d = self.data.lock();
        let entry = d
            .entries
            .shift_remove(&entry_id)
            .ok_or("missing preview entry")?;
        d.page = d.page.min(d.last_page());
        if d.selection == Some(entry_id) {
            d._finished_selection = Some(entry)
        }
        self.changed.notify_one();
        Ok(())
    }
    pub fn clear_stream_status(&self) {
        let mut d = self.data.lock();
        if !d.stream_status.is_empty()
            || !d.stop_action.is_empty()
            || d.stopped
            || !d.action.is_empty()
        {
            d.action.clear();
            d.stream_status.clear();
            d.stop_action.clear();
            d.stopped = false;
            self.changed.notify_one();
        }
    }
    fn _preview_rows(&self, d: &PreviewData) -> Rows {
        let l = Localization::new(&*self.settings);
        let t = |key: &str| label(&l, key);
        let mut rows = d
            .entries
            .iter()
            .skip(d.page * Self::PAGE_SIZE)
            .take(Self::PAGE_SIZE)
            .map(|(id, entry)| vec![(entry.label(), format!("taskv:run:{id}"))])
            .collect::<Rows>();
        if !d.plan.is_empty() {
            rows.insert(0, vec![(t("tgm.task_plan"), "taskv:plan".into())])
        }
        if d.has_log {
            let (key, action) = if d.showing_log {
                ("tgm.task_log_hide", "taskv:log:hide")
            } else {
                ("tgm.task_log_show", "taskv:log:show")
            };
            rows.insert(0, vec![(t(key), action.into())])
        }
        let last = d.last_page();
        if last > 0 {
            let mut controls = vec![];
            if d.page > 0 {
                controls.push(("←".into(), format!("taskv:page:{}", d.page - 1)))
            }
            controls.push((
                format!("{}/{}", d.page + 1, last + 1),
                "taskv:preview".into(),
            ));
            if d.page < last {
                controls.push(("→".into(), format!("taskv:page:{}", d.page + 1)))
            }
            rows.push(controls);
        }
        if self.rich && (self.session_id.is_some() || !d.stop_action.is_empty()) {
            rows.push(vec![])
        }
        if self.session_id.is_some() {
            rows.push(vec![(t("tgm.btn_export"), "taskv:export".into())])
        }
        if !d.stop_action.is_empty() {
            rows.push(vec![(t("tgm.stop_interrupt"), d.stop_action.clone())])
        }
        rows
    }
    pub fn navigate(&self, action: &str) -> bool {
        let mut d = self.data.lock();
        if action == "plan" && !d.plan.is_empty() {
            d.showing_plan = true;
            return true;
        }
        if action == "preview" {
            d.showing_plan = false;
            d.selection = None;
            d._finished_selection = None;
            return true;
        }
        if matches!(action, "log:show" | "log:hide")
            && d.has_log
            && d.selection.is_none()
            && !d.showing_plan
        {
            d.showing_log = action == "log:show";
            return true;
        }
        let (target, value) = action.split_once(':').unwrap_or((action, ""));
        let (index_text, detail) = value.split_once(':').unwrap_or((value, ""));
        if !index_text.bytes().all(|c| c.is_ascii_digit()) {
            return false;
        }
        let Ok(index) = index_text.parse::<usize>() else {
            return false;
        };
        if target == "page" && detail.is_empty() && index <= d.last_page() {
            d.page = index;
            d.showing_plan = false;
            d.selection = None;
            d._finished_selection = None;
            return true;
        }
        if target == "run" && detail.is_empty() && d.entries.contains_key(&index) {
            d.showing_plan = false;
            d.selection = Some(index);
            d._finished_selection = None;
            d.page = d.entries.get_index_of(&index).unwrap() / Self::PAGE_SIZE;
            if let Some(Entry::Subagent(entry)) = d.entries.get_mut(&index) {
                entry.navigate("overview");
            }
            return true;
        }
        if target != "detail" || d.selection != Some(index) {
            return false;
        }
        let entry = if d._finished_selection.is_some() {
            d._finished_selection.as_mut()
        } else {
            d.entries.get_mut(&index)
        };
        matches!(entry, Some(Entry::Subagent(_)))
            && if let Some(Entry::Subagent(view)) = entry {
                view.navigate(detail)
            } else {
                false
            }
    }
    fn render(
        &self,
        d: &PreviewData,
        live_summary: impl FnOnce() -> String,
    ) -> Result<(String, Rows), String> {
        let back = || {
            vec![vec![(
                label(&Localization::new(&*self.settings), "tgm.task_preview_back"),
                "taskv:preview".into(),
            )]]
        };
        if d.showing_plan {
            return Ok((d.plan.clone(), back()));
        }
        if let Some(selection) = d.selection {
            let entry = d
                ._finished_selection
                .as_ref()
                .or_else(|| d.entries.get(&selection))
                .ok_or("missing preview selection")?;
            let text = entry.render()?;
            let mut rows = back();
            if let Entry::Subagent(view) = entry {
                rows.extend(view.keyboard_rows(&format!("taskv:detail:{selection}:")))
            }
            return Ok((text, rows));
        }
        let mut text = d.summary.clone().unwrap_or_else(live_summary);
        if d.has_log && !d.showing_log {
            text = text
                .splitn(4, "\n\n")
                .enumerate()
                .filter_map(|(i, s)| (i != 2).then_some(s))
                .collect::<Vec<_>>()
                .join("\n\n");
        }
        let rows = self._preview_rows(d);
        if !d.stream_status.is_empty() || self.rich && d.has_log && d.showing_log {
            let mut sections = text
                .splitn(3, "\n\n")
                .map(str::to_string)
                .collect::<Vec<_>>();
            if !d.stream_status.is_empty() {
                sections.insert(2.min(sections.len()), format!("<i>{}</i>", d.stream_status))
            }
            if self.rich {
                sections.insert(2.min(sections.len()), "\u{a0}".into())
            }
            text = sections.join("\n\n")
        }
        Ok((text, rows))
    }
    pub async fn refresh(&self, live_summary: impl FnOnce() -> String) -> Result<bool, String> {
        let _edit = self._edit_lock.lock().await;
        let rendered = {
            let d = self.data.lock();
            let rendered = self.render(&d, live_summary)?;
            if d._last_render.as_ref() == Some(&rendered) {
                return Ok(true);
            }
            rendered
        };
        if !(self.edit)(
            self.message_id,
            rendered.0.clone(),
            rendered.1.clone(),
            self.rich,
        )
        .await?
        {
            return Ok(false);
        }
        self.data.lock()._last_render = Some(rendered);
        Ok(true)
    }
}
