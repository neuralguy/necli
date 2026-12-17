use indexmap::IndexMap;
use regex::Regex;
use std::sync::LazyLock;

pub fn parse_frontmatter(text: &str) -> (IndexMap<String, String>, &str) {
    static HEADER: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?s)\A---\s*\n(.*?)\n---\s*\n").unwrap());
    let mut metadata = IndexMap::new();
    let Some(captures) = HEADER.captures(text) else {
        return (metadata, text);
    };
    for line in captures[1].split([
        '\r', '\n', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}',
        '\u{2029}',
    ]) {
        if let Some((key, value)) = line.split_once(':') {
            metadata.insert(key.trim().to_lowercase(), value.trim().to_owned());
        }
    }
    (metadata, &text[captures.get(0).unwrap().end()..])
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn header_order_and_duplicates() {
        let (m, body) =
            parse_frontmatter("---\nNAME: one\nskip\n a : b:c\n Name : two\n---\n\n  body\n");
        assert_eq!(body, "  body\n");
        assert_eq!(m["name"], "two");
        assert_eq!(m["a"], "b:c");
        assert_eq!(
            m.keys().map(String::as_str).collect::<Vec<_>>(),
            ["name", "a"]
        );
        let malformed = "---\nz: 1\n---";
        assert_eq!(parse_frontmatter(malformed).1, malformed);
    }
}
