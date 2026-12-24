use super::{append, pad, scalar, strong, style, text, Layout, Lines, Node};
use ratatui::text::{Line, Span};
use unicode_width::UnicodeWidthStr;

struct Edge<'a> {
    from: usize,
    to: usize,
    label: &'a str,
}

fn paths(names: &[&str], edges: &[Edge<'_>]) -> Lines {
    edges
        .iter()
        .map(|edge| {
            let mut row = Line::styled(names[edge.from].to_owned(), style("fg_primary"));
            row.push_span(Span::styled(" → ", style("info")));
            row.push_span(names[edge.to].to_owned());
            if !edge.label.is_empty() {
                row.push_span(Span::styled(
                    format!(": {}", edge.label),
                    style("fg_primary"),
                ));
            }
            row
        })
        .collect()
}

fn centered(name: &str, width: usize) -> String {
    let space = width.saturating_sub(name.width());
    format!(
        "{}{}{}",
        " ".repeat(space / 2),
        name,
        " ".repeat(space.div_ceil(2))
    )
}

fn sequence(names: &[&str], edges: &[Edge<'_>], width: usize) -> Lines {
    let size = width / names.len();
    if size < 4
        || names.iter().any(|name| name.width() > size)
        || edges.iter().any(|edge| edge.from == edge.to)
    {
        return paths(names, edges);
    }
    let mut header = Line::default();
    for name in names {
        header.push_span(Span::styled(centered(name, size), strong("accent")));
    }
    let mut rows = vec![header];
    let center = |i| size * i + size / 2;
    for edge in edges {
        let left = center(edge.from.min(edge.to));
        let right = center(edge.from.max(edge.to));
        let paint = style(if edge.from < edge.to {
            "info"
        } else {
            "accent"
        });
        for mut label in text(edge.label, paint, right - left - 1) {
            let mut line = Line::default();
            for i in 0..names.len() {
                let x = center(i);
                if x <= left || x >= right {
                    pad(&mut line, x);
                    line.push_span(Span::styled("│", style("muted")));
                }
                if x == left {
                    pad(&mut line, left + 1 + (right - left - 1 - label.width()) / 2);
                    append(&mut line, &mut label);
                }
            }
            rows.push(line);
        }
        let mut line = vec![' '; size * names.len()];
        for i in 0..names.len() {
            line[center(i)] = '│';
        }
        line[left + 1..right].fill('─');
        if edge.from < edge.to {
            line[right - 1] = '▶';
        } else {
            line[left + 1] = '◀';
        }
        rows.push(Line::styled(line.into_iter().collect::<String>(), paint));
    }
    rows
}

fn graph(names: &[&str], edges: &[Edge<'_>], width: usize, gap: usize) -> Lines {
    let mut incoming = vec![0; names.len()];
    for edge in edges {
        incoming[edge.to] += 1;
    }
    let mut ranks = vec![0; names.len()];
    let mut layers = Vec::new();
    let mut layer: Vec<_> = (0..names.len()).filter(|&i| incoming[i] == 0).collect();
    while !layer.is_empty() {
        let mut next = Vec::new();
        for &i in &layer {
            ranks[i] = layers.len();
            for edge in edges.iter().filter(|e| e.from == i) {
                incoming[edge.to] -= 1;
                if incoming[edge.to] == 0 {
                    next.push(edge.to);
                }
            }
        }
        layers.push(layer);
        layer = next;
    }
    if incoming.iter().any(|&v| v != 0)
        || edges
            .iter()
            .any(|e| ranks[e.from] + 1 != ranks[e.to] || !e.label.is_empty())
    {
        return paths(names, edges);
    }
    let sizes: Vec<_> = names.iter().map(|name| (name.width() + 4) | 1).collect();
    let extent = |layer: &[usize]| {
        layer.iter().map(|&id| sizes[id]).sum::<usize>() + gap * (layer.len() - 1)
    };
    let required = layers
        .iter()
        .map(|layer| extent(layer))
        .max()
        .unwrap_or_default();
    if required > width {
        return paths(names, edges);
    }
    let width = required;
    let mut centers = vec![0; names.len()];
    for layer in &layers {
        let mut x = (width - extent(layer)) / 2;
        for &id in layer {
            centers[id] = x + sizes[id] / 2;
            x += sizes[id] + gap;
        }
    }
    let mut rows = Vec::new();
    for (level, layer) in layers.iter().enumerate() {
        let mut band = [Line::default(), Line::default(), Line::default()];
        for &id in layer {
            let inside = sizes[id] - 2;
            let rule = "─".repeat(inside);
            for line in &mut band {
                pad(line, centers[id] - sizes[id] / 2);
            }
            let role = if level == 0 { "accent" } else { "info" };
            band[0].push_span(Span::styled(format!("╭{rule}╮"), style(role)));
            band[1].push_span(Span::styled(
                format!("│{}│", centered(names[id], inside)),
                strong(role),
            ));
            band[2].push_span(Span::styled(format!("╰{rule}╯"), style(role)));
        }
        rows.extend(band);
        let links: Vec<_> = edges.iter().filter(|e| ranks[e.from] == level).collect();
        if links.is_empty() {
            continue;
        }
        let mut arrow = vec![' '; width];
        let mut connector = vec![' '; width];
        let mut occupied = vec![false; width];
        for &from in layer {
            let targets: Vec<_> = links
                .iter()
                .filter(|e| e.from == from)
                .map(|e| centers[e.to])
                .collect();
            if targets.is_empty() {
                continue;
            }
            let x = centers[from];
            let left = targets.iter().copied().fold(x, usize::min);
            let right = targets.iter().copied().fold(x, usize::max);
            if occupied[left..=right].iter().any(|&used| used)
                && !links.iter().all(|e| e.to == links[0].to)
            {
                return paths(names, edges);
            }
            occupied[left..=right].fill(true);
            for target in targets {
                arrow[target] = '▼';
            }
        }
        for x in 0..width {
            if !occupied[x] {
                continue;
            }
            let up = links.iter().any(|edge| centers[edge.from] == x);
            let down = arrow[x] == '▼';
            let left = x > 0 && occupied[x - 1];
            let right = x + 1 < width && occupied[x + 1];
            connector[x] = match (up, down, left, right) {
                (true, true, true, true) => '┼',
                (true, true, true, false) => '┤',
                (true, true, false, true) => '├',
                (true, true, false, false) => '│',
                (true, false, true, true) => '┴',
                (true, false, true, _) => '╯',
                (true, false, _, _) => '╰',
                (false, true, true, true) => '┬',
                (false, true, true, _) => '╮',
                (false, true, _, _) => '╭',
                _ => '─',
            };
        }
        for line in [connector, arrow] {
            rows.push(Line::styled(
                line.into_iter().collect::<String>().trim_end().to_owned(),
                style("info"),
            ));
        }
    }
    rows
}

fn gantt(node: &Node<'_>, width: usize) -> Option<Lines> {
    let mut tasks = Vec::new();
    let mut end = 0.0f64;
    let mut names = 0;
    for task in node.array("items")? {
        let [name, start, stop] = task.as_array()?.as_slice() else {
            return None;
        };
        let (start, stop) = (start.as_f64()?, stop.as_f64()?);
        if start < 0.0 || stop < start {
            return None;
        }
        let name = format!("{}  {start}–{stop}", scalar(name)?);
        names = names.max(name.width());
        end = end.max(stop);
        tasks.push((name, start, stop));
    }
    if end == 0.0 || tasks.len() > 256 {
        return None;
    }
    let size = width.saturating_sub(names + 1);
    let mut rows = Vec::new();
    for (name, start, stop) in tasks {
        let mut line = Line::styled(name, style("fg_primary"));
        if size > 0 {
            let a = ((start / end * size as f64) as usize).min(size - 1);
            let b = (stop / end * size as f64).ceil() as usize;
            pad(&mut line, names + 1 + a);
            line.push_span(Span::styled(
                "█".repeat(b.saturating_sub(a).max(1)),
                style("info"),
            ));
        }
        rows.push(line);
    }
    Some(rows)
}

impl Layout<'_> {
    pub(super) fn diagram(&self, node: &Node<'_>, width: usize) -> Option<Lines> {
        if node.name == "Gantt" {
            return gantt(node, width);
        }
        let mut names = Vec::new();
        let mut edges = Vec::new();
        for item in node.array("edges")? {
            let pair = item.as_array()?;
            if !(2..=3).contains(&pair.len()) || edges.len() >= 128 {
                return None;
            }
            let mut id = |index: usize| {
                let name = pair[index].as_str()?;
                if name.is_empty() || name.contains('\n') {
                    return None;
                }
                Some(names.iter().position(|&n| n == name).unwrap_or_else(|| {
                    names.push(name);
                    names.len() - 1
                }))
            };
            let from = id(0)?;
            let to = id(1)?;
            let label = if let Some(value) = pair.get(2) {
                value.as_str()?
            } else {
                ""
            };
            edges.push(Edge { from, to, label });
        }
        if edges.is_empty() {
            return None;
        }
        if node.name == "Sequence" {
            let label = edges.iter().map(|e| e.label.width() + 1).max()?;
            let participant = names.iter().map(|n| n.width()).max()?;
            let size = participant.max(label).max(4) + self.gap;
            Some(sequence(&names, &edges, width.min(size * names.len())))
        } else {
            Some(graph(&names, &edges, width, self.gap))
        }
    }
}
