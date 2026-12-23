//! Git worktree / history browser and unified-diff display.
//! Repository and highlighting work happens outside the terminal event loop.
use super::{
    super::definitions::contracts::CommandUi,
    _style::{confirm_reset, more_note, more_note_with_indent},
};
use crate::{
    core::{
        models::git::{GitCommit, GitError, GitFile, GitSnapshot, LineStats},
        ports::{
            diagnostics::DiagnosticSink, frontend_settings::DEFAULT_DIFF_MODE, git::GitRepository,
            settings::SettingsPort,
        },
    },
    infrastructure::configuration::ui::rgb,
    interfaces::{
        cli::ui::{
            configuration::frame_cache::FrameSettings,
            overlay::{Overlay, OverlayProperties},
            overlays::scroll_window,
            rendering::Renderable,
            shell::ShellUpdate,
            syntax::{highlight_lines_for, EXT_LEXER_MAP},
            text_layout::{clip_visible, rich_wrapped_line, visible_width},
        },
        shared::localization::Localization,
    },
};
use crossterm::event::Event;
use indexmap::IndexMap;
use ratatui::{
    style::{Color, Style, Stylize},
    text::{Line, Span, Text},
};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    cell::{Cell, RefCell},
    collections::{BTreeSet, HashMap, HashSet},
    hash::{DefaultHasher, Hash, Hasher},
    path::Path,
    sync::{Arc, LazyLock},
    time::Instant,
};
use tokio::sync::{mpsc::UnboundedSender, oneshot};
use unicode_segmentation::UnicodeSegmentation;

type Row = Line<'static>;
type Rows = Vec<Row>;
const ACTIONS: [&str; 3] = ["commit", "stash", "show"];
#[derive(Default, Debug, Clone, PartialEq)]
pub struct GitAction {
    pub name: String,
    pub files: Vec<GitFile>,
    pub sha: String,
    pub message: String,
    pub reset_mode: String,
}
impl GitAction {
    fn new(name: &str) -> Self {
        Self {
            name: name.into(),
            ..Default::default()
        }
    }
}
/// File and directory children are kept in separate slots: a deleted file
/// replaced by a directory can legitimately have the same path.
#[derive(Default, Debug)]
pub struct TreeNode {
    pub name: String,
    pub path: String,
    pub is_dir: bool,
    pub children: Vec<Arc<TreeNode>>,
    pub file: Option<GitFile>,
    pub stats: LineStats,
    pub paths: Vec<String>,
}
pub fn build_tree(files: &[GitFile]) -> Vec<Arc<TreeNode>> {
    #[derive(Default)]
    struct Group {
        dirs: IndexMap<String, Group>,
        files: Vec<GitFile>,
    }
    fn arrange(group: Group, base: String) -> Vec<Arc<TreeNode>> {
        let mut nodes = vec![];
        for (name, children) in group.dirs {
            let path = format!("{base}{name}");
            let children = arrange(children, format!("{path}/"));
            let mut stats = LineStats::default();
            let mut paths = vec![];
            for child in &children {
                stats += child.stats;
                paths.extend(child.paths.iter().cloned());
            }
            nodes.push(Arc::new(TreeNode {
                name: format!("{name}/"),
                path,
                is_dir: true,
                children,
                stats,
                paths,
                file: None,
            }));
        }
        for file in group.files {
            nodes.push(Arc::new(TreeNode {
                name: file.path.rsplit('/').next().unwrap_or("").into(),
                path: file.path.clone(),
                paths: vec![file.path.clone()],
                stats: file.stats,
                file: Some(file),
                ..Default::default()
            }));
        }
        nodes.sort_by_cached_key(|n| (!n.is_dir, n.name.to_lowercase()));
        nodes
    }
    let mut root = Group::default();
    for file in files {
        let mut group = &mut root;
        if let Some((parent, _)) = file.path.rsplit_once('/') {
            for name in parent.split('/').filter(|s| !s.is_empty()) {
                group = group.dirs.entry(name.into()).or_default();
            }
        }
        group.files.push(file.clone());
    }
    arrange(root, String::new())
}
pub fn safe_terminal(text: &str) -> String {
    text.replace('\x1b', "␛")
        .replace('\r', "\\r")
        .replace('\t', "    ")
}
fn notice_rows(message: &str, style: Style) -> Rows {
    // Preserve embedded line breaks in the command error. A newline inside
    // one Ratatui Span is not a terminal row; it is dropped on paint.
    format!("  {}", safe_terminal(message))
        .split('\n')
        .map(|line| Row::styled(line.to_owned(), style))
        .collect()
}

fn setting(s: &dyn SettingsPort, key: &str, default: &str) -> String {
    s.get(key, Value::Null)
        .as_str()
        .unwrap_or(default)
        .to_string()
}
fn tr(s: &dyn SettingsPort, key: &str) -> String {
    Localization::new(s)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.to_owned())
}
fn tr_sha(s: &dyn SettingsPort, key: &str, sha: &str) -> String {
    Localization::new(s)
        .t(key, &[("sha".into(), sha.into())].into_iter().collect())
        .unwrap_or_else(|_| key.to_owned())
}
#[derive(Default)]
struct Palette(HashMap<&'static str, Color>);
impl Palette {
    fn new(s: &dyn SettingsPort) -> Self {
        let mut colors = HashMap::new();
        for role in [
            "fg_primary",
            "accent",
            "warning",
            "error",
            "success",
            "dim_text",
            "dim_alt",
            "info",
            "diff_meta",
            "diff_add_fg",
            "diff_del_fg",
            "diff_add_bg",
            "diff_del_bg",
            "bg_select",
        ] {
            let value = setting(s, &format!("colors.{role}"), "default");
            if value == "default" {
                continue;
            }
            if let Some(color) = rgb(&value)
                .map(|[r, g, b]| Color::Rgb(r, g, b))
                .or_else(|| value.parse().ok())
            {
                colors.insert(role, color);
            }
        }
        Self(colors)
    }
    fn role(&self, name: &str) -> Style {
        self.0
            .get(name)
            .map_or(Style::default(), |&color| Style::default().fg(color))
    }
    fn background(&self, name: &str) -> Style {
        self.0
            .get(name)
            .map_or(Style::default(), |&color| Style::default().bg(color))
    }
}
fn flatten_style(row: &mut Row) {
    if row.style != Style::default() {
        let base = std::mem::take(&mut row.style);
        for span in &mut row.spans {
            span.style = base.patch(span.style);
        }
    }
}
fn append(out: &mut Row, mut other: Row) {
    flatten_style(out);
    flatten_style(&mut other);
    out.spans.extend(other.spans);
}
fn pad(row: &mut Row, width: usize) {
    let extra = width.saturating_sub(row.width());
    if extra > 0 {
        row.push_span(" ".repeat(extra));
    }
}
fn decorate(row: &mut Row, style: Style) {
    for span in &mut row.spans {
        span.style = span.style.patch(style);
    }
}
fn clip(mut row: Row, width: usize) -> Row {
    flatten_style(&mut row);
    if row.width() <= width {
        return row;
    }
    let mut out = Row::default();
    if width == 0 {
        return out;
    }
    let mut remaining = width - 1;
    for span in row.spans {
        if span.width() <= remaining {
            remaining -= span.width();
            out.push_span(span);
        } else {
            let part = clip_visible(&span.content, remaining, "");
            if !part.is_empty() {
                out.push_span(Span::styled(part, span.style));
            }
            out.push_span(Span::styled("…", span.style));
            break;
        }
    }
    out
}
fn stats_text(stats: LineStats, total: Option<LineStats>, p: &Palette) -> Row {
    let mut row = Row::default();
    for (marker, role, value, all) in [
        ("~", "warning", stats.modified, total.map(|s| s.modified)),
        ("+", "success", stats.added, total.map(|s| s.added)),
        ("-", "error", stats.deleted, total.map(|s| s.deleted)),
    ] {
        if !row.spans.is_empty() {
            row.push_span(" ");
        }
        if let Some(t) = all {
            row.push_span(Span::styled(
                format!("{marker}{value}/{t}"),
                p.role(role).bold(),
            ));
        } else {
            row.push_span(Span::styled(format!("{marker}{value}"), p.role(role)));
        }
    }
    row
}
fn lexer_for(path: &str) -> &'static str {
    let name = Path::new(path)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_lowercase();
    if name == "dockerfile" {
        return "docker";
    }
    Path::new(&name)
        .extension()
        .and_then(|s| s.to_str())
        .and_then(|ext| EXT_LEXER_MAP.get(ext))
        .copied()
        .unwrap_or("text")
}
pub fn highlight_code(
    source: &[String],
    lexer: &str,
    diagnostics: &dyn DiagnosticSink,
    settings: &dyn SettingsPort,
) -> Rows {
    match highlight_lines_for(source, lexer, "", "\n", settings) {
        Ok(rows) => rows,
        Err(e) => {
            diagnostics.record(
                "debug",
                "cli.git.highlight_failed",
                "Git syntax highlighting failed",
                json!({"lexer":lexer,"error":e,"error_type":"SyntaxError"})
                    .as_object()
                    .unwrap(),
            );
            source.iter().cloned().map(Row::from).collect()
        }
    }
}
fn wrap_styled(mut row: Row, width: usize) -> Rows {
    flatten_style(&mut row);
    let width = width.max(1);
    if row.width() <= width {
        return vec![row];
    }
    // Git uses Rich Text.wrap, not the prompt editor's word-wrap offsets.
    rich_wrapped_line(&row, width)
}

#[derive(Clone, Copy, Eq, PartialEq)]
enum Kind {
    Add,
    Delete,
    Context,
    Hunk,
    Meta,
}
impl Kind {
    fn marker(self) -> (&'static str, &'static str, &'static str) {
        match self {
            Self::Add => ("+", "diff_add_fg", "diff_add_bg"),
            Self::Delete => ("-", "diff_del_fg", "diff_del_bg"),
            _ => (" ", "dim_alt", ""),
        }
    }
}
struct Numbered {
    content: String,
    old: Option<u64>,
    new: Option<u64>,
    kind: Kind,
    highlight: [Option<Row>; 2],
}
fn side_diff_cells(
    line: Option<&Numbered>,
    side: usize,
    width: usize,
    nw: usize,
    p: &Palette,
) -> Rows {
    let Some(line) = line else {
        return vec![Row::from(" ".repeat(width))];
    };
    let Some(number) = [line.old, line.new][side] else {
        return vec![Row::from(" ".repeat(width))];
    };
    let (marker, role, bg) = line.kind.marker();
    let mut prefix = Row::from(vec![
        Span::styled(format!("{number:>nw$} "), p.role("dim_text")),
        Span::styled(format!("{marker} "), p.role(role)),
    ]);
    let gutter = prefix.width();
    let body_width = width.saturating_sub(gutter).max(1);
    let code = line.highlight[side]
        .clone()
        .unwrap_or_else(|| Row::from(line.content.clone()));
    let mut rows = vec![];
    for mut part in wrap_styled(code, body_width) {
        pad(&mut part, body_width);
        let mut row = std::mem::replace(&mut prefix, Row::from(" ".repeat(gutter)));
        append(&mut row, part);
        if !bg.is_empty() {
            decorate(&mut row, p.background(bg));
        }
        rows.push(row);
    }
    rows
}
/// Wrap source without eliding characters, retain true line numbers on both sides.
pub fn render_diff(
    raw: &str,
    path: &str,
    width: usize,
    diagnostics: &dyn DiagnosticSink,
    settings: &dyn SettingsPort,
) -> Rows {
    static HUNK: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^@@ -([0-9]+)(?:,[0-9]+)? \+([0-9]+)(?:,[0-9]+)? @@").unwrap()
    });
    let p = Palette::new(settings);
    let mut numbered = Vec::new();
    let (mut old, mut new) = (None::<u64>, None::<u64>);
    let mut max_number = 1;
    for text in raw.lines() {
        let line = safe_terminal(text);
        let (kind, left, right, cut) = if let Some(m) = HUNK.captures(&line) {
            old = m[1].parse().ok();
            new = m[2].parse().ok();
            max_number = max_number.max(old.unwrap_or(0)).max(new.unwrap_or(0));
            (Kind::Hunk, None, None, 0)
        } else if let (Some(a), Some(b)) = (old, new) {
            match line.as_bytes().first() {
                Some(b'+') => {
                    new = Some(b.saturating_add(1));
                    (Kind::Add, None, Some(b), 1)
                }
                Some(b'-') => {
                    old = Some(a.saturating_add(1));
                    (Kind::Delete, Some(a), None, 1)
                }
                Some(b' ') => {
                    old = Some(a.saturating_add(1));
                    new = Some(b.saturating_add(1));
                    (Kind::Context, Some(a), Some(b), 1)
                }
                _ => (Kind::Meta, None, None, 0),
            }
        } else {
            (Kind::Meta, None, None, 0)
        };
        max_number = max_number
            .max(left.unwrap_or_default())
            .max(right.unwrap_or_default());
        numbered.push(Numbered {
            content: line[cut..].to_owned(),
            old: left,
            new: right,
            kind,
            highlight: [None, None],
        });
    }
    let nw = max_number.to_string().len();
    for side in 0..=1 {
        let indices = numbered
            .iter()
            .enumerate()
            .filter_map(|(i, row)| [row.old, row.new][side].map(|_| i))
            .collect::<Vec<_>>();
        let source = indices
            .iter()
            .map(|&i| numbered[i].content.clone())
            .collect::<Vec<_>>();
        let highlighted = highlight_code(&source, lexer_for(path), diagnostics, settings);
        for (index, line) in indices.into_iter().zip(highlighted) {
            numbered[index].highlight[side] = Some(line);
        }
    }
    let paired = width >= 72 && setting(settings, "diff.mode", DEFAULT_DIFF_MODE) == "side_by_side";
    let separator = setting(settings, "symbols.diff_separator", " │ ");
    let usable = width.saturating_sub(visible_width(&separator));
    let (left_width, right_width) = (usable / 2, usable - usable / 2);
    let mut pairs = vec![];
    let mut i = 0;
    while i < numbered.len() {
        if paired && matches!(numbered[i].kind, Kind::Delete | Kind::Add) {
            let start = i;
            while i < numbered.len() && numbered[i].kind == Kind::Delete {
                i += 1
            }
            let mid = i;
            while i < numbered.len() && numbered[i].kind == Kind::Add {
                i += 1
            }
            for j in 0..(mid - start).max(i - mid) {
                pairs.push((
                    (j < mid - start).then_some(start + j),
                    (j < i - mid).then_some(mid + j),
                ));
            }
        } else {
            pairs.push((Some(i), Some(i)));
            i += 1
        }
    }
    let mut output = vec![];
    for (old_index, new_index) in pairs {
        let line = &numbered[old_index.or(new_index).unwrap()];
        if paired && !matches!(line.kind, Kind::Hunk | Kind::Meta) {
            let left = side_diff_cells(old_index.map(|k| &numbered[k]), 0, left_width, nw, &p);
            let right = side_diff_cells(new_index.map(|k| &numbered[k]), 1, right_width, nw, &p);
            for n in 0..left.len().max(right.len()) {
                let mut row = left
                    .get(n)
                    .cloned()
                    .unwrap_or_else(|| Row::from(" ".repeat(left_width)));
                row.push_span(Span::styled(separator.clone(), p.role("dim_text")));
                if let Some(r) = right.get(n) {
                    append(&mut row, r.clone());
                }
                output.push(row);
            }
            continue;
        }
        let old = line.old.map(|n| n.to_string()).unwrap_or_default();
        let new = line.new.map(|n| n.to_string()).unwrap_or_default();
        let mut gutter = Row::styled(format!("{old:>nw$} {new:>nw$}  "), p.role("dim_text"));
        let gutter_width = gutter.width();
        let (marker, role, bg) = line.kind.marker();
        let body = match line.kind {
            Kind::Hunk => Row::styled(line.content.clone(), p.role("warning").bold()),
            Kind::Meta => Row::styled(
                line.content.clone(),
                p.role(
                    if line.content.starts_with("Binary files")
                        || line.content.starts_with("new file mode")
                    {
                        "diff_meta"
                    } else {
                        "info"
                    },
                ),
            ),
            _ => {
                let mut row = Row::styled(format!("{marker} "), p.role(role).bold());
                let side = usize::from(line.kind != Kind::Delete);
                append(
                    &mut row,
                    line.highlight[side]
                        .clone()
                        .unwrap_or_else(|| Row::from(line.content.clone())),
                );
                row
            }
        };
        let body_width = width.saturating_sub(gutter_width).max(1);
        for mut part in wrap_styled(body, body_width) {
            if !bg.is_empty() {
                pad(&mut part, body_width);
                decorate(&mut part, p.background(bg));
            }
            let mut row = std::mem::replace(&mut gutter, Row::from(" ".repeat(gutter_width)));
            append(&mut row, part);
            output.push(row);
        }
    }
    output
}

#[derive(Clone, PartialEq, Eq, Hash, Debug)]
struct DiffKey {
    path: String,
    width: usize,
    appearance: u64,
}
type View = (GitSnapshot, Vec<GitCommit>);
type ActionResult = Result<View, GitError>;
type PreviewResult = Result<(Option<String>, Arc<Rows>), GitError>;
struct DiffTask {
    key: DiffKey,
    receiver: oneshot::Receiver<PreviewResult>,
}
#[derive(Default)]
struct Preview {
    cache: IndexMap<DiffKey, Arc<Rows>>,
    pages: HashMap<String, String>,
    complete: HashSet<String>,
    task: Option<DiffTask>,
    revision: u64,
}
impl Preview {
    fn record(&mut self, path: &str, page: String) {
        if page.lines().count() < 500 {
            self.complete.insert(path.into());
        }
        if !page.is_empty() {
            self.pages.entry(path.into()).or_default().push_str(&page);
            self.cache.retain(|key, _| key.path != path);
        }
    }
    fn remember(&mut self, key: DiffKey, rows: Arc<Rows>) {
        if !rows.is_empty() {
            self.cache.insert(key, rows);
        }
        while self.cache.len() > 12 {
            self.cache.shift_remove_index(0);
        }
    }
}
#[derive(Default)]
struct Selection {
    revision: Option<u64>,
    stats: LineStats,
    counts: HashMap<String, usize>,
}
type VisibleRows = Arc<Vec<Arc<TreeNode>>>;
#[derive(Default)]
struct RowCache {
    collapsed: BTreeSet<String>,
    rows: Option<VisibleRows>,
}
struct Chrome {
    key: u64,
    before: Rows,
    after: Rows,
}
struct Outcome {
    action: Option<GitAction>,
    snapshot: GitSnapshot,
    commits: Vec<GitCommit>,
}
pub struct GitOverlay {
    pub git: Arc<dyn GitRepository>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub settings: Arc<dyn SettingsPort>,
    pub snapshot: GitSnapshot,
    pub commits: Vec<GitCommit>,
    pub commit: Option<GitCommit>,
    pub diffs: Option<IndexMap<String, String>>,
    pub notice: String,
    pub error: RefCell<String>,
    pub action: usize,
    pub focus: &'static str,
    pub tree_visible: bool,
    pub file_index: usize,
    roots: Vec<Arc<TreeNode>>,
    pub collapsed: BTreeSet<String>,
    pub selected_paths: BTreeSet<String>,
    pub diff_top: Cell<usize>,
    pub commit_index: usize,
    pub commit_page: Cell<usize>,
    pub reset_method: usize,
    pub reset_sha: String,
    pub mode: &'static str,
    pub text: String,
    pub cursor: Cell<usize>,
    pub budget: Cell<usize>,
    pub body_rows: Cell<usize>,
    preview: RefCell<Preview>,
    action_task: Option<oneshot::Receiver<ActionResult>>,
    rows_cache: RefCell<RowCache>,
    selection_revision: u64,
    selected: RefCell<Selection>,
    static_frame: RefCell<Option<Chrome>>,
    frame_builds: Cell<u64>,
    reset_text: bool,
    finished: bool,
    response: Option<oneshot::Sender<Outcome>>,
    hints: [String; 8],
}
fn hints(s: &dyn SettingsPort) -> [String; 8] {
    let build = |pairs: &[(&str, &str)]| {
        pairs
            .iter()
            .map(|(key, id)| {
                let id = if id.starts_with("reset.") {
                    format!("git.{id}")
                } else {
                    format!("git.hint.{id}")
                };
                format!("{key} {}", tr(s, &id))
            })
            .collect::<Vec<_>>()
            .join(&setting(s, "symbols.separator", " · "))
    };
    [
        build(&[("↑↓/pg", "scroll"), ("ctrl+b", "tree"), ("esc", "back")]),
        build(&[
            ("↑↓", "file"),
            ("space", "expand"),
            ("→", "diff"),
            ("ctrl+b", "tree"),
            ("tab", "scroll"),
            ("esc", "back"),
        ]),
        build(&[
            ("↑↓", "reset.hint_method"),
            ("enter", "run"),
            ("esc", "back"),
        ]),
        build(&[
            ("↑↓", "commit"),
            ("enter", "show"),
            ("R", "reset"),
            ("←/esc", "back"),
        ]),
        build(&[
            ("enter", "commit_now"),
            ("ctrl+b", "tree"),
            ("tab", "review"),
            ("esc", "cancel_message"),
        ]),
        build(&[
            ("↑↓/pg", "scroll"),
            ("ctrl+b", "tree"),
            ("tab", "header"),
            ("esc", "close"),
        ]),
        build(&[
            ("←→", "action"),
            ("enter", "run"),
            ("ctrl+b", "tree"),
            ("tab", "files"),
            ("esc", "close"),
        ]),
        build(&[
            ("↑↓", "file"),
            ("enter", "toggle"),
            ("space", "expand"),
            ("ctrl+b", "tree"),
            ("→", "diff"),
            ("tab", "header"),
            ("esc", "close"),
        ]),
    ]
}
impl GitOverlay {
    pub fn new(
        snapshot: GitSnapshot,
        commits: Vec<GitCommit>,
        git: Arc<dyn GitRepository>,
        diagnostics: Arc<dyn DiagnosticSink>,
        settings: Arc<dyn SettingsPort>,
    ) -> Self {
        let roots = build_tree(&snapshot.files);
        let selected_paths = snapshot
            .files
            .iter()
            .map(|file| file.path.clone())
            .collect();
        let hints = hints(settings.as_ref());
        Self {
            git,
            diagnostics,
            settings,
            snapshot,
            commits,
            commit: None,
            diffs: None,
            notice: String::new(),
            error: RefCell::default(),
            action: 0,
            focus: "files",
            tree_visible: true,
            file_index: 0,
            roots,
            collapsed: BTreeSet::new(),
            selected_paths,
            diff_top: Cell::new(0),
            commit_index: 0,
            commit_page: Cell::new(1),
            reset_method: 0,
            reset_sha: String::new(),
            mode: "main",
            text: String::new(),
            cursor: Cell::new(0),
            budget: Cell::new(20),
            body_rows: Cell::new(1),
            preview: RefCell::default(),
            action_task: None,
            rows_cache: RefCell::default(),
            selection_revision: 0,
            selected: RefCell::default(),
            static_frame: RefCell::default(),
            frame_builds: Cell::new(0),
            reset_text: false,
            finished: false,
            response: None,
            hints,
        }
    }
    pub fn selected_files(&self) -> Vec<GitFile> {
        self.snapshot
            .files
            .iter()
            .filter(|f| self.selected_paths.contains(&f.path))
            .cloned()
            .collect()
    }
    pub fn selected_stats(&self) -> LineStats {
        let mut cache = self.selected.borrow_mut();
        if cache.revision != Some(self.selection_revision) {
            cache.stats = LineStats::default();
            cache.counts.clear();
            for file in &self.snapshot.files {
                if !self.selected_paths.contains(&file.path) {
                    continue;
                }
                cache.stats += file.stats;
                let mut path = file.path.as_str();
                while let Some((name, _)) = path.rsplit_once('/') {
                    if name.is_empty() {
                        break;
                    }
                    *cache.counts.entry(name.to_owned()).or_default() += 1;
                    path = name;
                }
            }
            cache.revision = Some(self.selection_revision);
        }
        cache.stats
    }
    pub fn visible_rows(&self) -> VisibleRows {
        let mut cache = self.rows_cache.borrow_mut();
        if self.collapsed == cache.collapsed {
            if let Some(rows) = &cache.rows {
                return rows.clone();
            }
        }
        fn walk(
            nodes: &[Arc<TreeNode>],
            collapsed: &BTreeSet<String>,
            out: &mut Vec<Arc<TreeNode>>,
        ) {
            for node in nodes {
                out.push(node.clone());
                if node.is_dir && !collapsed.contains(&node.path) {
                    walk(&node.children, collapsed, out);
                }
            }
        }
        let mut rows = vec![];
        walk(&self.roots, &self.collapsed, &mut rows);
        let rows = Arc::new(rows);
        cache.collapsed = self.collapsed.clone();
        cache.rows = Some(rows.clone());
        rows
    }
    pub fn current_node(&self) -> Option<Arc<TreeNode>> {
        let rows = self.visible_rows();
        rows.get(self.file_index.min(rows.len().saturating_sub(1)))
            .cloned()
    }
    pub fn current_file(&self) -> Option<GitFile> {
        let mut node = self.current_node()?;
        while node.is_dir {
            node = node.children.first()?.clone();
        }
        node.file.clone()
    }
    pub fn toggle_collapse(&mut self) {
        if let Some(node) = self.current_node().filter(|n| n.is_dir) {
            if !self.collapsed.remove(&node.path) {
                self.collapsed.insert(node.path.clone());
            }
            self.diff_top.set(0);
        }
    }
    pub fn toggle_row_selection(&mut self) {
        let Some(node) = self.current_node() else {
            return;
        };
        let selected = node
            .paths
            .iter()
            .all(|path| self.selected_paths.contains(path));
        for path in &node.paths {
            if selected {
                self.selected_paths.remove(path);
            } else {
                self.selected_paths.insert(path.clone());
            }
        }
        self.selection_revision += 1;
    }
    fn move_file(&mut self, delta: isize) {
        let total = self.visible_rows().len();
        if total != 0 {
            self.file_index = self.file_index.saturating_add_signed(delta).min(total - 1);
            self.diff_top.set(0);
        }
    }
    pub fn diff_in_progress(&self) -> bool {
        self.preview.borrow().task.is_some()
    }
    pub fn diff_revision(&self) -> u64 {
        self.preview.borrow().revision
    }
    pub fn diff_cache_len(&self) -> usize {
        self.preview.borrow().cache.len()
    }
    pub fn diff_complete(&self, path: &str) -> bool {
        self.preview.borrow().complete.contains(path)
    }
    pub fn record_diff_page(&self, path: &str, page: String) {
        let mut preview = self.preview.borrow_mut();
        preview.record(path, page);
        preview.revision += 1;
    }
    pub fn action_in_progress(&self) -> bool {
        self.action_task.is_some()
    }
    pub fn frame_builds(&self) -> u64 {
        self.frame_builds.get()
    }
    fn appearance(&self) -> u64 {
        if let Some(revision) = self
            .settings
            .get("appearance_revision", Value::Null)
            .as_u64()
        {
            return revision;
        }
        let mut h = DefaultHasher::new();
        for key in [
            "colors",
            "colors.fg_primary",
            "syntax",
            "menu_icons",
            "symbols",
            "diff.mode",
            "styles.strong",
        ] {
            self.settings.get(key, Value::Null).hash(&mut h);
        }
        h.finish()
    }
    fn preview_done(&self, key: DiffKey, result: PreviewResult) {
        let mut preview = self.preview.borrow_mut();
        match result {
            Ok((page, rows)) => {
                if let Some(page) = page {
                    preview.record(&key.path, page);
                }
                preview.remember(key, rows);
            }
            Err(e) => {
                *self.error.borrow_mut() = e.to_string();
                preview.complete.insert(key.path.clone());
                self.diagnostics.record(
                    "debug",
                    "cli.git.diff_preview_failed",
                    "Git diff preview failed",
                    json!({"path":key.path,"error":e.to_string(),"error_type":"GitError"})
                        .as_object()
                        .unwrap(),
                );
            }
        }
        preview.revision += 1;
    }
    fn schedule_diff(&self, file: GitFile, key: DiffKey, more: bool) -> bool {
        let (mut raw, need_page) = {
            let mut preview = self.preview.borrow_mut();
            if preview.task.as_ref().is_some_and(|task| task.key == key) {
                return true;
            }
            // Dropping the previous receiver makes late results harmless.
            preview.task = None;
            let source = self
                .diffs
                .as_ref()
                .map(|d| d.get(&file.path))
                .unwrap_or_else(|| preview.pages.get(&file.path));
            let raw = source.cloned().unwrap_or_default();
            let need = self.diffs.is_none()
                && !preview.complete.contains(&file.path)
                && (raw.is_empty() || more);
            (raw, need)
        };
        let git = Arc::clone(&self.git);
        let settings = Arc::clone(&self.settings);
        let diagnostics = Arc::clone(&self.diagnostics);
        let root = self.snapshot.root.clone();
        let width = key.width;
        let mut prepare = move |sender: Option<&oneshot::Sender<PreviewResult>>| -> PreviewResult {
            let page = if need_page {
                let page = git.file_diff(&root, &file, raw.lines().count() as i64, 500)?;
                raw.push_str(&page);
                Some(page)
            } else {
                None
            };
            let rows = if raw.is_empty() || sender.is_some_and(oneshot::Sender::is_closed) {
                vec![]
            } else {
                render_diff(
                    &raw,
                    &file.path,
                    width,
                    diagnostics.as_ref(),
                    settings.as_ref(),
                )
            };
            Ok((page, Arc::new(rows)))
        };
        if let Ok(handle) = tokio::runtime::Handle::try_current() {
            let (sender, receiver) = oneshot::channel();
            self.preview.borrow_mut().task = Some(DiffTask { key, receiver });
            handle.spawn_blocking(move || {
                if !sender.is_closed() {
                    let result = prepare(Some(&sender));
                    let _ = sender.send(result);
                }
            });
            true
        } else {
            let result = prepare(None);
            self.preview_done(key, result);
            false
        }
    }
    fn diff_rows(&self, width: usize, appearance: u64, p: &Palette, s: &dyn SettingsPort) -> Rows {
        let status = |key: &str, role: &str| vec![Row::styled(tr(s, key), p.role(role))];
        if self.snapshot.files.is_empty() {
            return status("git.clean", "success");
        }
        let Some(file) = self.current_file() else {
            return status("git.diff_empty", "dim_alt");
        };
        let key = DiffKey {
            path: file.path.clone(),
            width,
            appearance,
        };
        let limit = self.body_rows.get();
        let complete = self.diffs.is_some() || self.diff_complete(&file.path);
        let mut cached = self.preview.borrow().cache.get(&key).cloned();
        if cached.is_none() {
            let empty = self
                .diffs
                .as_ref()
                .map(|d| d.get(&key.path).is_none_or(String::is_empty))
                .unwrap_or_else(|| {
                    self.preview
                        .borrow()
                        .pages
                        .get(&key.path)
                        .is_none_or(String::is_empty)
                });
            if empty && complete {
                return status("git.diff_empty", "dim_alt");
            }
            if self.schedule_diff(file.clone(), key.clone(), false) {
                return status("git.diff_loading", "dim_alt");
            }
            cached = self.preview.borrow().cache.get(&key).cloned();
        }
        let Some(mut rows) = cached else {
            return status("git.diff_empty", "dim_alt");
        };
        if !complete
            && !self.diff_complete(&file.path)
            && self.diff_top.get().saturating_add(limit) >= rows.len()
            && !self.schedule_diff(file, key.clone(), true)
        {
            if let Some(next) = self.preview.borrow().cache.get(&key) {
                rows = next.clone();
            }
        }
        let top = self.diff_top.get().min(rows.len().saturating_sub(limit));
        self.diff_top.set(top);
        rows.iter()
            .skip(top)
            .take(limit)
            .cloned()
            .map(|r| clip(r, width))
            .collect()
    }

    fn header(&self, width: usize, p: &Palette, s: &dyn SettingsPort) -> Row {
        let counts = stats_text(self.selected_stats(), Some(self.snapshot.total()), p);
        let mut row = Row::from("  ");
        if let Some(commit) = &self.commit {
            row.push_span(Span::styled(
                safe_terminal(&commit.short_sha),
                p.role("warning").bold(),
            ));
            row.push_span(Span::styled(
                format!("  {}", safe_terminal(&commit.date)),
                p.role("dim_alt").dim(),
            ));
            if !commit.author.is_empty() {
                row.push_span(Span::styled(
                    format!("  {}", safe_terminal(&commit.author)),
                    p.role("info"),
                ));
            }
            let room = width.saturating_sub(row.width() + 2);
            if room >= counts.width() + 4 {
                let max = room.saturating_sub(counts.width() + 6);
                row.push_span(format!(
                    "  {}",
                    clip_visible(&safe_terminal(&commit.subject), max, "…")
                ));
            }
            if room >= counts.width() {
                pad(&mut row, width.saturating_sub(counts.width() + 1));
                append(&mut row, counts);
            }
        } else {
            append(&mut row, counts);
            row.push_span(Span::styled(
                format!(
                    "  Git{}{}",
                    setting(s, "symbols.separator", " · "),
                    safe_terminal(&self.snapshot.branch)
                ),
                p.role("accent").bold(),
            ));
            let mut tabs = Row::default();
            for (i, action) in ACTIONS.iter().enumerate() {
                if i > 0 {
                    tabs.push_span("  ");
                }
                let mut style = crate::interfaces::cli::ui::configuration::themes::terminal_style(
                    &setting(s, "styles.secondary", ""),
                );
                if i == self.action {
                    style = p.background("bg_select").bold();
                    if self.focus == "header" {
                        style = style.patch(p.role("accent"));
                    }
                }
                tabs.push_span(Span::styled(
                    format!(" {} ", tr(s, &format!("git.action.{action}"))),
                    style,
                ));
            }
            if width >= row.width() + tabs.width() + 2 {
                pad(&mut row, width - tabs.width() - 1);
            } else {
                row.push_span("   ");
            }
            append(&mut row, tabs);
        }
        clip(row, width.saturating_sub(1).max(1))
    }
    fn worktree_row(
        &self,
        node: &TreeNode,
        current: bool,
        width: usize,
        p: &Palette,
        s: &dyn SettingsPort,
    ) -> Row {
        let mut row = Row::from(" ");
        row.push_span(Span::styled(
            if current {
                setting(s, "menu_icons.cursor", "›")
            } else {
                " ".into()
            },
            p.role("accent").bold(),
        ));
        row.push_span(" ");
        if self.commit.is_none() {
            if node.is_dir {
                row.push_span(" ");
            }
            let count = if node.is_dir {
                self.selected
                    .borrow()
                    .counts
                    .get(&node.path)
                    .copied()
                    .unwrap_or(0)
            } else {
                usize::from(self.selected_paths.contains(&node.path))
            };
            let (icon, style) = if count == 0 {
                (
                    setting(s, "menu_icons.disabled", "☐"),
                    p.role("dim_alt").dim(),
                )
            } else if count == node.paths.len() {
                (setting(s, "menu_icons.enabled", "☑"), p.role("success"))
            } else {
                (setting(s, "menu_icons.partial", "◩"), p.role("warning"))
            };
            row.push_span(Span::styled(icon, style));
            row.push_span("  ");
        } else {
            row.push_span(if node.is_dir { "   " } else { " " });
        }
        row.push_span("  ".repeat(node.path.matches('/').count()));
        if node.is_dir {
            let (arrow, role) = if self.collapsed.contains(&node.path) {
                (setting(s, "menu_icons.collapsed", "▸"), "dim_alt")
            } else {
                (setting(s, "menu_icons.expanded", "▾"), "accent")
            };
            row.push_span(Span::styled(format!("{arrow} "), p.role(role)));
        } else if let Some(file) = &node.file {
            let role = match file.status.as_str() {
                "D" => "error",
                "?" | "A" => "success",
                "R" | "C" => "info",
                _ => "warning",
            };
            row.push_span(Span::styled(
                format!("{} ", safe_terminal(&file.status)),
                p.role(role).bold(),
            ));
        }
        let stats = stats_text(node.stats, None, p);
        let available = width.saturating_sub(row.width() + stats.width() + 2).max(4);
        let label = clip_visible(
            &safe_terminal(&node.name).replace('\n', "\\n"),
            available,
            "…",
        );
        let gap = available.saturating_sub(visible_width(&label));
        row.push_span(label);
        row.push_span(" ".repeat(gap + 1));
        append(&mut row, stats);
        if current {
            pad(&mut row, width);
            // Reapply only the selected background to the remaining spans.
            decorate(&mut row, p.background("bg_select"));
        }
        clip(row, width)
    }
    fn main_body(
        &self,
        width: usize,
        budget: usize,
        appearance: u64,
        p: &Palette,
        s: &dyn SettingsPort,
    ) -> Rows {
        let body_rows = budget
            .saturating_sub(
                2 + usize::from(!self.notice.is_empty() || !self.error.borrow().is_empty()),
            )
            .max(1);
        self.body_rows.set(body_rows);
        let wide = width >= 78;
        if !self.tree_visible || (!wide && self.focus == "diff") {
            return self.diff_rows(width.saturating_sub(2).max(1), appearance, p, s);
        }
        let rows = self.visible_rows();
        let file_width = if wide {
            (width * 2 / 5).clamp(30, 46)
        } else {
            width.saturating_sub(2)
        };
        let right_width = width.saturating_sub(file_width + 3).max(1);
        let index = self.file_index.min(rows.len().saturating_sub(1));
        let (start, end, above, below) = scroll_window(rows.len(), index, body_rows);
        let mut files = vec![];
        if above > 0 {
            files.push(more_note_with_indent(above, true, s, 2));
        }
        for i in start..end {
            files.push(self.worktree_row(
                &rows[i],
                self.focus == "files" && i == index,
                file_width,
                p,
                s,
            ));
        }
        if below > 0 {
            files.push(more_note_with_indent(below, false, s, 2));
        }
        if rows.is_empty() {
            files.push(Row::styled(
                format!("  {}", tr(s, "git.clean")),
                p.role("success"),
            ));
        }
        files.truncate(body_rows);
        if !wide || rows.is_empty() {
            return files;
        }
        let mut diff = self.diff_rows(right_width, appearance, p, s).into_iter();
        files.resize_with(body_rows, Row::default);
        for row in &mut files {
            pad(row, file_width + 2);
            if let Some(right) = diff.next() {
                append(row, right);
            }
        }
        files
    }
    pub fn commits_body(&self, width: usize, budget: usize) -> Rows {
        let p = Palette::new(self.settings.as_ref());
        self.commits_body_for(width, budget, &p, self.settings.as_ref())
    }
    fn commits_body_for(
        &self,
        width: usize,
        budget: usize,
        p: &Palette,
        s: &dyn SettingsPort,
    ) -> Rows {
        let rows = budget.saturating_sub(2).max(1);
        self.commit_page.set(rows.saturating_sub(1).max(1));
        if self.commits.is_empty() {
            return vec![Row::styled(
                format!("  {}", tr(s, "git.no_commits")),
                p.role("dim_alt").dim(),
            )];
        }
        let index = self.commit_index.min(self.commits.len() - 1);
        let (start, end, above, below) = scroll_window(self.commits.len(), index, rows);
        let mut out = vec![];
        if above > 0 {
            out.push(more_note(above, true, s));
        }
        for i in start..end {
            let commit = &self.commits[i];
            let selected = i == index;
            let mut row = Row::from(if selected {
                format!(" {} ", setting(s, "menu_icons.cursor", "›"))
            } else {
                "   ".into()
            });
            row.push_span(Span::styled(
                safe_terminal(&commit.short_sha),
                p.role("warning").bold(),
            ));
            row.push_span(Span::styled(
                format!("  {}", safe_terminal(&commit.date)),
                if selected {
                    p.role("dim_alt")
                } else {
                    p.role("dim_alt").dim()
                },
            ));
            if !commit.author.is_empty() {
                row.push_span(Span::styled(
                    format!("  {}", safe_terminal(&commit.author)),
                    p.role("info"),
                ));
            }
            row.push_span(format!(
                "  {}",
                safe_terminal(&commit.subject).replace('\n', " ")
            ));
            let mut row = clip(row, width.saturating_sub(1));
            if selected {
                pad(&mut row, width.saturating_sub(1));
                decorate(&mut row, p.background("bg_select").bold());
            }
            out.push(row);
        }
        if below > 0 {
            out.push(more_note(below, false, s));
        }
        out.truncate(rows);
        out
    }
    fn reset_method_body(&self, width: usize, p: &Palette, s: &dyn SettingsPort) -> Rows {
        let mut out = vec![
            Row::styled(
                format!("  {}", tr(s, "git.reset.method_title")),
                p.role("accent").bold(),
            ),
            Row::styled(
                format!(
                    "  {}",
                    tr_sha(
                        s,
                        "git.reset.target",
                        &self.reset_sha.chars().take(8).collect::<String>()
                    )
                ),
                p.role("dim_alt"),
            ),
            Row::default(),
        ];
        for (i, (method, role)) in [("mixed", "warning"), ("hard", "error")]
            .into_iter()
            .enumerate()
        {
            let selected = i == self.reset_method;
            let cursor = if selected {
                setting(s, "menu_icons.cursor", "›")
            } else {
                " ".into()
            };
            // The ANSI source resets the cursor and title styles before
            // the description. Only the selection background continues.
            let mut row = Row::from(vec![
                Span::raw(" "),
                Span::styled(cursor, p.role("accent").bold()),
                Span::raw(" "),
            ]);
            row.push_span(Span::styled(
                tr(s, &format!("git.reset.{method}.title")),
                p.role(role).bold(),
            ));
            row.push_span(format!(
                "  {}",
                tr(s, &format!("git.reset.{method}.description"))
            ));
            if selected {
                pad(&mut row, width.saturating_sub(1));
                decorate(&mut row, p.background("bg_select"));
            }
            out.push(clip(row, width.saturating_sub(1)));
        }
        out.push(Row::default());
        out.push(Row::styled(
            format!("  {}", tr(s, "git.reset.mixed.detail")),
            p.role("warning"),
        ));
        out.push(Row::styled(
            format!("  {}", tr(s, "git.reset.hard.detail")),
            p.role("error").bold(),
        ));
        out
    }
    fn static_key(
        &self,
        width: usize,
        budget: usize,
        visible: bool,
        appearance: u64,
        language: &Value,
    ) -> u64 {
        let mut h = DefaultHasher::new();
        (
            width,
            budget,
            visible,
            appearance,
            language,
            self.mode,
            self.focus,
            self.action,
            self.file_index,
            self.selection_revision,
            self.tree_visible,
            self.diff_top.get(),
        )
            .hash(&mut h);
        (
            self.commit_index,
            self.reset_method,
            &self.reset_sha,
            self.commit.as_ref().map(|c| &c.sha),
            &self.collapsed,
            &self.notice,
            &*self.error.borrow(),
            self.diff_revision(),
        )
            .hash(&mut h);
        h.finish()
    }
    fn message_row(&self, width: usize, s: &dyn SettingsPort) -> Row {
        let icon = setting(s, "menu_icons.cursor", "›");
        let value = safe_terminal(&self.text).replace('\n', " ");
        let mut row = Row::from(format!(" {icon} "));
        if self.focus != "message" {
            row.push_span(value);
            return clip(row, width);
        }
        let limit = width.saturating_sub(row.width()).max(1);
        let mut before = value.chars().take(self.cursor.get()).collect::<String>();
        let mut after = value.chars().skip(self.cursor.get());
        let caret = after.next().unwrap_or(' ').to_string();
        let mut chars = before.graphemes(true);
        let mut used = visible_width(&caret);
        let mut bytes = 0;
        for g in chars.by_ref().rev() {
            used += visible_width(g);
            if used > limit {
                break;
            }
            bytes += g.len();
        }
        before.drain(..before.len() - bytes);
        let remaining = limit.saturating_sub(visible_width(&before) + visible_width(&caret));
        row.push_span(before);
        row.push_span(Span::styled(caret, Style::default().reversed()));
        row.push_span(clip_visible(&after.collect::<String>(), remaining, ""));
        row
    }
    pub fn render_frame(&self, width: usize) -> Rows {
        let budget = self.budget.get().max(1);
        let visible = self.focus == "message" || !self.text.is_empty();
        let appearance = self.appearance();
        let language = self.settings.get("language", Value::Null);
        let key = self.static_key(width, budget, visible, appearance, &language);
        let s = FrameSettings::new(self.settings.clone());
        let mut cache = self.static_frame.borrow_mut();
        if cache.as_ref().is_none_or(|frame| frame.key != key) {
            let p = Palette::new(self.settings.as_ref());
            let mut before = vec![self.header(width, &p, &s)];
            if visible {
                before.push(Row::styled(
                    format!("  {}", tr(&s, "git.commit_message")),
                    p.role("accent").bold(),
                ));
            }
            let mut after = vec![Row::default()];
            let content_budget = budget.saturating_sub(if visible { 2 } else { 0 });
            after.extend(match self.mode {
                "commits" => self.commits_body_for(width, content_budget, &p, &s),
                "reset_method" => self.reset_method_body(width, &p, &s),
                _ => self.main_body(width, content_budget, appearance, &p, &s),
            });
            if !self.error.borrow().is_empty() {
                after.extend(notice_rows(&self.error.borrow(), p.role("error").bold()));
            } else if !self.notice.is_empty() {
                after.extend(notice_rows(&self.notice, p.role("success").bold()));
            }
            let key = self.static_key(width, budget, visible, appearance, &language);
            *cache = Some(Chrome { key, before, after });
            self.frame_builds.set(self.frame_builds.get() + 1);
        }
        let cached = cache.as_ref().unwrap();
        let mut out = cached.before.clone();
        if visible {
            out.push(self.message_row(width, &s));
        }
        out.extend(cached.after.iter().cloned());
        out.truncate(budget);
        out
    }

    fn run_action(&mut self) {
        match ACTIONS[self.action] {
            "show" => {
                self.mode = "commits";
                self.commit_index = 0;
            }
            "commit" => {
                if self.selected_paths.is_empty() {
                    *self.error.borrow_mut() = tr(self.settings.as_ref(), "git.error.no_files");
                    return;
                }
                self.focus = "message";
                self.error.borrow_mut().clear();
            }
            _ => self.finish(Some(GitAction {
                files: self.selected_files(),
                ..GitAction::new("stash")
            })),
        }
    }
    /// Worktree commands refresh this overlay instead of completing its result.
    pub fn finish(&mut self, action: Option<GitAction>) {
        if self.action_task.is_some() || self.finished {
            return;
        }
        if let Some(cmd) = action
            .as_ref()
            .filter(|a| matches!(a.name.as_str(), "commit" | "stash"))
        {
            self.error.borrow_mut().clear();
            if cmd.files.is_empty() {
                *self.error.borrow_mut() = tr(self.settings.as_ref(), "git.error.no_files");
                return;
            }
            let git = self.git.clone();
            let root = self.snapshot.root.clone();
            let cmd = cmd.clone();
            let work = move || -> ActionResult {
                if cmd.name == "commit" {
                    git.commit_files(&root, &cmd.files, &cmd.message)?;
                } else {
                    git.stash_files(&root, &cmd.files)?;
                }
                load(git.as_ref(), &root)
            };
            if let Ok(handle) = tokio::runtime::Handle::try_current() {
                let (sender, receiver) = oneshot::channel();
                self.action_task = Some(receiver);
                handle.spawn_blocking(move || {
                    let _ = sender.send(work());
                });
            } else {
                self.refresh(work());
            }
            return;
        }
        self.finished = true;
        self.preview.borrow_mut().task = None;
        if let Some(sender) = self.response.take() {
            let _ = sender.send(Outcome {
                action,
                snapshot: std::mem::take(&mut self.snapshot),
                commits: std::mem::take(&mut self.commits),
            });
        }
    }
    fn refresh(&mut self, result: ActionResult) {
        let (snapshot, commits) = match result {
            Ok(v) => v,
            Err(e) => {
                *self.error.borrow_mut() = e.to_string();
                return;
            }
        };
        self.roots = build_tree(&snapshot.files);
        self.selected_paths = snapshot
            .files
            .iter()
            .map(|file| file.path.clone())
            .collect();
        self.snapshot = snapshot;
        self.commits = commits;
        self.collapsed.clear();
        self.file_index = 0;
        self.diff_top.set(0);
        *self.rows_cache.borrow_mut() = RowCache::default();
        self.selection_revision += 1;
        let revision = self.diff_revision() + 1;
        *self.preview.borrow_mut() = Preview {
            revision,
            ..Default::default()
        };
        self.static_frame.borrow_mut().take();
        self.focus = "files";
        self.text.clear();
        self.cursor.set(0);
        self.reset_text = true;
        self.error.borrow_mut().clear();
        self.notice.clear();
    }
    fn poll_workers(&mut self) -> bool {
        use oneshot::error::TryRecvError::{Closed, Empty};
        let mut changed = false;
        let reply = {
            let mut preview = self.preview.borrow_mut();
            if let Some(task) = preview.task.as_mut() {
                match task.receiver.try_recv() {
                    Err(Empty) => None,
                    r => Some((
                        preview.task.take().unwrap().key,
                        r.unwrap_or_else(|_| Err(GitError("Git diff worker stopped".into()))),
                    )),
                }
            } else {
                None
            }
        };
        if let Some((key, result)) = reply {
            self.preview_done(key, result);
            changed = true;
        }
        if let Some(receiver) = self.action_task.as_mut() {
            let result = match receiver.try_recv() {
                Err(Empty) => return changed,
                Err(Closed) => Err(GitError("Git worktree worker stopped".into())),
                Ok(result) => result,
            };
            self.action_task = None;
            self.refresh(result);
            changed = true;
        }
        changed
    }
    fn handle(&mut self, key: &str) -> bool {
        if self.action_task.is_some() || self.finished {
            return true;
        }
        if key == "c-b" && self.mode == "main" {
            self.tree_visible = !self.tree_visible;
            if matches!(self.focus, "files" | "diff") {
                self.focus = if self.tree_visible { "files" } else { "diff" };
            }
            return true;
        }
        if self.mode == "reset_method" {
            match key {
                "escape" | "left" | "h" => self.mode = "commits",
                "c-c" | "q" | "Q" => self.finish(None),
                "up" | "k" | "down" | "j" => self.reset_method = 1 - self.reset_method,
                "home" => self.reset_method = 0,
                "end" => self.reset_method = 1,
                "enter" => self.finish(Some(GitAction {
                    sha: self.reset_sha.clone(),
                    reset_mode: ["mixed", "hard"][self.reset_method].into(),
                    ..GitAction::new("reset")
                })),
                _ => {}
            }
            return true;
        }
        if self.focus == "message" {
            match key {
                "enter" => {
                    let message = self.text.trim();
                    if message.is_empty() {
                        *self.error.borrow_mut() =
                            tr(self.settings.as_ref(), "git.error.empty_message");
                    } else {
                        self.finish(Some(GitAction {
                            files: self.selected_files(),
                            message: message.into(),
                            ..GitAction::new("commit")
                        }));
                    }
                }
                "tab" => {
                    self.focus = if self.tree_visible { "files" } else { "diff" };
                    self.error.borrow_mut().clear();
                }
                "escape" | "c-c" => {
                    self.focus = "header";
                    self.error.borrow_mut().clear();
                }
                // The shell owns UTF-8 editing, paste handling and the live caret.
                _ => return false,
            }
            return true;
        }
        if self.mode == "commits" {
            let end = self.commits.len().saturating_sub(1);
            self.commit_index = self.commit_index.min(end);
            match key {
                "escape" | "left" | "h" => self.mode = "main",
                "c-c" | "q" | "Q" => self.finish(None),
                "up" | "k" => self.commit_index = self.commit_index.saturating_sub(1),
                "down" | "j" => self.commit_index = (self.commit_index + 1).min(end),
                "pageup" => {
                    self.commit_index = self.commit_index.saturating_sub(self.commit_page.get())
                }
                "pagedown" => {
                    self.commit_index = (self.commit_index + self.commit_page.get()).min(end)
                }
                "home" => self.commit_index = 0,
                "end" => self.commit_index = end,
                "enter" if !self.commits.is_empty() => self.finish(Some(GitAction {
                    sha: self.commits[self.commit_index].sha.clone(),
                    ..GitAction::new("show")
                })),
                "r" | "R" if !self.commits.is_empty() => {
                    self.reset_sha = self.commits[self.commit_index].sha.clone();
                    self.reset_method = 0;
                    self.mode = "reset_method";
                }
                _ => {}
            }
            return true;
        }
        let historical = self.commit.is_some();
        if matches!(key, "escape" | "c-c" | "q" | "Q") {
            self.finish(None);
            return true;
        }
        if historical && matches!(key, "r" | "R") {
            self.finish(Some(GitAction {
                sha: self.commit.as_ref().unwrap().sha.clone(),
                ..GitAction::new("reset_pick")
            }));
            return true;
        }
        if key == "tab" {
            if historical {
                self.focus = if self.focus == "files" || !self.tree_visible {
                    "diff"
                } else {
                    "files"
                };
                self.diff_top.set(0);
            } else {
                self.focus = if self.focus != "header" {
                    "header"
                } else if self.tree_visible {
                    "files"
                } else {
                    "diff"
                };
            }
            return true;
        }
        match self.focus {
            "header" => match key {
                "left" | "h" => self.action = (self.action + ACTIONS.len() - 1) % ACTIONS.len(),
                "right" | "l" => self.action = (self.action + 1) % ACTIONS.len(),
                "enter" => self.run_action(),
                _ => {}
            },
            "files" => match key {
                "up" | "k" => self.move_file(-1),
                "down" | "j" => self.move_file(1),
                "pageup" => self.move_file(-(self.body_rows.get() as isize)),
                "pagedown" => self.move_file(self.body_rows.get() as isize),
                "home" => {
                    self.file_index = 0;
                    self.diff_top.set(0);
                }
                "end" => {
                    self.file_index = self.visible_rows().len().saturating_sub(1);
                    self.diff_top.set(0);
                }
                "enter" if !historical => self.toggle_row_selection(),
                "space" | " " => self.toggle_collapse(),
                "right" | "l" if !self.snapshot.files.is_empty() => self.focus = "diff",
                _ => {}
            },
            "diff" => match key {
                "left" | "h" if self.tree_visible => {
                    self.focus = "files";
                    if historical {
                        self.diff_top.set(0);
                    }
                }
                "up" | "k" => self.diff_top.set(self.diff_top.get().saturating_sub(1)),
                "down" | "j" => self.diff_top.set(self.diff_top.get().saturating_add(1)),
                "pageup" => self
                    .diff_top
                    .set(self.diff_top.get().saturating_sub(self.body_rows.get())),
                "pagedown" => self
                    .diff_top
                    .set(self.diff_top.get().saturating_add(self.body_rows.get())),
                "home" => self.diff_top.set(0),
                "end" => self.diff_top.set(1_000_000_000),
                _ => {}
            },
            _ => {}
        }
        true
    }
}
impl Overlay for GitOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: self.focus == "message",
            hint_margin_rows: 1,
            expand_height: true,
            restore_input_to_bottom: true,
            ..Default::default()
        }
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.budget.set(rows.max(1));
        self.cursor.set(cursor);
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(Text::from(self.render_frame(width as usize)))
    }
    fn hint(&self) -> &str {
        let index = if self.commit.is_some() {
            usize::from(self.focus != "diff")
        } else if self.mode == "reset_method" {
            2
        } else if self.mode == "commits" {
            3
        } else {
            match self.focus {
                "message" => 4,
                "diff" => 5,
                "header" => 6,
                _ => 7,
            }
        };
        &self.hints[index]
    }
    fn version(&self) -> Option<Value> {
        Some(json!([
            self.mode,
            self.focus,
            self.action,
            self.file_index,
            self.selected_paths,
            self.tree_visible,
            self.diff_top.get(),
            self.commit_index,
            self.reset_method,
            self.reset_sha,
            self.commit.as_ref().map(|c| c.sha.as_str()).unwrap_or(""),
            self.collapsed,
            self.notice,
            &*self.error.borrow(),
            self.text,
            self.cursor.get(),
            self.diff_revision()
        ]))
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        if let Some(Event::Key(key)) = event {
            if key
                .modifiers
                .contains(crossterm::event::KeyModifiers::CONTROL)
                && key.code == crossterm::event::KeyCode::Char('b')
            {
                return self.handle("c-b");
            }
        }
        self.handle(key)
    }
    fn on_text_changed(&mut self, text: &str) {
        if text != self.text && self.focus == "message" && self.action_task.is_none() {
            self.text = text.into();
            self.cursor.set(text.chars().count());
            self.error.borrow_mut().clear();
        }
    }
    fn tick(&mut self, _: Instant) -> bool {
        self.poll_workers()
    }
    fn take_reset_text(&mut self) -> bool {
        std::mem::take(&mut self.reset_text)
    }
    fn is_finished(&self) -> bool {
        self.finished
    }
}

fn load(git: &dyn GitRepository, workdir: &str) -> ActionResult {
    let snapshot = git.load_snapshot(workdir)?;
    let commits = git.list_commits(&snapshot.root, 100)?;
    Ok((snapshot, commits))
}
pub async fn load_view(workdir: &str, git: Arc<dyn GitRepository>) -> ActionResult {
    let workdir = workdir.to_owned();
    tokio::task::spawn_blocking(move || load(git.as_ref(), &workdir))
        .await
        .map_err(|e| GitError(e.to_string()))?
}
async fn run_overlay(
    mut overlay: GitOverlay,
    shell: &UnboundedSender<ShellUpdate>,
) -> Result<Outcome, String> {
    let (sender, receiver) = oneshot::channel();
    overlay.response = Some(sender);
    shell
        .send(ShellUpdate::Git(Box::new(overlay)))
        .map_err(|_| "Git overlay unavailable".to_owned())?;
    receiver.await.map_err(|_| "Git overlay closed".to_owned())
}
async fn open_commit(
    shell: &UnboundedSender<ShellUpdate>,
    root: &str,
    chosen: GitCommit,
    commits: Vec<GitCommit>,
    git: Arc<dyn GitRepository>,
    diagnostics: Arc<dyn DiagnosticSink>,
    settings: Arc<dyn SettingsPort>,
) -> Result<Outcome, GitError> {
    let workdir = root.to_owned();
    let sha = chosen.sha.clone();
    let adapter = git.clone();
    let (files, diffs) =
        tokio::task::spawn_blocking(move || adapter.commit_changes(&workdir, &sha))
            .await
            .map_err(|e| GitError(e.to_string()))??;
    let mut overlay = GitOverlay::new(
        GitSnapshot {
            root: root.into(),
            branch: chosen.short_sha.clone(),
            files,
        },
        commits,
        git,
        diagnostics,
        settings,
    );
    overlay.commit = Some(chosen);
    overlay.diffs = Some(diffs);
    run_overlay(overlay, shell).await.map_err(GitError)
}
/// Run an independent Git session using the repository, UI and diagnostics
/// bound to this invocation. Never reset a commit without explicit confirmation.
pub async fn git_interactive(
    workdir: &str,
    git: Arc<dyn GitRepository>,
    shell: Option<&UnboundedSender<ShellUpdate>>,
    diagnostics: Arc<dyn DiagnosticSink>,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let (mut notice, mut error, mut reopen) = (String::new(), String::new(), None);
    let make = |snapshot, commits| {
        GitOverlay::new(
            snapshot,
            commits,
            git.clone(),
            diagnostics.clone(),
            settings.clone(),
        )
    };
    loop {
        let (snapshot, commits) = match load_view(workdir, git.clone()).await {
            Ok(v) => v,
            Err(e) => {
                let Some(shell) = shell else {
                    ui.notice(safe_terminal(&e.to_string()));
                    return Ok(());
                };
                let overlay = make(
                    GitSnapshot {
                        root: workdir.into(),
                        branch: "—".into(),
                        files: vec![],
                    },
                    vec![],
                );
                *overlay.error.borrow_mut() = e.to_string();
                if run_overlay(overlay, shell).await?.action.is_none() {
                    return Ok(());
                }
                continue;
            }
        };
        let s = settings.as_ref();
        let Some(shell) = shell else {
            let mut summary = format!(
                "Git{}{}\n",
                setting(s, "symbols.separator", " · "),
                safe_terminal(&snapshot.branch)
            );
            for file in &snapshot.files {
                summary.push_str(&format!(
                    "{} {}  {}\n",
                    safe_terminal(&file.status),
                    safe_terminal(&file.path),
                    stats_text(file.stats, None, &Palette::default())
                ));
            }
            if snapshot.files.is_empty() {
                summary.push_str(&tr(s, "git.clean"));
            }
            ui.notice(summary);
            return Ok(());
        };
        let mut overlay = make(snapshot, commits);
        overlay.notice = std::mem::take(&mut notice);
        *overlay.error.borrow_mut() = std::mem::take(&mut error);
        if let Some(index) = reopen.take() {
            overlay.mode = "commits";
            overlay.commit_index = index;
        }
        let Outcome {
            action,
            snapshot,
            commits,
        } = run_overlay(overlay, shell).await?;
        let Some(mut action) = action else {
            return Ok(());
        };
        if action.name == "show" {
            let Some(index) = commits.iter().position(|c| c.sha == action.sha) else {
                error = tr(s, "git.error.commit_missing");
                continue;
            };
            match open_commit(
                shell,
                &snapshot.root,
                commits[index].clone(),
                commits.clone(),
                git.clone(),
                diagnostics.clone(),
                settings.clone(),
            )
            .await
            {
                Ok(Outcome {
                    action: Some(follow),
                    ..
                }) if follow.name == "reset_pick" => action = follow,
                Ok(_) => {
                    reopen = Some(index);
                    continue;
                }
                Err(e) => {
                    error = e.to_string();
                    continue;
                }
            }
        }
        if action.name == "reset_pick" {
            if !commits.iter().any(|c| c.sha == action.sha) {
                error = tr(s, "git.error.commit_missing");
                continue;
            }
            let mut picker = make(snapshot.clone(), commits.clone());
            picker.reset_sha = action.sha;
            picker.mode = "reset_method";
            let Some(pick) = run_overlay(picker, shell)
                .await?
                .action
                .filter(|a| a.name == "reset")
            else {
                continue;
            };
            action = pick;
        }
        if action.name == "reset" {
            let label = commits
                .iter()
                .find(|c| c.sha == action.sha)
                .map(|c| c.short_sha.clone())
                .unwrap_or_else(|| action.sha.chars().take(8).collect());
            let mode = action.reset_mode;
            if !matches!(mode.as_str(), "hard" | "mixed") {
                continue;
            }
            if !confirm_reset(
                tr_sha(s, &format!("git.reset_confirm.{mode}"), &label),
                s,
                ui,
            )
            .await
            {
                continue;
            }
            let git = git.clone();
            let command_mode = mode.clone();
            match tokio::task::spawn_blocking(move || {
                git.reset_to_commit(&snapshot.root, &action.sha, &command_mode)
            })
            .await
            .map_err(|e| e.to_string())?
            {
                Ok(sha) => notice = tr_sha(s, &format!("git.done.reset.{mode}"), &sha),
                Err(e) => error = e.to_string(),
            }
        }
    }
}

#[cfg(test)]
mod diagnostic_render_tests {
    use super::*;

    #[test]
    fn git_diff_drops_overflow_separator_but_retains_token_styles() {
        let added = Style::default().fg(Color::Green);
        let token = Style::default().fg(Color::Blue).bold();
        let row = Row::from(vec![
            Span::styled("+ 1234 ", added),
            Span::styled("abc", token),
        ]);
        let rows = wrap_styled(row, 6);
        assert_eq!(
            rows.iter().map(ToString::to_string).collect::<Vec<_>>(),
            ["+ 1234", "abc"]
        );
        assert_eq!(rows[0].spans[0].style, added);
        assert_eq!(rows[1].spans[0].style, token);
    }

    #[test]
    fn multiline_git_error_keeps_independent_rows_and_style() {
        let style = Style::default().fg(Color::Red).bold();
        let rows = notice_rows(
            "fatal: not a repository\nStopped at the boundary.\n\x1b",
            style,
        );
        assert_eq!(
            rows.iter().map(|line| line.to_string()).collect::<Vec<_>>(),
            ["  fatal: not a repository", "Stopped at the boundary.", "␛"]
        );
        assert!(rows.iter().all(|line| line.style == style));
    }
}
