use super::{
    cell, clip, estimated_cost, format_tokens, setting, style, tr, visible_width, History, Point,
    Row, Span, Stylize,
};

fn value(point: &Point, metric: usize) -> Option<f64> {
    match metric {
        0 => point.cost,
        1 => Some(point.tokens as f64),
        _ => Some(point.turns as f64),
    }
}

fn amount(value: f64, metric: usize) -> String {
    match metric {
        0 => estimated_cost(Some(value)),
        1 => format_tokens(value as i64),
        _ => format!("{value:.0}"),
    }
}

pub(super) fn draw(
    history: &History,
    days: i64,
    metric: usize,
    width: usize,
    room: usize,
) -> Vec<Row> {
    if history.series.is_empty() || room < 3 || history.sessions == 0 {
        return vec![];
    }
    let metric = if history.total.cost.is_none() {
        metric % 2 + 1
    } else {
        metric % 3
    };
    let label = tr(["col_cost", "metric_tokens", "tab_turns"][metric]);
    let mut caption = label;
    if let Some(previous) = history
        .previous
        .as_ref()
        .and_then(|point| value(point, metric))
        .filter(|n| *n > 0.)
    {
        let change = (value(&history.total, metric).unwrap_or_default() / previous - 1.) * 100.;
        caption.push_str(&format!("  {change:+.1}% {}", tr("vs_previous")));
    }
    let height = (room - 2).min(setting("chart_height").max(1));
    let count = history.series.len().min(width / 2).max(1);
    let mut values = Vec::with_capacity(count);
    for i in 0..count {
        let start = i * history.series.len() / count;
        let end = (i + 1) * history.series.len() / count;
        values.push(
            history.series[start..end]
                .iter()
                .filter_map(|p| value(p, metric))
                .sum::<f64>(),
        );
    }
    let peak = values.iter().copied().fold(0., f64::max);
    let maximum = format!("{} {}", tr("peak"), amount(peak, metric));
    let left = width.saturating_sub(visible_width(&maximum) + 1);
    let mut rows = vec![Row::from(vec![
        Span::styled(cell(&caption, left, false), style("dim_text")),
        Span::styled(format!(" {maximum}"), style("accent").bold()),
    ])];
    let blocks = [' ', '▁', '▂', '▃', '▄', '▅', '▆', '▇', '█'];
    let unit = if days == 1 {
        tr("hour_unit")
    } else {
        tr("day_unit")
    };
    let units = if days == 1 { 24 } else { days };
    let slots = (0..count)
        .map(|i| (i * width / count, (i + 1) * width / count))
        .collect::<Vec<_>>();
    let bar_width = setting("bar_width")
        .max(1)
        .min((width / count).saturating_sub(1).max(1));
    for level in (0..height).rev() {
        let mut row = Row::default();
        for (&value, &(start, end)) in values.iter().zip(&slots) {
            let units = if value > 0. {
                ((value / peak * (height * 8) as f64).round() as usize).max(1)
            } else {
                0
            };
            let block = blocks[units.saturating_sub(level * 8).min(8)];
            let pad = (end - start - bar_width) / 2;
            let (glyph, paint) = if block == ' ' && level == 0 {
                ('─', style("dim_text"))
            } else if value == peak {
                (block, style("accent").bold())
            } else {
                (block, style("bar_filled"))
            };
            row.push_span(" ".repeat(pad));
            row.push_span(Span::styled(glyph.to_string().repeat(bar_width), paint));
            row.push_span(" ".repeat(end - start - bar_width - pad));
        }
        rows.push(row);
    }
    let mut axis = String::new();
    let now = tr("now");
    let right = width.saturating_sub(visible_width(&now));
    for (i, &(start, end)) in slots.iter().enumerate() {
        let samples = history.series.len();
        let elapsed = i * samples / count;
        let remaining = (units as f64 * (samples - elapsed) as f64 / samples as f64).round() as i64;
        let text = format!("−{remaining}{unit}");
        let len = visible_width(&text);
        let pos = ((start + end) / 2).saturating_sub(len / 2);
        let used = visible_width(&axis);
        if pos + len + 1 >= right || (i > 0 && pos < used + len) {
            continue;
        }
        axis.push_str(&" ".repeat(pos - used));
        axis.push_str(&text);
    }
    rows.push(Row::styled(
        clip(&(cell(&axis, right, false) + &now), width),
        style("dim_text"),
    ));
    rows
}
