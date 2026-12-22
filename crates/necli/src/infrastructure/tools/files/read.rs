use crate::{
    application::{
        lines::{is_eol, split_keep_ends},
        splitlines,
        workspace_context::{checked_path, resolve_path},
    },
    core::{
        model_mapper::value_text,
        models::{
            agent::AgentMode,
            effects::ResourceEffect,
            permission::{PermissionRequest, RiskAssessment},
            tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
        },
    },
    infrastructure::{
        configuration::logger::logger,
        persistence::session_payloads::SessionPayloads,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use calamine::{open_workbook_auto, Data, Reader};
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    io::{BufRead, BufReader, Cursor},
    path::Path,
    sync::LazyLock,
};

const DEFAULT_MAX_CHARS: usize = 100_000;
const IMAGE_SUFFIXES: &[&str] = &[
    ".bmp", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp",
];
const TEXT_SUFFIXES: &[&str] = &[
    ".asm",
    ".bat",
    ".c",
    ".cc",
    ".cfg",
    ".clj",
    ".cmake",
    ".conf",
    ".cpp",
    ".cs",
    ".css",
    ".cxx",
    ".dart",
    ".diff",
    ".env",
    ".erl",
    ".ex",
    ".exs",
    ".fish",
    ".go",
    ".gradle",
    ".groovy",
    ".h",
    ".hpp",
    ".hs",
    ".htm",
    ".html",
    ".ini",
    ".java",
    ".js",
    ".json",
    ".jsonc",
    ".jsonl",
    ".jsx",
    ".kt",
    ".kts",
    ".lock",
    ".log",
    ".lua",
    ".m",
    ".md",
    ".mdx",
    ".mjs",
    ".mm",
    ".patch",
    ".php",
    ".pl",
    ".properties",
    ".ps1",
    ".py",
    ".pyi",
    ".r",
    ".rb",
    ".rs",
    ".rst",
    ".scala",
    ".scss",
    ".service",
    ".sh",
    ".sql",
    ".srt",
    ".svelte",
    ".svg",
    ".swift",
    ".tex",
    ".tf",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".vue",
    ".xml",
    ".yaml",
    ".yml",
    ".zig",
];
const TEXT_FILENAMES: &[&str] = &[
    ".bashrc",
    ".dockerignore",
    ".editorconfig",
    ".env",
    ".env.example",
    ".env.local",
    ".gitattributes",
    ".gitconfig",
    ".gitignore",
    ".npmrc",
    ".python-version",
    ".zshrc",
];
const EXTRACTORS: &[&str] = &[
    ".csv", ".docx", ".ipynb", ".pdf", ".pptx", ".tsv", ".xlsm", ".xlsx",
];

fn rows_to_markdown(rows: impl IntoIterator<Item = Vec<String>>) -> String {
    let mut out = Vec::new();
    for (i, row) in rows.into_iter().enumerate() {
        out.push(format!(
            "| {} |",
            row.iter().map(|s| s.trim()).collect::<Vec<_>>().join(" | ")
        ));
        if i == 0 {
            out.push(format!("| {} |", vec!["---"; row.len()].join(" | ")));
        }
    }
    out.join("\n")
}

/// Parse CSV with permissive Excel-style quote handling and an explicit delimiter.
fn csv_records(input: &str, separator: char) -> Vec<Vec<String>> {
    let mut rows = Vec::new();
    let mut row = Vec::new();
    let mut field = String::new();
    let mut chars = input.chars().peekable();
    let mut quoted = false;
    let mut in_field = false;
    while let Some(c) = chars.next() {
        if quoted {
            if c == '"' {
                if chars.peek() == Some(&'"') {
                    chars.next();
                    field.push('"');
                } else {
                    quoted = false;
                }
            } else {
                field.push(c);
            }
            continue;
        }
        if !in_field && c == '"' {
            quoted = true;
            in_field = true;
            continue;
        }
        if c == separator {
            row.push(std::mem::take(&mut field));
            in_field = false;
            continue;
        }
        if matches!(c, '\r' | '\n') {
            if c == '\r' && chars.peek() == Some(&'\n') {
                chars.next();
            }
            if in_field || !row.is_empty() {
                row.push(std::mem::take(&mut field));
            }
            rows.push(std::mem::take(&mut row));
            in_field = false;
            continue;
        }
        in_field = true;
        field.push(c);
    }
    if in_field || !row.is_empty() {
        row.push(field);
        rows.push(row);
    }
    rows
}

fn read_csv(path: &Path, suffix: &str) -> Result<String, String> {
    let bytes = fs::read(path).map_err(|e| e.to_string())?;
    let input = String::from_utf8_lossy(&bytes);
    let output = rows_to_markdown(csv_records(
        &input,
        if suffix == ".tsv" { '\t' } else { ',' },
    ));
    Ok(if output.is_empty() {
        "(empty file)".into()
    } else {
        output
    })
}

fn cell_text(cell: &Data) -> String {
    match cell {
        Data::Empty => String::new(),
        Data::Bool(v) => if *v { "True" } else { "False" }.into(),
        Data::DateTime(value) => value
            .as_datetime()
            .map(|d| d.to_string())
            .unwrap_or_else(|| cell.to_string()),
        _ => cell.to_string(),
    }
}

fn read_excel(path: &Path) -> Result<String, String> {
    let mut workbook = open_workbook_auto(path).map_err(|e| e.to_string())?;
    let mut content = Vec::new();
    for name in workbook.sheet_names().to_owned() {
        let sheet = workbook.worksheet_range(&name).map_err(|e| e.to_string())?;
        let (first_row, first_col) = sheet.start().unwrap_or((0, 0));
        let empty_row = vec![String::new(); sheet.width().saturating_add(first_col as usize)];
        let rows =
            std::iter::repeat_n(empty_row, first_row as usize).chain(sheet.rows().map(|row| {
                std::iter::repeat_n(String::new(), first_col as usize)
                    .chain(row.iter().map(cell_text))
                    .collect::<Vec<_>>()
            }));
        let body = rows_to_markdown(rows);
        content.push(format!(
            "## Sheet: {name}\n\n{}",
            if body.is_empty() {
                "(empty sheet)"
            } else {
                &body
            }
        ));
    }
    Ok(content.join("\n\n"))
}

fn read_notebook(path: &Path) -> Result<String, String> {
    let raw = fs::read_to_string(path).map_err(|e| e.to_string())?;
    let value: Value = serde_json::from_str(&raw).map_err(|e| {
        let detail = e.to_string();
        let kind = detail.split(" at line ").next().unwrap_or(&detail);
        if kind == "EOF while parsing an object" && raw.trim_end().ends_with('{') {
            let last = raw.rsplit('\n').next().unwrap_or_default();
            format!(
                "Expecting property name enclosed in double quotes: line {} column {} (char {})",
                raw.bytes().filter(|&b| b == b'\n').count() + 1,
                last.chars().count() + 1,
                raw.chars().count(),
            )
        } else {
            detail
        }
    })?;
    let cells = value
        .get("cells")
        .and_then(Value::as_array)
        .ok_or("Notebook cells must be a list")?;
    let mut blocks = Vec::new();
    for (i, cell) in cells.iter().enumerate() {
        let source = match cell.get("source") {
            Some(Value::String(s)) => s.clone(),
            Some(Value::Array(s)) => s
                .iter()
                .map(|v| v.as_str().ok_or("Notebook source must be text"))
                .collect::<Result<String, _>>()?,
            _ => return Err("Notebook source must be text".into()),
        };
        let mut lines = vec![format!("Cell {}:", i + 1)];
        lines.extend(splitlines(&source).into_iter().map(str::to_owned));
        blocks.push(lines.join("\n"));
    }
    Ok(blocks.join("\n\n"))
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Numbering {
    Always,
    Partial,
    None,
}

#[derive(Debug, PartialEq, Eq)]
pub struct LineSlice {
    pub body: String,
    pub start: usize,
    pub end: usize,
    pub total: usize,
    pub full_content: bool,
    pub clipped: bool,
}

impl LineSlice {
    fn line_count(&self) -> usize {
        // A direct read_path(..., limit=0) selects no lines. In that case
        // end is exactly one before start; subtracting first underflows.
        self.end.saturating_sub(self.start.saturating_sub(1))
    }
}

fn append_line(
    body: &mut String,
    remaining: &mut usize,
    line: &str,
    number: Option<usize>,
    newline: bool,
    first: bool,
) -> bool {
    use std::fmt::Write;
    let before = body.len();
    if newline {
        body.push('\n');
    }
    if let Some(number) = number {
        write!(body, "{number}: ").unwrap();
    }
    let prefix = body.len() - before;
    if prefix > *remaining {
        body.truncate(before + *remaining);
    } else {
        let available = *remaining - prefix;
        let count = line.chars().take(available.saturating_add(1)).count();
        if count <= available {
            body.push_str(line);
            *remaining = available - count;
            return true;
        }
        if first {
            body.extend(line.chars().take(available));
        }
    }
    if !first {
        body.truncate(before);
    }
    false
}

pub fn slice_lines<R: BufRead>(
    source: R,
    offset: usize,
    limit: usize,
    numbering: Numbering,
    universal_newlines: bool,
    max_chars: usize,
) -> Result<LineSlice, String> {
    let mut end_limit = offset.saturating_add(limit);
    let mut remaining = max_chars;
    let mut clipped = false;
    let mut body = String::new();
    let mut total = 0;
    let preserve = numbering == Numbering::Partial && offset == 0;
    super::lines::visit_source_lines(source, preserve, |line| {
        total += 1;
        if total <= offset || total > end_limit {
            return true;
        }
        let normalized;
        let line =
            if preserve && universal_newlines && (line.ends_with('\r') || line.ends_with("\r\n")) {
                normalized = format!("{}\n", line.trim_end_matches(['\r', '\n']));
                &normalized
            } else {
                line
            };
        let number = (!preserve && numbering != Numbering::None).then_some(total);
        let first = total == offset + 1;
        if !append_line(
            &mut body,
            &mut remaining,
            line,
            number,
            !preserve && !first,
            first,
        ) {
            clipped = first;
            end_limit = if first { total } else { total - 1 };
        }
        true
    })
    .map_err(|e| e.to_string())?;
    if total == 0 {
        return Ok(LineSlice {
            body: String::new(),
            start: 0,
            end: 0,
            total: 0,
            full_content: true,
            clipped: false,
        });
    }
    if offset >= total {
        return Err(format!(
            "Line offset {offset} is out of bounds for {total} lines"
        ));
    }
    let start = offset + 1;
    let mut end = end_limit.min(total);
    let full_content = offset == 0 && end == total && !clipped;
    if preserve && !full_content {
        let selected = std::mem::take(&mut body);
        remaining = max_chars;
        for (i, line) in split_keep_ends(&selected).take(end).enumerate() {
            if !append_line(
                &mut body,
                &mut remaining,
                line.trim_end_matches(is_eol),
                Some(i + 1),
                i > 0,
                i == 0,
            ) {
                clipped = i == 0;
                end = i.max(1);
                break;
            }
        }
    }
    Ok(LineSlice {
        body,
        start,
        end,
        total,
        full_content,
        clipped,
    })
}

type PdfPoint = (f64, f64);

#[derive(Default)]
struct PdfLayout {
    pages: Vec<PdfPage>,
}

#[derive(Default)]
struct PdfPage {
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
                "Tj" => metrics.push(current),
                "TJ" => {
                    if let Some(lopdf::Object::Array(values)) = op.operands.first() {
                        metrics.extend(
                            values
                                .iter()
                                .filter(|s| matches!(s, lopdf::Object::String(..)))
                                .map(|_| current),
                        );
                    }
                }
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

impl pdf_extract::OutputDev for PdfLayout {
    fn begin_page(
        &mut self,
        _: u32,
        media: &pdf_extract::MediaBox,
        crop: Option<(f64, f64, f64, f64)>,
    ) -> Result<(), pdf_extract::OutputError> {
        self.pages.push(PdfPage {
            page_top: crop.map_or(media.ury, |b| b.3),
            ..Default::default()
        });
        Ok(())
    }

    fn output_character(
        &mut self,
        trm: &pdf_extract::Transform,
        width: f64,
        _: f64,
        font_size: f64,
        text: &str,
    ) -> Result<(), pdf_extract::OutputError> {
        let page = self.pages.last_mut().expect("PDF page initialized");
        page.glyphs.push(PdfGlyph {
            run: page.runs.saturating_sub(1),
            x: trm.m31,
            y: trm.m32,
            advance: (trm.m11 * font_size * width, trm.m12 * font_size * width),
            up: (trm.m21 * font_size, trm.m22 * font_size),
            text: text.to_owned(),
        });
        Ok(())
    }

    fn stroke(
        &mut self,
        trm: &pdf_extract::Transform,
        _: &pdf_extract::ColorSpace,
        _: &[f64],
        path: &pdf_extract::Path,
    ) -> Result<(), pdf_extract::OutputError> {
        use pdf_extract::PathOp::*;
        let page = self.pages.last_mut().expect("PDF page initialized");
        let transform = |x, y| {
            (
                trm.m11 * x + trm.m21 * y + trm.m31,
                trm.m12 * x + trm.m22 * y + trm.m32,
            )
        };
        let mut start: Option<PdfPoint> = None;
        let mut previous: Option<PdfPoint> = None;
        for op in &path.ops {
            match *op {
                MoveTo(x, y) => {
                    let p = transform(x, y);
                    start = Some(p);
                    previous = Some(p);
                }
                LineTo(x, y) => {
                    let p = transform(x, y);
                    if let Some(q) = previous {
                        page.edge(q, p);
                    }
                    previous = Some(p);
                }
                Rect(x, y, w, h) => {
                    let rect = [
                        transform(x, y),
                        transform(x + w, y),
                        transform(x + w, y + h),
                        transform(x, y + h),
                    ];
                    for i in 0..4 {
                        page.edge(rect[i], rect[(i + 1) % 4]);
                    }
                    start = Some(rect[0]);
                    previous = Some(rect[0]);
                }
                Close => {
                    if let (Some(a), Some(b)) = (previous, start) {
                        page.edge(a, b);
                    }
                    previous = start;
                }
                CurveTo(_, _, _, _, x, y) => previous = Some(transform(x, y)),
            }
        }
        Ok(())
    }

    fn fill(
        &mut self,
        trm: &pdf_extract::Transform,
        space: &pdf_extract::ColorSpace,
        color: &[f64],
        path: &pdf_extract::Path,
    ) -> Result<(), pdf_extract::OutputError> {
        self.stroke(trm, space, color, path)
    }

    fn begin_word(&mut self) -> Result<(), pdf_extract::OutputError> {
        self.pages.last_mut().expect("PDF page initialized").runs += 1;
        Ok(())
    }
    fn end_word(&mut self) -> Result<(), pdf_extract::OutputError> {
        Ok(())
    }
    fn end_line(&mut self) -> Result<(), pdf_extract::OutputError> {
        Ok(())
    }
    fn end_page(&mut self) -> Result<(), pdf_extract::OutputError> {
        Ok(())
    }
}

/// pdf-extract does not forward even-odd fills or compound path paints to
/// OutputDev. Their edges are identical to the equivalent elementary paint
/// operations. Normalize parsed operators on the in-memory copy only, never
/// text operands, image data, or on-disk files.
fn normalize_pdf_paints(document: &mut lopdf::Document) {
    use lopdf::content::{Content, Operation};
    let page_streams: std::collections::HashSet<_> = document
        .get_pages()
        .into_values()
        .flat_map(|page| document.get_page_contents(page))
        .collect();
    for (id, object) in &mut document.objects {
        let Ok(stream) = object.as_stream_mut() else {
            continue;
        };
        if !page_streams.contains(id)
            && stream
                .dict
                .get(b"Subtype")
                .and_then(lopdf::Object::as_name)
                .ok()
                != Some(b"Form")
        {
            continue;
        }
        let Ok(bytes) = stream.get_plain_content() else {
            continue;
        };
        let Ok(content) = Content::decode_strict(&bytes) else {
            continue;
        };
        if content.operations.iter().any(|op| op.operator == "BI")
            || !content
                .operations
                .iter()
                .any(|op| matches!(op.operator.as_str(), "f*" | "B" | "B*" | "b" | "b*" | "s"))
        {
            continue;
        }
        let mut operations = Vec::with_capacity(content.operations.len());
        for mut op in content.operations {
            match op.operator.as_str() {
                "f*" => op.operator = "f".to_owned(),
                "B" | "B*" => op.operator = "S".to_owned(),
                "s" | "b" | "b*" => {
                    operations.push(Operation::new("h", vec![]));
                    op.operator = "S".to_owned();
                }
                _ => {}
            }
            operations.push(op);
        }
        if let Ok(data) = (Content { operations }).encode() {
            stream.set_plain_content(data);
        }
    }
}

pub fn _read_pdf(path: &Path) -> Result<String, String> {
    let bad_pdf = || format!("Failed to open file '{}' as type pdf.", path.display());
    let mut document = lopdf::Document::load(path).map_err(|_| bad_pdf())?;
    if document.is_encrypted() {
        document.decrypt("").map_err(|e| e.to_string())?;
    }
    normalize_pdf_paints(&mut document);
    let mut layout = PdfLayout::default();
    pdf_extract::output_doc(&document, &mut layout).map_err(|e| e.to_string())?;
    for (page, id) in layout.pages.iter_mut().zip(document.page_iter()) {
        page.read_font_metrics(&document, id);
    }
    let mut header = vec![format!("pages: {}", layout.pages.len())];
    if let Ok(info) = document
        .trailer
        .get_deref(b"Info", &document)
        .and_then(lopdf::Object::as_dict)
    {
        for (key, label) in [
            (b"Title".as_slice(), "title"),
            (b"Author".as_slice(), "author"),
        ] {
            if let Ok(text) = info
                .get_deref(key, &document)
                .and_then(lopdf::decode_text_string)
            {
                if !text.trim().is_empty() {
                    header.push(format!("{label}: {}", text.trim()));
                }
            }
        }
    }
    let mut parts = vec![format!("[PDF · {}]", header.join(" · "))];
    for (index, page) in layout.pages.iter().enumerate() {
        let number = index + 1;
        let mut page_parts = vec![format!("## Page {number}")];
        let text = page.text(None);
        if !text.is_empty() {
            page_parts.push(text);
        }
        for (index, table) in page.tables().into_iter().enumerate() {
            page_parts.push(format!(
                "\n### Table {number}.{}\n{}",
                index + 1,
                rows_to_markdown(table)
            ));
        }
        parts.push(page_parts.join("\n\n"));
    }
    Ok(parts.join("\n\n"))
}

fn read_extracted(path: &Path, suffix: &str) -> Result<String, String> {
    match suffix {
        ".csv" | ".tsv" => read_csv(path, suffix),
        ".ipynb" => read_notebook(path),
        ".xlsx" | ".xlsm" => read_excel(path),
        ".docx" => super::docx_tool::read_docx_compact(path),
        ".pdf" => _read_pdf(path),
        ".pptx" => super::pptx_tool::read_pptx_compact(path),
        _ => Err("Unknown extractor".into()),
    }
}

fn error(command: &str, output: impl Into<String>) -> ToolResult {
    ToolResult {
        name: "read".into(),
        status: "error".into(),
        output: output.into(),
        exit_code: 1,
        command: command.into(),
        ..Default::default()
    }
}

fn effect(path: &str, range: Option<(usize, usize)>) -> ResourceEffect {
    ResourceEffect {
        kind: "read".into(),
        resource: path.into(),
        start: range.map(|(a, _)| a as i64),
        end: range.map(|(_, b)| b as i64),
        metadata: json!({"resource_type":"filesystem"})
            .as_object()
            .unwrap()
            .clone(),
    }
}

fn range_result(
    path: &str,
    command: &str,
    prefix: String,
    mut output: String,
    range: &LineSlice,
) -> ToolResult {
    if range.clipped {
        output.push_str("\n[Line truncated. Increase max_chars to read the full line]");
    }
    let count = range.line_count();
    ToolResult {
        name: "read".into(),
        status: "ok".into(),
        output: format!("{prefix}, {output}"),
        model_output: Some(output),
        command: command.into(),
        full_content: range.full_content,
        result_kind: "file_content".into(),
        data: json!({"path":path,"line_count":count})
            .as_object()
            .unwrap()
            .clone(),
        effects: vec![effect(path, Some((range.start, range.end)))],
        ..Default::default()
    }
}

pub fn read_path(
    path: &Path,
    path_str: &str,
    offset: usize,
    limit: usize,
    command: &str,
    display_path: &str,
    max_chars: usize,
) -> ToolResult {
    let archive = path.ends_with("history.json")
        && path.parent().and_then(Path::parent).is_some_and(|root| {
            root.join(crate::infrastructure::persistence::session_db::FILE)
                .is_file()
        });
    if !archive && !path.exists() {
        logger.debug(&format!("read: file not found path={path_str}"));
        let mut missing = error(command, format!("File not found: {}", path.display()));
        missing.model_output = Some("File not found".into());
        return missing;
    }
    if path.is_dir() {
        let entries = match fs::read_dir(path).and_then(|it| it.collect::<Result<Vec<_>, _>>()) {
            Ok(entries) => entries,
            Err(e) => return error(command, format!("Read error: {e}")),
        };
        let mut entries = entries.into_iter().map(|e| e.path()).collect::<Vec<_>>();
        entries.sort();
        let names = entries
            .into_iter()
            .filter_map(|entry| {
                let target = checked_path(&entry).ok()?;
                let name = entry.file_name()?.to_string_lossy();
                Some(if target.is_dir() {
                    format!("{name}/")
                } else {
                    name.into_owned()
                })
            })
            .collect::<Vec<_>>()
            .join("\n");
        let range = match slice_lines(
            Cursor::new(names),
            offset,
            limit,
            Numbering::Partial,
            false,
            max_chars,
        ) {
            Ok(range) => range,
            Err(e) => return error(command, format!("Read error: {e}")),
        };
        let output = if range.total == 0 {
            "0 elements:".to_owned()
        } else if range.full_content {
            format!("{} elements:\n{}", range.total, range.body)
        } else {
            format!(
                "elements {}-{} of {}:\n{}",
                range.start, range.end, range.total, range.body
            )
        };
        return range_result(
            path_str,
            command,
            format!("Read directory {path_str}"),
            output,
            &range,
        );
    }

    let name = path.file_name().unwrap_or_default().to_string_lossy();
    let suffix = path
        .extension()
        .map(|e| format!(".{}", e.to_string_lossy().to_lowercase()))
        .unwrap_or_default();
    if IMAGE_SUFFIXES.contains(&suffix.as_str()) {
        return ToolResult {
            name: "read".into(),
            status: "ok".into(),
            output: format!("[image: {path_str} · {suffix} — will be sent as image]"),
            model_output: Some("Image attached".into()),
            command: command.into(),
            image_path: Some(path.into()),
            full_content: true,
            result_kind: "file_content".into(),
            data: json!({"path":path_str}).as_object().unwrap().clone(),
            effects: vec![effect(path_str, None)],
            ..Default::default()
        };
    }

    if (!suffix.is_empty() || name.starts_with('.'))
        && !EXTRACTORS.contains(&suffix.as_str())
        && !TEXT_SUFFIXES.contains(&suffix.as_str())
        && !TEXT_FILENAMES.contains(&name.to_lowercase().as_str())
    {
        let mut message = format!(
            "Unknown file format: {}",
            if suffix.is_empty() {
                name.as_ref()
            } else {
                &suffix
            }
        );
        if matches!(suffix.as_str(), ".xls" | ".xlsb") {
            message.push_str(&format!(
                ". Excel format {suffix} is not supported. To convert the file, use .xlsx"
            ));
        }
        let mut supported = EXTRACTORS
            .iter()
            .chain(IMAGE_SUFFIXES)
            .chain(TEXT_SUFFIXES)
            .copied()
            .collect::<Vec<_>>();
        supported.sort_unstable();
        return error(command,format!("{message}\nSupported file formats: {}\nAlso supported: directories, non-hidden files without an extension, and {}",supported.join(", "),TEXT_FILENAMES.join(", ")));
    }

    let mut file_format = if suffix.is_empty() {
        "text"
    } else {
        &suffix[1..]
    };
    let selection = (|| {
        if archive {
            let parent = path.parent().unwrap();
            let root = parent.parent().ok_or("Missing session root")?;
            let session_id = parent
                .file_name()
                .and_then(|s| s.to_str())
                .ok_or("Missing session id")?;
            let value = crate::infrastructure::persistence::sessions::read_history(parent)?;
            let value = SessionPayloads::new(root).materialize(session_id, &value)?;
            let encoded = serde_json::to_string_pretty(&value).map_err(|e| e.to_string())?;
            slice_lines(
                Cursor::new(encoded),
                offset,
                limit,
                Numbering::Partial,
                false,
                max_chars,
            )
        } else if EXTRACTORS.contains(&suffix.as_str()) {
            if matches!(suffix.as_str(), ".xlsx" | ".xlsm") {
                file_format = "excel";
            }
            let content = read_extracted(path, &suffix)?;
            let numbering = if suffix == ".ipynb" {
                Numbering::None
            } else {
                Numbering::Always
            };
            slice_lines(
                Cursor::new(content),
                offset,
                limit,
                numbering,
                false,
                max_chars,
            )
        } else {
            let file = File::open(path).map_err(|e| e.to_string())?;
            slice_lines(
                BufReader::new(file),
                offset,
                limit,
                Numbering::Always,
                true,
                max_chars,
            )
        }
    })();
    let range = match selection {
        Ok(range) => range,
        Err(e) => return error(command, format!("Error reading {file_format}: {e}")),
    };
    let output = if range.total == 0 {
        "0 lines:".to_owned()
    } else if range.full_content {
        format!("lines {}-{}:\n{}", range.start, range.end, range.body)
    } else {
        format!(
            "{} lines of {}:\n{}",
            range.line_count(),
            range.total,
            range.body
        )
    };
    range_result(
        path_str,
        command,
        format!("Read file {display_path}"),
        output,
        &range,
    )
}

pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    let path = call.args.get("path").map(value_text).unwrap_or_default();
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            facts: vec!["Reads filesystem content".into()],
        },
        operation: "read".into(),
        resources: vec![path.clone()],
        parameters: json!({"path":path}).as_object().unwrap().clone(),
        ..Default::default()
    }
}

pub fn read(call: &ToolCall) -> Result<ToolResult, String> {
    let path_str = call
        .args
        .get("path")
        .and_then(Value::as_str)
        .ok_or("path must be a string")?;
    let path = resolve_path(path_str, None).map_err(|e| e.to_string())?;
    let offset = call.args.get("offset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let limit = call
        .args
        .get("limit")
        .and_then(Value::as_u64)
        .unwrap_or(1000)
        .max(1) as usize;
    let result = read_path(
        &path,
        path_str,
        offset,
        limit,
        &call.command,
        &path.to_string_lossy(),
        call.args
            .get("max_chars")
            .and_then(Value::as_u64)
            .map_or(DEFAULT_MAX_CHARS, |n| n as usize),
    );
    super::terminal_file::note_completed_file(call, &result, &path);
    Ok(result)
}

pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    RegisteredTool::new(ToolDescriptor{
    name:"read".into(),description:"Read directories and supported files, including source code, images, DOCX, PPTX, Jupyter notebooks (.ipynb), CSV, TSV, .xlsx/.xlsm Excel workbooks, and PDF. Unknown formats return an error listing supported formats".into(),
    input_schema:json!({"type":"object","properties":{
        "path":{"type":"string","description":"Absolute or working-directory-relative file or directory path"},
        "limit":{"type":"integer","minimum":1,"description":"Maximum lines to read","default":1000},
        "max_chars":{"type":"integer","minimum":1,"description":"Maximum characters in the returned content, including line numbers and newlines","default":DEFAULT_MAX_CHARS},
        "offset":{"type":"integer","minimum":0,"description":"Number of lines to skip. Output line numbers start at 1","default":0}
    },"required":["path"],"additionalProperties":false}).as_object().unwrap().clone(),
    policy:ToolPolicy{allowed_modes:[AgentMode::Agent,AgentMode::Planning,AgentMode::Swarm].into_iter().collect(),
        scheduling:"parallel_safe".into(),stream_phase:"inline".into(),read_only:true,
        allowed_roles:["implement","scout","verify","merge"].into_iter().map(str::to_owned).collect(),..Default::default()},
    category:"files".into(),result_kind:"file_content".into(),nonblank_arguments:vec!["path".into()],..Default::default()
},ToolHandler::sync(read),assess_permission)
});

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn zero_limit_direct_read_preserves_an_empty_interval() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join("rows.txt");
        std::fs::write(&file, "first\nsecond\n").unwrap();
        for offset in [0, 1] {
            let result = read_path(
                &file,
                "rows.txt",
                offset,
                0,
                "read",
                "rows.txt",
                DEFAULT_MAX_CHARS,
            );
            assert_eq!(result.status, "ok");
            assert_eq!(result.output, "Read file rows.txt, 0 lines of 2:\n");
            assert_eq!(result.data["line_count"], 0);
        }
    }

    #[test]
    fn clipped_source_lines_use_universal_newlines() {
        let r = slice_lines(
            Cursor::new("one\r\ntwo\u{2028}\rthree"),
            1,
            2,
            Numbering::Always,
            true,
            DEFAULT_MAX_CHARS,
        )
        .unwrap();
        assert_eq!(
            r,
            LineSlice {
                body: "2: two\n3: ".into(),
                start: 2,
                end: 3,
                total: 4,
                full_content: false,
                clipped: false
            }
        );
    }
    #[test]
    fn quoted_rows_and_notebook_newline_preservation() {
        assert_eq!(
            rows_to_markdown(csv_records(
                "left,right\r\n\"cell, one\",\"cell\n two\"\n",
                ','
            )),
            "| left | right |\n| --- | --- |\n| cell, one | cell\n two |"
        );
    }
}
