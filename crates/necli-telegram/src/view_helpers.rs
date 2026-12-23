use super::constants::VIEW_OUTPUT_BUDGET;
use crate::interfaces::shared::formatting::is_extended_whitespace;

pub fn escape_html(value: impl std::fmt::Display) -> String {
    value
        .to_string()
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

pub fn fit_head(
    text: &str,
    budget: Option<usize>,
    translate: impl FnOnce(usize) -> Result<String, String>,
) -> Result<String, String> {
    let budget = budget.unwrap_or(VIEW_OUTPUT_BUDGET);
    let Some((end, _)) = text.char_indices().nth(budget) else {
        return Ok(text.into());
    };
    let cut = text[..end]
        .rfind('\n')
        .filter(|&b| text[..b].chars().count() > budget / 2);
    let (head, rest) = if let Some(cut) = cut {
        (&text[..cut], &text[cut + 1..])
    } else {
        (
            &text[..end],
            text[end..]
                .get(text[end..].chars().next().unwrap().len_utf8()..)
                .unwrap_or_default(),
        )
    };
    let omitted = rest.bytes().filter(|&b| b == b'\n').count() + 1;
    Ok(format!(
        "{}\n{}",
        head.trim_end_matches(is_extended_whitespace),
        translate(omitted)?
    ))
}

pub fn clip(text: &str, limit: usize) -> String {
    let text = text
        .split(is_extended_whitespace)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    let len = text.chars().count();
    if len <= limit {
        return text;
    }
    let keep = if limit == 0 { len - 1 } else { limit - 1 };
    let mut result: String = text.chars().take(keep).collect();
    result.push('…');
    result
}

/// The bridge builds HTML from escaped text and a small set of explicit tags.
/// Keep both tags and entities indivisible even at a UTF-16 budget boundary.
fn html_tokens(mut text: &str) -> impl Iterator<Item = &str> {
    std::iter::from_fn(move || {
        let ch = text.chars().next()?;
        let end = match ch {
            '<' => text.find('>'),
            '&' => text.as_bytes().iter().take(13).position(|&b| b == b';'),
            _ => None,
        };
        let (token, rest) = text.split_at(end.map_or(ch.len_utf8(), |i| i + 1));
        text = rest;
        Some(token)
    })
}

#[derive(Default)]
struct HtmlPage<'a> {
    text: String,
    units: usize,
    open: Vec<(&'a str, &'a str)>,
    closing_units: usize,
    paragraph: Option<usize>,
    line: Option<usize>,
}

impl<'a> HtmlPage<'a> {
    fn make_room(&mut self, required: usize, limit: usize, pages: &mut Vec<String>) {
        if self.units + required <= limit {
            return;
        }
        // Only break at newlines outside tags. Moving that suffix does not
        // guarantee enough room for e.g. a five-unit &amp; or a whole tag.
        if let Some(at) = self.paragraph.or(self.line) {
            let suffix = self.text.split_off(at);
            pages.push(std::mem::replace(&mut self.text, suffix));
            self.units = self.text.encode_utf16().count();
        }
        self.paragraph = None;
        self.line = None;
        if !self.text.is_empty() && self.units + required > limit {
            for (name, _) in self.open.iter().rev() {
                self.text.push_str("</");
                self.text.push_str(name);
                self.text.push('>');
            }
            pages.push(std::mem::take(&mut self.text));
            self.text = self.open.iter().map(|(_, start)| *start).collect();
            self.units = self.text.encode_utf16().count();
        }
    }

    fn push(&mut self, token: &'a str, limit: usize, pages: &mut Vec<String>) {
        let tag = token
            .strip_prefix('<')
            .and_then(|tag| tag.strip_suffix('>'))
            .and_then(|tag| tag.split_whitespace().next());
        let closes = tag
            .and_then(|name| name.strip_prefix('/'))
            .filter(|end| self.open.last().is_some_and(|(name, _)| name == end));
        let opens =
            tag.filter(|name| !name.starts_with('/') && !name.ends_with('/') && *name != "br");
        let cost = |name: &str| name.encode_utf16().count() + 3;
        let reserved = self.closing_units + opens.map_or(0, cost) - closes.map_or(0, cost);
        let units = token.encode_utf16().count();
        // An actual closing tag spends its reservation, not additional space.
        self.make_room(units + reserved, limit, pages);
        if closes.is_some() {
            self.open.pop();
        }
        if let Some(name) = opens {
            self.open.push((name, token));
        }
        self.closing_units = reserved;
        self.text.push_str(token);
        self.units += units;
        if token == "\n" && self.open.is_empty() {
            self.line = Some(self.text.len());
            if self.text.ends_with("\n\n") {
                self.paragraph = self.line;
            }
        }
    }
}

/// Split Telegram HTML without splitting entities or leaving an open tag across messages.
pub fn split_html_for_telegram(text: &str, max_length: usize) -> Vec<String> {
    if max_length == 0 || text.encode_utf16().count() <= max_length {
        return vec![text.into()];
    }
    let mut pages = Vec::new();
    let mut current = HtmlPage::default();
    for token in html_tokens(text) {
        current.push(token, max_length, &mut pages);
    }
    if !current.text.is_empty() {
        pages.push(current.text);
    }
    pages
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn output_is_character_based_and_html_quotes_are_retained() {
        assert_eq!(escape_html("<b>&\""), "&lt;b&gt;&amp;\"");
        assert_eq!(clip(" Привет   мир ", 8), "Привет …");
        assert_eq!(clip(" Привет\u{1c}\u{1d} мир ", 20), "Привет мир");
        assert_eq!(
            fit_head("день\nвечер\nночь", Some(6), |n| Ok(
                n.to_string()
            ))
            .unwrap(),
            "день\n2"
        );
    }
}
