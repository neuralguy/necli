//! Render and persist neutral plans; completed plans leave the live region once.
use super::{
    super::text_layout::clip_visible,
    projection::CliAgentProjection,
    render_store::RenderStore,
    renderer_primitives::Lines,
    working_view::{cfg, limit, strong, style, tr},
};
use crate::core::models::planning::{plan_to_snapshot, Plan, StepStatus};
use ratatui::{
    style::Modifier,
    text::{Line, Span},
};
use std::sync::Arc;
pub const _PLAN_ZONE: &str = "plan";

pub fn render_plan_panel(
    plan: &Plan,
    focus_index: Option<i64>,
    full: bool,
    collapsed: bool,
    hint: &str,
) -> Lines {
    let total = plan.steps.len();
    let indices = if !full && total > 0 {
        let i = focus_index
            .map(|i| i.max(0) as usize)
            .or_else(|| plan.current_step_index())
            .unwrap_or_default()
            .min(total - 1);
        (if collapsed { i } else { i.saturating_sub(1) })..(i + 2).min(total)
    } else {
        0..total
    };
    let mut title = format!("{} Plan [{}]", cfg("tools.plan.emoji"), plan.progress_str());
    let header_style = if plan.is_complete() {
        title.push_str(&format!(" {}", cfg("symbols.done")));
        strong("success")
    } else if plan.current_step().is_none() {
        strong("info").add_modifier(Modifier::DIM)
    } else {
        strong("info")
    };
    let mut header = Line::from(Span::styled(title, header_style));
    let subtitle = clip_visible(
        plan.goal.replace('\n', " ").trim(),
        limit("limits.plan_goal_width", 100),
        &cfg("symbols.ellipsis"),
    );
    if !subtitle.is_empty() {
        header.push_span(Span::styled(format!("  {subtitle}"), style("secondary")))
    }
    header.push_span(Span::styled(format!("  {hint}"), style("secondary")));
    let mut rows = vec![header];
    for index in indices {
        let step = &plan.steps[index];
        let (symbol, paint) = match step.status {
            StepStatus::Pending => ("plan_pending", style("secondary")),
            StepStatus::InProgress => ("plan_active", strong("info")),
            StepStatus::Done => ("plan_done", style("success")),
            StepStatus::Skipped => ("plan_skipped", style("warning").add_modifier(Modifier::DIM)),
        };
        let mut line = Line::raw(" ".repeat(limit("spacing.plan_indent", 2)));
        line.push_span(Span::styled(
            format!("{}. {} ", index + 1, cfg(&format!("symbols.{symbol}"))),
            paint,
        ));
        let body = if step.status == StepStatus::Skipped {
            paint.add_modifier(Modifier::CROSSED_OUT)
        } else {
            paint
        };
        line.push_span(Span::styled(step.title.clone(), body));
        rows.push(line);
    }
    rows
}

pub fn print_static(projection: &CliAgentProjection, renderable: Lines) {
    if let Some(capture) = projection.static_capture.as_ref() {
        capture(renderable);
        return;
    }
    if projection
        .context
        .as_ref()
        .is_some_and(|c| c.try_lock().is_some_and(|ctx| ctx.silent_console))
    {
        return;
    }
    super::shell_scope::print_static(renderable);
}
pub fn print_block(projection: &mut CliAgentProjection, mut renderable: Lines) {
    if let Some(capture) = projection.block_capture.as_ref() {
        projection.console_printed_any = true;
        capture(renderable);
        return;
    }
    if projection.static_capture.is_none() && projection.console_printed_any {
        renderable.insert(0, Line::default())
    }
    projection.console_printed_any = true;
    print_static(projection, renderable);
}
pub fn render_store_for_output(projection: &mut CliAgentProjection) -> Option<&mut RenderStore> {
    (!projection.replay_active).then_some(&mut projection.render_store)
}
pub fn show_plan_update(
    projection: &mut CliAgentProjection,
    plan: &Plan,
    action: &str,
    focus: Option<i64>,
) -> Result<(), String> {
    if plan.steps.is_empty() {
        return Ok(());
    }
    let focus = focus
        .or_else(|| plan.current_step_index().map(|i| i as i64))
        .unwrap_or(0);
    print_block(
        projection,
        render_plan_panel(plan, Some(focus), true, false, "Ctrl+O"),
    );
    if let Some(store) = render_store_for_output(projection) {
        store.add_plan(plan_to_snapshot(plan), action, Some(focus))?;
    }
    Ok(())
}

#[derive(Default, Clone)]
pub struct PlanPanel {
    pub plan: Option<Plan>,
    pub expanded: bool,
    pub final_printed: bool,
}
impl PlanPanel {
    pub fn new() -> Self {
        Self::default()
    }
    fn activate(&self, projection: &mut CliAgentProjection) {
        let panel = self.clone();
        projection
            .dynamic
            .insert(_PLAN_ZONE.into(), Arc::new(move || panel.render()));
        if let Some(refresh) = &projection.refresh_activity {
            refresh()
        }
    }
    pub fn update(
        &mut self,
        projection: &mut CliAgentProjection,
        plan: &Plan,
        live: bool,
    ) -> Result<bool, String> {
        if plan.steps.is_empty() || !live {
            return Ok(false);
        }
        self.plan = Some(plan.clone());
        if plan.is_complete() {
            if !self.final_printed {
                self.final_printed = true;
                projection.dynamic.shift_remove(_PLAN_ZONE);
                show_plan_update(projection, plan, "", None)?;
            }
        } else {
            self.final_printed = false;
            self.activate(projection);
        }
        Ok(true)
    }
    pub fn toggle(&mut self, projection: &mut CliAgentProjection, live: bool) -> String {
        let Some(plan) = self.plan.as_ref().filter(|p| !p.steps.is_empty()) else {
            return tr("plan.none");
        };
        if plan.is_complete() {
            return tr("plan.completed");
        }
        self.expanded = !self.expanded;
        if live {
            self.activate(projection)
        }
        tr(if self.expanded {
            "plan.expanded"
        } else {
            "plan.collapsed"
        })
    }
    pub fn reset(&mut self, projection: &mut CliAgentProjection) {
        *self = Self::default();
        projection.dynamic.shift_remove(_PLAN_ZONE);
        if let Some(refresh) = &projection.refresh_activity {
            refresh()
        }
    }
    pub fn render(&self) -> Lines {
        let Some(plan) = self.plan.as_ref().filter(|p| !p.steps.is_empty()) else {
            return vec![];
        };
        render_plan_panel(
            plan,
            plan.current_step_index().map(|n| n as i64),
            self.expanded,
            !self.expanded,
            "/plan",
        )
    }
}
pub fn handle_plan_update(
    projection: &mut CliAgentProjection,
    plan: &Plan,
    live: bool,
) -> Result<bool, String> {
    let mut panel = projection.plan_panel.take().unwrap_or_default();
    let result = panel.update(projection, plan, live);
    projection.plan_panel = Some(panel);
    result
}
pub fn toggle_plan(projection: &mut CliAgentProjection, live: bool) -> String {
    let mut panel = projection.plan_panel.take().unwrap_or_default();
    let message = panel.toggle(projection, live);
    projection.plan_panel = Some(panel);
    message
}
pub fn reset_plan_panel(projection: &mut CliAgentProjection) {
    if let Some(mut panel) = projection.plan_panel.take() {
        panel.reset(projection);
        projection.plan_panel = Some(panel)
    }
}
