//! Text-coordinate edits with the same matching/tie-breaking rules as the
//! original SequenceMatcher(autojunk=False). Everything outside changed XML
//! token spans, including pictures and tracked changes, is copied verbatim.
use super::{
    parse::token_text,
    xml_utils::{escape_xml_text, root, XNode},
};
use std::{
    collections::{BTreeSet, HashMap},
    ops::Range,
};
pub fn para_slices(xml: &str) -> Vec<Range<usize>> {
    fn walk(n: &XNode, out: &mut Vec<Range<usize>>) {
        match n.name.as_str() {
            "w:tbl" | "w:txbxContent" | "mc:Fallback" => {}
            "w:p" => out.push(n.start..n.end),
            _ => {
                for c in n.tags() {
                    walk(c, out)
                }
            }
        }
    }
    let mut out = vec![];
    if let Ok(n) = root(xml) {
        walk(&n, &mut out)
    } else if let Ok(n) = root(&format!("<entry>{xml}</entry>")) {
        walk(&n, &mut out);
        for r in &mut out {
            r.start -= 7;
            r.end -= 7
        }
    }
    out
}
struct Token {
    range: Range<usize>,
    text: String,
    tag: &'static str,
}
fn visible_tokens(xml: &str) -> Vec<Token> {
    fn walk(n: &XNode, in_run: bool, out: &mut Vec<Token>) {
        if matches!(n.name.as_str(), "w:txbxContent" | "mc:Fallback" | "w:rt") {
            return;
        }
        if in_run && (n.end == n.open_end || matches!(n.name.as_str(), "w:t" | "w:delText")) {
            if let Some(text) = token_text(n) {
                out.push(Token {
                    range: n.start..n.end,
                    text,
                    tag: if n.name == "w:delText" {
                        "w:delText"
                    } else {
                        "w:t"
                    },
                });
                return;
            }
        }
        for c in n.tags() {
            walk(c, in_run || n.name == "w:r", out)
        }
    }
    let mut out = vec![];
    if let Ok(n) = root(xml) {
        walk(&n, false, &mut out)
    }
    out
}
pub fn decoded(xml: &str) -> String {
    visible_tokens(xml).into_iter().map(|t| t.text).collect()
}
pub(super) fn text_xml(text: &str, tag: &str) -> Result<String, String> {
    let mut out = String::new();
    let mut start = 0;
    for (i, c) in text
        .char_indices()
        .chain(std::iter::once((text.len(), '\0')))
    {
        if i < text.len() && !matches!(c, '\t' | '\n' | '\u{c}') {
            continue;
        }
        if i > start {
            out.push_str(&format!(
                "<{tag} xml:space=\"preserve\">{}</{tag}>",
                escape_xml_text(&text[start..i])?
            ))
        }
        out.push_str(match c {
            '\t' => "<w:tab/>",
            '\n' => "<w:br/>",
            '\u{c}' => "<w:br w:type=\"page\"/>",
            _ => "",
        });
        start = i + 1;
    }
    Ok(out)
}
fn changes(a: &[char], b: &[char]) -> Vec<(Range<usize>, Range<usize>)> {
    let prefix = a.iter().zip(b).take_while(|(l, r)| l == r).count();
    let suffix = a[prefix..]
        .iter()
        .rev()
        .zip(b[prefix..].iter().rev())
        .take_while(|(l, r)| l == r)
        .count();
    let end_a = a.len() - suffix;
    let end_b = b.len() - suffix;
    if prefix == end_a || prefix == end_b {
        return vec![(prefix..end_a, prefix..end_b)];
    }
    let mut budget = 1_000_000usize;
    let mut positions = HashMap::<char, Vec<usize>>::new();
    for (j, c) in b.iter().enumerate().take(end_b).skip(prefix) {
        positions.entry(*c).or_default().push(j)
    }
    let mut todo = vec![(prefix, end_a, prefix, end_b)];
    let mut blocks = vec![];
    while let Some((lo, hi, start, end)) = todo.pop() {
        let mut best = (lo, start, 0);
        let mut prev = HashMap::<usize, usize>::new();
        for (i, c) in a.iter().enumerate().take(hi).skip(lo) {
            let mut cur = HashMap::new();
            if let Some(matches) = positions.get(c) {
                for &j in &matches[matches.partition_point(|j| *j < start)..] {
                    if j >= end {
                        break;
                    }
                    if budget == 0 {
                        return vec![(prefix..end_a, prefix..end_b)];
                    }
                    budget -= 1;
                    let len = prev.get(&j).copied().unwrap_or_default() + 1;
                    cur.insert(j + 1, len);
                    if len > best.2 {
                        best = (i + 1 - len, j + 1 - len, len)
                    }
                }
            }
            prev = cur
        }
        let (i, j, len) = best;
        if len == 0 {
            continue;
        }
        blocks.push(best);
        if i > lo && j > start {
            todo.push((lo, i, start, j))
        }
        if i + len < hi && j + len < end {
            todo.push((i + len, hi, j + len, end))
        }
    }
    blocks.sort_unstable();
    blocks.push((end_a, end_b, 0));
    let (mut old, mut new, mut ops) = (prefix, prefix, vec![]);
    for (i, j, len) in blocks {
        if old != i || new != j {
            ops.push((old..i, new..j))
        }
        old = i + len;
        new = j + len
    }
    ops
}
fn patch_one(xml: &str, text: &str, skip: bool) -> Option<String> {
    let tokens = visible_tokens(xml);
    let raw = tokens.iter().map(|t| t.text.as_str()).collect::<String>();
    let target = if skip && raw.starts_with(' ') {
        format!(" {text}")
    } else {
        text.to_owned()
    };
    if raw == target {
        return Some(xml.into());
    }
    if tokens.is_empty() {
        let insert = format!("<w:r>{}</w:r>", text_xml(&target, "w:t").ok()?);
        if xml.starts_with("<w:p") && xml.ends_with("/>") {
            return Some(format!("{}>{insert}</w:p>", &xml[..xml.len() - 2]));
        }
        let end = xml.rfind("</w:p>")?;
        return Some(format!("{}{insert}{}", &xml[..end], &xml[end..]));
    }
    let mut values = tokens
        .iter()
        .map(|t| t.text.chars().collect::<Vec<_>>())
        .collect::<Vec<_>>();
    let mut at = 0;
    let bounds = values
        .iter()
        .map(|v| {
            let start = at;
            at += v.len();
            start..at
        })
        .collect::<Vec<_>>();
    let mut changed = BTreeSet::new();
    let a = raw.chars().collect::<Vec<_>>();
    let b = target.chars().collect::<Vec<_>>();
    for (old, new) in changes(&a, &b).into_iter().rev() {
        let indices = bounds
            .iter()
            .enumerate()
            .filter(|(_, r)| r.start < old.end && r.end > old.start)
            .map(|(i, _)| i)
            .collect::<Vec<_>>();
        let first = indices.first().copied().or_else(|| {
            bounds
                .iter()
                .rposition(|r| r.start <= old.start && old.start <= r.end)
        })?;
        let last = indices.last().copied().unwrap_or(first);
        let left = old
            .start
            .saturating_sub(bounds[first].start)
            .min(values[first].len());
        let right = old
            .end
            .saturating_sub(bounds[last].start)
            .min(values[last].len());
        if first == last {
            values[first].splice(left..right, b[new].iter().copied());
        } else {
            values[first].truncate(left);
            values[first].extend_from_slice(&b[new]);
            for v in &mut values[first + 1..last] {
                v.clear()
            }
            values[last].drain(..right);
        }
        changed.extend(first..=last);
    }
    let mut out = xml.to_owned();
    for i in changed.into_iter().rev() {
        out.replace_range(
            tokens[i].range.clone(),
            &text_xml(&values[i].iter().collect::<String>(), tokens[i].tag).ok()?,
        )
    }
    (decoded(&out) == target).then_some(out)
}
fn additional_paragraph(template: &str) -> Option<String> {
    let n = root(template).ok()?;
    let properties = |node: Option<&XNode>, skip: &[&str]| {
        let Some(p) = node else { return String::new() };
        let mut out = p.raw(template).to_string();
        for c in p
            .tags()
            .filter(|c| skip.contains(&c.name.as_str()))
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
        {
            out.replace_range(c.start - p.start..c.end - p.start, "")
        }
        out
    };
    let p = properties(n.child("w:pPr"), &["w:pPrChange", "w:sectPr"]);
    let r = properties(
        n.all("w:r")
            .into_iter()
            .find(|r| !decoded(r.raw(template)).is_empty())
            .and_then(|r| r.child("w:rPr")),
        &["w:rPrChange"],
    );
    Some(format!("<w:p>{p}<w:r>{r}<w:t/></w:r></w:p>"))
}
fn patch(entry: &str, text: &str, skip: bool, allow_add: bool) -> Option<String> {
    let paras = para_slices(entry);
    if paras.is_empty() {
        return None;
    }
    let mut old = paras
        .iter()
        .map(|r| decoded(&entry[r.clone()]))
        .collect::<Vec<_>>();
    if skip && old[0].starts_with(' ') {
        old[0].remove(0);
    }
    if old.join("\n") == text {
        return Some(entry.into());
    }
    let mut lines = text.split('\n').map(str::to_owned).collect::<Vec<_>>();
    if !allow_add {
        if paras.len() == 1 {
            lines = vec![text.to_owned()]
        } else if lines.len() != paras.len() {
            return None;
        }
    } else if lines.len() == old.iter().map(|s| s.split('\n').count()).sum::<usize>() {
        let mut at = 0;
        lines = old
            .iter()
            .map(|s| {
                let start = at;
                at += s.split('\n').count();
                lines[start..at].join("\n")
            })
            .collect()
    }
    let mut result = Vec::new();
    for (i, line) in lines.iter().enumerate() {
        let mut template = entry[paras[i.min(paras.len() - 1)].clone()].to_owned();
        if i >= paras.len() {
            template = additional_paragraph(&template)?
        }
        result.push(patch_one(&template, line, skip && i == 0)?);
    }
    let mut out = entry.to_owned();
    for (i, r) in paras.iter().enumerate().rev() {
        let mut replacement = if let Some(s) = result.get(i) {
            s.clone()
        } else {
            let original = &entry[r.clone()];
            let p = root(original).ok()?;
            if [
                "w:drawing",
                "w:pict",
                "w:object",
                "w:fldChar",
                "w:instrText",
                "w:fldSimple",
                "w:bookmarkStart",
                "w:bookmarkEnd",
                "w:commentRangeStart",
                "w:commentRangeEnd",
            ]
            .into_iter()
            .any(|k| p.deep(k).is_some())
            {
                patch_one(original, "", false)?
            } else {
                String::new()
            }
        };
        if i == paras.len() - 1 && result.len() > paras.len() {
            replacement.push_str(&result[paras.len()..].concat())
        }
        out.replace_range(r.clone(), &replacement)
    }
    Some(out)
}
pub fn patch_paragraph_texts(
    entry: &str,
    text: &str,
    strip_first_leading_space: bool,
) -> Option<String> {
    patch(entry, text, strip_first_leading_space, false)
}
pub fn patch_entry_paragraphs(
    entry: &str,
    text: &str,
    strip_first_leading_space: bool,
) -> Option<String> {
    patch(entry, text, strip_first_leading_space, true)
}
