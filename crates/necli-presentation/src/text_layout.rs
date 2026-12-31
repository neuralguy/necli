use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

pub fn visible_width(text: &str) -> usize {
    if text.bytes().all(|b| (0x20..=0x7e).contains(&b)) {
        return text.len();
    }
    text.graphemes(true)
        .filter(|s| !s.chars().all(char::is_control))
        .map(|s| match s.chars().next() {
            Some('\u{2630}'..='\u{2637}' | '\u{4dc0}'..='\u{4dff}') => 2,
            _ => UnicodeWidthStr::width(s),
        })
        .sum()
}

pub fn clip_visible(text: &str, width: usize, tail: &str) -> String {
    if width == 0 {
        return String::new();
    }
    if visible_width(text) <= width {
        return text.into();
    }
    let Some(limit) = width.checked_sub(visible_width(tail)) else {
        return String::new();
    };
    let mut out = String::new();
    let mut used = 0;
    for g in text.graphemes(true) {
        let w = visible_width(g);
        if used + w > limit {
            break;
        }
        used += w;
        out.push_str(g);
    }
    out.push_str(tail);
    out
}
