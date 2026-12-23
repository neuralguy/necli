use super::{
    constants::VIEW_OUTPUT_BUDGET,
    keyboards::label,
    view_helpers::{clip, escape_html},
};
use crate::{
    core::{
        models::background::BackgroundJobSnapshot,
        ports::{background::BackgroundProcessControl, settings::SettingsPort},
    },
    interfaces::shared::localization::Localization,
};
use std::sync::Arc;

#[derive(Clone)]
pub struct BackgroundJobView {
    pub settings: Arc<dyn SettingsPort>,
    pub processes: Arc<dyn BackgroundProcessControl>,
    pub snapshot: BackgroundJobSnapshot,
}
impl BackgroundJobView {
    pub fn new(
        settings: Arc<dyn SettingsPort>,
        processes: Arc<dyn BackgroundProcessControl>,
        snapshot: BackgroundJobSnapshot,
    ) -> Self {
        Self {
            settings,
            processes,
            snapshot,
        }
    }
    pub fn label(&self) -> String {
        format!("⏳ {}", clip(&self.snapshot.command, 42))
    }
    pub fn finish(&mut self, mut snapshot: BackgroundJobSnapshot) {
        if let Some((offset, _)) = snapshot
            .output
            .char_indices()
            .rev()
            .nth(VIEW_OUTPUT_BUDGET - 1)
        {
            snapshot.output.drain(..offset);
        }
        self.snapshot = snapshot;
    }
    pub fn render_at(&self, now: f64) -> String {
        let localization = Localization::new(self.settings.as_ref());
        let snapshot = &self.snapshot;
        let status = label(&localization, &format!("tgm.job_{}", snapshot.status));
        let (end, output) = if snapshot.status == "running" {
            (
                now,
                self.processes
                    .snapshot_job_output(&snapshot.id, Some(VIEW_OUTPUT_BUDGET as i64)),
            )
        } else {
            (snapshot.finished_at, snapshot.output.clone())
        };
        let duration =
            localization.format_duration((end - snapshot.started_at).max(0.), false, false);
        let mut lines = vec![
            format!(
                "<b>{}</b> · <code>{}</code>",
                label(&localization, "tgm.bg_title"),
                escape_html(&snapshot.id)
            ),
            format!(
                "<pre>{}{}</pre>",
                '$',
                escape_html(clip(&snapshot.command, 400))
            ),
            format!("{status} · {duration}"),
        ];
        if !matches!(output.trim(), "" | "(no output)") {
            lines.push(format!("<pre>{}</pre>", escape_html(output)));
        }
        lines.join("\n")
    }
    pub fn render(&self) -> String {
        self.render_at(crate::infrastructure::tools::runtime::background::monotonic())
    }
}
