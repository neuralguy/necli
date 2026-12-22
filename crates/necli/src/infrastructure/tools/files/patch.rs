use super::permission::assess_write_paths;
use crate::{
    application::{splitlines, workspace_context::resolve_path},
    core::models::{
        agent::AgentMode,
        effects::ResourceEffect,
        permission::PermissionRequest,
        primitives::JsonMap,
        tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
    },
    infrastructure::{
        configuration::logger::logger,
        persistence::atomic::atomic_write_text,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use rustpython_parser::{
    ast::{self, Ranged},
    Parse,
};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    fs,
    sync::LazyLock,
};

type Range = (usize, usize);

struct ModuleSyntaxTree {
    statements: ast::Suite,
    line_offsets: Vec<usize>,
}
impl ModuleSyntaxTree {
    fn parse(lines: &[&str]) -> Option<Self> {
        let source = lines.join("\n");
        let statements = ast::Suite::parse(&source, "<patch context>").ok()?;
        let mut line_offsets = vec![0];
        line_offsets.extend(
            source
                .bytes()
                .enumerate()
                .filter_map(|(i, b)| (b == b'\n').then_some(i + 1)),
        );
        Some(Self {
            statements,
            line_offsets,
        })
    }
    fn line(&self, offset: usize) -> usize {
        self.line_offsets
            .partition_point(|&line| line <= offset)
            .saturating_sub(1)
    }
    fn node_range(&self, node: &ast::Stmt) -> Range {
        let r = node.range();
        let start = usize::from(r.start());
        let decorator = match node {
            ast::Stmt::FunctionDef(node) => &node.decorator_list[..],
            ast::Stmt::AsyncFunctionDef(node) => &node.decorator_list[..],
            ast::Stmt::ClassDef(node) => &node.decorator_list[..],
            _ => &[],
        }
        .iter()
        .map(|d| usize::from(d.range().start()))
        .min()
        .unwrap_or(start);
        (
            self.line(start.min(decorator)),
            self.line(usize::from(r.end()).saturating_sub(1)) + 1,
        )
    }
}
fn child_bodies(stmt: &ast::Stmt) -> Vec<&[ast::Stmt]> {
    match stmt {
        ast::Stmt::FunctionDef(n) => vec![&n.body],
        ast::Stmt::AsyncFunctionDef(n) => vec![&n.body],
        ast::Stmt::ClassDef(n) => vec![&n.body],
        ast::Stmt::If(n) => vec![&n.body, &n.orelse],
        ast::Stmt::For(n) => vec![&n.body, &n.orelse],
        ast::Stmt::AsyncFor(n) => vec![&n.body, &n.orelse],
        ast::Stmt::While(n) => vec![&n.body, &n.orelse],
        ast::Stmt::With(n) => vec![&n.body],
        ast::Stmt::AsyncWith(n) => vec![&n.body],
        ast::Stmt::Try(n) => try_bodies(&n.body, &n.orelse, &n.finalbody, &n.handlers),
        ast::Stmt::TryStar(n) => try_bodies(&n.body, &n.orelse, &n.finalbody, &n.handlers),
        ast::Stmt::Match(n) => n.cases.iter().map(|c| c.body.as_slice()).collect(),
        _ => vec![],
    }
}
fn try_bodies<'a>(
    body: &'a [ast::Stmt],
    else_body: &'a [ast::Stmt],
    finally: &'a [ast::Stmt],
    handlers: &'a [ast::ExceptHandler],
) -> Vec<&'a [ast::Stmt]> {
    let mut out = vec![body, else_body, finally];
    for handler in handlers {
        let ast::ExceptHandler::ExceptHandler(n) = handler;
        out.push(&n.body);
    }
    out
}
fn walk<'a>(body: &'a [ast::Stmt], out: &mut Vec<&'a ast::Stmt>) {
    for stmt in body {
        out.push(stmt);
        for child in child_bodies(stmt) {
            walk(child, out);
        }
    }
}
fn ast_context_range(tree: &ModuleSyntaxTree, anchor: Range) -> Option<Range> {
    let mut nodes = Vec::new();
    walk(&tree.statements, &mut nodes);
    let (mut expressions, mut controls, mut declarations) = (vec![], vec![], vec![]);
    for node in nodes {
        let range = tree.node_range(node);
        if range.0 > anchor.0 || range.1 < anchor.1 {
            continue;
        }
        match node {
            ast::Stmt::If(_)
            | ast::Stmt::For(_)
            | ast::Stmt::AsyncFor(_)
            | ast::Stmt::While(_)
            | ast::Stmt::Try(_)
            | ast::Stmt::With(_)
            | ast::Stmt::AsyncWith(_)
            | ast::Stmt::Match(_) => {
                controls.push(range);
                continue;
            }
            ast::Stmt::FunctionDef(_) | ast::Stmt::AsyncFunctionDef(_) | ast::Stmt::ClassDef(_) => {
                declarations.push(range);
                continue;
            }
            _ => {}
        }
        let value = match node {
            ast::Stmt::Assign(n) => Some(n.value.as_ref()),
            ast::Stmt::AnnAssign(n) => n.value.as_deref(),
            ast::Stmt::Expr(n) => Some(n.value.as_ref()),
            _ => None,
        };
        if (2..=20).contains(&(range.1 - range.0))
            && value.is_some_and(|v| {
                matches!(
                    v,
                    ast::Expr::Call(_)
                        | ast::Expr::Dict(_)
                        | ast::Expr::List(_)
                        | ast::Expr::Set(_)
                        | ast::Expr::Tuple(_)
                )
            })
        {
            expressions.push(range);
        }
    }
    [expressions, controls, declarations]
        .into_iter()
        .find(|r| !r.is_empty())
        .and_then(|r| r.into_iter().min_by_key(|&(s, e)| (e - s, s)))
}
fn trim_range(lines: &[&str], mut range: Range) -> Range {
    while range.0 < range.1 && lines[range.0].trim().is_empty() {
        range.0 += 1;
    }
    while range.1 > range.0 && lines[range.1 - 1].trim().is_empty() {
        range.1 -= 1;
    }
    range
}
fn docstring_ranges(tree: &ModuleSyntaxTree) -> Vec<Range> {
    let mut nodes = Vec::new();
    walk(&tree.statements, &mut nodes);
    let owners =
        std::iter::once(tree.statements.as_slice()).chain(nodes.into_iter().filter_map(|node| {
            match node {
                ast::Stmt::FunctionDef(n) => Some(n.body.as_slice()),
                ast::Stmt::AsyncFunctionDef(n) => Some(n.body.as_slice()),
                ast::Stmt::ClassDef(n) => Some(n.body.as_slice()),
                _ => None,
            }
        }));
    owners
        .filter_map(|body| {
            let first = body.first()?;
            let ast::Stmt::Expr(expr) = first else {
                return None;
            };
            let ast::Expr::Constant(value) = expr.value.as_ref() else {
                return None;
            };
            matches!(value.value, ast::Constant::Str(_)).then(|| tree.node_range(first))
        })
        .collect()
}
fn is_docstring_change(
    old: &[&str],
    new: &[&str],
    before: Range,
    after: Range,
    old_tree: Option<&ModuleSyntaxTree>,
    new_tree: Option<&ModuleSyntaxTree>,
) -> bool {
    let mut changed = false;
    for (lines, r, tree) in [(old, before, old_tree), (new, after, new_tree)] {
        let (start, end) = trim_range(lines, r);
        if start == end {
            continue;
        }
        changed = true;
        if tree.is_none_or(|tree| {
            !docstring_ranges(tree)
                .iter()
                .any(|&(a, b)| a <= start && b >= end)
        }) {
            return false;
        }
    }
    changed
}
fn is_complete_declaration_change(
    lines: &[&str],
    range: Range,
    tree: Option<&ModuleSyntaxTree>,
) -> bool {
    let Some(tree) = tree else {
        return false;
    };
    let (start, end) = trim_range(lines, range);
    let mut nodes = Vec::new();
    walk(&tree.statements, &mut nodes);
    std::iter::once(tree.statements.as_slice())
        .chain(nodes.into_iter().filter_map(|n| match n {
            ast::Stmt::ClassDef(n) => Some(n.body.as_slice()),
            _ => None,
        }))
        .any(|body| {
            let covered = body
                .iter()
                .map(|n| tree.node_range(n))
                .filter(|&(a, b)| a >= start && b <= end)
                .flat_map(|(a, b)| a..b)
                .collect::<HashSet<_>>();
            !covered.is_empty()
                && (start..end)
                    .filter(|&i| !lines[i].trim().is_empty())
                    .all(|i| covered.contains(&i))
        })
}

fn brace_ranges(lines: &[&str]) -> Vec<Range> {
    let (mut ranges, mut stack, mut interpolation) = (vec![], Vec::<(usize, bool)>::new(), vec![]);
    let (mut quote, mut escaped, mut block) = (None, false, false);
    for (line_no, line) in lines.iter().enumerate() {
        let mut chars = line.chars().peekable();
        while let Some(c) = chars.next() {
            if block {
                if c == '*' && chars.peek() == Some(&'/') {
                    chars.next();
                    block = false;
                }
                continue;
            }
            if let Some(q) = quote {
                if escaped {
                    escaped = false;
                } else if c == '\\' {
                    escaped = true;
                } else if q == '`' && c == '$' && chars.peek() == Some(&'{') {
                    chars.next();
                    stack.push((line_no, false));
                    interpolation.push(stack.len());
                    quote = None;
                } else if c == q {
                    quote = None;
                }
                continue;
            }
            if c == '/' {
                if chars.peek() == Some(&'*') {
                    chars.next();
                    block = true;
                    continue;
                }
                if chars.peek() == Some(&'/') {
                    break;
                }
            }
            match c {
                '\'' | '"' | '`' => quote = Some(c),
                '{' => stack.push((line_no, true)),
                '}' => {
                    if let Some((start, include)) = stack.pop() {
                        if include {
                            ranges.push((start, line_no + 1));
                        }
                        if interpolation.last().is_some_and(|&n| stack.len() < n) {
                            interpolation.pop();
                            quote = Some('`');
                        }
                    }
                }
                _ => {}
            }
        }
        if quote != Some('`') {
            quote = None;
            escaped = false;
        }
    }
    ranges
}
fn starts(s: &str, prefixes: &[&str]) -> bool {
    prefixes.iter().any(|p| s.starts_with(p))
}
fn complete_top_level_code_change(lines: &[&str], change: Range) -> bool {
    let (start, end) = trim_range(lines, change);
    let lines = &lines[start..end];
    let Some(&first) = lines.first() else {
        return false;
    };
    if first != first.trim_start() {
        return false;
    }
    if let Some(brace) = brace_ranges(lines)
        .into_iter()
        .filter(|&(_, end)| end == lines.len())
        .map(|r| r.0)
        .min()
    {
        let header = lines[..=brace]
            .iter()
            .map(|s| s.trim())
            .collect::<Vec<_>>()
            .join(" ");
        if starts(
            &header,
            &[
                "catch ",
                "do ",
                "else ",
                "for ",
                "if ",
                "lock ",
                "match ",
                "switch ",
                "synchronized ",
                "try ",
                "while ",
                "with ",
            ],
        ) || lines[..brace].iter().any(|s| s.trim_end().ends_with(';'))
        {
            return false;
        }
        if starts(
            &header,
            &[
                "abstract ",
                "annotation ",
                "async ",
                "class ",
                "data ",
                "enum ",
                "export ",
                "extern ",
                "final ",
                "fn ",
                "fun ",
                "impl ",
                "interface ",
                "internal ",
                "macro_rules! ",
                "mod ",
                "namespace ",
                "object ",
                "open ",
                "private ",
                "protected ",
                "pub ",
                "public ",
                "record ",
                "sealed ",
                "static ",
                "struct ",
                "template ",
                "trait ",
                "union ",
                "unsafe ",
            ],
        ) {
            return true;
        }
        return header.contains('(') && !header.trim_end().ends_with("=> {");
    }
    lines.len() == 1
        && (starts(
            first,
            &[
                "const ",
                "extern ",
                "final ",
                "import ",
                "let ",
                "package ",
                "static ",
                "type ",
                "typealias ",
                "use ",
                "val ",
                "var ",
            ],
        ) || first.contains('=') && first.trim_end().ends_with(';'))
}
fn comment_only_change(
    old: &[&str],
    new: &[&str],
    before: Range,
    after: Range,
    suffix: &str,
) -> bool {
    let line_markers: &[&str] = match suffix {
        ".bash" | ".ex" | ".exs" | ".fish" | ".pl" | ".ps1" | ".py" | ".r" | ".rb" | ".sh" => {
            &["#"]
        }
        ".c" | ".cc" | ".cjs" | ".cpp" | ".cs" | ".cxx" | ".dart" | ".fs" | ".fsx" | ".go"
        | ".groovy" | ".h" | ".hpp" | ".java" | ".js" | ".jsx" | ".kt" | ".kts" | ".mjs"
        | ".php" | ".rs" | ".scala" | ".sol" | ".swift" | ".ts" | ".tsx" | ".zig" => &["//"],
        ".hs" | ".lua" | ".sql" => &["--"],
        ".asm" | ".clj" | ".cljs" => &[";"],
        ".erl" | ".hrl" => &["%"],
        _ => &[],
    };
    let block = matches!(
        suffix,
        ".c" | ".cc"
            | ".cjs"
            | ".cpp"
            | ".cs"
            | ".cxx"
            | ".dart"
            | ".fs"
            | ".fsx"
            | ".go"
            | ".groovy"
            | ".h"
            | ".hpp"
            | ".java"
            | ".js"
            | ".jsx"
            | ".kt"
            | ".kts"
            | ".mjs"
            | ".php"
            | ".rs"
            | ".scala"
            | ".sol"
            | ".sql"
            | ".swift"
            | ".ts"
            | ".tsx"
    );
    if line_markers.is_empty() && !block {
        return false;
    }
    let check = |lines: &[&str], (start, end): Range| {
        if start == end {
            return true;
        }
        let mut in_block = false;
        for (i, s) in lines[..end].iter().enumerate() {
            let s = s.trim();
            if s.is_empty() {
                continue;
            }
            if in_block {
                if let Some((_, tail)) = s.split_once("*/") {
                    in_block = false;
                    if i >= start && !tail.trim().is_empty() {
                        return false;
                    }
                }
                continue;
            }
            if block {
                if let Some(post) = s.strip_prefix("/*") {
                    if let Some((_, tail)) = post.split_once("*/") {
                        if i >= start && !tail.trim().is_empty() {
                            return false;
                        }
                    } else {
                        in_block = true;
                    }
                    continue;
                }
            }
            if i >= start && !starts(s, line_markers) {
                return false;
            }
        }
        true
    };
    check(old, before) && check(new, after)
}
fn indent_ranges(lines: &[&str]) -> Vec<Range> {
    let indent = |s: &str| s.chars().take_while(|c| c.is_whitespace()).count();
    let mut out = Vec::new();
    for (start, line) in lines
        .iter()
        .enumerate()
        .filter(|(_, l)| l.trim_end().ends_with(':'))
    {
        let level = indent(line);
        let mut end = start + 1;
        for (i, line) in lines.iter().enumerate().skip(end) {
            if line.trim().is_empty() || indent(line) > level {
                end = i + 1;
            } else {
                break;
            }
        }
        if end > start + 1 {
            while end > start + 1 && lines[end - 1].trim().is_empty() {
                end -= 1;
            }
            out.push((start, end));
        }
    }
    out
}
fn paragraph_ranges(lines: &[&str]) -> Vec<Range> {
    let mut ranges = vec![];
    let mut start = 0;
    while start < lines.len() {
        while start < lines.len() && lines[start].trim().is_empty() {
            start += 1;
        }
        let mut end = start;
        while end < lines.len() && !lines[end].trim().is_empty() {
            end += 1;
        }
        if end > start {
            ranges.push((start, end));
        }
        start = end + 1;
    }
    ranges
}
fn context_bounds(
    lines: &[&str],
    change: Range,
    suffix: &str,
    budget: usize,
    tree: Option<&ModuleSyntaxTree>,
) -> Range {
    if lines.is_empty() {
        return (0, 0);
    }
    let anchor_start = change.0.min(lines.len() - 1);
    let anchor_end = (anchor_start + 1).max(change.1.min(lines.len()));
    let limit = anchor_end - anchor_start + budget;
    let structural = if suffix == ".py" {
        if let Some(tree) = tree {
            if let Some(r) =
                ast_context_range(tree, (anchor_start, anchor_end)).filter(|&(a, b)| b - a <= limit)
            {
                return r;
            }
            vec![]
        } else {
            vec![indent_ranges(lines)]
        }
    } else {
        vec![brace_ranges(lines), indent_ranges(lines)]
    };
    let fits = |(a, b): &Range| *a <= anchor_start && *b >= anchor_end && b - a <= limit;
    for ranges in structural {
        if let Some(range) = ranges
            .into_iter()
            .filter(fits)
            .min_by_key(|&(a, b)| (b - a, a))
        {
            return range;
        }
    }
    if let Some(range) = paragraph_ranges(lines)
        .into_iter()
        .filter(fits)
        .max_by_key(|&(a, b)| (b - a, std::cmp::Reverse(a)))
    {
        return range;
    }
    (
        anchor_start.saturating_sub(budget / 2),
        lines.len().min(anchor_end + budget - budget / 2),
    )
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Tag {
    Equal,
    Replace,
    Insert,
    Delete,
}
#[derive(Clone, Copy, Debug)]
struct Opcode {
    tag: Tag,
    old: Range,
    new: Range,
}

// If one side consists entirely of identical lines, the longest common
// block is the earliest longest run on the other side. This preserves
// SequenceMatcher's tie-breaks (important for repeated-line edits).
fn uniform_match(uniform: &[&str], other: &[&str]) -> Option<(usize, usize)> {
    let (&line, rest) = uniform.split_first()?;
    if !rest.iter().all(|&s| s == line) {
        return None;
    }
    let (mut start, mut best, mut run) = (0, 0, 0);
    for (i, &s) in other.iter().enumerate() {
        if s != line {
            run = 0;
            continue;
        }
        run += 1;
        if run > best {
            start = i + 1 - run;
            best = run;
            if best == uniform.len() {
                break;
            }
        }
    }
    Some((start, best))
}

fn sequence_opcodes(old: &[&str], new: &[&str]) -> Vec<Opcode> {
    let prefix = old.iter().zip(new).take_while(|(a, b)| a == b).count();
    let suffix = old[prefix..]
        .iter()
        .rev()
        .zip(new[prefix..].iter().rev())
        .take_while(|(a, b)| a == b)
        .count();
    let a = old.len() - suffix;
    let b = new.len() - suffix;
    if prefix == old.len().min(new.len())
        || (a == prefix + 1
            && b == prefix + 1
            && !new.contains(&old[prefix])
            && !old.contains(&new[prefix]))
    {
        let mut result = Vec::with_capacity(3);
        if prefix > 0 {
            result.push(Opcode {
                tag: Tag::Equal,
                old: (0, prefix),
                new: (0, prefix),
            });
        }
        if prefix < a || prefix < b {
            let tag = if prefix == a {
                Tag::Insert
            } else if prefix == b {
                Tag::Delete
            } else {
                Tag::Replace
            };
            result.push(Opcode {
                tag,
                old: (prefix, a),
                new: (prefix, b),
            });
        }
        if suffix > 0 {
            result.push(Opcode {
                tag: Tag::Equal,
                old: (a, old.len()),
                new: (b, new.len()),
            });
        }
        return result;
    }
    let mut positions = HashMap::<&str, Vec<usize>>::new();
    for (j, &line) in new.iter().enumerate() {
        positions.entry(line).or_default().push(j);
    }
    let mut queue = vec![(0, old.len(), 0, new.len())];
    let mut matching = Vec::new();
    // Each cell is (row number, diagonal length). Descending columns
    // preserve the previous row in place, avoiding two HashMaps per row.
    let mut diagonal = vec![(0usize, 0usize); new.len() + 1];
    let mut row = 0;
    while let Some((a_start, a_end, b_start, b_end)) = queue.pop() {
        let a_slice = &old[a_start..a_end];
        let b_slice = &new[b_start..b_end];
        let (mut best_i, mut best_j, mut best_size) = (a_start, b_start, 0);
        if let Some((offset, size)) = uniform_match(a_slice, b_slice) {
            best_j += offset;
            best_size = size;
        } else if let Some((offset, size)) = uniform_match(b_slice, a_slice) {
            best_i += offset;
            best_size = size;
        } else {
            // Leave a gap between subproblems to invalidate previous cells.
            row += 1;
            for (i, line) in old.iter().enumerate().take(a_end).skip(a_start) {
                row += 1;
                let Some(columns) = positions.get(line) else {
                    continue;
                };
                let begin = columns.partition_point(|&j| j < b_start);
                let end = columns.partition_point(|&j| j < b_end);
                let (mut row_j, mut row_size) = (0, 0);
                for &j in columns[begin..end].iter().rev() {
                    let (stamp, previous) = diagonal[j];
                    let size = if stamp == row - 1 { previous + 1 } else { 1 };
                    diagonal[j + 1] = (row, size);
                    // Ascending i, descending j: keep the earliest j on
                    // ties within this row, never replace an earlier row.
                    if size >= row_size {
                        row_j = j;
                        row_size = size;
                    }
                }
                if row_size > best_size {
                    best_i = i + 1 - row_size;
                    best_j = row_j + 1 - row_size;
                    best_size = row_size;
                    if best_size == a_slice.len().min(b_slice.len()) {
                        break;
                    }
                }
            }
        }
        if best_size > 0 {
            matching.push((best_i, best_j, best_size));
            if a_start < best_i && b_start < best_j {
                queue.push((a_start, best_i, b_start, best_j));
            }
            if best_i + best_size < a_end && best_j + best_size < b_end {
                queue.push((best_i + best_size, a_end, best_j + best_size, b_end));
            }
        }
    }
    matching.sort_unstable();
    let mut collapsed: Vec<(usize, usize, usize)> = vec![];
    for (i, j, size) in matching {
        if let Some((a, b, n)) = collapsed.last_mut() {
            if *a + *n == i && *b + *n == j {
                *n += size;
                continue;
            }
        }
        collapsed.push((i, j, size));
    }
    collapsed.push((old.len(), new.len(), 0));
    let mut result = Vec::new();
    let (mut i, mut j) = (0, 0);
    for (next_i, next_j, size) in collapsed {
        let tag = match (i < next_i, j < next_j) {
            (true, true) => Some(Tag::Replace),
            (true, false) => Some(Tag::Delete),
            (false, true) => Some(Tag::Insert),
            (false, false) => None,
        };
        if let Some(tag) = tag {
            result.push(Opcode {
                tag,
                old: (i, next_i),
                new: (j, next_j),
            });
        }
        i = next_i + size;
        j = next_j + size;
        if size != 0 {
            result.push(Opcode {
                tag: Tag::Equal,
                old: (next_i, i),
                new: (next_j, j),
            });
        }
    }
    result
}
fn context_lines<'a>(
    old: &[&'a str],
    new: &[&str],
    opcodes: &[Opcode],
    i: usize,
    suffix: &str,
    trees: (Option<&ModuleSyntaxTree>, Option<&ModuleSyntaxTree>),
) -> (Vec<&'a str>, Vec<&'a str>) {
    let before = opcodes[i].old;
    let after = opcodes[i].new;
    let budget = (before.1 - before.0).max(after.1 - after.0).clamp(6, 12);
    let old_range = context_bounds(old, before, suffix, budget, trees.0);
    let new_range = context_bounds(new, after, suffix, budget, trees.1);
    let available_before = before
        .0
        .saturating_sub(old_range.0)
        .max(after.0.saturating_sub(new_range.0));
    let available_after = old_range
        .1
        .saturating_sub(before.1)
        .max(new_range.1.saturating_sub(after.1));
    let (mut before_count, mut after_count) = (available_before, available_after);
    if before_count + after_count > budget {
        before_count = available_before.min(budget / 2);
        after_count = available_after.min(budget - before_count);
        before_count = available_before.min(budget - after_count);
    }
    let before_lines = i
        .checked_sub(1)
        .and_then(|i| opcodes.get(i))
        .filter(|p| p.tag == Tag::Equal)
        .map_or_else(Vec::new, |p| {
            old[p.old.0.max(before.0.saturating_sub(before_count))..before.0].to_vec()
        });
    let after_lines = opcodes
        .get(i + 1)
        .filter(|p| p.tag == Tag::Equal)
        .map_or_else(Vec::new, |p| {
            old[before.1..p.old.1.min(before.1 + after_count)].to_vec()
        });
    (before_lines, after_lines)
}

fn code_suffix(s: &str) -> bool {
    matches!(
        s,
        ".asm"
            | ".bash"
            | ".c"
            | ".cc"
            | ".cjs"
            | ".clj"
            | ".cljs"
            | ".cpp"
            | ".cs"
            | ".cxx"
            | ".dart"
            | ".erl"
            | ".ex"
            | ".exs"
            | ".fish"
            | ".fs"
            | ".fsx"
            | ".go"
            | ".groovy"
            | ".h"
            | ".hpp"
            | ".hrl"
            | ".hs"
            | ".java"
            | ".js"
            | ".jsx"
            | ".kt"
            | ".kts"
            | ".lua"
            | ".mjs"
            | ".ml"
            | ".mli"
            | ".nim"
            | ".php"
            | ".pl"
            | ".ps1"
            | ".py"
            | ".r"
            | ".rb"
            | ".rs"
            | ".s"
            | ".scala"
            | ".sh"
            | ".sol"
            | ".sql"
            | ".swift"
            | ".ts"
            | ".tsx"
            | ".v"
            | ".zig"
    )
}
fn diff_counts(opcodes: &[Opcode]) -> (usize, usize, usize) {
    let (mut changed, mut added, mut removed) = (0, 0, 0);
    for &op in opcodes {
        let ((i1, i2), (j1, j2)) = (op.old, op.new);
        match op.tag {
            Tag::Equal => continue,
            Tag::Replace => changed += (i2 - i1).max(j2 - j1),
            Tag::Insert => added += j2 - j1,
            Tag::Delete => removed += i2 - i1,
        }
    }
    (changed, added, removed)
}

pub fn build_patch_changes(
    original: &str,
    modified: &str,
    suffix: &str,
) -> (Vec<JsonMap>, usize, usize, usize) {
    let old = splitlines(original);
    let new = splitlines(modified);
    let opcodes = sequence_opcodes(&old, &new);
    let (changed, added, removed) = diff_counts(&opcodes);
    if changed == 0 && added == 0 && removed == 0 {
        return (vec![], 0, 0, 0);
    }
    let syntax_trees = std::cell::OnceCell::new();
    let mut changes = vec![];
    for (i, &op) in opcodes.iter().enumerate() {
        if op.tag == Tag::Equal {
            continue;
        }
        let ((i1, i2), (j1, j2)) = (op.old, op.new);
        let comment = comment_only_change(&old, &new, op.old, op.new, suffix);
        let trees = if suffix == ".py" && !comment {
            let pair = syntax_trees
                .get_or_init(|| (ModuleSyntaxTree::parse(&old), ModuleSyntaxTree::parse(&new)));
            (pair.0.as_ref(), pair.1.as_ref())
        } else {
            (None, None)
        };
        let declaration = if op.tag == Tag::Insert {
            (&new[..], op.new)
        } else {
            (&old[..], op.old)
        };
        let no_context = comment
            || suffix == ".py" && is_docstring_change(&old, &new, op.old, op.new, trees.0, trees.1)
            || !code_suffix(suffix)
            || suffix == ".py"
                && [(&old[..], op.old, trees.0), (&new[..], op.new, trees.1)]
                    .iter()
                    .filter(|(_, r, _)| r.0 < r.1)
                    .all(|(lines, r, tree)| is_complete_declaration_change(lines, *r, *tree))
            || suffix != ".py"
                && matches!(op.tag, Tag::Delete | Tag::Insert)
                && complete_top_level_code_change(declaration.0, declaration.1);
        let (before_lines, after_lines) = if no_context {
            (vec![], vec![])
        } else {
            context_lines(&old, &new, &opcodes, i, suffix, trees)
        };
        let old_before = i1 - before_lines.len();
        let new_before = j1 - before_lines.len();
        let Value::Object(mut change) = json!({"old_start":i1+1,"new_start":j1+1,"old_lines":&old[i1..i2],"new_lines":&new[j1..j2],
            "before_start":old_before+1,"before_new_start":new_before+1,"before_lines":before_lines,
            "after_old_start":i2+1,"after_new_start":j2+1,"after_lines":after_lines})
        else {
            unreachable!("patch metadata must be an object")
        };
        if matches!(suffix, ".html" | ".htm" | ".svelte" | ".vue") {
            for (name, lines, pre, post) in [
                ("old", &old[..], old_before, i2 + after_lines.len()),
                ("new", &new[..], new_before, j2 + after_lines.len()),
            ] {
                change.insert(
                    format!("{name}_prefix"),
                    lines[..pre]
                        .iter()
                        .map(|s| format!("{s}\n"))
                        .collect::<String>()
                        .into(),
                );
                change.insert(
                    format!("{name}_suffix"),
                    lines[post..]
                        .iter()
                        .map(|s| format!("\n{s}"))
                        .collect::<String>()
                        .into(),
                );
            }
        }
        changes.push(change);
    }
    (changes, changed, added, removed)
}

pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    let path = call.args.get("path").and_then(Value::as_str).unwrap_or("");
    PermissionRequest {
        risk: assess_write_paths(&[path], &["Modifies file content"]),
        operation: "patch_file".into(),
        resources: vec![path.into()],
        parameters: call.args.clone(),
        ..Default::default()
    }
}

pub fn patch_file(call: &ToolCall) -> Result<ToolResult, String> {
    let path_str = call
        .args
        .get("path")
        .and_then(Value::as_str)
        .ok_or("path must be a string")?;
    let path = resolve_path(path_str, None).map_err(|e| e.to_string())?;
    let result = |status: &str, exit_code, output: String| ToolResult {
        name: "patch_file".into(),
        status: status.into(),
        output,
        exit_code,
        command: call.command.clone(),
        ..Default::default()
    };
    if !path.exists() {
        let mut missing = result("error", 1, format!("File not found: {}", path.display()));
        missing.model_output = Some("File not found".into());
        return Ok(missing);
    }
    let original = match fs::read_to_string(&path) {
        Ok(text) => text,
        Err(e) if e.kind() == std::io::ErrorKind::InvalidData => {
            let reason = "File contains bytes that are not valid UTF-8 and cannot be patched";
            let mut invalid = result("error", 1, format!("{reason}: {}", path.display()));
            invalid.model_output = Some(reason.into());
            return Ok(invalid);
        }
        Err(e) => return Ok(result("error", 1, format!("Read error: {e}"))),
    };
    let crlf = original.contains("\r\n")
        && original.matches("\r\n").count() == original.matches('\n').count();
    let base = if crlf {
        original.replace("\r\n", "\n")
    } else {
        original
    };
    let mut modified = std::borrow::Cow::Borrowed(base.as_str());
    let mut single_counts = None;
    let (mut outcomes, mut patches, mut line_starts, mut failed_count) =
        (vec![], vec![], vec![], 0);
    let suffix = path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| format!(".{}", s.to_lowercase()))
        .unwrap_or_default();
    for (i, patch) in call
        .args
        .get("patches")
        .and_then(Value::as_array)
        .ok_or("patches must be an array")?
        .iter()
        .enumerate()
    {
        let find = patch
            .get("find")
            .and_then(Value::as_str)
            .ok_or("find must be a string")?
            .replace("\r\n", "\n");
        let replace = patch
            .get("replace")
            .and_then(Value::as_str)
            .ok_or("replace must be a string")?
            .replace("\r\n", "\n");
        let mut matches = modified.match_indices(&find);
        let first = matches.next();
        let count = usize::from(first.is_some()) + matches.count();
        if count != 1 {
            failed_count += 1;
            let info = if count == 0 {
                "FIND not found in file".into()
            } else {
                format!("FIND matched {count} locations in file")
            };
            outcomes.push(format!("  patch {i} - error: {info}"));
            patches.push(
                json!({"patch_index":i,"failed":true})
                    .as_object()
                    .unwrap()
                    .clone(),
            );
            continue;
        }
        let location = first.unwrap().0;
        line_starts.push(
            (modified.as_bytes()[..location]
                .iter()
                .filter(|&&b| b == b'\n')
                .count()
                + 1) as i64,
        );
        let mut next = String::with_capacity(modified.len() - find.len() + replace.len());
        next.push_str(&modified[..location]);
        next.push_str(&replace);
        next.push_str(&modified[location + find.len()..]);
        let (changes, changed, added, removed) = build_patch_changes(&modified, &next, &suffix);
        single_counts = (line_starts.len() == 1).then_some((changed, added, removed));
        modified = std::borrow::Cow::Owned(next);
        patches.extend(changes.into_iter().map(|mut change| {
            change.insert("patch_index".into(), i.into());
            change
        }));
        outcomes.push(format!("  patch {i} - success"));
    }
    let data = |changed, added, removed| {
        json!({"path":path_str,"changed_lines":changed,"added_lines":added,"removed_lines":removed})
            .as_object()
            .unwrap()
            .clone()
    };
    let edit = |mut r: ToolResult, counts: JsonMap| {
        r.result_kind = "file_change".into();
        r.data = counts;
        r
    };
    const RETRY: &str =
        "Patch failed — re-read the affected lines and retry only the failed patches";
    if modified == base {
        if failed_count != 0 {
            outcomes.push(RETRY.into());
            let details = outcomes.join("\n");
            let mut r = edit(
                result("error", 1, format!("✗ {path_str} not modified\n{details}")),
                data(0, 0, 0),
            );
            r.model_output = Some(format!("Not modified\n{details}"));
            r.patch_changes = Some(patches);
            return Ok(r);
        }
        let mut r = edit(
            result("ok", 0, format!("No changes in {path_str}")),
            data(0, 0, 0),
        );
        r.model_output = Some("No changes".into());
        return Ok(r);
    }
    let final_text = if crlf {
        std::borrow::Cow::Owned(modified.replace('\n', "\r\n"))
    } else {
        std::borrow::Cow::Borrowed(modified.as_ref())
    };
    if let Err(e) = atomic_write_text(&path, &final_text) {
        logger.warning(&format!("patch_file write failed for {path_str}: {e}"));
        return Ok(edit(
            result("error", 1, format!("Write error: {e}")),
            data(0, 0, 0),
        ));
    }
    let (changed, added, removed) = single_counts.unwrap_or_else(|| {
        // The intermediate patches already contain presentation data.
        // Recompute only net counts, not another AST and set of JSON hunks.
        diff_counts(&sequence_opcodes(
            &splitlines(&base),
            &splitlines(&modified),
        ))
    });
    logger.info(&format!(
        "patch_file: {path_str} (+{added} -{removed} ~{changed}, sections={})",
        outcomes.len()
    ));
    if failed_count != 0 {
        outcomes.push(RETRY.into());
    }
    let details = outcomes.join("\n");
    let mut r = edit(
        result(
            if failed_count == 0 { "ok" } else { "error" },
            i64::from(failed_count != 0),
            format!("✓ {path_str} updated\n{details}"),
        ),
        data(changed, added, removed),
    );
    r.model_output = Some(if failed_count == 0 {
        "Updated".into()
    } else {
        format!("Updated\n{details}")
    });
    if !line_starts.is_empty() {
        r.line_starts = Some(line_starts);
    }
    if !patches.is_empty() {
        r.patch_changes = Some(patches);
    }
    r.effects = vec![ResourceEffect {
        kind: "modify".into(),
        resource: path_str.into(),
        start: None,
        end: None,
        metadata: json!({"resource_type":"filesystem"})
            .as_object()
            .unwrap()
            .clone(),
    }];
    super::terminal_file::note_completed_file(call, &r, &path);
    Ok(r)
}

pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    RegisteredTool::new(ToolDescriptor{
    name:"patch_file".into(),
    description:"Apply targeted file edits in order. Each patch changes one contiguous region. Use only enough surrounding context to make find an exact, unique match. Separate regions divided by unchanged lines, but keep a single replacement in one patch. Line endings are normalized. Failed patches do not prevent matching patches from being written".into(),
    input_schema:json!({"type":"object","properties":{
        "path":{"type":"string"},
        "patches":{"type":"array","minItems":1,"items":{"type":"object","properties":{"find":{"type":"string","minLength":1},"replace":{"type":"string"}},
            "required":["find","replace"],"additionalProperties":false}}
        },"required":["path","patches"],"additionalProperties":false}).as_object().unwrap().clone(),
    policy:ToolPolicy{allowed_modes:[AgentMode::Agent,AgentMode::Swarm].into_iter().collect(),scheduling:"serial".into(),stream_phase:"inline".into(),
        allowed_roles:["implement".into(),"merge".into()].into_iter().collect(),streamed_write_capable:true,..Default::default()},
    category:"files".into(),result_kind:"file_change".into(),nonblank_arguments:vec!["path".into()],..Default::default()
},ToolHandler::sync(patch_file),assess_permission)
});

#[cfg(test)]
mod matching_tests {
    use super::*;

    #[test]
    fn earliest_run_wins_on_repeated_line_ties_in_both_directions() {
        let uniform = ["r"; 4];
        let split = ["r", "r", "x", "r", "r"];
        for (a, b) in [(&uniform[..], &split[..]), (&split[..], &uniform[..])] {
            let ops = sequence_opcodes(a, b);
            assert_eq!(ops.len(), 3);
            assert_eq!(ops[0].tag, Tag::Equal);
            assert_eq!((ops[0].old, ops[0].new), ((0, 2), (0, 2)));
            assert_eq!(ops[2].tag, Tag::Equal);
            assert_eq!(ops[2].old, (a.len() - 2, a.len()));
            assert_eq!(ops[2].new, (b.len() - 2, b.len()));
        }
    }

    #[test]
    fn multi_patch_reports_net_counts_and_preserves_crlf() {
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("sample.py");
        fs::write(&path, "# a\r\nx = 1\r\n").unwrap();
        let call = ToolCall {
            tool_name: "patch_file".into(),
            args: json!({"path":path, "patches":[
                {"find":"# a","replace":"# b"},
                {"find":"x = 1","replace":"x = 2"},
                {"find":"# b","replace":"# a"}
            ]})
            .as_object()
            .unwrap()
            .clone(),
            ..Default::default()
        };
        let result = patch_file(&call).unwrap();
        assert_eq!(result.status, "ok");
        assert_eq!(result.data["changed_lines"], 1);
        assert_eq!(result.data["added_lines"], 0);
        assert_eq!(result.data["removed_lines"], 0);
        assert_eq!(result.patch_changes.unwrap().len(), 3);
        assert_eq!(fs::read_to_string(path).unwrap(), "# a\r\nx = 2\r\n");
    }
}
