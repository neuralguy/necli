//! Split text into lines using the separators recognized by read, grep and patch.
//! Regular LF/CRLF text avoids the per-line regex engine and allocations.

pub(crate) fn splitlines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    visit_lines(text, false, |line| {
        lines.push(line);
        true
    });
    lines
}

pub(crate) fn visit_lines<'a>(
    text: &'a str,
    keep_ends: bool,
    mut emit: impl FnMut(&'a str) -> bool,
) -> bool {
    if !keep_ends && !unusual_separators(text) {
        return text.lines().all(emit);
    }
    split_keep_ends(text).all(|line| {
        emit(if keep_ends {
            line
        } else {
            line.trim_end_matches(is_eol)
        })
    })
}

// Byte-slice membership uses the standard library's optimized search.
// Check Unicode separators only when the corresponding lead byte occurs.
fn unusual_separators(text: &str) -> bool {
    let bytes = text.as_bytes();
    bytes.contains(&0x0b)
        || bytes.contains(&0x0c)
        || bytes.contains(&0x1c)
        || bytes.contains(&0x1d)
        || bytes.contains(&0x1e)
        || bytes.contains(&0xc2) && text.contains('\u{85}')
        || bytes.contains(&0xe2) && (text.contains('\u{2028}') || text.contains('\u{2029}'))
        || bytes.contains(&b'\r')
            && text
                .match_indices('\r')
                .any(|(i, _)| bytes.get(i + 1) != Some(&b'\n'))
}

pub(crate) fn is_eol(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r'
            | '\x0b'
            | '\x0c'
            | '\x1c'
            | '\x1d'
            | '\x1e'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

pub(crate) fn split_keep_ends(mut text: &str) -> impl Iterator<Item = &str> {
    std::iter::from_fn(move || {
        if text.is_empty() {
            return None;
        }
        let end = text
            .match_indices(is_eol)
            .next()
            .map_or(text.len(), |(i, sep)| {
                i + sep.len()
                    + usize::from(sep == "\r" && text.as_bytes().get(i + 1) == Some(&b'\n'))
            });
        let (line, rest) = text.split_at(end);
        text = rest;
        Some(line)
    })
}
