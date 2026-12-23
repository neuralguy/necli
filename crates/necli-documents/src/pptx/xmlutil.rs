use super::super::docx::xml_utils::{root, XNode};
use super::constants::NS;
use indexmap::IndexMap;
use regex::Regex;
use std::sync::LazyLock;
pub type Namespaces = IndexMap<String, String>;
pub fn qn(prefix: &str, name: &str) -> String {
    let uri = NS
        .iter()
        .find(|(p, _)| *p == prefix)
        .map(|(_, uri)| *uri)
        .unwrap_or("");
    format!("{{{uri}}}{name}")
}
pub fn local(tag: &str) -> &str {
    tag.rsplit(['}', ':']).next().unwrap_or(tag)
}
fn xml_characters(s: &str) -> String {
    s.chars().filter(|c|matches!(*c,'\t'|'\n'|'\r'|'\u{20}'..='\u{d7ff}'|'\u{e000}'..='\u{fffd}'|'\u{10000}'..='\u{10ffff}')).collect()
}
pub fn xml_escape_text(s: &str) -> String {
    xml_characters(s)
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
pub fn xml_escape_attr(s: &str) -> String {
    xml_escape_text(s)
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}
pub fn attr_int(n: Option<&XNode>, key: &str, default: i64) -> i64 {
    n.and_then(|n| n.num(key)).unwrap_or(default)
}
pub fn attr_float(n: Option<&XNode>, key: &str, default: f64) -> f64 {
    n.and_then(|n| n.attr(key))
        .and_then(|s| s.trim().parse::<f64>().ok())
        .filter(|v| v.is_finite())
        .unwrap_or(default)
}
pub fn default_bindings() -> Namespaces {
    NS.into_iter().map(|(p, u)| (p.into(), u.into())).collect()
}
pub fn bindings_for(n: &XNode, bindings: &Namespaces) -> Namespaces {
    let mut m = bindings.clone();
    for (k, v) in &n.attrs {
        if k == "xmlns" {
            m.insert(String::new(), v.clone());
        } else if let Some(prefix) = k.strip_prefix("xmlns:") {
            m.insert(prefix.into(), v.clone());
        }
    }
    m
}
fn normalise(n: &mut XNode, bindings: &Namespaces) {
    let bindings = bindings_for(n, bindings);
    let canonical = |name: &str, attr: bool| {
        let (prefix, tag) = name.split_once(':').unwrap_or(("", name));
        if attr && prefix.is_empty() {
            return name.to_owned();
        }
        if let Some(uri) = bindings.get(prefix) {
            if let Some((p, _)) = NS.iter().find(|(_, u)| *u == uri.as_str()) {
                return format!("{p}:{tag}");
            }
            if NS.iter().any(|(p, _)| *p == prefix) {
                return format!("{{{uri}}}{tag}");
            }
        }
        name.to_owned()
    };
    n.name = canonical(&n.name, false);
    n.attrs = std::mem::take(&mut n.attrs)
        .into_iter()
        .map(|(k, v)| (canonical(&k, true), v))
        .collect();
    for c in n.children.iter_mut().filter(|c| !c.name.is_empty()) {
        normalise(c, &bindings)
    }
}
pub fn parse_fragment(xml: &str, bindings: &Namespaces) -> Result<XNode, String> {
    static BAD: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)<!\s*(DOCTYPE|ENTITY)\b").unwrap());
    if BAD.is_match(xml) {
        return Err("DTD and entity declarations are not allowed in OOXML".into());
    }
    let mut n = root(xml)?;
    normalise(&mut n, bindings);
    Ok(n)
}
pub fn parse_xml(xml: &str) -> Result<XNode, String> {
    parse_fragment(xml, &default_bindings())
}
#[derive(Clone, Debug)]
pub struct XmlSpan {
    pub name: String,
    pub start: usize,
    pub open_end: usize,
    pub close_start: usize,
    pub end: usize,
    pub depth: usize,
    pub namespaces: Namespaces,
}
pub fn close_start(xml: &str, n: &XNode) -> usize {
    if n.open_end == n.end {
        n.end
    } else {
        xml[n.open_end..n.end]
            .rfind("</")
            .map_or(n.end, |i| n.open_end + i)
    }
}
pub fn xml_spans(xml: &str, namespaces: Option<&Namespaces>) -> Result<Vec<XmlSpan>, String> {
    fn walk(s: &str, n: &XNode, depth: usize, bindings: &Namespaces, out: &mut Vec<XmlSpan>) {
        let bindings = bindings_for(n, bindings);
        let (p, tag) = n.name.split_once(':').unwrap_or(("", &n.name));
        let name = bindings
            .get(p)
            .map_or_else(|| tag.to_owned(), |uri| format!("{uri}}}{tag}"));
        out.push(XmlSpan {
            name,
            start: n.start,
            open_end: n.open_end,
            close_start: close_start(s, n),
            end: n.end,
            depth,
            namespaces: bindings.clone(),
        });
        for c in n.tags() {
            walk(s, c, depth + 1, &bindings, out)
        }
    }
    let mut bindings = default_bindings();
    if let Some(extra) = namespaces {
        bindings.extend(extra.clone())
    }
    let mut out = vec![];
    let n = root(xml)?;
    walk(xml, &n, 0, &bindings, &mut out);
    Ok(out)
}
pub fn tag_ranges(
    xml: &str,
    names: &[&str],
    start: usize,
    end: Option<usize>,
) -> Vec<(String, usize, usize)> {
    static TAG: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?s)<!--.*?-->|<\?.*?\?>|<!\[CDATA\[.*?\]\]>|<(?:[^>"']|"[^"]*"|'[^']*')+>"#)
            .unwrap()
    });
    let mut stack = vec![];
    let mut result = vec![];
    for m in TAG
        .find_iter(xml)
        .filter(|m| m.start() >= start && m.start() < end.unwrap_or(xml.len()))
    {
        let tok = m.as_str();
        if tok.starts_with("<!") || tok.starts_with("<?") {
            continue;
        }
        let name = tok
            .trim_start_matches('<')
            .trim_start_matches('/')
            .trim_start()
            .split(|c: char| c.is_whitespace() || matches!(c, '/' | '>'))
            .next()
            .unwrap_or("");
        if tok.starts_with("</") {
            if let Some((key, at)) = stack.pop() {
                if key == name && stack.is_empty() && names.contains(&name) {
                    result.push((name.into(), at, m.end()))
                }
            }
        } else if stack.is_empty() && names.contains(&name) {
            if tok.ends_with("/>") {
                result.push((name.into(), m.start(), m.end()))
            } else {
                stack.push((name, m.start()))
            }
        } else if !stack.is_empty() && !tok.ends_with("/>") {
            stack.push((name, m.start()))
        }
    }
    result
}
fn rgb_channels(s: &str) -> Option<[f64; 4]> {
    let hex = s.trim_start_matches('#');
    if !matches!(hex.len(), 6 | 8) || !hex.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let mut ch = [1.; 4];
    for (i, chunk) in hex.as_bytes().chunks_exact(2).enumerate() {
        ch[i] = u8::from_str_radix(std::str::from_utf8(chunk).ok()?, 16).ok()? as f64 / 255.
    }
    Some(ch)
}
pub fn hex_to_rgba(color: Option<&str>, opacity: f64) -> (u8, u8, u8, u8) {
    let hex = color.unwrap_or("000000").trim_start_matches('#');
    if hex.eq_ignore_ascii_case("none") {
        return (0, 0, 0, 0);
    }
    let s = if hex.len() == 3 {
        hex.chars().flat_map(|c| [c, c]).collect::<String>()
    } else {
        hex.into()
    };
    let [r, g, b, a] = rgb_channels(&s).unwrap_or([0., 0., 0., 1.]);
    let byte = |x: f64| (x.clamp(0., 1.) * 255.).round_ties_even() as u8;
    (byte(r), byte(g), byte(b), byte(a * opacity.clamp(0., 1.)))
}
fn hls_luminance(rgb: &mut [f64; 4], ratio: f64, offset: bool) {
    let [r, g, b, _] = *rgb;
    let max = r.max(g).max(b);
    let min = r.min(g).min(b);
    let l = (max + min) / 2.;
    let new = (if offset { l + ratio } else { l * ratio }).clamp(0., 1.);
    let chroma_scale = if max == min {
        0.
    } else {
        (1. - (2. * new - 1.).abs()) / (1. - (2. * l - 1.).abs())
    };
    for v in &mut rgb[..3] {
        *v = (*v - l) * chroma_scale + new
    }
}
pub fn colour_from_node(n: Option<&XNode>, theme: &Namespaces, default: &str) -> String {
    fn color(n: &XNode) -> Option<&XNode> {
        if matches!(
            local(&n.name),
            "srgbClr" | "sysClr" | "schemeClr" | "prstClr"
        ) {
            return Some(n);
        }
        n.tags().find_map(color)
    }
    let Some(c) = n.and_then(color) else {
        return format!("#{}", default.to_uppercase());
    };
    let val = c.attr("val").unwrap_or("");
    let raw = match local(&c.name) {
        "sysClr" => c.attr("lastClr").unwrap_or(val).to_owned(),
        "schemeClr" => {
            let alias = match val {
                "bg1" => "lt1",
                "tx1" => "dk1",
                "bg2" => "lt2",
                "tx2" => "dk2",
                _ => "",
            };
            theme
                .get(val)
                .or_else(|| theme.get(alias))
                .map(String::as_str)
                .unwrap_or(default)
                .to_owned()
        }
        "prstClr" => val
            .to_ascii_lowercase()
            .parse::<svgtypes::Color>()
            .map(|v| format!("{:02X}{:02X}{:02X}", v.red, v.green, v.blue))
            .unwrap_or_else(|_| default.into()),
        _ => val.into(),
    };
    let mut rgba = rgb_channels(&raw)
        .or_else(|| rgb_channels(default))
        .unwrap_or([0., 0., 0., 1.]);
    for property in c.tags() {
        let raw = property.attr("val").unwrap_or("0");
        let Ok(v) = raw.trim_end_matches('%').parse::<f64>() else {
            continue;
        };
        let ratio = v / if raw.ends_with('%') { 100. } else { 100000. };
        match local(&property.name) {
            "alpha" => rgba[3] = ratio,
            "alphaMod" => rgba[3] *= ratio,
            "alphaOff" => rgba[3] += ratio,
            "lumMod" => hls_luminance(&mut rgba, ratio, false),
            "lumOff" => hls_luminance(&mut rgba, ratio, true),
            "tint" => {
                for c in &mut rgba[..3] {
                    *c = *c * ratio + 1. - ratio
                }
            }
            "shade" => {
                for c in &mut rgba[..3] {
                    *c *= ratio
                }
            }
            _ => {}
        }
    }
    let len = if rgba[3] < 1. { 4 } else { 3 };
    format!(
        "#{}",
        rgba[..len]
            .iter()
            .map(|v| format!("{:02X}", (v.clamp(0., 1.) * 255.).round_ties_even() as u8))
            .collect::<String>()
    )
}
