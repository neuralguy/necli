use super::{strings, strong, style, Layout, Lines, Node};
use ratatui::{
    style::Color,
    text::{Line, Span},
};
use serde_json::Value;
use unicode_width::UnicodeWidthStr;

fn numbers(values: &[Value]) -> Option<Vec<f64>> {
    if values.is_empty() || values.len() > 2048 {
        return None;
    }
    values
        .iter()
        .map(|v| v.as_f64().filter(|n| n.abs() <= 1e100))
        .collect()
}

fn bounds(values: &[f64]) -> (f64, f64) {
    values
        .iter()
        .fold((f64::INFINITY, f64::NEG_INFINITY), |(min, max), &n| {
            (min.min(n), max.max(n))
        })
}

fn ratio(value: f64, min: f64, max: f64) -> f64 {
    if min == max {
        0.5
    } else {
        ((value - min) / (max - min)).clamp(0.0, 1.0)
    }
}

fn label(n: f64, step: Option<f64>) -> String {
    if n == 0.0 {
        return "0".into();
    }
    let decimals = step.map(|s| 1.0 - s.log10().floor());
    if !(0.001..1e6).contains(&n.abs()) {
        let precision = decimals.map_or(2, |d| {
            (n.abs().log10().floor() + d).clamp(2.0, 16.0) as usize
        });
        format!("{n:.precision$e}")
    } else {
        let precision = decimals.map_or(3, |d| d.clamp(3.0, 20.0) as usize);
        format!("{n:.precision$}")
            .trim_end_matches('0')
            .trim_end_matches('.')
            .into()
    }
}

fn bar(fraction: f64, width: usize, role: &str, track: &str) -> [Span<'static>; 2] {
    let units = (fraction.clamp(0.0, 1.0) * width as f64 * 8.0).round() as usize;
    let mut filled = "█".repeat(units / 8);
    if !units.is_multiple_of(8) {
        filled.push([' ', '▏', '▎', '▍', '▌', '▋', '▊', '▉'][units % 8]);
    }
    [
        Span::styled(filled, style(role)),
        Span::styled(track.repeat(width - units.div_ceil(8)), style("muted")),
    ]
}

fn bars(labels: &[String], values: &[f64], width: usize) -> Option<Lines> {
    let (min, max) = bounds(values);
    if min < 0.0 || values.len() > 256 {
        return None;
    }
    let names = labels.iter().map(|s| s.width()).max().unwrap_or_default();
    let amounts: Vec<_> = values.iter().map(|v| v.to_string()).collect();
    let digits = amounts.iter().map(String::len).max()?;
    let space = width.saturating_sub(names + digits + 2);
    let mut rows = Vec::new();
    for ((name, &n), amount) in labels.iter().zip(values).zip(amounts) {
        let mut line = Line::styled(
            format!(
                "{name}{}",
                " ".repeat(names.min(width).saturating_sub(name.width()) + 1)
            ),
            style("fg_primary"),
        );
        if space > 0 {
            let fraction = if max > 0.0 { n / max } else { 0.0 };
            line.spans.extend(bar(fraction, space, "info", " "));
        }
        line.push_span(Span::styled(
            format!(" {amount:>digits$}"),
            strong("fg_primary"),
        ));
        rows.push(line);
    }
    Some(rows)
}

fn stacked(node: &Node<'_>, width: usize) -> Option<Lines> {
    let values = node.array("values")?;
    let grouped = values.first()?.is_array();
    let groups = if grouped {
        if values.len() > 256 {
            return None;
        }
        values
            .iter()
            .map(|row| numbers(row.as_array()?))
            .collect::<Option<Vec<_>>>()?
    } else {
        vec![numbers(values)?]
    };
    let segments = groups[0].len();
    let mut maximum = 0.0f64;
    for row in &groups {
        if row.len() != segments || row.iter().any(|&v| v < 0.0) {
            return None;
        }
        maximum = maximum.max(row.iter().sum());
    }
    if maximum == 0.0 {
        return None;
    }
    let count = if grouped { groups.len() } else { segments };
    let labels = node.labels(count)?;
    let names = if grouped {
        labels.iter().map(|name| name.width()).max()? + 1
    } else {
        0
    };
    let mut rows = Vec::new();
    for (index, row) in groups.iter().enumerate() {
        let mut line = Line::default();
        let mut legend = Line::default();
        if grouped {
            line.push_span(labels[index].clone());
            super::pad(&mut line, names.min(width));
        }
        let mut acc = 0.0;
        let mut used = 0;
        for (i, value) in row.iter().enumerate() {
            let roles = ["info", "accent", "diff_meta", "warning"];
            let paint = style(roles[i % roles.len()]);
            acc += value;
            let end = (acc / maximum * width.saturating_sub(names) as f64).round() as usize;
            line.push_span(Span::styled("█".repeat(end.saturating_sub(used)), paint));
            used = end;
            let entry = if grouped {
                format!("{value}  ")
            } else {
                format!("{}: {value}  ", labels[i])
            };
            legend.push_span(Span::styled(entry, paint));
        }
        rows.extend([line, legend]);
    }
    Some(rows)
}

fn gradient(t: f64, low: Color, high: Color) -> Color {
    if let (Color::Rgb(r, g, b), Color::Rgb(x, y, z)) = (low, high) {
        let blend = |a: u8, b: u8| (a as f64 * (1.0 - t) + b as f64 * t).round() as u8;
        Color::Rgb(blend(r, x), blend(g, y), blend(b, z))
    } else if t < 0.5 {
        low
    } else {
        high
    }
}

fn y_ticks(min: f64, max: f64, height: usize, y_pos: impl Fn(f64) -> usize) -> Vec<String> {
    let mut ticks = vec![String::new(); height];
    if min == max || height == 1 {
        ticks[y_pos(max) / 4] = label(max, None);
        return ticks;
    }

    let target = (max - min) * 2.0 / height as f64;
    let scale = 10_f64.powf(target.log10().floor());
    let step = [1.0, 2.0, 2.5, 5.0, 10.0]
        .map(|factor| factor * scale)
        .into_iter()
        .min_by(|a, b| (a - target).abs().total_cmp(&(b - target).abs()))
        .unwrap();
    ticks[0] = label(max, Some(step));
    ticks[height - 1] = label(min, Some(step));
    if step > 0.0 {
        let first = (min / step).ceil();
        for i in 0..height {
            let value = (first + i as f64) * step;
            if value >= max {
                break;
            }
            let row = y_pos(value) / 4;
            if ticks[row].is_empty() {
                ticks[row] = label(value, Some(step));
            }
        }
    }
    ticks
}

fn plot(
    kind: &str,
    values: &[f64],
    labels: &[String],
    width: usize,
    height: usize,
) -> Option<Lines> {
    let (mut min, mut max) = bounds(values);
    if kind == "area" {
        min = min.min(0.0);
        max = max.max(0.0);
    }
    let y_end = (height * 4 - 1) as f64;
    let y_pos = |n| ((1.0 - ratio(n, min, max)) * y_end).round() as usize;
    let ticks = y_ticks(min, max, height, y_pos);
    let digits = ticks.iter().map(String::len).max()?;
    let cells = width.saturating_sub(digits + 2);
    if cells < 2 || values.len() == 1 {
        return Some(
            labels
                .iter()
                .zip(values)
                .map(|(x, y)| Line::styled(format!("{x}: {y}"), style("fg_primary")))
                .collect(),
        );
    }
    let mut bits = vec![vec![0u8; cells]; height];
    let x_end = (cells * 2 - 1) as f64;
    let shifts = if kind == "area" {
        [[0, 0, 2, 2], [1, 1, 3, 3]]
    } else {
        [[0, 1, 2, 6], [3, 4, 5, 7]]
    };
    let mut dot = |x: usize, y: usize| {
        let shift = shifts[x % 2][y % 4];
        bits[y / 4][x / 2] |= 1 << shift;
    };
    let mut prev = (0usize, y_pos(values[0]));
    for (i, &v) in values.iter().enumerate() {
        let x = (x_end * i as f64 / (values.len() - 1) as f64).round() as usize;
        let y = y_pos(v);
        let (x0, y0) = prev;
        if kind == "scatter" {
            dot(x, y);
            dot(x ^ 1, y);
            dot(x, y ^ 1);
            dot(x ^ 1, y ^ 1);
        } else {
            let steps = (x - x0).max(y.abs_diff(y0)).max(1);
            for step in 0..=steps {
                let at = |a: usize, b: usize| (a * (steps - step) + b * step + steps / 2) / steps;
                dot(at(x0, x), at(y0, y));
            }
        }
        prev = (x, y);
    }
    if kind == "area" {
        let zero = y_pos(0.0);
        for x in 0..cells * 2 {
            let offset = x as f64 / x_end * (values.len() - 1) as f64;
            let i = offset.floor() as usize;
            let y = y_pos(
                values[i] + (values[(i + 1).min(values.len() - 1)] - values[i]) * offset.fract(),
            );
            for row in y.min(zero)..=y.max(zero) {
                dot(x, row);
            }
        }
    }
    let (top, bottom) = match kind {
        "area" => (style("info").fg?, style("diff_meta").fg?),
        "scatter" => (style("warning").fg?, style("subagent").fg?),
        _ => (style("accent").fg?, style("info").fg?),
    };
    let mut rows = Vec::new();
    for (i, (row, tick)) in bits.into_iter().zip(ticks).enumerate() {
        let points: String = row
            .into_iter()
            .map(|b| match b {
                _ if kind == "area" => [
                    ' ', '▘', '▝', '▀', '▖', '▌', '▞', '▛', '▗', '▚', '▐', '▜', '▄', '▙', '▟', '█',
                ][b as usize],
                0 => ' ',
                _ => char::from_u32(0x2800 + u32::from(b)).unwrap(),
            })
            .collect();
        let paint = gradient(i as f64 / (height - 1).max(1) as f64, top, bottom);
        rows.push(Line::from(vec![
            Span::styled(format!("{tick:>digits$} │"), style("dim_text")),
            Span::styled(points, paint),
        ]));
    }
    let mut axis = Line::styled(" ".repeat(digits + 2), style("dim_text"));
    let last = labels.len() - 1;
    let mut used = 0;
    for (i, name) in labels.iter().enumerate() {
        let x = ((cells - 1) * i / last)
            .saturating_sub(name.width() / 2)
            .min(cells.saturating_sub(name.width()));
        if i != 0
            && (x <= used || (i != last && x + name.width() + labels[last].width() + 1 > cells))
        {
            continue;
        }
        if name.width() <= cells {
            axis.push_span(Span::styled(
                format!("{}{name}", " ".repeat(x - used)),
                style("dim_text"),
            ));
            used = x + name.width();
        }
    }
    rows.push(axis);
    Some(rows)
}

impl Node<'_> {
    fn labels(&self, count: usize) -> Option<Vec<String>> {
        match self.array("labels") {
            Some(labels) if labels.len() == count => strings(labels),
            Some(_) => None,
            None => Some((1..=count).map(|i| i.to_string()).collect()),
        }
    }
}

impl Layout<'_> {
    pub(super) fn chart(&self, node: &Node<'_>, width: usize) -> Option<Lines> {
        let kind = match node.name {
            "Progress" => {
                let value = node.props.get("value")?.as_f64()?;
                let max = match node.props.get("max") {
                    Some(v) => v.as_f64()?,
                    None => 100.0,
                };
                if max <= 0.0 || !(0.0..=max).contains(&value) {
                    return None;
                }
                let fraction = value / max;
                let percent = format!(" {:.0}%", fraction * 100.0);
                let mut line = Line::default();
                if let Some(name) = node.string("label") {
                    line.push_span(Span::styled(format!("{name} "), style("fg_primary")));
                }
                let role = if node.props.contains_key("type") {
                    node.tone()?
                } else {
                    "bar_filled"
                };
                let mut size = width.saturating_sub(line.width() + percent.len());
                if !node.props.contains_key("width") {
                    size = size.min(self.bar_width);
                }
                line.spans.extend(bar(fraction, size, role, "─"));
                line.push_span(Span::styled(percent, strong(role)));
                return Some(vec![line]);
            }
            "Chart" => node.string("type")?,
            "BarChart" => "bar",
            _ => return None,
        };
        if kind == "stacked-bar" {
            return stacked(node, width);
        }
        let values = numbers(node.array("values")?)?;
        let labels = node.labels(values.len())?;
        match kind {
            "bar" => bars(&labels, &values, width),
            "line" | "area" | "scatter" => plot(kind, &values, &labels, width, self.chart_rows),
            "histogram" => {
                let (min, max) = bounds(&values);
                let bins = match node.props.get("bins") {
                    Some(n) => n.as_u64()?.clamp(1, 64) as usize,
                    None => (values.len() as f64).sqrt().ceil() as usize,
                };
                if min == max {
                    return bars(&[label(min, None)], &[values.len() as f64], width);
                }
                let mut counts = vec![0.0; bins];
                for n in values {
                    counts[((ratio(n, min, max) * bins as f64) as usize).min(bins - 1)] += 1.0;
                }
                let edge = |i| label(min + (max - min) * i as f64 / bins as f64, None);
                let names: Vec<_> = (0..bins)
                    .map(|i| format!("{}…{}", edge(i), edge(i + 1)))
                    .collect();
                bars(&names, &counts, width)
            }
            _ => None,
        }
    }
}
