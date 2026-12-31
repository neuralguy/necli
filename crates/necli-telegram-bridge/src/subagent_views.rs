use super::{
    event_mirror::{format_task_status, token_counts, tr},
    keyboards::{label, Rows},
    projection::{TelegramProjection, TelegramSubagentBuffer, TelegramSubagentRun},
    view_helpers::{clip, escape_html},
};
use crate::{core::ports::settings::SettingsPort, interfaces::shared::localization::Localization};
use parking_lot::Mutex;
use serde_json::json;
use std::sync::Arc;
pub fn _excerpt(text: &str, limit: usize) -> String {
    let text = clip(text, limit);
    let escaped = escape_html(&text);
    if escaped.chars().count() <= limit {
        return escaped;
    }
    let mut size = 0;
    for (offset, c) in text.char_indices() {
        size += escape_html(c).chars().count();
        if size >= limit {
            return format!("{}…", escape_html(&text[..offset]));
        }
    }
    escaped
}
pub fn _buffer_response(buffer: &TelegramSubagentBuffer) -> Result<String, String> {
    let text = buffer.streaming_text()?;
    if !text.trim().is_empty() {
        return Ok(text.trim().into());
    }
    Ok(buffer
        .response_history()?
        .into_values()
        .rev()
        .find(|text| !text.trim().is_empty())
        .unwrap_or_default())
}
#[derive(Clone)]
pub enum Tracker {
    Run(Arc<Mutex<TelegramSubagentRun>>),
    Projection(Arc<Mutex<TelegramProjection>>, String),
}
impl Tracker {
    pub fn read<T>(&self, op: impl FnOnce(&TelegramSubagentRun) -> T) -> T {
        match self {
            Self::Run(run) => op(&run.lock()),
            Self::Projection(projection, id) => op(&projection.lock().subagent_runs[id]),
        }
    }
}
#[derive(Clone)]
pub struct SubagentView {
    pub settings: Arc<dyn SettingsPort>,
    pub tracker: Tracker,
    pub agent_index: Option<usize>,
    pub page: usize,
}
impl SubagentView {
    pub const COLUMNS: usize = 4;
    pub const ROWS_PER_PAGE: usize = 3;
    pub const PAGE_SIZE: usize = Self::COLUMNS * Self::ROWS_PER_PAGE;
    pub fn new(settings: Arc<dyn SettingsPort>, tracker: Tracker) -> Self {
        Self {
            settings,
            tracker,
            agent_index: None,
            page: 0,
        }
    }
    pub fn label(&self) -> String {
        self.tracker.read(|tracker| {
            let name = if tracker.name.is_empty() {
                tracker
                    .buffers
                    .iter()
                    .map(|b| b.label.as_str())
                    .collect::<Vec<_>>()
                    .join(", ")
            } else {
                tracker.name.clone()
            };
            format!("🤖 {}", clip(&name, 42))
        })
    }
    pub fn overview_available(&self) -> bool {
        self.tracker
            .read(|tracker| tracker.phased || tracker.buffers.len() != 1)
    }
    pub fn last_page(&self) -> usize {
        self.tracker
            .read(|tracker| tracker.buffers.len().saturating_sub(1) / Self::PAGE_SIZE)
    }
    fn _render_worker(
        &self,
        buffer: &TelegramSubagentBuffer,
        overview: bool,
    ) -> Result<String, String> {
        let l = Localization::new(&*self.settings);
        let t = |key: &str| label(&l, key);
        let mut name = _excerpt(&buffer.label, 80);
        if overview {
            name = format!("{}. {name}", buffer.index + 1)
        }
        let status = t(&format!("tgm.sub_status_{}", buffer.status));
        let duration = l.format_duration(buffer.duration(), false, false);
        let mut header = format!(
            "<b>{}: {name}</b>\n{status} · {duration}",
            t("tgm.sub_title")
        );
        if !buffer.model_label.is_empty() {
            header.push_str(&format!(" · {}", _excerpt(&buffer.model_label, 80)))
        }
        if !buffer.phase.is_empty() {
            header.push_str(&format!(
                "\n{}: {}",
                t("tgm.sub_phase"),
                _excerpt(&buffer.phase, 80)
            ))
        }
        let prompt = buffer.prompt()?;
        if !prompt.is_empty() {
            header.push_str(&format!(
                "\n<blockquote>{}</blockquote>",
                _excerpt(&prompt, 240)
            ))
        }
        let tools = buffer.tool_events()?;
        let history = tools
            .iter()
            .skip(tools.len().saturating_sub(8))
            .map(|event| clip(&event.entry, 50))
            .collect::<Vec<_>>();
        let mut summary = format_task_status(
            &header,
            buffer.requests,
            buffer.call_count,
            buffer.input_tokens,
            buffer.cache_read_tokens,
            buffer.output_tokens,
            &history,
            &l,
            "",
            (buffer.call_count as usize).saturating_sub(history.len()),
            false,
            buffer.failed_calls,
            None,
        );
        let error = buffer.error()?;
        if !error.is_empty() {
            summary.push_str(&format!("\n<b>{}</b>", _excerpt(&error, 240)))
        }
        let response = _buffer_response(buffer)?;
        if !response.is_empty() {
            summary.push_str(&format!(
                "\n<blockquote>{}</blockquote>",
                _excerpt(&response, 600)
            ))
        }
        Ok(summary)
    }
    fn render_workflow(&self, run: &TelegramSubagentRun, l: &Localization<'_>) -> String {
        let mut chars = run.name.chars();
        let name = match chars.next() {
            Some(first) => _excerpt(&format!("{}{}", first.to_uppercase(), chars.as_str()), 100),
            None => label(l, "tgm.sub_workflow"),
        };
        let duration = |seconds| l.format_duration(seconds, false, false);
        let tokens = |input, cache, output| token_counts(input, cache, output, "  ");
        let sum = |f: fn(&TelegramSubagentBuffer) -> i64| run.buffers.iter().map(f).sum();
        let mut lines = vec![format!(
            "<b>{name}</b> · {} · {}",
            duration(run.elapsed()),
            tokens(
                sum(|b| b.input_tokens),
                sum(|b| b.cache_read_tokens),
                sum(|b| b.output_tokens),
            )
        )];
        if !run.error.is_empty() {
            lines.push(format!("<b>{}</b>", _excerpt(&run.error, 240)));
        } else if !run.running() {
            lines.push(label(l, &format!("tgm.sub_run_{}", run.status)));
        }

        let mut previous = None;
        for worker in run
            .buffers
            .iter()
            .skip(self.page * Self::PAGE_SIZE)
            .take(Self::PAGE_SIZE)
        {
            let index = worker.phase_index;
            if previous != Some(index) {
                let mut title = format!("{} {index}", label(l, "tgm.sub_phase"));
                if let Some(phase) = run.phases.get(&index) {
                    title.push_str(&format!(" · {}", duration(phase.elapsed())));
                }
                lines.push(format!("\n<b>{title}:</b>"));
                previous = Some(index);
            }
            let status = match worker.status.as_str() {
                "done" => "✅",
                "error" | "cancelled" | "skipped" => "❌",
                _ => "🛠️",
            };
            lines.push(format!(
                "{}. {status} <b>{}</b> · {} · {}",
                worker.index + 1,
                _excerpt(&worker.label, 45),
                tokens(
                    worker.input_tokens,
                    worker.cache_read_tokens,
                    worker.output_tokens
                ),
                duration(worker.duration())
            ));
        }
        lines.join("\n")
    }
    fn _render_overview(&self, run: &TelegramSubagentRun) -> String {
        let buffers = &run.buffers;
        let l = Localization::new(&*self.settings);
        let t = |key: &str| label(&l, key);
        if run.phased {
            return self.render_workflow(run, &l);
        }
        let mut header = format!("<b>{}</b>", t("tgm.sub_group"));
        if !run.name.is_empty() {
            header.push_str(&format!(" · {}", _excerpt(&run.name, 100)))
        }
        header.push_str(&format!(
            "\n{} · {}",
            t(&format!("tgm.sub_run_{}", run.status)),
            l.format_duration(run.elapsed(), false, false)
        ));
        let completed = buffers.iter().filter(|b| b.terminal()).count();
        let failed = buffers.iter().filter(|b| b.status == "error").count();
        header.push_str(&format!(
            "\n{}",
            tr(
                Some(&l),
                "tgm.sub_workers",
                json!({"done":completed,"total":buffers.len()})
            )
        ));
        if failed > 0 {
            header.push_str(&format!(
                " · {}",
                tr(Some(&l), "tgm.sub_failed", json!({"count":failed}))
            ))
        }
        if !run.error.is_empty() {
            header.push_str(&format!("\n<b>{}</b>", _excerpt(&run.error, 240)))
        }
        let sum = |f: fn(&TelegramSubagentBuffer) -> i64| buffers.iter().map(f).sum();
        let mut lines = vec![format_task_status(
            &header,
            sum(|b| b.requests),
            sum(|b| b.call_count),
            sum(|b| b.input_tokens),
            sum(|b| b.cache_read_tokens),
            sum(|b| b.output_tokens),
            &[],
            &l,
            "",
            0,
            false,
            sum(|b| b.failed_calls),
            None,
        )];
        let last = buffers.len().saturating_sub(1) / Self::PAGE_SIZE;
        if last > 0 {
            lines.push(String::new());
            lines.push(tr(
                Some(&l),
                "tgm.sub_page",
                json!({"page":self.page+1,"total":last+1}),
            ))
        } else if !buffers.is_empty() {
            lines.push(String::new())
        }
        for buffer in buffers
            .iter()
            .skip(self.page * Self::PAGE_SIZE)
            .take(Self::PAGE_SIZE)
        {
            let name = _excerpt(&buffer.label, 45);
            let status = t(&format!("tgm.sub_status_{}", buffer.status));
            lines.push(format!(
                "{}. <b>{name}</b> · {status} · {} · {} tok · {}: {}",
                buffer.index + 1,
                l.format_duration(buffer.duration(), false, false),
                buffer.total_tokens(),
                t("tgm.st_calls"),
                buffer.call_count
            ));
        }
        lines.join("\n")
    }
    pub fn render(&self) -> Result<String, String> {
        self.tracker.read(|run| {
            if !run.phased && run.buffers.len() == 1 {
                return self._render_worker(&run.buffers[0], false);
            }
            if let Some(index) = self.agent_index {
                return self
                    ._render_worker(run.buffers.get(index).ok_or("worker not found")?, true);
            }
            Ok(self._render_overview(run))
        })
    }
    pub fn keyboard_rows(&self, prefix: &str) -> Rows {
        if !self.overview_available() {
            return vec![];
        }
        let start = self.page * Self::PAGE_SIZE;
        let total = self.tracker.read(|tracker| tracker.buffers.len());
        let buttons = (start..total.min(start + Self::PAGE_SIZE))
            .map(|index| ((index + 1).to_string(), format!("{prefix}agent:{index}")))
            .collect::<Vec<_>>();
        let mut rows = buttons
            .chunks(Self::COLUMNS)
            .map(<[_]>::to_vec)
            .collect::<Rows>();
        let overview = (
            label(&Localization::new(&*self.settings), "tgm.sub_overview"),
            format!("{prefix}overview"),
        );
        let last = self.last_page();
        if last > 0 {
            rows.push(vec![
                (
                    "←".into(),
                    format!("{prefix}page:{}", self.page.saturating_sub(1)),
                ),
                overview,
                (
                    "→".into(),
                    format!("{prefix}page:{}", (self.page + 1).min(last)),
                ),
            ])
        } else if self.agent_index.is_some() {
            rows.push(vec![overview])
        }
        rows
    }
    pub fn navigate(&mut self, action: &str) -> bool {
        let (target, value) = action.split_once(':').unwrap_or((action, ""));
        if target == "overview" && value.is_empty() {
            self.agent_index = None;
            return true;
        }
        if !self.overview_available() || !value.bytes().all(|c| c.is_ascii_digit()) {
            return false;
        }
        let Ok(index) = value.parse::<usize>() else {
            return false;
        };
        match target {
            "agent" if self.tracker.read(|t| index < t.buffers.len()) => {
                self.agent_index = Some(index);
                self.page = index / Self::PAGE_SIZE
            }
            "page" if index <= self.last_page() => {
                self.page = index;
                self.agent_index = None
            }
            _ => return false,
        }
        true
    }
}
