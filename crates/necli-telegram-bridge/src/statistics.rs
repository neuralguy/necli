use super::{
    commands::{MenuResult, TelegramMenu},
    keyboards::{build_inline_keyboard, Rows},
    status::_token_line,
    view_helpers::{clip, escape_html},
};
use crate::interfaces::shared::{
    formatting::{estimated_cost, format_tokens},
    statistics::{collect, History, Model, Snapshot, Turn, Usage, PERIODS, SECTIONS},
};
use serde_json::{json, Value};

const PAGE_SIZE: usize = 5;

fn total(m: &TelegramMenu, tokens: i64, cost: Option<f64>) -> String {
    format!(
        "<b>{}</b> · {}",
        escape_html(estimated_cost(cost)),
        m.tr("stats.tokens_count", json!({"n":format_tokens(tokens)}))
    )
}

fn breakdown(m: &TelegramMenu, usage: &Usage, workers: bool) -> String {
    let label = if workers {
        m.t("tgm.st_subagents")
    } else {
        m.t("stats.overview_main_short")
    };
    format!(
        "{label}: {} · {}",
        _token_line(usage.cache, usage.input, usage.output),
        escape_html(estimated_cost(usage.estimate()))
    )
}

fn overview(m: &TelegramMenu, s: &Snapshot, lines: &mut Vec<String>) {
    let mut summary = total(m, s.tokens(), s.estimate());
    if let Some(cost) = s.estimate().filter(|_| s.turn_count() > 1) {
        summary.push_str(" · ");
        summary.push_str(&m.tr(
            "stats.overview_cost_turn",
            json!({"cost":escape_html(estimated_cost(Some(cost / s.turn_count() as f64)))}),
        ));
    }
    lines.extend([
        summary,
        m.tr(
            "stats.overview_elapsed",
            json!({"duration":m.l().format_duration(s.elapsed,true,true)}),
        ),
        String::new(),
        format!("✉️ {}: {}", m.t("tgm.st_messages"), s.turn_count()),
        format!("⚡ {}: {}", m.t("tgm.st_requests"), s.requests),
        format!("🛠️ {}: {}", m.t("tgm.st_calls"), s.calls),
        String::new(),
    ]);
    if s.subagent_input + s.subagent_output > 0 {
        lines.push(format!(
            "<b>{}</b> · {}",
            m.t("stats.overview_main_short"),
            escape_html(estimated_cost(
                (!s.main_unpriced).then_some((s.total_cost - s.subagent_cost).max(0.))
            ))
        ));
    }
    lines.push(_token_line(s.cache_read, s.billed_input, s.output));
    if s.billed_input > 0 {
        lines.push(m.tr(
            "stats.overview_cache_share",
            json!({"pct":(100. * s.cache_read as f64 / s.billed_input as f64).round() as i64}),
        ));
    }
    if s.reasoning > 0 {
        lines.push(m.tr(
            "stats.overview_reasoning",
            json!({"n":format_tokens(s.reasoning)}),
        ));
    }
    if s.compression_count > 0 {
        lines.push(m.tr(
            "stats.overview_compressions",
            json!({"n":s.compression_count}),
        ));
    }
    if s.subagent_input + s.subagent_output > 0 {
        lines.push(String::new());
        lines.push(format!(
            "<b>{}</b> · {}",
            m.t("tgm.st_subagents"),
            escape_html(estimated_cost(
                (!s.subagent_unpriced).then_some(s.subagent_cost)
            ))
        ));
        lines.push(_token_line(
            s.subagent_cache_read,
            s.subagent_input,
            s.subagent_output,
        ));
    }
}

fn turn(m: &TelegramMenu, turn: &Turn, lines: &mut Vec<String>) {
    let usage = turn.total();
    lines.extend([
        String::new(),
        format!(
            "<b>#{}</b>  {}",
            turn.num,
            escape_html(clip(&turn.prompt, 100))
        ),
        format!(
            "{} · {}",
            total(m, usage.tokens(), usage.estimate()),
            m.l().format_duration(turn.wall, true, true)
        ),
        format!(
            "{} · {} · {}",
            escape_html(clip(&turn.model, 45)),
            m.tr(
                "stats.turn_replies",
                json!({"n":turn.replies + turn.worker_requests})
            ),
            m.tr(
                "stats.count_call",
                json!({"n":turn.calls + turn.worker_calls})
            )
        ),
    ]);
    if turn.workers.tokens() > 0 {
        lines.push(breakdown(m, &turn.main(), false));
        lines.push(breakdown(m, &turn.workers, true));
    } else {
        lines.push(_token_line(usage.cache, usage.input, usage.output));
    }
}

fn models(
    m: &TelegramMenu,
    items: &[Model],
    page: usize,
    cost: Option<f64>,
    lines: &mut Vec<String>,
) {
    for model in items.iter().skip(page * PAGE_SIZE).take(PAGE_SIZE) {
        let usage = model.total();
        let mut label = format!("<b>{}</b>", escape_html(clip(&model.name, 90)));
        if let Some(cost) = cost.filter(|cost| *cost > 0.) {
            label.push_str(&format!(" · {:.1}%", 100. * usage.cost / cost));
        }
        lines.extend([
            String::new(),
            label,
            total(m, usage.tokens(), usage.estimate()),
        ]);
        if model.workers.tokens() == 0 {
            lines.push(_token_line(usage.cache, usage.input, usage.output));
        } else {
            if model.main.tokens() > 0 {
                lines.push(breakdown(m, &model.main, false));
            }
            lines.push(breakdown(m, &model.workers, true));
        }
    }
}

fn history(m: &TelegramMenu, h: &History, period: Option<i64>, lines: &mut Vec<String>) {
    lines.extend([
        period.map_or_else(
            || m.t("stats.overall"),
            |n| m.tr("stats.last_n_days", json!({"n":n})),
        ),
        total(m, h.total.tokens, h.total.cost),
        format!(
            "{} · {}",
            m.tr("stats.count_session", json!({"n":h.sessions})),
            m.tr("stats.count_turn", json!({"n":h.total.turns}))
        ),
    ]);
    if let Some(peak) = h.series.iter().map(|p| p.tokens).max().filter(|v| *v > 0) {
        let graph: String = h
            .series
            .iter()
            .map(|p| {
                let height = (8. * p.tokens as f64 / peak as f64).ceil() as usize;
                ['·', '▁', '▂', '▃', '▄', '▅', '▆', '▇', '█'][height]
            })
            .collect();
        lines.push(format!("<code>{graph}</code>"));
        lines.push(format!(
            "{} · {} {}",
            m.t("tgm.st_tokens"),
            m.t("stats.peak"),
            format_tokens(peak)
        ));
    }
    if let Some(previous) = h.previous.filter(|p| p.tokens > 0) {
        lines.push(format!(
            "{:+.0}% {}",
            100. * (h.total.tokens as f64 / previous.tokens as f64 - 1.),
            m.t("stats.vs_previous")
        ));
    }
}

fn keyboard(m: &TelegramMenu, section: &str, page: usize, pages: usize, days: i64) -> Rows {
    let target = |tab: &str, page, days| format!("status:stats:{tab}:{page}:{days}");
    let button = |label: String, active, data| {
        if active {
            (format!("● {label}"), "noop".into())
        } else {
            (label, data)
        }
    };
    let mut rows = Vec::new();
    for pair in SECTIONS.chunks(2) {
        rows.push(
            pair.iter()
                .map(|tab| {
                    button(
                        m.t(&format!("stats.tab_{tab}")),
                        *tab == section,
                        target(tab, 0, days),
                    )
                })
                .collect(),
        );
    }
    if section == "history" {
        rows.push(
            PERIODS
                .iter()
                .map(|period| {
                    let label = match period {
                        Some(1) => format!("24{}", m.t("stats.hour_unit")),
                        Some(n) => format!("{n}{}", m.t("stats.day_unit")),
                        None => m.t("stats.all_time"),
                    };
                    let n = period.unwrap_or_default();
                    button(label, n == days, target(section, 0, n))
                })
                .collect(),
        );
    }
    if pages > 1 {
        rows.push(vec![
            (
                "‹".into(),
                target(section, (page + pages - 1) % pages, days),
            ),
            (format!("{} / {pages}", page + 1), "noop".into()),
            ("›".into(), target(section, (page + 1) % pages, days)),
        ]);
    }
    rows.push(vec![
        (m.t("tgm.btn_status"), "status:refresh".into()),
        (m.t("tgm.btn_refresh_status"), target(section, page, days)),
    ]);
    rows
}

pub(super) async fn show(
    m: &TelegramMenu,
    cb: &Value,
    section: &str,
    page: &str,
    days: &str,
) -> MenuResult {
    let (Ok(mut page), Ok(days)) = (page.parse::<usize>(), days.parse::<i64>()) else {
        return m.stale(cb).await;
    };
    let period = (days != 0).then_some(days);
    if !SECTIONS.contains(&section) || !PERIODS.contains(&period) {
        return m.stale(cb).await;
    }
    let mut lines = vec![format!(
        "📊 <b>{}</b> · {}",
        m.t("stats.title"),
        m.t(&format!("stats.tab_{section}"))
    )];
    let mut pages = 1;
    if section == "history" {
        let sessions = m.services.sessions.clone();
        let report = tokio::task::spawn_blocking(move || sessions.get_statistics(period))
            .await
            .map_err(|error| error.to_string())
            .and_then(|result| result);
        match report {
            Ok(data) => {
                let h = History::from(&data);
                history(m, &h, period, &mut lines);
                pages = h.models.len().div_ceil(PAGE_SIZE).max(1);
                page = page.min(pages - 1);
                models(m, &h.models, page, h.total.cost, &mut lines);
            }
            Err(error) => {
                m.services.diagnostics.record(
                    "warning",
                    "stats_query_failed",
                    &error,
                    &Default::default(),
                );
                lines.push(m.t("stats.query_failed"));
            }
        }
    } else if let Some(session) = m.services.runtime.session() {
        let model = m.services.runtime.agent_run().model();
        let s = collect(
            &session.lock(),
            &model.model_id,
            m.services.model_stats.as_ref(),
        )?;
        lines.push(escape_html(clip(&s.title, 90)));
        let count = match section {
            "turns" => s.turns.len(),
            "models" => s.models.len(),
            _ => 1,
        };
        pages = count.div_ceil(PAGE_SIZE).max(1);
        page = page.min(pages - 1);
        if count == 0 {
            lines.push(m.t("stats.no_data"));
        } else {
            match section {
                "turns" => {
                    for item in s.turns.iter().rev().skip(page * PAGE_SIZE).take(PAGE_SIZE) {
                        turn(m, item, &mut lines);
                    }
                }
                "models" => models(m, &s.models, page, s.estimate(), &mut lines),
                _ => {
                    lines.push(String::new());
                    overview(m, &s, &mut lines);
                }
            }
        }
    } else {
        lines.push(m.t("tgm.stop_none"));
    }
    let rows = keyboard(m, section, page, pages, days);
    m.bridge
        .edit_inline_message(cb, &lines.join("\n"), build_inline_keyboard(&rows))
        .await;
    Ok(())
}
