use hayro::{
    hayro_interpret::{
        font::{Glyph, GlyphRun},
        hayro_cmap::BfString,
        DrawProps,
    },
    kurbo::{BezPath, PathSeg},
};

type PdfPoint = (f64, f64);

#[derive(Default)]
pub(super) struct PdfPage {
    page_top: f64,
    glyphs: Vec<PdfGlyph>,
    runs: usize,
    metrics: Vec<PdfMetrics>,
    horizontals: Vec<(f64, f64, f64)>,
    verticals: Vec<(f64, f64, f64)>,
}

/// Font boxes are measured in em units. The callback gives the glyph matrix,
/// not the active font. Track the metrics in the order of the text-show
/// strings, falling back to Helvetica when a nested form changes this order.
#[derive(Clone, Copy, PartialEq)]
struct PdfMetrics(f64, f64);

impl PdfMetrics {
    const HELVETICA: Self = Self(1.075, -0.299);

    fn from_font(doc: &lopdf::Document, font: &lopdf::Dictionary) -> Self {
        // The standard PDF fonts need not supply a font descriptor.
        let name = font
            .get_deref(b"BaseFont", doc)
            .and_then(lopdf::Object::as_name)
            .unwrap_or_default();
        match name {
            b"Helvetica" => Self::HELVETICA,
            b"Helvetica-Bold" => Self(1.070, -0.307),
            b"Helvetica-Oblique" => Self(1.070, -0.284),
            b"Helvetica-BoldOblique" => Self(1.073, -0.309),
            b"Courier" => Self(0.932, -0.317),
            b"Courier-Bold" => Self(1.007, -0.393),
            b"Courier-Oblique" => Self(0.920, -0.317),
            b"Courier-BoldOblique" => Self(0.997, -0.393),
            b"Times-Roman" => Self(1.053, -0.281),
            b"Times-Bold" => Self(1.044, -0.341),
            b"Times-Italic" => Self(0.951, -0.270),
            b"Times-BoldItalic" => Self(0.972, -0.324),
            b"Symbol" => Self(1.010, -0.293),
            b"ZapfDingbats" => Self(0.819, -0.144),
            _ => {
                let metric = |key| {
                    font.get_deref(b"FontDescriptor", doc)
                        .and_then(lopdf::Object::as_dict)
                        .and_then(|d| d.get_deref(key, doc))
                        .and_then(lopdf::Object::as_float)
                        .ok()
                        .map(|n| f64::from(n) / 1000.)
                };
                match (metric(b"Ascent"), metric(b"Descent")) {
                    (Some(a), Some(d)) if a > 0. && d <= 0. && a - d <= 4. => Self(a, d),
                    _ => Self::HELVETICA,
                }
            }
        }
    }
}

struct PdfGlyph {
    run: usize,
    x: f64,
    y: f64,
    // Preserve both axes of the text matrix. Projecting each glyph onto
    // horizontal text first would split rotated words into single letters.
    advance: PdfPoint,
    up: PdfPoint,
    text: String,
}

#[derive(Clone, Copy)]
struct PdfRect {
    left: f64,
    bottom: f64,
    right: f64,
    top: f64,
}

impl PdfRect {
    fn include(&mut self, r: Self) {
        self.left = self.left.min(r.left);
        self.right = self.right.max(r.right);
        self.bottom = self.bottom.min(r.bottom);
        self.top = self.top.max(r.top);
    }

    fn same_line(&self, other: Self) -> bool {
        (self.top - other.top).abs() <= 3. || (self.bottom - other.bottom).abs() <= 3.
    }
}

impl PdfGlyph {
    fn rect(&self, metrics: PdfMetrics) -> PdfRect {
        let extent = |origin: f64, step: f64, up: f64| {
            let (asc, desc) = (metrics.0 * up, metrics.1 * up);
            (
                origin + step.min(0.) + asc.min(desc),
                origin + step.max(0.) + asc.max(desc),
            )
        };
        let (left, right) = extent(self.x, self.advance.0, self.up.0);
        let (bottom, top) = extent(self.y, self.advance.1, self.up.1);
        PdfRect {
            left,
            right,
            bottom,
            top,
        }
    }

    fn follows(&self, prev: &Self, in_table: bool) -> bool {
        let scale = self.up.0.hypot(self.up.1);
        let gap_x = self.x - prev.x - prev.advance.0;
        let gap_y = self.y - prev.y - prev.advance.1;
        // A word can span several text-show operations (kerning and font
        // changes). Split on a physical gap or a change of writing direction.
        let dot = self.up.0 * prev.up.0 + self.up.1 * prev.up.1;
        // The table extractor uses a fixed three-point word tolerance,
        // unlike the page reader's font-relative threshold.
        let tolerance = if in_table { 3.0 } else { 0.15 * scale };
        dot >= 0.99 * scale * prev.up.0.hypot(prev.up.1) && gap_x.hypot(gap_y) <= tolerance
    }
}

struct PdfWord {
    rect: PdfRect,
    text: String,
}

impl PdfPage {
    pub(super) fn path(&mut self, path: &BezPath, props: DrawProps<'_>) {
        for segment in path.segments() {
            if let PathSeg::Line(line) = segment {
                let a = props.transform * line.p0;
                let b = props.transform * line.p1;
                self.edge((a.x, a.y), (b.x, b.y));
            }
        }
    }

    pub(super) fn glyphs(&mut self, run: &GlyphRun<'_, '_>, props: DrawProps<'_>) {
        for glyph in run.glyphs() {
            let text = match glyph.as_unicode() {
                Some(BfString::Char(c)) => c.to_string(),
                Some(BfString::String(s)) => s,
                None => continue,
            };
            let advance = match &**glyph {
                Glyph::Outline(g) => g.advance_width(),
                Glyph::Type3(g) => g.advance_width(),
            }
            .unwrap_or_default() as f64;
            let [a, b, c, d, x, y] = (props.transform * glyph.transform()).as_coeffs();
            self.glyphs.push(PdfGlyph {
                run: self.runs,
                x,
                y,
                advance: (a * advance, b * advance),
                up: (c * 1000., d * 1000.),
                text,
            });
        }
        self.runs += 1;
    }

    fn read_font_metrics(&mut self, doc: &lopdf::Document, id: lopdf::ObjectId) {
        use std::collections::BTreeMap;
        let Ok(fonts) = doc.get_page_fonts(id) else {
            return;
        };
        let fonts: BTreeMap<_, _> = fonts
            .into_iter()
            .map(|(key, font)| (key, PdfMetrics::from_font(doc, font)))
            .collect();
        if fonts.values().all(|m| *m == PdfMetrics::HELVETICA) {
            return;
        }
        let Ok(content) = doc.get_and_decode_page_content(id) else {
            return;
        };
        let mut metrics = Vec::new();
        let mut current = PdfMetrics::HELVETICA;
        let mut saved = Vec::new();
        for op in content.operations {
            match op.operator.as_str() {
                "q" => saved.push(current),
                "Q" => current = saved.pop().unwrap_or(PdfMetrics::HELVETICA),
                "Tf" => {
                    current = op
                        .operands
                        .first()
                        .and_then(|name| name.as_name().ok())
                        .and_then(|key| fonts.get(key))
                        .copied()
                        .unwrap_or(PdfMetrics::HELVETICA)
                }
                "Tj" | "TJ" | "'" | "\"" => metrics.push(current),
                _ => {}
            }
        }
        // A form may have its own stream and its own font resources.
        if metrics.len() == self.runs {
            self.metrics = metrics
        }
    }

    fn edge(&mut self, a: PdfPoint, b: PdfPoint) {
        if (a.1 - b.1).abs() <= 1.0 && (a.0 - b.0).abs() >= 3.0 {
            self.horizontals
                .push(((a.1 + b.1) / 2.0, a.0.min(b.0), a.0.max(b.0)));
        } else if (a.0 - b.0).abs() <= 1.0 && (a.1 - b.1).abs() >= 3.0 {
            self.verticals
                .push(((a.0 + b.0) / 2.0, a.1.min(b.1), a.1.max(b.1)));
        }
    }

    fn text(&self, bounds: Option<(f64, f64, f64, f64)>) -> String {
        let mut words = Vec::<PdfWord>::new();
        let mut previous: Option<&PdfGlyph> = None;
        for g in &self.glyphs {
            let rect = g.rect(
                self.metrics
                    .get(g.run)
                    .copied()
                    .unwrap_or(PdfMetrics::HELVETICA),
            );
            if g.text.trim().is_empty()
                || bounds.is_some_and(|(left, bottom, right, top)| {
                    let x = (rect.left + rect.right) * 0.5;
                    let y = (rect.top + rect.bottom) * 0.5;
                    !(left <= x && x < right && bottom < y && y <= top)
                })
            {
                previous = None;
                continue;
            }
            if previous.is_some_and(|prev| g.follows(prev, bounds.is_some())) {
                let word = words.last_mut().expect("previous glyph has a word");
                word.rect.include(rect);
                word.text.push_str(&g.text);
            } else {
                words.push(PdfWord {
                    rect,
                    text: g.text.clone(),
                });
            }
            previous = Some(g);
        }

        // Word coordinates from MuPDF are single-precision in page space.
        // Round there before calculating text gaps: tiny errors at a half
        // line or half space otherwise shift round-to-even by one.
        if bounds.is_none() {
            for w in &mut words {
                let r = &mut w.rect;
                r.left = f64::from(r.left as f32);
                r.right = f64::from(r.right as f32);
                r.top = self.page_top - f64::from((self.page_top - r.top) as f32);
                r.bottom = self.page_top - f64::from((self.page_top - r.bottom) as f32);
            }
        }
        // MuPDF's sorted text layout first arranges words top-to-bottom in
        // page coordinates, then orders each line from left to right.
        let left = words
            .iter()
            .map(|w| w.rect.left)
            .fold(f64::INFINITY, f64::min);
        words.sort_by(|a, b| {
            b.rect
                .bottom
                .total_cmp(&a.rect.bottom)
                .then(a.rect.left.total_cmp(&b.rect.left))
        });
        let mut lines = Vec::new();
        let mut start = 0;
        while start < words.len() {
            let mut line = words[start].rect;
            let mut end = start + 1;
            while end < words.len() && line.same_line(words[end].rect) {
                line.include(words[end].rect);
                end += 1;
            }
            words[start..end].sort_by(|a, b| a.rect.left.total_cmp(&b.rect.left));
            lines.push((line, start..end));
            start = end;
        }
        lines.sort_by(|a, b| b.0.bottom.total_cmp(&a.0.bottom));
        let mut text = String::new();
        let mut previous_bottom: Option<f64> = None;
        for (line, range) in lines {
            if let Some(bottom) = previous_bottom {
                let gap = (bottom - line.top) / (line.top - line.bottom).max(0.01);
                // Table cells are read by pdfplumber, which does not
                // reconstruct physical indentation or blank lines.
                let breaks = if bounds.is_some() {
                    1
                } else {
                    (1. + gap.round_ties_even()).clamp(0., 6.) as usize
                };
                text.extend(std::iter::repeat_n('\n', breaks));
            }
            let mut right = left;
            for (index, word) in words[range].iter().enumerate() {
                let gap = word.rect.left - right;
                let spaces = if bounds.is_some() {
                    usize::from(index > 0)
                } else {
                    let width = (word.rect.right - word.rect.left).max(0.01);
                    let count = (gap / width * word.text.chars().count() as f64).round_ties_even();
                    // Bound expansion on malformed files with huge coordinates.
                    (count as usize).clamp(usize::from(index > 0 && gap > 0.), 4096)
                };
                text.extend(std::iter::repeat_n(' ', spaces));
                text.push_str(&word.text);
                right = word.rect.right;
            }
            previous_bottom = Some(line.bottom);
        }
        text.trim().to_owned()
    }

    fn tables(&self) -> Vec<Vec<Vec<String>>> {
        use std::collections::{BTreeMap, BTreeSet};
        const TOLERANCE: f64 = 3.0;

        fn positions(edges: &[(f64, f64, f64)]) -> Vec<f64> {
            let mut values: Vec<_> = edges.iter().map(|edge| edge.0).collect();
            values.sort_by(f64::total_cmp);
            let mut result = Vec::new();
            let mut start = 0;
            while start < values.len() {
                let end = (start + 1..values.len())
                    .find(|i| values[*i] - values[*i - 1] > TOLERANCE)
                    .unwrap_or(values.len());
                result.push(values[start..end].iter().sum::<f64>() / (end - start) as f64);
                start = end;
            }
            result
        }
        fn covers(edges: &[(f64, f64, f64)], axis: f64, lo: f64, hi: f64) -> bool {
            let mut segments: Vec<_> = edges
                .iter()
                .filter(|&&e| (e.0 - axis).abs() <= TOLERANCE && e.2 >= lo - TOLERANCE)
                .map(|&(_, a, b)| (a, b))
                .collect();
            segments.sort_by(|a, b| a.0.total_cmp(&b.0));
            let mut reach = lo;
            for (start, end) in segments {
                if start > reach + TOLERANCE {
                    return false;
                }
                reach = reach.max(end);
                if reach >= hi - TOLERANCE {
                    return true;
                }
            }
            false
        }

        let xs = positions(&self.verticals);
        let mut ys = positions(&self.horizontals);
        ys.reverse();
        type Cell = (usize, usize, usize, usize);
        let mut cells = Vec::<Cell>::new();
        for top in 0..ys.len() {
            let top_x = |x: usize| {
                self.verticals.iter().any(|&(axis, lo, hi)| {
                    (axis - xs[x]).abs() <= TOLERANCE
                        && lo - TOLERANCE <= ys[top]
                        && ys[top] <= hi + TOLERANCE
                })
            };
            for left in 0..xs.len() {
                if !top_x(left) {
                    continue;
                }
                'bottom: for bottom in top + 1..ys.len() {
                    if !covers(&self.verticals, xs[left], ys[bottom], ys[top]) {
                        break;
                    }
                    for right in left + 1..xs.len() {
                        if !covers(&self.horizontals, ys[top], xs[left], xs[right]) {
                            break;
                        }
                        if covers(&self.horizontals, ys[bottom], xs[left], xs[right])
                            && covers(&self.verticals, xs[right], ys[bottom], ys[top])
                        {
                            cells.push((top, left, bottom, right));
                            break 'bottom;
                        }
                    }
                }
            }
        }

        let mut corners = BTreeMap::<(usize, usize), Vec<usize>>::new();
        for (i, &(t, l, b, r)) in cells.iter().enumerate() {
            for corner in [(t, l), (t, r), (b, l), (b, r)] {
                corners.entry(corner).or_default().push(i);
            }
        }
        let mut seen = BTreeSet::new();
        let mut tables = Vec::new();
        for start in 0..cells.len() {
            if !seen.insert(start) {
                continue;
            }
            let mut group = vec![start];
            let mut pos = 0;
            while pos < group.len() {
                let (t, l, b, r) = cells[group[pos]];
                for corner in [(t, l), (t, r), (b, l), (b, r)] {
                    for &index in &corners[&corner] {
                        if seen.insert(index) {
                            group.push(index);
                        }
                    }
                }
                pos += 1;
            }
            if group.len() < 2 {
                continue;
            }
            let columns: BTreeSet<_> = group.iter().map(|&i| cells[i].1).collect();
            let mut rows = BTreeMap::<usize, BTreeMap<usize, String>>::new();
            for index in group {
                let (t, l, b, r) = cells[index];
                let text = self
                    .text(Some((xs[l], ys[b], xs[r], ys[t])))
                    .replace('\n', " ");
                rows.entry(t).or_default().insert(l, text);
            }
            tables.push(
                rows.into_values()
                    .map(|mut row| {
                        columns
                            .iter()
                            .map(|col| row.remove(col).unwrap_or_default())
                            .collect()
                    })
                    .collect(),
            );
        }
        tables
    }
}

#[derive(Default)]
pub(super) struct ExtractedPage {
    pub text: String,
    pub tables: Vec<Vec<Vec<String>>>,
}

impl PdfPage {
    pub(super) fn finish(
        mut self,
        doc: &lopdf::Document,
        id: lopdf::ObjectId,
        top: f64,
    ) -> ExtractedPage {
        self.page_top = top;
        self.read_font_metrics(doc, id);
        ExtractedPage {
            text: self.text(None),
            tables: self.tables(),
        }
    }
}

pub fn read(path: &std::path::Path) -> Result<String, String> {
    let reader = super::render::Reader::open(path)?;
    let metadata = super::metadata(&reader.doc);
    let mut header = vec![format!("pages: {}", reader.ids.len())];
    for label in ["title", "author"] {
        if let Some(text) = metadata[label]
            .as_str()
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            header.push(format!("{label}: {text}"));
        }
    }
    let mut parts = vec![format!("[PDF · {}]", header.join(" · "))];
    reader.visit(None, true, |number, _, _, page| {
        let mut page_parts = vec![format!("## Page {number}")];
        if !page.text.is_empty() {
            page_parts.push(page.text);
        }
        for (index, table) in page.tables.into_iter().enumerate() {
            page_parts.push(format!(
                "\n### Table {number}.{}\n{}",
                index + 1,
                crate::rows_to_markdown(table)
            ));
        }
        parts.push(page_parts.join("\n\n"));
        Ok(())
    })?;
    Ok(parts.join("\n\n"))
}
