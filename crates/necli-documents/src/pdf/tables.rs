use super::{
    layout::{ExtractedPage, Line},
    preview::bounds,
};
use hayro::kurbo::{Point, Rect};
use serde_json::json;
use std::collections::{BTreeMap, BTreeSet};

type Seg = (f64, f64, f64);
#[derive(Default)]
pub(super) struct Edges {
    h: Vec<Seg>,
    v: Vec<Seg>,
}

struct Axis {
    pos: f64,
    intervals: Vec<(f64, f64)>,
}
impl Axis {
    fn index(mut edges: Vec<Seg>) -> Vec<Self> {
        edges.sort_by(|a, b| a.0.total_cmp(&b.0));
        let mut axes = Vec::new();
        let mut rest = edges.as_mut_slice();
        while let Some(&(p, _, _)) = rest.first() {
            let n = rest.partition_point(|s| s.0 <= p + 2.);
            let (line, next) = rest.split_at_mut(n);
            line.sort_by(|a, b| a.1.total_cmp(&b.1));
            let mut intervals = Vec::<(f64, f64)>::new();
            for &(_, lo, hi) in line.iter() {
                if let Some(last) = intervals.last_mut().filter(|l| l.1 + 2. >= lo) {
                    last.1 = last.1.max(hi)
                } else {
                    intervals.push((lo, hi))
                }
            }
            axes.push(Self { pos: p, intervals });
            rest = next;
        }
        axes
    }
    fn covers(&self, lo: f64, hi: f64) -> bool {
        let i = self.intervals.partition_point(|&(_, end)| end < lo - 2.);
        self.intervals
            .get(i)
            .is_some_and(|&(a, b)| a <= lo + 2. && b >= hi - 2.)
    }
}

#[derive(Default)]
struct Cell {
    rect: Rect,
    lines: Vec<usize>,
}

fn record(lines: &mut [Line<'_>], page: &mut ExtractedPage, cells: &[Cell], ruled: bool) {
    let mut xs: Vec<_> = cells.iter().map(|c| c.rect.x0).collect();
    let mut ys: Vec<_> = cells.iter().map(|c| c.rect.y0).collect();
    for axis in [&mut xs, &mut ys] {
        axis.sort_by(f64::total_cmp);
        axis.dedup_by(|a, b| (*a - *b).abs() < 2.);
    }
    if xs.len() < 2
        || ys.len() < 2
        || xs.len() * ys.len() > 20000
        || cells.iter().filter(|c| !c.lines.is_empty()).count() < 3
    {
        return;
    }
    let mut rows = vec![vec![String::new(); xs.len()]; ys.len()];
    let mut parts = Vec::new();
    let mut header = false;
    for c in cells {
        let y = ys.partition_point(|&p| p < c.rect.y0 - 2.);
        let x = xs.partition_point(|&p| p < c.rect.x0 - 2.);
        let bottom = ys.partition_point(|&p| p < c.rect.y1 - 1.);
        let right = xs.partition_point(|&p| p < c.rect.x1 - 1.);
        let mut prev: Option<f64> = None;
        for &idx in &c.lines {
            let line = &mut lines[idx];
            if y == 0 && line.bold {
                header = true;
            }
            if let Some(last) = prev {
                rows[y][x].push(if (line.rect.y0 - last).abs() < line.size * 0.4 {
                    ' '
                } else {
                    '\n'
                });
            }
            rows[y][x].push_str(&line.text);
            prev = Some(line.rect.y0);
            line.table = Some(page.tables.len());
        }
        parts.push(json!({"row":y+1,"column":x+1,"rowSpan":bottom.saturating_sub(y).max(1),"colSpan":right.saturating_sub(x).max(1),"bbox":bounds(c.rect)}));
    }
    let numeric = |s: &String| s.chars().any(|c| c.is_ascii_digit());
    header |=
        rows[0].iter().all(|s| !numeric(s)) && rows.iter().skip(1).any(|r| r.iter().any(numeric));
    let rect = cells
        .iter()
        .map(|c| c.rect)
        .reduce(|a, b| a.union(b))
        .unwrap();
    page.table_info
        .push(json!({"bbox":bounds(rect),"ruled":ruled,"header":header,"cells":parts}));
    page.tables.push(rows);
}

impl Edges {
    pub fn push(&mut self, a: Point, b: Point, clip: Rect) -> bool {
        if self.h.len() + self.v.len() >= 20000 {
            return false;
        }
        let r = Rect::from_points(a, b).intersect(clip);
        if (a.y - b.y).abs() <= 1. && r.width() >= 3. && a.y >= clip.y0 && a.y <= clip.y1 {
            self.h.push((a.y, r.x0, r.x1))
        } else if (a.x - b.x).abs() <= 1. && r.height() >= 3. && a.x >= clip.x0 && a.x <= clip.x1 {
            self.v.push((a.x, r.y0, r.y1))
        }
        true
    }
    pub fn detect(self, lines: &mut [Line<'_>], page: &mut ExtractedPage) {
        if lines.len() < 3 {
            return;
        }
        let xs = Axis::index(self.v);
        let ys = Axis::index(self.h);
        if xs.len() >= 3 && ys.len() >= 3 && xs.len() * ys.len() <= 160000 {
            let mut cells = Vec::new();
            let mut corners = BTreeMap::<(usize, usize), Vec<usize>>::new();
            let mut grid = vec![usize::MAX; xs.len() * ys.len()];
            let mut budget = 500_000usize;
            'rows: for t in 0..ys.len() - 1 {
                for l in 0..xs.len() - 1 {
                    if grid[t * xs.len() + l] != usize::MAX
                        || !ys[t].covers(xs[l].pos, xs[l + 1].pos)
                        || !xs[l].covers(ys[t].pos, ys[t + 1].pos)
                    {
                        continue;
                    }
                    'cell: for b in t + 1..ys.len() {
                        if !xs[l].covers(ys[t].pos, ys[b].pos) {
                            break;
                        }
                        for r in l + 1..xs.len() {
                            if budget == 0 {
                                page.warnings.push("Table grid budget reached".into());
                                break 'rows;
                            }
                            budget -= 1;
                            if !ys[t].covers(xs[l].pos, xs[r].pos) {
                                break;
                            }
                            if ys[b].covers(xs[l].pos, xs[r].pos)
                                && xs[r].covers(ys[t].pos, ys[b].pos)
                            {
                                for pt in [(t, l), (t, r), (b, l), (b, r)] {
                                    corners.entry(pt).or_default().push(cells.len());
                                }
                                for y in t..b {
                                    grid[y * xs.len() + l..y * xs.len() + r].fill(cells.len());
                                }
                                cells.push((
                                    [(t, l), (t, r), (b, l), (b, r)],
                                    Cell {
                                        rect: Rect::new(xs[l].pos, ys[t].pos, xs[r].pos, ys[b].pos),
                                        ..Default::default()
                                    },
                                ));
                                break 'cell;
                            }
                        }
                    }
                }
            }
            for (i, line) in lines.iter().enumerate().filter(|(_, l)| !l.hidden) {
                let c = line.rect.center();
                let x = xs.partition_point(|v| v.pos <= c.x);
                let y = ys.partition_point(|v| v.pos <= c.y);
                if x > 0 && y > 0 {
                    let idx = grid[(y - 1) * xs.len() + x - 1];
                    if let Some((_, cell)) = cells.get_mut(idx) {
                        cell.lines.push(i)
                    }
                }
            }
            let mut seen = BTreeSet::new();
            for i in 0..cells.len() {
                if !seen.insert(i) {
                    continue;
                }
                let mut stack = vec![i];
                let mut group = Vec::new();
                while let Some(j) = stack.pop() {
                    for p in cells[j].0 {
                        for &k in &corners[&p] {
                            if seen.insert(k) {
                                stack.push(k)
                            }
                        }
                    }
                    group.push(std::mem::take(&mut cells[j].1));
                }
                record(lines, page, &group, true);
            }
        } else if xs.len() * ys.len() > 160000 {
            page.warnings.push("Dense vector grid skipped".into())
        }
        let mut rows = Vec::<Vec<usize>>::new();
        for (i, line) in lines
            .iter()
            .enumerate()
            .filter(|(_, l)| !l.hidden && l.angle == 0 && l.table.is_none())
        {
            if let Some(row) = rows
                .last_mut()
                .filter(|r| (lines[r[0]].rect.y0 - line.rect.y0).abs() < line.size * 0.5)
            {
                row.push(i)
            } else {
                rows.push(vec![i])
            }
        }
        let mut rest = rows.as_slice();
        while let Some(first) = rest.first() {
            if first.len() < 2 || first.len() > 64 {
                rest = &rest[1..];
                continue;
            }
            let mut n = 1;
            while n < rest.len()
                && rest[n].len() == first.len()
                && lines[rest[n][0]].rect.y0 - lines[rest[n - 1][0]].rect.y0
                    < lines[first[0]].size * 3.
                && first
                    .iter()
                    .zip(&rest[n])
                    .all(|(&a, &b)| (lines[a].rect.x0 - lines[b].rect.x0).abs() < 3.)
            {
                n += 1;
            }
            if n >= 3
                && (first.len() > 2
                    || rest[1..n]
                        .iter()
                        .all(|row| lines[row[1]].text.chars().any(|c| c.is_ascii_digit())))
            {
                let cells = rest[..n]
                    .iter()
                    .flat_map(|row| {
                        row.iter().map(|&i| Cell {
                            rect: lines[i].rect,
                            lines: vec![i],
                        })
                    })
                    .collect::<Vec<_>>();
                record(lines, page, &cells, false);
            }
            rest = &rest[n..];
        }
    }
}
